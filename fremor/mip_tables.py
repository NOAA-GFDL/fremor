"""
Locating MIP table JSON files. CMIP6 and CMIP7 tables are named ``<ERA>_<table>.json``; CMIP6Plus
tables, from the ``mip-cmor-tables`` repo, use a bare ``MIP_<table>.json`` prefix.
"""

import glob
import json
import logging
from pathlib import Path
from typing import Sequence

from .cmor_constants import EXCLUDED_TABLE_SUFFIXES, MIP_ERA_RESOURCES, MIP_ERA_RESOURCE_FALLBACKS

fre_logger = logging.getLogger(__name__)

_ERA_TABLE_PREFIXES = {'cmip6': 'CMIP6', 'cmip6plus': 'MIP', 'cmip7': 'CMIP7'}


def table_filename_prefix(mip_era: str) -> str:
    """
    MIP table JSON filename prefix for a MIP era: 'MIP' for CMIP6Plus, else the upper-cased era.

    :param mip_era: MIP era, e.g. 'cmip6', 'CMIP6PLUS' or 'cmip7'. Case-insensitive.
    :rtype: str
    """
    return 'MIP' if mip_era.upper() == 'CMIP6PLUS' else mip_era.upper()


def mip_table_path(mip_tables_dir: str, mip_era: str, table_name: str) -> str:
    """Path of a MIP table's JSON file, e.g. ``<mip_tables_dir>/CMIP6_Amon.json``. Not checked."""
    return f'{mip_tables_dir}/{table_filename_prefix(mip_era)}_{table_name}.json'


def mip_table_paths(mip_tables_dir: str, mip_era: str, table_names: Sequence[str]) -> dict:
    """
    Resolve each of the given MIP table names to its MIP table JSON path in ``mip_tables_dir``.

    :raises FileNotFoundError: if a table name has no corresponding MIP table JSON file.
    :return: table_name -> table_path
    :rtype: dict
    """
    table_paths = {}
    for table_name in table_names:
        table_path = mip_table_path(mip_tables_dir, mip_era, table_name)
        if not Path(table_path).is_file():
            raise FileNotFoundError(f'MIP table for {table_name} not found: {table_path}')
        table_paths[table_name] = table_path
    return table_paths


def filter_mip_tables(mip_tables_dir: str, mip_era: str) -> list:
    """
    Glob MIP table JSON files from the given directory, filtering out
    non-variable-entry tables (grids, coordinates, etc.).

    :param mip_tables_dir: Path to directory containing MIP table JSON files.
    :type mip_tables_dir: str
    :param mip_era: MIP era string, e.g. 'cmip6', 'cmip6plus', or 'cmip7'.
    :type mip_era: str
    :return: List of paths to MIP table JSON files.
    :rtype: list[str]
    """
    all_tables = glob.glob(f'{mip_tables_dir}/{table_filename_prefix(mip_era)}_*.json')

    filtered = []
    for table_path in all_tables:
        table_stem = Path(table_path).stem  # e.g. "CMIP7_ocean"
        suffix = table_stem.split('_', maxsplit=1)[1] if '_' in table_stem else ''
        if suffix not in EXCLUDED_TABLE_SUFFIXES:
            filtered.append(table_path)

    fre_logger.ddebug('filtered MIP tables (%d of %d): %s',
                      len(filtered), len(all_tables), filtered)
    return filtered


def infer_mip_era(mip_tables_dir: str) -> str:
    """
    Infer the MIP era from table filename prefixes.

    :raises ValueError: If tables of no era, or of several eras, are found.
    :return: 'cmip6', 'cmip6plus' or 'cmip7'.
    :rtype: str
    """
    table_files = [Path(path).name for path in glob.glob(f'{mip_tables_dir}/*.json')]
    eras = [era for era, prefix in _ERA_TABLE_PREFIXES.items()
            if any(name.startswith(f'{prefix}_') for name in table_files)]
    if len(eras) == 1:
        return eras[0]
    if not eras:
        raise ValueError(
            f'could not infer MIP era from tables in {mip_tables_dir}; expected '
            'CMIP6_*.json, MIP_*.json, or CMIP7_*.json')
    raise ValueError(
        f'could not infer MIP era from tables in {mip_tables_dir}; found tables for '
        f'multiple eras: {", ".join(eras)}')


def resolve_mip_era_table_resource(json_table_config: str,
                                   mip_era: str,
                                   resource: str) -> str:
    """
    Locate an auxiliary CMOR table that belongs with ``json_table_config``.

    CMOR resolves the CV, coordinate and formula-terms tables relative to the directory of
    the MIP table being loaded (``cmor_load_table`` builds ``dirname(<table>)/<name>``), so
    the grids table is looked up the same way here. Where a table repo keeps its auxiliary
    tables in a sibling directory -- CMIP6Plus's ``mip-cmor-tables`` puts them in
    ``Auxillary_files/`` while the variable tables live in ``Tables/`` -- the name carries the
    ``../`` prefix, exactly as it must in the experiment config.

    :param json_table_config: Path to the MIP table CMOR is loading.
    :type json_table_config: str
    :param mip_era: MIP era of the experiment config, e.g. 'CMIP6', 'CMIP6PLUS', 'CMIP7'.
    :type mip_era: str
    :param resource: Which resource to resolve: 'cv', 'coordinate', 'formula_terms' or 'grids'.
    :type resource: str
    :raises ValueError: If mip_era or resource is not recognized.
    :raises FileNotFoundError: If no candidate name exists next to the MIP table.
    :return: Absolute path to the resource.
    :rtype: str
    """
    era = mip_era.upper()
    if era not in MIP_ERA_RESOURCES:
        raise ValueError(f'unrecognized mip_era = {mip_era}. '
                         f'expected one of {sorted(MIP_ERA_RESOURCES)}')
    if resource not in MIP_ERA_RESOURCES[era]:
        raise ValueError(f'unrecognized resource = {resource}. '
                         f'expected one of {sorted(MIP_ERA_RESOURCES[era])}')

    table_dir = Path(json_table_config).parent
    candidates = [MIP_ERA_RESOURCES[era][resource]]
    candidates += [ cand
                    for cand in MIP_ERA_RESOURCE_FALLBACKS.get(era, {}).get(resource, [])
                    if cand not in candidates ]

    tried, unusable = [], []
    for candidate in candidates:
        candidate_path = table_dir / candidate
        tried.append(str(candidate_path))
        if not candidate_path.exists():
            continue
        # cmor.set_table() only accepts a table that declares Header/table_id; without it CMOR
        # fails with the opaque "Invalid table: N , not loaded yet!". mip-cmor-tables ships its
        # grids table with no Header at all, so keep looking when that is what we found.
        if resource == 'grids' and not _table_declares_table_id(candidate_path):
            unusable.append(str(candidate_path))
            fre_logger.warning('%s declares no Header/table_id, so cmor.set_table cannot use it. '
                               'looking for another %s table.', candidate_path, resource)
            continue
        fre_logger.info('resolved %s %s table: %s', era, resource, candidate_path)
        return str(candidate_path.resolve())

    message = (f'could not find a usable {era} {resource} table alongside {json_table_config}.\n'
               '  tried:\n    ' + '\n    '.join(tried) + '\n')
    if unusable:
        message += ('  found but unusable (no Header/table_id):\n    '
                    + '\n    '.join(unusable) + '\n')
    if era == 'CMIP6PLUS' and resource == 'grids':
        message += ('  PCMDI/mip-cmor-tables ships no grids table CMOR can set: its\n'
                    '  Auxillary_files/MIP_grids.json has no Header. Copy CMIP6_grids.json from\n'
                    '  pcmdi/cmip6-cmor-tables next to your MIP tables -- fremor processes\n'
                    '  CMIP6Plus as a CMIP6 case, and its projected-grid axes are the same.\n')
    else:
        message += f'  check that your MIP tables are a complete {era} table set.\n'
    raise FileNotFoundError(message)


def _table_declares_table_id(table_path: Path) -> bool:
    """
    Return True if a CMOR table JSON declares ``Header/table_id``.

    :param table_path: Path to the table JSON.
    :type table_path: Path
    :return: Whether the table can be handed to ``cmor.set_table``.
    :rtype: bool
    """
    try:
        with open(table_path, 'r', encoding='utf-8') as table_file:
            return bool(json.load(table_file).get('Header', {}).get('table_id'))
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not read %s (%s)', table_path, exc)
        return False
