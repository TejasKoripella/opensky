# Install on a Mac

OpenSky still calls itself Freefall inside, so the app is named Freefall. "The Freefall folder" means the folder you downloaded.

For a Mac with an Apple chip and macOS 14 or newer.

## Install

Open **Terminal** and do these once:

1. `xcode-select --install` (Apple's tools that build the app)
2. Python 3.13: from python.org, or `brew install python@3.13`
3. Codex, which connects Freefall to your ChatGPT plan: `npm install -g @openai/codex` (needs Node.js), then `codex login`
4. Put this folder where it can stay, for example in your home folder. The app needs it to run.
5. Type `sh `, a space, drag **Setup.command** into the window, and press Return. It builds the app here and downloads the speech model (670 MB).
6. `open app/build/Freefall.app` from this folder (Setup prints the full line)

In Freefall, choose **Use ChatGPT**. The next page says what is sent and to whom.

## What macOS asks for

Allow these for **Freefall**, in System Settings > Privacy & Security:

| Permission | Why |
|---|---|
| Screen & System Audio Recording | To see the screen. Choose **Quit & Reopen** afterwards. |
| Accessibility | To click and type, to find buttons by name, to hide password fields, and to stop when you touch the mouse or press Esc twice. |
| Microphone | To hear you, only while you hold the talk keys. |
| Speech Recognition | Asked only if the speech model here fails. Apple's then does it on this Mac. |

If macOS asks about Input Monitoring, that is for noticing your own mouse and keys.

## First try

Start in **Dry-run**: it shows what it would do and touches nothing. Then switch to Background.

Hold **Control + Space**, say *open Notes and make a new note*, and let go. If Freefall shows other talk keys, use those. **Esc twice** stops it. Using your mouse or keyboard pauses it.

While you still talk, your words so far and a picture of the screen go to the model, so the first step is ready when you let go. To turn that off, set `guess_first = false` (see Settings below).

**Hands-free:** turn it on in the panel, then say "Skydive, open Notes". Or say "Skydive", wait for the sound, and ask. "Skydive, stop" stops it. It works with your ChatGPT plan. The microphone stays open while it is on, but your Mac does the listening and sends only your request, as text. Anyone in the room can use it, so turn it off when you do not need it.

**Live** (talk while it watches) is separate: it needs a Gemini or OpenAI API key, saved in Settings > Models. A ChatGPT plan does not cover it, and the company may charge for it. It sends your voice to that company, and asks you first.

Stay away from email, banking and anything you cannot undo until you trust it.

## Use Gemini 4 Hydrogen instead

This uses your Google plan, through your own Antigravity.

1. Install Antigravity's command line program from antigravity.google. Run `agy` once and sign in.
2. In Freefall: Settings > Models. Next to **Provider and model** pick **Antigravity**, type `hydrogen` in the box beside it, and press Return.
3. Freefall now names Google as the one that gets your screen. Read it and accept.

If your plan has no Hydrogen, the error lists the models it does have. To go back, pick **ChatGPT plan** in the same place. With Antigravity nothing is sent while you still talk, so the first step starts later.

## Update

1. Quit Freefall.
2. Replace the contents of this folder with the new version. Keep the folder's name and place.
3. Run Setup.command again, as in step 5 above.

Your settings stay. The app is signed the same way each time, so macOS should keep its permissions; if it asks again, allow them again. New settings are not added to your file: Setup lists them and says what each does.

In Settings > General, turn off **Check for updates once a day**. It offers the public version, which does not have these changes.

## Settings

`~/.config/freefall/config.toml`. Quit and open Freefall after a change.

- If ChatGPT says your plan does not have the model, set `provider = "chatgpt:default"`.
- `codex_speed = "fast"` answers sooner but uses up your ChatGPT plan faster.

If Setup stops with **operation not permitted**, macOS is holding back the files because they were downloaded. If you trust them, type `xattr -dr com.apple.quarantine`, a space, drag the Freefall folder into the window, press Return, and run Setup again.

If you move the folder, run Setup again.

If something does not work, run `.venv/bin/freefall doctor` in this folder. What changed, and what has not been tested: `setup/CHANGES.md`
