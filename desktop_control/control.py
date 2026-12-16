"""Selected-window operation for the local bar. Only review can produce Apply."""

import re, time, threading
from PyQt5 import QtCore as Q, QtWidgets as W
from desktop_control.capsule import Capsule
from desktop_control.glass import style_menu
from . import access, tasks


class Desktop(Capsule):
    ready = Q.pyqtSignal(int, object, object)

    def __init__(self, *args, checkpoint=None, **kwargs):
        self.checkpoint = checkpoint
        self.resumable = False
        self.selected = None
        self.review = None
        self.pointed = None
        self.following = ""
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

    def listen(self):
        if self.review and not self.live:
            self.clear_info()
        super().listen()

    def submit(self):
        # Enter can only confirm an already visible, reviewed action.
        if (
            self.review
            and self.info.isVisible()
            and not self.field.text().strip()
            and not self.busy()
        ):
            self.apply_review(self.review)
            return
        super().submit()

    def summon(self):
        if (
            self._guide is not None
            or self.live
            or self.review
            or self.pointed
            or self.busy()
            or self.picker
        ):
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
        if state != Q.Qt.ApplicationActive and (
            self.review or self.applying or self.live
        ):
            self.cancel_current()

    def expire(self):
        if self.pointed and self.pointed.expires <= time.time():
            self.pointed = None
            self.marker.hide()
            self.display("Highlight expired. Ask me to locate the control again.")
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
        if self.resumable:
            self.resumable = False
            self.checkpoint.clear()
        self.review = None
        self.following = ""
        super().clear_info()

    def stop_work(self):
        paused = self.resumable
        self.resumable = False
        self.pointed = None
        self.marker.hide()
        self.selected = self.review = self.pending = None
        self.following = ""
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
        elif paused:
            self.display(
                "Stopped after step 1. Choose the same window and type Resume within two minutes."
            )

    def launch_job(self, fn, callback, applying=False):
        if self.busy():
            return
        self.follow.stop()
        self.talking = False
        self.review = None
        self.action = None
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
        text = re.sub(
            r"^(?:please |(?:can|could|would) you (?:please )?)",
            "",
            text.strip(),
            flags=re.I,
        )
        # Submission also covers dictation and programmatic changes, which do
        # not necessarily emit QLineEdit.textEdited.
        if self.resumable:
            self.clear_info()
        self.review = None
        self.following = ""
        text = re.sub(r"^actually[,\s]+", "", text, flags=re.I)
        redirect = re.fullmatch(r"(?:open|select) (.+?) instead[.?!]?", text, re.I)
        if redirect:
            text = tasks.navigation("Open " + redirect[1])
        t = text.rstrip("?!.,").casefold()
        previous, self.pointed = self.pointed, None
        self.marker.hide()
        if t == "resume":
            if not self.selected or time.monotonic() >= self.until:
                self.display("Choose the same window first, then type Resume.")
                return
            saved = self.checkpoint.take() if self.checkpoint else None
            if not saved:
                self.display("No pending navigation. Nothing was repeated.")
                return
            target = self.selected
            self.launch_job(
                lambda event: tasks.resume(target, saved, event), self.show_review
            )
            return
        # A title can itself contain commas or end in punctuation.
        scoped = re.fullmatch(
            r"(?:in|on) (.{1,110}?),\s*((?:click|type|write|scroll|press|open|highlight)\b.+)",
            text,
            re.I,
        )
        use = re.fullmatch(r"(?:use|control|choose|switch to) (.{1,110}?)", text, re.I)
        question = re.fullmatch(
            r"(?:where is|where's|find|show me) (.{1,74} tab)[.?!]?", text, re.I
        )
        if question:
            text = "Highlight " + question[1]
            t = text.casefold()
        if scoped:
            try:
                tasks.parse(scoped[2])
            except ValueError as error:
                self.display(str(error))
                return
            self.choose(scoped[2], scoped[1])
            return
        if t.startswith("put "):
            if (
                not isinstance(previous, tasks.Field)
                or previous.window != self.selected
                or time.time() >= previous.expires
                or time.monotonic() >= self.until
            ):
                self.display("Find the field again before entering text.")
                return
            try:
                plan = tasks.parse(text, previous)
            except ValueError as error:
                self.display(str(error))
                return
            self.prepare(plan, previous.item)
            return
        if t == "open it" or (previous and t in ("do it", "click it", "select it")):
            self.field.clear()
            if (
                previous
                and not isinstance(previous, tasks.Field)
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
            "control computer",
            "choose an app",
            "show windows",
        ):
            self.choose()
        elif use:
            self.choose("", use[1])
        elif re.match(
            r"^(?:click|type|write|scroll|press|open|highlight|show me|find|where is|where do i)\b",
            t,
        ):
            try:
                plan = tasks.parse(text)
            except ValueError as error:
                self.display(str(error))
                return
            if not self.selected or time.monotonic() >= self.until:
                self.choose(text)
            else:
                self.prepare(plan)
        else:
            self.selected = self.review = None
            super().dispatch(text)

    def point(self, review):
        if self.selected != review.window:
            return
        self.pointed = review
        if review.item.get("position"):
            self.show_marker(review.item["position"])
        hint = "Put “Tulips” there" if isinstance(review, tasks.Field) else "Open it"
        self.display(f"Found {review.item['name']}. Try “{hint}” within 30 seconds.")

    def show_marker(self, position):
        x, y = map(int, position.split(","))
        app = W.QApplication.instance()
        screen = app.primaryScreen()
        ratio = screen.devicePixelRatio()
        if (
            len(app.screens()) == 1
            and app.platformName() in ("windows", "xcb")
            and screen.geometry().contains(round(x / ratio), round(y / ratio))
        ):
            self.marker.show_at(round(x / ratio), round(y / ratio))

    def prepare(self, plan, expected=None, continuation=False):
        target = self.selected
        if plan.field is not None:

            def locate(event):
                item = access.match(access.inspect(target, event), "type", plan.field)
                return tasks.Field(target, item, time.time() + 30)

            self.launch_job(locate, self.point)
            return

        def inspect(event):
            review = access.Review(target, plan.first, event)
            if expected is not None and expected != review.item:
                raise ValueError("The field changed.")
            return review

        if plan.first.casefold().startswith("highlight "):
            self.launch_job(inspect, self.point)
        else:
            self.launch_job(
                inspect,
                lambda review: self.show_review(review, plan.following, continuation),
            )

    def choose(self, request="", title=""):
        self.cancel_current()
        self.launch_job(
            access.windows_list, lambda rows: self.show_windows(rows, request, title)
        )

    def show_windows(self, targets, request="", title=""):
        if title:
            targets = [w for w in targets if w["title"].casefold() == title.casefold()]
            if len(targets) == 1:
                self.select(targets[0], request)
                return
        if not targets:
            self.field.setText(request)
            self.display(
                "No matching window. Check the exact title or choose another window."
                if title
                else "No compatible windows. Open an accessible app and try again.",
                "Choose window",
                lambda: self.choose(request),
            )
            return
        generation = self.generation
        self.display(
            "Choose the window for this request."
            if request
            else "Choose one window to inspect."
        )
        menu = W.QMenu(self)
        for target in targets:
            title = target["title"]
            if sum(t["title"] == title for t in targets) > 1:
                title += f" ({target['pid']})"
            act = menu.addAction(title.replace("&", "&&"))
            act.triggered.connect(
                lambda checked=False, w=target: (
                    self.select(w, request) if generation == self.generation else None
                )
            )
        self.picker = style_menu(menu, self)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.aboutToHide.connect(self.picker_closed)
        menu.popup(self.mapToGlobal(Q.QPoint(18, self.height() - 12)))

    def picker_closed(self):
        self.picker = None

    def select(self, target, request=""):
        self.selected = target
        self.until = time.monotonic() + 120
        if request:
            self.prepare(tasks.parse(request))
        else:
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
                "No supported fields, tabs, navigation buttons or scroll bars here.",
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

    def show_review(self, review, following="", continuation=False):
        if self.selected != review.window:
            return
        if self.checkpoint:
            self.checkpoint.clear()
            if continuation:
                self.checkpoint.save(review)
                self.resumable = True
        self.review = review
        self.following = following
        self.field.setFocus()
        label = review.item["name"] or "unnamed control"
        what = {
            "type": "Type “" + review.text + "”",
            "click": "Click once",
            "tab": "Select tab",
            "scroll": "Scroll " + ("down" if review.direction > 0 else "up"),
        }[review.item["kind"]]
        later = f"\nNext for review · {following}" if following else ""
        prefix = "Step 1 verified. " if continuation else ""
        self.display(
            f"{self.selected['title']}\n{prefix}{what}   ·   {label}{later}\nEnter confirms. Esc stops.",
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
        if self.resumable:
            self.checkpoint.clear()
            self.resumable = False
        self.review = None
        following, self.following = self.following, ""
        self.until = time.monotonic() + 120
        self.launch_job(
            lambda event: review.execute(event),
            lambda result: self.done(review, result, following),
            True,
        )

    def done(self, review, result, following=""):
        kind = review.item["kind"]
        if result == "verified" and following and review.window == self.selected:
            self.prepare(tasks.Plan(following), continuation=True)
            return
        msg = {
            "type": "Text requested. Check the field before retrying.",
            "scroll": "Scroll requested. Check the position before retrying.",
            "click": "Click requested. Check the result in the window.",
            "tab": "Tab selection requested. Check the selected tab.",
        }[kind]
        if result == "verified":
            msg = {
                "type": "Text verified.",
                "scroll": "Scroll position verified.",
                "tab": "Tab selected.",
            }.get(kind, msg)
        self.display(
            msg + "\n" + review.window["title"] + "  ·  Esc disconnects.",
            "Change window",
            self.choose,
        )
