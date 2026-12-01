"""CMOR output paths and directory scoping across supported MIP eras."""

import json
import os
from pathlib import Path

import netCDF4
import numpy as np
import pytest

from fremor import cmor_mixer
from fremor.tests.conftest import (
    CMIP6PLUS_TABLE_CONFIG,
    ROOTDIR,
    _CMIP6_EXP_CONFIG_DATA,
    _CMIP6PLUS_EXP_CONFIG_DATA,
    _CMIP7_EXP_CONFIG_DATA,
    ncgen,
)


@pytest.mark.parametrize('exp_data, table', [
    (_CMIP6_EXP_CONFIG_DATA, ROOTDIR / 'cmip6-cmor-tables/Tables/CMIP6_Amon.json'),
    (_CMIP6PLUS_EXP_CONFIG_DATA, CMIP6PLUS_TABLE_CONFIG),
    (_CMIP7_EXP_CONFIG_DATA, ROOTDIR / 'cmip7-cmor-tables/tables/CMIP7_atmos.json'),
], ids=['cmip6', 'cmip6plus', 'cmip7'])
@pytest.mark.parametrize('outpath', ['.', 'nested/output', 'absolute'])
def test_cmor_output_paths_and_directory_restoration(tmp_path, monkeypatch, exp_data, table, outpath): # pylint: disable=too-many-locals
    """Relative paths stay under --outdir; absolute outpaths and the caller's cwd are preserved."""
    indir = tmp_path / 'input'
    indir.mkdir()
    filename = 'atmos_cmip.198001-198412.tas.nc'
    input_file = indir / filename
    ncgen(ROOTDIR / 'cmip6plus_tas_var_file' / filename.replace('.nc', '.cdl'), input_file)
    if outpath == 'absolute':
        outpath = str(tmp_path / 'absolute_output')
        Path(outpath).mkdir()
    exp_config = tmp_path / 'experiment.json'
    config = dict(exp_data, outpath=outpath)
    exp_config.write_text(json.dumps(config), encoding='utf-8')
    original_config = exp_config.read_bytes()
    outdir = tmp_path / 'output'
    working_directory = outdir / 'CMOR_tmp'
    rewrite = cmor_mixer.rewrite_netcdf_file_var
    temporary_outputs = []
    temporary_inputs = []

    def observe_rewrite(*args, **kwargs):
        assert Path.cwd() == working_directory
        temporary_inputs.append(Path(args[2]))
        assert temporary_inputs[-1].is_file()
        result = rewrite(*args, **kwargs)
        temporary_outputs.append(Path(result))
        return result

    monkeypatch.setattr(cmor_mixer, 'rewrite_netcdf_file_var', observe_rewrite)
    monkeypatch.chdir(tmp_path)
    result = cmor_mixer.cmor_run_subtool(
        indir='input',
        json_table_config=os.path.relpath(table, tmp_path),
        json_exp_config='experiment.json',
        outdir='output',
        opt_var_name='tas',
        grid=config['grid'],
        grid_label=config['grid_label'],
        nom_res=config['nominal_resolution'],
        calendar_type='julian',
        freq='monthly',
        ocean_statics_file='unused-tripolar-statics.nc',
        ocean_statics_dir='unused-tripolar-cache',
    )

    assert result == 0
    assert Path.cwd() == tmp_path
    assert exp_config.read_bytes() == original_config
    assert not (tmp_path / 'unused-tripolar-cache').exists()
    assert len(temporary_outputs) == 1
    expected_root = Path(outpath) if Path(outpath).is_absolute() else outdir / outpath
    outputs = list(expected_root.rglob('tas_*.nc'))
    assert len(outputs) == 1
    output = outputs[0]
    assert 'CMOR_tmp' not in output.parts
    if Path(outpath).is_absolute():
        assert output == temporary_outputs[0]
        assert not list(outdir.rglob('tas_*.nc'))
    else:
        assert temporary_outputs[0].is_relative_to(working_directory / outpath)
        assert not temporary_outputs[0].exists()
    assert len(temporary_inputs) == 1
    assert not temporary_inputs[0].parent.exists()
    assert input_file.exists()
    with netCDF4.Dataset(input_file) as source, netCDF4.Dataset(output) as target:
        np.testing.assert_array_equal(target['tas'][:], source['tas'][:])
        assert target.mip_era.upper() == config['mip_era'].upper()
