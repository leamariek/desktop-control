# Roadmap

What works, and what has to be true before the next part counts as done. No dates.

## Today

| Part | State |
| --- | --- |
| **Ink** | All forms, light and dark, at 1x and 2x. Approved pictures in `tests/design/` hold the look. At rest it uses 0.1 % of one processor core |
| **Engine** | Runs on X11: sees the screen, clicks, types, scrolls, drags, stops, and waits while you use the mouse |
| **Claude and Codex** | Both work live on their own subscription. Saying a name switches, also in the middle of a task |
| **Grok** | Works live on its own subscription. It answered one of two test requests and ran into a timeout on the other |
| **Voice** | Codex turns speech into words on a ChatGPT plan. Tested with synthetic speech only |
| **Install** | `./install` and `./install --remove`, tested in an empty home folder on a private X11 desktop |
| **Suite** | 30 tasks in a browser, an editor, a file manager and LibreOffice, checked by reading the files and pages afterwards. First full run with Codex: 23 passed. Five of the seven failures were needless questions from the app. They are fixed and pass one by one; the next full run is not counted yet |

## Next

| Step | Done when |
| --- | --- |
| 1. Everyday use | It has run in someone's own X11 session for a week, and harmless clicks no longer lead to a question |
| 2. All three AIs | Full suite results for Claude, Codex and Grok stand here, and Grok's first action takes under 5 seconds |
| 3. Voice | Tested with real microphones, the first action starts within 1.5 seconds, and speaking again changes course |
| 4. Speed | Controls are read in parallel (today 1.5 seconds on a full screen), and the median time to the first action is published with the method |
| 5. Wayland | The suite passes on GNOME, and every difference to X11 is listed |
| 6. Windows | The suite passes on native Windows |
| 7. Release | One install on a clean machine, one command back |

## Python or Rust

It stays in Python for now. Measured on one machine: the first answer of the AI takes 1.5 to 2 seconds, a screenshot 0.08 seconds. Reading the controls takes 1.5 seconds, and 83 % of that is waiting for the other applications. A rewrite would not shorten any of it noticeably. Rust is an option for the parts that see and click on Wayland and Windows, and for a single file to download. That is decided with step 5.

## Earlier preview

[0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8) is the command bar that came before the ink, for Windows and Linux. Its code is no longer on `main`; [its guide](https://github.com/leamariek/desktop-control/blob/v0.2.0.dev8/README.md) explains it.

## How a release is made

1. **Source:** changes go to `main`. The version lives in `pyproject.toml`, and an annotated tag marks the tested commit.
2. **Build:** in a clean checkout, `python -m pip install -r tools/build-requirements.txt`, then `python tools/build.py`. It refuses files that are not meant for a release.
3. **Check:** unpack the source archive on a clean X11 desktop, run `./install`, ask for one thing, then run `./install --remove`.
4. **Publish:** wheel, source archive and manifest go out together. A published version is never replaced.
