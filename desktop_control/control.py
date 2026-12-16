"""Selected-window operation for the local bar. Only review can produce Apply."""

import re, time, threading
from PyQt5 import QtCore as Q, QtWidgets as W
from desktop_control.capsule import Capsule
from desktop_control.glass import style_menu
from . import access


class Desktop(Capsule):
    ready = Q.pyqtSignal(int, object, object)

    def __init__(self, *args, **kwargs):
        self.selected = None
        self.review = None
        self.pointed = None
        self.picker = None
        self.pending = None
        self.until = 0
        self.applying = False
        super().__init__(*args, **kwargs)
        from .guide import Marker

        self.marker = Marker(self)
        self.ready.connect(self.complete)
        self.expiry = Q.QTimer(self)
        self.expiry.timeout.connect(self.expire)
        self.expiry.start(400)
        self.window_key = W.QShortcut("Ctrl+Shift+W", self)
        self.window_key.activated.connect(self.choose)
        W.QApplication.instance().applicationStateChanged.connect(self.focus_changed)
        from desktop_control.hotkey import register_hotkey

        self.alternate = register_hotkey(
            W.QApplication.instance(), "Ctrl+Shift+Space", self.summon
        )

    def summon(self):
        if self._guide is not None or self.review or self.busy() or self.picker:
            self.cancel_current()
        self.showNormal()
        self.place()
        self.raise_()
        self.activateWindow()
        if access.windows:
            import ctypes

            ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(int(self.winId())))
        self.field.setFocus()
        self.field.setCursorPosition(len(self.field.text()))

    def focus_changed(self, state):
        if state != Q.Qt.ApplicationActive and (self.review or self.applying):
            self.cancel_current()

    def expire(self):
        if (
            self.review
            and self.review.expires <= time.time()
            or self.selected
            and self.until <= time.monotonic()
            and not self.busy()
        ):
            self.cancel_current()
            self.display("Window selection expired. Choose a window again.")

    def clear_info(self):
        self.review = None
        super().clear_info()

    def stop_work(self):
        self.pointed = None
        self.marker.hide()
        self.selected = self.review = self.pending = None
        interrupted = self.applying
        self.applying = False
        if self.picker:
            self.picker.close()
            self.picker = None
        super().stop_work()
        if interrupted:
            self.display(
                "Stopped. Check the selected window for a partial result before retrying."
            )

    def launch_job(self, fn, callback, applying=False):
        if self.busy():
            return
        self.follow.stop()
        self.talking = False
        self.review = None
        self.generation += 1
        gen = self.generation
        event = self.request_cancel = threading.Event()
        self.applying = applying
        self.pending = callback
        self.field.clear()
        self.display(
            "Checking the result…" if applying else "Checking available controls…"
        )

        def run():
            try:
                result = fn(event)
            except Exception:
                result = None
            if not event.is_set():
                self.ready.emit(gen, event, result)

        threading.Thread(target=run, daemon=True).start()

    def complete(self, gen, event, result):
        if gen != self.generation or event is not self.request_cancel or event.is_set():
            return
        cb, self.pending = self.pending, None
        applied = self.applying
        self.request_cancel = None
        self.applying = False
        if result is None:
            self.selected = None
            self.display(
                "Could not verify the action. Check the window before retrying."
                if applied
                else "No unique accessible target. Check the label, visibility and empty field, then choose the window again.",
                "Choose window",
                self.choose,
            )
            return
        self.safe(lambda: cb(result))

    def dispatch(self, text):
        t = text.strip().rstrip("?!.,").casefold()
        previous, self.pointed = self.pointed, None
        self.marker.hide()
        if t == "open it":
            self.field.clear()
            if (
                previous
                and self.selected == previous.window
                and time.time() < previous.expires
            ):
                self.show_review(previous)
            else:
                self.display("Highlight a tab first.")
            return
        if t in (
            "control a window",
            "control window",
            "choose a window",
            "choose window",
            "select window",
            "select a window",
            "control an app",
        ):
            self.choose()
        elif re.match(r"^(?:click|type|write|scroll|press|open|highlight)\b", t):
            self.talking = False
            if not self.selected or time.monotonic() >= self.until:
                self.field.clear()
                self.display(
                    "Choose a visible window first. Then repeat the request.",
                    "Choose window",
                    self.choose,
                )
                return
            target = self.selected
            self.launch_job(
                lambda event: access.Review(target, text, event),
                self.point if t.startswith("highlight ") else self.show_review,
            )
        else:
            self.selected = self.review = None
            super().dispatch(text)

    def point(self, review):
        if review.item["kind"] != "tab" or self.selected != review.window:
            return
        self.pointed = review
        x, y = map(int, review.item["position"].split(","))
        app = W.QApplication.instance()
        screen = app.primaryScreen()
        ratio = screen.devicePixelRatio()
        if (
            len(app.screens()) == 1
            and app.platformName() in ("windows", "xcb")
            and screen.geometry().contains(round(x / ratio), round(y / ratio))
        ):
            self.marker.show_at(round(x / ratio), round(y / ratio))
        self.display(
            "Found "
            + review.item["name"]
            + ". Say or type “Open it” within 30 seconds to review."
        )

    def choose(self):
        self.cancel_current()
        self.launch_job(access.windows_list, self.show_windows)

    def show_windows(self, targets):
        if not targets:
            self.display("No compatible windows. Open an accessible app and try again.")
            return
        self.display(
            "Choose one window. Only supported controls in that window will be checked."
        )
        menu = W.QMenu(self)
        for target in targets:
            title = target["title"]
            if sum(t["title"] == title for t in targets) > 1:
                title += f" ({target['pid']})"
            act = menu.addAction(title.replace("&", "&&"))
            act.triggered.connect(lambda checked=False, w=target: self.select(w))
        self.picker = style_menu(menu, self)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.aboutToHide.connect(self.picker_closed)
        menu.popup(self.mapToGlobal(Q.QPoint(18, self.height() - 12)))

    def picker_closed(self):
        self.picker = None

    def select(self, target):
        self.selected = target
        self.until = time.monotonic() + 120
        self.launch_job(lambda event: access.inspect(target, event), self.describe)

    def describe(self, items):
        labels = []
        for item in items:
            name = item["name"]
            kind = item["kind"]
            if kind == "tab":
                labels.append("Highlight the " + name + " tab")
            if kind == "type":
                labels.append("Type in " + name + ": hello" if name else "Type hello")
            if kind == "click":
                labels.append("Click " + name)
            if kind == "scroll":
                labels.append("Scroll down")
        if not labels:
            self.selected = None
            self.display(
                "No supported empty fields, navigation buttons or scroll bars here.",
                "Choose window",
                self.choose,
            )
            return
        self.field.setFocus()
        self.display(
            self.selected["title"]
            + "\n"
            + "  ·  ".join(dict.fromkeys(labels))[:220]
            + "\nReview each action. Esc disconnects.",
            "Change window",
            self.choose,
        )

    def show_review(self, review):
        if self.selected != review.window:
            return
        self.review = review
        label = review.item["name"] or "unnamed control"
        what = {
            "type": "Type “" + review.text + "”",
            "click": "Click once",
            "tab": "Select tab",
            "scroll": "Scroll " + ("down" if review.direction > 0 else "up"),
        }[review.item["kind"]]
        self.display(
            f"{self.selected['title']}\n{what}   ·   {label}\nOnly confirm a reversible action. Esc stops.",
            "Confirm",
            lambda: self.apply_review(review),
        )

    def apply_review(self, review):
        if (
            self.review is not review
            or self.selected != review.window
            or not self.isActiveWindow()
            or self.isMinimized()
            or self.busy()
        ):
            self.cancel_current()
            return
        self.review = None
        self.until = time.monotonic() + 120
        self.launch_job(
            lambda event: review.execute(event),
            lambda result: self.done(review, result),
            True,
        )

    def done(self, review, result):
        msg = "Click requested. Check the result in the window."
        if result == "verified":
            msg = (
                "Text verified."
                if review.item["kind"] == "type"
                else "Scroll position verified."
            )
        if review.item["kind"] == "tab":
            msg = "Tab selected." if result == "verified" else "Check the selected tab."
        self.display(
            msg + "\n" + review.window["title"] + "  ·  Esc disconnects.",
            "Change window",
            self.choose,
        )
