"""The ink itself: shapes as distance fields that flow into each other, filled flat.

Units are logical pixels. Every shape returns a signed distance (negative inside) for a
grid of points, plus its own bounds. Shapes whose bounds meet are poured into one body.
A body is one flat colour and nothing else: no outline, no shade. It reads because its tone
is chosen against the ground it lies on.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath


@dataclass
class Shape:
    """`k` is how far it reaches to flow into what was poured before it."""

    bounds: tuple[float, float, float, float]
    distance: object
    k: float = 8.0


def circle(x: float, y: float, r: float, k: float = 8.0) -> Shape:
    return Shape((x - r, y - r, x + r, y + r), lambda X, Y: np.hypot(X - x, Y - y) - r, k)


def slab(x0: float, y0: float, x1: float, y1: float, r: float, k: float = 8.0, surface=None) -> Shape:
    """A rounded box. `surface(X)` moves its lower edge, which is how ink shows a voice."""
    cx, cy, hx, hy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    r = max(0.1, min(r, hx, hy))

    def distance(X, Y):
        if surface is not None:
            Y = Y - surface(X) * np.clip((Y - y0) / (y1 - y0), 0, 1)
        qx, qy = np.abs(X - cx) - hx + r, np.abs(Y - cy) - hy + r
        return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r

    reach = 8 if surface is not None else 0
    return Shape((x0, y0, x1, y1 + reach), distance, k)


def taper(ax: float, ay: float, ra: float, bx: float, by: float, rb: float, k: float = 3.0) -> Shape:
    """A stroke from a to b whose radius runs from ra to rb."""
    vx, vy = bx - ax, by - ay
    h, b = vx * vx + vy * vy, ra - rb
    if h <= b * b + 1e-3:
        return circle(*((ax, ay, ra) if ra > rb else (bx, by, rb)), k)
    c = float(np.sqrt(h - b * b))

    def distance(X, Y):
        # both sides are tangent to both ends, so the outline has no shoulder
        px, py = X - ax, Y - ay
        u, v = np.abs(px * vy - py * vx) / h, (px * vx + py * vy) / h
        turn, along = c * v - b * u, c * u + b * v
        return np.where(turn < 0, np.hypot(px, py) - ra,
                        np.where(turn > c, np.hypot(X - bx, Y - by) - rb, along - ra))

    m = max(ra, rb)
    return Shape((min(ax, bx) - m, min(ay, by) - m, max(ax, bx) + m, max(ay, by) + m), distance, k)


def flow(a, b, k: float):
    h = np.maximum(k - np.abs(a - b), 0) / k
    return np.minimum(a, b) - h * h * k * 0.25


@dataclass
class Body:
    shapes: list[Shape] = field(default_factory=list)
    color: QColor = field(default_factory=lambda: QColor("black"))
    wet: float = 0.0      # > 0: touches the top edge with shoulders this wide
    fade: float = 1.0

    def bounds(self) -> QRectF:
        if not self.shapes:
            return QRectF()
        m = 5 + max(s.k for s in self.shapes) / 4 + self.wet
        x0 = min(s.bounds[0] for s in self.shapes) - m
        y0 = min(s.bounds[1] for s in self.shapes) - m
        x1 = max(s.bounds[2] for s in self.shapes) + m
        y1 = max(s.bounds[3] for s in self.shapes) + m
        return QRectF(x0, max(0.0, y0), x1 - x0, y1 - max(0.0, y0))


def pour(body: Body, scale: float) -> tuple[QImage, QPointF] | None:
    """Render a body. Returns a premultiplied image and where its corner belongs."""
    area = body.bounds()
    x0, y0 = int(np.floor(area.left() * scale)), int(np.floor(area.top() * scale))
    w, h = int(np.ceil(area.width() * scale)) + 1, int(np.ceil(area.height() * scale)) + 1
    if not body.shapes or w < 2 or h < 2 or area.bottom() <= 0:
        return None
    X = (np.arange(x0, x0 + w, dtype=np.float32)[None, :] + 0.5) / scale
    Y = (np.arange(y0, y0 + h, dtype=np.float32)[:, None] + 0.5) / scale
    d = None
    for shape in body.shapes:
        own = np.broadcast_to(shape.distance(X, Y), (h, w))
        d = own if d is None else flow(d, own, shape.k)
    if body.wet > 0.2:
        # The wall only wets where there is ink: fade it out away from the body.
        wall = np.broadcast_to(Y + 2.4, (h, w))
        d = flow(d, wall, body.wet)
        left, right = area.left(), area.right()
        d = np.maximum(d, np.maximum(left - X, X - right) + 0.5)
    ink = np.clip(0.5 - d * scale, 0, 1)
    out = np.empty((h, w, 4), np.uint8)
    cover = ink * (body.fade * 255)
    for i, c in enumerate((body.color.blueF(), body.color.greenF(), body.color.redF(), 1.0)):
        out[..., i] = (cover * c + 0.5).astype(np.uint8)
    image = QImage(out.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
    image.setDevicePixelRatio(scale)
    return image, QPointF(x0 / scale, y0 / scale)


def merge(bodies: list[Body]) -> list[Body]:
    """Pour bodies whose reach overlaps into one, so a drop necks and lets go by itself."""
    out: list[Body] = []
    for body in bodies:
        if not body.shapes:
            continue
        for other in out:
            if other.color == body.color \
                    and other.bounds().intersects(body.bounds()):
                other.shapes += body.shapes
                other.wet = max(other.wet, body.wet)
                break
        else:
            out.append(Body(list(body.shapes), body.color, body.wet, body.fade))
    return out


def stroke(painter: QPainter, points: list[tuple[float, float, float]], color: QColor) -> None:
    """A drawn line of varying width: points are x, y, radius."""
    if len(points) < 2:
        return
    painter.setPen(Qt.PenStyle.NoPen)
    left, right = [], []
    for i, (x, y, r) in enumerate(points):
        ax, ay, _ = points[max(0, i - 1)]
        bx, by, _ = points[min(len(points) - 1, i + 1)]
        n = max(1e-6, float(np.hypot(bx - ax, by - ay)))
        nx, ny = -(by - ay) / n, (bx - ax) / n
        left.append((x + nx * r, y + ny * r))
        right.append((x - nx * r, y - ny * r))
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    path.moveTo(*left[0])
    for p in left[1:] + right[::-1]:
        path.lineTo(*p)
    path.closeSubpath()
    painter.fillPath(path, color)
    for x, y, r in (points[0], points[-1]):      # apart from the body: opposite windings would cancel
        end = QPainterPath()
        end.addEllipse(QPointF(x, y), r, r)
        painter.fillPath(end, color)
