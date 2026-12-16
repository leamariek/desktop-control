"""Exercise only this test's disposable window, via the installed package."""

import ctypes as C
import argparse
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time
import tempfile


def resets():
    ready = threading.Event()

    def reader():
        for command in sys.stdin:
            if command.strip() == "reset":
                ready.set()
        # The disposable window must not outlive a failed parent test.
        os._exit(0)

    threading.Thread(target=reader, daemon=True).start()
    return ready


def report(text, index):
    print(json.dumps([os.getpid(), text, index]), flush=True)


def windows_fixture(title):
    from PyQt5.QtCore import Qt
    from PyQt5 import QtWidgets as W

    app = W.QApplication([])
    window = W.QWidget()
    window.setAttribute(Qt.WA_ShowWithoutActivating)
    window.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
    window.setWindowTitle(title)
    layout = W.QVBoxLayout(window)
    note = W.QLineEdit()
    note.setAccessibleName("Note")
    layout.addWidget(note)
    dark = W.QCheckBox("Dark mode")
    dark.setAccessibleName("Dark mode")
    layout.addWidget(dark)
    tabs = W.QTabWidget()
    for label in ("Home", "Settings", "Preview"):
        tabs.addTab(W.QWidget(), label)
    layout.addWidget(tabs)

    def changed():
        report(note.text(), tabs.currentIndex())

    note.textChanged.connect(changed)
    tabs.currentChanged.connect(changed)
    dark.toggled.connect(
        lambda state: report("on" if state else "off", tabs.currentIndex())
    )
    from PyQt5.QtCore import QTimer

    pending = resets()

    def reset():
        if pending.is_set():
            pending.clear()
            note.blockSignals(True)
            tabs.blockSignals(True)
            note.clear()
            tabs.setCurrentIndex(0)
            note.blockSignals(False)
            tabs.blockSignals(False)
            changed()

    timer = QTimer(window)
    timer.timeout.connect(reset)
    timer.start(20)
    window.show()
    changed()
    app.exec_()


def gtk_fixture(title):
    # GTK3 through the system C ABI, without requiring Python GI bindings.
    lib = C.CDLL("libgtk-3.so.0")
    ptr, integer, string = C.c_void_p, C.c_int, C.c_char_p

    def bind(name, result, *types):
        func = getattr(lib, name)
        func.restype = result
        func.argtypes = types
        return func

    bind("gtk_init", None, ptr, ptr)(None, None)
    window = bind("gtk_window_new", ptr, integer)(0)
    bind("gtk_window_set_focus_on_map", None, ptr, integer)(window, 0)
    bind("gtk_window_set_title", None, ptr, string)(window, title.encode())
    box = bind("gtk_box_new", ptr, integer, integer)(1, 5)
    add = bind("gtk_container_add", None, ptr, ptr)
    add(window, box)
    note = bind("gtk_entry_new", ptr)()
    add(box, note)
    accessible = bind("gtk_widget_get_accessible", ptr, ptr)(note)
    bind("atk_object_set_name", None, ptr, string)(accessible, b"Note")
    dark = bind("gtk_check_button_new_with_label", ptr, string)(b"Dark mode")
    add(box, dark)
    is_checked = bind("gtk_toggle_button_get_active", integer, ptr)
    last_dark = False
    tabs = bind("gtk_notebook_new", ptr)()
    add(box, tabs)
    label = bind("gtk_label_new", ptr, string)
    append = bind("gtk_notebook_append_page", integer, ptr, ptr, ptr)
    for name in (b"Home", b"Settings", b"Preview"):
        append(tabs, label(b"Test page"), label(name))
    bind("gtk_widget_show_all", None, ptr)(window)
    read_text = bind("gtk_entry_get_text", string, ptr)
    current = bind("gtk_notebook_get_current_page", integer, ptr)
    poll = bind("gtk_main_iteration_do", integer, integer)
    write = bind("gtk_entry_set_text", None, ptr, string)
    switch = bind("gtk_notebook_set_current_page", None, ptr, integer)
    pending = resets()
    last = None
    while True:
        poll(0)
        if bool(is_checked(dark)) != last_dark:
            last_dark = bool(is_checked(dark))
            report("on" if last_dark else "off", current(tabs))
        if pending.is_set():
            pending.clear()
            write(note, b"")
            switch(tabs, 0)
        value = read_text(note).decode(), current(tabs)
        if value != last:
            report(*value)
            last = value
        time.sleep(0.001)


def synthesize():
    from desktop_control import voice

    command = ["ffmpeg"]
    if sys.platform == "win32" and os.getenv("DESKTOP_CONTROL_WSL_DISTRO"):
        command = voice.worker_command()[:4] + command
    phrases = [
        "Where do I write the note?",
        "Put tulips there, then open settings.",
        "Actually open Preview instead.",
        "Stop.",
    ]
    return [
        subprocess.check_output(
            [
                *command,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "flite=text=" + phrase.replace(",", r"\,") + ":voice=slt",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-f",
                "s16le",
                "pipe:1",
            ],
            timeout=15,
        )
        + bytes(640 * 35)
        for phrase in phrases
    ]


def check(trials, scratch, spoken=False, handoff=False):
    from unittest.mock import patch
    from desktop_control import access, control, identity, tasks, voice
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    samples = synthesize() if spoken else []
    title = "Garden notes " + secrets.token_hex(6)
    child_env = dict(os.environ)
    child_env.pop("QT_QPA_PLATFORM", None)
    binary = sys.executable if access.windows else "/usr/bin/python3"
    if not access.windows:
        # Bind GTK to the same accessibility bus as the test, even with two
        # independent D-Bus sessions sharing a WSLg display.
        child_env["AT_SPI_BUS_ADDRESS"] = subprocess.check_output(
            [
                binary,
                "-IB",
                "-c",
                "import dbus;print(dbus.SessionBus().get_object('org.a11y.Bus','/org/a11y/bus').GetAddress(dbus_interface='org.a11y.Bus'))",
            ],
            text=True,
            timeout=5,
        ).strip()
    article = None
    child = subprocess.Popen(
        [binary, "-IB", str(Path(__file__).resolve()), "--fixture", title],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=child_env,
    )
    events = queue.Queue()

    def read():
        for line in child.stdout:
            events.put(json.loads(line))

    threading.Thread(target=read, daemon=True).start()
    try:
        # A Windows venv launcher can have a different PID from the GUI process.
        pid, text, index = events.get(timeout=8)
        if not isinstance(pid, int) or pid <= 0 or [text, index] != ["", 0]:
            raise RuntimeError("Unexpected initial state")
        target = None
        for _ in range(8):
            QTest.qWait(350)
            rows = access.windows_list(threading.Event(), only=pid)
            matches = [r for r in rows if r["title"] == title and r["pid"] == pid]
            if len(matches) == 1:
                target = matches[0]
                break
        if target is None:
            raise RuntimeError("Test window is unavailable on the accessibility bus")

        checkpoint = tasks.Checkpoint(Path(scratch) / "navigation.json")
        bar = control.Desktop(checkpoint=checkpoint)
        bar.show()
        bar.activateWindow()

        def wait():
            end = time.monotonic() + 12
            while bar.busy() and time.monotonic() < end:
                QTest.qWait(15)
            if bar.busy() or bar.selected != target:
                raise RuntimeError(bar.note.text())

        def submit(text):
            if text:
                bar.edited(text)
            elif not bar.review:
                raise RuntimeError(bar.note.text())
            bar.field.setText(text)
            bar.submit()
            wait()

        def until(test, timeout=20):
            end = time.monotonic() + timeout
            while not test() and time.monotonic() < end:
                QTest.qWait(10)
            if not test():
                raise RuntimeError(f"Timed out in the test app. {bar.note.text()}")

        def speak(which):
            if bar.live is None:
                with patch.object(voice.LiveVoice, "open_device") as simulated:
                    bar.toggle_live()
                    until(lambda: simulated.called or not bar.live)
                    if not simulated.called:
                        raise RuntimeError("Offline test recognizer unavailable")
            received = []
            bar.live.final.connect(received.append)
            bar.live.feed(samples[which])
            until(lambda: received or not bar.live)
            if not received:
                raise RuntimeError("No final voice result")
            if which == 3:
                if bar.live or bar.selected or bar.review:
                    raise RuntimeError("Voice Stop did not disconnect")
            else:
                wait()

        def trial(number):
            nonlocal bar
            start = time.monotonic()
            submit("Use " + title)
            submit("Watch this window")
            until(lambda: bar.catalog is not None)
            if not bar.watching or not any(i["name"] == "Note" for i in bar.catalog[1]):
                raise RuntimeError("Watch did not find the note field.")
            selected = time.monotonic()
            if spoken:
                speak(0)
            else:
                submit("Where do I write the note?")
            if not bar.pointed or bar.pointed.item["name"] != "Note":
                raise RuntimeError("A different field was highlighted.")
            pointed = time.monotonic()
            if spoken:
                speak(1)
            else:
                submit('Put "Tulips" there, then open Settings.')
            if (
                not bar.review
                or bar.review.text.lower() != "tulips"
                or not events.empty()
            ):
                raise RuntimeError("Wrong review or effect before confirmation")
            expected = bar.review.text
            submit("")
            if not bar.review or bar.review.item["name"] != "Settings":
                raise RuntimeError(bar.note.text())
            stop_ms = None
            if number % 2 == 0:
                interrupt = time.monotonic()
                bar.stop.click()
                QTest.qWait(2)
                stop_ms = round(1000 * (time.monotonic() - interrupt), 1)
                if bar.review or bar.selected or bar.busy():
                    raise RuntimeError("Stop did not invalidate the review.")
                bar.close()
                bar.deleteLater()
                bar = control.Desktop(checkpoint=tasks.Checkpoint(checkpoint.path))
                bar.show()
                bar.activateWindow()
                submit("Use " + title)
                submit("Resume")
                if not bar.review or bar.review.item["name"] != "Settings":
                    raise RuntimeError(bar.note.text())
            if spoken:
                speak(2)
            else:
                submit("Actually, open Preview instead.")
            if not bar.review or bar.review.item["name"] != "Preview":
                raise RuntimeError("Did not replace the pending destination.")
            submit("")
            if "Tab selected." not in bar.note.text():
                raise RuntimeError(bar.note.text())
            actual = [events.get(timeout=5)[1:] for _ in range(2)]
            completed = time.monotonic()
            if number % 2 == 0:
                submit("Resume")
                if bar.review:
                    raise RuntimeError("Resume was reusable.")
            QTest.qWait(250)
            if spoken:
                speak(3)
                if number == 1 and voice.uses_wsl():
                    with patch.object(voice.LiveVoice, "open_device") as mock_device:
                        bar.listen()
                        until(lambda: mock_device.called or not bar.live)
                        if not bar.live or not bar.live.once:
                            raise RuntimeError("Bridge dictation was unavailable")
                        bar.live.feed(samples[0].ljust(160000, b"\x00"))
                        until(lambda: not bar.live)
                        if not bar.field.text() or bar.selected or bar.review:
                            raise RuntimeError(
                                "Single-clip dictation did not stay in the input"
                            )
                        bar.field.clear()
            if actual != [[expected, 0], [expected, 2]] or not events.empty():
                raise RuntimeError("Unexpected application changes")
            if not spoken and number % 2:
                submit('Replace that with "Roses"')
                submit("")
                submit("Undo that")
                submit("")
                edits = [events.get(timeout=5)[1:] for _ in range(2)]
                if edits != [["Roses", 2], [expected, 2]]:
                    raise RuntimeError("Incorrect replacement or undo")
                submit("Undo that")
                if bar.review or not events.empty():
                    raise RuntimeError("Undo was repeated")
            if not spoken:
                submit("Where do I turn on dark mode?")
                if not bar.pointed or bar.pointed.item["kind"] != "toggle":
                    raise RuntimeError("The fixture setting was not located")
                submit("Turn it on")
                if not bar.review or bar.review.item["checked"]:
                    raise RuntimeError("Wrong setting review")
                submit("")
                if (
                    events.get(timeout=5) != [pid, "on", 2]
                    or "verified" not in bar.note.text()
                ):
                    raise RuntimeError("Unexpected setting state")
                submit("Turn on dark mode")
                submit("")
                submit("Turn off dark mode")
                submit("")
                if events.get(timeout=5) != [pid, "off", 2] or not events.empty():
                    raise RuntimeError("Setting was toggled more than once")
            print(
                json.dumps(
                    {
                        "trial": number,
                        "speech": spoken,
                        "verified": actual,
                        "stop_ms": stop_ms,
                        "locate_ms": round((pointed - selected) * 1000, 1),
                        "total_ms": round((completed - start) * 1000, 1),
                    }
                ),
                flush=True,
            )

        if handoff:
            dest_title = "Presentation " + secrets.token_hex(6)
            article = subprocess.Popen(
                [binary, "-IB", str(Path(__file__).resolve()), "--fixture", dest_title],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                env=child_env,
            )
            updates = queue.Queue()

            def read_second():
                for line in article.stdout:
                    updates.put(json.loads(line))

            threading.Thread(target=read_second, daemon=True).start()
            other_pid, text, index = updates.get(timeout=8)
            if (
                not isinstance(other_pid, int)
                or other_pid <= 0
                or other_pid == pid
                or [text, index] != ["", 0]
            ):
                raise RuntimeError("Invalid second window")
            QTest.qWait(700)
            candidates = access.windows_list(threading.Event(), only=other_pid)
            (destination,) = [
                w
                for w in candidates
                if w["title"] == dest_title and w["pid"] == other_pid
            ]
            with patch.object(
                access, "windows_list", return_value=[target, destination]
            ):
                for n in range(trials):
                    if n:
                        for fixture, activity, who in (
                            (child, events, pid),
                            (article, updates, other_pid),
                        ):
                            print("reset", file=fixture.stdin, flush=True)
                            if activity.get(timeout=5) != [who, "", 0]:
                                raise RuntimeError("Reset failed")
                        QTest.qWait(100)
                    submit(
                        f'In {title}, type in Note: "Garden" then in {dest_title}, open Preview'
                    )
                    bar.submit()
                    until(lambda: not bar.busy())
                    if (
                        not bar.handoff
                        or bar.review
                        or bar.selected
                        or not updates.empty()
                    ):
                        raise RuntimeError("Unexpected transition to the second window")
                    if events.get(timeout=5) != [pid, "Garden", 0]:
                        raise RuntimeError("Unexpected source edit")
                    bar.submit()
                    until(lambda: not bar.busy())
                    if (
                        bar.selected != destination
                        or not bar.review
                        or bar.review.item["name"] != "Preview"
                    ):
                        raise RuntimeError("No valid destination review")
                    if not updates.empty():
                        raise RuntimeError("Unapproved destination change")
                    bar.submit()
                    until(lambda: not bar.busy())
                    if (
                        updates.get(timeout=5) != [other_pid, "", 2]
                        or not events.empty()
                    ):
                        raise RuntimeError("Unexpected effect in either window")
                    print(
                        json.dumps(
                            {
                                "trial": n + 1,
                                "handoff": True,
                                "source": ["Garden", 0],
                                "destination": ["", 2],
                            }
                        ),
                        flush=True,
                    )
            bar.close()
            return

        with patch.object(access, "windows_list", return_value=[target]):
            print(json.dumps({"build": identity()}), flush=True)
            for number in range(1, trials + 1):
                if number > 1:
                    print("reset", file=child.stdin, flush=True)
                    if events.get(timeout=5) != [pid, "", 0]:
                        raise RuntimeError("Disposable window did not reset")
                    QTest.qWait(100)
                trial(number)
            bar.close()
    finally:
        if article:
            article.terminate()
            article.wait(timeout=5)
            article.stdout.close()
            article.stdin.close()
        child.terminate()
        child.wait(timeout=5)
        child.stdout.close()
        child.stdin.close()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        (windows_fixture if sys.platform == "win32" else gtk_fixture)(sys.argv[2])
    else:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        parser = argparse.ArgumentParser(description=__doc__)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--handoff", action="store_true", help="Verify two disposable windows."
        )
        mode.add_argument(
            "--speech",
            action="store_true",
            help="Use FFmpeg synthetic voice instead of typing.",
        )
        parser.add_argument("--trials", type=int, choices=range(1, 51), default=1)
        options = parser.parse_args()
        with tempfile.TemporaryDirectory() as folder:
            check(options.trials, folder, options.speech, options.handoff)
