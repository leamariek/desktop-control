"""Selected-window operation for the local bar. Only review can produce Apply."""

import re, time, threading
from PyQt5 import QtCore as Q, QtWidgets as W
from desktop_control.capsule import Capsule
from desktop_control.glass import style_menu
from . import access, tasks, controls, badges, suggest
from .watch import Watch
from .preferences import PACE_SECONDS, Preferences, PreferencesDialog

NOTE_SECONDS = 60
NOTE = re.compile(
    r"(?:(?:add|put|place|pin|leave) (?:a )?note|note)"
    r"(?: (?:here|there|on (?:it|this|that)))?\s*[:,]\s*(.*)",
    re.I | re.S,
)
NOTE_CLEAR = {
    f"{verb} {what}"
    for verb in ("clear", "remove", "hide", "delete")
    for what in ("note", "notes", "the note", "my note")
}


class Desktop(Capsule):
    ready = Q.pyqtSignal(int, object, object)

    def __init__(self, *args, checkpoint=None, settings_path=None, **kwargs):
        self.settings_path = settings_path
        self.preferences = Preferences.load(settings_path)
        self.checkpoint = checkpoint
        self.foreground_ref = None
        self.resumable = False
        self.last_write = None
        self.handoff = None
        self.selected = None
        self.review = None
        self.waiting = None
        self.pointed = None
        self.annotated = None
        self.following = ""
        self.picker = None
        self.pending = None
        self.until = 0
        self.applying = False
        super().__init__(*args, **kwargs)
        self.marker = badges.AssistantPointer(self)
        self.labels = badges.Badges(self)
        self.annotation = badges.Note(self)
        self.catalog = None
        self.watching = None
        self.ready.connect(self.complete)
        self.expiry = Q.QTimer(self)
        self.expiry.timeout.connect(self.expire)
        self.expiry.start(400)
        self.countdown = Q.QTimer(self)
        self.countdown.setTimerType(Q.Qt.PreciseTimer)
        self.countdown.timeout.connect(self.countdown_tick)
        self.window_key = W.QShortcut("Ctrl+Shift+W", self)
        self.window_key.activated.connect(self.choose)
        self.settings_key = W.QShortcut("Ctrl+,", self)
        self.settings_key.activated.connect(self.settings)
        self.apply_appearance()
        W.QApplication.instance().applicationStateChanged.connect(self.focus_changed)
        from desktop_control.hotkey import register_hotkey

        self.alternate = register_hotkey(
            W.QApplication.instance(), "Ctrl+Shift+Space", self.shortcut_summon
        )

    def apply_appearance(self):
        self.field.setPlaceholderText(
            "Ask for guidance" if self.preferences.guidance_only else "Enter a command"
        )
        self.update()

    def settings(self):
        self.cancel_current()
        dialog = PreferencesDialog(self, self.preferences)
        if dialog.exec_() == W.QDialog.Accepted:
            settings = dialog.values()
            try:
                settings.save(self.settings_path)
            except OSError:
                self.display("Could not save settings. Previous choices are unchanged.")
            else:
                changed = settings.shortcut != self.preferences.shortcut
                self.preferences = settings
                self.apply_appearance()
                status = (
                    "Guidance only. Actions disabled."
                    if settings.guidance_only
                    else "Every change requires confirmation."
                )
                if changed:
                    status += " Restart to use the new shortcut."
                self.display(status, heading="Settings saved")
        dialog.deleteLater()
        self.field.setFocus()

    def listen(self):
        self.end_watch()
        if self.review and not self.live:
            self.clear_info()
        super().listen()

    def submit(self):
        if self.handoff and not self.field.text().strip() and self.info.isVisible():
            self.continue_handoff(self.handoff)
            return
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

    def shortcut_summon(self):
        if (
            self.isActiveWindow()
            and self.isVisible()
            and not self.isMinimized()
            and not self.busy()
            and not self.applying
            and not self.review
            and not self.live
            and not self.watching
            and not self.picker
        ):
            self.minimize()
            return
        reference = access.foreground()
        self.summon()
        if reference and not self.field.text():
            self.foreground_ref = reference, time.monotonic() + 30
            self.display(
                "Inspect the window you just left or choose another.",
                "Use this window",
                self.use_foreground,
            )

    def use_foreground(self):
        saved = self.foreground_ref
        self.cancel_current()
        if not saved or saved[1] <= time.monotonic():
            self.display(
                "The previous window is unavailable. Choose one to continue.",
                "Choose window",
                self.choose,
            )
            return

        def found(rows):
            if not rows or time.monotonic() >= saved[1]:
                self.display(
                    "The previous window is no longer available.",
                    "Choose window",
                    self.choose,
                )
            else:
                self.select(rows[0])

        self.launch_job(lambda event: access.resolve_foreground(event, saved[0]), found)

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
        if state != Q.Qt.ApplicationActive:
            self.end_watch("Focus changed. Choose the window again.")
            self.clear_marks()
            self.clear_note()
        if state != Q.Qt.ApplicationActive and (
            self.review or self.request_cancel is not None or self.live or self.handoff
        ):
            self.cancel_current()

    def expire(self):
        if self.handoff and self.handoff[1] <= time.monotonic():
            self.cancel_current()
            self.display("Window switch expired. The first step was verified.")
            return
        if self.last_write and self.last_write[1] <= time.monotonic():
            self.last_write = None
        if self.annotated and (
            self.annotated[2] <= time.monotonic() or self.annotated[0] != self.selected
        ):
            self.clear_note()
        if not self.watching and self.catalog and self.catalog[2] <= time.monotonic():
            self.clear_marks()
            if not self.field.text() and not self.busy():
                self.display(
                    "Numbers expired. Ask for “Show controls” to refresh them."
                )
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

    def dismiss_info(self):
        self.end_watch()
        self.clear_marks()
        self.clear_info()

    def clear_info(self):
        self.marker.hide()
        self.handoff = None
        if self.resumable:
            self.resumable = False
            self.checkpoint.clear()
        self.review = None
        self.following = ""
        super().clear_info()

    def busy(self):
        return self.waiting is not None or super().busy()

    def stop_work(self):
        self.countdown.stop()
        self.waiting = None
        self.back.setText("Dismiss")
        self.foreground_ref = None
        self.end_watch()
        self.last_write = None
        paused = self.resumable
        self.resumable = False
        self.clear_marks()
        self.clear_note()
        self.selected = self.review = self.pending = None
        self.following = ""
        interrupted = self.applying
        self.applying = False
        if self.picker:
            self.picker.close()
            self.picker = None
        super().stop_work()
        self.apply_appearance()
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
            self.last_write = None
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
        self.end_watch()
        self.handoff = None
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
        if t in {
            "use this window",
            "use this app",
            "use current window",
            "use the current window",
        }:
            self.use_foreground()
            return
        self.foreground_ref = None
        previous, catalog = self.pointed, self.catalog
        self.clear_marks()
        note = NOTE.fullmatch(text)
        if note:
            self.add_note(note[1], previous)
            return
        if t in NOTE_CLEAR:
            self.field.clear()
            self.display("Note cleared." if self.annotated else "No note to clear.")
            self.clear_note()
            return
        replace = re.fullmatch(
            r"(?:replace (?:that|it) with|change (?:that|it) to|make that) (.+)",
            text,
            re.I,
        )
        if replace or t in ("undo that", "undo my last edit", "undo last edit"):
            self.revise(replace[1] if replace else None)
            return
        if t in {
            "watch this window",
            "watch window",
            "watch controls",
            "watch for changes",
        }:
            if not self.selected or time.monotonic() >= self.until:
                self.choose(text)
                return
            self.field.clear()
            self.until = time.monotonic() + 120
            self.clear_marks()
            self.watching = Watch(self, self.selected)
            self.watching.updated.connect(self.watch_update)
            self.watching.stopped.connect(self.watch_stopped)
            self.display("Watching available controls…", heading=self.selected["title"])
            self.watching.start()
            return
        if t in controls.CLEAR:
            self.field.clear()
            self.clear_note()
            self.clear_info()
            return
        guidance = re.fullmatch(
            r"(?:guide me(?: to| through)?|help me find) (.{1,110})", text, re.I
        )
        if guidance:
            if not self.selected or self.until <= time.monotonic():
                self.choose(text)
                return
            self.suggest_control(guidance[1])
            return
        if t in controls.LIST or t in ("next controls", "more controls"):
            if not self.selected or self.until <= time.monotonic():
                self.choose("show controls")
            else:
                start = (
                    catalog[3] + len(catalog[1])
                    if catalog and t in ("next controls", "more controls")
                    else 0
                )
                self.list_controls(start, catalog[4] if start else None)
            return
        number = controls.index(t)
        if number is not None:
            if (
                not catalog
                or catalog[0] != self.selected
                or number >= len(catalog[1])
                or catalog[2] <= time.monotonic()
                or self.until <= time.monotonic()
            ):
                self.display(
                    "Ask for “Show controls” first, then choose a listed number."
                )
                return
            self.find_control(expected=catalog[1][number])
            return
        query = controls.question(text)
        if query:
            if self.selected and self.until > time.monotonic():
                self.find_control(query=query)
            else:
                self.choose(text)
            return
        if t == "resume":
            self.field.clear()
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
        if scoped:
            try:
                tasks.parse(scoped[2])
            except ValueError as error:
                self.display(str(error))
                return
            self.choose(scoped[2], scoped[1])
            return
        option = re.fullmatch(r"(?:turn|switch) it (on|off)", t)
        if option:
            if (
                not isinstance(previous, tasks.Field)
                or previous.item["kind"] != "toggle"
                or previous.window != self.selected
                or previous.expires <= time.time()
                or self.until <= time.monotonic()
            ):
                self.display("Locate the display setting first.")
                return
            self.prepare(
                tasks.Plan(f"Turn {option[1]} {previous.item['name']}"), previous.item
            )
            return
        if t.startswith("put "):
            if (
                not isinstance(previous, tasks.Field)
                or previous.item["kind"] != "type"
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
            r"^(?:click|type|write|scroll|press|open|highlight|show me|find|where is|where do i|turn|switch)\b",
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

    def clear_marks(self):
        self.pointed = self.catalog = None
        self.labels.hide()
        self.marker.hide()

    def clear_note(self):
        self.annotated = None
        self.annotation.hide()

    def add_note(self, text, previous):
        """Pin the user's own words beside the control located just before."""
        if (
            previous is None
            or previous.window != self.selected
            or previous.expires <= time.time()
            or self.until <= time.monotonic()
        ):
            self.display("Locate a control first, then add a note here.")
            return
        # A rejected note keeps both the located control and the draft to correct.
        self.pointed = previous
        text = text.strip()
        if len(text) > 1 and tasks.QUOTES.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        if not text or len(text) > 80 or not text.isprintable():
            self.display("Keep the note to one line of up to 80 characters.")
            return
        if not self.preferences.labels:
            self.display("On-screen labels are hidden. Show them in Settings to add notes.")
            return
        self.field.clear()
        if not self.annotation.place(previous.item, text):
            self.clear_note()
            self.display("This display does not report where the control is. No note was added.")
            return
        # The note replaces the pointer; the located control stays the follow-up target.
        self.annotated = previous.window, previous.item, time.monotonic() + NOTE_SECONDS
        self.display(
            f"Note shown for {NOTE_SECONDS} s. Say “Clear note” to remove it.",
            heading=controls.label(previous.item),
        )

    def revise(self, value):
        if (
            not self.last_write
            or self.last_write[1] <= time.monotonic()
            or self.selected != self.last_write[0].window
            or self.until <= time.monotonic()
        ):
            self.display("No recent verified text edit in this window.")
            return
        verified = self.last_write[0]
        if value is not None and value[0] in tasks.QUOTES:
            value, suffix = tasks.quoted(value)
            if suffix not in ("", ".", "!", "?"):
                self.display("Review a single replacement at a time.")
                return
        if value is not None:
            if (
                not value
                or value == verified.text
                or access.parse("Type " + value)[2] != value
            ):
                self.display("Enter different text for the replacement.")
                return
        self.launch_job(
            lambda event: access.Review(
                verified.window, value, event, previous=verified
            ),
            self.show_review,
        )

    def edited(self, text):
        self.end_watch()
        super().edited(text)

    def live_began(self):
        if self.live is None or self.sender() is not self.live:
            return
        self.end_watch()
        if self.request_cancel is not None and not self.applying:
            # Supersede a read-only probe without dropping the newly spoken correction.
            self.generation += 1
            self.request_cancel.set()
            self.request_cancel = self.pending = None
        super().live_began()

    def toggle_live(self):
        self.end_watch()
        super().toggle_live()

    def watch_update(self, items, summary):
        if (
            self.watching
            and self.sender() is self.watching
            and self.watching.window == self.selected
        ):
            self.clear_marks()
            self.show_controls(items, status=summary)

    def watch_stopped(self, message):
        if not self.watching or self.sender() is not self.watching:
            return
        self.watching.deleteLater()
        self.watching = None
        if message:
            self.selected = self.last_write = None
            self.clear_marks()
            self.display(message)
        self.layout_bar()

    def end_watch(self, message=""):
        if self.watching:
            self.watching.stop(message)

    def suggest_control(self, question):
        target = self.selected

        def lookup(event):
            items = access.inspect(target, event)
            matches = suggest.suggest(question, items, event)
            if not matches or event.is_set():
                return []
            current = access.inspect(target, event)
            return [item for item in matches if item in current]

        def present(matches):
            if not matches:
                self.display(
                    "No clear match in this window.",
                    "Show controls",
                    self.list_controls,
                )
                return
            # Suggestions only present a list. They never arm an action.
            self.show_controls(matches, suggested=True)

        self.launch_job(lookup, present)

    def list_controls(self, start=0, previous=None):
        target = self.selected
        self.launch_job(
            lambda event: access.inspect(target, event),
            lambda items: self.show_controls(
                items
                if previous is None
                else [row for row in previous if row in items],
                start,
            ),
        )

    def show_controls(self, items, start=0, suggested=False, status=""):
        items = controls.ordered(items)
        if not items:
            if status:
                self.display(
                    "No supported controls visible.",
                    heading="Watching · " + self.selected["title"],
                )
                return
            self.display(
                "No supported controls found. Choose another window.",
                "Choose window",
                self.choose,
            )
            return
        if start >= len(items):
            start = 0
        short = self.geometry_available().height() < 440
        capacity = max(1, min(8, (self.geometry_available().height() - 236) // 39))
        page = items[start : start + capacity]
        self.catalog = self.selected, page, time.monotonic() + 30, start, items
        rows = [
            (
                item["name"],
                ("on" if item["checked"] else "off")
                if item["kind"] == "toggle"
                else controls.KINDS[item["kind"]],
            )
            for item in page
        ]
        more = len(items) > capacity
        title = self.heading.fontMetrics().elidedText(
            self.selected["title"], Q.Qt.ElideMiddle, 175 if short else 260
        )
        if status:
            title = "Watching · " + title
            self.catalog = self.selected, page, self.watching.expires, start, items
        if more:
            counter = (
                str(start + 1) if len(page) == 1 else f"{start + 1}–{start + len(page)}"
            )
            title = f"{title}   ·   {counter} of {len(items)}"
        self.display(
            status
            or (
                "Possible match. Select a row to locate it."
                if suggested
                else "Select a control or say “Show one” to locate it."
            ),
            "More controls" if more else "Change window",
            (lambda: self.dispatch("More controls")) if more else self.choose,
            heading=title,
            choices=rows,
            select=lambda number: self.dispatch(f"Show {number}"),
        )
        if self.preferences.labels:
            self.labels.show(page)

    def find_control(self, query=None, expected=None):
        target = self.selected

        def find(event):
            items = access.inspect(target, event)
            choices = (
                controls.resolve(items, *query)
                if query
                else [i for i in items if i == expected]
            )
            if len(choices) != 1:
                return choices
            item = choices[0]
            if item["kind"] == "scroll":
                return "scroll"
            return controls.locate(target, item, event)

        def found(result):
            if result == "scroll":
                self.display("Try “Scroll up” or “Scroll down” to review a scroll.")
            elif isinstance(result, list):
                if not result:
                    self.display(
                        "No match in this window. Try “Show controls”.",
                        "Show controls",
                        self.list_controls,
                    )
                else:
                    self.show_controls(result)
            else:
                self.point(result)

        self.launch_job(find, found)

    def point(self, review):
        if self.selected != review.window:
            return
        self.pointed = review
        if self.preferences.labels:
            self.marker.reveal(review.item)
        hint = {
            "toggle": "Say “Turn it off” or “Turn it on” to review a change.",
            "type": "Say “Put” followed by your text and “there”.",
            "tab": "Say “Open it” to review this tab.",
            "click": "Say “Click it” to review this button.",
        }[review.item["kind"]]
        self.display(hint, heading=controls.label(review.item))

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
            self.field.setText(
                f"In {title}, {request}" if title and request else request
            )
            self.display(
                "No matching window. Check the exact title or choose another window."
                if title
                else "No compatible windows. Open an accessible app and try again.",
                "Check again" if title else "Choose window",
                lambda: self.choose(request, title),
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
            self.safe(lambda: self.dispatch(request))
        else:
            self.launch_job(lambda event: access.inspect(target, event), self.describe)

    def describe(self, items):
        if not items:
            self.selected = None
            self.display(
                "No supported controls are visible in this window.",
                "Choose window",
                self.choose,
            )
            return
        self.field.setFocus()
        self.show_controls(items)

    def show_review(self, review, following="", continuation=False):
        if self.selected != review.window:
            return
        if self.preferences.guidance_only:
            self.display(
                "Guidance only is on. No change was made.",
                heading=controls.label(review.item),
            )
            return
        if self.checkpoint:
            self.checkpoint.clear()
            if continuation:
                self.checkpoint.save(review)
                self.resumable = True
        if self.preferences.labels:
            self.marker.reveal(review.item)
        self.review = review
        self.following = following
        self.field.setFocus()
        label = review.item["name"] or "unnamed control"
        what = {
            "toggle": "Turn on" if review.direction > 0 else "Turn off",
            "type": "Type “" + review.text + "”",
            "click": "Click once",
            "tab": "Select tab",
            "scroll": "Scroll " + ("down" if review.direction > 0 else "up"),
        }[review.item["kind"]]
        if review.expected:
            change = (
                f"Replace “{review.expected}” with “{review.text}”"
                if review.text
                else f"Remove “{review.expected}”"
            )
            what = f"Undo edit · {change}" if review.undo else change
        later = f"\nNext for review · {following}" if following else ""
        prefix = "Step 1 verified. " if continuation else ""
        self.display(
            f"{prefix}{what}   ·   {label}{later}\nEnter confirms. Esc stops.",
            "Confirm",
            lambda: self.apply_review(review),
            heading=self.selected["title"],
        )

    def review_current(self, review):
        if (
            self.preferences.guidance_only
            or self.review is not review
            or self.selected != review.window
            or not self.info.isVisible()
            or self.field.text().strip()
            or self.stop.isDown()
            or self.back.isDown()
            or not self.isActiveWindow()
            or self.isMinimized()
            or W.QApplication.activeModalWidget()
            or W.QApplication.activePopupWidget()
            or self.busy()
        ):
            self.cancel_current()
            return False
        if review.expires <= time.time() or self.until <= time.monotonic():
            self.cancel_current()
            self.display("Review expired. Choose the window again.")
            return False
        return True

    def apply_review(self, review):
        if not self.review_current(review):
            return
        if self.resumable:
            self.checkpoint.clear()
            self.resumable = False
        seconds = PACE_SECONDS[self.preferences.pace]
        if seconds:
            # Keep the exact action and replace only the final confirmation hint.
            details = self.note.text().rpartition("\n")[0]
            self.waiting = review, details, seconds
            self.back.setText("Stop")
            self.countdown_tick()
            self.countdown.start(1000)
            return
        self._start_review(review)

    def countdown_tick(self):
        if not self.waiting:
            return
        review, details, seconds = self.waiting
        if seconds:
            self.waiting = review, details, seconds - 1
            self.display(
                f"{details}\nStarting in {seconds} s. Esc stops.",
                heading=review.window["title"],
            )
            return
        self.countdown.stop()
        self.waiting = None
        self.back.setText("Dismiss")
        if self.review_current(review):
            self._start_review(review)

    def _start_review(self, review):
        # A change can move controls, so a pinned position is no longer trusted.
        self.clear_note()
        self.marker.hide()
        self.review = None
        following, self.following = self.following, ""
        self.until = time.monotonic() + 120
        self.launch_job(
            lambda event: review.execute(event),
            lambda result: self.done(review, result, following),
            True,
        )

    def continue_handoff(self, saved):
        if (
            saved is not self.handoff
            or not self.isActiveWindow()
            or self.busy()
            or self.isMinimized()
            or time.monotonic() >= saved[1]
        ):
            self.cancel_current()
            return
        self.handoff = None
        self.choose(saved[0].command, saved[0].title)

    def done(self, review, result, following=""):
        kind = review.item["kind"]
        if kind == "type":
            self.last_write = (
                (review, time.monotonic() + 120)
                if result == "verified" and review.verified and not review.undo
                else None
            )
        if result == "verified" and following and review.window == self.selected:
            if isinstance(following, tasks.Handoff):
                # No values or authorization follow the user into the next window.
                self.last_write = None
                self.selected = None
                saved = self.handoff = (following, time.monotonic() + 30)
                self.display(
                    f"First step verified. Inspect {following.title} to review the next action?\n{following.command}",
                    "Continue",
                    lambda: self.continue_handoff(saved),
                    heading="Switch windows",
                )
                return
            self.prepare(tasks.Plan(following), continuation=True)
            return
        msg = {
            "toggle": "Setting change requested. Check its state before retrying.",
            "type": "Text requested. Check the field before retrying.",
            "scroll": "Scroll requested. Check the position before retrying.",
            "click": "Click requested. Check the result in the window.",
            "tab": "Tab selection requested. Check the selected tab.",
        }[kind]
        if result == "verified":
            msg = {
                "toggle": "Display setting verified.",
                "type": "Edit undone."
                if getattr(review, "undo", False)
                else "Text verified.",
                "scroll": "Scroll position verified.",
                "tab": "Tab selected.",
            }.get(kind, msg)
        self.display(
            msg + "\n" + review.window["title"] + "  ·  Esc disconnects.",
            "Change window",
            self.choose,
        )
