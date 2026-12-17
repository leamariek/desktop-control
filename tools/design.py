"""Hold the interface to its approved look.

    python tools/design.py check              compare every scene with its reference
    python tools/design.py approve [SCENE]    make the present look the reference: a design decision

Each scene drives the real ink through real time, at a fixed step, and renders it at 2x. The
references in tests/design/ are what the film shows. Needs PySide6 and numpy, no display.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
REFERENCE = ROOT / "tests" / "design"
STEP, SCALE = 1 / 60, 2.0
# One picture per form that can break on its own, and dark where the tone decides.
KEEP = {f"light-{n}" for n in ("listen", "send", "let-go-17", "at-work", "think", "point", "pause", "write", "draw", "note",
                               "ask", "done", "settings-subscriptions")}
KEEP |= {f"dark-{n}" for n in ("listen", "note", "settings-subscriptions")}

import numpy as np  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from desktop_control.ink import material, settings  # noqa: E402
from desktop_control.ink.presence import Presence  # noqa: E402


def run(ink: Presence, seconds: float) -> None:
    for _ in range(round(seconds / STEP)):
        ink.step(STEP)


def picture(ink: Presence, height: int, ground: str) -> QImage:
    image = QImage(int(ink.width * SCALE), int(height * SCALE), QImage.Format.Format_RGB32)
    image.fill(QColor(ground))
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.save()
    p.scale(SCALE, SCALE)
    material.stroke(p, ink.drawn(), ink.line_ink())
    p.restore()
    for body in ink.bodies():
        poured = material.pour(body, SCALE)
        if poured:
            part, corner = poured
            part.setDevicePixelRatio(1)
            q = QPainter(part)
            q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            q.scale(SCALE, SCALE)
            q.translate(-corner.x(), -corner.y())
            ink.write(q)
            q.end()
            p.drawImage(QPointF(corner.x() * SCALE, corner.y() * SCALE), part)
    p.end()
    return image


def scenes():
    """The pictures worth keeping, as (name, image)."""
    return ((name, image) for name, image in _everything() if name in KEEP)


def _everything():
    """One run through the whole behavior, light and dark."""
    for dark, ground in ((False, "#F6F4EF"), (True, "#1C1D20")):
        tone = "dark" if dark else "light"

        def fresh() -> Presence:
            ink = Presence(640, dark)
            ink.use("Claude")
            run(ink, 1.5)
            return ink

        ink = fresh()
        yield f"{tone}-rest", picture(ink, 60, ground)
        ink.listen()
        ink.hear("Codex, find out why the margin fell")
        ink.loudness.to(0.8)
        run(ink, 0.12)
        yield f"{tone}-names-roll", picture(ink, 70, ground)
        run(ink, 0.9)
        yield f"{tone}-listen", picture(ink, 70, ground)
        other = fresh()
        other.working = other.steady = other.sendable = True
        other.listen()
        other.hear("Codex, answer Mara")
        run(other, 1.2)
        yield f"{tone}-send", picture(other, 70, ground)
        ink.loudness.to(0)
        run(ink, 0.4)
        ink.release()
        for frame in (4, 8, 13, 17, 21, 28):
            while round((ink.now - ink.sunk_at) / STEP) < frame:
                ink.step(STEP)
            yield f"{tone}-let-go-{frame:02}", picture(ink, 90, ground)
        run(ink, 0.6)
        yield f"{tone}-at-work", picture(ink, 90, ground)
        ink.think.to(1)
        run(ink, 0.6)
        yield f"{tone}-think", picture(ink, 110, ground)
        ink.think.to(0)
        ink.go(420, 120)
        run(ink, 0.2)
        yield f"{tone}-travel", picture(ink, 170, ground)
        ink.tip.to(1)
        run(ink, 1.0)
        yield f"{tone}-point", picture(ink, 170, ground)
        ink.pause.to(1)
        run(ink, 0.4)
        yield f"{tone}-pause", picture(ink, 170, ground)
        ink.level = 0.6
        yield f"{tone}-pause-ending", picture(ink, 170, ground)
        ink.pause.set(0)
        ink.level = 0.0
        ink.tip.to(0)
        ink.caret.to(1)
        run(ink, 0.6)
        yield f"{tone}-write", picture(ink, 170, ground)
        ink.caret.to(0)
        ink.size.to(0.5)
        ink.draw([(180 + 120 * u, 120 + 1.6 * np.sin(np.pi * u) - 1.4 * u, 0.5 + 1.75 * min(1, u * 4)) for u in
                  np.linspace(0, 1, 61)])
        run(ink, 0.35)
        yield f"{tone}-draw", picture(ink, 170, ground)
        run(ink, 0.4)
        ink.size.to(1)
        ink.go(330, 118)
        run(ink, 0.6)
        ink.write_note("Two points below Q2")
        run(ink, 0.25)
        yield f"{tone}-note-growing", picture(ink, 170, ground)
        run(ink, 0.9)
        yield f"{tone}-note", picture(ink, 170, ground)
        ink.drop_note()
        ink.gather()
        run(ink, 0.8)
        ink.go(160, 120)
        run(ink, 1.0)
        ink.ask((100, 103, 170, 137), "Send to Jonas?")
        run(ink, 0.14)
        yield f"{tone}-ask-growing", picture(ink, 170, ground)
        run(ink, 0.9)
        yield f"{tone}-ask", picture(ink, 170, ground)
        ink.settle_question()
        run(ink, 0.8)
        ink.vanish()
        ink.say("Sent to Jonas")
        run(ink, 0.9)
        yield f"{tone}-done", picture(ink, 90, ground)

        with tempfile.TemporaryDirectory() as home:
            settings.FILE = Path(home) / "settings.json"
            settings.shutil = type("Found", (), {"which": staticmethod(lambda _name: "/usr/bin/true")})
            window = settings.Settings(dark)
            window.isActiveWindow = lambda: True
            window.shown.set(1)
            for i, pane in enumerate(settings.PANES):
                window.show_pane(i)
                image = QImage(window.width() * 2, window.height() * 2, QImage.Format.Format_RGB32)
                image.setDevicePixelRatio(2)
                image.fill(QColor(ground))
                p = QPainter(image)
                window.draw(p)
                p.end()
                yield f"{tone}-settings-{pane.lower()}", image


def pixels(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)[..., :3].astype(int)


def difference(a: QImage, b: QImage) -> float:
    """Share of pixels that visibly differ. Edge smoothing may vary a little between Qt versions."""
    if a.size() != b.size():
        return 1.0
    return float((np.abs(pixels(a) - pixels(b)).max(axis=2) > 48).mean())


def check() -> list[str]:
    app = QApplication.instance() or QApplication([])
    assert app
    wrong, seen = [], set()
    for name, image in scenes():
        seen.add(name)
        reference = QImage(str(REFERENCE / f"{name}.png"))
        share = 1.0 if reference.isNull() else difference(image, reference)
        if share > 0.0004:
            wrong.append(f"{name}: {share:.2%} of the picture differs")
            (ROOT / "build").mkdir(exist_ok=True)
            image.save(str(ROOT / "build" / f"design-{name}.png"))
    wrong += [f"{p.stem}: no such scene any more" for p in sorted(REFERENCE.glob("*.png")) if p.stem not in seen]
    return wrong


def approve(only: str | None) -> int:
    app = QApplication.instance() or QApplication([])
    assert app
    REFERENCE.mkdir(parents=True, exist_ok=True)
    count = 0
    for name, image in scenes():
        if only in (None, name):
            image.save(str(REFERENCE / f"{name}.png"))
            count += 1
    return count


if __name__ == "__main__":
    if sys.argv[1:2] == ["approve"]:
        print(approve(sys.argv[2] if len(sys.argv) > 2 else None), "references written")
    else:
        found = check()
        print("\n".join(found) if found else "The design is as approved.")
        sys.exit(bool(found))
