"""
CMORizing one input file
========================

``rewrite_netcdf_file_var`` rewrites one input NetCDF file's variable with CMOR: it reads the input
coordinates, defines CMOR's dataset, axes and variable, writes the data and closes CMOR. The loops over
variables and files that call it live in ``cmor_mixer``.
"""


from dataclasses import dataclass
import json
import logging
from pathlib import Path
import uuid
from typing import Optional, List, Dict, Any

import cmor
import numpy as np
import netCDF4 as nc

from ._io import get_json_file_data
from .brands import variable_grid_label
from .mip_tables import resolve_mip_era_table_resource
from .netcdf_utils import create_lev_bnds
from .cmor_tripolar import load_tripolar_grid
from .cmor_constants import ( NON_HYBRID_SIGMA_COORDS, ALT_HYBRID_SIGMA_COORDS, DEPTH_COORDS, CMOR_NC_FILE_ACTION,
                              CMOR_VERBOSITY, CMOR_EXIT_CTL, CMOR_EXIT_CTL_BY_ERA, CMOR_MK_SUBDIRS, CMOR_LOG,
                              CMOR_LAT_AXIS_NAME, CMOR_LON_AXIS_NAME )

from .rewrite_inputs import ( HorizontalCoords, InputVar, Target, TimeCoords, VerticalCoords, mip_table_coord_dims,
                              open_input, read_horizontal_coords, read_surface_pressure, read_time_coords,
                              read_vertical_coords, resolve_var_brand )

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


def _setup_cmor_dataset(target: Target, *, exp_overrides: Optional[Dict[str, str]],
                        has_time: bool, cmor_logfile: str) -> tuple[Any, Optional[str]]:
    """
    Initialize CMOR, set up its dataset from the experiment config, and load and set the MIP table.

    :param target: The variable being CMORized.
    :type target: Target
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


def _define_horizontal_axes(axes: _CmorAxes, horizontal: HorizontalCoords, target: Target,
                            loaded_cmor_table_cfg: Any) -> None:
    """
    Define CMOR's y and x axes, and for a tripolar ocean grid the grid on them, into ``axes``.

    :param axes: CMOR axis ids, to fill in.
    :type axes: _CmorAxes
    :param horizontal: The input's horizontal coordinates.
    :type horizontal: HorizontalCoords
    :param target: The variable being CMORized.
    :type target: Target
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


def _define_time_axis(time: TimeCoords) -> Optional[int]:
    """
    Define CMOR's time axis, with bounds if CMOR accepts them, otherwise without.

    :param time: The input's time coordinates.
    :type time: TimeCoords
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


def _define_level_axis(vertical: VerticalCoords, mip_era: str) -> int:
    """
    Define CMOR's vertical axis for coordinates that are neither depth nor hybrid-sigma, e.g. pressure
    levels, heights or land-use types.

    :param vertical: The input's vertical coordinates.
    :type vertical: VerticalCoords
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


def _define_depth_axis(vertical: VerticalCoords) -> int:
    """
    Define CMOR's ocean depth axis, with bounds created from the levels.

    :param vertical: The input's vertical coordinates.
    :type vertical: VerticalCoords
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


def _define_hybrid_sigma_axis(ds: nc.Dataset, vertical: VerticalCoords) -> int:
    """
    Define CMOR's alternate hybrid-sigma axis, full or half levels, and its ``ap`` and ``b`` zfactors.

    :param ds: The input dataset, holding the ``ap``/``b`` coefficients and their bounds.
    :type ds: netCDF4.Dataset
    :param vertical: The input's vertical coordinates.
    :type vertical: VerticalCoords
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


def _define_vertical_axis(axes: _CmorAxes, src: InputVar, vertical: VerticalCoords, target: Target,
                          ps_companion: tuple) -> Optional[tuple]:
    """
    Define CMOR's vertical axis, if any, into ``axes``; for hybrid-sigma data, also its zfactors.

    :param axes: CMOR axis ids, the time and horizontal ones defined.
    :type axes: _CmorAxes
    :param src: The input variable.
    :type src: InputVar
    :param vertical: The input's vertical coordinates.
    :type vertical: VerticalCoords
    :param target: The variable being CMORized.
    :type target: Target
    :param ps_companion: ``(ps_file, ps_var, ps_searched)``, see ``read_surface_pressure``.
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
        ps = read_surface_pressure(src, target.local_var, *ps_companion)
        axes.z = _define_hybrid_sigma_axis(src.ds, vertical)
        ps_write = (_define_ps_zfactor(axes), ps)

    fre_logger.info('DONE assigning cmor_z')
    return ps_write


def _set_cmip7_cell_measures(cmor_var: int, target: Target, region: Optional[str]) -> None:
    """
    Set a CMIP7 variable's ``cell_measures`` from the tables' ``CMIP7_cell_measures.json``.

    :param cmor_var: The CMOR variable id.
    :type cmor_var: int
    :param target: The variable being CMORized.
    :type target: Target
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


def _define_variable(target: Target, axes: List[int], *, units: Optional[str], missing_value: Any,
                     region: Optional[str]) -> int:
    """
    Define the CMOR variable; a CMIP7 one also gets its cell_measures and any long_name override.

    :param target: The variable being CMORized.
    :type target: Target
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


def _write_and_close(src: InputVar, cmor_var: int, ps_write: Optional[tuple],
                     ntimes_passed: Optional[int], cmor_logfile: str) -> str:
    """
    Write the variable's data, and any surface pressure, close the output and tear CMOR down.

    :param src: The input variable; its dataset is closed.
    :type src: InputVar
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

    src = open_input(netcdf_file, local_var, target_var, mip_var_cfgs)
    var_brand, units = resolve_var_brand(src, local_var=local_var, target_var=target_var,
                                          mip_var_cfgs=mip_var_cfgs, mip_era=exp_cfg_mip_era, brand=brand)
    target = Target(local_var, target_var, var_brand, exp_cfg_mip_era, mip_var_cfgs,
                     json_table_config, json_exp_config)

    # read what coordinate(s) we're going to be expecting for the variable according to the mip table
    expected_mip_coord_dims = mip_table_coord_dims(target)
    horizontal = read_horizontal_coords(src.ds)
    time = read_time_coords(src.ds, target, exp_overrides)
    vertical = read_vertical_coords(src, local_var, expected_mip_coord_dims)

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
