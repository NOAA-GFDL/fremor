"""
``fremor run``
==============

This submodule currently follows a composite pattern, analogous to nested/russian doll, where a large piece contains a
smaller piece which contains another. ``fremor run`` leads directly to ``cmor_run_subtool``, which calls
``cmorize_all_variables_in_dir`` once, which calls ``cmorize_all_variables_in_dir`` once, which calls
``cmorize_target_var_files`` once per variable in a variable list, and calls ``rewrite_netcdf_file_var`` once per found
datetime for a given variable. Functions within ``cmor_helpers`` assist with the CMORization process.

Given a FRE static file, ``<pp_dir>/<component>/<component>.static.nc``, instead of a directory, its
time-invariant variables are CMORized, without a time axis, into fixed (fx) MIP table entries -- one
output per variable, all read from that one file.

Functions
---------
- ``index_existing_outputs(...)``
- ``expected_output_prefix(...)``
- ``find_existing_output(...)``
- ``rewrite_netcdf_file_var(...)``
- ``cmorize_target_var_files(...)``
- ``cmorize_all_variables_in_dir(...)``
- ``cmor_run_subtool(...)``

.. note:: The name "mixer" comes from a conversation between Chris Blanton, the original code author Sergey Nikonov,
          and the next author/maintainer, Ian Laflotte, in 2022. Chris wanted to change the name, and Sergey kind of
          enjoyed the original CMORCommander.py, and so did not have any suggestions. Ian, whom was very new and knew
          nothing, suggested "cmor mixer", not truly understanding why. Chris and Sergey decided to go with it.
"""


from contextlib import chdir
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import uuid
from typing import Optional, List, Dict, Any, Callable

import cmor
import numpy as np
import netCDF4 as nc

from ._io import get_json_file_data
from .brands import ( is_time_point, resolve_cmip7_brand, resolve_input_file_brand, scalar_wavelength_axis,
                      validate_cmip7_brand, variable_grid_label )
from .calendars import calendars_are_equivalent, get_time_calendar_ds, normalize_calendar
from .exp_config import exp_config_overrides, warn_overridden_exp_config
from .frequency import conv_bronx_to_cmip7_freq
from .mip_tables import resolve_mip_era_table_resource
from .netcdf_utils import ( check_dataset_for_ocean_grid, create_lev_bnds, from_ds_get_this, get_vertical_dimension,
                            scalar_z_coords )
from .pp_layout import create_tmp_dir
from .ps_companion import find_ps_companion
from ._filenames import cmor_output_date_range, iso_daterange_years
from .cmor_reduce import apply_reduce
from .cmor_tripolar import load_tripolar_grid
from .cmor_validate import check_exp_config_required_attributes
from .run_inputs import ( check_required_inputs, check_var_selection, check_vars_to_run, input_file_set,
                          load_exp_mip_era, load_mip_table, load_var_list, ps_first, resolve_static_input,
                          resolved_path, select_listed_vars, select_opt_var, table_variables )
from .cmor_constants import ( ACCEPTED_VERT_DIMS, NON_HYBRID_SIGMA_COORDS, ALT_HYBRID_SIGMA_COORDS,
                              DEPTH_COORDS, CMOR_NC_FILE_ACTION, CMOR_VERBOSITY,
                              CMOR_EXIT_CTL, CMOR_EXIT_CTL_BY_ERA, CMOR_MK_SUBDIRS, CMOR_LOG,
                              CMOR_LAT_AXIS_NAME, CMOR_LON_AXIS_NAME, STATIC_ISO_DATETIME )

fre_logger = logging.getLogger(__name__)


def _pprint_cmor_logfile(cmor_logfile: Optional[str],
                         filename: Optional[str],
) -> None:
    """Print CMOR's logfile path and contents for verbose runs once CMOR is fully torn down."""

    if cmor_logfile is None or fre_logger.getEffectiveLevel() > logging.INFO:
        return

    logfile_path = Path(cmor_logfile)
    if not logfile_path.exists():
        fre_logger.warning('cmor logfile requested for screen output but not found: %s', logfile_path)
        return

    #print(f'CMOR logfile: {logfile_path.resolve()}')
    with open(logfile_path, encoding='utf-8') as handle:
        for line in handle.read().splitlines():
            fre_logger.info( line )

    if filename is not None:
        Path(logfile_path).rename( Path(filename).with_suffix('.log') )


def _cmor_logfile_for_attempt(netcdf_file: str) -> str:
    """Return a unique logfile path for this CMOR attempt."""
    base_path = Path(CMOR_LOG) if CMOR_LOG else Path(netcdf_file).with_suffix('.log')
    if base_path.exists() and not base_path.is_file():
        return str(base_path)
    return str(base_path.with_name(f'{base_path.stem}.{uuid.uuid4().hex}{base_path.suffix}'))


def _has_time_dim(ds: nc.Dataset, local_var: str) -> bool:
    """Whether ``local_var`` varies in time, i.e. has a ``time*`` dimension. Fields from a FRE
    static file do not, and are CMORized without a time axis, into fixed (fx) MIP entries."""
    return any(dim.startswith('time') for dim in ds.variables[local_var].dimensions)


def index_existing_outputs(outdir: str) -> List[Path]:
    """
    Every non-empty ``.nc`` file already under ``outdir``, outside CMOR's ``CMOR_tmp`` work
    area, listed once so each input file can be checked against it cheaply. Used by
    ``fremor yaml --continue`` to skip input files whose output already exists.

    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :return: Paths of the existing output files.
    :rtype: list of Path
    """
    if not Path(outdir).is_dir():
        return []
    return [path for path in Path(outdir).rglob('*.nc')
            if 'CMOR_tmp' not in path.parts and path.stat().st_size > 0]


def expected_output_prefix(input_file: str, local_var: str, target_var: str,
                           mip_var_cfgs: dict, json_table_config: str,
                           mip_era: str, reduce: Optional[str] = None,
                           brand: Optional[str] = None) -> Optional[str]:
    """
    The filename prefix CMOR gives ``target_var``'s output: ``<variable_id>_<table>_``
    (CMIP6/CMIP6Plus, e.g. ``tas_Amon_``) or ``<variable_id>_<brand>_`` (CMIP7, e.g.
    ``tas_tavg-h2m-hxy-u_``). A CMIP7 variable with several brands in the table (e.g. tas's
    time-mean, max and min) needs the brand the input data would get. Unless a brand was
    explicitly selected, the input file's header is used to resolve it as in CMORization.

    :return: The prefix, or None if it cannot be determined.
    :rtype: str or None
    """
    if mip_era != 'CMIP7':
        table_id = mip_var_cfgs.get('Header', {}).get('table_id') or \
            Path(json_table_config).stem.split('_', maxsplit=1)[-1]
        return f'{target_var}_{table_id.split()[-1]}_'
    if brand is not None:
        return f'{target_var}_{brand}_'

    try:
        var_brand = resolve_input_file_brand(input_file, local_var, target_var, mip_var_cfgs,
                                             reduce)
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not resolve the CMIP7 brand of %s in %s to look for '
                           'existing output: %s', local_var, input_file, exc)
        return None
    return f'{target_var}_{var_brand}_'


def find_existing_output(prefix: Optional[str], iso_datetime: str,
                         existing_outputs: List[Path]) -> Optional[Path]:
    """
    Find an already-written output file for one input file, purely by filename: one named
    ``<prefix>..._<start>-<stop>.nc`` whose date range covers the same years as the input
    file's ``iso_datetime`` (each input chunk yields one output chunk).

    :param prefix: Output filename prefix, see ``expected_output_prefix``. None never matches.
    :type prefix: str or None
    :param iso_datetime: The input file's date range, e.g. ``'185001-185412'``, or ``STATIC_ISO_DATETIME``
                         for a FRE static file, whose time-invariant output has no date range.
    :type iso_datetime: str
    :param existing_outputs: Output files to search, see ``index_existing_outputs``.
    :type existing_outputs: list of Path
    :return: The matching output file, or None.
    :rtype: Path or None
    """
    if prefix is None:
        return None
    # a time-invariant (fx) output has no date range in its name; any other input needs one
    input_years = None if iso_datetime == STATIC_ISO_DATETIME else iso_daterange_years(iso_datetime)
    if input_years is None and iso_datetime != STATIC_ISO_DATETIME:
        return None
    for path in existing_outputs:
        if not path.name.startswith(prefix):
            continue
        if cmor_output_date_range(path) == input_years:
            return path
    return None


def _cmip7_cell_measures_key(table_id: str, target_var: str, var_brand: str,
                             frequency: str, region: str) -> str:
    return f'{table_id}.{target_var}.{var_brand}.{frequency}.{region}'


def _cmip7_long_name_override_key(table_id: str, target_var: str, var_brand: str,
                                  frequency: str, region: str) -> str:
    return f'{table_id}.{target_var}.{var_brand}.{frequency}.{region}'


def _set_cmip7_seaice_long_name_override(cmor_var: int, table_id: str, target_var: str,
                                         var_brand: str, frequency: str, region: str,
                                         json_table_config: str) -> None:
    if table_id != 'seaIce':
        return

    overrides_path = Path(json_table_config).parent / 'CMIP7_long_name_overrides.json'
    with open(overrides_path, 'r', encoding='utf-8') as handle:
        long_name_overrides = json.load(handle)['long_name_overrides']

    long_name = long_name_overrides.get(
        _cmip7_long_name_override_key(table_id, target_var, var_brand, frequency, region)
    )
    if long_name:
        cmor.set_variable_attribute(cmor_var, 'long_name', 'c', long_name)


@dataclass
class _InputVar:
    """The input variable, as read from its dataset, and what it carries besides its own dimensions."""
    path: str
    ds: nc.Dataset
    var: Any
    missing_val: Any
    scalar_coords: Dict[str, Any]
    wavelength_axis: Optional[tuple]
    uses_ocean_grid: bool

    @property
    def var_dim(self) -> int:
        """Number of dimensions of the variable's data."""
        return len(self.var.shape)

    @property
    def var_dim_with_scalars(self) -> int:
        """Number of dimensions the MIP table counts, scalar Z and wavelength coordinates included."""
        return self.var_dim + len(self.scalar_coords) + int(self.wavelength_axis is not None)


@dataclass(frozen=True)
class _Target:
    """A variable being CMORized, and the MIP table and experiment config it is CMORized with."""
    local_var: str
    target_var: str
    var_brand: Optional[str]
    mip_era: str
    mip_var_cfgs: dict
    json_table_config: str
    json_exp_config: str

    @property
    def variable_key(self) -> str:
        """The variable's entry in the MIP table, branded for CMIP7."""
        return f'{self.target_var}_{self.var_brand}' if self.mip_era == 'CMIP7' else self.target_var


@dataclass
class _HorizontalCoords:
    """Lat/lon coordinates and bounds, replaced by a tripolar ocean grid's when that one is used."""
    lat: Any
    lat_bnds: Any
    lon: Any
    lon_bnds: Any
    tripolar: Optional[dict] = None

    def use_tripolar_grid(self, tripolar_grid: dict) -> None:
        """
        Take the coordinates from a tripolar ocean grid, see ``load_tripolar_grid``.

        :param tripolar_grid: The tripolar grid's coordinates and bounds.
        :type tripolar_grid: dict
        """
        self.lat = tripolar_grid['lat']
        self.lon = tripolar_grid['lon']
        self.lat_bnds = tripolar_grid['lat_bnds']
        self.lon_bnds = tripolar_grid['lon_bnds']
        self.tripolar = tripolar_grid


@dataclass
class _TimeCoords:
    """The input's time coordinates; ``has_time`` is False for time-invariant data."""
    has_time: bool
    axis_name: str
    coords: Any = None
    units: Optional[str] = None
    bnds: Any = None

    @property
    def ntimes(self) -> Optional[int]:
        """Number of time points, or None for time-invariant data."""
        return len(self.coords) if self.has_time else None


@dataclass
class _VerticalCoords:
    """The input's vertical dimension name (0 if none), its levels, and their units."""
    vert_dim: Any
    lev: Any
    lev_units: str


@dataclass
class _CmorAxes:
    """CMOR axis ids, and the tripolar grid id, as they are defined."""
    time: Optional[int] = None
    z: Optional[int] = None
    y: Optional[int] = None
    x: Optional[int] = None
    grid: Optional[int] = None
    wavelength: Optional[int] = None

    def for_variable(self, process_tripolar_data: bool) -> List[int]:
        """
        The axes a CMOR variable is defined on, in CMOR's order.

        :param process_tripolar_data: Whether the grid replaces the y and x axes.
        :type process_tripolar_data: bool
        :return: The axis ids.
        :rtype: list of int
        """
        axes = []
        for name, axis in (('cmor_time', self.time), ('cmor_z', self.z), ('cmor_wavelength', self.wavelength)):
            if axis is not None:
                fre_logger.info('appending %s to axes list...', name)
                axes.append(axis)
                fre_logger.info('axes now = %s', axes)

        if process_tripolar_data:
            axes.append(self.grid)
            return axes
        for name, axis in (('cmor_y', self.y), ('cmor_x', self.x)):
            if axis is not None:
                fre_logger.info('appending %s to axes list...', name)
                axes.append(axis)
                fre_logger.info('axes now = %s', axes)
        return axes


def _open_input(netcdf_file: str, local_var: str, target_var: str, mip_var_cfgs: dict) -> _InputVar:
    """
    Open the input file and read the input variable and its scalar coordinates.

    :param netcdf_file: Path to the input NetCDF file, opened read-write.
    :type netcdf_file: str
    :param local_var: Modeler's variable name in the file.
    :type local_var: str
    :param target_var: MIP table variable name.
    :type target_var: str
    :param mip_var_cfgs: Variable table, as loaded from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :return: The input variable, with its still-open dataset.
    :rtype: _InputVar
    """
    fre_logger.info('opening %s', netcdf_file)
    ds = nc.Dataset(netcdf_file, 'r+')

    # read the input variable data using the modeler's variable name (local_var)
    fre_logger.info('attempting to read variable data, %s', local_var)
    var = from_ds_get_this(from_ds=ds, var_name=local_var)

    # var missing_value, in numpy masked_array land, called the fill_value
    var_missing_val = var.fill_value

    fre_logger.info('var_dim = %d, local_var = %s', len(var.shape), local_var)

    # detect scalar coordinate variables (0-dimensional) with axis='Z'
    # these are auxiliary coordinates like "height" referenced via the coordinates attribute
    # and must be accounted for before brand matching, as MIP tables count them as dimensions
    scalar_coords = scalar_z_coords(ds, local_var)
    wavelength_axis = scalar_wavelength_axis(ds, local_var, target_var, mip_var_cfgs)

    fre_logger.info('checking input netcdf file for oceangrid condition')
    uses_ocean_grid = check_dataset_for_ocean_grid(ds)
    if uses_ocean_grid:
        fre_logger.warning(
            'cmor_mixer suspects this is ocean data, being reported on \n'
            ' native tripolar grid. i may treat this differently than other files!'
        )
    return _InputVar(netcdf_file, ds, var, var_missing_val, scalar_coords, wavelength_axis, uses_ocean_grid)


def _resolve_var_brand(src: _InputVar, *, local_var: str, target_var: str, mip_var_cfgs: dict,
                       mip_era: str, brand: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """
    Resolve the CMIP7 brand of the input variable, or validate an explicit one.

    :param src: The input variable.
    :type src: _InputVar
    :param local_var: Modeler's variable name.
    :type local_var: str
    :param target_var: MIP table variable name.
    :type target_var: str
    :param mip_var_cfgs: Variable table, as loaded from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param mip_era: The experiment config's mip_era, upper-cased.
    :type mip_era: str
    :param brand: Explicit CMIP7 brand, or None to resolve it from the input.
    :type brand: str, optional
    :raises ValueError: If the brand cannot be resolved or does not fit the input.
    :return: The brand (None outside CMIP7), and the units an explicit brand dictates, if any.
    :rtype: tuple
    """
    var_brand, units = None, None
    if mip_era != 'CMIP7':
        fre_logger.debug('non-cmip7 case detected, skipping variable brands')
        return var_brand, units
    try:
        if brand is None:
            var_brand = resolve_cmip7_brand(src.ds, local_var, target_var, mip_var_cfgs,
                                            src.var_dim_with_scalars)
        else:
            units = validate_cmip7_brand(src.ds, local_var, target_var, mip_var_cfgs,
                                         src.var_dim_with_scalars, brand)
            var_brand = brand
            fre_logger.info('using explicit CMIP7 brand %s for %s', brand, local_var)
    except ValueError as exc:
        fre_logger.error('could not resolve the CMIP7 brand of %s: %s', local_var, exc)
        raise
    return var_brand, units


def _expected_mip_coord_dims(target: _Target) -> Any:
    """
    The dimensions the MIP table expects of the target variable.

    :param target: The variable being CMORized.
    :type target: _Target
    :return: The table entry's dimensions, or None if it has none.
    :rtype: str or list or None
    """
    try:
        expected_mip_coord_dims = target.mip_var_cfgs['variable_entry'][target.variable_key]['dimensions']
        fre_logger.info(
            'I am hoping to find data for the following coordinate dimensions:\n'
            '    expected_mip_coord_dims = %s\n',
            expected_mip_coord_dims
        )
    except KeyError as exc:
        fre_logger.warning(
            'could not get expected coordinate dimensions for %s. '
            '   in mip_var_cfgs file %s. \n exc = %s',
            target.target_var, target.json_table_config, exc
        )
        return None
    return expected_mip_coord_dims


def _read_horizontal_coords(ds: nc.Dataset) -> _HorizontalCoords:
    """
    Read lat/lon coordinates and bounds, each None if absent.

    :param ds: The input dataset.
    :type ds: netCDF4.Dataset
    :return: The coordinates and bounds.
    :rtype: _HorizontalCoords
    """
    fre_logger.info('attempting to read coordinate, lat')
    lat = from_ds_get_this(from_ds=ds, var_name='lat')
    fre_logger.info('attempting to read coordinate BNDS, lat_bnds')
    lat_bnds = from_ds_get_this(from_ds=ds, var_name='lat_bnds')
    fre_logger.info('attempting to read coordinate, lon')
    lon = from_ds_get_this(from_ds=ds, var_name='lon')
    fre_logger.info('attempting to read coordinate BNDS, lon_bnds')
    lon_bnds = from_ds_get_this(from_ds=ds, var_name='lon_bnds')
    return _HorizontalCoords(lat, lat_bnds, lon, lon_bnds)


def _read_time_coords(ds: nc.Dataset, target: _Target,
                      exp_overrides: Optional[Dict[str, str]]) -> _TimeCoords:
    """
    Read the time coordinates, units and bounds, checking their calendar against the experiment's.

    :param ds: The input dataset.
    :type ds: netCDF4.Dataset
    :param target: The variable being CMORized.
    :type target: _Target
    :param exp_overrides: Attributes set over the experiment config's, possibly its calendar.
    :type exp_overrides: dict, optional
    :raises ValueError: If the data's calendar does not match the experiment's.
    :return: The time coordinates; no coordinates for time-invariant data.
    :rtype: _TimeCoords
    """
    local_var = target.local_var
    # time-invariant data (e.g. from a FRE static file) gets no time axis at all
    time = _TimeCoords(has_time=_has_time_dim(ds, local_var),
                       axis_name='time1' if is_time_point(
                           getattr(ds.variables[local_var], 'cell_methods', '')) else 'time')
    if not time.has_time:
        fre_logger.info('%s has no time dimension, CMORizing it as a time-invariant field', local_var)
        return time

    # read in time_coords + units
    fre_logger.info('attempting to read coordinate time, and units...')
    time.coords = from_ds_get_this(from_ds=ds, var_name='time')
    time.units = ds['time'].units
    fre_logger.info('    time_coord_units = %s', time.units)

    # check the calendar of the input netcdf file time coordinate, if present
    time_coords_calendar = get_time_calendar_ds(ds)

    # if it's still None, give a warning and move on.
    if time_coords_calendar is None:
        fre_logger.warning('WARNING input file\'s time coordinates missing calendar and/or calendar_type field'
                           'this output could have the wrong calendar!')
    else:
        exp_cfg_calendar = (exp_overrides or {}).get('calendar') or \
            get_json_file_data(target.json_exp_config)['calendar']
        if not calendars_are_equivalent(time_coords_calendar, exp_cfg_calendar):
            norm_time = normalize_calendar(time_coords_calendar)
            norm_cfg = normalize_calendar(exp_cfg_calendar)
            raise ValueError(f'data calendar type {norm_time} '
                             f'does not match input config calendar type: {norm_cfg}')

    if time.axis_name == 'time':
        fre_logger.info('attempting to read coordinate BNDS, time_bnds')
        time.bnds = from_ds_get_this(from_ds=ds, var_name='time_bnds')
    return time


def _read_vertical_coords(src: _InputVar, local_var: str, expected_mip_coord_dims: Any) -> _VerticalCoords:
    """
    Find the vertical dimension and its levels, or a scalar Z coordinate the MIP table expects as one.

    :param src: The input variable.
    :type src: _InputVar
    :param local_var: Modeler's variable name.
    :type local_var: str
    :param expected_mip_coord_dims: The MIP table entry's dimensions, see ``_expected_mip_coord_dims``.
    :type expected_mip_coord_dims: str or list or None
    :raises ValueError: If the vertical dimension is not supported.
    :return: The vertical dimension (0 if none), levels and units.
    :rtype: _VerticalCoords
    """
    ds = src.ds
    # determine the vertical dimension by looping over netcdf variables
    vert_dim = get_vertical_dimension(ds, local_var)  # returns int(0) if not present
    fre_logger.info('Vertical dimension of %s: %s', local_var, vert_dim)

    # Check var_dim and vert_dim and assign lev if relevant.
    lev, lev_units = None, '1'
    if vert_dim != 0:
        if vert_dim.lower() not in ACCEPTED_VERT_DIMS:
            raise ValueError(f'var_dim={src.var_dim}, vert_dim = {vert_dim} is not supported') #uncovered
        lev = ds[vert_dim]
        if vert_dim.lower() != 'landuse':
            lev_units = ds[vert_dim].units

    # if no vertical dimension found in data but scalar Z-coordinates exist,
    # identify the corresponding MIP axis name from expected dimensions
    if vert_dim == 0 and src.scalar_coords and expected_mip_coord_dims is not None:
        dims_to_check = (expected_mip_coord_dims.split()
                         if isinstance(expected_mip_coord_dims, str)
                         else expected_mip_coord_dims)
        for dim_name in dims_to_check:
            if dim_name.lower() in [d.lower() for d in ACCEPTED_VERT_DIMS]:
                scalar_coord_name = list(src.scalar_coords.keys())[0]
                vert_dim = dim_name
                lev = ds.variables[scalar_coord_name]
                lev_units = ds.variables[scalar_coord_name].units
                fre_logger.info('scalar Z-coordinate %s mapped to MIP axis %s',
                                scalar_coord_name, dim_name)
                break
    return _VerticalCoords(vert_dim, lev, lev_units)


def _setup_cmor_dataset(target: _Target, *, exp_overrides: Optional[Dict[str, str]],
                        has_time: bool, cmor_logfile: str) -> tuple[Any, Optional[str]]:
    """
    Initialize CMOR, set up its dataset from the experiment config, and load and set the MIP table.

    :param target: The variable being CMORized.
    :type target: _Target
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's.
    :type exp_overrides: dict, optional
    :param has_time: Whether the variable varies in time; CMIP7 static fields get an fx frequency.
    :type has_time: bool
    :param cmor_logfile: Path of CMOR's logfile.
    :type cmor_logfile: str
    :return: The loaded MIP table's CMOR id, and the dataset's region, if any.
    :rtype: tuple
    """
    # exit control is per-era: CMIP6Plus tables always warn (see CMOR_EXIT_CTL_BY_ERA)
    cmor_exit_ctl = CMOR_EXIT_CTL_BY_ERA.get(target.mip_era, CMOR_EXIT_CTL)
    fre_logger.debug('cmor exit_control for %s = %s', target.mip_era, cmor_exit_ctl)
    cmor.setup(
        # CMOR falls back to inpath when a table's neighbors are not where it first looks.
        # The CMIP6Plus auxiliary tables sit in Auxillary_files/, so loading one from there
        # would otherwise leave CMOR hunting for the CV in the wrong directory.
        inpath=str(Path(target.json_table_config).parent),
        netcdf_file_action=CMOR_NC_FILE_ACTION,
        set_verbosity=CMOR_VERBOSITY,
        exit_control=cmor_exit_ctl,
        create_subdirectories=CMOR_MK_SUBDIRS,
        logfile=cmor_logfile
    )

    # read experiment configuration file
    fre_logger.info('cmor is opening: json_exp_config = %s', target.json_exp_config)
    cmor.dataset_json(target.json_exp_config)
    for attribute, value in (exp_overrides or {}).items():
        fre_logger.info('setting %s = %s over the exp config\'s', attribute, value)
        cmor.set_cur_dataset_attribute(attribute, value)

    # the table target's grid label suits its gridded variables; a global or zonal mean gets the
    # label the CV reserves for it instead (CMOR itself only checks the label is in the CV)
    variable_key = target.variable_key
    table_grid_label = cmor.get_cur_dataset_attribute('grid_label')
    region = cmor.get_cur_dataset_attribute('region') \
        if cmor.has_cur_dataset_attribute('region') else None
    grid_label = variable_grid_label(target.mip_era, variable_key,
                                     target.mip_var_cfgs['variable_entry'].get(variable_key, {}),
                                     table_grid_label, region)
    if grid_label != table_grid_label:
        fre_logger.info('%s is a global/zonal mean: grid_label %s instead of %s',
                        variable_key, grid_label, table_grid_label)
        cmor.set_cur_dataset_attribute('grid_label', grid_label)

    # CMIP7 tables carry no frequency, so static fields need an explicit fx frequency.
    if target.mip_era == 'CMIP7' and not has_time:
        fre_logger.info('setting frequency = fx for time-invariant %s', target.local_var)
        cmor.set_cur_dataset_attribute('frequency', 'fx')

    # load CMOR table
    fre_logger.info('cmor is loading+setting json_table_config = %s', target.json_table_config)
    loaded_cmor_table_cfg = cmor.load_table(target.json_table_config)
    cmor.set_table(loaded_cmor_table_cfg)
    return loaded_cmor_table_cfg, region


def _define_horizontal_axes(axes: _CmorAxes, horizontal: _HorizontalCoords, target: _Target,
                            loaded_cmor_table_cfg: Any) -> None:
    """
    Define CMOR's y and x axes, and for a tripolar ocean grid the grid on them, into ``axes``.

    :param axes: CMOR axis ids, to fill in.
    :type axes: _CmorAxes
    :param horizontal: The input's horizontal coordinates.
    :type horizontal: _HorizontalCoords
    :param target: The variable being CMORized.
    :type target: _Target
    :param loaded_cmor_table_cfg: The MIP table's CMOR id, set again after defining a tripolar grid.
    :type loaded_cmor_table_cfg: int
    """
    tripolar = horizontal.tripolar
    lat, lat_bnds = horizontal.lat, horizontal.lat_bnds
    lon, lon_bnds = horizontal.lon, horizontal.lon_bnds

    # if ocean tripolar grid, we need the CMIP grids configuration file. load it but don't set the table yet.
    if tripolar is not None:
        json_grids_config = resolve_mip_era_table_resource(target.json_table_config, target.mip_era, 'grids')
        fre_logger.info('cmor is loading/opening %s', json_grids_config)
        loaded_cmor_grids_cfg = cmor.load_table(json_grids_config)
        cmor.set_table(loaded_cmor_grids_cfg)

    # setup cmor latitude axis if relevant
    if tripolar is not None:
        fre_logger.warning('calling cmor.axis for a projected y coordinate!!')
        axes.y = cmor.axis('y_deg', coord_vals=tripolar['yh'][:], cell_bounds=tripolar['yh_bnds'][:],
                           units='degrees')
    elif lat is None:
        fre_logger.warning('lat or lat_bnds is None, skipping assigning cmor_y')
    else:
        fre_logger.info('assigning cmor_y')
        if lat_bnds is None:
            axes.y = cmor.axis(CMOR_LAT_AXIS_NAME, coord_vals=lat[:], units='degrees_N') #uncovered
        else:
            axes.y = cmor.axis(CMOR_LAT_AXIS_NAME, coord_vals=lat[:], cell_bounds=lat_bnds, units='degrees_N')
        fre_logger.info('DONE assigning cmor_y')

    # setup cmor longitude axis if relevant
    if tripolar is not None:
        fre_logger.warning('calling cmor.axis for a projected x coordinate!!')
        axes.x = cmor.axis('x_deg', coord_vals=tripolar['xh'][:], cell_bounds=tripolar['xh_bnds'][:],
                           units='degrees')
    elif lon is None:
        fre_logger.warning('lon or lon_bnds is None, skipping assigning cmor_x')
    else:
        fre_logger.info('assigning cmor_x')
        if lon_bnds is None:
            axes.x = cmor.axis(CMOR_LON_AXIS_NAME, coord_vals=lon[:], units='degrees_E') #uncovered
        else:
            axes.x = cmor.axis(CMOR_LON_AXIS_NAME, coord_vals=lon[:], cell_bounds=lon_bnds, units='degrees_E')
        fre_logger.info('DONE assigning cmor_x')

    if tripolar is not None:
        fre_logger.warning('setting cmor.grid, process_tripolar_data = %s', True)
        axes.grid = cmor.grid(axis_ids=[axes.y, axes.x],
                              latitude=lat[:], longitude=lon[:],
                              latitude_vertices=lat_bnds[:],
                              longitude_vertices=lon_bnds[:])

        # now that we are done with setting the grid, we can go back to the usual approach
        cmor.set_table(loaded_cmor_table_cfg)


def _define_time_axis(time: _TimeCoords) -> Optional[int]:
    """
    Define CMOR's time axis, with bounds if CMOR accepts them, otherwise without.

    :param time: The input's time coordinates.
    :type time: _TimeCoords
    :return: The time axis id, or None for time-invariant data.
    :rtype: int or None
    """
    if not time.has_time:
        return None
    fre_logger.info('assigning cmor_time')
    try:
        fre_logger.info('assigning cmor_time with axis %s and time_bnds=%s',
                        time.axis_name, time.bnds is not None)
        fre_logger.debug('Executing: \n'
            'cmor.axis(%r, \n'
            '    coord_vals = %s, \n'
            '    length = %s, \n'
            '    cell_bounds = %s, units = %s)',
            time.axis_name, time.coords, time.ntimes, time.bnds, time.units
        )
        cmor_time = cmor.axis(time.axis_name,
                              units=time.units,
                              length=time.ntimes,
                              coord_vals=time.coords,
                              cell_bounds=time.bnds,
                              interval=None)
    except ValueError as exc:
        fre_logger.error('exc is %s', str(exc))
        fre_logger.info('assigning cmor_time WITHOUT time_bnds...')
        fre_logger.debug('Executing: \n'
            'cmor_time = cmor.axis(%r, \n'
            '    coord_vals = %s, \n'
            '    length = %s, \n'
            '    cell_bounds = None, units = %s)',
            time.axis_name, time.coords, time.ntimes, time.units
        )
        cmor_time = cmor.axis(time.axis_name,
                              units=time.units,
                              length=time.ntimes,
                              coord_vals=time.coords,
                              cell_bounds=None,
                              interval=None)

    fre_logger.info('DONE assigning cmor_time')
    return cmor_time


def _define_level_axis(vertical: _VerticalCoords, mip_era: str) -> int:
    """
    Define CMOR's vertical axis for coordinates that are neither depth nor hybrid-sigma, e.g. pressure
    levels, heights or land-use types.

    :param vertical: The input's vertical coordinates.
    :type vertical: _VerticalCoords
    :param mip_era: The experiment config's mip_era, upper-cased; it decides the land-use axis name.
    :type mip_era: str
    :return: The vertical axis id.
    :rtype: int
    """
    if vertical.vert_dim.lower() != 'landuse':
        lev_vals = np.atleast_1d(np.array(vertical.lev[:]))
        return cmor.axis(vertical.vert_dim, coord_vals=lev_vals, units=vertical.lev_units)

    landuse_str_list = ['primary_and_secondary_land', 'pastures', 'crops', 'urban']
    cmor_vert_dim_name = 'landUse' if mip_era in ['CMIP6', 'CMIP6PLUS'] else 'landuse'
    return cmor.axis(cmor_vert_dim_name,
                     coord_vals=np.array(
                         landuse_str_list,
                         dtype=f'S{len(landuse_str_list[0])}'
                     ),
                     units=vertical.lev_units)


def _define_depth_axis(vertical: _VerticalCoords) -> int:
    """
    Define CMOR's ocean depth axis, with bounds created from the levels.

    :param vertical: The input's vertical coordinates.
    :type vertical: _VerticalCoords
    :raises KeyError: If bounds cannot be created for the levels.
    :return: The vertical axis id.
    :rtype: int
    """
    try:
        lev_bnds = create_lev_bnds(bound_these = vertical.lev)
        fre_logger.info('created lev_bnds...')
    except Exception as exc:
        fre_logger.error('the cmor module always requires vertical levels to have bounds.')
        raise KeyError('CMOR requires the input data have vertical level boundaries (bnds)') from exc

    fre_logger.info('lev_bnds = \n%s', lev_bnds)
    return cmor.axis('depth_coord',
                     coord_vals=vertical.lev[:],
                     units=vertical.lev_units,
                     cell_bounds=lev_bnds)


def _read_surface_pressure(src: _InputVar, local_var: str, ps_file: Optional[str], ps_var: str,
                           ps_searched: Optional[List[str]]) -> Any:
    """
    Read the surface pressure for hybrid-sigma data, finding its file if not given.

    :param src: The input variable.
    :type src: _InputVar
    :param local_var: Modeler's variable name.
    :type local_var: str
    :param ps_file: Path to the surface-pressure file; if None, and nowhere was searched for it,
                    it is looked for with ``find_ps_companion``.
    :type ps_file: str, optional
    :param ps_var: Name of the surface-pressure variable inside ``ps_file``.
    :type ps_var: str
    :param ps_searched: Places already searched for ``ps_file``.
    :type ps_searched: list of str, optional
    :raises FileNotFoundError: If there is no surface-pressure file.
    :raises KeyError: If the file lacks the surface-pressure variable.
    :raises ValueError: If its time length differs from the input variable's.
    :return: The surface-pressure data.
    :rtype: numpy.ndarray
    """
    netcdf_file = src.path
    # find the surface-pressure file, see find_ps_companion for where it may come from
    if ps_file is None and ps_searched is None:
        ps_file, ps_var, ps_searched = find_ps_companion(netcdf_file, local_var)
    if ps_file is None:
        raise FileNotFoundError(
            f'no surface-pressure (ps) file found for hybrid-sigma variable {local_var} '
            f'in {netcdf_file}.\n'
            '  searched:\n    ' + '\n    '.join(ps_searched or []) + '\n'
            '  map a ps variable in this MIP table\'s variable list, provide the companion '
            '.ps.nc file alongside the input, or set ps_component for the table in the cmor yaml.')
    fre_logger.info('reading surface pressure %s from %s', ps_var, ps_file)
    with nc.Dataset(ps_file) as ds_ps:
        ps = from_ds_get_this(ds_ps, ps_var)
    if ps is None:
        raise KeyError(f'surface-pressure variable {ps_var} not found in {ps_file}')
    if ps.shape[0] != src.var.shape[0]:
        raise ValueError(
            f'surface-pressure time length {ps.shape[0]} in {ps_file} does not match '
            f'{local_var} time length {src.var.shape[0]} in {netcdf_file}')
    return ps


def _define_hybrid_sigma_axis(ds: nc.Dataset, vertical: _VerticalCoords) -> int:
    """
    Define CMOR's alternate hybrid-sigma axis, full or half levels, and its ``ap`` and ``b`` zfactors.

    :param ds: The input dataset, holding the ``ap``/``b`` coefficients and their bounds.
    :type ds: netCDF4.Dataset
    :param vertical: The input's vertical coordinates.
    :type vertical: _VerticalCoords
    :return: The vertical axis id.
    :rtype: int
    """
    vert_dim, lev, lev_units = vertical.vert_dim, vertical.lev, vertical.lev_units
    # assign lev_half specifics
    if vert_dim == 'levhalf':
        cmor_z = cmor.axis('alternate_hybrid_sigma_half',
                           coord_vals=lev[:],
                           units=lev_units)
        ierr_ap = cmor.zfactor(zaxis_id=cmor_z,
                               zfactor_name='ap_half',
                               axis_ids=[cmor_z, ],
                               zfactor_values=ds['ap_bnds'][:],
                               units=ds['ap_bnds'].units)
        ierr_b = cmor.zfactor(zaxis_id=cmor_z,
                              zfactor_name='b_half',
                              axis_ids=[cmor_z, ],
                              zfactor_values=ds['b_bnds'][:],
                              units=ds['b_bnds'].units)
    else:
        cmor_z = cmor.axis('alternate_hybrid_sigma',
                           coord_vals=lev[:],
                           units=lev_units,
                           cell_bounds=ds[vert_dim + '_bnds'])
        ierr_ap = cmor.zfactor(zaxis_id=cmor_z,
                               zfactor_name='ap',
                               axis_ids=[cmor_z, ],
                               zfactor_values=ds['ap'][:],
                               zfactor_bounds=ds['ap_bnds'][:],
                               units=ds['ap'].units)
        ierr_b = cmor.zfactor(zaxis_id=cmor_z,
                              zfactor_name='b',
                              axis_ids=[cmor_z, ],
                              zfactor_values=ds['b'][:],
                              zfactor_bounds=ds['b_bnds'][:],
                              units=ds['b'].units)

    fre_logger.info('ierr_ap after calling cmor_zfactor: %s\n', ierr_ap)
    fre_logger.info('ierr_b after calling cmor_zfactor: %s', ierr_b)
    return cmor_z


def _define_ps_zfactor(axes: _CmorAxes) -> int:
    """
    Define the surface-pressure zfactor of a hybrid-sigma axis, on the time and horizontal axes.

    :param axes: CMOR axis ids, the vertical one defined.
    :type axes: _CmorAxes
    :return: The surface-pressure zfactor id.
    :rtype: int
    """
    axis_ids = []
    # might there need to be a conditional check for tripolar ocean data here as well? TODO
    for name, axis in (('cmor_time', axes.time), ('cmor_y', axes.y), ('cmor_x', axes.x)):
        if axis is not None:
            fre_logger.info('appending %s to axis_ids list...', name)
            axis_ids.append(axis)
            fre_logger.info('axis_ids now = %s', axis_ids)

    return cmor.zfactor(zaxis_id=axes.z,
                        zfactor_name='ps',
                        axis_ids=axis_ids,
                        units='Pa')


def _define_vertical_axis(axes: _CmorAxes, src: _InputVar, vertical: _VerticalCoords, target: _Target,
                          ps_companion: tuple) -> Optional[tuple]:
    """
    Define CMOR's vertical axis, if any, into ``axes``; for hybrid-sigma data, also its zfactors.

    :param axes: CMOR axis ids, the time and horizontal ones defined.
    :type axes: _CmorAxes
    :param src: The input variable.
    :type src: _InputVar
    :param vertical: The input's vertical coordinates.
    :type vertical: _VerticalCoords
    :param target: The variable being CMORized.
    :type target: _Target
    :param ps_companion: ``(ps_file, ps_var, ps_searched)``, see ``_read_surface_pressure``.
    :type ps_companion: tuple
    :return: For hybrid-sigma data, the surface-pressure zfactor id and data to write; otherwise None.
    :rtype: tuple or None
    """
    if vertical.lev is None:
        return None
    fre_logger.info('assigning cmor_z')

    vert_dim = vertical.vert_dim
    ps_write = None
    if vert_dim.lower() in NON_HYBRID_SIGMA_COORDS:
        fre_logger.info('vert_dim is NON_HYBRID_SIGMA_COORDS')
        axes.z = _define_level_axis(vertical, target.mip_era)
    elif vert_dim.lower() in DEPTH_COORDS:
        fre_logger.info('vert_dim is DEPTH_COORDS')
        axes.z = _define_depth_axis(vertical)
    elif vert_dim in ALT_HYBRID_SIGMA_COORDS:
        fre_logger.info('vert_dim is ALT_HYBRID_SIGMA_COORDS')
        ps = _read_surface_pressure(src, target.local_var, *ps_companion)
        axes.z = _define_hybrid_sigma_axis(src.ds, vertical)
        ps_write = (_define_ps_zfactor(axes), ps)

    fre_logger.info('DONE assigning cmor_z')
    return ps_write


def _set_cmip7_cell_measures(cmor_var: int, target: _Target, region: Optional[str]) -> None:
    """
    Set a CMIP7 variable's ``cell_measures`` from the tables' ``CMIP7_cell_measures.json``.

    :param cmor_var: The CMOR variable id.
    :type cmor_var: int
    :param target: The variable being CMORized.
    :type target: _Target
    :param region: The dataset's region, if any.
    :type region: str, optional
    """
    fre_logger.info('NOW trying to add the cell_measures field from CMIP7_cell_measures.json')
    with open(f'{Path(target.json_table_config).parent}/CMIP7_cell_measures.json', 'r', encoding='utf-8') as handle:
        cell_measures = json.load(handle)['cell_measures']

        fre_logger.debug('setting cell_measures attribute for cmor variable: %s', cmor_var)
        cmor.set_variable_attribute(
            cmor_var,
            'cell_measures',
            'c',
            cell_measures.get(
                _cmip7_cell_measures_key(
                    target.mip_var_cfgs['Header']['table_id'],
                    target.target_var,
                    target.var_brand,
                    cmor.get_cur_dataset_attribute('frequency'),
                    region,
                ),
                '',
            ),
        )


def _define_variable(target: _Target, axes: List[int], *, units: Optional[str], missing_value: Any,
                     region: Optional[str]) -> int:
    """
    Define the CMOR variable; a CMIP7 one also gets its cell_measures and any long_name override.

    :param target: The variable being CMORized.
    :type target: _Target
    :param axes: The variable's CMOR axis ids, see ``_CmorAxes.for_variable``.
    :type axes: list of int
    :param units: Units dictated by an explicit CMIP7 brand; if None, the MIP table entry's.
    :type units: str, optional
    :param missing_value: The input variable's fill value.
    :param region: The dataset's region, if any.
    :type region: str, optional
    :return: The CMOR variable id.
    :rtype: int
    """
    variable_key = target.variable_key
    variable_entry = target.mip_var_cfgs['variable_entry'][variable_key]
    # read positive/units attribute and create cmor_var
    if units is None:
        units = variable_entry['units']
    fre_logger.info('units = %s', units)

    positive = variable_entry['positive']
    fre_logger.info('positive = %s', positive)

    if target.mip_era != 'CMIP7':
        fre_logger.info('cmor.variable call: for target_var = %s ', variable_key)
        cmor_var = cmor.variable(variable_key, units, axes,
                                 missing_value = missing_value,
                                 positive = positive)
        fre_logger.info('DONE cmor.variable call: for target_var = %s ', variable_key)
        return cmor_var

    fre_logger.info('cmor.variable call: for cmip7_target_var = %s ', variable_key)
    cmor_var = cmor.variable(variable_key, units, axes,
                             missing_value = missing_value,
                             positive = positive)
    fre_logger.info('DONE cmor.variable call: for cmip7_target_var = %s ', variable_key)

    _set_cmip7_cell_measures(cmor_var, target, region)
    _set_cmip7_seaice_long_name_override(
        cmor_var,
        target.mip_var_cfgs['Header']['table_id'],
        target.target_var,
        target.var_brand,
        cmor.get_cur_dataset_attribute('frequency'),
        region,
        target.json_table_config,
    )
    return cmor_var


def _write_and_close(src: _InputVar, cmor_var: int, ps_write: Optional[tuple],
                     ntimes_passed: Optional[int], cmor_logfile: str) -> str:
    """
    Write the variable's data, and any surface pressure, close the output and tear CMOR down.

    :param src: The input variable; its dataset is closed.
    :type src: _InputVar
    :param cmor_var: The CMOR variable id.
    :type cmor_var: int
    :param ps_write: For hybrid-sigma data, the surface-pressure zfactor id and data, see
                     ``_define_vertical_axis``; otherwise None.
    :type ps_write: tuple, optional
    :param ntimes_passed: Number of time points, or None for time-invariant data.
    :type ntimes_passed: int, optional
    :param cmor_logfile: Path of CMOR's logfile, printed and moved next to the output.
    :type cmor_logfile: str
    :return: Absolute path to the output file written by cmor.close.
    :rtype: str
    """
    fre_logger.info('cmor.write call: for var data into cmor_var')
    cmor.write(cmor_var, src.var)
    fre_logger.info('DONE cmor.write call: for var data into cmor_var')
    if ps_write is not None:
        ips, ps = ps_write
        fre_logger.info('cmor.write call: for interp-pressure data (ips)')
        cmor.write(ips, ps, store_with=cmor_var, ntimes_passed=ntimes_passed)
        fre_logger.info('DONE cmor.write call: for interp-pressure data (ips)')

    fre_logger.info('cmor.close call: for cmor_var')
    filename = cmor.close(cmor_var, file_name=True, preserve=False)
    fre_logger.info('DONE cmor.close call: for cmor_var')
    filename = str( Path(filename).resolve() )
    fre_logger.info('returned by cmor.close: filename = %s', filename)
    fre_logger.info('closing netcdf4 dataset... ds')
    src.ds.close()
    fre_logger.info('tearing-down the cmor module instance')
    cmor.close()
    fre_logger.info('cmor module instance torn down. logging the output')
    _pprint_cmor_logfile(cmor_logfile, filename)
    return filename


def rewrite_netcdf_file_var( mip_var_cfgs: dict = None,
                             local_var: str = None,
                             netcdf_file: str = None,
                             target_var: str = None,
                             json_exp_config: str = None,
                             json_table_config: str = None,
                             prev_path: Optional[str] = None,
                             ps_file: Optional[str] = None,
                             ps_var: str = 'ps',
                             ps_searched: Optional[List[str]] = None,
                             exp_overrides: Optional[Dict[str, str]] = None,
                             cmor_logfile: Optional[str] = None,
                             ocean_statics_file: Optional[str] = None,
                             ocean_statics_dir: Optional[str] = None,
                             brand: Optional[str] = None ) -> str:
    """
    Rewrite the input NetCDF file for a target variable in a CMIP-compliant manner and write output using CMOR.

    :param mip_var_cfgs: Variable table, as loaded from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param local_var: Modeler's variable name, used for finding files and reading data from them.
    :type local_var: str
    :param netcdf_file: Path to the input NetCDF file to be CMORized.
    :type netcdf_file: str
    :param target_var: MIP table variable name for metadata lookups.
    :type target_var: str
    :param brand: Explicit CMIP7 brand instead of automatic disambiguation.
    :type brand: str, optional
    :param json_exp_config: Path to experiment configuration JSON file (for dataset metadata).
    :type json_exp_config: str
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param prev_path: Path to previous file (used for finding statics file for tripolar grids).
    :type prev_path: str, optional
    :param ps_file: Path to the surface-pressure file for hybrid-sigma data, see ``find_ps_companion``.
                    If None, the ``.ps.nc`` file next to ``netcdf_file`` is used when present.
    :type ps_file: str, optional
    :param ps_var: Name of the surface-pressure variable inside ``ps_file``.
    :type ps_var: str
    :param ps_searched: Places already searched for ``ps_file``, reported if it is required but missing.
    :type ps_searched: list of str, optional
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's, e.g. the
                          cmor yaml's gridding, calendar and (CMIP7) frequency. See ``cmor_run_subtool``.
    :type exp_overrides: dict, optional
    :param ocean_statics_file: Tripolar ocean statics source; see ``load_tripolar_grid``.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics.
    :type ocean_statics_dir: str, optional
    :raises ValueError: If unsupported vertical dimensions or inconsistent grid dimensions are found.
    :raises FileNotFoundError: If required statics file for tripolar ocean grid is missing, or if
                               hybrid-sigma data has no surface-pressure file.
    :raises Exception: For other errors in the metadata, file IO, or CMOR calls.
    :return: Absolute path to the output file written by cmor.close.
    :rtype: str

    .. note:: This function performs extensive setup of axes and metadata, and conditionally handles tripolar
              ocean grids.
    """
    fre_logger.info('input data:')
    fre_logger.info('     local_var = %s (modeler variable name, in filename and file)', local_var)
    fre_logger.info('    target_var = %s (MIP table variable name)', target_var)

    exp_cfg_mip_era = get_json_file_data(json_exp_config)['mip_era'].upper()
    if brand is not None and exp_cfg_mip_era != 'CMIP7':
        raise ValueError('a brand override is only supported for CMIP7')

    src = _open_input(netcdf_file, local_var, target_var, mip_var_cfgs)
    var_brand, units = _resolve_var_brand(src, local_var=local_var, target_var=target_var,
                                          mip_var_cfgs=mip_var_cfgs, mip_era=exp_cfg_mip_era, brand=brand)
    target = _Target(local_var, target_var, var_brand, exp_cfg_mip_era, mip_var_cfgs,
                     json_table_config, json_exp_config)

    # read what coordinate(s) we're going to be expecting for the variable according to the mip table
    expected_mip_coord_dims = _expected_mip_coord_dims(target)
    horizontal = _read_horizontal_coords(src.ds)
    time = _read_time_coords(src.ds, target, exp_overrides)
    vertical = _read_vertical_coords(src, local_var, expected_mip_coord_dims)

    if all([src.uses_ocean_grid, horizontal.lat is None, horizontal.lon is None]):
        horizontal.use_tripolar_grid(load_tripolar_grid(ds=src.ds, netcdf_file=netcdf_file, prev_path=prev_path,
                                                        local_var=local_var,
                                                        ocean_statics_file=ocean_statics_file,
                                                        ocean_statics_dir=ocean_statics_dir))

    cmor_logfile = cmor_logfile or _cmor_logfile_for_attempt(netcdf_file)
    loaded_cmor_table_cfg, region = _setup_cmor_dataset(target, exp_overrides=exp_overrides,
                                                        has_time=time.has_time, cmor_logfile=cmor_logfile)

    axes = _CmorAxes()
    _define_horizontal_axes(axes, horizontal, target, loaded_cmor_table_cfg)
    axes.time = _define_time_axis(time)
    ps_write = _define_vertical_axis(axes, src, vertical, target, (ps_file, ps_var, ps_searched))
    if src.wavelength_axis is not None:
        wavelength_dim, wavelength_value = src.wavelength_axis
        axes.wavelength = cmor.axis(wavelength_dim, coord_vals=[wavelength_value], units='nm')

    cmor_var = _define_variable(target, axes.for_variable(horizontal.tripolar is not None),
                                units=units, missing_value=src.missing_val, region=region)
    filename = _write_and_close(src, cmor_var, ps_write, time.ntimes, cmor_logfile)

    fre_logger.info('-------------------------- END rewrite_netcdf_file_var call -----\n\n')
    return filename


@dataclass(frozen=True)
class _InputStaging:
    """How a variable's input files are copied for CMOR: reduced, and with any surface-pressure companion."""
    local_var: str
    reduce: Optional[str]
    ps_lookup: Optional[tuple]

    def stage(self, input_file: str, input_dir: str, work_name: str) -> tuple:
        """
        Copy an input file, and its surface-pressure companion if any, into ``input_dir`` and reduce the copy.

        :param input_file: Path to the input file.
        :type input_file: str
        :param input_dir: Disposable directory for the copies.
        :type input_dir: str
        :param work_name: File name of the input file's copy.
        :type work_name: str
        :return: ``(nc_file_work, nc_ps_file_work, ps_var, ps_searched)``; see ``rewrite_netcdf_file_var``
                 for the latter three.
        :rtype: tuple
        """
        nc_file_work = f'{input_dir}/{work_name}'

        fre_logger.info('nc_file_work = %s', nc_file_work)
        shutil.copy(input_file, nc_file_work)
        apply_reduce(nc_file_work, self.local_var, self.reduce)

        # if a ps file is found, we'll copy it to the work directory too. time-invariant fields
        # have no surface-pressure companion
        nc_ps_file, ps_var, ps_searched = (None, 'ps', None) if self.ps_lookup is None else \
            find_ps_companion(input_file, self.local_var, *self.ps_lookup)
        nc_ps_file_work = None
        if nc_ps_file is not None and Path(nc_ps_file).resolve() != Path(input_file).resolve():
            nc_ps_file_work = f'{input_dir}/{Path(nc_ps_file).name}'
            fre_logger.info('nc_ps_file_work = %s', nc_ps_file_work)
            shutil.copy(nc_ps_file, nc_ps_file_work)
        return nc_file_work, nc_ps_file_work, ps_var, ps_searched


def _relocate_output(local_file_name: str) -> None:
    """
    Move a file CMOR wrote under ``CMOR_tmp/``, and its ``.log`` sidecar if any, to its final directory.

    :param local_file_name: Path of the file returned by ``rewrite_netcdf_file_var``.
    :type local_file_name: str
    """
    fre_logger.info('local_file_name = %s', local_file_name)
    filename = local_file_name.replace('/CMOR_tmp/','/')
    fre_logger.info('filename = %s', filename)

    # the final output file directory will be...
    filedir = Path(filename).parent
    fre_logger.info('FINAL OUTPUT FILE DIR WILL BE filedir = %s', filedir)
    os.makedirs(filedir, exist_ok=True)

    if Path(local_file_name).resolve() == Path(filename).resolve():
        # cmor.close(), with create_subdirectories enabled, sometimes writes the output file
        # directly to its final DRS location (no /CMOR_tmp/ in the returned path) rather than
        # into the tmp_dir this function expects to relocate from. When that happens the file
        # is already where it needs to be, and 'mv'-ing it onto itself would just fail.
        fre_logger.info('cmor already wrote the final output file directly to %s; nothing to move',
                        filename)
        return

    fre_logger.info('moving files...\n%s -> %s', local_file_name, filedir)
    shutil.move(local_file_name, filedir / Path(local_file_name).name)

    try:
        local_log_name = Path(local_file_name).with_suffix('.log')
        if local_log_name.exists():
            shutil.move(local_log_name, filedir / local_log_name.name)
    except OSError as exc:
        fre_logger.warning(
            'could not move cmor_logfile next to cmorized file, but moving on. '
            'exception was:\nexc = %s',
            exc,
        )


def _cmorize_one_file(input_file: str, work_name: str, tmp_dir: str, staging: _InputStaging,
                      rewrite: Callable[..., str]) -> None:
    """
    CMORize one input file from a disposable copy, inside ``tmp_dir``, and relocate the output.

    :param input_file: Absolute path to the input file.
    :type input_file: str
    :param work_name: File name of the input file's copy.
    :type work_name: str
    :param tmp_dir: CMOR's working directory, with a trailing slash; see ``create_tmp_dir``.
    :type tmp_dir: str
    :param staging: How the input file is copied, see ``_InputStaging``.
    :type staging: _InputStaging
    :param rewrite: Calls ``rewrite_netcdf_file_var`` on the copy, given the per-file keyword arguments.
    :type rewrite: callable
    :raises RuntimeError: If ``rewrite_netcdf_file_var`` fails.
    """
    # Isolate disposable inputs (including injected statics) from outputs and diagnostics.
    with TemporaryDirectory(prefix='inputs-', dir=tmp_dir) as input_dir:
        nc_file_work, nc_ps_file_work, ps_var, ps_searched = staging.stage(input_file, input_dir, work_name)

        # Keep diagnostics outside the disposable input directory, including on failure.
        cmor_logfile = _cmor_logfile_for_attempt(f'{tmp_dir}{Path(nc_file_work).name}')
        # CMOR resolves a relative experiment outpath against the working directory in every era.
        fre_logger.debug('CMOR working directory: %s', tmp_dir)
        with chdir(tmp_dir):
            fre_logger.info('calling rewrite_netcdf_file_var')
            try:
                local_file_name = rewrite(nc_file_work,
                                          prev_path=input_file,
                                          ps_file=nc_ps_file_work,
                                          ps_var=ps_var,
                                          ps_searched=ps_searched,
                                          cmor_logfile=cmor_logfile)
            except Exception as exc:
                if Path(cmor_logfile).exists():
                    fre_logger.info('CMOR logfile for this attempt: %s', cmor_logfile)
                    _pprint_cmor_logfile(cmor_logfile, None)
                raise RuntimeError(
                    'problem with rewrite_netcdf_file_var. '
                    f'exc={exc}') from exc

        _relocate_output(local_file_name)


def cmorize_target_var_files(indir: str = None,
                             target_var: str = None,
                             local_var: str = None,
                             iso_datetime_range_arr: List[str] = None,
                             name_of_set: str = None,
                             json_exp_config: str = None,
                             outdir: str = None,
                             mip_var_cfgs: Dict[str, Any] = None,
                             json_table_config: str = None,
                             run_one_mode: bool = False,
                             ps_source: Optional[Dict[str, str]] = None,
                             ps_fallback: Optional[Dict[str, str]] = None,
                             existing_outputs: Optional[List[Path]] = None,
                             reduce: Optional[str] = None,
                             static_file: Optional[str] = None,
                             exp_overrides: Optional[Dict[str, str]] = None,
                             ocean_statics_file: Optional[str] = None,
                             ocean_statics_dir: Optional[str] = None,
                             brand: Optional[str] = None):
    """
    CMORize a target variable across all NetCDF files in a directory.

    :param indir: Path to the directory containing NetCDF files to process.
    :type indir: str
    :param target_var: MIP table variable name for metadata lookups.
    :type target_var: str
    :param brand: Explicit CMIP7 brand for this target variable.
    :type brand: str, optional
    :param local_var: Modeler's variable name, used for file-targeting and reading data from files.
    :type local_var: str
    :param iso_datetime_range_arr: List of ISO datetime strings, each identifying a specific file.
    :type iso_datetime_range_arr: list of str
    :param name_of_set: Post-processing component or label for the targeted files.
    :type name_of_set: str
    :param json_exp_config: Path to experiment configuration JSON file.
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param mip_var_cfgs: Variable table from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param run_one_mode: If True, processes only one file and exits.
    :type run_one_mode: bool, optional
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable,
                      searched before the companion ``.ps.nc`` file. See ``find_ps_companion``.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``,
                        searched after the companion ``.ps.nc`` file.
    :type ps_fallback: dict, optional
    :param existing_outputs: If given (see ``index_existing_outputs``), input files whose output
                             is already among these are skipped rather than CMORized again.
    :type existing_outputs: list of Path, optional
    :param reduce: Optional reduce method from the variable list (see ``cmor_reduce``), applied to
                   each input file's working copy before CMORization, e.g. ``'zonal_mean'``.
    :type reduce: str, optional
    :param static_file: A FRE static file to read ``local_var`` from, instead of per-variable time-series
                        files in ``indir``. ``iso_datetime_range_arr`` is then ``[STATIC_ISO_DATETIME]``.
    :type static_file: str, optional
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's, see
                          ``rewrite_netcdf_file_var``.
    :type exp_overrides: dict, optional
    :param ocean_statics_file: Tripolar ocean statics source; see ``load_tripolar_grid``.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics.
    :type ocean_statics_dir: str, optional
    :raises ValueError: See function body for details.
    :raises OSError: See function body for details.
    :raises Exception: See function body for details.
    :return: None
    :rtype: None

    .. note:: Copies files to a temporary directory, runs CMORization, moves results to output, cleans up temp files.
    """

    fre_logger.info('local_var = %s to be used for file-targeting and reading data.\n'
                    'target_var = %s to be used for MIP table lookups.\n'
                    'outdir = %s', local_var, target_var, outdir)

    # determine a tmp dir for working on files.
    tmp_dir = create_tmp_dir(outdir, json_exp_config) + '/'
    fre_logger.info('will use tmp_dir=%s', tmp_dir)

    mip_era = get_json_file_data(json_exp_config)['mip_era'].upper() if existing_outputs is not None else None
    skipped_files = []
    found_input = False

    staging = _InputStaging(local_var, reduce, None if static_file is not None else (ps_source, ps_fallback))

    def rewrite(nc_file_work: str, **file_kwargs) -> str:
        return rewrite_netcdf_file_var(mip_var_cfgs,
                                       local_var,
                                       nc_file_work,
                                       target_var,
                                       json_exp_config,
                                       json_table_config,
                                       **file_kwargs,
                                       exp_overrides=exp_overrides,
                                       ocean_statics_file=ocean_statics_file,
                                       ocean_statics_dir=ocean_statics_dir,
                                       brand=brand )

    # loop over sets of dates, each one pointing to a file
    for iso_datetime in iso_datetime_range_arr:
        # every time-invariant variable of the component lives in the one static file
        input_file = static_file if static_file is not None else \
            f'{indir}/{name_of_set}.{iso_datetime}.{local_var}.nc'

        fre_logger.info('input file = %s', input_file)
        if not Path(input_file).exists():
            fre_logger.warning('input file not found, omitting: %s', input_file)
            continue
        found_input = True
        if static_file is not None:
            with nc.Dataset(static_file, 'r') as static_ds:
                if local_var not in static_ds.variables:
                    raise ValueError(f'{local_var} not found in static file {static_file}')

        if not Path(input_file).is_absolute():
            input_file = str(Path(input_file).resolve())

        if existing_outputs is not None:
            prefix = expected_output_prefix(input_file, local_var, target_var,
                                            mip_var_cfgs, json_table_config, mip_era, reduce, brand)
            existing_output = find_existing_output(prefix, iso_datetime, existing_outputs)
            if existing_output is not None:
                fre_logger.info('output already exists, skipping input file %s: %s',
                                input_file, existing_output)
                skipped_files.append(input_file)
                continue

        _cmorize_one_file(input_file, f'{name_of_set}.{iso_datetime}.{local_var}.nc', tmp_dir,
                          staging, rewrite)

        if run_one_mode:
            fre_logger.warning('run_one_mode is True!!!!')
            fre_logger.warning('done processing one file!!!')
            break

    if brand is not None and not found_input:
        raise ValueError(f'no input files for {local_var!r} with brand {brand!r} in the requested range')

    if skipped_files:
        fre_logger.warning('%s: skipped %d of %d input file(s) whose output already exists',
                           local_var, len(skipped_files), len(iso_datetime_range_arr))


def cmorize_all_variables_in_dir(vars_to_run: Dict[str, Any],
                                 indir: str,
                                 iso_datetime_range_arr: List[str],
                                 name_of_set: str,
                                 json_exp_config: str,
                                 outdir: str,
                                 mip_var_cfgs: Dict[str, Any],
                                 json_table_config: str,
                                 run_one_mode: bool,
                                 ps_source: Optional[Dict[str, str]] = None,
                                 ps_fallback: Optional[Dict[str, str]] = None,
                                 existing_outputs: Optional[List[Path]] = None,
                                 var_reduce: Optional[Dict[str, str]] = None,
                                 static_file: Optional[str] = None,
                                 exp_overrides: Optional[Dict[str, str]] = None,
                                 ocean_statics_file: Optional[str] = None,
                                 ocean_statics_dir: Optional[str] = None,
                                 var_brands: Optional[Dict[str, str]] = None) -> int:
    """
    CMORize all variables in a directory according to a variable mapping.

    :param vars_to_run: Mapping of modeler variable names to MIP table variable names.
    :type vars_to_run: dict
    :param var_brands: Explicit CMIP7 brands keyed by modeler variable name.
    :type var_brands: dict, optional
    :param indir: Directory containing NetCDF files to process.
    :type indir: str
    :param iso_datetime_range_arr: List of ISO datetime strings to identify files.
    :type iso_datetime_range_arr: list of str
    :param name_of_set: Post-processing component or set label.
    :type name_of_set: str
    :param json_exp_config: Path to experiment configuration JSON file.
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param mip_var_cfgs: Variable table from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param run_one_mode: If True, process only one file per variable.
    :type run_one_mode: bool
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``.
    :type ps_fallback: dict, optional
    :param existing_outputs: Existing output files to skip inputs for, see ``cmorize_target_var_files``.
    :type existing_outputs: list of Path, optional
    :param var_reduce: Reduce method per modeler variable name, from the variable list's object values.
    :type var_reduce: dict, optional
    :param static_file: A FRE static file to read every variable from, see ``cmorize_target_var_files``.
    :type static_file: str, optional
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's, see
                          ``rewrite_netcdf_file_var``.
    :type exp_overrides: dict, optional
    :param ocean_statics_file: Tripolar ocean statics source; see ``load_tripolar_grid``.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics.
    :type ocean_statics_dir: str, optional
    :return: 0 if last file processed was successful, 1 if last file processed failed, -1 if no files were processed.
    :rtype: int
    :raises ValueError: If an explicitly branded variable could not be processed.

    .. note:: Errors for individual variables are logged and processing continues (except for run_one_mode).
    """

    # loop over modeler-variable:mip-variable pairs in vars_to_run
    return_status = -1
    omissions = []
    branded_failures = []
    for local_var in vars_to_run:
        # if the target-variable is 'good', get the name of the data inside the netcdf file.
        target_var = vars_to_run[local_var]  # often equiv to local_var but not necessarily.
        brand = (var_brands or {}).get(local_var)
        if local_var != target_var:
            fre_logger.info('local_var == %s != %s == target_var\n'
                            'modeler variable name differs from MIP table variable name.\n'
                            'i am expecting %s in both the filename and the file, and will map it\n'
                            'to MIP table variable %s', local_var, target_var, local_var, target_var)

        fre_logger.info('........beginning CMORization for %s/%s..........', local_var, target_var)
        try:
            cmorize_target_var_files(indir, target_var, local_var, iso_datetime_range_arr,
                                     name_of_set, json_exp_config, outdir,
                                     mip_var_cfgs, json_table_config, run_one_mode,
                                     ps_source=ps_source, ps_fallback=ps_fallback,
                                     existing_outputs=existing_outputs,
                                     reduce=(var_reduce or {}).get(local_var),
                                     static_file=static_file, exp_overrides=exp_overrides,
                                     ocean_statics_file=ocean_statics_file,
                                     ocean_statics_dir=ocean_statics_dir, brand=brand)
            return_status = 0
        except Exception as exc:
            return_status = 1
            if brand is not None:
                branded_failures.append(f'{local_var!r} with brand {brand!r}: {exc}')
            fre_logger.exception('!!!EXCEPTION CAUGHT!!!')
            fre_logger.warning('this message came from within cmorize_target_var_files')
            fre_logger.warning('COULD NOT PROCESS: %s/%s...moving on', local_var, target_var)
            expected_files = [static_file] if static_file is not None else [
                f'{indir}/{name_of_set}.{dt}.{local_var}.nc'
                for dt in iso_datetime_range_arr
            ]
            omissions.append(
                {'local_var': local_var, 'target_var': target_var,
                 'exception': str(exc), 'files': expected_files}
            )

        if run_one_mode:
            fre_logger.warning('run_one_mode is True. breaking vars_to_run loop')
            break

    if len(omissions) > 0:
        fre_logger.warning('--- OMISSION LOG: %s %s could not be processed ---',
                         len(omissions), 'variable' if len(omissions) == 1 else 'variables')
        for entry in omissions:
            fre_logger.warning('  OMITTED local_var=%s / target_var=%s, reason: %s',
                               entry['local_var'], entry['target_var'], entry['exception'])
            for fpath in entry['files']:
                fre_logger.warning('    file: %s', fpath)
        fre_logger.warning('--- END OMISSION LOG ---')

    if branded_failures:
        raise ValueError(f'could not CMORize {"; ".join(branded_failures)}')
    return return_status


def cmor_run_subtool(indir: str = None,
                     json_var_list: str = None,
                     json_table_config: str = None,
                     json_exp_config: str = None,
                     outdir: str = None,
                     run_one_mode: Optional[bool] = False,
                     opt_var_name: Optional[str] = None,
                     grid: Optional[str] = None,
                     grid_label: Optional[str] = None,
                     nom_res: Optional[str] = None,
                     start: Optional[str] = None,
                     stop: Optional[str] = None,
                     calendar_type: Optional[str] = None,
                     ps_source: Optional[Dict[str, str]] = None,
                     ps_fallback: Optional[Dict[str, str]] = None,
                     skip_existing: bool = False,
                     freq: Optional[str] = None,
                     ocean_statics_file: Optional[str] = None,
                     ocean_statics_dir: Optional[str] = None,
                     brand: Optional[str] = None) -> int:
    """
    Main entry point for CMORization workflow, steering all routines in this file.

    :param indir: Directory containing NetCDF files to process. Or a FRE static file,
                  ``<component>.static.nc``, whose time-invariant variables are then CMORized without
                  a time axis; ``start``/``stop`` do not apply to it.
    :type indir: str
    :param json_var_list: Path to JSON file with variable mapping (modeler names to MIP table names).
                          Optional when ``opt_var_name`` is provided; without a mapping, that name is
                          used as both the input and MIP variable name.
    :type json_var_list: str, optional
    :param json_table_config: Path to MIP table JSON file (per-variable metadata).
    :type json_table_config: str
    :param json_exp_config: Path to experiment configuration JSON file (for header metadata).
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param run_one_mode: If True, process only one file per variable.
    :type run_one_mode: bool, optional
    :param opt_var_name: If a variable list is provided, select this local variable from it and
                         preserve its MIP mapping. Without a variable list, use this name as both
                         the input and MIP variable. A CMIP7 ``_brand`` suffix selects that brand.
    :type opt_var_name: str, optional
    :param brand: Explicit CMIP7 brand for ``opt_var_name``'s MIP target. The input must match
                  the entry's dimensions and metadata, but may omit the area mask in ``cell_methods``.
    :type brand: str, optional
    :param grid: Grid description (if gridding is specified).
    :type grid: str, optional
    :param grid_label: Grid label (must match controlled vocabulary if provided).
    :type grid_label: str, optional
    :param nom_res: Nominal resolution for grid (must match controlled vocabulary if provided).
    :type nom_res: str, optional
    :param start: Start year (YYYY) for files to process.
    :type start: str, optional
    :param stop: Stop year (YYYY) for files to process.
    :type stop: str, optional
    :param calendar_type: CF-compliant calendar type.
    :type calendar_type: str, optional
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable,
                      used as the surface-pressure companion for hybrid-sigma variables. If None and
                      ``json_var_list`` maps a local variable to the table's ps, that one is used.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``,
                        searched after the companion ``.ps.nc`` file.
    :type ps_fallback: dict, optional
    :param skip_existing: If True, skip input files whose CMOR output already exists under ``outdir``,
                          and only CMORize the missing ones.
    :type skip_existing: bool
    :param freq: FRE-bronx frequency of the input data, e.g. 'monthly'. For CMIP7 it sets the dataset's
                 ``frequency``, see ``rewrite_netcdf_file_var``. If None, the exp config's is used.
    :type freq: str, optional
    :param ocean_statics_file: Tripolar ocean statics source; otherwise use the default gold file.
        Only used when native tripolar coordinates need to be supplied.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics; defaults to ``/net2/<user>``.
    :type ocean_statics_dir: str, optional
    :raises ValueError: If required parameters are missing or inconsistent or an explicitly
                       branded variable cannot be processed.
    :raises FileNotFoundError: If required files do not exist.
    :return: 0 if successful.
    :rtype: int

    .. note:: grid, grid_label, nom_res, calendar_type and (CMIP7) freq are set on CMOR's dataset for
              each variable, over the experiment config's. The experiment config file is not modified.
    .. note:: Loads variable mapping and MIP table, filters variables, and orchestrates file processing.
    """
    # CHECK req'd inputs
    check_required_inputs(indir, json_table_config, json_exp_config, outdir)
    check_var_selection(json_var_list, opt_var_name, brand)

    # Resolve before entering CMOR_tmp; these settings do not affect regular lat/lon grids.
    ocean_statics_file = resolved_path(ocean_statics_file)
    ocean_statics_dir = resolved_path(ocean_statics_dir)

    json_exp_config, exp_cfg_mip_era = load_exp_mip_era(json_exp_config, brand)

    # the run's gridding, calendar and frequency are set on CMOR's dataset for each variable, over the
    # exp config's, rather than written into the exp config file, which other runs may be reading.
    # CMIP7 tables carry no frequency, so it comes from freq; CMIP6 tables carry their own.
    exp_overrides = exp_config_overrides(grid_label, grid, nom_res, calendar_type)
    if exp_cfg_mip_era == 'CMIP7' and freq is not None:
        exp_overrides['frequency'] = conv_bronx_to_cmip7_freq(freq)
    fre_logger.info('overriding the exp config with %s', exp_overrides)
    warn_overridden_exp_config(get_json_file_data(json_exp_config), exp_overrides, json_exp_config)

    # open CMOR table config file - need it here for checking the TABLE's variable list
    json_table_config, mip_var_cfgs = load_mip_table(json_table_config, exp_cfg_mip_era)

    # CHECK the exp config against the CV before any CMORization work happens, with the overrides
    # above applied so it sees what CMOR will actually see -- the cmor yaml's gridding block can
    # blank out fields the user filled in.
    check_exp_config_required_attributes(json_exp_config, json_table_config, exp_overrides)
    mip_var_list, known_brands = table_variables(mip_var_cfgs, exp_cfg_mip_era)
    mip_var_by_lower = {mip_var.lower(): mip_var for mip_var in mip_var_list}
    var_list = load_var_list(json_var_list, mip_var_by_lower.keys(), known_brands)

    # CHECK that the user's input variables make sense against those in the targeted table
    # if the check(s) pass, the final list of variables to run is stored in vars_to_run
    if opt_var_name:
        vars_to_run, var_brands = select_opt_var(opt_var_name, brand, var_list, mip_var_by_lower, known_brands)
    else:
        vars_to_run, var_brands = select_listed_vars(var_list, mip_var_list)
    check_vars_to_run(vars_to_run, var_brands, var_list.reduce, mip_var_cfgs=mip_var_cfgs,
                       exp_cfg_mip_era=exp_cfg_mip_era, json_table_config=json_table_config)

    static_file, indir = resolve_static_input(indir, start, stop)
    if static_file is None:
        vars_to_run, ps_source = ps_first(vars_to_run, var_list, mip_var_cfgs, ps_source, indir)
    if ps_source is not None:
        fre_logger.info('using table-mapped ps variable %s in %s as the surface-pressure companion',
                        ps_source['local_var'], ps_source['indir'])

    fre_logger.info('runnable variable list formed, it is vars_to_run=\n%s', vars_to_run)
    name_of_set, iso_datetime_range_arr = input_file_set(indir, static_file, start, stop)

    existing_outputs = None
    if skip_existing:
        existing_outputs = index_existing_outputs(outdir)
        fre_logger.info('skip_existing: found %d existing output file(s) under %s',
                        len(existing_outputs), outdir)

    # now we descend into more CPU-heavy work here
    return cmorize_all_variables_in_dir( vars_to_run,
                                         indir, iso_datetime_range_arr, name_of_set, json_exp_config,
                                         outdir, mip_var_cfgs, json_table_config, run_one_mode,
                                         ps_source=ps_source, ps_fallback=ps_fallback,
                                         existing_outputs=existing_outputs, var_reduce=var_list.reduce,
                                         static_file=static_file, exp_overrides=exp_overrides,
                                         ocean_statics_file=ocean_statics_file,
                                         ocean_statics_dir=ocean_statics_dir,
                                         var_brands=var_brands )
