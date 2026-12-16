"""Local interaction preferences. No account, window or transcript data."""

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

from PyQt5 import QtCore as Q, QtWidgets as W

from . import __version__
from .glass import Choice


OPTIONS = {
    "guidance_only": (
        "Changes",
        (("Review each action", False), ("Guidance only", True)),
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
        title = W.QLabel("Settings")
        title.setObjectName("heading")
        layout.addWidget(title, 0, 0)
        version = W.QLabel(__version__)
        version.setObjectName("caption")
        layout.addWidget(version, 0, 1, Q.Qt.AlignRight)
        self.fields = {}
        for index, (key, (name, values)) in enumerate(OPTIONS.items(), 1):
            label = W.QLabel(name)
            field = self.fields[key] = Choice()
            field.setAccessibleName(name)
            label.setBuddy(field)
            for text, value in values:
                field.addItem(text, value)
                if value == getattr(settings, key):
                    field.setCurrentIndex(len(field.items) - 1)
            layout.addWidget(label, index, 0)
            layout.addWidget(field, index, 1)
        help_text = W.QLabel(
            "Shortcut changes apply on restart. Guidance only blocks desktop input, including manual pointer actions."
        )
        help_text.setWordWrap(True)
        help_text.setObjectName("caption")
        layout.addWidget(help_text, 6, 0, 1, 2)
        buttons = W.QHBoxLayout()
        buttons.addStretch()
        cancel = W.QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        apply = W.QPushButton("Save")
        apply.setObjectName("apply")
        apply.clicked.connect(self.accept)
        buttons.addWidget(apply)
        layout.addLayout(buttons, 7, 0, 1, 2)
        if parent.geometry_available().height() < 410:
            layout.setContentsMargins(12, 7, 12, 7)
            layout.setSpacing(5)
            help_text.setText("Shortcut changes apply on restart.")
        self.setFixedWidth(min(422, parent.geometry_available().width() - 4))

    def values(self):
        return Preferences(**{k: v.currentData() for k, v in self.fields.items()})
