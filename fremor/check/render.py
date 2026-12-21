"""
Human-readable, click-styled text rendering of a ``fremor check`` report.
"""

import logging
from collections import Counter
from typing import Optional

import click

from ..cmor_constants import CMOR_CHECK_CATEGORY_WIDTH
from .report import EXP_CONFIG_REPORT_KEY

fre_logger = logging.getLogger(__name__)


def _category_line(label: str, count: int, note: str, nonzero_fg: str = 'yellow') -> str:
    """One aligned, color-coded summary line for a coverage category -- green when the
    category is empty (nothing to worry about), `nonzero_fg` otherwise."""
    color = 'green' if count == 0 else nonzero_fg
    head = click.style(f'{label:<{CMOR_CHECK_CATEGORY_WIDTH}}{count:>5}', bold=True, fg=color)
    return f'  {head}  {click.style(note, dim=True)}'


def _staging_findings(var_entry: dict) -> list:
    """Render abnormal staging results; successful staging stays silent to keep the report short."""
    staging = var_entry.get('staging')
    if staging is None or (staging['status'] == 'staged' and not staging['gaps']):
        return []

    color = 'red' if staging['status'] in ('unstaged', 'missing') else 'yellow'
    findings = [(color, f"staging={staging['status']}")]
    if staging['unstaged_files']:
        findings[0] = (
            color,
            f"staging={staging['status']} ({len(staging['unstaged_files'])} file(s) not yet staged)",
        )
    if staging['gaps']:
        findings.append((color, f"date-range gaps: {', '.join(staging['gaps'])}"))
    return findings


def _dims_findings(var_entry: dict) -> list:
    """Render abnormal dimension-check results; normal results stay silent."""
    dims = var_entry.get('dims')
    if dims is None or (dims['status'] == 'ok' and not dims.get('missing_ps_file')):
        return []

    color = 'red' if dims['status'] not in ('ok', 'unknown') else 'yellow'
    findings = [(color, f"dims={dims['status']}")]
    if dims['status'] not in ('ok', 'unknown'):
        findings[0] = (
            color,
            (f"dims={dims['status']} (table wants {dims.get('mip_table_vertical_dims')}, "
             f"input has {dims.get('input_vertical_dim')})"),
        )
        if dims.get('reason'):
            findings.append((color, dims['reason']))
    if dims.get('missing_ps_file'):
        locations = []
        if dims.get('missing_mapped_ps_in'):
            locations.append(f"{dims['missing_mapped_ps_in']} (mapped ps)")
        locations.append(dims['missing_ps_file'])
        if dims.get('missing_ps_component_in'):
            locations.append(f"{dims['missing_ps_component_in']} (ps_component)")
        findings.append((color, f"missing companion ps file: {' or '.join(locations)}"))
    return findings


def _grid_findings(var_entry: dict) -> list:
    """Render CMIP7 grid-label checks for input files."""
    grid = var_entry.get('grid')
    if grid is None:
        return []
    if grid['status'] == 'mismatch':
        return [('red', f"grid={grid['grid_label']} mismatch: " + '; '.join(grid['problems']))]
    if grid['status'] == 'unknown':
        return [('yellow', f"grid=unknown ({grid.get('reason')})")]
    return []


def _output_findings(var_entry: dict) -> list:
    """Render output-production status. Unlike staging/dims, successful output is shown too."""
    output = var_entry.get('output')
    if output is None:
        return []
    if output['status'] == 'produced' and not output['gaps']:
        return [('green', f"output=produced ({output['file_count']} file(s))")]

    color = 'red' if output['status'] == 'missing' else 'yellow'
    findings = [(color, f"output={output['status']}")]
    if output['gaps']:
        findings.append((color, f"date-range gaps: {', '.join(output['gaps'])}"))
    return findings


def _attrs_findings(var_entry: dict) -> list:
    """Render abnormal attribute-check results."""
    attrs = var_entry.get('attrs')
    if attrs is None or attrs['status'] == 'ok':
        return []
    if attrs['status'] == 'unknown':
        return [('yellow', f"attrs=unknown ({attrs.get('reason')})")]

    findings = []
    for field_name in ('units', 'cell_methods'):
        field = attrs[field_name]
        if field['status'] != 'ok':
            color = 'red' if field['status'] == 'mismatch' else 'yellow'
            findings.append((color, (
                f"{field_name}={field['status']} "
                f"(table wants {field['mip_table']}, input has {field['input']!r})"
                + (f": {field['reason']}" if field.get('reason') else '')
            )))
    return findings


def _range_findings(var_entry: dict) -> list:
    """Render abnormal value-range-check results."""
    range_ = var_entry.get('range')
    if range_ is None or range_['status'] == 'ok':
        return []
    if range_['status'] == 'out_of_range':
        return [('red', 'range=out_of_range: ' + '; '.join(range_['problems']))]
    if range_['status'] == 'skipped_offline':
        return [('yellow', f"range=skipped_offline ({range_.get('reason')})")]
    return [('yellow', f"range=unknown ({range_.get('reason')})")]


def _file_findings(var_entry: dict) -> list:
    """Flatten the per-variable file checks into display rows."""
    findings = []
    findings.extend(_staging_findings(var_entry))
    findings.extend(_dims_findings(var_entry))
    findings.extend(_grid_findings(var_entry))
    findings.extend(_output_findings(var_entry))
    findings.extend(_attrs_findings(var_entry))
    findings.extend(_range_findings(var_entry))
    return findings


def _print_exp_config_report(exp_report: dict) -> None:
    color = {'ok': 'green', 'warning': 'yellow', 'error': 'red'}[exp_report['status']]
    click.echo()
    click.echo(click.style('[EXPERIMENT CONFIG]', bold=True, fg='cyan') +
               click.style(f"  {exp_report['file']}", dim=True))
    if exp_report.get('cv'):
        click.echo(click.style(f"  checked against {exp_report['cv']}", dim=True))
    click.echo('  ' + click.style(f"status={exp_report['status']}", fg=color))
    for finding in exp_report['findings']:
        finding_color = 'red' if finding['level'] == 'error' else 'yellow'
        click.echo('    ' + click.style(f"{finding['level'].upper()} {finding['attribute']}: ",
                                        fg=finding_color, bold=True) + finding['message'])


def _print_coverage_summary(files: dict) -> Optional[tuple]:
    """Print one TIME COVERAGE line for a table's --check-inputs results: the span most of its
    variables cover and how many are incomplete or differ from it. Returns that common
    (first_date, last_date) span, so per-variable output can flag only the outliers, or None
    when no variable has a parseable coverage."""
    spans = Counter(
        (entry['coverage']['first_date'], entry['coverage']['last_date'])
        for entry in files.values()
        if entry.get('coverage', {}).get('status') in ('complete', 'incomplete')
    )
    if not spans:
        return None
    common_span, common_count = spans.most_common(1)[0]
    total = sum(spans.values())
    outliers = sum(
        1 for entry in files.values()
        if entry.get('coverage', {}).get('status') in ('complete', 'incomplete') and
        (entry['coverage']['status'] == 'incomplete' or
         (entry['coverage']['first_date'], entry['coverage']['last_date']) != common_span)
    )
    requested = next(iter(files.values()))['coverage']['requested']
    note = f'{common_span[0]}-{common_span[1]} for {common_count}/{total} variables'
    if requested != [None, None]:
        bounds = ('-' if year is None else f'{year:04d}' for year in requested)
        note += f"; run bounds {'..'.join(bounds)}"
    if outliers:
        note += f'; {outliers} incomplete or different'
    color = 'green' if outliers == 0 else 'yellow'
    click.echo('    ' + click.style('TIME COVERAGE ', bold=True, fg=color) +
               click.style(note, dim=True))
    return common_span


def _coverage_finding(coverage: Optional[dict], common_span: Optional[tuple]) -> Optional[str]:
    """Text for one variable's coverage finding, or None when it's complete and matches the
    table's common span (or it has no files, which the staging finding already reports)."""
    if coverage is None or coverage['status'] in ('missing', 'static'):
        return None
    if coverage['status'] == 'unknown':
        return 'coverage=unknown (no parseable date range in filenames)'
    span = (coverage['first_date'], coverage['last_date'])
    if coverage['status'] == 'complete' and span == common_span:
        return None
    text = f"coverage={coverage['status']} {span[0]}-{span[1]} ({coverage['years_covered']} yr)"
    if coverage['missing_years']:
        text += f", missing years: {', '.join(coverage['missing_years'])}"
    return text


def _print_unmapped(unmapped: list, show_unmapped: bool) -> None:
    """Print a table's UNMAPPED category, listing each variable or just a hint to list them.

    :param unmapped: variables required by the table but not mapped from any component.
    :param show_unmapped: if True, list every unmapped variable.
    """
    click.echo(_category_line(
        'UNMAPPED', len(unmapped), 'required by the table, not mapped from any component'))
    if unmapped:
        if show_unmapped:
            for var in unmapped:
                click.echo(f'      - {var}')
        else:
            click.echo(click.style(
                f'      pass --show-unmapped to list all {len(unmapped)}', dim=True))


def _print_multiply_mapped(entry: dict, show_multi_mapped: bool) -> None:
    """Print a table's MULTIPLY-MAPPED category, with each source's CMIP7 brand when known.

    :param entry: the table's report entry.
    :param show_multi_mapped: if True, list every multiply-mapped variable and its sources.
    """
    multiply_mapped = entry['multiply_mapped']
    multiply_mapped_brands = entry.get('multiply_mapped_brands', {})
    click.echo(_category_line(
        'MULTIPLY-MAPPED', len(multiply_mapped),
        'mapped from more than one component/diagnostic'))
    if multiply_mapped:
        if show_multi_mapped:
            for var in sorted(multiply_mapped):
                brands = multiply_mapped_brands.get(var)
                locs = ', '.join(
                    f"{comp}:{key}" + (f" ({brands[i] or 'brand unresolved'})" if brands else '')
                    for i, (comp, key) in enumerate(multiply_mapped[var]))
                click.echo(f'      - {var}: {locs}')
        else:
            click.echo(click.style(
                f'      pass --show-multi-mapped to list all {len(multiply_mapped)}', dim=True))


def _print_multi_brand(entry: dict, show_list: bool) -> None:
    """Print a table's MULTI-BRAND category, if it has any multi-brand variables.

    :param entry: the table's report entry.
    :param show_list: if True, list every multi-brand variable and its branded sources.
    """
    multi_brand_mapped = entry.get('multi_brand_mapped', {})
    if not multi_brand_mapped:
        return
    click.echo(_category_line(
        'MULTI-BRAND', len(multi_brand_mapped),
        'mapped from several components, each to a different CMIP7 brand',
        nonzero_fg='green'))
    if show_list:
        for var in sorted(multi_brand_mapped):
            locs = ', '.join(f'{comp}:{key} ({var}_{brand})'
                             for comp, key, brand in multi_brand_mapped[var])
            click.echo(f'      - {var}: {locs}')
    else:
        click.echo(click.style(
            f'      pass --show-multi-mapped to list all {len(multi_brand_mapped)}',
            dim=True))


def _print_unknown_and_invalid(entry: dict) -> None:
    """Print a table's UNKNOWN category and, if any, its INVALID varlist values.

    :param entry: the table's report entry.
    """
    unknown_mapped = entry['unknown_mapped']
    click.echo(_category_line(
        'UNKNOWN', len(unknown_mapped),
        'mapped values not defined in this MIP table -- possible typos', nonzero_fg='red'))
    for var in unknown_mapped:
        click.echo(f'      - {var}')

    invalid_entries = entry.get('invalid_entries', [])
    if invalid_entries:
        click.echo(_category_line(
            'INVALID', len(invalid_entries),
            'varlist values that are neither a name nor a {name, reduce} object',
            nonzero_fg='red'))
        for invalid in invalid_entries:
            click.echo(f"      - {invalid['component']}:{invalid['local_key']}: {invalid['error']}")


def _print_mapped(entry: dict) -> None:
    """Print a table's MAPPED category: each one-to-one mapping and its reduce method, if any.

    :param entry: the table's report entry.
    """
    one_to_one = entry.get('one_to_one_mapped', {})
    reduced = entry.get('reduce', {})
    click.echo(_category_line(
        'MAPPED', len(one_to_one), 'mapped from exactly one component/diagnostic',
        nonzero_fg='green'))
    for var in sorted(one_to_one):
        comp, key = one_to_one[var]
        suffix = f' (reduce={reduced[var]})' if var in reduced else ''
        click.echo(f'      - {var}: {comp}:{key}{suffix}')


def _print_files(files: dict) -> None:
    """Print a table's FILES section: the time-coverage summary, then each variable with findings.

    :param files: the table's 'files' report, keyed by variable.
    """
    click.echo('  ' + click.style('FILES', bold=True))
    if not files:
        click.echo(click.style('      no one-to-one-mapped or multi-brand variables to check',
                               dim=True))
    common_span = _print_coverage_summary(files)
    for var in sorted(files):
        var_entry = files[var]
        findings = _file_findings(var_entry)
        coverage_text = _coverage_finding(var_entry.get('coverage'), common_span)
        if coverage_text is not None:
            findings.insert(0, ('yellow', coverage_text))
        if not findings:
            continue
        click.echo(f'    {var}')
        for color, text in findings:
            click.echo('      ' + click.style(text, fg=color))


def _print_table_entry(table_name: str, entry: dict, show_mapped: bool,
                       show_unmapped: bool, show_multi_mapped: bool) -> None:
    """Print one MIP table's section of the report.

    :param table_name: the MIP table's name.
    :param entry: the table's report entry.
    :param show_mapped: as for ``print_report``.
    :param show_unmapped: as for ``print_report``.
    :param show_multi_mapped: as for ``print_report``.
    """
    click.echo(click.style(f'[{table_name}]', bold=True, fg='cyan') +
               click.style(f"  {entry['reference_var_count']} variables required by table",
                           dim=True))
    _print_unmapped(entry['unmapped'], show_unmapped)
    _print_multiply_mapped(entry, show_multi_mapped)
    _print_multi_brand(entry, show_multi_mapped or show_mapped)
    _print_unknown_and_invalid(entry)
    if show_mapped:
        _print_mapped(entry)
    files = entry.get('files')
    if files is not None:
        _print_files(files)


def print_report(report: dict, show_mapped: bool = False,
                 show_unmapped: bool = False, show_multi_mapped: bool = False) -> None:
    """this function uses click.echo by design"""
    if EXP_CONFIG_REPORT_KEY in report:
        _print_exp_config_report(report[EXP_CONFIG_REPORT_KEY])
    table_names = sorted(name for name in report if name != EXP_CONFIG_REPORT_KEY)
    for table_index, table_name in enumerate(table_names):
        if table_index:
            click.echo()
        _print_table_entry(table_name, report[table_name], show_mapped,
                           show_unmapped, show_multi_mapped)
