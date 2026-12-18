"""
``fremor yaml``: YAML-Driven CMORization Workhorse
==================================================

This module powers the ``fremor yaml`` command, steering the CMORization workflow by parsing a
self-contained CMOR YAML file, resolving required metadata and paths, and orchestrating calls to
``cmor_run_subtool`` for each target variable/component.

A table target with ``freq: 'static'`` reads its components' (``data_series_type: 'static'``)
time-invariant variables from their FRE static files, ``<pp_dir>/<component>/<component>.static.nc``,
rather than from time series.

Functions
---------
- ``cmor_yaml_subtool(...)``

.. note:: "yamler" is a portmanteau of "yaml" and "reader".
"""

from pathlib import Path
import pprint
import logging
import os
import shlex
from typing import Optional

import yaml

from .cmor_constants import STATIC_FREQ
from .cmor_mixer import cmor_run_subtool
from .cmor_reduce import varlist_target
from .cmor_helpers import ( check_path_existence, component_input_path, is_static_component,
                            get_bronx_freq_from_mip_table, get_json_file_data,
                            table_declares_ps, resolve_named_ps_source, cmip7_brands )

fre_logger = logging.getLogger(__name__)


def _component_indir(pp_dir: str, freq: str, targ_comp_config: dict) -> str:
    """Input directory holding one target component's time series for a table target, or the
    component's static file for a static component."""
    return component_input_path(pp_dir, freq, targ_comp_config)


def _check_static_consistency(table_name: str, freq: Optional[str],
                             table_components_list: list) -> None:
    """A static table target (``freq: 'static'``) must only hold static components, and a
    time-series one only time-series components -- a cmor yaml holds each in its own table targets.

    :raises ValueError: If the table target mixes them.
    """
    static_table = freq == STATIC_FREQ
    mismatched = [comp['component_name'] for comp in table_components_list
                  if is_static_component(comp) !=
                  ((comp.get('freq') or freq) == STATIC_FREQ)]
    if mismatched:
        raise ValueError(
            f'table target {table_name} has freq {freq!r} but its target components {mismatched} '
            f"{'are not' if static_table else 'are'} data_series_type '{STATIC_FREQ}'.\n"
            f"  static components belong in a table target with freq '{STATIC_FREQ}' "
            f"(see fremor config --freq {STATIC_FREQ}), time-series ones in another.")


def _find_table_ps_source(json_mip_table_config: str, table_components_list: list,
                          pp_dir: str, freq: str) -> tuple:
    """
    Look through a table target's component variable lists for a local variable mapped to the
    table's ps. The user is responsible for that mapping being correct.

    :return: ``(ps_source, ps_component_name)``, where ps_source is ``{'indir': ..., 'local_var': ...}``,
             or ``(None, None)`` if the table has no ps entry or no component maps one.
    :rtype: tuple
    """
    try:
        mip_var_cfgs = get_json_file_data(json_mip_table_config)
    except (OSError, ValueError):
        # an unreadable table is reported when the table's components run, not here
        fre_logger.warning('could not read %s while looking for a ps entry, skipping', json_mip_table_config)
        return None, None
    if not table_declares_ps(mip_var_cfgs):
        return None, None

    ps_targets = {'ps', *(f'ps_{brand}' for brand in cmip7_brands(mip_var_cfgs, 'ps'))}
    ps_mappings = []
    for targ_comp_config in table_components_list:
        try:
            var_list = get_json_file_data(os.path.expandvars(targ_comp_config['variable_list']))
        except (OSError, ValueError):
            # an unreadable variable list is reported when its component runs, not here
            fre_logger.warning('could not read %s while looking for a ps mapping, skipping it',
                               targ_comp_config['variable_list'])
            continue
        for local_var, value in var_list.items():
            if varlist_target(value) in ps_targets:
                ps_mappings.append((targ_comp_config, local_var))

    if not ps_mappings:
        return None, None
    if len(ps_mappings) > 1:
        fre_logger.warning('multiple ps mappings found for %s: %s, using the first',
                           json_mip_table_config,
                           [(comp['component_name'], local_var) for comp, local_var in ps_mappings])

    ps_comp_config, ps_local_var = ps_mappings[0]
    ps_source = {'indir': _component_indir(pp_dir, freq, ps_comp_config), 'local_var': ps_local_var}
    return ps_source, ps_comp_config['component_name']


def cmor_yaml_subtool( yamlfile: str = None,
                       opt_var_name: Optional[str] = None,
                       run_strict_mode: bool = False,
                       run_one_mode: bool = False,
                       dry_run_mode: bool = False,
                       start: Optional[str] = None,
                       stop: Optional[str] = None,
                       calendar_type: Optional[str] = None,
                       print_cli_call: bool = True,
                       skip_existing: bool = False):
    """
    Main driver for CMORization using self-contained CMOR YAML configuration files.
    This routine parses the CMOR YAML, resolves and checks all required
    paths and metadata, and orchestrates calls to cmor_run_subtool for each table/component/variable
    defined in the configuration.

    :param yamlfile: Path to a self-contained CMOR YAML file.
    :type yamlfile: str
    :param opt_var_name: If specified, process only files matching this variable name.
    :type opt_var_name: str, optional
    :param run_strict_mode: If True, exit on an exception being raised from a fremor run (cmor_run_subtool) call.
    :type run_strict_mode: bool
    :param run_one_mode: If True, process only one file and exit.
    :type run_one_mode: bool
    :param dry_run_mode: If True, print configuration and actions without executing cmor_run_subtool.
    :type dry_run_mode: bool
    :param start: Four-digit year (YYYY) indicating start of date range to process.
    :type start: str, optional
    :param stop: Four-digit year (YYYY) indicating end of date range to process.
    :type stop: str, optional
    :param calendar_type: CF-compliant calendar type.
    :type calendar_type: str, optional
    :param print_cli_call: When True and dry_run_mode is enabled, print
        the equivalent ``fremor run`` CLI invocation; when False, print
        the Python ``cmor_run_subtool(...)`` call instead.
    :type print_cli_call: bool
    :param skip_existing: If True, skip input files whose CMOR output already exists under the
        table/component output directory, and only CMORize the missing ones.
    :type skip_existing: bool
    :raises FileNotFoundError: If required paths do not exist.
    :raises OSError: If output directories cannot be created.
    :raises ValueError: If required configuration is missing or inconsistent.
    :return: None
    :rtype: None

    .. note:: Reads CMOR YAML and JSON configuration.
    .. note:: Performs path, frequency, and gridding checks.
    .. note:: Delegates actual CMORization to cmor_run_subtool, except in dry-run mode.
    .. note:: All actions and key decisions are logged.
    """
    check_path_existence(yamlfile)

    # ---------------------------------------------------
    # parsing the target cmor yaml ----------------------
    # ---------------------------------------------------
    with open(yamlfile, 'r', encoding='utf-8') as handle:
        yaml_doc = yaml.safe_load(handle)

    if not isinstance(yaml_doc, dict) or 'cmor' not in yaml_doc:
        raise ValueError(
            f"Invalid CMOR YAML file '{yamlfile}': expected a top-level mapping "
            "containing a 'cmor' section."
        )

    cmor_yaml_dict = yaml_doc['cmor']
    fre_logger.ddebug('yaml loading produced the following dictionary of cmor-settings from yaml: \n%s',
                      pprint.pformat(cmor_yaml_dict) )

    mip_era = cmor_yaml_dict['mip_era'].upper()
    fre_logger.info('mip_era = %s', mip_era)

    # ---------------------------------------------------
    # between-logic to form args ----------------------
    # ---------------------------------------------------

    # target input pp directory
    pp_dir = os.path.expandvars(
        cmor_yaml_dict['directories']['pp_dir'] )
    fre_logger.info('pp_dir = %s', pp_dir)
    check_path_existence(pp_dir)

    # directory holding mip table config inputs
    cmip_cmor_table_dir = os.path.expandvars(
        cmor_yaml_dict['directories']['table_dir'] )
    fre_logger.info('cmip_cmor_table_dir = %s', cmip_cmor_table_dir)
    check_path_existence(cmip_cmor_table_dir)

    # final directory housing whole CMOR dir structure at the end of it all
    cmorized_outdir = os.path.expandvars(
        cmor_yaml_dict['directories']['outdir'] )
    fre_logger.info('cmorized_outdir = %s', cmorized_outdir)
    if not Path(cmorized_outdir).exists():
        try:
            fre_logger.info('cmorized_outdir does not exist.')
            fre_logger.info('attempt to create it...')
            Path(cmorized_outdir).mkdir(exist_ok=False, parents=True)
        except Exception as exc:
            raise OSError(
                f'could not create cmorized_outdir = {cmorized_outdir} for some reason!') from exc

    # path to input user/experiment configuration, expected by CMOR
    json_exp_config = os.path.expandvars(
        cmor_yaml_dict['exp_json'] )
    fre_logger.info('json_exp_config = %s', json_exp_config)
    check_path_existence(json_exp_config)

    tripolar_ocean = cmor_yaml_dict.get('tripolar_ocean', {})
    if not isinstance(tripolar_ocean, dict) or set(tripolar_ocean) - {'statics_file', 'staging_dir'}:
        raise ValueError('tripolar_ocean must be a mapping with optional statics_file and staging_dir paths')
    for key, value in tripolar_ocean.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'tripolar_ocean.{key} must be a non-empty path string')
    ocean_statics_file = os.path.expandvars(tripolar_ocean['statics_file']) \
        if 'statics_file' in tripolar_ocean else None
    ocean_statics_dir = os.path.expandvars(tripolar_ocean['staging_dir']) \
        if 'staging_dir' in tripolar_ocean else None

    # check start/stop years range to target desired input files
    if start is None:
        try:
            yaml_start = cmor_yaml_dict['start']
            start = yaml_start
        except KeyError:
            fre_logger.warning(
                'no start year for fremor given anywhere, will start with earliest datetime found in filenames!')

    if stop is None:
        try:
            yaml_stop = cmor_yaml_dict['stop']
            stop = yaml_stop
        except KeyError:
            fre_logger.warning(
                'no stop year for fremor given anywhere, will end with latest datetime found in filenames!')
    if calendar_type is None:
        try:
            yaml_calendar_type = cmor_yaml_dict['calendar_type']
            calendar_type = yaml_calendar_type
        except KeyError:
            fre_logger.warning(
                'no calendar_type for fremor given anywhere, will use what is in %s', json_exp_config)

    # ---------------------------------------------------
    # showtime ------------------------------------------
    # ---------------------------------------------------
    for cmor_yaml_table_target in cmor_yaml_dict['table_targets']:
        table_name = cmor_yaml_table_target['table_name']
        fre_logger.info('table_name = %s', table_name)

        if cmor_yaml_table_target.get('disabled'):
            fre_logger.info('table_target %s is disabled, skipping', table_name)
            continue

        if mip_era != 'CMIP6PLUS':
            json_mip_table_config = f'{cmip_cmor_table_dir}/{mip_era}_{table_name}.json'
        else:
            json_mip_table_config = f'{cmip_cmor_table_dir}/MIP_{table_name}.json'
        fre_logger.info('json_mip_table_config = %s', json_mip_table_config)
        check_path_existence(json_mip_table_config)

        # frequency of data ---- the FRE frequency directory the table's time series are read from. a table of
        #                        time-invariant variables (e.g. Ofx, whose MIP frequency is 'fx') instead has
        #                        freq 'static', read from each component's static file.

        # check frequency info from user
        freq = cmor_yaml_table_target.get('freq')

        table_components_list = cmor_yaml_table_target['target_components']

        # A table target may store frequencies on components when its Bronx inputs use
        # different frequency directories.
        time_series_components = [
            comp for comp in table_components_list if not is_static_component(comp)
        ]
        component_freqs = [comp.get('freq') for comp in time_series_components]
        all_component_freqs_set = bool(time_series_components) and \
            all(component_freq is not None for component_freq in component_freqs)

        # A table target of only static components needs no frequency directory.
        if freq is None and table_components_list and not time_series_components:
            freq = STATIC_FREQ

        # A uniform component frequency can still be resolved as the table default.
        if freq is None and all_component_freqs_set and len(set(component_freqs)) == 1:
            freq = component_freqs[0]

        # If no component supplies its own frequency, behavior depends on the MIP era.
        if freq is None and not all_component_freqs_set:
            if mip_era == 'CMIP7':
                # CMIP7 tables do not carry frequency — the user must always specify it
                raise ValueError(
                    f'freq is required for CMIP7 but was not specified for table target {table_name}.\n'
                    f'  CMIP7 MIP tables do not contain frequency metadata.\n'
                    f'  please set freq explicitly (e.g. "monthly", "daily") in the cmor yaml '
                    'or on each target component.')
            # CMIP6 tables carry frequency — attempt to derive it
            fre_logger.info('freq not specified in cmor yaml for table %s, '
                            'attempting to derive from CMIP6 MIP table', table_name)
            try:
                freq = get_bronx_freq_from_mip_table(json_mip_table_config)
            except (KeyError, TypeError):
                freq = None
            if freq is None:
                raise ValueError(
                    f'not enough frequency information to process variables for {table_name}.\n'
                    f'  freq was not specified in the cmor yaml, and could not be derived from the MIP table.\n'
                    f'  please set freq explicitly (e.g. "monthly", "daily") in the cmor yaml.')
            fre_logger.info('derived freq = %s from MIP table %s', freq, json_mip_table_config)

        # update the table target dict so downstream code sees the resolved freq
        cmor_yaml_table_target['freq'] = freq
        fre_logger.info('freq = %s', freq)
        _check_static_consistency(table_name, freq, table_components_list)

        # gridding info of data ---- revisit/TODO
        gridding_dict = cmor_yaml_table_target['gridding']
        fre_logger.debug('gridding_dict = %s', gridding_dict)
        grid_label, grid_desc, nom_res = None, None, None
        if gridding_dict is not None:
            grid_label = gridding_dict['grid_label']
            grid_desc = gridding_dict['grid_desc']
            nom_res = gridding_dict['nom_res']
            if None in [grid_label, grid_desc, nom_res]:
                raise ValueError('gridding dictionary, if present, must have all three fields be non-empty.')

        # if the table maps a ps variable, CMORize its component first and use that ps as the
        # surface-pressure companion for every hybrid-sigma variable in the table. static fields
        # have no vertical coordinate needing one.
        ps_source, ps_component = (None, None) if freq == STATIC_FREQ else _find_table_ps_source(
            json_mip_table_config, table_components_list, pp_dir, freq)
        if ps_source is not None:
            fre_logger.info('table %s maps ps to %s in component %s, using it as the '
                            'surface-pressure companion', table_name, ps_source['local_var'], ps_component)
            table_components_list = (
                [comp for comp in table_components_list if comp['component_name'] == ps_component] +
                [comp for comp in table_components_list if comp['component_name'] != ps_component] )

        # the table target's optional ps_component, searched after the companion .ps.nc file
        ps_fallback = resolve_named_ps_source(
            cmor_yaml_table_target, cmor_yaml_dict['table_targets'], pp_dir, freq)
        if ps_fallback is not None:
            fre_logger.info('table %s names ps_component, will fall back to %s in %s',
                            table_name, ps_fallback['local_var'], ps_fallback['indir'])

        for targ_comp_config in table_components_list:
            component = targ_comp_config['component_name']
            component_freq = targ_comp_config.get('freq') or freq
            if component_freq is None:
                raise ValueError(
                    f'freq is required for component {component!r} in table target {table_name!r}')

            json_var_list = os.path.expandvars(
                targ_comp_config['variable_list']
            )
            fre_logger.info('json_var_list = %s', json_var_list)
            indir = _component_indir(pp_dir, component_freq, targ_comp_config)
            fre_logger.info('indir = %s', indir)

            fre_logger.info('PROCESSING: ( %s, %s )', table_name, component)
            cmor_run_call_outdir=f'{cmorized_outdir}/{component}/{table_name}'

            opt_var_name = '' if opt_var_name is None else opt_var_name
            if print_cli_call:
                fre_logger.info( '%s', '--DRY RUN CLI CALL---\n' + \
                                       'fremor -vv run \\'+'\n' + \
                                      f'    --indir {indir} \\'+'\n' + \
                                      f'    --varlist {json_var_list} \\'+'\n' + \
                                      f'    --table_config {json_mip_table_config} \\'+'\n' + \
                                      f'    --exp_config {json_exp_config} \\'+'\n' + \
                                      f'    --outdir {cmor_run_call_outdir} \\'+'\n' + \
                                       '    --run_one \\ \n' + \
                                      f'    --grid_desc "{grid_desc}" \\'+'\n' + \
                                      f'    --grid_label {grid_label} \\'+'\n' + \
                                      f'    --nom_res "{nom_res}" \\'+'\n' + \
                                      f'    --start {start} \\'+'\n' + \
                                      f'    --stop {stop} \\'+'\n' + \
                                      f'    --calendar {calendar_type} \\'+'\n' + \
                                      f'    --freq {component_freq} \\'+'\n' + \
                                      (f'    --ocean-statics-file {shlex.quote(ocean_statics_file)} \\\n'
                                       if ocean_statics_file is not None else '') + \
                                      (f'    --ocean-statics-dir {shlex.quote(ocean_statics_dir)} \\\n'
                                       if ocean_statics_dir is not None else '') + \
                                      f'    --opt_var_name {opt_var_name} \\' + \
                                       '\n' )
                if (ps_source is not None and component != ps_component) or ps_fallback is not None:
                    fre_logger.info('--DRY RUN NOTE--- the yaml run also passes ps_source = %s and '
                                    'ps_fallback = %s, which fremor run has no flags for',
                                    ps_source, ps_fallback)
            else:
                fre_logger.info( '%s', '--DRY RUN CALL---\n' + \
                                       'cmor_run_subtool(\n' + \
                                      f'    indir = {indir} ,\n' + \
                                      f'    json_var_list = {json_var_list} ,\n' + \
                                      f'    json_table_config = {json_mip_table_config} ,\n' + \
                                      f'    json_exp_config = {json_exp_config} ,\n' + \
                                      f'    outdir = {cmor_run_call_outdir} ,\n' + \
                                      f'    run_one_mode = {run_one_mode} ,\n' + \
                                      f'    grid = {grid_desc} ,\n' + \
                                      f'    grid_label = {grid_label} ,\n' + \
                                      f'    nom_res = {nom_res} ,\n' + \
                                      f'    start = {start} ,\n' + \
                                      f'    stop = {stop} ,\n' + \
                                      f'    calendar_type = {calendar_type} ,\n' + \
                                      f'    opt_var_name = {opt_var_name} ,\n' + \
                                      f'    ps_source = {ps_source} ,\n' + \
                                      f'    ps_fallback = {ps_fallback} ,\n' + \
                                      f'    skip_existing = {skip_existing} ,\n' + \
                                      f'    ocean_statics_file = {ocean_statics_file!r} ,\n' + \
                                      f'    ocean_statics_dir = {ocean_statics_dir!r} ,\n' + \
                                      f'    freq = {component_freq}' + \
                                       ')\n' )
            if dry_run_mode:
                continue
            try:
                cmor_run_subtool(
                    indir = indir ,
                    json_var_list = json_var_list ,
                    json_table_config = json_mip_table_config ,
                    json_exp_config = json_exp_config ,
                    outdir = cmor_run_call_outdir ,
                    run_one_mode = run_one_mode ,
                    opt_var_name = opt_var_name ,
                    grid = grid_desc ,
                    grid_label = grid_label ,
                    nom_res = nom_res ,
                    start = start ,
                    stop = stop ,
                    calendar_type = calendar_type ,
                    ps_source = ps_source ,
                    ps_fallback = ps_fallback ,
                    skip_existing = skip_existing ,
                    freq = component_freq,
                    ocean_statics_file = ocean_statics_file,
                    ocean_statics_dir = ocean_statics_dir
                )
            except Exception as exc: #uncovered
                fre_logger.warning(
                    'cmor_run_subtool failed for (%s, %s), skipping: %s',
                    table_name, component, exc
                )
                if run_strict_mode:
                    raise exc
