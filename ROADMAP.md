# desktop-control roadmap

The product lives in [leamariek/desktop-control](https://github.com/leamariek/desktop-control). The [README](README.md) covers installation and supported commands. This document records release decisions, engineering practices and the next work.

## Current preview

[0.2.0.dev8](https://github.com/leamariek/desktop-control/releases/tag/v0.2.0.dev8) comes from [commit b6a244e](https://github.com/leamariek/desktop-control/commit/b6a244e4155724f0cef8ff9694a2357bc1bdefb0). It adds local live voice, numbered guidance, read-only observation, OCR phrase location, reviewed two-step tasks, text correction and undo, a separate review for switching windows, and an installer with rollback.

The controller works with controls exposed by each application's accessibility provider. Speech and visual guidance help identify intended targets. Permission checks and result verification stay in the controller. No model may approve an action.

**Evidence and limits** — Native checks used a disposable Qt application on Windows and GTK under WSLg. Both completed the typed, two-window and generated-voice scenarios. One Windows watch ended unexpectedly before a write. A clean rerun passed, and the cause remains open. A WSLg endurance run ended before the final recovery check, which passed in a fresh process. Generated speech cannot establish microphone quality. Neither platform has been qualified for unattended use.

## Next decisions

| Priority | Work | Finish condition |
| --- | --- | --- |
| 1 | Investigate the intermittent Windows watch failure | Distinguish target loss, cancellation, worker timeout and provider error without logging window contents. Verify that no action runs against an uncertain target. |
| 2 | Validate live speech and interruption | With the user present, use a disposable editor. Switch between speaking and typing, correct a pending action, and stop during recognition. Check the field and microphone state independently. |
| 3 | Qualify everyday applications | Check an editor, a local browser page and an office document copy separately. Document supported controls, the result that proves success and a safe fallback for missing access. |
| 4 | Verify desktop availability | Test clean login, shortcut conflicts, sleep and wake, display changes and recovery. Record Windows, WSLg, native X11 and Wayland independently. |
| 5 | Complete integration migration | Keep app-specific features optional. Preserve drafts and manually paused work. Switch existing launchers only after the affected workflows and rollback have been verified. |

## Engineering practice

Keep each change small enough to review. State the user-facing behavior, the failure it prevents and the evidence needed to ship it. Start with the smallest check that could catch a real regression. Stop when that risk is covered.

| Change | Default verification |
| --- | --- |
| Documentation | Check instructions against code, links, filenames and the diff. No runtime suite. |
| Command parsing or task state | Exercise the affected scenario and its most consequential failure case. |
| Permissions, targeting or cancellation | Check that stale or ambiguous controls cannot act, and that Stop invalidates pending work. |
| Native adapter or voice | Run one relevant disposable-window or synthetic-audio workflow on the affected platform. Reserve live microphone checks for supervised use. |
| Installer or release | Verify the exact commit, artifact hashes, installed identity, launch and rollback where affected. |

For example, use `python -m unittest discover -s tests -p test_tasks.py -k ambiguous` for the ambiguous-input parser case. For an affected native path, use `python -m tools.check_native`, adding `--handoff` or `--speech` only when relevant. The speech path uses generated audio. The native harness opens only disposable test windows.

Use the full suite for changes that span subsystems or require release qualification. Repeat trials only to investigate an intermittent failure or measure a defined performance question. Record failures, skips and remaining uncertainty. Report outcomes and decisions concisely.

## Release contract

1. **Source** — Review changes into `main`. Keep the package version in `pyproject.toml`. An annotated version tag identifies the exact tested commit. Documentation may advance independently of the tagged runtime.
2. **Build** — Use a clean Git checkout and a dedicated interpreter with `python -m pip install -r tools/build-requirements.txt`. Run `python tools/build.py`. Review the explicit file list when adding files. Never generate product source from a separate application.
3. **Verify** — The output folder under `dist/` contains the wheel, source ZIP and SHA-256 manifest. Install from a trusted candidate. Run `python -I path/to/tools/check_install.py path/to/candidate` using the installed interpreter from outside the checkout. Check that the imported files, commit, GUI entry point, second launch and shutdown agree.
4. **Distribute** — After release approval, publish the verified assets together. Keep development versions marked as prereleases. Never replace an existing tag or reuse a published version for different artifacts. Exclude private integrations, accounts, settings, raw captures, model weights and operating records.
5. **Recover** — Retain the last known-good installation. Quit the active bar before switching versions. Verify the previous candidate and restore its pointer if the new version fails. Never replay a pending action automatically.
