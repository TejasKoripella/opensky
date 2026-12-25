# Contributing to OpenSky

Bug reports, test results, fixes and ideas are all welcome.

## Report a problem

Open an issue with your system (macOS or Windows version), what you asked for, what happened, and any error message. Remove API keys, personal details and private screenshots first; everything in an issue is public.

Found a security problem? Do not open an issue. Follow [SECURITY.md](SECURITY.md).

## Change the code

1. Fork this repository and make a branch.
2. Make one focused change. For anything large, open an issue first.
3. Test it on the system it affects, starting with a dry run.
4. Open a pull request that says what changed, why, and how you tested it.

The maintainer reviews and merges every pull request.

## Set up

Follow [INSTALL-MAC.md](INSTALL-MAC.md) or [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md). On a Mac, `make test-swift` runs the Mac app's tests and `make test-python` the Python ones; `make test` runs both. `make ci` does not work here: it needs parts that are not in this repository. Coding agents: read [AGENTS.md](AGENTS.md).

## Rules

- Never commit API keys, passwords, `.env` files, logs, `runs/` or real screenshots. Use made-up values in tests.
- Do not weaken a safety check (asking before sends, deletes, purchases and sign-ins; Esc twice; hiding passwords) without discussing it in an issue first.
- Code in `src/freefall` runs on both Mac and Windows. Say in your pull request which one you tried.
- Contributions are under the [MIT License](LICENSE).
