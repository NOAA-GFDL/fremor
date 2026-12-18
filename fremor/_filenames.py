"""
Filename-only date-range parsing for FRE time-series inputs and CMOR outputs, shared by
``fremor yaml``/``run``, ``stage``, ``check`` and ``map``. Nothing here opens a file.

- FRE time-series files are named ``<component>.<start>-<end>.<variable>.nc``,
  e.g. ``atmos.185001-185412.tas.nc``.
- CMOR output files end in ``_<start>-<end>.nc``, e.g. ``tas_Amon_..._gn_185001-185412.nc``.
"""

import re
from pathlib import Path
from typing import Callable, Optional, Union

PathLike = Union[str, Path]


def year_bound(value: Optional[str], name: str) -> Optional[int]:
    """
    Validate and convert an optional four-digit year bound.

    :param value: The year, e.g. '1850' or 1850, or None for no bound.
    :param name: Name of the bound, for the error message.
    :raises ValueError: If value is not a four-digit year.
    :return: The year, or None.
    :rtype: int or None
    """
    if value is None:
        return None
    value_text = str(value)
    if len(value_text) != 4 or not value_text.isdigit():
        raise ValueError(f'{name} must be a four-digit year (YYYY), got {value!r}')
    return int(value_text)


def iso_daterange_years(iso_daterange: str) -> Optional[tuple]:
    """``(first_year, last_year)`` of a ``'YYYY[MM[DD..]]-YYYY[MM[DD..]]'`` range, else None."""
    match = re.fullmatch(r'(\d{4,})-(\d{4,})', iso_daterange)
    if match is None:
        return None
    return int(match.group(1)[:4]), int(match.group(2)[:4])


def fre_ts_date_strings(path: PathLike) -> Optional[tuple]:
    """``(first_date, last_date)`` strings, e.g. ``('185001', '185412')``, of a FRE ts filename, or
    None if it has no parseable date range."""
    parts = Path(path).name.split('.')
    if len(parts) < 4 or '-' not in parts[-3]:
        return None
    first_date, last_date = parts[-3].split('-', maxsplit=1)
    if not (first_date[:4].isdigit() and last_date[:4].isdigit()):
        return None
    return first_date, last_date


def fre_ts_date_range(path: PathLike) -> Optional[tuple]:
    """``(first_year, last_year)`` of a FRE ts filename, or None if it has no parseable date range."""
    dates = fre_ts_date_strings(path)
    if dates is None:
        return None
    return int(dates[0][:4]), int(dates[1][:4])


def cmor_output_date_range(path: PathLike) -> Optional[tuple]:
    """``(first_year, last_year)`` of a CMOR output filename's trailing ``_<start>-<stop>.nc``, or
    None, e.g. for time-invariant (fx) output, which carries no date range."""
    match = re.search(r'_(\d{4,}-\d{4,})\.nc$', Path(path).name)
    if match is None:
        return None
    return iso_daterange_years(match.group(1))


def in_year_range(path: PathLike, start: Optional[int], stop: Optional[int],
                  date_range_fn: Callable[[PathLike], Optional[tuple]] = fre_ts_date_range,
                  strict: bool = False) -> bool:
    """
    Whether a filename's date range falls entirely within ``[start, stop]``. Either bound may be
    None, meaning unbounded on that side.

    :param date_range_fn: Parses ``(first_year, last_year)`` from the path, see
        ``fre_ts_date_range`` and ``cmor_output_date_range``.
    :param strict: Raise for a filename without a parseable date range, rather than treating it
        as in range.
    :raises ValueError: If ``strict`` and the filename has no parseable date range.
    """
    if start is None and stop is None:
        return True
    date_range = date_range_fn(path)
    if date_range is None:
        if strict:
            raise ValueError(f'cannot read a start-end date range from input filename {path}')
        return True
    first_year, last_year = date_range
    return not ((start is not None and first_year < start) or
                (stop is not None and last_year > stop))
