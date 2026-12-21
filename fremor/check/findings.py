"""
Per-variable input-file findings for ``fremor check``: vertical dimension (``check_dims``),
units/cell_methods (``check_attrs``) and value range (``check_range``) of a representative
input file, compared against what the MIP table declares.
"""

import logging
import re
from pathlib import Path
from typing import Optional, Sequence, Union

import numpy as np
from netCDF4 import Dataset

from ..cmor_constants import ACCEPTED_VERT_DIMS, INPUT_TO_MIP_VERT_DIM
from ..netcdf_utils import get_vertical_dimension
from ..ps_companion import find_ps_companion
from .coverage import file_is_offline

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# dims check: does the input file's actual vertical dimension match what the
# MIP table declares (differentiating e.g. plevNN from alevel), and -- for
# hybrid-sigma variables -- is the companion .ps.nc file present?
# ---------------------------------------------------------------------------

# sentinel distinguishing "file exists but couldn't be opened/read" (status should be
# reported as unknown -- the check never actually ran) from a cleanly-read file that simply
# has no vertical dimension (int 0, an actual finding).
_INSPECTION_ERROR = object()


def _scalar_vertical_token(dataset: Dataset, local_var: str, mip_vert_tokens: Sequence) -> Optional[str]:
    """Detect a scalar (0-dim) Z-coordinate referenced via local_var's 'coordinates' attribute
    (e.g. FRE pp output's generic 'height' coordinate for a 2m variable) -- the same case
    the CMORization path's own scalar-Z-coordinate detection (scalar_z_coords, called from
    rewrite_inputs.open_input) handles. Such a coordinate isn't named after its MIP-table
    token, so -- exactly like rewrite_inputs.read_vertical_coords does via
    mip_table_coord_dims -- the matching token is inferred from
    `mip_vert_tokens` (the table's own declared dims) rather than the coordinate's own name.
    Returns None if no scalar Z-coordinate is found, or none of mip_vert_tokens names a
    recognized scalar-coordinate-style token."""
    try:
        coord_attr = dataset.variables[local_var].coordinates
    except (KeyError, AttributeError):
        return None
    has_scalar_z = any(
        coord_name in dataset.variables and
        len(dataset.variables[coord_name].dimensions) == 0 and
        getattr(dataset.variables[coord_name], 'axis', None) == 'Z'
        for coord_name in coord_attr.split()
    )
    if not has_scalar_z:
        return None
    for token in mip_vert_tokens:
        if token is not None and token in ACCEPTED_VERT_DIMS:
            return token
    return None


def _input_vertical_token(nc_path: str, local_var: str,
                          mip_vert_tokens: Sequence = ()) -> Union[str, int]:
    """Best-effort read of the input file's vertical dimension name, mapped to its MIP-table
    equivalent (the same INPUT_TO_MIP_VERT_DIM lookup brands.filter_brands uses for
    CMIP7 brand disambiguation). Falls back to detecting a scalar Z-coordinate (see
    ``_scalar_vertical_token``) when no array-dimension vertical dim is found. Only header
    metadata is inspected, never variable data.

    :return: the resolved MIP-table vertical token, 0 if no vertical dimension is found at
        all, or ``_INSPECTION_ERROR`` if the file exists but can't be opened/read (e.g.
        corrupt netCDF) -- distinct from 0 so callers don't mistake a failed inspection for a
        clean "no vertical dim" finding.
    """
    try:
        with Dataset(nc_path, 'r') as dataset:
            vert_dim = get_vertical_dimension(dataset, local_var)
            if vert_dim == 0:
                return _scalar_vertical_token(dataset, local_var, mip_vert_tokens) or 0
    except Exception:
        fre_logger.debug('could not inspect %s in %s for vertical dim', local_var, nc_path,
                         exc_info=True)
        return _INSPECTION_ERROR
    return INPUT_TO_MIP_VERT_DIM.get(vert_dim.lower(), vert_dim.lower())


def _ps_companion_path(path: Path) -> Path:
    """Path of the same-date '.ps.nc' companion file cmor_stage.py also collects alongside a
    hybrid-sigma variable's primary file, e.g. 'atmos.197901-198312.ta.nc' ->
    'atmos.197901-198312.ps.nc'."""
    parts = path.name.split('.')
    return path.with_name('.'.join((*parts[:-2], 'ps', 'nc')))


def ps_file_for(path: Path, ps_source: Optional[dict],
                ps_fallback: Optional[dict] = None) -> Optional[Path]:
    """The surface-pressure file fremor run would use for `path`, see ``find_ps_companion``."""
    ps_file, _ps_var, _searched = find_ps_companion(path, path.name.split('.')[-2],
                                                    ps_source, ps_fallback)
    return None if ps_file is None else Path(ps_file)


def vertical_dim_finding(mip_vert_tokens: list, files: list,
                         ps_source: Optional[dict] = None,
                         ps_fallback: Optional[dict] = None,
                         local_var: Optional[str] = None) -> dict:
    """Build the dims report entry for one variable, comparing its MIP-table-declared
    vertical dim(s) against the actual vertical dim found in a representative input file.
    `ps_source` locates the table's mapped ps variable, searched before the companion
    '.ps.nc' file; `ps_fallback` locates the yaml's ps_component, searched after it."""
    if not files:
        return {'status': 'unknown', 'reason': 'no input files found to inspect'}

    representative = files[0]
    local_var = local_var or representative.name.split('.')[-2]
    input_vert = _input_vertical_token(str(representative), local_var, mip_vert_tokens)

    if input_vert is _INSPECTION_ERROR:
        return {
            'status': 'unknown',
            'reason': f'could not inspect {representative} for vertical dim '
                      '(file is unreadable or corrupt)',
            'file': str(representative),
        }

    expects_vertical = any(token is not None for token in mip_vert_tokens)

    finding = {
        'file': str(representative),
        'mip_table_vertical_dims': [t for t in mip_vert_tokens if t is not None] or None,
        'input_vertical_dim': input_vert if input_vert != 0 else None,
    }

    if input_vert == 0:
        # None among mip_vert_tokens means at least one CMIP7 brand expects no vertical dim
        # at all -- a 2-D input can still be a valid (if ambiguous) match for that brand even
        # when other brands of the same bare variable name do expect one.
        finding['status'] = 'ok' if None in mip_vert_tokens else 'missing_vertical_dim'
    elif not expects_vertical:
        finding['status'] = 'unexpected_vertical_dim'
    elif input_vert in mip_vert_tokens:
        finding['status'] = 'ok'
    else:
        finding['status'] = 'vertical_dim_mismatch'
        if all(token is not None and token.startswith('plev') for token in mip_vert_tokens):
            finding['reason'] = (
                'target requires data on its requested pressure levels; supply matching '
                'pressure-level input or an explicitly validated vertical interpolation; '
                'renaming the input coordinate is not a conversion')

    if input_vert in ('alevel', 'alevhalf') and \
            ps_file_for(representative, ps_source, ps_fallback) is None:
        finding['missing_ps_file'] = str(_ps_companion_path(representative))
        if ps_source is not None:
            finding['missing_mapped_ps_in'] = ps_source['indir']
        if ps_fallback is not None:
            finding['missing_ps_component_in'] = ps_fallback['indir']

    return finding


# ---------------------------------------------------------------------------
# attrs check: do the input file's 'units' and 'cell_methods' attributes
# match what the MIP table declares for that variable? Only header metadata
# is inspected, never array data.
# ---------------------------------------------------------------------------

def _normalize_attr_value(value: str) -> str:
    """Whitespace-normalized form of an attribute string for comparison -- collapses runs of
    whitespace and strips leading/trailing, since real-world units/cell_methods strings can
    differ in incidental spacing (e.g. 'kg m-2 s-1' vs 'kg  m-2  s-1') without differing in
    meaning."""
    return ' '.join(str(value).split())


def _attr_status(mip_values: list, input_value: Optional[str]) -> str:
    """One attribute's check status: 'ok' if the table declares no value for it (nothing to
    check), or the input's value matches (after whitespace normalization) any of the table's
    declared values; 'missing' if the table declares a value but the input file has none at
    all; else 'mismatch'."""
    if not mip_values:
        return 'ok'
    if not input_value:
        return 'missing'
    normalized_targets = {_normalize_attr_value(v) for v in mip_values}
    return 'ok' if _normalize_attr_value(input_value) in normalized_targets else 'mismatch'


def _cell_methods_status(mip_values: list, input_value: Optional[str]) -> str:
    """Distinguish missing unqualified area metadata from conflicting methods or masks."""
    def normalized(value):
        return re.sub(r'\s*:\s*', ': ', _normalize_attr_value(value))

    targets = [normalized(value) for value in mip_values]
    source = normalized(input_value) if input_value else input_value
    status = _attr_status(targets, source)
    if status != 'mismatch':
        return status

    # FRE may declare only the temporal method. Do not infer the missing spatial operation.
    for target in targets:
        temporal_only = re.sub(r'^area: (?:mean )?(?=time:)', '', target)
        if temporal_only != target and source == temporal_only:
            return 'incomplete'
    return 'mismatch'


def _input_attrs(nc_path: str, local_var: str) -> Union[dict, object]:
    """Best-effort read of an input file's 'units' and 'cell_methods' attributes for
    local_var. Only header metadata is inspected, never array data.

    :return: ``{'units': ..., 'cell_methods': ...}`` (either may be None if the attribute
        isn't present), or ``_INSPECTION_ERROR`` if the file exists but can't be opened/read
        (e.g. corrupt netCDF) or doesn't contain local_var.
    """
    try:
        with Dataset(nc_path, 'r') as dataset:
            variable = dataset.variables[local_var]
            return {
                'units': getattr(variable, 'units', None),
                'cell_methods': getattr(variable, 'cell_methods', None),
            }
    except Exception:
        fre_logger.debug('could not inspect %s in %s for units/cell_methods', local_var,
                         nc_path, exc_info=True)
        return _INSPECTION_ERROR


def attrs_finding(mip_units: list, mip_cell_methods: list, files: list,
                  local_var: Optional[str] = None) -> dict:
    """Build the attrs report entry for one variable, comparing its MIP-table-declared
    ``units``/``cell_methods`` against the actual attributes found in a representative input
    file."""
    if not files:
        return {'status': 'unknown', 'reason': 'no input files found to inspect'}

    representative = files[0]
    local_var = local_var or representative.name.split('.')[-2]
    input_attrs = _input_attrs(str(representative), local_var)

    if input_attrs is _INSPECTION_ERROR:
        return {
            'status': 'unknown',
            'reason': f'could not inspect {representative} for units/cell_methods '
                      '(file is unreadable or corrupt)',
            'file': str(representative),
        }

    units_status = _attr_status(mip_units, input_attrs.get('units'))
    cell_methods_status = _cell_methods_status(mip_cell_methods, input_attrs.get('cell_methods'))
    status = 'mismatch'
    if units_status == 'ok' and cell_methods_status in {'ok', 'incomplete'}:
        status = cell_methods_status

    finding = {
        'status': status,
        'file': str(representative),
        'units': {
            'status': units_status,
            'mip_table': mip_units or None,
            'input': input_attrs.get('units'),
        },
        'cell_methods': {
            'status': cell_methods_status,
            'mip_table': mip_cell_methods or None,
            'input': input_attrs.get('cell_methods'),
        },
    }
    if cell_methods_status == 'incomplete':
        finding['cell_methods']['reason'] = (
            'temporal methods match an unqualified table entry, but input omits area metadata; '
            'confirm the spatial operation rather than assuming equivalence')
    if input_attrs.get('units') == '0-1' and '1' in mip_units:
        finding['units']['reason'] = (
            "'0-1' describes a range, not a CF unit; confirm fractional values and use '1'; "
            'no unit conversion or metadata rewrite is inferred')
    return finding


# ---------------------------------------------------------------------------
# range check: do the input file's actual data values fall within the MIP
# table's declared valid_min/valid_max/ok_min_mean_abs/ok_max_mean_abs?
# Unlike every other check in this module, this reads a file's full array of
# data, not just its header -- can be slow. A representative file that is
# still offline (archived, not staged) is skipped rather than triggering a
# tape retrieval.
# ---------------------------------------------------------------------------

def range_finding(bounds: dict, files: list, dmls_bin: Optional[str] = None,
                  local_var: Optional[str] = None) -> dict:
    """Build the range report entry for one variable: read a representative input file's
    actual data values and compare against `bounds` (see ``mip_variable_range_bounds``).
    Skipped (status 'skipped_offline') if the representative file is still offline, to avoid
    triggering a tape retrieval."""
    if not files:
        return {'status': 'unknown', 'reason': 'no input files found to inspect'}

    if not any(bound is not None for bound in bounds.values()):
        return {'status': 'ok', 'reason': 'MIP table declares no range bounds for this variable'}

    representative = files[0]
    local_var = local_var or representative.name.split('.')[-2]

    if file_is_offline(representative, dmls_bin):
        return {
            'status': 'skipped_offline',
            'reason': f'{representative} is offline (not staged) -- skipping rather than '
                      'triggering a tape retrieval',
            'file': str(representative),
        }

    try:
        with Dataset(str(representative), 'r') as dataset:
            data = dataset.variables[local_var][...]
    except Exception:
        fre_logger.debug('could not read %s in %s for range check', local_var, representative,
                         exc_info=True)
        return {
            'status': 'unknown',
            'reason': f'could not read {representative} (file is unreadable or corrupt)',
            'file': str(representative),
        }

    data = np.ma.masked_invalid(data)
    if data.count() == 0:
        return {
            'status': 'unknown',
            'reason': 'all values in the representative file are missing/masked',
            'file': str(representative),
        }

    actual_min = float(data.min())
    actual_max = float(data.max())
    actual_mean_abs = float(np.ma.abs(data).mean())

    problems = []
    if bounds['valid_min'] is not None and actual_min < bounds['valid_min']:
        problems.append(f"min {actual_min:g} < valid_min {bounds['valid_min']:g}")
    if bounds['valid_max'] is not None and actual_max > bounds['valid_max']:
        problems.append(f"max {actual_max:g} > valid_max {bounds['valid_max']:g}")
    if bounds['ok_min_mean_abs'] is not None and actual_mean_abs < bounds['ok_min_mean_abs']:
        problems.append(
            f"mean_abs {actual_mean_abs:g} < ok_min_mean_abs {bounds['ok_min_mean_abs']:g}")
    if bounds['ok_max_mean_abs'] is not None and actual_mean_abs > bounds['ok_max_mean_abs']:
        problems.append(
            f"mean_abs {actual_mean_abs:g} > ok_max_mean_abs {bounds['ok_max_mean_abs']:g}")

    return {
        'status': 'out_of_range' if problems else 'ok',
        'file': str(representative),
        'bounds': bounds,
        'actual_min': actual_min,
        'actual_max': actual_max,
        'actual_mean_abs': actual_mean_abs,
        'problems': problems,
    }
