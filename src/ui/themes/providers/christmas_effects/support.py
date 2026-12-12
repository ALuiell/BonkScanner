"""Christmas support presentation, driven by the provider's shared clock."""
from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ui import i18n as l10n
from ui.themes.lifecycle import ThemeResources
from .support_art import CAPTION_RISE, CARD_EXIT, TAKEOFF, CardCrumble, IceCaption, SupportRim, ease


WARM_CAPTION = 1.12


@lru_cache(maxsize=8)
def _ornament_glow(size, dpr):
    side = math.ceil(size * 1.32)
    image = QImage(round(side * dpr), round(side * dpr), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    image.setDevicePixelRatio(dpr)
    center = QPointF(side / 2, side / 2)
    gradient = QRadialGradient(center, size * .66)
    gradient.setColorAt(0, QColor(255, 190, 91, 102))
    gradient.setColorAt(1, QColor(255, 170, 70, 0))
    with QPainter(image) as painter:
        painter.fillRect(QRectF(0, 0, side, side), gradient)
    return QPixmap.fromImage(image)


def _paint_ornament(painter, pixmap, center, size, age, thank_you):
    painter.save()
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    halo = _ornament_glow(size, painter.device().devicePixelRatioF())
    strength = math.sin(math.pi * age / 1.2) if 0 <= age < 1.2 else 0.
    painter.setOpacity((32 + 70 * strength) / 102)
    radius = halo.deviceIndependentSize().width() / 2
    painter.drawPixmap(QPointF(center.x() - radius, center.y() - radius), halo)
    painter.setOpacity(1)
    painter.translate(center.x(), center.y() - size * .37)
    if thank_you:
        progress = max(0, min(1, (age - .15) / 1.1))
        eased = progress * progress * (3 - 2 * progress)
        painter.scale(math.cos(math.tau * eased), 1)
    elif age < 2.75:
        painter.rotate(math.degrees(math.sin(age * 9) * .28 * math.exp(-age * 1.2)))
    painter.drawPixmap(QRectF(-size / 2, -size * .13, size, size), pixmap, QRectF(pixmap.rect()))
    painter.restore()


class ChristmasFooterIcon:
    slot_width = 32
    height = 36

    def __init__(self, clock, package):
        self.clock = clock
        self.pixmap = QPixmap(str(package.asset('support-bauble')))
        self._attachment = None
        self._update = None
        self._was_pulsing = False
        self.disposed = False

    def attach(self, surface, request_update):
        self.detach()
        if self.disposed:
            return
        self._attachment = ThemeResources()
        self._update = request_update
        try:
            self._attachment.connect(self.clock.changed, self._on_changed)
        except Exception:
            self.detach()
            raise
        self.refresh()

    def detach(self):
        if self._attachment is not None:
            self._attachment.close()
            self._attachment = None
        self._update = None

    def _on_changed(self, _elapsed):
        pulsing = 0 <= self.clock.pulse_age < 2.75
        if pulsing or self._was_pulsing:
            self.refresh()
        self._was_pulsing = pulsing

    def refresh(self):
        if self._update is not None:
            self._update()

    def pulse(self):
        if not self.disposed:
            self.clock.pulse()

    def paint(self, painter, start, center_y, density):
        _paint_ornament(painter, self.pixmap, QPointF(start + 16, center_y), 26,
                        self.clock.pulse_age, False)

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        self.detach()
        self.pixmap = QPixmap()


class _PlaqueOrnament(QLabel):
    def __init__(self, controller, parent):
        super().__init__(parent)
        self.controller = controller
        self.setFixedSize(43, 43)

    def paintEvent(self, _event):  # noqa: N802
        with QPainter(self) as painter:
            controller = self.controller
            _paint_ornament(painter, controller.pixmap, self.rect().center(), 33,
                            controller.elapsed, controller.thank_you)


class _Plaque(QFrame):
    def __init__(self, controller):
        super().__init__(controller.context.host)
        with ThemeResources() as rollback:
            rollback.callback(self.deleteLater)
            rollback.callback(self.hide)
            self.controller = controller
            self._rim_key = None
            self._rim = None
            self.setObjectName('christmasSupportPlaque')
            self.setStyleSheet('''
                QFrame#christmasSupportPlaque {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #253747, stop:.7 #162330);
                    border: 1px solid #b47a88; border-radius: 13px;
                }
                QLabel { background: transparent; border: 0; color: #f4f3e9; }
                QPushButton { background: #336a88; color: #e9f3fc; border: 1px solid #739ab1; border-radius: 6px; padding: 5px 12px; }
                QPushButton:hover { background: #4388a8; }
                QPushButton#christmasSupportClose { background: transparent; border: 0; color: #e6ede9; font-size: 19px; padding: 0; }
            ''')
            outer = QVBoxLayout(self)
            outer.setContentsMargins(12, 9, 12, 10)
            outer.setSpacing(5)
            row = QHBoxLayout()
            self.icon = _PlaqueOrnament(controller, self)
            row.addWidget(self.icon)
            self.title = QLabel(self)
            self.title.setWordWrap(True)
            self.title.setStyleSheet('font-weight: 700;')
            row.addWidget(self.title, 1)
            self.close_button = QPushButton('×', self)
            self.close_button.setObjectName('christmasSupportClose')
            self.close_button.setFixedSize(26, 26)
            l10n.display(self.close_button, 'setAccessibleName', l10n.tr('Dismiss Support message'))
            l10n.display(self.close_button, 'setToolTip', l10n.tr('Close'))
            self.close_button.clicked.connect(controller._dismiss)
            row.addWidget(self.close_button, 0, Qt.AlignTop)
            outer.addLayout(row)
            self.message = QLabel(self)
            self.message.setWordWrap(True)
            outer.addWidget(self.message)
            self.action = l10n.localized(QPushButton, l10n.tr('Support'), self)
            self.action.clicked.connect(controller._activate)
            outer.addWidget(self.action, 0, Qt.AlignRight)
            self.hide()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        controller = self.controller
        self.prepare_rim()
        with QPainter(self) as painter:
            self._rim.paint(painter, controller.elapsed, controller.thank_you)

    def prepare_rim(self):
        key = (self.width(), self.height(), self.devicePixelRatioF())
        if key != self._rim_key:
            self._rim = SupportRim(*key)
            self._rim_key = key

    def set_thank_you(self, thank_you):
        l10n.display(self.title, 'setText', l10n.tr('Thank you for your support!') if thank_you else l10n.tr('Support BonkScanner'))
        l10n.display(self.message, 'setText', l10n.tr('You help BonkScanner grow and improve.') if thank_you else l10n.tr('Your support helps BonkScanner grow. Thanks for being here.'))
        self.action.setVisible(not thank_you)
        l10n.display(self, 'setAccessibleName', l10n.tr('Thank you for your support') if thank_you else l10n.tr('Support BonkScanner'))


class ChristmasSupport(QObject):
    """Presentation only; eligibility and cooldown remain owned by the footer."""
    ENTER = .55
    EXIT = CARD_EXIT
    THANKS_EXTRA = .5
    MOTION_MS = 16

    def __init__(self, context, clock, package, logs):
        super().__init__(context.host)
        self.context = context
        self.clock = clock
        self.logs = logs
        self.resources = ThemeResources()
        self.disposed = False
        self.running = False
        self.read_seconds = package.parameter('support_read_seconds')
        self.total_seconds = self.ENTER + self.read_seconds + .45
        self._started = 0.0
        self.elapsed = 0.0
        self._anchor = None
        self._layout_key = None
        self._layout_dirty = True
        self._ornament_moving = False
        self._rim_moving = False
        self._captured_hover = None
        self._layout_scheduled = False
        with self.resources as resources:
            resources.callback(self.deleteLater)
            self.pixmap = QPixmap(str(package.asset('support-bauble')))
            self.plaque = resources.own(_Plaque(self))
            self._plaque_opacity = QGraphicsOpacityEffect(self.plaque)
            self.plaque.setGraphicsEffect(self._plaque_opacity)
            self.flying = resources.own(IceCaption(context.host))
            l10n.display(self.flying, 'setText', l10n.tr('You’re a legend!'))
            self.crumble = resources.own(CardCrumble(context.host))
            self._motion_timer = resources.own(QTimer(self))
            self._motion_timer.setTimerType(Qt.PreciseTimer)
            self._motion_timer.setInterval(self.MOTION_MS)
            resources.connect(self._motion_timer.timeout, self._motion_frame)
            self.thank_you = False
            resources.connect(clock.changed, self._tick)
            resources.event_filter(context.host, self)
            resources.event_filter(logs, self)
            if context.footer is not context.host:
                resources.event_filter(context.footer, self)

    def start(self, *, thank_you=False):
        if self.disposed:
            return
        self.plaque.set_thank_you(thank_you)
        self.thank_you = thank_you
        self.total_seconds = self.ENTER + self.read_seconds + .45 + (self.THANKS_EXTRA if thank_you else 0)
        self._started = self.clock.visual_time
        self._layout_dirty = True
        self._layout_key = None
        self._ornament_moving = False
        self._rim_moving = False
        self.running = True
        self.flying.hide()
        self.crumble.reset()
        self._plaque_opacity.setEnabled(True)
        self._plaque_opacity.setOpacity(0)
        self.plaque.show()
        self.plaque.raise_()
        self._render(0.)
        self.clock.pulse()
        self._sync_motion_timer()

    def stop(self):
        self.running = False
        self._motion_timer.stop()
        self.plaque.hide()
        self.flying.hide()
        self.crumble.reset()

    def dispose(self):
        if self.disposed:
            return
        self.stop()
        self.disposed = True
        self.resources.close()
        self.pixmap = QPixmap()

    def _dismiss(self):
        if self.running:
            self.stop()
            self.context.dismiss()

    def _activate(self):
        if self.running:
            self.stop()
            self.context.activate()

    def _tick(self, time):
        if not self._motion_timer.isActive() or not self.clock.timer.isActive():
            self._step(time)
        self._sync_motion_timer()

    def _motion_frame(self):
        if self.clock.timer.isActive():
            self._step(self.clock.visual_time)
        self._sync_motion_timer()

    def _sync_motion_timer(self):
        elapsed = self.elapsed
        scattering = self.thank_you and elapsed >= self.flying.scatter_at(self.total_seconds)
        active = self.running and self.clock.timer.isActive() and (
            elapsed < (TAKEOFF + CAPTION_RISE if self.thank_you else 2.75)
            or scattering or elapsed >= self.total_seconds - self.EXIT
        )
        if active and not self._motion_timer.isActive():
            self._motion_timer.start()
        elif not active:
            self._motion_timer.stop()

    def _step(self, time):
        if not self.running:
            return
        elapsed = max(self.elapsed, time - self._started)
        if elapsed >= self.total_seconds:
            self.stop()
            self.context.finished()
            return
        self._render(elapsed)

    def _place(self):
        host = self.context.host
        margin = 12
        in_logs = self.logs.isVisibleTo(host) and self.logs.width() >= 340 and self.logs.height() >= 220
        width = max(1, min(300, host.width() - 2 * margin))
        if self.plaque.minimumWidth() != width or self.plaque.maximumWidth() != width:
            self.plaque.setFixedWidth(width)
        self.plaque.adjustSize()
        height = self.plaque.height()
        if in_logs:
            origin = self.logs.mapTo(host, QPoint())
            x = origin.x() + self.logs.width() - width - 17
            target_y = origin.y() + self.logs.height() - height - 28
        else:
            x = host.width() - margin - width
            footer_top = self.context.footer.mapTo(host, QPoint()).y()
            target_y = footer_top - height - margin
        self._anchor = (max(0, x), max(0, target_y), width)
        self._layout_dirty = False

    def _render(self, elapsed):
        self.elapsed = elapsed
        layout_changed = self._layout_dirty
        if layout_changed:
            self._place()
        x, target_y, width = self._anchor
        until_exit = self.total_seconds - self.EXIT
        if layout_changed:
            # LayoutRequest also arrives as a consequence of capturing/showing
            # the card. Only invalidate its snapshot when its inputs change.
            key = (self._anchor, self.plaque.width(), self.plaque.height(),
                   self.plaque.devicePixelRatioF(), self.plaque.title.text(),
                   self.plaque.message.text(), self.plaque.action.text(),
                   self.plaque.action.isHidden(), self.plaque.font().toString(),
                   self.plaque.palette().cacheKey(), self.plaque.styleSheet())
            if key != self._layout_key:
                self.crumble.reset()
                self._layout_key = key
            self.flying.place(x, target_y, width)
            self.plaque.prepare_rim()
        if elapsed < until_exit:
            if elapsed <= self.ENTER or self._plaque_opacity.isEnabled() or layout_changed:
                fade = ease(elapsed / self.ENTER)
                y = round(target_y + (1 - fade) * 35)
                if self.plaque.x() != x or self.plaque.y() != y:
                    self.plaque.move(x, y)
                if self._plaque_opacity.isEnabled():
                    self._plaque_opacity.setOpacity(fade)
                    if fade == 1.:
                        self._plaque_opacity.setEnabled(False)
            rim_moving = SupportRim.moving(elapsed, self.thank_you)
            if rim_moving or self._rim_moving:
                self.plaque.update()
            self._rim_moving = rim_moving
            ornament_moving = elapsed < (1.25 if self.thank_you else 2.75)
            if ornament_moving or self._ornament_moving:
                self.plaque.icon.update()
            self._ornament_moving = ornament_moving
            if self.thank_you and WARM_CAPTION <= elapsed < TAKEOFF:
                self.flying.prepare()
        if elapsed >= until_exit - .33:
            self._prepare_exit(elapsed, until_exit, x, target_y)
        if elapsed >= until_exit:
            self.crumble.advance(elapsed, (elapsed - until_exit) / self.EXIT)
        flying = self.thank_you and TAKEOFF <= elapsed < self.total_seconds
        if flying != (not self.flying.isHidden()):
            self.flying.setVisible(flying)
            if flying:
                self.flying.raise_()
        if flying:
            self.flying.advance(elapsed, self.total_seconds)

    def _prepare_exit(self, elapsed, until_exit, x, y):
        self.crumble.prepare(self.plaque, self.total_seconds)
        if elapsed < until_exit - .11:
            return
        hover = (self.plaque.close_button.underMouse(), self.plaque.action.underMouse())
        if self.crumble.snapshot.isNull() or (hover != self._captured_hover and not self.plaque.isHidden()):
            # Capture the real localized controls after the bulb wave has settled.
            self.plaque.move(x, y)
            self._plaque_opacity.setEnabled(False)
            self.crumble.capture(self.plaque)
            self._captured_hover = hover
        if elapsed >= until_exit and self.crumble.isHidden():
            self.crumble.place(x, y)
            self.crumble.show()
            self.crumble.raise_()
            self.plaque.hide()
            if not self.flying.isHidden():
                self.flying.raise_()

    def eventFilter(self, watched, event):  # noqa: N802
        if self.running and event.type() in (QEvent.Resize, QEvent.Move, QEvent.LayoutRequest,
                                              QEvent.Show, QEvent.Hide):
            self._layout_dirty = True
            if not self.clock.timer.isActive() and not self._layout_scheduled:
                self._layout_scheduled = True
                QTimer.singleShot(0, self, self._refresh_paused)
        return False

    def _refresh_paused(self):
        self._layout_scheduled = False
        if self.running and not self.disposed and self._layout_dirty:
            self._tick(self.clock.time)
