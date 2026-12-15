"""Match a school list locally. Columns may move, student records never cross rows."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
import re
import unicodedata

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from roster_policy import is_chinese_display_name

from nicegui_app.member_identity import normalize_member_email
from nicegui_app.utils.prefect_file_import import (
    PrefectFileImportError, _clean_cell, _decode_csv, _normalize_header, open_prefect_sheet,
)
from nicegui_app.utils.prefect_import_limits import (
    MAX_IMPORT_ROWS, check_import_bytes, check_import_column_count,
)

FIELDS = ('name', 'class', 'email')
_HEADERS = {
    'name': ('中文姓名', '姓名', '名字', '學生姓名', '中文名', '學生中文姓名', '風紀姓名',
             '姓名中文', '中文全名', 'namezh', 'name', 'studentname', 'chinesename', 'namechinese',
             'nameinchinese', 'studentchinesename', 'studentnamechinese', '中文姓名chinesename'),
    'class': ('班別', '班级', '班別class', '班級', '班', '所屬班別', 'class', 'classname', 'formclass', 'studentclass'),
    'email': ('學校電郵', '電郵', '電郵地址', '校內電郵', '學生電郵', '校內電郵地址', '電子郵件',
              '學校電郵地址', '電子郵箱', 'email', 'emailaddress', 'schoolemail', 'schoolemailaddress',
              'studentemail', 'studentemailaddress', 'schoolaccount', 'mail', 'emailschool',
              '電郵地址學校', '校內電郵schoolemail'),
}


def _heading(value):
    text = _normalize_header(unicodedata.normalize('NFKC', value))
    return next((field for field, labels in _HEADERS.items() if text in labels), None)


def _class(value):
    text = re.sub(r'[\s.-]+', '', unicodedata.normalize('NFKC', value).upper())
    match = re.fullmatch(r'(?:FORM|F|中)?([3-6])([A-Z])班?', text)
    return ''.join(match.groups()) if match else ''


_SCHOOL_ADDRESS = re.compile(r'[a-z0-9][a-z0-9._+-]*@syss\.edu\.hk')


def _email(value):
    try:
        return normalize_member_email(value)
    except ValueError:
        return ''


def _kind(value):
    if '@' in value:
        return 'email'
    if _class(value):
        return 'class'
    if is_chinese_display_name(value) and not _heading(value):
        return 'name'
    return None


@dataclass(frozen=True)
class StudentRow:
    number: int
    name: str
    class_name: str
    email: str

    def issue(self):
        if not is_chinese_display_name(self.name) or _heading(self.name):
            return 'invalid_name'
        if not self.class_name or self.class_name != _class(self.class_name):
            return 'invalid_class'
        if (not self.email or self.email != _email(self.email)
                or not _SCHOOL_ADDRESS.fullmatch(self.email)):
            return 'invalid_email'
        return None


@dataclass(frozen=True)
class SchoolList:
    sheets: tuple[str, ...]
    selected: str | None
    headings: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]
    columns: dict[str, int]
    per_row: bool

    def align(self, columns=None):
        """A manual column choice is authoritative; never make a second guess."""
        positions = self.columns if columns is None else columns
        automatic = columns is None and self.per_row
        if not automatic and (set(positions) != set(FIELDS) or len(set(positions.values())) != 3
                              or any(type(i) is not int or not 0 <= i < len(self.headings) for i in positions.values())):
            raise PrefectFileImportError('choose_columns', 'Choose three distinct columns.')
        result = []
        for number, values in self.rows:
            if automatic:
                positions = {_kind(v): i for i, v in enumerate(values)}
            name, group, address = (values[positions[k]] for k in FIELDS)
            result.append(StudentRow(number, name, _class(group) or group, _email(address) or address))
        return tuple(result)


def _detect(rows, sheets, selected):
    # Only skip a short, single-cell title above a recognisable header.
    first = 0
    while first < min(4, len(rows) - 1) and sum(bool(v) for v in rows[first][1]) == 1:
        value = next(v for v in rows[first][1] if v)
        if '@' in value or _class(value):
            break
        first += 1
    labels = tuple(_heading(v) for v in rows[first][1])
    has_header = (len(set(labels) - {None}) >= 2 or
                  any(labels) and not any(_kind(v) in ('class', 'email') for v in rows[first][1]))
    header = rows[first][1] if has_header else ()
    data = rows[first + 1:] if has_header else rows
    if not data:
        raise PrefectFileImportError('no_data_rows', 'The list contains no students.')
    if len(data) > MAX_IMPORT_ROWS:
        raise PrefectFileImportError('too_many_rows', 'The list is too long.')
    width = max(len(header), max(len(values) for _, values in data))
    padded = tuple((n, values + ('',) * (width - len(values))) for n, values in data)
    headings = header + ('',) * (width - len(header))
    kinds = [tuple(_kind(v) for v in values) for _, values in padded]
    columns = {}
    for field in FIELDS:
        named = [i for i, name in enumerate(headings) if _heading(name) == field]
        candidates = []
        for i in range(width):
            matches = sum(k[i] == field for k in kinds)
            if matches and 2 * matches > sum(bool(v[i]) for _, v in padded):
                candidates.append(i)
        # Prefer a specific label when several columns look alike. A contradicting
        # column with valid data is resolved by the reviewer.
        if len(named) == 1 and (not candidates or named[0] in candidates):
            columns[field] = named[0]
        elif len(candidates) == 1 and (not named or candidates[0] in named):
            columns[field] = candidates[0]
        elif field == 'email' and len(candidates) > 1 and len(named) != 1:
            school = [i for i in candidates if any(_SCHOOL_ADDRESS.fullmatch(_email(v[i])) for _, v in padded)]
            if len(school) == 1 and (not named or school[0] in named):
                columns[field] = school[0]
    # Some copied lists put e.g. the class first on only a few lines.
    per_row = (width == 3 and all(set(k) == set(FIELDS) for k in kinds)
               and (len(set(kinds)) > 1 or len(columns) != 3))
    return SchoolList(sheets, selected, headings, padded, columns, per_row)


class WorksheetProblem(PrefectFileImportError):
    def __init__(self, error, sheets, selected):
        super().__init__(error.code, str(error))
        self.sheets = sheets
        self.selected = selected


def read_school_list(filename: str, content: bytes, *, sheet=None):
    check_import_bytes(content)
    rows = []

    def append(number, values):
        if number > MAX_IMPORT_ROWS + 5:
            raise PrefectFileImportError('too_many_rows', 'The list is too long.')
        check_import_column_count(len(values))
        values = tuple('' if x is None else str(_clean_cell(x)).strip() for x in values)
        if any(values):
            rows.append((number, values))

    suffix = Path(filename).suffix.casefold()
    sheets, selected = (), None
    if suffix == '.xlsx':
        with open_prefect_sheet(content, sheet) as (worksheet, sheets):
            selected = worksheet.title
            # Some school-system exports understate the occupied range.
            worksheet.reset_dimensions()
            try:
                for n, cells in enumerate(worksheet.iter_rows(), 1):
                    if any(c.data_type == 'f' for c in cells):
                        raise PrefectFileImportError('formula_cells', 'Use values in place of formulas.')
                    values = [c.value for c in cells]
                    while values and values[-1] is None:
                        values.pop()
                    append(n, values)
                if not rows:
                    raise PrefectFileImportError('no_data_rows', 'The worksheet is empty.')
                return _detect(rows, sheets, selected)
            except PrefectFileImportError as error:
                if len(sheets) > 1:
                    raise WorksheetProblem(error, sheets, selected) from error
                raise
    elif suffix == '.csv':
        text = _decode_csv(content)
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(StringIO(text), dialect=dialect, strict=True)
        for values in reader:
            append(reader.line_num, values)
    else:
        raise PrefectFileImportError('unsupported_format', 'Use .xlsx or .csv.')
    if not rows:
        raise PrefectFileImportError('no_data_rows', 'The list is empty.')
    return _detect(rows, sheets, selected)


def school_list_template(*, english=False) -> bytes:
    book = Workbook()
    tab = book.active
    tab.title = 'Study Prefects' if english else '風紀名單'
    tab.freeze_panes = 'A2'
    tab.row_dimensions[1].height = 27
    for i, (label, note, width) in enumerate((
        ('Chinese name' if english else '中文姓名', '示範同學', 21),
        ('Class' if english else '班別', '4A', 14),
        ('School email' if english else '校內電郵', '@syss.edu.hk', 40),
    ), 1):
        cell = tab.cell(1, i, label)
        cell.font = Font(name='Microsoft JhengHei', bold=True, color='FFFFFF', size=11)
        cell.fill = PatternFill('solid', fgColor='184358')
        cell.alignment = Alignment(vertical='center', indent=1)
        cell.comment = Comment(note, 'Service Weave')
        tab.column_dimensions[get_column_letter(i)].width = width
    output = BytesIO()
    book.save(output)
    return output.getvalue()
