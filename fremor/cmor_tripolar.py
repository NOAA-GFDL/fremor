"""
``fremor``: tripolar ocean grid helpers
=========================================

This module provides functions for setting up and processing tripolar ocean grids
in the CMORization workflow. It is used by ``cmor_mixer`` when ocean data is being
processed on a native MOM6 tripolar grid.

Functions
---------
- ``load_tripolar_grid(ds, netcdf_file, prev_path, local_var)``

Notes
-----
Processing tripolar data requires an ocean statics file that contains the geographic
lat/lon coordinates and their cell corner (vertex) equivalents. The function here
handles locating that statics file, reading its coordinates, and writing the necessary
grid coordinate variables into the working NetCDF dataset.
"""

import getpass
import logging
from pathlib import Path
import shutil
from typing import Optional

import netCDF4 as nc
import numpy as np

from .netcdf_utils import from_ds_get_this, print_data_minmax
from .statics import find_gold_ocean_statics_file, find_statics_file

fre_logger = logging.getLogger(__name__)


def _staggered_vertices(statics_ds: nc.Dataset, prefix: str,
                        x_name: str, y_name: str) -> np.ndarray:
    """Build dual-cell vertices from opposite stagger points on a global MOM grid."""
    suffix = {('xh', 'yq'): '_u', ('xq', 'yh'): '_v', ('xq', 'yq'): ''}[
        x_name, y_name]
    points = statics_ds.variables[prefix + suffix][:]
    if y_name == 'yq':
        # Clip southern boundary cells to the domain; cross the northern tripolar fold.
        south_suffix = '_c' if x_name == 'xh' else '_v'
        south = statics_ds.variables[prefix + south_suffix][0:1, :]
        north = points[-1:, ::-1]
        points = np.ma.concatenate((south, points, north), axis=0)
    if x_name == 'xq':
        # The q axis includes both ends of the cyclic seam.
        points = np.ma.concatenate((points[:, -1:], points, points[:, :1]), axis=1)
    return np.ma.stack((points[1:, 1:], points[1:, :-1],
                        points[:-1, :-1], points[:-1, 1:]), axis=-1)


def _staggered_axis(ds: nc.Dataset, statics_ds: nc.Dataset, name: str) -> tuple:
    """Match the data axis to statics, including FRE's omitted first q-point."""
    coords = ds.variables[name][:]
    static_coords = statics_ds.variables[name][:]
    starts = np.flatnonzero(np.isclose(static_coords, coords[0]))
    if starts.size == 0:
        raise ValueError(f'{name} coordinates do not match the ocean statics')
    start = int(starts[0])
    stop = start + len(coords)
    if stop > len(static_coords) or not np.allclose(static_coords[start:stop], coords):
        raise ValueError(f'{name} coordinates do not match the ocean statics')
    opposite = statics_ds.variables[name[0] + ('h' if name.endswith('q') else 'q')][:]
    if name == 'xq':
        opposite = np.ma.concatenate(([opposite[-1] - 360], opposite,
                                      [opposite[0] + 360]))
    elif name == 'yq':
        opposite = np.ma.concatenate(([static_coords[0]], opposite,
                                      [2 * static_coords[-1] - opposite[-1]]))
    bounds = np.ma.column_stack((opposite[:-1], opposite[1:]))[start:stop]
    return slice(start, stop), bounds + 300. if name.startswith('x') else bounds


def _load_staggered_grid(ds: nc.Dataset, statics_ds: nc.Dataset,
                         x_name: str, y_name: str) -> dict:
    """Load exact face/corner coordinates and their staggered dual-cell bounds."""
    for name in ('x', 'y'):
        if len(statics_ds.dimensions[name + 'q']) != len(statics_ds.dimensions[name + 'h']) + 1:
            raise ValueError(f'{name} statics dimensions require hpoint_dim == qpoint_dim-1')
    if not np.isclose(np.ptp(statics_ds.variables['xq'][:]), 360.) or \
       not np.isclose(statics_ds.variables['yq'][-1], 90.):
        raise ValueError('staggered tripolar bounds require a global cyclic grid with a northern fold')
    slices = []
    axis_bounds = []
    for name in (y_name, x_name):
        selection, bounds = _staggered_axis(ds, statics_ds, name)
        slices.append(selection)
        axis_bounds.append(bounds)
    suffix = {('xh', 'yq'): '_v', ('xq', 'yh'): '_u', ('xq', 'yq'): '_c'}[
        x_name, y_name]
    for target, source in [('lat', 'geolat'), ('lon', 'geolon')]:
        if source + suffix not in statics_ds.variables:
            raise ValueError(f'ocean statics lacks {source + suffix} for the {y_name}/{x_name} grid')
        coord = statics_ds.variables[source + suffix]
        if coord.dimensions != (y_name, x_name):
            raise ValueError(f'{source + suffix} must have dimensions {(y_name, x_name)}')
        values = coord[tuple(slices)]
        vertices = _staggered_vertices(statics_ds, source, x_name, y_name)[tuple(slices)]
        if target == 'lon':
            values = values + 300.
            vertices = vertices + 300.
        ds.createVariable(target, values.dtype, (y_name, x_name))[:] = values
        if 'vertex' not in ds.dimensions:
            ds.createDimension('vertex', 4)
        ds.createVariable(target + '_bnds', vertices.dtype,
                          (y_name, x_name, 'vertex'))[:] = vertices
    fre_logger.info('using %s/%s staggered coordinates and dual-cell bounds', y_name, x_name)
    if 'nv' not in ds.dimensions:
        ds.createDimension('nv', 2)
    for name, bounds in zip((y_name, x_name), axis_bounds):
        ds.createVariable(name + '_bnds', bounds.dtype, (name, 'nv'))[:] = bounds
    # Keep the existing return keys for the projected axes, regardless of staggering.
    return {
        'lat': ds.variables['lat'], 'lon': ds.variables['lon'],
        'lat_bnds': ds.variables['lat_bnds'], 'lon_bnds': ds.variables['lon_bnds'],
        'yh': ds.variables[y_name][:], 'xh': ds.variables[x_name][:] + 300.,
        'yh_bnds': ds.variables[y_name + '_bnds'], 'xh_bnds': ds.variables[x_name + '_bnds'],
    }


def _locate_statics_file(prev_path: Optional[str],
                         ocean_statics_file: Optional[str],
                         ocean_statics_dir: Optional[str]) -> str:
    """
    Find the ocean statics file: the gold (or explicitly selected) file first, then FRE-bronx.

    :param prev_path: Hint path for the legacy FRE-bronx statics lookup.
    :type prev_path: str, optional
    :param ocean_statics_file: Explicit ocean statics source; disables the FRE-bronx fallback.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached ocean statics; defaults to ``/net2/<user>``.
    :type ocean_statics_dir: str, optional
    :raises FileNotFoundError: If no statics file is found.
    :return: Path to the located statics file.
    :rtype: str
    """
    # An explicit selection must never silently fall back to another grid.
    statics_file_path = None
    try:
        statics_file_path = find_gold_ocean_statics_file(
            put_copy_here=ocean_statics_dir if ocean_statics_dir is not None else f'/net2/{getpass.getuser()}',
            gold_file=ocean_statics_file)
    except (OSError, FileNotFoundError) as exc:
        if ocean_statics_file is not None:
            raise
        fre_logger.warning('gold statics lookup raised %s, trying FRE-bronx fallback', exc)

    # fall back to the legacy FRE-bronx directory convention if gold statics was unavailable
    if statics_file_path is None and prev_path is not None:
        fre_logger.info('gold statics not available, falling back to find_statics_file')
        statics_file_path = find_statics_file(prev_path)

    fre_logger.info('statics_file_path is %s', statics_file_path)

    if statics_file_path is None:
        raise FileNotFoundError('statics file not found.')

    fre_logger.info('statics file found.')
    return statics_file_path


def _stage_statics_file(statics_file_path: str, netcdf_file: str) -> str:
    """
    Copy the statics file next to the input NetCDF file.

    :param statics_file_path: Path to the located statics file.
    :type statics_file_path: str
    :param netcdf_file: Path to the input NetCDF file being processed.
    :type netcdf_file: str
    :return: Path to the staged copy of the statics file.
    :rtype: str
    """
    statics_file_name = Path(statics_file_path).name
    put_statics_file_here = str(Path(netcdf_file).parent)
    shutil.copy(statics_file_path, put_statics_file_here)

    staged_path = put_statics_file_here + '/' + statics_file_name
    fre_logger.info('statics file path is now: %s', staged_path)
    return staged_path


def _horizontal_axis_names(ds: nc.Dataset, local_var: Optional[str]) -> tuple:
    """
    Select the x (``xh``/``xq``) and y (``yh``/``yq``) dimension names of the data.

    :param ds: Dataset being CMORized.
    :type ds: netCDF4.Dataset
    :param local_var: Variable whose dimensions are searched; the dataset's dimensions if omitted.
    :type local_var: str, optional
    :return: ``(x_name, y_name)``, each ``None`` if no matching dimension exists.
    :rtype: tuple
    """
    dimensions = ds.variables[local_var].dimensions if local_var else ds.dimensions
    x_name = next((name for name in ('xh', 'xq') if name in dimensions), None)
    y_name = next((name for name in ('yh', 'yq') if name in dimensions), None)
    return x_name, y_name


def _read_h_axes(ds: nc.Dataset) -> tuple:
    """
    Read the h-point axes from the data, offsetting ``xh`` by +300.

    :param ds: Dataset being CMORized.
    :type ds: netCDF4.Dataset
    :return: ``(yh, xh)`` arrays.
    :rtype: tuple
    """
    fre_logger.info('reading yh, xh')
    yh = from_ds_get_this(ds, 'yh')
    xh = from_ds_get_this(ds, 'xh') + 300.

    fre_logger.info('')
    print_data_minmax(yh[:], 'yh')
    print_data_minmax(xh[:], 'xh')
    fre_logger.info('')
    return yh, xh


def _read_q_axes(statics_ds: nc.Dataset, yh_dim: int, xh_dim: int) -> tuple:
    """
    Read the statics q-point axes, offsetting ``xq`` by +300, and check them against the h axes.

    :param statics_ds: Open ocean statics dataset.
    :type statics_ds: netCDF4.Dataset
    :param yh_dim: Length of the data's ``yh`` axis.
    :type yh_dim: int
    :param xh_dim: Length of the data's ``xh`` axis.
    :type xh_dim: int
    :raises ValueError: If ``hpoint_dim != qpoint_dim-1`` on either axis.
    :return: ``(yq, xq)`` arrays.
    :rtype: tuple
    """
    fre_logger.info('reading yq, xq from statics file')
    yq = from_ds_get_this(statics_ds, 'yq')
    xq = from_ds_get_this(statics_ds, 'xq') + 300.

    fre_logger.info('')
    print_data_minmax(yq, 'yq')
    print_data_minmax(xq, 'xq')
    fre_logger.info('')

    xq_dim = len(xq)
    yq_dim = len(yq)

    if any( [yh_dim != (yq_dim - 1),
             xh_dim != (xq_dim - 1)]):
        raise ValueError(
            'the number of h-point lat/lon coordinates is inconsistent with the number of\n'
            'q-point lat/lon coordinates! i.e. ( hpoint_dim != qpoint_dim-1 )\n'
            f'yh_dim = {yh_dim}\n'
            f'xh_dim = {xh_dim}\n'
            f'yq_dim = {yq_dim}\n'
            f'xq_dim = {xq_dim}'
        )
    return yq, xq


def _write_cell_centers(ds: nc.Dataset, statics_ds: nc.Dataset) -> tuple:
    """
    Write ``lat``/``lon`` from the statics ``geolat``/``geolon`` (lon offset by +300) into ``ds``.

    :param ds: Dataset being CMORized; modified in-place.
    :type ds: netCDF4.Dataset
    :param statics_ds: Open ocean statics dataset.
    :type statics_ds: netCDF4.Dataset
    :return: ``(lat, lon)`` variables.
    :rtype: tuple
    """
    # grab the lat/lon points, have shape (yh, xh)
    fre_logger.info('reading geolat and geolon coordinates of cell centers from statics file')
    statics_lat = from_ds_get_this(statics_ds, 'geolat')
    statics_lon = from_ds_get_this(statics_ds, 'geolon') + 300.

    fre_logger.info('')
    print_data_minmax(statics_lat, 'statics_lat')
    print_data_minmax(statics_lon, 'statics_lon')
    fre_logger.info('')

    # spherical lat and lon coords
    fre_logger.info('creating lat and lon variables in temp file')
    lat = ds.createVariable('lat', statics_lat.dtype, ('yh', 'xh'))
    lon = ds.createVariable('lon', statics_lon.dtype, ('yh', 'xh'))
    lat[:] = statics_lat[:]
    lon[:] = statics_lon[:]

    fre_logger.info('')
    print_data_minmax(lat[:], 'lat')
    print_data_minmax(lon[:], 'lon')
    fre_logger.info('')
    return lat, lon


def _read_cell_corners(statics_ds: nc.Dataset) -> tuple:
    """
    Read the statics cell corners ``geolat_c``/``geolon_c``, offsetting lon by +300.

    :param statics_ds: Open ocean statics dataset.
    :type statics_ds: netCDF4.Dataset
    :return: ``(lat_c, lon_c)`` arrays, shape ``(yh+1, xh+1)``.
    :rtype: tuple
    """
    fre_logger.info('reading geolat and geolon coordinates of cell corners from statics file')
    lat_c = from_ds_get_this(statics_ds, 'geolat_c')
    lon_c = from_ds_get_this(statics_ds, 'geolon_c') + 300.
    return lat_c, lon_c


def _write_cell_bounds(ds: nc.Dataset, lat_c: np.ndarray, lon_c: np.ndarray) -> tuple:
    """
    Write ``lat_bnds``/``lon_bnds`` (NE, NW, SW, SE vertices) from the cell corners into ``ds``.

    :param ds: Dataset being CMORized; modified in-place.
    :type ds: netCDF4.Dataset
    :param lat_c: Corner latitudes, shape ``(yh+1, xh+1)``.
    :type lat_c: numpy.ndarray
    :param lon_c: Corner longitudes, shape ``(yh+1, xh+1)``.
    :type lon_c: numpy.ndarray
    :return: ``(lat_bnds, lon_bnds)`` variables.
    :rtype: tuple
    """
    fre_logger.info('')
    print_data_minmax(lat_c, 'lat_c')
    print_data_minmax(lon_c, 'lon_c')
    fre_logger.info('')

    # vertex
    fre_logger.info('creating vertex dimension')
    vertex = 4
    ds.createDimension('vertex', vertex)

    # lat and lon bnds
    fre_logger.info('creating lat and lon bnds from geolat and geolon of corners')
    lat_bnds = ds.createVariable('lat_bnds', lat_c.dtype, ('yh', 'xh', 'vertex'))
    lat_bnds[:, :, 0] = lat_c[1:, 1:]  # NE corner
    lat_bnds[:, :, 1] = lat_c[1:, :-1]  # NW corner
    lat_bnds[:, :, 2] = lat_c[:-1, :-1]  # SW corner
    lat_bnds[:, :, 3] = lat_c[:-1, 1:]  # SE corner

    lon_bnds = ds.createVariable('lon_bnds', lon_c.dtype, ('yh', 'xh', 'vertex'))
    lon_bnds[:, :, 0] = lon_c[1:, 1:]  # NE corner
    lon_bnds[:, :, 1] = lon_c[1:, :-1]  # NW corner
    lon_bnds[:, :, 2] = lon_c[:-1, :-1]  # SW corner
    lon_bnds[:, :, 3] = lon_c[:-1, 1:]  # SE corner

    fre_logger.info('')
    print_data_minmax(lat_bnds[:], 'lat_bnds')
    print_data_minmax(lon_bnds[:], 'lon_bnds')
    fre_logger.info('')
    return lat_bnds, lon_bnds


def _write_h_axis_bounds(ds: nc.Dataset, yq: np.ndarray, xq: np.ndarray,
                         yh_dim: int, xh_dim: int) -> tuple:
    """
    Write ``yh_bnds``/``xh_bnds`` into ``ds`` from consecutive q-point coordinates.

    :param ds: Dataset being CMORized; modified in-place.
    :type ds: netCDF4.Dataset
    :param yq: q-point y coordinates.
    :type yq: numpy.ndarray
    :param xq: q-point x coordinates (offset by +300).
    :type xq: numpy.ndarray
    :param yh_dim: Length of the ``yh`` axis.
    :type yh_dim: int
    :param xh_dim: Length of the ``xh`` axis.
    :type xh_dim: int
    :return: ``(yh_bnds, xh_bnds)`` variables.
    :rtype: tuple
    """
    fre_logger.info('creating yh_bnds, xh_bnds from yq, xq')

    # time-series files bring 'nv' along with their time_bnds; a static file has no time axis
    if 'nv' not in ds.dimensions:
        ds.createDimension('nv', 2)

    yh_bnds = ds.createVariable('yh_bnds', yq.dtype, ('yh', 'nv'))
    for i in range(0, yh_dim):
        yh_bnds[i, 0] = yq[i]
        yh_bnds[i, 1] = yq[i + 1]

    xh_bnds = ds.createVariable('xh_bnds', xq.dtype, ('xh', 'nv'))
    for i in range(0, xh_dim):
        xh_bnds[i, 0] = xq[i]
        xh_bnds[i, 1] = xq[i + 1]
        if i % 200 == 0:
            fre_logger.info('AFTER assignment: xh_bnds[%d][0] = %s', i, xh_bnds[i][0])
            fre_logger.info('AFTER assignment: xh_bnds[%d][1] = %s', i, xh_bnds[i][1])
            fre_logger.info('type(xh_bnds[%d][1]) = %s', i, type(xh_bnds[i][1]))

    fre_logger.info('')
    print_data_minmax(yh_bnds[:], 'yh_bnds')
    print_data_minmax(xh_bnds[:], 'xh_bnds')
    fre_logger.info('')
    return yh_bnds, xh_bnds


def load_tripolar_grid( ds: nc.Dataset,
                        netcdf_file: str,
                        prev_path: Optional[str] = None,
                        local_var: Optional[str] = None,
                        ocean_statics_file: Optional[str] = None,
                        ocean_statics_dir: Optional[str] = None ) -> dict:
    """
    Load tripolar ocean grid coordinates from an ocean statics file into the working dataset.

    This function stages an explicitly selected ocean statics file, or tries the default gold
    file and then the FRE-bronx directory convention when none is selected. It reads geographic
    lat/lon coordinates for cell centers and corners, and writes ``lat``, ``lon``, ``lat_bnds``,
    ``lon_bnds``, ``yh_bnds``, and ``xh_bnds`` variables into ``ds`` in-place.

    :param ds: Open (writable) NetCDF4 dataset for the variable being CMORized. This dataset is
        modified in-place to add the tripolar grid coordinate variables.
    :type ds: netCDF4.Dataset
    :param netcdf_file: Path to the input NetCDF file being processed. Used to determine where to
        stage a local copy of the statics file.
    :type netcdf_file: str
    :param prev_path: Path to the previous file (used as a hint for locating the statics file
        under the legacy FRE-bronx directory convention).
    :type prev_path: str, optional
    :param local_var: Variable whose horizontal dimensions select the grid staggering.
        If omitted, use the dataset's horizontal dimensions.
    :type local_var: str, optional
    :param ocean_statics_file: Explicit tripolar ocean statics source, instead of the default gold file.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached ocean statics; defaults to ``/net2/<user>``.
    :type ocean_statics_dir: str, optional
    :raises FileNotFoundError: If the ocean statics file cannot be found through any fallback.
    :raises ValueError: If the number of h-point coordinates is inconsistent with the number of
        q-point coordinates, or staggered data do not match a global tripolar statics grid.
    :return: Dictionary containing the grid coordinate arrays written into ``ds``:

        - ``lat``: 2-D native-point latitude variable (``netCDF4.Variable``).
        - ``lon``: 2-D native-point longitude variable (``netCDF4.Variable``).
        - ``lat_bnds``: 2-D cell-corner latitude bounds variable (``netCDF4.Variable``).
        - ``lon_bnds``: 2-D cell-corner longitude bounds variable (``netCDF4.Variable``).
        - ``yh``: 1-D projected y-axis coordinate array (``numpy.ndarray``).
        - ``xh``: 1-D projected x-axis coordinate array (``numpy.ndarray``, offset by +300).
        - ``yh_bnds``: 1-D y-axis bounds variable (``netCDF4.Variable``).
        - ``xh_bnds``: 1-D x-axis bounds variable (``netCDF4.Variable``).
    :rtype: dict

    Staggered fields use geolat/geolon_u, _v or _c at their native locations. Dual-cell
    vertices come from the opposite stagger points, with cyclic longitude and a northern
    tripolar fold. Southern boundary cells are clipped to the domain boundary.
    The legacy ``yh``/``xh`` return keys hold the selected y/x axes, including q axes.
    """
    fre_logger.info('netcdf_file is %s', netcdf_file)

    statics_file_path = _locate_statics_file(prev_path, ocean_statics_file, ocean_statics_dir)
    statics_file_path = _stage_statics_file(statics_file_path, netcdf_file)

    # statics file read
    statics_ds = nc.Dataset(statics_file_path, 'r')

    x_name, y_name = _horizontal_axis_names(ds, local_var)
    if x_name is None or y_name is None:
        statics_ds.close()
        raise ValueError('tripolar data requires both an xh/xq and a yh/yq dimension')
    if (x_name, y_name) != ('xh', 'yh'):
        try:
            return _load_staggered_grid(ds, statics_ds, x_name, y_name)
        finally:
            statics_ds.close()

    yh, xh = _read_h_axes(ds)
    yh_dim = len(yh)
    xh_dim = len(xh)
    yq, xq = _read_q_axes(statics_ds, yh_dim, xh_dim)

    lat, lon = _write_cell_centers(ds, statics_ds)
    lat_c, lon_c = _read_cell_corners(statics_ds)
    statics_ds.close()
    lat_bnds, lon_bnds = _write_cell_bounds(ds, lat_c, lon_c)

    yh_bnds, xh_bnds = _write_h_axis_bounds(ds, yq, xq, yh_dim, xh_dim)

    return {
        'lat':     lat,
        'lon':     lon,
        'lat_bnds': lat_bnds,
        'lon_bnds': lon_bnds,
        'yh':      yh,
        'xh':      xh,
        'yh_bnds': yh_bnds,
        'xh_bnds': xh_bnds,
    }
