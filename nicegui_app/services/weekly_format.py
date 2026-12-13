"""Read-only cell formatting from the owner's sanitized, versioned XML master."""
from functools import lru_cache
import hashlib
import json
import re
from pathlib import Path
import xml.etree.ElementTree as E

ROOT=Path(__file__).resolve().parents[1]/'assets/roster_templates'
PRESET='sing_yin_regular_weekly_v1'
ASSIGNED_NAME_STYLE_CELL = 'B5'
N={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


_TEMPLATE_PARTS = {part: f"{PRESET}.{part}.xml" for part in ("sheet", "styles")}
_TEMPLATE_LIMIT = 64 * 1024


def _read_bounded(path):
    with path.open("rb") as stream:
        data = stream.read(_TEMPLATE_LIMIT + 1)
    if len(data) > _TEMPLATE_LIMIT:
        raise ValueError("Weekly template exceeds the size limit.")
    return data


def _unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError("Duplicate weekly template field.")
        fields[name] = value
    return fields


def template_bytes(part):
    """Read a fixed part from the installed, source-bound formatting preset."""
    if part not in _TEMPLATE_PARTS:
        raise ValueError("Unknown weekly template part.")
    metadata = json.loads(_read_bounded(ROOT / f"{PRESET}.json"), object_pairs_hook=_unique_fields)
    hashes = metadata["sheets"]
    if metadata["preset"] != PRESET or set(hashes) != set(_TEMPLATE_PARTS.values()):
        raise ValueError("Weekly template metadata differs from the preset.")
    name = _TEMPLATE_PARTS[part]
    data = _read_bounded(ROOT / name)
    if hashlib.sha256(data).hexdigest() != hashes[name]:
        raise ValueError("Weekly template digest differs.")
    text = data.decode("utf-8")
    if "\x00" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
        raise ValueError("Weekly template declarations are forbidden.")
    return data


def template_xml(part):
    # Only fixed, bounded, digest-checked UTF-8 parts without DTDs or entities.
    return E.fromstring(template_bytes(part).decode("utf-8"))  # nosec B314


@lru_cache(maxsize=1)
def _master():
    return template_xml("sheet"), template_xml("styles")


def cell_format(address):
    sheet,styles=_master()
    cell=next(c for c in sheet.findall('.//s:c',N) if c.attrib['r']==address)
    xf=styles.find('s:cellXfs',N)[int(cell.attrib['s'])]
    font=styles.find('s:fonts',N)[int(xf.attrib['fontId'])]
    fill=styles.find('s:fills',N)[int(xf.attrib['fillId'])].find('s:patternFill',N)
    assert fill.attrib['patternType']=='solid'
    color=lambda e:'#'+e.attrib['rgb'][-6:]
    border=styles.find('s:borders',N)[int(xf.attrib['borderId'])]
    edges=[]
    for edge in ('left','right','top','bottom'):
        item=border.find('s:'+edge,N)
        if item is not None and 'style' in item.attrib:
            if item.attrib['style']!='thin':raise ValueError('Unsupported template border.')
            edges.append((edge,color(item.find('s:color',N))))
    return dict(background=color(fill.find('s:fgColor',N)),color=color(font.find('s:color',N)),
        size=float(font.find('s:sz',N).attrib['val']),
        weight='semibold' if font.find('s:b',N) is not None else 'regular',edges=tuple(edges))
