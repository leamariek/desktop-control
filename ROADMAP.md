# Roadmap

What works, and what has to be true before the next part counts as done. No dates.

## Today

| Part | State |
| --- | --- |
| **Ink** | All forms, light and dark, at 1x and 2x. Approved pictures in `tests/design/` hold the look. At rest it used 0.1 % of one processor core on Linux |
| **Engine** | Sees the screen, clicks, types, scrolls and drags, and waits while you use the mouse. A request is kept when you take over. Stop was measured in the middle of typing and dragging: the last input came at most 6 ms after it on Linux and 4 ms on Windows |
| **Linux, X11** | Works with Claude, Codex and Grok. Saying a name switches, also in the middle of a task. The controls are read side by side, in less than half the earlier time in LibreOffice |
| **Windows** | Claude, Codex and Grok each did three tasks in real programs: write a mail in Gmail and ask once before sending, rename a file in Explorer, add a sum in a German Excel and save. Claude and Codex took 7 to 9 seconds each, Grok 15 to 24. No needless question. A second screen, a touchpad and windows that run as administrator are built in and not yet tried on Windows itself |
| **Voice** | Codex turns speech into words on a ChatGPT plan. The first words came 1.5 to 3.7 seconds after speech began. A dropped line opens again by itself. Tested on Linux with synthetic speech only |
| **Install** | One command to install and one to remove, on both. Removing is tested on Linux only |
| **Real tasks** | Finding why a margin fell (Claude), adding a forecast to a sheet (Codex) and answering a mail (Grok), each done live on Linux. Grok's ran into a long wait at xAI in one of two tries |
| **Suite** | 30 tasks on Linux in a browser, an editor, a file manager and LibreOffice, checked by reading the files and pages afterwards. Codex passed 26, two versions ago |

## Next

| Step | Done when |
| --- | --- |
| 1. Windows | A second screen is tried, and voice works day to day with a real microphone |
| 2. Phone | A request sent from a phone is done on the computer, and its question before sending is answered on the phone. Today: a local door for another program on the same computer (`desktop_control/door.py`), closed by default. What carries it to a phone is not built |
| 3. Everyday use | Someone has used it for a week without being held up by it |
| 4. All three AIs | Suite results for Claude, Codex and Grok stand here for the same version |
| 5. Voice | The first words show within a second, and the first action starts within 1.5 seconds of the last word |
| 6. Wayland | The suite passes on GNOME, and every difference to X11 is listed |
| 7. Release | One download, one command back |

## Python or Rust

It stays in Python for now. Measured on one machine: the first answer of the AI takes 1.5 to 2 seconds, a screenshot 0.08 seconds. Reading the controls took 1.5 seconds on Linux, 83 % of it waiting for the other applications, and asking them side by side more than halved it. A rewrite would not shorten any of it noticeably. On Windows the system calls are reached directly from Python and are fast enough. Rust is an option for Wayland and for a single file to download. That is decided with steps 6 and 7.

## Earlier preview

[0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8) is the command bar that came before the ink, for Windows and Linux. Its code is no longer on `main`; [its guide](https://github.com/leamariek/desktop-control/blob/v0.2.0.dev8/README.md) explains it.

## How a release is made

1. **Source:** changes go to `main`. The version lives in `pyproject.toml`, and an annotated tag marks the tested commit.
2. **Build:** in a clean checkout, `python -m pip install -r tools/build-requirements.txt`, then `python tools/build.py`. It refuses files that are not meant for a release.
3. **Check:** unpack the source archive on a clean X11 desktop, run `./install`, ask for one thing, then run `./install --remove`.
4. **Publish:** wheel, source archive and manifest go out together. A published version is never replaced.
