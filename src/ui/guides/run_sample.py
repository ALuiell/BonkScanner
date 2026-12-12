"""Load the bundled example recording for the Quick Guide."""
from concurrent.futures import Future, ThreadPoolExecutor
import logging

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from app.guide_examples import RunExample, read_run_example
from ui import i18n as l10n
from ui.shared import StagedLoadingSpinner, resource_path


def load_run_example() -> RunExample:
    return read_run_example(resource_path("media/guides/run-example.json.gz"))


# One bundled recording across all owners. Queue its heavier timeline separately
# so Live and Roll can display as soon as decoding finishes.
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="guide-example")
_sample: Future | None = None
_timeline: Future | None = None


def _prepare_timeline(sample: Future) -> RunExample:
    example = sample.result()
    _ = example.powerup_projection, example.timeline
    return example


def request_run_example(*, timeline: bool) -> Future:
    """Called on the UI thread. Workers receive data only, never a Qt owner."""
    global _sample, _timeline
    if _sample is None or (_sample.done() and _sample.exception() is not None):
        _sample = _worker.submit(load_run_example)
        _timeline = None
    if not timeline:
        return _sample
    if _timeline is None or (_timeline.done() and _timeline.exception() is not None):
        _timeline = _worker.submit(_prepare_timeline, _sample)
    return _timeline


class RunPreview(QWidget):
    """Only mount the interactive preview while its page is on screen."""

    def __init__(self, topic: str, parent):
        super().__init__(parent)
        self._topic = topic
        self._request = None
        self._mounted = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._spinner = StagedLoadingSpinner(parent=self)
        layout.addWidget(self._spinner, alignment=Qt.AlignCenter)
        # A page-owned timer avoids worker callbacks into a deleted dialog.
        self._poll = QTimer(self)
        self._poll.setInterval(24)
        self._poll.timeout.connect(self._check_ready)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._mounted:
            self._poll.start()
            # Give a cold page a paint before its worker starts competing
            # with Qt. A completed preview needs no intermediate loading frame.
            cached = _timeline if self._topic == "recordings" else _sample
            if cached is not None and cached.done():
                self._check_ready()

    def hideEvent(self, event):
        self._poll.stop()
        super().hideEvent(event)

    def _check_ready(self):
        if self._mounted or not self.isVisible():
            return
        if self._request is None:
            self._request = request_run_example(timeline=self._topic == "recordings")
        if not self._request.done():
            return
        self._poll.stop()
        self._mounted = True
        self._spinner.hide()
        self._spinner.deleteLater()
        try:
            example = self._request.result()
            if self._topic == "live":
                from .live_preview import LiveStatsGuidePreview
                preview = LiveStatsGuidePreview(example, self)
            elif self._topic == "recordings":
                from .recording_preview import RecordingsGuidePreview
                preview = RecordingsGuidePreview(example, self)
            else:
                from .roll_analytics_preview import build_roll_analytics_preview
                preview = build_roll_analytics_preview(example, self)
        except Exception:
            logging.getLogger(__name__).exception("Could not build %s guide example", self._topic)
            preview = l10n.localized(QLabel, l10n.tr("Unavailable"))
            preview.setAlignment(Qt.AlignCenter)
        self.layout().addWidget(preview)


def game_clock(seconds: float) -> str:
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
