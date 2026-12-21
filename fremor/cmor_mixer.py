"""
``fremor run``
==============

This submodule currently follows a composite pattern, analogous to nested/russian doll, where a large piece contains a
smaller piece which contains another. ``fremor run`` leads directly to ``cmor_run_subtool``, which calls
``cmorize_all_variables_in_dir`` once, which calls ``cmorize_target_var_files`` once per variable in a variable list,
which calls ``rewrite_netcdf_file_var`` once per found datetime for a given variable. ``rewrite_netcdf_file_var`` lives
in ``cmor_rewrite``, and reads its input through ``rewrite_inputs``; it is re-exported here, and is looked up here at
call time, so tests patch ``cmor_mixer.rewrite_netcdf_file_var``.

Given a FRE static file, ``<pp_dir>/<component>/<component>.static.nc``, instead of a directory, its
time-invariant variables are CMORized, without a time axis, into fixed (fx) MIP table entries -- one
output per variable, all read from that one file.

Functions
---------
- ``index_existing_outputs(...)``
- ``expected_output_prefix(...)``
- ``find_existing_output(...)``
- ``cmorize_target_var_files(...)``
- ``cmorize_all_variables_in_dir(...)``
- ``cmor_run_subtool(...)``

.. note:: The name "mixer" comes from a conversation between Chris Blanton, the original code author Sergey Nikonov,
          and the next author/maintainer, Ian Laflotte, in 2022. Chris wanted to change the name, and Sergey kind of
          enjoyed the original CMORCommander.py, and so did not have any suggestions. Ian, whom was very new and knew
          nothing, suggested "cmor mixer", not truly understanding why. Chris and Sergey decided to go with it.
"""


from contextlib import chdir
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Optional, List, Dict, Any, Callable

import netCDF4 as nc

from ._io import get_json_file_data
from .brands import resolve_input_file_brand
from .exp_config import exp_config_overrides, warn_overridden_exp_config
from .frequency import conv_bronx_to_cmip7_freq
from .pp_layout import create_tmp_dir
from .ps_companion import find_ps_companion
from ._filenames import cmor_output_date_range, iso_daterange_years
from .cmor_reduce import apply_reduce
from .cmor_validate import check_exp_config_required_attributes
from .run_inputs import ( check_required_inputs, check_var_selection, check_vars_to_run, input_file_set,
                          load_exp_mip_era, load_mip_table, load_var_list, ps_first, resolve_static_input,
                          resolved_path, select_listed_vars, select_opt_var, table_variables )
from .cmor_rewrite import _cmor_logfile_for_attempt, _pprint_cmor_logfile, rewrite_netcdf_file_var
from .cmor_constants import STATIC_ISO_DATETIME

fre_logger = logging.getLogger(__name__)


def index_existing_outputs(outdir: str) -> List[Path]:
    """
    Every non-empty ``.nc`` file already under ``outdir``, outside CMOR's ``CMOR_tmp`` work
    area, listed once so each input file can be checked against it cheaply. Used by
    ``fremor yaml --continue`` to skip input files whose output already exists.

    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :return: Paths of the existing output files.
    :rtype: list of Path
    """
    if not Path(outdir).is_dir():
        return []
    return [path for path in Path(outdir).rglob('*.nc')
            if 'CMOR_tmp' not in path.parts and path.stat().st_size > 0]


def expected_output_prefix(input_file: str, local_var: str, target_var: str,
                           mip_var_cfgs: dict, json_table_config: str,
                           mip_era: str, reduce: Optional[str] = None,
                           brand: Optional[str] = None) -> Optional[str]:
    """
    The filename prefix CMOR gives ``target_var``'s output: ``<variable_id>_<table>_``
    (CMIP6/CMIP6Plus, e.g. ``tas_Amon_``) or ``<variable_id>_<brand>_`` (CMIP7, e.g.
    ``tas_tavg-h2m-hxy-u_``). A CMIP7 variable with several brands in the table (e.g. tas's
    time-mean, max and min) needs the brand the input data would get. Unless a brand was
    explicitly selected, the input file's header is used to resolve it as in CMORization.

    :return: The prefix, or None if it cannot be determined.
    :rtype: str or None
    """
    if mip_era != 'CMIP7':
        table_id = mip_var_cfgs.get('Header', {}).get('table_id') or \
            Path(json_table_config).stem.split('_', maxsplit=1)[-1]
        return f'{target_var}_{table_id.split()[-1]}_'
    if brand is not None:
        return f'{target_var}_{brand}_'

    try:
        var_brand = resolve_input_file_brand(input_file, local_var, target_var, mip_var_cfgs,
                                             reduce)
    except (OSError, ValueError) as exc:
        fre_logger.warning('could not resolve the CMIP7 brand of %s in %s to look for '
                           'existing output: %s', local_var, input_file, exc)
        return None
    return f'{target_var}_{var_brand}_'


def find_existing_output(prefix: Optional[str], iso_datetime: str,
                         existing_outputs: List[Path]) -> Optional[Path]:
    """
    Find an already-written output file for one input file, purely by filename: one named
    ``<prefix>..._<start>-<stop>.nc`` whose date range covers the same years as the input
    file's ``iso_datetime`` (each input chunk yields one output chunk).

    :param prefix: Output filename prefix, see ``expected_output_prefix``. None never matches.
    :type prefix: str or None
    :param iso_datetime: The input file's date range, e.g. ``'185001-185412'``, or ``STATIC_ISO_DATETIME``
                         for a FRE static file, whose time-invariant output has no date range.
    :type iso_datetime: str
    :param existing_outputs: Output files to search, see ``index_existing_outputs``.
    :type existing_outputs: list of Path
    :return: The matching output file, or None.
    :rtype: Path or None
    """
    if prefix is None:
        return None
    # a time-invariant (fx) output has no date range in its name; any other input needs one
    input_years = None if iso_datetime == STATIC_ISO_DATETIME else iso_daterange_years(iso_datetime)
    if input_years is None and iso_datetime != STATIC_ISO_DATETIME:
        return None
    for path in existing_outputs:
        if not path.name.startswith(prefix):
            continue
        if cmor_output_date_range(path) == input_years:
            return path
    return None


@dataclass(frozen=True)
class _InputStaging:
    """How a variable's input files are copied for CMOR: reduced, and with any surface-pressure companion."""
    local_var: str
    reduce: Optional[str]
    ps_lookup: Optional[tuple]

    def stage(self, input_file: str, input_dir: str, work_name: str) -> tuple:
        """
        Copy an input file, and its surface-pressure companion if any, into ``input_dir`` and reduce the copy.

        :param input_file: Path to the input file.
        :type input_file: str
        :param input_dir: Disposable directory for the copies.
        :type input_dir: str
        :param work_name: File name of the input file's copy.
        :type work_name: str
        :return: ``(nc_file_work, nc_ps_file_work, ps_var, ps_searched)``; see ``rewrite_netcdf_file_var``
                 for the latter three.
        :rtype: tuple
        """
        nc_file_work = f'{input_dir}/{work_name}'

        fre_logger.info('nc_file_work = %s', nc_file_work)
        shutil.copy(input_file, nc_file_work)
        apply_reduce(nc_file_work, self.local_var, self.reduce)

        # if a ps file is found, we'll copy it to the work directory too. time-invariant fields
        # have no surface-pressure companion
        nc_ps_file, ps_var, ps_searched = (None, 'ps', None) if self.ps_lookup is None else \
            find_ps_companion(input_file, self.local_var, *self.ps_lookup)
        nc_ps_file_work = None
        if nc_ps_file is not None and Path(nc_ps_file).resolve() != Path(input_file).resolve():
            nc_ps_file_work = f'{input_dir}/{Path(nc_ps_file).name}'
            fre_logger.info('nc_ps_file_work = %s', nc_ps_file_work)
            shutil.copy(nc_ps_file, nc_ps_file_work)
        return nc_file_work, nc_ps_file_work, ps_var, ps_searched


def _relocate_output(local_file_name: str) -> None:
    """
    Move a file CMOR wrote under ``CMOR_tmp/``, and its ``.log`` sidecar if any, to its final directory.

    :param local_file_name: Path of the file returned by ``rewrite_netcdf_file_var``.
    :type local_file_name: str
    """
    fre_logger.info('local_file_name = %s', local_file_name)
    filename = local_file_name.replace('/CMOR_tmp/','/')
    fre_logger.info('filename = %s', filename)

    # the final output file directory will be...
    filedir = Path(filename).parent
    fre_logger.info('FINAL OUTPUT FILE DIR WILL BE filedir = %s', filedir)
    os.makedirs(filedir, exist_ok=True)

    if Path(local_file_name).resolve() == Path(filename).resolve():
        # cmor.close(), with create_subdirectories enabled, sometimes writes the output file
        # directly to its final DRS location (no /CMOR_tmp/ in the returned path) rather than
        # into the tmp_dir this function expects to relocate from. When that happens the file
        # is already where it needs to be, and 'mv'-ing it onto itself would just fail.
        fre_logger.info('cmor already wrote the final output file directly to %s; nothing to move',
                        filename)
        return

    fre_logger.info('moving files...\n%s -> %s', local_file_name, filedir)
    shutil.move(local_file_name, filedir / Path(local_file_name).name)

    try:
        local_log_name = Path(local_file_name).with_suffix('.log')
        if local_log_name.exists():
            shutil.move(local_log_name, filedir / local_log_name.name)
    except OSError as exc:
        fre_logger.warning(
            'could not move cmor_logfile next to cmorized file, but moving on. '
            'exception was:\nexc = %s',
            exc,
        )


def _cmorize_one_file(input_file: str, work_name: str, tmp_dir: str, staging: _InputStaging,
                      rewrite: Callable[..., str]) -> None:
    """
    CMORize one input file from a disposable copy, inside ``tmp_dir``, and relocate the output.

    :param input_file: Absolute path to the input file.
    :type input_file: str
    :param work_name: File name of the input file's copy.
    :type work_name: str
    :param tmp_dir: CMOR's working directory, with a trailing slash; see ``create_tmp_dir``.
    :type tmp_dir: str
    :param staging: How the input file is copied, see ``_InputStaging``.
    :type staging: _InputStaging
    :param rewrite: Calls ``rewrite_netcdf_file_var`` on the copy, given the per-file keyword arguments.
    :type rewrite: callable
    :raises RuntimeError: If ``rewrite_netcdf_file_var`` fails.
    """
    # Isolate disposable inputs (including injected statics) from outputs and diagnostics.
    with TemporaryDirectory(prefix='inputs-', dir=tmp_dir) as input_dir:
        nc_file_work, nc_ps_file_work, ps_var, ps_searched = staging.stage(input_file, input_dir, work_name)

        # Keep diagnostics outside the disposable input directory, including on failure.
        cmor_logfile = _cmor_logfile_for_attempt(f'{tmp_dir}{Path(nc_file_work).name}')
        # CMOR resolves a relative experiment outpath against the working directory in every era.
        fre_logger.debug('CMOR working directory: %s', tmp_dir)
        with chdir(tmp_dir):
            fre_logger.info('calling rewrite_netcdf_file_var')
            try:
                local_file_name = rewrite(nc_file_work,
                                          prev_path=input_file,
                                          ps_file=nc_ps_file_work,
                                          ps_var=ps_var,
                                          ps_searched=ps_searched,
                                          cmor_logfile=cmor_logfile)
            except Exception as exc:
                if Path(cmor_logfile).exists():
                    fre_logger.info('CMOR logfile for this attempt: %s', cmor_logfile)
                    _pprint_cmor_logfile(cmor_logfile, None)
                raise RuntimeError(
                    'problem with rewrite_netcdf_file_var. '
                    f'exc={exc}') from exc

        _relocate_output(local_file_name)


def cmorize_target_var_files(indir: str = None,
                             target_var: str = None,
                             local_var: str = None,
                             iso_datetime_range_arr: List[str] = None,
                             name_of_set: str = None,
                             json_exp_config: str = None,
                             outdir: str = None,
                             mip_var_cfgs: Dict[str, Any] = None,
                             json_table_config: str = None,
                             run_one_mode: bool = False,
                             ps_source: Optional[Dict[str, str]] = None,
                             ps_fallback: Optional[Dict[str, str]] = None,
                             existing_outputs: Optional[List[Path]] = None,
                             reduce: Optional[str] = None,
                             static_file: Optional[str] = None,
                             exp_overrides: Optional[Dict[str, str]] = None,
                             ocean_statics_file: Optional[str] = None,
                             ocean_statics_dir: Optional[str] = None,
                             brand: Optional[str] = None):
    """
    CMORize a target variable across all NetCDF files in a directory.

    :param indir: Path to the directory containing NetCDF files to process.
    :type indir: str
    :param target_var: MIP table variable name for metadata lookups.
    :type target_var: str
    :param brand: Explicit CMIP7 brand for this target variable.
    :type brand: str, optional
    :param local_var: Modeler's variable name, used for file-targeting and reading data from files.
    :type local_var: str
    :param iso_datetime_range_arr: List of ISO datetime strings, each identifying a specific file.
    :type iso_datetime_range_arr: list of str
    :param name_of_set: Post-processing component or label for the targeted files.
    :type name_of_set: str
    :param json_exp_config: Path to experiment configuration JSON file.
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param mip_var_cfgs: Variable table from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param run_one_mode: If True, processes only one file and exits.
    :type run_one_mode: bool, optional
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable,
                      searched before the companion ``.ps.nc`` file. See ``find_ps_companion``.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``,
                        searched after the companion ``.ps.nc`` file.
    :type ps_fallback: dict, optional
    :param existing_outputs: If given (see ``index_existing_outputs``), input files whose output
                             is already among these are skipped rather than CMORized again.
    :type existing_outputs: list of Path, optional
    :param reduce: Optional reduce method from the variable list (see ``cmor_reduce``), applied to
                   each input file's working copy before CMORization, e.g. ``'zonal_mean'``.
    :type reduce: str, optional
    :param static_file: A FRE static file to read ``local_var`` from, instead of per-variable time-series
                        files in ``indir``. ``iso_datetime_range_arr`` is then ``[STATIC_ISO_DATETIME]``.
    :type static_file: str, optional
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's, see
                          ``rewrite_netcdf_file_var``.
    :type exp_overrides: dict, optional
    :param ocean_statics_file: Tripolar ocean statics source; see ``load_tripolar_grid``.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics.
    :type ocean_statics_dir: str, optional
    :raises ValueError: See function body for details.
    :raises OSError: See function body for details.
    :raises Exception: See function body for details.
    :return: None
    :rtype: None

    .. note:: Copies files to a temporary directory, runs CMORization, moves results to output, cleans up temp files.
    """

    fre_logger.info('local_var = %s to be used for file-targeting and reading data.\n'
                    'target_var = %s to be used for MIP table lookups.\n'
                    'outdir = %s', local_var, target_var, outdir)

    # determine a tmp dir for working on files.
    tmp_dir = create_tmp_dir(outdir, json_exp_config) + '/'
    fre_logger.info('will use tmp_dir=%s', tmp_dir)

    mip_era = get_json_file_data(json_exp_config)['mip_era'].upper() if existing_outputs is not None else None
    skipped_files = []
    found_input = False

    staging = _InputStaging(local_var, reduce, None if static_file is not None else (ps_source, ps_fallback))

    def rewrite(nc_file_work: str, **file_kwargs) -> str:
        return rewrite_netcdf_file_var(mip_var_cfgs,
                                       local_var,
                                       nc_file_work,
                                       target_var,
                                       json_exp_config,
                                       json_table_config,
                                       **file_kwargs,
                                       exp_overrides=exp_overrides,
                                       ocean_statics_file=ocean_statics_file,
                                       ocean_statics_dir=ocean_statics_dir,
                                       brand=brand )

    # loop over sets of dates, each one pointing to a file
    for iso_datetime in iso_datetime_range_arr:
        # every time-invariant variable of the component lives in the one static file
        input_file = static_file if static_file is not None else \
            f'{indir}/{name_of_set}.{iso_datetime}.{local_var}.nc'

        fre_logger.info('input file = %s', input_file)
        if not Path(input_file).exists():
            fre_logger.warning('input file not found, omitting: %s', input_file)
            continue
        found_input = True
        if static_file is not None:
            with nc.Dataset(static_file, 'r') as static_ds:
                if local_var not in static_ds.variables:
                    raise ValueError(f'{local_var} not found in static file {static_file}')

        if not Path(input_file).is_absolute():
            input_file = str(Path(input_file).resolve())

        if existing_outputs is not None:
            prefix = expected_output_prefix(input_file, local_var, target_var,
                                            mip_var_cfgs, json_table_config, mip_era, reduce, brand)
            existing_output = find_existing_output(prefix, iso_datetime, existing_outputs)
            if existing_output is not None:
                fre_logger.info('output already exists, skipping input file %s: %s',
                                input_file, existing_output)
                skipped_files.append(input_file)
                continue

        _cmorize_one_file(input_file, f'{name_of_set}.{iso_datetime}.{local_var}.nc', tmp_dir,
                          staging, rewrite)

        if run_one_mode:
            fre_logger.warning('run_one_mode is True!!!!')
            fre_logger.warning('done processing one file!!!')
            break

    if brand is not None and not found_input:
        raise ValueError(f'no input files for {local_var!r} with brand {brand!r} in the requested range')

    if skipped_files:
        fre_logger.warning('%s: skipped %d of %d input file(s) whose output already exists',
                           local_var, len(skipped_files), len(iso_datetime_range_arr))


def cmorize_all_variables_in_dir(vars_to_run: Dict[str, Any],
                                 indir: str,
                                 iso_datetime_range_arr: List[str],
                                 name_of_set: str,
                                 json_exp_config: str,
                                 outdir: str,
                                 mip_var_cfgs: Dict[str, Any],
                                 json_table_config: str,
                                 run_one_mode: bool,
                                 ps_source: Optional[Dict[str, str]] = None,
                                 ps_fallback: Optional[Dict[str, str]] = None,
                                 existing_outputs: Optional[List[Path]] = None,
                                 var_reduce: Optional[Dict[str, str]] = None,
                                 static_file: Optional[str] = None,
                                 exp_overrides: Optional[Dict[str, str]] = None,
                                 ocean_statics_file: Optional[str] = None,
                                 ocean_statics_dir: Optional[str] = None,
                                 var_brands: Optional[Dict[str, str]] = None) -> int:
    """
    CMORize all variables in a directory according to a variable mapping.

    :param vars_to_run: Mapping of modeler variable names to MIP table variable names.
    :type vars_to_run: dict
    :param var_brands: Explicit CMIP7 brands keyed by modeler variable name.
    :type var_brands: dict, optional
    :param indir: Directory containing NetCDF files to process.
    :type indir: str
    :param iso_datetime_range_arr: List of ISO datetime strings to identify files.
    :type iso_datetime_range_arr: list of str
    :param name_of_set: Post-processing component or set label.
    :type name_of_set: str
    :param json_exp_config: Path to experiment configuration JSON file.
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param mip_var_cfgs: Variable table from the MIP table JSON config.
    :type mip_var_cfgs: dict
    :param json_table_config: Path to MIP table JSON file.
    :type json_table_config: str
    :param run_one_mode: If True, process only one file per variable.
    :type run_one_mode: bool
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``.
    :type ps_fallback: dict, optional
    :param existing_outputs: Existing output files to skip inputs for, see ``cmorize_target_var_files``.
    :type existing_outputs: list of Path, optional
    :param var_reduce: Reduce method per modeler variable name, from the variable list's object values.
    :type var_reduce: dict, optional
    :param static_file: A FRE static file to read every variable from, see ``cmorize_target_var_files``.
    :type static_file: str, optional
    :param exp_overrides: Attributes set on CMOR's dataset over the experiment config's, see
                          ``rewrite_netcdf_file_var``.
    :type exp_overrides: dict, optional
    :param ocean_statics_file: Tripolar ocean statics source; see ``load_tripolar_grid``.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics.
    :type ocean_statics_dir: str, optional
    :return: 0 if last file processed was successful, 1 if last file processed failed, -1 if no files were processed.
    :rtype: int
    :raises ValueError: If an explicitly branded variable could not be processed.

    .. note:: Errors for individual variables are logged and processing continues (except for run_one_mode).
    """

    # loop over modeler-variable:mip-variable pairs in vars_to_run
    return_status = -1
    omissions = []
    branded_failures = []
    for local_var in vars_to_run:
        # if the target-variable is 'good', get the name of the data inside the netcdf file.
        target_var = vars_to_run[local_var]  # often equiv to local_var but not necessarily.
        brand = (var_brands or {}).get(local_var)
        if local_var != target_var:
            fre_logger.info('local_var == %s != %s == target_var\n'
                            'modeler variable name differs from MIP table variable name.\n'
                            'i am expecting %s in both the filename and the file, and will map it\n'
                            'to MIP table variable %s', local_var, target_var, local_var, target_var)

        fre_logger.info('........beginning CMORization for %s/%s..........', local_var, target_var)
        try:
            cmorize_target_var_files(indir, target_var, local_var, iso_datetime_range_arr,
                                     name_of_set, json_exp_config, outdir,
                                     mip_var_cfgs, json_table_config, run_one_mode,
                                     ps_source=ps_source, ps_fallback=ps_fallback,
                                     existing_outputs=existing_outputs,
                                     reduce=(var_reduce or {}).get(local_var),
                                     static_file=static_file, exp_overrides=exp_overrides,
                                     ocean_statics_file=ocean_statics_file,
                                     ocean_statics_dir=ocean_statics_dir, brand=brand)
            return_status = 0
        except Exception as exc:
            return_status = 1
            if brand is not None:
                branded_failures.append(f'{local_var!r} with brand {brand!r}: {exc}')
            fre_logger.exception('!!!EXCEPTION CAUGHT!!!')
            fre_logger.warning('this message came from within cmorize_target_var_files')
            fre_logger.warning('COULD NOT PROCESS: %s/%s...moving on', local_var, target_var)
            expected_files = [static_file] if static_file is not None else [
                f'{indir}/{name_of_set}.{dt}.{local_var}.nc'
                for dt in iso_datetime_range_arr
            ]
            omissions.append(
                {'local_var': local_var, 'target_var': target_var,
                 'exception': str(exc), 'files': expected_files}
            )

        if run_one_mode:
            fre_logger.warning('run_one_mode is True. breaking vars_to_run loop')
            break

    if len(omissions) > 0:
        fre_logger.warning('--- OMISSION LOG: %s %s could not be processed ---',
                         len(omissions), 'variable' if len(omissions) == 1 else 'variables')
        for entry in omissions:
            fre_logger.warning('  OMITTED local_var=%s / target_var=%s, reason: %s',
                               entry['local_var'], entry['target_var'], entry['exception'])
            for fpath in entry['files']:
                fre_logger.warning('    file: %s', fpath)
        fre_logger.warning('--- END OMISSION LOG ---')

    if branded_failures:
        raise ValueError(f'could not CMORize {"; ".join(branded_failures)}')
    return return_status


def cmor_run_subtool(indir: str = None,
                     json_var_list: str = None,
                     json_table_config: str = None,
                     json_exp_config: str = None,
                     outdir: str = None,
                     run_one_mode: Optional[bool] = False,
                     opt_var_name: Optional[str] = None,
                     grid: Optional[str] = None,
                     grid_label: Optional[str] = None,
                     nom_res: Optional[str] = None,
                     start: Optional[str] = None,
                     stop: Optional[str] = None,
                     calendar_type: Optional[str] = None,
                     ps_source: Optional[Dict[str, str]] = None,
                     ps_fallback: Optional[Dict[str, str]] = None,
                     skip_existing: bool = False,
                     freq: Optional[str] = None,
                     ocean_statics_file: Optional[str] = None,
                     ocean_statics_dir: Optional[str] = None,
                     brand: Optional[str] = None) -> int:
    """
    Main entry point for CMORization workflow, steering all routines in this file.

    :param indir: Directory containing NetCDF files to process. Or a FRE static file,
                  ``<component>.static.nc``, whose time-invariant variables are then CMORized without
                  a time axis; ``start``/``stop`` do not apply to it.
    :type indir: str
    :param json_var_list: Path to JSON file with variable mapping (modeler names to MIP table names).
                          Optional when ``opt_var_name`` is provided; without a mapping, that name is
                          used as both the input and MIP variable name.
    :type json_var_list: str, optional
    :param json_table_config: Path to MIP table JSON file (per-variable metadata).
    :type json_table_config: str
    :param json_exp_config: Path to experiment configuration JSON file (for header metadata).
    :type json_exp_config: str
    :param outdir: Output directory root for CMORized files.
    :type outdir: str
    :param run_one_mode: If True, process only one file per variable.
    :type run_one_mode: bool, optional
    :param opt_var_name: If a variable list is provided, select this local variable from it and
                         preserve its MIP mapping. Without a variable list, use this name as both
                         the input and MIP variable. A CMIP7 ``_brand`` suffix selects that brand.
    :type opt_var_name: str, optional
    :param brand: Explicit CMIP7 brand for ``opt_var_name``'s MIP target. The input must match
                  the entry's dimensions and metadata, but may omit the area mask in ``cell_methods``.
    :type brand: str, optional
    :param grid: Grid description (if gridding is specified).
    :type grid: str, optional
    :param grid_label: Grid label (must match controlled vocabulary if provided).
    :type grid_label: str, optional
    :param nom_res: Nominal resolution for grid (must match controlled vocabulary if provided).
    :type nom_res: str, optional
    :param start: Start year (YYYY) for files to process.
    :type start: str, optional
    :param stop: Stop year (YYYY) for files to process.
    :type stop: str, optional
    :param calendar_type: CF-compliant calendar type.
    :type calendar_type: str, optional
    :param ps_source: Optional ``{'indir': ..., 'local_var': ...}`` locating the table's mapped ps variable,
                      used as the surface-pressure companion for hybrid-sigma variables. If None and
                      ``json_var_list`` maps a local variable to the table's ps, that one is used.
    :type ps_source: dict, optional
    :param ps_fallback: Optional ``{'indir': ..., 'local_var': ...}`` locating the cmor yaml's ``ps_component``,
                        searched after the companion ``.ps.nc`` file.
    :type ps_fallback: dict, optional
    :param skip_existing: If True, skip input files whose CMOR output already exists under ``outdir``,
                          and only CMORize the missing ones.
    :type skip_existing: bool
    :param freq: FRE-bronx frequency of the input data, e.g. 'monthly'. For CMIP7 it sets the dataset's
                 ``frequency``, see ``rewrite_netcdf_file_var``. If None, the exp config's is used.
    :type freq: str, optional
    :param ocean_statics_file: Tripolar ocean statics source; otherwise use the default gold file.
        Only used when native tripolar coordinates need to be supplied.
    :type ocean_statics_file: str, optional
    :param ocean_statics_dir: Scratch root for cached tripolar ocean statics; defaults to ``/net2/<user>``.
    :type ocean_statics_dir: str, optional
    :raises ValueError: If required parameters are missing or inconsistent or an explicitly
                       branded variable cannot be processed.
    :raises FileNotFoundError: If required files do not exist.
    :return: 0 if successful.
    :rtype: int

    .. note:: grid, grid_label, nom_res, calendar_type and (CMIP7) freq are set on CMOR's dataset for
              each variable, over the experiment config's. The experiment config file is not modified.
    .. note:: Loads variable mapping and MIP table, filters variables, and orchestrates file processing.
    """
    # CHECK req'd inputs
    check_required_inputs(indir, json_table_config, json_exp_config, outdir)
    check_var_selection(json_var_list, opt_var_name, brand)

    # Resolve before entering CMOR_tmp; these settings do not affect regular lat/lon grids.
    ocean_statics_file = resolved_path(ocean_statics_file)
    ocean_statics_dir = resolved_path(ocean_statics_dir)

    json_exp_config, exp_cfg_mip_era = load_exp_mip_era(json_exp_config, brand)

    # the run's gridding, calendar and frequency are set on CMOR's dataset for each variable, over the
    # exp config's, rather than written into the exp config file, which other runs may be reading.
    # CMIP7 tables carry no frequency, so it comes from freq; CMIP6 tables carry their own.
    exp_overrides = exp_config_overrides(grid_label, grid, nom_res, calendar_type)
    if exp_cfg_mip_era == 'CMIP7' and freq is not None:
        exp_overrides['frequency'] = conv_bronx_to_cmip7_freq(freq)
    fre_logger.info('overriding the exp config with %s', exp_overrides)
    warn_overridden_exp_config(get_json_file_data(json_exp_config), exp_overrides, json_exp_config)

    # open CMOR table config file - need it here for checking the TABLE's variable list
    json_table_config, mip_var_cfgs = load_mip_table(json_table_config, exp_cfg_mip_era)

    # CHECK the exp config against the CV before any CMORization work happens, with the overrides
    # above applied so it sees what CMOR will actually see -- the cmor yaml's gridding block can
    # blank out fields the user filled in.
    check_exp_config_required_attributes(json_exp_config, json_table_config, exp_overrides)
    mip_var_list, known_brands = table_variables(mip_var_cfgs, exp_cfg_mip_era)
    mip_var_by_lower = {mip_var.lower(): mip_var for mip_var in mip_var_list}
    var_list = load_var_list(json_var_list, mip_var_by_lower.keys(), known_brands)

    # CHECK that the user's input variables make sense against those in the targeted table
    # if the check(s) pass, the final list of variables to run is stored in vars_to_run
    if opt_var_name:
        vars_to_run, var_brands = select_opt_var(opt_var_name, brand, var_list, mip_var_by_lower, known_brands)
    else:
        vars_to_run, var_brands = select_listed_vars(var_list, mip_var_list)
    check_vars_to_run(vars_to_run, var_brands, var_list.reduce, mip_var_cfgs=mip_var_cfgs,
                       exp_cfg_mip_era=exp_cfg_mip_era, json_table_config=json_table_config)

    static_file, indir = resolve_static_input(indir, start, stop)
    if static_file is None:
        vars_to_run, ps_source = ps_first(vars_to_run, var_list, mip_var_cfgs, ps_source, indir)
    if ps_source is not None:
        fre_logger.info('using table-mapped ps variable %s in %s as the surface-pressure companion',
                        ps_source['local_var'], ps_source['indir'])

    fre_logger.info('runnable variable list formed, it is vars_to_run=\n%s', vars_to_run)
    name_of_set, iso_datetime_range_arr = input_file_set(indir, static_file, start, stop)

    existing_outputs = None
    if skip_existing:
        existing_outputs = index_existing_outputs(outdir)
        fre_logger.info('skip_existing: found %d existing output file(s) under %s',
                        len(existing_outputs), outdir)

    # now we descend into more CPU-heavy work here
    return cmorize_all_variables_in_dir( vars_to_run,
                                         indir, iso_datetime_range_arr, name_of_set, json_exp_config,
                                         outdir, mip_var_cfgs, json_table_config, run_one_mode,
                                         ps_source=ps_source, ps_fallback=ps_fallback,
                                         existing_outputs=existing_outputs, var_reduce=var_list.reduce,
                                         static_file=static_file, exp_overrides=exp_overrides,
                                         ocean_statics_file=ocean_statics_file,
                                         ocean_statics_dir=ocean_statics_dir,
                                         var_brands=var_brands )
