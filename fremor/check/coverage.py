"""
Staging and time-coverage checks for ``fremor check``: are a variable's input files staged
(disk-resident) rather than offline in the archive, and which years do their filenames cover?
"""

import logging
from pathlib import Path
from typing import Optional, Sequence

from .._archive import dmls_offline_files, is_file_staged
from .._filenames import fre_ts_date_range, fre_ts_date_strings

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# staging check: are a variable's input files present under pp_dir, and are
# they staged (disk-resident) rather than still sitting offline in the
# archive? Filename-only date-range gap scan piggybacks on the same file list.
# ---------------------------------------------------------------------------

def date_range_gaps(files: list, date_range_fn=None) -> list:
    """Filename-only scan for gaps between consecutive chunks' year ranges (e.g. missing
    postprocessing years that would stall a run partway through). `date_range_fn` defaults to
    the FRE ts convention; pass ``cmor_output_date_range`` for CMOR output files."""
    date_range_fn = date_range_fn or fre_ts_date_range
    ranges = sorted(r for r in (date_range_fn(f) for f in files) if r is not None)
    gaps = []
    for (_, prev_end), (next_start, _) in zip(ranges, ranges[1:]):
        if next_start > prev_end + 1:
            gaps.append(f'{prev_end}-{next_start}')
    return gaps


def time_coverage(files: list, start: Optional[int] = None,
                  stop: Optional[int] = None) -> dict:
    """Filename-only summary of the time span a variable's input chunks cover: the first
    chunk's start date and the last chunk's end date (as written in the filenames, e.g.
    '185001'/'201412'), the number of distinct years covered, and every year missing from
    that span -- between chunks, plus, when the yaml sets ``start``/``stop`` run bounds,
    before the first chunk / after the last one. status is 'complete' when nothing is
    missing, 'incomplete' otherwise, 'missing' with no files at all, and 'unknown' when no
    filename carries a parseable date range."""
    coverage = {'status': 'missing', 'first_date': None, 'last_date': None,
                'years_covered': 0, 'missing_years': [], 'requested': [start, stop]}
    if not files:
        return coverage

    chunks = []  # (first_year, last_year, first_date, last_date)
    for path in files:
        dates = fre_ts_date_strings(path)
        if dates is not None:
            first_date, last_date = dates
            chunks.append((int(first_date[:4]), int(last_date[:4]), first_date, last_date))
    if not chunks:
        coverage['status'] = 'unknown'
        return coverage
    chunks.sort()

    covered = set()
    for first_year, last_year, _, _ in chunks:
        covered.update(range(first_year, last_year + 1))
    span_start = chunks[0][0] if start is None else min(start, chunks[0][0])
    span_stop = max(last for _, last, _, _ in chunks)
    if stop is not None:
        span_stop = max(stop, span_stop)

    missing_years = _year_ranges(
        year for year in range(span_start, span_stop + 1) if year not in covered)

    coverage.update({
        'status': 'incomplete' if missing_years else 'complete',
        'first_date': chunks[0][2],
        'last_date': max(chunks, key=lambda chunk: chunk[1])[3],
        'years_covered': len(covered),
        'missing_years': missing_years,
    })
    return coverage


def _year_ranges(years) -> list:
    """Collapse ascending years into 'YYYY' / 'YYYY-YYYY' runs, e.g. 1984..1989 -> '1984-1989'."""
    runs = []
    for year in years:
        if runs and runs[-1][1] == year - 1:
            runs[-1][1] = year
        else:
            runs.append([year, year])
    return [f'{first:04d}' if first == last else f'{first:04d}-{last:04d}' for first, last in runs]


def staging_status(files: list, dmls_bin: Optional[str] = None,
                   companion_files: Sequence[Path] = ()) -> dict:
    """Build the staging report entry for one variable's input files. `companion_files`
    (present-on-disk same-date '.ps.nc' auxiliary inputs, mirroring cmor_stage.py's own
    unconditional inclusion of a companion ps file alongside its primary) are checked for
    residency right alongside the primary files -- an offline companion makes the variable's
    set not fully staged even though every primary chunk is resident, since fremor
    yaml/run would still need it -- but don't factor into the primary-file date-range gap
    scan, which is about continuity of the mapped variable's own time series."""
    if not files:
        return {'status': 'missing', 'unstaged_files': [], 'gaps': []}

    residency_files = list(files) + [f for f in companion_files if f not in files]

    offline = dmls_offline_files(residency_files, dmls_bin)
    if offline is not None:
        unstaged = [str(f) for f in residency_files if str(f) in offline]
    else:
        unstaged = [str(f) for f in residency_files if not is_file_staged(f)]

    if not unstaged:
        status = 'staged'
    elif len(unstaged) == len(residency_files):
        status = 'unstaged'
    else:
        status = 'partially_staged'

    return {'status': status, 'unstaged_files': unstaged, 'gaps': date_range_gaps(files)}


def file_is_offline(path: Path, dmls_bin: Optional[str] = None) -> bool:
    """Whether `path` is still offline (archived, not yet staged/retrieved from tape) --
    same best-effort dmls-then-stat-heuristic resolution as the staging check (see
    ``staging_status``), applied to a single file."""
    offline = dmls_offline_files([path], dmls_bin)
    if offline is not None:
        return str(path) in offline
    return not is_file_staged(path)
