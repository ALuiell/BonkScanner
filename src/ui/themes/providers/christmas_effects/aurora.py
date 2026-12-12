"""Northern lights and residual lettering for the Christmas theme."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath


def _ease(z):
    z = min(1.0, max(0.0, z))
    return z * z * (3 - 2 * z)



class DiffuseNorthernLights:
    """Soft aurora wake that resolves into lettering after the flight."""

    LETTER_WIDTH = 108
    LETTER_HEIGHT = 39
    FORM_START = 1.18
    FORM_END = 1.91
    FADE_START = 2.16
    CURTAIN_SCALE = .45
    CURTAIN_LAYERS = 9
    CURTAIN_BLEED = 12
    CURTAIN_COLORS = ((0, "#747bc5"), (.24, "#659dbf"), (.48, "#70c4c1"),
                      (.65, "#82d6b2"), (.83, "#639ebd"), (1, "#908dcb"))

    def __init__(self, snow, fade_progress):
        self.snow = snow
        self.end = self.FADE_START + fade_progress
        self.points = []
        self.curtain_opacity = 0.0
        self.word_opacity = 0.0
        self.word_rect = QRectF()
        self.angled = False
        self._word = QImage()
        self._mask = None
        self._curtain_bounds = QRect()
        self._curtain = QImage()
        self._curtain_dirty = False
        self._trace_key = None
        self._trace = ()

    def _glyph_mask(self):
        width, height = self.LETTER_WIDTH, self.LETTER_HEIGHT
        image = QImage(width, height, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        font = QFont("Segoe UI")
        font.setPixelSize(23)
        font.setWeight(QFont.DemiBold)
        with QPainter(image) as painter:
            painter.setFont(font)
            painter.setPen(Qt.white)
            painter.drawText(image.rect(), Qt.AlignCenter, "BONK")
        alpha = image.convertToFormat(QImage.Format_Alpha8)
        stride = alpha.bytesPerLine()
        bits = bytes(alpha.constBits())
        return tuple(bits[row * stride:row * stride + width] for row in range(height))

    @staticmethod
    def _soft_mask(mask):
        rows = [bytearray(row) for row in mask]
        for y in range(2, len(rows) - 2):
            row = mask[y]
            for x in range(2, len(row) - 2):
                rows[y][x] = (mask[y - 2][x] + mask[y + 2][x] + row[x - 2] + row[x + 2]) // 4
        return rows

    @staticmethod
    def _sample_alpha(mask, x, y, horizontal, vertical):
        upper, lower = mask[y], mask[y + 1]
        return ((upper[x] * (1 - horizontal) + upper[x + 1] * horizontal) * (1 - vertical)
                + (lower[x] * (1 - horizontal) + lower[x + 1] * horizontal) * vertical)

    def _letter_image(self, progress, reveal, direction):
        if self._mask is None:
            self._mask = self._glyph_mask()
            self._halo_mask = self._soft_mask(self._mask)
            self._active_mask = []
            # An interpolated pixel can draw from four neighbours of either
            # mask. Cache their union so the hot loop needs just one lookup.
            rows = [bytes(a | b for a, b in zip(ink, halo))
                    for ink, halo in zip(self._mask, self._halo_mask)]
            for upper, lower in zip(rows, rows[1:]):
                self._active_mask.append(bytes(a | b | c | d for a, b, c, d in
                                               zip(upper, upper[1:], lower, lower[1:])))
            # Waves move a sample by at most 3.3 px horizontally and 2.4
            # vertically. Skip the empty margins outside that envelope.
            self._letter_spans = []
            for y in range(6, self.LETTER_HEIGHT - 6):
                columns = [x for x, values in enumerate(zip(*self._active_mask[y-3:y+3]))
                           if any(values)]
                if columns:
                    self._letter_spans.append((y, max(9, columns[0] - 3),
                                               min(self.LETTER_WIDTH - 9, columns[-1] + 5)))
        mask = self._mask
        width, height = self.LETTER_WIDTH, self.LETTER_HEIGHT
        rgba = bytearray(width * height * 4)
        phase = progress * 2.4
        colors = []
        for x in range(9, width - 9):
            green = _ease(x / (width * .73))
            travel = x / width if direction > 0 else 1 - x / width
            visible = _ease((reveal - .25 * travel) / .75)
            colors.append((x, 119 + round(26 * green), 200 + round(19 * green),
                           217 - round(24 * green), visible))
        sample_alpha = self._sample_alpha
        halo_mask = self._halo_mask
        active_mask = self._active_mask
        center_weight = reveal * .54
        for y, start, end in self._letter_spans:
            for x, red, green, blue, visible in colors[start - 9:end - 9]:
                # Sample a smooth displacement field in both axes. Averaging
                # neighboring pixels softens the irregular strokes and edges.
                source_x = x + 2.25 * math.sin(y / 7.5 + x / 17.25 - phase * .62) + 1.05 * math.sin(y / 4.5 - x / 7.5 + phase * .34)
                source_y = y + 1.725 * math.sin(x / 12.75 + y / 9.75 + phase * .57) + .675 * math.sin(x / 5.25 - y / 6 + phase * .48)
                sx, sy = int(source_x), int(source_y)
                if not active_mask[sy][sx]:
                    continue
                fx, fy = source_x - sx, source_y - sy
                center = sample_alpha(mask, sx, sy, fx, fy)
                spread = sample_alpha(halo_mask, sx, sy, fx, fy)
                light = center * center_weight + spread * (1 - center_weight)
                density = .81 + .18 * math.sin(x / 12 - y / 6.75 + phase * .68)
                offset = (y * width + x) * 4
                rgba[offset] = red
                rgba[offset + 1] = green
                rgba[offset + 2] = blue
                rgba[offset + 3] = round(light * density * visible)
        return QImage(bytes(rgba), width, height, QImage.Format_RGBA8888).copy()

    @property
    def clip(self):
        top = 0 if self.angled else self.snow.header_top
        return QRect(0, top, self.snow.width(), self.snow.header_bottom + self.CURTAIN_BLEED - top)

    def _rear_position(self, emitted, route, direction):
        sleigh, pitch = self.snow._sleigh_pose(emitted, route)
        angle = math.radians(pitch)
        rear = sleigh.center()
        offset = direction * sleigh.width() * .43
        return rear.x() - offset * math.cos(angle), rear.y() - offset * math.sin(angle)

    def _flight_trace(self, route, direction):
        key = (route, self.snow.width(), self.snow.header_top)
        if key != self._trace_key:
            self._trace_key = key
            self._trace = []
            for step in range(101):
                emitted = .045 + step * .955 / 100
                self._trace.append((emitted, *self._rear_position(emitted, route, direction)))
        return self._trace

    def _emissions(self, progress, route, direction):
        for emitted, rear_x, rear_y in self._flight_trace(route, direction):
            if emitted >= progress:
                yield progress, *self._rear_position(progress, route, direction)
                break
            yield emitted, rear_x, rear_y

    def advance(self, progress, route):
        self.points = []
        self._curtain_bounds = QRect()
        self.angled = route in self.snow.angled_flights
        self.word_rect = QRectF()
        self.curtain_opacity = self.word_opacity = 0.0
        if progress is None or not .045 < progress < self.end:
            return QRect()

        direction = self.snow.flight_direction(route)
        target = self.snow.bonk_slots[0 if direction > 0 else 1]
        reveal = _ease((progress - self.FORM_START) / (self.FORM_END - self.FORM_START))
        birth = _ease((progress - .045) / .12)
        self.curtain_opacity = birth * (1 - _ease((progress - 1.16) / 1.30))
        self.word_opacity = reveal * (1 - _ease((progress - self.FADE_START) / (self.end - self.FADE_START)))
        top = self.snow.header_top
        width = min(108, self.snow.width() * .15)
        left = target.x() - width / 2
        emissions = tuple(self._emissions(progress, route, direction)) if self.curtain_opacity else ()
        center_y = top + 25
        if self.word_opacity:
            # Use the local wake height, keeping the letters high enough to clear the gifts.
            trace = self._flight_trace(route, direction)
            _, _, wake_y = min(trace, key=lambda point: abs(point[1] - target.x()))
            center_y = min(self.snow.header_bottom - 19, wake_y - 8)
        for gift in self.snow.header_gifts:
            if gift.left() < left + width and gift.right() > left:
                center_y = min(center_y, gift.top() - 16)
        center_y = max(top + 13, center_y)
        bounds = QRectF()
        head_end = min(progress, 1.0)
        dissolve = _ease((progress - 1) / .60)
        for emitted, rear_x, rear_y in emissions:
            # Disperse around the recorded flight rather than settling to a fixed height.
            x = rear_x - direction * 5 * dissolve
            y = rear_y + dissolve * (2.8 * math.sin(emitted * 19 - progress * 3.1)
                                     + 1.4 * math.sin(emitted * 38 + progress * 2))
            cap = min(1, (emitted - .045) / .14, (head_end - emitted) / .12)
            rounded = math.sqrt(max(0, cap * (2 - cap)))
            depth = (11.8 + 2.4 * math.sin(emitted * 46 - progress * 2.3)) * rounded
            depth *= 1 + .13 * dissolve
            self.points.append((QPointF(x, y), depth))
            bounds = bounds.united(QRectF(x - 3, y - depth * 2.65, 6, depth * 4.45))
        self._curtain_bounds = bounds.toAlignedRect().intersected(self.clip)
        self._curtain_dirty = True
        if self.word_opacity > 0:
            self.word_rect = QRectF(left, center_y - 16, width, 32)
            self._word = self._letter_image(progress, reveal, direction)
            bounds = bounds.united(self.word_rect.adjusted(-4, -5, 7, 4))
        return bounds.toAlignedRect().intersected(self.clip)

    def _paint_curtain(self, painter):
        bounds = self._curtain_bounds
        if bounds.isEmpty():
            return
        # The curtain has soft edges, so it can be rasterized in a small
        # buffer once per frame instead of repeatedly through the widget clip.
        if self._curtain_dirty:
            scale = self.CURTAIN_SCALE
            size = (math.ceil(bounds.width() * scale), math.ceil(bounds.height() * scale))
            if (self._curtain.width(), self._curtain.height()) != size:
                self._curtain = QImage(*size, QImage.Format_ARGB32_Premultiplied)
            self._curtain.fill(Qt.transparent)
            layer = QPainter(self._curtain)
            layer.setRenderHint(QPainter.Antialiasing)
            layer.scale(scale, scale)
            layer.translate(-bounds.x(), -bounds.y())
            gradient = QLinearGradient(0, 0, self.snow.width(), 0)
            for stop, color in self.CURTAIN_COLORS:
                gradient.setColorAt(stop, QColor(color))
            strength = .082 if self.angled else .06
            # Extract coordinates once instead of allocating a pair of
            # QPointFs for each path vertex in each translucent band.
            vertices = [(p.x(), p.y(), depth) for p, depth in self.points]
            for band in range(self.CURTAIN_LAYERS, 0, -1):
                extent = .15 + 1.6 * band / self.CURTAIN_LAYERS
                curtain = QPainterPath()
                curtain.reserve(2 * len(vertices) + 1)
                x, y, depth = vertices[0]
                curtain.moveTo(x, y - depth * extent * 1.45)
                for x, y, depth in vertices[1:]:
                    curtain.lineTo(x, y - depth * extent * 1.45)
                for x, y, depth in reversed(vertices):
                    curtain.lineTo(x, y + depth * extent)
                curtain.closeSubpath()
                layer.setOpacity(self.curtain_opacity * strength * math.exp(-.72 * extent * extent))
                layer.fillPath(curtain, gradient)
            self._feather_curtain(layer, bounds)
            layer.end()
            self._curtain_dirty = False
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        scale = self.CURTAIN_SCALE
        painter.drawImage(QRectF(bounds), self._curtain,
                          QRectF(0, 0, bounds.width() * scale, bounds.height() * scale))

    def _feather_curtain(self, painter, bounds):
        first, last = sorted((self.points[0][0].x(), self.points[-1][0].x()))
        left = max(0, first)
        right = min(self.snow.width(), last)
        clip = self.clip
        top = clip.top()
        bottom = clip.y() + clip.height()
        horizontal = QLinearGradient(left, 0, max(left + 1, right), 0)
        feather = min(.45, 64 / max(1, right - left))
        for stop in (0, .24, .52, .76, 1):
            color = QColor(0, 0, 0, round(255 * _ease(stop)))
            horizontal.setColorAt(feather * stop, color)
            horizontal.setColorAt(1 - feather * stop, color)
        vertical = QLinearGradient(0, top, 0, bottom)
        vertical.setColorAt(0, Qt.transparent)
        vertical.setColorAt(min(.25, 10 / clip.height()), Qt.black)
        vertical.setColorAt(max(.75, 1 - 24 / clip.height()), Qt.black)
        vertical.setColorAt(1, Qt.transparent)
        painter.setOpacity(1)
        painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        painter.fillRect(bounds.adjusted(-2, -2, 2, 2), horizontal)
        painter.fillRect(bounds.adjusted(-2, -2, 2, 2), vertical)

    def paint(self, painter):
        if not self.points and not self.word_opacity:
            return
        painter.save()
        painter.setClipRect(self.clip, Qt.IntersectClip)
        self._paint_curtain(painter)
        if self.word_opacity:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            source = QRectF(self._word.rect())
            painter.setOpacity(self.word_opacity * .16)
            painter.drawImage(self.word_rect.adjusted(-3, -5, 5, 2), self._word, source)
            painter.setOpacity(self.word_opacity * .48)
            painter.drawImage(self.word_rect, self._word, source)
        painter.restore()
