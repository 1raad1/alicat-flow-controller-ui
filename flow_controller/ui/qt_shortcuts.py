"""The keys of the three batch commands, and the dialog that changes them.

Each of **Set all flows**, **Zero fuel** and **Zero all** has one key, kept in
the UI config file under ``keys``.  A key is either a function key or a
combination with Ctrl or Alt: a bare letter or digit would be taken from every
set-point field in the window.

The names used here are the ones ``SafetyBar`` gives its buttons.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QKeySequenceEdit, QPushButton,
    QVBoxLayout,
)

from . import qt_config
from . import qt_motion as motion
from . import qt_theme as theme
from .qt_widgets import label

#: Button name, the name of its key in the config file, and what it is called.
ACTIONS = (
    ('SET ALL FLOWS', 'set_all', 'Set all flows'),
    ('ZERO FUEL', 'zero_fuel', 'Zero fuel'),
    ('ZERO ALL', 'zero_all', 'Zero all'),
)

#: The key each command has until one is chosen, by button name.
DEFAULT_KEYS = {name: qt_config.DEFAULTS['keys'][stored]
                for name, stored, _title in ACTIONS}

TITLES = {name: title for name, _stored, title in ACTIONS}

_HELD = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
         | Qt.KeyboardModifier.MetaModifier)


def _code(key):
    return int(getattr(key, 'value', key))


def normalise(text):
    """``text`` as Qt writes a single key, or ``''`` when it is not one."""
    sequence = QKeySequence(str(text or '').strip())
    if sequence.count() != 1:
        return ''
    return sequence.toString(QKeySequence.SequenceFormat.PortableText)


def shown(text):
    """The key as the operator's keyboard names it, for a hint or a tooltip."""
    return QKeySequence(text).toString(QKeySequence.SequenceFormat.NativeText)


def key_code(text):
    """The key itself, without Ctrl, Alt or Shift; ``None`` for no key."""
    sequence = QKeySequence(text)
    return _code(sequence[0].key()) if sequence.count() else None


def problem(text):
    """Why ``text`` cannot be a command's key, or ``None`` when it can.

    No key at all is allowed: the command is then reached by its button only.
    """
    if not str(text or '').strip():
        return None
    key = normalise(text)
    if not key:
        return 'is not a single key'
    combination = QKeySequence(key)[0]
    function_key = (_code(Qt.Key.Key_F1) <= _code(combination.key())
                    <= _code(Qt.Key.Key_F35))
    if not function_key and not (combination.keyboardModifiers() & _HELD):
        return 'must be a function key, or include Ctrl or Alt'
    return None


def check(keys):
    """What is wrong with a whole set of keys, or ``None``."""
    seen = {}
    for name, _stored, title in ACTIONS:
        text = keys.get(name, '')
        wrong = problem(text)
        if wrong:
            return f'{title}: the key {wrong}.'
        key = normalise(text)
        if key and key in seen:
            return (f'{seen[key]} and {title} cannot share '
                    f'{shown(key)}.')
        if key:
            seen[key] = title
    return None


def from_config(config):
    """The keys a config asks for, by button name.

    A hand-edited file that asks for something unusable gets the defaults,
    all three, rather than a window where one stop has silently lost its key.
    """
    stored = config.get('keys') if isinstance(config, dict) else None
    stored = stored if isinstance(stored, dict) else {}
    keys = {name: stored.get(key, DEFAULT_KEYS[name])
            for name, key, _title in ACTIONS}
    if check(keys):
        return dict(DEFAULT_KEYS)
    return {name: normalise(text) for name, text in keys.items()}


def to_config(keys):
    """``keys`` by the names the config file uses."""
    return {stored: normalise(keys.get(name, ''))
            for name, stored, _title in ACTIONS}


class ShortcutsDialog(QDialog):
    """Choose the key of each batch command.

    ``saved`` says whether Save was pressed with a usable set; ``keys()`` is
    then what was chosen.  Nothing is written or changed here.
    """

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        motion.fade_in(self)
        self.setWindowTitle('Keyboard shortcuts')
        self.setModal(True)
        self.saved = False
        self.edits = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.PAD_XL, theme.PAD_LG,
                                 theme.PAD_XL, theme.PAD_LG)
        outer.setSpacing(theme.PAD_MD)
        outer.addWidget(label('Keyboard shortcuts', color=theme.TEXT_BRIGHT,
                              size=13, bold=True))
        note = label(
            'Click a field and press the new key: a function key, or a '
            'combination with Ctrl or Alt. Set all flows sends while its key '
            'is held, as its button does. The two stops act on one press.',
            color=theme.TEXT_MUTED, size=9)
        note.setWordWrap(True)
        outer.addWidget(note)

        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.PAD_LG)
        grid.setVerticalSpacing(theme.PAD_SM)
        for line, (name, _stored, title) in enumerate(ACTIONS):
            grid.addWidget(label(title, color=theme.TEXT, size=10), line, 0)
            edit = QKeySequenceEdit(QKeySequence(keys.get(name, '')))
            edit.setMaximumSequenceLength(1)
            edit.setClearButtonEnabled(True)
            edit.setAccessibleName(f'Key for {title}')
            edit.setMinimumWidth(theme.scale(170))
            edit.keySequenceChanged.connect(self._clear_error)
            grid.addWidget(edit, line, 1)
            self.edits[name] = edit
        grid.setColumnStretch(0, 1)
        outer.addLayout(grid)

        self.error = label('', color=theme.DANGER_TEXT, size=9)
        self.error.setWordWrap(True)
        self.error.hide()
        outer.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.setSpacing(theme.PAD_SM)
        self.defaults_button = QPushButton('Restore defaults')
        self.defaults_button.setProperty('variant', 'quiet')
        self.defaults_button.setAutoDefault(False)
        self.defaults_button.clicked.connect(self._restore)
        buttons.addWidget(self.defaults_button)
        buttons.addStretch(1)
        cancel = QPushButton('Cancel')
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.save_button = QPushButton('Save')
        self.save_button.setProperty('variant', 'accent')
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self._save)
        buttons.addWidget(self.save_button)
        outer.addSpacing(theme.PAD_XS)
        outer.addLayout(buttons)
        self.setMinimumWidth(theme.scale(440))

    def keys(self):
        """What the fields hold, by button name."""
        return {name: normalise(edit.keySequence().toString(
                    QKeySequence.SequenceFormat.PortableText))
                for name, edit in self.edits.items()}

    def _restore(self):
        for name, edit in self.edits.items():
            edit.setKeySequence(QKeySequence(DEFAULT_KEYS[name]))

    def _clear_error(self, *_args):
        self.error.hide()

    def _save(self):
        wrong = check(self.keys())
        if wrong:
            self.error.setText(wrong)
            self.error.show()
            return
        self.saved = True
        self.accept()
