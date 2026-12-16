"""Local interaction preferences. No account, window or transcript data."""

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

from PyQt5 import QtCore as Q, QtWidgets as W

from . import __version__
from .glass import Choice


PACE_SECONDS = {"deliberate": 3, "balanced": 1, "fast": 0}

OPTIONS = {
    "guidance_only": (
        "Changes",
        (("Review each action", False), ("Guidance only", True)),
    ),
    "pace": (
        "Action pace",
        tuple(
            (f"{name.title()} · {seconds} s" if seconds else "Fast · Immediate", name)
            for name, seconds in PACE_SECONDS.items()
        ),
    ),
    "shortcut": (
        "Summon shortcut",
        tuple((key, key) for key in ("Ctrl+Space", "Ctrl+Alt+Space", "Ctrl+Alt+D")),
    ),
    "silence": ("Pause on silence", tuple((f"{n} seconds", n) for n in (5, 10, 20))),
    "labels": ("On-screen labels", (("Show", True), ("Hide", False))),
    "opacity": ("Appearance", (("Translucent", False), ("Solid", True))),
}


@dataclass(frozen=True)
class Preferences:
    guidance_only: bool = False
    shortcut: str = "Ctrl+Space"
    silence: int = 10
    labels: bool = True
    opacity: bool = False
    pace: str = "fast"

    @classmethod
    def load(cls, path):
        try:
            if not path or not path.exists():
                return cls()
            if path.is_symlink() or path.stat().st_size > 2048:
                raise ValueError
            data = json.loads(path.read_text("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            for key, value in data.items():
                if key not in OPTIONS or not any(
                    type(value) is type(v) and value == v for _, v in OPTIONS[key][1]
                ):
                    raise ValueError
            return cls(**data)
        except (OSError, ValueError):
            # Never relax a potentially saved restriction if preferences are unreadable.
            return cls(guidance_only=True)

    def save(self, path):
        if path is None:
            return
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", delete=False
        ) as f:
            json.dump(asdict(self), f)
        try:
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


class PreferencesDialog(W.QDialog):
    def __init__(self, parent, settings):
        super().__init__(parent, Q.Qt.Dialog | Q.Qt.FramelessWindowHint)
        self.setWindowTitle("desktop-control settings")
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.setStyleSheet("""
            QFrame#card{background:#fcfcfa;border:1px solid #cccac5;border-radius:20px}
            QLabel{color:#252522;background:transparent;font-size:14px}
            QLabel#heading{font-size:19px;font-weight:600}
            QLabel#caption{font-size:13px;color:#50504c}
            QPushButton{background:#eeedea;color:#21211f;border:1px solid transparent;
                        min-height:18px;padding:6px 14px;border-radius:14px;font-size:13px}
            QPushButton:hover{background:#e4e3df}
            QPushButton#apply{background:#181817;color:white}
            QPushButton:focus{border-color:#7a7975}
        """)
        root = W.QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        card = W.QFrame()
        card.setObjectName("card")
        root.addWidget(card)
        layout = W.QGridLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.setColumnStretch(1, 1)
        title = W.QLabel("Settings")
        title.setObjectName("heading")
        layout.addWidget(title, 0, 0)
        version = W.QLabel(__version__)
        version.setObjectName("caption")
        layout.addWidget(version, 0, 1, Q.Qt.AlignRight)
        self.fields = {}
        screen = parent.geometry_available()
        for index, (key, (name, values)) in enumerate(OPTIONS.items(), 1):
            label = W.QLabel(name)
            label.setWordWrap(screen.width() < 350)
            field = self.fields[key] = Choice()
            layout.addWidget(field, index, 1)
            field.ensurePolished()
            field.setAccessibleName(name)
            label.setBuddy(field)
            for text, value in values:
                field.addItem(text, value)
                if value == getattr(settings, key):
                    field.setCurrentIndex(len(field.items) - 1)
            layout.addWidget(label, index, 0)
        self.fields["guidance_only"].setToolTip(
            "Guidance only blocks desktop input, including manual pointer actions."
        )
        help_text = W.QLabel(
            "Pace sets the delay after confirmation in the bar. "
            "Shortcut changes apply on restart."
        )
        help_text.setWordWrap(True)
        help_text.setObjectName("caption")
        layout.addWidget(help_text, len(OPTIONS) + 1, 0, 1, 2)
        buttons = W.QHBoxLayout()
        buttons.addStretch()
        cancel = W.QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        apply = W.QPushButton("Save")
        apply.setObjectName("apply")
        apply.clicked.connect(self.accept)
        buttons.addWidget(apply)
        layout.addLayout(buttons, len(OPTIONS) + 2, 0, 1, 2)
        if screen.height() < 420 or screen.width() < 400:
            layout.setContentsMargins(9, 5, 9, 5)
            layout.setSpacing(2 if screen.height() < 330 else 5)
            help_text.setText("Shortcut changes apply on restart.")
        self.setFixedWidth(min(422, screen.width() - 4))

    def values(self):
        return Preferences(**{k: v.currentData() for k, v in self.fields.items()})
