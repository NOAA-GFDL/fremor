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
from dataclasses import dataclass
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


@dataclass(frozen=True)
class _VarlistOptions:
    """Options shared by every component's variable list creation."""
    varlist_dir: str
    era_upper: str
    freq: Optional[str]
    chunk: Optional[str]
    overwrite: bool
    strict_varlist: bool
    check_freq: bool

    @property
    def static_mode(self) -> bool:
        """Whether each component's static file is targeted instead of its time series."""
        return self.freq == STATIC_FREQ


def _require_dir(path: str, name: str):
    """Raise ``FileNotFoundError`` if ``path`` is not a directory.

    :param path: Directory path to check.
    :param name: Argument name used in the error message.
    """
    if not Path(path).is_dir():
        raise FileNotFoundError(f'{name} does not exist: {path}')


def _read_exp_config(exp_config: str) -> dict:
    """Load the JSON experiment configuration.

    :param exp_config: Path to the JSON experiment configuration file.
    :raises FileNotFoundError: If ``exp_config`` does not exist.
    :return: The parsed experiment configuration.
    """
    if not Path(exp_config).is_file():
        raise FileNotFoundError(f'exp_config does not exist: {exp_config}')
    with open(exp_config, encoding='utf-8') as handle:
        return json.load(handle)


def _value_or_config(value: Optional[str], exp_config_data: dict, key: str, placeholder: str) -> str:
    """Return ``value``, else the experiment configuration's ``key``, else ``placeholder``.

    :param value: Value supplied by the caller, or None.
    :param exp_config_data: Parsed experiment configuration.
    :param key: Experiment configuration key to fall back to.
    :param placeholder: Value used when neither is set.
    """
    if value is None:
        value = exp_config_data.get(key)
        if value is None:
            value = placeholder
    return value


def _gather_mip_tables(mip_tables_dir: str, mip_era: str) -> list:
    """Return the MIP tables in ``mip_tables_dir`` for ``mip_era``.

    :param mip_tables_dir: Directory containing MIP table JSON files.
    :param mip_era: MIP era identifier.
    :raises ValueError: If no MIP tables are found after filtering.
    """
    mip_tables = filter_mip_tables(mip_tables_dir, mip_era)
    if not mip_tables:
        raise ValueError(
            f'no MIP tables found in {mip_tables_dir} for era {mip_era} after filtering')
    return mip_tables


def _discover_pp_components(pp_dir: str, pp_comp_glob: str) -> list:
    """Return the sorted pp component entries under ``pp_dir`` matching ``pp_comp_glob``.

    :param pp_dir: Root post-processing directory.
    :param pp_comp_glob: Glob pattern selecting pp component directory names.
    :raises FileNotFoundError: If nothing matches.
    """
    ppcompdirs = sorted(glob.glob(f'{pp_dir}/{pp_comp_glob}'))
    fre_logger.info('found %d entries in pp_dir', len(ppcompdirs))
    if len(ppcompdirs) == 0:
        fre_logger.error('ERROR: no pp component directories found under pp_dir = %s', pp_dir)
        raise FileNotFoundError
    return ppcompdirs


def _log_data_selection(static_mode: bool, freq: Optional[str], chunk: Optional[str]):
    """Log whether static files or (possibly filtered) Bronx time-series layouts are read.

    :param static_mode: Whether freq is 'static'.
    :param freq: Frequency filter, or None.
    :param chunk: Chunk filter, or None.
    """
    if static_mode:
        fre_logger.info('freq is %s: reading each component\'s static file, chunk = %s is ignored',
                        STATIC_FREQ, chunk)
    else:
        fre_logger.info('using Bronx pp frequency/chunk layouts%s',
                        ' filtered by the supplied CLI options' if freq or chunk else '')


def _recall_static_files(ppcompdirs: list, dmget_bin: str) -> dict:
    """Find each component directory's static file and recall them all from tape at once.

    :param ppcompdirs: pp component entries.
    :param dmget_bin: dmget executable name or path.
    :return: Each component directory's static file path, or None if it has none.
    """
    static_files = {}
    for entry in ppcompdirs:
        if Path(entry).is_dir():
            static_files[entry] = _component_static_file(entry, Path(entry).name)
    recall_files([path for path in static_files.values() if path is not None], dmget_bin,
                 what='static files')
    return static_files


def _yaml_header_lines(calendar_type: str, mip_era: str, exp_config: str, pp_dir: str,
                       mip_tables_dir: str, output_dir: str) -> list:
    """Return the YAML lines preceding the table targets.

    :param calendar_type: Calendar type.
    :param mip_era: MIP era identifier.
    :param exp_config: Path to the JSON experiment configuration file.
    :param pp_dir: Root post-processing directory.
    :param mip_tables_dir: Directory containing MIP table JSON files.
    :param output_dir: Root output directory for CMORized data.
    """
    return [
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


def _prepare_variable_list(options: _VarlistOptions, table_name: str, component_name: str) -> str:
    """Return a component's variable list path for a table, unlinking an existing one if
    ``overwrite`` is set.

    :param options: Shared variable list options.
    :param table_name: MIP table name, e.g. 'Omon'.
    :param component_name: pp component name.
    """
    fre_logger.info('making variable list for %s', component_name)
    # a static varlist would otherwise share its name with the same table's time-series one, for
    # CMIP7, whose realm tables hold both time-invariant and time-varying variables
    list_suffix = f'_{STATIC_FREQ}' if options.static_mode else ''
    variable_list = f'{options.varlist_dir}/{options.era_upper}_{table_name}_{component_name}{list_suffix}.list'
    fre_logger.info('variable_list = %s', variable_list)
    if Path(variable_list).exists() and options.overwrite:
        fre_logger.debug('varlist %s exists, unlinking to recreate because overwrite=True',
                         Path(variable_list).name)
        Path(variable_list).unlink()
    return variable_list


def _static_target_components(options: _VarlistOptions, static_file: Optional[str], component_name: str,
                              variable_list: str, mip_table: str) -> list:
    """Write a component's static variable list for a table and return its target component.

    :param options: Shared variable list options.
    :param static_file: The component's static file, or None if it has none.
    :param component_name: pp component name.
    :param variable_list: Variable list path to write.
    :param mip_table: MIP table JSON path.
    :return: ``[(freq, chunk_iso, component_name, variable_list, data_series_type)]``, or empty.
    """
    if static_file is None:
        return []
    try:
        make_static_varlist(
            static_file=static_file,
            return_none_if_no_mip_vars=options.strict_varlist,
            output_variable_list=variable_list,
            json_mip_table=mip_table
        )
    except OSError as exc:
        fre_logger.warning(
            'variable list creation failed for %s %s %s \nWith exception: %s',
            static_file, variable_list, mip_table, exc
        )
        return []
    return [(options.freq, None, component_name, variable_list, STATIC_DATA_SERIES_TYPE)]


def _ts_target_components(options: _VarlistOptions, entry: str, component_name: str,
                          variable_list: str, mip_table: str) -> list:
    """Write a component's time-series variable list for a table and return its target components.

    :param options: Shared variable list options.
    :param entry: pp component directory.
    :param component_name: pp component name.
    :param variable_list: Variable list path to write.
    :param mip_table: MIP table JSON path.
    :raises ValueError: If more than one frequency/chunk layout matches.
    :return: ``(freq, chunk_iso, component_name, variable_list, data_series_type)`` tuples.
    """
    layouts = _component_ts_layouts(entry, options.freq, options.chunk)
    if not layouts:
        fre_logger.debug('no matching time-series directories with netCDF files in %s, skipping',
                         entry)
        return []
    if len(layouts) > 1:
        layout_names = ', '.join(f'{layout_freq}/{layout_chunk}'
                                 for layout_freq, layout_chunk in layouts)
        raise ValueError(
            f'multiple frequency/chunk directories found for pp component {component_name}: '
            f'{layout_names}. Specify --freq and --chunk to select one.')

    target_components = []
    for component_freq, component_chunk in layouts:
        dir_targ = f'{entry}/ts/{component_freq}/{component_chunk}'
        try:
            make_simple_varlist(
                dir_targ=dir_targ,
                return_none_if_no_mip_vars=options.strict_varlist,
                output_variable_list=variable_list,
                json_mip_table=mip_table,
                check_freq=options.check_freq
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
    return target_components


def _table_target_components(options: _VarlistOptions, mip_table: str, table_name: str,
                             ppcompdirs: list, static_files: dict) -> list:
    """Write every pp component's variable list for a table and return its target components.

    :param options: Shared variable list options.
    :param mip_table: MIP table JSON path.
    :param table_name: MIP table name, e.g. 'Omon'.
    :param ppcompdirs: pp component entries.
    :param static_files: Each component directory's static file, when freq is 'static'.
    :return: ``(freq, chunk_iso, component_name, variable_list, data_series_type)`` tuples.
    """
    target_components = []
    for entry in ppcompdirs:
        component_name = Path(entry).name
        variable_list = _prepare_variable_list(options, table_name, component_name)
        if not Path(entry).is_dir():
            fre_logger.debug('entry %s is not a directory, skipping', entry)
            continue
        if options.static_mode:
            target_components += _static_target_components(
                options, static_files[entry], component_name, variable_list, mip_table)
        else:
            target_components += _ts_target_components(
                options, entry, component_name, variable_list, mip_table)
    return target_components


def _append_table_target_lines(lines: list, table_name: str, gridding: tuple,
                               target_components: list):
    """Append a table target's YAML lines for its target components with written variable lists.

    :param lines: YAML lines to append to.
    :param table_name: MIP table name, e.g. 'Omon'.
    :param gridding: ``(grid_label, grid_desc, nom_res)``.
    :param target_components: ``(freq, chunk_iso, component_name, variable_list, data_series_type)``
        tuples.
    """
    target_freqs = {component_freq for component_freq, *_ in target_components}
    table_freq = next(iter(target_freqs)) if len(target_freqs) == 1 else None
    appended_table_header = False
    for component_freq, component_chunk_iso, component_name, variable_list, data_series_type in target_components:
        appended_table_header = _append_target_component_lines(
            lines, appended_table_header, variable_list, table_name, table_freq, gridding,
            component_name, data_series_type, component_chunk_iso, component_freq)


def _write_yaml(output_yaml: str, lines: list):
    """Write the YAML lines to ``output_yaml``, replacing any existing file.

    :param output_yaml: Path to write the output CMOR YAML configuration.
    :param lines: YAML lines.
    """
    if Path(output_yaml).exists():
        Path(output_yaml).unlink()
    with open(output_yaml, 'w', encoding='utf-8') as out:
        out.write('\n'.join(lines))
    fre_logger.info('wrote CMOR YAML configuration to %s', output_yaml)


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

    _require_dir(pp_dir, 'pp_dir')
    _require_dir(mip_tables_dir, 'mip_tables_dir')
    if mip_era is None:
        mip_era = infer_mip_era(mip_tables_dir)
    exp_config_data = _read_exp_config(exp_config)
    grid = _value_or_config(grid, exp_config_data, 'grid_label', 'g999')
    calendar_type = _value_or_config(calendar_type, exp_config_data, 'calendar', 'noleap')
    gridding = (grid, exp_config_data.get('grid'), exp_config_data.get('nominal_resolution'))
    Path(varlist_dir).mkdir(parents=True, exist_ok=True)
    Path(output_yaml).parent.mkdir(parents=True, exist_ok=True)

    mip_tables = _gather_mip_tables(mip_tables_dir, mip_era)
    ppcompdirs = _discover_pp_components(pp_dir, pp_comp_glob)
    options = _VarlistOptions(varlist_dir=varlist_dir, era_upper=mip_era.upper(), freq=freq,
                              chunk=chunk, overwrite=overwrite, strict_varlist=strict_varlist,
                              check_freq=check_freq)
    _log_data_selection(options.static_mode, freq, chunk)
    static_files = _recall_static_files(ppcompdirs, dmget_bin) if options.static_mode else {}

    lines = _yaml_header_lines(calendar_type, mip_era, exp_config, pp_dir, mip_tables_dir, output_dir)
    for mip_table in sorted(mip_tables):
        table_name = Path(mip_table).stem.split('.')[0].split('_')[1]   # e.g. CMIP7_ocean
        fre_logger.info('processing mip_table = %s', table_name)
        target_components = _table_target_components(options, mip_table, table_name, ppcompdirs,
                                                      static_files)
        _append_table_target_lines(lines, table_name, gridding, target_components)

    _write_yaml(output_yaml, lines)
    return output_yaml
