# desktop-control

A small, local command bar for Windows and Linux. Type or dictate a request, choose a window when prompted, and review the target before anything changes.

Try **Highlight the Settings tab**, then **Open it**. The bar keeps that target for 30 seconds. Confirm the action to select the tab. Press Esc in the bar to disconnect.

## Try a correction

Choose a disposable window that exposes an empty Note field and tabs for Settings and Preview. The bar uses accessible names, so substitute the names in your app.

1. Ask **Where do I write the note?** The bar finds the field without changing it.
2. Enter **Put "Tulips" there, then open Settings.** Check the destination and confirm the text. After exact readback, the bar presents the tab for a separate review.
3. Before confirming, enter **Actually, open Preview instead.** The old review is canceled. Confirm Preview.

You can also start with **Type in Note: "Tulips" then open Settings** or **Open the Settings tab and scroll down**. Use quotes around text containing instructions. Ambiguous unquoted sequences ask for clarification.

For a second window, try **In Garden notes, type in Note: "Tulips" then in Presentation, open Preview**. Use exact window titles. After the first edit is verified, choose Continue to inspect the next window. The destination supports only reviewed tab selection or scrolling. No text transfers between windows. Esc cancels the switch.

Stop during the second review to pause. Within two minutes choose the same window, type **Resume**, then review again. The local checkpoint holds only a fingerprint of the target, a direction and an expiration time. Resuming consumes it even if the check fails. It cannot repeat a write. If you interrupt an action in flight, inspect the application before retrying.

## Get started

Use Python 3.11 or newer with a graphical desktop. Run these commands from the repository root.

### Use a verified candidate

For the installed tool, run `python tools/stage.py install <candidate-folder>` (use `py -3` on Windows or `python3` on Linux). Use a trusted build from this project. The checksums establish consistency with the local manifest, not a publisher signature. Add `--wheelhouse <folder>` to install dependencies offline. Add `--voice` for the optional local recognizer or, on Windows, `--wsl-voice <distribution> <linux-python>` for a local WSL worker. Linux can use `--qt-libs <folder>` for the listed client libraries when unavailable system-wide. Choose these options on first install of each commit.

Open **Start.cmd** on Windows or run **./start.sh** on Linux. Both launch the selected installed wheel. The launcher stores a per-user pointer and isolated installations in the platform's local application data folder. `python tools/stage.py status` prints build information. `python tools/stage.py rollback` verifies the previous installation and selects it after the running version has closed. The installer does not replace existing shortcuts, register login tasks or start microphone capture.

The following installation commands are for running directly from a development checkout.

### Windows

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m desktop_control
```

### Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m desktop_control
```

Linux window control uses the session accessibility bus. The system interpreter at `/usr/bin/python3` needs the `dbus` module. Debian and Ubuntu provide it through `python3-dbus`. Apps must expose their controls through AT-SPI. Some toolkits and compositors provide only partial access.

On a minimal Ubuntu desktop or WSLg session, Qt's XCB plugin may also require `libxcb-icccm4`, `libxcb-image0`, `libxcb-keysyms1`, `libxcb-render-util0`, `libxcb-util1`, and `libxcb-xinerama0`. Qt live speech uses `libpulse-mainloop-glib0`. If the window fails to open, check the plugin's shared libraries first.

## Explore a window

Choose one window. **What can I do here?** refreshes its available controls. Select a row, use Tab and Enter, or say **Show two**. The bar locates the control and asks you to review a separate command before changing it. Temporary numbers appear on supported single displays. Use **More controls** for the next page and **Clear marks** to dismiss. Targets are checked again before use.

**Where do I turn on dark mode?** finds the named checkbox if the selected app exposes it. Follow with **Turn it on** or **Turn it off**. The bar checks the original state and verifies the requested final state. This is limited to checkboxes named Dark mode, Show grid, Wrap text, Line numbers and Show ruler. It does not change unrelated settings.

Press **Ctrl+,** or right-click the command field and choose Settings. **Guidance only** disables desktop changes, including the optional manual pointer mode. You can also choose the summon key for the next launch, pause listening after 5, 10 or 20 seconds of silence, hide numbered labels, and use an opaque command bar. Preferences are local.

**Ctrl+G → Inspect screen** lets you select the bar or the primary display. Capture a frame or freeze a preview before searching for a short phrase. Only an unambiguous match on one line gets a pin. OCR matches are guidance only. Windows uses its installed OCR language when Tesseract is unavailable. Linux supports Tesseract with English data. Set `DESKTOP_CONTROL_TESSERACT` to a local executable or stage a trusted Linux x86-64 Tesseract 5 installation with `--ocr-prefix <prefix>`. Use a prefix containing the bin, lib and share directories.

**Watch this window** follows changes to eligible controls for up to a minute, without capturing screen pixels. It uses accessibility information and reports changes to the control list, layout or scroll position. Typing, starting a new command, dismissing the view or leaving the bar stops the watch. A list of controls cannot explain every change in a document.

**Guide me to the preferences** can suggest a Settings tab by its name. The built-in vocabulary works offline. To try additional semantic matches with an already installed local Ollama `nomic-embed-text:latest` model, set `DESKTOP_CONTROL_LOCAL_GUIDE=1`. Only an explicit **Guide me** or **Help me find** request that needs a fallback sends the question and up to 32 eligible control labels and roles to `127.0.0.1:11434`. Labels can contain private information. Enable this only with a trusted local service. No model is downloaded. A suggestion never authorizes an action.

## Try it in a disposable window

Select **Choose window** and pick an ordinary local app with an empty text field. The bar lists commands for the controls the app exposes. Use throwaway text while testing.

| Request | What happens |
| --- | --- |
| Control a window | Lists eligible open windows |
| Type in Note: garden plans | Fills an empty field named Note and reads back the value |
| Replace that with "blue irises" | Reviews a correction to the tool's most recent verified text in this window |
| Undo that | Reviews a one-step undo of the last verified text edit |
| Highlight the Settings tab | Locates a uniquely named tab and shows a marker on supported displays |
| Open it | Offers to select the tab you just identified |
| Click Next | Invokes a supported navigation button. Check the result in the app |
| Scroll down | Moves a scroll control and checks its position |

You can start with an action such as **Scroll down**. Pick the window from the menu that opens. Your request goes directly to review. If you know its exact title, try **Use Garden notes** or **In Garden notes, type in Note: Tulips**. Keep punctuation in the window title, including commas. A duplicate title opens a picker. A missing title never falls back to another app.

Press Enter on a visible review or click **Confirm**. Editing the command cancels the previous review. Press Esc to disconnect. You can also ask **Where is the Settings tab?** and then say or type **Do it**. This opens a review for the highlighted tab. You still confirm before selection. If the bar reports a requested action without verification, check the actual result before trying again.

Actions require confirmation. A review expires after 30 seconds. An idle selection expires after two minutes. Editing the request cancels pending work. Inspect the result before retrying an interrupted operation.

Replacement and undo require an unchanged field, window, position and exact text. The bar remembers its own last verified edit in memory for up to two minutes. Stop, disconnection or a new selection clears it. The tool cannot undo arbitrary edits, button actions or application side effects.

| Shortcut | Action |
| --- | --- |
| Ctrl+Space | Show the bar. Global on Windows if available, app-local on Linux |
| Ctrl+Shift+Space | Alternate Windows shortcut when available |
| Ctrl+Shift+W | Choose a window while the bar has focus |
| Ctrl+G | Open Desktop Guide |
| Ctrl+, | Open local settings |
| Ctrl+D | Dictate a request when local speech is configured |
| Ctrl+Shift+D | Start or mute a live local voice session |
| Esc | Stop the current operation in the bar or guide |
| Ctrl+Q | Quit from the bar |

On Windows, summon the bar from a different application and select **Use this window** within 30 seconds. The bar matches the previous process and window handle before inspecting its controls. If the window has changed or the shortcut is already in use, choose a window explicitly. Press the summon key again while the bar is idle to minimize it.

## Live voice

Choose a window, then click the microphone or press **Ctrl+Shift+D**. Wait for “Listening…” before speaking. Use **Ctrl+Shift+D** again or click the waveform to mute. Typing, losing focus, minimizing or pressing Esc also ends listening. The default silence timeout is ten seconds. The bar rejects continuous utterances longer than fifteen seconds.

The live session uses Qt's default 16 kHz mono input. Interim captions do not execute commands. The completed phrase can locate a control or open a review. Confirm changes by keyboard or button. Entering another phrase during review cancels the previous proposal. If an action was already in flight, check for partial changes before continuing.

Live voice requires the local model and Python speech packages below. It does not require FFmpeg. To use a separate interpreter set `DESKTOP_CONTROL_SPEECH_PYTHON` to its absolute executable path. On Windows an optional WSL worker runs the same packaged recognizer in an explicitly selected distribution. Set both `DESKTOP_CONTROL_WSL_DISTRO` and `DESKTOP_CONTROL_WSL_PYTHON` (absolute Linux interpreter path) before launch. This shares the microphone samples with that local distribution over a pipe. It uses its cached English model. With this option enabled, Ctrl+D also uses the WSL worker for one five-second clip. Its transcript stays in the field for review.

Run `python tools/stage.py status` to inspect the installed build. The `live_voice` section checks the configured worker, model files and Qt audio library. The `native_ffmpeg_speech` section describes the separate local FFmpeg path. Missing native FFmpeg dependencies do not disable a configured WSL worker. Diagnostics never open the microphone.

## Optional dictation

Install the `voice` extra with `python -m pip install ".[voice]"` in your virtual environment. Install FFmpeg and set `DESKTOP_CONTROL_SPEECH_MODEL` to the path of a local faster-whisper English model directory. The app can also use an existing cached faster-whisper-small.en model. It never downloads weights automatically.

For native Windows dictation without WSL, set `DESKTOP_CONTROL_MICROPHONE` to the exact DirectShow device name. On Linux, use a local PulseAudio or ALSA input. Run `python -m desktop_control --diagnose` to check prerequisites without recording. Dictation starts on request, captures up to five seconds and puts the transcript in the bar for review. Press Enter to continue.

## Control and privacy

The command parser runs locally. There is no hosted service, account, analytics, general shell command, or remote control endpoint. The app uses Windows UI Automation through Windows PowerShell or Linux AT-SPI through D-Bus. It checks control identity and eligibility before requesting an action. A successful click request does not establish the outcome in a different application.

Screen capture starts off. The guide can show the bar or an explicitly selected display. Preview frames remain in memory. The optional experimental `--native-input` mode permits one separately reviewed pointer action on a compatible local display. Keep this mode off for ordinary use. WSL and Wayland disable raw pointer input. Physical keyboard and mouse interference may leave partial changes.

Use only on trusted, reversible controls. Never target terminals, credentials, sensitive documents, payment flows or submission controls. Accessibility providers can mislabel controls. A target application may have side effects when text changes. Keep the destination visible and check each request.

## Testing

```sh
python -m unittest discover -s tests
```

The tests use synthetic inputs. Optional recognition tests skip when the local speech stack is missing. Run `python -m tools.check_native --trials 2` from a checkout in an interactive desktop session to exercise a separate disposable Qt window on Windows or GTK 3 window on Linux. This check restricts discovery to its own child process and reads the result back from the test application. Every second trial closes and recreates the bar after Stop and checks that Resume cannot replay a completed action. Standalone Linux desktops, different application toolkits and physical microphone setups need separate validation.

## Build and identify a candidate

Use a clean Git checkout and a dedicated Python environment with the versions in `tools/build-requirements.txt`. Run `python tools/build.py`. The script checks the file list, exports the commit and builds an offline wheel. It places the wheel, source ZIP and SHA-256 manifest in a versioned folder under `dist/`. Repeating a build of the same commit checks the bytes against the existing candidate. The script never publishes.

Install the wheel into a test environment, leave the checkout, and run `python -m desktop_control --diagnose`. Compare the version, imported location and commit with the manifest. An unstamped local install or direct source run reports development status. The instance lock PID is a hint. If another build owns the lock, finish pending work and quit it before switching versions.

Use the installed Python with `python -I path/to/tools/check_install.py path/to/candidate` to verify the manifest, installed files, command line, offscreen GUI, single-instance behavior and shutdown. Use `python -m tools.check_native --speech --trials 2` from a checkout to test the voice workflow with FFmpeg-generated English phrases. This uses the local recognizer and replaces microphone access with a synthetic audio source. See the [roadmap](ROADMAP.md) for release criteria.
