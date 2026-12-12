"""The Recordings tab: browsing, loading and managing saved runs.

The recordings list and chooser, loading a VOD, scrubbing its timeline, the
in-tab snapshot comparison, and rename/delete/cleanup.

**Not** ``ui/tabs/compare_runs/``. That is the separate Compare Runs tab (step 9);
the ``vod_compare_*`` feature here compares two snapshots *within one loaded
recording* and deliberately stayed with this tab when step 9 split the other one
out.

Every storage call goes through ``app/vod_library.py``. The layering table forbids
``ui/ -> infra/``, and this tab does not just read -- it renames, deletes and
reindexes -- so step 14a widened that seam rather than letting this module import
``infra.vod_storage``.

Capture is not here either: starting and stopping a recording is lifecycle, and
it lives in ``app/vod_capture.py``.

An object with explicit dependencies since step 21c, not a base class of
``MegabonkApp``. Step 19 was meant to convert it and deferred to step 21,
because the blocker was step 21's own subject: this tab's metadata refresh
wrote the *Compare Runs* tab's list signature and called its repaint, while
that tab called back into this one to start the refresh, over an index that
belonged to neither. ``app.vod_library.VodLibrary`` owns the index now; this
tab subscribes to it and no longer names the other tab at all.

Note for whoever moves this again: ``ui.tabs.player_stats.recordings`` is in
``gui.py``'s ``_PATCH_COMPAT_MODULES`` because four tests do
``patch.object(gui, "load_vod")`` and expect it to reach this module. Same reason
``infra.process`` is in that tuple.
"""
from __future__ import annotations

from ui import i18n as l10n
from ui.adaptive_geometry import AdaptiveRow, StableReadout, StableButton, retain_hidden_size, ElidingValueLabel

from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.active_recording_feed import DISCARDED, FINALIZE_FAILED, FINALIZED, RECORDING
from app.prepared_recording import (
    load_and_prepare_recording,
    prepare_loaded_recording,
    replace_prepared_metadata,
    live_preparation_matches,
    merge_live_powerup_revision,
)
from app.vod_library import (
    delete_vod,
    delete_vods_below_snapshot_count,
    load_vod,
    minimum_snapshot_count,
    normalize_timeline_size,
    recording_library_open,
    recording_library_width,
    recording_sort_mode,
    recording_timeline_size,
    rename_vod,
    set_minimum_snapshot_count,
    set_recording_library_open,
    set_recording_library_width,
    set_recording_sort_mode,
    set_recording_timeline_size,
)
from app.latest_wins_loader import LatestWinsLoader
from core.run_summary import item_counts
from core.stat_labels import abbreviate_stat_label
from core.stats.types import PLAYER_STAT_GROUPS
from projections.item_sort import ITEM_SORT_RARITY_DESC
from projections.recording_sort import normalize_recording_sort_mode, sort_recordings
from projections.timeline_axis import AXIS_TIME, build_axis_projection
from ui.dialogs import CleanupRecordingsDialog, ConfirmDeleteRecordingDialog
from ui.recording_library import RecordingRowsJob, sync_recording_rows
from ui.tabs.player_stats.metrics import (
    LIVE_STATS_VALUE_WIDTH,
    RECORDINGS_LIST_MAX_WIDTH,
    RECORDINGS_LIST_MIN_WIDTH,
    _apply_player_stat_value_baseline,
    _build_chests_stats_card,
    _build_loot_rarity_card,
)
from ui.shared import (
    FlowLayout,
    FullWidthTabWidget,
    LabeledSwitch,
    StagedLoadingPage,
    StagedLoadingSpinner,
    _apply_button_icon,
    _apply_summary_label_padding,
    _clear_text_input,
    _make_scroll_section,
    _read_text,
    _set_text,
    _set_text_input,
)
from ui.styles import ITEM_SORT_LABELS, RECORDING_SORT_LABELS
from ui.throttle import UiUpdateThrottle, batched_updates
from ui.tabs.player_stats.items_section import (
    BANISHES_CHIPS_MAX_HEIGHT,
    BANISHES_SECTION_MARGINS,
    BanishesSectionView,
    CompactItemsSortComboBox,
    ItemsSectionView,
    update_banishes_section,
)
from ui.tabs.player_stats.live_stats import (
    LIVE_STATS_EXPANDED_CONFIG_KEY,
    _ResponsiveCardGrid,
)
from ui.tabs.player_stats.recording_scrubber import RecordingScrubber
from ui.tabs.player_stats.stat_cards import StatCardsView, section_visibility_over
from ui.tabs.player_stats.summary_cards import (
    set_chests_card_values,
    set_loot_rarity_card_values,
    set_stage_summary_labels,
)
from ui import formatting
from projections import scrubber as scrubber_model
from ui.timeline_size import TimelineSizeToggle
from ui.timeline_controls import (
    TIMELINE_SERIES_GROUPS,
    TimelineSeriesSlots,
    build_timeline_cap_checkboxes,
    build_timeline_powerups_checkbox,
    sync_timeline_powerups_checkbox,
    build_recording_timeline_help_button,
    build_timeline_series_menu,
    checked_timeline_caps,
    save_timeline_caps,
    refresh_timeline_slot_button,
)


#: The library drawer's toggle, closed and open. Named rather than inlined so
#: the test can assert on them without carrying the glyphs in its own source:
#: `test_recordings_layout` runs its checks through `python -c`, and a Windows
#: command line is encoded in the ANSI codepage -- a `»` written there arrives
#: in the child as mojibake and the assertion fails for a reason that has
#: nothing to do with the button.
LIBRARY_TOGGLE_CLOSED_CHEVRON = "»"
LIBRARY_TOGGLE_OPEN_CHEVRON = "«"


#: The graph menu's own grouping. It starts from the same stat set as the cards,
#: but is arranged by how the series are read together on a timeline.
# Compatibility name for tests/extensions that imported the former local list.
SCRUBBER_STAT_GROUPS = TIMELINE_SERIES_GROUPS


#: Width of the label column in Compare Details. Measured, not guessed: bold
#: `Broken` is the widest of the labels at 72px, and a four-digit rarity total
#: is the same, so both kinds of row start their items in the same place.
COMPARE_ROW_LABEL_WIDTH = 74


class _CompareRarityRow(QWidget):
    """One reusable label/items row in the pinned segment comparison."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("CompareRarityRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._badge = QLabel()
        self._badge.setObjectName("CompareRarityBadge")
        self._badge.setTextFormat(Qt.RichText)
        self._badge.setFixedWidth(COMPARE_ROW_LABEL_WIDTH)
        layout.addWidget(self._badge, 0, Qt.AlignTop)
        self._items = QLabel()
        self._items.setObjectName("CompareRarityItems")
        self._items.setTextFormat(Qt.RichText)
        self._items.setWordWrap(True)
        layout.addWidget(self._items, 1, Qt.AlignTop)
        _apply_summary_label_padding(self._badge, self._items)

    def set_row(self, badge_html: str, items_html: str) -> None:
        _set_text(self._badge, badge_html)
        _set_text(self._items, items_html)


def _build_compare_rarity_row(badge_html: str, items_html: str) -> QWidget:
    """One row's label beside its items, as two labels.

    Two rather than one so the wrapped lines of a long run stay clear of the
    label column: a single label would wrap the second line back under the dot.
    """
    row = _CompareRarityRow()
    row.set_row(badge_html, items_html)
    return row


def filter_recordings(vods, query: str):
    """The recordings a search box shows, by case-insensitive name match.

    A free function so the decision can be tested without Qt. Building the
    whole tab inside the suite's process is what `test_recordings_layout.py`
    already runs in a subprocess for -- the widget tree outlives the test and
    takes the interpreter down later -- so anything that can be decided without
    widgets is decided here.
    """
    query = str(query or "").strip().casefold()
    if not query:
        return list(vods)
    return [vod for vod in vods if query in str(vod.name).casefold()]


def short_recording_count(vods, threshold: int) -> int:
    """How many recordings the auto-filter threshold would remove."""
    threshold = max(0, int(threshold))
    return sum(1 for vod in vods if vod.snapshot_count < threshold)


def library_size_bytes(vods) -> int:
    """Total size on disk, skipping anything that vanished under us."""
    total = 0
    for vod in vods:
        try:
            total += vod.path.stat().st_size
        except OSError:
            # Deleted between the index refresh and this walk. Not an error
            # worth surfacing; it simply does not count towards the size.
            continue
    return total


def _format_bytes(total: int) -> str:
    """Library size, in the largest unit that keeps it under four digits."""
    size = float(max(0, int(total)))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GB"


class _RecordingLibraryButton(QPushButton):
    """Show loading inside the toggle without changing the heading layout."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.spinner = StagedLoadingSpinner(
            object_name="RecordingDetailLoadingSpinner",
            animation_interval_ms=16,
            parent=self,
        )
        self.spinner.setFixedSize(32, 32)
        self.spinner.hide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.spinner.move(
            (self.width() - self.spinner.width()) // 2,
            (self.height() - self.spinner.height()) // 2,
        )

    def paintEvent(self, event) -> None:
        if not self.spinner.isVisible():
            super().paintEvent(event)
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        # Keep the real text for the size hint and accessibility; suppress
        # only its painting while the child spinner occupies the button.
        option.text = ""
        painter = QStylePainter(self)
        try:
            painter.drawControl(QStyle.CE_PushButton, option)
        finally:
            painter.end()


class _RecordingBodySplitter(QSplitter):
    """Expose the detail layout's width-dependent minimum to its viewport."""
    def __init__(self, orientation):
        super().__init__(orientation)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        detail = self.widget(self.count() - 1) if self.count() else None
        if detail is None or detail.layout() is None:
            return self.minimumSizeHint().height()
        drawer = self.widget(0) if self.count() == 2 else None
        drawer_width = 0
        drawer_height = 0
        if drawer is not None and not drawer.isHidden():
            drawer_width = max(drawer.minimumWidth(), drawer.width()) + self.handleWidth()
            drawer_height = drawer.minimumSizeHint().height()
        layout = detail.layout()
        detail_width = max(detail.minimumWidth(), width - drawer_width)
        return max(self.minimumSizeHint().height(), drawer_height,
                   layout.minimumHeightForWidth(detail_width))


class _RecordingItemsLayout(QVBoxLayout):
    """Reserve a list viewport at least as tall as its bounded banish footer.

    The outer Recordings scroll area can accommodate this minimum without
    resizing the main window or overlapping the controls.
    """
    def __init__(self, parent):
        self._items_scroll = None
        self._banishes = None
        super().__init__(parent)

    def set_sections(self, items_scroll, banishes):
        self._items_scroll = items_scroll
        self._banishes = banishes
        self.invalidate()

    def minimumSize(self):
        size = super().minimumSize()
        if self._items_scroll is not None and self._banishes is not None:
            # The base layout already includes the list's minimum.
            list_min = self._items_scroll.minimumSizeHint().height()
            footer_min = self._banishes.minimumSizeHint().height()
            size += QSize(0, max(0, footer_min - list_min))
        return size


class _RecordingTitleLabel(QLabel):
    """Keep the full recording name while painting within the current width."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        # Shrink long names in the adaptive row, but keep the actions beside
        # the text when there is more space than the name needs.
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        l10n.display(self, 'setToolTip', text)

    def setText(self, text: str) -> None:
        l10n.display(super(), 'setText', text)
        l10n.display(self, 'setToolTip', text)

    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        return QSize(min(80, size.width()), size.height())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            painter.setFont(self.font())
            painter.setPen(self.palette().color(self.foregroundRole()))
            rect = self.contentsRect()
            text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, rect.width())
            painter.drawText(rect, self.alignment() | Qt.TextSingleLine, text)
        finally:
            if painter.isActive():
                painter.end()


class _NameEdit(QLineEdit):
    """The rename field, which exists only while a rename is in progress.

    A subclass for one reason: Escape has to abandon the edit. `RecordingsTab`
    is a plain object rather than a `QObject`, so it cannot host an event
    filter, and a `QShortcut` on Escape would fire tab-wide -- including while
    the scrubber wants Escape for clearing the compare pin.
    """

    cancelled = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 -- Qt override
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(event)


class _StageChapterCard(QFrame):
    """One stage, as a card and a jump target.

    A `QFrame` with a click rather than a `QPushButton`: the card carries four
    laid-out labels including rich text, and a button would fight its own text
    rendering for all of them.

    The three visual states are properties rather than stylesheets set here, so
    the whole look stays in the QSS with the rest of the redesign:
    `hasData=false` for a stage this run never reached, `current=true` for the
    one the playhead is inside.
    """

    clicked = Signal(int, bool)

    def __init__(self, stage_number: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.stage_number = int(stage_number)
        self.setObjectName("StageChapterCard")
        self.setCursor(Qt.PointingHandCursor)
        l10n.display(self, 'setToolTip', l10n.tr('Click moves point A to this stage\nShift+click sets point B for the full stage range'))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 9, 11, 10)
        layout.setSpacing(3)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(7)
        title = l10n.localized(QLabel, l10n.tr('Stage {p0}', p0=self.stage_number))
        title.setObjectName("StageChapterTitle")
        time_label = l10n.localized(QLabel, '--')
        time_label.setObjectName("StageChapterTime")
        title_row.addWidget(title)
        title_row.addWidget(time_label)
        title_row.addStretch(1)
        layout.addLayout(title_row)

        kills_label = l10n.localized(QLabel, '--')
        kills_label.setObjectName("StageChapterKills")
        layout.addWidget(kills_label)

        items_label = l10n.localized(QLabel, '--')
        items_label.setObjectName("StageChapterItems")
        items_label.setTextFormat(Qt.RichText)
        layout.addWidget(items_label)

        # Keyed exactly as the table's rows were, so `set_stage_summary_labels`
        # writes these without knowing they now live in a card. `"stage"` still
        # receives the bare number the table showed in its first column; the
        # card puts it in the title instead, so it is written to a label the
        # card owns but does not display.
        self.value_labels = {
            "stage": l10n.localized(QLabel, str(self.stage_number)),
            "time": time_label,
            "kills": kills_label,
            "items": items_label,
        }
        self.value_labels["stage"].setVisible(False)
        self.set_state(has_data=False, is_current=False, is_anchor=False)

    def set_state(
        self, *, has_data: bool, is_current: bool, is_anchor: bool
    ) -> None:
        state = (bool(has_data), bool(is_current), bool(is_anchor))
        if state == getattr(self, "_chapter_state", None):
            return
        self._chapter_state = state
        self.setProperty("hasData", bool(has_data))
        self.setProperty("current", bool(is_current))
        self.setProperty("rangeAnchor", bool(is_anchor))
        self.setEnabled(bool(has_data))
        # Qt does not restyle on a property change on its own. The dimmed
        # `hasData=false` selector targets the labels through this frame, so
        # repolishing only the frame leaves every child stuck in its initial
        # muted colour even after real stage data arrives.
        self.style().unpolish(self)
        self.style().polish(self)
        for label in self.findChildren(QLabel):
            label.style().unpolish(label)
            label.style().polish(label)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.isEnabled():
            self.clicked.emit(
                self.stage_number,
                bool(event.modifiers() & Qt.ShiftModifier),
            )
            return
        super().mousePressEvent(event)


class RecordingsTab:
    """The Recordings tab: an object with explicit dependencies.

    Constructed once by `gui_layout._build_recordings_view`, which is its
    composition root and the only place its six collaborators are named.

    Step 19 was meant to convert this and deliberately deferred it to step 21,
    because the deferral's reason *was* step 21's subject: this tab's metadata
    refresh wrote the Compare Runs tab's list signature and called its repaint,
    and the shared index belonged to neither tab. That index has an owner now
    (`app.vod_library.VodLibrary`, step 21b), so this tab can take an honest
    constructor -- it holds no reference to the Compare Runs tab and never did
    anything to it that the library's `subscribe` does not now do for it.

    `window`, `vod_recorder` and `is_active` are **suppliers**, for the reason
    `LiveStatsTab` records: the app layer rebinds what they resolve to.
    `player_stats_vod_recorder` is reassigned per recording, and `is_active`
    asks a tab-bar question whose answer changes on every switch. A component
    holding the value would go stale exactly where the mixin reading `self` did
    not.

    `is_active` is a supplier and not a method here on purpose: the tab-switch
    router (`gui_layout.on_right_tab_changed`, `_refresh_right_tab_after_switch`,
    `_refresh_vods_list_if_visible`) is **step 26's** and must not be assigned
    to a tab by this step. The tab asks the question; it does not own the router
    that answers it.
    """

    def __init__(
        self,
        *,
        tabview,
        vod_library,
        window: Callable[[], object],
        vod_recorder: Callable[[], object],
        is_active: Callable[[], bool],
        log: Callable[..., None],
        schedule: Callable[[Callable[[], None]], None] | None = None,
        snapshot_throttle: UiUpdateThrottle | None = None,
        timeline_series_slots: TimelineSeriesSlots | None = None,
        active_recording_feed=None,
    ) -> None:
        self._tabview = tabview
        self._library = vod_library
        self._window = window
        self._vod_recorder = vod_recorder
        self._is_active = is_active
        self._log = log
        self._schedule = schedule
        self._disposed = False
        self._active_feed = active_recording_feed
        self._feed_token = None

        # Selection state. Nine names on `MegabonkApp` until step 21c; measured
        # to have zero production readers outside this module, which is what
        # let them move wholesale rather than stay as app surface.
        self._loaded_vod = None
        self._snapshot_index = None
        # What the slider has asked for, which runs ahead of `_snapshot_index`
        # while a throttled frame is queued. See `on_scrub_index_changed`.
        self._requested_snapshot_index = None
        # Slider-drag rate limiting; injectable so a test can drive the
        # coalescing with a fake clock instead of a real event loop.
        self._uses_default_snapshot_throttle = snapshot_throttle is None
        self._snapshot_throttle = snapshot_throttle or UiUpdateThrottle()
        self._timeline_series_slots = timeline_series_slots or TimelineSeriesSlots()
        self._compare_start_index = None
        self._stage_range_anchor_index = None
        self._stage_range_anchor_number = None
        # Seed the drawer state before the staged page starts. On the first
        # switch the router can then promote a closed drawer to a guided open
        # while the loading card is still visible; the final build replays the
        # newest state instead of overwriting it with an older config read.
        self._chooser_expanded = bool(recording_library_open())
        self._guided_selection_active = False
        self._body_splitter = None
        # The drawer's width, remembered across opens and across launches. The
        # saved value is clamped on the way in: config.json is hand-editable,
        # and a 4000px library would leave no detail column to read.
        self._library_width = min(
            RECORDINGS_LIST_MAX_WIDTH + 40,
            max(RECORDINGS_LIST_MIN_WIDTH, recording_library_width() or RECORDINGS_LIST_MAX_WIDTH),
        )
        # Half a second, not the render throttle's 33ms: this one guards a
        # config.json write, and a drag that saves 30 times a second is a disk
        # write per frame for a value only the next launch reads.
        self._library_width_throttle = UiUpdateThrottle(500)
        self._list_signature = None
        self._list_refresh_pending = False
        self._list_rows_job = None
        self._list_refresh_needs_index = False
        self._load_generation = 0
        self._load_in_progress = False
        self._loading_path: Path | None = None
        self._prepared_recording = None
        self._live_auto_sync = True
        self._live_follow = True
        self._live_applied_revision: int | None = None
        self._live_pending_state = None
        self._live_prepare_request = None
        self._load_lane = LatestWinsLoader(
            schedule=lambda callback: self._marshal(callback),
            thread_name="recordings-loader",
        )

        self._rows = {}
        self._list_items_by_path = {}
        self._list_rows_by_path = {}
        self._list_longest_seconds = 0
        self._compact_rows = {}
        self._stage_summary_labels = []
        self._stage_cards = []

        # Every widget `build()` creates, named here as `None`. They were
        # `getattr(self, "vods_...", None)` reads on the mixin -- a default that
        # existed only because `object.__new__` doubles skipped `__init__` and
        # so quietly tolerated a half-built tab. Declaring them is what lets the
        # readers below be plain attribute access: an unbuilt tab now raises at
        # the right place instead of rendering into `None`.
        self._tab = None
        self._select_btn = None
        self._status_label = None
        self._title_label = None
        self._record_plaque = None
        self._name_entry = None
        self._rename_btn = None
        self._cleanup_btn = None
        self._delete_btn = None
        # The scrubber replaces four widgets: the `QSlider`, the
        # "Timeline: … | Selected: …" caption, and the two compare buttons.
        # The compare anchor is a pin on the track now, so "set" and "clear"
        # are places you point at rather than buttons you press.
        self._scrubber = None
        self._position_label = None
        self._compare_hint_label = None
        self._timeline_size_toggle = None
        self._timeline_size_mode = recording_timeline_size()
        self._legend_label = None
        self._legend_meta_label = None
        self._slot_buttons = []
        self._slots = self._timeline_series_slots.slots
        self._powerups_enabled = self._timeline_series_slots.powerups_enabled
        self._powerups_checkbox = None
        self._timeline_series_slots.subscribe(self._apply_timeline_series_slots)
        self._items_section = None
        self._chests_per_minute_label = None
        self._banishes_label = None
        self._compare_details_group = None
        self._compare_clear_button = None
        self._compare_details_summary_label = None
        self._compare_details_items = None
        self._compare_detail_rows: list[_CompareRarityRow] = []
        self._compare_detail_empty_label = None
        self._detail_tabs = None
        self._stats_expanded_toggle = None
        self._stat_cards = None
        self._chooser_group = None
        self._list_frame = None
        self._search_entry = None
        self._sort_combo = None
        self._cap_checkboxes: dict = {}
        self._library_summary_label = None
        self._min_snapshots_spin = None
        self._chests_card_values = None
        self._loot_rarity_card_values = None
        self._live_auto_sync_checkbox = None
        self._live_sync_button = None
        self._detail_loading_spinner = None
        if self._active_feed is not None:
            self._feed_token = self._active_feed.subscribe(
                self._on_active_recording_state,
                lambda callback: self._marshal(callback),
                coalesce_powerups=True,
            )

    def refresh_vods_list(self, *, refresh_index: bool = True):
        if self._tab is None:
            return
        if self._tab is not None and not self._tab.is_built:
            self._list_refresh_pending = True
            return
        if self._list_rows_job is None:
            self._list_rows_job = RecordingRowsJob(self._tab)
        if self._list_rows_job._steps is not None:
            self._list_signature = None
        self._list_refresh_needs_index |= refresh_index

        def steps():
            needs_index = self._list_refresh_needs_index
            self._list_refresh_needs_index = False
            yield from self._refresh_vods_list_steps(
                refresh_index=needs_index, batch_size=2
            )

        self._list_rows_job.request(steps())

    def _refresh_vods_list_steps(self, *, refresh_index: bool = True, batch_size: int = 0):
        if self._disposed:
            return
        if self._list_frame is None:
            return
        if (
            self._is_active()
            and self._live_auto_sync
            and self._live_pending_state is not None
        ):
            pending = self._live_pending_state
            self._live_pending_state = None
            self._submit_live_state(pending)

        vods = list(self._library.index)
        active_state = getattr(self._library, "active_state", None)
        sort_mode = self._recordings_sort_mode()
        live_recording = active_state is not None and active_state.status == RECORDING
        # Only live metadata ticks may bypass reconciliation; a new sort
        # mode or terminal recording state must apply the requested order.
        if (
            not refresh_index
            and live_recording
            and self._list_signature is not None
            and self._list_signature[0] == sort_mode
        ):
            self._list_longest_seconds = max(
                self._list_longest_seconds,
                int(active_state.metadata.duration_seconds or 0),
            )
            widget = self._list_rows_by_path.get(str(active_state.metadata.path))
            if widget is not None:
                widget.set_metadata(
                    active_state.metadata,
                    longest_seconds=self._list_longest_seconds,
                    live=active_state.status == RECORDING,
                )
                return
        selected_path = self._loaded_vod.metadata.path if self._loaded_vod is not None else None
        # Search only hides existing rows. Sort order and membership describe
        # the widget tree; metadata changes are applied to those rows in place.
        if refresh_index:
            self._library.ensure_refresh()

        # The footer describes the *library*, so it is written from the full
        # index and not from the filtered view: "28 recordings" must not become
        # "3 recordings" because a search box has three letters in it.
        if refresh_index or self._list_signature is None:
            self._refresh_library_footer(vods)

        matches = sort_recordings(vods, sort_mode)
        existing_paths = tuple(
            str(self._list_frame.item(row).data(Qt.UserRole) or "")
            for row in range(self._list_frame.count())
            if self._list_frame.item(row).data(Qt.UserRole)
        )
        match_by_path = {str(vod.path): vod for vod in matches}
        if (
            live_recording
            and set(existing_paths) == set(match_by_path)
            and self._list_signature is not None
            and self._list_signature[0] == sort_mode
        ):
            matches = [match_by_path[path] for path in existing_paths]
        signature = (sort_mode, tuple(str(vod.path) for vod in matches))
        longest_seconds = max((vod.duration_seconds for vod in vods), default=0)
        self._list_longest_seconds = longest_seconds

        if self._list_signature == signature:
            for row_index, vod in enumerate(matches):
                path_key = str(vod.path)
                widget = self._list_rows_by_path.get(path_key)
                if widget is not None:
                    widget.set_metadata(
                        vod,
                        longest_seconds=longest_seconds,
                        live=self._is_live_path(vod.path),
                    )
                if batch_size and (row_index + 1) % batch_size == 0:
                    yield None
            selected_path = self._loaded_vod.metadata.path if self._loaded_vod is not None else None
            if selected_path is not None:
                item = self._list_items_by_path.get(str(selected_path))
                if item is not None and self._list_frame.currentItem() is not item:
                    self._list_frame.blockSignals(True)
                    self._list_frame.setCurrentItem(item)
                    self._list_frame.blockSignals(False)
            self._filter_recordings_list()
            return

        yield from sync_recording_rows(
            self._list_frame, matches, self._list_items_by_path,
            self._list_rows_by_path, longest_seconds=longest_seconds,
            is_live=self._is_live_path, batch_size=batch_size,
            item_filter=lambda item, vod: item.setHidden(bool(
                (query := _read_text(self._search_entry).strip().casefold())
                and query not in vod.name.casefold()
            )) if self._search_entry else None,
        )
        selected_path = self._loaded_vod.metadata.path if self._loaded_vod is not None else None
        item = self._list_items_by_path.get(str(selected_path))
        if item is not None:
            blocked = self._list_frame.blockSignals(True)
            self._list_frame.setCurrentItem(item)
            self._list_frame.blockSignals(blocked)
        self._list_signature = signature
        self._filter_recordings_list()

    def _filter_recordings_list(self) -> None:
        if self._list_frame is None:
            return
        query = _read_text(self._search_entry).strip().casefold() if self._search_entry else ""
        visible = 0
        for key, item in self._list_items_by_path.items():
            name = self._list_rows_by_path[key].metadata.name
            hidden = bool(query and query not in name.casefold())
            if item.isHidden() != hidden:
                item.setHidden(hidden)
            visible += not hidden
        # The disabled placeholder has no path and never participates in search.
        placeholder = next(
            (self._list_frame.item(row)
             for row in range(self._list_frame.count())
             if not self._list_frame.item(row).data(Qt.UserRole)),
            None,
        )
        if not visible:
            if placeholder is None:
                placeholder = QListWidgetItem()
                placeholder.setFlags(Qt.NoItemFlags)
                self._list_frame.addItem(placeholder)
            l10n.display(placeholder, 'setText', l10n.tr('No recordings match this search') if query else l10n.tr('No saved recordings'))
        elif placeholder is not None:
            self._list_frame.takeItem(self._list_frame.row(placeholder))

    def _refresh_library_footer(self, vods) -> None:
        """Refresh the library totals and availability of its cleanup action."""
        _set_text(self._library_summary_label, l10n.tr('{p0} recordings  ·  {p1}', p0=len(vods), p1=_format_bytes(library_size_bytes(vods))))
        if self._cleanup_btn is not None:
            l10n.display(self._cleanup_btn, 'setText', l10n.tr('Recording cleanup'))
            self._cleanup_btn.setEnabled(bool(vods))
        self._refresh_recordings_chooser()

    def on_minimum_snapshot_count_changed(self, value: int) -> None:
        """Persist the threshold the recorder applies when a run ends.

        The cleanup dialog starts from the same value, but can change it for
        that one operation and owns the preview of what the choice will remove.
        """
        self._save_recording_preference(
            "minimum snapshot count",
            lambda: set_minimum_snapshot_count(
                int(value),
                on_error=lambda error: self._log(
                    f"Could not save minimum snapshot count: {error}", tag="warning"
                ),
            ),
        )

    def _recordings_sort_mode(self) -> str:
        """The combo's order, or the saved one before the combo exists."""
        combo = self._sort_combo
        if combo is None:
            return recording_sort_mode()
        return normalize_recording_sort_mode(combo.currentData())

    def on_recordings_search_changed(self, _text: str = "") -> None:
        self._filter_recordings_list()

    def on_recordings_sort_changed(self, _index: int = 0) -> None:
        self._save_recording_preference(
            "recording sort order",
            lambda: set_recording_sort_mode(self._recordings_sort_mode()),
        )
        self.refresh_vods_list(refresh_index=False)

    def _on_timeline_size_changed(self, mode: str) -> None:
        mode = normalize_timeline_size(mode)
        if mode == self._timeline_size_mode:
            return
        self._timeline_size_mode = mode
        if self._scrubber is not None:
            self._scrubber.set_timeline_size(mode)
        if self._timeline_size_toggle is not None:
            self._timeline_size_toggle.set_active(mode)
        self._save_recording_preference(
            "recording timeline size", lambda: set_recording_timeline_size(mode)
        )

    def _save_recording_preference(self, label: str, writer) -> bool:
        """Keep config I/O failures inside their Qt signal/timer boundary."""
        try:
            result = writer()
        except Exception as exc:
            self._log(
                f"Could not save {label}: {exc}",
                tag="warning",
            )
            return False
        if getattr(result, "success", True) is False:
            reason = str(getattr(result, "reason", "") or "unknown error")
            self._log(
                f"Could not save {label}: {reason}",
                tag="warning",
            )
            return False
        return True
    def invalidate_vods_list(self) -> None:
        """Drop the painted-list signature. `VodLibrary`'s invalidate hook."""
        if self._disposed:
            return
        self._list_signature = None
    def on_vod_metadata_refresh_failed(self, error: BaseException) -> None:
        """`VodLibrary`'s failure hook -- the status line stays this tab's.

        The Compare Runs tab registers no failure listener, which is not an
        omission: the callback this replaced only ever wrote *this* status
        label on a failed refresh.
        """
        _set_text(self._status_label, l10n.tr('Could not refresh recordings: {p0}', p0=error))
    def toggle_recordings_chooser(self):
        next_expanded = not bool(self._chooser_expanded)
        self.set_recordings_chooser_expanded(next_expanded, guided=False)
    def ensure_recordings_chooser_for_empty_selection(self) -> None:
        if not self._is_active():
            return
        if self._loaded_vod is not None:
            return
        if bool(self._chooser_expanded):
            return
        self.set_recordings_chooser_expanded(True, guided=True, remember=False)
    def set_recordings_chooser_expanded(
        self, expanded: bool, *, guided: bool, remember: bool = True
    ) -> None:
        """Open or close the library drawer.

        ``remember`` is what separates the user's choice from the app's own
        housekeeping, and only the first is worth persisting. Three callers
        pass ``False``: the build-time restore (it is replaying what was
        already saved), the guided open when nothing is selected, and the
        auto-close that follows a guided pick. Persisting a guided open is how
        merely *visiting* the tab with no recording loaded would teach the app
        to open the drawer on every launch from then on.
        """
        expanded = bool(expanded)
        if not expanded:
            # Read the width back *before* the drawer goes away: a hidden
            # splitter child reports 0, and 0 is what the next open would then
            # restore.
            self._remember_library_width()
        self._chooser_expanded = expanded
        self._guided_selection_active = bool(expanded and guided)
        self._refresh_recordings_chooser()
        if expanded:
            self._apply_library_width()
        if remember:
            self._save_recording_preference(
                "recordings library state",
                lambda: set_recording_library_open(expanded),
            )
    def _refresh_recordings_chooser(self) -> None:
        expanded = bool(self._chooser_expanded)
        chooser = self._chooser_group
        button = self._select_btn
        if chooser is not None:
            chooser.setVisible(expanded)
        if button is not None:
            count = len(getattr(self._library, "index", ()) or ())
            # The chevron points where the drawer will go, the way the left
            # rail's does. The word "Recordings" moved to the tooltip: it cost
            # ~80px in the row that carries the recording's own name, and the
            # count is the part that is worth space when the drawer is shut.
            chevron = (
                LIBRARY_TOGGLE_OPEN_CHEVRON if expanded else LIBRARY_TOGGLE_CLOSED_CHEVRON
            )
            l10n.display(button, 'setText', f'{chevron}  {count}')
            button.setChecked(expanded)
            l10n.display(button, 'setToolTip', l10n.tr('Hide recordings library ({p0})', p0=count) if expanded else l10n.tr('Recordings library ({p0})', p0=count))

    # -- drawer width -------------------------------------------------------
    #
    # Split from the open/closed state on purpose: how wide the user dragged
    # the library is worth remembering whether or not it is open right now.

    def _library_width_bounds(self) -> tuple[int, int]:
        return RECORDINGS_LIST_MIN_WIDTH, RECORDINGS_LIST_MAX_WIDTH + 40

    def _remember_library_width(self) -> None:
        """Record the drawer's current width, if it is showing one."""
        splitter = self._body_splitter
        chooser = self._chooser_group
        if splitter is None or chooser is None or not chooser.isVisible():
            return
        sizes = splitter.sizes()
        if not sizes or sizes[0] <= 0:
            return
        low, high = self._library_width_bounds()
        self._library_width = max(low, min(high, int(sizes[0])))

    def _apply_library_width(self) -> None:
        """Give the drawer its remembered width, leaving the rest to the detail."""
        splitter = self._body_splitter
        if splitter is None:
            return
        sizes = splitter.sizes()
        if len(sizes) < 2:
            return
        low, high = self._library_width_bounds()
        width = max(low, min(high, int(self._library_width)))
        total = sum(sizes)
        if total <= width:
            # Nothing has been laid out yet (build time), so there is no total
            # to split. Qt will honour the size hints, and the first real
            # resize applies this.
            return
        splitter.setSizes([width, total - width])

    def _on_library_width_dragged(self) -> None:
        """The user moved the handle. Remember it, and persist it, coalesced.

        Persisting straight from `splitterMoved` would write config.json once
        per pixel of mouse travel.
        """
        self._remember_library_width()
        self._library_width_throttle.request(
            lambda: self._save_recording_preference(
                "recordings library width",
                lambda: set_recording_library_width(int(self._library_width)),
            )
        )
    def _on_vod_selection_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None):
        if current is None:
            return
        path_str = current.data(Qt.UserRole)
        if path_str:
            self.load_selected_vod(path_str)
    def _set_vod_loading_state(self, loading: bool) -> None:
        splitter_sizes = (
            self._body_splitter.sizes()
            if self._body_splitter is not None and self._chooser_expanded
            else None
        )
        self._load_in_progress = bool(loading)
        if self._detail_loading_spinner is not None:
            self._detail_loading_spinner.setVisible(bool(loading))
            self._select_btn.update()
        has_recording = not loading and self._loaded_vod is not None
        has_snapshots = bool(has_recording and self._loaded_vod.snapshots)
        active = bool(
            has_recording
            and self._is_active_path(self._loaded_vod.metadata.path)
        )
        for widget, enabled in (
            (self._name_entry, has_recording and not active),
            (self._rename_btn, has_recording and not active),
            (self._delete_btn, has_recording and not active),
            (self._scrubber, has_snapshots),
        ):
            if widget is not None:
                widget.setEnabled(enabled)
        if not has_recording:
            # A rename in flight when the recording underneath it changes would
            # otherwise commit the old name onto the new run.
            self._set_renaming(False)
        for button in self._slot_buttons:
            button.setEnabled(has_snapshots)
        self._refresh_vod_compare_controls()
        if splitter_sizes is not None:
            # Qt remembers the requested library width even when the detail's
            # minimum currently squeezes it smaller. Clearing the compare hint
            # on load releases that constraint and otherwise expands the list.
            # Preserve the actual split across the loading-state transition.
            self._body_splitter.setSizes(splitter_sizes)
    def load_selected_vod(self, path):
        if self._loaded_vod is None and not self._load_in_progress:
            # The first pick must settle the empty-selection drawer even when
            # it was already open from a saved preference.
            self._guided_selection_active = self._chooser_expanded
        self._live_prepare_request = None
        path = Path(path)
        state = self._library.state_for(path)
        self._loaded_vod = None
        self._prepared_recording = None
        self._loading_path = path.resolve()
        self._snapshot_index = None
        # A queued frame describes the recording being replaced.
        self._snapshot_throttle.cancel()
        self._requested_snapshot_index = None
        self._compare_start_index = None
        self._stage_range_anchor_index = None
        self._stage_range_anchor_number = None
        self._set_vod_loading_state(True)
        _set_text(self._status_label, l10n.tr('Reading recording…'))
        is_live = bool(state is not None and state.status == RECORDING)
        self._live_auto_sync = is_live
        self._live_follow = is_live
        self._live_applied_revision = None
        self._live_pending_state = None
        self._refresh_live_controls()

        def finish(prepared, error) -> None:
            if error is not None:
                self._clear_loaded_vod_selection()
                _set_text(self._status_label, l10n.tr('Could not load recording: {p0}', p0=error))
                self._set_vod_loading_state(False)
                return
            if prepared is None:
                return
            if (
                callable(self._schedule)
                and Path(prepared.vod.metadata.path).resolve() != self._loading_path
            ):
                return
            self._prepared_recording = prepared
            self._loaded_vod = prepared.vod
            self._snapshot_index = (
                len(prepared.vod.snapshots) - 1
                if is_live and prepared.vod.snapshots
                else (0 if prepared.vod.snapshots else None)
            )
            self._requested_snapshot_index = self._snapshot_index
            self._live_applied_revision = prepared.revision
            self._compare_start_index = None
            self._stage_range_anchor_index = None
            self._stage_range_anchor_number = None
            self._close_guided_recordings_chooser()
            _clear_text_input(self._name_entry)
            _set_text_input(self._name_entry, prepared.vod.metadata.name)
            self.refresh_loaded_vod_ui(prepared=prepared)
            self._set_vod_loading_state(False)
            self._refresh_live_controls()
            if state is not None and state.status == FINALIZE_FAILED:
                _set_text(
                    self._status_label,
                    "Finalization failed · data preserved in memory"
                    + (f" · {state.detail}" if state.detail else ""),
                )
            self.refresh_vods_list(refresh_index=False)
            if self._record_plaque is not None:
                self._record_plaque.layout().activate()

        series_keys = self._recording_model_keys()
        cap_keys = checked_timeline_caps(self._cap_checkboxes)

        def progress(update) -> None:
            phase = str(update.get("phase") or "Loading recording")
            fraction = update.get("fraction")
            suffix = "" if fraction is None else f" · {round(float(fraction) * 100)}%"
            _set_text(self._status_label, f"{phase}{suffix}")

        def load(request_path, cancel_event, publish_progress):
            current = self._library.state_for(request_path)
            if current is not None and current.status in {
                RECORDING,
                FINALIZED,
                FINALIZE_FAILED,
            }:
                return prepare_loaded_recording(
                    current.loaded_vod,
                    series_keys=series_keys,
                    cap_keys=cap_keys,
                    revision=current.revision,
                    cancelled=cancel_event.is_set,
                    progress=publish_progress,
                )
            return load_and_prepare_recording(
                request_path,
                series_keys=series_keys,
                cap_keys=cap_keys,
                cancelled=cancel_event.is_set,
                progress=publish_progress,
                load_recording=getattr(self._library, "load_recording", None),
            )

        if callable(self._schedule):
            self._load_lane.submit(
                path,
                load=load,
                complete=finish,
                progress=progress,
                cancellable=True,
            )
        else:
            try:
                if state is not None:
                    finish(
                        prepare_loaded_recording(
                            state.loaded_vod,
                            series_keys=series_keys,
                            cap_keys=cap_keys,
                            revision=state.revision,
                        ),
                        None,
                    )
                else:
                    finish(
                        prepare_loaded_recording(
                            load_vod(path), series_keys=series_keys, cap_keys=cap_keys
                        ),
                        None,
                    )
            except Exception as exc:
                finish(None, exc)

    def _close_guided_recordings_chooser(self) -> None:
        if not (self._chooser_expanded and self._guided_selection_active):
            return
        # Settle the splitter before installing the new heading, including
        # when a live update finishes the first load.
        self.set_recordings_chooser_expanded(False, guided=False, remember=False)
        if self._body_splitter is not None:
            self._body_splitter.refresh()
            detail = self._body_splitter.widget(1)
            detail.layout().activate()

    def _marshal(self, callback) -> None:
        schedule = self._schedule
        if callable(schedule):
            schedule(callback)
        else:
            callback()

    def _recording_model_keys(self) -> tuple[str, ...]:
        series = tuple(key for slot in self._timeline_series_slots.render_slots for key in slot)
        caps = checked_timeline_caps(self._cap_checkboxes)
        return tuple(dict.fromkeys(series + caps))

    def _on_active_recording_state(self, state) -> None:
        if self._disposed:
            return
        path = state.path.resolve()
        current_path = (
            Path(self._loaded_vod.metadata.path).resolve()
            if self._loaded_vod is not None
            else self._loading_path
        )
        if current_path != path:
            return
        if state.status == DISCARDED:
            self._clear_loaded_vod_selection()
            self._loading_path = None
            self._live_pending_state = None
            self._refresh_live_controls()
            return
        self._live_pending_state = state
        self._refresh_live_controls()
        if not self._is_active():
            return
        if state.status == RECORDING and not self._live_auto_sync:
            return
        self._submit_live_state(state)

    def _submit_live_state(self, state) -> None:
        if state is None:
            return
        prepared = self._prepared_recording
        if (state.status == RECORDING and prepared is not None
                and prepared.vod.snapshots is state.snapshots
                and Path(prepared.vod.metadata.path).resolve() == state.path.resolve()
                and prepared.series_signature == self._recording_model_keys()
                and prepared.cap_signature == checked_timeline_caps(self._cap_checkboxes)):
            self._loaded_vod = state.loaded_vod
            self._prepared_recording = merge_live_powerup_revision(prepared, state)
            self._live_applied_revision = state.revision
            self._live_pending_state = None
            visible_index = (self._requested_snapshot_index if self._snapshot_throttle.has_pending
                             else self._snapshot_index)
            self._refresh_powerup_timeline(visible_index or 0)
            self._refresh_live_controls()
            return
        path = state.path.resolve()
        old_index = self._snapshot_index
        keys = self._recording_model_keys()
        cap_keys = checked_timeline_caps(self._cap_checkboxes)
        if live_preparation_matches(getattr(self, "_live_prepare_request", None), state, keys, cap_keys):
            return
        request = (state, keys, cap_keys)
        self._live_prepare_request = request

        prior_projection = prepared

        def load(_state, cancel_event, publish_progress):
            return prepare_loaded_recording(
                _state.loaded_vod,
                series_keys=keys,
                cap_keys=cap_keys,
                revision=_state.revision,
                cancelled=cancel_event.is_set,
                progress=publish_progress,
                previous=prior_projection,
            )

        def finish(prepared, error) -> None:
            if self._live_prepare_request is request:
                self._live_prepare_request = None
            if error is not None or prepared is None:
                if error is not None:
                    _set_text(self._status_label, l10n.tr('Could not sync recording: {p0}', p0=error))
                return
            newest = self._library.state_for(path)
            current_state = state
            if newest is not None and newest.revision != prepared.revision:
                if newest.status == DISCARDED or newest.snapshots is not prepared.vod.snapshots:
                    return
                prepared = merge_live_powerup_revision(prepared, newest)
                current_state = newest
            if self._loaded_vod is not None and Path(self._loaded_vod.metadata.path).resolve() != path:
                return
            self._loading_path = path
            self._prepared_recording = prepared
            self._loaded_vod = prepared.vod
            if not prepared.vod.snapshots:
                index = None
            elif self._live_follow and current_state.status == RECORDING:
                index = len(prepared.vod.snapshots) - 1
            else:
                current_index = (self._requested_snapshot_index if self._snapshot_throttle.has_pending
                                 else self._snapshot_index)
                if current_index is None:
                    current_index = old_index
                index = min(max(int(current_index or 0), 0), len(prepared.vod.snapshots) - 1)
            self._snapshot_index = index
            self._requested_snapshot_index = index
            self._live_applied_revision = prepared.revision
            self._live_pending_state = None
            self._close_guided_recordings_chooser()
            self.refresh_loaded_vod_ui(prepared=prepared)
            self._set_vod_loading_state(False)
            self._refresh_live_controls()
            if current_state.status == FINALIZE_FAILED:
                _set_text(
                    self._status_label,
                    "Finalization failed · data preserved in memory"
                    + (f" · {current_state.detail}" if current_state.detail else ""),
                )

        def progress(update) -> None:
            phase = str(update.get("phase") or "Syncing")
            _set_text(self._status_label, phase)

        if callable(self._schedule):
            self._load_lane.submit(
                state,
                load=load,
                complete=finish,
                progress=progress,
                cancellable=True,
            )
        else:
            try:
                finish(
                    prepare_loaded_recording(
                        state.loaded_vod,
                        series_keys=keys,
                        cap_keys=cap_keys,
                        revision=state.revision,
                        previous=prior_projection,
                    ),
                    None,
                )
            except Exception as exc:
                finish(None, exc)

    def _on_live_auto_sync_toggled(self, checked: bool) -> None:
        self._live_auto_sync = bool(checked)
        if self._live_auto_sync and self._live_pending_state is not None:
            self._submit_live_state(self._live_pending_state)
        self._refresh_live_controls()

    def _on_live_sync_clicked(self) -> None:
        if not self._live_auto_sync and self._live_pending_state is not None:
            self._submit_live_state(self._live_pending_state)
            return
        self._live_follow = True
        state = self._live_pending_state
        if state is None and self._loaded_vod is not None:
            state = self._library.state_for(self._loaded_vod.metadata.path)
        if state is not None and state.status == RECORDING:
            if self._live_applied_revision == state.revision and state.snapshots:
                self.display_loaded_vod_snapshot(len(state.snapshots) - 1)
            else:
                self._submit_live_state(state)
        self._refresh_live_controls()

    def _refresh_live_controls(self) -> None:
        state = None
        if self._loaded_vod is not None:
            state = self._library.state_for(self._loaded_vod.metadata.path)
        elif self._loading_path is not None:
            state = self._library.state_for(self._loading_path)
        live = bool(state is not None and state.status == RECORDING)
        if self._live_auto_sync_checkbox is not None:
            self._live_auto_sync_checkbox.blockSignals(True)
            self._live_auto_sync_checkbox.setChecked(bool(self._live_auto_sync))
            self._live_auto_sync_checkbox.setVisible(live)
            self._live_auto_sync_checkbox.blockSignals(False)
        if self._live_sync_button is None:
            return
        pending = 0
        if state is not None:
            applied_count = len(self._loaded_vod.snapshots) if self._loaded_vod is not None else 0
            pending = max(0, len(state.snapshots) - applied_count)
        visible = live and (pending > 0 or not self._live_follow)
        self._live_sync_button.setVisible(visible)
        if not self._live_auto_sync and pending:
            l10n.display(self._live_sync_button, 'setText', l10n.tr('Sync {p0}', p0=pending))
        else:
            l10n.display(self._live_sync_button, 'setText', l10n.tr('Go Live'))
        if live and self._loaded_vod is not None and not self._load_in_progress:
            metadata = self._loaded_vod.metadata
            pending_text = f" · {pending} new" if pending else ""
            _set_text(self._status_label, l10n.tr('LIVE{p0} · {p1} · {p2} snapshots · {p3}', p0=pending_text, p1=metadata.created_label, p2=len(self._loaded_vod.snapshots), p3=formatting.format_duration(metadata.duration_seconds)))
    def refresh_loaded_vod_ui(self, *, update_slider: bool = True, prepared=None):
        if self._loaded_vod is None:
            return

        snapshot_count = len(self._loaded_vod.snapshots)
        metadata = self._loaded_vod.metadata
        duration = formatting.format_duration(metadata.duration_seconds)
        _set_text(self._title_label, metadata.name)
        metadata_path = getattr(metadata, "path", None)
        live_prefix = (
            "LIVE · "
            if metadata_path is not None and self._is_live_path(metadata_path)
            else ""
        )
        _set_text(self._status_label, l10n.tr('{p0}{p1}  ·  {p2} snapshots  ·  {p3}', p0=live_prefix, p1=metadata.created_label, p2=snapshot_count, p3=duration))

        if snapshot_count:
            self._scrubber.setEnabled(True)
            if prepared is None:
                self._rebuild_scrubber_model()
                stage_rows = formatting.build_stage_summary(self._loaded_vod.snapshots)
            else:
                self._scrubber.set_slots(self._timeline_series_slots.render_slots)
                self._scrubber.set_cap_keys(checked_timeline_caps(self._cap_checkboxes))
                self._scrubber.set_model(
                    prepared.scrubber_model,
                    projection=prepared.axis_projection,
                )
                self._scrubber.set_pin(self._compare_start_index)
                stage_rows = prepared.stage_summary
            # The whole run, once. See `_render_loaded_vod_snapshot` for why
            # this is not a per-frame prefix any more.
            set_stage_summary_labels(
                self._stage_summary_labels,
                stage_rows,
            )
            if update_slider:
                self._scrubber.set_index(self._snapshot_index or 0)
            self.display_loaded_vod_snapshot(self._snapshot_index or 0)
        else:
            self._scrubber.setEnabled(False)
            self._scrubber.set_model(scrubber_model.ScrubberModel(count=0))
            _set_text(self._position_label, "--")
            for label in self._rows.values():
                _set_text(label, "--")
            for label in self._compact_rows.values():
                _set_text(label, "--")
            _set_text(self._legend_label, "--")
            _set_text(self._legend_meta_label, "")
            self._items_section.collapse()
            self._items_section.update((), items_text="--")
            set_chests_card_values(
                self._chests_card_values,
                None,
            )
            set_loot_rarity_card_values(self._loot_rarity_card_values, None, None)
            self._refresh_vod_compare_controls()
            self._refresh_vod_compare_details(None, None, index=None)
            update_banishes_section(
                getattr(self, "_banishes_view", None), self._banishes_label, ()
            )
            set_stage_summary_labels(self._stage_summary_labels, None)
            self._refresh_stage_cards()
            self._stat_cards.invalidate()
            self._stat_cards.display_weapons((), status_text="No weapon data in this recording")
            self._stat_cards.display_tomes((), status_text="No tome data in this recording")
            self._stat_cards.display_chaos_tome(
                None, status_text="No Chaos Tome data in this recording"
            )
            self._stat_cards.display_charge_shrines(
                None, status_text="No Charge Shrine data in this recording"
            )
            self._stat_cards.display_character_passive(
                None, status_text="No character passive data in this recording"
            )
            self._stat_cards.display_damage_sources(
                (), status_text="No damage source data in this recording"
            )
    def display_loaded_vod_snapshot(self, index: int):
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return
        index = min(max(index, 0), len(self._loaded_vod.snapshots) - 1)
        self._snapshot_index = index
        self._requested_snapshot_index = index
        # Keeps the playhead honest when the index was chosen by something
        # other than a drag -- loading a recording, or `set_vod_compare_start`.
        # `set_index` is a no-op when it already agrees, so a drag does not
        # bounce back through here.
        if self._scrubber is not None:
            self._scrubber.set_index(index)
        snapshot = self._loaded_vod.snapshots[index]
        # Batch the detail pane that receives the ~40 writes, without forcing
        # the timeline and the whole Recordings tab through a repaint on every
        # scrubbed frame. Items chips manage their own update batch.
        with batched_updates(self._detail_tabs):
            self._render_loaded_vod_snapshot(index, snapshot)
    def _render_loaded_vod_snapshot(self, index: int, snapshot) -> None:
        # No status-line write here any more. It restated the position pill --
        # index, capture time, in-game time -- once per drag frame, on the one
        # path `on_scrub_index_changed` coalesces to keep short.
        self._refresh_scrub_readout(index)
        for spec_group in PLAYER_STAT_GROUPS:
            for spec in spec_group:
                value_label = self._rows.get(spec.label)
                if value_label is not None:
                    stat = snapshot.stats.get(spec.label)
                    _set_text(value_label, stat.display_value if stat is not None else "--")
                compact_value_label = self._compact_rows.get(spec.label)
                if compact_value_label is not None:
                    stat = snapshot.stats.get(spec.label)
                    _set_text(
                        compact_value_label,
                        stat.display_value if stat is not None else "--",
                    )
        self._items_section.update(snapshot.items)
        self._update_recorded_chest_summary(snapshot)
        self._update_recorded_loot_rarity_summary(snapshot)
        # Stage cards describe the whole recording and are written once at
        # load; only which one is *current* depends on the playhead. They used
        # to be rebuilt from `snapshots[: index + 1]` on every frame, which
        # both made them fill in gradually as you scrubbed -- a run's stage
        # totals are not a function of where you are looking -- and put a walk
        # over the whole prefix on the drag path.
        self._refresh_stage_cards()
        if self._compare_start_index is None:
            # Compare Details is hidden without a pin. Do not resolve or walk
            # an invisible ten-second segment on every scrubbed frame.
            self._refresh_vod_compare_details(None, snapshot, index=index)
        else:
            previous_snapshot = self._resolve_vod_compare_base_snapshot(index)
            segment_snapshots = self._vod_compare_segment_snapshots(index)
            self._refresh_vod_compare_details(
                previous_snapshot,
                snapshot,
                index=index,
                segment_snapshots=segment_snapshots,
            )
        update_banishes_section(
            getattr(self, "_banishes_view", None),
            self._banishes_label,
            getattr(snapshot, "banishes", ()),
        )
        self._stat_cards.display_weapons(
            getattr(snapshot, "weapons", ()),
            recorded_effective_stats=getattr(snapshot, "effective_weapon_stats", None),
        )
        self._stat_cards.display_tomes(getattr(snapshot, "tomes", ()))
        self._stat_cards.display_chaos_tome(
            getattr(snapshot, "chaos_tome", None),
            status_text=None if getattr(snapshot, "chaos_tome", None) is not None else "No Chaos Tome data in this snapshot",
        )
        self._stat_cards.display_charge_shrines(
            getattr(snapshot, "shrines", None),
            status_text=(
                None
                if getattr(snapshot, "shrines", None) is not None
                else "No Charge Shrine data in this snapshot"
            ),
        )
        self._stat_cards.display_character_passive(
            getattr(snapshot, "character_passive", None),
            status_text=(
                None
                if getattr(snapshot, "character_passive", None) is not None
                else "No character passive data in this snapshot"
            ),
        )
        self._stat_cards.display_damage_sources(getattr(snapshot, "damage_sources", ()))
    def on_scrub_index_changed(self, value):
        """The scrubber moved the playhead. Coalesces the repaint.

        Was `on_vods_slider_changed`, and the coalescing below is unchanged:
        the scrubber emits at pointer rate exactly as the slider did, so the
        drag path still has to be a cheap caption write plus one queued frame.
        """
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return
        metadata = getattr(self._loaded_vod, "metadata", None)
        if metadata is not None and self._is_live_path(metadata.path):
            self._live_follow = False
            if self._scrubber is not None:
                self._scrubber.set_live_position(None)
            self._refresh_live_controls()
        index = min(max(int(round(float(value))), 0), len(self._loaded_vod.snapshots) - 1)
        # With nothing queued the rendered index *is* the truth, and comparing
        # against it is what keeps a programmatic `setValue` from looping back
        # into a redundant render. With a frame queued the two differ, and
        # comparing against the rendered index would let a drag that returns to
        # the last-painted snapshot exit here while the queued frame still
        # repaints one the user has scrubbed away from.
        current = (
            self._requested_snapshot_index
            if self._snapshot_throttle.has_pending
            else self._snapshot_index
        )
        if current == index:
            self._refresh_powerup_timeline(index)
            return
        self._requested_snapshot_index = index
        # Immediate and cheap, so the caption tracks the drag; the full
        # snapshot render -- stat rows, items, stage summary, four cards -- is
        # coalesced to the throttle window.
        self._refresh_scrub_readout(index)
        self._snapshot_throttle.request(
            lambda: self.display_loaded_vod_snapshot(index)
        )

    def _refresh_scrub_readout(self, index: int) -> None:
        """Position and legend, both written on every drag frame.

        Deliberately two `QLabel`s and not painting inside the scrubber: this
        runs at pointer rate, and a repaint of the whole track to change a
        number would put the curves back on the drag path that
        `on_scrub_index_changed` exists to keep clear.
        """
        _set_text(self._position_label, self._position_text(index))
        if self._legend_meta_label is None:
            # Lightweight test/adapter views own only the historical single
            # label. The real tab renders series and run metadata at opposite
            # ends of one row.
            _set_text(self._legend_label, self._legend_text(index))
        else:
            series, meta = self._legend_parts(index)
            _set_text(self._legend_label, series)
            _set_text(self._legend_meta_label, meta)
        self._refresh_compare_hint(index)
        self._refresh_powerup_timeline(index)

    def _refresh_powerup_timeline(self, index: int) -> None:
        from core.powerup_history import POWERUPS_SERIES
        from projections.powerup_history import PowerupProjection
        row = getattr(self, "_powerup_row", None)
        if row is None:
            return
        enabled = self._powerups_enabled
        row.setVisible(enabled and self._loaded_vod is not None)
        vod = self._loaded_vod
        if vod is None or not vod.snapshots:
            if self._scrubber is not None:
                self._scrubber.set_powerups(None)
            return
        prepared = self._prepared_recording
        projection = prepared.powerups if prepared is not None else PowerupProjection(vod.powerup_history)
        if projection is None:
            projection = PowerupProjection(vod.powerup_history)
        snapshot = vod.snapshots[min(max(index, 0), len(vod.snapshots) - 1)]
        capture = snapshot.captured_at
        axis = formatting._snapshot_compare_time(snapshot) or 0.0
        live_tail = (enabled and self._live_follow and self._compare_start_index is None
                     and self._is_live_path(vod.metadata.path)
                     and index == len(vod.snapshots) - 1 and bool(projection.observations))
        if live_tail:
            capture, axis = projection.latest_capture, projection.latest_axis
            _set_text(self._position_label, l10n.tr('{p0} / {p1} · LIVE {p2}', p0=index + 1, p1=len(vod.snapshots), p2=formatting.format_elapsed_time(axis)))
            _set_text(self._compare_hint_label,
                      '<b style="color:#38BDF8;">A</b> '
                      f'<span style="color:#8A94A3;">{formatting.format_elapsed_time(axis)}</span>')
        pin = self._compare_start_index
        other = vod.snapshots[pin] if pin is not None and 0 <= pin < len(vod.snapshots) else None
        if enabled:
            row.set_state(projection, capture, other.captured_at if other is not None else None,
                          axis_a=axis, axis_b=formatting._snapshot_compare_time(other) if other is not None else None)
        if self._scrubber is not None:
            self._scrubber.set_powerups(projection)
            # The fast tail extends the same time axis without adding a stat snapshot.
            if prepared is not None:
                duration = max(prepared.axis_projection.duration, projection.latest_axis if enabled else 0.0)
                # Most playhead moves do not change the axis. Reuse the
                # background-prepared projection instead of rescanning the run.
                axis_projection = prepared.axis_projection
                if duration != axis_projection.duration:
                    axis_projection = axis_projection.with_duration(duration)
                self._scrubber.set_projection(axis_projection)
                self._scrubber.set_live_position(axis / max(duration, 1.0) if live_tail else None)

    def _position_text(self, index: int) -> str:
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return "--"
        snapshots = self._loaded_vod.snapshots
        index = min(max(int(index), 0), len(snapshots) - 1)
        snapshot = snapshots[index]
        return f"{index + 1} / {len(snapshots)}  ·  {snapshot.time_label}"

    def _legend_parts(self, index: int) -> tuple[str, str]:
        """The series values at the playhead, plus what is not a series.

        This *is* the run-summary readout: Kills and Items are already slots,
        so giving them a second home in a KPI row would be two places to keep
        agreeing about one number.
        """
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return "--", ""
        snapshots = self._loaded_vod.snapshots
        index = min(max(int(index), 0), len(snapshots) - 1)
        # The series half needs the scrubber's model; the tail below does not,
        # and deliberately: the tail is what the deleted "Run Summary" card
        # showed, and a run-level number must not vanish because the track has
        # not been built yet.
        model = self._scrubber.model if self._scrubber is not None else None
        series_keys = self._scrubber.series_keys if self._scrubber is not None else ()
        snapshot = snapshots[index]
        game_time = getattr(snapshot, "game_time_seconds", None)
        game = "--" if game_time is None else formatting.format_elapsed_time(game_time)
        # Time is the coordinate for every value that follows, so it leads the
        # footer instead of living in the detached position pill above it.
        parts: list[str] = [
            '<span style="color:#8A94A3;">Game</span> '
            f'<b style="color:#EDF1F5;">{game}</b>'
        ]
        if model is not None and model.count > 0:
            for key in series_keys:
                series = model.series(key)
                if series is None or not series.available:
                    continue
                parts.append(
                    f'<span style="color:{series.color};">&#9679;</span> '
                    f'<span style="color:#8A94A3;">{abbreviate_stat_label(series.label)}</span> '
                    f'<b style="color:#EDF1F5;">{self._series_display(key, snapshots[index])}</b>'
                )
        # What is not a series, in muted text. Mob Kills joins them only when
        # no slot is plotting it: the "Run Summary" card this readout replaced
        # always showed it, and clearing the Kills slot must not take a
        # run-level number off the screen with it -- but showing it twice while
        # the slot is filled is the duplication the card was deleted for.
        tail_parts = [
            formatting.format_player_level(getattr(snapshot, "player_level", None)),
            formatting.format_kps_averages(
                getattr(snapshot, "minute_avg_kps_at_capture", None),
                getattr(snapshot, "five_minute_avg_kps_at_capture", None),
            ),
            formatting.format_chests_per_minute_short(
                formatting.resolve_snapshot_chests_per_minute(snapshot)
            ),
        ]
        if scrubber_model.KILLS_SERIES not in series_keys:
            tail_parts.insert(
                0,
                formatting.format_mob_kills(
                    getattr(snapshot, "mob_kills", None),
                    getattr(snapshot, "kps_at_capture", None),
                ),
            )
        tail = f'<span style="color:#5C6675;">{" · ".join(tail_parts)}</span>'
        return "&nbsp;&nbsp;&nbsp;".join(parts), tail

    def _legend_text(self, index: int) -> str:
        """Combined fallback for views that have only one legend label."""
        series, meta = self._legend_parts(index)
        return "&nbsp;&nbsp;&nbsp;".join(part for part in (series, meta) if part)

    @staticmethod
    def _series_display(key: str, snapshot) -> str:
        """A series' value as the rest of the app already spells it.

        Stats quote their own `display_value` rather than being re-formatted
        here: the stat knows whether it is a multiplier, a percentage or a
        plain number, and a second formatter would disagree with the stat grid
        eight rows below.
        """
        if key == scrubber_model.KILLS_SERIES:
            kills = getattr(snapshot, "mob_kills", None)
            return "--" if kills is None else formatting.format_count(kills)
        if key == scrubber_model.ITEMS_SERIES:
            return formatting.format_count(
                sum(item_counts(getattr(snapshot, "items", ())).values())
            )
        stat = (snapshot.stats or {}).get(key) if isinstance(snapshot.stats, dict) else None
        return str(getattr(stat, "display_value", "--") or "--")
    def on_scrub_pin_changed(self, index) -> None:
        """The scrubber's pin moved, or was cleared.

        The two compare buttons collapsed into this: *Set Compare Start* could
        only ever anchor at the playhead, so it was a button for a position the
        user already had a pointer on.
        """
        if index is None:
            self.clear_vod_compare_start()
        else:
            self.set_vod_compare_start(index)

    def set_vod_compare_start(self, index: int | None = None):
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return
        path = getattr(getattr(self._loaded_vod, "metadata", None), "path", None)
        if path is not None and self._is_live_path(path):
            self._live_follow = False
            self._refresh_live_controls()
        if index is None:
            index = self._snapshot_index
        if index is None:
            index = 0
        self._compare_start_index = min(max(int(index), 0), len(self._loaded_vod.snapshots) - 1)
        if self._scrubber is not None:
            self._scrubber.set_pin(self._compare_start_index)
        self.display_loaded_vod_snapshot(self._snapshot_index or 0)
    def clear_vod_compare_start(self):
        self._compare_start_index = None
        if self._scrubber is not None:
            self._scrubber.set_pin(None)
        if self._loaded_vod is not None and self._loaded_vod.snapshots:
            self.display_loaded_vod_snapshot(self._snapshot_index or 0)
        else:
            self._refresh_vod_compare_controls()
            self._refresh_vod_compare_details(None, None, index=None)
    def _resolve_vod_compare_base_snapshot(self, index: int):
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return None
        compare_index = self._compare_start_index
        if compare_index is not None:
            compare_index = min(max(int(compare_index), 0), len(self._loaded_vod.snapshots) - 1)
            return self._loaded_vod.snapshots[compare_index]
        if index <= 0:
            return None
        return self._loaded_vod.snapshots[index - 1]
    def _vod_compare_segment_snapshots(self, index: int) -> tuple[object, ...]:
        if self._loaded_vod is None or not self._loaded_vod.snapshots:
            return ()
        compare_index = self._compare_start_index
        if compare_index is None:
            start_index = max(0, index - 1)
        else:
            start_index = min(max(int(compare_index), 0), len(self._loaded_vod.snapshots) - 1)
        end_index = min(max(int(index), 0), len(self._loaded_vod.snapshots) - 1)
        if start_index > end_index:
            start_index, end_index = end_index, start_index
        return tuple(self._loaded_vod.snapshots[start_index : end_index + 1])
    def _refresh_vod_compare_controls(self) -> None:
        has_snapshots = bool(
            not self._load_in_progress
            and self._loaded_vod is not None
            and self._loaded_vod.snapshots
        )
        del has_snapshots
        self._refresh_compare_hint()
    def _refresh_vod_compare_details(self, base_snapshot, snapshot, *, index: int | None, segment_snapshots=()) -> None:
        self._refresh_vod_compare_controls()
        # Shown exactly when there is an anchor to compare against. There is no
        # separate expanded flag any more: it could only ever be true when a
        # pin was set, so it was a second name for the same fact.
        pinned = self._compare_start_index is not None
        group = self._compare_details_group
        if group is not None:
            group.setVisible(pinned and base_snapshot is not None and snapshot is not None)
        if not pinned:
            return
        if base_snapshot is None or snapshot is None:
            _set_text(self._compare_details_summary_label, "--")
            self._render_compare_detail_rows(())
            return

        item_changes = formatting.summarize_item_segment_changes(
            segment_snapshots or (base_snapshot, snapshot)
        )
        _set_text(
            self._compare_details_summary_label,
            formatting.format_segment_headline(
                base_snapshot,
                snapshot,
                segment_snapshots=segment_snapshots,
                item_changes=item_changes,
            ),
        )
        self._render_compare_detail_rows(
            formatting.compare_detail_rarity_rows(
                base_snapshot,
                snapshot,
                segment_snapshots=segment_snapshots,
                item_changes=item_changes,
            )
        )

    def _render_compare_detail_rows(self, rows) -> None:
        """Update the gained/broken/lost rows without replacing their widgets."""
        container = self._compare_details_items
        if container is None:
            return
        rows = tuple(rows or ())
        layout = container.layout()
        container.setUpdatesEnabled(False)
        try:
            if self._compare_detail_empty_label is None:
                self._compare_detail_empty_label = l10n.localized(QLabel, l10n.tr('No item changes in this segment'))
                self._compare_detail_empty_label.setObjectName("itemChipNote")
                layout.addWidget(self._compare_detail_empty_label)
            if not rows:
                self._compare_detail_empty_label.show()
                for row_widget in self._compare_detail_rows:
                    row_widget.hide()
                return
            self._compare_detail_empty_label.hide()
            while len(self._compare_detail_rows) < len(rows):
                row_widget = _CompareRarityRow()
                self._compare_detail_rows.append(row_widget)
                layout.addWidget(row_widget)
            for row_widget, (badge_html, items_html) in zip(
                self._compare_detail_rows, rows
            ):
                row_widget.set_row(badge_html, items_html)
                row_widget.show()
            for row_widget in self._compare_detail_rows[len(rows) :]:
                row_widget.hide()
        finally:
            container.setUpdatesEnabled(True)
            container.updateGeometry()
    def rename_selected_vod(self):
        if self._loaded_vod is None or self._name_entry is None:
            return
        if self._is_active_path(self._loaded_vod.metadata.path):
            _set_text(self._status_label, l10n.tr('An active recording cannot be renamed'))
            return
        new_name = _read_text(self._name_entry).strip()
        try:
            metadata = rename_vod(self._loaded_vod.metadata.path, new_name)
            self._prepared_recording, self._loaded_vod = replace_prepared_metadata(
                self._prepared_recording,
                self._loaded_vod,
                metadata,
            )
        except Exception as exc:
            # The field stays open on failure: the name it holds is the one the
            # user typed, and closing it would throw that away to show them the
            # old heading beside the complaint.
            _set_text(self._status_label, l10n.tr('Could not rename recording: {p0}', p0=exc))
            return
        self._set_renaming(False)
        self.refresh_loaded_vod_ui(
            update_slider=False,
            prepared=self._prepared_recording,
        )
        self.refresh_vods_list()
    def _clear_loaded_vod_selection(self) -> None:
        self._live_prepare_request = None
        self._loaded_vod = None
        row = getattr(self, "_powerup_row", None)
        if row is not None:
            row.hide()
            self._scrubber.set_powerups(None)
        self._snapshot_index = None
        self._snapshot_throttle.cancel()
        self._requested_snapshot_index = None
        self._compare_start_index = None
        self._stage_range_anchor_index = None
        self._stage_range_anchor_number = None
        _clear_text_input(self._name_entry)
        self._set_renaming(False)
        _set_text(self._title_label, l10n.tr('No recording selected'))
        _set_text(self._status_label, l10n.tr('Select a recording'))
        self._scrubber.setEnabled(False)
        self._scrubber.set_pin(None)
        self._scrubber.set_model(scrubber_model.ScrubberModel(count=0))
        _set_text(self._position_label, "--")
        _set_text(self._legend_label, "--")
        _set_text(self._legend_meta_label, "")
        for label in self._rows.values():
            _set_text(label, "--")
        for label in self._compact_rows.values():
            _set_text(label, "--")
        self._items_section.collapse()
        self._items_section.update((), items_text="--")
        set_chests_card_values(
            self._chests_card_values,
            None,
        )
        set_loot_rarity_card_values(self._loot_rarity_card_values, None, None)
        self._refresh_vod_compare_controls()
        self._refresh_vod_compare_details(None, None, index=None)
        update_banishes_section(
            getattr(self, "_banishes_view", None), self._banishes_label, ()
        )
        set_stage_summary_labels(self._stage_summary_labels, None)
        self._refresh_stage_cards()
        self._stat_cards.invalidate()
        self._stat_cards.display_weapons((), status_text="Select a recording")
        self._stat_cards.display_tomes((), status_text="Select a recording")
        self._stat_cards.display_chaos_tome(None, status_text="Select a recording")
        self._stat_cards.display_charge_shrines(None, status_text="Select a recording")
        self._stat_cards.display_character_passive(
            None, status_text="Select a recording"
        )
        self._stat_cards.display_damage_sources((), status_text="Select a recording")
        self._set_vod_loading_state(False)
        # Same state the router opens the library for, reached from a different
        # direction: deleting the selected run, cleaning up, or a load that
        # failed. Without this the tab is left showing a screen of "--" with
        # the one control that could fix it collapsed behind a button.
        self.ensure_recordings_chooser_for_empty_selection()
    def cleanup_recordings_by_snapshot_count(self):
        recorder = self._vod_recorder()
        recorder_active_path = (
            getattr(recorder, "path", None)
            if recorder is not None and getattr(recorder, "is_recording", False)
            else None
        )
        protected_state = getattr(self._library, "active_state", None)
        active_path = (
            protected_state.path
            if protected_state is not None
            and protected_state.status in {RECORDING, FINALIZE_FAILED}
            else recorder_active_path
        )
        candidates = getattr(self._library, "cleanup_candidates", None)
        active_resolved = (Path(active_path).absolute()
                           if active_path is not None and not callable(candidates) else None)
        cleanup_candidates = (tuple(candidates()) if callable(candidates) else tuple(
            vod for vod in self._library.index
            if (active_resolved is None or vod.path.absolute() != active_resolved)
            and not getattr(vod, "recovered_partial", False)))
        dialog = CleanupRecordingsDialog(
            self._window(),
            default_threshold=minimum_snapshot_count(),
            recordings=cleanup_candidates,
        )
        try:
            accepted = dialog.exec() == QDialog.Accepted
            threshold = dialog.threshold
        finally:
            delete_later = getattr(dialog, "deleteLater", None)
            if callable(delete_later):
                delete_later()
        if not accepted or threshold is None:
            return

        selected_path = self._loaded_vod.metadata.path if self._loaded_vod is not None else None
        try:
            result = delete_vods_below_snapshot_count(
                threshold,
                excluded_paths={active_path} if active_path is not None else None,
                candidates=cleanup_candidates,
                is_protected=getattr(self._library, "cleanup_protected", self._is_active_path),
            )
        except Exception as exc:
            _set_text(self._status_label, l10n.tr('Could not clean recordings: {p0}', p0=exc))
            return

        if selected_path is not None and not selected_path.exists():
            self._clear_loaded_vod_selection()

        self.refresh_vods_list()
        message = l10n.tr('[*] Removed {p0} recordings with snapshot count below {p1}.', p0=result.removed, p1=threshold)
        skipped = result.skipped_active + result.skipped_locked
        if skipped:
            message += f" Skipped {skipped} active or locked recording(s)."
        self._log(message, tag="success")
    def delete_selected_vod(self):
        if self._loaded_vod is None:
            return
        if self._is_active_path(self._loaded_vod.metadata.path):
            _set_text(self._status_label, l10n.tr('An active recording cannot be deleted'))
            return
        selected = self._loaded_vod
        path = selected.metadata.path
        dialog = ConfirmDeleteRecordingDialog(self._window(), selected.metadata.name)
        try:
            dialog.exec()
            confirmed = bool(dialog.result)
        finally:
            delete_later = getattr(dialog, "deleteLater", None)
            if callable(delete_later):
                delete_later()
        if not confirmed:
            return
        # The modal dialog ran its own event loop: the run or selection
        # may have changed. Authorize the originally confirmed file again.
        if self._loaded_vod is not selected or self._is_active_path(path):
            _set_text(self._status_label, l10n.tr('An active recording cannot be deleted'))
            return
        try:
            delete_vod(path)
        except Exception as exc:
            _set_text(self._status_label, l10n.tr('Could not delete recording: {p0}', p0=exc))
            return
        self._clear_loaded_vod_selection()
        self.refresh_vods_list()
    def toggle_vod_items_expanded(self) -> None:
        self._items_section.toggle_expanded()
    def _update_recorded_chest_summary(self, snapshot) -> None:
        paid = getattr(snapshot, "paid_chests", None)
        key_procs = getattr(snapshot, "key_procs", None)
        labels = self._chests_card_values
        if labels:
            set_chests_card_values(
                labels,
                formatting.chests_card_values(
                    getattr(snapshot, "chests_opened_by_stage", None),
                    getattr(snapshot, "chests_total_by_stage", None),
                    getattr(snapshot, "chests_opened", None),
                    getattr(snapshot, "chests_total", None),
                    paid,
                    key_procs,
                    getattr(snapshot, "free_chests", None),
                    getattr(snapshot, "keys_count", None),
                    getattr(snapshot, "expected_key_procs", None),
                    False,
                    chests_per_minute=formatting.resolve_snapshot_chests_per_minute(
                        snapshot
                    ),
                ),
            )

    def _update_recorded_loot_rarity_summary(self, snapshot) -> None:
        labels = self._loot_rarity_card_values
        if not labels:
            return
        actual = getattr(snapshot, "loot_actual", None)
        expected = getattr(snapshot, "loot_expected", None)
        luck_stat = snapshot.stats.get("Luck") if isinstance(snapshot.stats, dict) else None
        set_loot_rarity_card_values(
            labels,
            getattr(luck_stat, "value", None),
            SimpleNamespace(
                available=actual is not None and expected is not None,
                actual=actual or {},
                expected=expected or {},
            ),
        )

    # -- stage chapters -----------------------------------------------------

    def _build_stage_chapters(self) -> QWidget:
        """Four stage cards, replacing the 4x4 "Stage Summary" table.

        The labels are handed to `set_stage_summary_labels` in exactly the dict
        shape the table used, so the *writer* is untouched and its tests keep
        covering it: this changes where the four values are drawn, not what
        they say.

        Each card is a jump target. The table was a readout of a run's shape;
        the same four numbers next to a scrubber are navigation, and a stage
        the eye has already picked out should be one click away.
        """
        container = QWidget()
        container.setObjectName("StageChapters")
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self._stage_cards = []
        for stage_number in range(1, 5):
            card = _StageChapterCard(stage_number)
            card.clicked.connect(self.on_stage_card_clicked)
            layout.addWidget(card, 1)
            self._stage_cards.append(card)
            self._stage_summary_labels.append(card.value_labels)
        return container

    def jump_to_stage(self, stage_number: int) -> None:
        """Move the playhead to the first snapshot of `stage_number`.

        Resolved through the scrubber's model rather than by re-walking the
        snapshots: the bands are already grouped there, and a second grouping
        here could disagree with the one drawn on the track.
        """
        band = self._stage_band(stage_number)
        if band is None:
            return
        self._stage_range_anchor_index = int(band.start)
        self._stage_range_anchor_number = int(stage_number)
        # A plain stage click starts a new range-selection gesture. Keeping an
        # older manual pin here would show Compare Details before the Shift
        # endpoint exists and make the newly highlighted anchor lie.
        self._compare_start_index = None
        self._scrubber.set_pin(None)
        self.display_loaded_vod_snapshot(band.start)
        self._refresh_stage_cards()

    def on_stage_card_clicked(
        self, stage_number: int, shift_pressed: bool = False
    ) -> None:
        """Jump normally; Shift extends the last stage click into a full range."""
        if not shift_pressed or self._stage_range_anchor_number is None:
            self.jump_to_stage(stage_number)
            return

        anchor_band = self._stage_band(self._stage_range_anchor_number)
        target_band = self._stage_band(stage_number)
        if anchor_band is None or target_band is None:
            return

        anchor_index = int(anchor_band.start)
        if int(anchor_band.stage_index) == int(target_band.stage_index):
            compare_index = int(anchor_band.end)
        elif int(anchor_band.stage_index) < int(target_band.stage_index):
            compare_index = max(anchor_index, int(target_band.start) - 1)
        else:
            compare_index = int(target_band.start)

        # Stage navigation follows the scrubber's A/B semantics: the ordinary
        # click owns the playhead (A), while Shift supplies only the pin (B).
        # The old order pinned the start and moved the playhead to the end,
        # silently restoring the pre-swap A=pin/B=playhead behaviour.
        self.display_loaded_vod_snapshot(anchor_index)
        self.set_vod_compare_start(compare_index)
        self._refresh_stage_cards()

    def _stage_band(self, stage_number: int):
        if self._scrubber is None or self._loaded_vod is None:
            return None
        for band in self._scrubber.model.stages:
            if band.stage_index is None:
                continue
            if int(band.stage_index) + 1 == int(stage_number):
                return band
        return None

    def _refresh_stage_cards(self) -> None:
        """Dim the stages this recording never reached, and light the current.

        Reads the *written* text rather than the rows: `set_stage_summary_labels`
        is the single writer, and asking it what it wrote keeps the two from
        drifting when the empty-stage projection changes.
        """
        if not self._stage_cards:
            return
        current_stage = None
        if self._scrubber is not None:
            index = self._snapshot_index or 0
            for band in self._scrubber.model.stages:
                if band.stage_index is not None and band.start <= index <= band.end:
                    current_stage = int(band.stage_index) + 1
                    break
        for card in self._stage_cards:
            has_data = _read_text(card.value_labels["time"]) not in ("--", "")
            card.set_state(
                has_data=has_data,
                is_current=card.stage_number == current_stage,
                is_anchor=card.stage_number == self._stage_range_anchor_number,
            )

    # -- scrubber -----------------------------------------------------------

    def _build_record_plaque(self) -> QWidget:
        """Which recording is open, and the two things you can do to it.

        The recording library is opened from this context row instead of
        consuming a separate full-width strip above it. Actions for the current
        recording sit beside its name, so there is one obvious place to look
        and no duplicate overflow menu.

        The status line above it is gone rather than moved. It read
        `950k | 601/713 at 02:14:38 | In-Game Time: 01:43:22`, rewritten on
        every drag frame, while the position pill and timeline footer say the
        same three numbers next to the playhead they describe. What is left
        here is what that readout does not carry: the name, and a line for how
        the recording was captured (or for what went wrong).
        """
        frame = QFrame()
        frame.setObjectName("RecordingPlaque")
        self._record_plaque = frame
        row = QHBoxLayout(frame)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        text_column = QVBoxLayout()
        text_column.setContentsMargins(0, 0, 0, 0)
        text_column.setSpacing(2)

        title_row = AdaptiveRow(spacing=6)
        # First in the row, not last. The drawer opens from the left edge of
        # the tab, and the control that opens it now sits at that edge --
        # `»  6` closed, `«  6` open, the same chevron vocabulary as the
        # Templates rail. As a full-width `Recordings (6)` pill on the far
        # right it was both ~80px wider and pointing away from what it moves.
        self._select_btn = _RecordingLibraryButton(f"{LIBRARY_TOGGLE_CLOSED_CHEVRON}  0")
        self._select_btn.setObjectName("RecordingPlaqueLibrary")
        self._select_btn.setCheckable(True)
        self._select_btn.setCursor(Qt.PointingHandCursor)
        l10n.display(self._select_btn, 'setToolTip', l10n.tr('Recordings library'))
        self._select_btn.clicked.connect(self.toggle_recordings_chooser)
        title_row.addWidget(self._select_btn)
        self._detail_loading_spinner = self._select_btn.spinner
        self._title_label = _RecordingTitleLabel("No recording selected")
        self._title_label.setObjectName("RecordingPlaqueTitle")
        title_row.addWidget(self._title_label, 1)
        # Same secondary action as Edit in Templates: a real shared icon and
        # explicit label, rather than a font glyph whose shape varies by OS.
        self._rename_btn = l10n.localized(QPushButton, l10n.tr('Rename'))
        self._rename_btn.setObjectName("RecordingPlaqueRename")
        _apply_button_icon(self._rename_btn, "media/edit_icon.svg", 18)
        l10n.display(self._rename_btn, 'setToolTip', l10n.tr('Rename this recording'))
        self._rename_btn.setCursor(Qt.PointingHandCursor)
        self._rename_btn.setEnabled(False)
        self._rename_btn.clicked.connect(self.begin_rename)
        title_row.addWidget(self._rename_btn)
        self._delete_btn = l10n.localized(QPushButton, l10n.tr('Delete'))
        self._delete_btn.setObjectName("RecordingPlaqueDelete")
        l10n.display(self._delete_btn, 'setToolTip', l10n.tr('Delete this recording'))
        self._delete_btn.setCursor(Qt.PointingHandCursor)
        self._delete_btn.setEnabled(False)
        self._delete_btn.clicked.connect(self.delete_selected_vod)
        title_row.addWidget(self._delete_btn)
        self._live_auto_sync_checkbox = l10n.localized(QCheckBox, l10n.tr('Auto-sync'))
        self._live_auto_sync_checkbox.setObjectName("RecordingLiveAutoSync")
        self._live_auto_sync_checkbox.setChecked(True)
        self._live_auto_sync_checkbox.setVisible(False)
        self._live_auto_sync_checkbox.toggled.connect(
            self._on_live_auto_sync_toggled
        )
        retain_hidden_size(self._live_auto_sync_checkbox)
        title_row.addWidget(self._live_auto_sync_checkbox)
        self._live_sync_button = StableButton(str(l10n.tr('Go Live')), (l10n.tr('Go Live'), l10n.tr('Sync {p0}', p0=99999)))
        l10n.display(self._live_sync_button, 'setText', l10n.tr('Go Live'))
        retain_hidden_size(self._live_sync_button)
        self._live_sync_button.setObjectName("RecordingGoLive")
        self._live_sync_button.setVisible(False)
        self._live_sync_button.clicked.connect(self._on_live_sync_clicked)
        title_row.addWidget(self._live_sync_button)
        self._name_entry = _NameEdit()
        self._name_entry.setObjectName("RecordingPlaqueNameEdit")
        self._name_entry.setVisible(False)
        # Capped rather than stretched: recording names are short, and a field
        # spanning the detail column would put a text box where the heading is.
        self._name_entry.setMaximumWidth(360)
        self._name_entry.returnPressed.connect(self.rename_selected_vod)
        self._name_entry.cancelled.connect(self.cancel_rename)
        title_row.addWidget(self._name_entry, 1)
        text_column.addLayout(title_row)

        self._status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        self._status_label.setObjectName("RecordingPlaqueStatus")
        self._status_label.setWordWrap(True)
        text_column.addWidget(self._status_label)
        row.addLayout(text_column, 1)
        return frame

    def _on_detail_tab_changed(self) -> None:
        """Draw what just became visible using the selected label mode."""
        self._stat_cards.flush_pending()

    def begin_rename(self) -> None:
        """Swap the heading for the field, prefilled with the current name."""
        if self._loaded_vod is None or self._name_entry is None:
            return
        if self._is_active_path(self._loaded_vod.metadata.path):
            return
        _clear_text_input(self._name_entry)
        _set_text_input(self._name_entry, self._loaded_vod.metadata.name)
        self._set_renaming(True)
        self._name_entry.setFocus()
        self._name_entry.selectAll()

    def _is_active_path(self, path) -> bool:
        predicate = getattr(self._library, "is_active_path", None)
        return bool(callable(predicate) and predicate(path))

    def _is_live_path(self, path) -> bool:
        predicate = getattr(self._library, "is_live_path", None)
        if callable(predicate):
            return bool(predicate(path))
        return self._is_active_path(path)

    def cancel_rename(self) -> None:
        self._set_renaming(False)

    def _set_renaming(self, renaming: bool) -> None:
        for widget, visible in (
            (self._name_entry, renaming),
            (self._title_label, not renaming),
            (self._rename_btn, not renaming),
            (self._delete_btn, not renaming),
        ):
            if widget is not None and hasattr(widget, "setVisible"):
                widget.setVisible(visible)

    def _build_scrubber_header(self) -> AdaptiveRow:
        """The four series slots, and the position readout they sit beside."""
        row = AdaptiveRow(spacing=6)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._slot_buttons = []
        for slot_index in range(len(self._slots)):
            button = QPushButton()
            button.setObjectName("RecordingScrubberSlot")
            button.setProperty("timelineSlot", True)
            button.setEnabled(False)
            button.setMenu(
                build_timeline_series_menu(button, slot_index, self._set_slot)
            )
            self._slot_buttons.append(button)
            row.addWidget(button)
        # Directly after the slots, on the left, because they answer the same
        # question the slots do -- what is drawn on the track. Same builder and
        # same position as Compare Runs: both timelines show the same two
        # ceilings, and a second implementation is how they stop agreeing.
        self._cap_checkboxes = build_timeline_cap_checkboxes(
            self.on_recording_caps_changed
        )
        for checkbox in self._cap_checkboxes.values():
            row.addWidget(checkbox)
        self._powerups_checkbox = build_timeline_powerups_checkbox(
            self._timeline_series_slots, self.on_recording_powerups_changed)
        row.addWidget(self._powerups_checkbox)
        row.addStretch(1)
        # Keep the selected times visible; interaction help has its own trigger.
        self._compare_hint_label = StableReadout('', 'A 99:59:59 → B 99:59:59', padding=4)
        self._compare_hint_label.setObjectName("RecordingScrubberCompareHint")
        self._compare_hint_label.setTextFormat(Qt.RichText)
        self._compare_hint_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._compare_hint_label)
        self._timeline_size_toggle = TimelineSizeToggle(self._timeline_size_mode)
        self._timeline_size_toggle.setObjectName("RecordingTimelineSizeToggle")
        self._timeline_size_toggle.activated.connect(self._on_timeline_size_changed)
        row.addWidget(self._timeline_size_toggle, 0, Qt.AlignVCenter)
        self._timeline_help_button = build_recording_timeline_help_button()
        row.addWidget(self._timeline_help_button)
        self._position_label = StableReadout(
            '--',
            ('99999 / 99999  ·  99:59:59',
             l10n.tr('{p0} / {p1} · LIVE {p2}', p0=99999, p1=99999, p2='99:59:59')),
        )
        self._position_label.setObjectName("RecordingScrubberPosition")
        self._position_label.setProperty("timelinePosition", True)
        row.addWidget(self._position_label)
        self._refresh_slot_buttons()
        self._refresh_compare_hint()
        return row

    def _refresh_compare_hint(self, index=None) -> None:
        label = self._compare_hint_label
        if label is None:
            return
        has_snapshots = bool(
            self._loaded_vod is not None and self._loaded_vod.snapshots
        )
        if not has_snapshots:
            _set_text(label, "")
            return
        anchor = self._compare_start_index
        snapshots = self._loaded_vod.snapshots
        if index is None:
            index = self._requested_snapshot_index
        if index is None:
            index = self._snapshot_index
        current = min(max(int(index or 0), 0), len(snapshots) - 1)
        point_a = (
            '<b style="color:#38BDF8;">A</b> '
            f'<span style="color:#8A94A3;">{snapshots[current].time_label}</span>'
        )
        if anchor is None:
            _set_text(label, point_a)
            return
        anchor = min(max(int(anchor), 0), len(snapshots) - 1)
        _set_text(
            label,
            point_a + ' <span style="color:#5C6675;">&rarr;</span> '
            f'<b style="color:#C084FC;">B</b> '
            f'<span style="color:#8A94A3;">{snapshots[anchor].time_label}</span>',
        )

    def _set_slot(self, slot_index: int, keys: tuple[str, ...]) -> None:
        self._save_recording_preference(
            "timeline series",
            lambda: self._timeline_series_slots.set_slot(slot_index, keys),
        )

    def _apply_timeline_series_slots(self, slots) -> None:
        slots = tuple(tuple(slot) for slot in slots)
        enabled = self._timeline_series_slots.powerups_enabled
        if slots == self._slots and enabled == self._powerups_enabled:
            return
        self._slots = slots
        self._powerups_enabled = enabled
        sync_timeline_powerups_checkbox(self._powerups_checkbox, enabled)
        self._refresh_slot_buttons()
        self._reprepare_loaded_recording()

    def on_recording_powerups_changed(self, checked) -> None:
        self._save_recording_preference("timeline powerups", lambda:
            self._timeline_series_slots.set_powerups_enabled(checked))
        sync_timeline_powerups_checkbox(self._powerups_checkbox,
                                       self._timeline_series_slots.powerups_enabled)

    def on_recording_caps_changed(self) -> None:
        keys = checked_timeline_caps(self._cap_checkboxes)
        self._save_recording_preference(
            "timeline caps", lambda: save_timeline_caps(keys)
        )
        self._reprepare_loaded_recording()

    def _reprepare_loaded_recording(self) -> None:
        self._live_prepare_request = None
        vod = self._loaded_vod
        if vod is None:
            return
        index = self._snapshot_index
        keys = self._recording_model_keys()
        cap_keys = checked_timeline_caps(self._cap_checkboxes)

        def load(_vod, cancel_event, publish_progress):
            return prepare_loaded_recording(
                _vod,
                series_keys=keys,
                cap_keys=cap_keys,
                revision=self._live_applied_revision,
                cancelled=cancel_event.is_set,
                progress=publish_progress,
            )

        def finish(prepared, error) -> None:
            if error is not None or prepared is None or self._loaded_vod is not vod:
                return
            self._prepared_recording = prepared
            self._snapshot_index = index
            self._requested_snapshot_index = index
            self.refresh_loaded_vod_ui(update_slider=False, prepared=prepared)

        if callable(self._schedule):
            self._load_lane.submit(
                vod,
                load=load,
                complete=finish,
                cancellable=True,
            )
        else:
            finish(
                prepare_loaded_recording(
                    vod, series_keys=keys, cap_keys=cap_keys
                ),
                None,
            )

    def _refresh_slot_buttons(self) -> None:
        for index, (button, slot) in enumerate(zip(self._slot_buttons, self._slots)):
            refresh_timeline_slot_button(button, index, slot)

    def _rebuild_scrubber_model(self) -> None:
        """Rebuild what the scrubber paints. Once per load or slot change.

        Never on a scrub frame: this walks every snapshot for every selected
        series plus the whole marker pass, which is exactly the work
        `on_scrub_index_changed` coalesces away from the drag.
        """
        if self._scrubber is None:
            return
        self._scrubber.set_slots(self._timeline_series_slots.render_slots)
        self._scrubber.set_cap_keys(checked_timeline_caps(self._cap_checkboxes))
        snapshots = self._loaded_vod.snapshots if self._loaded_vod is not None else ()
        self._scrubber.set_model(
            scrubber_model.build_model(
                snapshots,
                # Not `series_keys`: a cap drawn without its curve still needs
                # that stat's scale, which only the built series carries.
                series_keys=self._scrubber.model_keys,
            )
        )
        if hasattr(self._scrubber, "set_projection"):
            self._scrubber.set_projection(
                build_axis_projection(snapshots, mode=AXIS_TIME)
            )
        self._scrubber.set_pin(self._compare_start_index)

    def _save_stats_expanded_preference(self, expanded: bool) -> None:
        def save():
            config.user_config[LIVE_STATS_EXPANDED_CONFIG_KEY] = bool(expanded)
            return config.save_config(config.user_config)

        self._save_recording_preference("recording stats layout", save)

    def build(self):
        """Put the tab in the bar; build its heavy contents after first paint.

        400 widgets, built at every launch whether or not the tab was opened --
        the second-largest tab after Compare Runs, which went the same way.

        A synchronous lazy build still made the first click wait for all 400:
        Qt polishes the complete QSS-backed tree from ``showEvent`` before the
        new page can paint. Recordings therefore uses its own staged page. The
        loading ring is the only synchronous first frame; the workspace
        generator yields between expensive attachment batches beneath its
        opaque overlay, which is removed only when the workspace is complete.

        Safe to defer because every writer into this tab already asks whether it
        is showing: the router gates `refresh_vods_list` and
        `ensure_recordings_chooser_for_empty_selection` on
        `is_recordings_tab_active`, and `_refresh_vods_list_if_visible` -- the
        one the recording path calls on every captured snapshot -- gates itself
        by the same question. Measured as well as read: with all 63 public
        methods counted and the window parked on Logs, none of them was called.

        (`LiveStatsTab.build` is *not* deferred, and the difference is the
        measurement: `vod_capture` calls `refresh_player_stats_timeline_ui` and
        `set_recording_status_text` on it with no such gate, straight off the
        recording path.)

        Separate from `__init__` for the same reason `LiveStatsTab.build` is:
        it needs real offscreen Qt, so `tests/support/player_stats.py`'s builder
        can construct the component without paying for a widget tree, and the
        built tab is covered by `tools/step21_vod_trace.py` instead.
        """
        self._tab = StagedLoadingPage(
            self._build_workspace,
            object_prefix="Recordings",
            workspace_object_name="RecordingsWorkspace",
        )
        self._tab.setObjectName("RecordingsPage")
        self._tab.destroyed.connect(self._on_tab_destroyed)
        l10n.tab(self._tabview, self._tab, l10n.tr('Recordings'))

    def _on_tab_destroyed(self, *_args) -> None:
        self._disposed = True
        self._load_lane.dispose()
        self._snapshot_throttle.cancel()
        if self._feed_token is not None and self._active_feed is not None:
            self._active_feed.unsubscribe(self._feed_token)
            self._feed_token = None

    def build_now(self) -> None:
        """Build the contents without waiting for a show. For tests."""
        if self._tab is not None:
            self._tab.build_now()

    def _build_workspace(self, workspace):
        """Yield between QSS-heavy construction batches on the GUI thread."""
        vods_layout = QVBoxLayout(workspace)

        # A splitter, not the QHBoxLayout this used to be: the library is a
        # drawer now, and a drawer the user cannot resize is a fixed panel that
        # merely hides. `setChildrenCollapsible(False)` keeps a drag from
        # squeezing either side to nothing -- closing is the toggle's job, and
        # a 3px-wide library nobody meant to make is not a state worth saving.
        self._body_splitter = _RecordingBodySplitter(Qt.Horizontal)
        self._body_splitter.setObjectName("RecordingsBodySplitter")
        self._body_splitter.setChildrenCollapsible(False)
        self._body_splitter.setHandleWidth(10)
        # The trailing config write belongs to this splitter. A context-free
        # timer could fire after the Recordings page was destroyed during
        # application teardown.
        self._library_width_throttle.cancel()
        self._library_width_throttle = UiUpdateThrottle(
            500, qt_context=self._body_splitter
        )
        self._body_splitter.splitterMoved.connect(
            lambda _pos, _index: self._on_library_width_dragged()
        )
        # Attach empty structural containers early. Adding a fully populated
        # subtree here would make Qt polish every descendant in one 50-70 ms
        # burst; populating an already attached shell lets the yields below
        # spread that work across event-loop turns.
        # The drawer and timeline have a real minimum usable viewport. At
        # extreme window widths offer local scrolling rather than squeezing
        # the library or its controls to a handful of pixels.
        body_viewport = QScrollArea()
        body_viewport.setObjectName("RecordingsBodyViewport")
        body_viewport.setFrameShape(QFrame.NoFrame)
        body_viewport.setWidgetResizable(True)
        body_viewport.setWidget(self._body_splitter)
        vods_layout.addWidget(body_viewport, 1)
        vods_detail = QWidget()
        vods_detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        vods_detail.setMinimumWidth(360)
        vods_detail_layout = QVBoxLayout(vods_detail)
        # `vods_layout` already supplies the tab's outer inset. Keeping Qt's
        # default 9 px margin here added a second empty strip above the
        # recording/title row and made it look detached from the timeline.
        vods_detail_layout.setContentsMargins(0, 0, 0, 0)
        self._body_splitter.addWidget(vods_detail)
        vods_detail_layout.addWidget(self._build_record_plaque())
        yield None
        vods_detail_layout.addLayout(self._build_scrubber_header())
        yield None
        self._scrubber = RecordingScrubber()
        self._scrubber.set_timeline_size(self._timeline_size_mode)
        if self._uses_default_snapshot_throttle:
            # A queued scrub frame writes dozens of child widgets. Bind its
            # timer to their owning scrubber so Qt cancels delivery with the
            # page instead of calling through deleted C++ wrappers.
            self._snapshot_throttle.cancel()
            self._snapshot_throttle = UiUpdateThrottle(
                qt_context=self._scrubber
            )
        l10n.display(self._scrubber, 'setToolTip', l10n.tr('LMB / Shift+LMB drags A  ·  Shift+RMB drags compare point B\n← → step (Shift × 10)  ·  Home / End  ·  B pins  ·  Esc clears B'))
        self._scrubber.setEnabled(False)
        self._scrubber.indexChanged.connect(self.on_scrub_index_changed)
        self._scrubber.pinChanged.connect(self.on_scrub_pin_changed)
        vods_detail_layout.addWidget(self._scrubber)
        from ui.powerup_timeline import PowerupTimelineRow
        self._powerup_row = PowerupTimelineRow(self._scrubber)
        self._scrubber._powerup_readout = self._powerup_row
        legend_row = QHBoxLayout()
        legend_row.setContentsMargins(0, 0, 0, 0)
        legend_row.setSpacing(8)
        self._legend_label = l10n.localized(QLabel, '--')
        self._legend_label.setObjectName("RecordingScrubberLegend")
        self._legend_label.setTextFormat(Qt.RichText)
        legend_row.addWidget(self._legend_label)
        legend_row.addStretch(1)
        self._legend_meta_label = l10n.localized(QLabel, '')
        self._legend_meta_label.setObjectName("RecordingScrubberMeta")
        self._legend_meta_label.setTextFormat(Qt.RichText)
        self._legend_meta_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        legend_row.addWidget(self._legend_meta_label)
        vods_detail_layout.addLayout(legend_row)
        yield None

        recordings_page = QWidget()
        recordings_page.setObjectName("LiveStatsPage")
        recordings_page_layout = QGridLayout(recordings_page)
        recordings_page_layout.setContentsMargins(0, 0, 0, 0)
        recordings_page_layout.setHorizontalSpacing(10)
        recordings_page_layout.setVerticalSpacing(0)
        vods_detail_layout.addWidget(recordings_page, 1)

        recordings_main = QWidget()
        recordings_main.setObjectName("LiveStatsMain")
        recordings_main_layout = QVBoxLayout(recordings_main)
        recordings_main_layout.setContentsMargins(0, 0, 0, 0)
        recordings_main_layout.setSpacing(14)
        # Attach the scroll shell before filling it. Reparenting a complete
        # Stats tree makes Qt polish all its descendants in a single frame.
        recordings_main_scroll = QScrollArea()
        recordings_main_scroll.setObjectName("RecordingsMainScroll")
        recordings_main_scroll.setWidgetResizable(True)
        recordings_main_scroll.setFrameShape(QFrame.NoFrame)
        recordings_main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        recordings_main_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        recordings_main_scroll.setWidget(recordings_main)
        recordings_page_layout.addWidget(recordings_main_scroll, 0, 0)

        vod_items_group = l10n.localized(QGroupBox, l10n.tr('Items'))
        vod_items_group.setObjectName("LiveStatsItems")
        vod_items_group.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        vod_items_group.setMinimumWidth(220)
        vod_items_layout = _RecordingItemsLayout(vod_items_group)
        vod_items_layout.setContentsMargins(11, 11, 11, 11)
        vod_items_layout.setSpacing(8)

        # Match Live Stats: an empty inventory has no rarity furniture at all;
        # once items exist, a compact row of coloured dots and counts appears.
        vod_items_meta = QHBoxLayout()
        vod_items_meta.setContentsMargins(0, 0, 0, 0)
        vods_items_rarity_label = l10n.localized(QLabel, '')
        vods_items_rarity_label.setObjectName("ItemsRaritySummary")
        vods_items_rarity_label.setTextFormat(Qt.RichText)
        vods_items_rarity_label.setVisible(False)
        vod_items_meta.addWidget(vods_items_rarity_label, 0, Qt.AlignLeft)
        vod_items_meta.addStretch(1)
        vods_items_sort_combo = CompactItemsSortComboBox()
        for mode, label in ITEM_SORT_LABELS.items():
            l10n.combo_item(vods_items_sort_combo, l10n.term(label), mode)
        vods_items_sort_combo.setCurrentIndex(
            vods_items_sort_combo.findData(ITEM_SORT_RARITY_DESC)
        )
        vods_items_sort_combo.setVisible(False)
        vod_items_meta.addWidget(
            vods_items_sort_combo, 0, Qt.AlignRight | Qt.AlignVCenter
        )
        vod_items_layout.addLayout(vod_items_meta)

        vods_items_chips_container = QWidget()
        vods_items_chips_container.setObjectName("cardContent")
        FlowLayout(vods_items_chips_container, margin=0, spacing=6)
        vods_items_scroll = QScrollArea()
        vods_items_scroll.setObjectName("LiveStatsItemsScroll")
        vods_items_scroll.setWidgetResizable(True)
        vods_items_scroll.setFrameShape(QFrame.NoFrame)
        vods_items_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        vods_items_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        vods_items_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        vods_items_scroll.setWidget(vods_items_chips_container)
        # No `setMinimumHeight` floor here, though the list does need the room:
        # a hard minimum cannot yield, and a QVBoxLayout that cannot compress a
        # child still *positions* the ones after it as if it had -- so on a
        # short panel the divider and Banishes landed inside this scroll's rect
        # and the item chips drew over them. The list wins the space by stretch
        # instead, and Banishes below is bounded so its minimum cannot grow
        # into it (which is what the floor was defending against).
        vod_items_layout.addWidget(vods_items_scroll, 3)

        self._items_section = ItemsSectionView(
            group=vod_items_group,
            label=None,
            rarity_label=vods_items_rarity_label,
            toggle_btn=None,
            sort_combo=vods_items_sort_combo,
            chips_container=vods_items_chips_container,
            always_expanded=True,
            scroll_area=vods_items_scroll,
        )
        vods_items_sort_combo.currentIndexChanged.connect(
            lambda _index: self._items_section.on_sort_changed()
        )

        vod_items_divider = QFrame()
        vod_items_divider.setObjectName("LiveStatsItemsDivider")
        vod_items_divider.setFrameShape(QFrame.HLine)
        vod_items_layout.addWidget(vod_items_divider)

        vod_banishes_section = QWidget()
        vod_banishes_section.setObjectName("LiveStatsBanishes")
        vod_banishes_layout = QVBoxLayout(vod_banishes_section)
        vod_banishes_layout.setContentsMargins(*BANISHES_SECTION_MARGINS)
        vod_banishes_layout.setSpacing(4)
        vod_banishes_title = l10n.localized(QLabel, l10n.tr('BANISHES'))
        vod_banishes_title.setObjectName("LiveStatsBanishesTitle")
        vod_banishes_layout.addWidget(vod_banishes_title)
        self._banishes_label = l10n.localized(QLabel, l10n.tr('No banishes yet'))
        self._banishes_label.setObjectName("LiveStatsBanishesText")
        self._banishes_label.setTextFormat(Qt.RichText)
        self._banishes_label.setWordWrap(True)
        vod_banishes_layout.addWidget(self._banishes_label)
        self._banishes_chips_container = QWidget()
        self._banishes_chips_container.setObjectName("BanishesChips")
        FlowLayout(self._banishes_chips_container, margin=0, spacing=5)
        self._banishes_chips_container.setVisible(False)
        # The chips scroll inside a bounded viewport rather than growing the
        # section. Their flow layout pushes a `minimumHeight` onto its container
        # for every row it wraps, and a minimum is what a QVBoxLayout cannot
        # compress -- see the item scroll below for what that did.
        vod_banishes_chips_scroll = QScrollArea()
        vod_banishes_chips_scroll.setObjectName("BanishesChipsScroll")
        vod_banishes_chips_scroll.setWidgetResizable(True)
        vod_banishes_chips_scroll.setFrameShape(QFrame.NoFrame)
        vod_banishes_chips_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        vod_banishes_chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        vod_banishes_chips_scroll.setMinimumHeight(BANISHES_CHIPS_MAX_HEIGHT)
        vod_banishes_chips_scroll.setMaximumHeight(BANISHES_CHIPS_MAX_HEIGHT)
        vod_banishes_chips_scroll.setWidget(self._banishes_chips_container)
        vod_banishes_chips_scroll.setVisible(False)
        vod_banishes_layout.addWidget(vod_banishes_chips_scroll)
        self._banishes_view = BanishesSectionView(
            label=self._banishes_label,
            chips_container=self._banishes_chips_container,
            chips_scroll=vod_banishes_chips_scroll,
        )
        vod_items_layout.addWidget(vod_banishes_section)
        vod_items_layout.set_sections(vods_items_scroll, vod_banishes_section)
        yield None

        vod_summary_grid = QGridLayout()
        vod_summary_grid.setContentsMargins(0, 0, 0, 0)
        vod_summary_grid.setHorizontalSpacing(8)
        vod_summary_grid.setVerticalSpacing(8)
        # "Run Summary" is gone: In-Game Time lives in the position pill, and
        # Level, KPS and Mob Kills in the scrubber's legend, which reads at the
        # playhead the same way this card did. Four widgets kept agreeing about
        # numbers one readout already owned.
        #
        # `chests_per_minute` survives it, in the Loot tab -- see
        # `_build_chest_rate_row`. It is the one value here that was never a
        # measurement: it is derived from Elite Spawn Increase and Powerup Drop
        # Chance, so sitting beside measured counters is what made it read as
        # one.
        vod_summary_grid.addWidget(self._build_stage_chapters(), 0, 0)
        vod_summary_grid.setColumnStretch(0, 1)
        recordings_main_layout.addLayout(vod_summary_grid)
        yield None
        # "Segment Compare" is gone. It was a card whose height followed its
        # own contents, so every scrub frame resized it and shoved the stage
        # cards beside it around; and it duplicated the anchor readout the
        # scrubber header already carries. Its one unique line -- the gains
        # preview -- moved into Compare Details, which now appears only when a
        # pin is set. Without a pin it was comparing against the *previous*
        # snapshot, a ten-second delta nobody asked for.
        self._compare_details_group = l10n.localized(QGroupBox, l10n.tr('Compare Details'))
        vod_compare_details_layout = QVBoxLayout(self._compare_details_group)
        # One header row, as in the mockup: the A -> B span and the segment's
        # totals on the left, the control that drops the anchor's counterpart
        # on the right. It replaces two stacked labels -- a rarity-dot gains
        # preview and a "Snapshot 305 -> 1 | 51:02 -> 00:00 | +154 items" line
        # -- which said the item total twice above the rows that answer it.
        compare_header = QWidget()
        compare_header.setObjectName("CompareSegmentHeader")
        compare_header_layout = QHBoxLayout(compare_header)
        compare_header_layout.setContentsMargins(0, 0, 0, 0)
        compare_header_layout.setSpacing(8)
        self._compare_details_summary_label = l10n.localized(QLabel, '--')
        self._compare_details_summary_label.setObjectName("CompareSegmentHeadline")
        self._compare_details_summary_label.setTextFormat(Qt.RichText)
        self._compare_details_summary_label.setWordWrap(True)
        _apply_summary_label_padding(self._compare_details_summary_label)
        compare_header_layout.addWidget(self._compare_details_summary_label, 1)
        # Esc clears the pin too -- the scrubber's hint says so -- but that is
        # only discoverable once the hint has been read, and the card is where
        # the user is looking when they are done with the segment.
        # Its own rule rather than `SmallGhostButton`: the ghost palette is for
        # controls that should stay quiet, and this one is the way out of a mode.
        self._compare_clear_button = l10n.localized(QPushButton, l10n.tr('Clear B'))
        self._compare_clear_button.setObjectName("CompareSegmentClear")
        self._compare_clear_button.clicked.connect(self.clear_vod_compare_start)
        compare_header_layout.addWidget(
            self._compare_clear_button, 0, Qt.AlignRight | Qt.AlignTop
        )
        vod_compare_details_layout.addWidget(compare_header)
        # A row per rarity, not a four-column chip grid. Four columns wide
        # enough for a two-word item name need most of the tab; this card gets
        # a third of it, so a thirty-item segment came out as a tall block of
        # half-empty columns. A wrapping row keeps the rarity marking the grid
        # was for -- the colour is on the dot *and* on every name.
        vod_compare_scroll, _vod_compare_scroll_content, vod_compare_scroll_layout = _make_scroll_section()
        # Keep enough vertical room to see a full segment comparison at once.
        # The previous 96px viewport clipped the lower rarity/loss rows despite
        # the Recordings page still having useful height available.
        vod_compare_scroll.setMinimumHeight(140)
        vod_compare_scroll.setMaximumHeight(220)
        vod_compare_scroll_layout.setContentsMargins(0, 0, 0, 0)
        self._compare_details_items = QWidget()
        self._compare_details_items.setObjectName("CompareDetailsRows")
        compare_items_layout = QVBoxLayout(self._compare_details_items)
        compare_items_layout.setContentsMargins(0, 0, 0, 0)
        compare_items_layout.setSpacing(4)
        self._render_compare_detail_rows(())
        vod_compare_scroll_layout.addWidget(self._compare_details_items)
        vod_compare_scroll_layout.addStretch(1)
        vod_compare_details_layout.addWidget(vod_compare_scroll)
        self._compare_details_group.setVisible(False)
        recordings_main_layout.addWidget(self._compare_details_group)
        yield None

        self._detail_tabs = FullWidthTabWidget()
        self._detail_tabs.setObjectName("subTabs")
        self._detail_tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        recordings_main_layout.addWidget(self._detail_tabs)
        vod_stats_tab = QWidget()
        vod_stats_tab_layout = QVBoxLayout(vod_stats_tab)
        l10n.tab(self._detail_tabs, vod_stats_tab, l10n.tr('Stats'))
        # In the tab bar's corner rather than a row of its own inside the Stats
        # page: one checkbox was costing a full-width strip above the grid, on
        # a tab where vertical space is what the stat cards are competing for.
        # Match Live Stats: one shared mode for Stats and the roll-card panels.
        self._stats_expanded_toggle = l10n.localized(LabeledSwitch, l10n.tr('Expanded'))
        self._stats_expanded_toggle.setObjectName("LiveStatsExpandedToggle")
        self._stats_expanded_toggle.setChecked(
            bool(config.user_config.get(LIVE_STATS_EXPANDED_CONFIG_KEY, False))
        )
        l10n.display(self._stats_expanded_toggle, 'setToolTip', l10n.tr('Show full stat names in Stats, Chaos, Shrines, and Passives'))
        self._detail_tabs.setHeaderControl(self._stats_expanded_toggle)
        vods_scroll, _vods_scroll_content, vods_scroll_layout = _make_scroll_section()
        vod_stats_tab_layout.addWidget(vods_scroll)

        compact_stats_grid = _ResponsiveCardGrid(
            minimum_card_width=160,
            spacing=6,
            maximum_columns=5,
            stretch_columns=False,
            parent=_vods_scroll_content,
        )
        compact_stats_grid.setProperty("viewMode", "compact")
        vods_scroll_layout.addWidget(compact_stats_grid)
        for group in PLAYER_STAT_GROUPS:
            stat_group = QFrame()
            stat_group.setObjectName("StatCard")
            stat_group.setFixedSize(160, 174)
            group_layout = QVBoxLayout(stat_group)
            group_layout.setContentsMargins(8, 7, 8, 7)
            group_layout.setSpacing(2)
            compact_rows = QWidget()
            compact_rows.setObjectName("LiveStatsCompactRows")
            compact_rows_layout = QVBoxLayout(compact_rows)
            compact_rows_layout.setContentsMargins(0, 0, 0, 0)
            compact_rows_layout.setSpacing(2)
            for spec in group:
                compact_stat = QWidget()
                compact_stat.setObjectName("LiveStatsCompactStat")
                compact_stat_layout = QHBoxLayout(compact_stat)
                compact_stat_layout.setContentsMargins(0, 0, 0, 0)
                compact_stat_layout.setSpacing(5)

                name_label = l10n.localized(QLabel, l10n.stat(abbreviate_stat_label(spec.label)))
                name_label.setObjectName("LiveStatsCompactStatName")
                compact_stat_layout.addWidget(name_label)
                compact_stat_layout.addStretch(1)

                value_label = ElidingValueLabel('--')
                value_label.setObjectName("LiveStatsCompactStatValue")
                value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                compact_stat_layout.addWidget(value_label)
                self._compact_rows[spec.label] = value_label
                compact_rows_layout.addWidget(compact_stat)
            group_layout.addWidget(compact_rows)
            compact_stats_grid.add_card(stat_group)
            yield None

        compact_stats_grid.fit_localized_stat_names()

        expanded_stats_grid = _ResponsiveCardGrid(
            minimum_card_width=300,
            spacing=8,
            maximum_columns=4,
            parent=_vods_scroll_content,
        )
        expanded_stats_grid.setProperty("viewMode", "expanded")
        vods_scroll_layout.addWidget(expanded_stats_grid)
        for group in PLAYER_STAT_GROUPS:
            stat_group = QFrame()
            stat_group.setObjectName("StatCard")
            group_layout = QFormLayout(stat_group)
            group_layout.setContentsMargins(6, 6, 6, 6)
            group_layout.setHorizontalSpacing(6)
            group_layout.setVerticalSpacing(3)
            for spec in group:
                name_label = l10n.localized(QLabel, l10n.game("stats", spec.label))
                name_label.setObjectName("LiveStatsExpandedStatName")
                value_label = l10n.localized(QLabel, '--')
                value_label.setObjectName("LiveStatsExpandedStatValue")
                value_label.setMinimumWidth(max(48, LIVE_STATS_VALUE_WIDTH - 16))
                _apply_player_stat_value_baseline(value_label, spec.value_format)
                value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self._rows[spec.label] = value_label
                l10n.form_row(group_layout, name_label, value_label)
            expanded_stats_grid.add_card(stat_group)
            yield None

        compact_stats_grid.setVisible(False)
        self._stats_expanded_toggle.toggled.connect(compact_stats_grid.setHidden)
        self._stats_expanded_toggle.toggled.connect(expanded_stats_grid.setVisible)
        self._stats_expanded_toggle.toggled.connect(
            self._save_stats_expanded_preference
        )
        # Parented before shown -- see the note on the same four lines in
        # `live_stats.py`. This copy was the second blank window.
        compact_stats_grid.setHidden(self._stats_expanded_toggle.isChecked())
        expanded_stats_grid.setVisible(self._stats_expanded_toggle.isChecked())
        vods_scroll_layout.addStretch(1)
        yield None

        vod_loot_tab = QWidget()
        vod_loot_tab_layout = QVBoxLayout(vod_loot_tab)
        l10n.tab(self._detail_tabs, vod_loot_tab, l10n.tr('Loot'))
        vod_loot_scroll, _vod_loot_scroll_content, vod_loot_scroll_layout = (
            _make_scroll_section()
        )
        vod_loot_tab_layout.addWidget(vod_loot_scroll)
        vod_loot_grid = QGridLayout()
        vod_loot_grid.setContentsMargins(0, 0, 0, 0)
        vod_loot_grid.setHorizontalSpacing(8)
        vod_loot_grid.setVerticalSpacing(8)

        vod_chests_group = l10n.localized(QGroupBox, l10n.tr('Chests (Expected = key procs)'))
        vod_chests_group_layout = QVBoxLayout(vod_chests_group)
        vod_chests_card, self._chests_card_values = _build_chests_stats_card(
            include_chests_per_minute=True
        )
        vod_chests_card.setObjectName("StatCardInner")
        vod_chests_group_layout.addWidget(vod_chests_card)
        self._chests_per_minute_label = self._chests_card_values["chests_per_minute"]
        vod_loot_grid.addWidget(vod_chests_group, 0, 0)

        vod_rarity_group = l10n.localized(QGroupBox, l10n.tr('Item Rarity (Expected = items by tier)'))
        vod_rarity_group_layout = QVBoxLayout(vod_rarity_group)
        vod_rarity_card, self._loot_rarity_card_values = _build_loot_rarity_card()
        vod_rarity_card.setObjectName("StatCardInner")
        vod_rarity_group_layout.addWidget(vod_rarity_card)
        vod_loot_grid.addWidget(vod_rarity_group, 0, 1)

        for column in range(2):
            vod_loot_grid.setColumnStretch(column, 1)
        vod_loot_scroll_layout.addLayout(vod_loot_grid)
        vod_loot_scroll_layout.addStretch(1)
        yield None

        vod_weapons_tab = QWidget()
        vod_weapons_tab_layout = QVBoxLayout(vod_weapons_tab)
        vods_weapons_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_weapons_status_label.setWordWrap(True)
        vod_weapons_tab_layout.addWidget(vods_weapons_status_label)
        vod_weapons_scroll, _vod_weapons_scroll_content, vod_weapons_scroll_layout = _make_scroll_section()
        vod_weapons_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_weapons_tab_layout.addWidget(vod_weapons_scroll)
        vod_tomes_tab = QWidget()
        vod_tomes_tab_layout = QVBoxLayout(vod_tomes_tab)
        vods_tomes_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_tomes_status_label.setWordWrap(True)
        vod_tomes_tab_layout.addWidget(vods_tomes_status_label)
        vod_tomes_scroll, _vod_tomes_scroll_content, vod_tomes_scroll_layout = _make_scroll_section()
        vod_tomes_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_tomes_tab_layout.addWidget(vod_tomes_scroll)
        vod_chaos_tab = QWidget()
        vod_chaos_tab_layout = QVBoxLayout(vod_chaos_tab)
        vods_chaos_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_chaos_status_label.setWordWrap(True)
        vod_chaos_tab_layout.addWidget(vods_chaos_status_label)
        vod_chaos_scroll, _vod_chaos_scroll_content, vod_chaos_scroll_layout = _make_scroll_section()
        vod_chaos_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_chaos_tab_layout.addWidget(vod_chaos_scroll)
        vod_shrine_tab = QWidget()
        vod_shrine_tab_layout = QVBoxLayout(vod_shrine_tab)
        vods_shrine_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_shrine_status_label.setWordWrap(True)
        vod_shrine_tab_layout.addWidget(vods_shrine_status_label)
        vod_shrine_scroll, _vod_shrine_content, vod_shrine_scroll_layout = _make_scroll_section()
        vod_shrine_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_shrine_tab_layout.addWidget(vod_shrine_scroll)
        vod_character_passive_tab = QWidget()
        vod_character_passive_tab_layout = QVBoxLayout(vod_character_passive_tab)
        vods_character_passive_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_character_passive_status_label.setWordWrap(True)
        vod_character_passive_tab_layout.addWidget(
            vods_character_passive_status_label
        )
        (
            vod_character_passive_scroll,
            _vod_character_passive_content,
            vod_character_passive_scroll_layout,
        ) = _make_scroll_section()
        vod_character_passive_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_character_passive_tab_layout.addWidget(
            vod_character_passive_scroll
        )
        vod_damage_sources_tab = QWidget()
        vod_damage_sources_tab_layout = QVBoxLayout(vod_damage_sources_tab)
        vods_damage_sources_status_label = l10n.localized(QLabel, l10n.tr('Select a recording'))
        vods_damage_sources_status_label.setWordWrap(True)
        vod_damage_sources_tab_layout.addWidget(vods_damage_sources_status_label)
        vod_damage_sources_scroll, _vod_damage_sources_scroll_content, vod_damage_sources_scroll_layout = _make_scroll_section()
        vod_damage_sources_scroll_layout.setContentsMargins(0, 0, 0, 0)
        vod_damage_sources_tab_layout.addWidget(vod_damage_sources_scroll)
        # Owned by the component, same as the Live Stats tab's eight. See
        # `ui/tabs/player_stats/stat_cards.py` for why this half of the
        # cards renderer needs no Compare Runs adapter: the compare scopes
        # never reach these four sections.
        self._stat_cards = StatCardsView(
            weapons_layout=vod_weapons_scroll_layout,
            weapons_status_label=vods_weapons_status_label,
            tomes_layout=vod_tomes_scroll_layout,
            tomes_status_label=vods_tomes_status_label,
            chaos_layout=vod_chaos_scroll_layout,
            chaos_status_label=vods_chaos_status_label,
            shrine_layout=vod_shrine_scroll_layout,
            shrine_status_label=vods_shrine_status_label,
            character_passive_layout=vod_character_passive_scroll_layout,
            character_passive_status_label=vods_character_passive_status_label,
            damage_sources_layout=vod_damage_sources_scroll_layout,
            damage_sources_status_label=vods_damage_sources_status_label,
            expanded_stat_labels=self._stats_expanded_toggle.isChecked(),
            section_visible=section_visibility_over(lambda: self._detail_tabs),
        )
        self._stats_expanded_toggle.toggled.connect(
            self._stat_cards.set_expanded_stat_labels
        )
        yield None

        self._detail_tabs.currentChanged.connect(
            lambda _index: self._on_detail_tab_changed()
        )
        l10n.tab(self._detail_tabs, vod_weapons_tab, l10n.tr('Weapons'))
        l10n.tab(self._detail_tabs, vod_tomes_tab, l10n.tr('Tomes'))
        yield None
        l10n.tab(self._detail_tabs, vod_chaos_tab, l10n.tr('Chaos'))
        l10n.tab(self._detail_tabs, vod_shrine_tab, l10n.tr('Shrines'))
        yield None
        l10n.tab(self._detail_tabs, vod_character_passive_tab, l10n.tr('Passives'))
        l10n.tab(self._detail_tabs, vod_damage_sources_tab, l10n.tr('Damage Sources'))
        yield None
        self._detail_tabs.setMinimumHeight(self._detail_tabs.sizeHint().height())
        yield None
        vod_stats_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_loot_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_weapons_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_tomes_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_chaos_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_shrine_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_character_passive_tab_layout.setContentsMargins(0, 0, 0, 0)
        vod_damage_sources_tab_layout.setContentsMargins(0, 0, 0, 0)

        # The middle column scrolls, the scrubber and the Items panel do not.
        # Scrolling the *whole* tab was the alternative and is worse: the
        # scrubber is the thing everything below is read against, and a
        # navigation control that scrolls off the top stops being one. The
        # Items panel already scrolls inside itself.
        recordings_page_layout.addWidget(vod_items_group, 0, 1)
        recordings_page_layout.setColumnStretch(0, 3)
        recordings_page_layout.setColumnStretch(1, 1)
        recordings_page_layout.setRowStretch(0, 1)
        yield None

        self._chooser_group = l10n.localized(QGroupBox, l10n.tr('Recordings'))
        self._chooser_group.setVisible(False)
        self._chooser_group.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self._chooser_group.setMinimumWidth(RECORDINGS_LIST_MIN_WIDTH)
        self._chooser_group.setMaximumWidth(RECORDINGS_LIST_MAX_WIDTH + 40)
        chooser_layout = QVBoxLayout(self._chooser_group)
        chooser_layout.setSpacing(8)

        self._search_entry = QLineEdit()
        self._search_entry.setObjectName("RecordingsSearch")
        l10n.display(self._search_entry, 'setPlaceholderText', l10n.tr('Search by name…'))
        self._search_entry.setClearButtonEnabled(True)
        self._search_entry.textChanged.connect(self.on_recordings_search_changed)
        chooser_layout.addWidget(self._search_entry)

        # A captioned combo, not the items panel's icon-only one: which order
        # the library is in has to be readable without opening the menu.
        self._sort_combo = QComboBox()
        self._sort_combo.setObjectName("RecordingsSortCombo")
        for mode, label in RECORDING_SORT_LABELS.items():
            l10n.combo_item(self._sort_combo, l10n.term(label), mode)
        saved_index = self._sort_combo.findData(recording_sort_mode())
        if saved_index >= 0:
            self._sort_combo.setCurrentIndex(saved_index)
        self._sort_combo.currentIndexChanged.connect(self.on_recordings_sort_changed)
        chooser_layout.addWidget(self._sort_combo)

        self._list_frame = QListWidget()
        self._list_frame.setObjectName("RecordingsList")
        self._list_frame.setUniformItemSizes(True)
        # The drawer owns the width limits. Repeating its minimum here makes
        # the list wider than the space left after the group box's insets,
        # clipping its right border when the splitter narrows the drawer.
        self._list_frame.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list_frame.currentItemChanged.connect(self._on_vod_selection_changed)
        chooser_layout.addWidget(self._list_frame, 1)

        # The library's footer, and the auto-filter's home. `Clean Short` used
        # to sit between the name field and `Delete`, in the row of actions on
        # the *selected* recording -- a category error that put a
        # library-wide delete one button away from a rename.
        footer = QFrame()
        footer.setObjectName("RecordingsLibraryFooter")
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(0, 8, 0, 0)
        footer_layout.setSpacing(7)

        self._library_summary_label = l10n.localized(QLabel, '--')
        self._library_summary_label.setObjectName("RecordingsLibrarySummary")
        footer_layout.addWidget(self._library_summary_label)

        threshold_row = QHBoxLayout()
        threshold_row.setContentsMargins(0, 0, 0, 0)
        threshold_row.setSpacing(6)
        threshold_row.addWidget(l10n.localized(QLabel, l10n.tr('Keep at least')))
        self._min_snapshots_spin = QSpinBox()
        self._min_snapshots_spin.setObjectName("RecordingsMinimumSnapshots")
        self._min_snapshots_spin.setRange(0, 9999)
        self._min_snapshots_spin.setValue(minimum_snapshot_count())
        self._min_snapshots_spin.valueChanged.connect(self.on_minimum_snapshot_count_changed)
        threshold_row.addWidget(self._min_snapshots_spin)
        threshold_row.addWidget(l10n.localized(QLabel, l10n.tr('snapshots')))
        threshold_row.addStretch(1)
        footer_layout.addLayout(threshold_row)

        threshold_hint = l10n.localized(QLabel, l10n.tr('Applied when a run ends, and used as the threshold below.'))
        threshold_hint.setObjectName("RecordingsLibraryHint")
        threshold_hint.setWordWrap(True)
        footer_layout.addWidget(threshold_hint)

        self._cleanup_btn = l10n.localized(QPushButton, l10n.tr('Recording cleanup'))
        self._cleanup_btn.setObjectName("danger")
        self._cleanup_btn.clicked.connect(self.cleanup_recordings_by_snapshot_count)
        footer_layout.addWidget(self._cleanup_btn, 0, Qt.AlignLeft)
        chooser_layout.addWidget(footer)
        # Parent the drawer before the footer refresh below. That refresh also
        # replays the current open/closed state; when the saved state is open,
        # `setVisible(True)` on this still-parentless QGroupBox promotes it to a
        # temporary top-level BonkScanner window until insertWidget reparents it.
        self._body_splitter.insertWidget(0, self._chooser_group)
        # Filled here rather than waiting for the first `refresh_vods_list`:
        # the panel is built collapsed and shown later, so a footer that only
        # populates on refresh reads as "0 recordings, 0 MB" for however long
        # it takes the first refresh to arrive.
        self._refresh_library_footer(list(self._library.index))
        yield None
        self._body_splitter.setStretchFactor(0, 0)
        self._body_splitter.setStretchFactor(1, 1)
        yield None

        # Replay the newest drawer state. With staged construction the router
        # may already have requested a guided open while the loading card was
        # visible, so reading config again here would incorrectly close it.
        self.set_recordings_chooser_expanded(
            self._chooser_expanded,
            guided=self._guided_selection_active,
            remember=False,
        )
        # The list was not painted while there was nothing to paint into, and
        # the signature says "painted" only because it starts as `None`. A tab
        # opened for the first time must find its library, not an empty column.
        self._list_signature = None
        while True:
            self._list_refresh_pending = False
            yield from self._refresh_vods_list_steps(batch_size=2)
            if not self._list_refresh_pending:
                break
