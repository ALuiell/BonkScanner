
"""Cached native garland, ice lettering and snow breakup for Support cards."""
from functools import lru_cache
import math
from random import Random

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from .scene import glow


RIM = "#77949e"
WAVE_START = .69
WAVE_END = 1.43
TAKEOFF = WAVE_END + .16
CAPTION_RISE = .72
SCATTER = 3.22
TAIL = .48
CARD_EXIT = 1.8
_RIM_COLORS = ("#e8b476", "#9ad0d8", "#e5a88f", "#e2c38d", "#96bbc8")
_CARD_SNOW = (RIM, "#adc9d9", "#e1eef5", "#7999b0")
_ALPHA_STEPS = 32
_MASK_RAMP = bytes(256) + bytes(round(i * 255 / 20) for i in range(1, 20)) + b"\xff" * 257


def ease(value):
    value = max(0., min(1., value))
    return value * value * (3 - 2 * value)


def _image(width, height, dpr):
    image = QImage(round(width * dpr), round(height * dpr), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    return image


def _line(painter, points, color, width):
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(*point)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPath(path)


def garland_wave(elapsed):
    return 3 * (elapsed - WAVE_START) / (WAVE_END - WAVE_START)


@lru_cache(maxsize=20)
def _bulb(color, dpr):
    image = _image(18, 18, dpr)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        glow(painter, 9, 9, 8.1, color, 1)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(9, 9), 1.4, 1.65)
        painter.setBrush(QColor("#fcf0df"))
        painter.drawEllipse(QPointF(8.73, 8.48), .64, .63)
    return QPixmap.fromImage(image)


class SupportRim:
    def __init__(self, width, height, dpr):
        right, bottom = width - 3, height - 3
        rim = QPainterPath(QPointF(14, 3))
        rim.quadTo(width * .28, 8, width * .37, 3)
        rim.quadTo(width * .53, 8, width * .67, 3)
        rim.quadTo(width * .82, 8, right - 11, 3)
        rim.quadTo(right, 3, right, 14)
        rim.quadTo(right - 5, height * .52, right, bottom - 11)
        rim.quadTo(right, bottom, right - 11, bottom)
        rim.quadTo(width * .75, bottom - 6, width * .65, bottom)
        rim.quadTo(width * .49, bottom - 6, width * .35, bottom)
        rim.quadTo(width * .2, bottom - 6, 14, bottom)
        rim.quadTo(3, bottom, 3, bottom - 11)
        rim.quadTo(8, height * .52, 3, 14)
        rim.quadTo(3, 3, 14, 3)
        wire = _image(width, height, dpr)
        with QPainter(wire) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(RIM), .9))
            painter.drawPath(rim)
            frost = QColor(168, 196, 215, 136)
            for line in (((0,17),(-4,25),(-9,28),(-11,36),(-19,42)),
                         ((-9,28),(-9,22),(-14,19)), ((-4,25),(-1,30),(-1,36))):
                _line(painter, [(right + x, y) for x, y in line], frost, .72)

        # The top lamps form four pairs, from the outside to the center.
        xs = (.061, .178, .308, .437, .563, .692, .822, .939)
        lamps = [(width * x, y) for x, y in zip(xs, (3.5, 5.7, 4.6, 5.7, 5.2, 5.3, 5.9, 4.2))]
        lamps += [(right - 1.6, height * y) for y in (.24, .48, .77)]
        lamps += [(width * x, bottom - (1.4 if i % 3 else .4)) for i, x in enumerate(reversed(xs))]
        lamps += [(4.4, height * y) for y in (.78, .53, .28)]
        self.wire = QPixmap.fromImage(wire)
        self.lamps = tuple((QPointF(x - 9, y - 9), _bulb(_RIM_COLORS[i % len(_RIM_COLORS)], dpr))
                           for i, (x, y) in enumerate(lamps))
        still = wire.copy()
        with QPainter(still) as painter:
            painter.setOpacity(.54)
            for point, pixmap in self.lamps:
                painter.drawPixmap(point, pixmap)
        self.still = QPixmap.fromImage(still)

    @staticmethod
    def moving(elapsed, thanks):
        if thanks:
            return WAVE_START <= elapsed < WAVE_END + (WAVE_END - WAVE_START) * 1.15 / 3
        return elapsed < 1.65

    def paint(self, painter, elapsed, thanks):
        if not self.moving(elapsed, thanks):
            painter.drawPixmap(0, 0, self.still)
            return
        painter.drawPixmap(0, 0, self.wire)
        wave = garland_wave(elapsed)
        trail = 1 - ease((wave - 3) / 1.15)
        blink = 1 - ease(elapsed / 1.65)
        for i, (point, pixmap) in enumerate(self.lamps):
            brightness = .54
            if thanks and i < 8:
                rank = min(i, 7 - i)
                brightness += .46 * trail * math.exp(-((rank - min(3, wave)) / .63) ** 2)
            elif not thanks:
                brightness += .29 * blink * max(0., math.sin(elapsed * 5.8 - i * .72))
            painter.setOpacity(brightness)
            painter.drawPixmap(point, pixmap)
        painter.setOpacity(1)


def _particle_opacity(elapsed, release, duration):
    born = min(1., (elapsed - release) / .12)
    tail = min(1., (duration - elapsed) / TAIL)
    return born * tail * tail


def _paint_snow(painter, particles, colors, elapsed, duration, x, y, gravity, fade):
    # Batch same-color flecks so painting scales with opacity levels, not grain count.
    groups = {}
    for px, py, release, vx, vy, size, tint in particles:
        if elapsed <= release:
            continue
        age = (elapsed - release) / (duration - release)
        opacity = int(_ALPHA_STEPS * _particle_opacity(elapsed, release, duration) * (1 - fade * age) + .5)
        if opacity:
            groups.setdefault((tint, opacity), []).append(
                QRectF(x + px + vx * age, y + py + vy * age + gravity * age * age, size, size)
            )
    painter.setPen(Qt.NoPen)
    for (tint, opacity), rects in groups.items():
        painter.setOpacity(opacity / _ALPHA_STEPS)
        painter.setBrush(colors[tint])
        painter.drawRects(rects)
    painter.setOpacity(1)


class _Art(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.hide()


class IceCaption(_Art):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("christmasIceCaption")
        self._text = ""
        self._key = None
        self._layers = ()
        self._grains = ()
        self._particles = ()
        self._particles_source = None
        self._colors = (QColor(RIM),)
        self._dirty = QRect()
        self._dirty_y = None
        self.elapsed = self.duration = 0.

    def setText(self, text):  # noqa: N802
        if text != self._text:
            self._text = text
            self.setAccessibleName(text)
            if not self.isHidden():
                self._dirty_y = None
                self.advance(self.elapsed, self.duration)

    def prepare(self):
        font = QFont(self.font())
        key = (self.width(), self.devicePixelRatioF(), self._text, font.key())
        if key == self._key:
            return
        self._key = key
        width, dpr, text, _ = key
        font.setPixelSize(17)
        font.setBold(True)
        advance = QFontMetricsF(font).horizontalAdvance(text)
        font.setPixelSize(max(1, min(17, int(17 * (width - 12) / max(1., advance)))))
        metrics = QFontMetricsF(font)
        glyph = QPainterPath()
        glyph.addText((width - metrics.horizontalAdvance(text)) / 2, 21, font, text)
        self._bounds = glyph.boundingRect().adjusted(-2, -2, 2, 2).toAlignedRect()
        left, top = self._bounds.left(), self._bounds.top()
        glyph.translate(-left, -top)
        tint = QLinearGradient(0, 5 - top, 0, 24 - top)
        for stop, color in ((0, "#eef8ff"), (.4, "#c8e4f8"), (.58, "#a6cce8"), (1, "#80a8c6")):
            tint.setColorAt(stop, QColor(color))
        image = _image(self._bounds.width(), self._bounds.height(), dpr)
        rng = Random(781)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.strokePath(glyph, QPen(QColor(134, 188, 223, 64), 1.6))
            painter.fillPath(glyph, tint)
            painter.strokePath(glyph, QPen(QColor("#a3c7df"), .32))
            painter.setClipPath(glyph)
            sparkle = QColor(238, 248, 255, 69)
            for y in range(0, self._bounds.height(), 2):
                for x in range(0, self._bounds.width(), 2):
                    if rng.random() > .61:
                        painter.fillRect(QRectF(x, y, 1.1, .65), sparkle)
        self._split_glyph(image, rng)

    def _split_glyph(self, image, rng):
        # Every tile and the snow that leaves it share a pixel origin and release time.
        # Copy physical pixel bands so adjacent tiles partition the glyph at fractional DPI, too.
        dpr = image.devicePixelRatio()
        count = 12
        layers = [_image(self._bounds.width(), self._bounds.height(), dpr) for _ in range(count)]
        tile_size = max(1, round(2 * dpr))
        right, bottom = image.width(), image.height()
        stride = image.bytesPerLine()
        source = image.constBits()
        pixels = [layer.bits() for layer in layers]
        grains = []
        for y in range(0, bottom, tile_size):
            for x in range(0, right, tile_size):
                layer = rng.randrange(count)
                strongest = strongest_x = strongest_y = 0
                for yy in range(y, min(y + tile_size, bottom)):
                    start = yy * stride + x * 4
                    end = yy * stride + min(x + tile_size, right) * 4
                    pixels[layer][start:end] = source[start:end]
                    for index in range(start + 3, end, 4):
                        alpha = source[index]
                        if alpha > strongest:
                            strongest, strongest_x, strongest_y = alpha, (index - start) // 4 + x, yy
                if strongest > 145:
                    grains.append((strongest_x / dpr, strongest_y / dpr, layer * .035,
                                   rng.uniform(-26, 26), rng.uniform(-22, 4), rng.uniform(.7, 1.5), 0))
        self._intact = QPixmap.fromImage(image)
        self._layers = tuple(QPixmap.fromImage(layer) for layer in layers)
        self._grains = tuple(grains)

    @staticmethod
    def scatter_at(duration):
        return max(TAKEOFF + CAPTION_RISE, duration - (5.5 - SCATTER))

    def place(self, x, y, width):
        top = max(0, y - 112)
        # Let the first ice pixels overlap the top edge as the caption lifts off.
        self.setGeometry(x, top, width, y - top + 22)
        self._dirty_y = None

    def advance(self, elapsed, duration):
        self.prepare()
        scatter = self.scatter_at(duration)
        if duration != self.duration or self._particles_source is not self._grains:
            self.duration = duration
            self._particles_source = self._grains
            self._particles = tuple((x, y, scatter + delay, vx, vy, size, tint)
                                    for x, y, delay, vx, vy, size, tint in self._grains)
        self.elapsed = elapsed
        y = self._y()
        resting = TAKEOFF + CAPTION_RISE <= elapsed <= scatter
        if not resting or y != self._dirty_y:
            dirty = self._bounds.translated(0, round(y)).adjusted(-28, -24, 28, 8)
            self.update(self._dirty.united(dirty))
            self._dirty = dirty
        self._dirty_y = y

    def _y(self):
        rise = ease((self.elapsed - TAKEOFF) / CAPTION_RISE)
        drift = ease((self.elapsed - self.scatter_at(self.duration)) / 1.18)
        return self.height() - 41 - 34 * rise - 22 * drift

    def paintEvent(self, _event):  # noqa: N802
        elapsed, duration = self.elapsed, self.duration
        if not TAKEOFF <= elapsed < duration:
            return
        scatter = self.scatter_at(duration)
        x, y = self._bounds.left(), self._bounds.top() + self._y()
        origin = QPointF(x, y)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            if elapsed <= scatter:
                painter.setOpacity(ease((elapsed - TAKEOFF) / .48))
                painter.drawPixmap(origin, self._intact)
            elif elapsed < scatter + .845:
                for i, layer in enumerate(self._layers):
                    opacity = 1 - ease((elapsed - scatter - i * .035) / .46)
                    if opacity:
                        painter.setOpacity(opacity)
                        painter.drawPixmap(origin, layer)
            if elapsed > scatter:
                _paint_snow(painter, self._particles, self._colors, elapsed, duration, x, y, 0, .45)


@lru_cache(maxsize=8)
def _erosion_field(width, height):
    """Sample at half scale and let Qt interpolate the breakup mask."""
    x_edge = [min(x, width - 1 - x) * 1.34 / width for x in range(width)]
    x_phase = [(math.sin(.44 * x), math.cos(.44 * x), math.sin(1.02 * x), math.cos(1.02 * x))
               for x in range(width)]
    threshold = bytearray()
    for y in range(height):
        y_edge = min(y, height - 1 - y) * 1.34 / height
        a, b = .047 * math.cos(.62 * y), .047 * math.sin(.62 * y)
        c, d = .034 * math.sin(.84 * y), .034 * math.cos(.84 * y)
        for edge, (s1, c1, s2, c2) in zip(x_edge, x_phase):
            roughness = a * s1 + b * c1 + c * s2 + d * c2
            threshold.append(round(255 * max(0., min(edge, y_edge) + roughness)))
    return bytes(threshold)


@lru_cache(maxsize=8)
def _card_grains(width, height):
    rng = Random(209)
    particles = []
    for _ in range(260):
        x, y = rng.random(), rng.random()
        distance, dx, dy = min((x, -1, 0), (1 - x, 1, 0), (y, 0, -1), (1 - y, 0, 1))
        particles.append((x * width, y * height, max(0., distance * 1.34 + rng.uniform(-.05, .05)),
                          dx * rng.uniform(12, 36) + rng.uniform(-6, 9),
                          dy * rng.uniform(7, 24) + rng.uniform(-8, 8),
                          rng.uniform(.7, 2.2), rng.randrange(len(_CARD_SNOW))))
    return tuple(particles)


class CardCrumble(_Art):
    MARGIN = 37

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("christmasSupportCrumble")
        self.snapshot = QPixmap()
        self.progress = self.elapsed = self.duration = 0.
        self._particles = ()
        self._colors = tuple(QColor(color) for color in _CARD_SNOW)
        self._key = None

    def prepare(self, plaque, duration):
        width, height, dpr = plaque.width(), plaque.height(), plaque.devicePixelRatioF()
        key = (width, height, dpr, duration)
        if key != self._key:
            self._key = key
            self.duration = duration
            self._card_rect = QRectF(0, 0, width, height)
            # Format_Alpha8 requires a four-byte-aligned stride.
            mask_width = (width + 7) // 8 * 4
            mask_height = (height + 1) // 2
            self._mask_size = (mask_width, mask_height)
            self._thresholds = _erosion_field(mask_width, mask_height)
            self._buffer = _image(width, height, dpr)
            details = _image(width, 22, dpr)
            with QPainter(details) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                for x in (.17, .72):
                    left = width * x
                    _line(painter, ((left, 1), (left - 4, 8), (left, 13), (left - 6, 20)),
                          QColor("#a4c4d5"), .68)
            self._cracks = QPixmap.fromImage(details)
            self._particles = tuple((x, y, duration - CARD_EXIT * (1 - fraction), vx, vy, size, tint)
                                    for x, y, fraction, vx, vy, size, tint in _card_grains(width, height))

    def place(self, x, y):
        margin = self.MARGIN
        width = round(self._card_rect.width()) + margin * 2
        height = round(self._card_rect.height()) + margin * 2
        if self.x() != x - margin or self.y() != y - margin or self.width() != width or self.height() != height:
            self.setGeometry(x - margin, y - margin, width, height)

    def capture(self, plaque):
        self.snapshot = plaque.grab()

    def advance(self, elapsed, progress):
        self.elapsed = elapsed
        self.progress = progress
        self.update()

    def reset(self):
        self.snapshot = QPixmap()
        self.hide()

    def paintEvent(self, _event):  # noqa: N802
        if self.snapshot.isNull():
            return
        progress = self.progress
        margin = self.MARGIN
        with QPainter(self) as painter:
            if progress <= 0:
                painter.drawPixmap(margin, margin, self.snapshot)
            elif progress < .76:
                width, height = self._mask_size
                start = 275 - round(255 * progress)
                alpha = self._thresholds.translate(_MASK_RAMP[start:start + 256])
                mask = QImage(alpha, width, height, width, QImage.Format_Alpha8)
                with QPainter(self._buffer) as card:
                    card.setCompositionMode(QPainter.CompositionMode_Source)
                    card.drawPixmap(0, 0, self.snapshot)
                    card.setCompositionMode(QPainter.CompositionMode_SourceOver)
                    card.setOpacity(min(.48, progress * 2.4))
                    card.drawPixmap(0, 0, self._cracks)
                    card.setOpacity(1)
                    card.setRenderHint(QPainter.SmoothPixmapTransform)
                    card.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                    card.drawImage(self._card_rect, mask)
                painter.drawImage(QPointF(margin, margin), self._buffer)
            _paint_snow(painter, self._particles, self._colors, self.elapsed, self.duration,
                        margin, margin, 6, .78)
