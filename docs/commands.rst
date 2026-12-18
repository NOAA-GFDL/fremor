.. _commands:

=====================
Subcommands Reference
=====================

``fremor`` rewrites climate model output files with CMIP-compliant metadata. CMIP6, CMIP6Plus, and CMIP7
workflows are supported. Available subcommands:

* ``fremor init`` — Initialize CMOR resources: generate config templates and fetch MIP tables
* ``fremor run`` — Rewrite individual directories of netCDF files
* ``fremor yaml`` — Process multiple directories/tables using YAML configuration
* ``fremor stage`` — Recall all mapped YAML-run inputs with one batched ``dmget`` call
* ``fremor resolve`` — Combine model + grids + cmor YAMLs into one resolved document for inspection
* ``fremor find`` — Search MIP tables for variable definitions
* ``fremor varlist`` — Generate variable lists from netCDF files
* ``fremor config`` — Generate a CMOR YAML configuration from a post-processing directory tree
* ``fremor check`` — Check variable-mapping coverage of varlist files against MIP tables
* ``fremor map`` — Interactive TUI to review and edit variable-mapping varlist files

``init``
--------

* Initializes CMOR resources by generating experiment configuration templates and/or fetching MIP tables
* Fetches tables from trusted GitHub repositories (CMIP6: ``PCMDI/cmip6-cmor-tables``, CMIP6Plus: ``PCMDI/mip-cmor-tables``, CMIP7: ``WCRP-CMIP/cmip7-cmor-tables``)
* For CMIP6Plus, also fetches ``CMIP6Plus_CV.json`` from ``WCRP-CMIP/CMIP6Plus_CVs`` into the fetched ``Tables/`` directory, since the CMIP6Plus table repository ships no controlled vocabulary
* For CMIP7, also saves the `Essential Model Documentation <https://wcrp-cmip.github.io/Essential-Model-Documentation/docs/grid_viewer/horizontal/>`_ horizontal grid cell definitions (one JSON file per grid label, from the ``src-data`` branch of ``WCRP-CMIP/Essential-Model-Documentation``) to ``<tables_dir>/emd_horizontal_grid_cell/``, so ``fremor check --check-dims`` can verify grid labels offline. A failed download is only a warning
* Minimal Syntax: ``fremor init -m [mip_era] [options]``
* Required Options:
   - ``-m, --mip_era TEXT`` — MIP era: ``cmip6``, ``cmip6plus``, or ``cmip7``
* Optional:
   - ``-e, --exp_config TEXT`` — Output path for experiment config JSON template
   - ``-t, --tables_dir TEXT`` — Parent directory under which the ``<repo>-<ref>`` MIP table repository is fetched
   - ``--tag TEXT`` — Specific git tag or release for MIP tables (e.g., ``6.9.33``)
   - ``--fast`` — Use curl to download tarball instead of git clone (faster)
* Examples:
   - ``fremor init -m cmip6 -e exp_config.json -t cmip6-tables``
   - ``fremor init -m cmip6plus -e exp_config.json -t mip-cmor-tables --fast``
   - ``fremor init -m cmip7 -e exp_config.json -t cmip7-tables --fast``
   - ``fremor init -m cmip6 -t cmip6-tables --tag 6.9.33``

``run``
-------

* Rewrites netCDF files in a directory to be CMIP-compliant
* Requires MIP tables and controlled vocabulary configuration
* Minimal Syntax: ``fremor run -d [indir] [--varlist varlist | --opt-var-name variable] -r [table_config] -p [exp_config] -o [outdir] [options]``
* Required Options:
   - ``-d, --indir TEXT`` — Input directory with netCDF files, or a FRE static file ``<pp_dir>/<component>/<component>.static.nc``, whose time-invariant variables are then CMORized into fixed (fx) MIP entries without a time axis (``--start``/``--stop`` do not apply)
   - ``-r, --table_config TEXT`` — MIP table JSON configuration
   - ``-p, --exp_config TEXT`` — Experiment/model metadata JSON
   - ``-o, --outdir TEXT`` — Output directory prefix
* Optional:
   - ``--varlist TEXT`` — Variable list dictionary mapping modeler variable names to MIP table variable names. CMIP7 targets can include ``_BRAND`` to select a brand per mapping. Required unless ``--opt-var-name`` is provided
   - ``--opt-var-name, --opt_var_name TEXT`` — Process one variable; without ``--varlist``, its name is used for both the input and MIP table variable. Append ``_BRAND`` to select an explicit CMIP7 brand instead of using ``--brand``
   - ``--brand TEXT`` — Select a CMIP7 brand suffix explicitly for ``--opt-var-name``'s MIP target. The pair must exist in the selected table. This allows an omitted ``where`` qualifier in the input ``cell_methods`` but not conflicting metadata or dimensions
   - ``--run_one`` — Process one file for testing
   - ``-g, --grid_label TEXT`` — Grid type (e.g. ``gn``, ``gr``). Global and zonal means are relabeled per variable to the controlled vocabulary's own label, since CMOR only checks that a label is in the CV: CMIP6/CMIP6Plus global means get ``gm`` and zonal means get this label with a ``z`` appended (``gnz``, ``grz``, ``gr1z``, ...); CMIP7 ``hm`` (horizontal-mean) brands get the single-cell grid for the experiment config's ``region`` (``g010`` glb, ``g011`` nh, ``g012`` sh). Hemispheric CMIP6 totals (e.g. ``siarean``), ice-sheet totals and CMIP7 zonal (``hy``/``hyb``) brands keep this label, as the CV has none of their own
   - ``--grid_desc TEXT`` — Grid description
   - ``--nom_res TEXT`` — Nominal resolution
   - ``--start TEXT`` — Minimum year (``YYYY``)
   - ``--stop TEXT`` — Maximum year (``YYYY``)
   - ``--calendar TEXT`` — Calendar type
   - ``--ocean-statics-file TEXT`` — Tripolar ocean statics source instead of the default archived gold file; not used for regular latitude/longitude data
   - ``--ocean-statics-dir TEXT`` — Scratch root for cached tripolar ocean statics (default: ``/net2/<user>``)
* Example: ``fremor run --run_one -g gr --nom_res "10000 km" -d input/ --varlist varlist.json -r CMIP6_Omon.json -p exp_config.json -o output/``

``yaml``
--------

* Processes YAML configuration to CMORize multiple directories/tables
* Expects a self-contained CMOR YAML file
* Optional ``cmor.tripolar_ocean.statics_file`` and ``cmor.tripolar_ocean.staging_dir`` select a tripolar ocean statics source and scratch root, equivalent to ``run``'s ocean-statics options
* A table_target with ``disabled: true`` is skipped entirely (logged, not processed) — toggle it from ``fremor map``'s MIP-table tree, or hand-edit the yaml
* Minimal Syntax: ``fremor yaml -y [yamlfile] [options]``
* Required Options:
   - ``-y, --yamlfile TEXT`` — YAML file to parse
* Optional:
   - ``--run_strict`` — Exit immediately when a ``fremor run`` call raises an exception, rather than logging a warning and continuing to the next component
   - ``--run_one`` — Process one file for testing
   - ``--dry_run`` — Print planned calls without executing
   - ``--print_cli_call/--no-print_cli_call`` — In dry-run mode, print the equivalent CLI invocation (default) or the Python ``cmor_run_subtool()`` call
   - ``--continue`` — Skip input files whose CMORized output already exists under the output directory and process only the missing ones. An output counts as existing when a non-empty file for the same variable (table for CMIP6, brand for CMIP7) covers the same years as the input file; files left in ``CMOR_tmp`` are ignored
   - ``--start TEXT`` — Minimum year (YYYY)
   - ``--stop TEXT`` — Maximum year (YYYY)
* Example: ``fremor yaml -y cmor.yaml --dry_run``

``stage``
---------

* Discovers the mapped NetCDF inputs selected by a self-contained CMOR YAML file and submits them in one ``dmget`` invocation
* Skips MIP table targets marked ``disabled: true``
* Deduplicates files referenced by multiple table targets and includes existing same-date ``ps`` auxiliary files
* Uses the YAML ``start``/``stop`` bounds unless they are overridden on the command line
* Minimal Syntax: ``fremor stage -y [yamlfile] [options]``
* Required Options:
   - ``-y, --yamlfile TEXT`` — Self-contained CMOR YAML file
* Optional:
   - ``--start TEXT`` — Override the minimum year (YYYY)
   - ``--stop TEXT`` — Override the maximum year (YYYY)
   - ``--dmget_bin TEXT`` — Executable name or path (default: ``dmget``)
   - ``--dry_run`` — Print selected paths without invoking ``dmget``
* Examples:
   - ``fremor stage -y cmor.yaml``
   - ``fremor stage -y cmor.yaml --start 2000 --stop 2014 --dry_run``

``resolve``
-----------

* Resolves a FRE model YAML plus referenced CMOR/grids YAML files into one combined YAML document
* Useful for inspecting how anchors and merge keys from the model and grids files expand into the CMOR section
* Minimal Syntax: ``fremor resolve -y [model_yaml] -e [experiment] [options]``
* Required Options:
   - ``-y, --yamlfile TEXT`` — Model YAML file to resolve
   - ``-e, --experiment TEXT`` — Experiment name
* Optional:
   - ``-o, --output TEXT`` — Write the resolved YAML to a file instead of stdout
* Example: ``fremor resolve -y am5.yaml -e c96L65_am5f7b12r1_amip --output resolved.yaml``

``find``
--------

* Searches MIP tables for variable definitions
* Minimal Syntax: ``fremor find -r [table_config_dir] [options]``
* Required Options:
   - ``-r, --table_config_dir TEXT`` — Directory with MIP tables
* Optional:
   - ``--varlist TEXT`` — Variable list file
   - ``-v, --opt_var_name TEXT`` — Specific variable to search
* Example: ``fremor find -r cmip6-cmor-tables/Tables/ -v sos``

``varlist``
-----------

* Generates variable list from netCDF files in a directory
* Scans filenames (``component.YYYYMMDD.variable.nc``) and extracts variable names; deduplicates across datetimes
* When a MIP table is provided, variables that match a MIP entry are self-mapped (key == value); variables not found in the table receive an empty-string value signalling that manual mapping is required
* Variable name matching is case-insensitive (e.g., ``LWP`` matches ``lwp`` in the MIP table)
* Minimal Syntax: ``fremor varlist -d [dir_targ] -o [output_file]``
* Required Options:
   - ``-d, --dir_targ TEXT`` — Target directory
   - ``-o, --output_variable_list TEXT`` — Output file path
* Optional:
   - ``-t, --mip_table TEXT`` — MIP table JSON file to cross-reference variables against
   - ``--strict_mode`` — If a MIP table is provided and none of the found variable names match any MIP entry, do not write the output file (return nothing instead of a file full of empty-value entries)
* Examples:
   - ``fremor varlist -d ocean_data/ -o varlist.json``
   - ``fremor varlist -d ocean_data/ -t CMIP6_Omon.json -o varlist.json``
   - ``fremor varlist -d ocean_data/ -t CMIP6_Omon.json --strict_mode -o varlist.json``

``config``
----------

* Generates a CMOR YAML configuration file by scanning a post-processing directory tree and cross-referencing against MIP tables
* Creates per-component variable list JSON files and the structured YAML that ``fremor yaml`` consumes
* Minimal Syntax: ``fremor config -p [pp_dir] -t [mip_tables_dir] -m [mip_era] -e [exp_config] -o [output_yaml] -d [output_dir] --varlist-dir [varlist_dir]``
* Required Options:
   - ``-p, --pp_dir TEXT`` — Root post-processing directory
   - ``-t, --mip_tables_dir TEXT`` — Directory containing MIP table JSON files
   - ``-m, --mip_era TEXT`` — MIP era identifier (e.g. ``cmip6``, ``cmip7``)
   - ``-e, --exp_config TEXT`` — Path to experiment configuration JSON
   - ``-o, --output_yaml TEXT`` — Path for the output CMOR YAML file
   - ``-d, --output_dir TEXT`` — Root output directory for CMORized data
   - ``--varlist-dir TEXT`` — Directory for per-component variable list files
* Optional:
   - ``-g, --pp_comp_glob TEXT`` — Glob pattern for selecting pp component directory names (default: ``*``)
   - ``--strict_varlist`` — When generating per-component variable lists, apply ``--strict_mode``: if none of a component's variables match any MIP entry, skip that component entirely (no varlist file, no entry in the generated YAML)
   - ``--freq TEXT`` — Temporal frequency (default: ``monthly``). ``static`` scans each component's static file, ``<pp_dir>/<component>/<component>.static.nc``, instead of its time series, and matches its time-invariant variables against the tables' fixed entries only (CMIP6 ``fx``/``Ofx``-style tables, CMIP7 ``ti`` brands). The table targets it writes have ``freq: 'static'`` and components ``data_series_type: 'static'`` with no ``chunk``; varlists are named ``<ERA>_<table>_<component>_static.list``. Static files split per tile (``.static.tileN.nc``) are skipped with a warning. Before any static file is read, all of them are recalled from tape in one ``dmget`` batch (skipped if ``dmget`` is not found; a failed ``dmget`` only warns, leaving each file to be recalled as it is read)
   - ``--chunk TEXT`` — Time chunk string (default: ``5yr``)
   - ``--grid TEXT`` — Grid label anchor name (default: ``g999``; the previous documentation incorrectly listed ``g99``)
   - ``--overwrite`` — Overwrite existing variable list files
   - ``--calendar TEXT`` — Calendar type (default: ``noleap``)
   - ``--dmget-bin TEXT`` — ``dmget`` executable name or path, used with ``--freq static`` (default: ``dmget``)
   - ``--check_freq`` — Only map a variable to a MIP table when the actual frequency of its pp files is consistent with the table. The input frequency is read from the variable's first file: the base frequency from the median time-axis spacing (or the time bounds' width for a single time step), and the sampling from the time axis' ``climatology`` attribute and the variable's ``cell_methods`` (``time: point`` vs mean/max/min/sum). It is compared with each matching table entry's ``frequency`` (CMIP6, e.g. ``mon``, ``day``, ``3hrPt``, ``monC``) and time dimension (``time``, ``time1``, ``time2``/``time3``, or none for ``fx``/``ti``; CMIP6 and CMIP7). CMIP7 tables have no ``frequency`` field, so for CMIP7 only the sampling is checked. A variable with no consistent entry is treated like one not in the table (``""`` in the varlist, or left out with ``--strict_varlist``); anything that cannot be read from the file is not held against it. One file per candidate variable is opened, so files offline on tape are recalled
* Example: ``fremor config -p /path/to/pp -t /path/to/tables -m cmip7 -e exp_config.json -o cmor.yaml -d /path/to/output --varlist-dir /path/to/varlists``
* Static example (a separate yaml): ``fremor config -p /path/to/pp -t /path/to/tables -m cmip6 -e exp_config.json -o cmor_static.yaml -d /path/to/output --varlist-dir /path/to/varlists --freq static``

``check``
---------

* Cross-references per-component varlist files against MIP table JSON files and reports, per MIP table: variables required by the table but not mapped from any component (unmapped), variables mapped from more than one component/diagnostic (multiply-mapped), and mapped values that don't correspond to any variable actually defined in that table (unknown / likely typos)
* For CMIP7, a variable mapped from several components is only multiply-mapped if two of its sources would CMORize to the same brand: sources that each resolve to a different brand -- e.g. ``ta`` from a lat-lon and a zonal-mean pp file, becoming ``ta_tavg-p19-hxy-air`` and ``ta_tavg-p39-hy-air`` -- are reported as ``MULTI-BRAND`` instead (listed with ``--show-multi-mapped`` or ``--show-mapped``), and multiply-mapped sources are listed with their brands. A source's brand is resolved like ``fremor run`` does, from the dimensions of its first pp file in the run bounds (after its ``reduce`` method, if any); only variables with more than one brand in the table need a file, whose header alone is read, and an offline file is never opened -- a source whose brand can't be resolved keeps the variable multiply-mapped
* Skips MIP table targets marked ``disabled: true``, including their optional staging and dimension checks
* A static table target (``freq: 'static'``, see ``fremor config --freq static``) is checked against the table's fixed (``fx``/``ti``) entries only, and its input-file checks inspect each component's static file, ``<component>.static.nc``; there is no time coverage to report for it
* pp_dir, the MIP tables directory, the MIP era, and each component's variable list path are all derived from ``yamlfile``, the self-contained CMOR YAML written by ``fremor config`` — no separate directory/era flags are needed
* Startup and per-table progress, including elapsed timings, is written to stderr so long archive/network-filesystem checks remain visibly active without corrupting ``--json`` output
* Minimal Syntax: ``fremor check -y [yamlfile] [TABLES...]``
* Required Options:
   - ``-y, --yamlfile TEXT`` — Self-contained CMOR YAML file, as written by ``fremor config``
* Optional:
   - ``TABLES`` — MIP table names to check, e.g. ``Amon``; shell-style wildcards supported (e.g. ``AER*``); defaults to every table in yamlfile's table_targets
   - ``--show-mapped`` — Also report variables mapped from exactly one component/diagnostic (one-to-one)
   - ``--check-inputs`` — For each one-to-one mapping, check whether its selected input files exist, appear disk-resident, and have gaps between date chunks, and report each variable's time coverage (first/last date, years covered, and years missing between chunks or relative to the yaml's ``start``/``stop``); uses ``dmls`` when available and otherwise a stat-only heuristic. Normal staged entries without gaps are omitted from the text output; a per-table ``TIME COVERAGE`` line gives the common span, and only variables with incomplete or differing coverage are listed
   - ``--check-dims`` — For each one-to-one mapping, compare a representative input file's vertical dimension with the MIP-table definition and check for required hybrid-sigma ``ps`` companion files. For CMIP7, also check that each lat-lon variable's input grid matches the grid label CMOR will write (the table target's ``gridding.grid_label``, else the experiment config's), as registered in the `Essential Model Documentation <https://wcrp-cmip.github.io/Essential-Model-Documentation/docs/grid_viewer/horizontal/>`_: the spacing, the first cell centres (EMD's ``westernmost_longitude``/``southernmost_latitude``) and the cell count -- e.g. ``g225``: 1.25 x 1 degree, 288 x 180 cells, first cell centre at 0.625E, 89.5S. Regular lat-lon grids are checked fully, regular gaussian grids on all but their (uneven) latitude spacing; other grid types (tripolar, cubed-sphere, ...) are not checked. The EMD entry is read from the copy ``fremor init --mip_era cmip7 --tables_dir ...`` saves, else downloaded; failing both, only the spacing given in the CV's description of the label is checked. Native grids without 1-D latitude/longitude are reported as unknown. Normal matching entries are omitted from the text output
   - ``--check-exp-config`` — Check the yaml's ``exp_json`` experiment configuration against the controlled vocabulary CMOR will load: the CV and auxiliary tables it names exist where CMOR looks for them, ``mip_era`` matches the yaml, CV-required attributes are set and non-blank, values are in their CV collections (``activity_id``, ``experiment_id``, ``source_id``, ``grid_label``, ``nominal_resolution``, ...), ``activity_id``/``parent_experiment_id``/``sub_experiment_id``/``institution_id`` agree with the CV's experiment and source entries, the ``license`` text matches the CV's pattern (CMIP6/CMIP6Plus) or template (CMIP7), the ``calendar`` is a CF calendar (``julian`` is flagged for CMIP6Plus/CMIP7, which esgf-qa rejects), and ``_further_info_url_tmpl`` is set when the CV requires ``further_info_url``. Reported first in the text output, and under the ``_exp_config`` key in the JSON report
   - ``--check-outputs`` — For each one-to-one mapping, report whether matching CMOR output files exist under the configured ``outdir`` and whether output-date ranges have gaps
   - ``--check-attrs`` — Compare a representative input header's ``units`` and ``cell_methods`` with the table, retaining raw values in JSON. If the temporal methods match after removing only a leading unqualified ``area:`` or ``area: mean`` from a candidate table entry, report ``cell_methods=incomplete`` (yellow), not ``ok``: FRE time-only metadata does not establish the spatial operation. Conflicting methods and mask qualifiers remain mismatches (red). Incidental whitespace around colons is ignored. Units remain a literal, whitespace-normalized comparison: ``0-1`` versus ``1`` stays a mismatch with advice to confirm fractional values and correct the units; no conversion, mapping change, or metadata rewrite is inferred
   - ``--dmls_bin TEXT`` — Path to the ``dmls`` executable used by ``--check-inputs``; defaults to searching ``PATH``
   - ``--json`` — Print the report as JSON instead of a text summary
   - For CMIP7, the input/dims/outputs/attrs/range file checks also run on each source of a ``MULTI-BRAND`` variable, reported under its branded name (e.g. ``ta_tavg-p39-hy-air``) and checked against that brand's MIP-table entry alone
   - ``-o, --output_report TEXT`` — Optional path to also write the JSON report to
* Examples:
   - ``fremor check -y cmor.yaml --show-mapped``
   - ``fremor check -y cmor.yaml Amon --check-inputs --check-dims``
   - ``fremor check -y cmor.yaml --check-exp-config``

Pressure-level findings
~~~~~~~~~~~~~~~~~~~~~~~

``vertical_dim_mismatch`` is not permission to rename a model/reference
coordinate to ``plevNN``. Supply data on the table's requested pressure levels,
using an explicitly validated vertical interpolation where necessary.
For example, CMIP7 ``bry``, ``cly``, ``ho2``, and ``noy`` currently have only
``tavg-p39-hy-air`` targets: 39 requested pressure levels and zonal means.
The piControl ``tracer_level`` files instead have 49 reference ``pfull`` levels
and longitude. They cannot be used as-is; scientifically valid pressure-level
preparation and zonal averaging are needed, not an automatic model-level remap.
Reference ``pfull`` values alone do not establish the actual model pressures.
Name matching by ``fremor config`` produces candidate mappings, not these
transformations. The checks remain mismatches; fremor does not perform vertical
interpolation automatically.

``map``
-------

* Opens an interactive terminal UI to review and edit variable-mapping varlist files
* Reports configuration/varlist loading before launching the UI, then displays an in-UI loading message while MIP reports, tree nodes, and pp components are initialized
* Shows each selected MIP table as a tree of variables alongside their mapping status (unmapped / mapped / multiply-mapped / unknown), and lets you browse time-series files under ``pp_dir`` to assign or fix a mapping
* Selecting a MIP variable shows its own MIP-table definition (such as long name, units, dimensions, and cell methods); CMIP7 variables with multiple brands show each matching definition
* A box above the pp browser always shows the currently-selected CMIP variable (and its current source, if reassigning an existing mapping)
* Press ``m`` to stage mapping the selected pp file to the selected CMIP variable, ``a`` to stage it as an extra source of the variable (keeping the selected existing source), ``d`` to stage clearing a selected existing mapping, ``t`` to stage toggling the ``disabled`` flag of the MIP table currently in context (select the table node itself, or any of its variables), ``e`` to edit that table's grid and surface-pressure settings in a dialog, ``z`` to set the reduce method of the selected mapping (see below), ``s`` to save all staged changes to disk, ``r`` to refresh the tree (refused while anything is staged -- save with ``s`` or restore with ``R`` first), ``q`` to quit
* Staged-but-unsaved edits are marked in place instead of triggering a full tree rebuild, so expanded branches stay expanded while you batch edits across many variables: a newly (re)mapped variable shows ``<- component:local_key`` pointing at its new source, a cleared mapping is struck through and labeled ``(deleted)``, and a disabled table's node is labeled ``(disabled)``; nothing is written to disk until you press ``s`` — for a disabled toggle or a grid/ps settings edit, that rewrites the whole yamlfile (so hand-added comments/formatting there won't survive a save that includes one)
* If there are unsaved staged changes, ``q`` warns first instead of quitting immediately; press ``q`` again to quit anyway and discard them, or ``s`` to save first
* File previews use the ``ncinfo`` tool if it's found on PATH (or via ``--ncinfo_bin``), falling back to a plain netCDF4-based preview otherwise; previews load in a background thread (showing a loading message while they do) so the UI stays responsive, and switching to another file before a preview finishes discards the outdated result once it arrives
* pp_dir, the MIP tables directory, the MIP era, and each component's variable list path are all derived from ``yamlfile``, the self-contained CMOR YAML written by ``fremor config`` — mapping edits are saved straight back into the variable list files referenced there
* A component's static file (``<component>.static.nc``) shows up in the pp browser as a ``static`` node next to its time-series freq directories, listing its time-invariant variables (unless the file is still on tape). They can only be mapped into a static table target (``freq: 'static'``, see ``fremor config --freq static``); a component newly mapped from one is staged with ``data_series_type: 'static'`` and no ``chunk``
* Each MIP table's configured ``freq`` (shown in its tree label) is enforced: staging a mapping from a pp file under a different freq subdirectory is refused, since ``fremor yaml`` would never actually read from there at CMORization time; auto-navigating to an already-mapped variable's source prefers a file under that freq too, falling back to a mismatched one (with a warning) only if that's all that exists. A component's configured ``chunk`` is enforced the same way
* Selecting a MIP table node shows its grid settings in the detail box -- the table target's ``gridding`` block (``grid_label``, ``grid_desc``, ``nom_res``), or, when it has none, the experiment config's ``grid_label``/``grid``/``nominal_resolution`` that CMOR uses instead -- and where surface pressure for hybrid-sigma variables comes from, in the order ``fremor yaml`` searches: the table's own ``ps`` entry and which local variable is mapped to it, the companion ``.ps.nc`` file, then the table target's ``ps_component``/``ps_local_name``. The table's grid label also shows in its tree label
* ``e`` opens a dialog editing those five fields for the table in context (Enter or *Stage* to stage, Escape or *Cancel* to close). The three grid fields must be set together or all left empty, which writes ``gridding: null`` so the experiment config's grid is used; an empty ``ps_component`` or ``ps_local_name`` is removed from the table target, and ``ps_local_name`` needs a ``ps_component``. Like a ``disabled`` toggle, the edit is staged until ``s`` rewrites the yamlfile, is discarded by ``R``, and is not undone by ``u``
* ``z`` opens a picker for the reduce method of the selected ``component:local_key`` mapping (or of a variable you have just mapped with ``m``): ``none`` or ``zonal_mean``. Choosing one stages the varlist value as ``{"name": ..., "reduce": ...}``, or back to the plain name for ``none``; like any mapping edit it is undone by ``u``, discarded by ``R`` and written by ``s``. Mappings show their reduce method in the tree, e.g. ``ta <- atmos:ta  (reduce=zonal_mean)``. Mapping (``m``) onto a variable whose every definition in the table has latitude but no longitude (e.g. CMIP6 ``AERmonZ`` ``ta``) opens the picker straight away with ``zonal_mean`` highlighted -- press Enter to accept, or Escape (or pick ``none``) if the pp file is already a zonal mean. CMIP7 variables that also have lat-lon brands (e.g. ``ta``) are not offered it automatically, since there the reduce method picks the brand; use ``z``
* For CMIP7, a variable whose sources each CMORize to a different brand (see ``fremor check``) is listed under Mapped, one entry per source with its brand, e.g. ``ta <- atmos_aer:ta  (brand=tavg-p39-hy-air)``; each multiply-mapped source shows its brand too. Use ``a`` to add such a source to an already-mapped variable
* Reassigning an already-mapped variable to a new pp source (``m`` with an existing mapping selected) also stages clearing its previous source in the same action, so it doesn't end up mapped from both at once
* Before previewing a selected pp file, its ``dmls`` status (or via ``--dmls_bin``) is checked to confirm it's actually been retrieved from tape; an offline file shows a "still on tape" message instead of a preview, falling back to a stat-only heuristic if ``dmls`` isn't available
* Minimal Syntax: ``fremor map -y [yamlfile] [TABLES...]``
* Required Options:
   - ``-y, --yamlfile TEXT`` — Self-contained CMOR YAML file, as written by ``fremor config``
* Optional:
   - ``TABLES`` — MIP table names to load, e.g. ``Amon``; shell-style wildcards supported (e.g. ``AER*``); defaults to every table in yamlfile's table_targets
   - ``--ncinfo_bin TEXT`` — Path to the ``ncinfo`` binary for richer previews
   - ``--dmls_bin TEXT`` — Path to the ``dmls`` executable used to check pp-file tape status; defaults to searching ``PATH``
* Example: ``fremor map -y cmor.yaml Amon``
