# Playground

A private Linux desktop in a window, with real applications. Works without an AI.

    playground/setup           once: fetches what it needs into ~/.cache/desktop-control, no root
    playground/run             2x, light
    playground/run 1x dark
    playground/run claude      Claude decides, on your own subscription. Or: codex, grok

| Do | Result |
| --- | --- |
| Ctrl+Space | The edge opens. Stay silent and it hears a prepared request, or type and press Return |
| Touch the mouse | It pauses, and goes on after 1.5 s of rest |
| Ctrl+Space while it works | Adds to the request |
| Tab while it is open | Next AI |
| Stop, or Esc twice | Ends it |
| Type `settings` | Opens Settings |

Without a name the task is fixed, and no AI runs. `desk.py` is the desktop and `play.py` the task. The ink itself lives in `desktop_control/ink/`.
