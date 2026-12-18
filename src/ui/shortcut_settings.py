from PySide6.QtWidgets import QMessageBox
from ui.i18n import tr
from app.shortcut_validation import valid_shortcut, shortcuts_conflict

SHORTCUT_KEYS = (
    ("Scan", "HOTKEY"), ("Reset", "RESET_HOTKEY"),
    ("Record", "PLAYER_STATS_RECORD_HOTKEY"),
    ("Overlay layout", "IN_GAME_OVERLAY_EDIT_HOTKEY"),
    ("Skip chest animation", "TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY"),
    ("Auto Level-Up", "TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY"),
    ("Particles opacity", "TOGGLE_PARTICLES_OPACITY_HOTKEY"),
)

def confirm_transfer(parent, name, value, others):
    if not value:
        return []
    if not valid_shortcut(value):
        QMessageBox.warning(parent, tr('Invalid shortcut'), tr('This shortcut is not supported.'))
        return None
    conflicts = [(label, item) for label, item, current in others
                 if current and valid_shortcut(current) and shortcuts_conflict(value, current)]
    if conflicts and QMessageBox.question(parent, tr('Shortcut already assigned'),
            tr('Assign this shortcut to {target} and clear it from {sources}?', target=str(tr(name)), sources=', '.join(str(tr(label)) for label, _ in conflicts))) != QMessageBox.Yes:
        return None
    return [item for _, item in conflicts]

def configure_shortcut_fields(parent, fields):
    for name, field in fields:
        def accept(value, name=name, field=field):
            others = [(label, other, other.text()) for label, other in fields if other is not field]
            conflicts = confirm_transfer(parent, name, value, others)
            if conflicts is None:
                return False
            for other in conflicts:
                other.setText('')
            return True
        field.accept_change = accept
