from io import BytesIO
from itertools import permutations
from zipfile import ZipFile

import pytest

pytest.importorskip("openpyxl", reason="Requires the spreadsheet runtime")
pytest.importorskip("sqlalchemy", reason="Requires the installed application runtime")
from openpyxl import Workbook, load_workbook

from nicegui_app.utils.prefect_file_import import PrefectFileImportError
from nicegui_app.utils.registration_list import read_school_list, school_list_template, StudentRow


def workbook(rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


FIRST = ('示範甲', '4A', 'example1@syss.edu.hk')
SECOND = ('示範乙', '5B', 'example2@syss.edu.hk')


@pytest.mark.parametrize('permutation', tuple(permutations(range(3))))
@pytest.mark.parametrize('heading', [(), ('班別', '校內電郵', '中文姓名'), ('Class', 'School e-mail', 'Chinese Name')])
def test_order_and_first_row(permutation, heading):
    values = [[person[i] for i in permutation] for person in (FIRST, SECOND)]
    if heading:
        values.insert(0, [heading[(i + 2) % 3] for i in permutation])
    sheet = read_school_list('list.xlsx', workbook(values))
    assert sheet.align() == (StudentRow(1 + bool(heading), *FIRST), StudentRow(2 + bool(heading), *SECOND))


def test_normalize_skip_empty_preserve_source_and_sheet():
    book = Workbook()
    book.active.append(['Other'])
    sheet = book.create_sheet('名單')
    for row in (['本學年導學風紀'], ['座號', '班別', '中文姓名', '電郵', '備註'], [],
                [1, ' F.４ a ', ' 示範甲 ', ' EXAMPLE1@SYSS.EDU.HK ', '導學風紀']):
        sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    data = read_school_list('a.xlsx', stream.getvalue(), sheet='名單')
    assert data.selected == '名單'
    assert data.align() == (StudentRow(4, *FIRST),)


def test_align_inside_rows_only_and_csv():
    src = '中文姓名,班別,校內電郵\n示範甲,4A,example1@syss.edu.hk\nexample2@syss.edu.hk,示範乙,5B'
    data = read_school_list('abc.csv', src.encode('utf-8-sig'))
    assert data.per_row
    assert data.align() == (StudentRow(2, *FIRST), StudentRow(3, *SECOND))
    assert data.align({'name': 0, 'class': 1, 'email': 2})[1].issue() == 'invalid_name'


def test_unclear_columns_are_not_guessed():
    data = read_school_list('a.xlsx', workbook([(*FIRST, 'example3@syss.edu.hk')]))
    assert data.columns == {'name': 0, 'class': 1}
    with pytest.raises(PrefectFileImportError):
        data.align()
    with pytest.raises(PrefectFileImportError):
        data.align({'name': 0, 'class': 1, 'email': 1})
    assert data.align({'name': 0, 'class': 1, 'email': 2}) == (StudentRow(1, *FIRST),)


def test_no_skipped_incomplete_students_or_untrusted_contents():
    rows = [FIRST, ('示範乙', '5B'), (None, '4A', 'wrong'), ('示範丙', '2C', FIRST[-1]),
            ('示範丁', '6B', 'staff@example.org'), ('示範戊', '6C', 'student@syss.edu.hk.example.org')]
    value = read_school_list('x.xlsx', workbook(rows))
    assert [r.issue() for r in value.align()] == [None, 'invalid_email', 'invalid_name', 'invalid_class',
                                                 'invalid_email', 'invalid_email']
    with pytest.raises(PrefectFileImportError, match='formula'):
        read_school_list('x.xlsx', workbook([FIRST, ('示範乙', '6A', '=A3')]))
    with pytest.raises(PrefectFileImportError):
        read_school_list('x.xlsm', workbook([FIRST]))


@pytest.mark.parametrize('english', [False, True])
def test_template_has_no_sample_students_and_round_trips(english):
    raw = school_list_template(english=english)
    with ZipFile(BytesIO(raw)) as archive:
        assert not any('externalLinks' in name for name in archive.namelist())
    book = load_workbook(BytesIO(raw))
    assert book.active.max_row == 1
    for i in range(50):
        book.active.append(['示範甲', '4A', f'example{i}@syss.edu.hk'])
    stream = BytesIO()
    book.save(stream)
    sheet = read_school_list('template.xlsx', stream.getvalue())
    assert len(sheet.align()) == 50 and sheet.align()[1] == StudentRow(3, *FIRST)


@pytest.mark.parametrize('cover, code', [(None, 'no_data_rows'), (['x'] * 51, 'too_many_columns')])
def test_sheet_choice_after_invalid_cover_page_and_school_column_among_other_contacts(cover, code):
    from nicegui_app.utils.registration_list import WorksheetProblem
    book = Workbook()
    if cover:
        book.active.append(cover)
    sheet = book.create_sheet('Prefects')
    sheet.append(['Email', 'Name', 'Class', 'Name (Chinese)', 'Email'])
    sheet.append(['parent@example.org', 'Example', 'F.4A', FIRST[0], FIRST[2]])
    stream = BytesIO()
    book.save(stream)
    raw = stream.getvalue()
    with pytest.raises(WorksheetProblem) as error:
        read_school_list('file.xlsx', raw)
    assert error.value.code == code
    assert error.value.sheets == ('Sheet', 'Prefects')
    assert read_school_list('file.xlsx', raw, sheet='Prefects').align() == (StudentRow(2, *FIRST),)


@pytest.mark.parametrize('heading', [
    ('學生姓名（中文）', '班別', '校內電郵'),
    ('中文姓名（必填）', '班別（必填）', '校內電郵（必填）'),
    ('Student Name (Chinese)', 'Class (required)', 'School Email*'),
    ('Name 姓名', 'Class 班別', 'E-mail 電郵'),
    ('中文姓名 (Chinese Name)', '班別 / Class', '學校電郵 (School Email)'),
])
def test_each_row_matches_only_student_fields(heading):
    sheet = read_school_list('students.xlsx', workbook([
        ['座號', *heading, '家長姓名', 'Parent email'],
        [1, *FIRST, '家長甲', 'parent@example.org'],
        [2, SECOND[2], SECOND[0], SECOND[1], '家長乙', 'example3@syss.edu.hk'],
        [3, None, '6C', 'example4@syss.edu.hk', '家長丙', 'example5@syss.edu.hk'],
    ]))
    assert sheet.per_row
    assert sheet.align() == (StudentRow(2, *FIRST), StudentRow(3, *SECOND),
                             StudentRow(4, '', '6C', 'example4@syss.edu.hk'))
    assert sheet.align()[2].issue() == 'invalid_name'
    assert sheet.align({'name': 1, 'class': 2, 'email': 3})[1].issue() == 'invalid_name'


def test_partial_headers_do_not_disable_unique_per_row_matches():
    headings = ['No.', '班別', 'Name', 'Column D', '班主任電郵']
    rows = [[i, *row, SECOND[2]] for i, row in enumerate(permutations(FIRST), 1)]
    sheet = read_school_list('mixed.xlsx', workbook([headings, *rows]))
    assert sheet.per_row
    assert sheet.align() == tuple(StudentRow(i, *FIRST) for i in range(2, 8))
    # A blank student address must never be inferred from another named contact.
    sheet = read_school_list('contacts.xlsx', workbook([
        ['中文姓名', '班別', 'Student Contact Email', '聯絡人電郵'], [*FIRST[:2], None, FIRST[2]],
    ]))
    assert sheet.align()[0].issue() == 'invalid_email'


def test_incomplete_shuffled_rows_show_the_right_student_and_missing_field():
    values = [('', FIRST[1], FIRST[2]), (FIRST[0], '', FIRST[2]), (FIRST[0], FIRST[1], '')]
    for original, issue in zip(values, ('invalid_name', 'invalid_class', 'invalid_email'), strict=True):
        sheet = read_school_list('list.xlsx', workbook([
            ['Name', 'Class', 'School email'], *permutations(original),
        ]))
        for n, row in enumerate(sheet.align(), 2):
            assert row == StudentRow(n, *original)
            assert row.issue() == issue


def test_another_school_email_never_wins_by_being_the_more_complete_column():
    data = read_school_list('contacts.xlsx', workbook([
        ['姓名', '班別', '學生電郵', '校內電郵'],
        [*FIRST, 'other1@syss.edu.hk'],
        [*SECOND[:2], None, 'other2@syss.edu.hk'],
    ]))
    assert data.columns == {'name': 0, 'class': 1}
    with pytest.raises(PrefectFileImportError):
        data.align()
    matched = data.align({**data.columns, 'email': 2})
    assert matched[0].email == FIRST[2] and matched[1].issue() == 'invalid_email'


@pytest.mark.parametrize('contact', ['班主任電郵', '聯絡人電郵', '教師電郵', 'Contact email', 'Form Tutor Email',
                                     '上學年電郵', '原電郵', '原校內電郵', '學生電郵（原）',
                                     'Email (old)', 'Former student email', '上年電郵', '上屆電郵', '電郵（前一學年）',
                                     'Last school year email', 'Prior email', 'Email (last academic year)'])
def test_non_current_address_alone_is_not_the_students_login(contact):
    data = read_school_list('contact.xlsx', workbook([['姓名', '班別', contact], FIRST]))
    assert data.columns == {'name': 0, 'class': 1}
    with pytest.raises(PrefectFileImportError):
        data.align()


@pytest.mark.parametrize('current,previous', [
    ('本年電郵', '上年電郵'), ('電郵（今年）', '電郵（上屆）'), ('新學年電郵', '前一學年電郵'),
    ('This school year email', 'Last school year email'), ('Current academic year email', 'Prior email'),
    ('現用校內電郵', '原校內電郵'), ('學生電郵（現用）', '學生電郵（原）'),
    ('校內電郵（新）', '校內電郵（舊）'), ('Current email', 'Previous email'),
    ('學生電郵', '舊學生電郵'), ('學生電郵', '失效電郵'), ('Student email', 'Old school email'),
])
def test_a_missing_current_email_never_falls_back_to_the_previous_year(current, previous):
    sheet = read_school_list('renewal.xlsx', workbook([
        ['上學年班別', '中文姓名', '新班別', current, previous],
        ['3B', FIRST[0], FIRST[1], None, FIRST[2]],
    ]))
    assert sheet.align()[0].class_name == FIRST[1]
    assert sheet.align()[0].issue() == 'invalid_email'
    assert sheet.align({'name': 1, 'class': 2, 'email': 4}) == (StudentRow(2, *FIRST),)


def test_no_contact_column_substitution_or_cross_row_guessing():
    data = read_school_list('a.xlsx', workbook([['家長姓名', '班別', '校內電郵'], FIRST]))
    assert 'name' not in data.columns
    with pytest.raises(PrefectFileImportError):
        data.align()
    numbered = read_school_list('a.xlsx', workbook([[1, *FIRST], [2, SECOND[2], SECOND[0], SECOND[1]]]))
    assert numbered.align() == (StudentRow(1, *FIRST), StudentRow(2, *SECOND))


@pytest.mark.parametrize('current', ('現用校內電郵', '校內電郵（新）', 'Current school email', 'School Email (New)',
                                     '本年電郵', '今年電郵', '本屆校內電郵', 'This year email', 'This academic year school email'))
def test_an_explicit_current_column_wins_over_a_full_unqualified_column(current):
    for records in ([[*FIRST, None]], [[*FIRST, None], [*SECOND, 'example3@syss.edu.hk']]):
        file = read_school_list('current.xlsx', workbook([['中文姓名', '班別', '校內電郵', current], *records]))
        assert file.columns['email'] == 3
        assert file.align()[0].issue() == 'invalid_email'
        if len(records) > 1:
            assert file.align()[1].email == 'example3@syss.edu.hk'


@pytest.mark.parametrize('titles', [('校內電郵', '學生電郵'), ('Current email', 'New School Email')])
def test_two_equal_email_headings_require_a_choice_even_when_one_is_blank(titles):
    file = read_school_list('current.xlsx', workbook([['姓名', '班別', *titles], [*FIRST, None]]))
    assert file.columns == {'name': 0, 'class': 1}
    assert file.column_example(2) == FIRST[2] and file.column_example(3) == ''


def test_column_examples_distinguish_similar_headers_without_displaying_other_contacts():
    sheet = read_school_list('choice.xlsx', workbook([
        ['姓名', '班別', 'Email', 'Email', '班主任電郵', 'Previous class', '備註', '其他'],
        [*FIRST, None, 'staff@syss.edu.hk', '3D', '其他資料', 'private@example.test'],
        [*SECOND, 'list2@syss.edu.hk'],
    ]))
    assert 'email' not in sheet.columns
    assert [sheet.column_example(i) for i in range(8)] == [*FIRST, 'list2@syss.edu.hk', None, None, None, None]


def test_previous_class_cannot_override_current_class_inside_shuffled_columns():
    values = list(permutations(FIRST))
    file = read_school_list('class.xlsx', workbook([
        ['Class', '中文姓名', '新班別', '校內電郵'], *[['3D', *row] for row in values]]))
    assert file.align() == tuple(StudentRow(n, *FIRST) for n in range(2, 8))
