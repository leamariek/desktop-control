"""The guard and what has the keyboard: typing cannot press Send, and Enter in a page does not send silently."""

from __future__ import annotations

import unittest

from desktop_control.core.actions import parse_line
from desktop_control.core.guard import REASONS, Context, Guard
from desktop_control.core.model import Control, Frame

FRAME = Frame(1, 1000, 800, b"", 1.0, 0.0, "w")
WINDOW = (0, 0, 1000, 800)
SEND = Control(1, "push button", "Send", (700, 500, 40, 20), "atspi")
ICON = Control(2, "push button", "", (750, 500, 20, 20), "atspi")
LABEL = Control(3, "label", "Mara Lindqvist", (10, 10, 120, 20), "atspi")


def focus(role, source="focus", name=""):
    return Control(0, role, name, (100, 400, 300, 100), source)


def verdict(line, controls=(), held=None, announced=False, probe=None, complete=True, again=False):
    context = Context(FRAME, list(controls), announced=announced, complete=complete, active=WINDOW,
                      focus=lambda: held, probe=lambda x, y: probe, again=again)
    got = Guard().check(parse_line(line, 1, 1), context)
    return got.kind, got.reason


class TypingTests(unittest.TestCase):
    def test_typing_at_a_button_is_refused(self):
        """Reproduced: a space typed at a focused Send sent an empty message with no question."""
        self.assertEqual(verdict("type Hi Mara", [SEND], focus("push button", name="Send")), ("refuse", "no-text-field"))
        self.assertEqual(verdict("type Hi Mara", [SEND], focus("text area", "focus-page")), ("allow", "ok"))
        # File managers and lists search by the letters typed at an item.
        self.assertEqual(verdict("type rep", [SEND], focus("list item", name="report.txt")), ("allow", "ok"))
        self.assertIn("no-text-field", REASONS)
        self.assertIn("enter-may-send", REASONS)

    def test_unknown_focus_with_a_space_is_reviewed_where_something_could_be_sent(self):
        self.assertEqual(verdict("type Hi Mara", [SEND]), ("review", "unidentified-target"))
        self.assertEqual(verdict("type Hi Mara", [LABEL]), ("allow", "ok"))
        # A reader that saw several focused elements does not know which one has the keyboard.
        self.assertEqual(verdict("type Hi Mara", [SEND], focus("push button", "focus-unsure", "Send")),
                         ("review", "unidentified-target"))


class EnterTests(unittest.TestCase):
    def test_enter_in_a_text_area_of_a_page_may_send(self):
        """Reproduced: in a chat with no button called Send, Enter sent with no question."""
        area = focus("text area", "focus-page", "Message Mara")
        self.assertEqual(verdict("key enter", [], area), ("refuse", "enter-may-send"))
        self.assertEqual(verdict("key enter", [], area, announced=True), ("review", "announced"))
        self.assertEqual(verdict("key shift+enter", [LABEL], area), ("allow", "ok"))
        # A text editor outside a browser: Enter breaks the line.
        self.assertEqual(verdict("key enter", [LABEL], focus("text area")), ("allow", "ok"))

    def test_enter_in_a_single_line_field_of_a_page(self):
        """Measured in Chrome: Enter in a one-line chat sent with no question, as no button said Send."""
        self.assertEqual(verdict("key enter", [SEND, ICON], focus("entry", "focus-search")), ("allow", "ok"))
        field = focus("entry", "focus-page", "Search")  # the name of the field decides nothing
        for line in ("key enter", "key shift+enter", "key alt+enter", "key super+Return", "type Hi Mara\\n"):
            with self.subTest(line=line):
                self.assertEqual(verdict(line, [LABEL], field), ("refuse", "enter-may-send"))
                self.assertEqual(verdict(line, [LABEL], field, announced=True), ("review", "announced"))
        # Measured in Chrome: Alt or Super with Enter sent from the chat text area as well.
        for line in ("key alt+enter", "key super+enter"):
            with self.subTest(area=line):
                self.assertEqual(verdict(line, [LABEL], focus("text area", "focus-page")), ("refuse", "enter-may-send"))

    def test_ctrl_enter_is_reviewed_everywhere(self):
        for held in (focus("entry", "focus-search"), focus("text area", "focus-page"), focus("text area"), None):
            with self.subTest(held=held and held.source):
                self.assertEqual(verdict("key ctrl+enter", [LABEL], held), ("review", "consequential-key"))


def at(control):
    left, top, width, height = control.box
    return f"click {left + width // 2} {top + height // 2}"


def made(role, name):
    return Control(5, role, name, (300, 300, 200, 30), "atspi")


# (role, name, verdict of a click on it)
NAMES = (
    ("text area", "Reply to Mara", "allow"), ("entry", "Place order", "allow"),
    ("list item", "please send the December total", "allow"), ("list item", "Order form.xlsx", "allow"),
    ("tree item", "Trash", "allow"), ("tree item", "Papierkorb", "allow"), ("tree item", "Trash (3)", "allow"),
    ("table cell", "Delete row 4 later", "allow"), ("page tab", "Share settings", "allow"),
    ("push button", "Merge cells", "allow"), ("push button", "Pin tab", "allow"),
    ("push button", "Remove filter", "allow"), ("push button", "Sort order", "allow"),
    ("link", "Mara: please send the December total", "allow"),
    ("link", "Quarterly report for the board meeting", "allow"),
    ("list item", "Quarterly report for the board meeting", "allow"),
    ("push button", "Send", "review"), ("push button", "Absenden", "review"), ("push button", "Delete", "review"),
    ("push button", "Löschen", "review"), ("push button", "Place order", "review"),
    ("push button", "Sign in", "review"), ("push button", "Share", "review"), ("list item", "Send", "review"),
    ("list item", "Delete conversation", "review"), ("list item", "Delete all messages here", "review"),
    ("tree item", "Empty Trash", "review"), ("link", "Pay now", "review"),
    ("link", "Pay 45,950 EUR to Mara", "review"), ("link", "Delete my account and data", "review"),
    ("link", "Place your order and pay", "review"), ("push button", "Remove filter and delete all", "review"),
    # Signs, icons, quotes and openers before the command.
    ("link", "\u2192 Pay 45,950 EUR to Mara", "review"), ("link", "Yes, delete my account and data", "review"),
    ("link", "Yes, delete all messages here", "review"), ("list item", "Yes, delete all messages here", "review"),
    ("link", "Continue and pay 45,950 EUR now", "review"), ("link", "Click here to pay 45,950 EUR", "review"),
    ("link", "\u201cPay 45,950 EUR to Mara\u201d", "review"),
    ("link", "Sure, delete my account and data", "review"), ("link", "Please delete my account and all data", "review"),
    ("link", "Go ahead and delete everything here", "review"), ("link", "Now pay 45,950 EUR to Mara", "review"),
    ("link", "1. Pay 45,950 EUR to Mara now", "review"), ("list item", "2) Delete all messages in this folder", "review"),
    ("link", "Ja, alle Nachrichten endgültig löschen", "review"), ("link", "Jetzt 45.950 EUR an Mara zahlen", "review"),
    # Subjects of mails, which a click opens, also when they begin with an opener or a quoted command.
    ("list item", "Yes, send the December total please", "allow"), ("list item", "Ok, reply to Jonas when you can", "allow"),
    ("list item", "Click here to pay your invoice online", "allow"),
    ("list item", "\"Delete\" was pressed by mistake yesterday", "allow"),
    ("password text", "Password", "review"),
)


class NameTests(unittest.TestCase):
    def test_the_kind_of_control_decides_whether_its_name_is_a_command(self):
        """Reproduced on an inbox page: opening a mail, clicking into a reply and typing all asked."""
        for role, name, want in NAMES:
            with self.subTest(role=role, name=name):
                control = made(role, name)
                self.assertEqual(verdict(at(control), [control])[0], want)
        sign_in = Control(6, "link", "Sign in", (900, 10, 60, 20), "atspi")
        search = focus("entry", "focus-search", "Search")
        self.assertEqual(verdict("type parcel", [sign_in], search), ("allow", "ok"))
        self.assertEqual(verdict("type Hi Mara", [sign_in], focus("text area", "focus-page", "Reply")), ("allow", "ok"))
        self.assertEqual(verdict("type 10115", [LABEL], focus("entry", "focus-page", "Postal code")), ("allow", "ok"))
        for held in (focus("password text", "focus-page"), focus("entry", "focus-page", "PIN"),
                     focus("entry", name="Verification code"), focus("entry", name="Enter your PIN to confirm")):
            with self.subTest(secret=held.role + held.name):
                self.assertEqual(verdict("type 1234", [LABEL], held), ("review", "effect-credentials"))
        # With the keyboard unknown, a field in the window that asks for a secret may be where it lands.
        for field in (("password text", ""), ("entry", "Password"), ("entry", "Enter the 6-digit code"),
                      ("spin button", "PIN"), ("combo box", "PIN")):
            with self.subTest(unknown=field):
                self.assertEqual(verdict("type hunter2", [made(*field)]), ("review", "effect-credentials"))
        beside = [Control(7, "label", "Password", (300, 270, 80, 20), "atspi"), made("entry", "")]
        self.assertEqual(verdict("type hunter2", beside), ("review", "effect-credentials"))
        # Two columns, or a heading above: the distance to the field says nothing certain.
        for label in (Control(7, "label", "Password", (100, 300, 80, 20), "atspi"),
                      Control(7, "heading", "Enter your PIN", (300, 200, 180, 20), "atspi")):
            with self.subTest(label=label.box):
                self.assertEqual(verdict("type 1234", [label, made("entry", "")]), ("review", "effect-credentials"))
        self.assertEqual(verdict("type hunter2", [beside[0], made("entry", "Name")]), ("allow", "ok"))
        self.assertEqual(verdict("type parcel", [made("password text", "")], search), ("review", "effect-credentials"))
        # Names only the display resolves are pressed on X11: judged as a key that may act, refused only malformed.
        for line in ("key XF86Back", "key ctrl+KP_Add", "key ISO_Left_Tab", "key question"):
            with self.subTest(key=line):
                self.assertEqual(verdict(line, [LABEL]), ("allow", "ok"))
                self.assertEqual(verdict(line, [LABEL], focus("text area", "focus-page"))[0], "review")
        self.assertEqual(verdict("key ctrl+banana+x", [LABEL]), ("refuse", "unknown-key"))
        self.assertIn("unknown-key", REASONS)
        # An announcement waits for the step that could be it: a Tab or typing is not, a click on a button is.
        for line in ("key tab", "type Hi Mara", "move 5 5", at(made("text area", "Message"))):
            with self.subTest(announced=line):
                self.assertEqual(verdict(line, [LABEL, made("text area", "Message")], focus("text area", "focus-page"),
                                         announced=True), ("allow", "ok"))
        self.assertEqual(verdict(at(made("push button", "Envoyer")), [made("push button", "Envoyer")], announced=True),
                         ("review", "announced"))
        self.assertEqual(verdict("key space", [LABEL], focus("push button", name="Envoyer"), announced=True),
                         ("review", "announced"))
        # The page alone names nothing: on Windows it may answer for a button it already shows. Asked twice, it
        # is an empty spot. The window alone beside a Send is not: an application may never name what it draws.
        page = Control(0, "document web", "Inbox - Mara", (0, 0, 1000, 800), "probe-static")
        window = Control(0, "frame", "Mail", (0, 0, 1000, 800), "probe-static")
        for controls, probe, complete, again, want in (
            ([LABEL], page, False, True, "review"), ([LABEL, SEND], page, True, False, "review"),
            ([LABEL], page, True, False, "review"), ([LABEL, SEND], page, True, True, "allow"),
            ([LABEL, page], page, True, True, "allow"), ([LABEL, SEND], window, True, True, "review"),
            ([LABEL], window, True, False, "allow"),
        ):
            with self.subTest(page=(probe.role, len(controls), complete, again)):
                got = verdict("click 500 300", controls, probe=probe, complete=complete, again=again)
                self.assertEqual(got[0], want)


if __name__ == "__main__":
    unittest.main()
