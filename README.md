<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.png">
    <img src="assets/hero-light.png" alt="Desktop Control. Say it once. Claude, Codex or Grok does it on your desktop." width="100%">
  </picture>
</p>

<p align="center">
  <b>An open source cursor for your AI.</b><br>
  Press Ctrl+Space and say what you want. Claude, Codex or Grok does it in the apps on your Windows or Linux desktop, and a drop of ink shows you where it is.
</p>

<p align="center">
  <a href="#install">Install</a> &nbsp;·&nbsp; <a href="#playground">Playground</a> &nbsp;·&nbsp; <a href="#how-it-works">How it works</a> &nbsp;·&nbsp; <a href="ROADMAP.md">Roadmap</a> &nbsp;·&nbsp; <a href="CONTRIBUTING.md">Contribute</a>
</p>

![A drop of ink falls and becomes the full stop of "Say it once."](assets/drop.gif)

## Your subscription

It runs the Claude Code, Codex or Grok program already signed in on your computer. No API key, and no server of ours.

![Settings with Claude, Codex and Grok](assets/connect.png)

## What it does

Ask about a spreadsheet. It opens the file, searches it and underlines the answer.

![The ink underlines a margin of 42.0% and notes: two points below Q2](assets/find.png)

Ask for a forecast. It types the formulas into the cells.

![Forecast column filled in, with a new bar in the chart](assets/forecast.png)

Ask for a reply. It writes it in your mail.

![The ink types a reply in a mail window](assets/answer.png)

## The ink

The same drop is the pointer, the text cursor, the pen and the note.

![Rest, listen, let go, point, write, draw, tell, think](assets/forms.png)

- **Move the mouse:** it waits, and goes on after 1.5 seconds without input.
- **Press Ctrl+Space again:** adds to the request while it works.
- **Press Esc twice:** stops at once.

## Install

You need Claude Code, Codex or Grok, signed in with your own plan. No administrator or root rights needed.

**Windows 10 (2004 or newer) and 11.** Needs Python 3.11 or newer, or `uv`. It finds the AI programs on Windows and inside WSL:

```powershell
git clone https://github.com/leamariek/desktop-control; cd desktop-control
.\install.cmd            # .\install.cmd -Remove takes it away again
```

**Linux, in an X11 session with a compositor** such as Xfce. On Wayland it says so and stops:

```bash
git clone https://github.com/leamariek/desktop-control && cd desktop-control
./install               # ./install --remove takes it away again
```

Then press **Ctrl+Space** and say or type what you want. Programs that are signed in are connected at once. For the others, type `settings` and press Connect.

- **Choose the AI** by saying its name first: *Codex, why was December so expensive? Show me*.
- **Voice** needs Codex signed in with a ChatGPT plan. Codex writes down what you say, whichever AI does the work. The microphone is open only while the edge is open, and the sound goes to OpenAI. Press **Ctrl+Space** again or click *Send* when you are done. It also sends by itself after 4 seconds without a new word. To correct the words or type, click them. When it asks before it sends, say *yes* or *no*.

## Playground

A private Linux desktop in a window, with LibreOffice, a file manager and a mail page. Nothing is installed system-wide. Needs Debian or Ubuntu with `uv`, Xephyr, LibreOffice, Chrome and bubblewrap, and `python3-dbus` for the AI:

```bash
playground/setup
playground/run              # a fixed task, without an AI
playground/run claude       # or: codex, grok
```

Click into the window and press **Ctrl+Space**. Try *Answer Mara with the December total and send it*.

## Where it stands

| | Now |
| --- | --- |
| **Claude and Codex** | Work on Windows and Linux. The first action comes 1 to 4 seconds after the request is sent |
| **Grok** | Works on both and is slower: 2 to 5 seconds to an action on Windows, at busy times on xAI's side far longer |
| **Voice** | Tested on Linux with synthetic speech, not yet with a real microphone or on Windows. It sometimes mishears a word |
| **Windows** | Claude, Codex and Grok each wrote a mail in Gmail, renamed a file in Explorer and added a sum in Excel. A second screen is built in but untested |
| **Not yet** | Wayland |

The [roadmap](ROADMAP.md) has the rest. The earlier command bar for Windows and Linux is [0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8).

## How it works

```mermaid
flowchart LR
  You([You speak or type]) --> Ink
  Ink <--> Engine
  Engine -- "fresh frame + controls" --> AI["Claude, Codex or Grok, on your subscription"]
  AI -- "actions, streamed one line at a time" --> Engine
  Engine -- "pointer and keys" --> Apps[Your real apps]
  Apps -- "what changed" --> Engine
```

| Part | Where |
| --- | --- |
| Shapes, motion and sound | [`desktop_control/ink`](desktop_control/ink) |
| The app | [`desktop_control/app.py`](desktop_control/app.py) |
| The engine, with its rules in [`__init__.py`](desktop_control/core/__init__.py) | [`desktop_control/core`](desktop_control/core) |
| Choosing between Claude, Codex and Grok | [`desktop_control/minds.py`](desktop_control/minds.py) |
| Voice | [`desktop_control/ear.py`](desktop_control/ear.py) |
| 30 tasks, each checked by reading the files and pages afterwards | [`suite`](suite) |

The AI answers one action per line, and each line runs as soon as it arrives.

## License

[MIT](LICENSE). Inter is licensed under the [SIL Open Font License](desktop_control/ink/fonts/OFL.txt).
