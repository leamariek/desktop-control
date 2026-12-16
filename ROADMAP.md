# Roadmap

Where Desktop Control stands and what comes next. Each step closes on evidence from real applications, not on a date.

## Today

| Part | State |
| --- | --- |
| **Ink** | Every form, light and dark, at 1x and 2x. Approved pictures hold the look |
| **Engine** | Runs on X11 with a Claude subscription: sees the screen, clicks, types, scrolls, drags, stops, and makes way when you take the mouse |
| **Together** | Ask for something and Claude does it through the ink, live: `playground/run claude` |
| **Suite** | 30 tasks in a browser, an editor, a file manager and LibreOffice. Each result is read back from files and pages, never from the AI |
| **Playground** | The ink on a private Linux desktop, for anyone to try |

## Next

| Step | Done when |
| --- | --- |
| 1. Everyday use | It runs in your own X11 session, installs with one command, and the old command bar is gone |
| 2. Codex and Grok | The same suite runs with each of them on its own subscription, and saying a name switches between them |
| 3. Voice | You speak, the first action starts within 1.5 seconds, and speaking again changes course |
| 4. Speed | Median time to the first action is measured and published, with the method |
| 5. Wayland | The suite passes on GNOME, and every difference to X11 is listed |
| 6. Windows | The suite passes on native Windows |
| 7. Release | One install on a clean machine, one command back |

## Earlier preview

[0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8) is the command bar that came before the ink, for Windows and Linux. Its code is still in `desktop_control/` and goes once step 1 is done. `Start.cmd` and `start.sh` open an installed copy; [its guide](https://github.com/leamariek/desktop-control/blob/v0.2.0.dev8/README.md) explains the rest.

## How a release is made

1. **Source:** changes go to `main`. The version lives in `pyproject.toml`, and an annotated tag marks the tested commit.
2. **Build:** in a clean checkout, `python -m pip install -r tools/build-requirements.txt`, then `python tools/build.py`. It refuses files that are not meant for a release.
3. **Check:** install the result and run `tools/check_install.py` from outside the checkout.
4. **Publish:** wheel, source archive and manifest go out together. A published version is never replaced.
