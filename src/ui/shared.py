from __future__ import annotations

from ui import i18n as l10n

import os
import sys
import time

from core.template_conditions import (
    TEMPLATE_CONDITION_KEYS,
    format_template_conditions as _format_template_conditions,
    validate_template_ranges,
)

from PySide6.QtCore import (
    Property,
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QCloseEvent, QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGroupBox,
    QLabel,
    QLayout,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionGroupBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

#: One label for one flag. `SHOW_OBS_REMINDER_ON_START_SCANNER` is edited in two
#: places -- the Settings dialog and the OBS Overlay tab -- and two hand-written
#: captions for the same switch is how a user ends up believing they are two
#: settings.
SCANNER_REMINDER_LABEL = "Show OBS reminder on Start Scanner"


class LabeledSwitch(QCheckBox):
    """A checkbox painted as the compact label-and-track control used in mocks.

    Painted rather than styled, because a QSS rule cannot reach inside a custom
    ``paintEvent`` -- but its *colours* still come from the stylesheet, through
    ``qproperty-`` on the eight properties below. That distinction is the point:
    with the values inlined in ``paintEvent`` this was the one control on the
    Live Stats tab that a palette change in `bonkscanner_theme.qss` could not
    reach, so it would drift away from the segments and the selected sub-tab
    silently, with nothing in the stylesheet to say why.

    Selected by the ``labeledSwitch`` property rather than by objectName: there
    are two instances with two different names (Live Stats and Recordings), and
    the design intent is one control, not two. Same idiom as `SegmentedToggle`.

    The defaults below are the current design values, so the widget still looks
    right when the QSS asset is missing -- `build_stylesheet` already treats it
    as optional.
    """

    TRACK_WIDTH = 32
    TRACK_HEIGHT = 18
    KNOB_SIZE = 12
    LABEL_GAP = 8

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(24)
        self.setProperty("labeledSwitch", "true")
        self._label_color = QColor("#8A94A3")
        self._label_disabled_color = QColor("#5C6675")
        self._track_on_color = QColor("#2F6FB0")
        self._track_on_border_color = QColor("#3E82C6")
        self._knob_on_color = QColor("#EDF1F5")
        self._track_off_color = QColor("#141A22")
        self._track_off_border_color = QColor("#2E3A48")
        self._track_hover_border_color = QColor("#38495E")
        self._knob_off_color = QColor("#5C6675")

    # -- stylesheet-settable palette ------------------------------------------
    # `qproperty-labelColor: #8A94A3;` and friends. Each getter/setter pair is
    # what makes one colour reachable from QSS; there is no shorter form.

    # The accessors take `widget`, not `self`, and that is deliberate: they are
    # closures handed to `Property`, not methods, and
    # `test_no_mixin_method_is_nested_inside_a_function` reads a nested `def`
    # whose first argument is `self` as a method that missed its class. Naming
    # the parameter for what it actually is keeps that guard meaningful instead
    # of teaching it an exception.
    def _color_property(name: str):  # noqa: N805 - a definition-time helper
        attribute = f"_{name}"

        def getter(widget) -> QColor:
            return getattr(widget, attribute)

        def setter(widget, value: QColor) -> None:
            setattr(widget, attribute, QColor(value))
            widget.update()

        return Property(QColor, getter, setter)

    labelColor = _color_property("label_color")
    labelDisabledColor = _color_property("label_disabled_color")
    trackOnColor = _color_property("track_on_color")
    trackOnBorderColor = _color_property("track_on_border_color")
    knobOnColor = _color_property("knob_on_color")
    trackOffColor = _color_property("track_off_color")
    trackOffBorderColor = _color_property("track_off_border_color")
    trackHoverBorderColor = _color_property("track_hover_border_color")
    knobOffColor = _color_property("knob_off_color")

    del _color_property

    def sizeHint(self) -> QSize:
        label_width = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(
            label_width + self.LABEL_GAP + self.TRACK_WIDTH,
            max(24, self.fontMetrics().height()),
        )

    def hitButton(self, pos) -> bool:
        """Make the input region match this control's custom-painted bounds.

        ``QCheckBox`` still computes its default hit area from the platform's
        native indicator and label.  That geometry does not know about the
        32px track painted below; with an empty label (as in the in-game widget
        table), only the leftmost 14px accepted a click while most of the
        visible switch did not.
        """
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        try:
            if not painter.isActive():
                return
            painter.setRenderHint(QPainter.Antialiasing, True)

            label_width = max(0, self.width() - self.LABEL_GAP - self.TRACK_WIDTH)
            label_rect = QRect(0, 0, label_width, self.height())
            label_color = QColor(
                self._label_color if self.isEnabled() else self._label_disabled_color
            )
            painter.setPen(label_color)
            painter.drawText(label_rect, Qt.AlignLeft | Qt.AlignVCenter, self.text())

            track_x = self.width() - self.TRACK_WIDTH
            track_y = (self.height() - self.TRACK_HEIGHT) / 2
            track = QRectF(track_x, track_y, self.TRACK_WIDTH, self.TRACK_HEIGHT)
            if self.isChecked():
                track_fill = QColor(self._track_on_color)
                track_border = QColor(self._track_on_border_color)
                knob_fill = QColor(self._knob_on_color)
                knob_x = track.right() - 3 - self.KNOB_SIZE
            else:
                track_fill = QColor(self._track_off_color)
                track_border = QColor(
                    self._track_hover_border_color
                    if self.underMouse()
                    else self._track_off_border_color
                )
                knob_fill = QColor(self._knob_off_color)
                knob_x = track.left() + 3

            if not self.isEnabled():
                track_fill.setAlpha(150)
                track_border.setAlpha(150)
                knob_fill.setAlpha(150)

            painter.setPen(QPen(track_border, 1))
            painter.setBrush(track_fill)
            painter.drawRoundedRect(
                track, self.TRACK_HEIGHT / 2, self.TRACK_HEIGHT / 2
            )

            knob_y = track.top() + (self.TRACK_HEIGHT - self.KNOB_SIZE) / 2
            painter.setPen(Qt.NoPen)
            painter.setBrush(knob_fill)
            painter.drawEllipse(
                QRectF(knob_x, knob_y, self.KNOB_SIZE, self.KNOB_SIZE)
            )
        finally:
            if painter.isActive():
                painter.end()


class _TabHeaderCorner(QWidget):
    """Keep a corner control centred inside the tab bar's full-height shell."""

    def __init__(self, tab_widget: QTabWidget, control: QWidget) -> None:
        super().__init__(tab_widget)
        self._tab_widget = tab_widget
        self._control = control
        self.setObjectName("SubTabsCorner")
        control.setParent(self)

    def sizeHint(self) -> QSize:
        control_hint = self._control.sizeHint()
        tab_height = self._tab_widget.tabBar().sizeHint().height()
        # QTabWidget reserves one pixel for the pane edge when sizing a corner
        # widget. Asking for one extra pixel gives the wrapper the exact visible
        # height of the tab bar instead of clipping the centred control.
        return QSize(
            control_hint.width() + 18,
            max(tab_height, control_hint.height()) + 1,
        )

    def _centre_control(self) -> None:
        hint = self._control.sizeHint()
        tab_center = self._tab_widget.tabBar().geometry().center().y()
        local_center = tab_center - self.geometry().top()
        control_center = QRect(0, 0, hint.width(), hint.height()).center().y()
        self._control.setGeometry(
            8,
            local_center - control_center,
            hint.width(),
            hint.height(),
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._centre_control()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._centre_control()


class LazyPage(QWidget):
    """A tab page that builds its contents the first time it is shown.

    The tab is in the bar from the start -- it has to be, the bar's order is
    part of the design and a tab that appears late is a tab that moves. What is
    deferred is everything inside it.

    Worth it only where the contents are large and the tab is not the one the
    application opens on. Compare Runs is both: 741 of the window's 1888 widgets
    and roughly 20 MB, built at every launch whether or not anyone opens it.

    `showEvent` is the trigger rather than the tab widget's `currentChanged`,
    because Qt shows the incoming page *before* it emits that signal -- so
    anything the switch itself sets off finds the widgets already there. Callers
    that need them without a show can ask, via `build_now`.
    """

    def __init__(self, populate, parent=None) -> None:
        super().__init__(parent)
        self._populate = populate
        self._building = False

    @property
    def is_built(self) -> bool:
        return self._populate is None and not self._building

    def build_now(self) -> None:
        """Build once; a failed population remains retryable."""
        populate = self._populate
        if populate is None or self._building:
            return
        self._building = True
        try:
            populate()
        except Exception:
            # Do not mark a half-built page complete. A transient data or
            # dependency failure can then be retried explicitly.
            raise
        else:
            self._populate = None
        finally:
            self._building = False

    def showEvent(self, event) -> None:
        # Before `super()`, so a `showEvent` handler further down the tree --
        # or anything the build itself shows -- runs against a laid-out page.
        self.build_now()
        super().showEvent(event)


class StagedLoadingSpinner(QWidget):
    """A quiet loading ring that can carry one or two feature colours."""

    def __init__(
        self,
        *,
        colors: tuple[str, ...] = ("#38BDF8",),
        object_name: str = "StagedLoadingSpinner",
        animation_interval_ms: int = 30,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setProperty("stagedLoadingSpinner", "true")
        l10n.display(self, 'setAccessibleName', l10n.tr('Loading'))
        self.setFixedSize(72, 72)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._colors = tuple(QColor(color) for color in colors) or (
            QColor("#38BDF8"),
        )
        self._angle = 0.0
        self._last_advance_at: float | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(animation_interval_ms)
        self._timer.timeout.connect(self._advance)

    def _advance(self) -> None:
        if self.window().isMinimized():
            return
        now = time.perf_counter()
        previous = self._last_advance_at
        self._last_advance_at = now
        if previous is not None:
            # Keep angular speed stable when the event loop delivers a frame late.
            self._angle = (self._angle + (now - previous) * (14 / 0.03)) % 360
        self.update()

    def stop(self) -> None:
        """Stop repaint scheduling before the owning surface is retired."""
        self._timer.stop()
        self._last_advance_at = None

    def showEvent(self, event) -> None:
        super().showEvent(event)
        timer = getattr(self, "_timer", None)
        if timer is not None:
            self._last_advance_at = time.perf_counter()
            timer.start()

    def hideEvent(self, event) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            self.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        try:
            if not painter.isActive():
                return
            painter.setRenderHint(QPainter.Antialiasing, True)
            ring = self.rect().adjusted(8, 8, -8, -8)

            background_pen = QPen(QColor("#263241"), 6)
            background_pen.setCapStyle(Qt.RoundCap)
            painter.setPen(background_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(ring)

            arc_span = 105 if len(self._colors) == 1 else 72
            angle_step = 360 // len(self._colors)
            for index, color in enumerate(self._colors):
                active_pen = QPen(color, 6)
                active_pen.setCapStyle(Qt.RoundCap)
                painter.setPen(active_pen)
                start = 90 - self._angle + index * angle_step
                painter.drawArc(ring, int(start * 16), int(-arc_span * 16))
        finally:
            if painter.isActive():
                # This widget repaints every 30 ms. End the native painter
                # before cyclic GC or the owning surface can retire its wrapper.
                painter.end()


class StagedLoadingPage(QWidget):
    """Paint a full-page loading overlay while a widget generator advances."""

    FIRST_STAGE_DELAY_MS = 16
    STAGE_BUDGET_SECONDS = 0.004
    MAX_STAGES_PER_TURN = 4
    failed = Signal(object)
    ready = Signal()

    def __init__(
        self,
        populate,
        *,
        object_prefix: str,
        spinner_colors: tuple[str, ...] = ("#38BDF8",),
        workspace_object_name: str | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._populate = populate
        self._object_prefix = str(object_prefix)
        self._spinner_colors = tuple(spinner_colors)
        self._workspace_object_name = workspace_object_name
        self._steps = None
        self._built = False
        self._failure: Exception | None = None
        self._advancing = False
        self._loading_page = None
        self._loading_spinner = None
        self._workspace = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance)
        # The small shell is eager so the hidden tab gets its final geometry
        # before the first click; the generator itself is not advanced yet.
        self._ensure_started()

    @property
    def is_built(self) -> bool:
        return bool(self._built)

    @property
    def is_failed(self) -> bool:
        return self._failure is not None

    def _ensure_started(self) -> None:
        if self._steps is not None or self._built or self._failure is not None:
            return

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)

        self._workspace = QWidget(self)
        self._workspace.setObjectName(
            self._workspace_object_name
            or f"{self._object_prefix}LoadingWorkspace"
        )
        self._workspace.setProperty("stagedLoadingWorkspace", "true")
        self._workspace.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        page_layout.addWidget(self._workspace)

        self._loading_page = QWidget(self)
        self._loading_page.setObjectName(f"{self._object_prefix}LoadingPage")
        self._loading_page.setProperty("stagedLoadingOverlay", "true")
        self._loading_page.setAttribute(Qt.WA_StyledBackground, True)
        loading_layout = QVBoxLayout(self._loading_page)
        loading_layout.setContentsMargins(24, 24, 24, 24)
        loading_layout.addStretch(1)
        self._loading_spinner = StagedLoadingSpinner(
            colors=self._spinner_colors,
            object_name=f"{self._object_prefix}LoadingSpinner",
            parent=self._loading_page,
        )
        loading_layout.addWidget(self._loading_spinner, 0, Qt.AlignCenter)
        loading_layout.addStretch(1)

        self._sync_loading_overlay()
        self._steps = iter(self._populate(self._workspace))

    def _sync_loading_overlay(self) -> None:
        if self._loading_page is None or not self._loading_page.isVisible():
            return
        self._loading_page.setGeometry(self.rect())
        self._loading_page.raise_()

    def _consume_step(self) -> bool:
        try:
            next(self._steps)
        except StopIteration:
            self._built = True
            self._steps = None
            self._populate = None
            self.layout().activate()
            workspace_layout = self._workspace.layout()
            if workspace_layout is not None:
                workspace_layout.activate()
            self._workspace.updateGeometry()
            self._workspace.update()
            # Stop the repaint source before hiding the overlay. The spinner's
            # own hideEvent is a second guard, but retiring it here keeps the
            # lifecycle deterministic for staged tabs such as Compare Runs.
            self._loading_spinner.stop()
            self._loading_page.hide()
            self.ready.emit()
            return False
        return True

    def _advance(self) -> None:
        if (
            self._built
            or self._failure is not None
            or self._steps is None
            or self._advancing
        ):
            return
        if not self.isVisible() or self.window().isMinimized():
            return
        self._advancing = True
        try:
            deadline = time.perf_counter() + self.STAGE_BUDGET_SECONDS
            has_more = True
            for _ in range(self.MAX_STAGES_PER_TURN):
                has_more = self._consume_step()
                if (
                    not has_more
                    or not self.isVisible()
                    or self.window().isMinimized()
                    or time.perf_counter() >= deadline
                ):
                    break
        except Exception as exc:
            # Exceptions escaping a Qt timer slot are reported outside the
            # caller that initiated the tab switch and can leave later queued
            # UI work running against a partial page. Contain the asynchronous
            # failure and leave an explicit, inspectable state instead.
            self._fail_build(exc)
            return
        finally:
            self._advancing = False
        if has_more and self.isVisible() and not self.window().isMinimized():
            # A zero timer can repeatedly outrun queued paint events while a
            # large page is being assembled. Give Qt a turn to paint the ring.
            self._timer.start(1)

    def _fail_build(self, exc: Exception) -> None:
        self._timer.stop()
        self._steps = None
        self._failure = exc
        if self._loading_page is not None:
            for spinner in self._loading_page.findChildren(StagedLoadingSpinner):
                spinner.hide()
            error = self._loading_page.findChild(
                QLabel, f"{self._object_prefix}LoadingError"
            )
            if error is None:
                error = l10n.localized(QLabel, l10n.tr('This tab could not be loaded.\nClose and reopen BonkScanner. If it happens again, send the logs.'), self._loading_page)
                error.setObjectName(f"{self._object_prefix}LoadingError")
                error.setAlignment(Qt.AlignCenter)
                error.setWordWrap(True)
                self._loading_page.layout().insertWidget(2, error, 0, Qt.AlignCenter)
            self._sync_loading_overlay()
        self.failed.emit(exc)

    def build_now(self) -> None:
        """Drain all remaining stages synchronously. Safe to call twice."""
        if self._failure is not None:
            raise RuntimeError("staged page construction previously failed") from self._failure
        if self._advancing:
            return
        self._ensure_started()
        self._timer.stop()
        self._advancing = True
        try:
            while not self._built:
                self._consume_step()
        except Exception as exc:
            self._fail_build(exc)
            raise
        finally:
            self._advancing = False

    def showEvent(self, event) -> None:
        self._ensure_started()
        super().showEvent(event)
        self._sync_loading_overlay()
        self.resume_loading()

    def resume_loading(self) -> None:
        if (
            self.isVisible()
            and not self.window().isMinimized()
            and not self._built
            and self._failure is None
            and not self._timer.isActive()
        ):
            self._timer.start(self.FIRST_STAGE_DELAY_MS)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_loading_overlay()

    def hideEvent(self, event) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()
        spinner = getattr(self, "_loading_spinner", None)
        if spinner is not None:
            spinner.stop()
        super().hideEvent(event)


class FullWidthTabWidget(QTabWidget):
    """A tab widget whose tab bar and corner control share one full-width frame."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._header_frame = QFrame(self)
        self._header_frame.setObjectName("SubTabsHeader")
        self._header_frame.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._header_frame.lower()
        self._header_control = None
        self._header_corner = None

    def setHeaderControl(self, control: QWidget) -> None:
        """Place a control vertically centred in the shared tab-header shell."""
        self._header_control = control
        self._header_corner = _TabHeaderCorner(self, control)
        self.setCornerWidget(self._header_corner, Qt.TopRightCorner)

    def headerControl(self) -> QWidget | None:
        return self._header_control

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        tab_bar = self.tabBar()
        # During QTabWidget's first resize the tab bar can still carry its
        # provisional pre-layout height (often the whole widget). Its size hint
        # is already the final pill-bar height and keeps the frame to one row.
        header_height = tab_bar.sizeHint().height()
        self._header_frame.setGeometry(0, tab_bar.y(), self.width(), header_height)
        self._header_frame.lower()

def resource_path(relative_path: str) -> str:
    bundle_path = getattr(sys, "_MEIPASS", None)
    if bundle_path is not None:
        base_path = bundle_path
    else:
        # This module moved from src/gui_shared.py to src/ui/shared.py in step
        # 17a, but both anchors it resolves against are unchanged: media/ sits
        # under src/, and everything else under the repository root. So src/ is
        # derived two levels up, not one. Left as dirname(__file__), the move
        # would have silently repointed media/ at src/ui/media and the user's
        # config.json at src/config.json -- which is exactly what step 10b did,
        # undetected for two commits. ResourcePathAnchorTests pins both values.
        source_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        repo_root = os.path.dirname(source_path)
        normalized = relative_path.replace("\\", "/")
        base_path = source_path if normalized == "media" or normalized.startswith("media/") else repo_root
    return os.path.join(base_path, relative_path)


class PremiumFeatureBadge(QPushButton):
    """Compact plan marker that explains a locked Premium setting."""

    def __init__(
        self,
        *,
        has_access: bool,
        open_support,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("Premium", parent)
        self._has_access = False
        self._open_support = open_support
        self.setObjectName("PremiumFeatureBadge")
        self.setIcon(QIcon(resource_path("media/premium_access_icon.svg")))
        self.setIconSize(QSize(13, 13))
        self.setFixedHeight(22)
        self.clicked.connect(self._on_clicked)
        self.set_access_state(has_access)

    def set_access_state(self, has_access: bool) -> None:
        self._has_access = bool(has_access)
        self.setProperty("premiumState", "active" if self._has_access else "locked")
        self.setCursor(Qt.ArrowCursor if self._has_access else Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus if self._has_access else Qt.StrongFocus)
        l10n.display(self, 'setToolTip', l10n.tr('Included with your active Premium access.') if self._has_access else l10n.tr('Requires Premium. Open Support settings.'))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _on_clicked(self) -> None:
        if not self._has_access and callable(self._open_support):
            self._open_support()


class PremiumFeatureGroup(QGroupBox):
    """Use the native group-title gap for a transparent, clickable title."""

    def __init__(self, *, has_access: bool, open_support):
        super().__init__("Premium")
        self.setObjectName("PremiumFeatureGroup")
        self.title_badge = PremiumFeatureBadge(
            has_access=has_access, open_support=open_support, parent=self,
        )
        self.title_badge.setProperty("premiumGroupTitle", True)
        self.title_badge.setIconSize(QSize(15, 15))
        self.title_badge.setFixedHeight(26)
        self.title_badge.ensurePolished()
        self.title_badge.adjustSize()
        self.title_badge.move(14, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        option = QStyleOptionGroupBox()
        self.initStyleOption(option)
        bounds = self.style().subControlRect(
            QStyle.CC_GroupBox, option, QStyle.SC_GroupBoxLabel, self
        )
        # The native title only reserves the border gap. Give the visible
        # title its own full size so neither the icon nor text can be
        # clipped by the native label rectangle.
        title_size = self.title_badge.sizeHint()
        title_height = max(title_size.height(), self.title_badge.minimumHeight())
        self.title_badge.setGeometry(
            14,
            max(0, bounds.center().y() - title_height // 2),
            title_size.width(),
            title_height,
        )
        self.title_badge.raise_()


# The six accessors below each carried a second branch speaking tkinter --
# `widget.get()`, `configure(text=...)`, `delete(0, "end")`, `insert(0, text)`,
# `set(value)`. Those branches could not run: there has been no tk widget in
# this process since the PySide port, and the harness fakes that still answered
# to them also carried the Qt names, which were tested first. `_set_bool` was
# the whole function dead -- zero callers in production or the suite.
#
# What is left is the `None` guard, which is not tk residue: `_set_text(None,
# ...)` is how a refresh reaches a tab whose widgets are not built yet.
def _read_text(widget) -> str:
    if widget is None:
        return ""
    return widget.text()

def _set_text(widget, text: str) -> None:
    if widget is None:
        return
    l10n.display(widget, 'setText', text)

def _clear_text_input(widget) -> None:
    if widget is None:
        return
    widget.clear()

def _set_text_input(widget, text: str) -> None:
    if widget is None:
        return
    l10n.display(widget, 'setText', text)

def _read_bool(widget) -> bool:
    if widget is None:
        return False
    return bool(widget.isChecked())

def _safe_float(value: str, default: float = 0.0) -> float:
    try:
        # UI decimal input accepts either convention; stored JSON stays numeric.
        return float(value.replace(",", ".") if isinstance(value, str) else value)
    except (TypeError, ValueError):
        return default

def _clear_layout(layout) -> None:
    """Empty `layout`, and take its widgets off the screen while doing it.

    `deleteLater` only *schedules* destruction, so hide each widget immediately
    while keeping its parent. Unparenting a visible widget promotes it to a
    temporary top-level window until the deferred deletion runs.
    """
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif child_layout is not None:
            _clear_layout(child_layout)

def _apply_button_icon(button: QPushButton, relative_path: str, size: int = 22) -> None:
    icon_path = resource_path(relative_path)
    if not os.path.exists(icon_path):
        return
    button.setIcon(QIcon(icon_path))
    button.setIconSize(QSize(size, size))


def release_focus(widget) -> None:
    """Drop `widget`'s focus. Call before disabling or hiding it.

    Qt does not leave the focus on a widget it has just disabled or hidden: it
    hands it to the next one in the tab order. Every one of these tabs is a
    column of cards where a button is followed by a field, so what the next one
    usually is, is a `QLineEdit` -- and a `QLineEdit` selects its contents when
    it gains focus. A button pressed to *do* something therefore ended up
    opening an unrelated field for editing. Three did: Connect and Disconnect
    both put a caret in the Twitch username, and the in-game overlay's Start
    segment armed the hotkey field.

    Clearing the focus first is what stops the hand-off, because a widget that
    does not have it has none to give away. The window is left with nothing
    focused, exactly as if the user had clicked an empty part of the card, and
    Tab picks up from the start again.

    Not called for its own sake -- it is only correct next to the disable or the
    hide it guards, which is why it takes no action of its own.
    `SegmentedToggle.set_active` does not use it at all: it has somewhere better
    to put the focus than nowhere, namely the segment that is taking over.

    Duck-typed, as `_set_widget_style_role` is, because the panels that call it
    are driven through fakes by their component tests -- a `SimpleNamespace` with
    `setVisible` on it has no focus to release, and demanding one would make
    every one of those fakes carry a stub for a Qt behaviour it is not testing.
    That does mean this call is inert under those tests, so it proves nothing
    there: `test_focus_after_press` is where it is driven against real widgets in
    a laid-out window, which is the only place the tab order exists at all.
    """
    if widget is None:
        return
    has_focus = getattr(widget, "hasFocus", None)
    clear_focus = getattr(widget, "clearFocus", None)
    if not callable(has_focus) or not callable(clear_focus):
        return
    if has_focus():
        clear_focus()

# `background: transparent` is load-bearing, not decoration: giving a QLabel
# any per-widget stylesheet at all makes this Qt build stop inheriting the
# app-wide `QLabel { background: transparent; }` rule for that instance, and
# it paints an opaque box instead -- visible as a seam once a card's own
# background differs from the app background.
SUMMARY_LABEL_PADDING_STYLESHEET = "padding-left: 4px; background: transparent;"


def _apply_summary_label_padding(*labels) -> None:
    """Indent a summary label by one gutter.

    Lived in `gui_layout.py` until step 21. It moved here because the Compare
    Runs tab builds its own panels now, and `ui/tabs/compare_runs/tab.py`
    importing `gui_layout` for a two-line stylesheet setter would have opened a
    new `ui -> <top-level>` edge -- a `TOPLEVEL_DEBT` entry, on a list that may
    only shrink. `gui_layout` already imports from `ui.shared`, so re-exporting
    it there costs no edge in either direction.
    """
    for label in labels:
        label.setStyleSheet(SUMMARY_LABEL_PADDING_STYLESHEET)


def _make_scroll_section() -> tuple[QScrollArea, QWidget, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.setSpacing(8)
    scroll.setWidget(content)
    return scroll, content, layout


class CollapsibleSection(QWidget):
    def __init__(self, title: str, *, expanded: bool = False, parent=None):
        super().__init__(parent)
        self._title = l10n.preserve(title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toggle_button = QPushButton()
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(bool(expanded))
        self.toggle_button.setStyleSheet(
            """
            QPushButton {
                text-align: left;
                padding: 8px 10px;
                font-weight: bold;
                border-radius: 6px;
                background-color: #161C24;
            }
            """
        )
        self.toggle_button.toggled.connect(self.set_expanded)
        layout.addWidget(self.toggle_button)

        self.body = QWidget()
        self.body.setObjectName("cardContent")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 8, 10, 10)
        self.body_layout.setSpacing(8)
        layout.addWidget(self.body)
        self.set_expanded(bool(expanded))

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self.toggle_button.isChecked() != expanded:
            self.toggle_button.setChecked(expanded)
        prefix = "- " if expanded else "+ "
        l10n.display(self.toggle_button, 'setText', l10n.prefixed(prefix, self._title))
        self.body.setVisible(expanded)


class CollapsibleSectionGroup:
    def __init__(self, sections=()):
        self._sections: list[CollapsibleSection] = []
        self._updating = False
        for section in sections:
            self.add_section(section)
        self._normalize_expanded_sections()

    def add_section(self, section: CollapsibleSection) -> None:
        if section in self._sections:
            return
        self._sections.append(section)
        section.toggle_button.toggled.connect(lambda expanded, current=section: self._on_toggled(current, expanded))

    def _on_toggled(self, current: CollapsibleSection, expanded: bool) -> None:
        if self._updating or not expanded:
            return
        self._updating = True
        try:
            for section in self._sections:
                if section is not current:
                    section.set_expanded(False)
        finally:
            self._updating = False

    def _normalize_expanded_sections(self) -> None:
        first_expanded = None
        self._updating = True
        try:
            for section in self._sections:
                if not section.toggle_button.isChecked():
                    continue
                if first_expanded is None:
                    first_expanded = section
                else:
                    section.set_expanded(False)
        finally:
            self._updating = False

def format_template_conditions(template: dict) -> str:
    from core.template_conditions import TEMPLATE_COUNTERS, condition_minimum, condition_maximum
    parts = []
    total = condition_minimum(template, "sm_total")
    if total:
        parts.append(l10n.tr("S+M≥{count}", count=total))
    for counter in TEMPLATE_COUNTERS:
        caption = l10n.transform(l10n.term(counter.stat_name),
            lambda value, short=counter.label: short if l10n.localization().translator.language == "en" else value)
        minimum = condition_minimum(template, counter.key)
        maximum = condition_maximum(template, counter.key)
        if minimum:
            parts.append(l10n.tr("{label}≥{value}", label=caption, value=minimum))
        if maximum is not None:
            parts.append(l10n.tr("{label}≤{value}", label=caption, value=maximum))
    return l10n.join(", ", parts) if parts else l10n.tr("Any")

def build_template_payload(
    name: str,
    sm_total: str,
    shady: str,
    moai: str,
    micro: str,
    boss: str,
    bald_heads: str = "",
    magnet: str = "",
    source_template=None,
    *,
    challenges: str = "",
    shady_max: str = "",
    moai_max: str = "",
    micro_max: str = "",
    boss_max: str = "",
    magnet_max: str = "",
    challenges_max: str = "",
    bald_heads_max: str = "",
):
    name = name.strip()
    if not name:
        return None

    def parse_int(value: str) -> int:
        value = value.strip()
        return int(value) if value.isdigit() else 0

    def parse_optional_int(value: str) -> int | None:
        value = value.strip()
        return int(value) if value.isdigit() else None

    result = {
        "name": name,
        "sm_total": parse_int(sm_total),
        "shady": parse_int(shady),
        "moai": parse_int(moai),
        "micro": parse_int(micro),
        "boss": parse_int(boss),
        "bald_heads": parse_int(bald_heads),
        "magnet": parse_int(magnet),
        "challenges": parse_int(challenges),
    }

    maximum_values = {
        "shady_max": shady_max,
        "moai_max": moai_max,
        "micro_max": micro_max,
        "boss_max": boss_max,
        "magnet_max": magnet_max,
        "challenges_max": challenges_max,
        "bald_heads_max": bald_heads_max,
    }
    for key, text in maximum_values.items():
        value = parse_optional_int(text)
        if value is not None:
            result[key] = value

    if result["sm_total"] <= 0 or result["shady"] > 0 or result["moai"] > 0:
        result.pop("sm_total", None)

    if source_template:
        for key, value in source_template.items():
            if key not in result and key not in TEMPLATE_CONDITION_KEYS:
                result[key] = value

    if validate_template_ranges(result) is not None:
        return None

    return result

class UiInvoker(QObject):
    call_now = Signal(object)
    call_later = Signal(int, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Always cross an event-loop boundary, even when the sender already is
        # the GUI thread.  ``after_idle`` and worker-result delivery both use
        # this object; an AutoConnection would invoke the slot synchronously in
        # the former case and make code advertised as deferred re-enter the
        # half-finished UI operation that scheduled it.
        self.call_now.connect(
            self._execute_now,
            Qt.ConnectionType.QueuedConnection,
        )
        self.call_later.connect(
            self._execute_later,
            Qt.ConnectionType.QueuedConnection,
        )

    @Slot(object)
    def _execute_now(self, callback) -> None:
        callback()

    @Slot(int, object)
    def _execute_later(self, delay_ms: int, callback) -> None:
        # Bind the single-shot to this QObject.  Destroying the invoker with the
        # main window then cancels delayed work instead of leaving a contextless
        # functor able to fire into an already dismantled UI tree.
        QTimer.singleShot(max(0, int(delay_ms)), self, callback)

class _AppWindow(QMainWindow):
    def __init__(self, owner) -> None:
        super().__init__()
        self.owner = owner
        self._painted = False
        self._after_first_paint = []

    def run_after_first_paint(self, callback) -> None:
        if self._painted:
            self.owner.after_idle(callback)
        else:
            self._after_first_paint.append(callback)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._painted or not self.isVisible():
            return
        self._painted = True
        callbacks, self._after_first_paint = self._after_first_paint, []
        for callback in callbacks:
            self.owner.after_idle(callback)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.owner._handle_window_close(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.owner._handle_window_shown()

    # Persisting on close would lose the state whenever the process is killed
    # rather than closed, and `closeEvent` fires *after* Qt has already left
    # fullscreen on some window managers. The transition itself is the only
    # moment the answer is reliably true, so it is recorded here.
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self.owner._handle_window_state_changed()


class FlowLayout(QLayout):
    def __init__(self, parent=None, margin=0, spacing=-1):
        super().__init__(parent)
        if parent is not None:
            self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)
        self.itemList = []

    def __del__(self):
        item = self.takeAt(0)
        while item:
            item = self.takeAt(0)

    def addItem(self, item):
        self.itemList.append(item)

    def count(self):
        return len(self.itemList)

    def itemAt(self, index):
        if 0 <= index < len(self.itemList):
            return self.itemList[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self.itemList):
            return self.itemList.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        height = self.doLayout(QRect(0, 0, width, 0), True)
        return height

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self.doLayout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.itemList:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def doLayout(self, rect, testOnly):
        x = rect.x()
        y = rect.y()
        lineHeight = 0

        for item in self.itemList:
            wid = item.widget()
            spaceX = self.spacing()
            spaceY = self.spacing()
            if wid:
                spaceX = self.spacing() if self.spacing() != -1 else wid.style().layoutSpacing(QSizePolicy.PushButton, QSizePolicy.PushButton, Qt.Horizontal)
                spaceY = self.spacing() if self.spacing() != -1 else wid.style().layoutSpacing(QSizePolicy.PushButton, QSizePolicy.PushButton, Qt.Vertical)

            nextX = x + item.sizeHint().width() + spaceX
            if nextX - spaceX > rect.right() and lineHeight > 0:
                x = rect.x()
                y = y + lineHeight + spaceY
                nextX = x + item.sizeHint().width() + spaceX
                lineHeight = 0

            if not testOnly:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))

            x = nextX
            lineHeight = max(lineHeight, item.sizeHint().height())

        height = y + lineHeight - rect.y()
        if not testOnly and self.parentWidget():
            self.parentWidget().setMinimumHeight(height)

        return height
