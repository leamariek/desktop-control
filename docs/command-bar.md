# The command bar, 0.2.0.dev8

A local command bar for Windows and Linux. Choose a window, ask where a control is, and review any change before it runs. Type or use an offline English speech model.

**[Download 0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8)** · [Supported workflows and limits](#what-works) · [Roadmap and engineering guidelines](../ROADMAP.md)

## Install the development preview

Use Python 3.11 or newer with a graphical desktop. Download the **three attached assets** from the release into the same folder. Keep the wheel and manifest beside the named ZIP, then extract the named ZIP to get the launchers and installer. GitHub's automatic source archives have different checksums.

Run the commands from the extracted `desktop-control` folder. Replace the example path with the folder containing the three original downloads.

| Platform | Install | Launch |
| --- | --- | --- |
| Windows | `py -3 tools/stage.py install "C:\Downloads\candidate"` | Open `Start.cmd` |
| Linux | `python3 tools/stage.py install "$HOME/Downloads/candidate"` | `bash start.sh` |

The installer creates an isolated environment and verifies it before switching builds. It installs Python dependencies from the package index by default. Use `--wheelhouse <folder>` for a local dependency cache. Add `--voice` for the optional recognizer or use the [Windows WSL option](#voice). Choose these options at first installation of each build.

Run `python tools/stage.py status` to see the selected commit, package path and speech setup. Substitute `py -3` or `python3` as appropriate. To return to a previous installation, quit the bar and run `python tools/stage.py rollback`. Existing shortcuts and login settings stay unchanged.

### Platform requirements

- **Windows** uses UI Automation through Windows PowerShell in a local console session. Global shortcuts depend on availability.
- **Linux** uses AT-SPI through the session accessibility bus. The system interpreter at `/usr/bin/python3` needs the `dbus` module, provided by `python3-dbus` on Ubuntu. Apps must expose accessible controls.
- On minimal Ubuntu or WSLg installations, Qt's XCB plugin may require `libxcb-icccm4`, `libxcb-image0`, `libxcb-keysyms1`, `libxcb-render-util0`, `libxcb-util1` and `libxcb-xinerama0`. Live voice may also require `libpulse-mainloop-glib0`. The installer accepts a local directory for these libraries via `--qt-libs`.

## First task

Try this in a disposable window. Substitute the names of controls that actually appear in your app.

1. Select **Choose window** and ask **What can I do here?** Select a row or say **Show two** to locate a control.
2. Ask **Where do I write the note?** If the app exposes an empty Note field, the bar identifies it.
3. Enter **Put "Tulips" there, then open Settings.** Confirm the text and destination. The bar reads back the value before offering the next action.
4. Enter **Actually, open Preview instead.** Check the new tab name and confirm. The verified write stays in place.

To stop, press **Esc** in the bar or use **Stop**. During the second review, stopping preserves a short-lived navigation checkpoint. Within two minutes, choose the same window and type **Resume**. Review the remaining navigation again. The checkpoint can be used once and cannot replay the write.

## What works

| Goal | Example | Behavior |
| --- | --- | --- |
| Select an app | `Use Garden notes` | Exact window title, including punctuation. Duplicate names open a picker. |
| Find a control | `Where is the Settings tab?` then `Open it` | Locates the tab and offers a review. |
| Inspect changes | `Watch this window` | Tracks eligible controls and layout changes for up to a minute without capturing pixels. Typing, focus loss or Stop ends the watch. |
| Write or revise | `Type in Note: "Tulips"`, then `Replace that with "Roses"` | The first write requires an empty field. Revision checks the original window, control and exact value. |
| Undo a write | `Undo that` | Reviews a one-step undo of the most recent verified text edit in this window. |
| Change a display setting | `Where do I turn on dark mode?` then `Turn it on` | Checks the current and requested states. Supported checkboxes are Dark mode, Show grid, Wrap text, Line numbers and Show ruler. |
| Navigate | `Open the Settings tab and scroll down` | Reviews each step separately. A button request such as `Click Next` may require visual verification. |
| Switch windows | `In Garden notes, type in Note: "Tulips" then in Presentation, open Preview` | After the first edit, select Continue to inspect the second window. Only tab selection or scrolling can follow. No text transfers between windows. |

Use quotes when literal text contains instructions. Reviews expire after 30 seconds. An idle selection and the last verified edit expire after two minutes. Stop or switching windows clears the edit history. Inspect the destination before retrying any interrupted or unverified action.

The current preview supports bounded commands and up to two steps. Control availability varies by app. It cannot reason about arbitrary desktop video or automatically recover an unverified action.

## Shortcuts

| Shortcut | Action |
| --- | --- |
| Ctrl+Space | Summon the bar or minimize it when idle. Global on Windows if available, app-local on Linux. |
| Ctrl+Shift+Space | Alternate Windows shortcut when available |
| Ctrl+Shift+W | Choose a window |
| Ctrl+G | Open Desktop Guide |
| Ctrl+, | Open settings |
| Ctrl+Shift+D | Start or mute live voice |
| Ctrl+D | Dictate one clip for transcript review |
| Esc | Stop the current operation in the bar or guide |
| Ctrl+Q | Quit from the bar |

On Windows, summon the bar from another app and select **Use this window** within 30 seconds. The bar checks the process and window handle before inspection. If the shortcut is in use, choose an available key in Settings and restart.

## Voice

Choose a window and click the microphone. Wait for **Listening**. Interim captions never execute actions. A completed phrase can locate a control or open a review. Use Enter or Confirm to approve changes. Speaking again during review replaces the proposal. Typing, focus loss, minimizing or Esc ends live voice.

Live voice uses Qt's default 16 kHz mono input. The default silence timeout is ten seconds. Settings offers five, ten or twenty seconds. Continuous utterances longer than fifteen seconds are rejected.

- **Local model** — Install the voice extra. Set `DESKTOP_CONTROL_SPEECH_MODEL` to a local faster-whisper English model directory, or use an existing cached `faster-whisper-small.en` model. Weights are never downloaded automatically. Set `DESKTOP_CONTROL_SPEECH_PYTHON` to use another trusted interpreter.
- **Windows with WSL** — Install with `--wsl-voice <distribution> <absolute-linux-python>` or set both `DESKTOP_CONTROL_WSL_DISTRO` and `DESKTOP_CONTROL_WSL_PYTHON`. The worker uses the chosen local distribution's speech environment and cached model. Both live voice and Ctrl+D use this worker. Samples travel over a local pipe.
- **Single-clip dictation** — Ctrl+D captures up to five seconds and leaves the transcript for review. Outside the WSL bridge, this uses FFmpeg. For native Windows dictation set `DESKTOP_CONTROL_MICROPHONE` to the exact DirectShow input name. Linux uses PulseAudio or ALSA.

In diagnostics, `live_voice` reports the configured worker and audio library. `native_ffmpeg_speech` describes a separate path. Diagnostics never open the microphone.

## Guidance and privacy

**Guidance only** in Settings blocks desktop changes, including experimental pointer actions. Use this mode to explore an unfamiliar app. For numbered guidance, ask **Show controls**, **More controls** or **Clear marks**. On-screen numbers require a supported single display.

**Desktop Guide → Inspect screen** lets you capture the bar or primary display on request. Freeze a preview to search for text. A unique OCR match is guidance only. Windows can use its installed OCR language. Linux supports Tesseract with English data via `DESKTOP_CONTROL_TESSERACT` or a trusted Tesseract 5 installation via `--ocr-prefix` on Linux x86-64.

**Guide me to the preferences** uses control names and local synonyms. To enable additional semantic matching, set `DESKTOP_CONTROL_LOCAL_GUIDE=1` with an existing local Ollama `nomic-embed-text:latest` model. When a fallback is needed, an explicit **Guide me** or **Help me find** request sends the question and up to 32 eligible control labels and roles to `127.0.0.1:11434`. Labels may contain private information. Only enable this with a trusted local service. Suggestions never authorize actions.

Capture starts off. Audio and preview frames stay in memory. A recovery checkpoint contains a target fingerprint, direction and expiration. The app has no hosted service, account, analytics or remote-control endpoint. Phone conversations and photo sharing belong in your chat app.

Use trusted, reversible controls. Avoid terminals, passwords, sensitive documents, payments and submission controls. Providers can mislabel controls and apps may react to edits immediately. Leave experimental `--native-input` off for ordinary use. Raw pointer input is disabled under WSL and Wayland.

## Development

For source development, use a dedicated Python environment. From the checkout run `python -m pip install .` and `python -m desktop_control`. Use `python -m pip install ".[voice]"` for optional speech packages. A direct source run reports development status.

See [engineering and release guidance](../ROADMAP.md) for focused checks, building from a clean commit, and the current limitations.
