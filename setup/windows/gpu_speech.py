"""Setup.ps1 runs this when an NVIDIA card answers: it adds the parts that let
speech run on the card (src/freefall/audio/gpu.py). They are installed into a
new folder, tried there, and only then moved into place, so a stopped download
or a card that does not work leaves everything as it was."""

from __future__ import annotations

import hashlib
import importlib.metadata
import shutil
import subprocess
import sys
from pathlib import Path

from freefall.audio import gpu, local_speech

LIST = Path(__file__).with_name("gpu-speech.txt")
ROOM = 8 * 10**9  # download, unpacked parts and the model, side by side


def marker() -> str:
    pins = hashlib.sha256(LIST.read_bytes()).hexdigest()
    return f"{importlib.metadata.version('onnxruntime')}\n{pins}\n"


def add_parts() -> str | None:
    """Why the parts were not added, or None."""
    target = gpu.folder()
    if (target / gpu.READY).is_file() and (target / gpu.READY).read_text("utf-8") == marker():
        return None
    if shutil.disk_usage(sys.prefix).free < ROOM:
        return "it needs 8 GB of free disk space"
    fresh = target.with_name("gpu-speech.new")
    shutil.rmtree(fresh, ignore_errors=True)
    try:
        pip = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-deps", "--require-hashes"]
        if subprocess.run([*pip, "--only-binary", ":all:", "--target", str(fresh), "-r", str(LIST)]).returncode:
            return "its parts could not be installed; pip's message is above"
        code = "import sys, pathlib; from freefall.audio import gpu; gpu.check(pathlib.Path(sys.argv[1]))"
        tried = subprocess.run([sys.executable, "-c", code, str(fresh)], capture_output=True, text=True, timeout=300)
        if tried.returncode:
            return (tried.stderr.strip().splitlines() or ["the card did not answer"])[-1]
        (fresh / gpu.READY).write_text(marker(), "utf-8")
        if target.exists():
            (target / gpu.READY).unlink(missing_ok=True)  # half removed must not count as there
            shutil.rmtree(target)
        fresh.rename(target)
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def main() -> int:
    why = add_parts()
    if why is None:
        print("     the card works; now its speech model (1.4 GB)", flush=True)
        try:
            local_speech.install("parakeet:v3-gpu")
        except local_speech.LocalSpeechError as exc:
            why = str(exc)
    if why:
        print(f"     Speech stays on the processor: {why}")
        return 1
    print("     Speech can run on the graphics card. See the difference:  freefall speech-model test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
