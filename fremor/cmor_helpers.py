"""
``fremor``: helper/utility python functions
===========================================

This module provides helper functions for the CMORization workflow in the FRE (Flexible Runtime Environment)
CLI, specifically for use in the cmor_mixer submodule. The utilities here support a variety of common
tasks including:

- Logging and min/max value inspection for masked arrays.
- Extraction and manipulation of variables from netCDF4 datasets.
- File path and directory utilities tailored to FRE conventions.
- Construction of boundary arrays for vertical levels.
- Extraction and filtering of ISO datetime ranges from filenames.
- Detection of ocean grid conventions in datasets.
- Determination of vertical dimension names in datasets.
- Creation of temporary output directories for CMOR products.
- Reading and updating experiment configuration JSON files.

Functions
---------
- ``print_data_minmax(ds_variable, desc)``
- ``from_ds_get_this(from_ds, var_name)``
- ``find_statics_file(bronx_file_path)``
- ``table_declares_ps(mip_var_cfgs)``
- ``find_ps_companion(var_file, local_var, ps_source, ps_fallback)``
- ``resolve_named_ps_source(table_target, table_targets, pp_dir, freq)``
- ``is_static_component(component)``
- ``static_file_path(pp_dir, component_name)``
- ``is_static_file(path)``
- ``component_input_path(pp_dir, freq, component)``
- ``static_file_variables(static_file)``
- ``create_lev_bnds(bound_these)``
- ``get_iso_datetime_ranges(var_filenames, iso_daterange_arr, start, stop)``
- ``check_dataset_for_ocean_grid(ds)``
- ``get_vertical_dimension(ds, target_var)``
- ``create_tmp_dir(outdir, json_exp_config)``
- ``get_json_file_data(json_file_path)``
- ``exp_config_overrides(grid_label, grid, nom_res, calendar_type)``
- ``warn_overridden_exp_config(exp_config_data, overrides, json_exp_config)``
- ``check_path_existence(some_path)``
- ``resolve_mip_era_table_resource(json_table_config, mip_era, resource)``
- ``iso_to_bronx_chunk(cmor_chunk_in)``
- ``conv_mip_to_bronx_freq(cmor_table_freq)``
- ``conv_bronx_to_cmip7_freq(bronx_freq)``
- ``get_bronx_freq_from_mip_table(json_table_config)``
- ``filter_brands(brands, target_var, mip_var_cfgs, has_time_bnds, input_vert_dim)``
- ``scalar_z_coords(ds, local_var)``
- ``resolve_cmip7_brand(ds, local_var, target_var, mip_var_cfgs, var_dim_with_scalars)``
- ``cmip7_brands(mip_var_cfgs, target_var)``
- ``resolve_input_file_brand(input_file, local_var, target_var, mip_var_cfgs, reduce)``
- ``variable_grid_label(mip_era, variable_key, variable_entry, grid_label, region)``

Notes
-----
These functions aim to encapsulate frequently repeated logic in the CMOR workflow, improving code
readability, maintainability, and robustness.
"""

import glob
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import tempfile
from typing import Collection, Optional, List, Sequence, Tuple, Union

import numpy as np
from netCDF4 import Dataset, Variable

from .cmor_reduce import REDUCE_METHODS

from .cmor_constants import ( ACCEPTED_VERT_DIMS, ARCHIVE_GOLD_DATA_DIR, CMIP7_GOLD_OCEAN_FILE_STUB,
                              CMIP6_HORIZONTAL_DIMS, CMIP7_ICE_SHEET_AREA_LABELS,
                              CMIP7_MEAN_GRID_LABELS, INPUT_TO_MIP_VERT_DIM,
                              MIP_ERA_RESOURCES, MIP_ERA_RESOURCE_FALLBACKS,
                              STATIC_DATA_SERIES_TYPE, STATIC_FREQ )

fre_logger = logging.getLogger(__name__)

# CF calendar aliases mapped to their canonical equivalents
CF_CALENDAR_ALIASES = {
    'noleap': '365_day',
    'all_leap': '366_day',
    'standard': 'gregorian',
}


def normalize_calendar(calendar: Optional[str]) -> Optional[str]:
    """
    Normalize a calendar string to its canonical CF name, resolving common aliases.

    :param calendar: Calendar string (e.g., 'noleap', '365_day', 'standard').
    :type calendar: str, optional
    :return: Canonical calendar string or None if input is None.
    :rtype: str or None
    """
    if calendar is None:
        return None
    calendar_lc = str(calendar).lower()
    return CF_CALENDAR_ALIASES.get(calendar_lc, calendar_lc)

def calendars_are_equivalent(cal1: Optional[str], cal2: Optional[str]) -> bool:
    """
    Return True if two CF calendar names refer to the same calendar, accounting for aliases.

    :param cal1: First CF calendar name (case-insensitive).
    :type cal1: str, optional
    :param cal2: Second CF calendar name (case-insensitive).
    :type cal2: str, optional
    :return: True if both names refer to the same calendar, False otherwise.
    :rtype: bool
    """
    return normalize_calendar(cal1) == normalize_calendar(cal2)

def get_time_calendar_ds(ds = None):
    """Return the normalized calendar attached to a dataset's time coordinate."""
    try:
        return get_time_calendar_value(ds['time'])
    except KeyError as exc:
        fre_logger.error('netCDF4 input dataset does not have a time axis')
        raise KeyError from exc

def get_time_calendar_value(time_var) -> Optional[str]:
    """
    Read a time variable's calendar/calendar_type attribute and normalize aliases.

    :param time_var: netCDF-like time variable with optional calendar attributes.
    :type time_var: Any
    :return: Normalized calendar string or None if not present.
    :rtype: str or None
    """
    calendar_val = None
    try:
        calendar_val = str(time_var.calendar).lower()
    except AttributeError:
        fre_logger.debug('could not find calendar attribute on time axis. moving on.')

    if calendar_val is None:
        try:
            calendar_val = str(time_var.calendar_type).lower()
        except AttributeError:
            fre_logger.debug('could not find calendar_type attribute on time axis. moving on.')

    return normalize_calendar(calendar_val)


def print_data_minmax( ds_variable: Optional[np.ma.core.MaskedArray] = None,
                       desc: Optional[str] = None) -> None:
    """
    Log the minimum and maximum values of a numpy MaskedArray along with a description.

    :param ds_variable: The data array whose min/max is to be logged.
    :type ds_variable: numpy.ma.core.MaskedArray, optional
    :param desc: Description of the data.
    :type desc: str, optional

    :return: None
    :rtype: None

    .. note:: If the data cannot be logged, a warning is issued.
    """
    try:
        fre_logger.info('info for \n desc = %s \n %s', desc, type(ds_variable))
        fre_logger.info('%s < %s < %s', ds_variable.min(), desc, ds_variable.max())
    except (AttributeError, TypeError, ValueError):
        fre_logger.warning('could not print min/max entries for desc = %s', desc)


def from_ds_get_this( from_ds: Dataset,
                      var_name: str) -> Optional[np.ndarray]:
    """
    Retrieve and return a copy of a variable from a netCDF4.Dataset-like object.

    :param from_ds: The source dataset object.
    :type from_ds: netCDF4.Dataset
    :param var_name: The variable name to extract from the dataset.
    :type var_name: str
    :return: A copy of the requested variable's data, or None if not found.
    :rtype: np.ndarray or None

    .. note:: Missing optional lat/lon coordinates and bounds are logged at INFO.
        Other retrieval failures are logged at ERROR with a traceback.
    """
    if var_name in ('lat', 'lon', 'lat_bnds', 'lon_bnds') and var_name not in from_ds.variables:
        fre_logger.info('%s not found; returning None', var_name)
        return None
    try:
        return from_ds[var_name][:].copy()
    except (IndexError, KeyError, OSError, RuntimeError, TypeError):
        fre_logger.exception('could not retrieve variable: %s\n returning None!\n', var_name)
        return None


def find_gold_ocean_statics_file(put_copy_here: Optional[str] = None,
                                gold_file: Optional[str] = None) -> Optional[str]:
    """
    Stage the selected tripolar ocean statics file in a user-writable directory.

    :param put_copy_here: Directory root under which a mirror of the archive
        sub-path will be created and the file copied into. Custom sources are mirrored
        by absolute path beneath ``custom/`` to distinguish files with identical names.
    :type put_copy_here: str or None
    :param gold_file: Selected statics file; defaults to the archived OM5_025 file.
        An unavailable explicit source raises instead of allowing a different grid as fallback.
    :type gold_file: str or None
    :return: Absolute path to the staged file, or None when the default source is absent
        or no staging directory was supplied.
    :rtype: str or None

    :raises OSError: If an explicit source is unavailable or staging fails.
    """
    source = Path(gold_file if gold_file is not None else
                  f'{ARCHIVE_GOLD_DATA_DIR}/{CMIP7_GOLD_OCEAN_FILE_STUB}').expanduser().resolve()
    if not source.is_file():
        if gold_file is not None:
            raise FileNotFoundError(f'selected tripolar ocean statics file is not a file: {source}')
        fre_logger.warning('gold archive file does not exist: %s; trying FRE-bronx statics', source)
        return None

    if put_copy_here is None:
        fre_logger.warning('put_copy_here is None, cannot stage gold ocean statics file')
        return None

    subpath = Path(CMIP7_GOLD_OCEAN_FILE_STUB) if gold_file is None else \
        Path('custom') / source.relative_to(source.anchor)
    working_copy = Path(put_copy_here).expanduser().resolve() / subpath
    if working_copy.is_dir():
        raise IsADirectoryError(f'ocean statics staging destination is a directory: {working_copy}')
    if working_copy.is_file():
        source_stat, copy_stat = source.stat(), working_copy.stat()
        if (source_stat.st_size, source_stat.st_mtime_ns) == (copy_stat.st_size, copy_stat.st_mtime_ns):
            fre_logger.warning('a previous copy of the ocean statics file exists, not re-copying!')
            return str(working_copy)

    working_copy.parent.mkdir(parents=True, exist_ok=True)
    fre_logger.info('staging tripolar ocean statics from %s to %s', source, working_copy)
    # Publish only a complete copy so a failed transfer cannot become a reusable cache entry.
    with tempfile.NamedTemporaryFile(dir=working_copy.parent, delete=False) as handle:
        temporary_copy = Path(handle.name)
    try:
        shutil.copy2(source, temporary_copy)
        temporary_copy.replace(working_copy)
    finally:
        temporary_copy.unlink(missing_ok=True)
    return str(working_copy)

# note, the awkward spacing of the docstring below is for the way sphinx renders reStructuredText, do not change!
def find_statics_file( bronx_file_path: str) -> Optional[str]:
    """
    Attempt to find the corresponding statics file given the path to a FRE-bronx output file. The code assumes
    the output file is in a FRE-bronx directory structure when trying to access the statics file. The structure is
    mocked in this package within the `fre/tests/test_files/ascii_files/mock_archive` directory structure. `cd`'ing
    there and using the command `tree` will reveal the mocked directory structure, something like:


    <STEM>/<EXP_NAME>/<PLATFORM>-<TARGET>/

    └── pp

        ├── component

            ├── realm_frequency.static.nc

            └── ts

                └── frequency

                    └── chunk_size

                        └── component.YYYYMM-YYYYMM.var.nc


    :param bronx_file_path: File path to use as a reference for statics file location.
    :type bronx_file_path: str
    :return: Path to the statics file if found, else None.
    :rtype: str or None

    .. note:: The function searches upward in the directory structure until it finds a 'pp' directory, then globs
              for '*static*.nc' files.
    """
    bronx_file_path_elem = bronx_file_path.split('/')
    num_elem = len(bronx_file_path_elem)
    fre_logger.debug('bronx_file_path_elem = \n%s\n', bronx_file_path_elem)
    while bronx_file_path_elem[num_elem-2] != 'pp':
        bronx_file_path_elem.pop()
        num_elem = num_elem-1
    statics_path = '/'.join(bronx_file_path_elem)
    fre_logger.debug('going to glob the following path for a statics file: \n%s\n', statics_path)
    fre_logger.debug('the call is going to be:')
    fre_logger.debug('\n glob.glob(%s)  \n', statics_path+'/*static*.nc')

    statics_file_glob = glob.glob(statics_path+'/*static*.nc') # update to use component TODO
    fre_logger.debug('the output glob looks like: %s', statics_file_glob)
    if len(statics_file_glob) == 1:
        return statics_file_glob[0]

    fre_logger.warning('no statics file found, returning None')
    return None


def table_declares_ps(mip_var_cfgs: dict) -> bool:
    """
    Return True if a MIP table declares a surface-pressure ``ps`` variable entry.

    :param mip_var_cfgs: MIP table, as loaded from its JSON config.
    :type mip_var_cfgs: dict
    :return: True if the table has a ``ps`` entry (CMIP6/CMIP6Plus) or a branded ``ps_*`` entry (CMIP7).
    :rtype: bool
    """
    return any(split_cmip7_name(var)[0] == 'ps'
               for var in (mip_var_cfgs or {}).get('variable_entry', {}))


def _find_ps_in_source(source: dict, datetime_str: str, searched: list, desc: str) -> Optional[str]:
    """Look for a same-date ``<source['indir']>/*.<datetime>.<source['local_var']>.nc`` file."""
    pattern = f"*.{datetime_str}.{source['local_var']}.nc"
    searched.append(f"{source['indir']}/{pattern} ({desc} '{source['local_var']}')")
    matches = sorted(Path(source['indir']).glob(pattern))
    if len(matches) > 1:
        fre_logger.warning('multiple ps files match %s in %s, using %s', pattern, source['indir'], matches[0])
    return str(matches[0]) if matches else None


def find_ps_companion( var_file: Union[str, Path],
                       local_var: str,
                       ps_source: Optional[dict] = None,
                       ps_fallback: Optional[dict] = None ) -> tuple:
    """
    Find the surface-pressure file a hybrid-sigma variable's input file needs, and the name of the
    ps variable inside it. Up to three places are searched, in order:

    1. ``ps_source``, the table's own mapped ps variable -- a same-date file
       ``<ps_source['indir']>/*.<datetime>.<ps_source['local_var']>.nc``, read as ``ps_source['local_var']``.
    2. the same-date ``.ps.nc`` file sitting next to ``var_file``, read as ``ps``.
    3. ``ps_fallback``, the table target's ``ps_component`` from the cmor yaml -- searched like ``ps_source``.

    :param var_file: Path to the variable's input file, named ``<set>.<datetime>.<local_var>.nc``.
    :type var_file: str or Path
    :param local_var: Modeler's variable name, as it appears in ``var_file``'s name.
    :type local_var: str
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating a user-named ps component,
                        see ``resolve_named_ps_source``.
    :type ps_fallback: dict, optional
    :return: ``(ps_file, ps_var, searched)`` -- the ps file path (None if not found), the variable name to
             read from it, and a description of every place searched, for error messages.
    :rtype: tuple
    """
    var_file = Path(var_file)
    stem = var_file.name[:-len(f'.{local_var}.nc')]
    datetime_str = stem.rsplit('.', 1)[-1]
    searched = []

    if ps_source is not None:
        ps_file = _find_ps_in_source(ps_source, datetime_str, searched, 'table-mapped ps variable')
        if ps_file is not None:
            return ps_file, ps_source['local_var'], searched

    adjacent = var_file.with_name(f'{stem}.ps.nc')
    searched.append(f'{adjacent} (companion .ps.nc file)')
    if adjacent.is_file():
        return str(adjacent), 'ps', searched

    if ps_fallback is not None:
        ps_file = _find_ps_in_source(ps_fallback, datetime_str, searched, 'ps_component variable')
        if ps_file is not None:
            return ps_file, ps_fallback['local_var'], searched

    return None, 'ps', searched


def resolve_named_ps_source( table_target: dict,
                             table_targets: List[dict],
                             pp_dir: Union[str, Path],
                             freq: str ) -> Optional[dict]:
    """
    Resolve a cmor yaml table target's optional ``ps_component`` (and ``ps_local_name``, default ``ps``)
    into the input directory holding that component's surface pressure, at the table's ``freq``.

    The component's ``freq``, ``chunk`` and ``data_series_type`` are taken from its entry in this
    table target's ``target_components``, else from any other table target listing it, else from
    this table target's first component -- the ps file has to share the variables' date ranges to
    be found anyway.

    :param table_target: The cmor yaml table target.
    :type table_target: dict
    :param table_targets: Every table target in the cmor yaml, searched for the component's entry.
    :type table_targets: list of dict
    :param pp_dir: The cmor yaml's pp directory.
    :type pp_dir: str or Path
    :param freq: The table target's resolved frequency, e.g. 'monthly'.
    :type freq: str
    :return: ``{'indir': ..., 'local_var': ...}``, or None if the table target names no ``ps_component``.
    :rtype: dict or None
    """
    ps_component = table_target.get('ps_component')
    if not ps_component:
        return None
    if freq == STATIC_FREQ:
        fre_logger.warning('ignoring ps_component %s of static table target %s: static fields '
                           'have no surface-pressure companion', ps_component,
                           table_target.get('table_name'))
        return None

    own_components = table_target.get('target_components') or []
    candidates = own_components + [
        comp for other in table_targets if other is not table_target
        for comp in other.get('target_components') or [] ]
    component = next((comp for comp in candidates if comp['component_name'] == ps_component), None)
    if component is None:
        if not own_components:
            raise ValueError(f"table target {table_target.get('table_name')} names ps_component "
                             f"{ps_component} but has no target_components to take its chunk from")
        component = own_components[0]
        fre_logger.warning('ps_component %s is not a target component anywhere in the cmor yaml, '
                           'assuming chunk %s and data_series_type %s from component %s',
                           ps_component, component['chunk'], component['data_series_type'],
                           component['component_name'])

    freq = component.get('freq') or freq
    indir = (f"{pp_dir}/{ps_component}/{component['data_series_type']}/{freq}/"
             f"{iso_to_bronx_chunk(component['chunk'])}")
    return {'indir': indir, 'local_var': table_target.get('ps_local_name') or 'ps'}


def is_static_component(component: dict) -> bool:
    """
    Whether a cmor yaml target component reads from its pp component's static file
    (``data_series_type: 'static'``) rather than from time series.

    :param component: One of a cmor yaml table target's ``target_components`` entries.
    :type component: dict
    :rtype: bool
    """
    return component.get('data_series_type') == STATIC_DATA_SERIES_TYPE


def static_file_path(pp_dir: Union[str, Path], component_name: str) -> str:
    """
    The FRE static file of a pp component, ``<pp_dir>/<component>/<component>.static.nc``, holding
    all of that component's time-invariant fields in one file.

    :param pp_dir: The pp directory.
    :type pp_dir: str or Path
    :param component_name: The pp component, e.g. 'ocean_monthly'.
    :type component_name: str
    :rtype: str
    """
    return f'{pp_dir}/{component_name}/{component_name}.static.nc'


def is_static_file(path: Union[str, Path]) -> bool:
    """
    Whether ``path`` names a FRE static file, ``<component>.static.nc``.

    :rtype: bool
    """
    return Path(path).name.endswith('.static.nc')


def component_input_path(pp_dir: Union[str, Path], freq: Optional[str], component: dict) -> str:
    """
    Where a cmor yaml target component's input data lives under ``pp_dir``: the component's static
    file (see ``static_file_path``) for a ``data_series_type: 'static'`` component, otherwise the
    ``<pp_dir>/<component>/<data_series_type>/<freq>/<bronx chunk>`` time-series directory.

    :param pp_dir: The cmor yaml's pp directory.
    :type pp_dir: str or Path
    :param freq: The table target's FRE frequency directory, e.g. 'monthly'. A component-level
        ``freq`` takes precedence. Unused for static components.
    :type freq: str or None
    :param component: One of the table target's ``target_components`` entries.
    :type component: dict
    :raises ValueError: If a time-series component's chunk is not an ISO8601 duration in years.
    :return: The static file path, or the time-series directory path.
    :rtype: str
    """
    if is_static_component(component):
        return static_file_path(pp_dir, component['component_name'])
    freq = component.get('freq') or freq
    return (f"{pp_dir}/{component['component_name']}/{component['data_series_type']}/{freq}/"
            f"{iso_to_bronx_chunk(component['chunk'])}")


def static_file_variables(static_file: Union[str, Path]) -> List[str]:
    """
    The time-invariant data variables in a FRE static file -- the candidates for mapping onto fixed
    (fx) MIP table entries. Left out are coordinate variables (named after a dimension), cell
    bounds (named by another variable's ``bounds`` attribute), anything with a time dimension, and
    scalars.

    :param static_file: Path to a ``<component>.static.nc`` file.
    :type static_file: str or Path
    :return: The variable names, in file order.
    :rtype: list of str
    """
    with Dataset(static_file, 'r') as ds:
        bounds = {getattr(var, 'bounds') for var in ds.variables.values() if hasattr(var, 'bounds')}
        return [ name for name, var in ds.variables.items()
                 if name not in ds.dimensions
                 and name not in bounds
                 and var.ndim > 0
                 and not any(dim.startswith('time') for dim in var.dimensions) ]


def create_lev_bnds(bound_these: Variable) -> np.ndarray:
    """
    Create a vertical level bounds array dynamically from a set of midpoints.

    Assumes the first lower bound starts at 0, and that subsequent bounds can be
    calculated using the midpoint formula.

    :param bound_these: netCDF4 Variable with a numpy array representing vertical levels
    :type bound_these: netCDF4.Variable
    :return: Array of shape (len(bound_these), 2), where each row gives the bounds for a level.
    :rtype: np.ndarray

    .. note:: Logs deep-debug information about the input and output arrays.
    """
    fre_logger.ddebug('bound_these = \n%s', bound_these)

    # Initialize a float array to prevent decimal truncation
    the_bnds = np.zeros((len(bound_these), 2), dtype=float)

    for i, z_l in enumerate(bound_these):
        if i == 0:
            z_l_lo = 0.0
            z_l_hi = 2.0 * z_l
        else:
            # Lower bound is the upper bound of the previous interval
            z_l_lo = the_bnds[i-1][1]
            # Upper bound is derived from the midpoint formula
            z_l_hi = (2.0 * z_l) - z_l_lo

        the_bnds[i][0] = z_l_lo
        the_bnds[i][1] = z_l_hi

    fre_logger.info('the_bnds = \n%s', the_bnds)

    return the_bnds

def get_iso_datetime_ranges( var_filenames: List[str],
                             iso_daterange_arr: Optional[List[str]] = None,
                             start: Optional[str] = None,
                             stop: Optional[str] = None) -> None:
    """
    Extract and append ISO datetime ranges from filenames, filtered by start/stop years if specified.

    :param var_filenames: Filenames, some of which contain ISO datetime ranges (e.g. 'YYYYMMDD-YYYYMMDD').
    :type var_filenames: list of str
    :param iso_daterange_arr: List to append found datetime ranges to; modified in-place.
    :type iso_daterange_arr: list of str
    :param start: Start year in 'YYYY' format; only ranges within/after this year are included.
    :type start: str, optional
    :param stop: Stop year in 'YYYY' format; only ranges within/before this year are included.
    :type stop: str, optional
    :raises ValueError: If iso_daterange_arr is not provided or if no datetime ranges are found.
    :return: None
    :rtype: None

    .. note:: This function modifies iso_daterange_arr in-place.
    """
    fre_logger.debug('start = %s', start)
    fre_logger.debug('stop = %s', stop)
    start_stop_filter = False
    stop_yr_int, start_yr_int = None, None
    if start is not None and len(start) == 4:
        start_yr_int = int(start)
        start_stop_filter = True
    if stop is not None and len(stop) == 4:
        stop_yr_int = int(stop)
        start_stop_filter = True
    fre_logger.ddebug('start_yr_int = %s', start_yr_int)
    fre_logger.ddebug(' stop_yr_int = %s', stop_yr_int)

    if iso_daterange_arr is None:
        raise ValueError(
            'this function requires the list one desires to fill with datetime ranges from filenames')

    for filename in var_filenames:
        fre_logger.ddebug('filename = %s', filename)
        iso_daterange = filename.split('.')[-3]  # '????????-????????'
        fre_logger.ddebug('iso_daterange = %s', iso_daterange)

        if start_stop_filter:
            iso_datetimes = iso_daterange.split('-')
            fre_logger.ddebug('iso_datetimes = %s', iso_datetimes)
            if start is not None and int(iso_datetimes[0][0:4]) < start_yr_int:
                continue
            if stop is not None and int(iso_datetimes[1][0:4]) > stop_yr_int:
                continue

        if iso_daterange not in iso_daterange_arr:
            iso_daterange_arr.append(iso_daterange)

    iso_daterange_arr.sort()

    if len(iso_daterange_arr) < 1:
        raise ValueError('iso_daterange_arr has length 0! i need to find at least one datetime range!')


def check_dataset_for_ocean_grid( ds: Dataset) -> bool:
    """
    Check if a netCDF4.Dataset uses a native ocean grid (xh/xq and/or yh/yq).

    :param ds: Dataset to be checked.
    :type ds: netCDF4.Dataset
    :return: True if ocean grid variables are present, otherwise False.
    :rtype: bool

    .. note:: Logs a warning if an ocean grid is detected.
    """
    uses_ocean_grid = any(name in ds.variables for name in ('xh', 'xq', 'yh', 'yq'))
    if uses_ocean_grid:
        fre_logger.warning(
            '\n----------------------------------------------------------------------------------\n'
            ' native ocean coordinates found: ocean grid req\'d\n'
            '     sometimes i don\'t cmorize right! check me!\n'
            '----------------------------------------------------------------------------------\n'
        )
    return uses_ocean_grid


def get_vertical_dimension( ds: Dataset,
                            target_var: str) -> Union[str, int]:
    """
    Determine the vertical dimension for a variable in a netCDF4.Dataset.

    :param ds: Dataset containing variables.
    :type ds: netCDF4.Dataset
    :param target_var: Name of the variable to inspect.
    :type target_var: str
    :return: Name of the vertical dimension if found, otherwise 0.
    :rtype: str or int

    .. note:: Returns 0 if no vertical dimension is detected.
    """
    vert_dim = 0
    for name, variable in ds.variables.items():
        if name != target_var:
            continue
        dims = variable.dimensions
        for dim in dims:
            if dim.lower() == 'landuse':
                vert_dim = dim
                break
            dim_attrs = ds[dim].ncattrs()
            axis_attr = None
            if 'axis' in dim_attrs:
                axis_attr = ds[dim].axis
                fre_logger.debug('dim %s has axis=%s', dim, axis_attr)
            elif 'cartesian_axis' in dim_attrs:
                axis_attr = ds[dim].cartesian_axis
                fre_logger.debug('dim %s has cartesian_axis=%s', dim, axis_attr)
            else:
                fre_logger.debug('dim %s has neither axis nor cartesian_axis attr, skipping', dim)
            if not (axis_attr and axis_attr == 'Z'):
                continue
            vert_dim = dim
    return vert_dim


def resolve_mip_era_table_resource(json_table_config: str,
                                   mip_era: str,
                                   resource: str) -> str:
    """
    Locate an auxiliary CMOR table that belongs with ``json_table_config``.

    CMOR resolves the CV, coordinate and formula-terms tables relative to the directory of
    the MIP table being loaded (``cmor_load_table`` builds ``dirname(<table>)/<name>``), so
    the grids table is looked up the same way here. Where a table repo keeps its auxiliary
    tables in a sibling directory -- CMIP6Plus's ``mip-cmor-tables`` puts them in
    ``Auxillary_files/`` while the variable tables live in ``Tables/`` -- the name carries the
    ``../`` prefix, exactly as it must in the experiment config.

    :param json_table_config: Path to the MIP table CMOR is loading.
    :type json_table_config: str
    :param mip_era: MIP era of the experiment config, e.g. 'CMIP6', 'CMIP6PLUS', 'CMIP7'.
    :type mip_era: str
    :param resource: Which resource to resolve: 'cv', 'coordinate', 'formula_terms' or 'grids'.
    :type resource: str
    :raises ValueError: If mip_era or resource is not recognized.
    :raises FileNotFoundError: If no candidate name exists next to the MIP table.
    :return: Absolute path to the resource.
    :rtype: str
    """
    era = mip_era.upper()
    if era not in MIP_ERA_RESOURCES:
        raise ValueError(f'unrecognized mip_era = {mip_era}. '
                         f'expected one of {sorted(MIP_ERA_RESOURCES)}')
    if resource not in MIP_ERA_RESOURCES[era]:
        raise ValueError(f'unrecognized resource = {resource}. '
                         f'expected one of {sorted(MIP_ERA_RESOURCES[era])}')

    table_dir = Path(json_table_config).parent
    candidates = [MIP_ERA_RESOURCES[era][resource]]
    candidates += [ cand
                    for cand in MIP_ERA_RESOURCE_FALLBACKS.get(era, {}).get(resource, [])
                    if cand not in candidates ]

    tried, unusable = [], []
    for candidate in candidates:
        candidate_path = table_dir / candidate
        tried.append(str(candidate_path))
        if not candidate_path.exists():
            continue
        # cmor.set_table() only accepts a table that declares Header/table_id; without it CMOR
        # fails with the opaque "Invalid table: N , not loaded yet!". mip-cmor-tables ships its
        # grids table with no Header at all, so keep looking when that is what we found.
        if resource == 'grids' and not _table_declares_table_id(candidate_path):
            unusable.append(str(candidate_path))
            fre_logger.warning('%s declares no Header/table_id, so cmor.set_table cannot use it. '
                               'looking for another %s table.', candidate_path, resource)
            continue
        fre_logger.info('resolved %s %s table: %s', era, resource, candidate_path)
        return str(candidate_path.resolve())

    message = (f'could not find a usable {era} {resource} table alongside {json_table_config}.\n'
               '  tried:\n    ' + '\n    '.join(tried) + '\n')
    if unusable:
        message += ('  found but unusable (no Header/table_id):\n    '
                    + '\n    '.join(unusable) + '\n')
    if era == 'CMIP6PLUS' and resource == 'grids':
        message += ('  PCMDI/mip-cmor-tables ships no grids table CMOR can set: its\n'
                    '  Auxillary_files/MIP_grids.json has no Header. Copy CMIP6_grids.json from\n'
                    '  pcmdi/cmip6-cmor-tables next to your MIP tables -- fremor processes\n'
                    '  CMIP6Plus as a CMIP6 case, and its projected-grid axes are the same.\n')
    else:
        message += f'  check that your MIP tables are a complete {era} table set.\n'
    raise FileNotFoundError(message)


def _table_declares_table_id(table_path: Path) -> bool:
    """
    Return True if a CMOR table JSON declares ``Header/table_id``.

    :param table_path: Path to the table JSON.
    :type table_path: Path
    :return: Whether the table can be handed to ``cmor.set_table``.
    :rtype: bool
    """
    try:
        with open(table_path, 'r', encoding='utf-8') as table_file:
            return bool(json.load(table_file).get('Header', {}).get('table_id'))
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not read %s (%s)', table_path, exc)
        return False


def create_tmp_dir( outdir: str,
                    json_exp_config: Optional[str] = None) -> str:
    """
    Create a temporary directory for output, possibly informed by a JSON experiment config.

    :param outdir: Base output directory.
    :type outdir: str
    :param json_exp_config: Path to a JSON config file with an 'outpath' key.
    :type json_exp_config: str, optional
    :raises OSError: If the temporary directory cannot be created.
    :return: Path to the created temporary directory.
    :rtype: str

    .. note:: If json_exp_config is provided and contains 'outpath', a subdirectory is also created.
    """
    outdir_from_exp_config = None
    if json_exp_config is not None:
        with open(json_exp_config, 'r', encoding='utf-8') as table_config_file:
            try:
                outdir_from_exp_config = json.load(table_config_file)['outpath']
            except (json.JSONDecodeError, KeyError):
                fre_logger.warning(
                    'could not read outdir from json_exp_config. the cmor module will throw a toothless warning')

    tmp_dir = str(Path(f'{outdir}/CMOR_tmp/').resolve())
    try:
        os.makedirs(tmp_dir, exist_ok=True)
        if outdir_from_exp_config is not None:
            fre_logger.info('attempting to create %s dir in tmp_dir targ', outdir_from_exp_config)
            try:
                os.makedirs(tmp_dir + '/' + outdir_from_exp_config, exist_ok=True)
            except OSError:
                fre_logger.info('attempting to create %s dir in tmp_dir targ did not work', outdir_from_exp_config)
                fre_logger.info('... attempt to avoid a toothless cmor warning failed... moving on')
    except OSError as exc:
        raise OSError(f'problem creating tmp output directory {tmp_dir}. stop.') from exc

    return tmp_dir


def get_json_file_data( json_file_path: Optional[str] = None) -> dict:
    """
    Load and return the contents of a JSON file.

    :param json_file_path: Path to the JSON file.
    :type json_file_path: str
    :raises FileNotFoundError: If the file cannot be opened.
    :return: Parsed data from the JSON file.
    :rtype: dict
    """
    try:
        with open(json_file_path, 'r', encoding='utf-8') as json_config_file:
            return json.load(json_config_file)
    except FileNotFoundError:
        fre_logger.error(
            'ERROR: a file was not found at json_file_path.\n'
            '       json_file_path = %s', json_file_path
        )
        raise
    except json.JSONDecodeError:
        fre_logger.error(
            'ERROR: json file at %s likely has a syntax error', json_file_path
        )
        raise
    except Exception:
        fre_logger.error(
            'unknown exception'
        )
        raise


def exp_config_overrides( grid_label: Optional[str] = None,
                          grid: Optional[str] = None,
                          nom_res: Optional[str] = None,
                          calendar_type: Optional[str] = None) -> dict:
    """
    The experiment config attributes a run overrides, e.g. from the cmor yaml's gridding block and
    calendar_type. They are set on CMOR's dataset for each variable, after the exp config is read,
    rather than written into the exp config file, which other runs may be reading at the same time.

    :param grid_label: New value for the 'grid_label' attribute.
    :type grid_label: str, optional
    :param grid: New value for the 'grid' attribute.
    :type grid: str, optional
    :param nom_res: New value for the 'nominal_resolution' attribute.
    :type nom_res: str, optional
    :param calendar_type: New value for the 'calendar' attribute. CF calendar aliases (e.g., 'noleap')
        are normalized to their canonical CF names (e.g., '365_day').
    :type calendar_type: str, optional
    :raises ValueError: If only some of grid_label, grid and nom_res are given.
    :return: The overridden attributes and their values, only those given.
    :rtype: dict
    """
    overrides = {}
    gridding = {'grid_label': grid_label, 'grid': grid, 'nominal_resolution': nom_res}
    if any(value is not None for value in gridding.values()):
        if None in gridding.values():
            fre_logger.error('grid/grid_label/nom_res overriding requested, but one of them is None\n'
                             'bailing...!')
            raise ValueError('grid, grid_label and nom_res must be given together, got '
                             f'grid = {grid}, grid_label = {grid_label}, nom_res = {nom_res}')
        overrides.update(gridding)

    if calendar_type is not None:
        normalized_calendar_type = normalize_calendar(calendar_type)
        if normalized_calendar_type != str(calendar_type).lower():
            fre_logger.info('Normalizing calendar alias %s to %s', calendar_type, normalized_calendar_type)
        overrides['calendar'] = normalized_calendar_type

    return overrides


def warn_overridden_exp_config(exp_config_data: dict, overrides: dict,
                               json_exp_config: Optional[str] = None) -> List[str]:
    """
    Warn about each attribute the experiment config sets that ``overrides`` replaces with a
    different value at runtime, since the output will then not match the config. Equivalent
    calendars, e.g. 'noleap' and '365_day', do not count as different.

    :param exp_config_data: The loaded experiment configuration.
    :type exp_config_data: dict
    :param overrides: Attributes set on CMOR's dataset over the experiment config's, see
        ``exp_config_overrides``.
    :type overrides: dict
    :param json_exp_config: Path to the experiment configuration, for the warning only.
    :type json_exp_config: str, optional
    :return: The names of the attributes overridden with a different value.
    :rtype: list of str
    """
    overridden = []
    for attribute, value in overrides.items():
        if attribute not in exp_config_data:
            continue
        exp_value = exp_config_data[attribute]
        if attribute == 'calendar' and calendars_are_equivalent(exp_value, value):
            continue
        if str(exp_value) == str(value):
            continue
        fre_logger.warning('%s = %r in the exp config %s is overridden by %r at runtime',
                           attribute, exp_value, json_exp_config or '', value)
        overridden.append(attribute)
    return overridden


def check_path_existence(some_path: str):
    """
    Check if the given path exists, raising FileNotFoundError if not.

    :param some_path: A string representing a filesystem path (relative or absolute).
    :type some_path: str
    :raises FileNotFoundError: If the path does not exist.
    """
    if not Path(some_path).exists():
        raise FileNotFoundError(f'does not exist:  {some_path}')

def iso_to_bronx_chunk(cmor_chunk_in: str) -> str:
    """
    Convert an ISO8601 duration string (e.g., 'P5Y') to FRE-bronx-style chunk string (e.g., '5yr').

    :param cmor_chunk_in: ISO8601 formatted string representing a time interval (must start with 'P' and end with 'Y').
    :type cmor_chunk_in: str
    :raises ValueError: If the input does not follow the expected ISO format.
    :return: FRE-bronx chunk string.
    :rtype: str
    """
    fre_logger.debug('cmor_chunk_in = %s', cmor_chunk_in)
    if cmor_chunk_in[0] == 'P' and cmor_chunk_in[-1] == 'Y':
        bronx_chunk = f'{cmor_chunk_in[1:-1]}yr'
    else:
        raise ValueError('problem with converting to bronx chunk from the cmor chunk. check cmor_yamler.py')
    fre_logger.debug('bronx_chunk = %s', bronx_chunk)
    return bronx_chunk

def conv_mip_to_bronx_freq(cmor_table_freq: str) -> Optional[str]:
    """
    Convert a MIP table frequency string to its FRE-bronx equivalent using a lookup table.

    :param cmor_table_freq: Frequency string as found in a MIP table (e.g., 'mon', 'day', 'yr', etc.).
    :type cmor_table_freq: str
    :raises KeyError: If the frequency string is not recognized as valid.
    :return: FRE-bronx frequency string, or None if not mappable.
    :rtype: str or None
    """
    cmor_to_bronx_dict = {
        '1hr'    : '1hr',
        '1hrCM'  : None,
        '1hrPt'  : None,
        '3hr'    : '3hr',
        '3hrPt'  : None,
        '6hr'    : '6hr',
        '6hrPt'  : None,
        'day'    : 'daily',
        'dec'    : None,
        'fx'     : STATIC_FREQ,
        'mon'    : 'monthly',
        'monC'   : None,
        'monPt'  : None,
        'subhrPt': None,
        'yr'     : 'annual',
        'yrPt'   : None
    }
    bronx_freq = cmor_to_bronx_dict.get(cmor_table_freq)
    if bronx_freq is None:
        fre_logger.warning('MIP table frequency = %s does not have a FRE-bronx equivalent', cmor_table_freq)
    if cmor_table_freq not in cmor_to_bronx_dict:
        raise KeyError(f'MIP table frequency = {cmor_table_freq} is not a valid MIP frequency')
    return bronx_freq

def conv_bronx_to_cmip7_freq(bronx_freq: str) -> str:
    """
    Convert a FRE-bronx frequency string to the CMIP7 ``frequency`` dataset attribute. CMIP7
    tables carry no frequency, so CMOR takes it from the dataset instead.

    :param bronx_freq: FRE-bronx frequency, e.g. 'monthly', 'daily'. A CMIP7 frequency, e.g.
        'mon', is passed through.
    :type bronx_freq: str
    :raises ValueError: If the frequency has no CMIP7 equivalent.
    :return: CMIP7 frequency string, e.g. 'mon'.
    :rtype: str
    """
    bronx_to_cmip7_dict = {
        '1hr'      : '1hr',
        '3hr'      : '3hr',
        '6hr'      : '6hr',
        'daily'    : 'day',
        'monthly'  : 'mon',
        'annual'   : 'yr',
        STATIC_FREQ: 'fx'
    }
    if bronx_freq in bronx_to_cmip7_dict.values():
        return bronx_freq
    if bronx_freq not in bronx_to_cmip7_dict:
        raise ValueError(f'frequency = {bronx_freq} has no CMIP7 equivalent')
    return bronx_to_cmip7_dict[bronx_freq]

def get_bronx_freq_from_mip_table(json_table_config: str) -> str:
    """
    Extract the frequency of data from a CMIP MIP table (JSON), returning its FRE-bronx equivalent.

    :param json_table_config: Path to a JSON MIP table file with 'variable_entry' metadata.
    :type json_table_config: str
    :raises KeyError: If the frequency cannot be found or mapped.
    :return: FRE-bronx frequency string.
    :rtype: str
    """
    table_freq = None
    with open(json_table_config, 'r', encoding='utf-8') as table_config_file:
        table_config_data = json.load(table_config_file)
        for var_entry in table_config_data['variable_entry']:
            try:
                table_freq = table_config_data['variable_entry'][var_entry]['frequency']
                break
            except Exception as exc:
                raise KeyError('no frequency in table under variable_entry. this may be a CMIP7 table.') from exc

    bronx_freq = conv_mip_to_bronx_freq(table_freq)
    return bronx_freq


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


def scalar_z_coords(ds: Dataset, local_var: str) -> dict:
    """
    Scalar (0-dimensional) coordinate variables with ``axis='Z'`` referenced by ``local_var``'s
    ``coordinates`` attribute, e.g. ``height``. MIP tables count these as dimensions, so they
    must be accounted for before CMIP7 brand matching.

    :return: ``{coord_name: netCDF4 variable}``
    :rtype: dict
    """
    coords = {}
    try:
        coord_attr = ds.variables[local_var].coordinates
        for coord_name in coord_attr.split():
            if coord_name in ds.variables:
                coord_var = ds.variables[coord_name]
                if len(coord_var.dimensions) == 0:  # scalar (0-dim)
                    if hasattr(coord_var, 'axis') and coord_var.axis == 'Z':
                        coords[coord_name] = coord_var
                        fre_logger.info('detected scalar Z-coordinate: %s', coord_name)
    except AttributeError:
        pass
    return coords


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


def scalar_z_binding(z_names: Collection[str],
                     mip_dims: Union[str, Sequence[Optional[str]]]) -> Optional[tuple[str, str]]:
    """Bind the first supplied scalar Z coordinate to a declared vertical axis (MIP name, input name)."""
    if not z_names:
        return None
    for dim in mip_dims.split() if isinstance(mip_dims, str) else mip_dims:
        if dim and dim.lower() in ACCEPTED_VERT_DIMS:
            return dim, next(iter(z_names))
    return None


@dataclass(frozen=True)
class FixedScalarAxis:
    """An extra CMOR axis whose single value comes from input metadata."""
    name: str
    value: float
    units: str


@dataclass(frozen=True)
class ScalarCoordinates:
    """Input-supplied scalars only; an omitted fixed height is supplied by CMOR, not by us."""
    z_names: tuple[str, ...]
    fixed_axes: tuple[FixedScalarAxis, ...]

    def mip_rank(self, array_rank: int, *, pending_reduce: Optional[str] = None) -> int:
        """Preview a pending reduction on the source header; the writer sees the reduced array."""
        return array_rank - REDUCE_METHODS.get(pending_reduce, 0) + len(self.z_names) + len(self.fixed_axes)

    def check_fixed_axes(self, mip_dims: Union[str, Sequence[str]]) -> None:
        """Do not register an axis taken from a different brand of the same target."""
        dims = mip_dims.split() if isinstance(mip_dims, str) else mip_dims
        for axis in self.fixed_axes:
            if axis.name not in dims:
                raise ValueError(f'input scalar axis {axis.name!r} is not in the selected table dimensions {dims}')


def inspect_scalar_coordinates(ds: Dataset, local_var: str, target_var: str, mip_var_cfgs: dict) -> ScalarCoordinates:
    """Describe scalar axes for rank matching and writing without reading coordinate or field data."""
    wavelength = scalar_wavelength_axis(ds, local_var, target_var, mip_var_cfgs)
    fixed_axes = () if wavelength is None else (FixedScalarAxis(*wavelength, units='nm'),)
    return ScalarCoordinates(tuple(scalar_z_coords(ds, local_var)), fixed_axes)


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
        scalars = inspect_scalar_coordinates(ds, local_var, target_var, mip_var_cfgs)
        var_dim = scalars.mip_rank(ds.variables[local_var].ndim, pending_reduce=reduce)
        brand = resolve_cmip7_brand(ds, local_var, target_var, mip_var_cfgs, var_dim)
        if scalars.fixed_axes:
            scalars.check_fixed_axes(cmip7_brand_entry(mip_var_cfgs, target_var, brand)['dimensions'])
        return brand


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
