'''
largely tests for fremor.cmor_config.cmor_config_subtool error conditions / messages
'''

import json
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
import yaml

import pytest

from fremor import cli
from fremor._archive import recall_files
from fremor._io import load_cmor_yaml
from fremor.cmor_config import cmor_config_subtool
from fremor.cmor_helpers import bronx_to_iso_chunk


def test_cmor_config_subtool_noppdir_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' pp_dir arg does not exist '''
    pp_dir_targ= Path(temp_dir) / 'foobar'
    mip_tables_targ=''
    mip_era_targ=''
    exp_config_targ=''
    with pytest.raises(FileNotFoundError,
                       match=f'pp_dir does not exist: {pp_dir_targ}'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


@pytest.mark.parametrize('static_files', [None, []])
def test_recall_files_without_files_is_noop(static_files):
    ''' no static paths need no recall attempt '''
    recall_files(static_files)


def test_cmor_config_subtool_notabledir_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' mip_tables_dir arg does not exist '''
    pp_dir_targ=Path(temp_dir) / 'foobar'
    mip_tables_targ='fremor/tests/test_files/cmip7-cmor-tables/tablesDNE'
    mip_era_targ=''
    exp_config_targ=''
    pp_dir_targ.mkdir(exist_ok=True,parents=True)
    with pytest.raises(FileNotFoundError,
                       match=f'mip_tables_dir does not exist: {mip_tables_targ}'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


def test_cmor_config_subtool_noexpcfg_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' exp_config arg does not exist '''
    pp_dir_targ=Path(temp_dir) / 'foobar'
    mip_tables_targ=Path(temp_dir) / 'tables'
    mip_era_targ=''
    exp_config_targ='fremor/tests/test_files/DNE_CMOR_CMIP7_input_example.json'
    pp_dir_targ.mkdir(exist_ok=True,parents=True)
    mip_tables_targ.mkdir(exist_ok=True, parents=True)
    with pytest.raises(FileNotFoundError,
                       match=f'exp_config does not exist: {exp_config_targ}'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


def test_cmor_config_subtool_nomip6_tables_in_mip7_tables_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' trying to target mip7 tables for mip6 '''
    pp_dir_targ= Path(temp_dir) / 'foobar'
    mip_tables_targ=Path(temp_dir) / 'tables'
    mip_era_targ='cmip6'
    exp_config_targ=Path(temp_dir) / 'exp.json'
    pp_dir_targ.mkdir(exist_ok=True,parents=True)
    mip_tables_targ.mkdir(exist_ok=True, parents=True)
    (mip_tables_targ / 'CMIP7_ocean.json').write_text('{}', encoding='utf-8')
    exp_config_targ.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'nominal_resolution': '100 km',
    }), encoding='utf-8')
    with pytest.raises(ValueError,
                       match=f'no MIP tables found in {mip_tables_targ} for era {mip_era_targ} after filtering'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


def test_cmor_config_subtool_nomip7_tables_in_mip6_tables_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' trying to target mip6 tables for mip7 '''
    pp_dir_targ= Path(temp_dir) / 'foobar'
    mip_tables_targ=Path(temp_dir) / 'tables'
    mip_era_targ='cmip7'
    exp_config_targ=Path(temp_dir) / 'exp.json'
    pp_dir_targ.mkdir(exist_ok=True,parents=True)
    mip_tables_targ.mkdir(exist_ok=True, parents=True)
    (mip_tables_targ / 'CMIP6_Omon.json').write_text('{}', encoding='utf-8')
    exp_config_targ.write_text(
        json.dumps(
            {'grid': 'native grid from exp config',
             'nominal_resolution': '100 km',}),
        encoding='utf-8')
    with pytest.raises(ValueError,
                       match=f'no MIP tables found in {mip_tables_targ} for era {mip_era_targ} after filtering'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


def test_cmor_config_subtool_writes_self_contained_yaml(temp_dir): # pylint: disable=redefined-outer-name
    ''' generated config yaml should be directly loadable without unresolved aliases '''
    temp_root = Path(temp_dir)
    pp_dir = temp_root / 'pp'
    target_dir = pp_dir / 'ocean' / 'ts' / 'monthly' / '5yr'
    target_dir.mkdir(parents=True)
    (target_dir / 'dummy.nc').touch()

    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'CMIP6_Omon.json').write_text(json.dumps({
        'variable_entry': {'sos': {'frequency': 'mon'}}
    }))

    exp_config = temp_root / 'exp.json'
    exp_config.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'grid_label': 'g225',
        'nominal_resolution': '100 km',
        'calendar': 'julian',
    }))

    output_yaml = temp_root / 'cmor.yaml'
    output_dir = temp_root / 'cmor_out'
    varlist_dir = temp_root / 'varlists'

    def _fake_make_simple_varlist(
            dir_targ,
            output_variable_list,
            json_mip_table,
            return_none_if_no_mip_vars, # pylint: disable=unused-argument
            check_freq, # pylint: disable=unused-argument
    ):
        del dir_targ, json_mip_table
        Path(output_variable_list).write_text('{}', encoding='utf-8')

    Path(varlist_dir).mkdir(parents=True)
    Path(varlist_dir / 'CMIP6_Omon_ocean.list').touch() # for variable list recreation coverage
    with patch('fremor.cmor_config.make_simple_varlist', side_effect=_fake_make_simple_varlist):
        cmor_config_subtool(
            pp_dir=str(pp_dir),
            mip_tables_dir=str(tables_dir),
            mip_era='cmip6',
            exp_config=str(exp_config),
            output_yaml=str(output_yaml),
            output_dir=str(output_dir),
            varlist_dir=str(varlist_dir),
            freq='monthly',
            chunk='5yr',
            grid='gn',
            calendar_type='360_day',
            overwrite=True
        )

    loaded_yaml = yaml.safe_load(output_yaml.read_text(encoding='utf-8'))
    cmor_yaml = loaded_yaml['cmor']
    target_component = loaded_yaml['cmor']['table_targets'][0]['target_components'][0]
    assert cmor_yaml['start'] is None
    assert cmor_yaml['stop'] is None
    assert cmor_yaml['calendar_type'] == '360_day'
    gridding = cmor_yaml['table_targets'][0]['gridding']
    assert gridding['grid_label'] == 'gn'
    assert gridding['grid_desc'] == 'native grid from exp config'
    assert target_component['chunk'] == 'P5Y'


@pytest.mark.parametrize(
    'user_config, expected_grid, expected_calendar',
    [
        ({'grid_label': 'g225', 'calendar': 'julian'}, 'g225', 'julian'),
        ({}, 'g999', 'noleap'),
    ],
)
def test_cmor_config_subtool_uses_user_config_before_placeholders(
        tmp_path, user_config, expected_grid, expected_calendar):
    """Without CLI overrides, use user-config values and only then placeholder defaults."""
    pp_dir = tmp_path / 'pp'
    target_dir = pp_dir / 'ocean' / 'ts' / 'monthly' / '5yr'
    target_dir.mkdir(parents=True)
    (target_dir / 'dummy.nc').touch()

    tables_dir = tmp_path / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'CMIP6_Omon.json').write_text('{}', encoding='utf-8')
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({
        'grid': 'native grid description',
        'nominal_resolution': '100 km',
        **user_config,
    }), encoding='utf-8')

    def fake_make_simple_varlist(output_variable_list, **kwargs):
        del kwargs
        Path(output_variable_list).write_text('{}', encoding='utf-8')

    output_yaml = tmp_path / 'cmor.yaml'
    with patch('fremor.cmor_config.make_simple_varlist',
               side_effect=fake_make_simple_varlist):
        cmor_config_subtool(
            pp_dir=str(pp_dir),
            mip_tables_dir=str(tables_dir),
            mip_era='cmip6',
            exp_config=str(exp_config),
            output_yaml=str(output_yaml),
            output_dir=str(tmp_path / 'out'),
            varlist_dir=str(tmp_path / 'varlists'),
            freq='monthly',
            chunk='5yr',
        )

    cmor_yaml = yaml.safe_load(output_yaml.read_text(encoding='utf-8'))['cmor']
    target = cmor_yaml['table_targets'][0]
    assert target['gridding']['grid_label'] == expected_grid
    assert cmor_yaml['calendar_type'] == expected_calendar


def test_config_cli_leaves_grid_and_calendar_unspecified_when_omitted(tmp_path, monkeypatch):
    """CLI omission reaches config resolution rather than applying placeholders early."""
    captured = {}
    monkeypatch.setattr(cli, 'cmor_config_subtool',
                        lambda **kwargs: captured.update(kwargs))
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text('{}', encoding='utf-8')

    result = CliRunner().invoke(cli.config, [
        '--pp-dir', str(tmp_path),
        '--mip-tables-dir', str(tmp_path),
        '--exp-config', str(exp_config),
        '--output-yaml', str(tmp_path / 'cmor.yaml'),
        '--output-dir', str(tmp_path / 'out'),
        '--varlist-dir', str(tmp_path / 'varlists'),
    ])

    assert result.exit_code == 0, result.output
    assert captured['grid'] is None
    assert captured['calendar_type'] is None


def test_cmor_config_subtool_infers_component_frequencies_and_chunks(tmp_path):
    ''' missing CLI metadata is inferred per component and stored on mixed-frequency targets '''
    pp_dir = tmp_path / 'pp'
    layouts = {
        ('ocean', 'daily', '1yr'),
        ('land', 'monthly', '5yr'),
    }
    for component, freq, chunk in layouts:
        target_dir = pp_dir / component / 'ts' / freq / chunk
        target_dir.mkdir(parents=True)
        (target_dir / 'dummy.nc').touch()

    tables_dir = tmp_path / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'CMIP7_ocean.json').write_text('{}', encoding='utf-8')
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'nominal_resolution': '100 km',
    }), encoding='utf-8')

    def _fake_make_simple_varlist(
            output_variable_list,
            **kwargs,
    ):
        del kwargs
        Path(output_variable_list).write_text('{}', encoding='utf-8')

    output_yaml = tmp_path / 'cmor.yaml'
    varlist_dir = tmp_path / 'varlists'
    with patch('fremor.cmor_config.make_simple_varlist', side_effect=_fake_make_simple_varlist):
        cmor_config_subtool(
            pp_dir=str(pp_dir),
            mip_tables_dir=str(tables_dir),
            mip_era=None,
            exp_config=str(exp_config),
            output_yaml=str(output_yaml),
            output_dir=str(tmp_path / 'out'),
            varlist_dir=str(varlist_dir),
        )

    cmor_yaml = yaml.safe_load(output_yaml.read_text(encoding='utf-8'))['cmor']
    assert len(cmor_yaml['table_targets']) == 1
    target = cmor_yaml['table_targets'][0]
    assert target['freq'] is None
    assert [(item['component_name'], item['freq'], item['chunk'])
            for item in target['target_components']] == [
        ('land', 'monthly', 'P5Y'), ('ocean', 'daily', 'P1Y')
    ]
    assert (varlist_dir / 'CMIP7_ocean_ocean.list').is_file()
    assert (varlist_dir / 'CMIP7_ocean_land.list').is_file()


def test_cmor_config_subtool_continues_after_static_varlist_failure(tmp_path, caplog):
    ''' an unreadable static file warns and does not prevent YAML generation '''
    pp_dir = tmp_path / 'pp'
    static_file = pp_dir / 'atmos' / 'atmos.static.nc'
    static_file.parent.mkdir(parents=True)
    static_file.write_text('not a NetCDF file', encoding='utf-8')

    tables_dir = tmp_path / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'CMIP6_Ofx.json').write_text(
        json.dumps({'variable_entry': {}}), encoding='utf-8'
    )
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'nominal_resolution': '100 km',
    }), encoding='utf-8')
    output_yaml = tmp_path / 'cmor.yaml'
    varlist_dir = tmp_path / 'varlists'
    variable_list = varlist_dir / 'CMIP6_Ofx_atmos_static.list'

    with caplog.at_level('WARNING'):
        cmor_config_subtool(
            pp_dir=str(pp_dir),
            mip_tables_dir=str(tables_dir),
            mip_era='cmip6',
            exp_config=str(exp_config),
            output_yaml=str(output_yaml),
            output_dir=str(tmp_path / 'out'),
            varlist_dir=str(varlist_dir),
            freq='static',
            dmget_bin=str(tmp_path / 'missing-dmget'),
        )

    assert any(
        record.levelname == 'WARNING'
        and 'variable list creation failed for' in record.getMessage()
        and str(static_file) in record.getMessage()
        for record in caplog.records
    )
    assert output_yaml.is_file()
    assert yaml.safe_load(output_yaml.read_text(encoding='utf-8'))['cmor']['table_targets'] is None
    assert not variable_list.exists()


def test_cmor_config_subtool_err_no_ppcompdirs(temp_dir): # pylint: disable=redefined-outer-name
    ''' generated config yaml should be directly loadable without unresolved aliases '''
    temp_root = Path(temp_dir)
    pp_dir = temp_root / 'pp'
    target_dir = pp_dir # / 'ocean' / 'ts' / 'monthly' / '5yr'
    target_dir.mkdir(parents=True)
    #(target_dir / 'dummy.nc').touch()

    tables_dir = temp_root / 'tables'
    tables_dir.mkdir()
    (tables_dir / 'CMIP6_Omon.json').write_text(json.dumps({
        'variable_entry': {'sos': {'frequency': 'mon'}}
    }))

    exp_config = temp_root / 'exp.json'
    exp_config.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'nominal_resolution': '100 km',
    }))

    output_yaml = temp_root / 'cmor.yaml'
    output_dir = temp_root / 'cmor_out'
    varlist_dir = temp_root / 'varlists'

    with pytest.raises(FileNotFoundError):
        cmor_config_subtool(
            pp_dir=str(pp_dir),
            mip_tables_dir=str(tables_dir),
            mip_era='cmip6',
            exp_config=str(exp_config),
            output_yaml=str(output_yaml),
            output_dir=str(output_dir),
            varlist_dir=str(varlist_dir),
            freq='monthly',
            chunk='5yr',
            grid='gn',
        )

def test_bronx_to_iso_chunk_cases():
    ''' test cases of conversion to ISO from bronx or ISO '''
    assert bronx_to_iso_chunk('5yr') == 'P5Y'
    assert bronx_to_iso_chunk('P5Y') == 'P5Y'
    with pytest.raises(ValueError, match='chunk must be ISO8601 like P5Y or bronx-style like 5yr, got 999999'):
        bronx_to_iso_chunk('999999')


def test_cmor_config_subtool_no_cmip6plus_tables_err(temp_dir): # pylint: disable=redefined-outer-name
    ''' cmip6plus filters on the MIP_*.json glob, distinct from the CMIP6/CMIP7 <era>_*.json one '''
    pp_dir_targ = Path(temp_dir) / 'foobar'
    mip_tables_targ = Path(temp_dir) / 'tables'
    mip_era_targ = 'cmip6plus'
    exp_config_targ = Path(temp_dir) / 'exp.json'
    pp_dir_targ.mkdir(exist_ok=True, parents=True)
    mip_tables_targ.mkdir(exist_ok=True, parents=True)
    # a CMIP6-style name doesn't match the cmip6plus 'MIP_*.json' glob
    (mip_tables_targ / 'CMIP6_Omon.json').write_text('{}', encoding='utf-8')
    exp_config_targ.write_text(json.dumps({
        'grid': 'native grid from exp config',
        'nominal_resolution': '100 km',
    }), encoding='utf-8')
    with pytest.raises(ValueError,
                       match=f'no MIP tables found in {mip_tables_targ} for era {mip_era_targ} after filtering'):
        cmor_config_subtool(pp_dir=pp_dir_targ,
                            mip_tables_dir=mip_tables_targ,
                            mip_era=mip_era_targ,
                            exp_config=exp_config_targ,
                            output_yaml='',
                            output_dir='',
                            varlist_dir='',
        )


def testload_cmor_yaml_rejects_yaml_without_cmor_section(temp_dir): # pylint: disable=redefined-outer-name
    ''' load_cmor_yaml is what fremor check/map use to resolve a self-contained yaml '''
    bad_yaml = Path(temp_dir) / 'bad.yaml'
    bad_yaml.write_text(yaml.safe_dump({'not_cmor': {}}), encoding='utf-8')

    with pytest.raises(ValueError, match='expected a top-level mapping'):
        load_cmor_yaml(str(bad_yaml))
