"""Bounded presentation settings, independent of assignments and permissions."""
from dataclasses import asdict, dataclass
import json
import math
import re

from nicegui_app.utils.colors import hex_color

BUILT_INS = ("classic_blue", "monochrome_print")

PALETTE_KEYS = ('title', 'subtitle', 'header', 'label', 'body', 'edge', 'ink', 'line', 'white')
CLASSIC_PALETTE = tuple(zip(PALETTE_KEYS, (
    '#173B57', '#EAF2F8', '#245B86', '#EAF2F8', '#F7FAFC', '#F5F8FB', '#173B57', '#C8D6E2', '#FFFFFF')))
MONOCHROME_PALETTE = tuple(zip(PALETTE_KEYS, (
    '#252525', '#F0F0F0', '#4B4B4B', '#F2F2F2', '#FFFFFF', '#FFFFFF', '#202020', '#BBBBBB', '#FFFFFF')))
FONT_FAMILIES = ('Carlito', 'Arial', 'Calibri', 'Noto Sans CJK HK')


def _text(value, limit, *, optional=False):
    if (type(value) is not str or len(value) > limit or (not optional and not value.strip())
            or any(ord(char) < 32 and char not in '\n\t' for char in value)):
        raise ValueError('Use readable text within the supported length.')
    return value


@dataclass(frozen=True)
class RosterExportProfile:
    profile_id: str = 'classic_blue'
    name: str = 'Classic Blue'
    title: str = ''  # Empty means the title saved with this roster.
    heading: str = 'Duty / Location'
    sheet_name: str = '值班表'
    language: str = 'en'
    font_family: str = 'Carlito'
    cjk_fallback: str = 'Noto Sans CJK HK'
    title_size: float = 18
    subtitle_size: float = 12
    body_size: float = 11
    title_bold: bool = True
    subtitle_bold: bool = True
    heading_bold: bool = True
    label_bold: bool = True
    name_bold: bool = False
    name_alignment: str = 'center'
    label_alignment: str = 'left'
    vertical_alignment: str = 'center'
    wrap_text: bool = True
    palette: tuple[tuple[str, str], ...] = CLASSIC_PALETTE
    border_mode: str = 'outer'
    border_style: str = 'thin'
    label_width: float = 30
    date_width: float = 18
    title_height: float = 30
    subtitle_height: float = 22
    spacer_height: float = 15
    heading_height: float = 28
    row_height: float = 30
    visible_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    show_inactive_rows: bool = True
    row_order: tuple[str, ...] = ()
    row_labels: tuple[tuple[str, str], ...] = ()
    grouping: str = 'none'
    weekday_style: str = 'full'
    date_style: str = 'day_month'
    subtitle_style: str = 'long'
    paper_size: str = 'A4'
    orientation: str = 'landscape'
    fit_width: bool = True
    dates_per_page: int = 5
    repeat_headers: bool = True
    margins: tuple[float, ...] = (.7, .7, .75, .75, .3, .3)  # left/right/top/bottom/header/footer, inches

    def __post_init__(self):
        if type(self.profile_id) is not str or re.fullmatch('[a-z][a-z0-9_-]{0,63}', self.profile_id) is None:
            raise ValueError('Use a stable export-profile identifier.')
        for field, limit, optional in (('name', 80, False), ('title', 160, True), ('heading', 80, False), ('sheet_name', 31, False)):
            _text(getattr(self, field), limit, optional=optional)
        if re.search(r'[\\/*?:\[\]]', self.sheet_name) or self.sheet_name.startswith("'") or self.sheet_name.endswith("'"):
            raise ValueError('Use a valid worksheet name without reserved characters.')
        choices = {'language': ('en', 'zh-HK'), 'font_family': FONT_FAMILIES,
            'cjk_fallback': ('Noto Sans CJK HK',), 'name_alignment': ('left', 'center', 'right'),
            'label_alignment': ('left', 'center', 'right'), 'vertical_alignment': ('top', 'center', 'bottom'),
            'border_mode': ('outer', 'grid', 'none'), 'border_style': ('thin', 'medium'),
            'grouping': ('none', 'duty'), 'weekday_style': ('full', 'short'),
            'date_style': ('day_month', 'iso'), 'subtitle_style': ('long', 'iso'),
            'paper_size': ('A4', 'A3', 'Letter'), 'orientation': ('landscape', 'portrait')}
        for field, options in choices.items():
            if getattr(self, field) not in options:
                raise ValueError(f'Choose a supported {field.replace("_", " ")}.')
        for field in ('title_bold', 'subtitle_bold', 'heading_bold', 'label_bold', 'name_bold',
                      'wrap_text', 'show_inactive_rows', 'fit_width', 'repeat_headers'):
            if type(getattr(self, field)) is not bool:
                raise ValueError('Choose an explicit presentation option.')
        for field, low, high in (('title_size', 10, 36), ('subtitle_size', 8, 24), ('body_size', 8, 20),
                ('label_width', 12, 80), ('date_width', 8, 40), ('title_height', 20, 100),
                ('subtitle_height', 16, 80), ('spacer_height', 0, 40), ('heading_height', 20, 100), ('row_height', 20, 180)):
            value = getattr(self, field)
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'{field.replace("_", " ")} must be between {low} and {high}.')
        for field in ('visible_weekdays', 'row_order', 'row_labels', 'palette', 'margins'):
            value = getattr(self, field)
            if not isinstance(value, (tuple, list)):
                raise ValueError('Use structured presentation choices.')
            object.__setattr__(self, field, tuple(tuple(item) if isinstance(item, list) else item for item in value))
        if (not self.visible_weekdays or len(set(self.visible_weekdays)) != len(self.visible_weekdays)
                or any(type(day) is not int or not 0 <= day <= 6 for day in self.visible_weekdays)):
            raise ValueError('Select at least one distinct weekday.')
        if len(self.row_order) > 100 or len(set(self.row_order)) != len(self.row_order):
            raise ValueError('Use a distinct duty order.')
        for identity in self.row_order:
            _text(identity, 100)
        if len(self.row_labels) > 100 or any(not isinstance(pair, tuple) or len(pair) != 2 for pair in self.row_labels):
            raise ValueError('Use duty identity and display-label pairs.')
        if len({pair[0] for pair in self.row_labels}) != len(self.row_labels):
            raise ValueError('Each duty can have one label override.')
        for identity, label in self.row_labels:
            _text(identity, 100); _text(label, 160)
        if len(self.palette) != len(PALETTE_KEYS) or any(not isinstance(pair, tuple) or len(pair) != 2 for pair in self.palette):
            raise ValueError('Use the supported presentation palette.')
        colors = dict(self.palette)
        if set(colors) != set(PALETTE_KEYS):
            raise ValueError('Provide every supported palette color once.')
        object.__setattr__(self, 'palette', tuple((key, hex_color(colors[key])) for key in PALETTE_KEYS))
        if (len(self.margins) != 6 or any(type(value) not in (int, float) or not math.isfinite(value)
                or not 0 <= value <= 2 for value in self.margins)):
            raise ValueError('Use six page margins between zero and two inches.')
        if type(self.dates_per_page) is not int or not 1 <= self.dates_per_page <= 31:
            raise ValueError('Choose one to 31 dates per printed page.')


def built_in_profile(profile_id='classic_blue'):
    if profile_id == 'classic_blue':
        return RosterExportProfile()
    if profile_id == 'monochrome_print':
        return RosterExportProfile(profile_id=profile_id, name='Monochrome Print', palette=MONOCHROME_PALETTE)
    raise ValueError('The built-in export profile does not exist.')


def profile_id(value):
    if type(value) is not str or (value not in BUILT_INS and re.fullmatch(r"custom-[0-9a-f]{32}", value) is None):
        raise ValueError("Choose an existing export profile.")
    return value


def profile_number(value, *, zero=False):
    minimum = 0 if zero else 1
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("Choose the reviewed export profile version.")
    return value


@dataclass(frozen=True)
class ExportProfileRevision:
    profile: RosterExportProfile
    version: int
    archived: bool = False

    @property
    def built_in(self):
        return self.profile.profile_id in BUILT_INS


@dataclass(frozen=True)
class ExportProfileCatalogSnapshot:
    profiles: tuple[ExportProfileRevision, ...]
    default_id: str
    default_revision: int


def builtin_export_profile(identity):
    return ExportProfileRevision(built_in_profile(profile_id(identity)), 1)


def profile_to_dict(profile):
    if type(profile) is not RosterExportProfile:
        raise ValueError('Use a validated roster export profile.')
    return {'schemaVersion': 1, **asdict(profile)}


def profile_from_dict(value):
    if type(value) is not dict or value.get('schemaVersion') != 1 or type(value.get('schemaVersion')) is not int:
        raise ValueError('Unsupported export-profile schema.')
    values = {key: item for key, item in value.items() if key != 'schemaVersion'}
    if set(values) != set(RosterExportProfile.__dataclass_fields__):
        raise ValueError('Unsupported or missing export-profile fields.')
    try:
        return RosterExportProfile(**values)
    except (TypeError, KeyError) as error:
        raise ValueError('Invalid export-profile settings.') from error


def encode_profile(profile):
    return json.dumps(profile_to_dict(profile), ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def decode_profile(document):
    if type(document) is not str or len(document) > 65536:
        raise ValueError('Use a bounded export-profile document.')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate export-profile field.')
            result[key] = value
        return result
    try:
        return profile_from_dict(json.loads(document, object_pairs_hook=unique))
    except (RecursionError, TypeError) as error:
        raise ValueError('Invalid export-profile document.') from error
