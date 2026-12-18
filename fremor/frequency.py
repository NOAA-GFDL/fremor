"""
Conversions between FRE-bronx, ISO8601 and MIP-table chunk/frequency strings.
"""

import json
import logging
import re
from typing import Optional

from .cmor_constants import STATIC_FREQ

fre_logger = logging.getLogger(__name__)


def iso_to_bronx_chunk(cmor_chunk_in: str) -> str:
    """
    Convert an ISO8601 duration string (e.g., 'P5Y') to FRE-bronx-style chunk string (e.g., '5yr').

    :param cmor_chunk_in: ISO8601 formatted string representing a time interval (must start with 'P' and end with 'Y').
    :type cmor_chunk_in: str
    :raises ValueError: If the input does not follow the expected ISO format.
    :return: FRE-bronx chunk string.
    :rtype: str
    """
    fre_logger.debug('cmor_chunk_in = %s', cmor_chunk_in)
    if cmor_chunk_in[0] == 'P' and cmor_chunk_in[-1] == 'Y':
        bronx_chunk = f'{cmor_chunk_in[1:-1]}yr'
    else:
        raise ValueError('problem with converting to bronx chunk from the cmor chunk. check cmor_yamler.py')
    fre_logger.debug('bronx_chunk = %s', bronx_chunk)
    return bronx_chunk


def bronx_to_iso_chunk(chunk: str) -> str:
    """
    Convert FRE-bronx chunk syntax like ``5yr`` to ISO8601 syntax like ``P5Y``. An ISO8601 chunk
    is passed through. Only year-based chunks are handled, the only shape ``fremor config`` emits.

    :param chunk: FRE-bronx or ISO8601 chunk string.
    :type chunk: str
    :raises ValueError: If the chunk is neither.
    :return: ISO8601 chunk string.
    :rtype: str
    """
    if chunk.startswith('P') and chunk.endswith('Y'):
        return chunk
    match = re.fullmatch(r'(\d+)yr', str(chunk))
    if match is None:
        raise ValueError(f'chunk must be ISO8601 like P5Y or bronx-style like 5yr, got {chunk}')
    return f'P{match.group(1)}Y'


def conv_mip_to_bronx_freq(cmor_table_freq: str) -> Optional[str]:
    """
    Convert a MIP table frequency string to its FRE-bronx equivalent using a lookup table.

    :param cmor_table_freq: Frequency string as found in a MIP table (e.g., 'mon', 'day', 'yr', etc.).
    :type cmor_table_freq: str
    :raises KeyError: If the frequency string is not recognized as valid.
    :return: FRE-bronx frequency string, or None if not mappable.
    :rtype: str or None
    """
    cmor_to_bronx_dict = {
        '1hr'    : '1hr',
        '1hrCM'  : None,
        '1hrPt'  : None,
        '3hr'    : '3hr',
        '3hrPt'  : None,
        '6hr'    : '6hr',
        '6hrPt'  : None,
        'day'    : 'daily',
        'dec'    : None,
        'fx'     : STATIC_FREQ,
        'mon'    : 'monthly',
        'monC'   : None,
        'monPt'  : None,
        'subhrPt': None,
        'yr'     : 'annual',
        'yrPt'   : None
    }
    bronx_freq = cmor_to_bronx_dict.get(cmor_table_freq)
    if bronx_freq is None:
        fre_logger.warning('MIP table frequency = %s does not have a FRE-bronx equivalent', cmor_table_freq)
    if cmor_table_freq not in cmor_to_bronx_dict:
        raise KeyError(f'MIP table frequency = {cmor_table_freq} is not a valid MIP frequency')
    return bronx_freq


def conv_bronx_to_cmip7_freq(bronx_freq: str) -> str:
    """
    Convert a FRE-bronx frequency string to the CMIP7 ``frequency`` dataset attribute. CMIP7
    tables carry no frequency, so CMOR takes it from the dataset instead.

    :param bronx_freq: FRE-bronx frequency, e.g. 'monthly', 'daily'. A CMIP7 frequency, e.g.
        'mon', is passed through.
    :type bronx_freq: str
    :raises ValueError: If the frequency has no CMIP7 equivalent.
    :return: CMIP7 frequency string, e.g. 'mon'.
    :rtype: str
    """
    bronx_to_cmip7_dict = {
        '1hr'      : '1hr',
        '3hr'      : '3hr',
        '6hr'      : '6hr',
        'daily'    : 'day',
        'monthly'  : 'mon',
        'annual'   : 'yr',
        STATIC_FREQ: 'fx'
    }
    if bronx_freq in bronx_to_cmip7_dict.values():
        return bronx_freq
    if bronx_freq not in bronx_to_cmip7_dict:
        raise ValueError(f'frequency = {bronx_freq} has no CMIP7 equivalent')
    return bronx_to_cmip7_dict[bronx_freq]


def get_bronx_freq_from_mip_table(json_table_config: str) -> str:
    """
    Extract the frequency of data from a CMIP MIP table (JSON), returning its FRE-bronx equivalent.

    :param json_table_config: Path to a JSON MIP table file with 'variable_entry' metadata.
    :type json_table_config: str
    :raises KeyError: If the frequency cannot be found or mapped.
    :return: FRE-bronx frequency string.
    :rtype: str
    """
    table_freq = None
    with open(json_table_config, 'r', encoding='utf-8') as table_config_file:
        table_config_data = json.load(table_config_file)
        for var_entry in table_config_data['variable_entry']:
            try:
                table_freq = table_config_data['variable_entry'][var_entry]['frequency']
                break
            except Exception as exc:
                raise KeyError('no frequency in table under variable_entry. this may be a CMIP7 table.') from exc

    bronx_freq = conv_mip_to_bronx_freq(table_freq)
    return bronx_freq
