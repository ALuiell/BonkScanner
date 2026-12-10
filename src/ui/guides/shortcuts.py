"""Localized buttons that open Quick Guide topics."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton, QSizePolicy

from ui.shared import resource_path

from .guide_locale import bind, message


def guide_button(topic: str) -> QPushButton:
    button = QPushButton()
    button.setObjectName("iconBtn")
    button.setProperty("guideTopic", topic)
    button.setAutoDefault(False)
    button.setCursor(Qt.PointingHandCursor)
    button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    button.setIcon(QIcon(resource_path("media/tour_icon.svg")))
    button.setIconSize(QSize(20, 20))

    def tooltip():
        if topic == "welcome":
            return message("guide.open_tour")
        if topic == "premium":
            return message("guide.open_premium")
        return f'{message("guide.shortcut")} · {message(f"topic.{topic}.menu")}'

    bind(button, tooltip, method="setToolTip")
    bind(button, tooltip, method="setAccessibleName")
    return button
