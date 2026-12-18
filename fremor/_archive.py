"""
Best-effort helpers for GFDL's tape archive: ``dmls`` residency queries, a stat-based residency
heuristic for when ``dmls`` is unavailable, and batched ``dmget`` recalls. All of them degrade
gracefully off the GFDL systems.
"""

import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Sequence

from .cmor_constants import DMLS_DISK_RESIDENT_STATES

fre_logger = logging.getLogger(__name__)


def find_dmls_bin(dmls_bin: Optional[str] = None) -> Optional[str]:
    """Resolve the dmls binary: explicit path if given, else look it up on PATH."""
    if dmls_bin:
        return dmls_bin
    return shutil.which('dmls')


def parse_dmls_states(stdout: str) -> dict:
    """Parse ``dmls -l`` output into ``{path: state}``, e.g. ``{'/a/b.nc': 'OFL'}`` -- 'OFL'
    (offline, archived only) and 'REG'/'DUL' (disk-resident, with 'DUL' also copied to tape)
    are the relevant states."""
    states = {}
    for line in stdout.splitlines():
        match = re.search(r'\((\w+)\)\s+(\S+)\s*$', line.strip())
        if match:
            states[match.group(2)] = match.group(1).upper()
    return states


def dmls_offline_files(paths: Sequence[Path], dmls_bin: Optional[str] = None) -> Optional[set]:
    """Best-effort, single batched ``dmls -l`` query for which of the given paths are offline
    (not yet staged). Returns None -- meaning "fall back to the stat-based heuristic" -- if dmls
    isn't available, its output can't be parsed, or it didn't return a parseable entry for every
    requested path: a partial response can't be trusted to have inspected every file, and
    treating its silence on a path as "resident" would risk hiding an offline file."""
    binary = find_dmls_bin(dmls_bin)
    if binary is None or not paths:
        return None
    try:
        result = subprocess.run(
            [binary, '-l', *(str(path) for path in paths)],
            capture_output=True, text=True, timeout=60, check=True
        )
    except (subprocess.SubprocessError, OSError):
        return None

    states = parse_dmls_states(result.stdout)
    if any(str(path) not in states for path in paths):
        return None
    return {filename for filename, state in states.items()
            if state not in DMLS_DISK_RESIDENT_STATES}


def dmls_state_for_file(path: Path, dmls_bin: Optional[str] = None) -> Optional[str]:
    """Best-effort single-file ``dmls -l`` query, returning the parsed state code (e.g.
    'REG', 'DUL', 'OFL'), or None if dmls isn't available, the call fails, or its output
    doesn't include a parseable entry for ``path``."""
    binary = find_dmls_bin(dmls_bin)
    if binary is None:
        return None
    try:
        result = subprocess.run(
            [binary, '-l', str(path)],
            capture_output=True, text=True, timeout=10, check=True
        )
    except (subprocess.SubprocessError, OSError):
        return None
    return parse_dmls_states(result.stdout).get(str(path))


def is_file_staged(path: Path) -> bool:
    """Stat-only disk-residency heuristic: an offline archive stub reports fewer allocated
    disk blocks than its logical size implies. Never opens/reads the file's contents."""
    try:
        stat_result = path.stat()
    except OSError:
        return False
    if stat_result.st_size == 0:
        return True
    return stat_result.st_blocks * 512 >= stat_result.st_size


def recall_files(paths: list, dmget_bin: str = 'dmget', what: str = 'files') -> None:
    """Recall files from tape in one ``dmget`` batch before they are read, rather than one at a
    time as each is opened. Best effort: if ``dmget`` is not found (e.g. off the GFDL systems) or
    fails, the files are left to be recalled as they are read. ``what`` describes the files in log
    messages."""
    if not paths:
        return
    binary = shutil.which(dmget_bin)
    if binary is None:
        fre_logger.info('dmget executable %r not found, not recalling %d %s before reading them',
                        dmget_bin, len(paths), what)
        return
    fre_logger.info('recalling %d %s in one dmget batch', len(paths), what)
    try:
        subprocess.run([binary, *paths], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        fre_logger.warning('dmget of the %s failed, they will be recalled as they are read: %s', what, exc)
