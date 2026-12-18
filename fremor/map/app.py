"""
The ``fremor map`` Textual application.
"""

import logging
import re
from pathlib import Path
from typing import Optional

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Static, Tree

from .._archive import dmls_state_for_file, is_file_staged
from ..cmor_constants import DMLS_DISK_RESIDENT_STATES, STATIC_DATA_SERIES_TYPE, STATIC_FREQ
from ..pp_layout import static_file_variables
from .discovery import (
    discover_chunks,
    discover_freqs,
    discover_nc_files,
    discover_pp_components,
    discover_static_file,
    format_tape_message,
    format_year_coverage,
    group_pp_files_by_variable,
    preview_nc_file,
)
from .formatting import format_mapped_variables, format_preview_text, format_variable_detail, is_zonal_mean
from .screens import ReduceScreen, TableSettingsScreen
from .session import MapSession
from .table_settings import format_table_settings

fre_logger = logging.getLogger(__name__)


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
        self._set_detail_text('cmip_detail', format_table_settings(
            table_name, self.session.table_settings(table_name), self.session.exp_grid,
            self.session.table_ps_info(table_name), self.session.table_freq(table_name)))

    def _update_cmip_detail(self, data: dict) -> None:
        """Refresh the detail box under the cmip tree with the selected variable's own MIP
        table definition (long_name, units, etc.) -- independent of its mapping status."""
        definitions = self.session.variable_definitions(data['table'], data['var'])
        self._set_detail_text('cmip_detail', format_variable_detail(data['var'], definitions))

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
        for component_dir in discover_pp_components(self.session.pp_dir):
            has_ts = (Path(component_dir) / 'ts').is_dir()
            has_static = discover_static_file(component_dir) is not None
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
        coverage = format_year_coverage(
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
            for freq in discover_freqs(data['path']):
                node.add(freq, data={'kind': 'freq', 'path': data['path'],
                                     'component': data['component'], 'freq': freq})
            static_file = discover_static_file(data['path'])
            if static_file is not None:
                node.add(STATIC_FREQ, data={'kind': 'static', 'path': data['path'],
                                            'component': data['component'], 'freq': STATIC_FREQ,
                                            'static_file': static_file})
        elif kind == 'static':
            self._populate_static_node(node, data)
        elif kind == 'freq':
            for chunk in discover_chunks(data['path'], data['freq']):
                node.add(chunk, data={'kind': 'chunk', 'path': data['path'],
                                      'component': data['component'],
                                      'freq': data['freq'], 'chunk': chunk})
        elif kind == 'chunk':
            nc_paths = discover_nc_files(data['path'], data['freq'], data['chunk'])
            grouped = group_pp_files_by_variable(nc_paths)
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
        dmls_state = dmls_state_for_file(Path(static_file), self.session.dmls_bin)
        on_tape = (dmls_state not in DMLS_DISK_RESIDENT_STATES if dmls_state is not None
                   else not is_file_staged(Path(static_file)))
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
            self._selected_pp_mapped_text = format_mapped_variables(mapped)
            self._set_detail_text(
                'preview', f'{self._selected_pp_mapped_text}\n\nloading preview for '
                f'"{data["local_key"]}"...')
            # data['path'] is the earliest of this variable's files (see
            # group_pp_files_by_variable) -- with many files collapsed into one tree entry,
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
        dmls_state = dmls_state_for_file(Path(path), self.session.dmls_bin)
        on_tape = (dmls_state not in DMLS_DISK_RESIDENT_STATES if dmls_state is not None
                  else not is_file_staged(Path(path)))
        if on_tape:
            text = format_tape_message(local_key, path, dmls_state)
        else:
            source, preview_data = preview_nc_file(path, local_key, self.session.ncinfo_bin)
            text = format_preview_text(local_key, source, preview_data)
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
        if is_zonal_mean(self.session.variable_definitions(table_name, cmip_var)) and \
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
