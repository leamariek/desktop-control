"""Short-lived numbered labels. No screenshots or input interception."""

from PyQt5 import QtCore as Q, QtGui as G, QtWidgets as W

from .controls import center


class Badge(W.QWidget):
    def __init__(self, parent, number):
        super().__init__(
            parent,
            Q.Qt.Tool
            | Q.Qt.FramelessWindowHint
            | Q.Qt.WindowStaysOnTopHint
            | Q.Qt.WindowDoesNotAcceptFocus
            | Q.Qt.WindowTransparentForInput,
        )
        self.setAttribute(Q.Qt.WA_ShowWithoutActivating)
        self.setAttribute(Q.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.number = number
        self.setFixedSize(32, 32)

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.setPen(G.QPen(G.QColor("#fffffd"), 2))
        painter.setBrush(G.QColor(29, 29, 28, 246))
        painter.drawEllipse(Q.QPoint(16, 16), 13, 13)
        font = self.font()
        font.setPixelSize(14)
        font.setWeight(G.QFont.DemiBold)
        painter.setFont(font)
        painter.drawText(self.rect(), Q.Qt.AlignCenter, str(self.number))


def logical_point(item):
    app = W.QApplication.instance()
    xy = center(item)
    if (
        not xy
        or app.platformName() not in ("windows", "xcb")
        or len(app.screens()) != 1
    ):
        return None
    screen = app.primaryScreen()
    ratio = screen.devicePixelRatio()
    pt = Q.QPoint(round(xy[0] / ratio), round(xy[1] / ratio))
    return pt if screen.geometry().contains(pt) else None


class Badges:
    def __init__(self, owner):
        self.owner = owner
        self.widgets = []
        self.timer = Q.QTimer(owner)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

    def hide(self):
        self.timer.stop()
        for widget in self.widgets:
            widget.hide()

    def show(self, items):
        self.hide()
        if not self.widgets:
            self.widgets = [Badge(self.owner, i + 1) for i in range(8)]
        placed = []
        for item, widget in zip(items, self.widgets):
            point = logical_point(item)
            if point is None:
                continue
            rect = Q.QRect(point - Q.QPoint(16, 16), widget.size())
            if any(rect.intersects(previous) for previous in placed):
                continue
            if not W.QApplication.primaryScreen().geometry().contains(rect):
                continue
            placed.append(rect)
            widget.move(rect.topLeft())
            widget.show()
        self.timer.start(6000)
