"""Regression tests for the width boundary and responsive controls."""
import src  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel, QLayout, QPushButton, QSplitter, QVBoxLayout, QWidget,
)
from ui.adaptive_geometry import (
    AdaptiveRow, ElidingValueLabel, StableButton, StableReadout, retain_hidden_size,
)
from ui.layout import _ignore_content_width
from ui.log_view import LogView


def test_content_size_hints_do_not_move_main_splitter(qtbot):
    splitter = QSplitter(Qt.Horizontal)
    qtbot.addWidget(splitter)
    left = QWidget()
    right = QWidget()
    _ignore_content_width(left, minimum=220)
    _ignore_content_width(right, minimum=180)
    splitter.addWidget(left)
    splitter.addWidget(right)
    splitter.setChildrenCollapsible(False)
    splitter.setStretchFactor(0, 0)
    splitter.setStretchFactor(1, 1)
    layout = QVBoxLayout(right)
    splitter.resize(1000, 500)
    splitter.show()
    splitter.setSizes([360, 640])
    qtbot.wait(30)
    before = splitter.sizes()
    label = QLabel("A long lazy-page label " * 40)
    layout.addWidget(label)
    qtbot.wait(30)
    assert splitter.sizes() == before
    label.setText("Short")
    qtbot.wait(30)
    assert splitter.sizes() == before
    splitter.moveSplitter(280, 1)
    qtbot.wait(30)
    assert splitter.sizes()[0] == 280
    label.setText("Another long page " * 80)
    qtbot.wait(30)
    assert splitter.sizes()[0] == 280


def test_adaptive_row_wraps_without_shrinking_buttons(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    layout = AdaptiveRow(host)
    buttons = [QPushButton(text) for text in ("Warnings", "Errors", "Search", "Apply")]
    for button in buttons:
        layout.addWidget(button)
    host.resize(170, 180)
    host.show()
    qtbot.wait(30)
    for button in buttons:
        assert button.width() >= button.minimumSizeHint().width()
        assert host.rect().contains(button.geometry())
    assert len({button.y() for button in buttons}) > 1
    host.resize(800, 180)
    qtbot.wait(30)
    assert len({button.y() for button in buttons}) == 1


def test_dynamic_controls_reserve_geometry(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    layout = AdaptiveRow(host)
    button = StableButton("Go Live", ("Go Live", "Sync 99999"))
    retain_hidden_size(button)
    readout = StableReadout("1 / 2", "99999 / 99999 99:59:59", padding=24)
    layout.addWidget(button)
    layout.addWidget(readout)
    host.resize(350, 150)
    host.show()
    qtbot.wait(30)
    before = readout.geometry()
    button.hide()
    readout.setText("99999 / 99999 99:59:59")
    qtbot.wait(30)
    assert readout.geometry() == before
    button.setText("Sync 99999")
    button.show()
    qtbot.wait(30)
    assert readout.geometry() == before
    assert readout.toolTip() == readout.text()


def test_exact_compact_stat_value_remains_available(qtbot):
    label = ElidingValueLabel("--")
    qtbot.addWidget(label)
    before = label.sizeHint()
    label.setText("12345678901234567890")
    assert label.sizeHint() == before
    assert label.text() == label.toolTip() == "12345678901234567890"


def test_stable_readout_reserves_translated_live_envelope(qtbot, qapp, monkeypatch):
    from app import config
    from core.localization import LANGUAGE_CONFIG_KEY, SUPPORTED_LANGUAGES
    from ui import i18n as l10n
    from ui.localization import localization
    from ui.styles import build_qt_app_stylesheet

    monkeypatch.setattr(config, "user_config", dict(config.user_config))
    service = localization()
    saved_style = qapp.styleSheet()
    saved_languages = (service.translator.language, service.translator.game_language)
    label = StableReadout(
        "--",
        ("99999 / 99999  ·  99:59:59",
         l10n.tr("{p0} / {p1} · LIVE {p2}",
                 p0=99999, p1=99999, p2="99:59:59")),
    )
    label.setProperty("timelinePosition", True)
    qtbot.addWidget(label)
    try:
        for theme in ("original", "halloween"):
            qapp.setStyleSheet(build_qt_app_stylesheet("", theme=theme))
            for code in SUPPORTED_LANGUAGES:
                config.user_config[LANGUAGE_CONFIG_KEY] = code
                service.apply_saved_language()
                label.setText("12 / 12  ·  02:30:00")
                label.resize(label.sizeHint())
                label.show()
                qtbot.wait(1)
                before = label.sizeHint()
                full = str(l10n.tr("{p0} / {p1} · LIVE {p2}",
                                   p0=99999, p1=99999, p2="99:59:59"))
                label.setText(full)
                qtbot.wait(1)
                assert label.sizeHint() == before, (theme, code)
                assert QLabel.sizeHint(label).width() <= label.width(), (theme, code)
                assert label.text() == label.toolTip() == full
                extreme = str(l10n.tr("{p0} / {p1} · LIVE {p2}",
                                      p0=10**12, p1=10**12, p2="123:59:59"))
                label.setText(extreme)
                assert label.sizeHint() == before
                assert QLabel.sizeHint(label).width() > label.width()
                assert not label.grab().isNull()
                assert label.text() == label.toolTip() == extreme
    finally:
        label.hide()
        qapp.setStyleSheet(saved_style)
        service.translator.set_languages(*saved_languages)
        service.changed.emit()


def test_logs_toolbar_pins_actions_to_right_after_search_reaches_its_limit(qtbot):
    from PySide6.QtWidgets import QScrollArea

    view = LogView()
    qtbot.addWidget(view)
    view.resize(1600, 500)
    view.show()
    qtbot.wait(30)
    bar = view.findChild(QScrollArea, "LogFilterViewport").widget()
    copy, clear = bar.findChildren(QPushButton, "ghost")
    actions = [view._target_gaps, view._autoscroll, copy, clear]

    def check_group():
        rects = [widget.rect().translated(widget.mapTo(bar, widget.rect().topLeft()))
                 for widget in actions]
        assert rects[-1].right() == bar.rect().right()
        assert all(abs(rect.center().y() - rects[0].center().y()) <= 1 for rect in rects)
        assert all(left.right() < right.left() for left, right in zip(rects, rects[1:]))
        return rects[0]

    first = check_group()
    assert view._search_entry.width() == view._search_entry.maximumWidth()
    assert first.left() > view._search_entry.geometry().right()
    view.resize(bar.width() - first.left() + 80, 500)
    qtbot.wait(30)
    assert check_group().top() > view._search_entry.geometry().bottom()


def test_logs_toolbar_remains_scrollable_at_extreme_height(qtbot, qapp, request):
    from ui.styles import build_qt_app_stylesheet

    # The styled scrollbar consumes enough width to keep the actions wrapped.
    previous = qapp.styleSheet()
    request.addfinalizer(lambda: qapp.setStyleSheet(previous))
    qapp.setStyleSheet(build_qt_app_stylesheet("", theme="christmas"))
    view = LogView()
    qtbot.addWidget(view)
    # Model the width-constrained pane, not a standalone top-level window
    # which expands itself to the log document minimum size.
    view.layout().setSizeConstraint(QLayout.SetNoConstraint)
    view.setMinimumSize(0, 0)
    view.resize(180, 130)
    view.show()
    qtbot.wait(30)
    from PySide6.QtWidgets import QScrollArea
    bar = view.findChild(QScrollArea, "LogFilterViewport")
    assert bar is not None
    assert view.width() == 180
    assert bar.verticalScrollBar().maximum() > 0
    clear = next(button for button in bar.findChildren(QPushButton)
                 if button.text() == "Clear")
    bar.ensureWidgetVisible(clear)
    qtbot.wait(30)
    assert not clear.visibleRegion().isEmpty()
    view.resize(1200, 650)
    qtbot.wait(30)
    assert bar.horizontalScrollBar().maximum() == 0
    assert bar.verticalScrollBar().maximum() == 0
