"""Experimental Santa trail used only by the Christmas UI preview."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainterPath, QPen


# Each glyph is a continuous path, so all four pieces can inherit the
# motion of the original ribbon. The short retraces close the bowls and K.
GLYPHS = (
    ((0, 0), (0, 1), (.58, 1), (.83, .88), (.83, .67), (.58, .51),
     (0, .51), (.56, .51), (.75, .36), (.75, .16), (.56, 0), (0, 0)),
    ((.19, 0), (.66, 0), (.86, .15), (.86, .85), (.66, 1),
     (.19, 1), (0, .85), (0, .15), (.19, 0)),
    ((0, 1), (0, 0), (.85, 1), (.85, 0)),
    ((0, 0), (0, 1), (0, .55), (.85, 0), (0, .55), (.85, 1)),
)
SAMPLES = 26


def _ease(z):
    z = min(1.0, max(0.0, z))
    return z * z * (3 - 2 * z)


def _sample_glyph(vertices):
    segments = [math.dist(a, b) for a, b in zip(vertices, vertices[1:])]
    length = sum(segments)
    walk = []
    index, consumed = 0, 0.0
    for i in range(SAMPLES + 1):
        distance = length * i / SAMPLES
        while index < len(segments) - 1 and distance > consumed + segments[index]:
            consumed += segments[index]
            index += 1
        fraction = (distance - consumed) / segments[index]
        a, b = vertices[index:index + 2]
        walk.append(QPointF(a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction))
    return tuple(walk)


GLYPH_POINTS = tuple(_sample_glyph(vertices) for vertices in GLYPHS)


class NorthernLights:
    GATHER_START = 1.04
    GATHER_END = 1.93
    FADE_START = 2.16

    def __init__(self, snow, fade_progress):
        self.snow = snow
        self.end = self.FADE_START + fade_progress
        self.ribbons = []
        self.gather = 0.0
        self.opacity = 0.0

    @property
    def clip(self):
        return QRect(0, self.snow.header_top, self.snow.width(), self.snow.header_bottom - self.snow.header_top)

    def advance(self, progress, route):
        self.ribbons = []
        self.gather = self.opacity = 0.0
        if progress is None or not .04 <= progress < self.end:
            return QRect()

        direction = self.snow.flight_direction(route)
        target = self.snow.bonk_slots[0 if direction > 0 else 1]
        gather = _ease((progress - self.GATHER_START) / (self.GATHER_END - self.GATHER_START))
        fade = _ease((progress - self.FADE_START) / (self.end - self.FADE_START))
        self.gather = gather
        self.opacity = 1 - fade
        sleigh_width, distance = self.snow._flight_dimensions()
        # At the gathering point the folds have nearly finished drifting.
        # Map the lettering's neighborhood back to that part of the flight.
        center = .5 + (direction * (target.x() - self.snow.width() / 2)
                       + .44 * sleigh_width + 13) / distance
        half_span = 54 / distance
        local_start = center - half_span
        local_end = center + half_span
        tails = ((.045, local_start), (local_end, 1.0))
        tail_opacity = 1 - _ease((progress - 1.16) / 1.12)
        for start, end in tails:
            if tail_opacity > 0:
                self._add_ribbon(progress, route, target, start, end, direction, tail_opacity)
        for piece, glyph in enumerate(GLYPH_POINTS):
            order = piece if direction > 0 else 3 - piece
            start = local_start + (local_end - local_start) * order / 4
            end = local_start + (local_end - local_start) * (order + 1) / 4
            self._add_ribbon(progress, route, target, start, end, direction, self.opacity,
                             piece, glyph if direction > 0 else glyph[::-1], gather, fade)

        bounds = QRectF()
        for points, _opacity, _gather in self.ribbons:
            for point, height in points:
                bounds = bounds.united(QRectF(point.x() - 9, point.y() - height - 7, 19, height + 16))
        return bounds.toAlignedRect().intersected(self.clip)

    def _add_ribbon(self, progress, route, target, start, end, direction, opacity,
                    piece=None, glyph=None, gather=0.0, fade=0.0):
        if progress <= start or end <= start:
            return
        steps = SAMPLES if glyph else max(2, round((end - start) * SAMPLES * 4))
        points = []
        for index in range(steps + 1):
            emitted = min(progress, start + (end - start) * index / steps)
            sleigh, pitch = self.snow._sleigh_pose(emitted, route)
            angle = math.radians(pitch)
            linger = _ease((progress - emitted) / .46)
            x = sleigh.center().x() - direction * (.44 * sleigh.width() * math.cos(angle) + 13 * linger)
            y = sleigh.center().y() - direction * .44 * sleigh.width() * math.sin(angle)
            y = y * (1 - .76 * linger) + (target.y() + 9) * .76 * linger
            y += 5 * linger * math.sin(emitted * 19 - progress * 2.8)
            point = QPointF(x, y)
            if glyph:
                letter = glyph[index]
                glyph_point = target + QPointF((piece - 1.5) * 20 + (letter.x() - .43) * 17,
                                              (letter.y() - .5) * 16 + 9)
                point = point * (1 - gather) + glyph_point * gather
                point.setY(point.y() - (5 + piece) * math.sin(math.pi * gather) + 3 * fade)
            height = (19 + 5 * math.sin(41 * emitted + progress * 3)
                      + 4 * math.sin(emitted * 114 - progress * 1.8))
            points.append((point, height * (1 - .88 * gather)))
            if emitted == progress:
                break
        self.ribbons.append((points, opacity, gather))

    def paint(self, painter):
        if not self.ribbons:
            return
        painter.save()
        painter.setClipRect(self.clip, Qt.IntersectClip)
        gradient = QLinearGradient(0, 0, self.snow.width(), 0)
        colors = ((0, "#4177e8"), (.19, "#37ddc1"), (.45, "#91f1a0"),
                  (.63, "#5fead4"), (.83, "#7e9ef6"), (1, "#a081d5"))
        for stop, color in colors:
            gradient.setColorAt(stop, QColor(color))

        for points, strength, gather in self.ribbons:
            core = QPainterPath(points[0][0])
            for point, _height in points[1:]:
                core.lineTo(point)
            for layer in range(12, 0, -1):
                extent = layer / 12
                curtain = QPainterPath(core)
                for point, height in reversed(points):
                    curtain.lineTo(point + QPointF(.16 * height * extent, -height * extent))
                curtain.closeSubpath()
                painter.setOpacity(strength * (.075 - .057 * extent) * (1 - .63 * gather))
                painter.fillPath(curtain, gradient)
            for width, opacity in ((7, .085), (4.1, .19), (1.8, .63)):
                painter.setOpacity(strength * opacity)
                painter.strokePath(core, QPen(gradient, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.restore()
