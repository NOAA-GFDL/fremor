"""
``fremor config``: YAML Generator
=================================

This module powers the ``fremor config`` command, generating a CMOR YAML configuration
file that ``fremor yaml`` can consume. It scans a post-processing directory tree for
available components and time-series data, cross-references found variables against MIP
tables, and produces the structured YAML needed for CMORization.

With ``freq='static'``, each component's static file (``<pp_dir>/<component>/<component>.static.nc``)
is scanned instead of its time series, and its time-invariant variables are matched against the
tables' fixed (fx) entries. All the static files are first recalled from tape in one ``dmget`` batch.

Functions
---------
- ``cmor_config_subtool(...)``

.. note:: This module was derived from quick_script.py prototyping work.
"""

import glob
import json
import logging
from pathlib import Path
from typing import Optional

from ._version import __version__
from .cmor_finder import make_simple_varlist, make_static_varlist
from .cmor_constants import STATIC_DATA_SERIES_TYPE, STATIC_FREQ
from .frequency import bronx_to_iso_chunk
from .pp_layout import static_file_path
from ._archive import recall_files
from .mip_tables import filter_mip_tables, infer_mip_era

fre_logger = logging.getLogger(__name__)


def _component_static_file(entry: str, component_name: str) -> Optional[str]:
    """The pp component directory's static file, ``<component>.static.nc``, or None if it has
    none. Native-grid cubed-sphere static files (``<component>.static.tile<N>.nc``) are not
    supported and only produce a warning."""
    static_file = static_file_path(Path(entry).parent, component_name)
    if Path(static_file).is_file():
        return static_file
    if glob.glob(f'{entry}/{component_name}.static.tile*.nc'):
        fre_logger.warning('only per-tile static files found in %s, which are not supported, skipping',
                           entry)
    else:
        fre_logger.debug('no static file %s, skipping', static_file)
    return None


def _append_target_component_lines(lines: list, appended_table_header: bool, variable_list: str,
                                   table_name: str, freq: Optional[str], gridding: tuple,
                                   component_name: str, data_series_type: str,
                                   chunk_iso: Optional[str],
                                   component_freq: Optional[str] = None) -> bool:
    """Append a target component's YAML lines to ``lines`` if its variable list was written,
    preceded by its table target's header lines the first time. ``gridding`` is
    ``(grid_label, grid_desc, nom_res)``. A static component has no chunk.

    :return: Whether the table target's header lines are now in ``lines``.
    :rtype: bool
    """
    if not Path(variable_list).exists():
        return appended_table_header
    if not appended_table_header:
        grid, grid_desc, nominal_resolution = gridding
        lines.append('')
        lines.append(f"    - table_name: '{table_name}'")
        lines.append(f"      freq: '{freq}'" if freq is not None else '      freq: null')
        lines.append('      gridding:')
        lines.append(f"        grid_label: '{grid}'")
        lines.append(f"        grid_desc: '{grid_desc}'")
        lines.append(f"        nom_res: '{nominal_resolution}'")
        lines.append( '      target_components:')

    lines.append(f"        - component_name: '{component_name}'")
    lines.append(f"          variable_list: '{variable_list}'")
    lines.append(f"          data_series_type: '{data_series_type}'")
    if component_freq is not None and component_freq != freq:
        lines.append(f"          freq: '{component_freq}'")
    if chunk_iso is not None:
        lines.append(f"          chunk: '{chunk_iso}'")
    return True


def _component_ts_layouts(entry: str, freq: Optional[str],
                          chunk: Optional[str]) -> list:
    """Return a component's Bronx (frequency, chunk) layouts matching any CLI filters."""
    layouts = set()
    for path in glob.glob(f'{entry}/ts/*/*/*nc'):
        parts = Path(path).relative_to(entry).parts
        if len(parts) != 4 or parts[0] != 'ts':
            continue
        found_freq, found_chunk = parts[1:3]
        if (freq is None or found_freq == freq) and (chunk is None or found_chunk == chunk):
            layouts.add((found_freq, found_chunk))
    return sorted(layouts)


def cmor_config_subtool(
        pp_dir: str,
        mip_tables_dir: str,
        mip_era: Optional[str],
        exp_config: str,
        output_yaml: str,
        output_dir: str,
        varlist_dir: str,
        pp_comp_glob: str = '*',
        strict_varlist: bool = False,
        freq: Optional[str] = None,
        chunk: Optional[str] = None,
        grid: Optional[str] = None,
        overwrite: bool = False,
        calendar_type: Optional[str] = None,
        check_freq: bool = False,
        dmget_bin: str = 'dmget'
):
    """
    Generate a CMOR YAML configuration file from a post-processing directory tree.

    Scans ``pp_dir`` for pp-component directories, cross-references found variables
    against MIP tables, writes per-component variable lists, and emits a structured
    YAML that ``fremor yaml`` can later consume.

    :param pp_dir: Root post-processing directory containing per-component subdirectories.
    :type pp_dir: str
    :param pp_comp_glob: glob pattern to use for selecting pp component directory names. default '*'.
    :type pp_comp_glob: str
    :param mip_tables_dir: Directory containing MIP table JSON files.
    :type mip_tables_dir: str
    :param mip_era: MIP era identifier, e.g. 'cmip6', 'cmip6plus' or 'cmip7'. If None,
        it is inferred from the MIP table filenames.
    :type mip_era: str
    :param exp_config: Path to JSON experiment/input configuration file expected by CMOR.
    :type exp_config: str
    :param output_yaml: Path to write the output CMOR YAML configuration.
    :type output_yaml: str
    :param output_dir: Root output directory for CMORized data.
    :type output_dir: str
    :param varlist_dir: Directory in which per-component variable list JSON files are written.
    :type varlist_dir: str
    :param freq: Temporal frequency string, e.g. 'monthly', 'daily'. If None, the unique frequency found
    in each component's Bronx pp directory is used. 'static' targets each component's static file,
        ``<component>.static.nc``, instead of its time series, matching its time-invariant variables
        against the tables' fixed (fx) entries only.
    :type freq: str or None
    :param chunk: Time chunk string, e.g. '5yr', '10yr'. If None, the unique chunk found in each
        component's Bronx pp directory is used. Ignored when freq is 'static'.
    :type chunk: str or None
    :param grid: Grid label anchor name, e.g. 'g999', 'gn'. If omitted, use the experiment
        config's ``grid_label`` or the ``g999`` placeholder.
    :type grid: str or None
    :param overwrite: If True, overwrite existing variable list files. Default False.
    :type overwrite: bool
    :param calendar_type: Calendar type string, e.g. 'noleap', '360_day'. If omitted, use the
        experiment config's ``calendar`` or the ``noleap`` placeholder.
    :type calendar_type: str or None
    :param check_freq: If True, only map a variable to a MIP table when the actual frequency of its
        input files (read from the files' time axis and cell_methods) is consistent with the table's
        frequency for that variable, e.g. daily data is not mapped to Amon, and time-mean data is not
        mapped to a ``Pt`` (point) entry. Default False.
    :type check_freq: bool
    :param dmget_bin: dmget executable name or path, used when freq is 'static' to recall every
        component's static file from tape in one batch before reading them. Default 'dmget'.
    :type dmget_bin: str
    :raises FileNotFoundError: If pp_dir or mip_tables_dir do not exist.
    :raises ValueError: If no MIP tables are found after filtering.
    :return: Path to the written output YAML file.
    :rtype: str
    """

    # ---- validate inputs ----
    if not Path(pp_dir).is_dir():
        raise FileNotFoundError(f'pp_dir does not exist: {pp_dir}')
    if not Path(mip_tables_dir).is_dir():
        raise FileNotFoundError(f'mip_tables_dir does not exist: {mip_tables_dir}')
    if mip_era is None:
        mip_era = infer_mip_era(mip_tables_dir)
    if not Path(exp_config).is_file():
        raise FileNotFoundError(f'exp_config does not exist: {exp_config}')
    with open(exp_config, encoding='utf-8') as handle:
        exp_config_data = json.load(handle)
    if grid is None:
        grid = exp_config_data.get('grid_label')
        if grid is None:
            grid = 'g999'
    if calendar_type is None:
        calendar_type = exp_config_data.get('calendar')
        if calendar_type is None:
            calendar_type = 'noleap'
    grid_desc = exp_config_data.get('grid')
    nominal_resolution = exp_config_data.get('nominal_resolution')
    # ensure output directories exist
    Path(varlist_dir).mkdir(parents=True, exist_ok=True)
    Path(output_yaml).parent.mkdir(parents=True, exist_ok=True)

    # ---- gather MIP tables ----
    mip_tables = filter_mip_tables(mip_tables_dir, mip_era)
    if not mip_tables:
        raise ValueError(
            f'no MIP tables found in {mip_tables_dir} for era {mip_era} after filtering')

    # ---- discover pp components ----
    ppcompdirs = sorted(glob.glob(f'{pp_dir}/{pp_comp_glob}'))
    fre_logger.info('found %d entries in pp_dir', len(ppcompdirs))
    if len(ppcompdirs) == 0:
        fre_logger.error('ERROR: no pp component directories found under pp_dir = %s', pp_dir)
        raise FileNotFoundError

    static_mode = freq == STATIC_FREQ
    if static_mode:
        fre_logger.info('freq is %s: reading each component\'s static file, chunk = %s is ignored',
                        STATIC_FREQ, chunk)
    else:
        fre_logger.info('using Bronx pp frequency/chunk layouts%s',
                        ' filtered by the supplied CLI options' if freq or chunk else '')
    gridding = (grid, grid_desc, nominal_resolution)

    # ---- static mode: find each component's static file, and recall them all from tape at once ----
    static_files = {}
    if static_mode:
        for entry in ppcompdirs:
            if Path(entry).is_dir():
                static_files[entry] = _component_static_file(entry, Path(entry).name)
        recall_files([path for path in static_files.values() if path is not None], dmget_bin,
                     what='static files')

    # ---- build YAML lines ----
    lines = [
        '',
        f'fremor_version: {__version__}',
        'cmor:',
        '  start: null',
        '  stop: null',
        '  calendar_type:',
        f"    '{calendar_type}'",
        '  mip_era:',
        f"    '{mip_era}'",
        '  exp_json:',
        f"    '{exp_config}'",
        '  directories:',
        '    pp_dir: &pp_dir',
        f"      '{pp_dir}'",
        '    table_dir: &table_dir',
        f"      '{mip_tables_dir}'",
        '    outdir:',
        f"      '{output_dir}'",
        '  table_targets:',
    ]

    era_upper = mip_era.upper()

    for mip_table in sorted(mip_tables):
        table_name = Path(mip_table).stem.split('.')[0].split('_')[1]   # e.g. CMIP7_ocean
        fre_logger.info('processing mip_table = %s', table_name)

        target_components = []

        for entry in ppcompdirs:
            component_name = Path(entry).name
            fre_logger.info('making variable list for %s', component_name)
            # a static varlist would otherwise share its name with the same table's time-series one, for
            # CMIP7, whose realm tables hold both time-invariant and time-varying variables
            list_suffix = f'_{STATIC_FREQ}' if static_mode else ''
            variable_list = f'{varlist_dir}/{era_upper}_{table_name}_{component_name}{list_suffix}.list'
            fre_logger.info('variable_list = %s', variable_list)
            if Path(variable_list).exists() and overwrite:
                fre_logger.debug('varlist %s exists, unlinking to recreate because overwrite=True',
                                 Path(variable_list).name)
                Path(variable_list).unlink()

            if not Path(entry).is_dir():
                fre_logger.debug('entry %s is not a directory, skipping', entry)
                continue

            if static_mode:
                static_file = static_files[entry]
                if static_file is None:
                    continue
                try:
                    make_static_varlist(
                        static_file=static_file,
                        return_none_if_no_mip_vars=strict_varlist,
                        output_variable_list=variable_list,
                        json_mip_table=mip_table
                    )
                except OSError as exc:
                    fre_logger.warning(
                        'variable list creation failed for %s %s %s \nWith exception: %s',
                        static_file, variable_list, mip_table, exc
                    )
                    continue
                target_components.append(
                    (freq, None, component_name, variable_list, STATIC_DATA_SERIES_TYPE))
                continue

            layouts = _component_ts_layouts(entry, freq, chunk)
            if not layouts:
                fre_logger.debug('no matching time-series directories with netCDF files in %s, skipping',
                                 entry)
                continue
            if len(layouts) > 1:
                layout_names = ', '.join(f'{layout_freq}/{layout_chunk}'
                                         for layout_freq, layout_chunk in layouts)
                raise ValueError(
                    f'multiple frequency/chunk directories found for pp component {component_name}: '
                    f'{layout_names}. Specify --freq and --chunk to select one.')

            for component_freq, component_chunk in layouts:
                dir_targ = f'{entry}/ts/{component_freq}/{component_chunk}'
                variable_list = (
                    f'{varlist_dir}/{era_upper}_{table_name}_{component_name}.list')

                try:
                    make_simple_varlist(
                        dir_targ=dir_targ,
                        return_none_if_no_mip_vars=strict_varlist,
                        output_variable_list=variable_list,
                        json_mip_table=mip_table,
                        check_freq=check_freq
                    )
                except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    fre_logger.warning(
                        'variable list creation failed for %s %s %s \nWith exception: %s',
                        dir_targ, variable_list, mip_table, exc
                    )
                    continue

                chunk_iso = bronx_to_iso_chunk(component_chunk)
                target_components.append(
                    (component_freq, chunk_iso, component_name, variable_list, 'ts')
                )

        target_freqs = {component_freq for component_freq, *_ in target_components}
        table_freq = next(iter(target_freqs)) if len(target_freqs) == 1 else None
        appended_table_header = False
        for component_freq, component_chunk_iso, component_name, variable_list, data_series_type in target_components:
            appended_table_header = _append_target_component_lines(
                lines, appended_table_header, variable_list, table_name, table_freq, gridding,
                component_name, data_series_type, component_chunk_iso, component_freq)


    # ---- write output YAML ----
    if Path(output_yaml).exists():
        Path(output_yaml).unlink()

    with open(output_yaml, 'w', encoding='utf-8') as out:
        out.write('\n'.join(lines))

    fre_logger.info('wrote CMOR YAML configuration to %s', output_yaml)
    return output_yaml
