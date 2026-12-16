# Contributing

Good first steps: run `playground/setup`, then `playground/run`, and get a feeling for the ink.

| Want to | Start at |
| --- | --- |
| Add an AI | `desktop_control/core/brain.py`: one class that streams action lines. The contract is in `desktop_control/core/__init__.py` |
| Bring it to your desktop | `desktop_control/core/x11.py` and `desktop_control/ink/surface.py` are the two X11 files. Wayland and Windows need their twins |
| Change how it looks or moves | `desktop_control/ink/`: one flat material, one drop, no outlines |
| Add a task to the suite | `suite/tasks.py`: a request, a fixture and a checker that reads the result itself |

Keep a change small, say what a person notices, and run the checks:

```bash
uv venv --system-site-packages .venv && source .venv/bin/activate
uv pip install "PyQt5>=5.15.10,<5.16" PySide6-Essentials numpy python-xlib
python -m unittest discover -s tests
```

Tests that need a program you do not have are skipped and say so. For anything visible, add a short recording to the pull request.

The look is fixed by the pictures in `tests/design/`. `python tools/design.py check` compares the ink with them and needs no display. If your change is meant to alter the look, say so in the pull request and show before and after.
