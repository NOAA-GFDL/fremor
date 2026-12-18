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
needed. It reuses the coverage analysis from ``fremor check`` (``fremor.check``) to show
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
brand, and shows each multiply-mapped source's brand (see ``check.report.build_table_report``).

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

from .app import MapApp
from .session import MapSession
from .subtool import cmor_map_subtool

__all__ = ['MapApp', 'MapSession', 'cmor_map_subtool']
