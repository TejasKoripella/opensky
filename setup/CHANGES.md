# What is new since Freefall 0.3.1

**Faster**
- One model call can plan many screens. Freefall finds each button by its name and waits for it. `plan_ahead`
- It thinks about the first step while you are still asking, and does it when you finish. `guess_first`
- On Windows, an app or website you name first opens while you are still talking.
- On Windows, pressing the same thing many times is done on this computer, without asking the model each time.
- On Windows, longer text is pasted instead of typed.
- On Windows, speech can run on an NVIDIA card and the screen is read straight from the graphics system.
- A task that worked starts again without asking the model. `freefall plans` lists them, `freefall plans --clear` forgets them. They are kept on this computer with the words you asked in; what is typed into fields is left out. `remember_plans`
- With your ChatGPT plan: one call per answer instead of two, and the steps run while the answer still comes in.

**More reliable**
- It looks at the screen once more before it says a planned task is done. `check_done`
- It turns a switch on or off instead of just pressing it, so one that is already right stays as it is.
- Filling in a one-line field replaces the old text.
- It can repeat a press, press until something appears, and close a popup if one shows up.
- It waits until a press has had its effect before it goes on, and notices when typed text did not arrive.
- On Windows it can read words off the screen in apps that do not name their buttons.
- If a button is missing or two have the same name, it does not guess. It looks again.

**New**
- Call mode on a Mac: turn it on in the panel and just talk. It listens all the time, says so at the top of the screen, and ignores what is not meant for it. Speech to text and that choice happen on the Mac; only requests go to your model, as text. It stays on until you turn it off. It can guess wrong, so Settings > Voice can make it wait for "Skydive"; Macs without Apple Intelligence always need that word.
- On a Mac, Freefall shows in the Dock, with a new icon. A cloud with its status always hangs at the top of the screen, with a Stop button while it works or listens; it moves aside when Freefall has to click under it.
- On a Mac, Freefall has its own cursor: black with a white edge and a blue glow. It moves only to act and fades out when idle; it no longer follows yours. Settings > General > Follow my cursor when idle brings the old way back.
- Live works while push to talk stays on this Mac. It asks before it sends your voice, and says so when it needs an API key.
- Setup on a Mac fetches Python 3.13 when only a newer one is there, so speech on the Mac works.
- A panel for Windows: type, or hold Ctrl+Win and talk.
- GPT-6.1 Terra through Codex, now also on Windows.
- Gemini 4 Hydrogen through your own Antigravity, at its lowest thinking level. `provider = "antigravity:"`
- `freefall antigravity connect` adds Freefall to the Antigravity app. It asks before it changes the file.

# What it costs you

- While `guess_first` is on, your words so far and a picture of the screen are sent **before you finish asking**. That is one or two short extra model calls per request. Not with Antigravity.
- While `check_done` is on, each planned task ends with one extra look: one more model call.
- `codex_speed = "fast"` uses up your ChatGPT plan faster. It is off.

# How fast

These are results of simulations, not of a real computer with a real plan.

- **First action:** 0.03 s after you let go of the talk keys when the model has worked out the first step in time (13 of 15 requests). When it has not, you wait for its answer: 0.35 to 4 s. An app you name first usually opens before you finish talking. (Windows only.)
- **Tasks:** 99 of 100 pretend tasks right, on ones it was not tuned on. The pretend apps are slow, lose keys and show popups. This tests Freefall, not how clever the model is: expect more misses in real use.
- **A new 10-step task:** about 5 s, with about 2.4 s of that waiting for Terra. **One it has done before:** about 2.5 s.
- **Clicking the same thing again and again on Windows:** about 3,300 to 3,600 clicks a minute, 1,200 of 1,200 right. Other clicks: about 400 a minute.

# Not tested yet

- A real ChatGPT plan and real apps have had only a first try, on one Mac. A Google plan has not been tried.
- Nothing has run on a real Windows PC. Only parts were tried, in a Windows stand-in (Wine).
- The Mac app has been built and tried on one Mac only.
- Speech on a graphics card and the fast screen capture have never run on a real card.
- The setup scripts have not been run from start to finish.
- Antigravity was tested against a stand-in for its program, written from Google's documentation. The real list of models may look different.

Tests: the whole suite passed on the combined version (about 7,700 tests; 55 were skipped, most of them because they need Windows or a Mac). A few small fixes came after it, and the tests for those parts passed again.

If other people will use this with their own ChatGPT or Google plans, check those companies' terms first.

Speech on an NVIDIA card uses NVIDIA's own libraries. Setup downloads them from the Python package index under NVIDIA's license; they are not part of this download.
