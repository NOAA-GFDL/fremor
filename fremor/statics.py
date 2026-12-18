"""
Locating ocean statics files: next to a FRE pp file, or in the GFDL gold datasets archive.
"""

import glob
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from .cmor_constants import ARCHIVE_GOLD_DATA_DIR, CMIP7_GOLD_OCEAN_FILE_STUB

fre_logger = logging.getLogger(__name__)


def find_gold_ocean_statics_file(put_copy_here: Optional[str] = None,
                                gold_file: Optional[str] = None) -> Optional[str]:
    """
    Stage the selected tripolar ocean statics file in a user-writable directory.

    :param put_copy_here: Directory root under which a mirror of the archive
        sub-path will be created and the file copied into. Custom sources are mirrored
        by absolute path beneath ``custom/`` to distinguish files with identical names.
    :type put_copy_here: str or None
    :param gold_file: Selected statics file; defaults to the archived OM5_025 file.
        An unavailable explicit source raises instead of allowing a different grid as fallback.
    :type gold_file: str or None
    :return: Absolute path to the staged file, or None when the default source is absent
        or no staging directory was supplied.
    :rtype: str or None

    :raises OSError: If an explicit source is unavailable or staging fails.
    """
    source = Path(gold_file if gold_file is not None else
                  f'{ARCHIVE_GOLD_DATA_DIR}/{CMIP7_GOLD_OCEAN_FILE_STUB}').expanduser().resolve()
    if not source.is_file():
        if gold_file is not None:
            raise FileNotFoundError(f'selected tripolar ocean statics file is not a file: {source}')
        fre_logger.warning('gold archive file does not exist: %s; trying FRE-bronx statics', source)
        return None

    if put_copy_here is None:
        fre_logger.warning('put_copy_here is None, cannot stage gold ocean statics file')
        return None

    subpath = Path(CMIP7_GOLD_OCEAN_FILE_STUB) if gold_file is None else \
        Path('custom') / source.relative_to(source.anchor)
    working_copy = Path(put_copy_here).expanduser().resolve() / subpath
    if working_copy.is_dir():
        raise IsADirectoryError(f'ocean statics staging destination is a directory: {working_copy}')
    if working_copy.is_file():
        source_stat, copy_stat = source.stat(), working_copy.stat()
        if (source_stat.st_size, source_stat.st_mtime_ns) == (copy_stat.st_size, copy_stat.st_mtime_ns):
            fre_logger.warning('a previous copy of the ocean statics file exists, not re-copying!')
            return str(working_copy)

    working_copy.parent.mkdir(parents=True, exist_ok=True)
    fre_logger.info('staging tripolar ocean statics from %s to %s', source, working_copy)
    # Publish only a complete copy so a failed transfer cannot become a reusable cache entry.
    with tempfile.NamedTemporaryFile(dir=working_copy.parent, delete=False) as handle:
        temporary_copy = Path(handle.name)
    try:
        shutil.copy2(source, temporary_copy)
        temporary_copy.replace(working_copy)
    finally:
        temporary_copy.unlink(missing_ok=True)
    return str(working_copy)


# note, the awkward spacing of the docstring below is for the way sphinx renders reStructuredText, do not change!
def find_statics_file( bronx_file_path: str) -> Optional[str]:
    """
    Attempt to find the corresponding statics file given the path to a FRE-bronx output file. The code assumes
    the output file is in a FRE-bronx directory structure when trying to access the statics file. The structure is
    mocked in this package within the `fre/tests/test_files/ascii_files/mock_archive` directory structure. `cd`'ing
    there and using the command `tree` will reveal the mocked directory structure, something like:


    <STEM>/<EXP_NAME>/<PLATFORM>-<TARGET>/

    └── pp

        ├── component

            ├── realm_frequency.static.nc

            └── ts

                └── frequency

                    └── chunk_size

                        └── component.YYYYMM-YYYYMM.var.nc


    :param bronx_file_path: File path to use as a reference for statics file location.
    :type bronx_file_path: str
    :return: Path to the statics file if found, else None.
    :rtype: str or None

    .. note:: The function searches upward in the directory structure until it finds a 'pp' directory, then globs
              for '*static*.nc' files.
    """
    bronx_file_path_elem = bronx_file_path.split('/')
    num_elem = len(bronx_file_path_elem)
    fre_logger.debug('bronx_file_path_elem = \n%s\n', bronx_file_path_elem)
    while bronx_file_path_elem[num_elem-2] != 'pp':
        bronx_file_path_elem.pop()
        num_elem = num_elem-1
    statics_path = '/'.join(bronx_file_path_elem)
    fre_logger.debug('going to glob the following path for a statics file: \n%s\n', statics_path)
    fre_logger.debug('the call is going to be:')
    fre_logger.debug('\n glob.glob(%s)  \n', statics_path+'/*static*.nc')

    statics_file_glob = glob.glob(statics_path+'/*static*.nc') # update to use component TODO
    fre_logger.debug('the output glob looks like: %s', statics_file_glob)
    if len(statics_file_glob) == 1:
        return statics_file_glob[0]

    fre_logger.warning('no statics file found, returning None')
    return None
