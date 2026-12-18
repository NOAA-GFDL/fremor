"""
``fremor map`` session: data model and staged-edit mutation, no UI code.
"""

import copy
import json
import logging
from collections import namedtuple
from pathlib import Path
from typing import Optional, Sequence

import yaml

from .._archive import find_dmls_bin
from .._io import get_json_file_data, load_cmor_yaml
from ..check.discovery import select_table_names, varlists_by_table_from_yaml
from ..check.mip_queries import matching_variable_keys
from ..check.report import build_table_report
from ..mip_tables import mip_table_paths
from ..cmor_constants import STATIC_DATA_SERIES_TYPE, STATIC_FREQ
from ..frequency import bronx_to_iso_chunk, iso_to_bronx_chunk
from ..ps_companion import table_declares_ps
from ..cmor_reduce import REDUCE_METHODS, parse_varlist_value, varlist_target
from .discovery import find_ncinfo_bin
from .formatting import infer_varlist_dir, mapped_sources, remapped_value
from .table_settings import GRID_FIELDS, PS_FIELDS, TABLE_SETTING_KEYS, normalize_table_settings, read_exp_grid

fre_logger = logging.getLogger(__name__)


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
        cmor_yaml_ctx = load_cmor_yaml(yamlfile)
        table_targets = cmor_yaml_ctx['table_targets']

        all_table_names = sorted({table_target['table_name'] for table_target in table_targets})
        if not all_table_names:
            raise ValueError(f'no table_targets found in {yamlfile}')
        table_names = select_table_names(all_table_names, table_patterns)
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
        self.ncinfo_bin = find_ncinfo_bin(ncinfo_bin)
        self.dmls_bin = find_dmls_bin(dmls_bin)

        self.table_paths = mip_table_paths(cmor_yaml_ctx['mip_tables_dir'], self.mip_era,
                                            table_names)
        self.varlists_by_table = varlists_by_table_from_yaml(selected_table_targets)
        self.varlist_dir = infer_varlist_dir(table_targets)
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
        self.exp_grid = read_exp_grid(cmor_yaml_ctx['exp_json'])

        # like disabled-flag staging, a new target_components entry (staged by set_mapping
        # when mapping a component with no existing entry -- see there) is appended directly
        # into a live table_target dict, so it's visible immediately and persisted by the
        # same _write_yaml_doc save path; {(table_name, component_name), ...}
        self.new_target_components = set()

        # CMIP7 source brands resolved from pp file headers by table_report -- see
        # check.report._source_brand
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
        report = build_table_report(table_path, self.mip_era, self.varlists_by_table,
                                    show_mapped=True, pp_dir=self.pp_dir,
                                    table_target=self.table_targets_by_name[table_name],
                                    dmls_bin=self.dmls_bin, brand_cache=self.brand_cache,
                                    fixed_only=self.table_freq(table_name) == STATIC_FREQ)
        report.pop('table_name', None)
        sources = mapped_sources(table_name, self.varlists_by_table)
        report['unknown_sources'] = {
            val: sources.get(val, []) for val in report['unknown_mapped']
        }
        return report

    def variable_definitions(self, table_name: str, var: str) -> dict:
        """This MIP table's own variable_entry key -> attributes dict for every entry
        matching bare variable name `var` (more than one for a CMIP7 branded variable) --
        e.g. long_name, units, cell_methods -- independent of mapping status. Used for the
        cmip-tree detail box."""
        table_data = get_json_file_data(self.table_paths[table_name])
        variable_entry = table_data.get('variable_entry', {})
        keys = matching_variable_keys(variable_entry, var, self.mip_era)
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
                new_component['chunk'] = bronx_to_iso_chunk(chunk)
                if freq is not None and freq != self.table_freq(table_name):
                    new_component['freq'] = freq
            self.table_targets_by_name[table_name].setdefault(
                'target_components', []).append(new_component)
            self.new_target_components.add((table_name, component_name))
            fre_logger.info('staged new target_components entry for %s/%s (not yet saved)',
                            table_name, component_name)

        data = get_json_file_data(path) if Path(path).is_file() else {}
        old_value = data.get(local_key, _UNSET)
        data[local_key] = remapped_value(old_value, cmip_var)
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
                data[local_key] = remapped_value(old_value, cmip_var)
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
                   for key in TABLE_SETTING_KEYS if key in table_target}
            for name, table_target in self.table_targets_by_name.items()
        }

    @staticmethod
    def _settings_from_fields(fields: dict) -> dict:
        """TABLE_SETTING_FIELDS values (None when unset) from a table_target, or from one
        table's _baseline_table_fields entry."""
        gridding = fields.get('gridding') or {}
        settings = {field: gridding.get(field) for field in GRID_FIELDS}
        settings.update({field: fields.get(field) for field in PS_FIELDS})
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
        ps_targets = {'ps', *matching_variable_keys(table_data.get('variable_entry', {}),
                                                    'ps', self.mip_era)}
        mapped = mapped_sources(table_name, self.varlists_by_table)
        sources = [source for target in ps_targets for source in mapped.get(target, [])]
        return {'declares_ps': declares_ps, 'sources': sorted(sources)}

    def set_table_settings(self, table_name: str, values: dict) -> bool:
        """Stage new grid/ps settings for table_name, written to the cmor yaml by
        save_pending(). Blank gridding fields leave ``gridding: null`` (CMOR then keeps the
        experiment config's grid), and blank ps fields are removed from the table_target.
        Setting them back to their last-saved values drops the table from settings_dirty.

        :param values: TABLE_SETTING_FIELDS -> value; blank or None means unset.
        :raises ValueError: if the combination is invalid, see normalize_table_settings.
        :return: False if nothing changed, else True.
        :rtype: bool
        """
        settings = normalize_table_settings(values)
        if settings == self.table_settings(table_name):
            return False

        table_target = self.table_targets_by_name[table_name]
        if settings['grid_label'] is None:
            table_target['gridding'] = None
        else:
            gridding = dict(table_target.get('gridding') or {})
            gridding.update({field: settings[field] for field in GRID_FIELDS})
            table_target['gridding'] = gridding
        for field in PS_FIELDS:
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
            for key in TABLE_SETTING_KEYS:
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
