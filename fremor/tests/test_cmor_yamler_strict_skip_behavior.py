"""
tests specifically targeting fremor.cmor_yamler
"""

import logging

import pytest
import yaml

from fremor import cmor_yamler
from fremor.tests._cmor_test_helpers import write_minimal_cmip6_cmor_yaml



@pytest.fixture
def mock_yaml_environment(tmp_path):
    """
    Fixture to set up a minimal valid file structure and YAML for cmor_yaml_subtool.
    """
    yaml_file = tmp_path / 'test.yaml'
    pp_dir = tmp_path / 'pp'
    table_dir = tmp_path / 'tables'
    outdir = tmp_path / 'out'
    exp_json = tmp_path / 'exp.json'
    table_json = table_dir / 'CMIP6_Amon.json'

    # Create dummy files and directories so check_path_existence passes
    pp_dir.mkdir()
    table_dir.mkdir()
    outdir.mkdir()
    exp_json.touch()
    table_json.touch()

    write_minimal_cmip6_cmor_yaml(
        yaml_file,
        tmp_path,
        [
            {
                'table_name': 'Amon',
                'freq': 'monthly',
                'gridding': None,
                'target_components': [
                    {
                        'component_name': 'atmos',
                        'chunk': 'P5Y',
                        'data_series_type': 'ts',
                        'variable_list': 'varlist.json',
                    }
                ],
            }
        ],
    )
    return str(yaml_file)

@pytest.fixture
def mock_badyaml_environment(tmp_path):
    """
    Fixture to set up a minimal valid file structure and YAML for cmor_yaml_subtool. with no toplevel cmor key
    """
    yaml_file = tmp_path / 'test.yaml'
    pp_dir = tmp_path / 'pp'
    table_dir = tmp_path / 'tables'
    outdir = tmp_path / 'out'
    exp_json = tmp_path / 'exp.json'
    table_json = table_dir / 'CMIP6_Amon.json'

    # Create dummy files and directories so check_path_existence passes
    pp_dir.mkdir()
    table_dir.mkdir()
    outdir.mkdir()
    exp_json.touch()
    table_json.touch()

    write_minimal_cmip6_cmor_yaml(
        yaml_file,
        tmp_path,
        [
            {
                'table_name': 'Amon',
                'freq': 'monthly',
                'gridding': None,
                'target_components': [
                    {
                        'component_name': 'atmos',
                        'chunk': 'P5Y',
                        'data_series_type': 'ts',
                        'variable_list': 'varlist.json',
                    }
                ],
            }
        ],
        include_cmor=False,
    )
    return str(yaml_file)


@pytest.mark.parametrize('dry_run', [False, True])
def test_tripolar_ocean_settings(monkeypatch, mock_yaml_environment, caplog, tmp_path, dry_run): # pylint: disable=redefined-outer-name
    """YAML settings reach the pipeline and the equivalent dry-run command."""
    yaml_file = mock_yaml_environment
    with open(yaml_file, encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['cmor']['tripolar_ocean'] = {
        'statics_file': '$OCEAN_GRID_ROOT/chosen grid.nc',
        'staging_dir': '$OCEAN_GRID_ROOT/scratch',
    }
    with open(yaml_file, 'w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle)
    monkeypatch.setenv('OCEAN_GRID_ROOT', str(tmp_path))
    calls = []
    monkeypatch.setattr(cmor_yamler, 'cmor_run_subtool', lambda **kwargs: calls.append(kwargs))
    with caplog.at_level(logging.INFO, logger='fremor.cmor_yamler'):
        cmor_yamler.cmor_yaml_subtool(yamlfile=yaml_file, dry_run_mode=dry_run)
    if dry_run:
        assert not calls
    else:
        assert calls[0]['ocean_statics_file'] == str(tmp_path / 'chosen grid.nc')
        assert calls[0]['ocean_statics_dir'] == str(tmp_path / 'scratch')
    assert f"--ocean-statics-file '{tmp_path}/chosen grid.nc'" in caplog.text
    assert f'--ocean-statics-dir {tmp_path}/scratch' in caplog.text


@pytest.mark.parametrize('settings', [None, [], {'unknown': 'grid.nc'}, {'statics_file': ''},
                                      {'staging_dir': 12}])
def test_reject_invalid_tripolar_ocean_settings(mock_yaml_environment, settings): # pylint: disable=redefined-outer-name
    """bad tripolar settings are reported rather than silently ignored"""
    yaml_file = mock_yaml_environment
    with open(yaml_file, encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['cmor']['tripolar_ocean'] = settings
    with open(yaml_file, 'w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle)
    with pytest.raises(ValueError, match='tripolar_ocean'):
        cmor_yamler.cmor_yaml_subtool(yamlfile=yaml_file)

def test_cmor_yaml_subtool_exception_no_cmor_key(mock_badyaml_environment): # pylint: disable=redefined-outer-name
    """
    Cover an exception block where a cmor yaml has been opened, but has no top-level 'cmor:' section. Raises ValueError
    """
    # Run the function and capture the logs
    err_str_match = f"Invalid CMOR YAML file '{mock_badyaml_environment}'"
    err_str_match += ": expected a top-level mapping containing a 'cmor' section."
    with pytest.raises(ValueError, match=err_str_match):
        cmor_yamler.cmor_yaml_subtool(yamlfile=mock_badyaml_environment, run_strict_mode=False)


def test_cmor_yaml_subtool_exception_non_strict(monkeypatch, mock_yaml_environment, caplog): # pylint: disable=redefined-outer-name
    """
    Cover the exception block where cmor_run_subtool fails,
    but run_strict_mode=False (the default), so it just logs a warning.
    """
    # Force cmor_run_subtool to raise an Exception
    def mock_run_subtool(*args, **kwargs):
        raise RuntimeError('simulated run_subtool failure')
    monkeypatch.setattr(cmor_yamler, 'cmor_run_subtool', mock_run_subtool)

    # Run the function and capture the logs
    with caplog.at_level(logging.WARNING):
        cmor_yamler.cmor_yaml_subtool(yamlfile=mock_yaml_environment, run_strict_mode=False)

    # Verify the uncovered warning line was hit
    assert 'cmor_run_subtool failed for (Amon, atmos), skipping: simulated run_subtool failure' in caplog.text

def test_cmor_yaml_subtool_exception_strict_mode(monkeypatch, mock_yaml_environment): # pylint: disable=redefined-outer-name
    """
    Cover the exception block where cmor_run_subtool fails,
    and run_strict_mode=True, forcing it to re-raise the exception.
    """
    # Force cmor_run_subtool to raise an Exception
    def mock_run_subtool(*args, **kwargs):
        raise RuntimeError('simulated strict failure')
    monkeypatch.setattr(cmor_yamler, 'cmor_run_subtool', mock_run_subtool)

    # Assert that the exception actually bubbles up and stops execution
    with pytest.raises(RuntimeError, match='simulated strict failure'):
        cmor_yamler.cmor_yaml_subtool(yamlfile=mock_yaml_environment, run_strict_mode=True)
