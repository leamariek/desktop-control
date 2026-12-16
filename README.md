<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.png">
    <img src="assets/hero-light.png" alt="Desktop Control. Say it once. Claude, Codex or Grok does it on your desktop." width="100%">
  </picture>
</p>

<p align="center">
  <b>An open source cursor for your AI.</b><br>
  Say what you want. A drop of ink falls from the edge of your screen and does it in your real apps, while you watch, interrupt and redirect.
</p>

<p align="center">
  <a href="#try-it">Try it</a> &nbsp;·&nbsp; <a href="#how-it-works">How it works</a> &nbsp;·&nbsp; <a href="ROADMAP.md">Roadmap</a> &nbsp;·&nbsp; <a href="CONTRIBUTING.md">Contribute</a>
</p>

![A drop of ink falls and becomes the full stop of "Say it once."](assets/drop.gif)

## Bring your own AI

Use the subscription you already pay for. No API key, no extra bill, no server of ours in between.

![Settings with Claude, Codex and Grok](assets/connect.png)

## It works where you work

Ask a question about a spreadsheet. It opens the file, searches it, and underlines the answer.

![The ink underlines a margin of 42.0% and notes: two points below Q2](assets/find.png)

Ask for a forecast. It types real formulas into real cells, and the chart follows.

![Forecast column filled in, with a new bar in the chart](assets/forecast.png)

Ask for a reply. It writes it in your mail.

![The ink types a reply in a mail window](assets/answer.png)

## One drop, every form

There is no chat window, no floating panel and no icon set. There is one drop of ink, and it is always where the attention is.

![Rest, listen, let go, point, write, draw, tell, think](assets/forms.png)

- **Touch the mouse** and it steps aside. Rest, and it goes on.
- **Speak again** and a second drop falls and joins the first.
- **Esc twice** and everything runs back to the edge.

## Try it

Feel the ink in a private Linux desktop with real applications. No root, nothing installed system-wide, no AI needed: the task is a fixed one.

```bash
git clone https://github.com/leamariek/desktop-control && cd desktop-control
playground/setup
playground/run          # or: playground/run dark
```

Click into the window, press **Ctrl+Space**, and stay silent or type. Needs Debian or Ubuntu with `uv`, Xephyr, LibreOffice, Chrome and bubblewrap.

Now let Claude do it. Same desktop, but nothing is fixed any more: ask for what you like. Needs Claude Code signed in, and `python3-dbus`:

```bash
playground/run claude
```

Try *Answer Mara with the December total and send it*, or *Why was December so expensive? Show me*.

There is also a suite of 30 real tasks for the engine, each checked independently of the AI. It needs Xvfb, openbox and xauth:

```bash
python3 -m suite --env      # what is found on this machine
python3 -m suite --list     # the tasks
python3 -m suite --run --agent "python3 -m suite.agent" --task files-rename
```

## Where it stands

| Works today | Next |
| --- | --- |
| The ink: every form above, light and dark, 1x and 2x | Everyday use on your own desktop |
| Claude working through the ink on Linux (X11): sees the screen, points, writes, draws, stops, makes way for you | Codex and Grok |
| 30 tasks with independent checks | Voice, then Wayland and Windows |

The [roadmap](ROADMAP.md) says when each step counts as done. Looking for the earlier command bar for Windows and Linux? It is [0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8).

## How it works

```mermaid
flowchart LR
  You([You speak or type]) --> Ink
  Ink <--> Engine
  Engine -- "fresh frame + controls" --> AI["Your AI, signed in with your subscription"]
  AI -- "actions, streamed one line at a time" --> Engine
  Engine -- "pointer and keys" --> Apps[Your real apps]
  Apps -- "what changed" --> Engine
```

| Part | Where |
| --- | --- |
| The ink: shapes, motion, sound | [`desktop_control/ink`](desktop_control/ink) |
| The app that joins ink and engine | [`desktop_control/app.py`](desktop_control/app.py) |
| The engine: see, decide, act, look again. Its contract is in [`__init__.py`](desktop_control/core/__init__.py) | [`desktop_control/core`](desktop_control/core) |
| The tasks and their checks | [`suite`](suite) |

Each action runs the moment its line arrives, so the first click does not wait for the full answer.

## License

[MIT](LICENSE). Inter is licensed under the [SIL Open Font License](desktop_control/ink/fonts/OFL.txt).
