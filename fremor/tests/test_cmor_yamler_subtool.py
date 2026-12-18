"""
tests for fremor.cmor_yamler.cmor_yaml_subtool

Covers direct loading of self-contained CMOR YAML files.
"""

import json
import logging
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import fremor
from fremor.cmor_yamler import _find_table_ps_source, cmor_yaml_subtool


ROOTDIR = str(Path(fremor.__file__).parent) + '/tests/test_files'
VARLIST = f'{ROOTDIR}/varlist'
EXP_CONFIG = f'{ROOTDIR}/CMOR_input_example.json'
EXP_CONFIG_CMIP6PLUS = f'{ROOTDIR}/CMOR_CMIP6PLUS_input_example.json'
CDL_SOURCE = f'{ROOTDIR}/reduced_ascii_files/reduced_ocean_monthly_1x1deg.199301-199302.sos.cdl'
NC_FILENAME = 'reduced_ocean_monthly_1x1deg.199301-199302.sos.nc'

GRID = 'regridded to FOO grid from native'
GRID_LABEL = 'gr'
NOM_RES = '10000 km'


def _build_cmor_dict(*, pp_dir, table_dir, outdir, exp_config, varlist,
                     config_overrides=None):
    """Build the CMOR YAML mapping consumed by cmor_yaml_subtool."""
    settings = {
        'mip_era': 'CMIP6',
        'table_name': 'Omon',
        'freq': 'monthly',
        'component': 'ocean_monthly_1x1deg',
        'chunk': 'P5Y',
        'data_series_type': 'ts',
        'gridding': None,
        'start': '1993',
        'stop': '1993',
        'calendar_type': 'julian',
    }
    if config_overrides is not None:
        settings.update(config_overrides)
    if settings['gridding'] is None:
        settings['gridding'] = {
            'grid_label': GRID_LABEL,
            'grid_desc': GRID,
            'nom_res': NOM_RES,
        }
    return {
        'mip_era': settings['mip_era'],
        'directories': {
            'pp_dir': pp_dir,
            'table_dir': table_dir,
            'outdir': outdir,
        },
        'exp_json': exp_config,
        'start': settings['start'],
        'stop': settings['stop'],
        'calendar_type': settings['calendar_type'],
        'table_targets': [
            {
                'table_name': settings['table_name'],
                'freq': settings['freq'],
                'gridding': settings['gridding'],
                'target_components': [
                    {
                        'component_name': settings['component'],
                        'chunk': settings['chunk'],
                        'data_series_type': settings['data_series_type'],
                        'variable_list': varlist,
                    }
                ],
            }
        ],
    }


def _write_cmor_yaml(tmp_path, cmor_dict, filename='cmor.yaml'):
    """Write a self-contained CMOR YAML file and return its path."""
    yamlfile = tmp_path / filename
    yamlfile.write_text(yaml.safe_dump({'cmor': cmor_dict}, sort_keys=False), encoding='utf-8')
    return str(yamlfile)


def _write_table_json(table_dir, era, table_name, frequency='mon'):
    """Write a minimal MIP table JSON file and return the containing directory path."""
    table_dir = Path(table_dir)
    table_dir.mkdir(parents=True, exist_ok=True)
    prefix = 'MIP' if str(era).upper() == 'CMIP6PLUS' else era
    (table_dir / f'{prefix}_{table_name}.json').write_text(
        json.dumps({'variable_entry': {'sos': {'frequency': frequency}}}),
        encoding='utf-8',
    )
    return str(table_dir)


def test_find_table_ps_source_skips_unreadable_table(tmp_path, caplog):
    """A malformed MIP table warns and is left for the component run to report."""
    table_path = tmp_path / 'CMIP6_Omon.json'
    table_path.write_text('{invalid json', encoding='utf-8')

    with caplog.at_level(logging.WARNING, logger='fremor.cmor_yamler'):
        result = _find_table_ps_source(str(table_path), [], str(tmp_path / 'pp'), 'monthly')

    assert result == (None, None)
    assert f'could not read {table_path} while looking for a ps entry, skipping' in caplog.text


def test_find_table_ps_source_skips_unreadable_variable_list(tmp_path, caplog):
    """A missing component variable list warns and is skipped while searching for ps."""
    table_path = tmp_path / 'CMIP6_Omon.json'
    table_path.write_text(json.dumps({'variable_entry': {'ps': {}}}), encoding='utf-8')
    variable_list = tmp_path / 'missing-varlist.json'
    components = [{
        'component_name': 'atmos',
        'data_series_type': 'ts',
        'chunk': 'P5Y',
        'variable_list': str(variable_list),
    }]

    with caplog.at_level(logging.WARNING, logger='fremor.cmor_yamler'):
        result = _find_table_ps_source(str(table_path), components, str(tmp_path / 'pp'),
                                      'monthly')

    assert result == (None, None)
    assert (f'could not read {variable_list} while looking for a ps mapping, skipping it'
            in caplog.text)


def test_find_table_ps_source_returns_none_without_ps_mapping(tmp_path):
    """A table declaring ps but with no component mapping it needs no ps source."""
    table_path = tmp_path / 'CMIP6_Omon.json'
    table_path.write_text(json.dumps({'variable_entry': {'ps': {}}}), encoding='utf-8')
    varlist_path = tmp_path / 'varlist.json'
    varlist_path.write_text(json.dumps({'surface_temp': 'sos'}), encoding='utf-8')
    components = [{
        'component_name': 'atmos',
        'data_series_type': 'ts',
        'chunk': 'P5Y',
        'variable_list': str(varlist_path),
    }]

    assert _find_table_ps_source(str(table_path), components, str(tmp_path / 'pp'),
                                 'monthly') == (None, None)


@pytest.mark.parametrize('target', ['ps', 'ps_tavg-u-hxy-u'])
def test_find_table_ps_source_warns_and_uses_first_of_multiple_mappings(tmp_path, caplog, target):
    """When multiple local variables map to ps, the first component supplies its source."""
    table_path = tmp_path / 'CMIP6_Omon.json'
    table_path.write_text(json.dumps({'variable_entry': {target: {}}}), encoding='utf-8')
    varlists = []
    for name, local_var in (('atmos', 'surface_pressure'), ('ocean', 'ps_local')):
        varlist_path = tmp_path / f'{name}.json'
        varlist_path.write_text(json.dumps({local_var: target}), encoding='utf-8')
        varlists.append({
            'component_name': name,
            'data_series_type': 'ts',
            'chunk': 'P5Y',
            'variable_list': str(varlist_path),
        })

    with caplog.at_level(logging.WARNING, logger='fremor.cmor_yamler'):
        result = _find_table_ps_source(
            str(table_path), varlists, str(tmp_path / 'pp'), 'monthly'
        )

    assert result == (
        {
            'indir': str(tmp_path / 'pp' / 'atmos' / 'ts' / 'monthly' / '5yr'),
            'local_var': 'surface_pressure',
        },
        'atmos',
    )
    assert 'multiple ps mappings found' in caplog.text


@pytest.fixture
def yamler_env(tmp_path):
    """Set up a temporary pp directory tree and matching CMOR YAML."""
    component = 'ocean_monthly_1x1deg'
    freq = 'monthly'
    chunk_bronx = '5yr'

    indir = tmp_path / 'pp' / component / 'ts' / freq / chunk_bronx
    indir.mkdir(parents=True)

    nc_target = indir / NC_FILENAME
    subprocess.run(
        ['ncgen3', '-k', 'netCDF-4', '-o', str(nc_target), CDL_SOURCE],
        check=True,
    )
    assert nc_target.exists()

    outdir = tmp_path / 'cmor_output'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')

    local_exp_config = tmp_path / 'exp_config.json'
    shutil.copy(EXP_CONFIG, local_exp_config)

    cmor_dict = _build_cmor_dict(
        pp_dir=str(tmp_path / 'pp'),
        table_dir=table_dir,
        outdir=str(outdir),
        exp_config=str(local_exp_config),
        varlist=str(Path(VARLIST).resolve()),
    )

    return {
        'pp_dir': str(tmp_path / 'pp'),
        'outdir': str(outdir),
        'exp_config': str(local_exp_config),
        'table_dir': table_dir,
        'varlist': str(Path(VARLIST).resolve()),
        'yamlfile': _write_cmor_yaml(tmp_path, cmor_dict),
        'component': component,
        'freq': freq,
    }


def test_yamlfile_does_not_exist():
    """FileNotFoundError when yamlfile path does not exist."""
    with pytest.raises(FileNotFoundError):
        cmor_yaml_subtool(
            yamlfile='DOES_NOT_EXIST.yaml',
            dry_run_mode=True,
        )


def test_cmor_yaml_subtool_dry_run_false(yamler_env):  # pylint: disable=redefined-outer-name
    """Full end-to-end run should produce at least one CMORized file."""
    yamlfile = Path(yamler_env['yamlfile'])
    document = yaml.safe_load(yamlfile.read_text(encoding='utf-8'))
    document['cmor']['directories']['table_dir'] = f'{ROOTDIR}/cmip6-cmor-tables/Tables'
    yamlfile.write_text(yaml.safe_dump(document, sort_keys=False), encoding='utf-8')
    cmor_yaml_subtool(
        yamlfile=str(yamlfile),
        dry_run_mode=False,
        run_one_mode=True,
    )

    output_nc_files = [path for path in Path(yamler_env['outdir']).rglob('sos_Omon_*.nc')
                       if 'CMOR_tmp' not in path.parts]
    assert len(output_nc_files) == 1, 'cmor_yaml_subtool with dry_run=False produced no final CMOR output'


def test_cmor_yaml_uses_component_frequency_when_table_frequency_is_mixed(yamler_env, tmp_path):
    """A mixed-frequency table target runs each component from its own Bronx frequency."""
    yamlfile = Path(yamler_env['yamlfile'])
    document = yaml.safe_load(yamlfile.read_text(encoding='utf-8'))
    table_target = document['cmor']['table_targets'][0]
    table_target['freq'] = None
    table_target['target_components'][0]['freq'] = 'daily'
    second_component = dict(table_target['target_components'][0])
    second_component.update({
        'component_name': 'ocean_monthly_extra',
        'freq': 'monthly',
        'chunk': 'P1Y',
    })
    table_target['target_components'].append(second_component)
    yamlfile.write_text(yaml.safe_dump(document, sort_keys=False), encoding='utf-8')

    with patch('fremor.cmor_yamler.cmor_run_subtool') as mock_run:
        cmor_yaml_subtool(yamlfile=str(yamlfile), dry_run_mode=False)

    calls = {(call.kwargs['indir'], call.kwargs['freq']) for call in mock_run.call_args_list}
    assert calls == {
        (f"{yamler_env['pp_dir']}/{yamler_env['component']}/ts/daily/5yr", 'daily'),
        (f"{yamler_env['pp_dir']}/ocean_monthly_extra/ts/monthly/1yr", 'monthly'),
    }


def test_pp_dir_does_not_exist(tmp_path):
    """FileNotFoundError when pp_dir does not exist."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir='/no/such/pp_dir',
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    with pytest.raises(FileNotFoundError, match='does not exist'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_table_dir_does_not_exist(tmp_path):
    """FileNotFoundError when cmip_cmor_table_dir does not exist."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir='/no/such/table_dir',
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    with pytest.raises(FileNotFoundError, match='does not exist'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_exp_json_does_not_exist(tmp_path):
    """FileNotFoundError when exp_json path does not exist."""
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config='/no/such/exp.json',
            varlist=VARLIST,
        ),
    )

    with pytest.raises(FileNotFoundError, match='does not exist'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_mip_table_file_does_not_exist(tmp_path):
    """FileNotFoundError when the derived json_mip_table_config does not exist."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=str(tmp_path / 'tables'),
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={'table_name': 'NoSuchTable'},
        ),
    )

    with pytest.raises(FileNotFoundError, match='does not exist'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_cmip7_freq_none_raises(tmp_path):
    """ValueError when mip_era=CMIP7 and freq is None."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    cmip7_table_dir = _write_table_json(tmp_path / 'tables', 'CMIP7', 'ocean')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=cmip7_table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'mip_era': 'CMIP7',
                'table_name': 'ocean',
                'freq': None,
            },
        ),
    )

    with pytest.raises(ValueError, match='freq is required for CMIP7'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_cmip6_freq_none_no_derivation_raises(tmp_path):
    """ValueError when CMIP6 freq is missing and cannot be derived."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    fake_table_dir = tmp_path / 'tables'
    fake_table_dir.mkdir()
    (fake_table_dir / 'CMIP6_FakePt.json').write_text(json.dumps({
        'variable_entry': {
            'tas': {'frequency': 'monPt'}
        }
    }), encoding='utf-8')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=str(fake_table_dir),
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'mip_era': 'CMIP6',
                'table_name': 'FakePt',
                'freq': None,
            },
        ),
    )

    with pytest.raises(ValueError, match='not enough frequency information'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_cmip6_fx_table_freq_derives_static(tmp_path):
    """A CMIP6 fx table's derived freq is 'static', which a time-series component cannot feed."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    fake_table_dir = tmp_path / 'tables'
    fake_table_dir.mkdir()
    (fake_table_dir / 'CMIP6_FakeFx.json').write_text(json.dumps({
        'variable_entry': {
            'areacella': {'frequency': 'fx'}
        }
    }), encoding='utf-8')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=str(fake_table_dir),
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'mip_era': 'CMIP6',
                'table_name': 'FakeFx',
                'freq': None,
            },
        ),
    )

    with pytest.raises(ValueError, match="has freq 'static' but its target components"):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_cmip6_freq_none_derivation_exception_caught(tmp_path):
    """KeyError in MIP-table frequency lookup should become ValueError."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    fake_table_dir = tmp_path / 'tables'
    fake_table_dir.mkdir()
    (fake_table_dir / 'CMIP6_FakeBad.json').write_text(json.dumps({
        'Header': {'table_id': 'Table FakeBad'}
    }), encoding='utf-8')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=str(fake_table_dir),
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'mip_era': 'CMIP6',
                'table_name': 'FakeBad',
                'freq': None,
            },
        ),
    )

    with pytest.raises(ValueError, match='not enough frequency information'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_gridding_dict_has_none_value_raises(tmp_path):
    """ValueError when a gridding field is None."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'gridding': {
                    'grid_label': GRID_LABEL,
                    'grid_desc': None,
                    'nom_res': NOM_RES,
                },
            },
        ),
    )

    with pytest.raises(ValueError, match='must have all three fields'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_outdir_creation_when_missing(tmp_path):
    """Missing cmorized_outdir should be created in dry-run mode."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'brand_new_outdir'
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)
    assert outdir.is_dir()


def test_outdir_creation_failure_raises_oserror(tmp_path):
    """OSError when cmorized_outdir creation fails."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'impossible_outdir'
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    with patch.object(Path, 'mkdir', side_effect=PermissionError('no permission')):
        with pytest.raises(OSError, match='could not create cmorized_outdir'):
            cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_start_stop_calendar_missing_from_yaml(tmp_path):
    """Missing start/stop/calendar_type keys should log warnings and continue."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    cmor_dict = _build_cmor_dict(
        pp_dir=str(pp_dir),
        table_dir=table_dir,
        outdir=str(outdir),
        exp_config=str(local_exp),
        varlist=VARLIST,
    )
    del cmor_dict['start']
    del cmor_dict['stop']
    del cmor_dict['calendar_type']
    yamlfile = _write_cmor_yaml(tmp_path, cmor_dict)

    cmor_yaml_subtool(
        yamlfile=yamlfile,
        dry_run_mode=True,
        start=None,
        stop=None,
        calendar_type=None,
    )


def test_cmip6_freq_none_derivation_succeeds(tmp_path):
    """CMIP6 frequency should be derived from the MIP table when omitted."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={
                'mip_era': 'CMIP6',
                'table_name': 'Omon',
                'freq': None,
            },
        ),
    )

    cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)


def test_static_components_infer_static_frequency(tmp_path, caplog):
    """An all-static target with no frequency is resolved to static."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    cmor_dict = _build_cmor_dict(
        pp_dir=str(pp_dir),
        table_dir=table_dir,
        outdir=str(outdir),
        exp_config=str(local_exp),
        varlist=VARLIST,
        config_overrides={'freq': None, 'data_series_type': 'static'},
    )
    yamlfile = _write_cmor_yaml(tmp_path, cmor_dict)

    with caplog.at_level(logging.INFO, logger='fremor.cmor_yamler'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)

    assert 'freq = static' in caplog.text
    assert f'{pp_dir}/{cmor_dict["table_targets"][0]["target_components"][0]["component_name"]}/' \
           f'{cmor_dict["table_targets"][0]["target_components"][0]["component_name"]}.static.nc' \
           in caplog.text


def test_dry_run_notes_ps_fallback_cannot_be_passed_to_run(tmp_path, caplog):
    """The dry-run output identifies ps_fallback as unavailable to the run CLI."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    cmor_dict = _build_cmor_dict(
        pp_dir=str(pp_dir),
        table_dir=table_dir,
        outdir=str(outdir),
        exp_config=str(local_exp),
        varlist=VARLIST,
    )
    component = cmor_dict['table_targets'][0]['target_components'][0]['component_name']
    cmor_dict['table_targets'][0]['ps_component'] = component
    yamlfile = _write_cmor_yaml(tmp_path, cmor_dict)

    with caplog.at_level(logging.INFO, logger='fremor.cmor_yamler'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)

    assert '--DRY RUN NOTE---' in caplog.text
    assert 'ps_source = None' in caplog.text
    assert 'ps_fallback =' in caplog.text
    assert 'which fremor run has no flags for' in caplog.text


def test_cmip6plus_uses_mip_table_prefix(tmp_path, caplog):
    """CMIP6Plus table targets should resolve `MIP_<table>.json` paths."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG_CMIP6PLUS, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6PLUS', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
            config_overrides={'mip_era': 'CMIP6PLUS'},
        ),
    )

    with caplog.at_level(logging.INFO, logger='fremor.cmor_yamler'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)

    assert f'{table_dir}/MIP_Omon.json' in caplog.text


def test_dry_run_yaml_dict_dump_uses_ddebug(tmp_path, caplog):
    """The full YAML dictionary dump should only appear at DDEBUG level."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    with caplog.at_level(logging.DEBUG, logger='fremor.cmor_yamler'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)
    assert 'yaml loading produced the following dictionary of cmor-settings from yaml' not in caplog.text

    caplog.clear()
    with caplog.at_level(fremor.DDEBUG_LEVEL_NUM, logger='fremor.cmor_yamler'):
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=True)
    assert 'yaml loading produced the following dictionary of cmor-settings from yaml' in caplog.text


def test_dry_run_prints_cli_call(tmp_path):
    """dry_run_mode=True with print_cli_call=True should not create outputs."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    cmor_yaml_subtool(
        yamlfile=yamlfile,
        dry_run_mode=True,
        print_cli_call=True,
    )

    assert not list(outdir.rglob('*.nc'))


def test_dry_run_prints_python_call(tmp_path):
    """dry_run_mode=True with print_cli_call=False should not create outputs."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')
    yamlfile = _write_cmor_yaml(
        tmp_path,
        _build_cmor_dict(
            pp_dir=str(pp_dir),
            table_dir=table_dir,
            outdir=str(outdir),
            exp_config=str(local_exp),
            varlist=VARLIST,
        ),
    )

    cmor_yaml_subtool(
        yamlfile=yamlfile,
        dry_run_mode=True,
        print_cli_call=False,
    )


def test_disabled_table_target_is_skipped(tmp_path, caplog):
    """A table_target flagged disabled: true is skipped entirely -- never checked against a
    MIP table JSON (none is even written here) and never handed to cmor_run_subtool."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = tmp_path / 'tables'
    table_dir.mkdir()

    cmor_dict = _build_cmor_dict(
        pp_dir=str(pp_dir),
        table_dir=str(table_dir),
        outdir=str(outdir),
        exp_config=str(local_exp),
        varlist=VARLIST,
    )
    cmor_dict['table_targets'][0]['disabled'] = True
    yamlfile = _write_cmor_yaml(tmp_path, cmor_dict)

    with patch('fremor.cmor_yamler.cmor_run_subtool') as mock_run:
        with caplog.at_level(logging.INFO):
            cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=False)

    mock_run.assert_not_called()
    assert 'table_target Omon is disabled, skipping' in caplog.text


def test_disabled_false_table_target_is_still_processed(tmp_path):
    """disabled: false (an explicit, non-default value) behaves the same as the flag being
    absent -- the table_target is still processed normally."""
    local_exp = tmp_path / 'exp.json'
    shutil.copy(EXP_CONFIG, local_exp)
    pp_dir = tmp_path / 'pp'
    pp_dir.mkdir()
    outdir = tmp_path / 'out'
    outdir.mkdir()
    table_dir = _write_table_json(tmp_path / 'tables', 'CMIP6', 'Omon')

    cmor_dict = _build_cmor_dict(
        pp_dir=str(pp_dir),
        table_dir=table_dir,
        outdir=str(outdir),
        exp_config=str(local_exp),
        varlist=VARLIST,
    )
    cmor_dict['table_targets'][0]['disabled'] = False
    yamlfile = _write_cmor_yaml(tmp_path, cmor_dict)

    with patch('fremor.cmor_yamler.cmor_run_subtool') as mock_run:
        cmor_yaml_subtool(yamlfile=yamlfile, dry_run_mode=False)

    mock_run.assert_called_once()

    assert not list(outdir.rglob('*.nc'))
