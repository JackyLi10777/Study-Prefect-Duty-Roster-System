"""Shared canonical color values for export contracts."""
import re


def hex_color(value: str) -> str:
    if type(value) is not str or re.fullmatch(r"#[0-9a-fA-F]{6}", value) is None:
        raise ValueError("Use a six-digit hexadecimal color, such as #147E76.")
    return value.upper()
