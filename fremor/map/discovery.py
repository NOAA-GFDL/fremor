"""
pp-directory discovery and NetCDF file inspection/preview helpers for ``fremor map``.
"""

import glob
import json
import logging
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Optional, Sequence

from netCDF4 import Dataset

from .._filenames import fre_ts_date_range
from ..pp_layout import static_file_path

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# pp-directory discovery helpers
# ---------------------------------------------------------------------------

def discover_pp_components(pp_dir: str, pp_comp_glob: str = '*') -> list:
    """Top-level pp component directories, mirroring cmor_config_subtool's ppcompdirs glob."""
    return sorted(p for p in glob.glob(f'{pp_dir}/{pp_comp_glob}') if Path(p).is_dir())


def discover_freqs(component_dir: str) -> list:
    """Subdirectories of <component_dir>/ts/ (empty list if there's no ts/ dir)."""
    ts_dir = Path(component_dir) / 'ts'
    if not ts_dir.is_dir():
        return []
    return sorted(p.name for p in ts_dir.iterdir() if p.is_dir())


def discover_chunks(component_dir: str, freq: str) -> list:
    """Subdirectories of <component_dir>/ts/<freq>/."""
    freq_dir = Path(component_dir) / 'ts' / freq
    if not freq_dir.is_dir():
        return []
    return sorted(p.name for p in freq_dir.iterdir() if p.is_dir())


def discover_static_file(component_dir: str) -> Optional[str]:
    """The component's static file, <component_dir>/<component>.static.nc, if there is one."""
    static_file = static_file_path(Path(component_dir).parent, Path(component_dir).name)
    return static_file if Path(static_file).is_file() else None


def discover_nc_files(component_dir: str, freq: str, chunk: str) -> list:
    """NetCDF files under <component_dir>/ts/<freq>/<chunk>/."""
    return sorted(glob.glob(f'{component_dir}/ts/{freq}/{chunk}/*.*.nc'))


def _local_var_name_from_nc_path(nc_path: str) -> str:
    """Extract the local variable name from a filename, same convention as make_simple_varlist:
    <something>.<datetime>.<variable>.nc -- variable is the second-to-last dot-delimited field."""
    return Path(nc_path).name.split('.')[-2]


def group_pp_files_by_variable(nc_paths: Sequence[str]) -> dict:
    """Group a chunk directory's pp files by local variable name, pairing each file with the
    (first_year, last_year) span (or None, if unparseable) parsed from its filename. Used to
    collapse every file for one variable -- whether there's just one or (e.g. one file per
    year) many -- into a single pp-tree entry per variable, so the tree shows one line per
    variable instead of a long run of near-identical file leaves.

    :return: local_var -> list of (nc_path, year_range_or_None) tuples, sorted chronologically
        (earliest year_range first; files with no parseable date range sort last, by path) so
        that ``files[0]`` is always the variable's earliest file.
    :rtype: dict
    """
    grouped = defaultdict(list)
    for nc_path in nc_paths:
        local_var = _local_var_name_from_nc_path(nc_path)
        grouped[local_var].append((nc_path, fre_ts_date_range(Path(nc_path))))
    for files in grouped.values():
        files.sort(key=lambda item: (item[1] is None, item[1] or (0, 0), item[0]))
    return grouped


def _merge_year_ranges(ranges: Sequence[tuple]) -> list:
    """Merge (first_year, last_year) spans into the smallest set of contiguous/overlapping
    segments, e.g. [(1979,1979), ..., (2018,2018), (2020,2020), (2021,2021)] ->
    [(1979,2018), (2020,2021)] -- adjacent spans (next start <= prev end + 1) merge into one."""
    if not ranges:
        return []
    merged = [list(sorted(ranges)[0])]
    for start, end in sorted(ranges)[1:]:
        if start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [tuple(segment) for segment in merged]


def format_year_coverage(ranges: Sequence[tuple]) -> str:
    """Render merged year ranges as a compact string, e.g. '1979-2021', or, when a year (here
    2019) is missing in between, '1979-2018,2020-2021'. Returns 'period unknown' if none of
    the files carried a parseable date range at all."""
    segments = _merge_year_ranges(ranges)
    if not segments:
        return 'period unknown'
    return ','.join(
        f'{start}' if start == end else f'{start}-{end}' for start, end in segments)


# ---------------------------------------------------------------------------
# NetCDF preview helpers: ncinfo (external tool, best-effort) + netCDF4 fallback
# ---------------------------------------------------------------------------

def _inspect_nc_variable(nc_path: str, var_name: str) -> Optional[dict]:
    """Best-effort netCDF4-based preview of a single variable's attributes/dims/shape.
    Never raises -- returns None on any failure, since this is purely a UI nicety."""
    try:
        with Dataset(nc_path, 'r') as dataset:
            if var_name not in dataset.variables:
                return None
            variable = dataset.variables[var_name]
            attrs = {attr: variable.getncattr(attr) for attr in variable.ncattrs()}
            attrs['dimensions'] = list(variable.dimensions)
            attrs['shape'] = list(variable.shape)
            return attrs
    except Exception:
        fre_logger.debug('could not inspect %s in %s', var_name, nc_path, exc_info=True)
        return None


def find_ncinfo_bin(ncinfo_bin: Optional[str] = None) -> Optional[str]:
    """Resolve the ncinfo binary: explicit path if given, else look it up on PATH."""
    if ncinfo_bin:
        return ncinfo_bin
    return shutil.which('ncinfo')


def _ncinfo_preview(nc_path: str, var_name: str, ncinfo_bin: Optional[str] = None) -> Optional[dict]:
    """Best-effort richer preview via the user's ncinfo tool (a separate Go CLI, not a Python
    package -- invoked as an external binary if present, never a hard dependency). Returns the
    matching entry from ncinfo's ``variables`` list, or None if the binary isn't available, the
    call fails, or the variable isn't present in ncinfo's output."""
    binary = find_ncinfo_bin(ncinfo_bin)
    if binary is None:
        return None
    try:
        result = subprocess.run(
            [binary, '--json', nc_path],
            capture_output=True, text=True, timeout=10, check=True
        )
        data = json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
        fre_logger.debug('ncinfo preview failed for %s: %s', nc_path, exc)
        return None

    for variable in data.get('variables', []) or []:
        if variable.get('name') == var_name:
            return variable
    return None


def format_tape_message(local_var_name: str, nc_path: str, dmls_state: Optional[str]) -> str:
    """Message shown in place of a preview when a pp file hasn't been retrieved from tape."""
    status = f' (dmls status: {dmls_state})' if dmls_state else ''
    return (f'"{local_var_name}" in {Path(nc_path).name} is still on tape -- '
            f'not yet retrieved to disk{status}')


def preview_nc_file(nc_path: str, var_name: str, ncinfo_bin: Optional[str] = None):
    """Try ncinfo first, then fall back to netCDF4. Returns (source, data) where source is
    'ncinfo', 'netcdf4', or 'none'."""
    ncinfo_data = _ncinfo_preview(nc_path, var_name, ncinfo_bin)
    if ncinfo_data is not None:
        return 'ncinfo', ncinfo_data
    netcdf4_data = _inspect_nc_variable(nc_path, var_name)
    if netcdf4_data is not None:
        return 'netcdf4', netcdf4_data
    return 'none', {}
