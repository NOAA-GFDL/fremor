"""
``fremor check`` entry point: loads the CMOR YAML, builds the report for every selected MIP
table and prints or writes it. See the ``fremor.check`` package docstring for what is checked.
"""

import json
import logging
import time
from typing import Optional, Sequence

import click

from .._filenames import year_bound
from .._io import get_json_file_data, load_cmor_yaml
from ..mip_tables import mip_table_paths
from ..ps_companion import resolve_named_ps_source
from .discovery import index_output_files, select_table_names, varlists_by_table_from_yaml
from .exp_config import ( check_exp_config as _check_exp_config, find_emd_grid_cells_dir, grid_label_spec,
                          load_cv )
from .render import print_report
from .report import EXP_CONFIG_REPORT_KEY, build_table_report

fre_logger = logging.getLogger(__name__)


def _select_table_targets(yamlfile: str, table_targets: list,
                          table_patterns: Sequence[str]) -> tuple:
    """The enabled table targets matching `table_patterns`, and their sorted table names.
    Reports how many matching tables are disabled.

    :param yamlfile: path to the CMOR YAML file, for error messages.
    :param table_targets: the yaml's table targets.
    :param table_patterns: glob-style table name patterns; empty selects every table.
    :raises ValueError: if there are no table targets, or none match `table_patterns`.
    :return: (selected table targets, sorted table names).
    """
    all_table_names = sorted({table_target['table_name'] for table_target in table_targets})
    if not all_table_names:
        raise ValueError(f'no table_targets found in {yamlfile}')

    requested_table_names = select_table_names(all_table_names, table_patterns)
    if not requested_table_names:
        raise ValueError(
            f'no table_targets in {yamlfile} matched table_patterns {list(table_patterns)}')

    selected_table_targets = [
        table_target for table_target in table_targets
        if table_target['table_name'] in requested_table_names and
        not table_target.get('disabled')
    ]
    table_names = sorted({
        table_target['table_name'] for table_target in selected_table_targets
    })
    disabled_count = len(requested_table_names) - len(table_names)
    if disabled_count:
        click.echo(
            f'skipping {disabled_count} disabled MIP table(s)',
            err=True,
        )
    return selected_table_targets, table_names


def _log_check_plan(selected_table_targets: list, table_names: list, check_staging: bool,
                    check_dims: bool, check_attrs: bool, check_range: bool) -> None:
    """Log what is about to be loaded, and warn about the slow per-variable file checks.

    :param selected_table_targets: the table targets to check.
    :param table_names: the names of the MIP tables to check.
    :param check_staging: whether the staging check is enabled.
    :param check_dims: whether the dimension check is enabled.
    :param check_attrs: whether the attrs check is enabled.
    :param check_range: whether the range check is enabled.
    """
    varlist_count = sum(
        len(table_target.get('target_components') or [])
        for table_target in selected_table_targets
    )
    fre_logger.info(
        'loading %s variable list(s) for %s MIP table(s)...',
        varlist_count, len(table_names),
    )
    if check_staging:
        fre_logger.warning(
            'staging checks query archive metadata for each mapped variable; '
            'dmls and network filesystems may respond slowly...',
        )
    if check_dims:
        fre_logger.info(
            'dimension checks open one NetCDF header per mapped variable...',
        )
    if check_attrs:
        fre_logger.info(
            'attrs checks open one NetCDF header per mapped variable...',
        )
    if check_range:
        fre_logger.info(
            'range checks read a full file\'s data values per mapped variable '
            'and can be VERY SLOW for large/high-frequency fields; files still offline '
            '(not staged) are skipped rather than triggering a tape retrieval...',
        )


def _index_existing_output(outdir: str) -> list:
    """Index the output files CMOR has already written under `outdir`, logging the count.

    :param outdir: the yaml's output directory.
    """
    fre_logger.info('indexing existing output under %s...', outdir)
    output_files_index = index_output_files(outdir)
    fre_logger.info(
        'found %s existing output file(s) under %s',
        len(output_files_index), outdir,
    )
    return output_files_index


def _grid_check_context(exp_json: Optional[str], mip_tables_dir: str, mip_era: str) -> tuple:
    """What the CMIP7 grid-label check needs from the experiment config and MIP tables: the
    experiment's grid label, the grid controlled vocabulary and the EMD grid-cells directory.

    :param exp_json: path to the yaml's experiment config, if any.
    :param mip_tables_dir: the MIP tables directory.
    :param mip_era: the MIP era.
    :return: (exp_grid_label, grid_cv, grid_cells_dir).
    """
    exp_config_data = {}
    try:
        exp_config_data = get_json_file_data(exp_json) if exp_json else {}
    except (OSError, ValueError):
        fre_logger.warning('could not read exp_json %s for the grid-label check', exp_json)
    exp_grid_label = exp_config_data.get('grid_label')
    grid_cv, _cv_path = load_cv(mip_tables_dir, exp_config_data, mip_era)
    grid_cells_dir = find_emd_grid_cells_dir(mip_tables_dir)
    return exp_grid_label, grid_cv, grid_cells_dir


def _check_detail(check_staging: bool, check_dims: bool, check_output: bool,
                  check_attrs: bool, check_range: bool) -> str:
    """Describe the checks run on each table, for the per-table progress log.

    :param check_staging: whether the staging check is enabled.
    :param check_dims: whether the dimension check is enabled.
    :param check_output: whether the output check is enabled.
    :param check_attrs: whether the attrs check is enabled.
    :param check_range: whether the range check is enabled.
    """
    check_detail = 'mapping coverage'
    enabled_checks = [name for name, enabled in (
        ('staging', check_staging), ('dimensions', check_dims), ('output', check_output),
        ('attrs', check_attrs), ('range', check_range)) if enabled]
    if enabled_checks:
        check_detail += f" and {'/'.join(enabled_checks)} input-file checks"
    return check_detail


def _table_ps_fallback(table_target: Optional[dict], table_targets: list,
                       pp_dir: str) -> Optional[dict]:
    """The named surface-pressure source for a table target with a configured frequency, or
    None.

    :param table_target: the table target being checked, if any.
    :param table_targets: all of the yaml's table targets.
    :param pp_dir: the yaml's pp directory.
    """
    has_configured_freq = table_target is not None and (
        table_target.get('freq') or any(
            component.get('freq') for component in table_target.get('target_components') or []
        )
    )
    if not has_configured_freq:
        return None
    return resolve_named_ps_source(table_target, table_targets, pp_dir, table_target.get('freq'))


def _table_grid_check(table_target: Optional[dict], grid_context: Optional[tuple]) -> Optional[dict]:
    """The grid-label check for one table: the label CMOR will write, from the table target's
    gridding block else the experiment config, and its spec -- or None if not checked.

    :param table_target: the table target being checked, if any.
    :param grid_context: see ``_grid_check_context``, or None when the grid check is off.
    """
    if grid_context is None:
        return None
    exp_grid_label, grid_cv, grid_cells_dir = grid_context
    grid_label = ((table_target or {}).get('gridding') or {}).get('grid_label') or exp_grid_label
    if not grid_label:
        return None
    return {'grid_label': grid_label, 'spec': grid_label_spec(grid_label, grid_cv, grid_cells_dir)}


def _emit_report(report: dict, json_output: bool, output_report: Optional[str],
                 show_mapped: bool, show_unmapped: bool, show_multi_mapped: bool) -> None:
    """Print the report as JSON or text, and optionally also write it as JSON to a file.

    :param report: the full check report.
    :param json_output: if True, print JSON instead of the text summary.
    :param output_report: optional path to also write the JSON report to.
    :param show_mapped: as for ``print_report``.
    :param show_unmapped: as for ``print_report``.
    :param show_multi_mapped: as for ``print_report``.
    """
    if json_output:
        click.echo(json.dumps(report, indent=2)) # leave this as click.echo
    else:
        print_report(report, show_mapped=show_mapped,
                     show_unmapped=show_unmapped, show_multi_mapped=show_multi_mapped)

    if output_report is not None:
        with open(output_report, 'w', encoding='utf-8') as handle:
            json.dump(report, handle, indent=2)
        fre_logger.info('wrote check report to %s', output_report)


def cmor_check_subtool(
        yamlfile: str,
        table_patterns: Sequence[str] = (),
        show_mapped: bool = False,
        show_unmapped: bool = False,
        show_multi_mapped: bool = False,
        json_output: bool = False,
        output_report: Optional[str] = None,
        check_staging: bool = False,
        check_dims: bool = False,
        check_output: bool = False,
        check_attrs: bool = False,
        check_range: bool = False,
        dmls_bin: Optional[str] = None,
        check_exp_config: bool = False
) -> dict:
    """
    Cross-reference per-component varlist files against MIP table JSON files
    and report unmapped, multiply-mapped, and unrecognized variable mappings
    per MIP table.

    pp_dir, the MIP tables directory, the MIP era, and each component's variable_list path
    are all derived from ``yamlfile``, a self-contained CMOR YAML file as written by
    ``fremor config`` -- no separate varlist_dir/mip_tables_dir/mip_era flags are needed.

    The returned dict (and the ``--json``/``output_report`` output) always carries the full
    ``unmapped``/``multiply_mapped`` variable lists regardless of show_unmapped/
    show_multi_mapped -- those two flags only control whether the human-readable text summary
    spells each variable out (it can be very long for a sparsely-mapped table) or just shows a
    count.

    :param yamlfile: path to a CMOR YAML file produced by ``fremor config``.
    :type yamlfile: str
    :param table_patterns: optional glob-style patterns (e.g. 'Amon', 'AER*') selecting which MIP
        tables to check by name. If empty, every MIP table in yamlfile's table_targets is checked.
    :type table_patterns: Sequence[str]
    :param show_mapped: if True, also report variables mapped from exactly one component/diagnostic.
    :type show_mapped: bool
    :param show_unmapped: if True, the human-readable summary lists every variable required by
        a table but not mapped from any component; if False (the default), only a count is
        shown. Has no effect on ``--json``/``output_report``, which always list them in full.
    :type show_unmapped: bool
    :param show_multi_mapped: if True, the human-readable summary lists every variable mapped
        from more than one component/diagnostic, with each mapping location; if False (the
        default), only a count is shown. Has no effect on ``--json``/``output_report``, which
        always list them in full.
    :type show_multi_mapped: bool
    :param json_output: if True, print the report as JSON instead of a text summary.
    :type json_output: bool
    :param output_report: optional path to also write the JSON report to.
    :type output_report: str or None
    :param check_exp_config: if True, also check the yaml's ``exp_json`` experiment configuration
        against the controlled vocabulary CMOR will load (required attributes, CV terms, the
        experiment/source entries' activity/parent/institution, license, calendar, and whether
        further_info_url can be written), reported under the ``_exp_config`` key.
    :type check_exp_config: bool
    :param check_staging: if True, for every one-to-one-mapped variable also check whether its
        input files exist under pp_dir and whether they're staged/disk-resident (best-effort,
        via ``dmls`` if available else a stat-only heuristic), plus a filename-only scan for
        gaps between chunk date ranges and each variable's time coverage (reported under
        ``coverage``: first/last date, years covered, missing years incl. any shortfall
        against the start/stop run bounds). The human-readable output omits normal staging
        results, prints one TIME COVERAGE line per table, and lists only variables whose
        coverage is incomplete or differs from the table's most common span.
    :type check_staging: bool
    :param check_dims: if True, for every one-to-one-mapped variable also check whether a
        representative input file's vertical dimension matches what the MIP table declares
        (e.g. distinguishing ``alevel`` model-level output from ``plevNN`` pressure levels),
        and whether hybrid-sigma variables have their companion ``.ps.nc`` file present. For
        CMIP7, also check that each lat-lon variable's input grid matches the grid label CMOR
        will write (see ``fremor.check.exp_config.grid_label_spec``). The human-readable output omits
        normal results.
    :type check_dims: bool
    :param check_output: if True (CLI: ``--check-outputs``), for every one-to-one-mapped variable
        also report whether CMOR has actually produced matching output file(s) under the
        yaml's ``outdir``, plus a filename-only scan for gaps between output chunks' date
        ranges. Unlike check_staging/check_dims, the human-readable output reports every
        variable, not just abnormal ones -- this check answers "what got parsed and what
        actually landed in outdir", not just "what's broken". Requires the yaml's
        ``directories.outdir`` to be set.
    :type check_output: bool
    :param check_attrs: if True, for every one-to-one-mapped variable also check whether a
        representative input file's ``units`` and ``cell_methods`` attributes match what the
        MIP table declares (e.g. catching a variable mapped from the wrong diagnostic, or an
        accumulated field mapped where an instantaneous one is expected). Only header metadata
        is inspected, never array data. The human-readable output omits normal results.
    :type check_attrs: bool
    :param check_range: if True, for every one-to-one-mapped variable also check whether a
        representative input file's actual data values fall within the MIP table's declared
        ``valid_min``/``valid_max``/``ok_min_mean_abs``/``ok_max_mean_abs``. Unlike every other
        check, this reads a file's full array of data (not just its header), so it can be very
        slow for large/high-frequency fields; a representative file that is still offline
        (archived, not staged) is skipped rather than triggering a tape retrieval. The
        human-readable output omits normal results.
    :type check_range: bool
    :param dmls_bin: path to the dmls binary for the staging check, and for the offline check
        that gates check_range. If omitted, looks for 'dmls' on PATH; if not found either,
        falls back to a stat-only residency heuristic.
    :type dmls_bin: str or None
    :raises FileNotFoundError: if yamlfile, its pp_dir, or its table_dir do not exist, or a
        table_target's MIP table JSON file is missing.
    :raises ValueError: if yamlfile has no table_targets, none of the given table_patterns
        match any table_target, yamlfile's ``start``/``stop`` isn't a four-digit year, or
        check_output is True but yamlfile has no ``directories.outdir`` set.
    :return: enabled table_name -> report dict, with keys 'reference_var_count', 'unmapped',
             'multiply_mapped', 'unknown_mapped', (CMIP7, if any) 'multi_brand_mapped' and
             'multiply_mapped_brands', (if show_mapped) 'one_to_one_mapped', (if any
             varlist value is malformed) 'invalid_entries', (if any one-to-one mapping has a
             reduce method) 'reduce', and (if check_staging or check_dims or check_output or check_attrs or check_range)
             'files'. Disabled table targets are omitted. With check_exp_config, the extra key
             '_exp_config' holds the experiment-config findings.
    :rtype: dict
    """
    started_at = time.monotonic()
    fre_logger.info('loading configuration: %s', yamlfile)
    cmor_yaml_ctx = load_cmor_yaml(yamlfile)
    mip_era = cmor_yaml_ctx['mip_era']
    pp_dir = cmor_yaml_ctx['pp_dir']
    mip_tables_dir = cmor_yaml_ctx['mip_tables_dir']
    outdir = cmor_yaml_ctx['outdir']
    table_targets = cmor_yaml_ctx['table_targets']
    start = year_bound(cmor_yaml_ctx['start'], 'start')
    stop = year_bound(cmor_yaml_ctx['stop'], 'stop')

    if check_output and not outdir:
        raise ValueError(
            f'--check-outputs requested but {yamlfile} has no directories.outdir set; '
            'nothing to check produced output against.')

    selected_table_targets, table_names = _select_table_targets(yamlfile, table_targets,
                                                                table_patterns)
    _log_check_plan(selected_table_targets, table_names, check_staging, check_dims,
                    check_attrs, check_range)
    output_files_index = _index_existing_output(outdir) if check_output else []
    report = {}
    exp_json = cmor_yaml_ctx.get('exp_json')
    if check_exp_config:
        click.echo(f'fremor check: checking experiment config {exp_json}...', err=True)
        report[EXP_CONFIG_REPORT_KEY] = _check_exp_config(exp_json, mip_tables_dir, mip_era)

    # CMIP7 grid-label check, run alongside the dims check: the label CMOR will write comes from
    # each table target's gridding block, else from the experiment config
    grid_context = None
    if check_dims and str(mip_era).upper() == 'CMIP7':
        grid_context = _grid_check_context(exp_json, mip_tables_dir, mip_era)

    table_paths = mip_table_paths(mip_tables_dir, mip_era, table_names)
    # Restrict reads to selected tables. On archive/network filesystems, loading unrelated
    # varlists was a significant and entirely avoidable part of startup time.
    varlists_by_table = varlists_by_table_from_yaml(selected_table_targets)
    table_targets_by_name = {
        table_target['table_name']: table_target for table_target in selected_table_targets
    }
    check_detail = _check_detail(check_staging, check_dims, check_output, check_attrs, check_range)

    for index, table_name in enumerate(table_names, start=1):
        fre_logger.info(
            'checking table %s/%s (%s): %s...',
            index, len(table_names), table_name, check_detail,
        )
        table_started_at = time.monotonic()
        table_target = table_targets_by_name.get(table_name)
        table_entry = build_table_report(
            table_paths[table_name], mip_era, varlists_by_table, show_mapped=show_mapped,
            pp_dir=pp_dir, table_target=table_target,
            check_staging=check_staging, check_dims=check_dims,
            check_output=check_output, check_attrs=check_attrs, check_range=check_range,
            output_files_index=output_files_index,
            dmls_bin=dmls_bin, start=start, stop=stop,
            ps_fallback=_table_ps_fallback(table_target, table_targets, pp_dir),
            grid_check=_table_grid_check(table_target, grid_context)
        )
        report[table_entry.pop('table_name')] = table_entry
        fre_logger.info(
            'finished %s in %.1fs',
            table_name, time.monotonic() - table_started_at,
        )

    _emit_report(report, json_output, output_report, show_mapped, show_unmapped, show_multi_mapped)
    fre_logger.info('complete in %.1fs', time.monotonic() - started_at)
    return report
