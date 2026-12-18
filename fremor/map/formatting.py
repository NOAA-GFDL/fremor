"""
Display-text formatting and mapping-value helpers for ``fremor map``.
"""

import os
from collections import defaultdict
from pathlib import Path
from typing import Optional, Sequence

from ..cmor_reduce import varlist_target


def format_preview_text(local_var_name: str, source: str, data: dict) -> str:
    """Render a (source, data) preview pair from preview_nc_file into display text."""
    if source == 'none':
        return f'no preview available for variable "{local_var_name}"'

    lines = [f'[{source}] {local_var_name}']
    if source == 'ncinfo':
        dims = ','.join(data.get('dims') or [])
        lines.append(f'type={data.get("type")} dims=({dims})')
        for attr in data.get('attributes') or []:
            lines.append(f'  {attr.get("name")}: {attr.get("value")}')
    else:
        dims = data.get('dimensions')
        shape = data.get('shape')
        if dims is not None:
            lines.append(f'dims={",".join(dims)} shape={shape}')
        for key, val in data.items():
            if key in ('dimensions', 'shape'):
                continue
            lines.append(f'  {key}: {val}')
    return '\n'.join(lines)


def format_mapped_variables(mapped: list) -> str:
    """Render a MapSession.mapped_variables() result for the pp-file detail box."""
    if not mapped:
        return 'not mapped to any MIP variable in the currently loaded tables'
    lines = [f'  {table_name} / {cmip_var}' for table_name, cmip_var in mapped]
    return 'mapped MIP variables:\n' + '\n'.join(lines)


# ---------------------------------------------------------------------------
# MIP table variable_entry lookup, for the cmip-tree detail box
# ---------------------------------------------------------------------------

# variable_entry attributes shown in the detail box, in display order. Not every table
# variable has every attribute -- absent ones are simply skipped.
_VARIABLE_DETAIL_ATTRS = (
    'long_name', 'standard_name', 'units', 'cell_methods', 'cell_measures', 'dimensions',
    'out_name', 'type', 'positive', 'frequency', 'modeling_realm', 'comment',
)


def format_variable_detail(var: str, definitions: dict) -> str:
    """Render a MapSession.variable_definitions() result for the cmip-tree detail box. For a
    CMIP7 variable with more than one brand, each brand's variable_entry key is shown as its
    own labeled section since their attributes (e.g. cell_methods) can differ."""
    if not definitions:
        return f'no MIP table definition found for "{var}"'

    multi = len(definitions) > 1
    sections = []
    for key, entry in definitions.items():
        lines = [f'[{key}]'] if multi else []
        for attr in _VARIABLE_DETAIL_ATTRS:
            value = entry.get(attr)
            if value not in (None, ''):
                lines.append(f'{attr}: {value}')
        sections.append('\n'.join(lines))
    return '\n\n'.join(sections)


# ---------------------------------------------------------------------------
# mapping-source lookup (unknown-mapped values need their sources too, unlike
# fremor check's report which only keeps a flat list of the bad values)
# ---------------------------------------------------------------------------

def mapped_sources(table_name: str, varlists_by_table: dict) -> dict:
    """component/local_key sources for every mapped value found in this table's varlists,
    keyed by the mapped value -- whether or not it's actually a real table variable."""
    mapped = defaultdict(list)
    for component, _path, data in varlists_by_table.get(table_name, []):
        for gfdl_key, value in data.items():
            cmip_var = varlist_target(value)
            if cmip_var:
                mapped[cmip_var].append((component, gfdl_key))
    return mapped


def is_zonal_mean(definitions: dict) -> bool:
    """Whether every one of a variable's MIP table definitions (see
    MapSession.variable_definitions) is a zonal mean -- has a latitude dimension but no
    longitude one, e.g. CMIP6 AERmonZ ta. A CMIP7 variable that also has lat-lon brands (e.g.
    ta) is not, since there the reduce method picks the brand."""
    if not definitions:
        return False
    for entry in definitions.values():
        dims = entry.get('dimensions') or []
        dims = dims.split() if isinstance(dims, str) else dims
        if 'latitude' not in dims or 'longitude' in dims:
            return False
    return True


def remapped_value(old_value, cmip_var: str):
    """The varlist value mapping a key to cmip_var: an object value (see cmor_reduce) keeps
    its other fields, e.g. its reduce method, when re-pointed at another variable; clearing
    (cmip_var '') always leaves the plain '' placeholder."""
    if cmip_var and isinstance(old_value, dict):
        return {**old_value, 'name': cmip_var}
    return cmip_var


def infer_varlist_dir(table_targets: Sequence[dict]) -> Optional[str]:
    """
    Directory shared by every variable_list path in table_targets -- used when creating a
    brand-new varlist for a (table, component) pair that has no existing entry in the yaml.
    ``fremor config`` always writes every component's varlist into one shared varlist_dir, so
    the first variable_list path found is representative of all of them.
    """
    for table_target in table_targets:
        for comp in table_target.get('target_components') or []:
            return str(Path(os.path.expandvars(comp['variable_list'])).parent)
    return None
