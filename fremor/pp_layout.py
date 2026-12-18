"""
FRE post-processing directory layout: where a cmor yaml target component's time series or static
file lives under ``pp_dir``, selecting time-series files by date range, and CMOR's tmp output dir.
"""

import json
import logging
import os
from pathlib import Path
from typing import List, Optional, Union

from netCDF4 import Dataset

from .cmor_constants import STATIC_DATA_SERIES_TYPE
from .frequency import iso_to_bronx_chunk

fre_logger = logging.getLogger(__name__)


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
