"""
Small netCDF4 dataset helpers used while CMORizing: reading variables, vertical
dimensions and bounds, scalar Z / wavelength coordinates, and ocean-grid detection.
"""

import logging
from typing import Optional, Union

import numpy as np
from netCDF4 import Dataset, Variable

fre_logger = logging.getLogger(__name__)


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
