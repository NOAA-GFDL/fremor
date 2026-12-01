"""
tests for certain cmor_mixer exceptions that are tricky to isolate and test
"""

import json
import os
from pathlib import Path

import pytest

from fremor import cmor_mixer

def test_cmorize_target_var_files_chdir_exception(monkeypatch, tmp_path):
    """A directory-entry failure propagates without changing the caller's directory."""
    original_directory = Path.cwd()
    (tmp_path / 'set.20000101.tas.nc').touch()
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({'outpath': '.'}), encoding='utf-8')

    def mock_chdir(path):
        raise PermissionError('mocked permission denied')
    monkeypatch.setattr(os, 'chdir', mock_chdir)

    with pytest.raises(PermissionError, match='mocked permission denied'):
        cmor_mixer.cmorize_target_var_files(
            indir=tmp_path, target_var='tas', local_var='tas',
            iso_datetime_range_arr=['20000101'], name_of_set='set',
            json_exp_config=str(exp_config), outdir=str(tmp_path / 'out')
        )
    assert Path.cwd() == original_directory
    assert (tmp_path / 'set.20000101.tas.nc').exists()
    assert not list((tmp_path / 'out' / 'CMOR_tmp').glob('inputs-*'))


@pytest.mark.parametrize('error_type', [ValueError, KeyboardInterrupt])
def test_cmorize_restores_directory_after_rewrite_failure(monkeypatch, tmp_path, error_type):
    """Errors and interrupts escape the CMOR scope with the caller's directory restored."""
    original_directory = Path.cwd()
    (tmp_path / 'set.20000101.tas.nc').touch()
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({'outpath': '.'}), encoding='utf-8')
    outdir = tmp_path / 'out'
    failure = error_type('rewrite interrupted')

    def fail_rewrite(*_args, **_kwargs):
        assert Path.cwd() == outdir / 'CMOR_tmp'
        raise failure

    monkeypatch.setattr(cmor_mixer, 'rewrite_netcdf_file_var', fail_rewrite)
    expected_error = RuntimeError if error_type is ValueError else error_type
    with pytest.raises(expected_error, match='rewrite interrupted') as exc_info:
        cmor_mixer.cmorize_target_var_files(
            indir=str(tmp_path), target_var='tas', local_var='tas',
            iso_datetime_range_arr=['20000101'], name_of_set='set',
            json_exp_config=str(exp_config), outdir=str(outdir),
        )

    assert Path.cwd() == original_directory
    assert (exc_info.value.__cause__ if error_type is ValueError else exc_info.value) is failure
    assert (tmp_path / 'set.20000101.tas.nc').exists()
    assert not list((outdir / 'CMOR_tmp').glob('inputs-*'))


@pytest.mark.parametrize('failure_phase', ['copy', 'ps-copy', 'reduce', 'move'])
def test_cmorize_cleans_inputs_when_preparation_or_relocation_fails(tmp_path, monkeypatch, failure_phase):
    """Partial input transfers and non-CMOR errors clean only this attempt's disposable copies."""
    science_file = tmp_path / 'set.20000101.tas.nc'
    science_file.write_bytes(b'science source')
    pressure_file = tmp_path / 'set.20000101.ps.nc'
    pressure_file.write_bytes(b'pressure source')
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({'outpath': '.'}), encoding='utf-8')
    outdir = tmp_path / 'out'
    workdir = outdir / 'CMOR_tmp'
    workdir.mkdir(parents=True)
    output_file = workdir / 'cmor-output.nc'
    copy = cmor_mixer.shutil.copy

    def fail_copy(source, destination):
        if failure_phase == 'copy' or str(source).endswith('.ps.nc'):
            Path(destination).write_bytes(b'partial transfer')
            raise PermissionError('simulated copy failure')
        return copy(source, destination)

    def fail_reduce(*_args):
        raise OSError('simulated reduction failure')

    def fake_rewrite(*_args, **_kwargs):
        output_file.write_bytes(b'keep CMOR output')
        return str(output_file)

    def fail_move(*_args, **_kwargs):
        raise OSError('simulated output move failure')

    monkeypatch.setattr(cmor_mixer, 'rewrite_netcdf_file_var', fake_rewrite)
    if failure_phase in ('copy', 'ps-copy'):
        monkeypatch.setattr(cmor_mixer.shutil, 'copy', fail_copy)
    elif failure_phase == 'reduce':
        monkeypatch.setattr(cmor_mixer, 'apply_reduce', fail_reduce)
    else:
        monkeypatch.setattr(cmor_mixer.subprocess, 'run', fail_move)

    with pytest.raises(OSError, match='simulated'):
        cmor_mixer.cmorize_target_var_files(
            indir=str(tmp_path), target_var='tas', local_var='tas',
            iso_datetime_range_arr=['20000101'], name_of_set='set',
            json_exp_config=str(exp_config), outdir=str(outdir),
        )

    assert science_file.read_bytes() == b'science source'
    assert pressure_file.read_bytes() == b'pressure source'
    assert not list(workdir.glob('inputs-*'))
    assert list(workdir.rglob('*.nc')) == ([output_file] if failure_phase == 'move' else [])
    if failure_phase == 'move':
        assert output_file.read_bytes() == b'keep CMOR output'
