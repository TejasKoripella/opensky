# Working on OpenSky as a coding agent

Tests also run in .github/workflows/ci.yml on push and pull request to main. Several agents often work here at once, so what one wastes, the others wait for.

## Tests

- Mac app: `app/scripts/test.sh`. About 780 tests take about 10 seconds once built. With a `.venv` in the checkout nine more run, which start the real brain and read your `~/.config/freefall/config.toml`: if only `BrainProcessTests` fails, check that file first. If a run lasts minutes, a test hangs: find it (it says `started` but never `passed` or `failed`) instead of waiting or starting a second run.
- While you work, run one suite: `app/scripts/test.sh --filter 'WakeWordTests|HandsFreeEarTests'`. The filter also matches target names, so `ClientTests` runs all of `FreefallClientTests`.
- Run everything once, before you open the pull request.
- Python: `make test-python` (about 4 seconds).
- After stopping a run by hand, check that its helper is gone: `pgrep -fl swiftpm-testing-helper`. Only kill one whose path is your own checkout.

## Builds

- Use one checkout and switch branches in it. The first build in a new worktree costs about 140 CPU seconds and 440 MB; after a branch switch it costs a few seconds.
- Do not build `main` in a second worktree to learn whether a failure is old. Look at the test, or stash your change and rerun that one test.
- For a quick look use the debug build (`make app-debug`). A release build (`make app`) is for the version you will use.
- One Swift build at a time in a checkout: SwiftPM locks `.build`, and a second one only waits.
- Remove a worktree when its branch is merged: `git worktree remove <path>`.

## Measuring

- Other agents' builds distort wall-clock times. Compare CPU time or instructions, run old and new alternately, and repeat.
- State whether a number comes from a debug or a release build.
