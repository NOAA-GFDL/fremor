"""
Reading a ``rewrite_netcdf_file_var`` input
===========================================

What ``cmor_rewrite.rewrite_netcdf_file_var`` needs from its input NetCDF file before any CMOR call:
the variable and its brand, and its horizontal, time and vertical coordinates. Nothing here calls CMOR.
"""


from dataclasses import dataclass
import logging
from typing import Optional, List, Dict, Any

import netCDF4 as nc

from ._io import get_json_file_data
from .brands import ( is_time_point, resolve_cmip7_brand, scalar_wavelength_axis, validate_cmip7_brand )
from .calendars import calendars_are_equivalent, get_time_calendar_ds, normalize_calendar
from .netcdf_utils import ( check_dataset_for_ocean_grid, from_ds_get_this, get_vertical_dimension, scalar_z_coords )
from .ps_companion import find_ps_companion
from .cmor_constants import ACCEPTED_VERT_DIMS

fre_logger = logging.getLogger(__name__)


def has_time_dim(ds: nc.Dataset, local_var: str) -> bool:
    """Whether ``local_var`` varies in time, i.e. has a ``time*`` dimension. Fields from a FRE
    static file do not, and are CMORized without a time axis, into fixed (fx) MIP entries."""
    return any(dim.startswith('time') for dim in ds.variables[local_var].dimensions)


@dataclass
class InputVar:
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
class Target:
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
class HorizontalCoords:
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
class TimeCoords:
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
class VerticalCoords:
    """The input's vertical dimension name (0 if none), its levels, and their units."""
    vert_dim: Any
    lev: Any
    lev_units: str


def open_input(netcdf_file: str, local_var: str, target_var: str, mip_var_cfgs: dict) -> InputVar:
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
    :rtype: InputVar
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
    return InputVar(netcdf_file, ds, var, var_missing_val, scalar_coords, wavelength_axis, uses_ocean_grid)


def resolve_var_brand(src: InputVar, *, local_var: str, target_var: str, mip_var_cfgs: dict,
                       mip_era: str, brand: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """
    Resolve the CMIP7 brand of the input variable, or validate an explicit one.

    :param src: The input variable.
    :type src: InputVar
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


def mip_table_coord_dims(target: Target) -> Any:
    """
    The dimensions the MIP table expects of the target variable.

    :param target: The variable being CMORized.
    :type target: Target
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


def read_horizontal_coords(ds: nc.Dataset) -> HorizontalCoords:
    """
    Read lat/lon coordinates and bounds, each None if absent.

    :param ds: The input dataset.
    :type ds: netCDF4.Dataset
    :return: The coordinates and bounds.
    :rtype: HorizontalCoords
    """
    fre_logger.info('attempting to read coordinate, lat')
    lat = from_ds_get_this(from_ds=ds, var_name='lat')
    fre_logger.info('attempting to read coordinate BNDS, lat_bnds')
    lat_bnds = from_ds_get_this(from_ds=ds, var_name='lat_bnds')
    fre_logger.info('attempting to read coordinate, lon')
    lon = from_ds_get_this(from_ds=ds, var_name='lon')
    fre_logger.info('attempting to read coordinate BNDS, lon_bnds')
    lon_bnds = from_ds_get_this(from_ds=ds, var_name='lon_bnds')
    return HorizontalCoords(lat, lat_bnds, lon, lon_bnds)


def read_time_coords(ds: nc.Dataset, target: Target,
                      exp_overrides: Optional[Dict[str, str]]) -> TimeCoords:
    """
    Read the time coordinates, units and bounds, checking their calendar against the experiment's.

    :param ds: The input dataset.
    :type ds: netCDF4.Dataset
    :param target: The variable being CMORized.
    :type target: Target
    :param exp_overrides: Attributes set over the experiment config's, possibly its calendar.
    :type exp_overrides: dict, optional
    :raises ValueError: If the data's calendar does not match the experiment's.
    :return: The time coordinates; no coordinates for time-invariant data.
    :rtype: TimeCoords
    """
    local_var = target.local_var
    # time-invariant data (e.g. from a FRE static file) gets no time axis at all
    time = TimeCoords(has_time=has_time_dim(ds, local_var),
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


def read_vertical_coords(src: InputVar, local_var: str, expected_mip_coord_dims: Any) -> VerticalCoords:
    """
    Find the vertical dimension and its levels, or a scalar Z coordinate the MIP table expects as one.

    :param src: The input variable.
    :type src: InputVar
    :param local_var: Modeler's variable name.
    :type local_var: str
    :param expected_mip_coord_dims: The MIP table entry's dimensions, see ``expected_mip_coord_dims``.
    :type expected_mip_coord_dims: str or list or None
    :raises ValueError: If the vertical dimension is not supported.
    :return: The vertical dimension (0 if none), levels and units.
    :rtype: VerticalCoords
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
    return VerticalCoords(vert_dim, lev, lev_units)


def read_surface_pressure(src: InputVar, local_var: str, ps_file: Optional[str], ps_var: str,
                           ps_searched: Optional[List[str]]) -> Any:
    """
    Read the surface pressure for hybrid-sigma data, finding its file if not given.

    :param src: The input variable.
    :type src: InputVar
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
