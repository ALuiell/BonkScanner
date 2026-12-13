"""Christmas artwork anchored to the live, adaptive Scanner layout."""
from __future__ import annotations

import math
import random
import time
from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QRegion, QTransform,
)
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from ui import i18n as l10n
from ui.shared import resource_path
from ui.themes.lifecycle import ThemeResources
from .aurora import DiffuseNorthernLights
from .flights import ANGLED_FLIGHTS, SNOW_CLEAR_PROGRESS
from .snowball import SnowballPrank


GARLAND_HEIGHT = 14
GARLAND_WIRE_Y = 3


def _sample(seed):
    value = math.sin(seed * 127.1 + 311.7) * 43758.5453
    return value - math.floor(value)


def _settled_snow(fraction, onset):
    # Ease into each deposit, then fill out its shoulders as more snow lands.
    growth = max(0.0, min(1.0, (fraction - onset) / (1 - onset)))
    return growth * growth * (3 - 2 * growth)


@lru_cache(maxsize=32)
def _glow_image(color):
    color = QColor(color)
    image = QImage(96, 96, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    edge = QColor(color)
    edge.setAlpha(0)
    gradient = QRadialGradient(QPointF(48, 48), 48)
    gradient.setColorAt(0, color)
    halo = QColor(color)
    halo.setAlphaF(.44)
    gradient.setColorAt(.35, halo)
    gradient.setColorAt(1, edge)
    with QPainter(image) as painter:
        painter.fillRect(image.rect(), gradient)
    return QPixmap.fromImage(image)


def glow(painter, x, y, radius, color, strength):
    pixmap = _glow_image(color)
    painter.setOpacity(strength)
    painter.drawPixmap(QRectF(x - radius, y - radius, radius * 2, radius * 2), pixmap, QRectF(pixmap.rect()))
    painter.setOpacity(1)


class WinterClock(QObject):
    """One pausable clock for all decorations and Support presentations."""
    changed = Signal(float)

    def __init__(self, window, frame_ms):
        super().__init__(window)
        self.resources = ThemeResources()
        self.window = window
        self.time = 0.0
        self.enabled = False
        self.disposed = False
        self._pulse_started = -100.0
        self._last = time.perf_counter()
        with self.resources as resources:
            resources.callback(self.deleteLater)
            self.timer = resources.own(QTimer(self))
            self.timer.setTimerType(Qt.PreciseTimer)
            self.timer.setInterval(frame_ms)
            resources.connect(self.timer.timeout, self._tick)
            resources.event_filter(window, self)
            resources.connect(QApplication.instance().applicationStateChanged, self.refresh)

    @property
    def pulse_age(self):
        return self.time - self._pulse_started

    @property
    def visual_time(self):
        """Interpolate between shared ticks for short, local animations."""
        if self.timer.isActive():
            return self.time + min(.1, max(0., time.perf_counter() - self._last))
        return self.time

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.refresh()

    def refresh(self, *_args):
        running = (self.enabled and not self.disposed and self.window.isVisible()
                   and not self.window.isMinimized()
                   and QApplication.instance().applicationState() == Qt.ApplicationActive)
        if running and not self.timer.isActive():
            self._last = time.perf_counter()
            self.timer.start()
        elif not running:
            self.timer.stop()

    def pulse(self):
        if self.disposed:
            return
        self._pulse_started = self.time
        self.changed.emit(self.time)
        self.refresh()

    def _tick(self):
        now = time.perf_counter()
        self.time += max(0.0, min(.1, now - self._last))
        self._last = now
        self.changed.emit(self.time)

    def eventFilter(self, _watched, event):  # noqa: N802
        if event.type() in (QEvent.Show, QEvent.Hide, QEvent.WindowStateChange):
            self.refresh()
        return False

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        self.enabled = False
        self.timer.stop()
        self.resources.close()


class _Surface(QWidget):
    def __init__(self, parent, name):
        super().__init__(parent)
        self.setObjectName(name)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setStyleSheet("background: transparent; border: none;")
        self.hide()


class _Sprite(_Surface):
    def __init__(self, parent, image, name):
        super().__init__(parent, name)
        self.source = image
        self._key = None
        self._cached = QPixmap()

    def paintEvent(self, _event):  # noqa: N802
        key = (self.width(), self.height(), self.devicePixelRatioF())
        if key != self._key:
            self._cached = self.source.scaled(
                round(self.width() * key[2]), round(self.height() * key[2]),
                Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            self._cached.setDevicePixelRatio(key[2])
            self._key = key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cached)


class WinterSkeleton(_Sprite):
    def __init__(self, parent, image, clock):
        super().__init__(parent, image, "christmasSkeleton")
        self.clock = clock
        self._lights_started = 0.0
        garland = ((41, 39), (56, 43), (71, 47), (89, 54), (108, 55),
                   (127, 58), (149, 59), (170, 58), (187, 43), (198, 27),
                   (209, 20), (224, 42), (241, 54), (259, 58), (280, 61),
                   (302, 63), (324, 63))
        tangled = ((753, 46, -.4), (792, 101, -.65), (787, 94, .4), (835, 150, -.6),
                   (821, 169, .4), (875, 221, -.5), (923, 247, .8), (1008, 237, .4),
                   (1085, 244, -.5), (1083, 285, .8), (982, 270, -.9), (1140, 249, .5),
                   (1156, 276, -.4), (1063, 293, .8), (1025, 267, -.4), (1113, 255, .3),
                   (1139, 298, .8))
        scale = 1275 / 355
        self.strands = (
            ([(30 + x * scale, 70 + y * scale, 0) for x, y in garland],
             ("#ef7886", "#edc481", "#97dce5", "#a6c7ad"), 6.3, 8.4, 26, 1.8, 0),
            ([(30 + x - 5 * math.sin(angle), 70 + y + 5 * math.cos(angle), math.degrees(angle))
              for x, y, angle in tangled],
             ("#b8dce4", "#e2c199", "#9dc4d5", "#adc8b3"), 3.8, 6, 22, 1.2, .30),
        )
        # The box and lid are baked into the sprite in front of the torso strand.
        body = QPainterPath()
        body.addRoundedRect(QRectF(472, 252, 146, 112), 11, 11)
        lid = QPainterPath()
        lid.addRoundedRect(QRectF(464, 232, 162, 30), 8, 8)
        self._gift = body.united(lid)
        sprite = QPainterPath()
        sprite.addRect(QRectF(0, 0, 1340, 400))
        self._lights_clip = sprite.subtracted(self._gift)
        self._light_cache_key = None
        self._light_tiles = ()

    def _cache_lights(self, key):
        width, height, dpr = key
        sx, sy = width / 1340, height / 400
        tiles = []
        for lamps, colors, rx, ry, halo, period, offset in self.strands:
            for index, (x, y, angle) in enumerate(lamps):
                if self._gift.contains(QPointF(x, y)):
                    continue
                bounds = QRectF((x - halo) * sx, (y - halo) * sy,
                                2 * halo * sx, 2 * halo * sy).toAlignedRect()
                tile = QPixmap(math.ceil(bounds.width() * dpr), math.ceil(bounds.height() * dpr))
                tile.setDevicePixelRatio(dpr)
                tile.fill(Qt.transparent)
                color = colors[index % len(colors)]
                with QPainter(tile) as painter:
                    painter.setRenderHint(QPainter.Antialiasing)
                    painter.setRenderHint(QPainter.SmoothPixmapTransform)
                    painter.translate(-bounds.x(), -bounds.y())
                    painter.scale(sx, sy)
                    painter.setClipPath(self._lights_clip)
                    glow(painter, x, y, halo, color, .86)
                    painter.translate(x, y)
                    painter.rotate(angle)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(color))
                    painter.drawEllipse(QPointF(), rx, ry)
                    painter.setBrush(QColor("#fff5df"))
                    painter.drawEllipse(QPointF(-rx * .18, -ry * .32), rx * .31, ry * .36)
                tiles.append((bounds.topLeft(), tile, period, offset - index * .14))
        self._light_cache_key = key
        self._light_tiles = tiles

    def restart_lights(self):
        self._lights_started = self.clock.time
        self.update()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        key = (self.width(), self.height(), self.devicePixelRatioF())
        if key != self._light_cache_key:
            self._cache_lights(key)
        painter = QPainter(self)
        elapsed = self.clock.time - self._lights_started
        for origin, tile, period, offset in self._light_tiles:
            cycle = (elapsed / period + offset) % 1.0
            # A short rise and a longer fade, with a pause between flashes.
            if cycle >= .55:
                continue
            rise = _settled_snow(cycle / .12, 0)
            fade = _settled_snow((cycle - .27) / .28, 0)
            strength = rise * (1 - fade)
            if strength > .02:
                painter.setOpacity(strength)
                painter.drawPixmap(origin, tile)


def _paint_snowbank(painter, x, y, width, height, colors):
    painter.save()
    painter.translate(x, y)
    painter.scale(width, height)
    path = QPainterPath(QPointF(0, 0))
    path.cubicTo(.12, -.03, .15, -.4, .27, -.55)
    path.cubicTo(.38, -.68, .38, -1.04, .53, -.99)
    path.cubicTo(.65, -.96, .68, -.58, .77, -.46)
    path.cubicTo(.86, -.36, .87, -.15, 1, 0)
    path.quadTo(.5, .19, 0, 0)
    gradient = QLinearGradient(0, -1, 0, .09)
    for stop, color in zip((0, .5, 1), colors):
        gradient.setColorAt(stop, QColor(color))
    painter.fillPath(path, gradient)
    painter.restore()


class _SnowCycle:
    ACCUMULATION_SECONDS = 24
    GUST_SECONDS = 2.4
    WAKE_SECONDS = 1.2
    PERIOD_SECONDS = ACCUMULATION_SECONDS + GUST_SECONDS + WAKE_SECONDS
    ROUTES = ("Rising arc", "Left climb", "Low sweep", "High swoop", *ANGLED_FLIGHTS)
    HIGH_SWOOP = 3
    AURORA_FADE_SECONDS = 6

    def aurora(self, elapsed):
        cycle, phase = divmod(elapsed - self.started_at, self.PERIOD_SECONDS)
        if phase < self.ACCUMULATION_SECONDS:
            phase += self.PERIOD_SECONDS
            cycle -= 1
        if cycle < 0:
            return None, 0
        return (phase - self.ACCUMULATION_SECONDS) / self.GUST_SECONDS, (
            self.first_route + int(cycle)
        ) % len(self.ROUTES)

    def __init__(self):
        self.started_at = 0.0
        self.first_route = 0

    def play_gust(self, elapsed, route=0):
        self.started_at = elapsed - self.ACCUMULATION_SECONDS
        self.first_route = route

    def sample(self, elapsed):
        cycle, phase = divmod(elapsed - self.started_at, self.PERIOD_SECONDS)
        route = (self.first_route + int(cycle)) % len(self.ROUTES)
        if phase < self.ACCUMULATION_SECONDS:
            return phase / self.ACCUMULATION_SECONDS, None, route
        progress = (phase - self.ACCUMULATION_SECONDS) / self.GUST_SECONDS
        return 1.0, progress, route


class _HeaderSnow(_Surface):
    def __init__(self, parent):
        super().__init__(parent, "christmasHeaderSnow")
        self._accumulation = 0.0
        self._sweep = None
        self._peak = QPixmap()
        self._peak_key = None
        self._base = QPixmap()
        self._base_key = None
        self._drifts = QPixmap()
        self._drifts_key = None
        self.tree_center = None
        self.gift_groups = ()

    def place_decorations(self, tree, left, right):
        center = None if tree.isEmpty() else tree.center().x()
        groups = []
        if center is not None:
            # The big stack sits by the tree. Smaller parcels use the
            # available snow line between the tree and the header controls.
            tree_left, tree_right = tree.left(), tree.right()
            left_space = tree_left - left
            right_space = right - tree_right
            if left_space >= 46:
                groups.append((tree_left - 25, ((-7, 0, .84, 0), (7, 0, .72, 1), (-3, 10, .58, 2))))
            if right_space >= 37:
                groups.append((tree_right + 22, ((-5, 0, .76, 1), (7, 0, .59, 2))))
            if left_space >= 122:
                groups.append((left + int(left_space * .34), ((-5, 0, .68, 1), (6, 0, .56, 0))))
            if right_space >= 74:
                groups.append((tree_right + int(right_space * .76), ((0, 0, .73, 0),)))
        groups = tuple(groups)
        if center != self.tree_center or groups != self.gift_groups:
            self.tree_center, self.gift_groups = center, groups
            self.update()

    def set_accumulation(self, fraction, sweep=None):
        # Repaint at subpixel increments instead of visible height steps.
        threshold = 1 / (256 * self.devicePixelRatioF())
        if (sweep != self._sweep or abs(fraction - self._accumulation) >= threshold
                or (fraction in (0, 1) and fraction != self._accumulation)):
            self._accumulation = fraction
            self._sweep = sweep
            self.update()

    @staticmethod
    def _paint_gift(painter, x, base, scale, paper, lid, edge, ribbon):
        painter.save()
        painter.translate(x, base)
        painter.scale(scale, scale)
        painter.setPen(QPen(QColor(edge), .8))
        painter.setBrush(QColor(paper))
        painter.drawRoundedRect(QRectF(-10, -12, 20, 12), 2, 2)
        painter.setBrush(QColor(lid))
        painter.drawRoundedRect(QRectF(-11, -15, 22, 4), 1.3, 1.3)
        painter.setPen(QPen(QColor(ribbon), 1.35, Qt.SolidLine, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(QPointF(0, -14), QPointF(0, 0))
        bow = QPainterPath(QPointF(0, -15))
        bow.cubicTo(-12, -16, -4, -23, 0, -15)
        bow.cubicTo(4, -23, 12, -16, 0, -15)
        painter.drawPath(bow)
        painter.restore()

    @staticmethod
    def _paint_tree_stand(painter, x, base):
        painter.save()
        painter.translate(x, base)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#142535"))
        painter.drawEllipse(QRectF(-14, -4, 28, 5))
        painter.setPen(QPen(QColor("#b09987"), .75))
        painter.setBrush(QColor("#896b59"))
        painter.drawRoundedRect(QRectF(-3.5, -15, 7, 13), 1.2, 1.2)
        painter.setPen(QPen(QColor("#83a5b5"), .9))
        painter.setBrush(QColor("#375165"))
        painter.drawRoundedRect(QRectF(-12, -5, 24, 4), 2, 2)
        painter.setPen(QPen(QColor("#a3bfd1"), .65, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(-8, -4), QPointF(8, -4))
        painter.restore()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        width = self.width()
        base = self.height() - 1
        dpr = self.devicePixelRatioF()
        key = (width, self.height(), dpr, self.tree_center, self.gift_groups)
        if key != self._base_key:
            self._base_key = key
            self._base = QPixmap(math.ceil(width * dpr), math.ceil(self.height() * dpr))
            self._base.setDevicePixelRatio(dpr)
            self._base.fill(Qt.transparent)
            with QPainter(self._base) as background:
                background.setRenderHint(QPainter.Antialiasing)
                self._paint_base(background, width, base)
        painter.drawPixmap(0, 0, self._base)
        if self._sweep is None:
            if self._accumulation:
                drift_key = (key, self._accumulation)
                if drift_key != self._drifts_key:
                    self._drifts_key = drift_key
                    if self._drifts.size() != self._base.size() or self._drifts.devicePixelRatio() != dpr:
                        self._drifts = QPixmap(self._base.size())
                        self._drifts.setDevicePixelRatio(dpr)
                    self._drifts.fill(Qt.transparent)
                    with QPainter(self._drifts) as snow:
                        snow.setRenderHint(QPainter.Antialiasing)
                        self._paint_drifts(snow, width, base, self._accumulation)
                painter.drawPixmap(0, 0, self._drifts)
            return
        self._paint_swept_drifts(painter, width, base, dpr)

    def _paint_base(self, painter, width, base):
        painter.fillRect(QRectF(0, base - 1, width, 2), QColor("#283c4e"))
        if self.tree_center is not None:
            self._paint_tree_stand(painter, self.tree_center, base)
        palettes = (
            ("#704657", "#a36574", "#a87783", "#dabe96"),
            ("#31586e", "#527f98", "#719ab0", "#cbdbe6"),
            ("#566071", "#75808d", "#919ca4", "#dbc69c"),
        )
        for center, parcels in self.gift_groups:
            for offset, lift, scale, palette in parcels:
                self._paint_gift(painter, center + offset, base - 2 - lift, scale, *palettes[palette])

    def _paint_swept_drifts(self, painter, width, base, dpr):
        # Cache the full banks, then remove their opacity along the wake.
        # The mask applies to the snow only, so gifts emerge without fading.
        key = (self.width(), self.height(), dpr, self.gift_groups)
        if key != self._peak_key:
            self._peak_key = key
            self._peak = QPixmap(math.ceil(width * dpr), math.ceil(self.height() * dpr))
            self._peak.setDevicePixelRatio(dpr)
            self._peak.fill(Qt.transparent)
            peak_painter = QPainter(self._peak)
            peak_painter.setRenderHint(QPainter.Antialiasing)
            self._paint_drifts(peak_painter, width, base, 1.0)
            peak_painter.end()
        cleared, front, *preview = self._sweep
        snow = QPixmap(self._peak)
        mask_painter = QPainter(snow)
        mask_painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        mask = QLinearGradient(cleared, 0, front, 0)
        for stop in (0, .25, .5, .75, 1):
            mask.setColorAt(stop, QColor(0, 0, 0, round(255 * (1 - _settled_snow(stop, 0)))))
        if preview:
            entry, direction, settle = preview
            # An angled entry leaves the snow outside its wake intact until
            # the end of the gust. Feather the transition at the entry point.
            mask = QLinearGradient(0, 0, width, 0)
            positions = {0, width}
            positions.update(max(0, min(width, x)) for x in (entry, entry + direction * 18, entry + direction * 36))
            positions.update(max(0, min(width, cleared + (front - cleared) * i / 4)) for i in range(5))
            for x in sorted(positions):
                passed = 1 - _settled_snow((x - cleared) / (front - cleared), 0)
                edge = _settled_snow((x - entry) * direction / 36, 0)
                alpha = settle + (1 - settle) * edge * passed
                mask.setColorAt(x / width, QColor(0, 0, 0, round(alpha * 255)))
        mask_painter.fillRect(self.rect(), mask)
        mask_painter.end()
        painter.drawPixmap(0, 0, snow)

    def _paint_drifts(self, painter, width, base, accumulation):
        # A thin dusting arrives first. Individual drifts swell at different
        # times and broaden along the snow line as they deepen.
        dust = _settled_snow(accumulation, .015)
        painter.fillRect(QRectF(0, base - 1.1 * dust, width, 1.1 * dust), QColor("#385067"))
        for start, span, height, onset, colors in (
            (-.06, .37, 12, .085, ("#3c596f", "#2b4256", "#233749")),
            (.17, .38, 9, .22, ("#355267", "#2b4255", "#203344")),
            (.36, .31, 19, .03, ("#526e83", "#3d576d", "#25394e")),
            (.48, .29, 12, .17, ("#587287", "#3d586e", "#25394e")),
            (.67, .39, 10, .12, ("#3e576c", "#2d4357", "#223547")),
        ):
            growth = _settled_snow(accumulation, onset)
            if growth > .001:
                drift_width = width * span * (.68 + .32 * growth)
                drift_x = width * (start + span / 2) - drift_width / 2
                _paint_snowbank(painter, drift_x, base - 1, drift_width, height * growth, colors)
        for index, (center, _parcels) in enumerate(self.gift_groups):
            growth = _settled_snow(accumulation, .09 + .045 * index)
            if growth > .001:
                drift_width = 44 + 25 * growth
                _paint_snowbank(painter, center - drift_width / 2, base - 1, drift_width,
                                22 * growth, ("#557189", "#3b556c", "#263b50"))


class _LogsSnow(_Surface):
    def __init__(self, parent):
        super().__init__(parent, "christmasLogsSnow")
        self.skeleton_rect = QRect()
        self._cache_key = None
        self._surface = QPixmap()

    def paintEvent(self, _event):  # noqa: N802
        dpr = self.devicePixelRatioF()
        key = (self.width(), self.height(), dpr, self.skeleton_rect)
        if key != self._cache_key:
            self._cache_key = key
            self._surface = QPixmap(math.ceil(self.width() * dpr), math.ceil(self.height() * dpr))
            self._surface.setDevicePixelRatio(dpr)
            self._surface.fill(Qt.transparent)
            with QPainter(self._surface) as cached:
                self._paint_snow(cached)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._surface)

    def _paint_snow(self, painter):
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        edge = h - 1
        painter.setPen(Qt.NoPen)
        path = QPainterPath(QPointF(0, edge - 8))
        path.cubicTo(w * .06, edge - 8, w * .105, edge - 14, w * .18, edge - 11)
        path.cubicTo(w * .25, edge - 7, w * .32, edge - 6, w * .4, edge - 9)
        path.cubicTo(w * .49, edge - 13, w * .535, edge - 8, w * .61, edge - 10)
        path.cubicTo(w * .72, edge - 13, w * .84, edge - 8, w, edge - 12)
        path.lineTo(w, h)
        path.lineTo(0, h)
        path.closeSubpath()
        gradient = QLinearGradient(0, edge - 14, 0, h)
        for stop, color in ((0, "#49657a"), (.55, "#30485d"), (1, "#1c2b3e")):
            gradient.setColorAt(stop, QColor(color))
        painter.fillPath(path, gradient)
        if not self.skeleton_rect.isEmpty():
            band = min(w - 5, self.skeleton_rect.width() + 90)
            start = max(0, min(self.skeleton_rect.left() - 54, w - band - 5))
            _paint_snowbank(painter, start, edge - 11, band * .49, 27, ("#526c83", "#304a61", "#253b51"))
            _paint_snowbank(painter, start + band * .43, edge - 11, band * .57, 38,
                       ("#59748b", "#3b536d", "#263a50"))
            _paint_snowbank(painter, start + band * .22, edge - 9, band * .54, 22,
                       ("#60798f", "#425b71", "#2b4056"))


class _Snowfall(_Surface):
    BONK_LETTERS = (
        ("1110", "1001", "1110", "1001", "1110"),
        ("0110", "1001", "1001", "1001", "0110"),
        ("1001", "1101", "1011", "1001", "1001"),
        ("1001", "1010", "1100", "1010", "1001"),
    )

    def __init__(self, parent, clock, count, sleigh):
        super().__init__(parent, "christmasSnowfall")
        self.clock = clock
        rng = random.Random(1729)
        self.flakes = [(rng.random(), rng.random(), rng.uniform(.7, 2.2),
                        rng.uniform(10, 28), rng.uniform(0, math.tau))
                       for _ in range(count)]
        self._ambient_frame = []
        self.header_top = 0
        self.header_bottom = 0
        self.sleigh = sleigh
        self._sleigh_rect = QRectF()
        self._sleigh_angle = 0.0
        self._star_frame = []
        self._bonk_frame = []
        self._bonk_bounds = QRect()
        self.aurora = DiffuseNorthernLights(self, _SnowCycle.AURORA_FADE_SECONDS / _SnowCycle.GUST_SECONDS)
        self.header_gifts = ()
        self.bonk_slots = (QPointF(), QPointF())
        self._bonk_pixels = sorted(
            (letter * 5.6 + column, row, letter * 20 + row * 4 + column)
            for letter, rows in enumerate(self.BONK_LETTERS)
            for row, cells in enumerate(rows)
            for column, pixel in enumerate(cells)
            if pixel == "1"
        )
        self._sleigh_direction = 1
        self._wind_flakes = [(rng.uniform(.025, .96), rng.uniform(4, 22), rng.uniform(.03, .83),
                              rng.uniform(.10, .57), rng.uniform(.55, 2.15))
                             for _ in range(66)]
        self._wind_frame = []
        self._wind_key = None
        self._wind_particles = ()
        self._gust_starts = {}
        self._header_frame = []
        self._header_flakes = [(rng.random(), rng.random(), rng.uniform(14, 33),
                                rng.uniform(.42, 1.3), rng.uniform(0, math.tau)) for _ in range(28)]

    def _position(self, flake, elapsed):
        x, y, _radius, speed, phase = flake
        return QPointF((x * self.width() + elapsed * 2 + math.sin(elapsed * .4 + phase) * 10)
                       % (self.width() + 12) - 6,
                       (y * self.height() + elapsed * speed) % (self.height() + 12) - 6)

    def _header_positions(self, elapsed):
        height = max(1, self.header_bottom - self.header_top)
        frame = []
        for index, (x, offset, speed, size, phase) in enumerate(self._header_flakes):
            # Most flakes settle into the snow line. A few carry on below it.
            length = height + (30 if index % 5 == 0 else -2 - index % 6)
            distance = (offset * length + elapsed * speed) % length
            fade = min(1, distance / 6, (length - distance) / 8)
            drift = elapsed * (1.2 + size) + math.sin(elapsed * .85 + phase) * (2 + size * 3)
            point = QPointF((x * self.width() + drift) % max(1, self.width()),
                            self.header_top + distance)
            frame.append((point, size, fade))
        return frame

    # Direction, edge heights, and the depth (positive) or height (negative)
    # of the middle arc, all measured from the top of the header.
    FLIGHT_PATHS = (
        (1, 26, 2, 14),
        (-1, 29, 25, -24),
        (1, 43, 38, 12),
        (-1, 2, 4, 33),
    )
    angled_flights = dict(enumerate(ANGLED_FLIGHTS.values(), len(FLIGHT_PATHS)))

    def _flight_dimensions(self):
        width = min(98, self.width() * .15)
        return width, self.width() + 1.16 * width

    def flight_direction(self, route):
        flight = self.angled_flights.get(route)
        return flight.direction if flight else self.FLIGHT_PATHS[route][0]

    def wind_arrival(self, x, route):
        flight = self.angled_flights.get(route)
        if flight:
            return flight.wind_arrival(self, x)
        width, distance = self._flight_dimensions()
        direction = self.FLIGHT_PATHS[route][0]
        # Allow for the pitched rear edge, then give the wake room to form.
        return .522 + (direction * (x - self.width() / 2) + .52 * width) / distance

    def fixed_wind_arrival(self, x, route):
        key = (self.width(), x, route)
        if key not in self._gust_starts:
            if len(self._gust_starts) >= 32:
                self._gust_starts.clear()
            self._gust_starts[key] = self.wind_arrival(x, route)
        return self._gust_starts[key]

    def wind_front(self, progress, route):
        flight = self.angled_flights.get(route)
        if flight:
            return flight.wind_front(self, progress)
        _width, distance = self._flight_dimensions()
        direction = self.FLIGHT_PATHS[route][0]
        front = (progress - self.wind_arrival(0, route)) * direction * distance
        return front - direction * distance * SNOW_CLEAR_PROGRESS, front

    def _sleigh_pose(self, progress, route=0):
        if progress is None or progress < 0 or progress > 1:
            return QRectF(), 0.0
        flight = self.angled_flights.get(route)
        if flight:
            return flight.pose(self, progress)
        direction, entry_y, exit_y, dip = self.FLIGHT_PATHS[route]
        width, distance = self._flight_dimensions()
        height = width * 48 / 108
        x = direction * distance * (progress - .5) + self.width() / 2
        y = self.header_top + entry_y + (exit_y - entry_y) * progress + dip * math.sin(math.pi * progress)
        vertical_speed = exit_y - entry_y + dip * math.pi * math.cos(math.pi * progress)
        slope = math.degrees(math.atan2(vertical_speed, distance))
        pitch = direction * 9 * math.tanh(slope / 6)
        return QRectF(x - width / 2, y - height / 2, width, height), pitch

    def _trail_stars(self, progress, route):
        frame = []
        direction = self.flight_direction(route)
        for index in range(int(progress / .027) - 12, int(progress / .027) + 1):
            emitted = index * .027
            age = (progress - emitted) / .34
            if not (0 <= emitted <= 1 and 0 <= age < 1):
                continue
            sleigh, _pitch = self._sleigh_pose(emitted, route)
            x = sleigh.center().x() - direction * (sleigh.width() * .41 + 16 * age)
            # The younger sparks mark the rear of the sleigh. Older sparks curl
            # upward and keep the upper header lit as the sleigh moves on.
            lift = max(0.0, (sleigh.center().y() - self.header_top - 9) * .55)
            y = sleigh.center().y() - 5 - lift * age + (_sample(index + 905) - .5) * 12
            radius = 1.35 + 2.2 * _sample(index + 926)
            opacity = (1 - age) * min(1.0, age * 10)
            frame.append((QPointF(x, y), radius, opacity, index % 3 == 0))
        return frame

    def place_bonk(self, left, right, tree):
        top = self.header_top
        fallback = QPointF(self.width() * .5, top + 11)
        if tree.isEmpty():
            self.bonk_slots = (fallback, fallback)
            return
        near_right = tree.right() + 6
        near_left = tree.left() - 6
        right_slot = QPointF((near_right + right) / 2, top + 8) if right - near_right >= 69 else fallback
        left_slot = QPointF(max(left + 40, near_left - 43), top + 8) if near_left - left >= 78 else fallback
        self.bonk_slots = (right_slot, left_slot)

    def _bonk_sparks(self, progress, route):
        if progress is None:
            return [], QRect()

        direction = self.flight_direction(route)
        target = self.bonk_slots[0 if direction > 0 else 1]
        width = min(98, self.width() * .15)
        distance = self.width() + 1.16 * width
        # Emit whenever the rear of the sleigh is inside the frame,
        # from the entry edge all the way to the exit edge.
        first = (1.01 * width + 5) / distance
        last = 1 - (.15 * width + 5) / distance
        gather_start = last + .065
        gather_end = gather_start + .74
        release_start = gather_end + .27
        release_end = release_start + _SnowCycle.AURORA_FADE_SECONDS / _SnowCycle.GUST_SECONDS
        if not first <= progress < release_end:
            return [], QRect()

        release = max(0.0, (progress - release_start) / (release_end - release_start))
        fade = (1 - release) ** 1.6
        frame = []
        bounds = QRectF()
        pixels = self._bonk_pixels if direction > 0 else reversed(self._bonk_pixels)
        for index, (column, row, seed) in enumerate(pixels):
            fraction = index / (len(self._bonk_pixels) - 1)
            spacing = fraction + (_sample(seed + 944) - .5) * .035 * math.sin(math.pi * fraction)
            emitted = first + (last - first) * spacing
            if progress < emitted:
                continue
            sleigh, pitch = self._sleigh_pose(emitted, route)
            angle = math.radians(pitch)
            rear = sleigh.center() + QPointF(-direction * sleigh.width() * .43 * math.cos(angle),
                                             -direction * sleigh.width() * .43 * math.sin(angle) + 1)
            age = progress - emitted
            drift = min(1.0, age * 3.2)
            drift = drift * drift * (3 - 2 * drift)
            lift = max(0.0, rear.y() - (target.y() + 3 + 6 * math.sin(fraction * math.tau)))
            trail = rear + QPointF((-direction * 17 + (_sample(seed + 671) - .5) * 31) * drift,
                                   (-lift + (_sample(seed + 760) - .5) * 17) * drift)
            letter = target + QPointF((column - 9.9) * 3.15, (row - 2) * 3.35)
            offset = .17 * _sample(seed + 849)
            gather = max(0.0, min(1.0, (progress - gather_start - offset) / (gather_end - gather_start - .17)))
            gather = gather * gather * (3 - 2 * gather)
            point = trail * (1 - gather) + letter * gather
            bend = math.sin(math.pi * gather) * (4 + 7 * _sample(seed + 887))
            point.setY(point.y() - bend)
            point += QPointF((direction * 19 + (_sample(seed + 671) - .5) * 16) * release,
                             (9 + (_sample(seed + 760) - .5) * 12) * release)
            size = .82 + .46 * _sample(seed + 820)
            strength = min(1.0, .22 + age * 15) * fade
            frame.append((point, size, strength, seed % 3))
            bounds = bounds.united(QRectF(point.x() - 4, point.y() - 5, 8, 10))

        return frame, bounds.toAlignedRect()

    def _gust_flakes(self, progress, route):
        frame = []
        direction = self.flight_direction(route)
        wake = 1 - _settled_snow((progress - 1.35) / .15, 0)
        width = self.width()
        key = (width, route, tuple(self._wind_flakes))
        if key != self._wind_key:
            particles = []
            for x, height, delay, reach, size in self._wind_flakes:
                origin = width * (x if direction > 0 else 1 - x)
                start = self.wind_arrival(origin, route) + .09 * delay
                if start < 1.5:
                    duration = min(.58 + .28 * delay, 1.5 - start)
                    particles.append((origin, start, duration, height, delay, reach * width, size))
            self._wind_particles = particles
            self._wind_key = key
        for origin, start, duration, height, delay, reach, size in self._wind_particles:
            travel = (progress - start) / duration
            if 0 < travel < 1:
                tumble = math.sin(travel * math.tau + delay * 8) * 10 * travel
                px = origin + direction * reach * travel
                py = (self.header_bottom - height
                      - (18 + 25 * delay) * math.sin(math.pi * travel)
                      + (88 + 205 * delay) * travel ** 1.75 + tumble)
                ramp = _settled_snow(travel / .065, 0)
                opacity = math.sin(math.pi * travel) ** .75 * ramp * wake
                frame.append((QPointF(px, py), size, opacity))
        return frame

    def advance(self, elapsed, gust_progress, route, aurora_progress, aurora_route):
        if not self.isVisible():
            return
        sleigh_rect, angle = self._sleigh_pose(gust_progress, route)
        dirty = QRegion()
        for rect, pitch in ((self._sleigh_rect, self._sleigh_angle), (sleigh_rect, angle)):
            if not rect.isEmpty():
                sweep = QTransform().translate(rect.center().x(), rect.center().y())
                sweep.rotate(pitch)
                sweep.translate(-rect.center().x(), -rect.center().y())
                dirty |= sweep.mapRect(rect).adjusted(-2, -2, 2, 2).toAlignedRect()
        self._sleigh_rect, self._sleigh_angle = sleigh_rect, angle
        self._sleigh_direction = self.flight_direction(route)

        stars = self._trail_stars(gust_progress, route) if gust_progress is not None else []
        for point, _size, _opacity, _warm in self._star_frame + stars:
            dirty |= QRect(round(point.x()) - 6, round(point.y()) - 6, 13, 13)
        self._star_frame = stars

        if self.aurora is None:
            sparks, bounds = self._bonk_sparks(aurora_progress, aurora_route)
        else:
            sparks = []
            bounds = self.aurora.advance(aurora_progress, aurora_route)
        dirty |= self._bonk_bounds
        dirty |= bounds
        self._bonk_frame, self._bonk_bounds = sparks, bounds

        header_frame = self._header_positions(elapsed)
        for point, _size, _opacity in self._header_frame + header_frame:
            dirty |= QRect(round(point.x()) - 3, round(point.y()) - 3, 7, 7)
        self._header_frame = header_frame

        wind_frame = self._gust_flakes(gust_progress, route) if gust_progress is not None else []
        for point, _size, _opacity in self._wind_frame + wind_frame:
            dirty |= QRect(round(point.x()) - 16, round(point.y()) - 6, 33, 13)
        self._wind_frame = wind_frame
        ambient = [self._position(flake, elapsed) for flake in self.flakes]
        # Invalidate each particle separately, but batch the union in Qt.
        # Repeatedly unioning an already fragmented region grows quadratically.
        dots = [QRegion(QRect(round(point.x()) - 5, round(point.y()) - 5, 11, 11))
                for point in self._ambient_frame + ambient]
        while len(dots) > 1:
            pairs = [left.united(right) for left, right in zip(dots[::2], dots[1::2])]
            dots = pairs + (dots[-1:] if len(dots) % 2 else [])
        if dots:
            dirty |= dots[0]
        self._ambient_frame = ambient
        self.update(dirty)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        region = event.region()
        if self.aurora is not None and region.intersects(self._bonk_bounds):
            self.aurora.paint(painter)
        flake_pen = QPen(QColor(189, 212, 223, 95), .65)
        dot_color = QColor(189, 212, 223, 80)
        for index, point in enumerate(self._ambient_frame):
            if not region.intersects(QRect(round(point.x()) - 3, round(point.y()) - 3, 7, 7)):
                continue
            radius = self.flakes[index][2]
            if index % 3 == 0:
                painter.setPen(flake_pen)
                for dx, dy in ((radius, 0), (radius * .5, radius * .8660254), (-radius * .5, radius * .8660254)):
                    painter.drawLine(QPointF(point.x() - dx, point.y() - dy),
                                     QPointF(point.x() + dx, point.y() + dy))
            else:
                painter.setPen(Qt.NoPen)
                painter.setBrush(dot_color)
                painter.drawEllipse(point, radius * .45, radius * .45)

        painter.setPen(Qt.NoPen)
        for index, (point, size, opacity) in enumerate(self._header_frame):
            color = QColor(207, 229, 241, round((106 + 30 * size) * opacity))
            if index % 6 == 0:
                painter.setPen(QPen(color, .6))
                painter.drawLine(point - QPointF(size, 0), point + QPointF(size, 0))
                painter.drawLine(point - QPointF(0, size), point + QPointF(0, size))
                painter.setPen(Qt.NoPen)
            else:
                painter.setBrush(color)
                painter.drawEllipse(point, size, size * .8)

        for point, size, opacity in self._wind_frame:
            color = QColor(212, 234, 247, round(184 * opacity))
            if size >= 1.54:
                painter.setPen(QPen(color, size * .55, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(point - QPointF(self._sleigh_direction * size * 6.3, size * 1.4), point)
            else:
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(point, size * .9, size * .75)

        for point, radius, opacity, warm in self._star_frame:
            color = QColor("#ffe3ad" if warm else "#d3edff")
            color.setAlphaF(.78 * opacity)
            x, y = point.x(), point.y()
            star = QPainterPath(QPointF(x, y - radius))
            for dx, dy in ((.25, -.25), (.85, 0), (.25, .25), (0, 1),
                           (-.25, .25), (-.85, 0), (-.25, -.25)):
                star.lineTo(x + radius * dx, y + radius * dy)
            star.closeSubpath()
            painter.fillPath(star, color)

        aurora_colors = ("#84e7d4", "#a4dfff", "#b8a5f5")
        painter.setPen(Qt.NoPen)
        for point, radius, opacity, tint in self._bonk_frame:
            halo = QColor(aurora_colors[tint])
            halo.setAlphaF(.33 * opacity)
            painter.setBrush(halo)
            painter.drawEllipse(point, radius + 1.55, radius + 2.4)
            color = QColor("#d9fff2" if tint == 0 else "#e6e6ff")
            color.setAlphaF(.92 * opacity)
            painter.setBrush(color)
            painter.drawEllipse(point, radius, radius * 1.12)

        if not self._sleigh_rect.isEmpty():
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.translate(self._sleigh_rect.center())
            painter.rotate(self._sleigh_angle)
            painter.scale(self._sleigh_direction, 1)
            painter.drawPixmap(self._sleigh_rect.translated(-self._sleigh_rect.center()),
                               self.sleigh, QRectF(self.sleigh.rect()))


class _Garland(_Surface):
    COLORS = ("#b5dfff", "#e4f5ff", "#a3c8fb", "#e6d7ac", "#d6e9f8")

    def __init__(self, parent, pine, clock):
        super().__init__(parent, "christmasDividerGarland")
        self.pine = pine
        self.clock = clock
        self._strand_width = 0
        self._wire = QPainterPath()
        self._bulbs = []
        self._base = QPixmap()
        self._base_key = None

    def _place_bulbs(self, width):
        self._strand_width = width
        self._wire = QPainterPath(QPointF(0, GARLAND_WIRE_Y))
        self._bulbs.clear()
        count = max(1, round(width / 28))
        spacing = width / count
        for index in range(count):
            start = index * spacing
            x = start + spacing * .5
            sag = 1 + _sample(index + 101) * 1.7
            y = GARLAND_WIRE_Y + sag + 1.5
            self._wire.quadTo(x, GARLAND_WIRE_Y + sag * 2, start + spacing, GARLAND_WIRE_Y)
            phase = _sample(index + 73) * math.tau
            speed = 1.65 + _sample(index + 20) * .55
            self._bulbs.append((x, y, phase, speed, self.COLORS[index % len(self.COLORS)]))

    def paintEvent(self, _event):  # noqa: N802
        width = self.width()
        if width != self._strand_width:
            self._place_bulbs(width)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        dpr = self.devicePixelRatioF()
        key = (width, self.height(), dpr)
        if key != self._base_key:
            self._base_key = key
            self._base = QPixmap(math.ceil(width * dpr), math.ceil(self.height() * dpr))
            self._base.setDevicePixelRatio(dpr)
            self._base.fill(Qt.transparent)
            with QPainter(self._base) as background:
                background.setRenderHint(QPainter.Antialiasing)
                background.setRenderHint(QPainter.SmoothPixmapTransform)
                background.setOpacity(.45)
                background.drawPixmap(QRectF(0, 0, width, 5), self.pine, QRectF(self.pine.rect()))
                background.setOpacity(1)
                background.setPen(QPen(QColor("#6e8998"), .75))
                background.drawPath(self._wire)
        painter.drawPixmap(0, 0, self._base)
        age = self.clock.pulse_age
        crest = -.19 + 1.38 * min(1, age / 2.75)
        socket_pen = QPen(QColor("#829cab"), 1.15)
        for x, y, phase, speed, color in self._bulbs:
            wave = math.exp(-((x / width - crest) ** 2) / .009) if age < 2.75 else 0
            twinkle = (.5 + .5 * math.sin(self.clock.time * speed + phase)) ** 2.2
            strength = min(1, .42 + .56 * twinkle + .56 * wave)
            glow(painter, x, y, 6.2 + strength * 1.1, color, .38 + strength * .56)
            painter.setPen(socket_pen)
            painter.drawLine(QPointF(x, y - 2.2), QPointF(x, y - .9))
            bulb = QColor(color).lighter(113)
            bulb.setAlphaF(.55 + strength * .45)
            painter.setPen(Qt.NoPen)
            painter.setBrush(bulb)
            painter.drawEllipse(QPointF(x, y), 1.35 + .32 * strength, 1.8 + .3 * strength)


class _TreeButton(QPushButton):
    """Keep the focus outline for keyboard navigation, including reverse Tab."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("christmasTreeButton")
        self.setProperty("keyboardFocus", False)
        self.setStyleSheet(
            'QPushButton#christmasTreeButton { background: transparent; border: 1px solid transparent; padding: 0; outline: none; }'
            'QPushButton#christmasTreeButton[keyboardFocus="true"]:focus { border-color: #7299ad; border-radius: 8px; }'
        )

    def _set_keyboard_focus(self, visible):
        if self.property("keyboardFocus") != visible:
            self.setProperty("keyboardFocus", visible)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def focusInEvent(self, event):
        self._set_keyboard_focus(event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason))
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._set_keyboard_focus(False)
        super().focusOutEvent(event)

    def mousePressEvent(self, event):
        self._set_keyboard_focus(False)
        super().mousePressEvent(event)


class _HeaderTree(_Surface):
    # The widest star halo extends above the tree button at its full 60px size.
    TOP_BLEED = 8

    def __init__(self, parent, image, clock):
        super().__init__(parent, "christmasHeaderTree")
        self.source = image
        self.clock = clock
        self.snow_fraction = 0.0
        self.snow_caps = []
        # Irregular mounds sit on individual branches, leaving open foliage
        # between them. Each mound has its own footprint and accumulation age.
        for x, y, sx, sy, angle, onset in (
            (76, 56, .51, .63, -49, .00),
            (63, 73, .51, .86, -23, .08),
            (96, 74, .68, .89, 29, .11),
            (51, 99, .54, .74, -27, .23),
            (68, 91, .49, .65, -20, .33),
            (99, 95, .77, 1.08, 23, .18),
            (113, 105, .46, .52, 18, .32),
            (43, 131, .69, .95, -29, .13),
            (64, 119, .56, .78, -16, .20),
            (106, 125, .69, 1.12, 20, .14),
            (124, 134, .51, .72, 10, .31),
        ):
            mound = QPainterPath(QPointF(-15, 0))
            mound.cubicTo(-13, -2, -12, -4, -8, -5)
            mound.cubicTo(-5, -5, -6, -9, -1, -8)
            mound.cubicTo(2, -8.5, 3, -5.5, 6, -6)
            mound.cubicTo(11, -7, 11, -3, 15, -2)
            mound.cubicTo(17, 0, 12, 2.5, 8, 2)
            mound.cubicTo(4, 1.5, 3, 5, -1, 3.5)
            mound.cubicTo(-5, 2, -9, 3.4, -12, 1.9)
            mound.quadTo(-16, 2, -15, 0)
            mound.closeSubpath()
            shading = QLinearGradient(0, -8, 0, 4)
            shading.setColorAt(0, QColor("#e5f0f5"))
            shading.setColorAt(.52, QColor("#bacfdc"))
            shading.setColorAt(1, QColor("#7292a8"))
            self.snow_caps.append((x, y, sx, sy, angle, onset, mound, shading))

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        # Fit the visible tree and star instead of the transparent canvas margins.
        scale_x = self.width() / 118
        scale_y = (self.height() - self.TOP_BLEED) / 136
        painter.translate(self.width() / 2 - 82 * scale_x, self.TOP_BLEED + 1 - 22 * scale_y)
        painter.scale(scale_x, scale_y)
        # The original image includes a baked star. Start at the tree tip
        # so that the animated star above it controls the apparent light.
        foliage = QRect(0, 40, self.source.width(), self.source.height() - 40)
        painter.drawPixmap(foliage, self.source, foliage)
        for x, y, sx, sy, angle, onset, mound, shading in self.snow_caps:
            if self.snow_fraction <= onset:
                continue
            depth = _settled_snow(self.snow_fraction, onset)
            painter.save()
            painter.translate(x, y)
            painter.rotate(angle)
            painter.scale(sx * (.45 + .55 * depth), sy * (.24 + .76 * depth))
            painter.setOpacity(min(1.0, depth * 2.5))
            painter.fillPath(mound, shading)
            painter.restore()

        lamps = ((70, 74, "#ef9ea8"), (92, 81, "#f4cd95"), (60, 99, "#a1d8ff"),
                 (102, 109, "#a6dfcf"), (50, 124, "#e5abbc"), (84, 131, "#ffdc9b"),
                 (114, 131, "#9dc7ff"))
        age = self.clock.pulse_age
        for index, (x, y, color) in enumerate(lamps):
            wave = max(0, 1 - abs(age - index * .17) * 2.5)
            phase = self.clock.time * (2.2 + .9 * _sample(index + 70)) + index * 2.07
            twinkle = (.5 + .5 * math.cos(phase)) ** 2
            strength = min(1, .22 + .78 * twinkle + .65 * wave)
            glow(painter, x, y, 11 + 11 * strength, color, strength * .92)
            bulb = QColor(color).lighter(round(100 + 28 * strength))
            bulb.setAlphaF(.4 + .6 * strength)
            painter.setBrush(bulb)
            painter.drawEllipse(QPointF(x, y), 2.8 + 1.5 * strength, 3.2 + 1.7 * strength)

        star_pulse = (.5 + .5 * math.sin(self.clock.time * 2.5 - .9)) ** 2
        star_strength = min(1, star_pulse + math.exp(-age * 1.8))
        glow(painter, 82, 36, 18 + 13 * star_strength, "#ffe0a3", .30 + .60 * star_strength)
        # A brief burst on click and staggered glints between clicks.
        burst = 0 <= age < .95
        for index, degrees in enumerate((-167, -150, -30, -13, 20, 160)):
            progress = age / .95 if burst else (self.clock.time / 2.7 + index * .16) % 1
            fade = math.sin(math.pi * progress) ** 2
            angle = math.radians(degrees)
            direction = QPointF(math.cos(angle), math.sin(angle))
            inner = 14 + progress * 17
            outer = inner + 7 + fade * (7 if burst else 4)
            shine = QColor("#fff0c9")
            shine.setAlphaF(fade * (.92 if burst else .60))
            painter.setPen(QPen(shine, 1.75, Qt.SolidLine, Qt.RoundCap))
            origin = QPointF(82, 36)
            painter.drawLine(origin + direction * inner, origin + direction * outer)
        painter.setPen(Qt.NoPen)
        star = QPainterPath()
        for index in range(10):
            angle = index * math.pi / 5 - math.pi / 2
            radius = 14 if index % 2 == 0 else 5.7
            point = QPointF(82 + math.cos(angle) * radius, 36 + math.sin(angle) * radius)
            if index == 0:
                star.moveTo(point)
            else:
                star.lineTo(point)
        star.closeSubpath()
        painter.setBrush(QColor("#e5bd7d").lighter(round(109 + 21 * star_strength)))
        painter.drawPath(star)


class _LogoGlobe(_Surface):
    SWIRL_SECONDS = 4.8
    LOGO_WIDTH = 38

    def __init__(self, label, image, clock):
        super().__init__(label, "christmasLogoGlobe")
        self.source = image
        self._logo_width_px = 0
        self._logo_pixmap = QPixmap()
        self.clock = clock
        self._shaken_at = None
        self._gust_at = None
        self._gust_direction = 1
        self._snow_offset = 0.0
        self._flakes = [(_sample(i + 310), _sample(i + 345) * math.tau,
                         _sample(i + 390), _sample(i + 440)) for i in range(53)]

    def shake(self):
        self._snow_offset += self._swirl_distance()
        self._shaken_at = self.clock.time
        self.update()

    def _shake_age(self):
        return self.clock.time - self._shaken_at if self._shaken_at is not None else self.SWIRL_SECONDS

    def _swirl_distance(self):
        if self._shaken_at is None:
            return 0.0
        flight = min(self._shake_age(), self.SWIRL_SECONDS)
        return 38 * flight * (1 - flight / (2 * self.SWIRL_SECONDS))

    def catch_gust(self, started_at, direction):
        self._gust_at = started_at
        self._gust_direction = direction

    def _gust_motion(self, delay, speed):
        if self._gust_at is None:
            return 0.0
        age = self.clock.time - self._gust_at - delay
        if not 0 <= age < 2.6:
            return 0.0
        return self._gust_direction * math.sin(age * speed) * math.exp(-age * 1.9)

    def tilt(self):
        age = self._shake_age()
        manual = 7.4 * math.sin(age * 26) * math.exp(-age * 3.4) if age < 2 else 0
        return max(-8, min(8, manual + 5.6 * self._gust_motion(0, 12)))

    def logo_motion(self):
        elapsed = self.clock.time
        age = self._shake_age()
        impulse = math.exp(-age * 1.65) if age < 2.6 else 0
        x = math.sin(elapsed * .85) * .55 + math.sin(age * 15) * 2.4 * impulse
        y = math.sin(elapsed * 1.25) - math.sin(age * 11) * 1.35 * impulse
        angle = math.sin(elapsed * .95) * 1.6 - math.sin(age * 16) * 7 * impulse
        wind = self._gust_motion(.09, 11)
        return x + wind * 1.9, y + abs(wind) * .7, angle - wind * 6.5

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        # Allow the lower corners of the pedestal to swing without clipping.
        scale = min(self.width() / 60, self.height() / 62)
        painter.translate((self.width() - 60 * scale) / 2, (self.height() - 62 * scale) / 2)
        painter.scale(scale, scale)
        burst = max(0, 1 - self._shake_age() / self.SWIRL_SECONDS)
        gust_age = self.clock.time - self._gust_at if self._gust_at is not None else -1
        if 0 <= gust_age < 2:
            gust_snow = .58 * min(1.0, gust_age * 9) * (1 - gust_age / 2)
            burst = max(burst, gust_snow)
        painter.save()
        painter.translate(30, 55)
        painter.rotate(self.tilt())
        painter.translate(-30, -55)
        painter.setPen(QPen(QColor("#a7cbd9"), .9))
        painter.setBrush(QColor(62, 108, 129, 45))
        painter.drawEllipse(QRectF(4, 2, 52, 52))
        painter.save()
        clip = QPainterPath()
        clip.addEllipse(QRectF(4, 2, 52, 52))
        painter.setClipPath(clip)
        painter.setPen(Qt.NoPen)
        snow = QLinearGradient(0, 43, 0, 56)
        snow.setColorAt(0, QColor("#d3e5e9"))
        snow.setColorAt(1, QColor("#87a9b7"))
        painter.setBrush(snow)
        painter.drawEllipse(QRectF(-4, 45, 64, 20))
        elapsed = self.clock.time
        snow_flow = self._snow_offset + self._swirl_distance()
        for index, (depth, phase, px, py) in enumerate(self._flakes):
            opacity = (.36 + depth * .48) * (burst if index >= 25 else 1)
            if opacity < .01:
                continue
            x = 6 + px * 48 + math.sin(elapsed * .8 + phase + snow_flow * .11) * (1.3 + burst * 7)
            y = (py * 52 + elapsed * (3 + depth * 5) + snow_flow * (.65 + depth * .8)) % 54 + 1
            painter.setBrush(QColor(229, 245, 248, round(opacity * 255)))
            painter.drawEllipse(QPointF(x, y), .45 + depth * .65, .5 + depth * .65)

        if not self.source.isNull():
            # Downsample once at the display density before applying the animated tilt.
            # Qt's transformed draw otherwise samples the full-size artwork every frame.
            pixels_per_unit = scale * self.devicePixelRatioF()
            width_px = max(1, round(self.LOGO_WIDTH * pixels_per_unit))
            if width_px != self._logo_width_px:
                self._logo_pixmap = self.source.scaledToWidth(width_px, Qt.SmoothTransformation)
                self._logo_width_px = width_px
            width = self._logo_pixmap.width() / pixels_per_unit
            height = self._logo_pixmap.height() / pixels_per_unit
            painter.save()
            x, y, angle = self.logo_motion()
            painter.translate(30 + x, 27 + y)
            painter.rotate(angle)
            painter.drawPixmap(QRectF(-width / 2, -height / 2, width, height),
                               self._logo_pixmap, QRectF(self._logo_pixmap.rect()))
            painter.restore()
        painter.restore()
        painter.setPen(QPen(QColor("#e0f3f6"), 1.7, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(QRectF(8.5, 6.5, 43, 43), round(120 * 16), round(34 * 16))
        painter.setPen(QPen(QColor("#adc9d4"), .8))
        painter.setBrush(QColor("#384957"))
        painter.drawRoundedRect(QRectF(9, 52, 42, 7), 2, 2)
        painter.setPen(QPen(QColor("#c4d9e0"), .6))
        painter.drawLine(QPointF(14, 54), QPointF(46, 54))
        painter.restore()


class ChristmasDecorations(QObject):
    def __init__(self, host, package):
        super().__init__(host.window)
        self.resources = ThemeResources()
        self.host = host
        self.package = package
        self.snow_cycle = _SnowCycle()
        self.disposed = False
        self.enabled = False
        self._pending = False
        self._logs_pending = False
        self.logo = host.logo
        original = self.logo.pixmap()
        self.original_logo = QPixmap(original) if original is not None else QPixmap()
        self.original_cursor = self.logo.cursor()
        self.premium_badge = host.premium_badge
        if self.premium_badge is not None:
            self.original_premium_icon = self.premium_badge.icon()
            self.original_premium_size = self.premium_badge.iconSize()
            self.premium_frost = QIcon(package.asset("premium-frost"))
        with self.resources as resources:
            resources.callback(self._abort)
            self.animation = resources.own(WinterClock(host.window, package.parameter("frame_ms")))
            self.snow = resources.own(_Snowfall(
                host.window, self.animation, package.parameter("snowflakes"),
                QPixmap(package.asset("santa-sleigh")),
            ))
            self.garland = resources.own(_Garland(host.window, QPixmap(package.asset("top-pine")), self.animation))
            header = host.header.widget
            self.header_snow = resources.own(_HeaderSnow(header))
            self.templates = None
            if host.templates is not None:
                self.templates = resources.own(_Sprite(
                    host.templates.widget, QPixmap(package.asset("templates-winter")), "christmasTemplatesSnow",
                ))
            self.tree_button = resources.own(_TreeButton(header))
            self.tree_button.setCursor(Qt.PointingHandCursor)
            l10n.display(self.tree_button, "setAccessibleName", l10n.tr("Animate Christmas lights"))
            l10n.display(self.tree_button, "setToolTip", l10n.tr("Animate Christmas lights"))
            resources.connect(self.tree_button.clicked, self.animation.pulse)
            self.tree = resources.own(_HeaderTree(host.window, QPixmap(package.asset("header-tree")), self.animation))
            globe_logo = QPixmap(resource_path("media/bonkscanner_icon2.png"))
            if globe_logo.isNull():
                globe_logo = self.original_logo
            self.globe = resources.own(_LogoGlobe(self.logo, globe_logo, self.animation))
            self.snowbank = resources.own(_LogsSnow(host.log_view.viewport()))
            self.skeleton = resources.own(WinterSkeleton(
                host.log_view, QPixmap(package.asset("skeleton")), self.animation,
            ))
            self.snowball = None
            if host.corner_tabs is not None:
                self.snowball = resources.own(SnowballPrank(host.corner_tabs, self, package.asset("snowball")))
            resources.callback(self._restore_header)
            resources.event_filter(self.logo, self)
            for widget in host.layout_widgets:
                resources.event_filter(widget, self)
            resources.event_filter(host.log_view.viewport(), self)
            document_changed = host.log_view.document().contentsChanged
            scrolled = host.log_view.verticalScrollBar().valueChanged
            for signal in host.layout_signals:
                if signal == scrolled:
                    continue
                resources.connect(signal, self._schedule_logs if signal == document_changed else self._schedule)
            resources.connect(self.animation.changed, self._animate)

    def _abort(self):
        self.disposed = True
        self.enabled = False
        self.deleteLater()

    def _restore_header(self):
        self.logo.setPixmap(self.original_logo)
        self.logo.setCursor(self.original_cursor)
        if self.premium_badge is not None:
            self.premium_badge.setIcon(self.original_premium_icon)
            self.premium_badge.setIconSize(self.original_premium_size)

    def _schedule(self, *_args):
        if not self.disposed and not self._pending:
            self._pending = True
            QTimer.singleShot(0, self, self._refresh)

    def _schedule_logs(self):
        if self.enabled and not self._logs_pending:
            self._logs_pending = True
            QTimer.singleShot(0, self, self._refresh_logs)

    def set_enabled(self, enabled):
        self.enabled = enabled
        if enabled:
            placeholder = QPixmap(62, 54)
            placeholder.fill(Qt.transparent)
            self.logo.setPixmap(placeholder)
            self.logo.setCursor(Qt.PointingHandCursor)
            if self.premium_badge is not None:
                self.premium_badge.setIcon(self.premium_frost)
                self.premium_badge.setIconSize(QSize(16, 16))
        self._refresh()
        self.animation.set_enabled(enabled)

    def _animate(self, elapsed):
        accumulation, gust_progress, route = self.snow_cycle.sample(elapsed)
        tree_snow = accumulation
        sweep = None
        if gust_progress is not None:
            direction = self.snow.flight_direction(route)
            header = self.host.header.widget
            header_x = header.mapTo(self.host.window, QPoint()).x()
            cleared, front = self.snow.wind_front(gust_progress, route)
            left, right = sorted((cleared, front))
            flight = self.snow.angled_flights.get(route)
            if flight:
                sweep = (cleared - header_x, front - header_x,
                         flight.wind_entry(self.snow) - header_x, direction,
                         _settled_snow((gust_progress - 1.20) / .29, 0))
            elif (direction > 0 and cleared >= header_x + header.width()
                    or direction < 0 and cleared <= header_x):
                accumulation = 0.0
            elif right > header_x and left < header_x + header.width():
                sweep = (cleared - header_x, front - header_x)
            tree = self.tree_button.geometry()
            tree_edge = header_x + (tree.right() if direction > 0 else tree.left())
            tree_progress = (gust_progress - self.snow.fixed_wind_arrival(tree_edge, route)) / SNOW_CLEAR_PROGRESS
            tree_snow = 1 - _settled_snow(tree_progress, 0)
            if flight:
                tree_snow *= 1 - sweep[-1]
            center_x = self.logo.mapTo(self.host.window, self.logo.rect().center()).x()
            arrival = self.snow.fixed_wind_arrival(center_x, route)
            if gust_progress >= arrival:
                hit = elapsed - (gust_progress - arrival) * self.snow_cycle.GUST_SECONDS
                self.globe.catch_gust(hit, direction)
        self.header_snow.set_accumulation(accumulation, sweep)
        self.tree.snow_fraction = tree_snow
        self.snow.advance(elapsed, gust_progress, route, *self.snow_cycle.aurora(elapsed))
        for widget in (self.garland, self.tree, self.globe, self.skeleton):
            if widget.isVisible():
                widget.update()
        if self.snowball is not None:
            self.snowball.advance(elapsed)

    def _refresh(self):
        self._pending = False
        if self.disposed:
            return
        if self.snowball is not None:
            self.snowball.place()
        if not self.enabled:
            for widget in (self.snow, self.garland, self.header_snow, self.tree_button, self.tree, self.globe,
                           self.snowbank, self.skeleton, self.templates):
                if widget is not None:
                    widget.hide()
            return
        # These two layers are siblings. Raising the full-window snow and
        # then the garland on every LayoutRequest dirties the whole window
        # and moves both above an already visible Support card.
        first_show = self.snow.isHidden()
        self.snow.setGeometry(self.host.window.rect())
        self.snow.show()
        if first_show:
            self.snow.raise_()
        header = self.host.header.widget
        self.header_snow.setGeometry(0, max(0, header.height() - 24), header.width(), 24)
        self.header_snow.show()
        self.header_snow.lower()
        origin = header.mapTo(self.host.window, QPoint(0, header.height() - 1 - GARLAND_WIRE_Y))
        self.snow.header_bottom = origin.y() + GARLAND_WIRE_Y
        self.snow.header_top = self.snow.header_bottom - header.height() + 1
        self.garland.setGeometry(origin.x(), origin.y(), header.width(), GARLAND_HEIGHT)
        self.garland.show()
        if first_show:
            self.garland.raise_()
        self.globe.setGeometry(self.logo.rect())
        self.globe.show()
        self.globe.raise_()
        left, right = self.host.header.content_span()
        content = header.contentsRect()
        height = min(60, content.height())
        visible = height >= 38 and right - left >= height + 24
        self.tree_button.setVisible(visible)
        if visible:
            x = max(left, min(header.width() // 2 - height // 2, right - height - 8))
            self.tree_button.setGeometry(x, content.y(), height, height)
            self.tree_button.raise_()
            # A child of the header or button would clip the glow at their top edge.
            tree_origin = header.mapTo(self.host.window, self.tree_button.pos())
            self.tree.setGeometry(QRect(tree_origin, self.tree_button.size()).adjusted(
                0, -self.tree.TOP_BLEED, 0, 0,
            ))
            if first_show:
                self.tree.stackUnder(self.snow)
        self.tree.setVisible(visible)
        tree = self.tree_button.geometry() if visible else QRect()
        self.header_snow.place_decorations(tree, left, right)
        header_x = origin.x()
        self.snow.header_gifts = tuple(
            QRectF(header_x + center + offset - 11 * scale,
                   self.snow.header_bottom - 2 - lift - 23 * scale,
                   22 * scale, 23 * scale)
            for center, parcels in self.header_snow.gift_groups
            for offset, lift, scale, _palette in parcels
        )
        self.snow.place_bonk(left + header_x, right + header_x, tree.translated(header_x, 0))
        self._position_templates()
        self._refresh_logs()

    def _refresh_logs(self):
        self._logs_pending = False
        if not self.enabled or self.disposed:
            return
        editor = self.host.log_view
        viewport = editor.viewport()
        width = min(self.package.parameter("skeleton_max_width"), max(250, viewport.width() // 3))
        height = round(width * 400 / 1340)
        y = editor.height() - height - 18
        viewport_y = viewport.mapTo(editor, QPoint()).y()
        document_bottom = editor.document().size().height() + 16
        visible = viewport.width() >= 380 and y > 0 and document_bottom < y - viewport_y
        was_visible = not self.skeleton.isHidden()
        self.skeleton.setVisible(visible)
        if visible:
            geometry = QRect(editor.width() - width - 16, y, width, height)
            if self.skeleton.geometry() != geometry:
                self.skeleton.setGeometry(geometry)
            if not was_visible:
                self.skeleton.raise_()
        snow_height = min(100, max(0, round(viewport.height() - document_bottom)))
        skeleton_rect = self.skeleton.geometry() if visible else QRect()
        if self.snowbank.skeleton_rect != skeleton_rect:
            self.snowbank.skeleton_rect = skeleton_rect
            self.snowbank.update()
        snow_was_visible = not self.snowbank.isHidden()
        self.snowbank.setVisible(snow_height >= 15)
        if snow_height >= 15:
            self.snowbank.setGeometry(0, viewport.height() - snow_height, viewport.width(), snow_height)
            if not snow_was_visible:
                self.snowbank.raise_()

    def _position_templates(self):
        if self.templates is not None:
            available = self.host.templates.available_rect()
            visible = available is not None and available.height() >= 75 and available.width() >= 152
            if visible:
                width = min(202, available.width() - 28, available.height() * 210 // 92)
                height = round(width * 92 / 210)
                self.templates.setGeometry(available.center().x() - width // 2,
                                           available.bottom() - height - 3, width, height)
                self.templates.raise_()
            self.templates.setVisible(visible)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.logo and self.enabled and event.type() in (QEvent.Enter, QEvent.MouseButtonPress):
            self.globe.shake()
        if event.type() in (QEvent.Resize, QEvent.Show, QEvent.Hide, QEvent.LayoutRequest):
            self._schedule()
        return False

    def dispose(self):
        if self.disposed:
            return
        self.enabled = False
        self.animation.set_enabled(False)
        self._refresh()
        self.disposed = True
        self.resources.close()
