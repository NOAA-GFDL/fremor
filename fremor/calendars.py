"""
CF calendar names: alias normalization, equivalence, and reading a dataset's time calendar.
"""

import logging
from typing import Optional

fre_logger = logging.getLogger(__name__)


# CF calendar aliases mapped to their canonical equivalents
CF_CALENDAR_ALIASES = {
    'noleap': '365_day',
    'all_leap': '366_day',
    'standard': 'gregorian',
}


def normalize_calendar(calendar: Optional[str]) -> Optional[str]:
    """
    Normalize a calendar string to its canonical CF name, resolving common aliases.

    :param calendar: Calendar string (e.g., 'noleap', '365_day', 'standard').
    :type calendar: str, optional
    :return: Canonical calendar string or None if input is None.
    :rtype: str or None
    """
    if calendar is None:
        return None
    calendar_lc = str(calendar).lower()
    return CF_CALENDAR_ALIASES.get(calendar_lc, calendar_lc)


def calendars_are_equivalent(cal1: Optional[str], cal2: Optional[str]) -> bool:
    """
    Return True if two CF calendar names refer to the same calendar, accounting for aliases.

    :param cal1: First CF calendar name (case-insensitive).
    :type cal1: str, optional
    :param cal2: Second CF calendar name (case-insensitive).
    :type cal2: str, optional
    :return: True if both names refer to the same calendar, False otherwise.
    :rtype: bool
    """
    return normalize_calendar(cal1) == normalize_calendar(cal2)


def get_time_calendar_ds(ds = None):
    """Return the normalized calendar attached to a dataset's time coordinate."""
    try:
        return get_time_calendar_value(ds['time'])
    except KeyError as exc:
        fre_logger.error('netCDF4 input dataset does not have a time axis')
        raise KeyError from exc


def get_time_calendar_value(time_var) -> Optional[str]:
    """
    Read a time variable's calendar/calendar_type attribute and normalize aliases.

    :param time_var: netCDF-like time variable with optional calendar attributes.
    :type time_var: Any
    :return: Normalized calendar string or None if not present.
    :rtype: str or None
    """
    calendar_val = None
    try:
        calendar_val = str(time_var.calendar).lower()
    except AttributeError:
        fre_logger.debug('could not find calendar attribute on time axis. moving on.')

    if calendar_val is None:
        try:
            calendar_val = str(time_var.calendar_type).lower()
        except AttributeError:
            fre_logger.debug('could not find calendar_type attribute on time axis. moving on.')

    return normalize_calendar(calendar_val)
