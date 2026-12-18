"""
CMIP7 variable brands, e.g. ``tas_tavg-h2m-hxy-u``: listing, filtering, validating and resolving
the brand an input variable maps to, and the grid label a branded variable gets.
"""

import logging
import re
from pathlib import Path
from typing import Optional, Tuple, Union

from netCDF4 import Dataset

from .cmor_constants import ( CMIP6_HORIZONTAL_DIMS,
                              CMIP7_ICE_SHEET_AREA_LABELS,
                              CMIP7_MEAN_GRID_LABELS,
                              INPUT_TO_MIP_VERT_DIM )
from .cmor_reduce import REDUCE_METHODS
from .netcdf_utils import get_vertical_dimension, scalar_z_coords

fre_logger = logging.getLogger(__name__)


def is_time_point(cell_methods: str) -> bool:
    """Recognize instantaneous data despite whitespace variations in CF cell methods."""
    return re.search(r'\btime\s*:\s*point\b', cell_methods, re.IGNORECASE) is not None


def _brand_time_mismatch_reason(mip_dims: Union[list, str], has_time_dim: bool,
                                has_time_bnds: bool) -> Optional[str]:
    """Return why a brand's MIP time dimensions conflict with the input."""
    dimensions = mip_dims.split() if isinstance(mip_dims, str) else mip_dims
    mip_has_time = any(dim.startswith('time') for dim in dimensions)
    if not has_time_dim and mip_has_time:
        return ('MIP dims contain a time dimension '
                'but input data is time-invariant')
    if has_time_dim and has_time_bnds and 'time1' in mip_dims:
        return 'MIP dims contain time1 but input data has time_bnds'
    if has_time_dim and not has_time_bnds and 'time' in mip_dims and 'time1' not in mip_dims:
        return 'MIP dims contain time (mean) but input data lacks time_bnds'
    return None


_BRAND_MASK_CELL_METHODS = {
    'air': 'air',
    'cl': 'cloud',
    'ccl': 'convective_cloud',
    'crp': 'crops',
    'fis': 'floating_ice_shelf',
    'gis': 'grounded_ice_sheet',
    'ifs': 'ice_free_sea',
    'is': 'ice_sheet',
    'li': 'land_ice',
    'lnd': 'land',
    'multi': 'sector',
    'ng': 'natural_grasses',
    'pst': 'pastures',
    'scl': 'stratiform_cloud',
    'sea': 'sea',
    'si': 'sea_ice',
    'simp': 'sea_ice_melt_pond',
    'sir': 'sea_ice_ridges',
    'shb': 'shrubs',
    'sn': 'snow',
    'tree': 'trees',
    'ufs': 'unfrozen_soil',
    'veg': 'vegetation',
    'wl': 'wetland',
}


def _brand_cell_method_mismatch_reason(brand: str,
                                       cell_methods: str,
                                       has_time_dim: bool = True,
                                       check_mask: bool = True) -> Optional[str]:
    """Return why a brand's temporal prefix or masking suffix conflicts with cell methods."""
    normalized_methods = re.sub(r'\s*:\s*', ': ', re.sub(r'\s+', ' ', cell_methods)).lower()
    method_prefixes = (
        ('time: mean', 'tavg'),
        ('time: maximum', 'tmax'),
        ('time: minimum', 'tmin'),
        ('time: point', 'tpt'),
    )
    if has_time_dim:
        brand_temporal = brand.split('-')[0]
        for cell_method, method_prefix in method_prefixes:
            if cell_method in normalized_methods:
                if brand_temporal != method_prefix:
                    return (f'temporal prefix {brand_temporal} does not match '
                            f'cell_methods {cell_methods}')
                break

    if not check_mask:
        return None
    return _brand_mask_mismatch_reason(brand, cell_methods)


def _brand_mask_mismatch_reason(brand: str, cell_methods: str,
                                allow_missing: bool = False) -> Optional[str]:
    """Check the brand's masking suffix against CF cell methods."""
    normalized_methods = cell_methods.lower()
    brand_mask = brand.rsplit('-', maxsplit=1)[-1]
    where_masks = set(re.findall(r'\bwhere\s+([a-z][a-z0-9_]*)\b', normalized_methods))
    lsi_mean = re.search(
        r'\barea\s*:\s*mean\s*\(\s*over\s+land\s+and\s+sea\s+ice\s*\)',
        normalized_methods,
    ) is not None
    if allow_missing and not where_masks and not lsi_mean:
        return None

    if brand_mask == 'u':
        matches_mask = not where_masks and not lsi_mean
    elif brand_mask == 'lsi':
        matches_mask = lsi_mean
    elif brand_mask in _BRAND_MASK_CELL_METHODS:
        matches_mask = _BRAND_MASK_CELL_METHODS[brand_mask] in where_masks
    else:
        return None
    if not matches_mask:
        return (f'masking suffix {brand_mask} does not match '
                f'cell_methods {cell_methods}')
    return None


def _brand_has_expected_vertical_dimension(brand: str, mip_dims: Union[list, str],
                                           input_vert_dim: Union[str, int]) -> bool:
    """Whether a brand has the vertical dimension requested by the input data."""
    if input_vert_dim == 0:
        return True
    expected_mip_vert = INPUT_TO_MIP_VERT_DIM.get(
        input_vert_dim.lower(), input_vert_dim.lower())
    if expected_mip_vert is None or expected_mip_vert in mip_dims:
        return True
    fre_logger.debug('filtering out brand %s: expected MIP vert dim %s '
                     'not found in %s', brand, expected_mip_vert, mip_dims)
    return False


def filter_brands( brands: list,
                   target_var: str,
                   mip_var_cfgs: dict,
                   has_time_bnds: bool,
                   input_vert_dim: Union[str, int],
                   cell_methods: Optional[str] = None,
                   standard_name: Optional[str] = None,
                   has_time_dim: bool = True) -> str:
    """
    Disambiguate multiple CMIP7 variable brands by comparing input data
    properties against each candidate brand's MIP dimension list.

    Filters compare time and vertical dimensions, ``cell_methods`` (temporal
    method and, when candidates have different mask suffixes, mask), and the
    input variable's ``standard_name`` against each table entry.

    :param brands: List of candidate brand strings to filter.
    :type brands: list[str]
    :param target_var: The base variable name (before the brand suffix).
    :type target_var: str
    :param mip_var_cfgs: The full MIP table config dict (must contain
        ``'variable_entry'``).
    :type mip_var_cfgs: dict
    :param has_time_bnds: Whether the input dataset contains ``time_bnds``;
        ignored for explicit ``time: point`` data.
    :type has_time_bnds: bool
    :param cell_methods: Input variable's cell methods attribute, if available.
    :type cell_methods: str or None
    :param standard_name: Input variable's standard_name attribute, if available.
    :type standard_name: str or None
    :param input_vert_dim: The vertical dimension name from the input dataset,
        or ``0`` if no vertical dimension is present.
    :type input_vert_dim: str or int
    :param has_time_dim: Whether the input variable has a time dimension.
    :type has_time_dim: bool
    :raises ValueError: If zero or more than one brand survives filtering.
    :return: The single brand string that survived disambiguation.
    :rtype: str
    """
    if cell_methods is not None and is_time_point(cell_methods):
        has_time_bnds = False
    filtered_brands = []
    mask_suffixes = set()
    for brand in brands:
        suffix = brand.rsplit('-', maxsplit=1)[-1]
        if suffix in _BRAND_MASK_CELL_METHODS or suffix in {'lsi', 'u'}:
            mask_suffixes.add(suffix)
    check_mask = len(mask_suffixes) > 1
    for brand in brands:

        mip_key = f'{target_var}_{brand}'
        mip_dims = mip_var_cfgs['variable_entry'][mip_key]['dimensions']

        time_mismatch = _brand_time_mismatch_reason(
            mip_dims, has_time_dim, has_time_bnds)
        if time_mismatch is not None:
            fre_logger.debug('filtering out brand %s: %s', brand, time_mismatch)
            continue

        if not _brand_has_expected_vertical_dimension(brand, mip_dims, input_vert_dim):
            continue

        # Static fields may retain stale temporal cell_methods, but their masking still applies.
        if cell_methods is not None:
            cell_method_mismatch = _brand_cell_method_mismatch_reason(
                brand, cell_methods, has_time_dim=has_time_dim, check_mask=check_mask)
            if cell_method_mismatch is not None:
                fre_logger.debug('filtering out brand %s: %s', brand, cell_method_mismatch)
                continue

        fre_logger.debug('appending %s to list of possible brands', brand)
        filtered_brands.append(brand)

    if len(filtered_brands) == 1:
        fre_logger.info('cmip7 brand disambiguation successful, selected brand: %s',
                        filtered_brands[0])
        return filtered_brands[0]

    if len(filtered_brands) > 1 and standard_name is not None:
        standard_name_brands = []
        for brand in filtered_brands:
            mip_key = f'{target_var}_{brand}'
            mip_standard_name = mip_var_cfgs['variable_entry'][mip_key]['standard_name']
            if standard_name == mip_standard_name:
                standard_name_brands.append(brand)
            else:
                fre_logger.debug(
                    "filtering out brand %s: input var standard_name does not match mip table's",
                    brand,
                )
        filtered_brands = standard_name_brands
        if len(filtered_brands) == 1:
            fre_logger.info('cmip7 brand disambiguation successful, selected brand: %s',
                            filtered_brands[0])
            return filtered_brands[0]

    # no error logging here: callers probing input files (fremor check/map) expect failures
    if len(filtered_brands) == 0:
        raise ValueError(
            f'brands {brands} found for {target_var}, '
            f'but none survived disambiguation filtering')

    raise ValueError(
        f'multiple brands {filtered_brands} remain for {target_var} after '
        f'disambiguation - cannot determine which brand to use')


def scalar_wavelength_axis(ds: Dataset, local_var: str, target_var: str,
                           mip_var_cfgs: dict) -> Optional[Tuple[str, float]]:
    """Map a fixed wavelength in ``local_var``'s comment to its MIP-table dimension."""
    comment = getattr(ds.variables[local_var], 'comment', '')
    wavelength = re.search(
        r'\bwavelength\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*nm\b', comment, re.IGNORECASE
    ) if isinstance(comment, str) else None
    if wavelength is None:
        return None

    value = float(wavelength.group(1))
    for mip_var, entry in mip_var_cfgs['variable_entry'].items():
        if target_var not in (mip_var, split_cmip7_name(mip_var)[0]):
            continue
        dimensions = entry.get('dimensions', [])
        if isinstance(dimensions, str):
            dimensions = dimensions.split()
        for dimension in dimensions:
            table_wavelength = re.fullmatch(
                r'lambda([0-9]+(?:\.[0-9]+)?)nm', dimension, re.IGNORECASE
            )
            if table_wavelength and float(table_wavelength.group(1)) == value:
                return dimension, value
    return None


def _cmip7_brand_expected_rank(ds: Dataset, local_var: str, mip_dims: list) -> int:
    """Count MIP dimensions, excluding fixed heights that CMOR can supply."""
    fixed_heights = sum(bool(re.fullmatch(r'height\d+m', dim)) for dim in mip_dims)
    if fixed_heights and (scalar_z_coords(ds, local_var) or get_vertical_dimension(ds, local_var) != 0):
        fixed_heights = 0
    return len(mip_dims) - fixed_heights


def split_cmip7_name(name: str) -> tuple[str, Optional[str]]:
    """Split a CMIP7 table key at its last underscore, preserving underscores in the variable."""
    variable, _, brand = name.rpartition('_')
    return (variable, brand) if variable and brand else (name, None)


def cmip7_brand_entry(mip_var_cfgs: dict, target_var: str, brand: str) -> dict:
    """Look up an explicitly selected variable/brand pair in the target table."""
    key = f'{target_var}_{brand}'
    try:
        return mip_var_cfgs['variable_entry'][key]
    except KeyError as exc:
        raise ValueError(f'CMIP7 variable {key!r} is not in the target MIP table') from exc


def _explicit_brand_time_mismatch_reason(mip_dims: list, has_time: bool,
                                          has_time_bnds: bool, cell_methods: str,
                                          table_methods: str) -> Optional[str]:
    """Check time axes and compare temporal methods without comparing area qualifiers."""
    if has_time and not any(dim.startswith('time') for dim in mip_dims):
        return 'input has a time dimension but the table entry is time-invariant'
    reason = _brand_time_mismatch_reason(
        mip_dims, has_time, has_time_bnds and not is_time_point(cell_methods))
    if reason or not has_time:
        return reason
    time_methods = r'\btime\s*:\s*([a-z_]+(?: (?:within|over) [a-z_]+)?)\b'
    expected = re.findall(time_methods, ' '.join(table_methods.lower().split()))
    actual = re.findall(time_methods, ' '.join(cell_methods.lower().split()))
    if expected and actual != expected:
        return f'temporal cell methods {actual} do not match the table methods {expected}'
    return None


def validate_cmip7_brand(ds: Dataset, local_var: str, target_var: str,
                         mip_var_cfgs: dict, var_dim_with_scalars: int, brand: str) -> str:
    """Check an explicit brand, returning the input units for CMOR's unit validation."""
    entry = cmip7_brand_entry(mip_var_cfgs, target_var, brand)
    mip_dims = entry['dimensions']
    if isinstance(mip_dims, str):
        mip_dims = mip_dims.split()
    expected_rank = _cmip7_brand_expected_rank(ds, local_var, mip_dims)
    error = f'{local_var!r} is incompatible with CMIP7 variable {target_var}_{brand}'
    if var_dim_with_scalars != expected_rank:
        raise ValueError(f'{error}: expected {expected_rank} dimensions, got {var_dim_with_scalars}')
    vert_dim = get_vertical_dimension(ds, local_var)
    if not _brand_has_expected_vertical_dimension(brand, mip_dims, vert_dim):
        raise ValueError(f'{error}: input vertical dimension {vert_dim!r} does not match {mip_dims}')

    cell_methods = getattr(ds[local_var], 'cell_methods', None)
    if not isinstance(cell_methods, str) or not cell_methods.strip():
        raise ValueError(f'{error}: input has no cell_methods value')
    reason = _explicit_brand_time_mismatch_reason(
        mip_dims, any(dim.startswith('time') for dim in ds[local_var].dimensions),
        'time_bnds' in ds.variables, cell_methods, entry.get('cell_methods', ''))
    reason = reason or _brand_mask_mismatch_reason(brand, cell_methods, allow_missing=True)
    if reason:
        raise ValueError(f'{error}: {reason}')

    standard_name = getattr(ds[local_var], 'standard_name', None)
    if standard_name and entry.get('standard_name') and standard_name != entry['standard_name']:
        raise ValueError(f"{error}: standard_name {standard_name!r} does not match {entry['standard_name']!r}")

    units = getattr(ds[local_var], 'units', None)
    if not isinstance(units, str) or not units.strip():
        raise ValueError(f'{error}: input has no units value')
    return units


def resolve_cmip7_brand(ds: Dataset, local_var: str, target_var: str,
                        mip_var_cfgs: dict, var_dim_with_scalars: int) -> str:
    """
    Pick the CMIP7 brand of ``target_var`` that the input data matches: candidates are the
    table's ``<target_var>_<brand>`` entries with as many dimensions as the input (scalar Z
    coordinates included, omitted fixed heights supplied by CMOR), disambiguated by
    ``filter_brands`` when more than one remains.

    :raises ValueError: If no brand's dimensions match the input data.
    :raises ValueError: If the input variable has no ``cell_methods`` attribute.
    :return: The brand, e.g. ``'tavg-h2m-hxy-u'``.
    :rtype: str
    """
    cell_methods = getattr(ds.variables[local_var], 'cell_methods', None)
    if not isinstance(cell_methods, str) or not cell_methods.strip():
        raise ValueError(
            f"input variable {local_var!r} has no cell_methods value; "
            'required to resolve its CMIP7 brand'
        )

    brands = []
    for mip_var, entry in mip_var_cfgs['variable_entry'].items():
        mip_target, brand = split_cmip7_name(mip_var)
        if mip_target != target_var or brand is None:
            continue
        mip_dims = entry['dimensions']
        if isinstance(mip_dims, str):
            mip_dims = mip_dims.split()
        if var_dim_with_scalars == _cmip7_brand_expected_rank(ds, local_var, mip_dims):
            brands.append(brand)

    if len(brands) == 0:
        raise ValueError(f'no {target_var} brand in the table has the {var_dim_with_scalars} '
                         f'dimensions of {local_var}')
    if len(brands) == 1:
        var_brand = brands[0]
        fre_logger.debug('cmip7 case, extracted brand %s', var_brand)
    else:
        fre_logger.info('cmip7 case, extracted multiple brands %s, attempting disambiguation',
                        brands)
        var_brand = filter_brands(
            brands, target_var, mip_var_cfgs,
            has_time_bnds = 'time_bnds' in ds.variables,
            input_vert_dim = get_vertical_dimension(ds, local_var),
            cell_methods = cell_methods,
            standard_name = getattr(ds.variables[local_var], 'standard_name', None),
            has_time_dim = any(dim.startswith('time') for dim in ds.variables[local_var].dimensions)
        )
    fre_logger.debug('cmip7 case, filtered possible brands to %s', var_brand)
    return var_brand


def cmip7_brands(mip_var_cfgs: dict, target_var: str) -> list:
    """The brands of bare variable name ``target_var`` in a CMIP7 MIP table, e.g.
    ``['tavg-h2m-hxy-u', 'tmax-h2m-hxy-u']`` for ``tas``."""
    return [brand for name, brand in map(split_cmip7_name, mip_var_cfgs['variable_entry'])
            if name == target_var and brand is not None]


def resolve_input_file_brand(input_file: Union[str, Path], local_var: str, target_var: str,
                             mip_var_cfgs: dict, reduce: Optional[str] = None) -> str:
    """
    The CMIP7 brand ``local_var`` in ``input_file`` would be CMORized to as ``target_var``,
    picked the same way the CMORization does (see ``resolve_cmip7_brand``) -- counting the
    dimensions left after the variable list's ``reduce`` method, if any. A variable with a
    single brand in the table needs no input file; otherwise only its header is read.

    :raises ValueError: If no single brand matches the input data.
    :raises OSError: If the input file cannot be read.
    :return: The brand, e.g. ``'tavg-h2m-hxy-u'``.
    :rtype: str
    """
    brands = cmip7_brands(mip_var_cfgs, target_var)
    if len(brands) == 1:
        return brands[0]
    with Dataset(input_file, 'r') as ds:
        var_dim = (
            ds.variables[local_var].ndim + len(scalar_z_coords(ds, local_var)) +
            int(scalar_wavelength_axis(ds, local_var, target_var, mip_var_cfgs) is not None) -
            REDUCE_METHODS.get(reduce, 0)
        )
        return resolve_cmip7_brand(ds, local_var, target_var, mip_var_cfgs, var_dim)


def variable_grid_label(mip_era: str, variable_key: str, variable_entry: dict,
                        grid_label: str, region: Optional[str] = None) -> str:
    """
    The grid label a variable's output should carry, given the label configured for its
    whole table (``grid_label``): that label, except for a global or zonal mean, which the
    controlled vocabulary labels on its own.

    - CMIP7: an ``hm`` (horizontal mean) brand gets the EMD single-cell grid for the
      dataset's ``region`` -- ``g010`` (glb), ``g011`` (nh) or ``g012`` (sh) -- unless it is an
      ice-sheet/shelf mean (area label ``is``/``gis``/``fis``), which no such grid covers.
      Zonal (``hy``/``hyb``) brands keep the table's label: the vocabulary has no zonal label,
      so the grid their latitudes come from is the closest description.
    - CMIP6/CMIP6Plus: a zonal mean (latitude but no longitude, ``longitude:`` in its
      cell_methods) gets the table's ``gn``/``gr``/``grN`` with a ``z`` appended, e.g.
      ``grz``. A variable with no horizontal dimension at all that is aggregated over area
      (``area: ...`` cell_methods) gets ``gm`` -- unless it is an ice-sheet/shelf total or a
      hemispheric one (long_name ending in North/South), which have no label of their own.

    :param variable_key: The MIP table's variable_entry key, e.g. ``tos_tavg-u-hm-sea``.
    :param variable_entry: That key's variable_entry dict.
    :param region: The dataset's ``region`` attribute (CMIP7).
    :return: The grid label to use.
    :rtype: str
    """
    if mip_era.upper() == 'CMIP7':
        _, brand = split_cmip7_name(variable_key)
        parts = brand.split('-') if brand else []
        if len(parts) == 4 and parts[2] == 'hm' and parts[3] not in CMIP7_ICE_SHEET_AREA_LABELS:
            return CMIP7_MEAN_GRID_LABELS.get(region, grid_label)
        return grid_label

    dims = variable_entry.get('dimensions') or []
    dims = set(dims.split() if isinstance(dims, str) else dims)
    cell_methods = variable_entry.get('cell_methods') or ''
    if 'latitude' in dims and 'longitude' not in dims and 'longitude:' in cell_methods:
        return f'{grid_label}z' if re.fullmatch(r'gn|gr\d?', grid_label) else grid_label
    is_area_aggregate = re.search(r'\barea:\s*(?!point)', cell_methods) is not None
    is_ice_sheet = re.search(r'where \w*ice_(sheet|shelf)', cell_methods) is not None
    is_hemispheric = (variable_entry.get('long_name') or '').endswith((' North', ' South'))
    if not dims & CMIP6_HORIZONTAL_DIMS and is_area_aggregate and not is_ice_sheet \
            and not is_hemispheric:
        return 'gm'
    return grid_label
