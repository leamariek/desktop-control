# desktop-control development and release plan

**Goal** — Give a person one Windows or Linux tool they can summon, guide by voice or text, interrupt, and trust to report what actually changed.

**First release milestone** — Prove that the standalone package runs independently, that every supported launcher starts the same package, and that a user can redirect a two-step task without repeating the first step.

This is the product roadmap. The [README](README.md) describes current behavior. Items below are proposed until their checks pass. Baseline reviewed December 16, 2026 at commit `8e672f9` (0.1.2). The development builds include the independent installer, diagnostics, interrupted two-step workflow, field guidance, live voice, settings and synthetic native application checks. Full release qualification and migration remain open.

## One source of truth

| Question | Authority | Verification |
|---|---|---|
| Where does product development happen? | [leamariek/desktop-control](https://github.com/leamariek/desktop-control), on branches reviewed into `main` | A clean checkout can run tests and build without a sibling project, private scripts, or personal settings. |
| Which code makes a release? | One immutable commit on main, identified by an annotated version tag | Resolve the tag to a full commit hash and record that hash before building. Never retarget an existing release. |
| Where is the version set? | `pyproject.toml` | Read the runtime version from installed package metadata. Reject drift in the tag, package, diagnostics or artifact names. |
| What is distributed? | A release manifest generated from that commit with package version, platform, filenames and SHA-256 hashes | Verify every download against the manifest and test the installed artifact outside the checkout. |
| What is running? | The installed `desktop_control` package and its one application entry point | Diagnostics report package path, version, build commit, capabilities and active instance. All launchers agree. |
| How do other applications connect? | Optional, versioned integrations using a small documented interface | Disconnect every integration and the core still launches, guides, reviews, acts, verifies and stops. |

A source archive, wheel, OS installer and installed application can all represent one release. No generated copy is edited or used to regenerate the code. Keep model weights, application accounts, real documents, runtime history and machine settings outside Git and distributable artifacts. Only this repository owns the controller UI, speech orchestration, permissions, task state and native actions.

## Baseline and gaps in 0.1.2

The baseline package has a floating PyQt bar, Windows shortcuts, app-local Linux summon, optional five-second English dictation, one-window selection and reviewed actions through Windows UI Automation or Linux AT-SPI. A tab can be highlighted and recalled for 30 seconds. Preview and manual screen inspection are separate from action planning. Some actions support readback. A requested click alone does not prove the app changed.

Synthetic keyboard tests in the Garden notes window exposed three gaps.

- A tab question followed by “Open it” reaches review. A correction asking to show the Note field loses context.
- “Type in Note: Tulips and then open the Settings tab” offers the entire suffix as field text. Explicitly quoted prose must remain literal. Ask when intent is ambiguous.
- A request to open a tab and scroll in one turn is rejected. There is no shared plan of pending and completed steps.

The [Skydive guide](https://learn.chatgpt.com/docs/features/skydive) and [Mac controls](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac) are interaction references for switching input, on-screen guidance and steering work in progress. Use original code and measure this tool independently.

## Delivery sequence

### 1. Establish an independent release path

**Owner** — Release maintainer. This blocks the next release.

1. Inventory all launchers, version declarations, copies of the controller and existing archive producers. Record which process each shortcut actually starts. Keep the last working installation available for rollback.
2. Consolidate version lookup. Version 0.1.2 had duplicate literals. Current candidates derive the version from `pyproject.toml` and installed metadata. Add a build identity to `--diagnose` without opening a microphone or screen. Mark unbuilt source runs as development.
3. Put the build recipe, dependency constraints, source file checks and test jobs in this repository. Start with an isolated Python wheel and versioned source archive. Verify that the wheel includes the Windows helper. Smoke-test the GUI entry point, `python -m desktop_control` and diagnostics from outside the checkout.
4. Build from the same reviewed commit on each platform. Produce one manifest, verify hashes and retain the previous manifest. Retire other release writers and links to unversioned archives. Never reconstruct this package by extracting code from another application.

**Pass** — From a fresh checkout on a clean machine, a maintainer can create and install the candidate with no neighboring projects. Reject dirty sources, mismatched versions, missing files, unexpected private content, checksum mismatches or artifacts from a different commit.

### 2. Migrate existing users without a second controller

**Owner** — Application maintainer, with the user supervising the final switch.

- Inventory the working features of each prior launcher. Sort them into core behavior, optional integration, and obsolete demonstration code. Preserve only tested behavior. Capture synthetic regression tests before retiring anything.
- Put app-specific navigation and private data access behind an opt-in adapter. An adapter declares supported requests and returns structured results. The core owns confirmation and cancellation. An unavailable adapter reports unavailable. It cannot silently select another app or supply sample data.
- Install the tested package separately. Preserve unsent drafts and manual holds. Switch Windows Desktop, Start menu and Linux launchers only when the old process is idle. Ensure one instance owns global shortcuts and repeated launches focus it.
- Verify startup after sign-in, sleep and wake. Restore the previous installation and shortcut targets if any required workflow fails. After acceptance, retire duplicate controller sources, launchers and packaging scripts. Keep recovery artifacts read-only.

**Pass** — All launch paths on a machine identify the same installed build and process. There is no dependency on a development tree. Removing an optional integration leaves the standalone tool usable. A rollback drill restores the previous known-good version without executing a pending request.

### 3. Build one interruptible task from start to finish

**Owner** — Core maintainer. Begin with typed input and a disposable native app.

| User action | Required behavior |
|---|---|
| “Where do I write the note?” | Point to the unique Note field without changing it. |
| “Put ‘Tulips’ there, then open Settings.” | Show the intended destination and exact text. Confirm, write once and read it back. |
| “Actually, open Preview instead.” | Keep the verified write, invalidate the Settings step and review Preview against fresh app state. |
| Stop after the write, then reopen | Show the last verified step. Stay paused until explicitly resumed. Reinspect before continuing. |
| Resume twice | The document still contains exactly one Tulips. No superseded action executes. |

Start with `tests/test_commands.py` and `tests/test_access.py`. Keep the task coordinator independent of Qt. Track a session ID, revision, target identity, expected result and outcome for each step. Reject callbacks from earlier revisions. Recheck identity and cancellation at dispatch. Distinguish requested, verified, stopped and uncertain results. Block subsequent steps on an uncertain result and inspect before retrying.

Keep Stop visible through planning, review and execution. Stop clears pending actions, audio, capture and marks. It cannot undo a completed write. Preserve a minimal local record without storing raw audio, screenshots or entered text. Treat mouse or keyboard takeover as a pause and require deliberate resume.

**Pass** — Independent readback in a second process confirms the table above. Repeat with duplicated labels, shifted focus, a moved target, expired approval, partial failure and a late callback. No unsafe fallback to coordinate input.

### 4. Add live guidance and voice steering

**Owner** — Interaction maintainer. Requires the tested cancellation and verification path.

- Use fresh accessibility observations with identity, bounds, role, state and available actions. Extend markers to fields and buttons. Clear stale annotations when a window moves or closes.
- Keep the compact movable bar. Show which app is selected, what is listening, the proposed change and Stop. Distinguish mute, minimize, pause, stop and quit. Support keyboard access, contrast and reduced motion.
- Add opt-in local speech detection, interim captions and corrections. Interim speech may locate controls. Only a final reviewed instruction can change an app. Retain text input if audio is unavailable.
- Evaluate optional local model suggestions against the same action validator. Keep screen content as evidence only. Require separate evaluation of cost, consent and data handling before any hosted inference.

**Pass** — Test switching from speech to typing, silence, noisy input, lost microphone, focus changes and interruption mid-command. Report generated speech separately from a supervised physical microphone check.

### 5. Expand app coverage and qualify the release

**Owner** — Platform maintainers and release maintainer.

Test a disposable editor document, a local browser page and an office document copy in that order. Prove a two-window handoff with separately approved source and destination. Each adapter needs an observable success condition and a safe unsupported state. Keep sensitive fields, terminals, external sends and irreversible actions out of this milestone.

| Environment | Required evidence |
|---|---|
| Windows | UI Automation, shortcuts, 100% and 200% display scale, focus, clean login, sleep and wake |
| Linux with WSLg | Accessible GTK controls, cancellation and readback. Record as WSLg only. |
| Native Linux X11 | Independent launch, actual shortcut availability, AT-SPI and display behavior |
| Native Linux Wayland | Independent permission and accessibility checks. Offer guidance only where execution cannot be verified. |

Test multiple displays, missing permissions, offline startup and crash recovery. Document unavailable features per environment. Never infer native Linux results from WSLg.

## Release decision

Apply these proposed criteria to each supported configuration.

- At least 19 successful completions in 20 runs of the reference task. Report all failed runs.
- Zero wrong-window actions, duplicate writes or new actions dispatched after Stop. Any violation blocks release.
- Target visible Stop feedback within 150 ms at the 95th percentile. Measure actual worker shutdown separately.
- Record time to first highlight, speech-to-review delay and total task time for cold and warm runs.
- Run the existing suite plus new regression tests. Verify the packaged installation and the rollback procedure. Record commit, version, artifact hashes and platform results together.
- Publish only after explicit release approval. Update all distribution links to that verified release.

## Engineering checkpoint · December 16

The candidate installer builds from one clean commit, verifies installed package bytes, checks the GUI entry point and prevents a second build from taking over. Temporary installations passed the rollback and damaged-wheel rejection checks. The typed correction, one-step text undo, display setting and two-window tests use isolated processes. Recheck them on each new build. The voice test uses generated speech. A visual text match cannot authorize input.

**Next work item** — Validate the physical microphone with the user and test the installed bar in an ordinary editor with a disposable document. Record unsupported controls. Verify the optional integration path and preserve drafts before switching existing shortcuts. Complete the remaining login, display, power-state, browser, office and native Linux checks before expanding support claims.
