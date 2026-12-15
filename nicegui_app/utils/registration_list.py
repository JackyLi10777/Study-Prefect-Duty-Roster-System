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
    MAX_IMPORT_ROWS, PrefectImportLimitError, check_import_bytes, check_import_column_count,
)

FIELDS = ('name', 'class', 'email')
_HEADERS = {
    'name': ('中文姓名', '姓名', '名字', '學生姓名', '中文名', '學生中文姓名', '風紀姓名',
             '姓名中文', '學生姓名中文', '學生中文名', '中文全名', 'namezh', 'name', 'studentname', 'chinesename', 'namechinese',
             'nameinchinese', 'studentnameinchinese', 'studentchinesename', 'studentnamechinese', '中文姓名chinesename'),
    'class': ('班別', '班级', '班別class', '班級', '班', '所屬班別', 'class', 'classname', 'formclass', 'studentclass'),
    'email': ('學校電郵', '電郵', '電郵地址', '校內電郵', '學生電郵', '校內電郵地址', '學生電郵地址', '學生校內電郵', '電子郵件',
              '學校電郵地址', '電子郵箱', 'email', 'emailaddress', 'schoolemail', 'schoolemailaddress',
              '學生聯絡電郵', '學生聯絡電郵地址', 'studentcontactemail', 'studentcontactemailaddress',
              'studentemail', 'studentemailaddress', 'schoolaccount', 'mail', 'emailschool',
              '電郵地址學校', '校內電郵schoolemail'),
}


def _heading(value, *, current_only=False):
    text = _normalize_header(unicodedata.normalize('NFKC', value))
    text = re.sub(r'(?:必填|必須填寫|required)$', '', text)
    current = (r'(?:(?:本|今|新)(?:學年|年度?|屆)|現屆|現時|現有|現用|最新|新|'
               r'(?:current|this|new)(?:school|academic)?year|current|new)')
    label = re.sub(rf'^{current}|{current}$', '', text)
    if current_only and label == text:
        return None
    text = label
    parts = re.findall(r'[a-z0-9]+|[^a-z0-9]+', text)
    for field, labels in _HEADERS.items():
        if text in labels or (len(parts) == 2 and all(part in labels for part in parts)):
            return field
    return None


def _other_column(label):
    text = _normalize_header(unicodedata.normalize('NFKC', label))
    # A previous year can be complete even when this year's cells are empty.
    if (text.startswith(('前', '原', 'old')) or text.endswith(('原', 'old'))
            or re.search(r'(?i)\bold\b', label)):
        return True
    if re.search(r'(?:上個?|前一個?|去)(?:學年|年|屆)|last(?:school|academic)?year', text):
        return True
    return any(word in text for word in ('舊', '失效', '過期', '已停用', '曾用',
                                          'previous', 'former', 'prior', 'expired', 'inactive',
                                          '父親', '母親', '家長', '監護人', '聯絡', '聯繫', '老師', '家人',
                                          '班主任', '教師', '教職員', '備用電郵', '備用信箱',
                                          'parent', 'guardian', 'father', 'mother', 'teacher', 'emergency',
                                          'tutor', 'staff', 'contact', 'advisor', 'adviser', 'backupemail',
                                          '備註', '職位', '職務', 'remarks', 'notes', 'position'))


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


def _row_order(kinds, indices):
    by_field = {kinds[i]: i for i in indices}
    if len(by_field) != len(FIELDS):
        return None
    if None in by_field:
        # Two distinct values still identify their columns. Keep the third cell
        # (blank or invalid) in the remaining column for the Head to correct.
        missing, = set(FIELDS) - by_field.keys()
        by_field[missing] = by_field.pop(None)
    return by_field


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
        if (set(positions) != set(FIELDS) or len(set(positions.values())) != 3
                or any(type(i) is not int or not 0 <= i < len(self.headings) for i in positions.values())):
            raise PrefectFileImportError('choose_columns', 'Choose three distinct columns.')
        result = []
        for number, values in self.rows:
            if automatic:
                kinds = {i: _kind(values[i]) for i in self.columns.values()}
                positions = _row_order(kinds, self.columns.values()) or self.columns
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
    # Restrict reordering to three student fields. A contact or notes column
    # never supplies a missing student value, even if it looks like one.
    possible = [i for i, label in enumerate(headings) if _heading(label) or not _other_column(label)]
    named_fields = {i: field for i, field in enumerate(labels) if field} if header else {}
    # A column marked "current" still takes priority if every value is missing.
    # Exclude its alternatives from row matching as well as column detection.
    for field in FIELDS:
        named = [i for i, kind in named_fields.items() if kind == field]
        if len(named) > 1:
            current = [i for i in named if _heading(headings[i], current_only=True)]
            if len(current) == 1:
                for i in named:
                    if i != current[0]:
                        possible.remove(i)
                        del named_fields[i]
    columns = {}
    for field in FIELDS:
        named = [i for i, kind in named_fields.items() if kind == field]
        if field == 'email' and len(named) > 1 and any(
                not any(k[i] == 'email' for k in kinds) for i in named):
            # One full column and one blank column do not identify the right mailbox.
            continue
        candidates = []
        for i in possible:
            matches = sum(k[i] == field for k in kinds)
            if matches and 2 * matches > sum(bool(v[i]) for _, v in padded):
                candidates.append(i)
        if field == 'email' and len(named) != 1:
            # A second student address can occur in a sparse column or a shuffled row.
            school = [i for i in possible if any(
                '@' in v[i] and _SCHOOL_ADDRESS.fullmatch(_email(v[i])) for _, v in padded)]
            if len(school) > 1:
                continue
            if school and school[0] in candidates:
                candidates = school
        # Prefer a specific label when several columns look alike. A contradicting
        # column with valid data is resolved by the reviewer.
        if len(named) == 1 and (not candidates or named[0] in candidates):
            columns[field] = named[0]
        elif len(candidates) == 1 and (not named or candidates[0] in named):
            columns[field] = candidates[0]
    if len(named_fields) == 3 and set(named_fields.values()) == set(FIELDS):
        columns = {field: i for i, field in named_fields.items()}
    elif len(columns) != 3 and len(set(named_fields.values())) == len(named_fields):
        # A partial or absent header can leave three shuffled student fields
        # without a majority order. Never replace a named but empty column.
        indices = [i for i in possible if any(row[i] for row in kinds)]
        if len(indices) == 3 and named_fields.keys() <= set(indices):
            for row in kinds:
                order = _row_order(row, indices)
                if order:
                    columns = order
                    break
    per_row = len(columns) == 3 and any(
        (order := _row_order(k, columns.values())) and order != columns for k in kinds)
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
            except (PrefectFileImportError, PrefectImportLimitError) as error:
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
