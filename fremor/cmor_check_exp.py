"""
Backward-compatibility shim: the experiment-config and CMIP7 grid-label checks now live in
``fremor.check.exp_config``. Import from there instead.
"""
# pylint: disable=unused-import

from .check.exp_config import (
    AUX_TABLE_KEYS,
    CHECKABLE_EMD_GRID_TYPES,
    CV_MEMBERSHIP_ATTRIBUTES,
    MULTI_TERM_ATTRIBUTES,
    _EMD_CACHE,
    _REGULAR_LAT_LON_DESCRIPTION,
    _as_list,
    _check_aux_tables,
    _check_calendar,
    _check_consistency,
    _check_exp_config_data,
    _check_experiment_consistency,
    _check_further_info_url,
    _check_license,
    _check_membership,
    _check_source_consistency,
    _coordinate_kind,
    _cv_terms,
    _finding,
    _input_lat_lon,
    _number,
    _posix_bre_to_python,
    _spacing,
    _spec_from_emd,
    check_exp_config,
    find_emd_grid_cells_dir,
    grid_finding,
    grid_label_spec,
    load_cv,
    load_emd_grid_cell,
)
