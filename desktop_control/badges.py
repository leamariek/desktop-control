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


class AssistantPointer(W.QWidget):
    """Show the location supplied by accessibility without moving the user's mouse."""

    def __init__(self, owner):
        super().__init__(
            owner,
            Q.Qt.Tool | Q.Qt.FramelessWindowHint | Q.Qt.WindowStaysOnTopHint
            | Q.Qt.WindowDoesNotAcceptFocus | Q.Qt.WindowTransparentForInput,
        )
        self.setAttribute(Q.Qt.WA_ShowWithoutActivating)
        self.setAttribute(Q.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.setFixedSize(84, 84)
        self.motion = Q.QPropertyAnimation(self, b"pos", self)
        self.motion.setEasingCurve(Q.QEasingCurve.OutCubic)
        self.duration = Q.QTimer(self)
        self.duration.setSingleShot(True)
        self.duration.timeout.connect(self.hide)

    def reveal(self, item):
        point = logical_point(item)
        if point is None or item["kind"] == "scroll":
            self.hide()
            return
        self.motion.stop()
        offset = Q.QPoint(42, 42)
        origin = self.pos() if self.isVisible() else self.parentWidget().mapToGlobal(
            self.parentWidget().field.geometry().center()
        ) - offset
        destination = point - offset
        self.move(origin)
        self.motion.setStartValue(origin)
        self.motion.setEndValue(destination)
        self.motion.setDuration(min(520, 160 + (origin - destination).manhattanLength() // 4))
        self.show()
        self.motion.start()
        self.duration.start(4500)

    def hideEvent(self, event):
        self.motion.stop()
        self.duration.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.translate(42, 42)
        painter.setBrush(G.QColor(41, 118, 255, 30))
        painter.setPen(G.QPen(G.QColor("#ffffff"), 5))
        painter.drawEllipse(Q.QPoint(), 15, 15)
        painter.setPen(G.QPen(G.QColor("#225bfa"), 2))
        painter.drawEllipse(Q.QPoint(), 15, 15)
        # Mirror at screen edges so the tail stays in view.
        screen = self.screen().geometry()
        at = self.mapToGlobal(Q.QPoint(42, 42))
        painter.scale(-1 if at.x() > screen.right() - 36 else 1,
                      -1 if at.y() > screen.bottom() - 36 else 1)
        shape = G.QPolygon([Q.QPoint(x, y) for x, y in
                            ((0, 0), (29, 14), (17, 17), (13, 29))])
        painter.setBrush(G.QColor("#1655e9"))
        painter.setPen(G.QPen(G.QColor("#ffffff"), 2.5, Q.Qt.SolidLine,
                              Q.Qt.RoundCap, Q.Qt.RoundJoin))
        painter.drawPolygon(shape)


class Note(W.QWidget):
    """A user-written label pinned beside a located control. Never takes input."""

    WIDTH, HEIGHT, GAP = 280, 32, 14

    def __init__(self, owner):
        super().__init__(
            owner,
            Q.Qt.Tool | Q.Qt.FramelessWindowHint | Q.Qt.WindowStaysOnTopHint
            | Q.Qt.WindowDoesNotAcceptFocus | Q.Qt.WindowTransparentForInput,
        )
        self.setAttribute(Q.Qt.WA_ShowWithoutActivating)
        self.setAttribute(Q.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        font = self.font()
        font.setPixelSize(13)
        font.setWeight(G.QFont.DemiBold)
        self.setFont(font)
        self.text = ""
        self.anchor = Q.QPoint()
        self.card = Q.QRect()

    def place(self, item, text):
        """Show the note beside the item; False when its position is unknown."""
        point = logical_point(item)
        if point is None or item["kind"] == "scroll":
            self.hide()
            return False
        metrics = self.fontMetrics()
        self.text = metrics.elidedText(text, Q.Qt.ElideRight, self.WIDTH - 40)
        size = Q.QSize(metrics.horizontalAdvance(self.text) + 40, self.HEIGHT)
        screen = W.QApplication.primaryScreen().geometry()
        # Prefer above and to the right; flip at screen edges, then clamp.
        x = point.x() + self.GAP
        if x + size.width() > screen.right():
            x = point.x() - self.GAP - size.width()
        y = point.y() - self.GAP - size.height()
        if y < screen.top():
            y = point.y() + self.GAP
        card = Q.QRect(Q.QPoint(x, y), size)
        card.moveLeft(max(screen.left(), min(card.left(), screen.right() + 1 - size.width())))
        dot = Q.QRect(point - Q.QPoint(7, 7), Q.QSize(15, 15))
        area = card.united(dot).adjusted(-2, -2, 2, 2)
        self.setGeometry(area)
        self.anchor = point - area.topLeft()
        self.card = card.translated(-area.topLeft())
        self.setAccessibleName("Note: " + text)
        self.show()
        self.raise_()
        self.update()
        return True

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        card = Q.QRectF(self.card).adjusted(0.5, 0.5, -0.5, -0.5)
        # Leader from the control to the nearest point on the card.
        near = Q.QPointF(
            min(max(self.anchor.x(), card.left() + 10), card.right() - 10),
            min(max(self.anchor.y(), card.top()), card.bottom()),
        )
        for colour, width in (("#ffffff", 4), ("#225bfa", 2)):
            painter.setPen(G.QPen(G.QColor(colour), width, Q.Qt.SolidLine, Q.Qt.RoundCap))
            painter.drawLine(Q.QPointF(self.anchor), near)
        painter.setPen(G.QPen(G.QColor("#ffffff"), 2))
        painter.setBrush(G.QColor("#225bfa"))
        painter.drawEllipse(Q.QPointF(self.anchor), 5, 5)
        painter.setPen(G.QPen(G.QColor(255, 255, 253, 70), 1))
        painter.setBrush(G.QColor(29, 29, 28, 246))
        painter.drawRoundedRect(card, 9, 9)
        painter.setPen(Q.Qt.NoPen)
        painter.setBrush(G.QColor("#5b8cff"))
        painter.drawEllipse(Q.QPointF(card.left() + 15, card.center().y()), 3.5, 3.5)
        painter.setPen(G.QColor("#fffffd"))
        painter.drawText(
            card.adjusted(26, 0, -12, 0), Q.Qt.AlignVCenter | Q.Qt.AlignLeft, self.text
        )
