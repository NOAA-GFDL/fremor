"""
Backward-compatibility shim: ``fremor check`` now lives in the ``fremor.check`` package
(``discovery``, ``coverage``, ``mip_queries``, ``findings``, ``report``, ``render``,
``subtool`` and ``exp_config``). Import from there instead.
"""
# pylint: disable=unused-import

from .check.coverage import date_range_gaps, file_is_offline, staging_status, time_coverage, _year_ranges
from .check.discovery import (
    component_input_dir,
    expected_output_prefixes,
    index_output_files,
    matching_input_files,
    matching_output_files,
    output_status,
    select_table_names,
    varlists_by_table_from_yaml,
    _cmip7_expected_output_prefixes,
)
from .check.findings import (
    attrs_finding,
    ps_file_for,
    range_finding,
    vertical_dim_finding,
    _INSPECTION_ERROR,
    _attr_status,
    _cell_methods_status,
    _input_attrs,
    _input_vertical_token,
    _normalize_attr_value,
    _ps_companion_path,
    _scalar_vertical_token,
)
from .check.mip_queries import (
    KNOWN_MIP_VERTICAL_TOKENS,
    MIP_RANGE_FIELDS,
    matching_variable_keys,
    mip_variable_field_values,
    mip_variable_is_lat_lon,
    mip_variable_range_bounds,
    mip_variable_vertical_tokens,
    _mip_table_vertical_token,
)
from .check.render import (
    print_report,
    _attrs_findings,
    _category_line,
    _coverage_finding,
    _dims_findings,
    _file_findings,
    _grid_findings,
    _output_findings,
    _print_coverage_summary,
    _print_exp_config_report,
    _range_findings,
    _staging_findings,
)
from .check.report import (
    EXP_CONFIG_REPORT_KEY,
    build_table_report,
    _build_files_report,
    _input_dir_brand,
    _source_brand,
    _split_multi_brand,
)
from .check.subtool import cmor_check_subtool

# old private names, kept so existing ``from fremor.cmor_check import _x`` imports keep working
_select_table_names = select_table_names
_varlists_by_table_from_yaml = varlists_by_table_from_yaml
_component_input_dir = component_input_dir
_matching_input_files = matching_input_files
_index_output_files = index_output_files
_expected_output_prefixes = expected_output_prefixes
_matching_output_files = matching_output_files
_output_status = output_status
_date_range_gaps = date_range_gaps
_time_coverage = time_coverage
_staging_status = staging_status
_file_is_offline = file_is_offline
_matching_variable_keys = matching_variable_keys
_mip_variable_vertical_tokens = mip_variable_vertical_tokens
_mip_variable_field_values = mip_variable_field_values
_mip_variable_is_lat_lon = mip_variable_is_lat_lon
_mip_variable_range_bounds = mip_variable_range_bounds
_ps_file_for = ps_file_for
_vertical_dim_finding = vertical_dim_finding
_attrs_finding = attrs_finding
_range_finding = range_finding
_build_table_report = build_table_report
_print_report = print_report
