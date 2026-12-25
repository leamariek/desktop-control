"""A yes that arrives through the door counts only for the question it was given for."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QObject, Signal

from desktop_control.door import Door


class App(QObject):
    told = Signal(str, dict)

    def __init__(self):
        super().__init__()
        self.token, self.state, self.kept, self.answered = 8, "review", {"connected": ["Claude"]}, []
        self.ink = type("Ink", (), {"who": "Claude", "question": "Send to Mara?"})()

    def answer(self, yes):
        self.answered.append(yes)
        self.token = None


class Answers(unittest.TestCase):
    def test_an_answer_to_an_earlier_question_is_not_taken(self):
        _ = QCoreApplication.instance() or QCoreApplication([])
        app = App()
        door = Door(app)
        for late in ({"do": "answer", "question": 7, "yes": True}, {"do": "answer", "yes": True},
                     {"do": "answer", "question": 8, "yes": "yes"}):
            self.assertIn("error", door.handle(late))
        self.assertEqual(app.answered, [])
        door.handle({"do": "answer", "question": 8, "yes": True})
        self.assertIn("error", door.handle({"do": "answer", "question": 8, "yes": True}))      # once
        self.assertEqual(app.answered, [True])


if __name__ == "__main__":
    unittest.main()
