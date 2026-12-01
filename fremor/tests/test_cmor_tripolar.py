"""
tests for fremor.cmor_tripolar.load_tripolar_grid
"""

from pathlib import Path
import json

import netCDF4
import numpy as np
import pytest

from fremor import cmor_helpers, cmor_tripolar
from fremor import cmor_run_subtool
from fremor.cmor_helpers import check_dataset_for_ocean_grid
from fremor.cmor_tripolar import load_tripolar_grid


# ---------------------------------------------------------------------------
# Default grid sizes used across tests
# ---------------------------------------------------------------------------

YH_SIZE = 4
XH_SIZE = 5


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _bronx_paths(base: Path, component: str = 'ocean_monthly'):
    """
    Return ``(data_nc, statics_nc)`` Path objects for a minimal FRE-bronx-style
    layout rooted at *base*.  The directory tree is created but the files are not.

    Layout::

        <base>/
        └── pp/
            └── ocean_monthly/
                ├── ocean_monthly.static.nc       <- statics_nc
                └── ts/monthly/5yr/
                    └── ocean_monthly.000101-000102.sos.nc   <- data_nc
    """
    pp_component = base / 'pp' / component
    ts_dir = pp_component / 'ts' / 'monthly' / '5yr'
    ts_dir.mkdir(parents=True, exist_ok=True)
    data_nc = ts_dir / f'{component}.000101-000102.sos.nc'
    statics_nc = pp_component / f'{component}.static.nc'
    return data_nc, statics_nc


def _make_mock_statics_nc(path: Path,
                          yh_size: int = YH_SIZE,
                          xh_size: int = XH_SIZE) -> None:
    """
    Write a minimal ocean-statics-like NetCDF file at *path* that contains
    the variables load_tripolar_grid expects:
    geolat, geolon, geolat_c, geolon_c, yh, xh, yq, xq.
    """
    yq_size = yh_size + 1
    xq_size = xh_size + 1

    ds = netCDF4.Dataset(str(path), 'w')
    ds.createDimension('yh', yh_size)
    ds.createDimension('xh', xh_size)
    ds.createDimension('yq', yq_size)
    ds.createDimension('xq', xq_size)

    # 1-D axis coordinates
    yh_var = ds.createVariable('yh', 'f4', ('yh',))
    yh_var[:] = np.linspace(-80, 80, yh_size)
    xh_var = ds.createVariable('xh', 'f4', ('xh',))
    xh_var[:] = np.linspace(-300, 60, xq_size)[:-1] + 180 / xh_size

    # q-point 1-D coordinates (one element longer each axis)
    yq_var = ds.createVariable('yq', 'f4', ('yq',))
    yq_var[:] = np.linspace(-90, 90, yq_size)
    xq_var = ds.createVariable('xq', 'f4', ('xq',))
    xq_var[:] = np.linspace(-300, 60, xq_size)

    for suffix, dims in [('', ('yh', 'xh')), ('_c', ('yq', 'xq')),
                         ('_u', ('yh', 'xq')), ('_v', ('yq', 'xh'))]:
        for prefix in ('geolat', 'geolon'):
            var = ds.createVariable(prefix + suffix, 'f4', dims)
            yy, xx = np.meshgrid(ds.variables[dims[0]][:], ds.variables[dims[1]][:],
                                 indexing='ij')
            var[:] = yy if prefix == 'geolat' else xx

    ds.close()


def _make_mock_data_nc(path: Path, yh_size: int = YH_SIZE, xh_size: int = XH_SIZE) -> None:
    """
    Write a minimal data NetCDF file that has yh/xh dimensions but
    no lat/lon yet (simulating a tripolar ocean file before statics injection).
    """
    ds = netCDF4.Dataset(str(path), 'w')
    ds.createDimension('yh', yh_size)
    ds.createDimension('xh', xh_size)
    ds.createDimension('nv', 2)
    # deliberately do NOT add lat/lon -- that's the job of load_tripolar_grid
    sos = ds.createVariable('sos', 'f4', ('yh', 'xh'))
    sos[:] = np.ones((yh_size, xh_size))
    yh_v = ds.createVariable('yh', 'f4', ('yh',))
    yh_v[:] = np.linspace(-80, 80, yh_size)
    xh_v = ds.createVariable('xh', 'f4', ('xh',))
    xh_v[:] = np.linspace(-300, 60, xh_size + 1)[:-1] + 180 / xh_size
    ds.close()


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------

class TestLoadTripolarGrid:
    """Tests for load_tripolar_grid using mock statics and data files."""

    def test_return_keys(self, tmp_path, monkeypatch):
        """
        The returned dict must contain exactly the eight expected coordinate keys.
        """
        # determine file locations first, then create them
        data_nc, statics_nc = _bronx_paths(tmp_path)
        _make_mock_statics_nc(statics_nc)
        _make_mock_data_nc(data_nc)

        # prevent the gold-statics lookup from touching /net2
        monkeypatch.setattr('fremor.cmor_tripolar.find_gold_ocean_statics_file', lambda **kw: None)

        ds = netCDF4.Dataset(str(data_nc), 'r+')
        result = load_tripolar_grid(ds=ds, netcdf_file=str(data_nc), prev_path=str(data_nc))
        ds.close()

        expected_keys = {'lat', 'lon', 'lat_bnds', 'lon_bnds', 'yh', 'xh', 'yh_bnds', 'xh_bnds'}
        assert set(result.keys()) == expected_keys

    def test_coordinates_written_into_ds(self, tmp_path, monkeypatch):
        """
        After calling load_tripolar_grid, ds should contain lat/lon and their bounds.
        """
        # determine file locations first, then create them
        data_nc, statics_nc = _bronx_paths(tmp_path)
        _make_mock_statics_nc(statics_nc, yh_size=YH_SIZE, xh_size=XH_SIZE)
        _make_mock_data_nc(data_nc, yh_size=YH_SIZE, xh_size=XH_SIZE)

        # prevent the gold-statics lookup from touching /net2
        monkeypatch.setattr('fremor.cmor_tripolar.find_gold_ocean_statics_file', lambda **kw: None)

        ds = netCDF4.Dataset(str(data_nc), 'r+')
        load_tripolar_grid(ds=ds, netcdf_file=str(data_nc), prev_path=str(data_nc))

        assert 'lat' in ds.variables
        assert 'lon' in ds.variables
        assert 'lat_bnds' in ds.variables
        assert 'lon_bnds' in ds.variables
        assert 'vertex' in ds.dimensions
        assert ds.variables['lat'].shape == (YH_SIZE, XH_SIZE)
        assert ds.variables['lat_bnds'].shape == (YH_SIZE, XH_SIZE, 4)
        ds.close()

    def test_raises_file_not_found_when_no_statics(self, tmp_path, monkeypatch):
        """
        When neither the gold archive nor the FRE-bronx fallback can locate a
        statics file, load_tripolar_grid should raise FileNotFoundError.
        """
        # determine file locations first, then create only the data file (no statics)
        data_nc, _statics_nc = _bronx_paths(tmp_path)
        _make_mock_data_nc(data_nc)
        # statics_nc is intentionally NOT created

        # prevent the gold-statics lookup from touching /net2
        monkeypatch.setattr('fremor.cmor_tripolar.find_gold_ocean_statics_file', lambda **kw: None)

        ds = netCDF4.Dataset(str(data_nc), 'r+')
        with pytest.raises(FileNotFoundError, match='statics file not found'):
            load_tripolar_grid(ds=ds, netcdf_file=str(data_nc), prev_path=str(data_nc))
        ds.close()

    def test_raises_value_error_on_inconsistent_hq_dims(self, tmp_path, monkeypatch):
        """
        If the statics file's q-point dimensions are not exactly hpoint+1,
        load_tripolar_grid should raise ValueError.
        """
        # data has yh=4, xh=5; correct q-point sizes would be yq=5, xq=6
        # deliberately build statics with wrong q-point sizes yq=3 and xq=4
        data_nc, statics_nc = _bronx_paths(tmp_path)
        _make_mock_data_nc(data_nc, yh_size=YH_SIZE, xh_size=XH_SIZE)

        # statics with mismatched q-point sizes: yq=3 (should be yq=5), xq=4 (should be xq=6)
        bad_yq, bad_xq = 3, 4
        ds_statics = netCDF4.Dataset(str(statics_nc), 'w')
        ds_statics.createDimension('yh', YH_SIZE)
        ds_statics.createDimension('xh', XH_SIZE)
        ds_statics.createDimension('yq', bad_yq)
        ds_statics.createDimension('xq', bad_xq)
        for name, dim in [('geolat', ('yh', 'xh')), ('geolon', ('yh', 'xh')),
                          ('geolat_c', ('yq', 'xq')), ('geolon_c', ('yq', 'xq'))]:
            shape = tuple(ds_statics.dimensions[d].size for d in dim)
            v = ds_statics.createVariable(name, 'f4', dim)
            v[:] = np.ones(shape)
        for name, dim in [('yh', 'yh'), ('xh', 'xh'), ('yq', 'yq'), ('xq', 'xq')]:
            v = ds_statics.createVariable(name, 'f4', (dim,))
            v[:] = np.arange(ds_statics.dimensions[dim].size, dtype='f4')
        ds_statics.close()

        # prevent the gold-statics lookup from touching /net2
        monkeypatch.setattr('fremor.cmor_tripolar.find_gold_ocean_statics_file', lambda **kw: None)

        ds = netCDF4.Dataset(str(data_nc), 'r+')
        with pytest.raises(ValueError, match='hpoint_dim != qpoint_dim-1'):
            load_tripolar_grid(ds=ds, netcdf_file=str(data_nc), prev_path=str(data_nc))
        ds.close()

    def test_load_tripolar_grid_gold_statics_fallback(self, monkeypatch, caplog):
        """
        Cover the exception block in load_tripolar_grid where the gold statics file
        cannot be found, forcing the FRE-bronx fallback warning.
        """
        # 1. Mock the gold lookup to explicitly raise a FileNotFoundError
        def mock_find_gold(*args, **kwargs):
            raise FileNotFoundError('simulated gold statics failure')

        monkeypatch.setattr(cmor_tripolar, 'find_gold_ocean_statics_file', mock_find_gold)

        # 2. Mock the fallback find_statics_file so the test doesn't crash
        # before we can verify the log output. Returning None hits the next raise.
        monkeypatch.setattr(cmor_tripolar, 'find_statics_file', lambda prev_path: None)

        # 3. Execute the function. We expect it to ultimately raise the
        # 'statics file not found.' error because our fallback also returned None.
        with pytest.raises(FileNotFoundError, match='statics file not found.'):
            cmor_tripolar.load_tripolar_grid(ds=None, netcdf_file='dummy.nc', prev_path='dummy_prev')

        # 4. Assert that the specific uncovered warning line was executed
        assert 'gold statics lookup raised simulated gold statics failure' in caplog.text
        assert 'trying FRE-bronx fallback' in caplog.text


@pytest.mark.parametrize('x_name,y_name,var_name', [
    ('xq', 'yh', 'tauuo'),
    ('xh', 'yq', 'tauvo'),
    ('xq', 'yq', 'tauuo'),
    pytest.param('xq', 'yh', 'uo', id='3d-uo-35-levels'),
])
@pytest.mark.parametrize('configured_statics', [False, True], ids=['legacy', 'selected'])
def test_staggered_tripolar_run(tmp_path, monkeypatch, cmip7_exp_config,
                               x_name, y_name, var_name, configured_statics):
    """Preserve native staggered data, including issue #220's 35-level uo example."""
    component = 'ocean_monthly_z' if var_name == 'uo' else 'ocean_monthly'
    data_nc, statics_nc = _bronx_paths(tmp_path, component)
    date_range = '000101-000512' if var_name == 'uo' else '000101-000102'
    data_nc = data_nc.with_name(f'{component}.{date_range}.{var_name}.nc')
    _make_mock_statics_nc(statics_nc)
    with netCDF4.Dataset(statics_nc) as statics, netCDF4.Dataset(data_nc, 'w') as ds:
        for name in (y_name, x_name):
            # FRE may omit the first boundary q-point retained by the statics.
            coords = statics.variables[name][1:] if name.endswith('q') \
                else statics.variables[name][:]
            ds.createDimension(name, len(coords))
            coord = ds.createVariable(name, 'f8', (name,))
            coord.axis = 'X' if name == x_name else 'Y'
            coord.units = 'degrees_east' if name == x_name else 'degrees_north'
            coord[:] = coords
        assert check_dataset_for_ocean_grid(ds)
        # Auxiliary coordinates must not override the science variable's staggering.
        for name in ('xh', 'xq', 'yh', 'yq'):
            if name not in ds.dimensions:
                coords = statics.variables[name][:]
                ds.createDimension(name, len(coords))
                ds.createVariable(name, 'f8', (name,))[:] = coords
        ds.createDimension('time', None)
        ds.createDimension('nv', 2)
        time = ds.createVariable('time', 'f8', ('time',))
        time.units = 'days since 0001-01-01'
        time.calendar = 'noleap'
        time.axis = 'T'
        month_lengths = np.tile([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], 5) \
            if var_name == 'uo' else [31, 28]
        edges = np.concatenate(([0], np.cumsum(month_lengths)))
        time_bounds = np.column_stack((edges[:-1], edges[1:]))
        time_values = time_bounds.mean(axis=1)
        time[:] = time_values
        time.bounds = 'time_bnds'
        ds.createVariable('time_bnds', 'f8', ('time', 'nv'))[:] = time_bounds
        dims = ('time', y_name, x_name)
        if var_name == 'uo':
            ds.createDimension('z_l', 35)
            depth = ds.createVariable('z_l', 'f8', ('z_l',))
            depth.axis = 'Z'
            depth.units = 'meters'
            depth.long_name = 'Depth at cell center'
            depth.positive = 'down'
            depth[:] = np.arange(35) * 10. + 5.
            dims = ('time', 'z_l', y_name, x_name)
        var = ds.createVariable(var_name, 'f4', dims, fill_value=1.e20)
        var.units = 'm s-1' if var_name == 'uo' else 'N m-2'
        var.cell_methods = ' '.join(
            f'{name}:{"point" if name.endswith("q") else "mean"}'
            for name in (x_name, y_name)) + \
            (' z_l:mean' if var_name == 'uo' else '') + ' time: mean'
        values = np.ma.array(np.arange(var.size, dtype='f4').reshape(var.shape) / 100_000)
        if var_name == 'uo':
            var.long_name = 'Sea Water X Velocity'
            var.standard_name = 'sea_water_x_velocity'
            var.missing_value = np.float32(1.e20)
            values[:, 12, 1, 2] = np.ma.masked
        var[:] = values

        suffix = {('xq', 'yh'): '_u', ('xh', 'yq'): '_v', ('xq', 'yq'): '_c'}[
            x_name, y_name]
        y_slice = slice(1, None) if y_name.endswith('q') else slice(None)
        x_slice = slice(1, None) if x_name.endswith('q') else slice(None)
        expected_lat = statics.variables['geolat' + suffix][y_slice, x_slice]
        expected_lon = statics.variables['geolon' + suffix][y_slice, x_slice] + 300

    table_path = Path('fremor/tests/test_files/cmip7-cmor-tables/tables/CMIP7_ocean.json').resolve()
    statics_options = {}
    if configured_statics:
        selected_dir = tmp_path / 'selected'
        selected_dir.mkdir()
        statics_nc = statics_nc.rename(selected_dir / 'chosen_grid.nc')
        monkeypatch.chdir(tmp_path)
        statics_options = {'ocean_statics_file': 'selected/chosen_grid.nc', 'ocean_statics_dir': 'cache'}
    else:
        monkeypatch.setattr(cmor_tripolar, 'find_gold_ocean_statics_file', lambda **kw: None)
    varlist = tmp_path / 'varlist.json'
    varlist.write_text(json.dumps({var_name: var_name}), encoding='utf-8')
    outdir = tmp_path / 'out'
    assert cmor_run_subtool(
        indir=str(data_nc.parent), json_var_list=str(varlist),
        json_table_config=str(table_path),
        json_exp_config=cmip7_exp_config, outdir=str(outdir),
        grid='native tripolar', grid_label='g010', nom_res='25 km',
        calendar_type='noleap', freq='monthly', **statics_options,
    ) == 0
    if configured_statics:
        cached = list((tmp_path / 'cache').rglob('chosen_grid.nc'))
        assert len(cached) == 1
        assert cached[0].read_bytes() == statics_nc.read_bytes()
    outputs = list(outdir.rglob(f'{var_name}_*.nc'))
    assert len(outputs) == 1
    assert not list((outdir / 'CMOR_tmp').rglob('*.nc'))
    assert not list((outdir / 'CMOR_tmp').glob('inputs-*'))
    assert data_nc.exists()
    assert statics_nc.exists()
    with netCDF4.Dataset(outputs[0]) as ds:
        np.testing.assert_array_equal(np.ma.getmaskarray(ds.variables[var_name][:]),
                                      np.ma.getmaskarray(values))
        np.testing.assert_array_equal(np.ma.filled(ds.variables[var_name][:], 0),
                                      values.filled(0))
        assert np.allclose(ds.variables['latitude'][:], expected_lat)
        assert np.allclose(ds.variables['longitude'][:], expected_lon)
        assert ds.variables['vertices_latitude'].shape == (*expected_lat.shape, 4)
        assert ds.variables['vertices_longitude'].shape == (*expected_lon.shape, 4)
        time = ds.variables['time']
        np.testing.assert_array_equal(
            netCDF4.num2date(time[:], time.units, time.calendar),
            netCDF4.num2date(time_values, 'days since 0001-01-01', 'noleap'))
        np.testing.assert_array_equal(
            netCDF4.num2date(ds.variables[time.bounds][:], time.units, time.calendar),
            netCDF4.num2date(time_bounds, 'days since 0001-01-01', 'noleap'))
        if var_name == 'uo':
            assert ds.variables['uo'].shape == (60, 35, YH_SIZE, XH_SIZE)
            depth = ds.variables[ds.variables['uo'].dimensions[1]]
            assert depth.standard_name == 'depth'
            assert depth.units == 'm'
            assert depth.positive == 'down'
            np.testing.assert_array_equal(depth[:], np.arange(35) * 10. + 5.)
            np.testing.assert_array_equal(
                ds.variables[depth.bounds][:],
                np.column_stack((np.arange(35) * 10., np.arange(1, 36) * 10.)))


@pytest.mark.parametrize('source_exists', [False, True], ids=['missing-source', 'copy-failure'])
def test_selected_ocean_statics_failure_does_not_fall_back(tmp_path, monkeypatch, source_exists):
    """explicit selection errors cannot silently switch the tripolar grid to Bronx statics"""
    def fail_fallback(_path):
        pytest.fail('must not fall back after an explicit statics selection fails')

    monkeypatch.setattr(cmor_tripolar, 'find_statics_file', fail_fallback)
    source = tmp_path / 'selected.nc'
    if source_exists:
        source.write_bytes(b'selected statics')

        def fail_copy(_source, _destination):
            raise PermissionError('selected statics could not be copied')

        monkeypatch.setattr(cmor_helpers.shutil, 'copy2', fail_copy)
    expected_error = PermissionError if source_exists else FileNotFoundError
    with pytest.raises(expected_error, match='selected'):
        load_tripolar_grid(
            ds=None, netcdf_file=str(tmp_path / 'input.nc'), prev_path='unused',
            ocean_statics_file=str(source),
            ocean_statics_dir=str(tmp_path / 'scratch'))


@pytest.mark.parametrize('x_name,y_name,latitude,longitude', [
    ('xq', 'yh', [0, 0, -90, -90], [-210, -30, -30, -210]),
    ('xh', 'yq', [-80, -80, -90, -90], [-120, -300, -300, -120]),
    ('xq', 'yq', [-80, -80, -90, -90], [-210, -30, -30, -210]),
])
def test_staggered_vertices_seam_and_boundary(tmp_path, x_name, y_name, latitude, longitude):
    """Western seam and southern boundary cells use the actual opposite stagger points."""
    statics_nc = tmp_path / 'static.nc'
    _make_mock_statics_nc(statics_nc, yh_size=2, xh_size=2)
    with netCDF4.Dataset(statics_nc) as ds:
        assert np.allclose(
            cmor_tripolar._staggered_vertices(ds, 'geolat', x_name, y_name)[0, 0], latitude)
        vertices = cmor_tripolar._staggered_vertices(ds, 'geolon', x_name, y_name)
        assert np.allclose(vertices[0, 0], longitude)
        if x_name == 'xq':
            assert np.array_equal(vertices[:, 0], vertices[:, -1])


@pytest.mark.parametrize('x_name,expected', [
    ('xh', [-120, 60, -300, -120]),
    ('xq', [-30, -210, -30, -210]),
])
def test_staggered_vertices_north_fold(tmp_path, x_name, expected):
    """North-facing cells cross the fold into the reflected last tracer row."""
    statics_nc = tmp_path / 'static.nc'
    _make_mock_statics_nc(statics_nc, yh_size=2, xh_size=2)
    with netCDF4.Dataset(statics_nc) as ds:
        vertices = cmor_tripolar._staggered_vertices(ds, 'geolon', x_name, 'yq')
        assert np.allclose(vertices[-1, 0], expected)


@pytest.mark.parametrize('mismatch', ['offset', 'spacing'])
def test_staggered_axis_rejects_mismatched_statics(tmp_path, mismatch):
    """A same-sized but geographically different grid cannot silently borrow the gold grid."""
    statics_nc = tmp_path / 'static.nc'
    data_nc = tmp_path / 'data.nc'
    _make_mock_statics_nc(statics_nc)
    with netCDF4.Dataset(statics_nc) as statics, netCDF4.Dataset(data_nc, 'w') as ds:
        values = statics.variables['xq'][:]
        if mismatch == 'offset':
            values += 1
        else:
            values[1] += 1
        ds.createDimension('xq', len(values))
        ds.createVariable('xq', 'f4', ('xq',))[:] = values
        with pytest.raises(ValueError, match='xq coordinates do not match'):
            cmor_tripolar._staggered_axis(ds, statics, 'xq')
