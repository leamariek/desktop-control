"""The Windows reader on a made-up UI Automation tree: what it returns, and what the guard makes of it."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from desktop_control.core import controls_windows as cw
from desktop_control.core.actions import parse_line
from desktop_control.core.guard import Context, Guard
from desktop_control.core.model import Frame

FRAME = Frame(1, 1000, 800, b"", 1.0, 0.0, "w")
WINDOW = (0, 0, 1000, 800)
BUTTON, ENTRY, LIST_ITEM, LIST, CELL, PANE, PAGE, TOOLBAR, WINDOW_KIND = (
    50000, 50004, 50007, 50008, 50029, 50033, 50030, 50021, 50032)


class Node:
    def __init__(self, kind, name="", cls="", aria_role="", children=(), box=(10, 10, 80, 20), broken=False,
                 editable=False):
        self.props = {cw.KIND: kind, cw.NAME: name, cw.CLASS: cls, cw.ARIA_ROLE: aria_role, cw.BOX: box,
                      cw.OFFSCREEN: False, cw.READ_ONLY: True, cw.RUNTIME: (42, id(self))}
        self.children, self.parent, self.broken, self.editable = list(children), None, broken, editable
        self.CurrentNativeWindowHandle = 0
        for child in self.children:
            child.parent = self

    def GetCachedPropertyValue(self, prop):
        return self.props.get(prop, 0)

    def GetCurrentPattern(self, pattern):
        """The text pattern, whose whole text is read-only unless the node is editable."""
        whole = SimpleNamespace(GetAttributeValue=lambda attribute: not self.editable)
        return SimpleNamespace(QueryInterface=lambda interface: SimpleNamespace(DocumentRange=whole))

    def below(self):
        for child in self.children:
            yield child
            yield from child.below()

    def FindAllBuildCache(self, scope, condition, request):
        found = [n for n in self.below() if condition(n)]
        return SimpleNamespace(Length=len(found), GetElement=found.__getitem__)


class Walker:
    steps = 0

    def GetParentElementBuildCache(self, element, request):
        Walker.steps += 1
        if element.broken:
            raise OSError("the application did not answer")
        return element.parent


class Automation:
    ControlViewWalker = Walker()

    def __init__(self, window, focused=None):
        self.window, self.focused = window, focused

    @staticmethod
    def CreatePropertyCondition(prop, value):
        return lambda n: n.GetCachedPropertyValue(prop) == value

    @staticmethod
    def CreateOrConditionFromArray(conditions):
        return lambda n: any(c(n) for c in conditions)

    @staticmethod
    def CreateAndCondition(a, b):
        return lambda n: a(n) and b(n)

    def ElementFromHandleBuildCache(self, handle, request):
        return self.window

    def GetFocusedElementBuildCache(self, request):
        return self.focused


class WindowsReadingTests(unittest.TestCase):
    def read(self, window, focused=None, program="explorer.exe"):
        """The reader on this tree, and the guard's verdict on a line in that context."""
        Node(0, "Desktop", cw.DESKTOP, children=[window])
        auto = Automation(window, focused)
        made = (auto, None, cw._wanted(auto), SimpleNamespace(TreeScope_Descendants=4, IUIAutomationTextPattern=None))
        for patch in (mock.patch.object(cw, "_automation", return_value=made),
                      mock.patch.object(cw, "process_name", return_value=program)):
            patch.start()
            self.addCleanup(patch.stop)
        reader, active = cw.Reader(), (7, WINDOW, (1,))
        controls = reader.controls(FRAME, active)

        def verdict(line):
            context = Context(FRAME, controls, complete=reader.complete, active=WINDOW,
                              focus=lambda: reader.focus(FRAME, active))
            return Guard().check(parse_line(line, 1, 1), context)

        return reader, controls, verdict


    def test_keys_in_a_mail_being_read_are_reviewed(self):
        """Outlook's reading pane is Word's editor too, read-only: there Delete deletes the mail."""
        pane = Node(PAGE, "Message", "_WwG")
        _, _, verdict = self.read(Node(WINDOW_KIND, "Inbox - Outlook", "rctrl_renwnd32",
                                       children=[Node(BUTTON, "Reply"), pane]), pane, "outlook.exe")
        for line in ("key delete", "key space", "type a\\nb"):
            with self.subTest(line):
                self.assertEqual(verdict(line).kind, "review")


if __name__ == "__main__":
    unittest.main()
