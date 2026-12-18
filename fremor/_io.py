"""
Reading fremor's input documents: JSON files (MIP tables, experiment configs, variable lists)
and the self-contained CMOR YAML written by ``fremor config``.
"""

import json
import logging
import os
from pathlib import Path
from typing import Optional

import yaml

fre_logger = logging.getLogger(__name__)


def check_path_existence(some_path: str):
    """
    Check if the given path exists, raising FileNotFoundError if not.

    :param some_path: A string representing a filesystem path (relative or absolute).
    :type some_path: str
    :raises FileNotFoundError: If the path does not exist.
    """
    if not Path(some_path).exists():
        raise FileNotFoundError(f'does not exist:  {some_path}')


def get_json_file_data( json_file_path: Optional[str] = None) -> dict:
    """
    Load and return the contents of a JSON file.

    :param json_file_path: Path to the JSON file.
    :type json_file_path: str
    :raises FileNotFoundError: If the file cannot be opened.
    :return: Parsed data from the JSON file.
    :rtype: dict
    """
    try:
        with open(json_file_path, 'r', encoding='utf-8') as json_config_file:
            return json.load(json_config_file)
    except FileNotFoundError:
        fre_logger.error(
            'ERROR: a file was not found at json_file_path.\n'
            '       json_file_path = %s', json_file_path
        )
        raise
    except json.JSONDecodeError:
        fre_logger.error(
            'ERROR: json file at %s likely has a syntax error', json_file_path
        )
        raise
    except Exception:
        fre_logger.error(
            'unknown exception'
        )
        raise


def load_cmor_yaml(yamlfile: str) -> dict:
    """
    Load a self-contained CMOR YAML file, as written by ``cmor_config_subtool`` (``fremor
    config``), and return the resolved directories/table_targets that downstream tools
    (``fremor check``, ``fremor map``) need -- so they can derive pp_dir, the MIP tables
    directory, the MIP era, and each component's variable_list path straight from the yaml
    instead of requiring all of that to be passed as separate flags.

    :param yamlfile: Path to a CMOR YAML file produced by ``fremor config``.
    :type yamlfile: str
    :raises FileNotFoundError: If yamlfile, its pp_dir, or its table_dir do not exist.
    :raises ValueError: If yamlfile has no top-level ``cmor`` mapping.
    :return: dict with keys ``mip_era``, ``pp_dir``, ``mip_tables_dir``, ``outdir`` (the
        CMORized-output root, as written in the yaml -- None if absent, and never checked for
        existence here since a run may simply not have happened yet), ``table_targets``,
        ``start``/``stop`` (the run's year bounds, as written in the yaml -- None if absent),
        ``exp_json`` (the experiment configuration path, env vars expanded -- None if absent),
        ``yaml_doc`` (the fully parsed yaml document, for callers that need to write changes
        -- e.g. a disabled flag toggled in ``fremor map`` -- back to ``yamlfile``).
    :rtype: dict
    """
    if not Path(yamlfile).is_file():
        raise FileNotFoundError(f'yamlfile does not exist: {yamlfile}')

    with open(yamlfile, 'r', encoding='utf-8') as handle:
        yaml_doc = yaml.safe_load(handle)

    if not isinstance(yaml_doc, dict) or 'cmor' not in yaml_doc:
        raise ValueError(
            f"invalid CMOR YAML file '{yamlfile}': expected a top-level mapping "
            "containing a 'cmor' section.")
    cmor_yaml_dict = yaml_doc['cmor']
    directories = cmor_yaml_dict.get('directories') or {}

    pp_dir = os.path.expandvars(directories['pp_dir'])
    if not Path(pp_dir).is_dir():
        raise FileNotFoundError(f'pp_dir from yamlfile does not exist: {pp_dir}')

    mip_tables_dir = os.path.expandvars(directories['table_dir'])
    if not Path(mip_tables_dir).is_dir():
        raise FileNotFoundError(f'mip_tables_dir from yamlfile does not exist: {mip_tables_dir}')

    outdir = directories.get('outdir')
    if outdir is not None:
        outdir = os.path.expandvars(outdir)

    return {
        'mip_era': cmor_yaml_dict['mip_era'],
        'pp_dir': pp_dir,
        'mip_tables_dir': mip_tables_dir,
        'outdir': outdir,
        'table_targets': cmor_yaml_dict.get('table_targets') or [],
        'start': cmor_yaml_dict.get('start'),
        'stop': cmor_yaml_dict.get('stop'),
        'exp_json': (os.path.expandvars(cmor_yaml_dict['exp_json'])
                     if cmor_yaml_dict.get('exp_json') else None),
        'yaml_doc': yaml_doc,
    }
