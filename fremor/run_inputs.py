"""
Resolving what a ``cmor_run_subtool`` call is to CMORize: checking its inputs, loading the experiment
config, MIP table and variable list, selecting the variables (and CMIP7 brands) to run, ordering a
mapped ``ps`` first, and listing the input files' date ranges.
"""

import glob
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Collection, Dict, List, Optional

from ._io import get_json_file_data
from .brands import cmip7_brand_entry, split_cmip7_name
from .cmor_constants import STATIC_ISO_DATETIME
from .cmor_reduce import parse_varlist_value
from .pp_layout import get_iso_datetime_ranges, is_static_file
from .ps_companion import table_declares_ps

fre_logger = logging.getLogger(__name__)


def brand_selector(name: str, bare_names: Collection[str],
                   known_brands: set[str]) -> tuple[str, Optional[str]]:
    """Recognize a user-supplied brand without truncating bare names that contain underscores."""
    variable, brand = split_cmip7_name(name)
    if brand is not None and ('-' in brand or
                              (name.lower() not in bare_names and brand in known_brands)):
        return variable, brand
    return name, None


@dataclass
class VarList:
    """The user's variable list: MIP target per modeler variable, and any reductions and brands it selects."""
    path: Optional[str]
    targets: Dict[str, str]
    reduce: Dict[str, str]
    brands: Dict[str, str]


def check_required_inputs(indir: Optional[str], json_table_config: Optional[str],
                          json_exp_config: Optional[str], outdir: Optional[str]) -> None:
    """
    Check the inputs ``cmor_run_subtool`` cannot do without were given.

    :raises ValueError: If any is None.
    """
    if None in [indir, json_table_config, json_exp_config, outdir]:
        raise ValueError('the following input arguments are required:\n'
                         '[indir, json_table_config, json_exp_config, outdir] = \n'
                        f'[{indir}, {json_table_config}, {json_exp_config}, {outdir}]')


def check_var_selection(json_var_list: Optional[str], opt_var_name: Optional[str],
                        brand: Optional[str]) -> None:
    """
    Check there is a variable list or a variable name, and that a brand comes with a variable name.

    :raises ValueError: If not.
    """
    if json_var_list is None and not opt_var_name:
        raise ValueError('json_var_list is required unless opt_var_name is provided')
    if brand is not None and not opt_var_name:
        raise ValueError('a brand override requires opt_var_name')


def resolved_path(path: Optional[str]) -> Optional[str]:
    """
    :return: ``path`` with ``~`` expanded, made absolute, or None if None.
    :rtype: str or None
    """
    return None if path is None else str(Path(path).expanduser().resolve())


def load_exp_mip_era(json_exp_config: str, brand: Optional[str]) -> tuple[str, str]:
    """
    Find the experiment config and read its mip_era, checking fremor supports it.

    :param json_exp_config: Path to experiment configuration JSON file.
    :type json_exp_config: str
    :param brand: Explicit CMIP7 brand, if any; only supported for CMIP7.
    :type brand: str, optional
    :raises FileNotFoundError: If the experiment config does not exist.
    :raises KeyError: If it has no mip_era.
    :raises ValueError: If the mip_era is not supported, or a brand is given outside CMIP7.
    :return: The experiment config's absolute path, and its mip_era, upper-cased.
    :rtype: tuple
    """
    # CHECK existence of the exp-specific metadata file
    if Path(json_exp_config).exists():
        json_exp_config = str(Path(json_exp_config).resolve())
    else:
        raise FileNotFoundError('ERROR: json_exp_config file cannot be opened.\n'
                               f'json_exp_config = {json_exp_config}')

    # CHECK mip_era entry of exp config exists, needed ?
    try:
        exp_cfg_mip_era = get_json_file_data(json_exp_config)['mip_era'].upper()
    except KeyError as exc:
        raise KeyError('no mip_era entry in experimental metadata configuration, the file is noncompliant!') from exc

    fre_logger.debug('exp_cfg_mip_era = %s', exp_cfg_mip_era)
    if brand is not None and exp_cfg_mip_era != 'CMIP7':
        raise ValueError('a brand override is only supported for CMIP7')
    if exp_cfg_mip_era not in ['CMIP6', 'CMIP6PLUS', 'CMIP7']:
        raise ValueError('cmor_mixer only supports CMIP6, CMIP6 Plus, and CMIP7 cases')

    if exp_cfg_mip_era == 'CMIP7':
        fre_logger.warning('CMIP7 config detected, will be expecting and enforcing variable brands.')

    if exp_cfg_mip_era == 'CMIP6PLUS':
        fre_logger.warning('CMIP6Plus config detected, will use mip-cmor-tables fork at github.com/ilaflott')
    return json_exp_config, exp_cfg_mip_era


def load_mip_table(json_table_config: str, exp_cfg_mip_era: str) -> tuple[str, dict]:
    """
    Load the MIP table, checking its format matches the experiment's mip_era.

    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param exp_cfg_mip_era: The experiment config's mip_era, upper-cased.
    :type exp_cfg_mip_era: str
    :raises ValueError: If the table is for another mip_era.
    :return: The table's absolute path, and its contents.
    :rtype: tuple
    """
    json_table_config = str(Path(json_table_config).resolve())
    fre_logger.info('loading json_table_config = \n%s', json_table_config)

    mip_var_cfgs = get_json_file_data(json_table_config)
    table_mip_era = mip_var_cfgs.get('Header', {}).get('mip_era')
    table_name_prefix = Path(json_table_config).stem.split('_', maxsplit=1)[0].upper()
    if isinstance(table_mip_era, str):
        table_mip_era = table_mip_era.upper()
    elif table_name_prefix in ['CMIP6', 'CMIP6PLUS', 'CMIP7', 'MIP']:
        # CMIP6Plus tables (PCMDI/mip-cmor-tables) are named MIP_<table>.json, so the bare
        # 'MIP' prefix identifies a CMIP6Plus table set.
        table_mip_era = 'CMIP6PLUS' if table_name_prefix == 'MIP' else table_name_prefix

    if table_mip_era is not None and table_mip_era != exp_cfg_mip_era:
        raise ValueError(
            'mip_era mismatch between experiment config and MIP table.\n'
            f'  experiment mip_era: {exp_cfg_mip_era}\n'
            f'  table format detected in {json_table_config}: {table_mip_era}\n'
            '  supply a MIP table that matches the experiment mip_era.')
    return json_table_config, mip_var_cfgs


def table_variables(mip_var_cfgs: dict, exp_cfg_mip_era: str) -> tuple[Dict[str, None], set]:
    """
    The MIP table's variable names, unbranded for CMIP7, and the brands its CMIP7 names carry.

    :param mip_var_cfgs: The MIP table's contents.
    :type mip_var_cfgs: dict
    :param exp_cfg_mip_era: The experiment config's mip_era, upper-cased.
    :type exp_cfg_mip_era: str
    :return: The variable names as dict keys, in table order, and the set of brands.
    :rtype: tuple
    """
    mip_fullvar_list = mip_var_cfgs['variable_entry'].keys()
    fre_logger.ddebug('the following variables were read from the table: %s', mip_fullvar_list)

    # Make the table's unbranded variable names and known brand suffixes.
    known_brands = set()
    if exp_cfg_mip_era == 'CMIP7':
        fre_logger.warning('cmip7 capabilities in-development now. extracting brands from variables '
                           'within MIP cmor table configs')
        mip_names_and_brands = [split_cmip7_name(var) for var in mip_fullvar_list]
        mip_var_list = dict.fromkeys(name for name, _ in mip_names_and_brands)
        known_brands = {suffix for _, suffix in mip_names_and_brands if suffix is not None}
    else:
        mip_var_list = dict.fromkeys(mip_fullvar_list)

    fre_logger.ddebug('list of table variables we will process = \n %s', mip_var_list)
    if known_brands:
        fre_logger.ddebug('the following brands were extracted from the variables: %s', known_brands)
    return mip_var_list, known_brands


def load_var_list(json_var_list: Optional[str], table_names: Collection[str],
                  known_brands: set) -> VarList:
    """
    Load the user's variable list. Each value names the MIP target, with or without a brand, and
    may include a reduction.

    :param json_var_list: Path to the variable list JSON file, or None for an empty list.
    :type json_var_list: str, optional
    :param table_names: The MIP table's variable names, lower-cased.
    :type table_names: collection of str
    :param known_brands: The brands the MIP table's variable names carry.
    :type known_brands: set
    :raises ValueError: If an entry is invalid.
    :return: The variable list.
    :rtype: VarList
    """
    # open USER input variable list, no brands required regardless of CMIP6/7
    # these are largely for targeting GFDL's input files and reading them
    if json_var_list is None:
        raw_var_list = {}
        fre_logger.debug('no json_var_list provided; using opt_var_name as the variable mapping')
    else:
        json_var_list = str(Path(json_var_list).resolve())
        fre_logger.debug('loading json_var_list = \n%s', json_var_list)
        raw_var_list = get_json_file_data(json_var_list)
        fre_logger.debug('var_list is = \n %s', raw_var_list)

    var_list = VarList(json_var_list, {}, {}, {})
    for local_var, value in raw_var_list.items():
        try:
            name, reduce = parse_varlist_value(value)
        except ValueError as exc:
            raise ValueError(f'invalid entry for {local_var} in {json_var_list}: {exc}') from exc
        var_list.targets[local_var], suffix = brand_selector(name, table_names, known_brands)
        if suffix is not None:
            var_list.brands[local_var] = suffix
        if reduce is not None:
            var_list.reduce[local_var] = reduce
    return var_list


def select_opt_var(opt_var_name: str, brand: Optional[str], var_list: VarList,
                   mip_var_by_lower: Dict[str, str], known_brands: set) -> tuple[Dict[str, str], Dict[str, str]]:
    """
    Select the one variable ``opt_var_name`` names, from the variable list if there is one.

    :param opt_var_name: The modeler variable name, optionally with a CMIP7 ``_brand`` suffix.
    :type opt_var_name: str
    :param brand: Explicit CMIP7 brand, if any.
    :type brand: str, optional
    :param var_list: The user's variable list, see ``load_var_list``.
    :type var_list: VarList
    :param mip_var_by_lower: The MIP table's variable names, by their lower-cased names.
    :type mip_var_by_lower: dict
    :param known_brands: The brands the MIP table's variable names carry.
    :type known_brands: set
    :raises ValueError: If the variable is not in the list or table, or is given conflicting brands.
    :return: The variable to run, ``{local_var: target_var}``, and its brand, ``{local_var: brand}`` if any.
    :rtype: tuple
    """
    var_brands = {}
    bare_names = ({local.lower() for local in var_list.targets} if var_list.path is not None
                  else mip_var_by_lower.keys())
    opt_var_name, inline_brand = brand_selector(opt_var_name, bare_names, known_brands)
    if var_list.path is not None:
        local_matches = [local_var for local_var in var_list.targets
                         if local_var.lower() == opt_var_name.lower()]
        if not local_matches:
            raise ValueError(f'opt_var_name {opt_var_name!r} is not in the provided variable list')
        if len(local_matches) > 1:
            raise ValueError(f'opt_var_name {opt_var_name!r} matches multiple variable-list entries')
        local_var = local_matches[0]
        mapped_target = var_list.targets[local_var]
    else:
        local_var = opt_var_name
        mapped_target = opt_var_name

    selected_brands = {choice for choice in (brand, inline_brand, var_list.brands.get(local_var))
                       if choice is not None}
    if len(selected_brands) > 1:
        raise ValueError(f'conflicting CMIP7 brands for {local_var!r}: {", ".join(sorted(selected_brands))}')
    if selected_brands:
        var_brands[local_var] = selected_brands.pop()
    target_var = mip_var_by_lower.get(mapped_target.lower())
    if target_var is None and local_var not in var_brands:
        raise ValueError(f'opt_var_name {opt_var_name!r} maps to {mapped_target!r}, '
                         'which is not contained in the target MIP table')
    return {local_var: target_var or mapped_target}, var_brands


def select_listed_vars(var_list: VarList,
                       mip_var_list: Collection[str]) -> tuple[Dict[str, str], Dict[str, str]]:
    """
    Select the variable list's variables whose MIP targets are in the table, or which select a brand.

    :param var_list: The user's variable list, see ``load_var_list``.
    :type var_list: VarList
    :param mip_var_list: The MIP table's variable names, unbranded for CMIP7.
    :type mip_var_list: collection of str
    :return: The variables to run, ``{local_var: target_var}``, and their brands, ``{local_var: brand}``.
    :rtype: tuple
    """
    vars_to_run, var_brands = {}, {}
    for local_var, target_var in var_list.targets.items():
        if local_var in var_list.brands:
            var_brands[local_var] = var_list.brands[local_var]
        elif target_var not in mip_var_list:
            fre_logger.warning('skipping local_var = %s /\n'
                               'target_var = %s\n'
                               'target_var not found in CMOR variable group', local_var, target_var)
            continue

        vars_to_run[local_var] = target_var
    return vars_to_run, var_brands


def check_vars_to_run(vars_to_run: Dict[str, str], var_brands: Dict[str, str], var_reduce: Dict[str, str], *,
                      mip_var_cfgs: dict, exp_cfg_mip_era: str, json_table_config: str) -> None:
    """
    Check the selected variables' brands are in the MIP table, and there is a variable to run.

    :param vars_to_run: The variables to run, ``{local_var: target_var}``.
    :type vars_to_run: dict
    :param var_brands: Their selected brands, ``{local_var: brand}``.
    :type var_brands: dict
    :param var_reduce: Their reduce methods, ``{local_var: reduce}``, logged.
    :type var_reduce: dict
    :param mip_var_cfgs: The MIP table's contents.
    :type mip_var_cfgs: dict
    :param exp_cfg_mip_era: The experiment config's mip_era, upper-cased.
    :type exp_cfg_mip_era: str
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :raises ValueError: If brands are selected outside CMIP7, or there is no variable to run.
    """
    if var_brands and exp_cfg_mip_era != 'CMIP7':
        raise ValueError('a brand override is only supported for CMIP7')
    for local_var, selected_brand in var_brands.items():
        cmip7_brand_entry(mip_var_cfgs, vars_to_run[local_var], selected_brand)
    for target_var in vars_to_run.values():
        fre_logger.info('%s found in %s', target_var, Path(json_table_config).name)

    if var_reduce:
        fre_logger.info('reduce methods: %s', var_reduce)
    fre_logger.info('vars_to_run = %s', vars_to_run)

    # CHECK that there's at least one variable to run after comparing use inputs vars to MIP config input vars
    if len(vars_to_run) < 1:
        raise ValueError('runnable variable list is of length 0 '
                         'this means no variables in input variable list are in '
                         'the mip table configuration, so there\'s nothing to process!')


def resolve_static_input(indir: str, start: Optional[str], stop: Optional[str]) -> tuple[Optional[str], str]:
    """
    Recognize a FRE static file given instead of a directory: all variables are then read from it,
    and are time-invariant.

    :param indir: The input directory, or a FRE static file.
    :type indir: str
    :param start: Start year, which does not apply to a static file.
    :type start: str, optional
    :param stop: Stop year, which does not apply to a static file.
    :type stop: str, optional
    :raises ValueError: If ``indir`` is a file but not a FRE static file.
    :return: The static file's absolute path or None, and the input directory.
    :rtype: tuple
    """
    if not Path(indir).is_file():
        return None, indir
    if not is_static_file(indir):
        raise ValueError(f'indir must be a directory, or a FRE static file named '
                         f'<component>.static.nc, got the file {indir}')
    static_file = str(Path(indir).resolve())
    indir = str(Path(static_file).parent)
    fre_logger.info('indir is the static file %s, CMORizing its time-invariant variables', static_file)
    if start is not None or stop is not None:
        fre_logger.info('start = %s / stop = %s do not apply to static file %s, ignoring',
                        start, stop, static_file)
    return static_file, indir


def ps_first(vars_to_run: Dict[str, str], var_list: VarList, mip_var_cfgs: dict,
             ps_source: Optional[Dict[str, str]], indir: str) -> tuple[Dict[str, str], Optional[Dict[str, str]]]:
    """
    If the MIP table declares ps, run a mapped ps variable first and use it as the surface-pressure
    companion of the table's hybrid-sigma variables. The user is responsible for the mapping.

    :param vars_to_run: The variables to run, ``{local_var: target_var}``.
    :type vars_to_run: dict
    :param var_list: The user's variable list, see ``load_var_list``.
    :type var_list: VarList
    :param mip_var_cfgs: The MIP table's contents.
    :type mip_var_cfgs: dict
    :param ps_source: The surface-pressure companion's location, if already given.
    :type ps_source: dict, optional
    :param indir: The input directory.
    :type indir: str
    :return: The variables to run, ps first, and the surface-pressure companion's location.
    :rtype: tuple
    """
    if not table_declares_ps(mip_var_cfgs):
        return vars_to_run, ps_source
    mip_fullvar_list = mip_var_cfgs['variable_entry'].keys()
    ps_local_vars = [
        local_var for local_var, target in var_list.targets.items()
        if target == 'ps' and (local_var not in var_list.brands or
                               f'ps_{var_list.brands[local_var]}' in mip_fullvar_list)
    ]
    if ps_source is None and ps_local_vars:
        if len(ps_local_vars) > 1:
            fre_logger.warning('multiple local variables map to ps: %s, using %s',
                               ps_local_vars, ps_local_vars[0])
        ps_source = {'indir': str(indir), 'local_var': ps_local_vars[0]}
    return dict(sorted(vars_to_run.items(), key=lambda item: item[1] != 'ps')), ps_source


def input_file_set(indir: str, static_file: Optional[str], start: Optional[str],
                   stop: Optional[str]) -> tuple[str, List[str]]:
    """
    Name the set of input files, i.e. their post-processing component, and list their date ranges.

    :param indir: The input directory.
    :type indir: str
    :param static_file: A FRE static file to read from instead, see ``resolve_static_input``.
    :type static_file: str, optional
    :param start: Start year (YYYY) for files to process.
    :type start: str, optional
    :param stop: Stop year (YYYY) for files to process.
    :type stop: str, optional
    :raises ValueError: If ``indir`` has no NetCDF files.
    :return: The set's name, and its files' ISO datetime ranges (``[STATIC_ISO_DATETIME]`` for a static file).
    :rtype: tuple
    """
    if static_file is not None:
        # name_of_set == component label
        name_of_set = Path(static_file).name.split('.')[0]
        iso_datetime_range_arr = [STATIC_ISO_DATETIME]
    else:
        # make list of target files within targeted indir here
        # examine input directory to obtain a list of input file targets
        fre_logger.info('indir = %s', indir)
        indir_filenames = glob.glob(f'{indir}/*.nc')
        indir_filenames.sort()
        if len(indir_filenames) == 0:
            raise ValueError(f'no files in input target directory = indir = \n{indir}')
        fre_logger.debug('found %s filenames', len(indir_filenames))

        # name_of_set == component label
        name_of_set = Path(indir_filenames[0]).name.split('.')[0]

        # make list of iso-datetimes here
        iso_datetime_range_arr = []
        get_iso_datetime_ranges(indir_filenames, iso_datetime_range_arr, start, stop)
        fre_logger.info('\nfound iso datetimes = %s', iso_datetime_range_arr)
    fre_logger.info('setting name_of_set = %s', name_of_set)
    return name_of_set, iso_datetime_range_arr
