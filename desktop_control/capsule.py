"""Compact floating command field. All effects are explicit and local."""

import threading
from .glass import style_menu, TOOLTIPS, ControlRow, ReviewLabel
from PyQt5 import QtCore as Q, QtGui as G, QtWidgets as W


class Glyph(W.QAbstractButton):
    def __init__(self, parent, kind, label):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(32, 32)
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setCursor(Q.Qt.PointingHandCursor)

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Q.Qt.NoPen)
        if self.kind in ("stop", "close"):
            p.setBrush(G.QColor("#090909" if self.kind == "stop" else "#595957"))
            p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
            p.setBrush(Q.Qt.white)
            if self.kind == "stop":
                p.drawRoundedRect(Q.QRectF(10.5, 10.5, 11, 11), 2.5, 2.5)
            else:
                p.setWindow(0, 0, 32, 32)
                p.setPen(G.QPen(G.QColor("white"), 2.2, Q.Qt.SolidLine, Q.Qt.RoundCap))
                p.drawLine(10, 10, 22, 22)
                p.drawLine(22, 10, 10, 22)
            return
        if self.underMouse() or self.hasFocus():
            p.setBrush(G.QColor(16, 16, 14, 20))
            p.drawEllipse(self.rect())
        p.setBrush(Q.Qt.NoBrush)
        p.setPen(G.QPen(G.QColor("#101010"), 1.65, Q.Qt.SolidLine, Q.Qt.RoundCap))
        if getattr(self, "recording", False):
            for pos, h in enumerate([3, 6, 9, 5, 3]):
                p.drawLine(8 + 4 * pos, 16 - h, 8 + 4 * pos, 16 + h)
            return
        p.drawRoundedRect(Q.QRectF(12.7, 7, 6.6, 11.7), 3.3, 3.3)
        p.drawArc(Q.QRectF(9.6, 9, 12.8, 13), 190 * 16, 160 * 16)
        p.drawLine(16, 22, 16, 25)


class Capsule(W.QWidget):
    voice_done = Q.pyqtSignal(int, str, str)
    phase_changed = Q.pyqtSignal(int, str)

    def __init__(self, speech=None, guide_factory=None, commands=None):
        super().__init__(
            None, Q.Qt.Window | Q.Qt.FramelessWindowHint | Q.Qt.WindowStaysOnTopHint
        )
        self.setStyleSheet(TOOLTIPS)
        self.setWindowTitle(getattr(commands, "title", "desktop-control"))
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.speech, self.guide_factory = speech, guide_factory
        self.live = None
        self.commands = commands or {}
        self.cancel_voice = self._guide = self.drag = None
        self.generation = 0
        self.request_cancel = None
        self.talking = False
        self.phase_changed.connect(self.phase)
        self.follow = Q.QTimer(self)
        self.follow.setSingleShot(True)
        self.follow.timeout.connect(self.next_utterance)
        self.previous_text = ""
        self.anchor = 0
        self.field = W.QLineEdit(self)
        self.field.setFont(self.font())
        self.field.setMaxLength(800)
        self.field.setPlaceholderText("Enter a command")
        self.field.setAccessibleName("Type a request")
        self.field.setStyleSheet(
            "QLineEdit{background:transparent;border:none;padding:0;color:#101010;font-size:16px;selection-background-color:#333332;selection-color:white}"
        )
        pal = self.field.palette()
        pal.setColor(G.QPalette.PlaceholderText, G.QColor("#4c4c49"))
        self.field.setPalette(pal)
        self.field.textEdited.connect(self.edited)
        self.field.textChanged.connect(self.layout_bar)
        self.field.returnPressed.connect(lambda: self.safe(self.submit))
        self.field.setContextMenuPolicy(Q.Qt.CustomContextMenu)
        self.field.customContextMenuRequested.connect(
            lambda pt: self.menu(self.field.mapToGlobal(pt))
        )
        self.mic = Glyph(
            self, "mic", getattr(commands, "mic_hint", "Voice or typing (Ctrl+D)")
        )
        self.mic.clicked.connect(self.toggle_live)
        self.stop = Glyph(self, "stop", "Stop (Escape)")
        self.stop.clicked.connect(self.cancel_current)
        self.dismiss = Glyph(self, "close", "Minimize")
        self.dismiss.setFixedSize(20, 20)
        self.dismiss.clicked.connect(self.minimize)
        self.dismiss.hide()
        self.stop.hide()
        self.info = W.QFrame(self)
        self.info.setObjectName("info")
        self.info.setStyleSheet("""
          QFrame#info{background:qlineargradient(x1:0,y1:0,x2:.7,y2:1, stop:0 rgba(255,255,254,249),stop:1 rgba(247,247,244,242));border:1px solid rgba(45,45,41,45);border-radius:20px}
          QLabel{color:#41413f;font-size:14px;background:transparent}
          QLabel#heading{color:#1c1c1a;font-size:16px;font-weight:600}
          QPushButton{min-height:18px;border-radius:14px;background:#eaeae8;color:#212121;font-size:13px;padding:6px 14px;border:1px solid transparent}
          QPushButton#act{background:#161615;color:white}
          QPushButton:hover{background:#dededb}
          QPushButton#act:hover{background:#393938}
          QPushButton:focus{border:1px solid #3e3e3c}
          QPushButton#act:focus{border:1px solid #adada9}
        """)
        col = W.QVBoxLayout(self.info)
        col.setContentsMargins(16, 15, 16, 14)
        col.setSpacing(9)
        self.heading = ReviewLabel()
        self.heading.setObjectName("heading")
        self.heading.setTextFormat(Q.Qt.PlainText)
        self.heading.setWordWrap(True)
        self.heading.hide()
        col.addWidget(self.heading)
        self.note = ReviewLabel()
        self.note.setTextFormat(Q.Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Q.Qt.TextSelectableByMouse)
        col.addWidget(self.note)
        self.rows = []
        self.row_action = None
        group = W.QVBoxLayout()
        group.setSpacing(3)
        for number in range(1, 9):
            row = ControlRow(self.info, number)
            row.clicked.connect(lambda _, n=number: self.select_row(n))
            row.hide()
            group.addWidget(row)
            self.rows.append(row)
        col.addLayout(group)
        buttons = W.QHBoxLayout()
        buttons.addStretch()
        self.back = W.QPushButton("Dismiss")
        self.back.clicked.connect(self.dismiss_info)
        buttons.addWidget(self.back)
        self.act = W.QPushButton()
        self.act.setObjectName("act")
        self.action = None
        self.act.clicked.connect(
            lambda: self.safe(self.action) if self.action else None
        )
        buttons.addWidget(self.act)
        col.addLayout(buttons)
        self.info.hide()
        self.voice_done.connect(self.transcribed)
        self.shortcuts = []
        for key, fn in [
            ("Escape", self.cancel_current),
            ("Ctrl+D", self.listen),
            ("Ctrl+Shift+D", self.toggle_live),
            ("Ctrl+/", self.help),
            ("Ctrl+G", self.guide),
            ("Ctrl+Q", self.close),
        ]:
            shortcut = W.QShortcut(G.QKeySequence(key), self)
            shortcut.activated.connect(fn)
            self.shortcuts.append(shortcut)
        self.field.setToolTip("Enter a request or press Ctrl+/ for commands")
        self.field.setFocus()
        self.layout_bar()

    def geometry_available(self):
        screen = self.screen() or W.QApplication.primaryScreen()
        return screen.availableGeometry()

    def place(self):
        g = self.geometry_available()
        x = (
            g.center().x() - self.width() // 2
            if not self.anchor
            else (g.left() if self.anchor < 0 else g.right() - self.width() + 1)
        )
        self.move(x, g.top() + 2)

    def layout_bar(self, *args):
        if not hasattr(self, "info"):
            return
        avail = self.geometry_available()
        stoppable = (
            self.busy()
            or self.live is not None
            or getattr(self, "watching", None) is not None
            or getattr(self, "handoff", None) is not None
            or getattr(self, "review", None) is not None
        )
        self.stop.setVisible(stoppable)
        self.mic.recording = self.cancel_voice is not None or self.live is not None
        self.mic.update()
        reserve = 88 if stoppable else 54
        visible = self.field.text() or (
            self.field.placeholderText() if self.live else ""
        )
        text_width = self.field.fontMetrics().horizontalAdvance(visible)
        width = min(
            max(300, text_width + reserve + 32, 392 if not self.info.isHidden() else 0),
            max(240, min(800, avail.width() - 48)),
        )
        self.field.setGeometry(42, 15, width - reserve - 20, 32)
        self.mic.move(width - (54 if stoppable else 20), 15)
        self.stop.move(width - 20, 15)
        self.dismiss.move(11, 2)
        self.info.setFixedWidth(width)
        self.note.setFixedWidth(width - 36)
        self.heading.setFixedWidth(width - 36)
        for label in (self.note, self.heading):
            if not label.isHidden():
                label.setMinimumHeight(max(0, label.heightForWidth(label.width())))
        h = self.info.heightForWidth(width) if not self.info.isHidden() else 0
        if h > 0:
            h = max(h, self.info.sizeHint().height())
            self.info.setGeometry(24, 62, width, h)
        self.setFixedSize(width + 48, 78 + max(0, h))
        if self.drag is None:
            self.place()
        self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        rect = Q.QRectF(25.2, 8.2, self.width() - 50.4, 45.6)
        p.setPen(Q.Qt.NoPen)
        for i in range(10, 0, -1):
            p.setBrush(G.QColor(24, 24, 20, 1 + i // 2))
            p.drawRoundedRect(rect.adjusted(-i, 4 - i, i, 4 + i), 23 + i, 23 + i)
        g = G.QLinearGradient(rect.topLeft(), rect.bottomRight())
        g.setColorAt(0, G.QColor(255, 255, 255, 237))
        g.setColorAt(0.55, G.QColor(247, 247, 245, 218))
        g.setColorAt(1, G.QColor(255, 255, 253, 238))
        settings = getattr(self, "preferences", None)
        if settings and settings.opacity:
            p.setBrush(G.QColor("#fcfcfa"))
        else:
            p.setBrush(g)
        p.setPen(
            G.QPen(G.QColor(30, 30, 26, 120 if self.isActiveWindow() else 48), 1.2)
        )
        p.drawRoundedRect(rect, 23, 23)
        p.setBrush(Q.Qt.NoBrush)
        p.setPen(G.QPen(G.QColor(255, 255, 255, 220), 1.2))
        p.drawRoundedRect(rect.adjusted(1.6, 1.6, -1.6, -1.6), 21, 21)

    def busy(self):
        return (
            self.cancel_voice is not None
            or self.request_cancel is not None
            or self.follow.isActive()
        )

    def select_row(self, number):
        if (
            self.row_action
            and self.info.isVisible()
            and self.rows[number - 1].isVisible()
        ):
            self.safe(lambda: self.row_action(number))

    def display(
        self, text, label=None, action=None, *, heading="", choices=(), select=None
    ):
        self.action = action
        self.heading.setText(heading)
        self.heading.setVisible(bool(heading))
        self.row_action = select
        for index, row in enumerate(self.rows):
            if index < len(choices):
                row.set_item(*choices[index])
                row.show()
            else:
                row.hide()
        self.act.setVisible(bool(label))
        self.act.setText(label or "")
        self.note.setText(text)
        self.info.show()
        self.layout_bar()

    def dismiss_info(self):
        self.clear_info()

    def clear_info(self):
        if self.busy():
            self.cancel_current()
        self.info.hide()
        self.row_action = None
        self.action = None
        self.layout_bar()
        self.field.setFocus()

    def safe(self, fn):
        try:
            fn()
        except (ValueError, OSError, RuntimeError) as exc:
            self.display("Stopped. " + str(exc))

    def help(self):
        self.guide()

    def submit(self):
        text = self.field.text().strip()
        if self.busy():
            self.cancel_current()
            return
        key = text.lower().rstrip(".?!")
        if not key or key in ("help", "commands", "?"):
            self.help()
            return
        if key in (
            "show guide",
            "guide",
            "open guide",
            "desktop guide",
            "open desktop guide",
            "show desktop guide",
        ):
            self.guide()
            return
        if key in (
            "stop",
            "cancel",
            "stop listening",
            "mute",
            "mute microphone",
            "stop please",
        ):
            self.cancel_current()
            self.field.clear()
            return
        self.dispatch(text)

    def dispatch(self, text):
        self.display("Choose a window to control, or open the guide with Ctrl+G.")

    def phase(self, gen, label):
        if gen == self.generation and self.cancel_voice is not None:
            self.field.setPlaceholderText(label)

    def next_utterance(self):
        if (
            self.talking
            and self.isVisible()
            and not self.isMinimized()
            and not self.field.text()
            and not self.busy()
        ):
            self.start_microphone(True)

    def stop_work(self):
        self.mute_live()
        self.generation += 1
        self.follow.stop()
        self.talking = False
        if self.request_cancel is not None:
            self.request_cancel.set()
            self.request_cancel = None
        if callable(getattr(self.commands, "clear_pointer", None)):
            self.commands.clear_pointer()
        if self.cancel_voice is not None:
            if not self.field.text():
                self.field.setText(self.previous_text)
            self.cancel_voice.set()
            self.cancel_voice = None
        self.field.setPlaceholderText("Enter a command")
        if self._guide is not None:
            self._guide.close()
            self._guide = None
        self.clear_info()

    def cancel_current(self):
        self.safe(self.stop_work)

    def edited(self, text):
        self.mute_live()
        if self.busy() or self._guide is not None:
            self.cancel_current()
        self.clear_info()

    def listen(self):
        from .voice import uses_wsl

        if self.live:
            self.mute_live()
            return
        if self.cancel_voice is not None or self.talking:
            self.cancel_current()
            return
        if self.busy() or self._guide is not None:
            self.cancel_current()
        if uses_wsl():
            self.start_live(once=True)
            return
        self.talking = bool(getattr(self.speech, "continuous", False))
        self.start_microphone(False)

    def toggle_live(self):
        self.start_live(once=False)

    def start_live(self, *, once):
        from .voice import LiveVoice

        if self.live:
            self.mute_live()
            return
        if self.busy() or self._guide is not None:
            self.cancel_current()
            return
        if self.field.text():
            self.display("Finish your typed request before starting live voice.")
            return
        session = self.live = LiveVoice(self, once=once)
        if hasattr(self, "preferences"):
            session.segmenter.silence_seconds = self.preferences.silence
        session.began.connect(self.live_began)
        session.status.connect(self.live_status)
        session.final.connect(self.live_final)
        session.ended.connect(self.live_ended)
        self.layout_bar()
        session.start()

    def mute_live(self):
        if self.live:
            self.live.end()

    def live_ended(self, message):
        if self.live is None or self.sender() is not self.live:
            return
        session, self.live = self.live, None
        session.deleteLater()
        self.field.setPlaceholderText("Enter a command")
        self.layout_bar()
        if message and not self.busy() and not getattr(self, "review", None):
            self.display(message)

    def live_status(self, text):
        if self.live is not None and self.sender() is self.live:
            self.field.setPlaceholderText(text)
            self.layout_bar()

    def live_began(self):
        if self.live is None or self.sender() is not self.live:
            return
        if self.busy():
            self.cancel_current()
        else:
            self.clear_info()

    def live_final(self, text):
        from .tasks import spoken

        if self.live is None or self.sender() is not self.live:
            return
        if (
            not self.isActiveWindow()
            or self.isMinimized()
            or self.busy()
            or self.field.text()
        ):
            self.mute_live()
            return
        clean = text.strip()
        if not clean:
            return
        if self.live.once:
            self.mute_live()
            self.field.setText(clean)
            self.display("Check the transcript. Press Enter to continue.")
            return
        key = clean.casefold().rstrip(" .!?")
        if key in ("mute", "stop listening", "mute microphone"):
            self.mute_live()
        elif key in ("stop", "stop please", "cancel", "pause"):
            self.cancel_current()
        else:
            # Never send a blank transcript to submit(), where Enter can confirm.
            self.safe(lambda: self.dispatch(spoken(clean)))

    def start_microphone(self, again):
        if not self.speech:
            self.talking = False
            self.display("Offline voice is unavailable. You can still type.")
            return
        self.previous_text = self.field.text()
        self.field.clear()
        self.field.setPlaceholderText("Listening…")
        self.cancel_voice = event = threading.Event()
        generation = self.generation
        if not again:
            self.info.hide()
        self.layout_bar()

        def work():
            try:
                if self.talking:
                    value = (
                        self.speech.utterance(
                            event,
                            lambda label: self.phase_changed.emit(generation, label),
                        )
                        or ""
                    )
                else:
                    value = self.speech.listen(seconds=5, cancel=event) or ""
                error = ""
            except Exception:
                value = ""
                error = "Check microphone permission and local speech setup."
            if not event.is_set():
                self.voice_done.emit(generation, value, error)

        threading.Thread(target=work, daemon=True).start()

    def transcribed(self, generation, value, error):
        if self.generation != generation or self.cancel_voice is None:
            return
        self.cancel_voice = None
        self.field.setPlaceholderText("Enter a command")
        self.field.setText(value or self.previous_text)
        self.layout_bar()
        if value and getattr(self.commands, "automatic_read", lambda _: False)(value):
            self.safe(self.submit)
        elif value:
            self.talking = False
            self.display("Check the transcript. Press Enter to continue.")
        else:
            self.talking = False
            if error or self.info.isHidden():
                self.display(error or "Voice paused. Tap the mic to continue.")
            self.layout_bar()

    def guide(self):
        self.cancel_current()
        self.clear_info()
        if self.guide_factory:
            self._guide = self.guide_factory()
            self._guide.show()
        else:
            self.display("Guide unavailable.")

    def minimize(self):
        self.cancel_current()
        self.showMinimized()

    def menu(self, pt):
        menu = style_menu(self.field.createStandardContextMenu(), self)
        if not self.field.text():
            for action in menu.actions():
                if not action.isEnabled() or action.isSeparator():
                    menu.removeAction(action)
        if menu.actions():
            menu.addSeparator()
        if not hasattr(self.commands, "examples"):
            menu.addAction("Commands\tCtrl+/", self.help)
        if hasattr(self, "settings"):
            menu.addAction("Settings\tCtrl+,", self.settings)
        for title, fn in [
            ("Desktop Guide     Ctrl+G", self.guide),
            ("Dictate once     Ctrl+D", self.listen),
            (
                "Mute live voice     Ctrl+Shift+D"
                if self.live
                else "Live voice     Ctrl+Shift+D",
                self.toggle_live,
            ),
            ("Minimize", self.minimize),
            ("Quit     Ctrl+Q", self.close),
        ]:
            menu.addAction(title.replace("     ", "\t"), fn)
        menu.exec_(pt)
        menu.deleteLater()

    def contextMenuEvent(self, event):
        self.menu(event.globalPos())

    def enterEvent(self, event):
        self.dismiss.show()

    def leaveEvent(self, event):
        self.dismiss.hide()

    def mousePressEvent(self, event):
        if event.button() == Q.Qt.LeftButton:
            self.drag = event.globalPos() - self.pos()

    def mouseMoveEvent(self, event):
        if self.drag is not None and event.buttons() & Q.Qt.LeftButton:
            self.move(event.globalPos() - self.drag)

    def mouseReleaseEvent(self, event):
        if self.drag is not None:
            g = self.geometry_available()
            dx = self.frameGeometry().center().x() - g.center().x()
            self.anchor = 0 if abs(dx) < g.width() / 4 else (-1 if dx < 0 else 1)
            self.drag = None
            self.place()

    def changeEvent(self, event):
        if (
            hasattr(self, "follow")
            and event.type() == Q.QEvent.WindowStateChange
            and self.isMinimized()
        ):
            self.cancel_current()
        super().changeEvent(event)

    def closeEvent(self, event):
        self.cancel_current()
        super().closeEvent(event)
