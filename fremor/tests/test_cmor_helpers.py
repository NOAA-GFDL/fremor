"""
tests for fremor helper functions in cmor_helpers
"""

import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

import netCDF4
import cmor

from fremor import cmor_helpers
from fremor.cmor_constants import CMOR_EXIT_CTL, CMOR_EXIT_CTL_BY_ERA
from fremor.cmor_helpers import ( find_statics_file, print_data_minmax, variable_grid_label,
                                  find_gold_ocean_statics_file,
                                  get_iso_datetime_ranges, iso_to_bronx_chunk,
                                  create_tmp_dir, get_json_file_data,
                                  get_bronx_freq_from_mip_table,
                                  filter_brands, get_vertical_dimension,
                                  from_ds_get_this, resolve_mip_era_table_resource,
                                  find_ps_companion, resolve_cmip7_brand,
                                  resolve_input_file_brand )

def test_iso_to_bronx_chunk():
    """ tests value error raising by iso_to_bronx_chunk """
    with pytest.raises(ValueError,
                       match='problem with converting to bronx chunk from the cmor chunk. check cmor_yamler.py'):
        iso_to_bronx_chunk('foo')

def test_find_statics_file_success(tmp_path):
    """ what happens when no statics file is found given a bronx directory structure """
    mock_root = tmp_path / 'mock_archive'
    bronx_subpath = ('USER/CMIP7/ESM4/DEV/ESM4.5v01_om5b04_piC/'
                     'gfdl.ncrc5-intel23-prod-openmp/pp/ocean_monthly')

    target_file = mock_root / bronx_subpath / 'ts/monthly/5yr/ocean_monthly.000101-000102.sos.nc'
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.touch()
    assert target_file.exists()

    expected_answer_statics_file = mock_root / bronx_subpath / 'ocean_monthly.static.nc'
    expected_answer_statics_file.parent.mkdir(parents=True, exist_ok=True)
    expected_answer_statics_file.touch()
    assert expected_answer_statics_file.exists()

    statics_file = find_statics_file( bronx_file_path = str(target_file) )
    assert Path(statics_file).exists()
    assert statics_file == str(expected_answer_statics_file)


def test_find_statics_file_nothing_found():
    """ what happens when a statics file is found given a bronx directory structure """
    statics_file = find_statics_file(
        bronx_file_path = 'fremor/tests/test_files/ascii_files/' + \
                          'mock_archive/USER/CMIP7/ESM4/DEV/ESM4.5v01_om5b04_piC/' + \
                          'gfdl.ncrc5-intel23-prod-openmp/pp/land/ts/monthly/5yr/land.000101-000512.lai.nc' )
    assert statics_file is None


def test_print_data_minmax_no_exception_case1():
    """ checks to make sure this doesn't raise an exception """
    print_data_minmax(None, None)

def test_print_data_minmax_no_exception_case2():
    """ checks to make sure this doesn't raise an exception """
    print_data_minmax(np.ma.core.MaskedArray( data=(0, 10, 20, 30) ), None)

def test_print_data_minmax_no_exception_case3():
    """ checks to make sure this doesn't raise an exception """
    print_data_minmax(np.ma.core.MaskedArray( data=(0, 10, 20, 30) ), 'foo')


# ---- find_gold_ocean_statics_file tests ----

_GOLD_OCEAN_FILE_STUB = 'OM5_025/ocean_mosaic/ocean_static.nc'


def _patch_gold_archive(monkeypatch, archive_root):
    ''' redirect only the archive location and gold-file path constants '''
    monkeypatch.setattr(cmor_helpers, 'ARCHIVE_GOLD_DATA_DIR', str(archive_root))
    monkeypatch.setattr(cmor_helpers, 'CMIP7_GOLD_OCEAN_FILE_STUB', _GOLD_OCEAN_FILE_STUB)


def test_find_gold_ocean_statics_file_none_arg(tmp_path, monkeypatch, caplog):
    """ put_copy_here=None should return None immediately """
    archive_root = tmp_path / 'archive'
    archive_file = archive_root / _GOLD_OCEAN_FILE_STUB
    archive_file.parent.mkdir(parents=True)
    archive_file.touch()
    _patch_gold_archive(monkeypatch, archive_root)

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        result = find_gold_ocean_statics_file(put_copy_here=None)

    assert result is None
    assert 'put_copy_here is None, cannot stage gold ocean statics file' in caplog.text


def test_find_gold_ocean_statics_file_archive_missing(tmp_path, monkeypatch, caplog):
    """a missing archive file warns and returns None without creating a local copy"""
    archive_root = tmp_path / 'archive'
    archive_root.mkdir()
    _patch_gold_archive(monkeypatch, archive_root)
    staging_dir = tmp_path / 'staging'

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        result = find_gold_ocean_statics_file(put_copy_here=str(staging_dir))

    assert result is None
    assert not staging_dir.exists()
    assert 'gold archive file does not exist' in caplog.text


def test_find_gold_ocean_statics_file_copies_and_reuses_archive_file(tmp_path, monkeypatch, caplog):
    """the archive file is copied under its mirrored path, then reused on a later call"""
    archive_root = tmp_path / 'archive'
    archive_file = archive_root / _GOLD_OCEAN_FILE_STUB
    archive_file.parent.mkdir(parents=True)
    archive_file.write_bytes(b'gold ocean statics')
    _patch_gold_archive(monkeypatch, archive_root)
    staging_dir = tmp_path / 'staging'

    copied_file = find_gold_ocean_statics_file(put_copy_here=str(staging_dir))
    expected_file = staging_dir / Path(_GOLD_OCEAN_FILE_STUB)

    assert copied_file == str(expected_file)
    assert expected_file.read_bytes() == b'gold ocean statics'

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        reused_file = find_gold_ocean_statics_file(put_copy_here=str(staging_dir))

    assert reused_file == copied_file
    assert 'a previous copy of the ocean statics file exists' in caplog.text


def test_find_gold_ocean_statics_file_preserves_destination_directory(tmp_path, monkeypatch):
    """a directory at the destination must not be deleted to make room for a file"""
    archive_root = tmp_path / 'archive'
    archive_file = archive_root / _GOLD_OCEAN_FILE_STUB
    archive_file.parent.mkdir(parents=True)
    archive_file.write_bytes(b'gold ocean statics')
    _patch_gold_archive(monkeypatch, archive_root)
    staging_dir = tmp_path / 'staging'
    destination = staging_dir / Path(_GOLD_OCEAN_FILE_STUB)
    destination.mkdir(parents=True)
    (destination / 'stale').touch()

    with pytest.raises(IsADirectoryError, match='staging destination is a directory'):
        find_gold_ocean_statics_file(put_copy_here=str(staging_dir))

    assert (destination / 'stale').is_file()


@pytest.mark.parametrize('has_previous_copy', [False, True])
def test_find_gold_ocean_statics_file_reports_copy_failure(tmp_path, monkeypatch, has_previous_copy):
    """a failed transfer propagates and leaves no partial file for a later run to reuse"""
    archive_root = tmp_path / 'archive'
    archive_file = archive_root / _GOLD_OCEAN_FILE_STUB
    archive_file.parent.mkdir(parents=True)
    archive_file.write_bytes(b'gold ocean statics')
    _patch_gold_archive(monkeypatch, archive_root)
    staging_dir = tmp_path / 'staging'
    destination = staging_dir / _GOLD_OCEAN_FILE_STUB
    if has_previous_copy:
        find_gold_ocean_statics_file(put_copy_here=str(staging_dir))
        archive_file.write_bytes(b'changed source must refresh the cache')

    def fail_copy(_source, destination):
        Path(destination).write_bytes(b'partial')
        raise PermissionError('copy failed')

    monkeypatch.setattr(cmor_helpers.shutil, 'copy2', fail_copy)
    with pytest.raises(PermissionError, match='copy failed'):
        find_gold_ocean_statics_file(put_copy_here=str(staging_dir))

    cached_files = [path for path in staging_dir.rglob('*') if path.is_file()]
    assert cached_files == ([destination] if has_previous_copy else [])
    if has_previous_copy:
        assert destination.read_bytes() == b'gold ocean statics'


def test_selected_ocean_statics_cache_tracks_source(tmp_path):
    """same-name sources get distinct cached copies; changed sources refresh their own copy"""
    sources = [tmp_path / name / 'ocean_static.nc' for name in ('grid_a', 'grid_b')]
    cached = []
    for index, source in enumerate(sources):
        source.parent.mkdir()
        source.write_bytes(f'grid {index}'.encode())
        cached.append(Path(find_gold_ocean_statics_file(
            put_copy_here=str(tmp_path / 'scratch'), gold_file=str(source))))
        assert cached[-1].read_bytes() == source.read_bytes()
    assert cached[0] != cached[1]

    sources[0].write_bytes(b'updated grid 0')
    assert find_gold_ocean_statics_file(
        put_copy_here=str(tmp_path / 'scratch'), gold_file=str(sources[0])) == str(cached[0])
    assert cached[0].read_bytes() == b'updated grid 0'
    assert cached[1].read_bytes() == b'grid 1'


@pytest.mark.parametrize('is_directory', [False, True])
def test_selected_ocean_statics_must_be_a_file(tmp_path, is_directory):
    """an explicit missing or directory-valued source must fail rather than select another grid"""
    source = tmp_path / 'selected.nc'
    if is_directory:
        source.mkdir()
    with pytest.raises(FileNotFoundError, match='selected tripolar ocean statics file is not a file'):
        find_gold_ocean_statics_file(put_copy_here=str(tmp_path / 'scratch'), gold_file=str(source))


# ---- get_iso_datetime_ranges with stop_yr ----

# helper filenames that look like FRE-bronx time-series files
_SAMPLE_FILENAMES = [
    'ocean_monthly.19900101-19941231.sos.nc',
    'ocean_monthly.19950101-19991231.sos.nc',
    'ocean_monthly.20000101-20041231.sos.nc',
    'ocean_monthly.20050101-20091231.sos.nc',
    'ocean_monthly.20100101-20141231.sos.nc',
]


def test_get_iso_datetime_ranges_no_filter():
    """ all 5 date ranges should appear when start/stop are None """
    result = []
    get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                            iso_daterange_arr=result)
    assert len(result) == 5
    assert '19900101-19941231' in result
    assert '20100101-20141231' in result


def test_get_iso_datetime_ranges_with_stop():
    """ only date ranges whose end-year <= 2004 should survive """
    result = []
    get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                            iso_daterange_arr=result,
                            stop='2004')
    # ranges ending in 1994, 1999, 2004 qualify; 2009, 2014 do not
    assert '19900101-19941231' in result
    assert '19950101-19991231' in result
    assert '20000101-20041231' in result
    assert '20050101-20091231' not in result
    assert '20100101-20141231' not in result
    assert len(result) == 3


def test_get_iso_datetime_ranges_with_start():
    """ only date ranges whose start-year >= 2000 should survive """
    result = []
    get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                            iso_daterange_arr=result,
                            start='2000')
    assert '19900101-19941231' not in result
    assert '19950101-19991231' not in result
    assert '20000101-20041231' in result
    assert '20050101-20091231' in result
    assert '20100101-20141231' in result
    assert len(result) == 3


def test_get_iso_datetime_ranges_with_start_and_stop():
    """ start=1995 stop=2004 should give exactly two ranges """
    result = []
    get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                            iso_daterange_arr=result,
                            start='1995',
                            stop='2004')
    assert result == ['19950101-19991231', '20000101-20041231']


def test_get_iso_datetime_ranges_none_arr_raises():
    """ passing iso_daterange_arr=None should raise ValueError """
    with pytest.raises(ValueError, match='requires the list'):
        get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                                iso_daterange_arr=None)


def test_get_iso_datetime_ranges_no_matches_raises():
    """ if the filter excludes everything, ValueError should be raised """
    result = []
    with pytest.raises(ValueError, match='length 0'):
        get_iso_datetime_ranges(var_filenames=_SAMPLE_FILENAMES,
                                iso_daterange_arr=result,
                                start='2050',
                                stop='2060')


# ---- create_tmp_dir tests ----

def test_create_tmp_dir_success(tmp_path):
    """ create_tmp_dir should create a tmp/ subdirectory and return its path """
    result = create_tmp_dir(outdir=str(tmp_path))
    assert Path(result).is_dir()
    assert result.endswith('/CMOR_tmp')


def test_create_tmp_dir_with_exp_config(tmp_path):
    """ when json_exp_config has an outpath key, a subdirectory should also be created """
    exp_config = tmp_path / 'exp_config.json'
    exp_config.write_text(json.dumps({'outpath': 'CMIP7/output'}))
    result = create_tmp_dir(outdir=str(tmp_path), json_exp_config=str(exp_config))
    assert Path(result).is_dir()
    assert Path(result, 'CMIP7/output').is_dir()


def test_create_tmp_dir_oserror():
    """ create_tmp_dir should raise OSError when directory creation fails """
    # /dev/null is not a directory; we can't mkdir inside it
    with pytest.raises(OSError, match='problem creating tmp output directory'):
        create_tmp_dir(outdir='/dev/null/impossible_path')


# ---- get_json_file_data tests ----

def test_get_json_file_data_success(tmp_path):
    """ should load and return JSON content """
    f = tmp_path / 'data.json'
    payload = {'key': 'value', 'num': 42}
    f.write_text(json.dumps(payload))
    assert get_json_file_data(str(f)) == payload


def test_get_json_file_data_nonexistent():
    """ should raise FileNotFoundError for a missing file """
    with pytest.raises(FileNotFoundError,
                       match=re.escape("[Errno 2] No such file or directory: '/nonexistent/path/file.json'")):
        get_json_file_data('/nonexistent/path/file.json')


def test_get_json_file_data_invalid_json(tmp_path):
    """ should raise FileNotFoundError (wrapping JSONDecodeError) for invalid JSON """
    f = tmp_path / 'bad.json'
    f.write_text('NOT JSON {{{{')
    with pytest.raises(json.JSONDecodeError):
        get_json_file_data(str(f))

def test_get_json_file_data_actually_dir(tmp_path):
    """ should raise general Exception (not the other two errors) """
    f = tmp_path / 'actually_gonna_be_a_dir.json'
    f.mkdir(parents=True)
    with pytest.raises(Exception):
        get_json_file_data(str(f))

# ---- get_bronx_freq_from_mip_table tests ----

def test_get_bronx_freq_from_mip_table_success(tmp_path):
    """ should return the bronx-equivalent frequency for a valid table """
    table = {
        'variable_entry': {
            'sos': {'frequency': 'mon', 'other': 'stuff'}
        }
    }
    f = tmp_path / 'Omon.json'
    f.write_text(json.dumps(table))
    assert get_bronx_freq_from_mip_table(str(f)) == 'monthly'

def test_get_bronx_freq_from_mip_table_no_freq(tmp_path):
    """ should raise bronx-equivalent frequency for a valid table """
    table = {
        'variable_entry': {
            'sos': {'other': 'stuff'}
        }
    }
    f = tmp_path / 'Omon.json'
    f.write_text(json.dumps(table))
    with pytest.raises(KeyError,
                       match='no frequency in table under variable_entry. this may be a CMIP7 table.'):
        get_bronx_freq_from_mip_table(str(f))

def test_get_bronx_freq_from_mip_table_invalid_freq(tmp_path):
    """ should raise KeyError when the table frequency is not a valid MIP frequency """
    table = {
        'variable_entry': {
            'sos': {'frequency': 'bogus_freq'}
        }
    }
    f = tmp_path / 'Obogus.json'
    f.write_text(json.dumps(table))
    with pytest.raises(KeyError, match='not a valid MIP frequency'):
        get_bronx_freq_from_mip_table(str(f))

## ---- update_outpath tests ----
#
#def test_update_outpath_none_json_path():
#    """ should raise ValueError when json_file_path is None """
#    with pytest.raises(ValueError):
#        update_outpath(None, '/some/output/path')
#
#
#def test_update_outpath_none_output_path(tmp_path):
#    """ should raise ValueError when output_file_path is None """
#    f = tmp_path / 'exp.json'
#    f.write_text(json.dumps({'outpath': '/old/path'}))
#    with pytest.raises(ValueError):
#        update_outpath(str(f), None)


# ---- filter_brands tests ----

def _make_mip_var_cfgs(var_brands_dims, standard_names=None):
    """helper: build a minimal mip_var_cfgs dict from {mip_key: dims_string} pairs

    ``standard_names`` is an optional {mip_key: standard_name} dict; entries not
    present there default to a placeholder that won't match any input standard_name.
    """
    standard_names = standard_names or {}
    return {
        'variable_entry': {
            k: {
                'dimensions': v,
                'standard_name': standard_names.get(k, 'unset_standard_name'),
            }
            for k, v in var_brands_dims.items()
        }
    }


def test_filter_brands_time_filter_selects_mean():
    """ brand with time (mean) should be selected when input has time_bnds """
    mip = _make_mip_var_cfgs({
        'sos_mean-2d':  'longitude latitude time',
        'sos_inst-2d':  'longitude latitude time1',
    })
    result = filter_brands(
        brands=['mean-2d', 'inst-2d'],
        target_var='sos',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
    )
    assert result == 'mean-2d'


def test_filter_brands_time_filter_selects_inst():
    """ brand with time1 (instantaneous) should be selected when input lacks time_bnds """
    mip = _make_mip_var_cfgs({
        'sos_mean-2d':  'longitude latitude time',
        'sos_inst-2d':  'longitude latitude time1',
    })
    result = filter_brands(
        brands=['mean-2d', 'inst-2d'],
        target_var='sos',
        mip_var_cfgs=mip,
        has_time_bnds=False,
        input_vert_dim=0,
    )
    assert result == 'inst-2d'


def test_filter_brands_vertical_filter():
    """ vertical filter should select the brand whose MIP dims contain the expected vert dim """
    mip = _make_mip_var_cfgs({
        'temp_mean-3d-native-sea': 'longitude latitude olevel time',
        'temp_mean-2d':            'longitude latitude time',
    })
    result = filter_brands(
        brands=['mean-3d-native-sea', 'mean-2d'],
        target_var='temp',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim='z_l',
    )
    assert result == 'mean-3d-native-sea'


def test_filter_brands_all_eliminated():
    """ should raise ValueError when all brands are filtered out """
    mip = _make_mip_var_cfgs({
        'sos_a': 'longitude latitude time1',
        'sos_b': 'longitude latitude time1',
    })
    with pytest.raises(ValueError, match='none survived'):
        filter_brands(
            brands=['a', 'b'],
            target_var='sos',
            mip_var_cfgs=mip,
            has_time_bnds=True,
            input_vert_dim=0,
        )


def test_filter_brands_multiple_remain():
    """ should raise ValueError when multiple brands survive filtering """
    mip = _make_mip_var_cfgs({
        'sos_a': 'longitude latitude time',
        'sos_b': 'longitude latitude time',
    })
    with pytest.raises(ValueError, match='remain for sos'):
        filter_brands(
            brands=['a', 'b'],
            target_var='sos',
            mip_var_cfgs=mip,
            has_time_bnds=True,
            input_vert_dim=0,
        )


def test_filter_brands_standard_name_filter():
    """ standard_name filter should select the brand whose MIP standard_name matches the input's """
    mip = _make_mip_var_cfgs(
        {
            'ts_tavg-u-hxy-is':  'longitude latitude time',
            'ts_tavg-u-hxy-lnd': 'longitude latitude time',
            'ts_tavg-u-hxy-u':   'longitude latitude time',
        },
        standard_names={
            'ts_tavg-u-hxy-is':  'sea_ice_surface_temperature',
            'ts_tavg-u-hxy-lnd': 'surface_temperature_where_land',
            'ts_tavg-u-hxy-u':   'surface_temperature',
        },
    )
    result = filter_brands(
        brands=['tavg-u-hxy-is', 'tavg-u-hxy-lnd', 'tavg-u-hxy-u'],
        target_var='ts',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        standard_name='surface_temperature',
    )
    assert result == 'tavg-u-hxy-u'


def test_filter_brands_skips_standard_name_after_primary_filter_selects_brand():
    """A primary match wins even if its standard_name differs from the MIP entry."""
    mip = _make_mip_var_cfgs(
        {
            'tas_tavg-u-hxy-lnd': 'longitude latitude time',
            'tas_tpt-u-hxy-u': 'longitude latitude time1',
        },
        standard_names={
            'tas_tavg-u-hxy-lnd': 'surface_temperature_where_land',
            'tas_tpt-u-hxy-u': 'surface_temperature',
        },
    )

    assert filter_brands(
        brands=['tavg-u-hxy-lnd', 'tpt-u-hxy-u'],
        target_var='tas',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        cell_methods='time: mean area: mean where land',
        standard_name='surface_temperature',
    ) == 'tavg-u-hxy-lnd'


def test_filter_brands_standard_name_filter_none_match():
    """ should raise ValueError when standard_name filter eliminates all remaining brands """
    mip = _make_mip_var_cfgs(
        {
            'ts_tavg-u-hxy-is':  'longitude latitude time',
            'ts_tavg-u-hxy-lnd': 'longitude latitude time',
        },
        standard_names={
            'ts_tavg-u-hxy-is':  'sea_ice_surface_temperature',
            'ts_tavg-u-hxy-lnd': 'surface_temperature_where_land',
        },
    )
    with pytest.raises(ValueError, match='none survived'):
        filter_brands(
            brands=['tavg-u-hxy-is', 'tavg-u-hxy-lnd'],
            target_var='ts',
            mip_var_cfgs=mip,
            has_time_bnds=True,
            input_vert_dim=0,
            standard_name='surface_temperature',
        )


def _make_mock_dataset(dims_info):
    """
    Build a minimal mock netCDF4-like dataset for get_vertical_dimension tests.

    ``dims_info`` is a dict mapping dim name → attribute dict (or None for no attrs).
    Returns an object with a ``variables`` dict containing a single variable 'var'
    whose dimensions are the keys of ``dims_info``.
    """
    dimensions = {}
    for name, attrs in dims_info.items():
        variable = MagicMock()
        attrs = attrs or {}
        variable.ncattrs.return_value = list(attrs)
        for attr_name, value in attrs.items():
            setattr(variable, attr_name, value)
        dimensions[name] = variable

    dataset = MagicMock()
    dataset.variables = {'var': SimpleNamespace(dimensions=tuple(dims_info))}
    dataset.__getitem__.side_effect = dimensions.__getitem__
    return dataset


def test_get_vertical_dimension_axis_z():
    """
    detects vertical dim via standard 'axis' == 'Z' attribute
    """
    ds = _make_mock_dataset({'lev': {'axis': 'Z'}, 'time': {'axis': 'T'}})
    assert get_vertical_dimension(ds, 'var') == 'lev'


def test_get_vertical_dimension_cartesian_axis_z():
    """
    detects vertical dim via 'cartesian_axis' == 'Z' when 'axis' is absent
    """
    ds = _make_mock_dataset({'pfull': {'cartesian_axis': 'Z'}, 'time': {'axis': 'T'}})
    assert get_vertical_dimension(ds, 'var') == 'pfull'


def test_get_vertical_dimension_no_vert_dim():
    """
    returns 0 when no vertical dimension is present
    """
    ds = _make_mock_dataset({'time': {'axis': 'T'}, 'lat': {'axis': 'Y'}})
    assert get_vertical_dimension(ds, 'var') == 0


def test_get_vertical_dimension_landuse():
    """
    returns 'landuse' dimension directly without checking axis attr
    """
    ds = _make_mock_dataset({'landuse': None, 'time': {'axis': 'T'}})
    assert get_vertical_dimension(ds, 'var') == 'landuse'
# ---- from_ds_get_this dtype tests ----

@pytest.mark.parametrize('var_name', ['lat', 'lon', 'lat_bnds', 'lon_bnds'])
def test_from_ds_get_this_missing_optional_coordinate(tmp_path, caplog, var_name):
    """Expected missing coordinates keep their message without an ERROR or traceback."""
    with netCDF4.Dataset(tmp_path / 'input.nc', 'w') as ds:
        with caplog.at_level('INFO', logger='fremor.cmor_helpers'):
            assert from_ds_get_this(ds, var_name) is None
    assert f'{var_name} not found' in caplog.text
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == 'INFO'
    assert caplog.records[0].exc_info is None


@pytest.mark.parametrize('var_name', ['lat', 'sos'])
def test_from_ds_get_this_read_failure_still_logs_error(caplog, var_name):
    """Read failures remain errors even when the variable is an optional coordinate."""
    ds = MagicMock()
    ds.variables = {var_name: MagicMock()}
    ds.__getitem__.side_effect = OSError('cannot read variable')
    assert from_ds_get_this(ds, var_name) is None
    assert caplog.records[0].levelname == 'ERROR'
    assert caplog.records[0].exc_info is not None
    assert 'cannot read variable' in caplog.text


@pytest.mark.parametrize('nc_dtype,np_dtype', [
    ('f4', np.float32),
    ('f8', np.float64),
])
def test_from_ds_get_this_preserves_dtype(tmp_path, nc_dtype, np_dtype):
    """from_ds_get_this must preserve the variable's native dtype."""
    nc_file = tmp_path / 'test.nc'
    with netCDF4.Dataset(str(nc_file), 'w') as ds:
        ds.createDimension('x', 4)
        v = ds.createVariable('myvar', nc_dtype, ('x',))
        v[:] = np.array([1, 2, 3, 4], dtype=np_dtype)

    with netCDF4.Dataset(str(nc_file), 'r') as ds:
        result = from_ds_get_this(from_ds=ds, var_name='myvar')

    assert result.dtype == np_dtype


@pytest.mark.parametrize('nc_dtype,np_dtype', [
    ('f4', np.float32),
    ('f8', np.float64),
])
def test_dtype_preserved_through_cmorize_roundtrip(tmp_path, nc_dtype, np_dtype):
    """Input dtype must survive a CMORize round-trip (read → write → read back)."""
    input_nc  = tmp_path / 'input.nc'
    output_nc = tmp_path / 'output.nc'
    data = np.array([1.0, 2.0, 3.0, 4.0], dtype=np_dtype)

    # write input file
    with netCDF4.Dataset(str(input_nc), 'w') as ds:
        ds.createDimension('x', data.size)
        v = ds.createVariable('myvar', nc_dtype, ('x',))
        v[:] = data

    # simulate cmor round-trip: read with from_ds_get_this, store to a new file
    with netCDF4.Dataset(str(input_nc), 'r') as ds:
        arr = from_ds_get_this(from_ds=ds, var_name='myvar')

    with netCDF4.Dataset(str(output_nc), 'w') as ds_out:
        ds_out.createDimension('x', arr.size)
        v_out = ds_out.createVariable('myvar', arr.dtype, ('x',))
        v_out[:] = arr

    # read back the CMORized output and confirm dtype is unchanged
    with netCDF4.Dataset(str(output_nc), 'r') as ds_out:
        result = from_ds_get_this(from_ds=ds_out, var_name='myvar')

    assert result.dtype == np_dtype


## ---- resolve_mip_era_table_resource tests ----

TEST_FILES = Path(__file__).parent / 'test_files'


def test_resolve_mip_era_table_resource_cmip6plus_grids_is_unusable():
    """ mip-cmor-tables' Auxillary_files/MIP_grids.json has no Header, so cmor.set_table
        cannot use it -- the resolver must say so instead of handing it over """
    table = TEST_FILES / 'mip-cmor-tables' / 'Tables' / 'MIP_OPmon.json'
    with pytest.raises(FileNotFoundError, match='could not find a usable CMIP6PLUS grids table'):
        resolve_mip_era_table_resource(str(table), 'CMIP6PLUS', 'grids')


def test_resolve_mip_era_table_resource_cmip6plus_grids_stand_in(tmp_path):
    """ a CMIP6 grids table dropped next to the CMIP6Plus tables is picked up """
    (tmp_path / 'MIP_OPmon.json').write_text('{}')
    cmip6_grids = TEST_FILES / 'cmip6-cmor-tables' / 'Tables' / 'CMIP6_grids.json'
    (tmp_path / 'CMIP6_grids.json').write_text(cmip6_grids.read_text())
    result = resolve_mip_era_table_resource(str(tmp_path / 'MIP_OPmon.json'), 'CMIP6PLUS', 'grids')
    assert Path(result) == (tmp_path / 'CMIP6_grids.json').resolve()


def test_resolve_mip_era_table_resource_cmip6_grids():
    """ CMIP6 keeps everything in Tables/ """
    table = TEST_FILES / 'cmip6-cmor-tables' / 'Tables' / 'CMIP6_Omon.json'
    result = resolve_mip_era_table_resource(str(table), 'CMIP6', 'grids')
    assert Path(result) == (TEST_FILES / 'cmip6-cmor-tables' / 'Tables' / 'CMIP6_grids.json').resolve()


def test_resolve_mip_era_table_resource_cmip7_grids():
    """ CMIP7 keeps its auxiliary tables with the variable tables """
    table = TEST_FILES / 'cmip7-cmor-tables' / 'tables' / 'CMIP7_ocean.json'
    result = resolve_mip_era_table_resource(str(table), 'CMIP7', 'grids')
    assert Path(result) == (TEST_FILES / 'cmip7-cmor-tables' / 'tables' / 'CMIP7_grids.json').resolve()


def test_resolve_mip_era_table_resource_fallback(tmp_path):
    """ a flattened CMIP6Plus table set, with MIP_grids.json next to the variable tables """
    (tmp_path / 'MIP_OPmon.json').write_text('{}')
    (tmp_path / 'MIP_grids.json').write_text(json.dumps({'Header': {'table_id': 'Table grids'}}))
    result = resolve_mip_era_table_resource(str(tmp_path / 'MIP_OPmon.json'), 'cmip6plus', 'grids')
    assert Path(result) == (tmp_path / 'MIP_grids.json').resolve()


def test_resolve_mip_era_table_resource_not_found(tmp_path):
    """ every candidate name is reported when none of them exist """
    (tmp_path / 'MIP_OPmon.json').write_text('{}')
    with pytest.raises(FileNotFoundError, match='could not find a usable CMIP6PLUS grids table'):
        resolve_mip_era_table_resource(str(tmp_path / 'MIP_OPmon.json'), 'CMIP6PLUS', 'grids')


def test_resolve_mip_era_table_resource_bad_inputs(tmp_path):
    """ unrecognized mip_era and resource both raise ValueError """
    table = str(tmp_path / 'MIP_OPmon.json')
    with pytest.raises(ValueError, match='unrecognized mip_era'):
        resolve_mip_era_table_resource(table, 'CMIP5', 'grids')
    with pytest.raises(ValueError, match='unrecognized resource'):
        resolve_mip_era_table_resource(table, 'CMIP6PLUS', 'not_a_resource')


## ---- per-era CMOR exit control ----

def test_cmor_exit_ctl_by_era():
    """ CMIP6Plus must not run with CMOR_EXIT_ON_WARNING: every mip-cmor-tables table carries a
        version_metadata section CMOR's table loader warns about, and under EXIT_ON_WARNING
        that warning is fatal, so no CMIP6Plus table could ever be loaded """
    assert CMOR_EXIT_CTL_BY_ERA['CMIP6PLUS'] == cmor.CMOR_EXIT_ON_MAJOR
    assert CMOR_EXIT_CTL_BY_ERA['CMIP6'] == CMOR_EXIT_CTL
    assert CMOR_EXIT_CTL_BY_ERA['CMIP7'] == CMOR_EXIT_CTL


# ---------------------------------------------------------------------------
# variable_grid_label: global/zonal means get the CV's own grid label
# ---------------------------------------------------------------------------

_TEST_FILES = Path(__file__).parent / 'test_files'


def _cmip6_entry(table, var):
    table_path = _TEST_FILES / 'cmip6-cmor-tables' / 'Tables' / f'CMIP6_{table}.json'
    return json.loads(table_path.read_text(encoding='utf-8'))['variable_entry'][var]


def _cmip7_entry(realm, key):
    table_path = _TEST_FILES / 'cmip7-cmor-tables' / 'tables' / f'CMIP7_{realm}.json'
    return json.loads(table_path.read_text(encoding='utf-8'))['variable_entry'][key]


@pytest.mark.parametrize('table,var,table_label,expected', [
    ('Omon', 'tos', 'gn', 'gn'),             # gridded: the table's label
    ('Omon', 'thetaoga', 'gn', 'gm'),        # global mean
    ('Omon', 'volo', 'gr', 'gm'),            # global sum
    ('Amon', 'co2mass', 'gr1', 'gm'),
    ('AERmonZ', 'ta', 'gr1', 'gr1z'),        # zonal mean
    ('AERmonZ', 'ta', 'gr', 'grz'),
    ('AERmonZ', 'ta', 'grz', 'grz'),         # already a zonal label
    ('Omon', 'msftmz', 'gn', 'gnz'),         # zonal (basin) sum on native latitudes
    ('Omon', 'mfo', 'gn', 'gn'),             # transport through passages: not a mean
    ('CFsubhr', 'tas', 'gn', 'gn'),          # sites
    ('SImon', 'siarean', 'gn', 'gn'),        # hemispheric: the CV has no label for it
    ('IyrAnt', 'lim', 'gn', 'gn'),           # ice-sheet total: likewise
    ('ImonAnt', 'acabf', 'gn', 'gn'),        # ice-sheet x/y grid
])
def test_variable_grid_label_cmip6(table, var, table_label, expected):
    ''' CMIP6 global means get gm and zonal means the table's label with a z appended '''
    assert variable_grid_label('CMIP6', var, _cmip6_entry(table, var), table_label) == expected


@pytest.mark.parametrize('realm,key,region,expected', [
    ('ocean', 'tos_tavg-u-hm-sea', 'glb', 'g010'),   # global mean
    ('seaIce', 'siarea_tavg-u-hm-u', 'nh', 'g011'),  # hemispheric
    ('seaIce', 'siarea_tavg-u-hm-u', 'sh', 'g012'),
    ('ocean', 'tos_tavg-u-hm-sea', None, 'g100'),    # no region: the table's label
    ('atmos', 'tas_tavg-h2m-hm-is', 'glb', 'g100'),  # ice-sheet mean: no single-cell grid
    ('atmos', 'ta_tavg-p39-hy-air', 'glb', 'g100'),  # zonal: no zonal label in the CV
    ('atmos', 'ta_tavg-p19-hxy-air', 'glb', 'g100'),
])
def test_variable_grid_label_cmip7(realm, key, region, expected):
    ''' CMIP7 hm brands get the EMD single-cell grid for the region '''
    assert variable_grid_label('CMIP7', key, _cmip7_entry(realm, key), 'g100', region) == expected


def test_find_ps_companion_warns_and_uses_first_duplicate_source(tmp_path, caplog):
    ''' duplicate table-mapped ps files are reported and the sorted first match is selected '''
    input_file = tmp_path / 'component.20000101.tas.nc'
    ps_dir = tmp_path / 'ps_source'
    ps_dir.mkdir()
    first = ps_dir / 'a.20000101.ps_local.nc'
    second = ps_dir / 'b.20000101.ps_local.nc'
    first.touch()
    second.touch()

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        ps_file, ps_var, searched = find_ps_companion(
            input_file, 'tas', ps_source={'indir': str(ps_dir), 'local_var': 'ps_local'})

    assert ps_file == str(first)
    assert ps_var == 'ps_local'
    assert len(searched) == 1
    assert 'multiple ps files match' in caplog.text


@pytest.mark.parametrize('cell_methods, expected', [
    ('time: maximum', 'tmax-2d'),
    ('time: minimum', 'tmin-2d'),
    ('time: point', 'tpt-2d'),
    ('area: mean time:\tpoint', 'tpt-2d'),
])
def test_filter_brands_cell_method_temporal_prefixes(cell_methods, expected):
    ''' maximum, minimum, and point cell methods select the matching CMIP7 temporal brand '''
    brands = ['tmax-2d', 'tmin-2d', 'tpt-2d']
    mip = _make_mip_var_cfgs({
        f'tas_{brand}': f'longitude latitude {"time1" if brand.startswith("tpt") else "time"}'
        for brand in brands
    })

    assert filter_brands(
        brands=brands,
        target_var='tas',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        cell_methods=cell_methods,
    ) == expected


@pytest.mark.parametrize('mask, cell_methods', [
    ('air', 'time: mean area: mean where air'),
    ('cl', 'time: mean area: mean where cloud'),
    ('ccl', 'time: mean area: mean where convective_cloud'),
    ('crp', 'time: mean area: mean where crops'),
    ('fis', 'time: mean area: mean where floating_ice_shelf'),
    ('gis', 'time: mean area: mean where grounded_ice_sheet'),
    ('ifs', 'time: mean area: mean where ice_free_sea'),
    ('is', 'time: mean area: mean where ice_sheet'),
    ('li', 'time: mean area: mean where land_ice'),
    ('lnd', 'time: mean area: mean where land'),
    ('lsi', 'time: mean area: mean (over land and sea ice)'),
    ('multi', 'time: mean area: mean where sector'),
    ('ng', 'time: mean area: mean where natural_grasses'),
    ('pst', 'time: mean area: mean where pastures'),
    ('scl', 'time: mean area: mean where stratiform_cloud'),
    ('sea', 'time: mean area: mean where sea'),
    ('si', 'time: mean area: mean where sea_ice'),
    ('simp', 'time: mean area: mean where sea_ice_melt_pond'),
    ('sir', 'time: mean area: mean where sea_ice_ridges'),
    ('shb', 'time: mean area: mean where shrubs'),
    ('sn', 'time: mean area: mean where snow'),
    ('tree', 'time: mean area: mean where trees'),
    ('ufs', 'time: mean area: mean where unfrozen_soil'),
    ('veg', 'time: mean area: mean where vegetation'),
    ('wl', 'time: mean area: mean where wetland'),
])
def test_filter_brands_cell_methods_mask_suffixes(mask, cell_methods):
    """Mask cell methods select their corresponding CMIP7 brand suffix."""
    masked_brand = f'tavg-u-hxy-{mask}'
    unmasked_brand = 'tavg-u-hxy-u'
    mip = _make_mip_var_cfgs({
        f'tas_{masked_brand}': 'longitude latitude time',
        f'tas_{unmasked_brand}': 'longitude latitude time',
    })

    assert filter_brands(
        brands=[masked_brand, unmasked_brand],
        target_var='tas',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        cell_methods=cell_methods,
    ) == masked_brand


def test_filter_brands_cell_methods_without_mask_selects_unmasked_suffix():
    """The unmasked suffix is selected when cell_methods has no where directive."""
    brands = ['tavg-u-hxy-lnd', 'tavg-u-hxy-u']
    mip = _make_mip_var_cfgs({
        f'tas_{brand}': 'longitude latitude time' for brand in brands
    })

    assert filter_brands(
        brands=brands,
        target_var='tas',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        cell_methods='time: mean area: mean',
    ) == 'tavg-u-hxy-u'


def test_filter_brands_cell_methods_mask_filters_other_mask():
    """An explicit where clause excludes brands for different masks."""
    brands = ['tavg-u-hxy-lnd', 'tavg-u-hxy-sea']
    mip = _make_mip_var_cfgs({
        f'tas_{brand}': 'longitude latitude time' for brand in brands
    })

    with pytest.raises(ValueError, match='none survived'):
        filter_brands(
            brands=brands,
            target_var='tas',
            mip_var_cfgs=mip,
            has_time_bnds=True,
            input_vert_dim=0,
            cell_methods='time: mean area: mean where wetland',
        )


def test_filter_brands_cell_methods_mask_applies_to_static_variables():
    """Masking is used for static data even if its temporal cell method is stale."""
    brands = ['tavg-u-hxy-lnd', 'tavg-u-hxy-u']
    mip = _make_mip_var_cfgs({
        f'tas_{brand}': 'longitude latitude' for brand in brands
    })

    assert filter_brands(
        brands=brands,
        target_var='tas',
        mip_var_cfgs=mip,
        has_time_bnds=False,
        input_vert_dim=0,
        cell_methods='time: point area: mean where land',
        has_time_dim=False,
    ) == 'tavg-u-hxy-lnd'


def test_filter_brands_does_not_apply_mask_filter_to_same_mask_candidates():
    """Mask filtering does not reject brands when candidates share one mask suffix."""
    brands = ['tavg-u-hm-air', 'tclm-u-hm-air']
    mip = _make_mip_var_cfgs({
        f'ch4_{brand}': 'time' for brand in brands
    })

    assert filter_brands(
        brands=brands,
        target_var='ch4',
        mip_var_cfgs=mip,
        has_time_bnds=True,
        input_vert_dim=0,
        cell_methods='time: mean',
    ) == 'tavg-u-hm-air'


def test_resolve_cmip7_brand_rejects_no_dimension_match(tmp_path):
    ''' a target with no table entry of the input variable's dimensionality cannot resolve '''
    input_file = tmp_path / 'input.nc'
    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('time', 2)
        sos = ds.createVariable('sos', 'f4', ('time',))
        sos.cell_methods = 'time: mean'
        mip = {'variable_entry': {
            'sos_tavg-u-hxy-sea': {'dimensions': ['longitude', 'latitude', 'time']},
        }}
        with pytest.raises(ValueError, match='no sos brand in the table'):
            resolve_cmip7_brand(ds, 'sos', 'sos', mip, var_dim_with_scalars=1)


@pytest.mark.parametrize('brand_count', [1, 2])
@pytest.mark.parametrize('cell_methods', [None, ''])
def test_resolve_cmip7_brand_requires_cell_methods(tmp_path, brand_count, cell_methods):
    """CMIP7 brand resolution requires a nonempty cell_methods value."""
    input_file = tmp_path / 'input.nc'
    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('time', 2)
        tas = ds.createVariable('tas', 'f4', ('time',))
        if cell_methods is not None:
            tas.cell_methods = cell_methods
        entries = {
            f'tas_tavg-u-hxy-{mask}': {'dimensions': ['time']}
            for mask in ['u', 'lnd'][:brand_count]
        }

        with pytest.raises(ValueError, match='has no cell_methods value'):
            resolve_cmip7_brand(
                ds, 'tas', 'tas', {'variable_entry': entries}, var_dim_with_scalars=1
            )


def test_resolve_input_file_brand_counts_comment_wavelength_as_scalar_axis(tmp_path):
    """A fixed wavelength comment contributes the matching table dimension."""
    input_file = tmp_path / 'input.nc'
    with netCDF4.Dataset(input_file, 'w') as ds:
        ds.createDimension('time', 12)
        ds.createDimension('lat', 2)
        ds.createDimension('lon', 2)
        aerosol = ds.createVariable('od550dust', 'f4', ('time', 'lat', 'lon'))
        aerosol.comment = 'wavelength: 550 nm'
        aerosol.cell_methods = 'time: mean'

    mip = {'variable_entry': {
        'od550dust_tavg-u-hxy-u': {
            'dimensions': ['longitude', 'latitude', 'time', 'lambda550nm'],
        },
        'od550dust_tavg-u-hxy-s': {
            'dimensions': ['longitude', 'latitude', 'time'],
        },
    }}

    assert resolve_input_file_brand(input_file, 'od550dust', 'od550dust', mip) == \
        'tavg-u-hxy-u'

    # Rank alone could select the 440 nm entry; never borrow the other brand's 550 nm axis.
    mip['variable_entry']['od550dust_tavg-u-hxy-u']['dimensions'].remove('longitude')
    mip['variable_entry']['od550dust_tavg-u-hxy-s']['dimensions'].append('lambda440nm')
    with pytest.raises(ValueError, match='lambda550nm.*not in the selected table dimensions'):
        resolve_input_file_brand(input_file, 'od550dust', 'od550dust', mip)


def test_resolve_mip_era_table_resource_generic_missing_message(tmp_path):
    ''' missing non-CMIP6Plus resources explain the incomplete table set '''
    table_dir = tmp_path / 'Tables'
    table_dir.mkdir()
    table = table_dir / 'CMIP6_Omon.json'
    table.write_text('{}', encoding='utf-8')

    with pytest.raises(FileNotFoundError, match='complete CMIP6 table set'):
        resolve_mip_era_table_resource(str(table), 'CMIP6', 'grids')


def test_resolve_mip_era_table_resource_skips_unreadable_candidate(tmp_path, caplog):
    ''' an invalid JSON auxiliary file is logged and treated as unusable '''
    table_dir = tmp_path / 'Tables'
    table_dir.mkdir()
    table = table_dir / 'CMIP6_Omon.json'
    table.write_text('{}', encoding='utf-8')
    (table_dir / 'CMIP6_grids.json').write_text('{invalid json', encoding='utf-8')

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        with pytest.raises(FileNotFoundError, match='found but unusable'):
            resolve_mip_era_table_resource(str(table), 'CMIP6', 'grids')

    assert 'could not read' in caplog.text


def test_create_tmp_dir_logs_missing_exp_outpath(tmp_path, caplog):
    ''' an experiment config without outpath produces the warning and still creates CMOR_tmp '''
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text('{}', encoding='utf-8')

    with caplog.at_level('WARNING', logger='fremor.cmor_helpers'):
        result = create_tmp_dir(str(tmp_path), str(exp_config))

    assert Path(result).is_dir()
    assert 'could not read outdir from json_exp_config' in caplog.text


def test_create_tmp_dir_continues_when_exp_subdirectory_cannot_be_created(tmp_path, caplog):
    ''' an outpath below a regular file cannot be made, but CMOR_tmp remains usable '''
    exp_config = tmp_path / 'exp.json'
    exp_config.write_text(json.dumps({'outpath': 'blocker/child'}), encoding='utf-8')
    tmp_dir = tmp_path / 'CMOR_tmp'
    tmp_dir.mkdir()
    (tmp_dir / 'blocker').touch()

    with caplog.at_level('INFO', logger='fremor.cmor_helpers'):
        result = create_tmp_dir(str(tmp_path), str(exp_config))

    assert result == str(tmp_dir.resolve())
    assert Path(result).is_dir()
    assert 'attempting to create blocker/child dir' in caplog.text
    assert 'moving on' in caplog.text
