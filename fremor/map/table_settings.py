"""
table_target grid / surface-pressure settings helpers for ``fremor map``.
"""

import logging
from pathlib import Path
from typing import Optional

from .._io import get_json_file_data

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# table_target grid / surface-pressure settings
# ---------------------------------------------------------------------------

# a table_target's gridding block -- fremor yaml needs all three or none, and with none CMOR
# keeps the experiment config's grid_label / grid / nominal_resolution
GRID_FIELDS = ('grid_label', 'grid_desc', 'nom_res')
# a table_target's optional named surface-pressure source (see resolve_named_ps_source)
PS_FIELDS = ('ps_component', 'ps_local_name')
TABLE_SETTING_FIELDS = GRID_FIELDS + PS_FIELDS
# the table_target keys the settings above live under
TABLE_SETTING_KEYS = ('gridding',) + PS_FIELDS
# experiment config keys CMOR falls back to when a table_target has no gridding block
_EXP_GRID_KEYS = {'grid_label': 'grid_label', 'grid_desc': 'grid', 'nom_res': 'nominal_resolution'}


def normalize_table_settings(values: dict) -> dict:
    """Strip every TABLE_SETTING_FIELDS value, turning blanks into None, and check the
    combination is one fremor yaml accepts.

    :raises ValueError: if only some of the gridding fields are set, or ps_local_name is set
        without ps_component.
    """
    settings = {}
    for field in TABLE_SETTING_FIELDS:
        value = values.get(field)
        value = str(value).strip() if value is not None else ''
        settings[field] = value or None
    grid_set = [field for field in GRID_FIELDS if settings[field] is not None]
    if grid_set and len(grid_set) != len(GRID_FIELDS):
        raise ValueError('grid_label, grid_desc and nom_res must all be set, or all left empty '
                         "to use the experiment config's")
    if settings['ps_local_name'] is not None and settings['ps_component'] is None:
        raise ValueError('ps_local_name needs a ps_component to read it from')
    return settings


def format_table_settings(table_name: str, settings: dict, exp_grid: dict, ps_info: dict,
                          freq: Optional[str] = None) -> str:
    """Render a table_target's grid and surface-pressure settings for the cmip-tree detail
    box, shown when a MIP table node itself is selected."""
    lines = [f'{table_name}' + (f'  (freq={freq})' if freq else ''), '', 'gridding:']
    if settings['grid_label'] is None:
        lines.append("  not set -- CMOR uses the experiment config's")
        for field, exp_key in _EXP_GRID_KEYS.items():
            lines.append(f'  {field}: {exp_grid.get(field) or "?"}  (exp_json {exp_key})')
    else:
        lines.extend(f'  {field}: {settings[field]}' for field in GRID_FIELDS)

    lines += ['', 'surface pressure (ps), for hybrid-sigma variables -- searched in order:']
    if not ps_info['declares_ps']:
        lines.append('  1. table ps: no ps entry in this table')
    elif ps_info['sources']:
        sources = ', '.join(f'{comp}:{key}' for comp, key in ps_info['sources'])
        lines.append(f'  1. table ps: mapped from {sources}')
    else:
        lines.append('  1. table ps: in the table, but not mapped')
    lines.append('  2. the companion .ps.nc file next to each input file')
    if settings['ps_component'] is None:
        lines.append('  3. ps_component: not set')
    else:
        local_name = settings['ps_local_name'] or 'ps (default)'
        lines.append(f"  3. ps_component: {settings['ps_component']}, ps_local_name: {local_name}")
    lines += ['', "press 'e' to edit"]
    return '\n'.join(lines)


def read_exp_grid(exp_json: Optional[str]) -> dict:
    """The experiment config's grid values CMOR falls back to, keyed like GRID_FIELDS --
    empty if the file is missing or unreadable, since it's only shown for reference."""
    if not exp_json or not Path(exp_json).is_file():
        return {}
    try:
        exp_data = get_json_file_data(exp_json)
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not read exp_json %s: %s', exp_json, exc)
        return {}
    return {field: exp_data.get(exp_key) for field, exp_key in _EXP_GRID_KEYS.items()}
