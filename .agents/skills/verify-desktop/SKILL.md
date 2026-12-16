---
name: verify-desktop
description: Verify changed Desktop Control behavior with a focused unit case or a disposable native window and independent readback.
---

Choose a task with an observable final state, such as selecting a tab or replacing scratch text. Record the tested revision, local edits, desktop backend and scenario.

1. For a parser or state change, run the matching test from the repository root. For example, `python -m unittest discover -s tests -p test_tasks.py -k ambiguous` checks ambiguous task input.
2. For native changes, run `python -m tools.check_native` in the checkout on the affected desktop with its graphical session available. Use `--handoff` for a window switch or `--speech` for generated voice when relevant. Keep live microphone experiments supervised.
3. Compare the fixture's independently reported field or tab with the expected state. Exercise the affected interruption in a scratch window. Record whether any pending operation took effect after cancellation, and whether the draft survived.
4. Report the command, observed state and any skip, harness failure or remaining untested platform. A local source run and an installed-wheel run establish different provenance. For release qualification use the installed-candidate procedure in [ROADMAP.md](../../../ROADMAP.md).
