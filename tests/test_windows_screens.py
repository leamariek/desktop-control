"""A second screen on Windows, with stand-ins for the Windows libraries: the main screen of 1920x1080 at 0,0
and one of 2560x1440 at 1920,-200 with scaling 1.5, which holds the window in front."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from test_windows import SCREEN, desktop, win

from desktop_control.core.model import Action, Frame

SECOND = (1920, -200, 2560, 1440)
ALL = {76: 0, 77: -200, 78: 4480, 79: 1440}      # both screens together


class Body(win.WinBody):
    """The real reader, which needs no Windows until it is asked."""


class ScreensTests(unittest.TestCase):
    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        for patch in (mock.patch.dict(SCREEN, ALL), mock.patch.object(win, "box_of", lambda w: (10, 20, 300, 400))):
            patch.start()
            self.addCleanup(patch.stop)
        desktop.__init__()
        desktop.screens[2], desktop.on[10] = SECOND, 2

    def second(self) -> tuple[Body, Frame]:
        body = Body(seed=1, sleep=lambda _: None)
        body.use(body.front_corner())
        return body, body.frame()


    def test_an_action_planned_on_the_first_screen_is_not_performed_on_the_second(self):
        body = Body(seed=1, sleep=lambda _: None)
        desktop.on[10] = 1
        body.use(body.front_corner())
        first = body.frame()
        desktop.on[10], desktop.calls = 2, []
        body.use(body.front_corner())
        self.assertFalse(body.perform(Action("click", (700, 400), first.id, 0), lambda: True))
        self.assertEqual(desktop.calls, [])


if __name__ == "__main__":
    unittest.main()
