"""
Modal dialog screens used by the ``fremor map`` TUI.
"""

from typing import Optional

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from ..cmor_reduce import REDUCE_METHODS
from .table_settings import GRID_FIELDS, TABLE_SETTING_FIELDS, normalize_table_settings


# ---------------------------------------------------------------------------
# the TUI itself
# ---------------------------------------------------------------------------

class TableSettingsScreen(ModalScreen):
    """Modal dialog editing one table_target's grid and surface-pressure settings. Dismisses
    with the entered TABLE_SETTING_FIELDS values (validated, not yet staged), or None if
    cancelled. Enter in any field or the Stage button submits; Escape or Cancel closes it."""

    CSS = """
    TableSettingsScreen {
        align: center middle;
    }
    #settings_dialog {
        width: 80;
        max-width: 100%;
        height: auto;
        max-height: 100%;
        border: thick $accent;
        background: $surface;
        padding: 0 1;
    }
    .settings_row {
        height: 3;
    }
    .settings_row Label {
        width: 16;
        padding-top: 1;
    }
    .settings_row Input {
        width: 1fr;
    }
    #settings_error {
        color: $error;
        height: auto;
    }
    #settings_buttons {
        height: auto;
        margin-top: 1;
    }
    #settings_buttons Button {
        margin-right: 2;
    }
    """

    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, table_name: str, settings: dict, exp_grid: dict):
        super().__init__()
        self.table_name = table_name
        self.settings = settings
        self.exp_grid = exp_grid

    def _placeholder(self, field: str) -> str:
        if field in GRID_FIELDS:
            exp_value = self.exp_grid.get(field)
            return (f'empty: use exp_json ({exp_value})' if exp_value
                    else "empty: use the experiment config's")
        if field == 'ps_component':
            return 'optional pp component holding ps, e.g. atmos'
        return 'default: ps'

    def compose(self) -> ComposeResult:
        """Build the table settings dialog controls."""
        with VerticalScroll(id='settings_dialog'):
            yield Static(f'{self.table_name}: grid and surface-pressure settings')
            for field in TABLE_SETTING_FIELDS:
                with Horizontal(classes='settings_row'):
                    yield Label(field)
                    yield Input(value=self.settings.get(field) or '',
                                placeholder=self._placeholder(field), id=f'field_{field}')
            yield Static('', id='settings_error')
            with Horizontal(id='settings_buttons'):
                yield Button('Stage', variant='primary', id='settings_ok')
                yield Button('Cancel', id='settings_cancel')

    def _submit(self) -> None:
        values = {field: self.query_one(f'#field_{field}', Input).value
                  for field in TABLE_SETTING_FIELDS}
        try:
            normalize_table_settings(values)
        except ValueError as exc:
            self.query_one('#settings_error', Static).update(str(exc))
            return
        self.dismiss(values)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter in any field submits the dialog."""
        event.stop()
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Stage submits the dialog, Cancel closes it."""
        event.stop()
        if event.button.id == 'settings_ok':
            self._submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        """Escape closes the dialog without staging anything."""
        self.dismiss(None)


# what each reduce method (see cmor_reduce) does, for the reduce picker
_REDUCE_DESCRIPTIONS = {
    None: 'none -- CMORize the input as it is',
    'zonal_mean': 'zonal_mean -- average over longitude (needs a 1-D longitude axis)',
}
_NO_REDUCE_ID = 'none'


class ReduceScreen(ModalScreen):
    """Modal picker for a mapping's reduce method. Dismisses with ``{'reduce': method}``
    (method None for no reduction) when an option is chosen with Enter, or None if cancelled
    with Escape."""

    CSS = """
    ReduceScreen {
        align: center middle;
    }
    #reduce_dialog {
        width: 80;
        max-width: 100%;
        height: auto;
        border: thick $accent;
        background: $surface;
        padding: 0 1;
    }
    #reduce_options {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, title: str, current: Optional[str]):
        super().__init__()
        self.title_text = title
        self.current = current

    def compose(self) -> ComposeResult:
        """Build the reduction-method picker."""
        methods = [None] + sorted(REDUCE_METHODS)
        options = [Option(_REDUCE_DESCRIPTIONS.get(method, method), id=method or _NO_REDUCE_ID)
                   for method in methods]
        with Vertical(id='reduce_dialog'):
            yield Static(self.title_text)
            option_list = OptionList(*options, id='reduce_options')
            option_list.highlighted = methods.index(self.current) if self.current in methods else 0
            yield option_list
            yield Static('Enter to stage, Escape to cancel', classes='hint')

    def on_mount(self) -> None:
        """Focus the options, so the arrow keys and Enter work straight away."""
        self.query_one('#reduce_options', OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Enter on an option chooses it."""
        event.stop()
        option_id = event.option.id
        self.dismiss({'reduce': None if option_id == _NO_REDUCE_ID else option_id})

    def action_cancel(self) -> None:
        """Escape closes the picker without staging anything."""
        self.dismiss(None)
