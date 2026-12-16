# Desktop Control development

The local command bar proposes actions against a specific desktop window. Preserve the user's draft across interruptions. The new core in `desktop_control/core/` follows the contracts in [docs/core.md](docs/core.md): reversible actions run at once, consequential ones pause for review, and Stop always wins. Keep those checks in code outside the model. The old controller keeps its confirmation of every change until it is replaced. Verify mutations by reading the result from the target.

Use the smallest check that exercises the changed behavior and its consequential failure path. For native work, the `verify-desktop` skill describes the disposable fixture and independent readback. Record Windows, WSLg, native X11 and Wayland results separately. Keep private window contents, screenshots and microphone recordings out of diagnostic logs.

Consult [ROADMAP.md](ROADMAP.md) for the release contract and [docs/design.md](docs/design.md) for the interface. The release builder uses an explicit inventory. Keep authoring files out of installable artifacts.

Never add Claude as a co-author. Leave commit and PR attribution empty. Keep local developer hooks and client settings out of Git and release archives.

The interface is the one in the film, one to one, and `desktop_control/ink/` is its only source: the app, the playground and every recording draw from it. After any change there, run `python tools/design.py check`. A difference is a defect unless Lea has approved the new look; only then run `approve` for that scene and say so in the commit.
