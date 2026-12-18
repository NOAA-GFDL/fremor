'''
tests for fremor.check.cmor_check_subtool
'''

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from netCDF4 import Dataset

from fremor import _archive
from fremor.check import ( coverage as check_coverage, discovery as check_discovery, findings as check_findings,
                           mip_queries as check_mip_queries, render as check_render, report as check_report )
from fremor._filenames import cmor_output_date_range, fre_ts_date_range, in_year_range
from fremor.check import cmor_check_subtool
from fremor.tests._cmor_test_helpers import (
    component_entry as _component_entry,
    minimal_cmor_yaml_doc,
    table_target as _table_target,
    write_table as _write_table,
)


def _write_amon_table(tables_dir, var_names):
    _write_table(tables_dir, 'Amon', var_names)


def _write_yaml(temp_dir, table_targets, mip_era='cmip6', pp_dir=None, table_dir=None): # pylint: disable=redefined-outer-name
    ''' write a minimal but structurally-real cmor yaml (as fremor config would produce) '''
    temp_root = Path(temp_dir)
    pp_dir = Path(pp_dir) if pp_dir else temp_root / 'pp'
    pp_dir.mkdir(parents=True, exist_ok=True)
    table_dir = Path(table_dir) if table_dir else temp_root / 'tables'
    table_dir.mkdir(parents=True, exist_ok=True)
    doc = minimal_cmor_yaml_doc(temp_root, pp_dir, table_dir, table_targets, mip_era)
    yamlfile = temp_root / 'cmor.yaml'
    yamlfile.write_text(yaml.safe_dump(doc), encoding='utf-8')
    return str(yamlfile)


def test_check_filename_and_input_directory_helpers(tmp_path):
    ''' malformed time-series names are tolerated, and a missing frequency has no input dir '''
    component = _component_entry('atmos', tmp_path / 'varlist.json')
    assert check_discovery.component_input_dir(str(tmp_path), {'freq': None}, component) is None

    malformed = Path('atmos.not-a-range.tas.nc')
    no_range = Path('no-date.nc')
    assert in_year_range(malformed, 2000, 2010)
    assert fre_ts_date_range(no_range) is None
    assert fre_ts_date_range(malformed) is None
    assert check_coverage.time_coverage([no_range])['status'] == 'unknown'
    assert cmor_output_date_range(no_range) is None


def test_dmls_helpers_fall_back_when_binary_is_unavailable(tmp_path, monkeypatch):
    ''' empty batches and missing dmls executables use the documented fallback '''
    path = tmp_path / 'input.nc'
    missing_dmls = str(tmp_path / 'missing-dmls')

    assert _archive.dmls_offline_files([], dmls_bin=missing_dmls) is None
    assert _archive.dmls_offline_files([path], dmls_bin=missing_dmls) is None
    assert _archive.dmls_state_for_file(path, dmls_bin=missing_dmls) is None
    monkeypatch.setattr(_archive.shutil, 'which', lambda _binary: None)
    assert _archive.dmls_state_for_file(path) is None
    assert not _archive.is_file_staged(path)
    path.touch()
    assert _archive.is_file_staged(path)


def test_staging_status_reports_partially_staged_files(tmp_path, monkeypatch):
    ''' an offline result for only one of two files is reported as partially staged '''
    files = [tmp_path / 'atmos.199001-199412.tas.nc',
             tmp_path / 'atmos.199501-199912.tas.nc']
    for path in files:
        path.touch()
    monkeypatch.setattr(check_coverage, 'dmls_offline_files',
                        lambda paths, dmls_bin=None: {str(files[0])})

    result = check_coverage.staging_status(files, dmls_bin='unused')

    assert result['status'] == 'partially_staged'
    assert result['unstaged_files'] == [str(files[0])]


def test_scalar_vertical_token_recognizes_only_scalar_z_coordinates(tmp_path):
    ''' a scalar Z coordinate maps through MIP tokens, while absent matches return None '''
    nc_path = tmp_path / 'scalar_z.nc'
    with Dataset(nc_path, 'w') as ds:
        ds.createDimension('time', 1)
        time = ds.createVariable('time', 'f8', ('time',))
        time.axis = 'T'
        scalar_z = ds.createVariable('height', 'f4', ())
        scalar_z.axis = 'Z'
        variable = ds.createVariable('tas', 'f4', ('time',))
        variable.coordinates = 'height'
        without_scalar_z = ds.createVariable('tas_timecoord', 'f4', ('time',))
        without_scalar_z.coordinates = 'time'

    with Dataset(nc_path) as ds:
        assert check_findings._scalar_vertical_token(ds, 'tas', ['height2m']) == 'height2m'
        assert check_findings._scalar_vertical_token(ds, 'tas', ['unknown']) is None
        assert check_findings._scalar_vertical_token(ds, 'tas_timecoord', ['height2m']) is None


def test_inspection_helpers_report_corrupt_input(tmp_path):
    ''' corrupt NetCDF inputs yield unknown vertical, attribute, and range results '''
    corrupt = tmp_path / 'atmos.199001-199412.tas.nc'
    corrupt.write_bytes(b'not a NetCDF file' * 1000)
    bounds = {'valid_min': 0.0, 'valid_max': None,
              'ok_min_mean_abs': None, 'ok_max_mean_abs': None}

    assert check_findings._input_vertical_token(str(corrupt), 'tas') is check_findings._INSPECTION_ERROR
    assert check_findings.attrs_finding([], [], [corrupt])['status'] == 'unknown'
    assert check_findings.range_finding(bounds, [corrupt])['status'] == 'unknown'


def test_range_helpers_handle_invalid_bounds_and_missing_data(tmp_path):
    ''' invalid table bounds are ignored and all-masked input has unknown range '''
    table_data = {'variable_entry': {'tas': {'valid_min': 'not-a-number'}}}
    bounds = check_mip_queries.mip_variable_range_bounds(table_data, 'tas', 'CMIP6')
    assert bounds['valid_min'] is None

    nc_path = tmp_path / 'atmos.199001-199412.tas.nc'
    with Dataset(nc_path, 'w') as ds:
        ds.createDimension('x', 2)
        variable = ds.createVariable('tas', 'f4', ('x',), fill_value=-999.0)
        variable[:] = np.ma.masked_all(2)

    finding = check_findings.range_finding(
        {'valid_min': 0.0, 'valid_max': None, 'ok_min_mean_abs': None, 'ok_max_mean_abs': None},
        [nc_path],
    )
    assert finding['status'] == 'unknown'
    assert 'all values' in finding['reason']


def test_range_finding_reports_all_out_of_range_bounds(tmp_path):
    ''' every declared min/max and mean-absolute bound is checked '''
    nc_path = tmp_path / 'atmos.199001-199412.tas.nc'
    with Dataset(nc_path, 'w') as ds:
        ds.createDimension('x', 2)
        variable = ds.createVariable('tas', 'f4', ('x',))
        variable[:] = [-2.0, 4.0]

    finding = check_findings.range_finding(
        {'valid_min': 0.0, 'valid_max': 3.0, 'ok_min_mean_abs': 3.5, 'ok_max_mean_abs': 2.5},
        [nc_path],
    )

    assert finding['status'] == 'out_of_range'
    assert len(finding['problems']) == 4


def test_cmip7_brand_helpers_handle_unique_missing_and_unreadable_sources(tmp_path):
    ''' unique brands need no input, absent components resolve to None, corrupt input is skipped '''
    single_brand_table = {'variable_entry': {'tas_tavg-u-hxy-u': {}}}
    assert check_report._source_brand(
        single_brand_table, 'tas', ('atmos', 'tas'), None, str(tmp_path),
        {'target_components': []}, None, None, None, {},
    ) == 'tavg-u-hxy-u'

    multi_brand_table = {'variable_entry': {
        'tas_tavg-u-hxy-u': {},
        'tas_tavg-u-hxy-air': {},
    }}
    assert check_report._source_brand(
        multi_brand_table, 'tas', ('missing', 'tas'), None, str(tmp_path),
        {'target_components': []}, None, None, None, {},
    ) is None

    input_dir = tmp_path / 'atmos' / 'ts' / 'monthly' / '5yr'
    input_dir.mkdir(parents=True)
    corrupt = input_dir / 'atmos.199001-199412.tas.nc'
    corrupt.write_bytes(b'not a NetCDF file' * 1000)
    assert check_report._input_dir_brand(
        input_dir, 'tas', 'tas', multi_brand_table, None, None, None,
        str(tmp_path / 'missing-dmls'),
    ) is None


def test_check_report_prints_exp_config_unmapped_and_invalid_sections(capsys):
    ''' human-readable output includes experiment findings and requested detail lists '''
    report = {
        '_exp_config': {
            'status': 'warning',
            'file': 'exp.json',
            'cv': 'CMIP6_CV.json',
            'findings': [{'level': 'warning', 'attribute': 'calendar', 'message': 'review calendar'}],
        },
        'Amon': {
            'reference_var_count': 1,
            'unmapped': ['tas'],
            'multiply_mapped': {},
            'unknown_mapped': [],
            'invalid_entries': [{
                'component': 'atmos', 'local_key': 'bad', 'error': 'malformed mapping',
            }],
            'files': {},
        },
    }

    check_render.print_report(report, show_unmapped=True)

    output = capsys.readouterr().out
    assert '[EXPERIMENT CONFIG]' in output
    assert '- tas' in output
    assert 'atmos:bad: malformed mapping' in output
    assert 'no one-to-one-mapped or multi-brand variables to check' in output
    assert check_render._coverage_finding({'status': 'unknown'}, None) == (
        'coverage=unknown (no parseable date range in filenames)'
    )


def test_cmor_check_subtool_yamlfile_dne_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' yamlfile arg does not exist '''
    yamlfile = str(Path(temp_dir) / 'cmor_dne.yaml')
    with pytest.raises(FileNotFoundError, match=f'yamlfile does not exist: {yamlfile}'):
        cmor_check_subtool(yamlfile=yamlfile)


def test_cmor_check_subtool_noppdir_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' pp_dir referenced by the yaml does not exist '''
    temp_root = Path(temp_dir)
    pp_dir = temp_root / 'pp_dne'
    table_dir = temp_root / 'tables'
    table_dir.mkdir()
    yamlfile = _write_yaml(temp_dir, [], pp_dir=pp_dir, table_dir=table_dir)
    # _write_yaml eagerly creates pp_dir/table_dir; remove pp_dir to simulate a stale yaml
    pp_dir.rmdir()
    with pytest.raises(FileNotFoundError, match=f'pp_dir from yamlfile does not exist: {pp_dir}'):
        cmor_check_subtool(yamlfile=yamlfile)


def test_cmor_check_subtool_notabledir_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' table_dir referenced by the yaml does not exist '''
    temp_root = Path(temp_dir)
    table_dir = temp_root / 'tables_dne'
    yamlfile = _write_yaml(temp_dir, [], table_dir=table_dir)
    table_dir.rmdir()
    with pytest.raises(FileNotFoundError,
                       match=f'mip_tables_dir from yamlfile does not exist: {table_dir}'):
        cmor_check_subtool(yamlfile=yamlfile)


def test_cmor_check_subtool_no_table_targets_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' yaml has no table_targets at all '''
    yamlfile = _write_yaml(temp_dir, [])
    with pytest.raises(ValueError, match=f'no table_targets found in {yamlfile}'):
        cmor_check_subtool(yamlfile=yamlfile)


def test_cmor_check_subtool_missing_table_json_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' a table_target references a table with no corresponding MIP table JSON file '''
    temp_root = Path(temp_dir)
    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    varlist_path = varlist_dir / 'CMIP6_Amon_atmos.list'
    varlist_path.write_text(json.dumps({'t_ref': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', varlist_path)])
    ])
    with pytest.raises(FileNotFoundError, match='MIP table for Amon not found'):
        cmor_check_subtool(yamlfile=yamlfile)


def test_cmor_check_subtool_cmip6plus_table_uses_mip_prefix(temp_dir): # pylint: disable=redefined-outer-name
    ''' cmip6plus's mip-cmor-tables repo names its table JSON files 'MIP_<table>.json',
    not '<ERA>_<table>.json' like cmip6/cmip7 -- fremor check (and map/stage, which share
    the same table-path resolution) must look for that prefix instead. '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'MIP_ACmon.json').write_text(
        json.dumps({'Header': {'table_id': 'Table ACmon'},
                    'variable_entry': {'tas': {'standard_name': 'tas'}}}),
        encoding='utf-8'
    )

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'MIP_ACmon_atmos.list'
    atmos_list.write_text(json.dumps({'t_ref': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('ACmon', [_component_entry('atmos', atmos_list)])
    ], mip_era='cmip6plus', table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile)

    assert report['ACmon']['reference_var_count'] == 1
    assert report['ACmon']['unmapped'] == []


def test_cmor_check_subtool_reports_unmapped_and_multiply_mapped(temp_dir): # pylint: disable=redefined-outer-name
    ''' full report: unmapped, multiply-mapped, and unknown-mapped variables '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas', 'pr', 'ps'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(
        json.dumps({'t_ref': 'tas', 'precip': 'pr', 'sfc_pres': 'ps', 'weird': 'not_a_real_var'}),
        encoding='utf-8'
    )
    scalar_list = varlist_dir / 'CMIP6_Amon_atmos_scalar.list'
    scalar_list.write_text(
        json.dumps({'sfc_pres_scalar': 'ps'}),
        encoding='utf-8'
    )

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [
            _component_entry('atmos', atmos_list),
            _component_entry('atmos_scalar', scalar_list),
        ])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile)

    assert report['Amon']['reference_var_count'] == 3
    assert report['Amon']['unmapped'] == []
    assert set(report['Amon']['multiply_mapped']) == {'ps'}
    assert sorted(report['Amon']['multiply_mapped']['ps']) == [
        ('atmos', 'sfc_pres'), ('atmos_scalar', 'sfc_pres_scalar')
    ]
    assert report['Amon']['unknown_mapped'] == ['not_a_real_var']


def test_cmor_check_subtool_reports_fully_unmapped_table(temp_dir): # pylint: disable=redefined-outer-name
    ''' a component whose varlist file is missing should report every variable unmapped '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas', 'pr'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    missing_list = varlist_dir / 'CMIP6_Amon_atmos.list'  # never written

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', missing_list)])
    ], table_dir=tables_dir)
    output_report = temp_root / 'check-report.json'

    report = cmor_check_subtool(yamlfile=yamlfile, output_report=str(output_report))

    assert report['Amon']['unmapped'] == ['pr', 'tas']
    assert report['Amon']['multiply_mapped'] == {}
    assert report['Amon']['unknown_mapped'] == []
    assert json.loads(output_report.read_text(encoding='utf-8')) == report


def test_cmor_check_subtool_show_mapped(temp_dir): # pylint: disable=redefined-outer-name
    ''' show_mapped=True reports variables mapped from exactly one component/diagnostic '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas', 'pr', 'ps'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(
        json.dumps({'t_ref': 'tas', 'sfc_pres': 'ps'}),
        encoding='utf-8'
    )
    scalar_list = varlist_dir / 'CMIP6_Amon_atmos_scalar.list'
    scalar_list.write_text(
        json.dumps({'sfc_pres_scalar': 'ps'}),
        encoding='utf-8'
    )

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [
            _component_entry('atmos', atmos_list),
            _component_entry('atmos_scalar', scalar_list),
        ])
    ], table_dir=tables_dir)

    report_default = cmor_check_subtool(yamlfile=yamlfile)
    assert 'one_to_one_mapped' not in report_default['Amon']

    report = cmor_check_subtool(yamlfile=yamlfile, show_mapped=True)
    # 'ps' is multiply-mapped so it should not appear as one-to-one, only 'tas' should.
    assert report['Amon']['one_to_one_mapped'] == {'tas': ('atmos', 't_ref')}


def test_cmor_check_subtool_table_patterns_filters_tables(temp_dir): # pylint: disable=redefined-outer-name
    ''' positional table_patterns restrict which MIP tables are checked, wildcards included '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table(tables_dir, 'Amon', ['tas'])
    _write_table(tables_dir, 'Lmon', ['mrso'])
    _write_table(tables_dir, 'AERmon', ['o3'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    amon_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    amon_list.write_text('{}', encoding='utf-8')
    lmon_list = varlist_dir / 'CMIP6_Lmon_land.list'
    lmon_list.write_text('{}', encoding='utf-8')
    aermon_list = varlist_dir / 'CMIP6_AERmon_atmos.list'
    aermon_list.write_text('{}', encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', amon_list)]),
        _table_target('Lmon', [_component_entry('land', lmon_list)]),
        _table_target('AERmon', [_component_entry('atmos', aermon_list)]),
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, table_patterns=['Lmon'])
    assert set(report) == {'Lmon'}

    report_wild = cmor_check_subtool(yamlfile=yamlfile, table_patterns=['AER*'])
    assert set(report_wild) == {'AERmon'}

    report_all = cmor_check_subtool(yamlfile=yamlfile)
    assert set(report_all) == {'Amon', 'Lmon', 'AERmon'}


def test_cmor_check_subtool_skips_disabled_tables(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' disabled table targets are excluded even when explicitly selected, and their MIP
    table and varlist files are never read '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table(tables_dir, 'Lmon', ['mrso'])
    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    lmon_list = varlist_dir / 'CMIP6_Lmon_land.list'
    lmon_list.write_text(json.dumps({'soil_moist': 'mrso'}), encoding='utf-8')
    disabled_amon = _table_target(
        'Amon', [_component_entry('atmos', varlist_dir / 'missing-ignored.list')]
    )
    disabled_amon['disabled'] = True
    yamlfile = _write_yaml(temp_dir, [
        disabled_amon,
        _table_target('Lmon', [_component_entry('land', lmon_list)]),
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, table_patterns=['Amon', 'Lmon'])

    assert set(report) == {'Lmon'}
    assert 'skipping 1 disabled MIP table' in capsys.readouterr().err


def test_cmor_check_subtool_all_disabled_returns_empty_report(temp_dir): # pylint: disable=redefined-outer-name
    ''' selecting only disabled table targets is a successful no-op rather than trying to
    validate their files or reporting a pattern-match error '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    disabled_amon = _table_target('Amon', [])
    disabled_amon['disabled'] = True
    yamlfile = _write_yaml(temp_dir, [disabled_amon], table_dir=tables_dir)

    assert not cmor_check_subtool(yamlfile=yamlfile, table_patterns=['Amon'])


def test_cmor_check_subtool_reports_startup_progress(temp_dir, capsys, caplog): # pylint: disable=redefined-outer-name
    ''' progress is written to stderr from configuration load through per-table completion,
    keeping stdout available for the report (especially valid --json output) '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])
    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    varlist_path = varlist_dir / 'CMIP6_Amon_atmos.list'
    varlist_path.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', varlist_path)])
    ], table_dir=tables_dir)

    with caplog.at_level( logging.INFO, logger='fremor.check.subtool'):
        cmor_check_subtool(yamlfile=yamlfile, json_output=True)

    captured = caplog.messages
    assert json.loads(capsys.readouterr().out)['Amon']['reference_var_count'] == 1
    assert 'loading configuration' in captured[0]
    assert 'checking table 1/1 (Amon)' in captured[2]
    assert 'finished Amon in' in captured[3]
    assert 'complete in' in captured[4]


def test_cmor_check_subtool_table_patterns_no_match_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' table_patterns matching nothing raises ValueError '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    amon_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    amon_list.write_text('{}', encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', amon_list)])
    ], table_dir=tables_dir)

    with pytest.raises(ValueError, match='no table_targets .* matched table_patterns'):
        cmor_check_subtool(yamlfile=yamlfile, table_patterns=['Omon'])


# ---------------------------------------------------------------------------
# check_staging / check_dims: file-level checks against real pp_dir contents
# ---------------------------------------------------------------------------

def _write_table_with_dims(tables_dir, table_name, var_dims):
    ''' like _write_table, but each value is a MIP-style space-delimited dimensions string '''
    variable_entry = {
        name: {'standard_name': name, 'dimensions': dims} for name, dims in var_dims.items()
    }
    (Path(tables_dir) / f'CMIP6_{table_name}.json').write_text(
        json.dumps({'Header': {'table_id': f'Table {table_name}'}, 'variable_entry': variable_entry}),
        encoding='utf-8'
    )


def _write_cmip7_table_with_dims(tables_dir, table_name, var_dims):
    ''' like _write_table_with_dims, but for a CMIP7-style table: keys are brand-suffixed
    (``{var}_{brand}``) and 'dimensions' is a JSON list rather than a space-delimited
    string, matching the real mip-cmor-tables CMIP7 format. '''
    variable_entry = {
        name: {'standard_name': name.split('_')[0], 'dimensions': dims}
        for name, dims in var_dims.items()
    }
    (Path(tables_dir) / f'CMIP7_{table_name}.json').write_text(
        json.dumps({'Header': {'table_id': f'Table {table_name}'}, 'variable_entry': variable_entry}),
        encoding='utf-8'
    )


def _write_input_nc(nc_path, local_var, vertical_dim=None):
    ''' write a minimal real netCDF file with a time dim, optional vertical dim (axis='Z'),
    and a data variable named local_var over those dims '''
    with Dataset(str(nc_path), 'w') as ds:
        ds.createDimension('time', 2)
        ds.createVariable('time', 'f4', ('time',))
        dims = ['time']
        if vertical_dim is not None:
            ds.createDimension(vertical_dim, 3)
            vert_var = ds.createVariable(vertical_dim, 'f4', (vertical_dim,))
            vert_var.axis = 'Z'
            dims.append(vertical_dim)
        ds.createVariable(local_var, 'f4', tuple(dims))


def _input_dir(pp_dir, component_name, freq='monthly', chunk_bronx='5yr'):
    input_dir = Path(pp_dir) / component_name / 'ts' / freq / chunk_bronx
    input_dir.mkdir(parents=True, exist_ok=True)
    return input_dir


def test_cmor_check_subtool_staging_missing_files(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_staging: one-to-one-mapped variable with no input files under pp_dir at all '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    assert report['Amon']['files']['tas']['staging']['status'] == 'missing'


def test_cmor_check_subtool_staging_ok(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: normal staged results remain in structured data but are hidden from
    the human-readable report '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.tas.nc', 'tas')

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    staging = report['Amon']['files']['tas']['staging']
    assert staging['status'] == 'staged'
    assert staging['unstaged_files'] == []
    assert staging['gaps'] == []
    assert 'staging=staged' not in capsys.readouterr().out


def test_cmor_check_subtool_staging_gap_detection(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: a filename-only scan should catch a missing chunk between two others '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.tas.nc', 'tas')
    _write_input_nc(comp_dir / 'atmos.199001-199412.tas.nc', 'tas')  # gap: 1984-1989 missing

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    assert report['Amon']['files']['tas']['staging']['gaps'] == ['1983-1990']
    assert 'date-range gaps: 1983-1990' in capsys.readouterr().out


def _coverage_setup(temp_dir, local_vars, start=None, stop=None): # pylint: disable=redefined-outer-name
    ''' Amon yaml mapping each of local_vars one-to-one, with optional run bounds;
    returns (yamlfile, atmos input dir) '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, local_vars)

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({var: var for var in local_vars}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)
    doc = yaml.safe_load(Path(yamlfile).read_text(encoding='utf-8'))
    doc['cmor']['start'], doc['cmor']['stop'] = start, stop
    Path(yamlfile).write_text(yaml.safe_dump(doc), encoding='utf-8')
    return yamlfile, _input_dir(pp_dir, 'atmos')


def test_cmor_check_subtool_coverage_complete(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: contiguous chunks report complete coverage, first/last date and years
    covered, and only the table-level TIME COVERAGE line is printed '''
    yamlfile, comp_dir = _coverage_setup(temp_dir, ['tas'])
    _write_input_nc(comp_dir / 'atmos.197901-198312.tas.nc', 'tas')
    _write_input_nc(comp_dir / 'atmos.198401-198812.tas.nc', 'tas')

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    coverage = report['Amon']['files']['tas']['coverage']
    assert coverage['status'] == 'complete'
    assert (coverage['first_date'], coverage['last_date']) == ('197901', '198812')
    assert coverage['years_covered'] == 10
    assert coverage['missing_years'] == []
    out = capsys.readouterr().out
    assert 'TIME COVERAGE' in out
    assert '197901-198812 for 1/1 variables' in out
    assert 'coverage=' not in out


def test_cmor_check_subtool_coverage_gap_and_run_bounds(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: years missing between chunks and short of the yaml's start/stop bounds
    are all reported as missing years '''
    yamlfile, comp_dir = _coverage_setup(temp_dir, ['tas'], start='1974', stop='1998')
    _write_input_nc(comp_dir / 'atmos.197901-198312.tas.nc', 'tas')
    _write_input_nc(comp_dir / 'atmos.199001-199412.tas.nc', 'tas')

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    coverage = report['Amon']['files']['tas']['coverage']
    assert coverage['status'] == 'incomplete'
    assert coverage['requested'] == [1974, 1998]
    assert coverage['years_covered'] == 10
    assert coverage['missing_years'] == ['1974-1978', '1984-1989', '1995-1998']
    out = capsys.readouterr().out
    assert 'run bounds 1974..1998' in out
    assert 'coverage=incomplete 197901-199412 (10 yr), missing years: 1974-1978, 1984-1989, 1995-1998' in out


def test_cmor_check_subtool_coverage_flags_outlier_span(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: a variable whose complete span differs from the table's common span is
    listed, while variables matching the common span are not '''
    yamlfile, comp_dir = _coverage_setup(temp_dir, ['tas', 'pr', 'ts'])
    for var in ('tas', 'pr'):
        _write_input_nc(comp_dir / f'atmos.197901-198812.{var}.nc', var)
    _write_input_nc(comp_dir / 'atmos.197901-198312.ts.nc', 'ts')

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    assert report['Amon']['files']['ts']['coverage']['status'] == 'complete'
    out = capsys.readouterr().out
    assert '197901-198812 for 2/3 variables; 1 incomplete or different' in out
    assert 'coverage=complete 197901-198312 (5 yr)' in out
    assert 'coverage=complete 197901-198812' not in out


def test_cmor_check_subtool_coverage_missing_files(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_staging: no input files at all gives coverage status missing '''
    yamlfile, _ = _coverage_setup(temp_dir, ['tas'])
    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True)
    coverage = report['Amon']['files']['tas']['coverage']
    assert coverage['status'] == 'missing'
    assert coverage['first_date'] is None


def test_cmor_check_subtool_staging_dmls_offline(temp_dir, monkeypatch, capsys): # pylint: disable=redefined-outer-name
    ''' check_staging: when a dmls binary is available, its (OFL) tag marks a file unstaged '''
    tables_dir = Path(temp_dir) / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = Path(temp_dir) / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = Path(temp_dir) / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    nc_path = comp_dir / 'atmos.197901-198312.tas.nc'
    _write_input_nc(nc_path, 'tas')

    import subprocess as subprocess_mod # pylint: disable=import-outside-toplevel

    fake_result = SimpleNamespace(
        stdout=f'-rw-r--r-- 1 user group 123 Jan 1 12:00 (OFL) {nc_path}\n',
    )

    def _fake_run(cmd, **kwargs): # pylint: disable=unused-argument
        assert cmd[0] == 'dmls'
        return fake_result

    monkeypatch.setattr(subprocess_mod, 'run', _fake_run)

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True, dmls_bin='dmls')
    staging = report['Amon']['files']['tas']['staging']
    assert staging['status'] == 'unstaged'
    assert staging['unstaged_files'] == [str(nc_path)]
    assert 'staging=unstaged' in capsys.readouterr().out


def test_cmor_check_subtool_dims_ok(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: a matching model-level dimension remains in structured data but is
    hidden from the human-readable report '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ta.nc', 'ta', vertical_dim='lev')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ps.nc', 'ps')

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'ok'
    assert dims['input_vertical_dim'] == 'alevel'
    assert dims['mip_table_vertical_dims'] == ['alevel']
    assert 'dims=ok' not in capsys.readouterr().out


@pytest.mark.parametrize('input_dim,mip_dim,expected_input', [
    ('lev', 'plev19', 'alevel'),
    ('pfull', 'plev39', 'pfull'),
])
def test_cmor_check_subtool_dims_mismatch_plev_vs_alevel(
        temp_dir, capsys, input_dim, mip_dim, expected_input): # pylint: disable=redefined-outer-name
    ''' check_dims: table wants fixed pressure levels but input is only on native model levels '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': f'longitude latitude {mip_dim} time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ta.nc', 'ta', vertical_dim=input_dim)

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'vertical_dim_mismatch'
    assert dims['input_vertical_dim'] == expected_input
    assert dims['mip_table_vertical_dims'] == [mip_dim]
    assert 'explicitly validated vertical interpolation' in dims['reason']
    output = capsys.readouterr().out
    assert 'dims=vertical_dim_mismatch' in output
    assert 'renaming the input coordinate is not a conversion' in output
    assert all(color == 'red' for color, _ in check_render._dims_findings({'dims': dims}))


@pytest.mark.parametrize('table_dims,expected', [
    (['alevel'], 'ok'),
    (['plev39', 'alevel'], 'ok'),
    (['olevel'], 'vertical_dim_mismatch'),
])
def test_dims_pressure_guidance_only_for_pressure_targets(tmp_path, table_dims, expected):
    ''' matching model-level brands and unrelated mismatches need no pressure conversion advice '''
    path = tmp_path / 'atmos.197901-198312.ta.nc'
    _write_input_nc(path, 'ta', vertical_dim='lev')
    dims = check_findings.vertical_dim_finding(table_dims, [path])
    assert dims['status'] == expected
    assert 'reason' not in dims


def test_cmor_check_subtool_dims_missing_vertical(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_dims: table wants a vertical dim but the mapped input file is purely 2D '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ta.nc', 'ta', vertical_dim=None)

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'missing_vertical_dim'
    assert dims['input_vertical_dim'] is None


def test_cmor_check_subtool_dims_unexpected_vertical(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_dims: table expects no vertical dim but the input file has one '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'tas': 'longitude latitude time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.tas.nc', 'tas', vertical_dim='lev')

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['tas']['dims']
    assert dims['status'] == 'unexpected_vertical_dim'


def test_cmor_check_subtool_dims_missing_ps_file(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: a hybrid-sigma ('alevel') variable is missing its companion .ps.nc file '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ta.nc', 'ta', vertical_dim='lev')
    # no atmos.197901-198312.ps.nc written

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'ok'
    assert dims['missing_ps_file'] == str(comp_dir / 'atmos.197901-198312.ps.nc')
    output = capsys.readouterr().out
    assert 'dims=ok' in output
    assert 'missing companion ps file' in output


def _write_mapped_ps_setup(temp_dir): # pylint: disable=redefined-outer-name
    """ Amon with 'ta' in component atmos_level and 'ps' mapped from 'pres' in component atmos """
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time',
                                                'ps': 'longitude latitude time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    level_list = varlist_dir / 'CMIP6_Amon_atmos_level.list'
    level_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'pres': 'ps'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos_level', level_list),
                               _component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    level_dir = _input_dir(pp_dir, 'atmos_level')
    _write_input_nc(level_dir / 'atmos_level.197901-198312.ta.nc', 'ta', vertical_dim='lev')
    return yamlfile, pp_dir, level_dir


def test_cmor_check_subtool_dims_mapped_ps_in_other_component(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: the table-mapped ps in another component counts as the companion ps file '''
    yamlfile, pp_dir, _level_dir = _write_mapped_ps_setup(temp_dir)
    _write_input_nc(_input_dir(pp_dir, 'atmos') / 'atmos.197901-198312.pres.nc', 'pres')

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'ok'
    assert 'missing_ps_file' not in dims
    assert 'missing companion ps file' not in capsys.readouterr().out


def test_cmor_check_subtool_dims_mapped_ps_missing(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: neither the mapped ps nor the adjacent .ps.nc file exists '''
    yamlfile, pp_dir, level_dir = _write_mapped_ps_setup(temp_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['missing_ps_file'] == str(level_dir / 'atmos_level.197901-198312.ps.nc')
    assert dims['missing_mapped_ps_in'] == str(_input_dir(pp_dir, 'atmos'))
    assert '(mapped ps) or' in capsys.readouterr().out


def _write_ps_component_setup(temp_dir): # pylint: disable=redefined-outer-name
    """ Amon with only 'ta' in component atmos_level, and ps_component: atmos on the table target """
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    level_list = varlist_dir / 'CMIP6_Amon_atmos_level.list'
    level_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    table_target = _table_target('Amon', [_component_entry('atmos_level', level_list)])
    table_target['ps_component'] = 'atmos'
    yamlfile = _write_yaml(temp_dir, [table_target], table_dir=tables_dir, pp_dir=pp_dir)

    level_dir = _input_dir(pp_dir, 'atmos_level')
    _write_input_nc(level_dir / 'atmos_level.197901-198312.ta.nc', 'ta', vertical_dim='lev')
    return yamlfile, pp_dir


def test_cmor_check_subtool_dims_ps_component(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: the table target's ps_component counts as the companion ps file '''
    yamlfile, pp_dir = _write_ps_component_setup(temp_dir)
    _write_input_nc(_input_dir(pp_dir, 'atmos') / 'atmos.197901-198312.ps.nc', 'ps')

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    assert 'missing_ps_file' not in report['Amon']['files']['ta']['dims']
    assert 'missing companion ps file' not in capsys.readouterr().out


def test_cmor_check_subtool_dims_ps_component_missing(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_dims: the ps_component directory is reported when no ps file is found '''
    yamlfile, pp_dir = _write_ps_component_setup(temp_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['missing_ps_component_in'] == str(_input_dir(pp_dir, 'atmos'))
    assert '(ps_component)' in capsys.readouterr().out


def test_cmor_check_subtool_dims_ok_cmip7_list_dimensions(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_dims: CMIP7 tables declare 'dimensions' as a JSON list (not a space-delimited
    string like CMIP6/CMIP6Plus) -- _mip_table_vertical_token must handle both. '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_cmip7_table_with_dims(tables_dir, 'Amon', {
        'ta_tavg-al': ['longitude', 'latitude', 'alevel', 'time'],
    })

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP7_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], mip_era='cmip7', table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc(comp_dir / 'atmos.197901-198312.ta.nc', 'ta', vertical_dim='lev')

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    dims = report['Amon']['files']['ta']['dims']
    assert dims['status'] == 'ok'
    assert dims['input_vertical_dim'] == 'alevel'
    assert dims['mip_table_vertical_dims'] == ['alevel']


def test_cmor_check_subtool_dims_unknown_when_no_files(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_dims: nothing to inspect when there are no input files for a mapped variable '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_dims(tables_dir, 'Amon', {'ta': 'longitude latitude alevel time'})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'ta': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_dims=True)
    assert report['Amon']['files']['ta']['dims']['status'] == 'unknown'


def test_cmor_check_subtool_no_files_key_by_default(temp_dir): # pylint: disable=redefined-outer-name
    ''' neither check_staging nor check_dims given: no 'files' key at all (backward compatible) '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile)
    assert 'files' not in report['Amon']


# ── check_output ─────────────────────────────────────────────────────────

def _write_cmor_output(outdir, var, table_name, date_range):
    ''' touch a fake CMOR output file nested a few levels deep under outdir, named the way
    CMOR actually names CMIP6/CMIP6Plus output (variable_id first, table second) '''
    source_id = 'PCMDI-test'
    experiment_id = 'piControl'
    variant_label = 'r1i1p1f1'
    grid_label = 'gn'
    nested = Path(outdir) / table_name / var / grid_label / 'v20260101'
    nested.mkdir(parents=True, exist_ok=True)
    filename = f'{var}_{table_name}_{source_id}_{experiment_id}_{variant_label}_{grid_label}_{date_range}.nc'
    (nested / filename).touch()
    return nested / filename


def test_cmor_check_subtool_output_missing(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_output: one-to-one-mapped variable with no output under outdir at all '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_output=True)
    assert report['Amon']['files']['tas']['output']['status'] == 'missing'
    assert report['Amon']['files']['tas']['output']['file_count'] == 0


def test_cmor_check_subtool_output_produced(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_output: produced output is reported (unlike staging/dims, even normal results
    are surfaced in the human-readable report) '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    outdir = temp_root / 'out'
    _write_cmor_output(outdir, 'tas', 'Amon', '199301-199312')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)
    # _write_yaml always points outdir at temp_root / 'out', matching the fixture above.

    capsys.readouterr()
    report = cmor_check_subtool(yamlfile=yamlfile, check_output=True)
    assert report['Amon']['files']['tas']['output']['status'] == 'produced'
    assert report['Amon']['files']['tas']['output']['file_count'] == 1

    out = capsys.readouterr().out
    assert 'output=produced (1 file(s))' in out


def test_cmor_check_subtool_output_gap_detection(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_output: filename-only scan catches a gap between produced output chunks '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    outdir = temp_root / 'out'
    _write_cmor_output(outdir, 'tas', 'Amon', '199301-199312')
    _write_cmor_output(outdir, 'tas', 'Amon', '199601-199612')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_output=True)
    output = report['Amon']['files']['tas']['output']
    assert output['status'] == 'produced'
    assert output['file_count'] == 2
    assert output['gaps'] == ['1993-1996']


def test_cmor_check_subtool_output_cmip7_uses_branding_suffix(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_output: CMIP7 output filenames use <var>_<branding_suffix>, not <var>_<table>,
    so the expected prefix must come from the table's variable_entry brand keys '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_cmip7_table_with_dims(tables_dir, 'ocean', {'sos_tavg-u-hxy-sea': ['longitude', 'latitude', 'time']})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    ocean_list = varlist_dir / 'CMIP7_ocean_ocean.list'
    ocean_list.write_text(json.dumps({'sos': 'sos'}), encoding='utf-8')

    outdir = temp_root / 'out'
    nested = Path(outdir) / 'ocean' / 'sos' / 'gn' / 'v1'
    nested.mkdir(parents=True, exist_ok=True)
    (nested / 'sos_tavg-u-hxy-sea_mon_glb_gn_GFDL-ESM4p5_historical_r1i1p1f1_199301-199312.nc').touch()

    yamlfile = _write_yaml(
        temp_dir, [_table_target('ocean', [_component_entry('ocean', ocean_list)])],
        mip_era='cmip7', table_dir=tables_dir
    )

    report = cmor_check_subtool(yamlfile=yamlfile, check_output=True)
    assert report['ocean']['files']['sos']['output']['status'] == 'produced'
    assert report['ocean']['files']['sos']['output']['file_count'] == 1


def test_cmor_check_subtool_output_requires_outdir(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_output raises clearly if the yaml has no directories.outdir set, rather than
    silently reporting every variable missing '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    doc = yaml.safe_load(Path(yamlfile).read_text(encoding='utf-8'))
    doc['cmor']['directories']['outdir'] = None
    Path(yamlfile).write_text(yaml.safe_dump(doc), encoding='utf-8')

    with pytest.raises(ValueError, match='outdir'):
        cmor_check_subtool(yamlfile=yamlfile, check_output=True)


def _write_table_with_attrs(tables_dir, table_name, var_entries):
    ''' like _write_table, but each value is a dict of extra variable_entry fields (units,
    cell_methods, valid_min, valid_max, ok_min_mean_abs, ok_max_mean_abs, ...) '''
    variable_entry = {
        name: {'standard_name': name, **fields} for name, fields in var_entries.items()
    }
    (Path(tables_dir) / f'CMIP6_{table_name}.json').write_text(
        json.dumps({'Header': {'table_id': f'Table {table_name}'}, 'variable_entry': variable_entry}),
        encoding='utf-8'
    )


def _write_input_nc_with_attrs(nc_path, local_var, units=None, cell_methods=None, values=None):
    ''' like _write_input_nc, but sets units/cell_methods attributes on local_var and,
    if `values` is given, writes actual data (otherwise the variable is left empty) '''
    with Dataset(str(nc_path), 'w') as ds:
        n = len(values) if values is not None else 2
        ds.createDimension('time', n)
        ds.createVariable('time', 'f4', ('time',))
        var = ds.createVariable(local_var, 'f4', ('time',))
        if units is not None:
            var.units = units
        if cell_methods is not None:
            var.cell_methods = cell_methods
        if values is not None:
            var[:] = values


def _prepare_offline_range_check(root):
    tables_dir = Path(root) / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'valid_min': '150', 'valid_max': '350'}})

    varlist_dir = Path(root) / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = Path(root) / 'pp'
    yamlfile = _write_yaml(root, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    nc_path = _input_dir(pp_dir, 'atmos') / 'atmos.197901-198312.tas.nc'
    _write_input_nc_with_attrs(nc_path, 'tas', values=[270.0, 271.0])
    return yamlfile, nc_path


@pytest.mark.parametrize('input_methods,expected_status', [
    ('area: time: mean', 'ok'),
    ('area :  time : mean', 'ok'),
    ('time: mean', 'incomplete'),
    ('time: maximum', 'mismatch'),
])
def test_cmor_check_subtool_attrs_spatial_metadata(temp_dir, capsys, input_methods, expected_status): # pylint: disable=redefined-outer-name
    ''' matching attributes are hidden; incomplete area metadata and genuine conflicts remain visible '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {
        'tas': {'units': 'K', 'cell_methods': 'area: time: mean'}
    })

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(
        comp_dir / 'atmos.197901-198312.tas.nc', 'tas',
        units='K', cell_methods=input_methods
    )

    report = cmor_check_subtool(yamlfile=yamlfile, check_attrs=True)
    attrs = report['Amon']['files']['tas']['attrs']
    assert attrs['status'] == expected_status
    assert attrs['units']['status'] == 'ok'
    assert attrs['cell_methods']['status'] == expected_status
    assert attrs['cell_methods']['input'] == input_methods
    assert attrs['cell_methods']['mip_table'] == ['area: time: mean']
    output = capsys.readouterr().out
    if expected_status == 'ok':
        assert 'cell_methods=' not in output
    else:
        assert f'cell_methods={expected_status}' in output
    if expected_status == 'incomplete':
        assert 'confirm the spatial operation' in output


@pytest.mark.parametrize('table_methods,input_methods,expected', [
    ('area: mean time: mean', 'time: mean', 'incomplete'),
    ('area: mean where land time: mean', 'time: mean', 'mismatch'),
    ('area: time: mean where ice_sheet', 'time: mean', 'mismatch'),
    ('area: time: mean where ice_sheet', 'time: mean where ice_sheet', 'incomplete'),
    ('area: time: mean', 'time: mean where land', 'mismatch'),
    ('area: mean time: mean', 'area: point time: mean', 'mismatch'),
    ('area: time: mean', 'time: mean within days', 'mismatch'),
    ('area: mean time: maximum', 'time: mean', 'mismatch'),
    ('area: sum time: mean', 'time: mean', 'mismatch'),
    ('area: time: mean', None, 'missing'),
])
def test_attrs_missing_area_does_not_hide_qualifiers(tmp_path, table_methods, input_methods, expected):
    ''' missing area metadata is uncertain, not permission to drop masks or different operations '''
    path = tmp_path / 'atmos.000101-000512.tas.nc'
    _write_input_nc_with_attrs(path, 'tas', units='K', cell_methods=input_methods)
    attrs = check_findings.attrs_finding(['K'], [table_methods], [path])
    assert attrs['cell_methods']['status'] == expected
    assert attrs['cell_methods']['input'] == input_methods


@pytest.mark.parametrize('input_units,expected', [('0-1', 'mismatch'), ('%', 'mismatch'),
                                                 ('1', 'ok'), (None, 'missing')])
def test_attrs_fraction_notation_remains_actionable(tmp_path, input_units, expected):
    ''' do not equate range-style units or percentages with dimensionless fractions '''
    path = tmp_path / 'ice.000101-000512.sitimefrac.nc'
    _write_input_nc_with_attrs(path, 'sitimefrac', units=input_units, cell_methods='time: mean')
    attrs = check_findings.attrs_finding(['1'], ['area: time: mean'], [path])
    assert attrs['units']['status'] == expected
    assert attrs['units']['input'] == input_units
    assert attrs['status'] == ('incomplete' if expected == 'ok' else 'mismatch')
    if input_units == '0-1':
        assert 'confirm fractional values' in attrs['units']['reason']
        assert 'no unit conversion' in attrs['units']['reason']
        findings = check_render._attrs_findings({'attrs': attrs})
        assert any(color == 'red' and 'confirm fractional values' in text
                   for color, text in findings)


def test_cmor_check_subtool_attrs_units_mismatch(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_attrs: input file's units differ from what the MIP table declares '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'units': 'K'}})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(comp_dir / 'atmos.197901-198312.tas.nc', 'tas', units='degC')

    report = cmor_check_subtool(yamlfile=yamlfile, check_attrs=True)
    attrs = report['Amon']['files']['tas']['attrs']
    assert attrs['status'] == 'mismatch'
    assert attrs['units'] == {'status': 'mismatch', 'mip_table': ['K'], 'input': 'degC'}
    assert 'units=mismatch' in capsys.readouterr().out


def test_cmor_check_subtool_attrs_cell_methods_missing(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_attrs: table declares cell_methods but the input file has no such attribute '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'cell_methods': 'area: time: mean'}})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(comp_dir / 'atmos.197901-198312.tas.nc', 'tas')

    report = cmor_check_subtool(yamlfile=yamlfile, check_attrs=True)
    assert report['Amon']['files']['tas']['attrs']['cell_methods']['status'] == 'missing'


def test_cmor_check_subtool_attrs_unknown_when_no_files(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_attrs: a one-to-one-mapped variable with no input files under pp_dir '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'units': 'K'}})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_attrs=True)
    assert report['Amon']['files']['tas']['attrs']['status'] == 'unknown'


def test_cmor_check_subtool_range_ok(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_range: values within the table's declared bounds remain in structured data but
    are hidden from the human-readable report '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {
        'tas': {'valid_min': '150', 'valid_max': '350',
                'ok_min_mean_abs': '200', 'ok_max_mean_abs': '320'}
    })

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(
        comp_dir / 'atmos.197901-198312.tas.nc', 'tas', values=[270.0, 271.0, 272.0]
    )

    report = cmor_check_subtool(yamlfile=yamlfile, check_range=True)
    range_ = report['Amon']['files']['tas']['range']
    assert range_['status'] == 'ok'
    assert range_['actual_min'] == 270.0
    assert range_['actual_max'] == 272.0
    assert 'range=' not in capsys.readouterr().out


def test_cmor_check_subtool_range_out_of_range(temp_dir, capsys): # pylint: disable=redefined-outer-name
    ''' check_range: a value outside the table's valid_min/valid_max is flagged '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'valid_min': '150', 'valid_max': '350'}})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(
        comp_dir / 'atmos.197901-198312.tas.nc', 'tas', values=[270.0, 999.0]
    )

    report = cmor_check_subtool(yamlfile=yamlfile, check_range=True)
    range_ = report['Amon']['files']['tas']['range']
    assert range_['status'] == 'out_of_range'
    assert any('valid_max' in problem for problem in range_['problems'])
    assert 'range=out_of_range' in capsys.readouterr().out


def test_cmor_check_subtool_range_no_bounds_declared(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_range: a variable with no valid_min/valid_max/ok_*_mean_abs declared in the
    table has nothing to check against, and is reported ok rather than unknown '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_amon_table(tables_dir, ['tas'])

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir, pp_dir=pp_dir)

    comp_dir = _input_dir(pp_dir, 'atmos')
    _write_input_nc_with_attrs(
        comp_dir / 'atmos.197901-198312.tas.nc', 'tas', values=[270.0, 271.0]
    )

    report = cmor_check_subtool(yamlfile=yamlfile, check_range=True)
    assert report['Amon']['files']['tas']['range']['status'] == 'ok'


def test_cmor_check_subtool_range_skips_offline_file(temp_dir, monkeypatch, capsys): # pylint: disable=redefined-outer-name
    ''' check_range: a representative file reported offline by dmls is skipped rather than
    having its data read (which would trigger a tape retrieval) '''
    yamlfile, nc_path = _prepare_offline_range_check(temp_dir)

    import subprocess as subprocess_mod # pylint: disable=import-outside-toplevel

    fake_result = SimpleNamespace(
        stdout=f'-rw-r--r-- 1 user group 123 Jan 1 12:00 (OFL) {nc_path}\n',
    )

    read_attempts = []
    real_dataset_init = Dataset.__init__

    def _tracking_init(self, filename, *args, **kwargs): # pylint: disable=unused-argument
        read_attempts.append(filename)
        return real_dataset_init(self, filename, *args, **kwargs)

    def _fake_run(cmd, **kwargs): # pylint: disable=unused-argument
        assert cmd[0] == 'dmls'
        return fake_result

    monkeypatch.setattr(subprocess_mod, 'run', _fake_run)
    monkeypatch.setattr(Dataset, '__init__', _tracking_init)

    report = cmor_check_subtool(yamlfile=yamlfile, check_range=True, dmls_bin='dmls')
    range_ = report['Amon']['files']['tas']['range']
    assert range_['status'] == 'skipped_offline'
    assert str(nc_path) not in read_attempts
    assert 'range=skipped_offline' in capsys.readouterr().out


def test_cmor_check_subtool_range_unknown_when_no_files(temp_dir): # pylint: disable=redefined-outer-name
    ''' check_range: a one-to-one-mapped variable with no input files under pp_dir '''
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_table_with_attrs(tables_dir, 'Amon', {'tas': {'valid_min': '150', 'valid_max': '350'}})

    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP6_Amon_atmos.list'
    atmos_list.write_text(json.dumps({'tas': 'tas'}), encoding='utf-8')

    yamlfile = _write_yaml(temp_dir, [
        _table_target('Amon', [_component_entry('atmos', atmos_list)])
    ], table_dir=tables_dir)

    report = cmor_check_subtool(yamlfile=yamlfile, check_range=True)
    assert report['Amon']['files']['tas']['range']['status'] == 'unknown'


# ---------------------------------------------------------------------------
# CMIP7: several sources mapped to one variable, each resolving to its own brand
# ---------------------------------------------------------------------------

def _write_nc_over_dims(nc_path, local_var, dims):
    ''' write a minimal real netCDF file with local_var over `dims` (each a 2-long dim with a
    coordinate variable, plev's marked axis='Z') '''
    with Dataset(str(nc_path), 'w') as ds:
        for dim in dims:
            ds.createDimension(dim, 2)
            coord = ds.createVariable(dim, 'f4', (dim,))
            if dim == 'plev':
                coord.axis = 'Z'
        variable = ds.createVariable(local_var, 'f4', tuple(dims))
        variable.cell_methods = 'time: mean'


def _multi_brand_setup(temp_dir, aer_dims, monkeypatch): # pylint: disable=redefined-outer-name
    ''' CMIP7 atmos table with a lat-lon and a zonal-mean brand of ta, mapped from both a
    lat-lon atmos pp file and an atmos_aer pp file over `aer_dims` (None: no file at all).
    The pp files count as staged: a just-written file can briefly have fewer allocated blocks
    than its size, which the stat-based staging heuristic reads as offline. '''
    monkeypatch.setattr('fremor.check.report.file_is_offline', lambda path, dmls_bin=None: False)
    temp_root = Path(temp_dir)
    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    _write_cmip7_table_with_dims(tables_dir, 'atmos', {
        'ta_tavg-p19-hxy-air': ['longitude', 'latitude', 'plev19', 'time'],
        'ta_tavg-p39-hy-air': ['latitude', 'plev39', 'time'],
    })
    varlist_dir = temp_root / 'varlists'
    varlist_dir.mkdir()
    atmos_list = varlist_dir / 'CMIP7_atmos_atmos.list'
    atmos_list.write_text(json.dumps({'temp': 'ta'}), encoding='utf-8')
    aer_list = varlist_dir / 'CMIP7_atmos_atmos_aer.list'
    aer_list.write_text(json.dumps({'temp': 'ta'}), encoding='utf-8')

    pp_dir = temp_root / 'pp'
    yamlfile = _write_yaml(temp_dir, [
        _table_target('atmos', [_component_entry('atmos', atmos_list),
                                _component_entry('atmos_aer', aer_list)])
    ], mip_era='cmip7', table_dir=tables_dir, pp_dir=pp_dir)

    _write_nc_over_dims(_input_dir(pp_dir, 'atmos') / 'atmos.197901-198312.temp.nc', 'temp',
                        ['time', 'plev', 'lat', 'lon'])
    if aer_dims is not None:
        _write_nc_over_dims(_input_dir(pp_dir, 'atmos_aer') / 'atmos_aer.197901-198312.temp.nc',
                            'temp', aer_dims)
    return yamlfile


def test_cmor_check_subtool_cmip7_sources_with_different_brands_not_multiply_mapped(temp_dir, capsys, monkeypatch): # pylint: disable=redefined-outer-name
    ''' a lat-lon and a zonal-mean source of ta resolve to different brands, so ta is reported
    as multi-brand rather than multiply-mapped '''
    yamlfile = _multi_brand_setup(temp_dir, ['time', 'plev', 'lat'], monkeypatch)

    report = cmor_check_subtool(yamlfile=yamlfile, show_multi_mapped=True)

    assert report['atmos']['multiply_mapped'] == {}
    assert report['atmos']['multi_brand_mapped'] == {'ta': [
        ('atmos', 'temp', 'tavg-p19-hxy-air'), ('atmos_aer', 'temp', 'tavg-p39-hy-air')]}
    assert 'multiply_mapped_brands' not in report['atmos']
    out = capsys.readouterr().out
    assert 'MULTI-BRAND' in out
    assert 'atmos_aer:temp (ta_tavg-p39-hy-air)' in out


def test_cmor_check_subtool_cmip7_sources_with_same_brand_stay_multiply_mapped(temp_dir, capsys, monkeypatch): # pylint: disable=redefined-outer-name
    ''' two lat-lon sources of ta resolve to the same brand -- a real conflict, reported as
    multiply-mapped along with each source's brand '''
    yamlfile = _multi_brand_setup(temp_dir, ['time', 'plev', 'lat', 'lon'], monkeypatch)

    report = cmor_check_subtool(yamlfile=yamlfile, show_multi_mapped=True)

    assert list(report['atmos']['multiply_mapped']) == ['ta']
    assert 'multi_brand_mapped' not in report['atmos']
    assert report['atmos']['multiply_mapped_brands'] == {
        'ta': ['tavg-p19-hxy-air', 'tavg-p19-hxy-air']}
    out = capsys.readouterr().out
    assert 'atmos:temp (tavg-p19-hxy-air), atmos_aer:temp (tavg-p19-hxy-air)' in out


def test_cmor_check_subtool_cmip7_unresolved_brand_stays_multiply_mapped(temp_dir, capsys, monkeypatch): # pylint: disable=redefined-outer-name
    ''' a source with no pp file has no resolvable brand, so the variable stays multiply-mapped '''
    yamlfile = _multi_brand_setup(temp_dir, None, monkeypatch)

    report = cmor_check_subtool(yamlfile=yamlfile, show_multi_mapped=True)

    assert list(report['atmos']['multiply_mapped']) == ['ta']
    assert report['atmos']['multiply_mapped_brands'] == {'ta': ['tavg-p19-hxy-air', None]}
    assert 'atmos_aer:temp (brand unresolved)' in capsys.readouterr().out


def test_cmor_check_subtool_cmip7_offline_source_not_opened(temp_dir, monkeypatch): # pylint: disable=redefined-outer-name
    ''' a source whose pp file is still offline is never opened, leaving its brand unresolved '''
    yamlfile = _multi_brand_setup(temp_dir, ['time', 'plev', 'lat'], monkeypatch)
    monkeypatch.setattr('fremor.check.report.file_is_offline',
                        lambda path, dmls_bin=None: 'atmos_aer' in path.name)
    opened = []
    monkeypatch.setattr('fremor.check.report.resolve_input_file_brand',
                        lambda path, *args: opened.append(path.name) or 'tavg-p19-hxy-air')

    report = cmor_check_subtool(yamlfile=yamlfile)

    assert opened == ['atmos.197901-198312.temp.nc']
    assert report['atmos']['multiply_mapped_brands'] == {'ta': ['tavg-p19-hxy-air', None]}


def test_cmor_check_subtool_cmip7_multi_brand_sources_get_file_checks(temp_dir, monkeypatch): # pylint: disable=redefined-outer-name
    ''' the optional file checks run on each source of a multi-brand variable, keyed by its
    branded name and checked against that brand's MIP table entry alone '''
    yamlfile = _multi_brand_setup(temp_dir, ['time', 'plev', 'lat'], monkeypatch)
    outdir = Path(temp_dir) / 'out'
    outdir.mkdir()
    (outdir / 'ta_tavg-p39-hy-air_mon_glb_g999_ESM_hist_r1i1p1f1_197901-198312.nc').write_bytes(b'x')

    report = cmor_check_subtool(yamlfile=yamlfile, check_staging=True, check_dims=True,
                                check_output=True)

    files = report['atmos']['files']
    assert set(files) == {'ta_tavg-p19-hxy-air', 'ta_tavg-p39-hy-air'}
    assert files['ta_tavg-p19-hxy-air']['staging']['status'] == 'staged'
    assert files['ta_tavg-p39-hy-air']['staging']['status'] == 'staged'
    assert files['ta_tavg-p19-hxy-air']['dims']['mip_table_vertical_dims'] == ['plev19']
    assert files['ta_tavg-p39-hy-air']['dims']['mip_table_vertical_dims'] == ['plev39']
    assert files['ta_tavg-p19-hxy-air']['output']['status'] == 'missing'
    assert files['ta_tavg-p39-hy-air']['output']['status'] == 'produced'
    # only the lat-lon brand gets the grid-label check
    assert 'grid' in files['ta_tavg-p19-hxy-air']
    assert 'grid' not in files['ta_tavg-p39-hy-air']


def test_cmor_check_uses_pinned_brand_for_output_lookup(temp_dir, monkeypatch): # pylint: disable=redefined-outer-name
    """A missing pinned brand is not satisfied by output for a different brand."""
    yamlfile = _multi_brand_setup(temp_dir, None, monkeypatch)
    root = Path(temp_dir)
    (root / 'varlists' / 'CMIP7_atmos_atmos.list').write_text(
        json.dumps({'temp': 'ta_tavg-p19-hxy-air'}), encoding='utf-8')
    (root / 'varlists' / 'CMIP7_atmos_atmos_aer.list').write_text(
        json.dumps({'temp': 'ta_tavg-p99-hxy-air'}), encoding='utf-8')
    outdir = root / 'out'
    outdir.mkdir()
    (outdir / 'ta_tavg-p39-hy-air_mon_glb_g999_ESM_hist_r1i1p1f1_197901-198312.nc').touch()

    report = cmor_check_subtool(yamlfile=yamlfile, check_output=True, show_mapped=True)['atmos']

    assert report['one_to_one_mapped'] == {'ta': ('atmos', 'temp')}
    assert report['unknown_mapped'] == ['ta_tavg-p99-hxy-air']
    assert report['unmapped'] == []
    assert report['files']['ta_tavg-p19-hxy-air']['output']['status'] == 'missing'
