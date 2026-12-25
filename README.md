# OpenSky

A voice and screen agent for Mac and Windows. You ask, it clicks and types.

**OpenSky is an unofficial, modified version of [Freefall](https://github.com/walidboulanouar/freefall) 0.3.1** by Walid Boulanouar and the Freefall contributors. It is not affiliated with or endorsed by them. The app, commands and settings folder are still named "Freefall" for now. For the official app and downloads, go to the original project.

> **Early and experimental.** The Mac app has been built and tried on only one Mac, and nothing has run on a real Windows PC yet. See [what has not been tested](setup/CHANGES.md#not-tested-yet). Start with a dry run.

## Install

There are no ready-made downloads. Get the code with **Code > Download ZIP** or `git clone https://github.com/TejasKoripella/opensky.git`, then follow the guide for your computer:

| Computer | Guide | Setup file |
|---|---|---|
| Mac: Apple chip, macOS 14 or newer | [INSTALL-MAC.md](INSTALL-MAC.md) | `Setup.command` |
| Windows (64-bit) | [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md) | `Setup.cmd` |

## What is different from Freefall

It plans several screens in one model call, starts on the first step while you are still talking, remembers tasks that worked, and adds a Windows panel plus ChatGPT-plan and Antigravity support. The full list is in [setup/CHANGES.md](setup/CHANGES.md).

## Before you use it

This program sees your screen and can control your mouse and keyboard.

- Pictures of your screen go to the model provider you choose. With `guess_first` on, a picture and your words so far are sent before you finish asking.
- It is built to ask before it sends, deletes, buys or signs in. Pressing **Esc twice** stops it.
- Keep it away from email, banking and anything you cannot undo until you trust it.

Details are in [SECURITY.md](SECURITY.md). Never put API keys in the code; `.env.example` lists the variables to use.

## Where things are

| Folder | What it holds |
|---|---|
| `src/freefall` | Shared Python code for Mac and Windows |
| `app` | The Mac app (Swift) and its tests |
| `setup/mac`, `setup/windows` | Settings and setup for each system |
| `scripts` | Build, benchmark and release tools |

## Contributing

Anyone can help. Start with [CONTRIBUTING.md](CONTRIBUTING.md). Trying it on a real Mac or Windows PC and reporting what happens is especially useful.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Freefall contributors.
