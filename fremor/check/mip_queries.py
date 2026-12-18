"""
MIP-table lookups for ``fremor check``: which ``variable_entry`` keys a bare variable name
matches, and the vertical dims, attribute values, lat-lon-ness and value-range bounds the
table declares for it.
"""

import logging
from typing import Optional, Union

from ..cmor_constants import ACCEPTED_VERT_DIMS
from ..brands import split_cmip7_name

fre_logger = logging.getLogger(__name__)


# vertical-coordinate tokens recognized on the MIP-table side of the dims check. Reuses
# ACCEPTED_VERT_DIMS (cmor_mixer's accepted *input* vertical dim names, several of which --
# plevNN, height2m, landuse -- pass straight through as MIP-table names too) plus the
# canonical MIP-table-only hybrid-sigma names that INPUT_TO_MIP_VERT_DIM maps input dims onto.
KNOWN_MIP_VERTICAL_TOKENS = set(ACCEPTED_VERT_DIMS) | {'alevel', 'alevhalf', 'olevel', 'olevhalf'}
MIP_RANGE_FIELDS = ('valid_min', 'valid_max', 'ok_min_mean_abs', 'ok_max_mean_abs')


def _mip_table_vertical_token(mip_dims: Union[str, list]) -> Optional[str]:
    """Pick the vertical-coordinate token out of a MIP table variable's 'dimensions' entry
    (e.g. 'longitude latitude alevel time' -> 'alevel'), or None if the variable has no
    vertical dimension. 'dimensions' is a space-delimited string in CMIP6/CMIP6Plus tables
    but a JSON list in CMIP7 tables."""
    tokens = (mip_dims or '').split() if isinstance(mip_dims, str) else (mip_dims or [])
    for token in tokens:
        if token in KNOWN_MIP_VERTICAL_TOKENS or token.startswith('plev'):
            return token
    return None


def matching_variable_keys(variable_entry: dict, var: str, mip_era: str) -> list:
    """``variable_entry`` keys that correspond to bare variable name `var`. For
    CMIP6/CMIP6Plus this is just ``[var]`` (if present); for CMIP7 a bare variable name can
    have multiple brands, each keyed as ``{var}_{brand}``, so every matching brand key is
    returned -- unless `var` is itself one of those branded keys, which matches just itself."""
    if mip_era.lower() == 'cmip7':
        if var in variable_entry:
            return [var]
        return [key for key in variable_entry if split_cmip7_name(key)[0] == var]
    return [var] if var in variable_entry else []


def mip_variable_vertical_tokens(table_data: dict, var: str, mip_era: str) -> list:
    """All distinct vertical-dimension tokens declared for `var` in this MIP table. For
    CMIP6/CMIP6Plus there's exactly one entry; for CMIP7 a bare variable name can have
    multiple brands, each potentially expecting a different vertical coordinate -- so every
    brand's token is a valid match (mirrors how filter_brands disambiguates at run time)."""
    variable_entry = table_data.get('variable_entry', {})
    keys = matching_variable_keys(variable_entry, var, mip_era)

    tokens = []
    for key in keys:
        token = _mip_table_vertical_token(variable_entry[key].get('dimensions', ''))
        if token not in tokens:
            tokens.append(token)
    return tokens


def mip_variable_field_values(table_data: dict, var: str, mip_era: str, field: str) -> list:
    """All distinct non-empty `field` values (e.g. 'units', 'cell_methods') declared for `var`
    across every matching variable_entry key in this MIP table -- for CMIP7 a bare variable
    name can have multiple brands, each potentially declaring a different value, all of which
    count as valid."""
    variable_entry = table_data.get('variable_entry', {})
    keys = matching_variable_keys(variable_entry, var, mip_era)

    values = []
    for key in keys:
        value = variable_entry[key].get(field)
        if value and value not in values:
            values.append(value)
    return values


def mip_variable_is_lat_lon(table_data: dict, var: str, mip_era: str) -> bool:
    """Whether any of `var`'s MIP-table entries is on a longitude/latitude grid."""
    variable_entry = table_data.get('variable_entry', {})
    for key in matching_variable_keys(variable_entry, var, mip_era):
        dims = variable_entry[key].get('dimensions', '')
        tokens = dims.split() if isinstance(dims, str) else (dims or [])
        if 'longitude' in tokens and 'latitude' in tokens:
            return True
    return False


def mip_variable_range_bounds(table_data: dict, var: str, mip_era: str) -> dict:
    """The MIP table's declared value-range bounds for `var`: ``valid_min``/``valid_max``
    (absolute per-value bounds) and ``ok_min_mean_abs``/``ok_max_mean_abs`` (bounds on the
    mean absolute value across the field), as floats. A bound is None if the table leaves it
    blank, or if matching CMIP7 brands declare inconsistent values for it (safer to skip than
    to guess which brand applies)."""
    variable_entry = table_data.get('variable_entry', {})
    keys = matching_variable_keys(variable_entry, var, mip_era)

    bounds = {}
    for field in MIP_RANGE_FIELDS:
        values = set()
        for key in keys:
            raw = variable_entry[key].get(field)
            if raw in (None, ''):
                continue
            try:
                values.add(float(raw))
            except (TypeError, ValueError):
                pass
        bounds[field] = values.pop() if len(values) == 1 else None
    return bounds
