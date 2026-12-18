"""
``fremor map``: Interactive Varlist Mapping Editor
===================================================

This module powers the ``fremor map`` command: an interactive terminal UI (built with
Textual) for reviewing and editing the per-component variable list files (as written by
``fremor config`` / ``fremor varlist``) against the authoritative MIP table JSON files
fetched by ``fremor init``.

Like ``fremor check``, it reads a self-contained CMOR YAML file (as written by ``fremor
config``) to derive pp_dir, the MIP tables directory, the MIP era, and each component's
variable list path -- no separate pp_dir/varlist_dir/mip_tables_dir/mip_era flags are
needed. It reuses the coverage analysis from ``fremor check`` (``cmor_check.py``) to show
each selected MIP table as a tree of variables grouped by mapping status (unmapped / mapped
/ multiply-mapped / unknown), lets the user select a variable, browse time-series NetCDF
files under pp_dir to find the right one, and stage a mapping edit. Selecting a variable also
fills a detail box under the tree with that variable's own MIP table definition (long_name,
units, cell_methods, etc.), straight from the table JSON and independent of its mapping
status.

Selecting a mapped CMIP variable in the tree -- whether a one-to-one mapping or one
particular source of a multiply-mapped variable, both of which point at a single
component/local_key pp file -- automatically navigates the pp-directory browser to that
file, same as if the user had browsed there by hand. The pp-file detail box also lists every
currently-loaded MIP table variable mapped to the selected pp file, alongside its preview.

A table_target's ``freq`` (e.g. ``monthly``) is honored, not just displayed: it's the only
freq subdirectory fremor yaml will actually read pp files from for that table at
CMORization time, so staging a mapping ('m') from a pp file under a *different* freq is
refused outright, and auto-navigating to an already-mapped variable's source prefers a file
under the table's configured freq, falling back (with a warning) to a mismatched one only if
that's all that exists. A component's configured ``chunk`` (e.g. ``P5Y`` -> ``5yr``) is
checked the same way: staging a mapping from a pp file under a different chunk directory is
refused too, since fremor yaml would never actually read it from there either.

Reassigning an already-mapped CMIP variable to a new pp source ('m' with a ``source`` node
selected in the cmip tree) also stages clearing its previous source in the same action, so
the variable doesn't end up mapped from both the old and new source at once (which ``fremor
check`` would then flag as multiply-mapped). 'a' instead stages the selected pp file as an
extra source, keeping the existing one -- for CMIP7, where sources CMORizing to different
brands of a variable (e.g. a lat-lon and a zonal-mean ``ta``) are not a conflict. Like
``fremor check``, the tree lists such a variable under Mapped, one entry per source with its
brand, and shows each multiply-mapped source's brand (see ``cmor_check._build_table_report``).

Mapping a pp file whose component has no ``target_components`` entry at all yet for the
selected table also stages one for it (``data_series_type='ts'``, chunk taken from the pp
file's own chunk directory) alongside the new varlist, so ``fremor yaml`` will actually read
it once saved -- a varlist with no yaml entry pointing at it would otherwise be silently
never consumed.

A component's static file (``<component>.static.nc``, holding all its time-invariant fields)
shows up in the pp browser as a ``static`` node next to its time-series freq directories,
listing the variables inside it. Those can only be mapped into a static table target
(``freq: 'static'``, as written by ``fremor config --freq static``), and a component staged
from one gets ``data_series_type='static'`` and no chunk.

Mapping/clearing a variable only stages the change in memory -- nothing is written to disk
until the user explicitly saves, so the tree doesn't collapse/re-categorize after every
single edit while batching changes across many variables. The affected node is marked in
place to show what's staged: a newly (re)mapped variable shows ``<- component:local_key``
pointing at its new source, and a cleared mapping is struck through and labeled
``(deleted)``. Only the explicit save writes the affected varlist JSON files to disk.

Staged edits can also be walked back: 'u' undoes the single most recent staged edit, and
'R' discards every staged edit at once, restoring the whole session back to its state as of
the last save (or the initial load, if nothing has been saved yet).

Before previewing a selected pp file, its ``dmls -l`` status (or via ``--dmls_bin``) is
checked to confirm it has actually been retrieved from tape ('REG' disk-resident, or 'DUL'
disk-resident and also copied to tape) -- any other status shows a "still on tape" message
instead of a preview, since opening/inspecting an offline file would otherwise silently
trigger (or block on) a tape retrieval. If dmls isn't available, falls back to a stat-only
residency heuristic (same one ``fremor check --check-inputs`` uses).

File previews in the pp-directory browser prefer the user's ``ncinfo`` tool (an external,
non-Python CLI) when available on PATH or via ``--ncinfo_bin``, falling back to a plain
``netCDF4``-based attribute dump otherwise. Since either can be slow (a subprocess call, or
reading a file over a network filesystem), previews run in a background thread -- selecting
a file shows a loading message immediately and the UI stays responsive while it loads.
Selecting another file before a preview finishes discards that in-flight result once it
eventually arrives, so only the most recently selected file's preview is ever shown.

Each local variable in a pp-directory chunk shows as a single tree entry -- its name, the
year(s) its file(s) cover (merged into one range, or several when a year is missing, e.g.
``1979-2018,2020-2021``), and how many currently-loaded varlists map it -- the same three
pieces of information whether the variable has one file for its whole period or one file per
year. Selecting it previews its earliest file.

Selecting a MIP table node shows that table_target's grid settings (the ``gridding`` block's
``grid_label``/``grid_desc``/``nom_res``, or the experiment config's values CMOR falls back to
without one) and where surface pressure for hybrid-sigma variables will come from (the table's
own mapped ``ps``, the companion ``.ps.nc`` file, then ``ps_component``/``ps_local_name``).
'e' opens a dialog to edit those five fields. Like a disabled-flag toggle, the edit is staged
until saved, counts toward 'R' restore, and is not part of 'u' undo.

A varlist value may be an object with a reduce method (see ``cmor_reduce``), shown next to its
mapping in the tree. 'z' picks the selected mapping's reduce method (none / zonal_mean), staged
like any mapping edit; mapping ('m') onto a variable that is only defined as a zonal mean
(latitude but no longitude) opens the same picker with zonal_mean highlighted.

Functions
---------
- ``cmor_map_subtool(...)``
"""

import copy
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import time
from collections import defaultdict, namedtuple
from pathlib import Path
from typing import Optional, Sequence

import yaml
from netCDF4 import Dataset
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Input, Label, OptionList, Static, Tree
from textual.widgets.option_list import Option

from .cmor_check import _build_table_report, _date_range_from_filename, \
    _dmls_state_for_file, _find_dmls_bin, _is_file_staged, _matching_variable_keys, _mip_table_paths, \
    _select_table_names, _varlists_by_table_from_yaml
from .cmor_config import _bronx_to_iso_chunk, _load_config_yaml
from .cmor_constants import DMLS_DISK_RESIDENT_STATES, STATIC_DATA_SERIES_TYPE, STATIC_FREQ
from .cmor_helpers import ( get_json_file_data, iso_to_bronx_chunk, static_file_path, static_file_variables,
                            table_declares_ps )
from .cmor_reduce import REDUCE_METHODS, parse_varlist_value, varlist_target

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# pp-directory discovery helpers
# ---------------------------------------------------------------------------

def _discover_pp_components(pp_dir: str, pp_comp_glob: str = '*') -> list:
    """Top-level pp component directories, mirroring cmor_config_subtool's ppcompdirs glob."""
    return sorted(p for p in glob.glob(f'{pp_dir}/{pp_comp_glob}') if Path(p).is_dir())


def _discover_freqs(component_dir: str) -> list:
    """Subdirectories of <component_dir>/ts/ (empty list if there's no ts/ dir)."""
    ts_dir = Path(component_dir) / 'ts'
    if not ts_dir.is_dir():
        return []
    return sorted(p.name for p in ts_dir.iterdir() if p.is_dir())


def _discover_chunks(component_dir: str, freq: str) -> list:
    """Subdirectories of <component_dir>/ts/<freq>/."""
    freq_dir = Path(component_dir) / 'ts' / freq
    if not freq_dir.is_dir():
        return []
    return sorted(p.name for p in freq_dir.iterdir() if p.is_dir())


def _discover_static_file(component_dir: str) -> Optional[str]:
    """The component's static file, <component_dir>/<component>.static.nc, if there is one."""
    static_file = static_file_path(Path(component_dir).parent, Path(component_dir).name)
    return static_file if Path(static_file).is_file() else None


def _discover_nc_files(component_dir: str, freq: str, chunk: str) -> list:
    """NetCDF files under <component_dir>/ts/<freq>/<chunk>/."""
    return sorted(glob.glob(f'{component_dir}/ts/{freq}/{chunk}/*.*.nc'))


def _local_var_name_from_nc_path(nc_path: str) -> str:
    """Extract the local variable name from a filename, same convention as make_simple_varlist:
    <something>.<datetime>.<variable>.nc -- variable is the second-to-last dot-delimited field."""
    return Path(nc_path).name.split('.')[-2]


def _group_pp_files_by_variable(nc_paths: Sequence[str]) -> dict:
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
        grouped[local_var].append((nc_path, _date_range_from_filename(Path(nc_path))))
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


def _format_year_coverage(ranges: Sequence[tuple]) -> str:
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


def _find_ncinfo_bin(ncinfo_bin: Optional[str] = None) -> Optional[str]:
    """Resolve the ncinfo binary: explicit path if given, else look it up on PATH."""
    if ncinfo_bin:
        return ncinfo_bin
    return shutil.which('ncinfo')


def _ncinfo_preview(nc_path: str, var_name: str, ncinfo_bin: Optional[str] = None) -> Optional[dict]:
    """Best-effort richer preview via the user's ncinfo tool (a separate Go CLI, not a Python
    package -- invoked as an external binary if present, never a hard dependency). Returns the
    matching entry from ncinfo's ``variables`` list, or None if the binary isn't available, the
    call fails, or the variable isn't present in ncinfo's output."""
    binary = _find_ncinfo_bin(ncinfo_bin)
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


def _format_tape_message(local_var_name: str, nc_path: str, dmls_state: Optional[str]) -> str:
    """Message shown in place of a preview when a pp file hasn't been retrieved from tape."""
    status = f' (dmls status: {dmls_state})' if dmls_state else ''
    return (f'"{local_var_name}" in {Path(nc_path).name} is still on tape -- '
            f'not yet retrieved to disk{status}')


def _preview_nc_file(nc_path: str, var_name: str, ncinfo_bin: Optional[str] = None):
    """Try ncinfo first, then fall back to netCDF4. Returns (source, data) where source is
    'ncinfo', 'netcdf4', or 'none'."""
    ncinfo_data = _ncinfo_preview(nc_path, var_name, ncinfo_bin)
    if ncinfo_data is not None:
        return 'ncinfo', ncinfo_data
    netcdf4_data = _inspect_nc_variable(nc_path, var_name)
    if netcdf4_data is not None:
        return 'netcdf4', netcdf4_data
    return 'none', {}


def _format_preview_text(local_var_name: str, source: str, data: dict) -> str:
    """Render a (source, data) preview pair from _preview_nc_file into display text."""
    if source == 'none':
        return f'no preview available for variable "{local_var_name}"'

    lines = [f'[{source}] {local_var_name}']
    if source == 'ncinfo':
        dims = ','.join(data.get('dims') or [])
        lines.append(f'type={data.get("type")} dims=({dims})')
        for attr in data.get('attributes') or []:
            lines.append(f'  {attr.get("name")}: {attr.get("value")}')
    else:
        dims = data.get('dimensions')
        shape = data.get('shape')
        if dims is not None:
            lines.append(f'dims={",".join(dims)} shape={shape}')
        for key, val in data.items():
            if key in ('dimensions', 'shape'):
                continue
            lines.append(f'  {key}: {val}')
    return '\n'.join(lines)


def _format_mapped_variables(mapped: list) -> str:
    """Render a MapSession.mapped_variables() result for the pp-file detail box."""
    if not mapped:
        return 'not mapped to any MIP variable in the currently loaded tables'
    lines = [f'  {table_name} / {cmip_var}' for table_name, cmip_var in mapped]
    return 'mapped MIP variables:\n' + '\n'.join(lines)


# ---------------------------------------------------------------------------
# MIP table variable_entry lookup, for the cmip-tree detail box
# ---------------------------------------------------------------------------

# variable_entry attributes shown in the detail box, in display order. Not every table
# variable has every attribute -- absent ones are simply skipped.
_VARIABLE_DETAIL_ATTRS = (
    'long_name', 'standard_name', 'units', 'cell_methods', 'cell_measures', 'dimensions',
    'out_name', 'type', 'positive', 'frequency', 'modeling_realm', 'comment',
)


def _format_variable_detail(var: str, definitions: dict) -> str:
    """Render a MapSession.variable_definitions() result for the cmip-tree detail box. For a
    CMIP7 variable with more than one brand, each brand's variable_entry key is shown as its
    own labeled section since their attributes (e.g. cell_methods) can differ."""
    if not definitions:
        return f'no MIP table definition found for "{var}"'

    multi = len(definitions) > 1
    sections = []
    for key, entry in definitions.items():
        lines = [f'[{key}]'] if multi else []
        for attr in _VARIABLE_DETAIL_ATTRS:
            value = entry.get(attr)
            if value not in (None, ''):
                lines.append(f'{attr}: {value}')
        sections.append('\n'.join(lines))
    return '\n\n'.join(sections)


# ---------------------------------------------------------------------------
# mapping-source lookup (unknown-mapped values need their sources too, unlike
# cmor_check's report which only keeps a flat list of the bad values)
# ---------------------------------------------------------------------------

def _mapped_sources(table_name: str, varlists_by_table: dict) -> dict:
    """component/local_key sources for every mapped value found in this table's varlists,
    keyed by the mapped value -- whether or not it's actually a real table variable."""
    mapped = defaultdict(list)
    for component, _path, data in varlists_by_table.get(table_name, []):
        for gfdl_key, value in data.items():
            cmip_var = varlist_target(value)
            if cmip_var:
                mapped[cmip_var].append((component, gfdl_key))
    return mapped


def _is_zonal_mean(definitions: dict) -> bool:
    """Whether every one of a variable's MIP table definitions (see
    MapSession.variable_definitions) is a zonal mean -- has a latitude dimension but no
    longitude one, e.g. CMIP6 AERmonZ ta. A CMIP7 variable that also has lat-lon brands (e.g.
    ta) is not, since there the reduce method picks the brand."""
    if not definitions:
        return False
    for entry in definitions.values():
        dims = entry.get('dimensions') or []
        dims = dims.split() if isinstance(dims, str) else dims
        if 'latitude' not in dims or 'longitude' in dims:
            return False
    return True


def _remapped_value(old_value, cmip_var: str):
    """The varlist value mapping a key to cmip_var: an object value (see cmor_reduce) keeps
    its other fields, e.g. its reduce method, when re-pointed at another variable; clearing
    (cmip_var '') always leaves the plain '' placeholder."""
    if cmip_var and isinstance(old_value, dict):
        return {**old_value, 'name': cmip_var}
    return cmip_var


def _infer_varlist_dir(table_targets: Sequence[dict]) -> Optional[str]:
    """
    Directory shared by every variable_list path in table_targets -- used when creating a
    brand-new varlist for a (table, component) pair that has no existing entry in the yaml.
    ``fremor config`` always writes every component's varlist into one shared varlist_dir, so
    the first variable_list path found is representative of all of them.
    """
    for table_target in table_targets:
        for comp in table_target.get('target_components') or []:
            return str(Path(os.path.expandvars(comp['variable_list'])).parent)
    return None


# ---------------------------------------------------------------------------
# table_target grid / surface-pressure settings
# ---------------------------------------------------------------------------

# a table_target's gridding block -- fremor yaml needs all three or none, and with none CMOR
# keeps the experiment config's grid_label / grid / nominal_resolution
_GRID_FIELDS = ('grid_label', 'grid_desc', 'nom_res')
# a table_target's optional named surface-pressure source (see resolve_named_ps_source)
_PS_FIELDS = ('ps_component', 'ps_local_name')
TABLE_SETTING_FIELDS = _GRID_FIELDS + _PS_FIELDS
# the table_target keys the settings above live under
_TABLE_SETTING_KEYS = ('gridding',) + _PS_FIELDS
# experiment config keys CMOR falls back to when a table_target has no gridding block
_EXP_GRID_KEYS = {'grid_label': 'grid_label', 'grid_desc': 'grid', 'nom_res': 'nominal_resolution'}


def _normalize_table_settings(values: dict) -> dict:
    """Strip every TABLE_SETTING_FIELDS value, turning blanks into None, and check the
    combination is one fremor yaml accepts.

    :raises ValueError: if only some of the gridding fields are set, or ps_local_name is set
        without ps_component.
    """
    settings = {}
    for field in TABLE_SETTING_FIELDS:
        value = values.get(field)
        value = str(value).strip() if value is not None else ''
        settings[field] = value or None
    grid_set = [field for field in _GRID_FIELDS if settings[field] is not None]
    if grid_set and len(grid_set) != len(_GRID_FIELDS):
        raise ValueError('grid_label, grid_desc and nom_res must all be set, or all left empty '
                         "to use the experiment config's")
    if settings['ps_local_name'] is not None and settings['ps_component'] is None:
        raise ValueError('ps_local_name needs a ps_component to read it from')
    return settings


def _format_table_settings(table_name: str, settings: dict, exp_grid: dict, ps_info: dict,
                           freq: Optional[str] = None) -> str:
    """Render a table_target's grid and surface-pressure settings for the cmip-tree detail
    box, shown when a MIP table node itself is selected."""
    lines = [f'{table_name}' + (f'  (freq={freq})' if freq else ''), '', 'gridding:']
    if settings['grid_label'] is None:
        lines.append("  not set -- CMOR uses the experiment config's")
        for field, exp_key in _EXP_GRID_KEYS.items():
            lines.append(f'  {field}: {exp_grid.get(field) or "?"}  (exp_json {exp_key})')
    else:
        lines.extend(f'  {field}: {settings[field]}' for field in _GRID_FIELDS)

    lines += ['', 'surface pressure (ps), for hybrid-sigma variables -- searched in order:']
    if not ps_info['declares_ps']:
        lines.append('  1. table ps: no ps entry in this table')
    elif ps_info['sources']:
        sources = ', '.join(f'{comp}:{key}' for comp, key in ps_info['sources'])
        lines.append(f'  1. table ps: mapped from {sources}')
    else:
        lines.append('  1. table ps: in the table, but not mapped')
    lines.append('  2. the companion .ps.nc file next to each input file')
    if settings['ps_component'] is None:
        lines.append('  3. ps_component: not set')
    else:
        local_name = settings['ps_local_name'] or 'ps (default)'
        lines.append(f"  3. ps_component: {settings['ps_component']}, ps_local_name: {local_name}")
    lines += ['', "press 'e' to edit"]
    return '\n'.join(lines)


def _read_exp_grid(exp_json: Optional[str]) -> dict:
    """The experiment config's grid values CMOR falls back to, keyed like _GRID_FIELDS --
    empty if the file is missing or unreadable, since it's only shown for reference."""
    if not exp_json or not Path(exp_json).is_file():
        return {}
    try:
        exp_data = get_json_file_data(exp_json)
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not read exp_json %s: %s', exp_json, exc)
        return {}
    return {field: exp_data.get(exp_key) for field, exp_key in _EXP_GRID_KEYS.items()}


# ---------------------------------------------------------------------------
# session: data model + mutation, no UI code
# ---------------------------------------------------------------------------

_UNSET = object()  # sentinel: local_key had no entry at all in a varlist's data dict

_Edit = namedtuple('_Edit', ['table_name', 'component_name', 'local_key', 'old_value'])


def _snapshot_varlists(varlists_by_table: dict) -> dict:
    """Copy a varlists_by_table structure deeply enough (each component's data dict is
    copied) that later in-place edits to the original can't leak into the snapshot."""
    return {
        table_name: [(component, path, dict(data)) for component, path, data in entries]
        for table_name, entries in varlists_by_table.items()
    }


class MapSession:
    """Loads MIP tables + varlists for a `fremor map` session, computes per-table mapping
    status reports, and stages mapping edits in memory until ``save_pending`` is called --
    edits are visible immediately (e.g. in ``table_report``) but not written to disk until
    then, so the caller can batch many edits into one explicit save. Each staged edit is
    also pushed onto an undo history (``undo()``), and the whole batch can be discarded at
    once back to the last save (``restore_pending()``).

    A table_target's ``disabled`` flag (toggled via ``toggle_disabled()``) lives in the cmor
    yaml itself rather than in a varlist JSON file, so it's staged and saved through a
    separate ``disabled_dirty``/``_baseline_disabled`` pair instead of ``dirty_keys`` --
    but ``has_pending_changes``, ``save_pending()``, and ``restore_pending()`` all account
    for both kinds of staged edit together."""

    def __init__(self, yamlfile: str, table_patterns: Sequence[str] = (),
                 ncinfo_bin: Optional[str] = None, dmls_bin: Optional[str] = None):
        cmor_yaml_ctx = _load_config_yaml(yamlfile)
        table_targets = cmor_yaml_ctx['table_targets']

        all_table_names = sorted({table_target['table_name'] for table_target in table_targets})
        if not all_table_names:
            raise ValueError(f'no table_targets found in {yamlfile}')
        table_names = _select_table_names(all_table_names, table_patterns)
        if not table_names:
            raise ValueError(
                f'no table_targets in {yamlfile} matched table_patterns {list(table_patterns)}')

        # scope everything below to just the selected tables -- a component/varlist entry
        # from an unselected table (e.g. Lmon when only Amon was requested) must never leak
        # into usage_count/mapped_variables, which iterate varlists_by_table wholesale.
        selected_table_targets = [
            table_target for table_target in table_targets
            if table_target['table_name'] in table_names
        ]

        self.pp_dir = cmor_yaml_ctx['pp_dir']
        self.mip_era = cmor_yaml_ctx['mip_era']
        self.era_upper = self.mip_era.upper()
        self.ncinfo_bin = _find_ncinfo_bin(ncinfo_bin)
        self.dmls_bin = _find_dmls_bin(dmls_bin)

        self.table_paths = _mip_table_paths(cmor_yaml_ctx['mip_tables_dir'], self.mip_era,
                                            table_names)
        self.varlists_by_table = _varlists_by_table_from_yaml(selected_table_targets)
        self.varlist_dir = _infer_varlist_dir(table_targets)
        self.dirty_keys = set()  # varlist entries with staged-but-unsaved edits
        self._baseline = _snapshot_varlists(self.varlists_by_table)  # state as of last save
        self._history = []  # [_Edit, ...] most-recent last -- undo() pops from the end

        # disabled-flag staging: table_targets_by_name holds live references into
        # cmor_yaml_ctx['yaml_doc'], so toggling a flag in place is immediately visible
        # everywhere (e.g. table_report / is_disabled) without a re-read, and save_pending
        # simply re-serializes yaml_doc to pick up every staged toggle at once.
        self._yamlfile = yamlfile
        self._yaml_doc = cmor_yaml_ctx['yaml_doc']
        self.table_targets_by_name = {
            table_target['table_name']: table_target for table_target in selected_table_targets
        }
        self._baseline_disabled = {
            name: bool(table_target.get('disabled'))
            for name, table_target in self.table_targets_by_name.items()
        }
        self.disabled_dirty = set()  # {table_name, ...} -- staged disabled-flag toggles

        # grid / ps settings staging works the same way: set_table_settings edits the live
        # table_target dicts, _baseline_table_fields keeps each one's last-saved keys (absent
        # keys left out) so restore_pending can put them back exactly as they were
        self._baseline_table_fields = self._snapshot_table_fields()
        self.settings_dirty = set()  # {table_name, ...} -- staged grid/ps settings edits
        self.exp_grid = _read_exp_grid(cmor_yaml_ctx['exp_json'])

        # like disabled-flag staging, a new target_components entry (staged by set_mapping
        # when mapping a component with no existing entry -- see there) is appended directly
        # into a live table_target dict, so it's visible immediately and persisted by the
        # same _write_yaml_doc save path; {(table_name, component_name), ...}
        self.new_target_components = set()

        # CMIP7 source brands resolved from pp file headers by table_report -- see
        # cmor_check._source_brand
        self.brand_cache = {}

    def clear_brand_cache(self) -> None:
        """Forget every resolved CMIP7 source brand, e.g. once more pp files are staged."""
        self.brand_cache.clear()

    @property
    def table_names(self) -> list:
        """MIP table names loaded into this session, sorted."""
        return sorted(self.table_paths)

    def table_report(self, table_name: str) -> dict:
        """Mapping-status report for one table, always including one-to-one mappings and
        source info for unknown-mapped values (fremor check's report only keeps the bad
        values themselves, not where they came from). For CMIP7, a variable whose sources
        each CMORize to a different brand is under 'multi_brand_mapped' rather than
        'multiply_mapped'; their brands are memoized in brand_cache, cleared by
        clear_brand_cache()."""
        table_path = self.table_paths[table_name]
        report = _build_table_report(table_path, self.mip_era, self.varlists_by_table,
                                     show_mapped=True, pp_dir=self.pp_dir,
                                     table_target=self.table_targets_by_name[table_name],
                                     dmls_bin=self.dmls_bin, brand_cache=self.brand_cache,
                                     fixed_only=self.table_freq(table_name) == STATIC_FREQ)
        report.pop('table_name', None)
        mapped_sources = _mapped_sources(table_name, self.varlists_by_table)
        report['unknown_sources'] = {
            val: mapped_sources.get(val, []) for val in report['unknown_mapped']
        }
        return report

    def variable_definitions(self, table_name: str, var: str) -> dict:
        """This MIP table's own variable_entry key -> attributes dict for every entry
        matching bare variable name `var` (more than one for a CMIP7 branded variable) --
        e.g. long_name, units, cell_methods -- independent of mapping status. Used for the
        cmip-tree detail box."""
        table_data = get_json_file_data(self.table_paths[table_name])
        variable_entry = table_data.get('variable_entry', {})
        keys = _matching_variable_keys(variable_entry, var, self.mip_era)
        return {key: variable_entry[key] for key in keys}

    def _stage_new_varlist_mapping(self, table_name: str, component_name: str,
                                   local_key: str, cmip_var: str,
                                   chunk: Optional[str], freq: Optional[str],
                                   data_series_type: str) -> object:
        """Create a varlist mapping and, when needed, its target component entry."""
        already_declared = any(
            comp.get('component_name') == component_name
            for comp in self.table_targets_by_name[table_name].get('target_components') or []
        )
        if self.varlist_dir is None:
            raise ValueError(
                f'cannot create a new varlist for component {component_name!r} in table '
                f'{table_name!r}: no existing variable_list entries in the yaml to infer '
                'a varlist directory from')
        static = data_series_type == STATIC_DATA_SERIES_TYPE
        # Match the naming used by fremor config --freq static.
        list_suffix = f'_{STATIC_FREQ}' if static else ''
        fname = f'{self.era_upper}_{table_name}_{component_name}{list_suffix}.list'
        path = f'{self.varlist_dir}/{fname}'

        if not already_declared:
            if chunk is None and not static:
                raise ValueError(
                    f'cannot map component {component_name!r} into table {table_name!r}: '
                    'it has no target_components entry yet and no chunk was given to '
                    'create one -- the new varlist would be an orphan file fremor yaml '
                    'never reads')
            new_component = {
                'component_name': component_name,
                'variable_list': path,
                'data_series_type': data_series_type,
            }
            if not static:
                new_component['chunk'] = _bronx_to_iso_chunk(chunk)
                if freq is not None and freq != self.table_freq(table_name):
                    new_component['freq'] = freq
            self.table_targets_by_name[table_name].setdefault(
                'target_components', []).append(new_component)
            self.new_target_components.add((table_name, component_name))
            fre_logger.info('staged new target_components entry for %s/%s (not yet saved)',
                            table_name, component_name)

        data = get_json_file_data(path) if Path(path).is_file() else {}
        old_value = data.get(local_key, _UNSET)
        data[local_key] = _remapped_value(old_value, cmip_var)
        self.varlists_by_table[table_name].append((component_name, path, data))
        return old_value

    def set_mapping(self, table_name: str, component_name: str, local_key: str,
                    cmip_var: str, chunk: Optional[str] = None,
                    freq: Optional[str] = None,
                    data_series_type: str = 'ts') -> None:
        """Stage data[local_key] = cmip_var for the component's variable_list, creating an
        in-memory entry (placed in the varlist directory inferred from the yaml's existing
        variable_list entries) if this component/table pair had no varlist yet in the yaml.
        The change is visible immediately (e.g. in table_report) but not written to disk
        until save_pending() is called.

        If component_name has no existing target_components entry for table_name at all, a
        new one (data_series_type='ts' -- the only shape the map UI's pp-tree traversal can
        ever discover a file under) is staged alongside the new varlist, using `chunk`
        (bronx-form, e.g. '5yr' -- the chunk directory the mapped pp file actually came from)
        as its chunk. Without this, the new varlist would be an orphan file fremor yaml never
        reads, since it only iterates variable_list paths already present in the yaml. A pp
        variable from the component's static file instead stages a
        ``data_series_type='static'`` entry, which has no chunk, and a ``_static`` varlist.

        :raises ValueError: if `chunk` is omitted while creating a first-ever time-series
            target_components entry for component_name, or no existing variable_list entry
            anywhere in the yaml exists to infer a varlist directory from.
        """
        entries = self.varlists_by_table.setdefault(table_name, [])
        for component, _path, data in entries:
            if component == component_name:
                old_value = data.get(local_key, _UNSET)
                data[local_key] = _remapped_value(old_value, cmip_var)
                break
        else:
            old_value = self._stage_new_varlist_mapping(
                table_name, component_name, local_key, cmip_var, chunk, freq, data_series_type)

        self.dirty_keys.add((table_name, component_name, local_key))
        self._history.append(_Edit(table_name, component_name, local_key, old_value))
        fre_logger.info('staged mapping %s -> %s for %s/%s (not yet saved)',
                        local_key, cmip_var, table_name, component_name)

    def clear_mapping(self, table_name: str, component_name: str, local_key: str) -> None:
        """Stage the target key's value back to '' (matches make_simple_varlist's unmapped
        placeholder convention rather than deleting the key)."""
        self.set_mapping(table_name, component_name, local_key, '')

    def mapped_variables(self, component_name: str, local_key: str) -> list:
        """(table_name, cmip_var) pairs across every currently-loaded MIP table's varlist
        where local_key is mapped to a non-empty CMIP variable for the given component --
        i.e. which MIP variables a pp file for this component/local_key is actually
        referenced by. Reflects staged-but-unsaved edits too, since those mutate
        varlists_by_table directly."""
        mapped = []
        for table_name, entries in self.varlists_by_table.items():
            for component, _path, data in entries:
                if component == component_name:
                    cmip_var = varlist_target(data.get(local_key))
                    if cmip_var:
                        mapped.append((table_name, cmip_var))
        return sorted(mapped)

    def set_reduce(self, table_name: str, component_name: str, local_key: str,
                   reduce: Optional[str]) -> bool:
        """Stage setting (or, with None, removing) the reduce method of an existing mapping
        -- the value becomes ``{"name": ..., "reduce": ...}``, or the plain name again without
        one (see cmor_reduce). Goes through the same undo history and dirty tracking as
        set_mapping.

        :raises ValueError: if the reduce method is unknown, or local_key is not mapped for
            this table/component.
        :return: False if the value already had that reduce method, else True.
        :rtype: bool
        """
        if reduce is not None and reduce not in REDUCE_METHODS:
            raise ValueError(f'unknown reduce method {reduce!r}, expected one of '
                             f'{sorted(REDUCE_METHODS)}')
        for component, _path, data in self.varlists_by_table.get(table_name, []):
            if component == component_name:
                break
        else:
            data = {}
        old_value = data.get(local_key, _UNSET)
        cmip_var = varlist_target(None if old_value is _UNSET else old_value)
        if not cmip_var:
            raise ValueError(f'{component_name}:{local_key} is not mapped in {table_name}, '
                             'map it before setting a reduce method')
        new_value = {'name': cmip_var, 'reduce': reduce} if reduce is not None else cmip_var
        if new_value == old_value:
            return False

        data[local_key] = new_value
        self.dirty_keys.add((table_name, component_name, local_key))
        self._history.append(_Edit(table_name, component_name, local_key, old_value))
        fre_logger.info('staged reduce=%s for %s/%s:%s (not yet saved)',
                        reduce, table_name, component_name, local_key)
        return True

    def mapping_reduce(self, table_name: str, component_name: str, local_key: str) -> Optional[str]:
        """The reduce method (e.g. 'zonal_mean') of local_key's varlist value for this
        table/component, None for a plain name or a malformed value -- see cmor_reduce."""
        for component, _path, data in self.varlists_by_table.get(table_name, []):
            if component == component_name:
                try:
                    return parse_varlist_value(data.get(local_key))[1]
                except ValueError:
                    return None
        return None

    def table_freq(self, table_name: str) -> Optional[str]:
        """The shared freq configured for table_name's table_target (e.g. 'monthly') -- this is the
        directory fremor yaml will actually read pp files from at CMORization time
        (``{pp_dir}/{component}/{data_series_type}/{freq}/{chunk}``), regardless of which
        freq subdirectory a pp file staged in this UI happens to live under. None if component
        frequencies differ or the yaml leaves freq unset."""
        return self.table_targets_by_name[table_name].get('freq')

    def component_freq(self, table_name: str, component_name: str) -> Optional[str]:
        """Frequency configured for one component, falling back to the table-wide frequency."""
        for component in self.table_targets_by_name[table_name].get('target_components') or []:
            if component.get('component_name') == component_name:
                return component.get('freq') or self.table_freq(table_name)
        return self.table_freq(table_name)

    def component_chunk(self, table_name: str, component_name: str) -> Optional[str]:
        """Bronx-form chunk (e.g. '5yr') configured for component_name's target_components
        entry in table_name's table_target -- the only chunk directory fremor yaml will
        actually read pp files from for that component at CMORization time, regardless of
        which chunk directory a pp file staged in this UI happens to live under. None if the
        component has no entry for this table, or that entry has no chunk configured."""
        for comp in self.table_targets_by_name[table_name].get('target_components') or []:
            if comp.get('component_name') == component_name and comp.get('chunk'):
                return iso_to_bronx_chunk(comp['chunk'])
        return None

    def is_disabled(self, table_name: str) -> bool:
        """Whether table_name's table_target currently has its ``disabled`` flag set --
        reflects staged-but-unsaved toggle_disabled() calls immediately, since those mutate
        the table_target dict in place."""
        return bool(self.table_targets_by_name[table_name].get('disabled'))

    def is_saved_disabled(self, table_name: str) -> bool:
        """Whether table_name was disabled as of the last save. Unlike ``is_disabled()``,
        this deliberately ignores staged toggles so the tree order only changes on save."""
        return self._baseline_disabled[table_name]

    def toggle_disabled(self, table_name: str) -> bool:
        """Flip table_name's ``disabled`` flag in memory, staging the change until
        save_pending() writes it back to the cmor yaml. Toggling back to the last-saved
        value (e.g. disable then re-enable before saving) drops it from disabled_dirty again.

        :return: the new disabled state.
        :rtype: bool
        """
        table_target = self.table_targets_by_name[table_name]
        new_state = not bool(table_target.get('disabled'))
        table_target['disabled'] = new_state
        if new_state == self._baseline_disabled.get(table_name, False):
            self.disabled_dirty.discard(table_name)
        else:
            self.disabled_dirty.add(table_name)
        fre_logger.info('staged disabled=%s for table %s (not yet saved)', new_state, table_name)
        return new_state

    def _snapshot_table_fields(self) -> dict:
        """Deep copy of every loaded table_target's grid/ps keys, leaving absent keys out."""
        return {
            name: {key: copy.deepcopy(table_target[key])
                   for key in _TABLE_SETTING_KEYS if key in table_target}
            for name, table_target in self.table_targets_by_name.items()
        }

    @staticmethod
    def _settings_from_fields(fields: dict) -> dict:
        """TABLE_SETTING_FIELDS values (None when unset) from a table_target, or from one
        table's _baseline_table_fields entry."""
        gridding = fields.get('gridding') or {}
        settings = {field: gridding.get(field) for field in _GRID_FIELDS}
        settings.update({field: fields.get(field) for field in _PS_FIELDS})
        return {field: (str(value) if value not in (None, '') else None)
                for field, value in settings.items()}

    def table_settings(self, table_name: str) -> dict:
        """table_name's grid (gridding.grid_label / grid_desc / nom_res) and surface-pressure
        (ps_component / ps_local_name) settings, None for each one not set -- reflects staged
        set_table_settings() calls immediately."""
        return self._settings_from_fields(self.table_targets_by_name[table_name])

    def table_ps_info(self, table_name: str) -> dict:
        """Whether table_name's MIP table has its own ps entry (``declares_ps``), and the
        component/local_key sources its varlists currently map to ps (``sources``) -- the
        first place fremor yaml looks for surface pressure, before the companion file and
        ps_component."""
        table_data = get_json_file_data(self.table_paths[table_name])
        declares_ps = table_declares_ps(table_data)
        ps_targets = {'ps', *_matching_variable_keys(table_data.get('variable_entry', {}),
                                                     'ps', self.mip_era)}
        mapped = _mapped_sources(table_name, self.varlists_by_table)
        sources = [source for target in ps_targets for source in mapped.get(target, [])]
        return {'declares_ps': declares_ps, 'sources': sorted(sources)}

    def set_table_settings(self, table_name: str, values: dict) -> bool:
        """Stage new grid/ps settings for table_name, written to the cmor yaml by
        save_pending(). Blank gridding fields leave ``gridding: null`` (CMOR then keeps the
        experiment config's grid), and blank ps fields are removed from the table_target.
        Setting them back to their last-saved values drops the table from settings_dirty.

        :param values: TABLE_SETTING_FIELDS -> value; blank or None means unset.
        :raises ValueError: if the combination is invalid, see _normalize_table_settings.
        :return: False if nothing changed, else True.
        :rtype: bool
        """
        settings = _normalize_table_settings(values)
        if settings == self.table_settings(table_name):
            return False

        table_target = self.table_targets_by_name[table_name]
        if settings['grid_label'] is None:
            table_target['gridding'] = None
        else:
            gridding = dict(table_target.get('gridding') or {})
            gridding.update({field: settings[field] for field in _GRID_FIELDS})
            table_target['gridding'] = gridding
        for field in _PS_FIELDS:
            if settings[field] is None:
                table_target.pop(field, None)
            else:
                table_target[field] = settings[field]

        baseline = self._settings_from_fields(self._baseline_table_fields[table_name])
        if settings == baseline:
            self.settings_dirty.discard(table_name)
        else:
            self.settings_dirty.add(table_name)
        fre_logger.info('staged grid/ps settings %s for table %s (not yet saved)', settings, table_name)
        return True

    def usage_count(self, component_name: str, local_key: str) -> int:
        """Number of currently-loaded (table, component) varlists in which local_key is
        mapped to a non-empty CMIP variable for the given component -- i.e. how many times
        a pp file for this component/local_key is actually referenced by the mapping, across
        every MIP table loaded into this session. Reflects staged-but-unsaved edits too,
        since those mutate varlists_by_table directly."""
        return len(self.mapped_variables(component_name, local_key))

    def _value_in(self, snapshot: dict, table_name: str, component_name: str, local_key: str):
        """local_key's value for (table_name, component_name) in a varlists_by_table-shaped
        snapshot (either the live self.varlists_by_table or self._baseline), or _UNSET if
        that component/key has no entry there at all."""
        for component, _path, data in snapshot.get(table_name, []):
            if component == component_name:
                return data.get(local_key, _UNSET)
        return _UNSET

    def undo(self) -> Optional[_Edit]:
        """Revert the single most-recently staged mapping edit (an assign or a clear --
        clear_mapping stages through set_mapping too, so both land in the same history),
        restoring that (table, component, local_key)'s prior in-memory value, or removing
        the key entirely if it had no entry before that edit. If an earlier staged edit to
        the same key is still pending, the key remains marked dirty; otherwise it's dropped
        from dirty_keys since it now matches the last-saved state again.

        :return: the reverted _Edit, or None if there was nothing to undo.
        :rtype: _Edit or None
        """
        if not self._history:
            return None
        edit = self._history.pop()
        for component, _path, data in self.varlists_by_table.get(edit.table_name, []):
            if component == edit.component_name:
                if edit.old_value is _UNSET:
                    data.pop(edit.local_key, None)
                else:
                    data[edit.local_key] = edit.old_value
                break

        key = (edit.table_name, edit.component_name, edit.local_key)
        current = self._value_in(self.varlists_by_table, *key)
        baseline = self._value_in(self._baseline, *key)
        if current == baseline:
            self.dirty_keys.discard(key)
        fre_logger.info('undid staged edit for %s/%s:%s', edit.table_name, edit.component_name,
                        edit.local_key)
        return edit

    @property
    def has_pending_changes(self) -> bool:
        """True if any staged mapping edit, disabled-flag toggle, grid/ps settings edit, or
        new target_components entry hasn't been written to disk yet."""
        return (bool(self.dirty_keys) or bool(self.disabled_dirty) or bool(self.settings_dirty)
                or bool(self.new_target_components))

    @property
    def pending_count(self) -> int:
        """Number of staged edits: mapping edits, disabled-flag toggles and tables with
        edited grid/ps settings."""
        return len(self.dirty_keys) + len(self.disabled_dirty) + len(self.settings_dirty)

    def _write_yaml_doc(self) -> None:
        """Re-serialize the full cmor yaml document back to yamlfile -- used to persist
        staged disabled-flag toggles, grid/ps settings edits and new target_components entries,
        all of which live in the yaml itself rather than a varlist JSON file. Rewrites the whole file (not just the
        changed lines), so hand-added comments/anchors/formatting in yamlfile won't survive a
        save with either staged."""
        with open(self._yamlfile, 'w', encoding='utf-8') as handle:
            yaml.safe_dump(self._yaml_doc, handle, sort_keys=False)
        fre_logger.info('saved yaml changes to %s', self._yamlfile)

    def save_pending(self) -> int:
        """Write every varlist file with a staged change to disk, and the cmor yaml itself if
        any disabled flag was toggled or a new target_components entry was staged, then clear
        dirty tracking and undo history, and re-baseline both for a future restore_pending().

        :return: number of staged edits (mapping edits, disabled-flag toggles and grid/ps
            settings edits) that were saved.
        :rtype: int
        """
        saved_count = self.pending_count
        paths_to_write = {}
        for table_name, component_name, _local_key in self.dirty_keys:
            for component, path, data in self.varlists_by_table.get(table_name, []):
                if component == component_name:
                    paths_to_write[path] = data
                    break

        for path, data in paths_to_write.items():
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump(data, handle, indent=4)
            fre_logger.info('saved varlist %s', path)

        if self.disabled_dirty or self.settings_dirty or self.new_target_components:
            self._write_yaml_doc()
            self._baseline_disabled = {
                name: bool(table_target.get('disabled'))
                for name, table_target in self.table_targets_by_name.items()
            }
            self._baseline_table_fields = self._snapshot_table_fields()
            self.disabled_dirty.clear()
            self.settings_dirty.clear()
            self.new_target_components.clear()

        self.dirty_keys.clear()
        self._history.clear()
        self._baseline = _snapshot_varlists(self.varlists_by_table)
        return saved_count

    def restore_pending(self) -> int:
        """Discard every staged-but-unsaved edit at once (mapping edits and disabled-flag
        toggles alike), restoring in-memory state to the last save_pending() call (or to the
        state at load time, if nothing has been saved yet). Also clears the undo history,
        since those edits no longer apply once the whole session has been rewound past them.

        :return: number of staged edits (mapping edits, disabled-flag toggles and grid/ps
            settings edits) that were discarded.
        :rtype: int
        """
        discarded = self.pending_count
        self.varlists_by_table = _snapshot_varlists(self._baseline)
        self.dirty_keys.clear()
        self._history.clear()
        for table_name in self.disabled_dirty:
            self.table_targets_by_name[table_name]['disabled'] = self._baseline_disabled[table_name]
        self.disabled_dirty.clear()
        for table_name in self.settings_dirty:
            table_target = self.table_targets_by_name[table_name]
            baseline = self._baseline_table_fields[table_name]
            for key in _TABLE_SETTING_KEYS:
                if key in baseline:
                    table_target[key] = copy.deepcopy(baseline[key])
                else:
                    table_target.pop(key, None)
        self.settings_dirty.clear()
        for table_name, component_name in self.new_target_components:
            target_components = self.table_targets_by_name[table_name].get('target_components') or []
            self.table_targets_by_name[table_name]['target_components'] = [
                comp for comp in target_components if comp.get('component_name') != component_name
            ]
        self.new_target_components.clear()
        fre_logger.info('restored %d staged edit(s) to last save state', discarded)
        return discarded


# ---------------------------------------------------------------------------
# the TUI itself
# ---------------------------------------------------------------------------

class TableSettingsScreen(ModalScreen):
    """Modal dialog editing one table_target's grid and surface-pressure settings. Dismisses
    with the entered TABLE_SETTING_FIELDS values (validated, not yet staged), or None if
    cancelled. Enter in any field or the Stage button submits; Escape or Cancel closes it."""

    CSS = """
    TableSettingsScreen {
        align: center middle;
    }
    #settings_dialog {
        width: 80;
        max-width: 100%;
        height: auto;
        max-height: 100%;
        border: thick $accent;
        background: $surface;
        padding: 0 1;
    }
    .settings_row {
        height: 3;
    }
    .settings_row Label {
        width: 16;
        padding-top: 1;
    }
    .settings_row Input {
        width: 1fr;
    }
    #settings_error {
        color: $error;
        height: auto;
    }
    #settings_buttons {
        height: auto;
        margin-top: 1;
    }
    #settings_buttons Button {
        margin-right: 2;
    }
    """

    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, table_name: str, settings: dict, exp_grid: dict):
        super().__init__()
        self.table_name = table_name
        self.settings = settings
        self.exp_grid = exp_grid

    def _placeholder(self, field: str) -> str:
        if field in _GRID_FIELDS:
            exp_value = self.exp_grid.get(field)
            return (f'empty: use exp_json ({exp_value})' if exp_value
                    else "empty: use the experiment config's")
        if field == 'ps_component':
            return 'optional pp component holding ps, e.g. atmos'
        return 'default: ps'

    def compose(self) -> ComposeResult:
        """Build the table settings dialog controls."""
        with VerticalScroll(id='settings_dialog'):
            yield Static(f'{self.table_name}: grid and surface-pressure settings')
            for field in TABLE_SETTING_FIELDS:
                with Horizontal(classes='settings_row'):
                    yield Label(field)
                    yield Input(value=self.settings.get(field) or '',
                                placeholder=self._placeholder(field), id=f'field_{field}')
            yield Static('', id='settings_error')
            with Horizontal(id='settings_buttons'):
                yield Button('Stage', variant='primary', id='settings_ok')
                yield Button('Cancel', id='settings_cancel')

    def _submit(self) -> None:
        values = {field: self.query_one(f'#field_{field}', Input).value
                  for field in TABLE_SETTING_FIELDS}
        try:
            _normalize_table_settings(values)
        except ValueError as exc:
            self.query_one('#settings_error', Static).update(str(exc))
            return
        self.dismiss(values)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter in any field submits the dialog."""
        event.stop()
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Stage submits the dialog, Cancel closes it."""
        event.stop()
        if event.button.id == 'settings_ok':
            self._submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        """Escape closes the dialog without staging anything."""
        self.dismiss(None)


# what each reduce method (see cmor_reduce) does, for the reduce picker
_REDUCE_DESCRIPTIONS = {
    None: 'none -- CMORize the input as it is',
    'zonal_mean': 'zonal_mean -- average over longitude (needs a 1-D longitude axis)',
}
_NO_REDUCE_ID = 'none'


class ReduceScreen(ModalScreen):
    """Modal picker for a mapping's reduce method. Dismisses with ``{'reduce': method}``
    (method None for no reduction) when an option is chosen with Enter, or None if cancelled
    with Escape."""

    CSS = """
    ReduceScreen {
        align: center middle;
    }
    #reduce_dialog {
        width: 80;
        max-width: 100%;
        height: auto;
        border: thick $accent;
        background: $surface;
        padding: 0 1;
    }
    #reduce_options {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, title: str, current: Optional[str]):
        super().__init__()
        self.title_text = title
        self.current = current

    def compose(self) -> ComposeResult:
        """Build the reduction-method picker."""
        methods = [None] + sorted(REDUCE_METHODS)
        options = [Option(_REDUCE_DESCRIPTIONS.get(method, method), id=method or _NO_REDUCE_ID)
                   for method in methods]
        with Vertical(id='reduce_dialog'):
            yield Static(self.title_text)
            option_list = OptionList(*options, id='reduce_options')
            option_list.highlighted = methods.index(self.current) if self.current in methods else 0
            yield option_list
            yield Static('Enter to stage, Escape to cancel', classes='hint')

    def on_mount(self) -> None:
        """Focus the options, so the arrow keys and Enter work straight away."""
        self.query_one('#reduce_options', OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Enter on an option chooses it."""
        event.stop()
        option_id = event.option.id
        self.dismiss({'reduce': None if option_id == _NO_REDUCE_ID else option_id})

    def action_cancel(self) -> None:
        """Escape closes the picker without staging anything."""
        self.dismiss(None)


class MapApp(App):
    """Two-pane TUI: MIP-table mapping-status tree on the left, pp-directory browser +
    NetCDF preview on the right. Press 'm' to stage assigning the selected pp file to the
    selected CMIP variable (replacing the selected source, if any), 'a' to stage it as an
    extra source instead, 'd' to stage clearing a selected existing mapping, 't' to stage
    toggling the disabled flag of the MIP table currently selected (or containing the
    currently selected variable/source), 'e' to edit that table's grid and surface-pressure
    settings in a dialog (selecting the table node itself shows them), 'z' to pick the reduce
    method of the selected mapping, 'u' to undo the single most recent staged mapping
    edit, 'R' to restore every staged edit back to the last save, 's' to save all staged
    changes to disk, 'r' to refresh the tree (only with nothing staged), and 'q' to quit ('q'
    again to confirm if there are unsaved staged changes). Staged-but-unsaved mapping nodes are marked in place
    (without rebuilding the tree, so expanded branches stay expanded while batching edits)
    and are only cleared once 's' actually writes them out. 'u' also works in place, putting
    back the label the undone edit's node had before it -- a rebuild would re-categorize
    every staged edit, e.g. moving a multiply-mapped variable with a staged-cleared source
    into Mapped and losing its '(deleted)' marker -- which is also why 'r' refuses to rebuild
    while anything is staged. 'R' rebuilds the tree, since it can affect many nodes at once. A
    disabled-flag toggle always updates its table node's label in place, immediately -- it
    doesn't participate in 'u' undo (toggling again reverses it just as easily), but does count
    toward 'R' restore and 's' save like any other staged edit."""

    CSS = """
    #cmip_pane {
        width: 1fr;
    }
    #cmip_tree {
        height: 2fr;
        border: solid $accent;
    }
    #cmip_detail_scroll {
        height: 1fr;
        border: solid $accent;
    }
    #cmip_detail {
        height: auto;
        padding: 1 2;
    }
    #pp_pane {
        width: 1fr;
    }
    #selected_cmip {
        height: 4;
        border: solid $accent;
        padding: 0 2;
    }
    #pp_tree {
        height: 2fr;
        border: solid $accent;
    }
    #preview_scroll {
        height: 1fr;
        border: solid $accent;
    }
    #preview {
        height: auto;
        padding: 1 2;
    }
    """

    BINDINGS = [
        ('m', 'assign_mapping', 'Stage mapping'),
        ('a', 'add_mapping', 'Stage extra source'),
        ('d', 'clear_mapping', 'Stage clear'),
        ('t', 'toggle_disabled', 'Toggle table disabled'),
        ('e', 'edit_table_settings', 'Edit grid/ps'),
        ('z', 'set_reduce', 'Set reduce'),
        ('u', 'undo', 'Undo last edit'),
        ('R', 'restore_pending', 'Restore to last save'),
        ('s', 'save_pending', 'Save staged changes'),
        ('r', 'refresh_tree', 'Refresh'),
        ('q', 'quit', 'Quit'),
    ]

    # Tree.set_label() runs labels through Rich's markup parser: [strike]...[/strike] below is
    # honored intentionally, but literal square brackets elsewhere must be avoided since
    # they'd otherwise be silently swallowed as (invalid) style tags rather than shown as text.
    PENDING_SUFFIX = '  (unsaved)'

    NO_CMIP_SELECTION = 'no CMIP variable selected'

    NO_CMIP_DETAIL = 'select a CMIP variable to see its MIP table definition'

    STARTUP_MESSAGE = (
        'Loading MIP table reports and scanning pp components...\n'
        'Large tables and archive/network filesystems may take a while.'
    )

    def __init__(self, session: MapSession):
        super().__init__()
        self.session = session
        self.selected_cmip: Optional[dict] = None
        self.selected_cmip_node = None
        # tracks whichever MIP table is currently "in context" in the cmip tree -- set on
        # selecting the table node itself, or any var/source node within it -- so 't' can
        # toggle that table's disabled flag without requiring the table node exactly.
        self.selected_table_name: Optional[str] = None
        self.selected_pp: Optional[dict] = None
        self.table_nodes = {}
        self._quit_confirmed = False
        # bumped on every pp-file selection; a background preview worker's result is only
        # applied if it still matches the generation current when it finishes -- since a
        # thread already running ncinfo/netCDF4 I/O can't actually be killed, this is what
        # makes a superseded (still in-flight) preview effectively "cancelled" from the
        # user's point of view: its result is simply discarded once it arrives.
        self._preview_generation = 0
        # mapped-MIP-variables text for the currently selected pp file, computed synchronously
        # on selection and re-prepended to the preview box once the backgrounded nc preview
        # (which replaces the whole box) lands.
        self._selected_pp_mapped_text = ''
        # (table, component, local_key, cmip_var, node) of the most recent 'm', so 'z' can set a
        # reduce method on a just-mapped variable whose tree node isn't a source node yet
        self._last_assigned = None
        # one entry per edit in the session's undo history, in the same order, so 'u' can
        # restore the affected node's label in place: (node, label before the edit), or
        # (None, None) for an edit no node shows (the new source of a reassignment) or whose
        # node a rebuild has since replaced -- 'r' is blocked while anything is staged, so
        # that only happens to edits that no longer change anything
        self._undo_labels = []

    def compose(self) -> ComposeResult:
        """Build the mapping interface panes and their initial content."""
        with Horizontal():
            with Vertical(id='cmip_pane'):
                yield Tree('MIP Tables', id='cmip_tree')
                # a bare Static clips whatever overflows its height, so each detail box sits
                # in a VerticalScroll that gives it a scrollbar (and keyboard scrolling once
                # focused)
                with VerticalScroll(id='cmip_detail_scroll'):
                    yield Static(self.STARTUP_MESSAGE, id='cmip_detail')
            with Vertical(id='pp_pane'):
                yield Static(self.NO_CMIP_SELECTION, id='selected_cmip')
                yield Tree(self.session.pp_dir, id='pp_tree')
                with VerticalScroll(id='preview_scroll'):
                    yield Static('select a pp file to preview', id='preview')
        yield Footer()

    def _format_selected_cmip(self, data: Optional[dict]) -> str:
        """Render the currently-selected CMIP variable for the box above the pp browser."""
        if data is None:
            return self.NO_CMIP_SELECTION
        label = f'selected: {data["table"]} / {data["var"]}'
        if data.get('kind') == 'source':
            label += f'\ncurrent source: {data["component"]}:{data["local_key"]}'
        return label

    def _set_detail_text(self, box_id: str, text: str) -> None:
        """Replace a detail box's text and scroll it back to the top, so new content isn't
        shown from wherever the previous content had been scrolled to."""
        box = self.query_one(f'#{box_id}', Static)
        box.update(text)
        box.parent.scroll_home(animate=False)

    def _show_table_settings(self, table_name: str) -> None:
        """Fill the detail box under the cmip tree with a MIP table's grid and
        surface-pressure settings, shown when the table node itself is selected."""
        self._set_detail_text('cmip_detail', _format_table_settings(
            table_name, self.session.table_settings(table_name), self.session.exp_grid,
            self.session.table_ps_info(table_name), self.session.table_freq(table_name)))

    def _update_cmip_detail(self, data: dict) -> None:
        """Refresh the detail box under the cmip tree with the selected variable's own MIP
        table definition (long_name, units, etc.) -- independent of its mapping status."""
        definitions = self.session.variable_definitions(data['table'], data['var'])
        self._set_detail_text('cmip_detail', _format_variable_detail(data['var'], definitions))

    def on_ready(self) -> None:
        """Populate after Textual paints its first frame so the loading message is visible."""
        self._populate_cmip_tree()
        self._populate_pp_root()
        self._set_detail_text('cmip_detail', self.NO_CMIP_DETAIL)

    # ---- cmip tree ----

    def _table_label(self, table_name: str, report: dict) -> str:
        label = f'{table_name} ({report["reference_var_count"]} vars'
        table_freq = self.session.table_freq(table_name)
        if table_freq:
            label += f', freq={table_freq}'
        grid_label = self.session.table_settings(table_name)['grid_label']
        if grid_label:
            label += f', grid={grid_label}'
        label += ')'
        disabled = self.session.is_disabled(table_name)
        if disabled:
            label += '  (disabled)'
        pending = sum(1 for (t, _c, _k) in self.session.dirty_keys if t == table_name)
        if table_name in self.session.disabled_dirty:
            pending += 1
        if table_name in self.session.settings_dirty:
            pending += 1
        if pending:
            label += f' -- {pending} unsaved'
        if disabled:
            label = f'[dim italic]{label}[/dim italic]'
        return label

    @staticmethod
    def _brand_note(brand: Optional[str]) -> str:
        """A source label's CMIP7 '(brand=...)' note, or nothing without a brand."""
        return f'  (brand={brand})' if brand else ''

    def _source_label(self, base_label: str, table_name: str, component: str,
                      local_key: str) -> str:
        """Applied while rebuilding the tree (e.g. on manual refresh before saving): a
        still-mapped node whose (table, component, local_key) has a staged-but-unsaved edit
        is flagged generically -- a cleared mapping never reaches here, since it no longer
        produces a mapped-source node at all once the report is recomputed."""
        reduce = self.session.mapping_reduce(table_name, component, local_key)
        if reduce is not None:
            base_label += f'  (reduce={reduce})'
        if (table_name, component, local_key) in self.session.dirty_keys:
            return base_label + self.PENDING_SUFFIX
        return base_label

    def _populate_unmapped_node(self, table_node, table_name: str, report: dict) -> None:
        """Add the table's unmapped variables to its tree node."""
        unmapped = report['unmapped']
        unmapped_node = table_node.add(
            f'Unmapped ({len(unmapped)})', data={'kind': 'branch'})
        for var in unmapped:
            unmapped_node.add_leaf(
                var, data={'kind': 'var', 'table': table_name, 'var': var})

    def _populate_mapped_node(self, table_node, table_name: str, report: dict) -> None:
        """Add one-to-one and CMIP7 multi-brand variables to the mapped tree node."""
        # A CMIP7 variable may be mapped once per source when each source has a distinct brand.
        mapped_sources = {
            var: [(comp, key, None)] for var, (comp, key) in report['one_to_one_mapped'].items()
        }
        mapped_sources.update(report.get('multi_brand_mapped', {}))
        mapped_node = table_node.add(
            f'Mapped ({len(mapped_sources)})', data={'kind': 'branch'})
        for var in sorted(mapped_sources):
            for component, local_key, brand in mapped_sources[var]:
                label = f'{var} <- {component}:{local_key}' + self._brand_note(brand)
                mapped_node.add_leaf(
                    self._source_label(label, table_name, component, local_key),
                    data={'kind': 'source', 'table': table_name, 'var': var,
                          'component': component, 'local_key': local_key})

    def _populate_multiply_mapped_node(self, table_node, table_name: str,
                                       report: dict) -> None:
        """Add multiply-mapped variables and their source entries to the tree."""
        multiply_mapped = report['multiply_mapped']
        multi_node = table_node.add(
            f'Multiply-mapped ({len(multiply_mapped)})', data={'kind': 'branch'})
        for var, entries in multiply_mapped.items():
            var_node = multi_node.add(
                f'{var} ({len(entries)})',
                data={'kind': 'var', 'table': table_name, 'var': var})
            brands = report.get('multiply_mapped_brands', {}).get(var)
            for index, (component, local_key) in enumerate(entries):
                label = f'{component}:{local_key}'
                if brands:
                    label += self._brand_note(brands[index] or 'unresolved')
                var_node.add_leaf(
                    self._source_label(label, table_name, component, local_key),
                    data={'kind': 'source', 'table': table_name, 'var': var,
                          'component': component, 'local_key': local_key})

    def _populate_unknown_node(self, table_node, table_name: str, report: dict) -> None:
        """Add unknown-mapped variables and their source entries to the tree."""
        unknown_mapped = report['unknown_mapped']
        unknown_node = table_node.add(
            f'Unknown ({len(unknown_mapped)})', data={'kind': 'branch'})
        for var in unknown_mapped:
            sources = report['unknown_sources'].get(var, [])
            var_node = unknown_node.add(
                f'{var} ({len(sources)})',
                data={'kind': 'var', 'table': table_name, 'var': var})
            for component, local_key in sources:
                var_node.add_leaf(
                    self._source_label(f'{component}:{local_key}',
                                       table_name, component, local_key),
                    data={'kind': 'source', 'table': table_name, 'var': var,
                          'component': component, 'local_key': local_key})

    def _populate_cmip_tree(self, preserve_table_expansion: bool = False) -> None:
        """Rebuild the MIP tree with status categories collapsed.

        On initial population (and ordinary refreshes), table nodes are collapsed too. A
        save may preserve the table nodes the user opened while still collapsing their
        Unmapped, Mapped, Multiply-mapped, and Unknown children.
        """
        tree = self.query_one('#cmip_tree', Tree)
        expanded_tables = {
            (node.data or {}).get('table')
            for node in tree.root.children
            if preserve_table_expansion and node.is_expanded
        }
        tree.root.remove_children()
        self.table_nodes = {}
        self._undo_labels = [(None, None)] * len(self._undo_labels)
        # Keep both groups alphabetical, but make active tables the first thing users see.
        # Use the last-saved state so staged toggles don't move a table out from under the
        # user's cursor; the new position takes effect when the toggle is saved.
        for table_name in sorted(
            self.session.table_names,
            key=lambda name: (self.session.is_saved_disabled(name), name),
        ):
            report = self.session.table_report(table_name)
            table_node = tree.root.add(
                self._table_label(table_name, report),
                data={'kind': 'table', 'table': table_name},
                expand=table_name in expanded_tables,
            )
            self.table_nodes[table_name] = table_node
            self._populate_unmapped_node(table_node, table_name, report)
            self._populate_mapped_node(table_node, table_name, report)
            self._populate_multiply_mapped_node(table_node, table_name, report)
            self._populate_unknown_node(table_node, table_name, report)

    # ---- pp tree (lazily populated on expand) ----

    def _populate_pp_root(self) -> None:
        tree = self.query_one('#pp_tree', Tree)
        tree.root.data = {'kind': 'root'}
        for component_dir in _discover_pp_components(self.session.pp_dir):
            has_ts = (Path(component_dir) / 'ts').is_dir()
            has_static = _discover_static_file(component_dir) is not None
            tree.root.add(
                Path(component_dir).name,
                data={'kind': 'component', 'path': component_dir,
                      'component': Path(component_dir).name},
                allow_expand=has_ts or has_static,
            )
        tree.root.expand()

    @staticmethod
    def _pp_var_label(local_var: str, files: list, usage_count: int) -> str:
        """Render one pp-tree entry's label: just the local variable name, the year(s) its
        file(s) cover (merged, noting any gaps), and how many of the currently-loaded MIP
        tables' varlists actually map it to a CMIP variable -- the same three pieces of
        information regardless of whether the variable has one file or many (e.g. one file
        per year), so the tree never grows a long run of near-identical file leaves."""
        coverage = _format_year_coverage(
            [year_range for _nc_path, year_range in files if year_range is not None])
        return f'{local_var}  [{coverage}]  (used {usage_count}x)'

    def _ensure_pp_node_populated(self, node) -> None:
        """Populate a lazily-loaded pp_tree node's children, if not already populated.
        Shared by on_tree_node_expanded (user-driven expand) and _navigate_pp_tree_to
        (programmatic navigation), which can't wait on the NodeExpanded message's async
        round-trip through the app's event handler."""
        if node.children:
            return  # already populated on a prior expand

        data = node.data or {}
        kind = data.get('kind')
        if kind == 'component':
            for freq in _discover_freqs(data['path']):
                node.add(freq, data={'kind': 'freq', 'path': data['path'],
                                     'component': data['component'], 'freq': freq})
            static_file = _discover_static_file(data['path'])
            if static_file is not None:
                node.add(STATIC_FREQ, data={'kind': 'static', 'path': data['path'],
                                            'component': data['component'], 'freq': STATIC_FREQ,
                                            'static_file': static_file})
        elif kind == 'static':
            self._populate_static_node(node, data)
        elif kind == 'freq':
            for chunk in _discover_chunks(data['path'], data['freq']):
                node.add(chunk, data={'kind': 'chunk', 'path': data['path'],
                                      'component': data['component'],
                                      'freq': data['freq'], 'chunk': chunk})
        elif kind == 'chunk':
            nc_paths = _discover_nc_files(data['path'], data['freq'], data['chunk'])
            grouped = _group_pp_files_by_variable(nc_paths)
            for local_var in sorted(grouped):
                files = grouped[local_var]
                usage_count = self.session.usage_count(data['component'], local_var)
                node.add_leaf(
                    self._pp_var_label(local_var, files, usage_count),
                    data={'kind': 'pp_var', 'path': files[0][0], 'component': data['component'],
                          'local_key': local_var, 'freq': data['freq'], 'chunk': data['chunk'],
                          'files': files})

    def _populate_static_node(self, node, data: dict) -> None:
        """List the time-invariant variables in a component's static file as pp_var leaves --
        unless the file is still on tape, since reading it would trigger (or block on) a
        tape retrieval."""
        static_file = data['static_file']
        dmls_state = _dmls_state_for_file(Path(static_file), self.session.dmls_bin)
        on_tape = (dmls_state not in DMLS_DISK_RESIDENT_STATES if dmls_state is not None
                   else not _is_file_staged(Path(static_file)))
        if on_tape:
            node.add_leaf(f'(still on tape, stage {Path(static_file).name} to list its variables)',
                          data={'kind': 'info'})
            return
        try:
            local_vars = static_file_variables(static_file)
        except (OSError, RuntimeError) as exc:
            fre_logger.warning('could not read static file %s: %s', static_file, exc)
            node.add_leaf(f'(could not read {Path(static_file).name})', data={'kind': 'info'})
            return
        for local_var in local_vars:
            usage_count = self.session.usage_count(data['component'], local_var)
            node.add_leaf(
                f'{local_var}  [{STATIC_FREQ}]  (used {usage_count}x)',
                data={'kind': 'pp_var', 'path': static_file, 'component': data['component'],
                      'local_key': local_var, 'freq': STATIC_FREQ, 'chunk': None,
                      'files': [(static_file, None)]})

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        """Populate a pp-tree node when the user expands it."""
        if event.control.id != 'pp_tree':
            return
        self._ensure_pp_node_populated(event.node)

    def _select_pp_tree_node(self, ancestor_nodes, file_node) -> None:
        """Expand every node in `ancestor_nodes` (component/freq/chunk) then select and scroll
        to `file_node`."""
        tree = self.query_one('#pp_tree', Tree)
        for ancestor in ancestor_nodes:
            ancestor.expand()
        # Tree.move_cursor (inside select_node) trusts file_node._line, which is only kept
        # current by Tree's own on-idle rebuild -- accessing last_line forces that rebuild
        # synchronously so the newly-expanded ancestors are accounted for before we jump the
        # cursor to a child.
        _ = tree.last_line
        tree.select_node(file_node)
        tree.scroll_to_node(file_node)

    def _navigate_pp_tree_to(self, component: str, local_key: str,
                             table_freq: Optional[str] = None) -> bool:
        """Expand and select the pp_tree leaf for (component, local_key), if such a pp file
        is discoverable on disk under pp_dir. Populates whatever component/freq/chunk nodes
        are needed along the way (bypassing the lazy on-expand population, since that only
        runs in response to a user-driven expand). Selecting the leaf posts a NodeSelected
        message, so on_tree_node_selected picks it up and refreshes the preview box exactly
        as if the user had clicked it.

        If table_freq is given, a pp file living under that freq is preferred -- that's the
        only freq directory fremor yaml will actually read from for this table at
        CMORization time. If no such file exists but one with a matching local_key turns up
        under a *different* freq, that's navigated to instead (so the source is still
        visible) with a warning notification, since it isn't actually the file that will be
        used at CMORization time.

        :return: True if the file was found (under table_freq or, failing that, any freq)
            and navigated to, False otherwise (e.g. it isn't on disk anywhere, or the
            component directory itself isn't present under pp_dir).
        :rtype: bool
        """
        tree = self.query_one('#pp_tree', Tree)
        component_node = next(
            (n for n in tree.root.children if (n.data or {}).get('component') == component),
            None)
        if component_node is None:
            return False

        self._ensure_pp_node_populated(component_node)
        mismatched_fallback = None  # (freq_node, ancestor_nodes, file_node) under a different freq
        for freq_node in component_node.children:
            self._ensure_pp_node_populated(freq_node)
            # a static node lists its variables directly, a freq node by chunk
            if (freq_node.data or {}).get('kind') == 'static':
                leaf_parents = [(freq_node, [component_node, freq_node])]
            else:
                leaf_parents = []
                for chunk_node in freq_node.children:
                    self._ensure_pp_node_populated(chunk_node)
                    leaf_parents.append((chunk_node, [component_node, freq_node, chunk_node]))
            for parent_node, ancestor_nodes in leaf_parents:
                for child_node in parent_node.children:
                    child_data = child_node.data or {}
                    if child_data.get('local_key') != local_key:
                        continue
                    file_node = child_node
                    if table_freq is None or (freq_node.data or {}).get('freq') == table_freq:
                        self._select_pp_tree_node(ancestor_nodes, file_node)
                        return True
                    if mismatched_fallback is None:
                        mismatched_fallback = (freq_node, ancestor_nodes, file_node)

        if mismatched_fallback is not None:
            freq_node, ancestor_nodes, file_node = mismatched_fallback
            self._select_pp_tree_node(ancestor_nodes, file_node)
            self.notify(
                f'{component}:{local_key} was only found under freq '
                f'"{(freq_node.data or {}).get("freq")}", not this table\'s configured freq '
                f'"{table_freq}" -- fremor yaml will not actually use this file at '
                'CMORization time', severity='warning')
            return True
        return False

    # ---- selection tracking ----

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        """Update selected mapping details and preview the selected pp file."""
        data = event.node.data or {}
        kind = data.get('kind')

        if event.control.id == 'cmip_tree':
            if 'table' in data:
                self.selected_table_name = data['table']
            if kind == 'table':
                self._show_table_settings(data['table'])
            if kind not in ('var', 'source'):
                return
            self.selected_cmip = data
            self.selected_cmip_node = event.node
            self.query_one('#selected_cmip', Static).update(self._format_selected_cmip(data))
            self._update_cmip_detail(data)
            if kind == 'source':
                # covers both a one-to-one mapping and one particular source of a
                # multiply-mapped variable -- both carry component/local_key here.
                component_freq = self.session.component_freq(data['table'], data['component'])
                found = self._navigate_pp_tree_to(data['component'], data['local_key'], component_freq)
                if not found:
                    self.notify(
                        f'pp file for {data["component"]}:{data["local_key"]} not found '
                        'under pp_dir', severity='warning')

        elif event.control.id == 'pp_tree':
            if kind != 'pp_var':
                return
            self.selected_pp = data
            self._preview_generation += 1
            mapped = self.session.mapped_variables(data['component'], data['local_key'])
            self._selected_pp_mapped_text = _format_mapped_variables(mapped)
            self._set_detail_text(
                'preview', f'{self._selected_pp_mapped_text}\n\nloading preview for '
                f'"{data["local_key"]}"...')
            # data['path'] is the earliest of this variable's files (see
            # _group_pp_files_by_variable) -- with many files collapsed into one tree entry,
            # that's the one shown, since there's no single "the" file to prefer otherwise.
            self._load_preview(data['path'], data['local_key'], self._preview_generation)

    # ---- pp file preview (backgrounded so the TUI stays responsive) ----

    @work(exclusive=True, thread=True, group='pp_preview')
    def _load_preview(self, path: str, local_key: str, generation: int) -> None:
        """Runs dmls/ncinfo/netCDF4 (all potentially slow, e.g. over a network filesystem) in
        a background thread. exclusive=True cancels the *previous* worker in this group as
        soon as a new selection starts one, but a Python thread already blocked in
        subprocess/file I/O can't actually be interrupted -- so `generation` is what actually
        prevents a stale, still-in-flight preview from clobbering a newer selection's result
        once it eventually finishes.

        Checks dmls status first: a file not yet retrieved from tape ('REG'/'DUL' via dmls,
        or the stat-based heuristic as a fallback) shows a "still on tape" message instead of
        a preview, since opening/inspecting it would otherwise silently trigger (or block on)
        a tape retrieval."""
        dmls_state = _dmls_state_for_file(Path(path), self.session.dmls_bin)
        on_tape = (dmls_state not in DMLS_DISK_RESIDENT_STATES if dmls_state is not None
                  else not _is_file_staged(Path(path)))
        if on_tape:
            text = _format_tape_message(local_key, path, dmls_state)
        else:
            source, preview_data = _preview_nc_file(path, local_key, self.session.ncinfo_bin)
            text = _format_preview_text(local_key, source, preview_data)
        self.call_from_thread(self._apply_preview_result, generation, text)

    def _apply_preview_result(self, generation: int, text: str) -> None:
        if generation != self._preview_generation:
            return  # superseded by a newer pp-file selection -- discard this stale result
        self._set_detail_text('preview', f'{self._selected_pp_mapped_text}\n\n{text}')

    # ---- actions ----

    def _refresh_table_pending_label(self, table_name: str) -> None:
        table_node = self.table_nodes.get(table_name)
        if table_node is not None:
            report = self.session.table_report(table_name)
            table_node.set_label(self._table_label(table_name, report))

    def _record_undo_label(self, node) -> None:
        """Remember `node`'s current label for 'u', right before the session edit that is
        about to relabel it is staged."""
        self._undo_labels.append((node, node.label) if node is not None else (None, None))

    def _mark_assigned(self, node, table_name: str, component: str, local_key: str) -> None:
        """Flag a node as staged to be (re)mapped to a new pp source, in place -- no tree
        rebuild, so expanded branches stay expanded while the user keeps batching edits.
        Shows exactly what it's now pointing at rather than a generic 'unsaved' note."""
        if node is not None:
            suffix = f'  <- {component}:{local_key}'
            label = str(node.label)
            if not label.endswith(suffix):
                node.set_label(label + suffix)
        self._refresh_table_pending_label(table_name)

    def _mark_deleted(self, node, table_name: str) -> None:
        """Flag a node as staged for deletion, in place -- struck through and labeled
        '(deleted)' rather than a generic 'unsaved' note, which read ambiguously (deleted vs.
        still mapped but unsaved)."""
        if node is not None:
            label = str(node.label)
            if not label.endswith('  (deleted)'):
                node.set_label(f'[strike]{label}[/strike]  (deleted)')
        self._refresh_table_pending_label(table_name)

    def action_assign_mapping(self) -> None:
        """Stage mapping the selected pp file to the selected CMIP variable, replacing the
        selected source, if any."""
        self._stage_mapping(replace=True)

    def action_add_mapping(self) -> None:
        """Stage mapping the selected pp file to the selected CMIP variable as an extra
        source, keeping the selected one -- e.g. a second CMIP7 brand of the variable."""
        self._stage_mapping(replace=False)

    def _stage_mapping(self, replace: bool) -> None:
        if self.selected_cmip is None or self.selected_pp is None:
            self.notify('select both a CMIP variable and a pp file first', severity='warning')
            return
        table_name = self.selected_cmip['table']
        cmip_var = self.selected_cmip['var']
        component = self.selected_pp['component']
        local_key = self.selected_pp['local_key']
        component_freq = self.session.component_freq(table_name, component)
        pp_freq = self.selected_pp.get('freq')
        if pp_freq == STATIC_FREQ and component_freq != STATIC_FREQ:
            self.notify(
                f'{local_key} comes from {component}\'s static file, but {table_name} is not a '
                f'static table target (freq "{STATIC_FREQ}") -- map time-invariant variables in a '
                f'cmor yaml made by fremor config --freq {STATIC_FREQ} instead.', severity='error')
            return
        if component_freq and pp_freq and component_freq != pp_freq:
            self.notify(
                f'{component} in {table_name} is configured for freq "{component_freq}", but the selected pp '
                f'file is under freq "{pp_freq}" -- fremor yaml would never actually find '
                f'{local_key} there at CMORization time. Pick a pp file under "{component_freq}" '
                'instead.', severity='error')
            return
        component_chunk = self.session.component_chunk(table_name, component)
        pp_chunk = self.selected_pp.get('chunk')
        if component_chunk and pp_chunk and component_chunk != pp_chunk:
            self.notify(
                f'{component} in {table_name} is configured for chunk "{component_chunk}", '
                f'but the selected pp file is under chunk "{pp_chunk}" -- fremor yaml would '
                f'never actually find {local_key} there at CMORization time. Pick a pp file '
                f'under "{component_chunk}" instead.', severity='error')
            return

        # reassigning an already-mapped source (rather than mapping a previously-unmapped
        # variable) must clear its old (component, local_key) too, once the new mapping is
        # staged successfully -- otherwise both old and new sources stay mapped to cmip_var,
        # which fremor check would then flag as multiply-mapped.
        reassigning_source = replace and self.selected_cmip.get('kind') == 'source'
        old_component = self.selected_cmip.get('component')
        old_local_key = self.selected_cmip.get('local_key')

        try:
            self.session.set_mapping(
                table_name, component, local_key, cmip_var, chunk=self.selected_pp.get('chunk'),
                freq=pp_freq,
                data_series_type=STATIC_DATA_SERIES_TYPE if pp_freq == STATIC_FREQ else 'ts')
        except ValueError as exc:
            self.notify(str(exc), severity='error')
            return

        assigned_node = None
        if reassigning_source and (old_component, old_local_key) != (component, local_key):
            self._record_undo_label(None)
            self._record_undo_label(self.selected_cmip_node)
            self.session.clear_mapping(table_name, old_component, old_local_key)
            self._mark_deleted(self.selected_cmip_node, table_name)
        else:
            self._record_undo_label(self.selected_cmip_node)
            self._mark_assigned(self.selected_cmip_node, table_name, component, local_key)
            assigned_node = self.selected_cmip_node
        self._last_assigned = (table_name, component, local_key, cmip_var, assigned_node)

        self.notify(f'staged {local_key} ({component}) -> {cmip_var} in {table_name} '
                   "(press 's' to save)")
        self._quit_confirmed = False

        # a table variable with no longitude (e.g. AERmonZ ta) is usually mapped from a lat-lon
        # pp file, so offer its zonal mean -- the user picks 'none' if the file is zonal already
        if _is_zonal_mean(self.session.variable_definitions(table_name, cmip_var)) and \
                self.session.mapping_reduce(table_name, component, local_key) is None:
            self._open_reduce_picker(table_name, component, local_key, cmip_var, assigned_node,
                                     suggested='zonal_mean')

    def _reduce_target(self) -> Optional[tuple]:
        """(table, component, local_key, cmip_var, node) of the mapping 'z' acts on: the
        selected source node, or the selected variable if it was just mapped with 'm'."""
        data = self.selected_cmip
        if data is None:
            return None
        if data.get('kind') == 'source':
            return (data['table'], data['component'], data['local_key'], data['var'],
                    self.selected_cmip_node)
        if self._last_assigned is not None and self._last_assigned[4] is self.selected_cmip_node:
            return self._last_assigned
        return None

    def action_set_reduce(self) -> None:
        """Open the reduce-method picker for the selected mapping."""
        target = self._reduce_target()
        if target is None:
            self.notify('select a mapped component:local_key source (or a variable just mapped '
                        "with 'm') to set its reduce method", severity='warning')
            return
        self._open_reduce_picker(*target)

    def _open_reduce_picker(self, table_name: str, component: str, local_key: str,
                            cmip_var: str, node, suggested: Optional[str] = None) -> None:
        current = self.session.mapping_reduce(table_name, component, local_key)
        title = f'reduce method for {table_name} / {cmip_var} <- {component}:{local_key}'
        if suggested is not None:
            title += f'\n{cmip_var} has no longitude in {table_name}; suggesting {suggested}'
        self.push_screen(
            ReduceScreen(title, suggested if suggested is not None else current),
            callback=lambda choice: self._stage_reduce(table_name, component, local_key, node,
                                                       choice))

    def _stage_reduce(self, table_name: str, component: str, local_key: str, node,
                      choice: Optional[dict]) -> None:
        """ReduceScreen's dismiss callback: stage the chosen reduce method, if any."""
        if choice is None:
            return
        reduce = choice['reduce']
        try:
            changed = self.session.set_reduce(table_name, component, local_key, reduce)
        except ValueError as exc:
            self.notify(str(exc), severity='error')
            return
        if not changed:
            return
        self._record_undo_label(node)
        if node is not None:
            node.set_label(self._with_reduce_label(str(node.label), reduce))
        self._refresh_table_pending_label(table_name)
        self.notify(f"staged reduce={reduce or 'none'} for {component}:{local_key} in "
                    f"{table_name} (press 's' to save)")
        self._quit_confirmed = False

    def _with_reduce_label(self, label: str, reduce: Optional[str]) -> str:
        """A tree label with its '(reduce=...)' note replaced by `reduce`'s, and marked
        unsaved unless it already shows a staged '<- component:local_key' assignment."""
        label = re.sub(r'  \(reduce=[^)]*\)', '', label)
        if label.endswith(self.PENDING_SUFFIX):
            label = label[:-len(self.PENDING_SUFFIX)]
        if reduce is not None:
            label += f'  (reduce={reduce})'
        if '  <- ' not in label:
            label += self.PENDING_SUFFIX
        return label

    def action_clear_mapping(self) -> None:
        """Stage removal of the selected component-to-variable mapping."""
        if self.selected_cmip is None or self.selected_cmip.get('kind') != 'source':
            self.notify('select an existing component:local_key mapping to clear',
                        severity='warning')
            return
        table_name = self.selected_cmip['table']
        component = self.selected_cmip['component']
        local_key = self.selected_cmip['local_key']
        self._record_undo_label(self.selected_cmip_node)
        self.session.clear_mapping(table_name, component, local_key)
        self.notify(f'staged clearing {local_key} ({component}) in {table_name} '
                   "(press 's' to save)")
        self._mark_deleted(self.selected_cmip_node, table_name)
        # keep the MIP variable itself selected so a replacement can be mapped straight away
        # ('m') -- the source's parent var node under Multiply-mapped/Unknown, or the
        # one-to-one leaf itself, now standing for its no-longer-mapped variable
        parent = self.selected_cmip_node.parent if self.selected_cmip_node is not None else None
        if parent is not None and (parent.data or {}).get('kind') == 'var':
            self.selected_cmip = parent.data
            self.selected_cmip_node = parent
        else:
            self.selected_cmip = {'kind': 'var', 'table': table_name,
                                  'var': self.selected_cmip['var']}
        self.query_one('#selected_cmip', Static).update(
            self._format_selected_cmip(self.selected_cmip))
        self._quit_confirmed = False

    def action_toggle_disabled(self) -> None:
        """Stage enabling or disabling the selected MIP table."""
        table_name = self.selected_table_name
        if table_name is None:
            self.notify('select a MIP table (or one of its variables) first', severity='warning')
            return
        new_state = self.session.toggle_disabled(table_name)
        self.notify(f"staged {'disabling' if new_state else 're-enabling'} {table_name} "
                   "(press 's' to save)")
        # Reflect the staged state in the label immediately, but preserve the tree order
        # until action_save_pending rebuilds it after persisting the change.
        self._refresh_table_pending_label(table_name)
        self._quit_confirmed = False

    def action_edit_table_settings(self) -> None:
        """Open the grid/ps settings dialog for the MIP table currently in context."""
        table_name = self.selected_table_name
        if table_name is None:
            self.notify('select a MIP table (or one of its variables) first', severity='warning')
            return
        screen = TableSettingsScreen(table_name, self.session.table_settings(table_name),
                                     self.session.exp_grid)
        self.push_screen(screen, callback=lambda values: self._stage_table_settings(table_name, values))

    def _stage_table_settings(self, table_name: str, values: Optional[dict]) -> None:
        """TableSettingsScreen's dismiss callback: stage the entered settings, if any."""
        if values is None:
            return
        try:
            changed = self.session.set_table_settings(table_name, values)
        except ValueError as exc:
            self.notify(str(exc), severity='error')
            return
        if not changed:
            self.notify(f'no changes to {table_name} grid/ps settings', severity='information')
            return
        ps_component = self.session.table_settings(table_name)['ps_component']
        if ps_component and not (Path(self.session.pp_dir) / ps_component).is_dir():
            self.notify(f'ps_component {ps_component} is not a directory under pp_dir',
                        severity='warning')
        self.notify(f"staged grid/ps settings for {table_name} (press 's' to save)")
        self._refresh_table_pending_label(table_name)
        self._show_table_settings(table_name)
        self._quit_confirmed = False

    def action_undo(self) -> None:
        """Undo the most recently staged mapping edit."""
        edit = self.session.undo()
        if edit is None:
            self.notify('nothing to undo', severity='information')
            return
        self.notify(f'undid staged edit for {edit.local_key} ({edit.component_name}) in '
                   f'{edit.table_name}')
        node, label = self._undo_labels.pop()
        if node is not None:
            node.set_label(label)
        self._refresh_table_pending_label(edit.table_name)
        self._quit_confirmed = False

    def action_restore_pending(self) -> None:
        """Discard all staged edits and restore the last saved state."""
        if not self.session.has_pending_changes:
            self.notify('no staged changes to restore', severity='information')
            return
        discarded = self.session.restore_pending()
        self._undo_labels = []
        self.notify(f'restored {discarded} staged change(s) to last save state')
        self._populate_cmip_tree()
        self._quit_confirmed = False

    def action_save_pending(self) -> None:
        """Persist staged edits to the mapping YAML."""
        if not self.session.has_pending_changes:
            self.notify('no staged changes to save', severity='information')
            return
        saved_count = self.session.save_pending()
        self._undo_labels = []
        self.notify(f'saved {saved_count} staged change(s)')
        self._populate_cmip_tree(preserve_table_expansion=True)

    def action_refresh_tree(self) -> None:
        """Rebuild the trees when there are no unsaved edits."""
        # a rebuild re-categorizes staged edits from the recomputed report, dropping their
        # in-place markers (e.g. a staged-cleared source of a multiply-mapped variable)
        if self.session.has_pending_changes:
            self.notify("can't refresh with staged changes -- press 's' to save or 'R' to "
                        'restore first', severity='warning')
            return
        # pp files may have been staged since, letting more CMIP7 source brands resolve
        self.session.clear_brand_cache()
        self._populate_cmip_tree()

    async def action_quit(self) -> None:
        """Prompt before quitting when staged changes have not been saved."""
        if self.session.has_pending_changes and not self._quit_confirmed:
            self._quit_confirmed = True
            count = self.session.pending_count
            self.notify(
                f'{count} staged change(s) not saved -- press q again to quit anyway, '
                "or 's' to save first",
                severity='warning')
            return
        await super().action_quit()


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------

def cmor_map_subtool(
        yamlfile: str,
        table_patterns: Sequence[str] = (),
        ncinfo_bin: Optional[str] = None,
        dmls_bin: Optional[str] = None
) -> None:
    """
    Launch the interactive ``fremor map`` TUI.

    pp_dir, the MIP tables directory, the MIP era, and each component's variable_list path
    are all derived from ``yamlfile``, a self-contained CMOR YAML file as written by
    ``fremor config``. Mapping edits made in the TUI are staged in memory and only written
    back to the variable_list files referenced there once the user presses 's' to save.

    :param yamlfile: path to a CMOR YAML file produced by ``fremor config``.
    :type yamlfile: str
    :param table_patterns: optional glob-style patterns selecting which MIP tables to load.
        If empty, every MIP table in yamlfile's table_targets is loaded.
    :type table_patterns: Sequence[str]
    :param ncinfo_bin: optional explicit path to the ncinfo binary for richer NetCDF previews.
        If omitted, 'ncinfo' is looked up on PATH; if not found, previews fall back to netCDF4.
    :type ncinfo_bin: str or None
    :param dmls_bin: optional explicit path to the dmls binary, used to check whether a
        selected pp file has actually been retrieved from tape ('REG'/'DUL') before previewing
        it. If omitted, 'dmls' is looked up on PATH; if not found either, falls back to a
        stat-only residency heuristic.
    :type dmls_bin: str or None
    :raises FileNotFoundError: if yamlfile, its pp_dir, or its table_dir do not exist, or a
        table_target's MIP table JSON file is missing.
    :raises ValueError: if yamlfile has no table_targets, or none of the given table_patterns
        match any table_target.
    :return: None
    :rtype: None
    """
    started_at = time.monotonic()
    fre_logger.info('loading configuration and variable lists...')
    session = MapSession(yamlfile, table_patterns, ncinfo_bin, dmls_bin)
    fre_logger.debug(
        'loaded %s MIP table(s) in %.1fs; starting interface...',
        len(session.table_names), time.monotonic() - started_at,
    )
    MapApp(session).run()
