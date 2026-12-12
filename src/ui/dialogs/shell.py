"""The chrome every dialog in the app shares: a head, a body and a footer.

There are fourteen dialogs and, before this, no two agreed on anything. Their
widths were 223, 258, 274, 298, 305, 348, 355, 420, 560, 589, 640 and 760 --
not a scale, just whatever each one's content happened to add up to on the day.
Half had no title inside the window, so the only thing naming them was the OS
title bar. Their buttons sat flush against the frame in some and inset in
others, and the destructive one was sometimes beside the dismiss button and
sometimes across the window from it.

None of that is visible in any single dialog. It is visible in the *set*: open
two in a row and the second one looks like it came from a different program.

So this module is the set. A dialog says what it is called and how much room its
content needs; everything else -- margins, the rule under the title, where the
buttons go, which of them is dangerous -- is decided here, once.

Sizes are a scale of three, not a free number:

* ``DIALOG_COMPACT`` -- one question and its answer. A confirmation.
* ``DIALOG_REGULAR`` -- a form, or a paragraph with a choice under it.
* ``DIALOG_WIDE`` -- content that needs room of its own: a picker, a table, a
  page of help.

Height is deliberately not on the scale. A confirmation is as tall as its
sentence and a form as tall as its rows; fixing that too would only add empty
space to the short ones. ``DIALOG_TALL`` exists for the wide dialogs, whose
content scrolls and therefore has no natural height to be.
"""

from __future__ import annotations

from ui import i18n as l10n

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

#: The three widths. A dialog picks the one that fits what it holds; a number
#: that is not one of these is what the set looked like before.
DIALOG_COMPACT = 420
DIALOG_REGULAR = 560
DIALOG_WIDE = 900

#: For the wide dialogs only -- their content scrolls, so it has no height of
#: its own to adopt.
DIALOG_TALL = 720

#: One set of margins, so the gap between a button and the frame is the same
#: gap in every window.
MARGIN = 16
SPACING = 12


def dialog_body(
    dialog: QDialog,
    *,
    title: str,
    subtitle: str = "",
    title_trailing: QWidget | None = None,
    header_widget: QWidget | None = None,
    width: int = DIALOG_REGULAR,
    height: int | None = None,
) -> QVBoxLayout:
    """Install the shared chrome on `dialog`; return the layout for its content.

    The title is repeated inside the window rather than left to the title bar.
    Half of these dialogs are opened from a button whose caption the user has
    already forgotten by the time the window is up, and the bar is a thin strip
    of OS chrome above a dark window -- the first thing read is what is inside.

    `width` is a minimum, not a cap: a form with a long field is allowed to be
    wider than its class, and holding it to the scale would clip the field
    instead. What the scale fixes is the floor, which is what made a
    confirmation 223px wide and the one after it 348.

    ``title_trailing`` is an optional compact status or badge aligned with the
    title. ``header_widget`` replaces the title and subtitle entirely for a
    dialog whose primary navigation is itself the heading. The default path
    keeps the original one-label header unchanged.
    """
    dialog.setMinimumWidth(int(width))
    if height is not None:
        dialog.resize(int(width), int(height))

    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
    outer.setSpacing(SPACING)

    if header_widget is not None:
        header_widget.setParent(dialog)
        outer.addWidget(header_widget)
    else:
        head = QWidget()
        head.setObjectName("dialogHead")
        head_layout = QVBoxLayout(head)
        head_layout.setContentsMargins(0, 0, 0, 0)
        head_layout.setSpacing(2)

        title_label = l10n.localized(QLabel, l10n.preserve(title), head)
        title_label.setObjectName("dialogTitle")
        if title_trailing is None:
            head_layout.addWidget(title_label)
        else:
            title_row = QWidget(head)
            title_row.setObjectName("dialogTitleRow")
            title_row_layout = QHBoxLayout(title_row)
            title_row_layout.setContentsMargins(0, 0, 0, 0)
            title_row_layout.setSpacing(8)
            title_row_layout.addWidget(title_label)
            title_row_layout.addStretch(1)
            title_trailing.setParent(title_row)
            title_row_layout.addWidget(title_trailing, 0, Qt.AlignRight | Qt.AlignVCenter)
            head_layout.addWidget(title_row)

        if subtitle:
            subtitle_label = l10n.localized(QLabel, l10n.preserve(subtitle), head)
            subtitle_label.setObjectName("dialogSubtitle")
            subtitle_label.setWordWrap(True)
            head_layout.addWidget(subtitle_label)

        outer.addWidget(head)

    rule = QFrame()
    rule.setObjectName("dialogHeadRule")
    rule.setFrameShape(QFrame.NoFrame)
    outer.addWidget(rule)

    body = QVBoxLayout()
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(SPACING)
    outer.addLayout(body, 1)

    # Held on the dialog so `dialog_footer` can find where to put itself
    # without every caller having to pass the layout back in.
    dialog._shell_outer = outer  # noqa: SLF001 -- the shell's own bookkeeping
    return body


def expand_dialog_height(dialog: QDialog, height: int) -> None:
    """Grow a dialog for content that needs extra vertical space."""
    available_height = dialog.screen().availableGeometry().height() - 80
    if dialog.height() < min(height, available_height):
        dialog.resize(dialog.width(), min(height, available_height))


def dialog_footer(
    dialog: QDialog,
    *,
    primary: QPushButton | None = None,
    secondary: QPushButton | None = None,
    destructive: QPushButton | None = None,
    leading: QWidget | None = None,
) -> QWidget:
    """The button row: destructive on the left, the rest on the right.

    The gap between them is the point. `Delete Selected` used to sit shoulder to
    shoulder with `Cancel`, and a delete that is one slip away from the button
    you press to back out is a delete that happens by accident. Putting it at
    the other end costs nothing and is the only protection a modal offers.

    Right-hand order is secondary then primary, so the affirmative one is always
    the last thing before the corner -- the same place in every window.
    """
    footer = QWidget()
    footer.setObjectName("dialogFooter")
    row = QHBoxLayout(footer)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)

    if destructive is not None:
        destructive.setObjectName("danger")
        row.addWidget(destructive)
    if leading is not None:
        # `Don't show this again` and its kind: a control about the dialog
        # rather than an answer to it, so it sits away from the answers.
        row.addWidget(leading)
    row.addStretch(1)
    if secondary is not None:
        row.addWidget(secondary)
    if primary is not None:
        primary.setObjectName("primary")
        primary.setDefault(True)
        row.addWidget(primary)

    outer = getattr(dialog, "_shell_outer", None)
    if outer is None:
        # A dialog that never called `dialog_body`. Returning the row unplaced
        # would leave it a top-level window -- see `SettingsCard`'s sub-line.
        raise RuntimeError("dialog_footer needs dialog_body to have run first")
    outer.addWidget(footer)
    return footer


def dialog_card(text: str) -> QFrame:
    """The tinted "read this" paragraph -- Auto-Reroll, the OBS reminder.

    Object name unchanged from when these were the only styled dialogs in the
    app, so the rule in the redesign sheet still finds them. What changed is
    that the card no longer carries a title of its own: it sits under the shared
    head, and two titles in one small window read as two separate things.
    """
    card = QFrame()
    card.setObjectName("WarningCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(0)
    body = l10n.localized(QLabel, l10n.preserve(text), card)
    body.setObjectName("dialogCardText")
    body.setWordWrap(True)
    body.setTextFormat(Qt.RichText)
    layout.addWidget(body)
    return card


def dialog_info_card(text: str) -> QFrame:
    """A neutral blue information card for a completed action that needs follow-up."""
    card = QFrame()
    card.setObjectName("InfoCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(0)
    body = l10n.localized(QLabel, l10n.preserve(text), card)
    body.setObjectName("dialogCardText")
    body.setWordWrap(True)
    body.setTextFormat(Qt.RichText)
    layout.addWidget(body)
    return card


def dialog_danger_card(text: str) -> QFrame:
    """A red troubleshooting card for a failure the user may need to diagnose."""
    card = QFrame()
    card.setObjectName("DangerInfoCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(0)
    body = l10n.localized(QLabel, l10n.preserve(text), card)
    body.setObjectName("dialogCardText")
    body.setWordWrap(True)
    body.setTextFormat(Qt.RichText)
    layout.addWidget(body)
    return card


def fit_dialog_header(dialog, header, *, base_width=DIALOG_REGULAR):
    """Keep translated navigation readable within the shared dialog sizing policy."""
    margins = dialog.layout().contentsMargins()
    dialog.setMinimumWidth(max(base_width, header.sizeHint().width() + margins.left() + margins.right()))


def dialog_note(text: str, *, parent: QWidget | None = None) -> QLabel:
    """A muted line under the content -- the "you can turn this off" sentence."""
    note = l10n.localized(QLabel, l10n.preserve(text), parent)
    note.setObjectName("dialogNote")
    note.setWordWrap(True)
    note.setTextFormat(Qt.RichText)
    return note


class AppNoticeDialog(QDialog):
    """A small app-styled outcome dialog for actions outside a full editor."""

    def __init__(
        self,
        parent,
        *,
        title: str,
        message: str,
        subtitle: str = "",
        danger: bool = False,
        button_text: str = "Close",
    ) -> None:
        super().__init__(parent)
        l10n.display(self, 'setWindowTitle', l10n.preserve(title))
        self.setModal(True)
        body = dialog_body(
            self,
            title=l10n.preserve(title),
            subtitle=l10n.preserve(subtitle),
            width=DIALOG_REGULAR,
        )
        rendered = l10n.transform(l10n.preserve(message), lambda value: escape(value).replace("\n", "<br>"))
        body.addWidget(
            dialog_danger_card(rendered) if danger else dialog_info_card(rendered)
        )
        close_button = l10n.localized(QPushButton, l10n.term(button_text))
        close_button.clicked.connect(self.accept)
        dialog_footer(self, primary=close_button)


class AppConfirmDialog(QDialog):
    """An app-styled confirmation with an explicit, testable result."""

    def __init__(
        self,
        parent,
        *,
        title: str,
        message: str,
        confirm_text: str,
        subtitle: str = "",
        note: str = "",
        destructive: bool = False,
    ) -> None:
        super().__init__(parent)
        self.confirmed = False
        l10n.display(self, 'setWindowTitle', l10n.preserve(title))
        self.setModal(True)
        body = dialog_body(
            self,
            title=l10n.preserve(title),
            subtitle=l10n.preserve(subtitle),
            width=DIALOG_REGULAR,
        )
        rendered = l10n.transform(l10n.preserve(message), lambda value: escape(value).replace("\n", "<br>"))
        body.addWidget(
            dialog_danger_card(rendered) if destructive else dialog_info_card(rendered)
        )
        if note:
            body.addWidget(dialog_note(l10n.transform(l10n.preserve(note), lambda value: escape(value).replace("\n", "<br>"))))
        cancel_button = l10n.localized(QPushButton, l10n.tr('Cancel'))
        cancel_button.clicked.connect(self.reject)
        confirm_button = l10n.localized(QPushButton, l10n.preserve(confirm_text))
        confirm_button.clicked.connect(self._confirm)
        if destructive:
            dialog_footer(
                self,
                secondary=cancel_button,
                destructive=confirm_button,
            )
        else:
            dialog_footer(self, secondary=cancel_button, primary=confirm_button)

    def _confirm(self) -> None:
        self.confirmed = True
        self.accept()


def _release_transient_dialog(dialog: QDialog) -> None:
    try:
        dialog.deleteLater()
    except RuntimeError:
        pass


def show_app_notice(
    parent,
    *,
    title: str,
    message: str,
    subtitle: str = "",
    danger: bool = False,
    button_text: str = "Close",
) -> None:
    dialog = AppNoticeDialog(
        parent,
        title=title,
        message=message,
        subtitle=subtitle,
        danger=danger,
        button_text=button_text,
    )
    try:
        dialog.exec()
    finally:
        _release_transient_dialog(dialog)


def ask_app_confirmation(
    parent,
    *,
    title: str,
    message: str,
    confirm_text: str,
    subtitle: str = "",
    note: str = "",
    destructive: bool = False,
) -> bool:
    dialog = AppConfirmDialog(
        parent,
        title=title,
        message=message,
        confirm_text=confirm_text,
        subtitle=subtitle,
        note=note,
        destructive=destructive,
    )
    try:
        dialog.exec()
        return dialog.confirmed
    finally:
        _release_transient_dialog(dialog)
