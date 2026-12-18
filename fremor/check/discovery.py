"""
File and table discovery for ``fremor check``: which MIP tables and varlists to check, which
pp_dir input files a mapped variable has, and which CMOR output files it has produced under
outdir. Only filenames are inspected, never file content.
"""

import fnmatch
import logging
import os
from collections import defaultdict
from pathlib import Path
from typing import Optional, Sequence

from .._filenames import cmor_output_date_range, in_year_range
from .._io import get_json_file_data
from ..pp_layout import component_input_path, is_static_component
from .coverage import date_range_gaps
from .mip_queries import matching_variable_keys

fre_logger = logging.getLogger(__name__)


def select_table_names(table_names: Sequence[str], table_patterns: Sequence[str]) -> list:
    """
    Filter a list of MIP table names down to those matching at least one of the given
    glob-style patterns (e.g. 'Amon', 'AER*'). If no patterns are given, all names are kept.
    """
    if not table_patterns:
        return list(table_names)
    return [
        table_name for table_name in table_names
        if any(fnmatch.fnmatchcase(table_name, pattern) for pattern in table_patterns)
    ]


def varlists_by_table_from_yaml(table_targets: Sequence[dict]) -> dict:
    """
    Group per-component variable lists by MIP table name, reading the ``variable_list``
    paths straight out of a cmor yaml's ``table_targets`` (as written by ``fremor config``)
    instead of globbing a directory for files matching a naming convention.

    :return: table_name -> list of (component_name, variable_list_path, data) tuples
    :rtype: dict
    """
    grouped = defaultdict(list)
    for table_target in table_targets:
        table_name = table_target['table_name']
        for comp in table_target.get('target_components') or []:
            component_name = comp['component_name']
            variable_list_path = os.path.expandvars(comp['variable_list'])
            try:
                data = get_json_file_data(variable_list_path)
            except FileNotFoundError:
                fre_logger.warning('variable_list not found, treating as empty: %s',
                                   variable_list_path)
                data = {}
            grouped[table_name].append((component_name, variable_list_path, data))
    return grouped


def component_input_dir(pp_dir: str, table_target: dict, component: dict) -> Optional[Path]:
    """Resolve the FRE ts directory a component's files live in, mirroring the
    <pp_dir>/<component>/<data_series_type>/<freq>/<chunk> convention ``fremor config`` and
    ``fremor stage`` both use -- or, for a static component, its static file
    <pp_dir>/<component>/<component>.static.nc. Returns None if a ts component's table_target
    has no freq (nothing to check against, e.g. a hand-edited yaml predating ``fremor config``)."""
    freq = component.get('freq') or table_target.get('freq')
    if not freq and not is_static_component(component):
        return None
    return Path(component_input_path(pp_dir, freq, component))


def matching_input_files(input_dir: Optional[Path], local_var: str,
                         start: Optional[int] = None, stop: Optional[int] = None) -> list:
    """Files in input_dir matching the <something>.<daterange>.<local_var>.nc convention
    (same convention make_simple_varlist/cmor_stage assume) and whose date range falls
    within [start, stop] (the yaml's own run bounds, same as fremor yaml/stage would select),
    sorted by filename. A static component's input_dir is its static file, which holds every
    one of its variables and has no date range: it is the only match, if it exists."""
    if input_dir is not None and input_dir.is_file():
        return [input_dir]
    if input_dir is None or not input_dir.is_dir():
        return []
    return sorted(
        path for path in input_dir.glob('*.*.nc')
        if path.name.split('.')[-2] == local_var and in_year_range(path, start, stop)
    )


# ---------------------------------------------------------------------------
# output check: has CMOR actually produced output for a one-to-one-mapped
# variable under outdir, and (filename-only) does its chunk coverage have
# gaps? Never opens a file -- existence/naming only.
# ---------------------------------------------------------------------------

def index_output_files(outdir: Optional[str]) -> list:
    """One recursive listing of every ``.nc`` file under outdir, done once per ``fremor
    check`` invocation and filtered per-variable (by filename prefix) in memory afterward --
    outdir's DRS tree (mip_era/activity/institution/source/experiment/member/table/var/
    grid_label/version/...) can be huge, and walking it separately for every
    one-to-one-mapped variable would be far too slow."""
    if not outdir or not Path(outdir).is_dir():
        return []
    return list(Path(outdir).rglob('*.nc'))


def _cmip7_expected_output_prefixes(table_data: Optional[dict], var: str) -> list:
    """CMIP7 output filenames start with ``<variable_id><branding_suffix>``, so expected
    prefixes come from the table's branded ``variable_entry`` keys rather than the table name."""
    variable_entry = (table_data or {}).get('variable_entry', {})
    prefixes = [
        key for key in matching_variable_keys(variable_entry, var, 'cmip7') if '_' in key
    ]
    return prefixes or [var]


def expected_output_prefixes(table_data: Optional[dict], var: str, table_name: str,
                             mip_era: str) -> list:
    """Filename prefixes CMOR would give `var`'s output in this MIP table, e.g. ``'tas_Amon'``
    for CMIP6/CMIP6Plus, whose output_file_template starts ``<variable_id><table>...``. CMIP7
    instead starts ``<variable_id><branding_suffix>...``, with no table name in the filename
    at all -- but a bare variable name's possible brands are exactly the ``{var}_{brand}``
    keys ``matching_variable_keys`` already finds in the table's ``variable_entry``, so those
    are used as the prefixes instead. Falls back to a bare ``{var}`` prefix (matching any
    brand) if no brand can be resolved, since a loose match is more useful than skipping the
    variable outright."""
    if mip_era.lower() == 'cmip7':
        return _cmip7_expected_output_prefixes(table_data, var)
    return [f'{var}_{table_name}']


def matching_output_files(output_files_index: Sequence[Path], prefixes: Sequence[str],
                          start: Optional[int] = None, stop: Optional[int] = None) -> list:
    """Files in `output_files_index` (see ``index_output_files``) named ``{prefix}_...`` for
    any of `prefixes`, and whose date range (if any) falls within [start, stop] -- the yaml's
    own run bounds, same as the staging check applies to pp_dir input files."""
    prefix_tuple = tuple(f'{prefix}_' for prefix in prefixes)
    matches = [path for path in output_files_index if path.name.startswith(prefix_tuple)]
    return sorted(
        path for path in matches
        if in_year_range(path, start, stop, cmor_output_date_range)
    )


def output_status(files: list) -> dict:
    """Build the output report entry for one variable: whether CMOR has produced any matching
    output file under outdir, plus (mirroring the staging check) a filename-only scan for gaps
    between output chunks' date ranges."""
    if not files:
        return {'status': 'missing', 'file_count': 0, 'files': [], 'gaps': []}
    return {
        'status': 'produced',
        'file_count': len(files),
        'files': [str(f) for f in files],
        'gaps': date_range_gaps(files, cmor_output_date_range),
    }
