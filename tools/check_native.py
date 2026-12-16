"""Exercise only this test's disposable window, via the installed package."""

import ctypes as C
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time


def report(text, index):
    print(json.dumps([os.getpid(), text, index]), flush=True)


def windows_fixture(title):
    from PyQt5 import QtWidgets as W

    app = W.QApplication([])
    window = W.QWidget()
    window.setWindowTitle(title)
    layout = W.QVBoxLayout(window)
    note = W.QLineEdit()
    note.setAccessibleName("Note")
    layout.addWidget(note)
    tabs = W.QTabWidget()
    for label in ("Home", "Settings", "Preview"):
        tabs.addTab(W.QWidget(), label)
    layout.addWidget(tabs)

    def changed():
        report(note.text(), tabs.currentIndex())

    note.textChanged.connect(changed)
    tabs.currentChanged.connect(changed)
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
    bind("gtk_window_set_title", None, ptr, string)(window, title.encode())
    box = bind("gtk_box_new", ptr, integer, integer)(1, 5)
    add = bind("gtk_container_add", None, ptr, ptr)
    add(window, box)
    note = bind("gtk_entry_new", ptr)()
    add(box, note)
    accessible = bind("gtk_widget_get_accessible", ptr, ptr)(note)
    bind("atk_object_set_name", None, ptr, string)(accessible, b"Note")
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
    last = None
    while True:
        poll(0)
        value = read_text(note).decode(), current(tabs)
        if value != last:
            report(*value)
            last = value
        time.sleep(0.005)


def check():
    from unittest.mock import patch
    from desktop_control import access, control, identity
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    title = "Garden notes " + secrets.token_hex(6)
    child_env = dict(os.environ)
    child_env.pop("QT_QPA_PLATFORM", None)
    binary = sys.executable if access.windows else "/usr/bin/python3"
    child = subprocess.Popen(
        [binary, "-IB", str(Path(__file__).resolve()), "--fixture", title],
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

        bar = control.Desktop()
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

        with patch.object(access, "windows_list", return_value=[target]):
            submit("Use " + title)
            submit("Where do I write the note?")
            submit('Put "Tulips" there, then open Settings.')
            submit("")
            if not bar.review or bar.review.item["name"] != "Settings":
                raise RuntimeError(bar.note.text())
            submit("Actually, open Preview instead.")
            submit("")
            if "Tab selected." not in bar.note.text():
                raise RuntimeError(bar.note.text())
            actual = [events.get(timeout=5)[1:] for _ in range(2)]
            QTest.qWait(250)
            if actual != [["Tulips", 0], ["Tulips", 2]] or not events.empty():
                raise RuntimeError("Unexpected application changes")
            bar.close()
            print(json.dumps({"build": identity(), "verified": actual}))
    finally:
        child.terminate()
        child.wait(timeout=5)
        child.stdout.close()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        (windows_fixture if sys.platform == "win32" else gtk_fixture)(sys.argv[2])
    else:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        check()
