"""One presentation projection and layout for editable XLSX and visual exports."""
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import os
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from nicegui_app.services.roster_export_profile import RosterExportProfile, built_in_profile
from nicegui_app.services.export_appearance import ExportAppearance
from nicegui_app.services.roster_presentation import RosterCellState
from nicegui_app.services.roster_excel_reference import location_label, MONTHS

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
tag = lambda name: '{' + NS + '}' + name


@dataclass(frozen=True)
class ExportRow:
    label: str
    values: tuple[str | None, ...]
    business: str = ''
    states: tuple[RosterCellState, ...] = ()


@dataclass(frozen=True)
class ExportProjection:
    title: str
    subtitle: str
    dates: tuple[date, ...]
    headings: tuple[str, ...]
    rows: tuple[ExportRow, ...]
    profile: RosterExportProfile
    appearance: ExportAppearance | None = None
    practice: bool = False
    draft: bool = False
    show_crest: bool = False
    footer_note: str = ''


def requires_context_projection(presentation):
    """Leave homogeneous historical exports on their existing render path."""
    for row in presentation.rows:
        baseline = location_label(row.spec, weekly=presentation.mode == "weekly"), row.spec.opening_time, row.spec.service_time
        for cell in row.cells:
            if cell.state is RosterCellState.NOT_APPLICABLE:
                return True
            if cell.context is not None and (
                    location_label(cell.context, weekly=presentation.mode == "weekly"),
                    cell.context.opening_time, cell.context.service_time) != baseline:
                return True
    return False


def requires_shared_projection(presentation, *, appearance=None, show_crest=None, show_footer_note=None):
    """Use shared rows for date changes or explicit reference-layout options."""
    if requires_context_projection(presentation):
        return True
    from nicegui_app.services.weekly_output import official_weekly
    reference = official_weekly(presentation) or (
        isinstance(appearance, ExportAppearance) and appearance.layout == 'excel_v5')
    return reference and (show_crest is True or (
        show_footer_note is True and presentation.status != 'published'))


def _subtitle(dates, profile):
    start, end = dates[0], dates[-1]
    if profile.subtitle_style == 'iso':
        return start.isoformat() if start == end else f'{start.isoformat()} – {end.isoformat()}'
    if profile.language == 'zh-HK':
        first = f'{start.year}年{start.month}月{start.day}日'
        return first if start == end else first + '–' + f'{end.year}年{end.month}月{end.day}日'
    if start == end:
        return f'{start.day} {MONTHS[start.month-1]} {start.year}'
    if (start.year, start.month) == (end.year, end.month):
        return f'{start.day}–{end.day} {MONTHS[start.month-1]} {start.year}'
    if start.year == end.year:
        return f'{start.day} {MONTHS[start.month-1]}–{end.day} {MONTHS[end.month-1]} {end.year}'
    return f'{start.day} {MONTHS[start.month-1]} {start.year}–{end.day} {MONTHS[end.month-1]} {end.year}'


def normalize_roster(presentation, profile=None):
    """Project the chosen historical structure; never select or change assignees."""
    profile = built_in_profile() if profile is None else profile
    if type(profile) is not RosterExportProfile:
        raise ValueError('Choose a valid export profile.')
    chosen = [(i, day) for i, day in enumerate(presentation.days) if day.duty_date.weekday() in profile.visible_weekdays]
    if not chosen:
        raise ValueError('The selected profile hides every roster date. Select at least one matching weekday.')
    dates = tuple(day.duty_date for _, day in chosen)
    weekdays = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
    chinese = ('一', '二', '三', '四', '五', '六', '日')
    headings = []
    for day in dates:
        weekday = ('星期' if profile.weekday_style == 'full' else '週') + chinese[day.weekday()] if profile.language == 'zh-HK' else weekdays[day.weekday()]
        if profile.language == 'en' and profile.weekday_style == 'short':
            weekday = weekday[:3]
        heading_date = day.isoformat() if profile.date_style == 'iso' else f'{day.day}/{day.month}'
        headings.append(f'{weekday} {heading_date}')
    order = {identity: index for index, identity in enumerate(profile.row_order)}
    labels = dict(profile.row_labels)
    rows = list(presentation.rows)
    identity = lambda row: row.spec.post.value
    if profile.grouping == 'duty':
        group_order = {key: i for i, key in enumerate(dict.fromkeys(identity(row) for row in rows))}
        rows.sort(key=lambda row: group_order[identity(row)])
    if order:
        rows.sort(key=lambda row: order.get(identity(row), len(order)))
    def context_key(spec):
        label = location_label(spec, weekly=presentation.mode == "weekly")
        return label, spec.opening_time, spec.service_time
    mapped_posts = {identity(row) for row in rows if any(cell.context is not None for cell in row.cells)}
    business_contexts = {post: set() for post in mapped_posts}
    for row in rows:
        if len(row.cells) != len(presentation.days):
            raise ValueError('The roster row must include every actual date.')
        if identity(row) in mapped_posts:
            business_contexts[identity(row)].update(context_key(cell.context or row.spec)
                for index, _ in chosen for cell in (row.cells[index],)
                if cell.state is not RosterCellState.NOT_APPLICABLE)
    projected = []
    for row in rows:
        if not profile.show_inactive_rows and any(cell.state is RosterCellState.ROOM_CLOSED for cell in row.cells) and all(
                cell.state in (RosterCellState.ROOM_CLOSED, RosterCellState.DAY_CLOSED, RosterCellState.NOT_APPLICABLE) for cell in row.cells):
            continue
        # Keep the logical row stable. Only the print projection gets one row
        # per dated location/name/time variant; other dates are true blanks.
        variants, contexts, names = {}, [], []
        for index, day in chosen:
            cell = row.cells[index]
            if cell.duty_date != day.duty_date or (day.state == 'day_closed' and cell.state not in (
                    RosterCellState.DAY_CLOSED, RosterCellState.NOT_APPLICABLE)):
                raise ValueError('Calendar and assignment state disagree.')
            if cell.state is RosterCellState.ASSIGNED:
                if not cell.prefect_name:
                    raise ValueError('An assignment requires its saved display name.')
                names.append(cell.prefect_name)
            else:
                if cell.prefect_name is not None or cell.prefect_id is not None:
                    raise ValueError('A closed or vacant cell must not conceal an assignment.')
                names.append(None)
            if cell.state is RosterCellState.NOT_APPLICABLE:
                contexts.append(None)
            else:
                spec = cell.context or row.spec
                key = context_key(spec)
                contexts.append(key)
                variants.setdefault(key, spec)
        related = business_contexts.get(identity(row), set())
        material_change = len(related) > 1 or any(key != context_key(row.spec) for key in variants)
        service_changed = len({key[2] for key in related}) > 1 or any(spec.service_time != row.spec.service_time for spec in variants.values())
        opening_changed = len({key[1] for key in related}) > 1 or any(spec.opening_time != row.spec.opening_time for spec in variants.values())
        show_opening = opening_changed and (not service_changed or any(
            spec.opening_time != spec.service_time for spec in variants.values()))
        for key, spec in variants.items():
            actual_label = key[0]
            label = labels.get(identity(row), actual_label)
            if material_change and identity(row) in labels and label != actual_label:
                label += '\n' + actual_label
            if service_changed:
                label += '\n' + '–'.join(spec.service_time)
            if show_opening:
                label += '\n' + ('開放時段 ' if profile.language == 'zh-HK' else 'Opening ') + '–'.join(spec.opening_time)
            values = tuple(name if context == key else None for context, name in zip(contexts, names, strict=True))
            states = tuple(row.cells[index].state if context == key else RosterCellState.NOT_APPLICABLE
                           for (index, _), context in zip(chosen, contexts, strict=True))
            projected.append(ExportRow(label, values, identity(row), states))
    if not projected:
        raise ValueError('The selected profile hides every duty row. Show inactive rows or choose another profile.')
    return ExportProjection(profile.title or presentation.export_title, _subtitle(dates, profile), dates,
                            tuple(headings), tuple(projected), profile)


def _slice(projection, start, end):
    dates = projection.dates[start:end]
    return replace(projection, dates=dates, subtitle=_subtitle(dates, projection.profile),
                   headings=projection.headings[start:end],
                   rows=tuple(replace(row, values=row.values[start:end], states=row.states[start:end]) for row in projection.rows))


@lru_cache(maxsize=24)
def _font_path(family, bold, cjk):
    from nicegui_app.services.roster_image_export import _font_paths
    fallback = _font_paths()['semibold' if bold else 'regular']
    if cjk or family == 'Noto Sans CJK HK':
        return fallback
    filenames = {'Arial': ('arial.ttf', 'arialbd.ttf'), 'Calibri': ('calibri.ttf', 'calibrib.ttf'),
                 'Carlito': ('Carlito-Regular.ttf', 'Carlito-Bold.ttf')}
    path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / filenames[family][int(bold)]
    return path if path.is_file() else fallback


@lru_cache(maxsize=128)
def _font(path, size):
    from PIL import ImageFont
    return ImageFont.truetype(str(path), round(size * 4))


def _lines(text, width, size, bold, profile):
    from nicegui_app.services.roster_excel_reference import _lines as wrap_lines
    path = _font_path(profile.font_family, bold, bool(re.search(
        '[\u2e80-\u9fff\uf900-\ufaff\U00020000-\U000323af]', text)))
    font = _font(path, size)
    if profile.wrap_text:
        lines = wrap_lines(text, max(1, width - 12), font)
        rendered_size = size
    else:
        lines = text.split('\n')
        measured = max(font.getlength(line) for line in lines) / 4
        rendered_size = min(size, size * max(1, width - 12) / measured) if measured else size
    return tuple(lines), path, rendered_size


@dataclass(frozen=True)
class CellStyle:
    size: float
    bold: bool
    foreground: str
    background: str
    alignment: str
    vertical: str = 'center'
    edges: tuple[str, ...] = ()
    wrap: bool = True


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    width: float
    height: float
    text: str
    style: CellStyle
    lines: tuple[str, ...]
    font_path: Path
    rendered_size: float


@dataclass(frozen=True)
class Layout:
    width: float
    height: float
    row_heights: tuple[float, ...]
    boxes: tuple[Box, ...]
    crest_box: tuple[float, float, float, float] | None = None
    footer_height: float = 0


def _cell_style(profile, kind, row=0, column=0, row_count=0, columns=0):
    colors = dict(profile.palette)
    size = profile.title_size if kind == 'title' else profile.subtitle_size if kind == 'subtitle' else profile.body_size
    bold = getattr(profile, {'title':'title_bold', 'subtitle':'subtitle_bold', 'heading':'heading_bold', 'label':'label_bold', 'name':'name_bold'}[kind])
    background = colors['edge' if kind == 'name' and column in (1, columns-1) else 'body' if kind == 'name' else 'header' if kind == 'heading' else kind]
    foreground = colors['white' if kind in ('title', 'heading') else 'ink']
    alignment = profile.name_alignment if kind == 'name' else profile.label_alignment if kind == 'label' else 'center'
    edges = []
    if kind in ('label','name') and profile.border_mode != 'none':
        if profile.border_mode == 'grid':
            edges = ['left','right','top','bottom']
        else:
            if column == 0:edges.extend(('left','right'))
            if column == columns-1:edges.append('right')
            if row == 0:edges.append('top')
            if row == row_count-1:edges.append('bottom')
    return CellStyle(size, bold, foreground, background, alignment,
                     profile.vertical_alignment if kind == 'name' else 'center', tuple(edges),
                     profile.wrap_text and kind not in ('title','subtitle'))


def layout_projection(projection, *, include_headers=True, review_image=False):
    p = projection.profile
    widths = [p.label_width * 6, *([p.date_width * 6] * len(projection.dates))]
    width = sum(widths)
    boxes = []; heights = []; y = 0
    crest_box = None
    if projection.show_crest and include_headers:
        crest_box = (width / 2 - 18, 0, 36, 36)
        heights.append(44); y = 44
    def row(values, styles, cell_widths, minimum):
        nonlocal y
        measured = [_lines(text or '', w, style.size, style.bold, p) for text,w,style in zip(values,cell_widths,styles,strict=True)]
        height = max(minimum, *[len(lines)*size*1.15+4 for lines,_,size in measured])
        x=0
        for text,w,style,(lines,path,size) in zip(values,cell_widths,styles,measured,strict=True):
            boxes.append(Box(x,y,w,height,text or '',style,lines,path,size));x+=w
        heights.append(height);y+=height
    draft_notice = 'DRAFT · DO NOT DISTRIBUTE'
    if include_headers:
        row([projection.title],[_cell_style(p,'title')],[width],p.title_height)
        subtitle = projection.subtitle
        if projection.practice:
            subtitle += '\nPRACTICE VERSION | FICTIONAL DATA | NOT FOR OFFICIAL DISTRIBUTION'
        elif projection.draft and not review_image:
            subtitle += '\n' + draft_notice
        row([subtitle],[_cell_style(p,'subtitle')],[width],p.subtitle_height)
        if projection.draft and review_image and not projection.practice:
            # Every exported image stands alone, even if the caption is dropped.
            band = replace(_cell_style(p, 'subtitle'), bold=True, size=max(14, p.subtitle_size),
                           background='#76420F', foreground='#FFFFFF')
            row(['DRAFT · NOT PUBLISHED'], [band], [width], 25)
        heights.append(p.spacer_height);y+=p.spacer_height
        row([p.heading,*projection.headings],[_cell_style(p,'heading')]*len(widths),widths,p.heading_height)
    elif projection.draft:
        row([draft_notice], [_cell_style(p, 'subtitle')], [width], p.subtitle_height)
    for index,item in enumerate(projection.rows):
        styles=[_cell_style(p,'label' if col==0 else 'name',index,col,len(projection.rows),len(widths)) for col in range(len(widths))]
        if projection.appearance is not None:
            appearance = projection.appearance
            styles[0] = replace(styles[0], foreground=appearance.heading_text, background=appearance.heading_background)
            for column, state in enumerate(item.states, 1):
                background = (appearance.row_color(item.business) if state in (
                    RosterCellState.ASSIGNED, RosterCellState.VACANT) else appearance.background)
                styles[column] = replace(styles[column], foreground=appearance.text, background=background)
        row([item.label,*item.values],styles,widths,p.row_height)
    footer_height = 0
    if projection.footer_note:
        start = y
        row([projection.footer_note], [replace(_cell_style(p, 'subtitle'), size=8, bold=False)], [width], 22)
        footer_height = y - start
    return Layout(width,y,tuple(heights),tuple(boxes),crest_box,footer_height)


def _column(index):
    value=''
    while index:
        index,part=divmod(index-1,26);value=chr(65+part)+value
    return value


def render_xlsx(document, profile=None):
    projection=normalize_roster(document.presentation,profile);p=projection.profile;layout=layout_projection(projection)
    columns=len(projection.dates)+1;last=_column(columns);bottom=4+len(projection.rows)
    styles_root=ET.Element(tag('styleSheet'))
    fonts=ET.SubElement(styles_root,tag('fonts'));fills=ET.SubElement(styles_root,tag('fills'));borders=ET.SubElement(styles_root,tag('borders'))
    # Excel measures column widths against font 0. A title-sized Normal font
    # makes the whole sheet shrink when Excel fits the dates onto one page.
    normal = ET.SubElement(fonts, tag('font'))
    ET.SubElement(normal, tag('name'), val='Calibri')
    ET.SubElement(normal, tag('sz'), val='11')
    ET.SubElement(borders, tag('border'))
    for pattern in ('none','gray125'):ET.SubElement(ET.SubElement(fills,tag('fill')),tag('patternFill'),patternType=pattern)
    base_xfs=ET.SubElement(styles_root,tag('cellStyleXfs'),count='1');ET.SubElement(base_xfs,tag('xf'),numFmtId='0',fontId='0',fillId='0',borderId='0')
    xfs=ET.SubElement(styles_root,tag('cellXfs'));cache={}
    ET.SubElement(xfs, tag('xf'), numFmtId='0', fontId='0', fillId='0', borderId='0', xfId='0')
    def style_index(style):
        if style in cache:return cache[style]
        number=len(xfs);cache[style]=number
        font_id=len(fonts);font=ET.SubElement(fonts,tag('font'));ET.SubElement(font,tag('name'),val=p.font_family)
        if style.bold:ET.SubElement(font,tag('b'),val='1')
        ET.SubElement(font,tag('color'),rgb='FF'+style.foreground[1:]);ET.SubElement(font,tag('sz'),val=str(style.size))
        fill_id=len(fills);fill=ET.SubElement(ET.SubElement(fills,tag('fill')),tag('patternFill'),patternType='solid')
        ET.SubElement(fill,tag('fgColor'),rgb='FF'+style.background[1:])
        border_id=len(borders);border=ET.SubElement(borders,tag('border'))
        for edge in style.edges:ET.SubElement(ET.SubElement(border,tag(edge),style=p.border_style),tag('color'),rgb='FF'+dict(p.palette)['line'][1:])
        xf=ET.SubElement(xfs,tag('xf'),numFmtId='0',fontId=str(font_id),fillId=str(fill_id),borderId=str(border_id),xfId='0',applyAlignment='1')
        ET.SubElement(xf,tag('alignment'),horizontal=style.alignment,vertical=style.vertical,
                      wrapText='1' if style.wrap else '0',**({} if p.wrap_text else {'shrinkToFit':'1'}))
        return number
    worksheet=ET.Element(tag('worksheet'));props=ET.SubElement(worksheet,tag('sheetPr'))
    ET.SubElement(props,tag('pageSetUpPr'),fitToPage='1' if p.fit_width else '0')
    ET.SubElement(worksheet,tag('dimension'),ref=f'A1:{last}{bottom}')
    views = ET.SubElement(worksheet, tag('sheetViews'))
    ET.SubElement(views, tag('sheetView'), workbookViewId='0', zoomScale='100', zoomScaleNormal='100')
    ET.SubElement(worksheet,tag('sheetFormatPr'),baseColWidth='8',defaultRowHeight='15')
    cols=ET.SubElement(worksheet,tag('cols'))
    for col in range(1,columns+1):ET.SubElement(cols,tag('col'),min=str(col),max=str(col),width=str(p.label_width if col==1 else p.date_width),customWidth='1')
    data=ET.SubElement(worksheet,tag('sheetData'))
    values=[(projection.title,), (projection.subtitle,), (), (p.heading,*projection.headings), *[(row.label,*row.values) for row in projection.rows]]
    for number,(height,values_row) in enumerate(zip(layout.row_heights,values,strict=True),1):
        row=ET.SubElement(data,tag('row'),r=str(number),ht=str(height),customHeight='1')
        for column,value in enumerate(values_row):
            kind='title' if number==1 else 'subtitle' if number==2 else 'heading' if number==4 else 'label' if column==0 else 'name'
            style=_cell_style(p,kind,number-5,column,len(projection.rows),columns)
            if kind in ('title','subtitle') and p.wrap_text and len(_lines(value,layout.width,style.size,style.bold,p)[0])>1:
                style=replace(style,wrap=True)
            cell=ET.SubElement(row,tag('c'),r=f'{_column(column+1)}{number}',s=str(style_index(style)))
            if value is not None:
                cell.set('t','inlineStr');ET.SubElement(ET.SubElement(cell,tag('is')),tag('t')).text=value
    merges=ET.SubElement(worksheet,tag('mergeCells'),count='2')
    for number in (1,2):ET.SubElement(merges,tag('mergeCell'),ref=f'A{number}:{last}{number}')
    ET.SubElement(worksheet, tag('printOptions'), horizontalCentered='1')
    ET.SubElement(worksheet,tag('pageMargins'),**dict(zip(('left','right','top','bottom','header','footer'),map(str,p.margins))))
    ET.SubElement(worksheet,tag('pageSetup'),paperSize={'A4':'9','A3':'8','Letter':'1'}[p.paper_size],orientation=p.orientation,fitToWidth='1' if p.fit_width else '0',fitToHeight='0')
    if not p.fit_width and len(projection.dates)>p.dates_per_page:
        ids=list(range(p.dates_per_page+1,len(projection.dates)+1,p.dates_per_page))
        breaks=ET.SubElement(worksheet,tag('colBreaks'),count=str(len(ids)),manualBreakCount=str(len(ids)))
        for column in ids:ET.SubElement(breaks,tag('brk'),id=str(column),min='0',max='1048575',man='1')
    for collection in (fonts,fills,borders,xfs):collection.set('count',str(len(collection)))
    cell_styles=ET.SubElement(styles_root,tag('cellStyles'),count='1');ET.SubElement(cell_styles,tag('cellStyle'),name='Normal',xfId='0',builtinId='0')
    workbook=ET.Element(tag('workbook'));sheets=ET.SubElement(workbook,tag('sheets'))
    ET.SubElement(sheets,tag('sheet'),name=p.sheet_name,sheetId='1',attrib={'{'+REL+'}id':'r1'})
    names=ET.SubElement(workbook,tag('definedNames'));quoted=p.sheet_name.replace("'","''")
    ET.SubElement(names,tag('definedName'),name='_xlnm.Print_Area',localSheetId='0').text=f"'{quoted}'!$A$1:${last}${bottom}"
    if p.repeat_headers:
        titles = f"'{quoted}'!$1:$4"
        # A fitted weekly sheet has no second panel. Reserving a second copy
        # of its location column unnecessarily reduces the size of every name.
        if not p.fit_width or document.presentation.mode != 'weekly':
            titles = f"'{quoted}'!$A:$A," + titles
        ET.SubElement(names,tag('definedName'),name='_xlnm.Print_Titles',localSheetId='0').text=titles
    serialize=lambda element:ET.tostring(element,encoding='utf-8',xml_declaration=True)
    parts={
        '[Content_Types].xml':b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
        '_rels/.rels':b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        'xl/_rels/workbook.xml.rels':b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="r2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        'xl/workbook.xml':serialize(workbook),'xl/worksheets/sheet1.xml':serialize(worksheet),'xl/styles.xml':serialize(styles_root)}
    output=BytesIO()
    with ZipFile(output,'w',compression=ZIP_DEFLATED) as archive:
        for name,raw in sorted(parts.items()):
            info=ZipInfo(name,(2026,1,1,0,0,0));info.compress_type=ZIP_DEFLATED;archive.writestr(info,raw)
    return _filename(document,p,'xlsx'),MIME,output.getvalue()


def _filename(document,profile,extension):
    import re
    presentation=document.presentation
    prefix='DRAFT_' if presentation.status=='draft' else 'WITHDRAWN_' if presentation.status=='withdrawn' else ''
    language = '' if extension == 'xlsx' else '_EN' if profile.language == 'en' else '_ZH'
    label = profile.profile_id if profile.profile_id in ('classic_blue', 'monochrome_print') else re.sub(
        r'[\s<>:"/\\|?*\x00-\x1f\x7f]+', '_', profile.name).strip('._')[:40].rstrip('._') or 'Custom'
    return f'{prefix}SYSS_Roster_{presentation.week_start:%Y%m%d}_v{presentation.version}_{label}{language}.{extension}'


def _line_positions(box):
    leading=box.rendered_size*1.15
    total=len(box.lines)*leading
    top=box.y+2 if box.style.vertical=='top' else box.y+box.height-total-2 if box.style.vertical=='bottom' else box.y+(box.height-total)/2
    font=_font(box.font_path,box.rendered_size)
    for index,line in enumerate(box.lines):
        measured=font.getlength(line)/4
        x=box.x+6 if box.style.alignment=='left' else box.x+box.width-measured-6 if box.style.alignment=='right' else box.x+(box.width-measured)/2
        yield x,top+index*leading+box.rendered_size,line


def _page_size(profile):
    from reportlab.lib.pagesizes import A4,A3,LETTER,landscape,portrait
    return (landscape if profile.orientation=='landscape' else portrait)({'A4':A4,'A3':A3,'Letter':LETTER}[profile.paper_size])


def profile_date_limit(profile, limit=31):
    """The common date-page size for preview, images and PDF."""
    count = min(limit, profile.dates_per_page)
    if not profile.fit_width:
        width,_ = _page_size(profile)
        available = width-(profile.margins[0]+profile.margins[1])*72-profile.label_width*6
        count = min(count, max(1,int(available//(profile.date_width*6))))
    return count


def _png(layout,profile,*,avatar=False,practice=False,background='white',compact=False):
    from PIL import Image,ImageDraw,ImageFont
    from nicegui_app.services.roster_image_export import _claim_png_render_slot
    page_width,page_height=_page_size(profile)
    if avatar:page_width=page_height=max(page_width,page_height)
    left,right,top,bottom,_,_=profile.margins
    scale=min((page_width-(left+right)*72)/layout.width,(page_height-(top+bottom)*72)/layout.height)
    scale=min(scale,1.0)
    ratio=(1024 if avatar else 1600)/page_width
    offset_x=(page_width-layout.width*scale)/2;offset_y=top*72
    if avatar:offset_y=(page_height-layout.height*scale)/2
    if compact:
        # Group messages need the same cells without an A4 sheet around them.
        # Bound both dimensions when there are many posts and just one date.
        scale = 1
        offset_x = offset_y = 12
        page_width, page_height = layout.width + 24, layout.height + 24
        ratio = min(1600 / page_width, 2400 / page_height)
    with _claim_png_render_slot(practice=practice):
        from math import ceil
        image=Image.new('RGB',(round(page_width*ratio),ceil(page_height*ratio)),background);draw=ImageDraw.Draw(image)
        def point(x,y):return ((offset_x+x*scale)*ratio,(offset_y+y*scale)*ratio)
        for box in layout.boxes:
            draw.rectangle([point(box.x,box.y),point(box.x+box.width,box.y+box.height)],fill=box.style.background)
        if layout.crest_box:
            from nicegui_app.config import DISPLAY_PRINT_CREST_PATH
            from PIL import ImageOps
            x,y,width,height = layout.crest_box
            with Image.open(DISPLAY_PRINT_CREST_PATH) as source:
                crest = ImageOps.contain(source.convert('RGBA'), (round(width*scale*ratio), round(height*scale*ratio)))
            image.paste(crest, tuple(round(value) for value in point(x,y)), crest)
        for box in layout.boxes:
            for edge in box.style.edges:
                endpoints={'left':(box.x,box.y,box.x,box.y+box.height),'right':(box.x+box.width,box.y,box.x+box.width,box.y+box.height),
                           'top':(box.x,box.y,box.x+box.width,box.y),'bottom':(box.x,box.y+box.height,box.x+box.width,box.y+box.height)}[edge]
                draw.line([point(*endpoints[:2]),point(*endpoints[2:])],fill=dict(profile.palette)['line'],width=max(1,round((.5 if profile.border_style=='thin' else 1.2)*scale*ratio)))
            font=ImageFont.truetype(str(box.font_path),max(1,round(box.rendered_size*scale*ratio)))
            for x,y,line in _line_positions(box):draw.text(point(x,y),line,font=font,fill=box.style.foreground,anchor='ls')
        if practice:
            from types import SimpleNamespace
            from nicegui_app.services.roster_image_export import _apply_practice_mark, _font_paths
            bounds = (*point(0, 0), *point(layout.width, layout.height))
            image = _apply_practice_mark(image, _font_paths()['semibold'], SimpleNamespace(
                width=image.width, grid_box=bounds, kind='avatar' if avatar else 'whatsapp'))
        output=BytesIO();image.save(output,format='PNG');return output.getvalue()


def _pdf(projection, limit=31):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from nicegui_app.services.pdf_fonts import UnicodeTTFont as TTFont
    from reportlab.lib.colors import HexColor
    p=projection.profile;page_width,page_height=_page_size(p);left,right,top,bottom,_,_=p.margins
    output=BytesIO();canvas=Canvas(output,pagesize=(page_width,page_height),pageCompression=1)
    canvas.setTitle(projection.title);canvas.setAuthor('')
    date_count=profile_date_limit(p,limit)
    for start in range(0,len(projection.dates),date_count):
        section=_slice(projection,start,start+date_count)
        # Each page starts with the same heading bands. Split tall rosters by
        # actual measured row heights rather than clipping a fixed seat count.
        measured=layout_projection(section)
        header_count = 5 if section.show_crest else 4
        head_height=sum(measured.row_heights[:header_count])
        scale=min(1,(page_width-(left+right)*72)/measured.width)
        available=(page_height-(top+bottom)*72)/scale-head_height-measured.footer_height
        batches=[];current=[];used=0
        for row,height in zip(section.rows,measured.row_heights[header_count:header_count+len(section.rows)],strict=True):
            if current and used+height>available:batches.append(tuple(current));current=[];used=0
            current.append(row);used+=height
        if current:batches.append(tuple(current))
        for batch_index,batch in enumerate(batches):
            layout=layout_projection(replace(section,rows=batch),include_headers=projection.practice or p.repeat_headers or batch_index==0)
            actual=min(scale,(page_height-(top+bottom)*72)/layout.height)
            offset_x=(page_width-layout.width*actual)/2
            if projection.appearance is not None:
                canvas.setFillColor(HexColor(projection.appearance.background))
                canvas.rect(0, 0, page_width, page_height, stroke=0, fill=1)
            canvas.saveState();canvas.translate(offset_x,page_height-top*72);canvas.scale(actual,-actual)
            for box in layout.boxes:
                canvas.setFillColor(HexColor(box.style.background));canvas.rect(box.x,box.y,box.width,box.height,stroke=0,fill=1)
            for box in layout.boxes:
                canvas.setStrokeColor(HexColor(dict(p.palette)['line']));canvas.setLineWidth(.5 if p.border_style=='thin' else 1.2)
                points={'left':(box.x,box.y,box.x,box.y+box.height),'right':(box.x+box.width,box.y,box.x+box.width,box.y+box.height),
                        'top':(box.x,box.y,box.x+box.width,box.y),'bottom':(box.x,box.y+box.height,box.x+box.width,box.y+box.height)}
                for edge in box.style.edges:canvas.line(*points[edge])
                name='SWProfile-'+box.font_path.stem
                if name not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(TTFont(name,str(box.font_path)))
                for x,y,line in _line_positions(box):
                    canvas.saveState();canvas.translate(x,y);canvas.scale(1,-1);canvas.setFont(name,box.rendered_size)
                    canvas.setFillColor(HexColor(box.style.foreground));canvas.drawString(0,0,line);canvas.restoreState()
            canvas.restoreState()
            if layout.crest_box:
                from nicegui_app.config import DISPLAY_PRINT_CREST_PATH
                x,y,width,height = layout.crest_box
                canvas.drawImage(str(DISPLAY_PRINT_CREST_PATH),offset_x+x*actual,
                    page_height-top*72-(y+height)*actual,width=width*actual,height=height*actual,
                    preserveAspectRatio=True,anchor='c',mask='auto')
            canvas.showPage()
    canvas.save();return output.getvalue()


def render_context_file(document, *, appearance=None, practice=False, limit=31, **options):
    """Adapt older appearance/practice entry points to the shared print rows."""
    from nicegui_app.services.weekly_output import official_weekly
    if appearance is not None and not isinstance(appearance, ExportAppearance):
        raise ValueError('Use a validated shared export appearance.')
    reference = official_weekly(document.presentation) or (appearance is not None and appearance.layout == 'excel_v5')
    selected = None if reference else appearance or ExportAppearance()
    # Calendar callers paginate by their explicit limit, as the older path did.
    profile = replace(built_in_profile(), dates_per_page=limit)
    name, media, content = render_profile_file(document, profile=profile, appearance=selected,
        practice=practice, limit=limit, **options)
    return ('PRACTICE_' if practice else '') + name, media, content


def render_profile_file(document, *, profile=None, format='pdf', page=1, limit=31, variant='whatsapp',
                        appearance=None, practice=False, show_crest=False, show_footer_note=False, compact=False):
    if appearance is not None and not isinstance(appearance, ExportAppearance):
        raise ValueError('Use a validated shared export appearance.')
    if appearance is not None:
        profile = built_in_profile() if profile is None else profile
        palette = dict(profile.palette)
        palette.update(title=appearance.heading_background, header=appearance.heading_background,
            subtitle=appearance.background, label=appearance.heading_background, body=appearance.background,
            edge=appearance.background, ink=appearance.text, line=appearance.primary, white=appearance.heading_text)
        profile = replace(profile, palette=tuple(palette.items()))
    from nicegui_app.config import DISPLAY_PRINT_CREST_PATH
    footer_note = ''
    if show_footer_note and document.presentation.status != 'published':
        from nicegui_app.services.roster_export import _schedule_footer
        footer_note = _schedule_footer('en') + '\nInternal school document'
    projection=replace(normalize_roster(document.presentation,profile), appearance=appearance, practice=practice,
        draft=document.presentation.status == 'draft', show_crest=bool(show_crest and DISPLAY_PRINT_CREST_PATH.is_file()), footer_note=footer_note)
    p=projection.profile
    if type(limit) is not int or not 1<=limit<=31:
        raise ValueError('Choose one to 31 dates per page.')
    if format=='pdf':return _filename(document,p,'pdf'),'application/pdf',_pdf(projection,limit)
    if format not in ('png','jpg') or type(page) is not int or page<1 or variant not in ('whatsapp','avatar'):
        raise ValueError('Choose a supported image format and date page.')
    limit=profile_date_limit(p,limit)
    start=(page-1)*limit
    if start>=len(projection.dates):raise ValueError('Choose an existing date page.')
    section=_slice(projection,start,start+limit)
    content=_png(layout_projection(section, review_image=True),p,avatar=variant=='avatar',practice=practice,compact=compact,
                 background=appearance.background if appearance is not None else 'white')
    if format=='jpg':
        from PIL import Image
        with Image.open(BytesIO(content)) as image:
            output=BytesIO();image.convert('RGB').save(output,format='JPEG',quality=92,subsampling=0);content=output.getvalue()
    name = _filename(document,p,format)
    suffix = ('_Avatar' if variant == 'avatar' else '') + (f'_p{page:02d}' if len(projection.dates)>limit else '')
    language = '_EN' if p.language == 'en' else '_ZH'
    name = name.removesuffix(language+'.'+format) + suffix + language + '.' + format
    return name,'image/jpeg' if format=='jpg' else 'image/png',content


def preview_roster_svg(document, profile=None, *, page=1, limit=31, variant='whatsapp'):
    from nicegui_app.services.weekly_output import preview_image_svg
    _,_,content=render_profile_file(document,profile=profile,format='png',page=page,limit=limit,variant=variant)
    return preview_image_svg(document.presentation,content,min_width=0)
