"""Neutral floating menus. Only draw the widget surface, never sample the desktop."""

from PyQt5 import QtCore as Q, QtGui as G, QtWidgets as W

TOOLTIPS = """QToolTip{background:#fcfcfa;color:#181817;border:1px solid #dadad6;border-radius:10px;padding:6px 10px;font-size:13px}"""


def style_menu(menu, owner):
    menu.setWindowFlags(
        menu.windowFlags() | Q.Qt.FramelessWindowHint | Q.Qt.NoDropShadowWindowHint
    )
    menu.setAttribute(Q.Qt.WA_TranslucentBackground)
    font = owner.window().font()
    font.setPixelSize(14)
    menu.setFont(font)
    menu.setStyleSheet("""
    QMenu {color:#181817; background:qlineargradient(x1:0,y1:0,x2:0.7,y2:1,stop:0 rgba(255,255,255,250),stop:1 rgba(246,246,243,246)); border:1px solid rgba(22,22,20,40);border-radius:18px;padding:6px;}
    QMenu::item {padding:8px 22px 8px 28px;border-radius:12px;background:transparent}
    QMenu::item:selected {color:#111110;background:rgba(25,25,23,18)}
    QMenu::item:disabled {color:#858581;}
    QMenu::separator {height:1px;background:rgba(20,20,18,24);margin:5px 11px;}
    QMenu::icon{padding-left:6px}
    """)
    menu.setStyleSheet(
        menu.styleSheet() + 'QMenu {font-family:"' + font.family() + '";font-size:14px}'
    )
    for action in menu.actions():
        action.setIcon(G.QIcon())
    return menu


def enable_menu(field):
    field.setContextMenuPolicy(Q.Qt.CustomContextMenu)

    def show(pos):
        menu = style_menu(field.createStandardContextMenu(), field)
        menu.exec_(field.mapToGlobal(pos))
        menu.deleteLater()

    field.customContextMenuRequested.connect(show)


class ReviewLabel(W.QLabel):
    """Keep long unbroken names and literal values fully visible in a review."""

    def split_needed(self, width):
        metrics = self.fontMetrics()
        return any(
            metrics.horizontalAdvance(word) > width for word in self.text().split()
        )

    def heightForWidth(self, width):
        if self.split_needed(width):
            bounds = self.fontMetrics().boundingRect(
                Q.QRect(0, 0, width, 5000),
                Q.Qt.AlignLeft | Q.Qt.TextWrapAnywhere,
                self.text(),
            )
            return bounds.height() + 4
        return super().heightForWidth(width)

    def paintEvent(self, event):
        if not self.split_needed(self.width()):
            super().paintEvent(event)
            return
        painter = G.QPainter(self)
        painter.setPen(self.palette().color(G.QPalette.WindowText))
        painter.drawText(
            self.rect(), Q.Qt.AlignLeft | Q.Qt.TextWrapAnywhere, self.text()
        )


class ControlRow(W.QAbstractButton):
    """Keyboard-accessible index row. Selecting one requests guidance only."""

    def __init__(self, parent, number):
        super().__init__(parent)
        self.number = number
        self.name = self.role = ""
        self.setCursor(Q.Qt.PointingHandCursor)
        self.setFocusPolicy(Q.Qt.StrongFocus)
        self.setFixedHeight(36)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)

    def set_item(self, name, role):
        self.name = name or role.capitalize()
        self.role = role if name else ""
        self.setAccessibleName(f"Show {self.number}. {self.name} {self.role}")
        self.setToolTip(self.name)
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Q.Qt.Key_Enter, Q.Qt.Key_Return):
            self.click()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.setPen(Q.Qt.NoPen)
        hover = self.underMouse() or self.hasFocus()
        painter.setBrush(
            G.QColor(32, 32, 29, 24 if self.isDown() else 15 if hover else 7)
        )
        painter.drawRoundedRect(self.rect(), 11, 11)
        if self.hasFocus():
            painter.setBrush(Q.Qt.NoBrush)
            painter.setPen(G.QPen(G.QColor("#333331"), 1.5))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 10, 10)
        painter.setPen(Q.Qt.NoPen)
        painter.setBrush(G.QColor("#242423"))
        painter.drawEllipse(Q.QPoint(19, 18), 10, 10)
        font = self.font()
        font.setPixelSize(12)
        font.setWeight(G.QFont.Medium)
        painter.setFont(font)
        painter.setPen(G.QColor("#ffffff"))
        painter.drawText(Q.QRect(9, 8, 20, 20), Q.Qt.AlignCenter, str(self.number))
        painter.setPen(G.QColor("#595955"))
        painter.drawText(
            self.rect().adjusted(0, 0, -13, 0),
            Q.Qt.AlignRight | Q.Qt.AlignVCenter,
            self.role,
        )
        width = self.width() - painter.fontMetrics().horizontalAdvance(self.role) - 62
        font.setPixelSize(14)
        painter.setFont(font)
        painter.setPen(G.QColor("#1b1b19"))
        painter.drawText(
            Q.QRect(39, 0, width, 36),
            Q.Qt.AlignLeft | Q.Qt.AlignVCenter,
            painter.fontMetrics().elidedText(self.name, Q.Qt.ElideRight, width),
        )


class Choice(W.QPushButton):
    """Small single-choice menu with a keyboard-operable, hand-drawn disclosure."""

    currentIndexChanged = Q.pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.items = []
        self.index = -1
        self.setCursor(Q.Qt.PointingHandCursor)
        self.setStyleSheet("QPushButton{text-align:left;padding-right:32px;}")
        self.clicked.connect(self.showPopup)
        self.popup = None

    def addItem(self, label, data):
        self.items.append((label, data))
        if self.index < 0:
            self.setCurrentIndex(0)
        self.setMinimumWidth(
            max(self.minimumWidth(), self.fontMetrics().horizontalAdvance(label) + 60)
        )

    def currentData(self):
        return self.items[self.index][1]

    def currentIndex(self):
        return self.index

    def setCurrentIndex(self, index):
        if self.index == index or not 0 <= index < len(self.items):
            return
        self.index = index
        self.setText(self.items[index][0])
        self.currentIndexChanged.emit(index)

    def keyPressEvent(self, e):
        if e.key() in (
            Q.Qt.Key_Return,
            Q.Qt.Key_Enter,
            Q.Qt.Key_Down,
            Q.Qt.Key_Up,
            Q.Qt.Key_F4,
        ):
            self.showPopup()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(
            G.QPen(
                G.QColor("#50504c"), 1.45, Q.Qt.SolidLine, Q.Qt.RoundCap, Q.Qt.RoundJoin
            )
        )
        p.translate(self.width() - 18, self.height() / 2)
        if self.popup:
            p.scale(1, -1)
        p.drawPolyline(
            G.QPolygonF([Q.QPointF(-4, -1.5), Q.QPointF(0, 2), Q.QPointF(4, -1.5)])
        )

    def showPopup(self):
        if self.popup:
            return
        menu = self.popup = style_menu(W.QMenu(self), self)
        menu.setMinimumWidth(self.width())
        tick = G.QPixmap(32, 32)
        tick.setDevicePixelRatio(2)
        tick.fill(Q.Qt.transparent)
        p = G.QPainter(tick)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(
            G.QPen(
                G.QColor("#181817"), 1.6, Q.Qt.SolidLine, Q.Qt.RoundCap, Q.Qt.RoundJoin
            )
        )
        p.drawPolyline(G.QPolygon([Q.QPoint(2, 8), Q.QPoint(6, 12), Q.QPoint(14, 3)]))
        p.end()
        for i, (label, _) in enumerate(self.items):
            action = menu.addAction(
                label, lambda checked=False, i=i: self.setCurrentIndex(i)
            )
            if self.index == i:
                action.setIcon(G.QIcon(tick))
                menu.setActiveAction(action)

        def dismiss():
            self.popup = None
            self.update()
            menu.deleteLater()

        menu.aboutToHide.connect(dismiss)
        self.update()
        menu.popup(self.mapToGlobal(Q.QPoint(0, self.height() + 5)))


def application_icon():
    """A pointer inside the outline of the control bar, drawn for each display size."""
    icon = G.QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256):
        pixmap = G.QPixmap(size, size)
        pixmap.fill(Q.Qt.transparent)
        p = G.QPainter(pixmap)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.scale(size / 128, size / 128)

        def gradient(y1, y2, stops):
            fill = G.QLinearGradient(0, y1, 0, y2)
            for t, color in stops:
                fill.setColorAt(t, G.QColor(color))
            return G.QBrush(fill)

        p.setPen(Q.Qt.NoPen)
        p.setBrush(
            gradient(3, 125, [(0, "#666665"), (0.54, "#262625"), (1, "#10100f")])
        )
        p.drawRoundedRect(Q.QRectF(3, 3, 122, 122), 30, 30)
        p.setBrush(
            gradient(4, 124, [(0, "#393938"), (0.60, "#191918"), (1, "#10100f")])
        )
        p.drawRoundedRect(Q.QRectF(5, 5, 118, 118), 28, 28)
        p.setBrush(Q.Qt.NoBrush)
        p.setPen(G.QPen(G.QColor("#eeeeeb"), 8 if size <= 24 else 6.5))
        p.drawRoundedRect(Q.QRectF(22, 30, 84, 46), 23, 23)
        path = G.QPainterPath()
        path.moveTo(50, 50)
        path.quadTo(49, 46, 53, 48)
        path.lineTo(97, 71)
        path.quadTo(101, 74, 96, 75)
        path.lineTo(78, 79)
        path.lineTo(92, 98)
        path.quadTo(93, 100, 91, 101)
        path.lineTo(83, 107)
        path.quadTo(81, 108, 80, 106)
        path.lineTo(66, 86)
        path.lineTo(56, 100)
        path.quadTo(53, 104, 53, 99)
        path.closeSubpath()
        p.setPen(
            G.QPen(
                G.QColor("#1b1b1a"),
                12 if size <= 24 else 9,
                Q.Qt.SolidLine,
                Q.Qt.RoundCap,
                Q.Qt.RoundJoin,
            )
        )
        p.drawPath(path)
        p.fillPath(path, gradient(48, 107, [(0, "#ffffff"), (1, "#dededa")]))
        p.end()
        icon.addPixmap(pixmap)
    return icon
