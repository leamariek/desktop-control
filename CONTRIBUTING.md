# Contributing

Good first steps: run `playground/setup`, then `playground/run`, and get a feeling for the ink.

| Want to | Start at |
| --- | --- |
| Add an AI | `desktop_control/core/brain.py`: one class that streams action lines. The contract is in [docs/core.md](docs/core.md) |
| Bring it to your desktop | `desktop_control/core/x11.py` and `desktop_control/ink/surface.py` are the two X11 files. Wayland and Windows need their twins |
| Change how it looks or moves | Read [docs/design.md](docs/design.md) first, then `desktop_control/ink/` |
| Add a task to the suite | `suite/tasks.py`: a request, a fixture and a checker that reads the result itself |

Keep a change small, say what a person notices, and run the check that could catch its failure: `python -m unittest discover -s tests`. For anything visible, add a short recording to the pull request.

The look is fixed by the pictures in `tests/design/`. `python tools/design.py check` compares the ink with them and needs no display. If your change is meant to alter the look, say so in the pull request and show before and after.
