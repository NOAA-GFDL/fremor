"""
Report building for ``fremor check``: the data-only unmapped / multiply-mapped / unknown-mapped
report for one MIP table, with CMIP7 multi-brand resolution and the optional per-variable
file checks. Nothing here prints; see ``render``.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from .._io import get_json_file_data
from ..cmor_constants import STATIC_FREQ
from ..brands import cmip7_brands, resolve_input_file_brand, split_cmip7_name
from ..pp_layout import is_static_component
from ..cmor_reduce import parse_varlist_value
from ..cmor_finder import mip_entry_frequency
from .coverage import file_is_offline, staging_status, time_coverage
from .discovery import ( component_input_dir, expected_output_prefixes, matching_input_files,
                         matching_output_files, output_status )
from .exp_config import grid_finding
from .findings import attrs_finding, ps_file_for, range_finding, vertical_dim_finding
from .mip_queries import ( mip_variable_field_values, mip_variable_is_lat_lon, mip_variable_range_bounds,
                           mip_variable_vertical_tokens )

fre_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _FileCheckInputs:
    """
    Table-wide inputs shared by the per-variable file checks of ``_build_files_report``.
    """

    output_files_index: Sequence[Path]
    dmls_bin: Optional[str]
    start: Optional[int]
    stop: Optional[int]
    ps_source: Optional[dict]
    ps_fallback: Optional[dict]
    grid_check: Optional[dict]


def _table_ps_source(pp_dir: str, table_target: dict, components_by_name: dict,
                     one_to_one_mapped: dict) -> Optional[dict]:
    """The table's own one-to-one-mapped ``ps``, which fremor run uses as the hybrid-sigma
    surface-pressure companion, as an {'indir', 'local_var'} source -- or None if there is none.

    :param pp_dir: the yaml's pp directory.
    :param table_target: the table target being checked.
    :param components_by_name: the table target's components, keyed by component name.
    :param one_to_one_mapped: {var: (component, GFDL diagnostic key)} one-to-one mappings.
    """
    if 'ps' not in one_to_one_mapped or one_to_one_mapped['ps'][0] not in components_by_name:
        return None
    ps_component_name, ps_key = one_to_one_mapped['ps']
    ps_indir = component_input_dir(pp_dir, table_target, components_by_name[ps_component_name])
    if ps_indir is None:
        return None
    return {'indir': str(ps_indir), 'local_var': ps_key}


def _files_report_targets(one_to_one_mapped: dict, multi_brand_mapped: Optional[dict],
                          explicit_brands: Optional[dict]) -> dict:
    """The variables to file-check, keyed by report name (branded when the brand is known),
    each with its (component, GFDL diagnostic key) source.

    :param one_to_one_mapped: {var: (component, GFDL diagnostic key)} one-to-one mappings.
    :param multi_brand_mapped: {var: [(component, key, brand), ...]}, see ``_split_multi_brand``.
    :param explicit_brands: {(component, key): brand} brands selected in the varlist.
    """
    targets = {}
    for var, source in one_to_one_mapped.items():
        brand = (explicit_brands or {}).get(source)
        targets[f'{var}_{brand}' if brand is not None else var] = source
    for var, sources in (multi_brand_mapped or {}).items():
        targets.update({f'{var}_{brand}': (comp, key) for comp, key, brand in sources})
    return targets


def _staging_entries(component: dict, files: list, inputs: _FileCheckInputs) -> dict:
    """The 'staging' and 'coverage' findings for one variable's input files.

    :param component: the variable's source component.
    :param files: the variable's input files within the run bounds.
    :param inputs: the table-wide file-check inputs.
    """
    companions = [] if is_static_component(component) else \
        [p for p in (ps_file_for(f, inputs.ps_source, inputs.ps_fallback) for f in files)
         if p is not None and p not in files]
    entries = {'staging': staging_status(files, inputs.dmls_bin, companion_files=companions)}
    if is_static_component(component):
        # a static file's fields are time-invariant, there is no time span to cover
        entries['coverage'] = {'status': 'static', 'first_date': None, 'last_date': None,
                               'years_covered': 0, 'missing_years': [],
                               'requested': [inputs.start, inputs.stop]}
    else:
        entries['coverage'] = time_coverage(files, inputs.start, inputs.stop)
    return entries


def _dims_entries(table_data: dict, var: str, mip_era: str, files: list, gfdl_key: str,
                  inputs: _FileCheckInputs) -> dict:
    """The 'dims' finding for one variable's input files, plus the 'grid' finding for a
    lat-lon variable when a grid check is requested.

    :param table_data: the MIP table's JSON data.
    :param var: the variable's (possibly branded) name in the table.
    :param mip_era: the MIP era.
    :param files: the variable's input files within the run bounds.
    :param gfdl_key: the variable's GFDL diagnostic key.
    :param inputs: the table-wide file-check inputs.
    """
    mip_vert_tokens = mip_variable_vertical_tokens(table_data, var, mip_era)
    entries = {'dims': vertical_dim_finding(mip_vert_tokens, files, inputs.ps_source,
                                            inputs.ps_fallback, local_var=gfdl_key)}
    if inputs.grid_check is not None and files and \
            mip_variable_is_lat_lon(table_data, var, mip_era):
        entries['grid'] = grid_finding(str(files[0]), gfdl_key,
                                       inputs.grid_check['grid_label'], inputs.grid_check['spec'])
    return entries


def _attrs_entry(table_data: dict, var: str, mip_era: str, files: list, gfdl_key: str) -> dict:
    """The 'attrs' finding (units and cell_methods vs. the MIP table) for one variable.

    :param table_data: the MIP table's JSON data.
    :param var: the variable's (possibly branded) name in the table.
    :param mip_era: the MIP era.
    :param files: the variable's input files within the run bounds.
    :param gfdl_key: the variable's GFDL diagnostic key.
    """
    mip_units = mip_variable_field_values(table_data, var, mip_era, 'units')
    mip_cell_methods = mip_variable_field_values(
        table_data, var, mip_era, 'cell_methods')
    return attrs_finding(mip_units, mip_cell_methods, files, local_var=gfdl_key)


def _build_files_report(table_data: dict, mip_era: str,
                        table_target: dict, pp_dir: str, one_to_one_mapped: dict,
                        check_staging: bool, check_dims: bool, check_output: bool = False,
                        check_attrs: bool = False, check_range: bool = False,
                        output_files_index: Sequence[Path] = (), dmls_bin: Optional[str] = None,
                        start: Optional[int] = None, stop: Optional[int] = None,
                        ps_fallback: Optional[dict] = None,
                        grid_check: Optional[dict] = None,
                        multi_brand_mapped: Optional[dict] = None,
                        explicit_brands: Optional[dict] = None) -> dict:
    """Per one-to-one-mapped variable, and per source of a CMIP7 multi-brand variable
    (`multi_brand_mapped`, see ``_split_multi_brand``) keyed by its branded name, so its MIP
    table lookups only see that brand's entry: staging status, vertical-dim consistency, units/
    cell_methods consistency, and/or actual-value range (all resolved straight from pp_dir),
    and/or whether CMOR has produced matching output (resolved from `output_files_index`, see
    ``index_output_files``). Only variables mapped from exactly one component are checked --
    unmapped variables have no files to look at, and multiply-mapped ones are already flagged
    as a mapping-hygiene issue by the coverage check above. `start`/`stop` (the yaml's own run
    bounds) restrict which chunks are even considered, matching what fremor yaml/stage would
    actually select for this run."""
    components_by_name = {
        comp['component_name']: comp for comp in table_target.get('target_components') or []
    }
    table_name = table_target['table_name']
    inputs = _FileCheckInputs(
        output_files_index=output_files_index, dmls_bin=dmls_bin, start=start, stop=stop,
        ps_source=_table_ps_source(pp_dir, table_target, components_by_name, one_to_one_mapped),
        ps_fallback=ps_fallback, grid_check=grid_check)
    targets = _files_report_targets(one_to_one_mapped, multi_brand_mapped, explicit_brands)

    files_report = {}
    for var, (component_name, gfdl_key) in sorted(targets.items()):
        component = components_by_name.get(component_name)
        if component is None:
            continue  # uncovered -- one_to_one_mapped is derived from these same components

        input_dir = component_input_dir(pp_dir, table_target, component)
        files = matching_input_files(input_dir, gfdl_key, start, stop)

        var_entry = {}
        if check_staging:
            var_entry.update(_staging_entries(component, files, inputs))
        if check_dims:
            var_entry.update(_dims_entries(table_data, var, mip_era, files, gfdl_key, inputs))
        if check_output:
            prefixes = expected_output_prefixes(table_data, var, table_name, mip_era)
            output_files = matching_output_files(output_files_index, prefixes, start, stop)
            var_entry['output'] = output_status(output_files)
        if check_attrs:
            var_entry['attrs'] = _attrs_entry(table_data, var, mip_era, files, gfdl_key)
        if check_range:
            bounds = mip_variable_range_bounds(table_data, var, mip_era)
            var_entry['range'] = range_finding(bounds, files, dmls_bin, local_var=gfdl_key)
        files_report[var] = var_entry

    return files_report


def _input_dir_brand(input_dir: Optional[Path], gfdl_key: str, var: str, table_data: dict,
                     reduce: Optional[str], start: Optional[int], stop: Optional[int],
                     dmls_bin: Optional[str]) -> Optional[str]:
    """The CMIP7 brand `gfdl_key`'s files in `input_dir` would be CMORized to as `var`, read
    from its first file in the run bounds -- or None if there is no such file, it is still
    offline (opening it could trigger a tape retrieval), or no single brand matches it."""
    files = matching_input_files(input_dir, gfdl_key, start, stop)
    if not files or file_is_offline(files[0], dmls_bin):
        return None
    try:
        return resolve_input_file_brand(files[0], gfdl_key, var, table_data, reduce)
    except (OSError, ValueError) as exc:
        fre_logger.debug('could not resolve the CMIP7 brand of %s in %s: %s',
                         gfdl_key, files[0], exc)
        return None


def _source_brand(table_data: dict, var: str, source: tuple, reduce: Optional[str],
                  pp_dir: str, table_target: dict, start: Optional[int], stop: Optional[int],
                  dmls_bin: Optional[str], brand_cache: dict) -> Optional[str]:
    """The CMIP7 brand of `var` that `source` -- a (component, GFDL diagnostic key) pair --
    would be CMORized to, or None if unknown. A variable with a single brand in the table
    needs no input file; otherwise the brand comes from the source's input data, memoized in
    `brand_cache` by input directory, key, variable, reduce method and run bounds."""
    brands = cmip7_brands(table_data, var)
    if len(brands) <= 1:
        return brands[0] if brands else None
    component_name, gfdl_key = source
    component = next((comp for comp in table_target.get('target_components') or []
                      if comp.get('component_name') == component_name), None)
    if component is None or (not is_static_component(component) and not component.get('chunk')):
        return None
    input_dir = component_input_dir(pp_dir, table_target, component)
    cache_key = (str(input_dir), gfdl_key, var, reduce, start, stop)
    if cache_key not in brand_cache:
        brand_cache[cache_key] = _input_dir_brand(input_dir, gfdl_key, var, table_data, reduce,
                                                  start, stop, dmls_bin)
    return brand_cache[cache_key]


def _split_multi_brand(multiply_mapped: dict, table_data: dict, reduce_by_source: dict,
                       pp_dir: Optional[str], table_target: Optional[dict], start: Optional[int],
                       stop: Optional[int], dmls_bin: Optional[str], brand_cache: dict,
                       explicit_brands: dict) -> tuple:
    """Move each CMIP7 variable in `multiply_mapped` whose sources all resolve to different
    brands (see ``_source_brand``) out of it, in place. Returns ({var: [(component, key,
    brand), ...]} for those, {var: [brand or None, ...]} for the remaining variables with at
    least one resolved brand)."""
    multi_brand_mapped, multiply_mapped_brands = {}, {}
    for var, entries in list(multiply_mapped.items()):
        brands = [
            explicit_brands.get(source) or (
                _source_brand(table_data, var, source, reduce_by_source.get(source), pp_dir,
                              table_target, start, stop, dmls_bin, brand_cache)
                if pp_dir is not None and table_target is not None else None
            )
            for source in entries
        ]
        if None not in brands and len(set(brands)) == len(brands):
            multi_brand_mapped[var] = [
                (comp, key, brand) for (comp, key), brand in zip(entries, brands)]
            del multiply_mapped[var]
        elif any(brands):
            multiply_mapped_brands[var] = brands
    return multi_brand_mapped, multiply_mapped_brands


def _reference_entries(table_data: dict, fixed_only: bool) -> dict:
    """The MIP table's variable entries to compare the varlists against.

    :param table_data: the MIP table's JSON data.
    :param fixed_only: if True, keep only entries with fixed (time-invariant) sampling.
    """
    reference_entries = table_data.get('variable_entry', {})
    if fixed_only:
        reference_entries = {key: entry for key, entry in reference_entries.items()
                             if mip_entry_frequency(entry)['sampling'] == 'fixed'}
    return reference_entries


def _parse_table_varlists(table_varlists: list, cmip7_entries: dict) -> tuple:
    """Parse one table's varlists. Returns (mapped: {cmip_var: [(component, gfdl_diag_key),
    ...]}, reduce_by_source: {(component, gfdl_diag_key): reduce method, see cmor_reduce},
    explicit_brands: {(component, gfdl_diag_key): selected CMIP7 brand}, invalid_entries:
    [values that are neither a name nor a valid {name, reduce} object]).

    :param table_varlists: the table's [(component, filename, varlist data), ...].
    :param cmip7_entries: for CMIP7, the MIP table's reference variable entries, whose branded
        names are split into variable and brand; empty otherwise.
    """
    mapped = defaultdict(list)
    reduce_by_source = {}
    explicit_brands = {}
    invalid_entries = []
    for component, _fname, data in table_varlists:
        for gfdl_key, value in data.items():
            try:
                cmip_var, reduce = parse_varlist_value(value)
            except ValueError as exc:
                invalid_entries.append({'component': component, 'local_key': gfdl_key,
                                        'error': str(exc)})
                continue
            if cmip_var:
                if cmip_var in cmip7_entries:
                    cmip_var, brand = split_cmip7_name(cmip_var)
                    if brand is not None:
                        explicit_brands[(component, gfdl_key)] = brand
                mapped[cmip_var].append((component, gfdl_key))
                if reduce is not None:
                    reduce_by_source[(component, gfdl_key)] = reduce
    return mapped, reduce_by_source, explicit_brands, invalid_entries


def _optional_report_keys(multi_brand_mapped: dict, multiply_mapped_brands: dict,
                          invalid_entries: list, one_to_one_mapped: dict,
                          reduce_by_source: dict) -> dict:
    """The report keys only present when there is something to say, so reports for plain
    varlists are unchanged.

    :param multi_brand_mapped: see ``_split_multi_brand``.
    :param multiply_mapped_brands: see ``_split_multi_brand``.
    :param invalid_entries: unparseable varlist values, see ``_parse_table_varlists``.
    :param one_to_one_mapped: {var: (component, GFDL diagnostic key)} one-to-one mappings.
    :param reduce_by_source: {(component, GFDL diagnostic key): reduce method}.
    """
    optional = {}
    if multi_brand_mapped:
        optional['multi_brand_mapped'] = multi_brand_mapped
    if multiply_mapped_brands:
        optional['multiply_mapped_brands'] = multiply_mapped_brands
    if invalid_entries:
        optional['invalid_entries'] = invalid_entries
    reduced = {var: reduce_by_source[source] for var, source in one_to_one_mapped.items()
               if source in reduce_by_source}
    if reduced:
        optional['reduce'] = reduced
    return optional


def build_table_report(table_path: str, mip_era: str, varlists_by_table: dict,
                       show_mapped: bool = False,
                       pp_dir: Optional[str] = None, table_target: Optional[dict] = None,
                       check_staging: bool = False, check_dims: bool = False,
                       check_output: bool = False, check_attrs: bool = False,
                       check_range: bool = False, output_files_index: Sequence[Path] = (),
                       dmls_bin: Optional[str] = None,
                       start: Optional[int] = None, stop: Optional[int] = None,
                       ps_fallback: Optional[dict] = None,
                       grid_check: Optional[dict] = None,
                       brand_cache: Optional[dict] = None,
                       fixed_only: Optional[bool] = None) -> dict:
    """Build the unmapped / multiply-mapped / unknown-mapped report for one MIP table.

    For CMIP7 with `pp_dir` and `table_target` given, a variable mapped from several sources
    is moved from 'multiply_mapped' to 'multi_brand_mapped' ({var: [(component, key, brand),
    ...]}) when every source resolves to a different brand (see ``_source_brand``); the
    variables left multiply-mapped get each source's brand, or None if unresolved, under
    'multiply_mapped_brands' ({var: [brand, ...]}, in 'multiply_mapped' entry order). Both
    keys are only present when non-empty. Pass the same `brand_cache` dict across calls to
    avoid re-reading input files. Static table targets are compared only against fixed entries
    unless `fixed_only` says otherwise."""
    table_name = Path(table_path).stem.split('.')[0].split('_')[1]
    if fixed_only is None:
        fixed_only = (table_target or {}).get('freq') == STATIC_FREQ
    table_data = get_json_file_data(table_path)
    reference_entries = _reference_entries(table_data, fixed_only)
    is_cmip7 = mip_era.lower() == 'cmip7'
    reference_vars = ({split_cmip7_name(key)[0] for key in reference_entries}
                      if is_cmip7 else set(reference_entries))
    mapped, reduce_by_source, explicit_brands, invalid_entries = _parse_table_varlists(
        varlists_by_table.get(table_name, []), reference_entries if is_cmip7 else {})

    unmapped = sorted(reference_vars - set(mapped))
    multiply_mapped = {
        var: sorted(entries) for var, entries in mapped.items() if len(entries) > 1
    }
    multi_brand_mapped, multiply_mapped_brands = {}, {}
    if is_cmip7 and multiply_mapped and (explicit_brands or
                                         (pp_dir is not None and table_target is not None)):
        multi_brand_mapped, multiply_mapped_brands = _split_multi_brand(
            multiply_mapped, table_data, reduce_by_source, pp_dir, table_target, start, stop,
            dmls_bin, {} if brand_cache is None else brand_cache, explicit_brands)

    unknown_mapped = sorted(set(mapped) - reference_vars)
    one_to_one_mapped = {
        var: entries[0] for var, entries in mapped.items()
        if len(entries) == 1 and var in reference_vars
    }

    report_entry = {
        'table_name': table_name,
        'reference_var_count': len(reference_vars),
        'unmapped': unmapped,
        'multiply_mapped': multiply_mapped,
        'unknown_mapped': unknown_mapped,
    }
    report_entry.update(_optional_report_keys(multi_brand_mapped, multiply_mapped_brands,
                                              invalid_entries, one_to_one_mapped,
                                              reduce_by_source))
    if show_mapped:
        report_entry['one_to_one_mapped'] = one_to_one_mapped

    any_files_check = (
        check_staging or check_dims or check_output or check_attrs or check_range
    )
    if any_files_check and pp_dir is not None and table_target is not None:
        report_entry['files'] = _build_files_report(
            table_data, mip_era, table_target, pp_dir, one_to_one_mapped,
            check_staging, check_dims, check_output, check_attrs, check_range,
            output_files_index, dmls_bin, start, stop, ps_fallback, grid_check,
            multi_brand_mapped=multi_brand_mapped, explicit_brands=explicit_brands
        )

    return report_entry


# report key holding the experiment-config findings, alongside the per-table entries
EXP_CONFIG_REPORT_KEY = '_exp_config'
