"""
Backward-compatible re-exports for ``fremor map``; the implementation lives in
:mod:`fremor.map`.
"""
# pylint: disable=unused-import

from .map.app import MapApp
from .map.discovery import (
    _inspect_nc_variable,
    _local_var_name_from_nc_path,
    _merge_year_ranges,
    _ncinfo_preview,
    discover_chunks as _discover_chunks,
    discover_freqs as _discover_freqs,
    discover_nc_files as _discover_nc_files,
    discover_pp_components as _discover_pp_components,
    discover_static_file as _discover_static_file,
    find_ncinfo_bin as _find_ncinfo_bin,
    format_tape_message as _format_tape_message,
    format_year_coverage as _format_year_coverage,
    group_pp_files_by_variable as _group_pp_files_by_variable,
    preview_nc_file as _preview_nc_file,
)
from .map.formatting import (
    _VARIABLE_DETAIL_ATTRS,
    format_mapped_variables as _format_mapped_variables,
    format_preview_text as _format_preview_text,
    format_variable_detail as _format_variable_detail,
    infer_varlist_dir as _infer_varlist_dir,
    is_zonal_mean as _is_zonal_mean,
    mapped_sources as _mapped_sources,
    remapped_value as _remapped_value,
)
from .map.screens import ReduceScreen, TableSettingsScreen
from .map.session import MapSession
from .map.subtool import cmor_map_subtool
from .map.table_settings import (
    TABLE_SETTING_FIELDS,
    format_table_settings as _format_table_settings,
    normalize_table_settings as _normalize_table_settings,
    read_exp_grid as _read_exp_grid,
)
