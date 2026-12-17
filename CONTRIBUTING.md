# Contributing

Start with `playground/setup`, then `playground/run`.

| Want to | Start at |
| --- | --- |
| Add an AI | `desktop_control/core/rpc.py` and `desktop_control/minds.py`: one class that streams action lines. The contract is in `desktop_control/core/__init__.py` |
| Bring it to your desktop | Linux: `desktop_control/linux.py`, `core/x11.py` and `ink/surface.py`. Windows: `desktop_control/windows.py` and `core/win.py`. Wayland needs the same |
| Change how it looks or moves | `desktop_control/ink/`: one flat material, one drop, no outlines |
| Add a task to the suite | `suite/tasks.py`: a request, a fixture and a checker that reads the result itself |

Keep a change small, say what a person notices, and run the checks:

```bash
uv venv --system-site-packages .venv && source .venv/bin/activate
uv pip install PySide6-Essentials numpy python-xlib aiortc
python -m unittest discover -s tests
```

Please add no test by default. There are few on purpose: they cover Stop, anything sent or typed against the person's will, and the look. Show that a change works by using it. Tests that need a program you do not have are skipped and say so. For anything visible, add a short recording to the pull request.

The look is fixed by the pictures in `tests/design/`. `python tools/design.py check` compares the ink with them and needs no display. If your change is meant to alter the look, say so in the pull request and show before and after.
