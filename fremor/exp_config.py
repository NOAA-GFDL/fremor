"""
Run-time overrides of experiment configuration attributes (gridding, calendar).
"""

import logging
from typing import List, Optional

from .calendars import calendars_are_equivalent, normalize_calendar

fre_logger = logging.getLogger(__name__)


def exp_config_overrides( grid_label: Optional[str] = None,
                          grid: Optional[str] = None,
                          nom_res: Optional[str] = None,
                          calendar_type: Optional[str] = None) -> dict:
    """
    The experiment config attributes a run overrides, e.g. from the cmor yaml's gridding block and
    calendar_type. They are set on CMOR's dataset for each variable, after the exp config is read,
    rather than written into the exp config file, which other runs may be reading at the same time.

    :param grid_label: New value for the 'grid_label' attribute.
    :type grid_label: str, optional
    :param grid: New value for the 'grid' attribute.
    :type grid: str, optional
    :param nom_res: New value for the 'nominal_resolution' attribute.
    :type nom_res: str, optional
    :param calendar_type: New value for the 'calendar' attribute. CF calendar aliases (e.g., 'noleap')
        are normalized to their canonical CF names (e.g., '365_day').
    :type calendar_type: str, optional
    :raises ValueError: If only some of grid_label, grid and nom_res are given.
    :return: The overridden attributes and their values, only those given.
    :rtype: dict
    """
    overrides = {}
    gridding = {'grid_label': grid_label, 'grid': grid, 'nominal_resolution': nom_res}
    if any(value is not None for value in gridding.values()):
        if None in gridding.values():
            fre_logger.error('grid/grid_label/nom_res overriding requested, but one of them is None\n'
                             'bailing...!')
            raise ValueError('grid, grid_label and nom_res must be given together, got '
                             f'grid = {grid}, grid_label = {grid_label}, nom_res = {nom_res}')
        overrides.update(gridding)

    if calendar_type is not None:
        normalized_calendar_type = normalize_calendar(calendar_type)
        if normalized_calendar_type != str(calendar_type).lower():
            fre_logger.info('Normalizing calendar alias %s to %s', calendar_type, normalized_calendar_type)
        overrides['calendar'] = normalized_calendar_type

    return overrides


def warn_overridden_exp_config(exp_config_data: dict, overrides: dict,
                               json_exp_config: Optional[str] = None) -> List[str]:
    """
    Warn about each attribute the experiment config sets that ``overrides`` replaces with a
    different value at runtime, since the output will then not match the config. Equivalent
    calendars, e.g. 'noleap' and '365_day', do not count as different.

    :param exp_config_data: The loaded experiment configuration.
    :type exp_config_data: dict
    :param overrides: Attributes set on CMOR's dataset over the experiment config's, see
        ``exp_config_overrides``.
    :type overrides: dict
    :param json_exp_config: Path to the experiment configuration, for the warning only.
    :type json_exp_config: str, optional
    :return: The names of the attributes overridden with a different value.
    :rtype: list of str
    """
    overridden = []
    for attribute, value in overrides.items():
        if attribute not in exp_config_data:
            continue
        exp_value = exp_config_data[attribute]
        if attribute == 'calendar' and calendars_are_equivalent(exp_value, value):
            continue
        if str(exp_value) == str(value):
            continue
        fre_logger.warning('%s = %r in the exp config %s is overridden by %r at runtime',
                           attribute, exp_value, json_exp_config or '', value)
        overridden.append(attribute)
    return overridden
