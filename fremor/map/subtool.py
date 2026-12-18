"""
Public entry point for the ``fremor map`` subtool.
"""

import logging
import time
from typing import Optional, Sequence

from .app import MapApp
from .session import MapSession

fre_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------

def cmor_map_subtool(
        yamlfile: str,
        table_patterns: Sequence[str] = (),
        ncinfo_bin: Optional[str] = None,
        dmls_bin: Optional[str] = None
) -> None:
    """
    Launch the interactive ``fremor map`` TUI.

    pp_dir, the MIP tables directory, the MIP era, and each component's variable_list path
    are all derived from ``yamlfile``, a self-contained CMOR YAML file as written by
    ``fremor config``. Mapping edits made in the TUI are staged in memory and only written
    back to the variable_list files referenced there once the user presses 's' to save.

    :param yamlfile: path to a CMOR YAML file produced by ``fremor config``.
    :type yamlfile: str
    :param table_patterns: optional glob-style patterns selecting which MIP tables to load.
        If empty, every MIP table in yamlfile's table_targets is loaded.
    :type table_patterns: Sequence[str]
    :param ncinfo_bin: optional explicit path to the ncinfo binary for richer NetCDF previews.
        If omitted, 'ncinfo' is looked up on PATH; if not found, previews fall back to netCDF4.
    :type ncinfo_bin: str or None
    :param dmls_bin: optional explicit path to the dmls binary, used to check whether a
        selected pp file has actually been retrieved from tape ('REG'/'DUL') before previewing
        it. If omitted, 'dmls' is looked up on PATH; if not found either, falls back to a
        stat-only residency heuristic.
    :type dmls_bin: str or None
    :raises FileNotFoundError: if yamlfile, its pp_dir, or its table_dir do not exist, or a
        table_target's MIP table JSON file is missing.
    :raises ValueError: if yamlfile has no table_targets, or none of the given table_patterns
        match any table_target.
    :return: None
    :rtype: None
    """
    started_at = time.monotonic()
    fre_logger.info('loading configuration and variable lists...')
    session = MapSession(yamlfile, table_patterns, ncinfo_bin, dmls_bin)
    fre_logger.debug(
        'loaded %s MIP table(s) in %.1fs; starting interface...',
        len(session.table_names), time.monotonic() - started_at,
    )
    MapApp(session).run()
