"""The app icon, drawn in code (no image files to ship): an amber current
trace with a spike, on a dark rounded square."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

from . import theme


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64.0
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.PANEL))
    p.drawRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 12 * s, 12 * s)
    path = QPainterPath(QPointF(9 * s, 46 * s))
    for x, y in ((18, 46), (21, 40), (24, 46), (30, 46), (30, 16), (42, 16), (42, 38), (50, 38),
                 (50, 46), (55, 46)):
        path.lineTo(QPointF(x * s, y * s))
    pen = QPen(QColor(theme.AMBER), max(1.5, 4.2 * s))
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.end()
    return img


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(render(size)))
    return icon
