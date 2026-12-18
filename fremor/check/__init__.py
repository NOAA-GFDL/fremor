"""
``fremor check``: Variable Mapping Coverage + Input File Sanity Checks
========================================================================

This module powers the ``fremor check`` command. It reads a self-contained CMOR YAML file
(as written by ``fremor config``) to derive pp_dir, the MIP tables directory, the MIP era,
and each component's variable list path, cross-references the per-component variable lists
against the authoritative MIP table JSON files fetched by ``fremor init`` (e.g. the
``cmip6-cmor-tables`` / ``cmip7-cmor-tables`` repos), and reports, per MIP table:

- variables the MIP table actually requires (its ``variable_entry`` keys)
  that are not mapped from any GFDL post-processing component, and
- variables mapped from more than one ``(component, GFDL diagnostic key)``
  pair, and
- (CMIP7 only) variables mapped from several sources that each CMORize to a
  different brand of the variable -- e.g. ``ta`` from a lat-lon pp file and a
  zonal-mean one, becoming ``ta_tavg-p19-hxy-air`` and ``ta_tavg-p39-hy-air``.
  These are not a conflict, so they're reported apart from the multiply-mapped
  ones. Telling them apart needs each source's brand, which comes from its input
  data (see ``brands.resolve_input_file_brand``): only a variable with
  several brands in the table has a representative pp file's header opened, and an
  offline (unstaged) file is never opened -- a source whose brand can't be resolved
  keeps the variable multiply-mapped, and
- values written into a varlist that don't correspond to any variable
  actually defined in that MIP table (typos / stale mappings).

The reference set of variables per table comes straight from the downloaded
MIP table JSON, not from whatever happens to already be mapped somewhere in
the varlist directory -- so this also catches variables GFDL has never
mapped at all.

By default every MIP table found in mip_tables_dir is checked; pass one or
more glob-style table-name patterns (e.g. ``Amon``, ``AER*``) to restrict
the check to a subset. Pass show_mapped=True to also report variables that
are cleanly mapped from exactly one component/diagnostic (one-to-one). The
human-readable summary shows only counts for the unmapped/multiply-mapped
categories by default -- these lists can get very long for a sparsely-mapped
table -- pass show_unmapped=True/show_multi_mapped=True to spell them out;
the JSON report (json_output=True / output_report) always includes them in
full regardless.

Two additional, opt-in checks look past the varlist JSON and at the actual
pp_dir input files for every cleanly (one-to-one) mapped variable -- and, for CMIP7, every
source of a multi-brand variable, reported under its branded name (e.g.
``ta_tavg-p39-hy-air``) and checked against that brand's MIP table entry alone:

- ``check_staging=True``: do the expected FRE time-series files exist under
  pp_dir at all, and (best-effort) are they staged/disk-resident rather than
  still sitting offline in the archive -- plus a filename-only scan for gaps
  between chunk date ranges and a per-variable time-coverage summary (first/last
  date, years covered, and any years missing within the chunks or relative to the
  yaml's run bounds). No file content is ever read for this check.
  Both checks below respect the yaml's own ``start``/``stop`` run bounds (same
  as ``fremor yaml``/``fremor stage``): a chunk is only considered if its
  complete filename date range falls within them.
- ``check_dims=True``: does the input file's vertical dimension (if any)
  actually match what the MIP table declares for that variable -- e.g.
  catching a variable mapped from raw model-level (``alevel``) output when
  the table wants fixed pressure levels (``plevNN``), or vice versa -- plus
  a check that hybrid-sigma variables have their companion ``.ps.nc`` file
  alongside. Only one representative file's header is opened per variable
  (via netCDF4, metadata only, no array data is read).
- ``check_output=True``: has CMOR actually produced output for a
  one-to-one-mapped variable under the yaml's ``outdir`` -- i.e. which
  mapped variables were successfully CMORized -- plus a filename-only scan
  for gaps between output chunks' date ranges. Only filenames are inspected,
  never file content. Requires the yaml's ``directories.outdir`` to be set.
- ``check_attrs=True``: does a representative input file's ``units`` and
  ``cell_methods`` attributes match what the MIP table declares for that
  variable -- e.g. catching a variable mapped from the wrong diagnostic
  (compatible dimensions, wrong quantity) or an accumulated field mapped
  where an instantaneous one is expected. Only header metadata is inspected,
  never array data.
- ``check_range=True``: does a representative input file's actual data
  values fall within the MIP table's declared ``valid_min``/``valid_max``
  (per-value bounds) and ``ok_min_mean_abs``/``ok_max_mean_abs`` (bounds on
  the mean absolute value) -- e.g. catching unit-conversion bugs or garbage
  data that would otherwise only surface as a silently wrong CMORized
  output. Unlike every other check in this module, this reads a file's full
  array of data rather than just its header, so it can be very slow for
  large/high-frequency fields; a representative file that is still offline
  (archived, not staged) is skipped rather than triggering a tape retrieval.

For CMIP7, ``check_dims=True`` also checks that each lat-lon variable's input grid matches the
grid label CMOR will write (the table target's gridding ``grid_label``, else the experiment
config's), as registered in the Essential Model Documentation -- e.g. that ``g225`` data really
is a global 1.25 x 1 degree grid whose first cell centre is at 0.625E, 89.5S. See
``fremor.check.exp_config``.

A separate ``check_exp_config=True`` checks the experiment configuration JSON (the yaml's
``exp_json``) against the controlled vocabulary CMOR will load, reported under the
``_exp_config`` key -- see ``fremor.check.exp_config.check_exp_config``.

Functions
---------
- ``cmor_check_subtool(...)``
"""

from .subtool import cmor_check_subtool
