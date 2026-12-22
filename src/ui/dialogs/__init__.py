"""Every shared dialog the application opens.

``gui_dialogs.py`` until step 27a, which moved it here whole -- the last
``TOPLEVEL_DEBT`` entry that was about neither the layout nor the tracker. It
reads only ``ui``, ``core``, ``projections`` and ``app``, all of which the §2
layer table already lets ``ui`` import, so the move needed no split and changed
no dependency: ``ui/tabs/player_stats/recordings.py`` reached it through a debt
entry and now reaches it as an ordinary within-``ui`` import.

``ui/dialogs/`` was already a package holding ``update_dialog.py``, which is
what settled §2's open question of package-versus-flat-module. The contents are
**not** split -- step 27 is closure, not migration -- so this ``__init__``
carries all 1,847 lines.

``update_prompt.py`` moved in with it, out of ``ui/``. The update surface now
lives beside the shared dialog shell while the always-visible footer owns the
manual check action.
"""
from __future__ import annotations

from ui.shortcut_recorder import ShortcutRecorder

from ui import i18n as l10n

import html
import re
import webbrowser
from copy import deepcopy
from functools import partial
from pathlib import Path

from ui.dialogs.shell import (
    DIALOG_COMPACT,
    DIALOG_REGULAR,
    DIALOG_TALL,
    DIALOG_WIDE,
    ask_app_confirmation,
    dialog_body,
    dialog_card,
    dialog_footer,
    dialog_info_card,
    dialog_note,
    fit_dialog_header,
)
from ui.dialogs.reset_timing import ResetTimingInput
from ui.dialogs.supporter_access import SupporterAccessPage
from ui.dialogs.data_storage import DataStoragePage
from ui.shared import (
    CollapsibleSection,
    CollapsibleSectionGroup,
    PremiumFeatureGroup,
    _clear_layout,
    _make_scroll_section,
    _read_bool,
    _read_text,
    _safe_float,
    build_template_payload,
    format_template_conditions,
    resource_path,
)
from ui.styles import (
    _template_color_hex,
    _template_manager_card_stylesheet,
    _template_manager_header_stylesheet,
    _tier_color,
)

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QSpinBox,
    QDoubleSpinBox,
)
from core.settings import DEFAULT_MINIMUM_SNAPSHOT_COUNT
from core.stats.types import PLAYER_STAT_GROUPS
from core.stat_labels import abbreviate_stat_label
from core.template_colors import (
    DEFAULT_TEMPLATE_COLOR,
    template_color_hex,
    template_color_hex_or_none,
)

from app import config
from ui.themes import THEME_CONFIG_KEY, LEGACY_THEME_CONFIG_KEY
from ui.themes.selector import ThemeSelector
from core.localization import LANGUAGE_CONFIG_KEY, GAME_LANGUAGE_CONFIG_KEY, SUPPORTED_LANGUAGES
from ui.localization import LanguageSelector, GameLanguageSelector, bind_text, localization

PATREON_SUPPORT_URL = config.PATREON_SUPPORT_URL
CRYPTO_SUPPORT_URL = config.CRYPTO_SUPPORT_URL
GITHUB_REPOSITORY_URL = config.GITHUB_REPOSITORY_URL
DISCORD_SUPPORT_URL = config.DISCORD_SUPPORT_URL
PATREON_ICON_PATH = "media/patreon_logo.svg"
CRYPTO_ICON_PATH = "media/crypto_coins.svg"
GITHUB_ICON_PATH = "media/github_logo.svg"
DISCORD_ICON_PATH = "media/discord_logo.svg"
_MISSING_CONFIG_VALUE = object()


def _save_current_config_error() -> str | None:
    """Return a verified persistence error instead of leaking it through Qt."""
    try:
        result = config.save_config(config.user_config)
    except Exception as exc:
        return str(exc)
    if getattr(result, "success", True) is False:
        return str(getattr(result, "reason", "") or "unknown error")
    return None


def _restore_config_key(key: str, previous) -> None:
    if previous is _MISSING_CONFIG_VALUE:
        config.user_config.pop(key, None)
    else:
        config.user_config[key] = previous


def _exec_transient_dialog(dialog) -> int:
    """Run a one-shot modal and always release its QObject afterwards."""
    try:
        return dialog.exec()
    finally:
        delete_later = getattr(dialog, "deleteLater", None)
        if callable(delete_later):
            try:
                delete_later()
            except RuntimeError:
                pass


def _config_rollback_message(error: str) -> str:
    """Try to put the verified on-disk file back after runtime rollback."""
    rollback_error = _save_current_config_error()
    if rollback_error is None:
        return f"{error} The previous configuration was restored."
    return f"{error} Restoring the previous configuration also failed: {rollback_error}"


class TemplateFormFrame(QWidget):
    def __init__(self, parent=None, template_data=None):
        super().__init__(parent)
        self.template_data = template_data or {}
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(2, 1)

        self.name_entry = QLineEdit()
        layout.addWidget(l10n.localized(QLabel, l10n.tr('Template Name:')), 0, 0)
        layout.addWidget(self.name_entry, 0, 1, 1, 2)

        self.color_btn = QPushButton()
        self.color_btn.clicked.connect(self._choose_color)
        self.reset_color_btn = l10n.localized(QPushButton, l10n.tr('Reset'))
        self.reset_color_btn.clicked.connect(self._reset_color)
        color_row = QWidget()
        color_layout = QHBoxLayout(color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        color_layout.addWidget(self.color_btn, 1)
        color_layout.addWidget(self.reset_color_btn)
        layout.addWidget(l10n.localized(QLabel, l10n.tr('Color:')), 1, 0)
        layout.addWidget(color_row, 1, 1, 1, 2)

        self.sm_entry = QLineEdit()
        self.shady_entry = QLineEdit()
        self.moai_entry = QLineEdit()
        self.micro_entry = QLineEdit()
        self.boss_entry = QLineEdit()
        self.bald_heads_entry = QLineEdit()
        self.magnet_entry = QLineEdit()
        self.challenges_entry = QLineEdit()
        self.shady_max_entry = QLineEdit()
        self.moai_max_entry = QLineEdit()
        self.micro_max_entry = QLineEdit()
        self.boss_max_entry = QLineEdit()
        self.magnet_max_entry = QLineEdit()
        self.challenges_max_entry = QLineEdit()
        self.bald_heads_max_entry = QLineEdit()

        minimum_header = l10n.localized(QLabel, l10n.tr('MINIMUM'))
        minimum_header.setObjectName("dialogHint")
        maximum_header = l10n.localized(QLabel, l10n.tr('MAXIMUM'))
        maximum_header.setObjectName("dialogHint")
        layout.addWidget(minimum_header, 2, 1)
        layout.addWidget(maximum_header, 2, 2)

        no_total_maximum = l10n.localized(QLabel, '—')
        no_total_maximum.setObjectName("dialogHint")
        rows = (
            (l10n.tr("S+M Total"), self.sm_entry, no_total_maximum),
            (l10n.tr("Shady Guy"), self.shady_entry, self.shady_max_entry),
            (l10n.tr("Moais"), self.moai_entry, self.moai_max_entry),
            (l10n.tr("Microwaves"), self.micro_entry, self.micro_max_entry),
            (l10n.tr("Boss Curses"), self.boss_entry, self.boss_max_entry),
            (l10n.tr("Magnets"), self.magnet_entry, self.magnet_max_entry),
            (l10n.tr("Challenges"), self.challenges_entry, self.challenges_max_entry),
            (l10n.tr("Bald Heads"), self.bald_heads_entry, self.bald_heads_max_entry),
        )
        integer_validator = QIntValidator(0, 999, self)
        for row_index, (caption, minimum_entry, maximum_entry) in enumerate(rows, start=3):
            minimum_entry.setValidator(integer_validator)
            layout.addWidget(l10n.localized(QLabel, caption), row_index, 0)
            layout.addWidget(minimum_entry, row_index, 1)
            layout.addWidget(maximum_entry, row_index, 2)
            if isinstance(maximum_entry, QLineEdit):
                maximum_entry.setValidator(integer_validator)
                l10n.display(maximum_entry, 'setPlaceholderText', l10n.tr('No limit'))

        maximum_note = l10n.localized(QLabel, l10n.tr('Maximum: empty = no limit; 0 = none allowed.'))
        maximum_note.setObjectName("dialogHint")
        layout.addWidget(maximum_note, len(rows) + 3, 1, 1, 2)

        self.sm_entry.textChanged.connect(self._sync_sm_fields)
        self.shady_entry.textChanged.connect(self._sync_sm_fields)
        self.moai_entry.textChanged.connect(self._sync_sm_fields)
        self.load_template(self.template_data)

    def load_template(self, template_data=None):
        self.template_data = template_data or {}
        self._default_color = self._default_color_for(self.template_data)
        candidate = str(self.template_data.get("color") or self._default_color)
        self._color_value = (
            candidate if template_color_hex_or_none(candidate) is not None else self._default_color
        )
        self._refresh_color_button()
        for widget in (self.sm_entry, self.shady_entry, self.moai_entry):
            widget.blockSignals(True)
        l10n.display(self.name_entry, 'setText', self.template_data.get('name', ''))
        self.name_entry.setEnabled(self.template_data.get("id", 100) > 7)
        l10n.display(self.sm_entry, 'setText', str(self.template_data.get('sm_total', 0)))
        l10n.display(self.shady_entry, 'setText', str(self.template_data.get('shady', 0)))
        l10n.display(self.moai_entry, 'setText', str(self.template_data.get('moai', 0)))
        l10n.display(self.micro_entry, 'setText', str(self.template_data.get('micro', 0)))
        l10n.display(self.boss_entry, 'setText', str(self.template_data.get('boss', 0)))
        l10n.display(self.magnet_entry, 'setText', str(self.template_data.get('magnet', self.template_data.get('magnet_shrines', 0))))
        l10n.display(self.challenges_entry, 'setText', str(self.template_data.get('challenges', 0)))
        l10n.display(self.bald_heads_entry, 'setText', str(self.template_data.get('bald_heads', 0)))
        for key, widget in (
            ("shady_max", self.shady_max_entry),
            ("moai_max", self.moai_max_entry),
            ("micro_max", self.micro_max_entry),
            ("boss_max", self.boss_max_entry),
            ("magnet_max", self.magnet_max_entry),
            ("challenges_max", self.challenges_max_entry),
            ("bald_heads_max", self.bald_heads_max_entry),
        ):
            value = self.template_data.get(key)
            l10n.display(widget, 'setText', '' if value is None else str(value))
        for widget in (self.sm_entry, self.shady_entry, self.moai_entry):
            widget.blockSignals(False)
        self._sync_sm_fields()

    @staticmethod
    def _default_color_for(template_data: dict) -> str:
        template_id = template_data.get("id")
        for default in config.DEFAULT_TEMPLATES:
            if default.get("id") == template_id:
                return str(default.get("color") or DEFAULT_TEMPLATE_COLOR)
        return DEFAULT_TEMPLATE_COLOR

    def _refresh_color_button(self) -> None:
        color_hex = template_color_hex(self._color_value)
        swatch = QPixmap(18, 18)
        swatch.fill(QColor(color_hex))
        self.color_btn.setIcon(QIcon(swatch))
        l10n.display(self.color_btn, 'setText', color_hex.upper())
        l10n.display(self.color_btn, 'setToolTip', l10n.tr('Choose template color'))

    def _choose_color(self) -> None:
        selected = QColorDialog.getColor(
            QColor(template_color_hex(self._color_value)),
            self,
            "Choose Template Color",
        )
        if not selected.isValid():
            return
        self._color_value = selected.name(QColor.HexRgb).upper()
        self._refresh_color_button()

    def _reset_color(self) -> None:
        self._color_value = self._default_color
        self._refresh_color_button()

    def _sync_sm_fields(self) -> None:
        sender = self.sender()

        sm_text = self.sm_entry.text().strip()
        shady_text = self.shady_entry.text().strip()
        moai_text = self.moai_entry.text().strip()

        sm_val = int(sm_text) if sm_text.isdigit() else 0
        shady_val = int(shady_text) if shady_text.isdigit() else 0
        moai_val = int(moai_text) if moai_text.isdigit() else 0

        if sender is self.sm_entry and sm_val > 0:
            for widget in (self.shady_entry, self.moai_entry):
                widget.blockSignals(True)
                l10n.display(widget, 'setText', '0')
                widget.blockSignals(False)
        elif sender in (self.shady_entry, self.moai_entry) and (shady_val > 0 or moai_val > 0):
            self.sm_entry.blockSignals(True)
            l10n.display(self.sm_entry, 'setText', '0')
            self.sm_entry.blockSignals(False)

    def get_payload(self):
        payload = build_template_payload(
            self.name_entry.text(),
            self.sm_entry.text(),
            self.shady_entry.text(),
            self.moai_entry.text(),
            self.micro_entry.text(),
            self.boss_entry.text(),
            self.bald_heads_entry.text(),
            self.magnet_entry.text(),
            source_template=self.template_data,
            challenges=self.challenges_entry.text(),
            shady_max=self.shady_max_entry.text(),
            moai_max=self.moai_max_entry.text(),
            micro_max=self.micro_max_entry.text(),
            boss_max=self.boss_max_entry.text(),
            magnet_max=self.magnet_max_entry.text(),
            challenges_max=self.challenges_max_entry.text(),
            bald_heads_max=self.bald_heads_max_entry.text(),
        )
        if payload is not None:
            payload["color"] = self._color_value
        return payload


class TemplateDialog(QDialog):
    def __init__(self, parent=None, edit_template=None):
        super().__init__(parent)
        self.result_payload = None
        title = l10n.tr('Edit Template') if edit_template else l10n.tr('Add Template')
        l10n.display(self, 'setWindowTitle', title)
        self.setModal(True)
        body = dialog_body(self, title=title, subtitle=l10n.tr('Minimum 0 is ignored. Leave Maximum empty for no limit.'), width=DIALOG_WIDE)
        self.form = TemplateFormFrame(self, edit_template)
        body.addWidget(self.form)
        self.save_btn = l10n.localized(QPushButton, l10n.tr('Save Template'))
        self.save_btn.clicked.connect(self.save)
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.reject)
        dialog_footer(self, primary=self.save_btn, secondary=cancel_btn)

    def save(self):
        payload = self.form.get_payload()
        if payload is None:
            QMessageBox.warning(self, l10n.tr('Invalid Template'), l10n.tr('Enter a template name and make sure no minimum is greater than its maximum.'))
            return
        self.result_payload = payload
        self.accept()


class TemplateManagerDialog(QDialog):
    def __init__(self, parent, templates, on_save):
        super().__init__(parent)
        self.templates = [dict(template) for template in templates]
        self.on_save = on_save
        l10n.display(self, 'setWindowTitle', l10n.tr('Manage Templates'))
        self.expanded_template_id: int | None = None
        self.card_widgets: dict[int, dict[str, object]] = {}

        layout = dialog_body(self, title=l10n.tr('Templates'), subtitle=l10n.tr('Pick one from the list and its settings open under the card.'), width=DIALOG_WIDE, height=DIALOG_TALL + 15)
        self.scroll, self.scroll_content, self.scroll_layout = _make_scroll_section()
        layout.addWidget(self.scroll, 1)

        close_btn = l10n.localized(QPushButton, l10n.tr('Close'))
        close_btn.clicked.connect(self.accept)
        dialog_footer(self, secondary=close_btn)

        self.build_cards()

    def build_cards(self):
        _clear_layout(self.scroll_layout)
        self.card_widgets.clear()
        for template in self.templates:
            template_id = int(template.get("id", 0))
            color_hex = _template_color_hex(template)
            card = QFrame()
            card.setObjectName("TemplateManagerCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 14, 16, 14)
            card_layout.setSpacing(10)

            header_btn = l10n.localized(QPushButton, f'▶ {template['name']}')
            header_btn.setCursor(Qt.PointingHandCursor)
            header_btn.setStyleSheet(_template_manager_header_stylesheet(color_hex))
            header_btn.clicked.connect(partial(self.toggle_template, template_id))
            card_layout.addWidget(header_btn)

            meta_text = format_template_conditions(template)
            if template.get("id", 100) <= 7:
                meta_text += "  •  Built-in"
            meta_label = l10n.localized(QLabel, meta_text)
            meta_label.setStyleSheet("color: #C5CEDB; background: transparent;")
            card_layout.addWidget(meta_label)

            details = QFrame()
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(0, 8, 0, 0)
            details_layout.setSpacing(12)
            form = TemplateFormFrame(details, template)
            details_layout.addWidget(form)

            save_row = QHBoxLayout()
            save_row.addStretch(1)
            save_btn = l10n.localized(QPushButton, l10n.tr('Save'))
            save_btn.setObjectName("primary")
            save_btn.clicked.connect(partial(self.save_template, template_id, form))
            save_row.addWidget(save_btn)
            details_layout.addLayout(save_row)
            details.setVisible(False)
            card_layout.addWidget(details)

            self.card_widgets[template_id] = {
                "card": card,
                "header_btn": header_btn,
                "details": details,
                "template": template,
                "form": form,
                "color_hex": color_hex,
            }
            self._apply_card_state(template_id, expanded=template_id == self.expanded_template_id)
            self.scroll_layout.addWidget(card)
        self.scroll_layout.addStretch(1)

    def _apply_card_state(self, template_id: int, *, expanded: bool) -> None:
        widgets = self.card_widgets.get(template_id)
        if widgets is None:
            return

        template = widgets["template"]
        header_btn = widgets["header_btn"]
        details = widgets["details"]
        color_hex = str(widgets["color_hex"])
        l10n.display(header_btn, 'setText', f'{('▼' if expanded else '▶')} {template['name']}')
        details.setVisible(expanded)
        widgets["card"].setStyleSheet(_template_manager_card_stylesheet(color_hex, expanded))

    def toggle_template(self, template_id: int) -> None:
        if self.expanded_template_id == template_id:
            self._apply_card_state(template_id, expanded=False)
            self.expanded_template_id = None
            return

        if self.expanded_template_id is not None:
            self._apply_card_state(self.expanded_template_id, expanded=False)

        self.expanded_template_id = template_id
        self._apply_card_state(template_id, expanded=True)
        self._scroll_card_into_view(template_id)

    def _scroll_card_into_view(self, template_id: int) -> None:
        """Bring the just-expanded card to the top of the viewport.

        Previously the user had to click a card *and* scroll manually to see
        the form it just revealed. `card.y()` is stale at this point --
        `details.setVisible(True)` above hasn't been laid out yet -- so the
        scroll has to happen after Qt processes that pending layout, not in
        the same call.
        """
        widgets = self.card_widgets.get(template_id)
        if widgets is None:
            return
        card = widgets["card"]

        def _scroll() -> None:
            self.scroll.verticalScrollBar().setValue(card.y())

        # The card owns the deferred geometry read. Closing the manager before
        # the event loop turns must cancel it instead of calling a deleted
        # scrollbar/card wrapper.
        QTimer.singleShot(0, card, _scroll)

    def save_template(self, template_id: int, form: TemplateFormFrame):
        payload = form.get_payload()
        if payload is None:
            QMessageBox.warning(self, l10n.tr('Invalid Template'), l10n.tr('Enter a template name and make sure no minimum is greater than its maximum.'))
            return

        template = next((item for item in self.templates if int(item.get("id", 0)) == template_id), None)
        if template is None:
            return

        payload["id"] = template.get("id")
        if callable(self.on_save):
            try:
                if not self.on_save(template, payload):
                    return
            except Exception as exc:
                QMessageBox.warning(self, l10n.tr('Could Not Save Template'), str(exc))
                return

        for index, existing in enumerate(self.templates):
            if int(existing.get("id", 0)) == template_id:
                self.templates[index] = payload
                break

        self.expanded_template_id = None
        self.build_cards()


class ScoresHelpDialog(QDialog):
    """In-app explanation of score calculation and tier behaviour."""

    def __init__(self, parent=None):
        super().__init__(parent)
        l10n.display(self, 'setWindowTitle', l10n.tr('How Scores Work'))
        self.setModal(True)

        outer = dialog_body(self, title=l10n.tr('How Scores Work'), subtitle=l10n.tr('A step-by-step guide to what the scanner counts and why a map passes or fails.'), width=DIALOG_WIDE, height=DIALOG_TALL)
        scroll, _scroll_content, scroll_layout = _make_scroll_section()
        outer.addWidget(scroll, 1)

        scroll_layout.addWidget(dialog_info_card(l10n.tr('<b>1. What is Score?</b><br><br>Score is one number that represents how valuable the generated map is according to <i>your</i> settings. The scanner counts Moais, Shady Guys, Boss Curses, Magnet Shrines, and Challenges. Each count is converted into points, then all points are added together.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>2. What does each Shrine Points value mean?</b><br><br>The number beside a shrine is the amount added for <b>each</b> one found on the map.<br><br>&bull; <b>Positive value:</b> you want this shrine. For example, Moais = 3 means every Moai adds 3 points. Four Moais add 12.<br>&bull; <b>Zero:</b> this shrine does not change Score. It is still shown in map statistics, but whether the map has zero or ten makes no difference to Scores mode.<br>&bull; <b>Negative value:</b> you do not want this shrine. For example, Challenges = -3 means every Challenge removes 3 points. Two Challenges remove 6.<br><br>All five Shrine Points fields accept positive, zero, and negative values.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>3. How is the base score calculated?</b><br><br>For every shrine type, the scanner multiplies the map count by its configured Shrine Points value:<br><br><b>Base Score =</b><br>(Moais &times; Moai points)<br>+ (Shady Guys &times; Shady points)<br>+ (Boss Curses &times; Boss points)<br>+ (Magnet Shrines &times; Magnet points)<br>+ (Challenges &times; Challenge points)<br><br>Negative results are simply subtracted. A penalty is <b>soft</b>: it lowers the number, but it never rejects a map by itself. Enough positive shrines can compensate for it.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>4. How are Magnet Shrines counted?</b><br><br>Every Magnet Shrine uses the configured Magnet points value. Positive values reward every Magnet, zero ignores them, and negative values penalize every Magnet. There is no two-Magnet cap.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>5. When is the Microwave multiplier applied?</b><br><br>The scanner first finishes the entire Base Score calculation, including every reward and penalty. Only then is the whole result multiplied by the Microwave value.<br><br><b>Final Score = Base Score &times; Microwave Multiplier</b><br><br>This means the multiplier affects penalties too. A Base Score of 24 with a 1.25 multiplier becomes a Final Score of 30.')))
        scroll_layout.addWidget(dialog_info_card(l10n.tr('<b>6. Full example</b><br><br>Settings: Moai = 3, Shady = 2, Boss = 1, Magnet = -1, Challenges = -3, and the two-Microwave multiplier = 1.25.<br><br>Map: 4 Moais, 5 Shady Guys, 3 Boss Curses, 1 Magnet, 0 Challenges, and 2 Microwaves.<br><br>Moais: 4 &times; 3 = 12<br>Shady Guys: 5 &times; 2 = 10<br>Boss Curses: 3 &times; 1 = 3<br>Magnet: 1 &times; -1 = -1<br>Challenges: 0 &times; -3 = 0<br><br>Base Score: 12 + 10 + 3 - 1 + 0 = <b>24</b><br>Final Score: 24 &times; 1.25 = <b>30</b>')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>7. What are thresholds and active tiers?</b><br><br>A threshold is the minimum Final Score needed for a tier. If Light is 14, a map with 13.9 fails Light and a map with 14 passes it.<br><br>Only enabled tiers can stop the scanner. The scanner stops as soon as the map reaches <b>any enabled tier</b>. Enabling Light means a Light-or-better map may stop the scan; enabling every tier does not make the scanner wait specifically for Perfect+.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>8. Extra Perfect and Perfect+ requirements</b><br><br>Reaching the number alone is not always enough:<br><br>&bull; <b>Perfect+:</b> the score must reach its threshold and the map must have at least 2 Microwaves.<br>&bull; <b>Perfect:</b> the score must reach its threshold and the map must have either 2 Microwaves, or 1 Microwave together with at least 8 total Shady Guys + Moais and at least 2 Boss Curses.<br>&bull; <b>Good and Light:</b> only their score threshold is checked.')))
        scroll_layout.addWidget(dialog_card(l10n.tr('<b>9. Automatic vs Manual Thresholds</b><br><br><b>Automatic Thresholds</b> scale the tier targets when you change positive Shrine Points and use the stronger positive Microwave multiplier as the reference. Negative values are excluded from this scaling, so making a penalty stronger never makes the target easier.<br><br>If every Shrine Points value is zero or negative, automatic targets cannot be calculated usefully. The same is true if both Microwave multipliers are zero. Add a positive value or enable <b>Manual Thresholds</b> and enter the tier targets yourself.')))
        scroll_layout.addWidget(dialog_note(l10n.tr('Templates mode is separate. Template maximums are hard conditions; negative Shrine Points in Scores mode are only soft penalties.')))
        scroll_layout.addStretch(1)

        close_btn = l10n.localized(QPushButton, l10n.tr('Got It'))
        close_btn.clicked.connect(self.accept)
        dialog_footer(self, primary=close_btn)


class ScoresSettingsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        l10n.display(self, 'setWindowTitle', l10n.tr('Scores Settings'))
        self.setModal(True)
        self.active_tier_checks: dict[str, QCheckBox] = {}
        self.threshold_entries: dict[str, QLineEdit] = {}
        self.weight_entries: dict[str, QLineEdit] = {}
        self.multiplier_entries: dict[str, QLineEdit] = {}

        outer = dialog_body(self, title=l10n.tr('Scores Settings'), subtitle=l10n.tr('Which tiers count, and what a run has to reach for each.'), width=DIALOG_REGULAR, height=DIALOG_TALL)
        scroll, scroll_content, scroll_layout = _make_scroll_section()
        outer.addWidget(scroll, 1)

        active_group = l10n.localized(QGroupBox, l10n.tr('Active Tiers'))
        active_layout = QVBoxLayout(active_group)
        for tier in ("Light", "Good", "Perfect", "Perfect+"):
            cb = l10n.localized(QCheckBox, tier)
            cb.setChecked(tier in config.SCORES_SYSTEM.get("active_tiers", []))
            cb.setStyleSheet(f"color: {_tier_color(tier)}; font-weight: 700; background: transparent;")
            self.active_tier_checks[tier] = cb
            active_layout.addWidget(cb)
        scroll_layout.addWidget(active_group)

        threshold_group = l10n.localized(QGroupBox, l10n.tr('Thresholds'))
        threshold_layout = QGridLayout(threshold_group)
        self.manual_thresholds_var = l10n.localized(QCheckBox, l10n.tr('Manual Thresholds'))
        self.manual_thresholds_var.setChecked(bool(config.SCORES_SYSTEM.get("manual_thresholds", False)))
        self.manual_thresholds_var.toggled.connect(self.toggle_thresholds_mode)
        threshold_layout.addWidget(self.manual_thresholds_var, 0, 0, 1, 2)
        for row, tier in enumerate(("Light", "Good", "Perfect", "Perfect+"), start=1):
            threshold_layout.addWidget(l10n.localized(QLabel, f'{tier}:'), row, 0)
            entry = QLineEdit(str(config.SCORES_SYSTEM.get("thresholds", {}).get(tier, 0)))
            self.threshold_entries[tier] = entry
            threshold_layout.addWidget(entry, row, 1)
        scroll_layout.addWidget(threshold_group)

        weight_group = l10n.localized(QGroupBox, l10n.tr('Shrine Points'))
        weight_layout = QFormLayout(weight_group)
        point_labels = {'moais': l10n.tr('Moais'), 'shady': l10n.tr('Shady'), 'boss': l10n.tr('Boss'), 'magnet': l10n.tr('Magnet'), 'challenges': l10n.tr('Challenges')}
        for key, label in point_labels.items():
            entry = QLineEdit(str(config.SCORES_SYSTEM.get("weights", {}).get(key, 0)))
            l10n.display(entry, 'setToolTip', l10n.tr('Positive values add score, zero has no effect, and negative values subtract score.'))
            self.weight_entries[key] = entry
            l10n.form_row(weight_layout, f'{label}:', entry)
        points_note = l10n.localized(QLabel, l10n.tr('Positive values add score. Zero means the shrine count does not affect Score. Negative values subtract score.'))
        points_note.setWordWrap(True)
        weight_layout.addRow(points_note)
        scroll_layout.addWidget(weight_group)

        multiplier_group = l10n.localized(QGroupBox, l10n.tr('Microwave Multipliers'))
        multiplier_layout = QFormLayout(multiplier_group)
        for key in ("1", "2"):
            entry = QLineEdit(str(config.SCORES_SYSTEM.get("multipliers", {}).get("microwave", {}).get(key, 1.0)))
            l10n.display(entry, 'setToolTip', l10n.tr('Zero is allowed; negative multipliers are not.'))
            self.multiplier_entries[key] = entry
            l10n.form_row(multiplier_layout, l10n.tr('{p0} Microwave(s):', p0=key), entry)
        multiplier_note = l10n.localized(QLabel, l10n.tr('Zero is allowed and makes maps in that Microwave bucket produce a final Score of 0.'))
        multiplier_note.setWordWrap(True)
        multiplier_layout.addRow(multiplier_note)
        scroll_layout.addWidget(multiplier_group)
        scroll_layout.addStretch(1)

        # Outside the scroll area, not inside it: Save/Reset used to be the
        # last thing in `scroll_layout`, so on a dialog this content-heavy
        # they only came into view after scrolling all the way down. A footer
        # row on `outer` is always visible regardless of scroll position or
        # window size.
        reset_btn = l10n.localized(QPushButton, l10n.tr('Reset to Defaults'))
        reset_btn.clicked.connect(self.reset_to_defaults)
        save_btn = l10n.localized(QPushButton, l10n.tr('Save Settings'))
        save_btn.clicked.connect(self.save)
        dialog_footer(self, primary=save_btn, destructive=reset_btn)
        self.toggle_thresholds_mode()

    def reset_to_defaults(self):
        defaults = config.DEFAULT_SCORES_SYSTEM
        self.manual_thresholds_var.setChecked(bool(defaults.get("manual_thresholds", False)))
        for tier, cb in self.active_tier_checks.items():
            cb.setChecked(tier in defaults.get("active_tiers", []))
        for tier, entry in self.threshold_entries.items():
            l10n.display(entry, 'setText', str(defaults.get('thresholds', {}).get(tier, 0.0)))
        for key, entry in self.weight_entries.items():
            l10n.display(entry, 'setText', str(defaults.get('weights', {}).get(key, 0.0)))
        for key, entry in self.multiplier_entries.items():
            l10n.display(entry, 'setText', str(defaults.get('multipliers', {}).get('microwave', {}).get(key, 1.0)))
        self.toggle_thresholds_mode()

    def auto_update_thresholds(self):
        thresholds = config.calculate_auto_thresholds(
            {key: _safe_float(entry.text(), 0.0) for key, entry in self.weight_entries.items()},
            {"microwave": {key: _safe_float(entry.text(), 1.0) for key, entry in self.multiplier_entries.items()}},
        )
        for tier, entry in self.threshold_entries.items():
            l10n.display(entry, 'setText', str(thresholds.get(tier, 0.0)))

    def toggle_thresholds_mode(self):
        manual = self.manual_thresholds_var.isChecked()
        if not manual:
            self.auto_update_thresholds()
        for entry in self.threshold_entries.values():
            entry.setEnabled(manual)

    def save(self):
        active_tiers = [tier for tier, cb in self.active_tier_checks.items() if cb.isChecked()]
        weights = {key: _safe_float(entry.text(), 0.0) for key, entry in self.weight_entries.items()}
        multipliers = {key: _safe_float(entry.text(), 1.0) for key, entry in self.multiplier_entries.items()}
        manual_thresholds = self.manual_thresholds_var.isChecked()

        if any(value < 0 for value in multipliers.values()):
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('Microwave multipliers cannot be negative.'))
            return
        if not manual_thresholds and not any(value > 0 for value in weights.values()):
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('Automatic thresholds need at least one positive Shrine Points value. Add a positive value or enable Manual Thresholds.'))
            return
        if not manual_thresholds and not any(value > 0 for value in multipliers.values()):
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('Automatic thresholds need at least one positive Microwave multiplier. Add a positive multiplier or enable Manual Thresholds.'))
            return

        scores_system = {
            "manual_thresholds": manual_thresholds,
            "base_target_score": config.SCORES_SYSTEM.get("base_target_score", 30.0),
            "weights": weights,
            "multipliers": {
                "microwave": multipliers,
            },
            "thresholds": {tier: _safe_float(entry.text(), 0.0) for tier, entry in self.threshold_entries.items()},
            "active_tiers": active_tiers,
        }

        if not scores_system["manual_thresholds"]:
            scores_system["thresholds"] = config.calculate_auto_thresholds(
                scores_system["weights"],
                scores_system["multipliers"],
            )

        previous_scores = config.SCORES_SYSTEM
        previous_config = config.user_config.get(
            "SCORES_SYSTEM", _MISSING_CONFIG_VALUE
        )
        config.SCORES_SYSTEM = scores_system
        config.user_config["SCORES_SYSTEM"] = scores_system
        error = _save_current_config_error()
        if error is not None:
            config.SCORES_SYSTEM = previous_scores
            _restore_config_key("SCORES_SYSTEM", previous_config)
            QMessageBox.warning(self, l10n.tr('Could Not Save Settings'), _config_rollback_message(error))
            return
        self.accept()


class DeleteDialog(QDialog):
    def __init__(self, parent, templates):
        super().__init__(parent)
        self.templates = list(templates)
        self.checks: dict[int, QCheckBox] = {}
        l10n.display(self, 'setWindowTitle', l10n.tr('Delete Templates'))
        layout = dialog_body(self, title=l10n.tr('Delete Templates'), subtitle=l10n.tr('Tick templates to remove. Built-ins can be restored later.'), width=DIALOG_REGULAR)
        scroll, _content, scroll_layout = _make_scroll_section()
        layout.addWidget(scroll, 1)
        builtin_ids = {template.get("id") for template in config.DEFAULT_TEMPLATES}
        for template in self.templates:
            suffix = l10n.tr('  •  Built-in') if template.get('id') in builtin_ids else ''
            cb = l10n.localized(QCheckBox, f'{template['name']}{suffix}')
            self.checks[template["id"]] = cb
            scroll_layout.addWidget(cb)
        if not self.templates:
            empty_label = l10n.localized(QLabel, l10n.tr('No templates in the list.'))
            empty_label.setObjectName("dialogNote")
            scroll_layout.addWidget(empty_label)
        scroll_layout.addStretch(1)
        delete_btn = l10n.localized(QPushButton, l10n.tr('Delete Selected'))
        delete_btn.clicked.connect(self.delete)
        restore_btn = l10n.localized(QPushButton, l10n.tr('Restore Built-ins'))
        restore_btn.setEnabled(bool(self._missing_builtins()))
        restore_btn.clicked.connect(self.restore_builtins)
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.reject)
        # `QDialogButtonBox` is gone with it: it put Delete next to Cancel and
        # ordered them by platform convention, which is the one thing a shared
        # footer cannot let a dialog decide for itself.
        dialog_footer(
            self,
            secondary=cancel_btn,
            destructive=delete_btn,
            leading=restore_btn,
        )

    def _missing_builtins(self) -> list[dict]:
        current_ids = {template.get("id") for template in config.TEMPLATES}
        return [
            dict(template)
            for template in config.DEFAULT_TEMPLATES
            if template.get("id") not in current_ids
        ]

    def restore_builtins(self):
        missing = self._missing_builtins()
        if not missing:
            return
        # Restored rows are intentionally inactive: restoring appearance should
        # not change what a running scanner accepts without an explicit check.
        previous_templates = config.TEMPLATES
        previous_config = config.user_config.get(
            "TEMPLATES", _MISSING_CONFIG_VALUE
        )
        config.TEMPLATES = list(config.TEMPLATES) + missing
        config.user_config["TEMPLATES"] = config.TEMPLATES
        error = _save_current_config_error()
        if error is not None:
            config.TEMPLATES = previous_templates
            _restore_config_key("TEMPLATES", previous_config)
            QMessageBox.warning(self, l10n.tr('Could Not Restore Templates'), _config_rollback_message(error))
            return
        self.accept()

    def delete(self):
        to_delete = {template_id for template_id, cb in self.checks.items() if cb.isChecked()}
        if not to_delete:
            self.reject()
            return
        previous_templates = config.TEMPLATES
        previous_active = config.ACTIVE_TEMPLATES
        previous_templates_config = config.user_config.get(
            "TEMPLATES", _MISSING_CONFIG_VALUE
        )
        previous_active_config = config.user_config.get(
            "ACTIVE_TEMPLATES", _MISSING_CONFIG_VALUE
        )
        config.TEMPLATES = [t for t in config.TEMPLATES if t.get("id") not in to_delete]
        config.user_config["TEMPLATES"] = config.TEMPLATES
        config.ACTIVE_TEMPLATES = [
            name for name in config.ACTIVE_TEMPLATES
            if name in {template["name"] for template in config.TEMPLATES}
        ]
        config.user_config["ACTIVE_TEMPLATES"] = config.ACTIVE_TEMPLATES
        error = _save_current_config_error()
        if error is not None:
            config.TEMPLATES = previous_templates
            config.ACTIVE_TEMPLATES = previous_active
            _restore_config_key("TEMPLATES", previous_templates_config)
            _restore_config_key("ACTIVE_TEMPLATES", previous_active_config)
            QMessageBox.warning(self, l10n.tr('Could Not Delete Templates'), _config_rollback_message(error))
            return
        self.accept()


class ConfirmDeleteRecordingDialog(QDialog):
    def __init__(self, parent, recording_name: str):
        super().__init__(parent)
        self.result = False
        l10n.display(self, 'setWindowTitle', l10n.tr('Delete Recording'))
        self.setModal(True)
        layout = dialog_body(self, title=l10n.tr('Delete recording?'), width=DIALOG_COMPACT)
        name = l10n.localized(QLabel, str(recording_name))
        name.setObjectName("dialogSubject")
        name.setWordWrap(True)
        layout.addWidget(name)
        layout.addWidget(dialog_note(l10n.tr('This cannot be undone.')))
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.cancel)
        confirm_btn = l10n.localized(QPushButton, l10n.tr('Delete'))
        confirm_btn.clicked.connect(self.confirm)
        dialog_footer(self, secondary=cancel_btn, destructive=confirm_btn)

    def confirm(self):
        self.result = True
        self.accept()

    def cancel(self):
        self.result = False
        self.reject()


class CleanupRecordingsDialog(QDialog):
    """Confirm deleting every recording shorter than the auto-filter's threshold.

    The threshold is pre-filled from the library's "don't keep runs shorter
    than N" setting rather than defaulting to a hard-coded ``2``. They were two
    numbers for one question, and the pair disagreed by construction: the
    recorder discarded at one threshold while this dialog proposed another.
    Editable still, because "clean up harder than I record" is a real one-off.
    """

    def __init__(
        self,
        parent,
        *,
        default_threshold: int | None = None,
        recordings=(),
    ):
        super().__init__(parent)
        self.threshold: int | None = None
        self.recordings = tuple(recordings)
        l10n.display(self, 'setWindowTitle', l10n.tr('Clean Recordings'))
        self.setModal(True)
        layout = dialog_body(self, title=l10n.tr('Clean up recordings'), subtitle=l10n.tr('Removes recordings below the count. Recovered recordings are excluded.'), width=DIALOG_COMPACT)
        if default_threshold is None:
            default_threshold = DEFAULT_MINIMUM_SNAPSHOT_COUNT
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        self.threshold_entry = QLineEdit(str(max(0, int(default_threshold))))
        l10n.form_row(form, l10n.tr('Fewer snapshots than:'), self.threshold_entry)
        layout.addLayout(form)
        layout.addWidget(dialog_note(l10n.tr('This cannot be undone.')))
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.reject)
        self.confirm_btn = l10n.localized(QPushButton, l10n.tr('Remove'))
        self.confirm_btn.clicked.connect(self.confirm)
        self.threshold_entry.textChanged.connect(self._refresh_removal_count)
        dialog_footer(self, secondary=cancel_btn, destructive=self.confirm_btn)
        self._refresh_removal_count()

    def _refresh_removal_count(self, _text: str = "") -> None:
        try:
            threshold = int(float(_read_text(self.threshold_entry)))
        except ValueError:
            l10n.display(self.confirm_btn, 'setText', l10n.tr('Remove'))
            self.confirm_btn.setEnabled(False)
            return

        if threshold < 0:
            l10n.display(self.confirm_btn, 'setText', l10n.tr('Remove'))
            self.confirm_btn.setEnabled(False)
            return

        count = sum(
            1
            for recording in self.recordings
            if int(recording.snapshot_count) < threshold
        )
        l10n.display(self.confirm_btn, 'setText', l10n.tr('Remove recordings ({count})', count=count))
        self.confirm_btn.setEnabled(count > 0)

    def confirm(self):
        try:
            threshold = int(float(_read_text(self.threshold_entry)))
        except ValueError:
            QMessageBox.warning(self, l10n.tr('Invalid Count'), l10n.tr('Please enter a valid snapshot count.'))
            return
        if threshold < 0:
            QMessageBox.warning(self, l10n.tr('Invalid Count'), l10n.tr('Snapshot count cannot be negative.'))
            return
        self.threshold = threshold
        self.accept()


class RerollWarningDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.result = False
        self.dont_show_again = False
        l10n.display(self, 'setWindowTitle', l10n.tr('Auto-Reroll Confirmation'))
        self.setModal(True)

        layout = dialog_body(self, title=l10n.tr('Confirm Auto-Reroll Start'), width=DIALOG_REGULAR)
        layout.addWidget(dialog_card(l10n.tr('This button is only required for the Auto-Reroll map mode. Pressing OK will launch the automatic loop to monitor your runs and execute restarts until a matching target map is found.<br><br>For more details, please open the Help (?).')))
        layout.addWidget(dialog_note(l10n.tr('All other background features (Live Stats, VOD recordings and the OBS overlay) work automatically and do not require this loop.')))
        layout.addStretch(1)

        self.checkbox = l10n.localized(QCheckBox, l10n.tr("Don't show this again"))
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.cancel)
        confirm_btn = l10n.localized(QPushButton, l10n.tr('OK'))
        confirm_btn.clicked.connect(self.confirm)
        dialog_footer(
            self, primary=confirm_btn, secondary=cancel_btn, leading=self.checkbox
        )

    def confirm(self):
        self.result = True
        self.dont_show_again = self.checkbox.isChecked()
        self.accept()

    def cancel(self):
        self.result = False
        self.dont_show_again = False
        self.reject()


class ObsRecordingReminderDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        l10n.display(self, 'setWindowTitle', l10n.tr('OBS Recording Reminder'))
        self.setModal(True)

        layout = dialog_body(self, title=l10n.tr('OBS Recording Reminder'), width=DIALOG_REGULAR)
        layout.addWidget(dialog_card(l10n.tr('If this run is for leaderboard verification or YouTube, make sure OBS recording is started before beginning the run.')))
        layout.addWidget(dialog_note(l10n.tr('This reminder can be switched off at any time in Settings.')))
        layout.addStretch(1)

        ok_btn = l10n.localized(QPushButton, l10n.tr('OK'))
        ok_btn.clicked.connect(self.accept)
        dialog_footer(self, primary=ok_btn)


class GameResetTimeNoticeDialog(QDialog):
    """App-styled, explicit outcome of the verified Reset Speed transaction."""

    def __init__(
        self,
        parent,
        *,
        saved: bool,
        reason: str = "",
        scanner_hold: float | None = None,
        game_value: float | None = None,
        margin: float | None = None,
        game_updated: bool = True,
    ):
        super().__init__(parent)
        self.setModal(True)

        if saved:
            l10n.display(self, 'setWindowTitle', l10n.tr('Settings Saved'))
            layout = dialog_body(self, title=l10n.tr('Reset hold saved'), width=DIALOG_REGULAR)
            value_summary = ""
            if scanner_hold is not None and game_value is not None and margin is not None:
                value_summary = (
                    f"<br><br><b>BonkScanner hold:</b> {scanner_hold:.2f} s"
                    f"<br><b>Game-file threshold:</b> {game_value:.2f} s"
                    f"<br><b>Minimum extra hold time:</b> {margin:.2f} s"
                    f"<br><b>Actual extra hold time:</b> {max(0.0, scanner_hold - game_value):.2f} s"
                )
            if game_updated:
                detail = (
                    "Both config files were saved and verified."
                    f"{value_summary}"
                    "<br><br>The value will be active the next time Megabonk starts."
                )
            else:
                detail = (
                    "The key hold was saved and applies to the next reset. "
                    "Megabonk's config was not changed."
                    f"{value_summary}"
                )
            layout.addWidget(dialog_info_card(detail))
        else:
            l10n.display(self, 'setWindowTitle', l10n.tr('Settings Not Saved'))
            layout = dialog_body(self, title=l10n.tr('Could not save settings'), width=DIALOG_REGULAR)
            layout.addWidget(dialog_card(l10n.tr('Your Settings changes were not applied. The save was blocked or could not be verified.<br><br><b>Reason:</b> {p0}<br><br>Correct the problem and press Save again.', p0=html.escape(reason or 'The change could not be verified.'))))

        ok_btn = l10n.localized(QPushButton, l10n.tr('OK'))
        ok_btn.clicked.connect(self.accept)
        dialog_footer(self, primary=ok_btn)


class TwitchCommandsHelpDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.dont_show_again = False
        l10n.display(self, 'setWindowTitle', l10n.tr('Twitch Command Aliases'))
        self.setModal(True)

        layout = dialog_body(self, title=l10n.tr('!bonkhelp aliases'), subtitle=l10n.tr('All four produce the same response; viewers can use any of them.'), width=DIALOG_REGULAR)
        layout.addWidget(dialog_card(l10n.tr('<b>!bonkhelp</b> &nbsp;·&nbsp; <b>!bonkcmds</b> &nbsp;·&nbsp; <b>!bonkcommands</b> &nbsp;·&nbsp; <b>!bhelp</b>')))
        layout.addStretch(1)

        self.checkbox = l10n.localized(QCheckBox, l10n.tr("Don't show this again"))
        ok_btn = l10n.localized(QPushButton, l10n.tr('OK'))
        ok_btn.clicked.connect(self.confirm)
        dialog_footer(self, primary=ok_btn, leading=self.checkbox)

    def confirm(self):
        self.dont_show_again = self.checkbox.isChecked()
        self.accept()


class HelpDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        l10n.display(self, 'setWindowTitle', l10n.tr('BonkScanner Help'))

        layout = dialog_body(self, title=l10n.tr('Quick Help'), subtitle=l10n.tr('Practical notes on the main features, common workflows and the behaviour that is not obvious.'), width=DIALOG_WIDE, height=DIALOG_TALL)

        tabs = QTabWidget()
        filenames = {"en": "eng", "uk": "ukr", "ru": "ru", "fr": "fr", "es": "es", "de": "de", "pt": "pt"}
        self._help_tabs = tabs
        self._help_sources = []
        for code, caption in SUPPORTED_LANGUAGES.items():
            path = f"media/help/help_{filenames[code]}.txt"
            fallback = l10n.tr("Help file could not be loaded: {path}", path=path)
            self._help_sources.append((path, fallback))
            tabs.addTab(QWidget(), caption)
        tabs.setCurrentIndex(list(SUPPORTED_LANGUAGES).index(localization().translator.language))
        tabs.currentChanged.connect(self._load_language_tab)
        self._load_language_tab(tabs.currentIndex())
        layout.addWidget(tabs, 1)

        close_btn = l10n.localized(QPushButton, l10n.tr('Close'))
        close_btn.clicked.connect(self.accept)
        dialog_footer(self, secondary=close_btn)

    def _load_language_tab(self, index: int) -> None:
        tab = self._help_tabs.widget(index)
        if tab is None or tab.layout() is not None:
            return
        path, fallback = self._help_sources[index]
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        content = QTextEdit(tab)
        content.setReadOnly(True)
        l10n.display(content, 'setHtml', self._render_help_html(self._load_help_text(path, str(fallback))))
        layout.addWidget(content)

    @staticmethod
    def _load_help_text(relative_path: str, fallback_text: str) -> str:
        help_path = Path(resource_path(relative_path))
        try:
            return help_path.read_text(encoding="utf-8")
        except OSError:
            return fallback_text

    @staticmethod
    def _render_help_html(text: str) -> str:
        lines = text.splitlines()
        parts = [
            "<div style='font-size:13px; line-height:1.5; color:#DCE4EF;'>",
        ]
        in_list = False
        in_numbered_list = False

        def close_lists() -> None:
            nonlocal in_list, in_numbered_list
            if in_list:
                parts.append("</ul>")
                in_list = False
            if in_numbered_list:
                parts.append("</ol>")
                in_numbered_list = False

        for index, raw_line in enumerate(lines):
            line = raw_line.rstrip()
            stripped = line.strip()
            next_line = lines[index + 1].rstrip() if index + 1 < len(lines) else ""

            if not stripped:
                close_lists()
                parts.append("<div style='height:8px;'></div>")
                continue

            if set(stripped) == {"="} or set(stripped) == {"-"}:
                continue

            escaped = HelpDialog._format_inline_help_text(stripped)

            if next_line and set(next_line.strip()) == {"="}:
                close_lists()
                parts.append(
                    f"<h2 style='color:#F3F4F6; margin:0 0 10px 0; font-size:20px;'>{escaped}</h2>"
                )
                continue

            if next_line and set(next_line.strip()) == {"-"}:
                close_lists()
                parts.append(
                    f"<h3 style='color:#D7BF72; margin:10px 0 6px 0; font-size:16px;'>{escaped}</h3>"
                )
                continue

            if stripped.startswith("- "):
                if in_numbered_list:
                    parts.append("</ol>")
                    in_numbered_list = False
                if not in_list:
                    parts.append("<ul style='margin:2px 0 10px 18px; padding-left:12px;'>")
                    in_list = True
                parts.append(f"<li style='margin-bottom:4px;'>{HelpDialog._format_inline_help_text(stripped[2:])}</li>")
                continue

            if re.match(r"^\d+\.\s+", stripped):
                if in_list:
                    parts.append("</ul>")
                    in_list = False
                if not in_numbered_list:
                    parts.append("<ol style='margin:2px 0 10px 18px; padding-left:12px;'>")
                    in_numbered_list = True
                item_text = re.sub(r"^\d+\.\s+", "", stripped, count=1)
                parts.append(f"<li style='margin-bottom:4px;'>{HelpDialog._format_inline_help_text(item_text)}</li>")
                continue

            close_lists()
            parts.append(f"<p style='margin:0 0 8px 0;'>{escaped}</p>")

        close_lists()
        parts.append("</div>")
        return "".join(parts)

    @staticmethod
    def _format_inline_help_text(text: str) -> str:
        escaped = html.escape(text)
        return re.sub(
            r"`([^`]+)`",
            r"<span style='background:#162133; color:#B9D9FF; border:1px solid #29415A; border-radius:4px; padding:1px 4px;'>\1</span>",
            escaped,
        )

    @staticmethod
    def _fallback_ru_text() -> str:
        return "Файл справки не найден.\n\nПроверьте наличие media/help/help_ru.txt рядом с приложением."

    @staticmethod
    def _fallback_eng_text() -> str:
        return "Help file not found.\n\nPlease check that media/help/help_eng.txt is present next to the application."

    @staticmethod
    def _fallback_ukr_text() -> str:
        return "Файл довідки не знайдено.\n\nПеревірте, що media/help/help_ukr.txt знаходиться поруч із застосунком."


#: Every value in the Settings form is two to five characters -- `f6`, `0.10 s`,
#: `30 s`. Capped so the field says so; before this they ran the width of the
#: window and the dialog read as six long boxes holding almost nothing.
_SETTINGS_FIELD_WIDTH = 130

#: Enough for `Snapshot every:`, the longest caption in the form. Fixed rather
#: than sized to content so the two pairs on a line start their fields at the
#: same x -- otherwise each column is as wide as its own longest label and the
#: fields step sideways from row to row.
_SETTINGS_LABEL_WIDTH = 120


def _settings_group_label(text: str) -> QLabel:
    label = l10n.localized(QLabel, l10n.transform(text, str.upper))
    label.setObjectName("sectionEyebrow")
    return label


def _settings_grid(rows) -> QGridLayout:
    """Label-and-field pairs, two pairs per line.

    A `QFormLayout` cannot do this: it is one column of rows by construction, so
    four two-character hotkeys took four full lines of a 560px window.
    """
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(8)
    for index, (caption, field) in enumerate(rows):
        row, column = divmod(index, 2)
        label = l10n.localized(QLabel, l10n.preserve(caption))
        label.setObjectName("rowLabel")
        # Left-aligned, on a column wide enough for the longest caption, so the
        # labels share the window's left edge with the group headings and the
        # checkboxes. Right-aligning them against the fields instead put a
        # 120px gutter down the left of the dialog with nothing in it.
        label.setMinimumWidth(_SETTINGS_LABEL_WIDTH)
        grid.addWidget(label, row, column * 2, Qt.AlignLeft | Qt.AlignVCenter)
        grid.addWidget(field, row, column * 2 + 1, Qt.AlignLeft | Qt.AlignVCenter)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(3, 1)
    return grid


_SUPPORT_BUTTON_HEIGHT = 32
_SUPPORT_BUTTON_ICON_SIZE = 16


class SettingsDialog(QDialog):
    def __init__(self, parent, master=None):
        super().__init__(parent)
        self.master = master or parent
        self._reloading_general_settings = False
        self._general_settings_dirty = False
        self._localization = localization()
        bind_text(self, "common.settings", method="setWindowTitle")
        self.setModal(True)

        self.settings_header_tabs = QTabBar(self)
        self.settings_header_tabs.setObjectName("SettingsHeaderTabs")
        self.settings_header_tabs.setDrawBase(False)
        self.settings_header_tabs.setExpanding(False)
        self.settings_header_tabs.setUsesScrollButtons(False)
        l10n.tab(self.settings_header_tabs, l10n.tr('General'))
        l10n.tab(self.settings_header_tabs, l10n.tr('Hotkeys'))
        l10n.tab(self.settings_header_tabs, l10n.tr('Restart'))
        l10n.tab(self.settings_header_tabs, l10n.tr('Data'))
        l10n.tab(self.settings_header_tabs, l10n.tr('Support'))
        shell_layout = dialog_body(self, title=l10n.tr('Settings'), header_widget=self.settings_header_tabs, width=DIALOG_REGULAR, height=DIALOG_TALL)

        self.settings_tabs = QTabWidget(self)
        self.settings_tabs.setObjectName("SettingsTabs")

        self.general_settings_page = QWidget(self.settings_tabs)
        self.general_settings_page.setObjectName("GeneralSettingsPage")
        general_page_layout = QVBoxLayout(self.general_settings_page)
        general_page_layout.setContentsMargins(0, 0, 0, 0)
        general_page_layout.setSpacing(12)

        settings_scroll, settings_content, layout = _make_scroll_section()
        settings_scroll.setObjectName("SettingsScroll")
        settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        settings_content.setObjectName("SettingsScrollContent")
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)
        general_page_layout.addWidget(settings_scroll, 1)
        l10n.tab(self.settings_tabs, self.general_settings_page, l10n.tr('General'))

        self.hotkeys_settings_page = QWidget(self.settings_tabs)
        self.hotkeys_settings_page.setObjectName("HotkeysSettingsPage")
        hotkeys_page_layout = QVBoxLayout(self.hotkeys_settings_page)
        hotkeys_page_layout.setContentsMargins(0, 0, 0, 0)
        hotkeys_scroll, _hotkeys_content, hotkeys_layout = _make_scroll_section()
        hotkeys_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hotkeys_page_layout.addWidget(hotkeys_scroll, 1)
        l10n.tab(self.settings_tabs, self.hotkeys_settings_page, l10n.tr('Hotkeys'))

        self.restart_settings_page = QWidget(self.settings_tabs)
        self.restart_settings_page.setObjectName("RestartSettingsPage")
        restart_page_layout = QVBoxLayout(self.restart_settings_page)
        restart_page_layout.setContentsMargins(0, 0, 0, 0)
        restart_page_layout.setSpacing(12)
        restart_scroll, restart_content, restart_layout = _make_scroll_section()
        restart_scroll.setObjectName("RestartSettingsScroll")
        restart_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        restart_content.setObjectName("RestartSettingsScrollContent")
        restart_layout.setContentsMargins(0, 0, 4, 0)
        restart_layout.setSpacing(12)
        restart_page_layout.addWidget(restart_scroll, 1)
        l10n.tab(self.settings_tabs, self.restart_settings_page, l10n.tr('Restart'))

        self.data_storage_page = DataStoragePage(
            request_migration=self._request_data_migration,
            restart_application=self._restart_for_data_migration,
            parent=self.settings_tabs,
        )
        l10n.tab(self.settings_tabs, self.data_storage_page, l10n.tr('Data'))

        self.supporter_access_page = SupporterAccessPage(
            controller=getattr(self.master, "supporter_access", None),
            open_patreon=self.open_patreon_support_page,
            open_crypto=self.open_crypto_support_page,
            open_github=self.open_github_repository_page,
            open_discord=self.open_discord_support_page,
            crypto_enabled=bool(CRYPTO_SUPPORT_URL),
            parent=self.settings_tabs,
        )
        l10n.tab(self.settings_tabs, self.supporter_access_page, l10n.tr('Support'))
        from ui.guides.shortcuts import guide_button
        support_guide = guide_button("premium")
        support_guide.clicked.connect(lambda: self.master.open_quick_guide("premium", owner=self))
        self.supporter_access_page.access_guide_section.layout().addWidget(support_guide)
        self.settings_tabs.tabBar().hide()
        self.settings_header_tabs.currentChanged.connect(
            self.settings_tabs.setCurrentIndex
        )
        self.settings_tabs.currentChanged.connect(
            self.settings_header_tabs.setCurrentIndex
        )
        shell_layout.addWidget(self.settings_tabs, 1)

        # Three groups, two columns, and every field capped. One column of
        # full-width rows was what made this window read as scattered: a field
        # 430px wide holding `f6`, six of them stacked, and 14px between rows
        # to hold them apart. The values here are two to five characters; the
        # width was carrying no information at all.
        self.hotkey_entry = ShortcutRecorder(config.HOTKEY)
        self.reset_hotkey_entry = ShortcutRecorder(config.RESET_HOTKEY)
        self.record_hotkey_entry = ShortcutRecorder(
            getattr(config, "PLAYER_STATS_RECORD_HOTKEY", "f8")
        )
        # The fourth hotkey. It has always existed in config but had no editor
        # anywhere, so changing it meant hand-editing config.json. It is edited
        # on the In-Game Overlay tab too, deliberately -- the tab is where you
        # read what the key is -- and `save` below tells that tab it changed.
        self.overlay_edit_hotkey_entry = ShortcutRecorder(
            str(getattr(config, "IN_GAME_OVERLAY_EDIT_HOTKEY", "f9"))
        )
        for entry in (
            self.hotkey_entry,
            self.reset_hotkey_entry,
            self.record_hotkey_entry,
            self.overlay_edit_hotkey_entry,
        ):
            entry.setMaximumWidth(_SETTINGS_FIELD_WIDTH)

        layout.addWidget(_settings_group_label(l10n.tr('Appearance')))
        self.theme_selector = ThemeSelector(self.master)
        self.theme_selector.setMaximumWidth(_SETTINGS_FIELD_WIDTH)
        appearance_form = QFormLayout()
        l10n.form_row(appearance_form, l10n.tr('Design:'), self.theme_selector)
        layout.addLayout(appearance_form)

        language_heading = _settings_group_label("")
        bind_text(language_heading, "settings.interface")
        layout.addWidget(language_heading)
        self.language_selector = LanguageSelector()
        language_label = QLabel()
        bind_text(language_label, "settings.language")
        language_form = QFormLayout()
        language_form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        l10n.form_row(language_form, language_label, self.language_selector)
        self.game_language_selector = GameLanguageSelector()
        game_language_label = QLabel()
        bind_text(game_language_label, "settings.game_language")
        l10n.form_row(language_form, game_language_label, self.game_language_selector)
        layout.addLayout(language_form)
        language_note = QLabel()
        language_note.setObjectName("dialogHint")
        language_note.setWordWrap(True)
        bind_text(language_note, "settings.language_scope")
        layout.addWidget(language_note)

        hotkeys_layout.addWidget(_settings_group_label(l10n.tr('Hotkeys')))
        hotkeys_layout.addLayout(_settings_grid(((l10n.tr('Scan:'), self.hotkey_entry), (l10n.tr('Reset:'), self.reset_hotkey_entry), (l10n.tr('Record:'), self.record_hotkey_entry), (l10n.tr('Overlay layout:'), self.overlay_edit_hotkey_entry))))

        self.reset_hold_safety_margin_entry = ResetTimingInput()
        self.reset_hold_safety_margin_entry.setRange(
            0.0,
            config.MAX_RESET_HOLD_SAFETY_MARGIN,
        )
        self.reset_hold_safety_margin_entry.setSingleStep(0.01)
        self.reset_hold_safety_margin_entry.setDecimals(2)
        self.reset_hold_safety_margin_entry.setValue(
            float(config.RESET_HOLD_SAFETY_MARGIN)
        )
        self.reset_hold_safety_margin_entry.setSuffix(" s")
        self.reset_hold_safety_margin_entry.setMaximumWidth(_SETTINGS_FIELD_WIDTH)
        l10n.display(self.reset_hold_safety_margin_entry, 'setToolTip', l10n.tr("Increase this if resets are missed. Minimum extra time above the game's reset threshold (Safety Margin). Changing this field adjusts the key hold and keeps the current or planned game threshold. Lower values leave less tolerance for timing variation."))

        self.reset_hold_duration_entry = ResetTimingInput()
        self.reset_hold_duration_entry.setRange(
            config.minimum_reset_hold_duration(
                self.reset_hold_safety_margin_entry.value()
            ),
            config.MAX_RESET_HOLD_DURATION,
        )
        self.reset_hold_duration_entry.setSingleStep(0.01)
        self.reset_hold_duration_entry.setDecimals(2)
        self.reset_hold_duration_entry.setValue(float(config.RESET_HOLD_DURATION))
        self.reset_hold_duration_entry.setSuffix(" s")
        self.reset_hold_duration_entry.setMaximumWidth(_SETTINGS_FIELD_WIDTH)
        l10n.display(self.reset_hold_duration_entry, 'setToolTip', l10n.tr('How long BonkScanner physically holds the reset key. Values outside the allowed range stay visible and must be corrected before saving.'))
        self._reset_hold_input_note = ""
        self._timing_save_message = ""
        self._timing_save_error = ""
        self._timing_save_error_tone = "error"
        self.reset_hold_duration_entry.editingFinished.connect(self._refresh_reset_timing_preview)
        self._initial_reset_hold_duration = round(float(config.RESET_HOLD_DURATION), 2)
        self._initial_reset_hold_safety_margin = round(
            float(config.RESET_HOLD_SAFETY_MARGIN),
            2,
        )

        self.reset_game_value_label = QLabel()
        self.reset_game_value_label.setObjectName("rowValueMuted")
        self.reset_game_value_label.setMinimumWidth(_SETTINGS_FIELD_WIDTH)
        l10n.display(self.reset_game_value_label, 'setToolTip', l10n.tr("The quick_reset_time currently saved in Megabonk's config file. It may differ from settings already loaded by the running game."))
        self.reset_game_after_label = QLabel()
        self.reset_game_after_label.setObjectName("rowValue")
        self.reset_game_after_label.setWordWrap(True)
        self.reset_hold_after_label = QLabel()
        self.reset_hold_after_label.setObjectName("rowValue")
        self.reset_hold_after_label.setWordWrap(True)
        self.reset_timing_limits_label = QLabel()
        self.reset_timing_limits_label.setObjectName("dialogHint")
        self.reset_timing_limits_label.setWordWrap(True)
        self.reset_minimum_label = QLabel()
        self.reset_minimum_label.setObjectName("dialogHint")
        self.reset_minimum_label.setWordWrap(True)
        self._preview_margin = self._initial_reset_hold_safety_margin
        self._preview_game_value = None
        self._refreshing_reset_timing = False

        self.record_interval_entry = QSpinBox()
        self.record_interval_entry.setRange(
            0,
            3600,
        )
        self.record_interval_entry.setSingleStep(5)
        self.record_interval_entry.setValue(
            int(
                getattr(
                    config,
                    "PLAYER_STATS_RECORD_INTERVAL_SECONDS",
                    config.DEFAULT_PLAYER_STATS_RECORD_INTERVAL_SECONDS,
                )
            )
        )
        self.record_interval_entry.setSuffix(" s")
        self.record_interval_entry.setMaximumWidth(_SETTINGS_FIELD_WIDTH)
        l10n.display(self.record_interval_entry, 'setToolTip', l10n.tr('Recording snapshots use the full player-state read, which runs every {p0} seconds. Lower input is corrected to that minimum.', p0=config.MIN_RECORDING_SNAPSHOT_INTERVAL_SECONDS))
        self.record_interval_entry.editingFinished.connect(
            self._normalize_record_interval_entry
        )

        self._general_layout = layout
        def guided_option(checkbox, topic):
            guide = guide_button(topic, inline=True)
            guide.clicked.connect(lambda: self.master.open_quick_guide(topic, owner=self))
            row = QHBoxLayout()
            row.setSpacing(7)
            row.addWidget(checkbox, 0, Qt.AlignVCenter)
            row.addWidget(guide, 0, Qt.AlignVCenter)
            row.addStretch(1)
            return row

        restart_premium = PremiumFeatureGroup(
            has_access=False, open_support=lambda: self.show_page("support")
        )
        self.restart_premium_badge = restart_premium.title_badge
        premium_layout = QVBoxLayout(restart_premium)
        premium_layout.setContentsMargins(14, 10, 14, 10)
        premium_layout.setSpacing(6)
        self.native_hook_enabled_var = l10n.localized(QCheckBox, l10n.tr('Background restart (Alt+Tab)'))
        self.native_hook_enabled_var.setObjectName("PremiumFeatureCheck")
        self.native_hook_enabled_var.setChecked(config.NATIVE_HOOK_ENABLED)
        self.native_hook_enabled_var.toggled.connect(self._refresh_restart_access)
        restart_row = guided_option(self.native_hook_enabled_var, "background")
        self.restart_lock_icon = QLabel()
        self.restart_lock_icon.setPixmap(QIcon(resource_path("media/premium_lock.svg")).pixmap(14, 14))
        self.restart_lock_status = l10n.localized(QLabel, l10n.tr('Requires Premium'))
        self.restart_lock_status.setObjectName("PremiumFeatureLockedStatus")
        restart_row.addWidget(self.restart_lock_icon)
        restart_row.addWidget(self.restart_lock_status)
        premium_layout.addLayout(restart_row)
        self.restart_access_notice = l10n.localized(
            QLabel, l10n.tr('Background restart is inactive without Premium. Your game setting hotkeys remain free.')
        )
        self.restart_access_notice.setObjectName("dialogHint")
        self.restart_access_notice.setWordWrap(True)
        premium_layout.addWidget(self.restart_access_notice)
        self.native_hook_hotkeys_enabled_var = l10n.localized(QCheckBox, l10n.tr('Enable game setting hotkeys'))
        self.native_hook_hotkeys_enabled_var.setChecked(config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED)
        hotkeys_layout.addWidget(_settings_group_label(l10n.tr('Game setting hotkeys')))
        hotkeys_layout.addLayout(guided_option(self.native_hook_hotkeys_enabled_var, "game_hotkeys"))
        self.integration_notices = []
        self.integration_recovery_buttons = []
        self.integration_stale_notices = []
        self.integration_restored_notices = []
        for section in (premium_layout, hotkeys_layout):
            notice = l10n.localized(QLabel, l10n.tr('Game setting hotkeys and background restart are off for this session. Keyboard restart is available while MegaBonk is focused.'))
            notice.setObjectName("dialogHint")
            notice.setWordWrap(True)
            notice.setVisible(getattr(self.master, "game_integration_unavailable", False) is True)
            section.addWidget(notice)
            self.integration_notices.append(notice)
            stale_notice = l10n.localized(QLabel, l10n.tr('Close MegaBonk and restart BonkScanner to update the game component.'))
            stale_notice.setObjectName("dialogHint")
            stale_notice.setWordWrap(True)
            section.addWidget(stale_notice)
            self.integration_stale_notices.append(stale_notice)
            restored_notice = l10n.localized(QLabel, l10n.tr('The component was restored. Restart BonkScanner to use Game Integration.'))
            restored_notice.setObjectName("dialogHint")
            restored_notice.setWordWrap(True)
            section.addWidget(restored_notice)
            self.integration_restored_notices.append(restored_notice)
            button = l10n.localized(QPushButton, l10n.tr('Restore Game Integration component'))
            button.setVisible(getattr(self.master, "game_integration_unavailable", False) is True)
            button.clicked.connect(self._restore_game_integration)
            section.addWidget(button, 0, Qt.AlignLeft)
            self.integration_recovery_buttons.append(button)
        self._refresh_integration_recovery()
        native_keys_note = l10n.localized(QLabel, l10n.tr('These shortcuts only work while the MegaBonk window is active.'))
        native_keys_note.setObjectName("dialogHint")
        native_keys_note.setWordWrap(True)
        hotkeys_layout.addWidget(native_keys_note)
        self.toggle_skip_chest_animation_hotkey_entry = ShortcutRecorder(config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY)
        self.toggle_auto_select_upgrades_hotkey_entry = ShortcutRecorder(config.TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY)
        self.toggle_particles_opacity_hotkey_entry = ShortcutRecorder(config.TOGGLE_PARTICLES_OPACITY_HOTKEY)
        hotkeys_layout.addLayout(_settings_grid((
            (l10n.tr('Skip chest animation:'), self.toggle_skip_chest_animation_hotkey_entry),
            (l10n.tr('Auto Level-Up:'), self.toggle_auto_select_upgrades_hotkey_entry),
            (l10n.tr('Particles opacity:'), self.toggle_particles_opacity_hotkey_entry),
        )))
        restart_layout.addWidget(_settings_group_label(l10n.tr('Reset timing')))
        reset_form = QGridLayout()
        reset_form.setColumnStretch(0, 1)
        self.reset_game_value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        reset_form.addWidget(l10n.localized(QLabel, l10n.tr('Reset key hold:')), 0, 0)
        reset_form.addWidget(self.reset_hold_duration_entry, 0, 1)
        game_config_caption = l10n.localized(QLabel, l10n.tr('Game config:'))
        game_config_caption.setObjectName("dialogHint")
        reset_form.addWidget(game_config_caption, 1, 0)
        reset_form.addWidget(self.reset_game_value_label, 1, 1)
        restart_layout.addLayout(reset_form)
        # Retained as internal preview labels for callers inspecting the plan.
        for label in (self.reset_game_after_label, self.reset_hold_after_label):
            label.setParent(self)
            label.hide()
        self.reset_timing_status_label = l10n.localized(QLabel, restart_content)
        self.reset_timing_status_label.setWordWrap(True)
        self.reset_timing_status_label.setTextFormat(Qt.PlainText)
        self.reset_timing_status_label.setObjectName("ResetTimingStatus")
        self.reset_timing_status_label.setMinimumHeight(
            self.reset_timing_status_label.fontMetrics().height() + 20
        )
        self.advanced_reset_timing = CollapsibleSection(l10n.tr('Advanced'), expanded=False)
        advanced_form = QGridLayout()
        advanced_form.setColumnStretch(0, 1)
        advanced_form.addWidget(l10n.localized(QLabel, l10n.tr('Extra hold time:')), 0, 0)
        advanced_form.addWidget(self.reset_hold_safety_margin_entry, 0, 1)
        self.advanced_reset_timing.body_layout.addLayout(advanced_form)
        self.advanced_reset_timing.body_layout.addWidget(self.reset_minimum_label)
        self.reset_timing_hint = dialog_info_card(l10n.tr("Reset key hold includes the game's reset time plus extra hold time.<br><b>Recommended:</b> 0.01 s in the game + 0.05 s extra = 0.06 s key hold."))
        self.reset_timing_hint.setParent(restart_content)
        self.reset_timing_limits_label.setParent(self)
        self.reset_timing_limits_label.hide()
        restart_layout.addWidget(self.advanced_reset_timing)
        self.recommended_reset_btn = l10n.localized(QPushButton, l10n.tr('Use recommended values…'))
        self.recommended_reset_btn.clicked.connect(self._apply_recommended_reset_timing)
        restart_layout.addWidget(_settings_group_label(l10n.tr('Scanning')))
        self.stop_scanning_on_player_movement_var = l10n.localized(QCheckBox, l10n.tr('Stop scanning when player moves'))
        self.stop_scanning_on_player_movement_var.setChecked(
            bool(getattr(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True))
        )
        l10n.display(self.stop_scanning_on_player_movement_var, 'setToolTip', l10n.tr('While Auto-Reroll is active, pressing W, A, S, D or Space pauses it immediately.'))
        restart_layout.addWidget(self.stop_scanning_on_player_movement_var)
        self.force_reset_on_double_tap_var = l10n.localized(
            QCheckBox, l10n.tr('Double-press to skip found maps')
        )
        self.force_reset_on_double_tap_var.setChecked(
            config.user_config.get("FORCE_RESET_ON_DOUBLE_TAP") is True
        )
        l10n.display(
            self.force_reset_on_double_tap_var, 'setToolTip',
            l10n.tr('After the scanner finds a target, press the scan hotkey twice quickly in MegaBonk to reset the run and keep searching.'),
        )
        restart_layout.addWidget(self.force_reset_on_double_tap_var)
        restart_layout.addWidget(restart_premium)

        self.reset_hold_duration_entry.valueChanged.connect(
            self._refresh_reset_timing_preview
        )
        self.reset_hold_safety_margin_entry.valueChanged.connect(
            self._on_reset_margin_changed
        )
        layout.addWidget(_settings_group_label(l10n.tr('Recording')))
        recording_form = QFormLayout()
        l10n.form_row(recording_form, l10n.tr('Snapshot every:'), self.record_interval_entry)
        layout.addLayout(recording_form)

        layout.addWidget(_settings_group_label(l10n.tr('On start')))
        self.auto_start_recording_var = l10n.localized(QCheckBox, l10n.tr('Auto-start recording'))
        self.auto_start_recording_var.setChecked(bool(getattr(config, "AUTO_START_RECORDING", False)))
        layout.addWidget(self.auto_start_recording_var)

        self.show_obs_reminder_on_start_scanner_var = l10n.localized(QCheckBox, l10n.tr('Show OBS reminder on Start Scanner'))
        self.show_obs_reminder_on_start_scanner_var.setChecked(
            bool(getattr(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False))
        )
        layout.addWidget(self.show_obs_reminder_on_start_scanner_var)

        layout.addStretch(1)

        support_card, buttons = self._make_support_card(self.general_settings_page)
        self.patreon_btn, self.crypto_btn, self.github_btn, self.discord_btn = buttons
        general_page_layout.addWidget(support_card)
        hotkeys_layout.addStretch(1)
        restart_layout.addStretch(1)
        restart_layout.addWidget(self.reset_timing_hint)
        restart_layout.addWidget(self.reset_timing_status_label)
        hotkeys_support_card, _ = self._make_support_card(self.hotkeys_settings_page)
        hotkeys_page_layout.addWidget(hotkeys_support_card)
        restart_support_card, _ = self._make_support_card(self.restart_settings_page)
        restart_page_layout.addWidget(restart_support_card)
        data_support_card, _ = self._make_support_card(self.data_storage_page)
        self.data_storage_page.layout().addWidget(data_support_card)

        # Update checking lives in the always-visible footer. Settings keeps one
        # clear job and one primary action instead of duplicating that control.
        self.save_btn = l10n.localized(QPushButton, l10n.tr('Save'))
        self.save_btn.clicked.connect(self._on_primary_action)
        l10n.display(self.save_btn, 'setToolTip', self._localization.text('settings.save_hint'))
        self.cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        self.cancel_btn.clicked.connect(self.reject)
        bind_text(self.cancel_btn, "common.cancel")
        footer = dialog_footer(self, primary=self.save_btn, secondary=self.cancel_btn,
                               leading=self.recommended_reset_btn)
        footer.setProperty("settingsActions", True)
        self.settings_tabs.currentChanged.connect(self._on_settings_tab_changed)

        from ui.shortcut_settings import configure_shortcut_fields
        shortcut_fields = (
            ("Scan", self.hotkey_entry), ("Reset", self.reset_hotkey_entry),
            ("Record", self.record_hotkey_entry), ("Overlay layout", self.overlay_edit_hotkey_entry),
            ("Skip chest animation", self.toggle_skip_chest_animation_hotkey_entry),
            ("Auto Level-Up", self.toggle_auto_select_upgrades_hotkey_entry),
            ("Particles opacity", self.toggle_particles_opacity_hotkey_entry),
        )
        configure_shortcut_fields(self, shortcut_fields)
        restore_shortcuts = QPushButton(l10n.tr('Restore default shortcuts'))
        def restore_default_shortcuts():
            for (_, field), value in zip(shortcut_fields, ("f6", "r", "f8", "f9", "f11", "f10", "f7")):
                field.setText(value)
            self._mark_general_settings_dirty()
        restore_shortcuts.clicked.connect(restore_default_shortcuts)
        hotkeys_layout.insertWidget(hotkeys_layout.count() - 1, restore_shortcuts)

        for entry in (
            self.hotkey_entry,
            self.reset_hotkey_entry,
            self.record_hotkey_entry,
            self.overlay_edit_hotkey_entry,
            self.toggle_skip_chest_animation_hotkey_entry,
            self.toggle_auto_select_upgrades_hotkey_entry,
            self.toggle_particles_opacity_hotkey_entry,
        ):
            entry.textChanged.connect(self._mark_general_settings_dirty)
        for spinbox in (
            self.reset_hold_duration_entry,
            self.reset_hold_safety_margin_entry,
            self.record_interval_entry,
        ):
            spinbox.valueChanged.connect(self._mark_general_settings_dirty)
        self.theme_selector.currentIndexChanged.connect(self._mark_general_settings_dirty)
        self.language_selector.currentIndexChanged.connect(self._mark_general_settings_dirty)
        self.game_language_selector.currentIndexChanged.connect(self._mark_general_settings_dirty)
        for checkbox in (
            self.stop_scanning_on_player_movement_var,
            self.force_reset_on_double_tap_var,
            self.auto_start_recording_var,
            self.show_obs_reminder_on_start_scanner_var,
            self.native_hook_enabled_var,
            self.native_hook_hotkeys_enabled_var,
        ):
            checkbox.clicked.connect(self._mark_general_settings_dirty)
        for entry in (self.reset_hold_duration_entry, self.reset_hold_safety_margin_entry):
            entry.textEdited.connect(self._on_reset_text_edited)
            entry.editingFinished.connect(self._refresh_reset_timing_preview)
        for button in self.findChildren(QPushButton):
            button.setDefault(False)
            button.setAutoDefault(False)
        self._on_settings_tab_changed(self.settings_tabs.currentIndex())
        self.reset_timing_timer = QTimer(self)
        self.reset_timing_timer.setInterval(1000)
        self.reset_timing_timer.timeout.connect(self._refresh_live_reset_timing)
        self.reset_timing_timer.timeout.connect(self._refresh_restart_access)

        self._localization.changed.connect(self._retranslate_localized_ui)
        self._retranslate_localized_ui()

    def _retranslate_localized_ui(self) -> None:
        for index, key in enumerate(("general", "hotkeys", "restart", "data", "support")):
            caption = self._localization.text(f"settings.{key}")
            self.settings_header_tabs.setTabText(index, caption)
            self.settings_tabs.setTabText(index, caption)
        # Navigation must fit longer translations as well as English.
        fit_dialog_header(self, self.settings_header_tabs)
        self._on_settings_tab_changed(self.settings_tabs.currentIndex())

    def _make_support_card(self, parent: QWidget):
        support_card = QFrame(parent)
        support_card.setObjectName("card")
        support_layout = QVBoxLayout(support_card)
        support_layout.setContentsMargins(12, 10, 12, 12)
        support_layout.setSpacing(8)

        support_label = l10n.localized(QLabel, l10n.tr('Support'), support_card)
        support_label.setObjectName("SupportSectionLabel")
        support_layout.addWidget(support_label)

        support_note = l10n.localized(QLabel, l10n.tr('Support the project or join the BonkScanner community.'), support_card)
        support_note.setObjectName("SupportSectionNote")
        support_note.setWordWrap(True)
        support_layout.addWidget(support_note)

        support_button_row = QHBoxLayout()
        support_button_row.setContentsMargins(0, 0, 0, 0)
        support_button_row.setSpacing(8)
        patreon_btn = self._compact_support_button(
            "Patreon",
            "PatreonButton",
            PATREON_ICON_PATH,
            self.open_patreon_support_page,
        )
        crypto_btn = self._compact_support_button(
            "Crypto",
            "CryptoButton",
            CRYPTO_ICON_PATH,
            self.open_crypto_support_page,
        )
        github_btn = self._compact_support_button(
            "GitHub",
            "GithubButton",
            GITHUB_ICON_PATH,
            self.open_github_repository_page,
        )
        discord_btn = self._compact_support_button(
            "Discord",
            "DiscordButton",
            DISCORD_ICON_PATH,
            self.open_discord_support_page,
        )
        crypto_btn.setEnabled(bool(CRYPTO_SUPPORT_URL))
        if not CRYPTO_SUPPORT_URL:
            l10n.display(crypto_btn, 'setToolTip', l10n.tr('Crypto support page is coming soon.'))
        for button in (
            patreon_btn,
            crypto_btn,
            github_btn,
            discord_btn,
        ):
            support_button_row.addWidget(button, 1)
        support_layout.addLayout(support_button_row)
        return support_card, (patreon_btn, crypto_btn, github_btn, discord_btn)

    @staticmethod
    def _compact_support_button(
        text: str,
        object_name: str,
        icon_path: str,
        callback,
    ) -> QPushButton:
        button = l10n.localized(QPushButton, text)
        button.setObjectName(object_name)
        button.setIcon(QIcon(resource_path(icon_path)))
        button.setIconSize(
            QSize(_SUPPORT_BUTTON_ICON_SIZE, _SUPPORT_BUTTON_ICON_SIZE)
        )
        button.setProperty("class", "SupportPlatformButton")
        button.setProperty("settingsSupportAction", "true")
        button.setFixedHeight(_SUPPORT_BUTTON_HEIGHT)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        button.clicked.connect(callback)
        return button

    def show_page(self, page: str) -> None:
        """Select a Settings page for shortcuts such as the header badge."""
        normalized = str(page or "").strip().lower()
        target = (
            self.supporter_access_page
            if normalized == "support"
            else self.data_storage_page
            if normalized == "data"
            else self.hotkeys_settings_page
            if normalized in ("hotkeys", "controls")
            else self.restart_settings_page
            if normalized in ("restart", "restarts")
            else self.general_settings_page
        )
        self.settings_tabs.setCurrentWidget(target)
        if target is self.supporter_access_page:
            QTimer.singleShot(0, self.supporter_access_page.focus_primary_action)

    def _refresh_restart_access(self) -> None:
        # Settings is reused. A cached grant can also expire while the
        # dialog stays open without producing a subscription event.
        check = getattr(self.master, "has_premium_feature", None)
        allowed = callable(check) and bool(check("native_hook"))
        state = "active" if allowed else "locked"
        if self.restart_premium_badge.property("premiumState") != state:
            self.restart_premium_badge.set_access_state(allowed)
        # Never erase a saved preference. Allow users to turn it off
        # after expiry, but only Premium users can turn it back on.
        box = self.native_hook_enabled_var
        box.setEnabled(allowed or box.isChecked())
        self.restart_lock_icon.setVisible(not allowed)
        self.restart_lock_status.setVisible(not allowed)
        self.restart_access_notice.setVisible(
            box.isChecked() and not allowed and self.integration_notices[0].isHidden()
        )

    def show_integration_unavailable(self) -> None:
        self.restart_access_notice.hide()
        for notice in self.integration_notices:
            notice.show()
        self._refresh_integration_recovery()

    def _refresh_integration_recovery(self) -> None:
        unavailable = getattr(self.master, "game_integration_unavailable", False) is True
        restored = getattr(self.master, "game_integration_restored", False) is True
        stale = getattr(self.master, "game_integration_stale", False) is True
        for notice in self.integration_stale_notices:
            notice.setVisible(unavailable and stale)
        for notice in self.integration_restored_notices:
            notice.setVisible(unavailable and restored)
        for button in self.integration_recovery_buttons:
            button.setVisible(unavailable and not stale)
            button.setEnabled(not restored and not bool(config.profile_read_only_reason()))

    def _restore_game_integration(self) -> None:
        if (getattr(self.master, "game_integration_unavailable", False) is not True
                or getattr(self.master, "game_integration_restored", False) is True
                or getattr(self.master, "game_integration_stale", False) is True
                or config.profile_read_only_reason()):
            self._refresh_integration_recovery()
            return
        if not ask_app_confirmation(
            self, title=l10n.tr('Restore Game Integration component?'),
            subtitle=l10n.tr('Game Integration'),
            message=l10n.tr('Review your security software’s protection history and decision before restoring the component. Restore it only if you trust and allow it.'),
            confirm_text=l10n.tr('Restore component'),
            note=l10n.tr('Restart BonkScanner after restoration to use Game Integration.'),
        ):
            return
        # The profile could become read-only while the confirmation is open.
        if config.profile_read_only_reason():
            self._refresh_integration_recovery()
            return
        try:
            config.restore_game_integration_component()
        except Exception as exc:
            QMessageBox.warning(self, l10n.tr('Restoration failed'),
                                str(l10n.tr('The component could not be restored. Check your security software and try again.'))
                                + "\n\n" + html.escape(str(exc)))
            return
        self.master.game_integration_restored = True
        self._refresh_integration_recovery()
        QMessageBox.information(self, l10n.tr('Component restored'),
                                l10n.tr('The component was restored. Restart BonkScanner to use Game Integration.'))

    def _on_settings_tab_changed(self, _index: int) -> None:
        self._refresh_restart_access()
        on_editable_page = self.settings_tabs.currentWidget() in (
            self.general_settings_page, self.hotkeys_settings_page, self.restart_settings_page
        )
        has_general_edits = bool(self._general_settings_dirty)
        l10n.display(self.save_btn, 'setText', self._localization.text('common.save_changes') if not on_editable_page and has_general_edits else self._localization.text('common.done') if not on_editable_page else self._localization.text('common.save'))
        self.cancel_btn.setVisible(on_editable_page or has_general_edits)
        # Key actions are explicit and immediate. Keep Support free of a dialog
        # default so Return in its key field can only reach Activate, while the
        # General page retains the conventional Save default.
        self.save_btn.setDefault(on_editable_page)
        self.save_btn.setAutoDefault(on_editable_page)
        self.supporter_access_page.activate_button.setDefault(False)
        self.supporter_access_page.activate_button.setAutoDefault(False)
        self.recommended_reset_btn.setVisible(
            self.settings_tabs.currentWidget() is self.restart_settings_page
        )
        self._refresh_reset_timing_preview()

    def _on_reset_text_edited(self, *_args) -> None:
        self._timing_save_message = self._timing_save_error = ""
        self._mark_general_settings_dirty()
        self._refresh_reset_timing_preview()

    def _mark_general_settings_dirty(self, *_args) -> None:
        if self._reloading_general_settings:
            return
        self._timing_save_message = ""
        self._general_settings_dirty = True
        self._on_settings_tab_changed(self.settings_tabs.currentIndex())

    def _on_primary_action(self) -> None:
        if (
            self.settings_tabs.currentWidget()
            not in (self.general_settings_page, self.hotkeys_settings_page, self.restart_settings_page)
            and not self._general_settings_dirty
        ):
            self.accept()
        else:
            self.save()

    def _restart_for_data_migration(self):
        if self._general_settings_dirty and not self.save(close_dialog=False):
            return
        self.master._restart_requested = True
        self.accept()
        QTimer.singleShot(0, self.master.window.close)

    def _request_data_migration(self, destination=None):
        from app.data_storage import MigrationActionResult, request_migration

        if self._general_settings_dirty:
            save_first = ask_app_confirmation(self, title=l10n.tr('Save settings first?'), subtitle=l10n.tr('Data storage'), message=l10n.tr('Your settings contain unsaved changes. Save them before scheduling the data migration?'), confirm_text='Save changes', note='The migration will not be scheduled if you cancel.')
            if not save_first:
                return MigrationActionResult(
                    False, "cancelled", "Migration was not scheduled."
                )
            if not self.save(close_dialog=False):
                return MigrationActionResult(
                    False,
                    "failed",
                    "Migration was not scheduled because the settings could not be saved.",
                )
        return request_migration(destination)

    @staticmethod
    def _show_game_reset_notice(parent, **kwargs) -> None:
        if isinstance(parent, SettingsDialog) and not kwargs.get("saved"):
            parent._timing_save_error = kwargs.get("reason", "Could not save settings.")
            parent._timing_save_error_tone = "error"
            parent._refresh_reset_timing_preview()
            return
        try:
            dialog = GameResetTimeNoticeDialog(parent, **kwargs)
            if kwargs.get("saved") and kwargs.get("game_updated") is False:
                # Retain the wrapper until the single-shot callback fires, including
                # when Settings has already closed and the notice has no parent.
                dialog.setModal(False)
                dialog.setAttribute(Qt.WA_DeleteOnClose, False)
                dialog.show()

                def finish_notice() -> None:
                    try:
                        dialog.close()
                        dialog.deleteLater()
                    except RuntimeError:
                        pass  # Its parent may have been destroyed first.

                QTimer.singleShot(3500, finish_notice)
            else:
                _exec_transient_dialog(dialog)
        except Exception:
            # This is a result notice, not part of the persistence transaction.
            # A native dialog teardown race must not escape the Save click.
            pass

    def reload_from_config(self) -> None:
        """Discard unsaved edits before reopening the reusable dialog."""
        self._reloading_general_settings = True
        self.theme_selector.reload()
        self.language_selector.reload()
        self.game_language_selector.reload()
        self._timing_save_message = self._timing_save_error = ""
        l10n.display(self.hotkey_entry, 'setText', str(config.HOTKEY))
        l10n.display(self.reset_hotkey_entry, 'setText', str(config.RESET_HOTKEY))
        l10n.display(self.record_hotkey_entry, 'setText', str(getattr(config, 'PLAYER_STATS_RECORD_HOTKEY', 'f8')))
        l10n.display(self.overlay_edit_hotkey_entry, 'setText', str(getattr(config, 'IN_GAME_OVERLAY_EDIT_HOTKEY', 'f9')))
        self.native_hook_enabled_var.setChecked(config.NATIVE_HOOK_ENABLED)
        self.native_hook_hotkeys_enabled_var.setChecked(config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED)
        self.toggle_skip_chest_animation_hotkey_entry.setText(config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY)
        self.toggle_auto_select_upgrades_hotkey_entry.setText(config.TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY)
        self.toggle_particles_opacity_hotkey_entry.setText(config.TOGGLE_PARTICLES_OPACITY_HOTKEY)
        reset_hold_safety_margin = round(
            float(config.RESET_HOLD_SAFETY_MARGIN),
            2,
        )
        reset_hold_duration = max(
            config.minimum_reset_hold_duration(reset_hold_safety_margin),
            round(float(config.RESET_HOLD_DURATION), 2),
        )
        self._set_reset_timing_fields(reset_hold_duration, reset_hold_safety_margin)
        self._initial_reset_hold_duration = reset_hold_duration
        self._initial_reset_hold_safety_margin = reset_hold_safety_margin
        self.record_interval_entry.setValue(
            int(
                getattr(
                    config,
                    "PLAYER_STATS_RECORD_INTERVAL_SECONDS",
                    config.DEFAULT_PLAYER_STATS_RECORD_INTERVAL_SECONDS,
                )
            )
        )
        self.stop_scanning_on_player_movement_var.setChecked(
            bool(getattr(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True))
        )
        self.force_reset_on_double_tap_var.setChecked(
            config.user_config.get("FORCE_RESET_ON_DOUBLE_TAP") is True
        )
        self.auto_start_recording_var.setChecked(
            bool(getattr(config, "AUTO_START_RECORDING", False))
        )
        self.show_obs_reminder_on_start_scanner_var.setChecked(
            bool(getattr(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False))
        )
        self._refresh_reset_timing_preview()
        self.supporter_access_page.reload()
        self.data_storage_page.refresh()
        self._general_settings_dirty = False
        self._reloading_general_settings = False
        self._on_settings_tab_changed(self.settings_tabs.currentIndex())

    def _normalize_record_interval_entry(self) -> None:
        self.record_interval_entry.setValue(
            max(
                config.MIN_RECORDING_SNAPSHOT_INTERVAL_SECONDS,
                self.record_interval_entry.value(),
            )
        )

    def _detect_game_running(self) -> tuple[bool, str]:
        detector = getattr(self.master, "is_game_running", None)
        if not callable(detector):
            return False, ""
        try:
            return bool(detector()), ""
        except Exception as exc:
            return True, f"BonkScanner could not check whether Megabonk is running: {exc}"

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if hasattr(self, "reset_timing_timer"):
            self._on_settings_tab_changed(self.settings_tabs.currentIndex())
            self._refresh_live_reset_timing()
            self.reset_timing_timer.start()

    def hideEvent(self, event) -> None:
        if hasattr(self, "reset_timing_timer"):
            self.reset_timing_timer.stop()
        super().hideEvent(event)

    def event(self, event) -> bool:
        if event.type() == QEvent.WindowActivate and hasattr(self, "reset_timing_timer"):
            self._refresh_live_reset_timing()
        return super().event(event)

    def _set_reset_timing_fields(self, hold: float, margin: float) -> None:
        self._reset_hold_input_note = ""
        entries = (self.reset_hold_duration_entry, self.reset_hold_safety_margin_entry)
        previous = [entry.blockSignals(True) for entry in entries]
        try:
            self.reset_hold_safety_margin_entry.setValue(margin)
            self.reset_hold_duration_entry.setMinimum(config.minimum_reset_hold_duration(margin))
            self.reset_hold_duration_entry.setValue(hold)
            self._preview_margin = round(margin, 2)
        finally:
            for entry, was_blocked in zip(entries, previous):
                entry.blockSignals(was_blocked)

    def _reset_timing_is_edited(self) -> bool:
        return (
            round(self.reset_hold_duration_entry.value(), 2) != self._initial_reset_hold_duration
            or round(self.reset_hold_safety_margin_entry.value(), 2) != self._initial_reset_hold_safety_margin
        )

    def _reset_input_problem(self, *, final=False) -> tuple[str, bool]:
        entries = ((self.reset_hold_duration_entry, "Reset key hold"),
                   (self.reset_hold_safety_margin_entry, "Extra hold time"))
        for entry, name in entries:
            value = entry.number()
            if value is None:
                pending = entry.is_incomplete() and not (final or entry.finished_input)
                return ("Finish entering the value." if pending else
                        f"{name}: enter a number with up to two decimal places."), pending
            if not 0 <= value <= entry.maximum():
                return f"{name} must be between 0.00 and {entry.maximum():.2f} s.", False
        margin = self.reset_hold_safety_margin_entry.value()
        minimum = config.minimum_reset_hold_duration(margin)
        if self.reset_hold_duration_entry.value() < minimum:
            return f"Minimum {minimum:.2f} s with {margin:.2f} s extra hold time.", False
        return "", False

    def _set_reset_status(self, tone: str, message: str, *, blocked=False) -> None:
        colors = {"neutral": ("#192129", "#A1B0BF", "•"),
                  "success": ("#142B22", "#8CDBAD", "✓"),
                  "warning": ("#302919", "#F1CE7F", "!"),
                  "error": ("#321E25", "#F2A0AA", "×")}
        background, foreground, icon = colors[tone]
        if not message:
            background = "transparent"
        self.reset_timing_status_label.setProperty("tone", tone)
        self.reset_timing_status_label.setStyleSheet(
            f"QLabel {{ background: {background}; color: {foreground}; "
            "border-radius: 6px; padding: 10px 12px; }")
        l10n.display(self.reset_timing_status_label, 'setText', f'{icon}  {message}' if message else '')
        l10n.display(self.reset_timing_status_label, 'setToolTip', message)
        self.reset_timing_status_label.setVisible(bool(message))
        self.reset_timing_hint.setVisible(not bool(message))
        if not message:
            # Keep the empty row's height when a one-line confirmation appears.
            self.reset_timing_status_label.setMinimumHeight(max(
                self.reset_timing_status_label.minimumHeight(),
                self.reset_timing_status_label.sizeHint().height(),
            ))
        if hasattr(self, "save_btn"):
            self.save_btn.setEnabled(not blocked)
            # Validation remains visible even when edits were made on another tab.
            if blocked and self.settings_tabs.currentWidget() is not self.restart_settings_page:
                l10n.display(self.reset_timing_status_label, 'setToolTip', message)
                l10n.display(self.save_btn, 'setToolTip', message + ' Open Restart to review.')
            else:
                l10n.display(self.save_btn, 'setToolTip', self._localization.text('settings.save_hint'))

    def _apply_recommended_reset_timing(self) -> None:
        try:
            game = config.read_game_quick_reset_time()
        except Exception as exc:
            self._timing_save_error = f"Could not read game config: {exc}"
            self._set_reset_status("error", self._timing_save_error)
            return
        note = l10n.tr('Game config is already at 0.01 s. Megabonk can stay open.') if game.success and game.value == config.MIN_GAME_QUICK_RESET_TIME else l10n.tr('Close Megabonk before applying. The game reads this value on its next launch.')
        if not ask_app_confirmation(self, title=l10n.tr('Apply recommended values?'), subtitle=l10n.tr('Reset timing'), message=l10n.tr('Game config: 0.01 s<br>Extra hold time: 0.05 s<br>Reset key hold: 0.06 s'), confirm_text='Apply', note=note + ' Other Settings edits stay unsaved.'):
            return
        result = config.apply_recommended_reset_timing(self._detect_game_running)
        if not result.success:
            self._timing_save_error = result.reason
            self._timing_save_error_tone = "warning" if result.reason.startswith("Close Megabonk") else "error"
            self._set_reset_status(self._timing_save_error_tone, result.reason)
            return
        self._set_reset_timing_fields(config.RESET_HOLD_DURATION, config.RESET_HOLD_SAFETY_MARGIN)
        self._initial_reset_hold_duration = config.RESET_HOLD_DURATION
        self._initial_reset_hold_safety_margin = config.RESET_HOLD_SAFETY_MARGIN
        self._timing_save_error = ""
        self._timing_save_message = "Recommended values saved."
        self._refresh_reset_timing_preview()

    def _refresh_live_reset_timing(self) -> None:
        if self._refreshing_reset_timing or self._reloading_general_settings:
            return
        # A not-yet-committed typed number is a draft too. Polling must not
        # replace it merely because QDoubleSpinBox.value() still has the old value.
        typing = any(entry.lineEdit().isModified() for entry in (
            self.reset_hold_duration_entry, self.reset_hold_safety_margin_entry
        ))
        if not typing and not self._reset_timing_is_edited():
            live_hold = round(float(config.RESET_HOLD_DURATION), 2)
            live_margin = round(float(config.RESET_HOLD_SAFETY_MARGIN), 2)
            if (live_hold, live_margin) != (
                self._initial_reset_hold_duration, self._initial_reset_hold_safety_margin
            ):
                self._set_reset_timing_fields(live_hold, live_margin)
                self._initial_reset_hold_duration = live_hold
                self._initial_reset_hold_safety_margin = live_margin
        self._refresh_reset_timing_preview()

    def _on_reset_margin_changed(self, value: float) -> None:
        if self._reloading_general_settings:
            return
        if self.reset_hold_safety_margin_entry.number() is None:
            return
        # Do not replace an invalid/unfinished hold draft when editing the margin.
        hold_number = self.reset_hold_duration_entry.number()
        if hold_number is None or not (
            config.minimum_reset_hold_duration(self._preview_margin)
            <= hold_number <= config.MAX_RESET_HOLD_DURATION
        ):
            self._refresh_reset_timing_preview()
            return
        margin = config.normalize_reset_hold_safety_margin(value)
        previous_margin = self._preview_margin
        old_hold = round(self.reset_hold_duration_entry.value(), 2)
        target = self._preview_game_value
        try:
            game_read = config.read_game_quick_reset_time()
        except Exception:
            game_read = config.GameConfigReadResult(False)
        if game_read.success and game_read.value is not None:
            # Resolve against the file again, not a cached preview from before
            # the user closed the game or another application changed the file.
            was_edited = (
                old_hold != self._initial_reset_hold_duration
                or previous_margin != self._initial_reset_hold_safety_margin
            )
            target = (
                min(game_read.value, config.reset_hold_duration_to_game_value(
                    old_hold, safety_margin=previous_margin
                )) if was_edited else game_read.value
            )
        required_hold = config.minimum_reset_hold_duration(margin)
        if target is not None:
            required_hold = max(required_hold, round(target + margin, 2))
        if required_hold > config.MAX_RESET_HOLD_DURATION:
            self._set_reset_timing_fields(old_hold, previous_margin)
            self._timing_save_error = (
                "Extra hold time was not changed: preserving the game threshold "
                "would exceed the maximum key hold."
            )
            self._refresh_reset_timing_preview()
            return
        hold = min(config.MAX_RESET_HOLD_DURATION, max(
            required_hold, round(old_hold + margin - previous_margin, 2)
        ))
        self._set_reset_timing_fields(hold, margin)
        self._refresh_reset_timing_preview()

    def _refresh_reset_timing_preview(self, *_args) -> None:
        if self._refreshing_reset_timing:
            return
        self._refreshing_reset_timing = True
        try:
            self._update_reset_timing_preview()
        finally:
            self._refreshing_reset_timing = False

    def _update_reset_timing_preview(self) -> None:
        problem, pending = self._reset_input_problem()
        if problem:
            self._set_reset_status("neutral" if pending else "error", problem, blocked=True)
            return
        margin = config.normalize_reset_hold_safety_margin(
            self.reset_hold_safety_margin_entry.value()
        )
        minimum_hold = config.minimum_reset_hold_duration(margin)
        if self.reset_hold_duration_entry.minimum() != minimum_hold:
            self.reset_hold_duration_entry.setMinimum(minimum_hold)
        scanner_hold = max(
            minimum_hold,
            round(float(self.reset_hold_duration_entry.value()), 2),
        )
        game_value = config.reset_hold_duration_to_game_value(
            scanner_hold,
            safety_margin=margin,
        )
        game_running, detection_error = self._detect_game_running()
        try:
            game_read = config.read_game_quick_reset_time()
        except Exception as exc:
            game_read = config.GameConfigReadResult(False, reason=str(exc))
        l10n.display(self.reset_game_value_label, 'setText', f'{game_read.value:.2f} s' if game_read.success and game_read.value is not None else l10n.tr('Unavailable'))
        edited = self._reset_timing_is_edited()
        if not edited:
            # Save preserves newer live timing when these fields were not edited.
            # The preview must agree even while polling preserves partially typed text.
            margin = config.normalize_reset_hold_safety_margin(config.RESET_HOLD_SAFETY_MARGIN)
            minimum_hold = config.minimum_reset_hold_duration(margin)
            scanner_hold = max(minimum_hold, round(float(config.RESET_HOLD_DURATION), 2))
            game_value = config.reset_hold_duration_to_game_value(scanner_hold, safety_margin=margin)
        game_floor = (
            round(game_read.value + margin, 2)
            if game_read.success and game_read.value is not None
            else None
        )
        scanner_only = game_floor is not None and scanner_hold >= game_floor
        game_after = game_read.value if scanner_only or not edited else game_value
        if not game_read.success or game_read.value is None:
            game_after = None
        self._preview_game_value = game_after
        self._preview_margin = margin
        l10n.display(self.reset_game_after_label, 'setText', l10n.tr('Unavailable') if game_after is None else l10n.tr('{p0:.2f} s (unchanged)', p0=game_after) if game_after == game_read.value else f'{game_read.value:.2f} s → {game_after:.2f} s')
        l10n.display(self.reset_hold_after_label, 'setText', f'{scanner_hold:.2f} s')
        l10n.display(self.reset_minimum_label, 'setText', self._reset_hold_input_note + f'Minimum hold: {minimum_hold:.2f} s (game minimum {config.MIN_GAME_QUICK_RESET_TIME:.2f} s + extra {margin:.2f} s).')
        actual_extra = None if game_after is None else round(scanner_hold - game_after, 2)
        l10n.display(self.reset_timing_limits_label, 'setText', l10n.tr('Actual extra hold time cannot be checked.') if actual_extra is None else l10n.tr('The hold is below the saved game threshold; it will be checked before Auto-Reroll.') if actual_extra < 0 else l10n.tr('Actual extra hold time after Save: {p0:.2f} s.', p0=actual_extra))
        blocked = edited and (
            not game_read.success or game_read.value is None
            or (not scanner_only and (game_running or bool(detection_error)))
        )
        tone = "neutral"
        if self._timing_save_error:
            tone, status = self._timing_save_error_tone, self._timing_save_error
        elif not edited:
            if self._timing_save_message:
                tone, status = "success", self._timing_save_message
            else:
                status = ""
        elif not game_read.success or game_read.value is None:
            tone, status, blocked = "error", (game_read.reason or "Game config unavailable."), True
        elif scanner_only:
            tone, status = "success", "Ready to save. Game config stays unchanged."
        elif detection_error:
            tone, status, blocked = "error", detection_error, True
        elif game_running:
            tone, status, blocked = "warning", "Close Megabonk to save these changes.", True
        else:
            tone, status = "warning", f"Save changes game config: {game_read.value:.2f} → {game_value:.2f} s."
        self._set_reset_status(tone, status, blocked=blocked)


    def open_patreon_support_page(self):
        self._open_external_page(PATREON_SUPPORT_URL)

    def open_crypto_support_page(self):
        if CRYPTO_SUPPORT_URL:
            self._open_external_page(CRYPTO_SUPPORT_URL)

    def open_github_repository_page(self):
        self._open_external_page(GITHUB_REPOSITORY_URL)

    def open_discord_support_page(self):
        self._open_external_page(DISCORD_SUPPORT_URL)

    def _open_external_page(self, url: str) -> None:
        try:
            opened = webbrowser.open(url)
        except Exception as exc:
            opened = False
            reason = str(exc)
        else:
            reason = "Windows did not accept the browser request."
        if not opened:
            QMessageBox.warning(self, l10n.tr('Could Not Open Link'), l10n.tr('BonkScanner could not open this page.\n\n{p0}', p0=reason))

    def save(self, *, close_dialog: bool = True) -> bool:
        if isinstance(self, SettingsDialog):
            problem, _pending = self._reset_input_problem(final=True)
            if problem:
                self._set_reset_status("error", problem, blocked=True)
                return False
            self._timing_save_error = ""
        new_hotkey = _read_text(self.hotkey_entry).strip()
        new_reset_hotkey = _read_text(self.reset_hotkey_entry).strip()
        new_record_hotkey = _read_text(self.record_hotkey_entry).strip()
        overlay_field = getattr(self, "overlay_edit_hotkey_entry", None)
        new_overlay_edit_hotkey = (_read_text(overlay_field).strip() if overlay_field is not None
                                   else config.IN_GAME_OVERLAY_EDIT_HOTKEY)
        native_control = getattr(self, "native_hook_enabled_var", None)
        native_keys_control = getattr(self, "native_hook_hotkeys_enabled_var", None)
        native_enabled = _read_bool(native_control) if native_control is not None else config.NATIVE_HOOK_ENABLED
        native_keys_enabled = _read_bool(native_keys_control) if native_keys_control is not None else config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED
        toggle_keys = []
        for attr, fallback in (
            ("toggle_skip_chest_animation_hotkey_entry", config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY),
            ("toggle_auto_select_upgrades_hotkey_entry", config.TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY),
            ("toggle_particles_opacity_hotkey_entry", config.TOGGLE_PARTICLES_OPACITY_HOTKEY),
        ):
            control = getattr(self, attr, None)
            toggle_keys.append(_read_text(control).strip() if control is not None else fallback)
        from app.shortcut_validation import valid_shortcut, shortcuts_conflict
        from ui.shortcut_settings import SHORTCUT_KEYS
        all_shortcuts = [new_hotkey, new_reset_hotkey, new_record_hotkey, new_overlay_edit_hotkey, *toggle_keys]
        changed = [value != str(getattr(config, key, "")) for value, (_, key) in zip(all_shortcuts, SHORTCUT_KEYS)]
        for index, value in enumerate(all_shortcuts):
            if changed[index] and value and not valid_shortcut(value):
                QMessageBox.warning(self, l10n.tr('Invalid hotkeys'), l10n.tr('This shortcut is not supported.'))
                return False
            if not value or not valid_shortcut(value):
                continue
            for previous in range(index):
                other = all_shortcuts[previous]
                if other and valid_shortcut(other) and (changed[index] or changed[previous]) and shortcuts_conflict(value, other):
                    QMessageBox.warning(self, l10n.tr('Invalid hotkeys'), l10n.tr('Each shortcut must use a different key combination.'))
                    return False
        enabling_restart = native_enabled and not config.NATIVE_HOOK_ENABLED
        enabling_hotkeys = native_keys_enabled and not config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED
        confirm_restart = False
        if native_enabled and (enabling_restart or enabling_hotkeys):
            has_premium = getattr(self.master, "has_premium_feature", None)
            confirm_restart = callable(has_premium) and bool(has_premium("native_hook"))
            if enabling_restart and not confirm_restart:
                QMessageBox.warning(self, l10n.tr('Premium required'), l10n.tr('Background restart requires Premium.'))
                return False
        if enabling_restart or enabling_hotkeys:
            features = []
            if native_keys_enabled:
                features.append(l10n.tr('Hotkeys only toggle the three selected game settings while MegaBonk is focused.'))
            if confirm_restart:
                features.append(l10n.tr('Auto-Reroll can restart runs in the background and pause the game when a map matches.'))
            if not ask_app_confirmation(
                self,
                title=l10n.tr('Enable Game Integration?'),
                message=l10n.tr('BonkScanner will load its built-in component into MegaBonk for the features below. It does not modify game files.'),
                note="\n".join(map(str, features)),
                confirm_text=l10n.tr('Enable'),
            ):
                return False
        auto_start_recording = _read_bool(self.auto_start_recording_var)
        show_obs_reminder_on_start_scanner = _read_bool(
            getattr(self, "show_obs_reminder_on_start_scanner_var", None)
        )
        movement_checkbox = getattr(
            self, "stop_scanning_on_player_movement_var", None
        )
        stop_scanning_on_player_movement = (
            bool(getattr(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True))
            if movement_checkbox is None
            else _read_bool(movement_checkbox)
        )

        def _read_numeric(entry) -> float:
            if entry is None:
                return 0.0
            if hasattr(entry, "value"):
                val = entry.value
                return float(val() if callable(val) else val)
            return float(_read_text(entry))

        try:
            margin_entry = getattr(self, "reset_hold_safety_margin_entry", None)
            new_margin = config.normalize_reset_hold_safety_margin(
                config.RESET_HOLD_SAFETY_MARGIN
                if margin_entry is None
                else _read_numeric(margin_entry)
            )
            new_duration = max(
                config.minimum_reset_hold_duration(new_margin),
                round(_read_numeric(self.reset_hold_duration_entry), 2),
            )
        except (TypeError, ValueError, OverflowError):
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('Reset Hold Duration must be a valid number.'))
            return False

        try:
            new_interval = max(
                config.MIN_RECORDING_SNAPSHOT_INTERVAL_SECONDS,
                int(_read_numeric(self.record_interval_entry)),
            )
        except (TypeError, ValueError, OverflowError):
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('Snapshot interval must be a valid number.'))
            return False

        initial_duration = round(
            float(getattr(self, "_initial_reset_hold_duration", config.RESET_HOLD_DURATION)),
            2,
        )
        initial_margin = round(
            float(
                getattr(
                    self,
                    "_initial_reset_hold_safety_margin",
                    config.RESET_HOLD_SAFETY_MARGIN,
                )
            ),
            2,
        )
        timing_changed = (
            new_duration != initial_duration or new_margin != initial_margin
        )
        if not timing_changed:
            # The dialog may have stayed open while scanner startup re-read the
            # game's threshold and raised the live timing. Preserve that newer
            # value instead of treating the stale fields as edits.
            new_duration = round(float(config.RESET_HOLD_DURATION), 2)
            new_margin = round(float(config.RESET_HOLD_SAFETY_MARGIN), 2)
        game_value = config.reset_hold_duration_to_game_value(
            new_duration,
            safety_margin=new_margin,
        )
        try:
            game_read = config.read_game_quick_reset_time()
        except Exception as exc:
            game_read = config.GameConfigReadResult(False, reason=str(exc))
        if timing_changed and (not game_read.success or game_read.value is None):
            SettingsDialog._show_game_reset_notice(
                self, saved=False,
                reason=(game_read.reason or "The game-file threshold could not be read.")
                + " Reset timing changes require a readable game config. Your edits are kept in Settings.",
            )
            if isinstance(self, SettingsDialog):
                self._refresh_reset_timing_preview()
            return False
        scanner_only = (
            game_read.success
            and game_read.value is not None
            and new_duration >= round(float(game_read.value) + new_margin, 2)
        )
        sync_game = timing_changed and not scanner_only
        game_running, detection_error = (
            SettingsDialog._detect_game_running(self) if sync_game else (False, "")
        )
        if game_running:
            reason = detection_error or (
                "Megabonk is currently running. Close it before lowering the game "
                "quick reset value for this Reset Hold Duration."
            )
            if isinstance(self, SettingsDialog):
                self._timing_save_error = detection_error
                self._timing_save_error_tone = "error"
                self._refresh_reset_timing_preview()
                return False
            SettingsDialog._show_game_reset_notice(
                self,
                saved=False,
                reason=reason,
            )
            if isinstance(self, SettingsDialog):
                self._refresh_reset_timing_preview()
            return False

        settings_updates = {
            "NATIVE_HOOK_ENABLED": native_enabled,
            "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED": native_keys_enabled,
            "TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY": toggle_keys[0],
            "TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY": toggle_keys[1],
            "TOGGLE_PARTICLES_OPACITY_HOTKEY": toggle_keys[2],
            "HOTKEY": new_hotkey,
            "RESET_HOTKEY": new_reset_hotkey,
            "PLAYER_STATS_RECORD_HOTKEY": new_record_hotkey,
            "IN_GAME_OVERLAY_EDIT_HOTKEY": new_overlay_edit_hotkey,
            "AUTO_START_RECORDING": auto_start_recording,
            "SHOW_OBS_REMINDER_ON_START_SCANNER": show_obs_reminder_on_start_scanner,
            "STOP_SCANNING_ON_PLAYER_MOVEMENT": stop_scanning_on_player_movement,
            "PLAYER_STATS_RECORD_INTERVAL_SECONDS": new_interval,
        }
        force_reset_checkbox = getattr(self, "force_reset_on_double_tap_var", None)
        if force_reset_checkbox is not None:
            settings_updates["FORCE_RESET_ON_DOUBLE_TAP"] = _read_bool(force_reset_checkbox)
        theme_selector = getattr(self, "theme_selector", None)
        if theme_selector is not None:
            settings_updates[THEME_CONFIG_KEY] = theme_selector.currentData()
            # Keep the two-theme choice readable by earlier application versions.
            settings_updates[LEGACY_THEME_CONFIG_KEY] = theme_selector.currentData() == "original"
        language_selector = getattr(self, "language_selector", None)
        if language_selector is not None:
            settings_updates[LANGUAGE_CONFIG_KEY] = language_selector.currentData()
        game_language_selector = getattr(self, "game_language_selector", None)
        if game_language_selector is not None:
            settings_updates[GAME_LANGUAGE_CONFIG_KEY] = game_language_selector.currentData()
        if timing_changed:
            settings_updates.update(
                {
                    "RESET_HOLD_DURATION": new_duration,
                    "RESET_HOLD_SAFETY_MARGIN": new_margin,
                    "RESET_TIMING_SETUP_PENDING": False,
                }
            )

        try:
            save_result = config.save_settings_with_game_reset(
                settings_updates,
                game_value if sync_game else None,
                sync_game=sync_game,
                verify_game_floor=timing_changed and scanner_only,
            )
        except Exception as exc:
            save_result = config.SettingsSaveResult(False, reason=str(exc))
        if not save_result.success:
            SettingsDialog._show_game_reset_notice(
                self,
                saved=False,
                reason=save_result.reason or "The settings change could not be verified.",
            )
            if isinstance(self, SettingsDialog):
                self._refresh_reset_timing_preview()
            return False

        # The config transaction already committed these keys to the runtime
        # mapping. Keep this idempotent update for isolated dialog tests that
        # replace the transaction with a success double.
        config.user_config.update(settings_updates)

        config.NATIVE_HOOK_ENABLED = native_enabled
        config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED = native_keys_enabled
        config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY, config.TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY, config.TOGGLE_PARTICLES_OPACITY_HOTKEY = toggle_keys
        config.HOTKEY = new_hotkey
        config.RESET_HOTKEY = new_reset_hotkey
        config.PLAYER_STATS_RECORD_HOTKEY = new_record_hotkey
        config.IN_GAME_OVERLAY_EDIT_HOTKEY = new_overlay_edit_hotkey
        config.AUTO_START_RECORDING = auto_start_recording
        config.SHOW_OBS_REMINDER_ON_START_SCANNER = show_obs_reminder_on_start_scanner
        config.STOP_SCANNING_ON_PLAYER_MOVEMENT = stop_scanning_on_player_movement
        if timing_changed:
            config.RESET_HOLD_DURATION = new_duration
            config.RESET_HOLD_SAFETY_MARGIN = new_margin
        config.PLAYER_STATS_RECORD_INTERVAL_SECONDS = new_interval
        effective_duration = round(float(config.RESET_HOLD_DURATION), 2)
        effective_margin = round(float(config.RESET_HOLD_SAFETY_MARGIN), 2)
        effective_game_value = config.reset_hold_duration_to_game_value(
            effective_duration,
            safety_margin=effective_margin,
        )
        if timing_changed and scanner_only and game_read.value is not None:
            verified_game_value = getattr(save_result, "game_value", None)
            effective_game_value = round(float(
                game_read.value if verified_game_value is None else verified_game_value
            ), 2)
        self._initial_reset_hold_duration = effective_duration
        self._initial_reset_hold_safety_margin = effective_margin
        runtime_errors: list[str] = []

        def apply_runtime_step(name: str, callback) -> None:
            try:
                callback()
            except Exception as exc:
                runtime_errors.append(f"{name}: {type(exc).__name__}: {exc}")

        if language_selector is not None or game_language_selector is not None:
            apply_runtime_step("language", localization().apply_saved_language)

        apply_theme = getattr(self.master, "apply_visual_theme", None)
        if callable(apply_theme):
            apply_runtime_step("appearance", apply_theme)

        runtime = getattr(self.master, "runtime", None)
        if auto_start_recording and runtime is not None:
            # Was `hasattr(self.master, ...)` + a direct assignment. The service
            # always has the flag, so the guard is gone -- and with it the
            # step-19 failure shape where a `hasattr` goes quietly false and
            # re-enabling auto-start silently stops clearing a suppression.
            apply_runtime_step(
                "recording auto-start",
                lambda: runtime.vod_capture.clear_auto_recording_suppression(),
            )

        def update_recorder_interval() -> None:
            recorder = getattr(self.master, "player_stats_vod_recorder", None)
            if recorder is not None:
                recorder.interval_seconds = new_interval

        apply_runtime_step("recording interval", update_recorder_interval)

        if callable(getattr(self.master, "setup_hotkeys", None)):
            apply_runtime_step("hotkeys", self.master.setup_hotkeys)
            # Through the port, not the shared namespace: once `LiveStatsTab`
            # left `MegabonkApp`'s MRO this `hasattr` would have gone quietly
            # false and the timeline would have stopped refreshing after a
            # settings save -- no exception, green suite. The guard stays
            # because the suite drives this dialog with stand-in masters.
            def refresh_timeline() -> None:
                if runtime is None:
                    return
                timeline = runtime.ports.player_stats_view()
                refresh = getattr(timeline, "refresh_player_stats_timeline_ui", None)
                if callable(refresh):
                    refresh(update_slider=False)

            apply_runtime_step("player timeline", refresh_timeline)
            apply_runtime_step("status", lambda: self.master.update_status_ui())
            # The OBS reminder is edited here *and* on the OBS Overlay tab. This
            # dialog is modal and rebuilt per open, so it never shows a stale
            # value -- but the tab's checkbox is long-lived and has no way to
            # learn that this save happened. Unguarded and through the named
            # port on purpose: see `OverlayView.refresh_scanner_reminder_ui`.
            if runtime is not None:
                apply_runtime_step(
                    "OBS reminder",
                    lambda: runtime.ports.overlay_view().refresh_scanner_reminder_ui(),
                )
            # Same shape, for the same reason: the In-Game Overlay tab shows
            # this hotkey in a field *and* in the tip that is now the only place
            # explaining how to enter layout mode. A stale tip there tells the
            # user to press a key that no longer does anything.
            apply_runtime_step(
                "in-game overlay hotkey",
                lambda: self.master.refresh_in_game_overlay_hotkey_ui(),
            )
            apply_mode = getattr(self.master, "apply_run_control_mode", None)
            if callable(apply_mode):
                apply_runtime_step("run control", apply_mode)
            apply_runtime_step(
                "success log",
                lambda: self.master.log(
                    "[*] Settings saved.",
                    tag="success",
                ),
            )

        if runtime_errors:
            try:
                self.master.log(
                    "[!] Settings were saved, but some live updates failed: "
                    + "; ".join(runtime_errors),
                    tag="warning",
                )
            except Exception:
                pass
            QMessageBox.warning(self, l10n.tr('Settings Saved with Warnings'), 'The settings were saved, but some live parts could not be refreshed. Restart BonkScanner before relying on the new values.\n\n' + '\n'.join(runtime_errors))

        # `self.accept()`, unguarded. This was `if hasattr(self, "accept") ...
        # elif hasattr(self, "destroy"): self.destroy()`, and the `elif` was the
        # tk close call: `QWidget.destroy()` tears down the native handle rather
        # than closing a dialog, so taking that branch in production would have
        # been a bug. It was unreachable there -- this class is a `QDialog` and
        # always has `accept` -- and reachable only from the suite, whose
        # stand-ins carried `destroy` and no `accept`. Those stand-ins model a
        # `QDialog` now, so the branch that only the fakes could take is gone.
        if isinstance(self, SettingsDialog):
            self._set_reset_timing_fields(effective_duration, effective_margin)
            self._timing_save_message = (
                "Settings saved. Restart BonkScanner: some live updates failed."
                if runtime_errors else "Saved." if timing_changed else ""
            )
            if runtime_errors:
                self._timing_save_error = self._timing_save_message
                self._timing_save_error_tone = "warning"
            self._general_settings_dirty = False
            self._refresh_reset_timing_preview()
            self._on_settings_tab_changed(self.settings_tabs.currentIndex())
        if close_dialog:
            self.accept()
        if close_dialog and timing_changed and (sync_game or not runtime_errors):
            parent_method = getattr(self, "parent", None)
            notice_parent = parent_method() if callable(parent_method) else None
            SettingsDialog._show_game_reset_notice(
                notice_parent,
                saved=True,
                scanner_hold=effective_duration,
                game_value=effective_game_value,
                margin=effective_margin,
                **({"game_updated": False} if scanner_only else {}),
            )
        return True


class TwitchCommandSettingsDialog(QDialog):
    def __init__(self, parent, master=None):
        super().__init__(parent)
        self.master = master or parent
        l10n.display(self, 'setWindowTitle', l10n.tr('Twitch Command Settings'))
        self.setModal(True)

        self.stat_checkboxes: dict[str, QCheckBox] = {}
        self.templates_entries: dict[str, QLineEdit] = {}
        # Multi-line template *pools*, kept apart from the single-line entries
        # above because they answer `toPlainText()`/`setPlainText()` rather than
        # `text()`/`setText()`. See `_build_pool_row`.
        self.template_pool_entries: dict[str, QPlainTextEdit] = {}
        self._init_guard = True

        outer_layout = dialog_body(self, title=l10n.tr('Twitch Command Settings'), subtitle=l10n.tr('What each command answers with, and what the bot says on its own.'), width=DIALOG_WIDE, height=DIALOG_TALL)

        self.tabs = QTabWidget()
        outer_layout.addWidget(self.tabs, 1)

        # === TAB 1: Response Templates ===
        tab_templates = QWidget()
        tab_templates_layout = QVBoxLayout(tab_templates)

        templates_scroll, templates_content, templates_scroll_layout = _make_scroll_section()
        tab_templates_layout.addWidget(templates_scroll)
        templates_scroll_layout.setSpacing(10)

        default_templates = config.DEFAULT_TWITCH_BOT.get("templates", {})
        templates_config = [
            ("bans", "!bans / !banishes:", "Bans ({count}): {items}", "Tags: {count}, {items}"),
            ("items", "!items / !tracked:", "Items ({count}): {items}", "Tags: {count}, {items} (automatically collapsed if too long)"),
            ("weapons", "!weapons:", "Weapons: {weapons}", "Tags: {weapons}"),
            ("tomes", "!tomes:", "Tomes: {tomes}", "Tags: {tomes}"),
            ("chaos", "!chaos / !chaostome:", "Chaos Tome Lv{level}: {chaos}", "Tags: {level}, {chaos}"),
            ("dice", "!dice:", default_templates.get("dice", "Dice Lv{level}: {dice}"), "Tags: {level}, {dice}, {rolls}, {ambiguous}"),
            ("shrines", "!shrines:", default_templates.get("shrines", "Shrines: {shrines}"), "Tags: {rewards}, {selected}, {pending}, {charged}, {shrines}"),
            ("powerups", "!powerups:", default_templates.get("powerups", "Powerups: {powerups} (PM {pm})"), "Tags: {powerups}, {standard_duration}, {clock_duration}, {pm}"),
            ("kps", "!kps:", default_templates.get("kps", "KPS: {kps} | 60s Avg: {minute_avg} | 5m Avg: {five_minute_avg} | Run Avg: {run_avg}"), "Tags: {kps}, {minute_avg}, {five_minute_avg}, {run_avg}"),
            ("build", "!build:", default_templates.get("build", "{name} · {progress}{requirements}{remaining_suffix}"), "Tags: {name}, {progress}, {requirements}, {remaining_suffix}, {completion_time}"),
            ("chests", "!chests / !chest / !key / !keys:", default_templates.get("chests", "Chests: {stages} | Total: {opened}/{total} | Paid: {paid} | Key Procs: {procs}/{normal} ({proc_rate}) | Expected: {expected} | Free Chests: {free} | Keys: {keys} ({chance})"), "Tags: {stages}, {opened}, {total}, {paid}, {procs}, {normal}, {proc_rate}, {expected}, {free}, {keys}, {chance}"),
            ("luck", "!luck:", default_templates.get("luck", "Luck: {tiers}"), "Tags: {tiers} (one group per rarity, already joined)"),
            ("bonkhelp", "!bonkhelp / !bonkcmds:", default_templates.get("bonkhelp", "Available commands: {commands_list}"), "Tags: {commands_list}"),
        ]

        for key, label_text, default_val, help_text in templates_config:
            card = QFrame(templates_content)
            card.setObjectName("card")
            entry_layout = QVBoxLayout(card)
            entry_layout.setContentsMargins(12, 12, 12, 12)
            entry_layout.setSpacing(8)

            heading = l10n.localized(QLabel, label_text.rstrip(':'), card)
            heading.setObjectName("tableRowName")
            entry_layout.addWidget(heading)

            current_val = config.TWITCH_BOT.get("templates", {}).get(key, default_val)
            entry = QLineEdit(current_val, card)
            l10n.display(entry, 'setAccessibleName', l10n.tr('{p0} response template', p0=label_text.rstrip(':')))
            self.templates_entries[key] = entry
            entry_layout.addWidget(entry)
            help_lbl = l10n.localized(QLabel, help_text, card)
            help_lbl.setObjectName("dialogHint")
            help_lbl.setWordWrap(True)
            entry_layout.addWidget(help_lbl)

            if key == "weapons":
                self.weapons_include_globals_cb = l10n.localized(QCheckBox, l10n.tr('Include global stats (extended weapon output)'), card)
                self.weapons_include_globals_cb.setChecked(
                    config.TWITCH_BOT.get("weapons_include_globals", False)
                )
                entry_layout.addWidget(self.weapons_include_globals_cb)

            templates_scroll_layout.addWidget(card)

        templates_scroll_layout.addStretch(1)
        l10n.tab(self.tabs, tab_templates, l10n.tr('Response Templates'))

        # === TAB 2: Advanced Commands ===
        tab_advanced = QWidget()
        tab_advanced_layout = QVBoxLayout(tab_advanced)
        adv_scroll, _, adv_scroll_layout = _make_scroll_section()
        tab_advanced_layout.addWidget(adv_scroll)

        # -- !stats section --
        stats_group = CollapsibleSection(l10n.tr('!stats Command'), expanded=False)
        stats_layout = stats_group.body_layout
        stats_layout.addWidget(l10n.localized(QLabel, l10n.tr('Select which stats appear in the {{stats}} placeholder:')))

        stats_config_layout = QGridLayout()
        stats_config_layout.setContentsMargins(5, 5, 5, 5)
        stats_config_layout.setSpacing(10)

        all_stats = [spec.label for group in PLAYER_STAT_GROUPS for spec in group]
        selected_stats = set(config.TWITCH_BOT.get("selected_stats", config.DEFAULT_TWITCH_BOT["selected_stats"]))

        for index, label in enumerate(all_stats):
            checkbox = l10n.localized(QCheckBox, label)
            checkbox.setChecked(label in selected_stats)
            checkbox.stateChanged.connect(self.on_stat_toggled)
            self.stat_checkboxes[label] = checkbox

            stats_config_layout.addWidget(checkbox, index // 4, index % 4)

        stats_layout.addLayout(stats_config_layout)
        stats_layout.addSpacing(10)

        stats_form = QFormLayout()
        stats_tpl_val = config.TWITCH_BOT.get("templates", {}).get(
            "stats", config.DEFAULT_TWITCH_BOT["templates"]["stats"]
        )
        self.stats_tpl_entry = QLineEdit(stats_tpl_val)
        self.templates_entries["stats"] = self.stats_tpl_entry
        l10n.form_row(stats_form, l10n.tr('Response template:'), self.stats_tpl_entry)
        stats_layout.addLayout(stats_form)

        stats_help = l10n.localized(QLabel, l10n.tr("<span style='color: #9CA3AF; font-size: 11px;'>Available tags: <b>{{stats}}</b> (auto-generated list of checked stats above), <b>{{Damage}}</b>, <b>{{XP Gain}}</b>, <b>{{Luck}}</b>, <b>{{Difficulty}}</b>, <b>{{Size}}</b>, etc.</span>"))
        stats_help.setWordWrap(True)
        stats_layout.addWidget(stats_help)

        stats_reset_layout = QHBoxLayout()
        self.twitch_stats_reset_btn = l10n.localized(QPushButton, l10n.tr('Reset to Default Stats'))
        self.twitch_stats_reset_btn.clicked.connect(self._reset_twitch_stats_to_default)
        stats_reset_layout.addWidget(self.twitch_stats_reset_btn)
        stats_reset_layout.addStretch(1)
        stats_layout.addLayout(stats_reset_layout)

        adv_scroll_layout.addWidget(stats_group)
        adv_scroll_layout.addSpacing(15)

        # -- !session section --
        # The tracked-item half of this section is gone: it was a copy of the
        # OBS one, both of them copies of the Session Stats picker, and all
        # three are one window now (`ui/dialogs/tracked_items`). What is left
        # here is the one thing that is genuinely about this command -- the
        # response template.
        twitch_tracked_group = CollapsibleSection(l10n.tr('!session Command Settings'), expanded=False)
        twitch_tracked_layout = twitch_tracked_group.body_layout
        twitch_tracked_layout.addWidget(l10n.localized(QLabel, l10n.tr('Tracked item counters for !session are configured in the Tracked Items window, on the Session tab.')))

        twitch_tracked_layout.addSpacing(10)
        session_form = QFormLayout()
        session_tpl_val = config.TWITCH_BOT.get("templates", {}).get("session", config.DEFAULT_TWITCH_BOT["templates"]["session"])
        self.session_tpl_entry = QLineEdit(session_tpl_val)
        self.templates_entries["session"] = self.session_tpl_entry
        l10n.form_row(session_form, l10n.tr('Response template:'), self.session_tpl_entry)
        twitch_tracked_layout.addLayout(session_form)

        session_help = l10n.localized(QLabel, l10n.tr("<span style='color: #9CA3AF; font-size: 11px;'>Available tags: <b>{{items}}</b> (the tracked items configured above), <b>{{resets}}</b>, <b>{{seeds}}</b>, <b>{{seed_rate}}</b>.</span>"))
        session_help.setWordWrap(True)
        twitch_tracked_layout.addWidget(session_help)
        twitch_tracked_layout.addSpacing(10)

        adv_scroll_layout.addWidget(twitch_tracked_group)
        adv_scroll_layout.addSpacing(15)

        # -- !disabled section --
        disabled_group = CollapsibleSection(l10n.tr('!disabled Command Settings'), expanded=False)
        disabled_layout = disabled_group.body_layout
        disabled_layout.addWidget(l10n.localized(QLabel, l10n.tr('Select key items to display when globally disabled in lobby:')))

        self.disabled_search_input = QLineEdit()
        l10n.display(self.disabled_search_input, 'setPlaceholderText', l10n.tr('Search / Filter items...'))
        self.disabled_search_input.textChanged.connect(self.filter_disabled_items)
        disabled_layout.addWidget(self.disabled_search_input)

        self.show_all_disabled_items_cb = l10n.localized(QCheckBox, l10n.tr('Show all items'))
        self.show_all_disabled_items_cb.setChecked(False)
        self.show_all_disabled_items_cb.stateChanged.connect(self.filter_disabled_items)
        disabled_layout.addWidget(self.show_all_disabled_items_cb)

        disabled_scroll_area = QScrollArea()
        disabled_scroll_area.setWidgetResizable(True)
        disabled_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        disabled_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        disabled_scroll_area.setFixedHeight(150)

        disabled_scroll_content = QWidget()
        self.disabled_grid = QGridLayout(disabled_scroll_content)
        self.disabled_grid.setContentsMargins(5, 5, 5, 5)
        self.disabled_grid.setSpacing(8)

        from core.item_metadata import ITEMS, ITEM_DISPLAY_NAME_BY_RAW_VALUE

        display_names_to_item = {}
        for item in ITEMS:
            if item.rarity in ("COMMON", "UNCOMMON", "RARE", "LEGENDARY") and item.item_id != 79:
                if item.enum_name in ITEM_DISPLAY_NAME_BY_RAW_VALUE:
                    d_name = ITEM_DISPLAY_NAME_BY_RAW_VALUE[item.enum_name]
                else:
                    parts = []
                    current = ""
                    for char in item.enum_name:
                        if char.isupper() and current and not current[-1].isupper():
                            parts.append(current)
                            current = char
                        else:
                            current += char
                    if current:
                        parts.append(current)
                    d_name = " ".join(parts) if parts else item.enum_name
                display_names_to_item[d_name] = item

        disabled_in_game = []
        if self.master:
            cache = getattr(self.master, "player_stats_disabled_items_cache", None)
            if cache is not None:
                disabled_in_game = list(cache)
            elif hasattr(self.master, "live_run_tracker") and self.master.live_run_tracker:
                try:
                    result = self.master.live_run_tracker.get_disabled_items()
                    if result.available:
                        disabled_in_game = list(result.items)
                except Exception:
                    pass
        disabled_in_game_set = {name.lower() for name in disabled_in_game if name}

        highlighted_disabled = set(config.TWITCH_BOT.get("highlighted_disabled_items", []))

        def item_sort_key(d_name):
            is_checked = d_name in highlighted_disabled
            is_disabled_ingame = d_name.lower() in disabled_in_game_set
            if is_checked and is_disabled_ingame:
                return (0, d_name.lower())
            elif is_checked:
                return (1, d_name.lower())
            elif is_disabled_ingame:
                return (2, d_name.lower())
            else:
                return (3, d_name.lower())

        sorted_display_names = sorted(display_names_to_item.keys(), key=item_sort_key)

        self.disabled_item_checkboxes = {}
        num_cols = 3
        for idx, d_name in enumerate(sorted_display_names):
            is_disabled_ingame = d_name.lower() in disabled_in_game_set
            if is_disabled_ingame:
                cb = l10n.localized(QCheckBox, f'🚫 {d_name}')
                cb.setStyleSheet("color: #FB7185; font-weight: bold; background: transparent;")
            else:
                cb = l10n.localized(QCheckBox, d_name)
            cb.setProperty("is_disabled_ingame", is_disabled_ingame)
            cb.setChecked(d_name in highlighted_disabled)
            self.disabled_item_checkboxes[d_name] = cb
            cb.stateChanged.connect(self.filter_disabled_items)

            row = idx // num_cols
            col = idx % num_cols
            self.disabled_grid.addWidget(cb, row, col)

        self.filter_disabled_items()

        disabled_scroll_area.setWidget(disabled_scroll_content)
        disabled_layout.addWidget(disabled_scroll_area)
        disabled_layout.addSpacing(10)

        disabled_form = QFormLayout()
        disabled_tpl_val = config.TWITCH_BOT.get("templates", {}).get("disabled", "Disabled Items: {items}")
        self.disabled_tpl_entry = QLineEdit(disabled_tpl_val)
        self.templates_entries["disabled"] = self.disabled_tpl_entry
        l10n.form_row(disabled_form, l10n.tr('Response template:'), self.disabled_tpl_entry)
        disabled_layout.addLayout(disabled_form)

        disabled_help = l10n.localized(QLabel, l10n.tr("<span style='color: #9CA3AF; font-size: 11px;'>Available tags: <b>{{items}}</b> (comma-separated list of selected items that are currently disabled)</span>"))
        disabled_help.setWordWrap(True)
        disabled_layout.addWidget(disabled_help)

        adv_scroll_layout.addWidget(disabled_group)
        adv_scroll_layout.addStretch(1)
        self.twitch_advanced_sections_group = CollapsibleSectionGroup(
            (stats_group, twitch_tracked_group, disabled_group)
        )
        l10n.tab(self.tabs, tab_advanced, l10n.tr('Advanced Commands'))

        # === TAB 3: Announcers ===
        tab_announcers = QWidget()
        tab_announcers_layout = QVBoxLayout(tab_announcers)
        ann_scroll, _, ann_scroll_layout = _make_scroll_section()
        tab_announcers_layout.addWidget(ann_scroll)

        announcers_form = QFormLayout()

        stage_ann_val = config.TWITCH_BOT.get("templates", {}).get(
            "stage_announcement",
            "🚩 Stage {stage} completed! Kills: {kills} | Time: {time}. Moving to Stage {next_stage}! 🚩"
        )
        stage_ann_entry = QLineEdit(stage_ann_val)
        self.templates_entries["stage_announcement"] = stage_ann_entry

        stage_ann_layout = QVBoxLayout()
        stage_ann_layout.addWidget(stage_ann_entry)
        stage_ann_help = l10n.localized(QLabel, l10n.tr("<span style='color: #9CA3AF; font-size: 11px;'>Tags: {{stage}}, {{kills}}, {{time}}, {{next_stage}}</span>"))
        stage_ann_help.setWordWrap(True)
        stage_ann_layout.addWidget(stage_ann_help)
        l10n.form_row(announcers_form, l10n.tr('Stage Transition:'), stage_ann_layout)

        # The two One Ring rows are pools, one phrase per line, so they get a
        # `QPlainTextEdit` rather than the `QLineEdit` every other template uses
        # -- a pool in a single-line box is editable only by scrolling sideways
        # through it. They are registered in their own dict for the same reason:
        # `save`/`reset_to_defaults` walk `templates_entries` with `text()` and
        # `setText()`, which a plain-text edit does not have.
        l10n.form_row(announcers_form, l10n.tr('The One Ring:'), self._build_pool_row('one_ring_announcement', 'One phrase per line, drawn at random, recent lines skipped. Tags: {streamer}, {stage}, {time} -- note that the bot usually posts from your own account, so a line naming {streamer} reads as you talking about yourself unless you run a separate bot account.'))
        l10n.form_row(announcers_form, l10n.tr('The One Ring (duplicate):'), self._build_pool_row('one_ring_duplicate_announcement', 'Fires on the second ring and every one after it. Tags: {streamer}, {stage}, {time}, {count} -- and a line that names no count must stay true for any number of rings.'))

        ann_scroll_layout.addLayout(announcers_form)

        # Commands announcer
        self.commands_announcement_interval_spin = QSpinBox()
        self.commands_announcement_interval_spin.setRange(1, 1440)
        self.commands_announcement_interval_spin.setValue(
            int(config.TWITCH_BOT.get("commands_announcement_interval_minutes", 30))
        )
        self.commands_announcement_interval_spin.setSuffix(" min")

        ann_extra_form = QFormLayout()
        l10n.form_row(ann_extra_form, l10n.tr('Commands interval:'), self.commands_announcement_interval_spin)
        ann_scroll_layout.addLayout(ann_extra_form)

        ann_scroll_layout.addStretch(1)
        l10n.tab(self.tabs, tab_announcers, l10n.tr('Announcers'))

        reset_btn = l10n.localized(QPushButton, l10n.tr('Reset to Defaults'))
        reset_btn.clicked.connect(self.reset_to_defaults)
        save_btn = l10n.localized(QPushButton, l10n.tr('Save Settings'))
        save_btn.clicked.connect(self.save)
        cancel_btn = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_btn.clicked.connect(self.reject)
        dialog_footer(
            self, primary=save_btn, secondary=cancel_btn, destructive=reset_btn
        )

        self._init_guard = False

    def _build_pool_row(self, template_key: str, help_text: str):
        """A multi-line template field plus its help line, as one form row."""
        entry = QPlainTextEdit(
            config.TWITCH_BOT.get("templates", {}).get(
                template_key,
                config.DEFAULT_TWITCH_BOT["templates"][template_key],
            )
        )
        # Tall enough for five or six phrases without scrolling, which is the
        # size the shipped pools actually are; past that it scrolls rather than
        # pushing the rest of the tab off screen.
        entry.setMinimumHeight(120)
        entry.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.template_pool_entries[template_key] = entry

        layout = QVBoxLayout()
        layout.addWidget(entry)
        help_label = l10n.localized(QLabel, f"<span style='color: #9CA3AF; font-size: 11px;'>{help_text}</span>")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        return layout

    def on_stat_toggled(self):
        if getattr(self, "_init_guard", False):
            return
        if self.stats_tpl_entry.text().strip() == config.DEFAULT_TWITCH_BOT["templates"]["stats"]:
            return
        selected = [label for label, cb in self.stat_checkboxes.items() if cb.isChecked()]
        parts = [f"{abbreviate_stat_label(name)}: {{{name}}}" for name in selected]
        new_tpl = "Live Stats: " + " | ".join(parts)
        l10n.display(self.stats_tpl_entry, 'setText', new_tpl)

    def reset_to_defaults(self):
        self._init_guard = True
        self.weapons_include_globals_cb.setChecked(False)
        default_selected = set(config.DEFAULT_TWITCH_BOT["selected_stats"])
        for label, cb in self.stat_checkboxes.items():
            cb.setChecked(label in default_selected)

        l10n.display(self.stats_tpl_entry, 'setText', config.DEFAULT_TWITCH_BOT['templates']['stats'])

        for cb in self.disabled_item_checkboxes.values():
            cb.setChecked(False)

        # Tracked items are not reset here any more. This dialog no longer
        # edits them, and "Reset to Defaults" on a screen about templates and
        # command settings has no business wiping a list configured in another
        # window -- which it did silently, with nothing on screen to say so.

        defaults = config.DEFAULT_TWITCH_BOT["templates"]
        for key, entry in self.templates_entries.items():
            l10n.display(entry, 'setText', defaults.get(key, ''))
        for key, entry in self.template_pool_entries.items():
            entry.setPlainText(defaults.get(key, ""))
        self.commands_announcement_interval_spin.setValue(
            int(config.DEFAULT_TWITCH_BOT.get("commands_announcement_interval_minutes", 30))
        )
        self._init_guard = False

    def _reset_twitch_stats_to_default(self):
        default_selected = set(config.DEFAULT_TWITCH_BOT["selected_stats"])
        for label, cb in self.stat_checkboxes.items():
            cb.setChecked(label in default_selected)
        l10n.display(self.stats_tpl_entry, 'setText', config.DEFAULT_TWITCH_BOT['templates']['stats'])

    def filter_disabled_items(self):
        text = self.disabled_search_input.text().strip().lower()
        show_all = getattr(self, "show_all_disabled_items_cb", None) and self.show_all_disabled_items_cb.isChecked()

        # Temporarily remove all widgets from the grid layout
        for i in reversed(range(self.disabled_grid.count())):
            widget = self.disabled_grid.itemAt(i).widget()
            if widget is not None:
                self.disabled_grid.removeWidget(widget)

        # Re-add matching widgets in order
        num_cols = 3
        visible_idx = 0
        for d_name, cb in self.disabled_item_checkboxes.items():
            matches_text = not text or text in d_name.lower()
            is_priority = bool(cb.property("is_disabled_ingame")) or cb.isChecked()
            matches_visibility = show_all or is_priority

            if matches_text and matches_visibility:
                cb.setVisible(True)
                row = visible_idx // num_cols
                col = visible_idx % num_cols
                self.disabled_grid.addWidget(cb, row, col)
                visible_idx += 1
            else:
                cb.setVisible(False)

    def save(self):
        selected_stats = [label for label, cb in self.stat_checkboxes.items() if cb.isChecked()]
        if not selected_stats:
            QMessageBox.warning(self, l10n.tr('Invalid Settings'), l10n.tr('At least one stat must be selected.'))
            return

        config.TWITCH_BOT["selected_stats"] = selected_stats
        config.TWITCH_BOT["weapons_include_globals"] = self.weapons_include_globals_cb.isChecked()
        config.TWITCH_BOT["templates"] = config.TWITCH_BOT.get("templates", {})
        config.TWITCH_BOT["templates"]["stats"] = self.stats_tpl_entry.text().strip()

        for key, entry in self.templates_entries.items():
            config.TWITCH_BOT["templates"][key] = entry.text().strip()

        for key, entry in self.template_pool_entries.items():
            # Only the outer whitespace: the newlines *are* the separators, and
            # `_pool_lines` on the bot strips and drops blanks per line anyway.
            config.TWITCH_BOT["templates"][key] = entry.toPlainText().strip()

        highlighted_disabled = [
            name for name, cb in self.disabled_item_checkboxes.items() if cb.isChecked()
        ]
        config.TWITCH_BOT["highlighted_disabled_items"] = highlighted_disabled
        config.TWITCH_BOT["commands_announcement_interval_minutes"] = (
            self.commands_announcement_interval_spin.value()
        )

        # The tracked-item block that stood here is gone with the widgets that
        # fed it. It also carried the one live bug in this file: the rebuild of
        # the tracker's rule set was guarded by
        # `hasattr(master, "_combined_tracked_item_rules")`, and that method is
        # `gui_overlay.Overlay`'s -- `master` is the application, whose
        # `__getattr__` forwards to its window and nowhere else. False in every
        # build, true in the one test that covered it, because the double was
        # handed the attribute. `TrackedItemSettings` owns that path now and has
        # no probe in it.
        config.TWITCH_BOT = config.normalize_twitch_bot_config(config.TWITCH_BOT)
        master = getattr(self, "master", None)
        if master is not None and hasattr(master, "_refresh_session_stats_snapshot"):
            # `!session` reads an immutable snapshot from its worker thread, so
            # a template edited here would otherwise not show until the next
            # reroll refreshed it.
            master._refresh_session_stats_snapshot()

        config.user_config["TWITCH_BOT"] = config.TWITCH_BOT
        config.save_config(config.user_config)
        self.accept()
