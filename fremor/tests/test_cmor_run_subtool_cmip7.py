"""
CMIP7-flavored tests for fremor.cmor_run_subtool

Each test mirrors a corresponding CMIP6 test in test_cmor_run_subtool.py but
targets the CMIP7 experiment-configuration JSON and CMIP7-format CMOR tables.
"""

from datetime import date, datetime
import json
from pathlib import Path
import subprocess
import shutil

import netCDF4
import numpy as np
import pytest

from fremor import cmor_mixer, cmor_run_subtool


# where are we? we're running pytest from the base directory of this repo
ROOTDIR = 'fremor/tests/test_files'

# setup- cmip/cmor variable table(s)
CMIP7_TABLE_REPO_PATH = \
    f'{ROOTDIR}/cmip7-cmor-tables'
TABLE_CONFIG = \
    f'{CMIP7_TABLE_REPO_PATH}/tables/CMIP7_ocean.json'

# explicit inputs to tool
GRID = 'regridded to FOO grid from native' #placeholder value
GRID_LABEL = 'g010'
NOM_RES = '100 km' #placeholder value

INDIR = f'{ROOTDIR}/ocean_sos_var_file'
VARLIST = f'{ROOTDIR}/varlist'
CMIP7_EXP_CONFIG = f'{ROOTDIR}/CMOR_CMIP7_input_example.json'
OUTDIR = f'{ROOTDIR}/outdir'
TMPDIR = f'{OUTDIR}/tmp'

# input file details. if calendar matches data, the dates should be preserved or equiv.
DATETIMES_INPUTFILE='199301-199302'
FILENAME = f'reduced_ocean_monthly_1x1deg.{DATETIMES_INPUTFILE}.sos'
FULL_INPUTFILE=f'{INDIR}/{FILENAME}.nc'
CALENDAR_TYPE = 'julian'

# determined by cmor_run_subtool
YYYYMMDD = date.today().strftime('%Y%m%d')

# CMIP7 output path follows output_path_template:
# <activity_id><source_id><experiment_id><member_id><variable_id><branding_suffix><grid_label>
CMOR_CREATES_DIR = \
    f'CMIP/GFDL-ESM4p5/historical/r3i1p1f3/sos/tavg-u-hxy-sea/{GRID_LABEL}'
FULL_OUTPUTDIR = \
    f'{OUTDIR}/{CMOR_CREATES_DIR}'
FULL_OUTPUTFILE = \
    f'{FULL_OUTPUTDIR}/sos_tavg-u-hxy-sea_mon_glb_{GRID_LABEL}_GFDL-ESM4p5_historical_r3i1p1f3_{DATETIMES_INPUTFILE}.nc'

# CMIP7-required global attributes that must be present in CMOR output
# note: CMIP7 uses 'table_info' instead of 'table_id'
CMIP7_REQUIRED_GLOBAL_ATTRS = [
    'variable_id', 'mip_era', 'table_info',
    'experiment_id', 'institution_id', 'source_id'
]


def _assert_dtypes_match(ds_in, ds_out, in_var_name, out_var_name):
    """
    helper: assert that the science variable dtype is preserved between
    the input netCDF file and the CMORized output file.
    """
    in_dtype = ds_in.variables[in_var_name][:].dtype
    out_dtype = ds_out.variables[out_var_name][:].dtype
    assert in_dtype == out_dtype, (
        f'{in_var_name} input dtype {in_dtype} differs from '
        f'{out_var_name} CMOR output dtype {out_dtype}'
    )


def _assert_data_matches(ds_in, ds_out, in_var_name='sos'):
    """
    helper: assert that science variable data, coordinate data, and shapes
    are preserved between input and CMOR output datasets.
    """
    # the science variable data must be preserved exactly
    assert np.array_equal(ds_in.variables[in_var_name][:], ds_out.variables['sos'][:]), \
        'sos data values differ between input and CMOR output'

    # coordinate data must be preserved
    assert np.allclose(ds_in.variables['lat'][:], ds_out.variables['lat'][:]), \
        'latitude data differs between input and CMOR output'
    assert np.allclose(ds_in.variables['lon'][:], ds_out.variables['lon'][:]), \
        'longitude data differs between input and CMOR output'
    assert np.allclose(ds_in.variables['time'][:], ds_out.variables['time'][:]), \
        'time data differs between input and CMOR output'

    # variable shapes must be preserved
    assert ds_in.variables[in_var_name][:].shape == ds_out.variables['sos'][:].shape, \
        'sos data shape differs between input and CMOR output'

    # dtype must be preserved through CMORization
    _assert_dtypes_match(ds_in, ds_out, in_var_name, 'sos')


def _assert_metadata_matches(ds_in, ds_out, in_var_name='sos'):
    """
    helper: assert that CMIP7-required global attributes are present and that
    key variable-level metadata is preserved between input and CMOR output datasets.
    """
    # CMOR output must contain CMIP7-required global attributes
    for required_attr in CMIP7_REQUIRED_GLOBAL_ATTRS:
        assert required_attr in ds_out.ncattrs(), \
            f'CMOR output missing required global attribute {required_attr}'

    # CMIP7 uses 'table_info' instead of 'table_id'
    assert 'table_info' in ds_out.ncattrs(), \
        'CMOR output missing table_info attribute (CMIP7-specific)'
    assert 'table_id' not in ds_out.ncattrs(), \
        'CMOR output should not have table_id for CMIP7 (uses table_info instead)'

    # science variable standard_name and long_name must be preserved
    assert ds_in.variables[in_var_name].standard_name == ds_out.variables['sos'].standard_name, \
        'sos standard_name differs between input and CMOR output'
    assert ds_in.variables[in_var_name].long_name == ds_out.variables['sos'].long_name, \
        'sos long_name differs between input and CMOR output'

    # _FillValue and missing_value must be preserved
    assert ds_in.variables[in_var_name]._FillValue == ds_out.variables['sos']._FillValue, \
        'sos _FillValue differs between input and CMOR output' # pylint: disable=protected-access
    assert ds_in.variables[in_var_name].missing_value == ds_out.variables['sos'].missing_value, \
        'sos missing_value differs between input and CMOR output'


# ---------------------------------------------------------------------------
# CMIP7 table repo setup
# ---------------------------------------------------------------------------
def test_setup_cmip7_cmor_table_repo():
    """
    setup routine, make sure the recursively cloned CMIP7 tables exist
    """
    assert all( [ Path(CMIP7_TABLE_REPO_PATH).exists(),
                  Path(TABLE_CONFIG).exists()
                  ] )


# ---------------------------------------------------------------------------
# CMIP7 case 1: basic CMORization run
# ---------------------------------------------------------------------------
def test_setup_fre_cmor_run_subtool_cmip7(capfd):
    """
    The routine generates a netCDF file from an ascii (cdl) file. It also checks for a ncgen
    output file from prev pytest runs, removes it if it's present, and ensures the new file is
    created without error. (CMIP7 version)
    """
    ncgen_input = f'{ROOTDIR}/reduced_ascii_files/{FILENAME}.cdl'
    ncgen_output = f'{ROOTDIR}/ocean_sos_var_file/{FILENAME}.nc'

    Path(ncgen_output).parent.mkdir(parents=True, exist_ok=True)
    if Path(ncgen_output).exists():
        Path(ncgen_output).unlink()
    assert Path(ncgen_input).exists()

    ex = [ 'ncgen3', '-k', 'netCDF-4', '-o', ncgen_output, ncgen_input ]

    sp = subprocess.run(ex, check = True)

    assert all( [ sp.returncode == 0, Path(ncgen_output).exists() ] )
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case1(capfd):
    """
    fre cmor run, CMIP7 test-use case
    """

    cmor_run_subtool(
        indir = INDIR,
        json_var_list = VARLIST,
        json_table_config = TABLE_CONFIG,
        json_exp_config = CMIP7_EXP_CONFIG,
        outdir = OUTDIR,
        run_one_mode = True,
        grid_label = GRID_LABEL,
        grid = GRID,
        nom_res = NOM_RES,
        calendar_type = CALENDAR_TYPE
    )

    assert all( [ Path(FULL_OUTPUTFILE).exists(),
                  Path(FULL_INPUTFILE).exists() ] )
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case1_output_compare_data(capfd):
    """
    I/O data-only comparison of CMIP7 test case1
    """
    print(f'FULL_OUTPUTFILE={FULL_OUTPUTFILE}')
    print(f'FULL_INPUTFILE={FULL_INPUTFILE}')

    with netCDF4.Dataset(FULL_INPUTFILE) as ds_in, \
         netCDF4.Dataset(FULL_OUTPUTFILE) as ds_out:
        # file formats should differ: CMOR converts input to NETCDF4_CLASSIC
        assert ds_in.file_format != ds_out.file_format, \
            f'expected file formats to differ, got input={ds_in.file_format}, output={ds_out.file_format}'

        _assert_data_matches(ds_in, ds_out)
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case1_output_compare_metadata(capfd):
    """
    I/O metadata-only comparison of CMIP7 test case1
    """
    print(f'FULL_OUTPUTFILE={FULL_OUTPUTFILE}')
    print(f'FULL_INPUTFILE={FULL_INPUTFILE}')

    with netCDF4.Dataset(FULL_INPUTFILE) as ds_in, \
         netCDF4.Dataset(FULL_OUTPUTFILE) as ds_out:
        # CMOR processing should add/change global attributes
        assert set(ds_in.ncattrs()) != set(ds_out.ncattrs()), \
            'expected global attributes to differ between input and CMOR output'

        _assert_metadata_matches(ds_in, ds_out)
    _out, _err = capfd.readouterr()


# ---------------------------------------------------------------------------
# CMIP7 case 2: differing local vs target variable names
# ---------------------------------------------------------------------------
FILENAME_DIFF = \
    f'reduced_ocean_monthly_1x1deg.{DATETIMES_INPUTFILE}.sosV2.nc'
FULL_INPUTFILE_DIFF = \
    f'{INDIR}/{FILENAME_DIFF}'
VARLIST_DIFF = \
    f'{ROOTDIR}/varlist_local_target_vars_differ'

def test_setup_fre_cmor_run_subtool_cmip7_case2(capfd):
    """
    make a copy of the input file to the slightly different name.
    checks for outputfile from prev pytest runs, removes it if it's present.
    this routine also checks to make sure the desired input file is present (CMIP7 version)
    """

    if Path(OUTDIR).exists():
        try:
            shutil.rmtree(OUTDIR)
        except OSError as exc:
            print(f'WARNING: OUTDIR={OUTDIR} could not be removed: {exc}')

    # make a copy of the usual test file, always recreating so the variable rename is fresh.
    if Path(FULL_INPUTFILE_DIFF).exists():
        Path(FULL_INPUTFILE_DIFF).unlink()
    # copy and rename the variable inside from 'sos' to 'sosV2' using netCDF4,
    # so that local_var='sosV2' matches the variable name in the file per new semantics.
    with netCDF4.Dataset(str(FULL_INPUTFILE), 'r') as src, \
         netCDF4.Dataset(str(FULL_INPUTFILE_DIFF), 'w') as dst:
        for name, dim in src.dimensions.items():
            dst.createDimension(name, None if dim.isunlimited() else len(dim))
        for name, var in src.variables.items():
            out_name = 'sosV2' if name == 'sos' else name
            out_var = dst.createVariable(out_name, var.datatype, var.dimensions)
            out_var.setncatts({k: var.getncattr(k) for k in var.ncattrs()})
            out_var[:] = var[:]
        dst.setncatts({k: src.getncattr(k) for k in src.ncattrs()})
    assert Path(FULL_INPUTFILE_DIFF).exists()
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case2(capfd):
    """
    fre cmor run, CMIP7 test-use case2
    """

    cmor_run_subtool(
        indir = INDIR,
        json_var_list = VARLIST_DIFF,
        json_table_config = TABLE_CONFIG,
        json_exp_config = CMIP7_EXP_CONFIG,
        outdir = OUTDIR,
        run_one_mode = True,
        grid_label = GRID_LABEL,
        grid = GRID,
        nom_res = NOM_RES,
        calendar_type = CALENDAR_TYPE
    )

    # check we ran on the right input file and output was created.
    assert all( [ Path(FULL_OUTPUTFILE).exists(),
                  Path(FULL_INPUTFILE_DIFF).exists() ] )
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case2_output_compare_data(capfd):
    """
    I/O data-only comparison of CMIP7 test case2
    """
    print(f'FULL_OUTPUTFILE={FULL_OUTPUTFILE}')
    print(f'FULL_INPUTFILE_DIFF={FULL_INPUTFILE_DIFF}')

    with netCDF4.Dataset(FULL_INPUTFILE_DIFF) as ds_in, \
         netCDF4.Dataset(FULL_OUTPUTFILE) as ds_out:
        # file formats should differ: CMOR converts input to NETCDF4_CLASSIC
        assert ds_in.file_format != ds_out.file_format, \
            f'expected file formats to differ, got input={ds_in.file_format}, output={ds_out.file_format}'

        _assert_data_matches(ds_in, ds_out, in_var_name='sosV2')
    _out, _err = capfd.readouterr()

def test_fre_cmor_run_subtool_cmip7_case2_output_compare_metadata(capfd):
    """
    I/O metadata-only comparison of CMIP7 test case2
    """
    print(f'FULL_OUTPUTFILE={FULL_OUTPUTFILE}')
    print(f'FULL_INPUTFILE_DIFF={FULL_INPUTFILE_DIFF}')

    with netCDF4.Dataset(FULL_INPUTFILE_DIFF) as ds_in, \
         netCDF4.Dataset(FULL_OUTPUTFILE) as ds_out:
        # CMOR processing should add/change global attributes
        assert set(ds_in.ncattrs()) != set(ds_out.ncattrs()), \
            'expected global attributes to differ between input and CMOR output'

        _assert_metadata_matches(ds_in, ds_out, in_var_name='sosV2')
    _out, _err = capfd.readouterr()


# ---------------------------------------------------------------------------
# CMIP7 error handling tests
# ---------------------------------------------------------------------------
def test_cmor_run_subtool_cmip7_raise_value_error():
    """
    test that ValueError raised when required args are absent (CMIP7 version)
    """
    with pytest.raises(ValueError):
        cmor_run_subtool( indir = None,
                          json_var_list = None,
                          json_table_config = None,
                          json_exp_config = None,
                          outdir = None )

def test_fre_cmor_run_subtool_cmip7_no_exp_config():
    """
    fre cmor run, exception, json_exp_config DNE (CMIP7 version)
    """

    with pytest.raises(FileNotFoundError):
        cmor_run_subtool(
            indir = INDIR,
            json_var_list = VARLIST_DIFF,
            json_table_config = TABLE_CONFIG,
            json_exp_config = 'DOES NOT EXIST',
            outdir = OUTDIR
        )

def test_fre_cmor_run_subtool_cmip7_empty_varlist():
    """
    fre cmor run, exception, variable list is empty (CMIP7 version)
    """
    varlist_empty = f'{ROOTDIR}/empty_varlist'

    with pytest.raises(ValueError):
        cmor_run_subtool(
            indir = INDIR,
            json_var_list = varlist_empty,
            json_table_config = TABLE_CONFIG,
            json_exp_config = CMIP7_EXP_CONFIG,
            outdir = OUTDIR
        )

def test_fre_cmor_run_subtool_cmip7_opt_var_name_not_in_table():
    """
    fre cmor run, exception, opt_var_name not in CMIP7 table
    """

    with pytest.raises(ValueError):
        cmor_run_subtool(
            indir = INDIR,
            json_var_list = VARLIST,
            json_table_config = TABLE_CONFIG,
            json_exp_config = CMIP7_EXP_CONFIG,
            outdir = OUTDIR,
            opt_var_name='zzzz_nonexistent_var'
        )


def test_fre_cmor_run_subtool_cmip7_opt_var_name_selects_varlist_mapping(
        tmp_path, monkeypatch):
    """Selecting a local variable preserves its mapped CMIP7 target and excludes other entries."""
    varlist = tmp_path / 'varlist.json'
    varlist.write_text('{"LWP": "sos", "other": "sos"}', encoding='utf-8')
    captured = {}

    def capture_vars_to_run(vars_to_run, *_args, **_kwargs):
        captured['vars_to_run'] = vars_to_run
        return 0

    monkeypatch.setattr(cmor_mixer, 'cmorize_all_variables_in_dir', capture_vars_to_run)

    result = cmor_run_subtool(
        indir=INDIR,
        json_var_list=str(varlist),
        json_table_config=TABLE_CONFIG,
        json_exp_config=CMIP7_EXP_CONFIG,
        outdir=str(tmp_path / 'outdir'),
        opt_var_name='LWP',
    )

    assert result == 0
    assert captured['vars_to_run'] == {'LWP': 'sos'}


@pytest.fixture(name='cmip7_plev19_wind')
def _make_cmip7_plev19_wind(tmp_path):
    """Build a monthly FRE wind file missing the CMIP7 area qualifier."""
    indir = tmp_path / 'input'
    indir.mkdir()
    input_file = indir / 'atmos_cmip.186901-186902.ucomp.nc'
    bounds = [[0, 31], [31, 59]]
    plev19 = [100000, 92500, 85000, 70000, 60000, 50000, 40000, 30000, 25000,
              20000, 15000, 10000, 7000, 5000, 3000, 2000, 1000, 500, 100]
    values = np.arange(2 * 19 * 2 * 2, dtype=np.float32).reshape(2, 19, 2, 2)
    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('bnds', 2)
        for name, axis, axis_units, coords in [
            ('time', 'T', 'days since 1869-01-01 00:00:00', np.mean(bounds, axis=1)),
            ('plev19', 'Z', 'Pa', plev19),
            ('lat', 'Y', 'degrees_N', [-45, 45]),
            ('lon', 'X', 'degrees_E', [90, 270]),
        ]:
            ds.createDimension(name, len(coords))
            coord = ds.createVariable(name, 'f8', (name,))
            coord.axis = axis
            coord.units = axis_units
            coord[:] = coords
        ds['time'].calendar = 'julian'
        for name, cell_bounds in [
            ('time', bounds), ('lat', [[-90, 0], [0, 90]]), ('lon', [[0, 180], [180, 360]]),
        ]:
            ds[name].bounds = f'{name}_bnds'
            ds.createVariable(f'{name}_bnds', 'f8', (name, 'bnds'))[:] = cell_bounds
        wind = ds.createVariable('ucomp', 'f4', ('time', 'plev19', 'lat', 'lon'),
                                 fill_value=1.e20)
        wind.units = 'm/s'
        wind.standard_name = 'eastward_wind'
        wind.cell_methods = 'time: mean'
        wind[:] = values

    varlist = tmp_path / 'varlist.json'
    varlist.write_text(json.dumps({'ucomp': 'ua', 'other': 'ta'}), encoding='utf-8')
    return input_file, values, {
        'indir': str(indir),
        'json_var_list': str(varlist),
        'json_table_config': f'{CMIP7_TABLE_REPO_PATH}/tables/CMIP7_atmos.json',
        'json_exp_config': CMIP7_EXP_CONFIG,
        'outdir': str(tmp_path / 'output'),
        'opt_var_name': 'ucomp',
        'freq': 'monthly',
    }


@pytest.mark.parametrize('selection', ['flag', 'inline', 'inline_no_varlist', 'varlist', 'varlist_batch'])
def test_explicit_brand_cmorizes_plev19_without_input_mask(cmip7_plev19_wind, caplog, tmp_path,
                                                          selection):
    """An explicit p19 brand recovers monthly ua without editing the pp file."""
    input_file, values, run_kwargs = cmip7_plev19_wind
    assert cmor_run_subtool(**run_kwargs) == 1
    assert 'none survived disambiguation filtering' in caplog.text

    config = json.loads(Path(run_kwargs['json_exp_config']).read_text(encoding='utf-8'))
    config['mip_era'] = 'cmip7'
    exp_config = tmp_path / 'experiment.json'
    exp_config.write_text(json.dumps(config), encoding='utf-8')
    run_kwargs['json_exp_config'] = str(exp_config)
    brand = 'tavg-p19-hxy-air'
    if selection in ('inline', 'inline_no_varlist'):
        alias = 'wind_u' if selection == 'inline' else 'ua'
        with netCDF4.Dataset(input_file, 'r+') as ds:
            ds.renameVariable('ucomp', alias)
        input_file = input_file.rename(input_file.with_name(f'atmos_cmip.186901-186902.{alias}.nc'))
        run_kwargs['opt_var_name'] = f'{alias}_{brand}'
        if selection == 'inline':
            Path(run_kwargs['json_var_list']).write_text('{"wind_u": "ua"}', encoding='utf-8')
        else:
            run_kwargs['json_var_list'] = None
    elif selection in ('varlist', 'varlist_batch'):
        Path(run_kwargs['json_var_list']).write_text(
            json.dumps({'ucomp': f'ua_{brand}'}), encoding='utf-8')
        if selection == 'varlist_batch':
            run_kwargs['opt_var_name'] = None
    else:
        run_kwargs['brand'] = brand

    original = input_file.read_bytes()
    assert cmor_run_subtool(**run_kwargs) == 0
    outputs = list(Path(run_kwargs['outdir']).rglob('*.nc'))
    assert len(outputs) == 1
    assert outputs[0].name.startswith(f'ua_{brand}_')
    with netCDF4.Dataset(outputs[0]) as ds:
        np.testing.assert_array_equal(ds['ua'][:], values)
        assert ds['ua'].shape == (2, 19, 2, 2)
        assert 'time: mean where air' in ds['ua'].cell_methods
    assert input_file.read_bytes() == original

    caplog.clear()
    assert cmor_run_subtool(**run_kwargs, skip_existing=True) == 0
    assert 'skipped 1 of 1 input file(s)' in caplog.text


@pytest.mark.parametrize('brand,attrs,message', [
    ('tavg-p39-hy-air', {}, 'expected 3 dimensions, got 4'),
    ('tavg-al-hxy-u', {}, "input vertical dimension 'plev19'"),
    ('tavg-p19-hxy-air', {'cell_methods': 'time: sum'}, 'temporal cell methods'),
    ('tavg-p19-hxy-air', {'cell_methods': 'time: mean where land'}, 'masking suffix air'),
    ('tavg-p19-hxy-air', {'standard_name': 'northward_wind'}, 'standard_name'),
    ('tavg-p19-hxy-air', {'units': ''}, 'input has no units value'),
])
def test_explicit_brand_rejects_incompatible_input(cmip7_plev19_wind, caplog,
                                                   brand, attrs, message):
    """An explicit brand does not override conflicting dimensions or metadata."""
    input_file, _, run_kwargs = cmip7_plev19_wind
    with netCDF4.Dataset(input_file, 'r+') as ds:
        ds['ucomp'].setncatts(attrs)
    with pytest.raises(ValueError, match=message):
        cmor_run_subtool(**run_kwargs, brand=brand)
    assert message in caplog.text
    assert not list(Path(run_kwargs['outdir']).rglob('*.nc'))


def test_explicit_brand_does_not_relabel_incompatible_units(cmip7_plev19_wind):
    """Pass the source units to CMOR rather than labeling them as the table units."""
    input_file, _, run_kwargs = cmip7_plev19_wind
    with netCDF4.Dataset(input_file, 'r+') as ds:
        ds['ucomp'].units = 'K'
    with pytest.raises(ValueError, match='could not CMORize'):
        cmor_run_subtool(**run_kwargs, brand='tavg-p19-hxy-air')
    outdir = Path(run_kwargs['outdir'])
    assert not list(outdir.glob('CMIP/**/*.nc'))
    assert any('cmor and user units are incompatible' in log.read_text(encoding='utf-8')
               for log in (outdir / 'CMOR_tmp').rglob('*.log'))


@pytest.mark.parametrize('selection', ['flag', 'inline', 'varlist'])
def test_explicit_brand_rejects_unknown_table_entry(cmip7_plev19_wind, selection):
    """Reject a variable/brand pair not declared by the selected MIP table."""
    _, _, run_kwargs = cmip7_plev19_wind
    brand = 'tavg-p99-hxy-air'
    if selection == 'flag':
        run_kwargs['brand'] = brand
    elif selection == 'inline':
        run_kwargs['opt_var_name'] = f'ucomp_{brand}'
    else:
        Path(run_kwargs['json_var_list']).write_text(
            json.dumps({'ucomp': f'ua_{brand}'}), encoding='utf-8')
        run_kwargs['opt_var_name'] = None
    with pytest.raises(ValueError, match='ua_tavg-p99-hxy-air.*not in the target MIP table'):
        cmor_run_subtool(**run_kwargs)


def test_explicit_brand_reports_missing_input_variable_files(cmip7_plev19_wind, caplog):
    """Do not report a successful retry when only unrelated files are present."""
    input_file, _, run_kwargs = cmip7_plev19_wind
    input_file.rename(input_file.with_name('atmos_cmip.186901-186902.other.nc'))
    with pytest.raises(ValueError, match="no input files for 'ucomp'"):
        cmor_run_subtool(**run_kwargs, brand='tavg-p19-hxy-air')
    assert "no input files for 'ucomp'" in caplog.text


@pytest.mark.parametrize('bad_input', [False, True])
def test_varlist_applies_brand_and_reduction_per_variable(cmip7_plev19_wind, monkeypatch, bad_input):
    """A pinned source does not select the brand of any other mappings in a bulk run."""
    _, _, run_kwargs = cmip7_plev19_wind
    run_kwargs['opt_var_name'] = None
    Path(run_kwargs['json_var_list']).write_text(json.dumps({
        'wind_u': 'eastward_wind_tavg-p19-hxy-air',
        'wind_v': {'name': 'va_tavg-p39-hy-air', 'reduce': 'zonal_mean'},
        'temp': 'ta',
    }), encoding='utf-8')
    load_json = cmor_mixer.get_json_file_data

    def load_test_table(path):
        data = load_json(path)
        if Path(path).name == 'CMIP7_atmos.json':
            entries = data['variable_entry']
            entries['eastward_wind_tavg-p19-hxy-air'] = entries.pop('ua_tavg-p19-hxy-air')
        return data

    monkeypatch.setattr(cmor_mixer, 'get_json_file_data', load_test_table)
    seen = []

    def cmorize(_indir, target_var, local_var, *_args, brand=None, reduce=None, **_kwargs):
        seen.append((local_var, target_var, brand, reduce))
        if bad_input and local_var == 'wind_u':
            raise ValueError('incompatible input')

    monkeypatch.setattr(cmor_mixer, 'cmorize_target_var_files', cmorize)
    if bad_input:
        with pytest.raises(ValueError, match="'wind_u' with brand 'tavg-p19-hxy-air': incompatible input"):
            cmor_run_subtool(**run_kwargs)
    else:
        assert cmor_run_subtool(**run_kwargs) == 0
    assert seen == [
        ('wind_u', 'eastward_wind', 'tavg-p19-hxy-air', None),
        ('wind_v', 'va', 'tavg-p39-hy-air', 'zonal_mean'),
        ('temp', 'ta', None, None),
    ]


@pytest.mark.parametrize('source', ['flag', 'varlist'])
def test_explicit_brand_rejects_conflicting_selections(cmip7_plev19_wind, source):
    """Two explicit sources must not silently override one another."""
    _, _, run_kwargs = cmip7_plev19_wind
    run_kwargs['opt_var_name'] = 'ucomp_tavg-p39-hy-air'
    if source == 'flag':
        run_kwargs['brand'] = 'tavg-p19-hxy-air'
    else:
        Path(run_kwargs['json_var_list']).write_text('{"ucomp": "ua_tavg-p19-hxy-air"}', encoding='utf-8')
    with pytest.raises(ValueError, match="conflicting CMIP7 brands for 'ucomp'"):
        cmor_run_subtool(**run_kwargs)


@pytest.mark.parametrize('mip_era', ['CMIP6', 'cmip6plus'])
def test_explicit_brand_rejects_non_cmip7(cmip7_plev19_wind, tmp_path, mip_era):
    """Explicit branding is unavailable in other MIP eras."""
    _, _, run_kwargs = cmip7_plev19_wind
    exp_config = tmp_path / 'experiment.json'
    exp_config.write_text(json.dumps({'mip_era': mip_era}), encoding='utf-8')
    run_kwargs['json_exp_config'] = str(exp_config)
    with pytest.raises(ValueError, match='only supported for CMIP7'):
        cmor_run_subtool(**run_kwargs, brand='tavg-p19-hxy-air')


def _write_dust_input(input_file):
    """Write a monthly lat-lon aerosol field with its wavelength supplied by a FRE comment."""
    units = 'days since 1850-01-01 00:00:00'
    bounds = []
    midpoints = []
    for month in range(1, 13):
        start = datetime(1869, month, 1)
        stop = datetime(1870, 1, 1) if month == 12 else datetime(1869, month + 1, 1)
        bounds.append((start, stop))
        midpoints.append(start + (stop - start) / 2)

    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('time', 12)
        ds.createDimension('lat', 2)
        ds.createDimension('lon', 2)
        ds.createDimension('bnds', 2)

        lat = ds.createVariable('lat', 'f8', ('lat',))
        lat.axis = 'Y'
        lat.units = 'degrees_N'
        lat.bounds = 'lat_bnds'
        lat[:] = [-45.0, 45.0]
        lat_bnds = ds.createVariable('lat_bnds', 'f8', ('lat', 'bnds'))
        lat_bnds[:] = [[-90.0, 0.0], [0.0, 90.0]]

        lon = ds.createVariable('lon', 'f8', ('lon',))
        lon.axis = 'X'
        lon.units = 'degrees_E'
        lon.bounds = 'lon_bnds'
        lon[:] = [90.0, 270.0]
        lon_bnds = ds.createVariable('lon_bnds', 'f8', ('lon', 'bnds'))
        lon_bnds[:] = [[0.0, 180.0], [180.0, 360.0]]

        time = ds.createVariable('time', 'f8', ('time',))
        time.axis = 'T'
        time.units = units
        time.calendar = 'julian'
        time.bounds = 'time_bnds'
        time[:] = netCDF4.date2num(midpoints, units, calendar='julian')
        time_bnds = ds.createVariable('time_bnds', 'f8', ('time', 'bnds'))
        time_bnds[:] = netCDF4.date2num(bounds, units, calendar='julian')

        aerosol = ds.createVariable('od550dust', 'f4', ('time', 'lat', 'lon'),
                                    fill_value=1.0e20)
        aerosol.long_name = 'Dust aod at 550nm'
        aerosol.units = '1'
        aerosol.missing_value = np.float32(1.0e20)
        aerosol.comment = 'wavelength: 550 nm'
        aerosol.cell_methods = 'time: mean'
        aerosol.cell_measures = 'area: area'
        aerosol.standard_name = (
            'atmosphere_optical_thickness_due_to_dust_ambient_aerosol_particles'
        )
        aerosol[:] = 0.1
        ds.external_variables = 'area'


@pytest.mark.parametrize('reduce', [None, 'zonal_mean'])
def test_fre_cmor_run_subtool_cmip7_scalar_wavelength_dimension(tmp_path, reduce):
    """Preview and write agree on the brand and keep the wavelength even if longitude is reduced."""
    indir = tmp_path / 'indir'
    indir.mkdir()
    input_file = indir / 'aerosol.186901-186912.od550dust.nc'
    _write_dust_input(input_file)
    table_path = Path(CMIP7_TABLE_REPO_PATH) / 'tables' / 'CMIP7_aerosol.json'
    table = json.loads(table_path.read_text(encoding='utf-8'))
    if reduce:
        # The published table only has the gridded entry. Add a zonal counterpart in a private copy.
        original = table['variable_entry']['od550dust_tavg-u-hxy-u']
        table['variable_entry']['od550dust_tavg-u-hy-u'] = {
            **original, 'dimensions': [dim for dim in original['dimensions'] if dim != 'longitude']}
        shutil.copytree(table_path.parent, tmp_path / 'tables')
        (tmp_path / 'tables-cvs').symlink_to((table_path.parent.parent / 'tables-cvs').resolve())
        table_path = tmp_path / 'tables' / table_path.name
        table_path.write_text(json.dumps(table), encoding='utf-8')
    prefix = cmor_mixer.expected_output_prefix(str(input_file), 'od550dust', 'od550dust',
                                               table, str(table_path), 'CMIP7', reduce)
    assert prefix == ('od550dust_tavg-u-hy-u_' if reduce else 'od550dust_tavg-u-hxy-u_')
    varlist = tmp_path / 'varlist.json'
    varlist.write_text(json.dumps({'od550dust': {'name': 'od550dust', 'reduce': reduce}}), encoding='utf-8')
    outdir = tmp_path / 'outdir'

    result = cmor_run_subtool(
        indir=str(indir),
        json_var_list=str(varlist),
        json_table_config=str(table_path),
        json_exp_config=CMIP7_EXP_CONFIG,
        outdir=str(outdir),
        run_one_mode=True,
        opt_var_name='od550dust',
        grid=GRID,
        grid_label=GRID_LABEL,
        nom_res=NOM_RES,
        start='1869',
        stop='1869',
        calendar_type=CALENDAR_TYPE,
    )

    assert result == 0
    outputs = [path for path in outdir.rglob('*.nc') if path.name.startswith('od550dust_')]
    assert len(outputs) == 1 and outputs[0].name.startswith(prefix)
    with netCDF4.Dataset(outputs[0]) as ds_out:
        assert 'wavelength' in ds_out.variables
        assert ds_out.variables['wavelength'].ndim == 0
        assert np.isclose(ds_out.variables['wavelength'].getValue(), 550.0)
        assert ds_out.variables['wavelength'].units == 'nm'
        assert ds_out.variables['od550dust'].coordinates == 'wavelength'
        assert ('lon' in ds_out.variables['od550dust'].dimensions) == (reduce is None)


@pytest.mark.parametrize('cell_methods,has_bounds', [
    ('time: point', False),
    ('area: mean time:   point', True),
])
def test_fre_cmor_run_subtool_cmip7_time_point(tmp_path, cell_methods, has_bounds):
    """Instantaneous near-surface winds retain their timestamps, not time bounds."""
    indir = tmp_path / 'indir'
    indir.mkdir()
    input_file = indir / 'atmos.1929010100-1929010118.v_ref.nc'
    times = np.arange(4) / 4
    values = np.arange(16, dtype=np.float32).reshape(4, 2, 2)
    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('time', None)
        ds.createDimension('bnds', 2)
        for name, axis, units, coords, bounds in [
            ('lat', 'Y', 'degrees_N', [-45, 45], [[-90, 0], [0, 90]]),
            ('lon', 'X', 'degrees_E', [90, 270], [[0, 180], [180, 360]]),
        ]:
            ds.createDimension(name, 2)
            coord = ds.createVariable(name, 'f8', (name,))
            coord.axis = axis
            coord.units = units
            coord.bounds = f'{name}_bnds'
            coord[:] = coords
            ds.createVariable(f'{name}_bnds', 'f8', (name, 'bnds'))[:] = bounds
        time = ds.createVariable('time', 'f8', ('time',))
        time.units = 'days since 1929-01-01 00:00:00'
        time.calendar = 'julian'
        time.axis = 'T'
        time[:] = times
        if has_bounds:
            time.bounds = 'time_bnds'
            ds.createVariable('time_bnds', 'f8', ('time', 'bnds'))[:] = np.column_stack(
                (times - 0.125, times + 0.125))
        wind = ds.createVariable('v_ref', 'f4', ('time', 'lat', 'lon'), fill_value=1.e20)
        wind.units = 'm/s'
        wind.long_name = 'meridional wind component at 10 m'
        wind.cell_methods = cell_methods
        wind.missing_value = np.float32(1.e20)
        wind[:] = values

    varlist = tmp_path / 'varlist.json'
    varlist.write_text(json.dumps({'v_ref': 'vas'}), encoding='utf-8')
    outdir = tmp_path / 'outdir'
    assert cmor_run_subtool(
        indir=str(indir), json_var_list=str(varlist),
        json_table_config=f'{CMIP7_TABLE_REPO_PATH}/tables/CMIP7_atmos.json',
        json_exp_config=CMIP7_EXP_CONFIG, outdir=str(outdir),
        run_one_mode=True, opt_var_name='v_ref', grid=GRID,
        grid_label=GRID_LABEL, nom_res=NOM_RES, calendar_type=CALENDAR_TYPE,
        freq='6hr',
    ) == 0
    outputs = list(outdir.rglob('vas_*.nc'))
    assert len(outputs) == 1
    assert 'vas_tpt-h10m-hxy-u_' in outputs[0].name
    with netCDF4.Dataset(outputs[0]) as ds_out:
        assert np.array_equal(ds_out.variables['vas'][:], values)
        assert ds_out.variables['height'].getValue() == 10.0
        time_out = ds_out.variables['time']
        assert 'bounds' not in time_out.ncattrs()
        assert 'time_bnds' not in ds_out.variables
        assert np.array_equal(
            netCDF4.date2num(netCDF4.num2date(time_out[:], time_out.units,
                                             time_out.calendar),
                             'days since 1929-01-01 00:00:00', calendar='julian'),
            times,
        )
        assert 'time: point' in ds_out.variables['vas'].cell_methods
