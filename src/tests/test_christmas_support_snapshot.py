"""Regression checks for Support's exit snapshot invalidation."""
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from src.tests.test_christmas_theme import appearance
from src.tests.test_theme_runtime import flush
from ui.themes.contracts import SupportContext
from ui.themes.providers.christmas_effects.support_art import CARD_EXIT


def test_layout_requests_reuse_snapshot_until_card_changes(appearance):
    appearance.choose("christmas")
    provider = appearance.owner._appearance_runtime.active
    clock = provider.decorations.animation
    clock.set_enabled(False)
    context = SupportContext(appearance.window, appearance.owner.footer.frame,
                             Mock(), Mock(), Mock())
    support = provider.create_support(context)
    support.logs.hide()
    # The shared clock may already have ticked while the window was opening.
    clock.time = 0.0
    support.start(thank_you=True)
    exit_start = support.total_seconds - CARD_EXIT
    with patch.object(support.crumble, "capture", wraps=support.crumble.capture) as capture:
        clock.time = exit_start + .1
        clock.changed.emit(clock.time)
        flush(appearance.window)
        initial = capture.call_count
        assert initial == 1
        snapshot = support.crumble.snapshot.cacheKey()
        for step in range(10):
            QApplication.sendEvent(appearance.window, QEvent(QEvent.LayoutRequest))
            clock.time = exit_start + .2 + step * .1
            clock.changed.emit(clock.time)
            flush(appearance.window)
        assert capture.call_count == initial
        assert support.crumble.snapshot.cacheKey() == snapshot
        assert support.crumble.isVisible()

        # A changed localized string must invalidate even at the same size.
        support.plaque.title.setText("A different title")
        QApplication.sendEvent(appearance.window, QEvent(QEvent.LayoutRequest))
        clock.changed.emit(clock.time)
        flush(appearance.window)
        assert capture.call_count == initial + 1
        assert support.crumble.isVisible()
        clock.time = support.total_seconds
        clock.changed.emit(clock.time)
        assert not support.running
        context.finished.assert_called_once()
