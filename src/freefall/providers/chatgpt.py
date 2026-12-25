"""ChatGPT plan provider: plans through the user's own Codex CLI.

`chatgpt:` runs the Codex CLI the user already installed and signed in with
(`codex login`), in app-server mode over stdio (JSON-RPC, one JSON object per
line). People with a ChatGPT plan can then run Freefall without an API key.

What Freefall does and does not do here:

- It finds `codex` in the usual install folders, then absolute PATH folders
  (never empty, relative or current-folder entries), or takes an absolute
  `codex_bin` / FREEFALL_CODEX_BIN. The file and its folder must be owned by
  root or the user and not writable by others. It never installs or downloads
  it, and every Codex command runs with that one path, a trimmed environment
  (no API keys) and the home or an empty folder as working folder.
- It never reads, copies or forwards the user's Codex credentials. It only
  runs the CLI, which signs in by itself; sign-in state comes from the
  protocol's `account/read` (account type and plan, no token) or from
  `codex login status`, whose output is classified and never printed.
- Codex runs locked down: the shell, apps, plugins, browser, computer use,
  image tools, sub-agents and web search are off, every configured MCP server
  is disabled for this process (the list must be read in full, and the running
  app-server must then report no MCP server on, or the provider stops), the sandbox is read-only, approvals are never
  granted, threads are ephemeral (not saved) and the working directory is an
  empty folder. The model gets exactly one tool, `freefall_commands`, which
  hands Freefall command lines back.
- Lines from that tool are yielded as plain text, so they go through the same
  LineParser, safety gate and mode (dry-run, background, drive) as every other
  provider. If Codex starts any other tool, the turn is interrupted and the
  step fails closed.

Two ways to get the lines out of Codex (`codex_lines` in the config):

- "text" (default): the model writes the command lines as its reply and each
  piece is passed on as it arrives, so the first command runs while the model
  is still writing the second. No tool is registered at all.
- "tool": the older way, one tool call with every line in it. With the GPT-6
  models Codex runs tools through a JavaScript program the model has to write,
  hands the result back in a second model call, and only then ends the turn:
  two cloud round trips per step, and nothing runs before the first is over.

In text mode the turns of one task share one ephemeral thread, so Codex keeps
its connection open and sends only what is new. `prepare()` opens that thread
while the user is still speaking. One app-server process is shared per event
loop and binary.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import signal
import subprocess
from collections import deque
from contextlib import aclosing
from dataclasses import dataclass
from glob import glob
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Sequence

from .. import __version__, win_acl
from .base import Delta, Frame, Message, ProviderError, StreamTiming, ToolSpec

TOOL_NAME = "freefall_commands"
MAX_LINES_PER_CALL = 24
MAX_LINE_CHARS = 2000

TOOL_DESCRIPTION = (
    "Hand Freefall the next command lines to run on the user's computer. Each string is one command in the "
    'Freefall grammar from your instructions (for example: press cmd+t, click 412 230, type "hello", '
    'done "summary"). Freefall checks every line with its safety gate before anything happens.'
)
TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "inputSchema": {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": MAX_LINES_PER_CALL,
                "description": "Command lines, in order, one command per string.",
            }
        },
        "required": ["lines"],
        "additionalProperties": False,
    },
}

TOOL_PREAMBLE = (
    "You are running inside Freefall through the Codex CLI. You have exactly one tool, "
    f"{TOOL_NAME}. Deliver this turn's command lines by calling {TOOL_NAME} once with all of them, "
    "then end your turn. Do not write the commands as chat text and do not use any other tool.\n\n"
)

# Text mode: the reply itself is the command lines.
TEXT_PREAMBLE = (
    "You are running inside Freefall through the Codex CLI. Your reply is read as it streams, and each line "
    "runs the moment you finish it. Write the command lines themselves as plain text, starting with the very "
    "first character: no introduction, no commentary, no code. Never call a tool and never write a program: "
    "nothing outside your reply is read. Each message brings a new screenshot; only the newest one is current.\n\n"
)
LINE_MODES = ("text", "tool")
# "fast" asks for Codex's faster service tier, which uses up plan allowance
# two to two and a half times as quickly. Never chosen without the user.
SPEEDS = ("standard", "fast")
# A thread keeps every screenshot it was sent. Past this many turns a fresh
# one is cheaper than the history.
TURNS_PER_THREAD = 8
# Codex settings that only add text to each request. None of them loosens
# anything: they remove instructions for tools that are off anyway.
TRIM_CONFIG = (
    "include_permissions_instructions=false",
    "include_environment_context=false",
    "include_apps_instructions=false",
    "include_collaboration_mode_instructions=false",
    "skills.include_instructions=false",
    "agents.enabled=false",
    'model_reasoning_summary="none"',
)

# Codex features turned off for the Freefall process, when this Codex version
# has them (an unknown `--disable` name makes Codex refuse to start).
DISABLE_FEATURES = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "in_app_browser",
    "image_generation",
    "view_image",
    "multi_agent",
    "multi_agent_v2",
    "memories",
    "hooks",
    "goals",
    "sleep_tool",
    "tool_suggest",
    "web_search_request",
    "web_search_cached",
    "standalone_web_search",
    "skill_mcp_dependency_install",
    "request_permissions_tool",
)
# Fail closed: refuse to run a Codex that cannot turn these off.
REQUIRED_DISABLED = ("shell_tool",)
# Thread items a Freefall turn may contain. Anything else means Codex used a
# tool it should not have: the turn is interrupted and the step fails.
ALLOWED_ITEMS = {"userMessage", "agentMessage", "reasoning", "plan", "dynamicToolCall", "contextCompaction"}
TEXT_ITEMS = ALLOWED_ITEMS - {"dynamicToolCall"}  # text mode registers no tool
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_V1_APPROVALS = {"execCommandApproval", "applyPatchApproval"}
_V2_APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}

SIGN_IN_HINT = "Run `codex login` in a terminal and choose Sign in with ChatGPT."
INSTALL_HINT = (
    "Freefall could not find a trusted Codex CLI. Install it yourself (see developers.openai.com/codex), "
    "run `codex login`, or set codex_bin / FREEFALL_CODEX_BIN to its absolute path."
)
MODEL_NOT_ON_PLAN = re.compile(r"model_not_found|model is not supported|model[^.]{0,80}does not exist", re.I)


def codex_error(prefix: str, err: Any, model: str | None) -> str:
    """Codex's error in plain words. Codex often passes the API's JSON body
    on as its message; the readable part is the inner message, which a
    200-character cut of the raw JSON can lose. A model the ChatGPT plan does
    not offer gets a next step: `model` is the name Freefall asked for, "" when
    it asked for none (Codex then uses the model from its own settings), and
    None when the caller does not know."""
    raw = str((err.get("message") if isinstance(err, dict) else None) or "unknown")
    text, code = raw, ""
    start = raw.find("{")
    if start >= 0:
        try:
            body, _ = json.JSONDecoder().raw_decode(raw[start:])
        except ValueError:
            body = None
        inner = body.get("error") if isinstance(body, dict) else None
        inner = inner if isinstance(inner, dict) else body if isinstance(body, dict) else {}
        if isinstance(inner.get("message"), str) and inner["message"].strip():
            text = (raw[:start].strip(" :") + ": " if raw[:start].strip(" :") else "") + inner["message"].strip()
            code = str(inner.get("code") or "")
    out = f"{prefix}: {text[:300]}"
    if code == "model_not_found" or MODEL_NOT_ON_PLAN.search(raw):
        if model:
            out += f' Freefall asked Codex for "{model[:80]}". Set the model to "default" so Codex picks one your ChatGPT plan includes.'
        elif model == "":
            out += (
                ' Freefall asked for no model, so Codex used the model in its own settings (the "model" line in'
                " ~/.codex/config.toml). Remove that line or set a model your ChatGPT plan includes."
            )
        else:
            out += ' Set the model to "default", and check the "model" line in ~/.codex/config.toml.'
    return out


# ------------------------------------------------------------------ finding the CLI
# Groups whose members can already act as root (macOS): a folder they may write
# to is as trusted as a root-owned one. Homebrew's /opt/homebrew/bin is admin-writable.
_TRUSTED_GIDS = {0, 80}  # wheel, admin
WINDOWS = os.name == "nt"
CODEX_FILE = "codex.exe" if WINDOWS else "codex"
_SYSTEM_PATH = (
    [os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32")]
    if WINDOWS
    else ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
)
# Codex is a console program: without this every start would flash a window.
_NO_WINDOW: dict[str, Any] = {"creationflags": 0x08000000} if WINDOWS else {}


def _candidate_dirs(home: Path) -> list[str]:
    """Where `codex` usually lives. Searched before PATH, so an earlier PATH
    folder cannot shadow a normal install."""
    if WINDOWS:
        return _windows_dirs(home)
    dirs = [
        str(home / ".local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".npm-global/bin"),
        str(home / ".bun/bin"),
        str(home / ".volta/bin"),
        str(home / ".cargo/bin"),
    ]
    dirs += sorted(glob(str(home / ".nvm/versions/node/*/bin")), reverse=True)
    return dirs


def _windows_dirs(home: Path) -> list[str]:
    """OpenAI's installer, npm (the real codex.exe inside the package: its
    `codex.cmd` is a script cmd.exe would have to run) and winget."""
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    dirs = [str(local / "Programs" / "OpenAI" / "Codex" / "bin")]
    package = roaming / "npm" / "node_modules" / "@openai"
    for root in (package / "codex" / "node_modules" / "@openai", package):
        for build in ("codex-win32-x64", "codex-win32-arm64"):
            dirs += sorted(glob(str(root / build / "vendor" / "*" / "bin")))
    dirs.append(str(local / "Microsoft" / "WinGet" / "Links"))
    return dirs


def ownership_issue() -> str | None:
    """Why no CLI can be trusted here: this system cannot say who may replace a file."""
    if hasattr(os, "getuid") or win_acl.available():
        return None
    return (
        "Freefall could not find a trusted Codex CLI because file ownership checks "
        "are unavailable on this platform. Choose another provider."
    )


def _safe_owner(path: Path) -> bool:
    """Owned by root or this user, not writable by others (or by a group that
    is not wheel/admin). On Windows: owned by this user, an administrator or
    the system, and writable by nobody else (win_acl.py)."""
    if ownership_issue():
        return False
    if not hasattr(os, "getuid"):
        return win_acl.only_trusted_can_write(path)
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o002:
        return False
    return not (st.st_mode & 0o020) or st.st_gid in _TRUSTED_GIDS


def trusted_executable(path: str | Path) -> str | None:
    """`path` itself (absolute, unresolved) when it is an executable file that
    nobody but root, admins or this user can replace: the file, its folder,
    and the file and folder a symlink points to. Else None."""
    p = Path(path)
    if not p.is_absolute():
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file() or not os.access(real, os.X_OK):
        return None
    if all(_safe_owner(x) for x in {p.parent, real, real.parent}):
        return str(p)
    return None


def _path_dirs(env: dict[str, str]) -> list[str]:
    """PATH folders that may be searched: absolute only, never empty, relative or the current folder."""
    try:
        cwd = os.path.realpath(os.getcwd())
    except OSError:
        cwd = None
    out = []
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry) or os.path.realpath(entry) == cwd:
            continue
        out.append(entry)
    return out


def find_codex(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to the user's Codex CLI, or None. Looks only; never installs.

    An explicit `codex_bin` / FREEFALL_CODEX_BIN must be an absolute path to
    a trusted executable, and nothing else is tried. Otherwise the usual install
    folders come first, then absolute PATH folders (empty, relative and
    current-folder entries are skipped). Every candidate must pass
    `trusted_executable`. Callers keep the returned path and use it for every
    Codex command they run."""
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    explicit = (getattr(config, "codex_bin", "") or env.get("FREEFALL_CODEX_BIN") or "").strip()
    if explicit:
        p = os.path.expanduser(explicit)
        return trusted_executable(p) if os.path.isabs(p) else None
    seen: set[str] = set()
    for folder in [*_candidate_dirs(home or Path.home()), *_path_dirs(env)]:
        if folder in seen or not _safe_owner(Path(folder)):
            continue
        seen.add(folder)
        found = trusted_executable(os.path.join(folder, CODEX_FILE))
        if found:
            return found
    return None


# Environment the Codex CLI gets: what it needs to run and reach the network,
# never the brain's API keys (OPENAI_API_KEY and friends) or anything else.
_ENV_KEEP = {
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "LANG",
    "TERM",
    "CODEX_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "all_proxy",
    "__CF_USER_TEXT_ENCODING",
    # Windows: folders and system paths a program cannot start or find its
    # settings without. No key or token among them.
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "USERNAME",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
}


def child_env(codex: str, env: dict[str, str] | None = None, home: Path | None = None) -> dict[str, str]:
    """A trimmed environment for Codex. PATH holds only trusted folders: where
    `codex` was found, where it really lives (an npm install runs
    `#!/usr/bin/env node`), the usual install folders and the system ones."""
    env = os.environ if env is None else env
    out = {k: v for k, v in env.items() if k in _ENV_KEEP or k.startswith("LC_")}
    folders = [
        os.path.dirname(codex),
        os.path.dirname(os.path.realpath(codex)),
        *_candidate_dirs(home or Path.home()),
        *_SYSTEM_PATH,
    ]
    path: list[str] = []
    for f in folders:
        if f not in path and os.path.isdir(f) and _safe_owner(Path(f)):
            path.append(f)
    out["PATH"] = os.pathsep.join(path)
    return out


def _run(argv: list[str], timeout: float = 15) -> subprocess.CompletedProcess | None:
    """Run a Codex CLI command: trimmed environment, home folder as the working
    folder (no project config from wherever the brain was started)."""
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=child_env(argv[0]),
            cwd=str(Path.home()),
            encoding="utf-8",
            errors="replace",
            **_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def login_status(codex: str, run: Callable[..., Any] = _run) -> str:
    """ "chatgpt", "api-key", "signed-out" or "unknown". Runs `codex login status`
    and classifies its words; the output itself is never returned or printed."""
    r = run([codex, "login", "status"])
    if r is None:
        return "unknown"
    text = f"{r.stdout or ''}\n{r.stderr or ''}".lower()
    if r.returncode != 0 or "not logged in" in text:
        return "signed-out"
    if "chatgpt" in text:
        return "chatgpt"
    if "api key" in text:
        return "api-key"
    return "unknown"


def available_features(codex: str, run: Callable[..., Any] = _run) -> set[str]:
    r = run([codex, "features", "list"])
    if r is None or r.returncode != 0:
        return set()
    return {line.split()[0] for line in r.stdout.splitlines() if line.strip()}


MCP_LIST_FAILED = "could not list Codex MCP servers, so Freefall cannot turn them off"


def mcp_server_names(codex: str, run: Callable[..., Any] = _run, flags: Sequence[str] = ()) -> list[str] | None:
    """Names of every MCP server in the user's Codex config (only the names are
    kept), or None when the list cannot be read completely. `flags` are the
    app-server's `--disable` flags: with plugins off, plugin servers are gone,
    and an override for a server Codex does not have makes it refuse to start."""
    r = run([codex, *flags, "mcp", "list", "--json"])
    if r is None or r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    names = []
    for s in data:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"]:
            return None  # an entry we cannot name is a server we cannot turn off
        names.append(s["name"])
    return names


def launch_argv(codex: str, run: Callable[..., Any] = _run) -> list[str]:
    """The locked-down `codex app-server` command line. Raises ProviderError when
    this Codex cannot be locked down (fail closed)."""
    features = available_features(codex, run)
    missing = [f for f in REQUIRED_DISABLED if f not in features]
    if missing:
        raise ProviderError(
            f"this Codex CLI cannot turn off {', '.join(missing)}, so Freefall will not run it. "
            "Update Codex (`codex --version`) and try again."
        )
    flags = [x for f in DISABLE_FEATURES if f in features for x in ("--disable", f)]
    names = mcp_server_names(codex, run, flags)
    if names is None:
        raise ProviderError(MCP_LIST_FAILED)
    argv = [codex, "app-server", *flags, "-c", 'web_search="disabled"']
    for setting in TRIM_CONFIG:
        argv += ["-c", setting]
    for name in names:  # every server, also those already off: the override is what we can prove
        if not _BARE_KEY.match(name):
            raise ProviderError(
                f"cannot turn off the Codex MCP server {name!r} for Freefall; rename or disable "
                "it in ~/.codex/config.toml"
            )
        argv += ["-c", f"mcp_servers.{name}.enabled=false"]
    return argv


def disabled_mcp_servers(argv: Sequence[str]) -> set[str]:
    """The MCP server names `launch_argv` turned off."""
    return {
        a[len("mcp_servers.") : -len(".enabled=false")]
        for a in argv
        if a.startswith("mcp_servers.") and a.endswith(".enabled=false")
    }


async def verify_no_mcp(client: "CodexClient", disabled: set[str]) -> None:
    """Ask the running app-server which MCP servers it has. Every one must be a
    server Freefall turned off, with no tools. Anything else, or no answer,
    stops the provider before any thread starts (fail closed)."""
    cursor = None
    for _ in range(50):
        params: dict[str, Any] = {"detail": "toolsAndAuthOnly"}
        if cursor:
            params["cursor"] = cursor
        try:
            page = await client.request("mcpServerStatus/list", params, timeout=30)
        except ProviderError as exc:
            raise ProviderError(
                f"could not confirm that Codex MCP servers are off ({exc}), so Freefall will not use this Codex"
            ) from exc
        data = page.get("data") if isinstance(page, dict) else None
        if not isinstance(data, list):
            raise ProviderError("could not confirm that Codex MCP servers are off (unexpected answer)")
        for server in data:
            name = server.get("name") if isinstance(server, dict) else None
            if name not in disabled or server.get("tools"):
                raise ProviderError(
                    f"the Codex MCP server {name!r} is still on, so Freefall will not use this Codex. "
                    "Disable it in ~/.codex/config.toml"
                )
        cursor = page.get("nextCursor")
        if not cursor:
            return
    raise ProviderError("could not confirm that Codex MCP servers are off (too many pages)")


# ---------------------------------------------------------------------- transport
class FrozenError(ProviderError):
    """The program stopped reading before it had this whole message, and was
    ended. It cannot have acted on the message, so it may be sent to a new one."""


# Requests that begin work. One is filled up with spaces (JSON allows them) to
# more than two pipes hold, so it is only sent once the program really reads:
# a short one would fit the pipe of a frozen program and look delivered. Two,
# because a program stopped while it waits for input still takes one pipeful.
_STARTS = frozenset({"thread/start", "turn/start", "session/new", "session/prompt"})
_MORE_THAN_A_PIPE = 2 * 65536 + 4096
_CHUNK = 16384  # Windows reports a write only when all of it was read


class Transport:
    """One JSON-RPC peer: newline-delimited JSON objects."""

    async def send(self, msg: dict) -> None:
        raise NotImplementedError

    async def recv(self) -> dict | None:
        """Next message, or None when the peer is gone."""
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    def stderr_tail(self) -> str:
        return ""


_LIVE_PIDS: set[int] = set()


@atexit.register
def _kill_leftovers() -> None:
    for pid in list(_LIVE_PIDS):
        try:
            os.kill(pid, 15)
        except OSError:
            pass


class ProcessTransport(Transport):
    """Runs the Codex CLI as a child process and speaks JSON-RPC on its stdio."""

    # A local program that takes nothing from its pipe and says nothing for
    # this long is frozen, however slow the network is.
    stall_s = 5.0

    def __init__(self, argv: list[str], cwd: str | None = None, env: dict[str, str] | None = None):
        self.argv, self.cwd = argv, cwd
        self.env = child_env(argv[0]) if env is None else env
        self.proc: asyncio.subprocess.Process | None = None
        self._err: deque[str] = deque(maxlen=20)
        self._err_task: asyncio.Task | None = None
        self._sending = asyncio.Lock()  # one message at a time: they go out in pieces
        self._heard = 0  # messages the program has written
        self._frozen = False

    async def start(self) -> None:
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=32 * 1024 * 1024,
                start_new_session=True,  # its own group, so what it started ends with it (_kill)
                **_NO_WINDOW,
            )
        except OSError as exc:
            raise ProviderError(f"could not start the Codex CLI ({exc.strerror or exc})") from exc
        assert self.proc.stdin
        self.proc.stdin.transport.set_write_buffer_limits(high=0)  # drain() waits until the pipe has it all
        _LIVE_PIDS.add(self.proc.pid)
        self._err_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while line := await self.proc.stderr.readline():
            self._err.append(line.decode("utf-8", "replace").rstrip())

    def stderr_tail(self) -> str:
        return " | ".join(list(self._err)[-3:])[-400:]

    async def send(self, msg: dict) -> None:
        data = json.dumps(msg, separators=(",", ":")).encode()
        if msg.get("method") in _STARTS:
            data = data.ljust(_MORE_THAN_A_PIPE)
        data += b"\n"
        async with self._sending:
            if self._frozen:
                raise FrozenError("the Codex CLI stopped responding")
            if not self.proc or not self.proc.stdin or self.proc.stdin.is_closing():
                raise ProviderError("the Codex CLI is not running")
            pipe, sent = self.proc.stdin, 0
            try:
                while sent < len(data):
                    if pipe.is_closing():
                        raise ProviderError("the Codex CLI closed its input")
                    pipe.write(data[sent : sent + _CHUNK])
                    sent += _CHUNK
                    await self._taken(pipe)
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise ProviderError("the Codex CLI closed its input") from exc
            except asyncio.CancelledError:
                if sent < len(data) and not pipe.is_closing():
                    pipe.write(data[sent:])  # never half a line: the next message would join it
                raise

    async def _taken(self, pipe: asyncio.StreamWriter) -> None:
        """Wait until the pipe has all that was written. No limit while the
        program goes on reading or writing; without either it is ended."""
        looks, quiet = 10, 0
        before = (pipe.transport.get_write_buffer_size(), self._heard)
        while True:
            try:
                async with asyncio.timeout(self.stall_s / looks):
                    return await pipe.drain()
            except TimeoutError:
                pass
            now = (pipe.transport.get_write_buffer_size(), self._heard)
            # Looks are counted, not time: a computer that slept, or a loop
            # that was held up, gives the program its full chance again.
            quiet = quiet + 1 if now == before else 0
            before = now
            if quiet >= looks:
                self._frozen = True
                self._kill()
                raise FrozenError("the Codex CLI stopped responding")

    def _kill(self) -> None:
        """End the program now, with what it started (an npm `codex` is a script
        that runs the real one). A frozen one does not notice a polite request."""
        p = self.proc
        if p is None or p.returncode is not None:
            return
        try:
            if WINDOWS:
                p.kill()
            else:
                os.killpg(p.pid, signal.SIGKILL)  # start_new_session: its pid names its group
        except OSError:
            try:
                p.kill()
            except OSError:
                pass
        _LIVE_PIDS.discard(p.pid)

    async def recv(self) -> dict | None:
        assert self.proc and self.proc.stdout
        while True:
            try:
                line = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue  # an oversized line: skip it rather than stall
            if not line:
                return None
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self._heard += 1
                return msg

    async def close(self) -> None:
        p = self.proc
        if p is None:
            return
        if p.returncode is None:
            try:
                if p.stdin and not p.stdin.is_closing():
                    p.stdin.close()
                async with asyncio.timeout(2):
                    await p.wait()
            except (TimeoutError, ProcessLookupError, OSError):
                self._kill()
                await p.wait()
        _LIVE_PIDS.discard(p.pid)
        if self._err_task:
            self._err_task.cancel()


# ------------------------------------------------------------------ JSON-RPC client
class CodexClient:
    """JSON-RPC client for `codex app-server`. Routes server requests and
    notifications to the thread they belong to."""

    def __init__(self, transport: Transport):
        self.t = transport
        self._next = 0
        self._pending: dict[Any, asyncio.Future] = {}
        self._threads: dict[str, asyncio.Queue] = {}
        self._reader: asyncio.Task | None = None
        self.closed = False
        self.frozen = False  # ended because it had stopped reading
        self.account: dict | None = None
        self.loop = asyncio.get_running_loop()

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())
        await self.request(
            "initialize",
            {
                "clientInfo": {"name": "freefall", "title": "Freefall", "version": __version__},
                "capabilities": {"experimentalApi": True},  # needed for dynamicTools
            },
            timeout=30,
        )
        await self.t.send({"method": "initialized"})
        acct = await self.request("account/read", {}, timeout=30)
        self.account = acct.get("account") if isinstance(acct, dict) else None

    async def _read_loop(self) -> None:
        try:
            while (msg := await self.t.recv()) is not None:
                if "method" in msg:
                    tid = (msg.get("params") or {}).get("threadId") if isinstance(msg.get("params"), dict) else None
                    q = self._threads.get(tid) if tid else None
                    if q is not None:
                        q.put_nowait(msg)
                    elif "id" in msg:  # a server request for no thread we run: refuse it
                        await self._refuse(msg)
                elif "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        except ProviderError:
            pass
        finally:
            self.closed = True
            gone = ProviderError(
                "the Codex CLI stopped" + (f": {self.t.stderr_tail()}" if self.t.stderr_tail() else "")
            )
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(gone)
            self._pending.clear()
            for q in self._threads.values():
                q.put_nowait(None)

    async def _refuse(self, msg: dict) -> None:
        await self.reply(msg, error={"code": -32601, "message": "not supported by Freefall"})

    async def _send(self, msg: dict) -> None:
        try:
            await self.t.send(msg)
        except FrozenError:
            self.frozen = self.closed = True  # the next request starts another
            if self._reader:
                self._reader.cancel()  # tells everyone who still waits for this one
            raise

    async def request(self, method: str, params: dict, timeout: float = 60) -> Any:
        if self.frozen:
            raise FrozenError("the Codex CLI stopped responding")
        if self.closed:
            raise ProviderError("the Codex CLI is not running")
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"method": method, "id": rid, "params": params})
            # asyncio.timeout, not wait_for: on Python 3.11 wait_for drops a
            # cancel that lands as the reply arrives (see stream()).
            async with asyncio.timeout(timeout):
                msg = await fut
        except TimeoutError as exc:
            raise ProviderError(f"the Codex CLI did not answer {method} in {timeout:.0f} s") from exc
        finally:
            self._pending.pop(rid, None)
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            raise ProviderError(codex_error(f"Codex {method} failed", err, None))
        return msg.get("result")

    async def reply(self, request: dict, result: Any = None, error: dict | None = None) -> None:
        body: dict[str, Any] = {"id": request["id"]}
        body.update({"error": error} if error is not None else {"result": result})
        try:
            await self._send(body)
        except ProviderError:
            pass

    def subscribe(self, thread_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._threads[thread_id] = q
        if self.closed:
            q.put_nowait(None)
        return q

    def unsubscribe(self, thread_id: str) -> None:
        self._threads.pop(thread_id, None)

    async def close(self) -> None:
        self.closed = True
        await self.t.close()
        if self._reader:
            self._reader.cancel()


# One app-server per command line, on the event loop that started it.
_CLIENTS: dict[tuple[str, ...], CodexClient] = {}
_LOCKS: dict[tuple[str, ...], tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


async def shared_client(
    argv: list[str], cwd: str | None, transport_factory: Callable[[list[str], str | None], Transport] | None = None
) -> CodexClient:
    loop = asyncio.get_running_loop()
    key = tuple(argv)
    if key not in _LOCKS or _LOCKS[key][0] is not loop:
        _LOCKS[key] = (loop, asyncio.Lock())
    async with _LOCKS[key][1]:
        client = _CLIENTS.get(key)
        if client is not None and not client.closed and client.loop is loop:
            return client
        if transport_factory is not None:
            transport = transport_factory(argv, cwd)
        else:
            transport = ProcessTransport(argv, cwd)
        if hasattr(transport, "start"):
            await transport.start()
        client = CodexClient(transport)
        try:
            await client.start()
            await verify_no_mcp(client, disabled_mcp_servers(argv))
        except BaseException:
            await client.close()
            raise
        if not client.account:
            # A signed-out app-server is never kept: it read the login once at
            # start, so after `codex login` the next request must start a new
            # one to see it (public #1533).
            await client.close()
            raise ProviderError(f"the Codex CLI is not signed in. {SIGN_IN_HINT}")
        _CLIENTS[key] = client
        return client


async def close_all() -> None:
    """Stop every app-server this process started (tests, shutdown)."""
    for key, client in list(_CLIENTS.items()):
        _CLIENTS.pop(key, None)
        await client.close()
    _LOCKS.clear()
    _SPARE.clear()


# ------------------------------------------------------------------------ provider
def split_lines(raw: Any) -> list[str]:
    """Tool arguments -> clean command lines (strings only, no blank lines, capped)."""
    items = raw.get("lines") if isinstance(raw, dict) else raw
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items[:MAX_LINES_PER_CALL]:
        if not isinstance(item, str):
            continue
        for line in item.replace("\r", "\n").split("\n"):
            line = line.strip()
            if line:
                out.append(line[:MAX_LINE_CHARS])
    return out[:MAX_LINES_PER_CALL]


def build_input(
    messages: Sequence[Message], images: Sequence[Frame], preamble: str = TOOL_PREAMBLE
) -> tuple[str, list[dict]]:
    """(instructions, turn input). Images go inline as data URLs, never to disk."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    convo = [m for m in messages if m.role != "system" and m.content]
    if len(convo) == 1:
        text = convo[0].content
    else:
        text = "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    items: list[dict] = [{"type": "image", "url": f.data_url()} for f in images]
    items.append(
        {"type": "text", "text": text or "Look at the screen and choose the next commands.", "text_elements": []}
    )
    return preamble + system, items


@dataclass
class Thread:
    """One Codex conversation: a task's turns, or one opened ahead of time."""

    id: str
    queue: asyncio.Queue
    client: CodexClient
    turns: int = 0


# Threads opened while the user was still speaking, by what they were opened
# for. Taken by the first turn that asks for exactly the same.
_SPARE: dict[tuple, asyncio.Task[Thread]] = {}
MAX_SPARE = 2


def _drop_thread(thread: Thread) -> None:
    thread.client.unsubscribe(thread.id)


# Models that refused to answer without thinking first (codex_effort "auto").
_MUST_THINK: set[str] = set()
_EFFORT_REFUSED = re.compile(r"reasoning[ ._]?effort|reasoning\.effort|effort.{0,40}(?:not supported|unsupported|invalid)|(?:unsupported|invalid) value: '?none", re.I)


class ChatGPTProvider:
    """Plans with the user's ChatGPT plan through their own Codex CLI."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(
        self,
        model: str = "",
        *,
        codex_bin: str | None = None,
        workdir: str | None = None,
        effort: str = "low",
        argv: list[str] | None = None,
        transport_factory: Callable[[list[str], str | None], Transport] | None = None,
        turn_timeout_s: float = 90.0,
        lines: str = "text",
        speed: str = "standard",
    ):
        if lines not in LINE_MODES:
            raise ValueError(f"codex_lines must be one of {', '.join(LINE_MODES)} (got {lines!r})")
        if speed not in SPEEDS:
            raise ValueError(f"codex_speed must be one of {', '.join(SPEEDS)} (got {speed!r})")
        self.lines = lines
        self.speed = speed
        self._thread: Thread | None = None  # this task's conversation (text mode)
        self._thread_for = ""  # the instructions it was opened with
        self.model = "" if model in ("", "default") else model
        self.name = f"chatgpt:{self.model or 'default'}"
        self.codex_bin = codex_bin
        self.workdir = workdir
        self.effort = effort
        self.careful = False  # set by the brain when the last plan went wrong
        self._argv = argv
        self._factory = transport_factory
        self.turn_timeout_s = turn_timeout_s
        self.timing = StreamTiming()

    def _launch(self) -> list[str]:
        if self._argv is None:
            if not self.codex_bin:
                raise ProviderError(ownership_issue() or INSTALL_HINT)
            self._argv = launch_argv(self.codex_bin)
        return self._argv

    async def _client(self) -> CodexClient:
        argv = await asyncio.to_thread(self._launch) if self._argv is None else self._argv
        if self.workdir:
            Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        client = await shared_client(argv, self.workdir, self._factory)
        if not client.account:
            raise ProviderError(f"the Codex CLI is not signed in. {SIGN_IN_HINT}")
        return client

    async def warm(self) -> None:
        """Start the shared app-server now (no thread, no turn, nothing sent
        about the screen), so the first request does not wait for it. A
        failure here changes nothing: the first request reports it as before."""
        await self._client()

    def _thread_params(self, instructions: str) -> dict:
        p: dict[str, Any] = {
            "baseInstructions": instructions,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "config": {"web_search": "disabled"},
            "serviceName": "freefall",
        }
        if self.lines == "tool":
            p["dynamicTools"] = [TOOL_SPEC]
        else:
            p["environments"] = []  # no shell, no files, no patches: nothing to run anything in
        if self.speed == "fast":
            p["serviceTier"] = "priority"
        if self.workdir:
            p["cwd"] = self.workdir
        if self.model:
            p["model"] = self.model
        return p

    # ------------------------------------------------------------- text mode
    def _spare_key(self, client: CodexClient, instructions: str) -> tuple:
        return (id(client), self.model, self.speed, self.workdir, instructions)

    async def _open_thread(self, client: CodexClient, instructions: str) -> Thread:
        started = await client.request("thread/start", self._thread_params(instructions))
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        return Thread(thread_id, client.subscribe(thread_id), client)

    async def prepare(self, system: str) -> None:
        """Open the conversation for a request that is on its way (the user is
        still speaking), so Codex has connected by the time it arrives. Only
        the instructions are used: no screen, no words. A failure is left for
        the request itself to report."""
        if self.lines != "text":
            return await self.warm()
        client = await self._client()
        instructions = TEXT_PREAMBLE + system
        key = self._spare_key(client, instructions)
        for old, task in list(_SPARE.items()):
            stale = task.done() and (task.cancelled() or task.exception() is not None or task.result().client.closed)
            if stale or (old != key and len(_SPARE) >= MAX_SPARE):
                _SPARE.pop(old)
                if not task.done():
                    task.cancel()
                elif not stale:
                    _drop_thread(task.result())
        if key not in _SPARE:
            _SPARE[key] = asyncio.ensure_future(self._open_thread(client, instructions))
        await asyncio.wait([_SPARE[key]])

    async def _take_thread(self, client: CodexClient, instructions: str) -> Thread:
        """This task's conversation, else one opened ahead of time, else a new one."""
        mine, self._thread = self._thread, None
        if mine is not None:
            if mine.client is client and self._thread_for == instructions and mine.turns < TURNS_PER_THREAD:
                return mine
            _drop_thread(mine)
        spare = _SPARE.pop(self._spare_key(client, instructions), None)
        if spare is not None and spare.get_loop() is asyncio.get_running_loop():
            await asyncio.wait([spare])
            if not spare.cancelled() and spare.exception() is None:
                return spare.result()
        return await self._open_thread(client, instructions)

    def _effort_now(self) -> str:
        """ "auto": no thinking first, the quickest first word there is; "low"
        once a plan went wrong, or when the plan's model will not go without."""
        if self.effort != "auto":
            return self.effort
        return "low" if self.careful or self.model in _MUST_THINK or self.lines == "tool" else "none"

    async def _stream_text(self, messages: list[Message], images: Sequence[Frame]) -> AsyncIterator[str]:
        effort, wrote = self._effort_now(), False
        try:
            lines = self._reply_text(messages, images, effort)
            async with aclosing(lines):
                async for delta in lines:
                    wrote = True
                    yield delta
            return
        except ProviderError as exc:
            if wrote or self.effort != "auto" or effort != "none" or not _EFFORT_REFUSED.search(str(exc)):
                raise
        _MUST_THINK.add(self.model)  # asked once per run of Freefall, then known
        lines = self._reply_text(messages, images, "low")
        async with aclosing(lines):
            async for delta in lines:
                yield delta

    async def _reply_text(
        self, messages: list[Message], images: Sequence[Frame], effort: str
    ) -> AsyncIterator[str]:
        """The reply as it is written: one model call, first line first."""
        self.timing = StreamTiming()
        client = await self._client()
        instructions, items = build_input(messages, images, TEXT_PREAMBLE)
        thread = await self._take_thread(client, instructions)
        turn_id = ""
        finished = False
        reply = ""  # this attempt's text so far
        settled = 0  # how much of it belongs to messages Codex has recorded
        item = None  # the message being written
        attempt = 0
        try:
            turn_params: dict[str, Any] = {"threadId": thread.id, "input": items}
            if effort:
                turn_params["effort"] = effort
            turn = await client.request("turn/start", turn_params)
            turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
            self.timing.mark_headers()
            # A deadline per read, never around the yields: see _stream_tool.
            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                if deadline - asyncio.get_running_loop().time() <= 0:
                    raise TimeoutError
                async with asyncio.timeout_at(deadline):
                    msg = await thread.queue.get()
                if msg is None:
                    raise ProviderError(
                        "the Codex CLI stopped mid-turn"
                        + (f": {client.t.stderr_tail()}" if client.t.stderr_tail() else "")
                    )
                method = msg.get("method")
                params = msg.get("params") or {}
                if "id" in msg:  # no tool is registered, so nothing may be asked for
                    await self._deny(client, msg)
                    raise ProviderError(
                        f"Codex asked for {method or 'a tool'}, which Freefall does not allow; the step was stopped"
                    )
                about = params.get("turnId") or (params.get("turn") or {}).get("id")
                if about and turn_id and about != turn_id:
                    continue  # a late word about this conversation's previous turn
                if method == "item/started":
                    kind = (params.get("item") or {}).get("type")
                    if kind not in TEXT_ITEMS:
                        raise ProviderError(
                            f"Codex started a {kind} step, which Freefall does not allow; the step was stopped"
                        )
                elif method == "item/agentMessage/delta":
                    delta = str(params.get("delta") or "")
                    if not delta:
                        continue
                    if params.get("itemId") != item:
                        item = params.get("itemId")
                        if reply and not reply.endswith("\n"):
                            delta = "\n" + delta  # a new message never continues the last one's line
                    self.timing.mark_token()
                    yield Delta(delta, len(reply), attempt)
                    reply += delta
                elif method == "item/completed" and (params.get("item") or {}).get("type") == "agentMessage":
                    settled = len(reply)
                elif method == "thread/tokenUsage/updated":
                    last = (params.get("tokenUsage") or {}).get("last") or {}
                    self.timing.input_tokens = last.get("inputTokens", self.timing.input_tokens)
                    self.timing.output_tokens = last.get("outputTokens", self.timing.output_tokens)
                elif method == "error" and not params.get("willRetry"):
                    raise ProviderError(codex_error("Codex error", params.get("error") or {}, self.model))
                elif method == "error":
                    # Codex calls the model again. What it had recorded stays;
                    # the message that broke off is written from its start.
                    # The brain runs only what goes beyond the lines that
                    # already ran, and stops if they differ (stream_guard).
                    attempt += 1
                    reply, item = reply[:settled], None
                    if reply:
                        yield Delta(reply, 0, attempt)
                elif method == "turn/completed":
                    t = params.get("turn") or {}
                    if t.get("status") == "failed":
                        raise ProviderError(codex_error("Codex turn failed", t.get("error") or {}, self.model))
                    finished = t.get("status") != "interrupted"
                    break
        except TimeoutError as exc:
            raise ProviderError(f"the Codex turn took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            if finished:
                thread.turns += 1
                self._thread, self._thread_for = thread, instructions
            else:
                # Cut off (Esc twice, a new request, an error). A message sent
                # now would join the turn that is still running, so this
                # conversation is over; the next turn opens another.
                _drop_thread(thread)
                self._interrupt(client, thread.id, turn_id)
            self.timing.mark_done()

    @staticmethod
    def _interrupt(client: CodexClient, thread_id: str, turn_id: str) -> None:
        """Stop Codex too. Fire and forget, so cancellation is never held up."""
        if not turn_id or client.closed:
            return
        try:
            task = asyncio.ensure_future(
                client.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5)
            )
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        except RuntimeError:
            pass  # the event loop is already shutting down

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        for again in (True, False):
            lines = self._stream_tool(messages, images) if self.lines == "tool" else self._stream_text(messages, images)
            try:
                async with aclosing(lines):
                    async for delta in lines:
                        yield delta
                return
            except FrozenError:
                # Only thread/start and turn/start raise it, so nothing was
                # accepted or passed on yet: once more, with a new Codex.
                if not again:
                    raise

    # ------------------------------------------------------------- tool mode
    async def _stream_tool(self, messages: list[Message], images: Sequence[Frame]) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        client = await self._client()
        instructions, items = build_input(messages, images)
        started = await client.request("thread/start", self._thread_params(instructions))
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        queue = client.subscribe(thread_id)
        turn_id = ""
        finished = False
        sent_lines = 0
        text: list[str] = []
        # Each tool call runs once: Codex can deliver a call again (the same
        # callId), also after a retry (an `error` with willRetry), which
        # continues the reply rather than writing it again. The lines go out
        # as Deltas at their offset in the reply, so the brain passes on only
        # what did not already run (brain/stream_guard.py).
        calls_seen: set[str] = set()
        attempt = 0
        attempt_len = 0
        try:
            turn_params: dict[str, Any] = {"threadId": thread_id, "input": items}
            if effort := self._effort_now():
                turn_params["effort"] = effort
            turn = await client.request("turn/start", turn_params)
            turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
            self.timing.mark_headers()
            # A deadline per read, never around the yields below: those would
            # make it cancel the brain's own task. asyncio.timeout, not
            # wait_for: on Python 3.11, wait_for drops a cancel that lands as
            # the message arrives, and the brain then waits forever for a
            # turn it cancelled (an early done during the Codex turn).
            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                if deadline - asyncio.get_running_loop().time() <= 0:
                    raise TimeoutError
                async with asyncio.timeout_at(deadline):
                    msg = await queue.get()
                if msg is None:
                    raise ProviderError(
                        "the Codex CLI stopped mid-turn"
                        + (f": {client.t.stderr_tail()}" if client.t.stderr_tail() else "")
                    )
                method = msg.get("method")
                params = msg.get("params") or {}
                if "id" in msg:  # a request from Codex
                    if method == "item/tool/call" and params.get("tool") == TOOL_NAME and not params.get("namespace"):
                        call = str(params.get("callId") or "")
                        lines = split_lines(params.get("arguments"))
                        repeat = bool(call) and call in calls_seen
                        calls_seen.add(call)
                        if repeat:
                            lines = []  # already queued: answer again, run nothing
                        await client.reply(
                            msg,
                            {
                                "success": True,
                                "contentItems": [
                                    {
                                        "type": "inputText",
                                        "text": f"Freefall received {len(lines)} line(s). Each one goes through its safety "
                                        "gate; you will see the result in the next screenshot. End your turn now.",
                                    }
                                ],
                            },
                        )
                        for line in lines:
                            self.timing.mark_token()
                            sent_lines += 1
                            yield Delta(line + "\n", attempt_len, attempt)
                            attempt_len += len(line) + 1
                        continue
                    await self._deny(client, msg)
                    raise ProviderError(
                        f"Codex asked for {method or 'a tool'}, which Freefall does not allow; the step was stopped"
                    )
                if method == "item/started":
                    kind = (params.get("item") or {}).get("type")
                    tool = (params.get("item") or {}).get("tool")
                    if kind not in ALLOWED_ITEMS or (kind == "dynamicToolCall" and tool != TOOL_NAME):
                        raise ProviderError(
                            f"Codex started a {kind} step, which Freefall does not allow; the step was stopped"
                        )
                elif method == "item/agentMessage/delta":
                    text.append(str(params.get("delta") or ""))
                elif method == "thread/tokenUsage/updated":
                    last = (params.get("tokenUsage") or {}).get("last") or {}
                    self.timing.input_tokens = last.get("inputTokens", self.timing.input_tokens)
                    self.timing.output_tokens = last.get("outputTokens", self.timing.output_tokens)
                elif method == "error" and not params.get("willRetry"):
                    err = params.get("error") or {}
                    raise ProviderError(codex_error("Codex error", err, self.model))
                elif method == "error":
                    # Codex retries the request but continues the reply: a
                    # tool call it finished was saved before it ran, so the
                    # retry does not write those lines again. Only the failed
                    # attempt's chat text is dropped. The lines already sent
                    # keep their place (attempt and offset unchanged), so a
                    # deliberate second "press tab" still runs; a call
                    # delivered twice is caught by its callId above.
                    text = []
                elif method == "turn/completed":
                    finished = True
                    t = params.get("turn") or {}
                    if t.get("status") == "failed":
                        err = t.get("error") or {}
                        raise ProviderError(codex_error("Codex turn failed", err, self.model))
                    break
            if not sent_lines and "".join(text).strip():
                # The model wrote its lines as chat text: the parser and the
                # safety gate decide what they are, as for any text provider.
                self.timing.mark_token()
                yield "".join(text).strip() + "\n"
        except TimeoutError as exc:
            raise ProviderError(f"the Codex turn took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            client.unsubscribe(thread_id)
            if not finished:  # stopped: Esc twice, a new utterance, an error
                self._interrupt(client, thread_id, turn_id)
            self.timing.mark_done()

    @staticmethod
    async def _deny(client: CodexClient, msg: dict) -> None:
        method = msg.get("method")
        if method in _V2_APPROVALS:
            await client.reply(msg, {"decision": "cancel"})
        elif method in _V1_APPROVALS:
            await client.reply(msg, {"decision": "abort"})
        else:
            await client.reply(msg, error={"code": -32601, "message": "not supported by Freefall"})


def create(model: str, config: Any) -> ChatGPTProvider:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".freefall").expanduser()
    return ChatGPTProvider(
        model,
        codex_bin=find_codex(config),
        workdir=str(data_dir / "chatgpt-workdir"),
        effort=getattr(config, "codex_effort", "low"),
        lines=getattr(config, "codex_lines", "text"),
        speed=getattr(config, "codex_speed", "standard"),
    )
