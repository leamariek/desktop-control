# Roadmap

What works, and what has to be true before the next part counts as done. No dates.

## Today

| Part | State |
| --- | --- |
| **Ink** | All forms, light and dark, at 1x and 2x. Approved pictures in `tests/design/` hold the look. At rest it used 0.1 % of one processor core on Linux |
| **Engine** | Sees the screen, clicks, types, scrolls, drags, stops, and waits while you use the mouse |
| **Linux, X11** | Works with Claude, Codex and Grok. Saying a name switches, also in the middle of a task |
| **Windows** | First version. Claude and Codex wrote and sent a reply in a test page in 17 seconds, Grok in 33. Reading the controls takes 0.1 seconds, against 1.5 on Linux |
| **Voice** | Codex turns speech into words on a ChatGPT plan. Tested on Linux with synthetic speech only |
| **Install** | One command to install and one to remove, on both. Removing is tested on Linux only |
| **Suite** | 30 tasks in a browser, an editor, a file manager and LibreOffice, on Linux, checked by reading the files and pages afterwards. Codex: 26 passed. Claude and Grok have no full run on this version yet |

## Next

| Step | Done when |
| --- | --- |
| 1. Windows | The suite passes on Windows, with Stop, a second screen and Microsoft Office checked |
| 2. Sending | It asks exactly once before it sends, in every application of the suite, and never sends without asking |
| 3. Everyday use | Someone has used it for a week, and harmless clicks no longer lead to a question |
| 4. All three AIs | Full suite results for Claude, Codex and Grok stand here, and Grok's first action takes under 5 seconds |
| 5. Voice | Tested with real microphones, the first action starts within 1.5 seconds, and speaking again changes course |
| 6. Speed | Controls are read in parallel on Linux, and the median time to the first action is published with the method |
| 7. Wayland | The suite passes on GNOME, and every difference to X11 is listed |
| 8. Release | One download, one command back |

## Python or Rust

It stays in Python for now. Measured on one machine: the first answer of the AI takes 1.5 to 2 seconds, a screenshot 0.08 seconds. Reading the controls takes 1.5 seconds, and 83 % of that is waiting for the other applications. A rewrite would not shorten any of it noticeably. On Windows the system calls are reached directly from Python and are fast enough. Rust is an option for Wayland and for a single file to download. That is decided with steps 7 and 8.

## Earlier preview

[0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8) is the command bar that came before the ink, for Windows and Linux. Its code is no longer on `main`; [its guide](https://github.com/leamariek/desktop-control/blob/v0.2.0.dev8/README.md) explains it.

## How a release is made

1. **Source:** changes go to `main`. The version lives in `pyproject.toml`, and an annotated tag marks the tested commit.
2. **Build:** in a clean checkout, `python -m pip install -r tools/build-requirements.txt`, then `python tools/build.py`. It refuses files that are not meant for a release.
3. **Check:** unpack the source archive on a clean X11 desktop, run `./install`, ask for one thing, then run `./install --remove`.
4. **Publish:** wheel, source archive and manifest go out together. A published version is never replaced.
