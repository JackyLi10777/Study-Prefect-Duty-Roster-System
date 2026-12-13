"""Head exports bound to an authorized roster version and frozen options."""
from dataclasses import dataclass, replace
from nicegui_app.services.export_appearance import ExportAppearance
from nicegui_app.services.roster_export_profile import RosterExportProfile
import hashlib

from nicegui_app.access_context import AccessMode
from nicegui_app.services.dated_document import current_dated_snapshot, dated_document
from nicegui_app.services.guest_downloads import guest_download_registry
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.publication import PublicationId, encode_publication
from roster_core.schedule_draft import encode_draft


@dataclass(frozen=True)
class HeadRosterExportOptions:
    format: str
    variant: str = 'whatsapp'
    language: str = 'en'
    page: int = 1
    limit: int | None = None
    style: str = 'saved'
    appearance: ExportAppearance | None = None
    profile: RosterExportProfile | None = None
    profile_version: int | None = None

    def __post_init__(self):
        if self.limit is None:
            object.__setattr__(self, 'limit', 31 if self.profile is not None else 10)
        if (self.format not in ('pdf', 'png', 'jpg', 'xlsx') or self.variant not in ('whatsapp', 'avatar')
                or self.language not in ('zh', 'en') or self.style not in ('saved', 'fixed', 'custom')
                or type(self.page) is not int or self.page < 1 or type(self.limit) is not int or not 1 <= self.limit <= (31 if self.profile is not None else 10)
                or (self.style == 'custom' and not isinstance(self.appearance, ExportAppearance))
                or (self.style != 'custom' and self.appearance is not None)):
            raise ValueError('Choose supported export options.')
        if self.profile is not None:
            if (type(self.profile) is not RosterExportProfile or self.appearance is not None
                    or type(self.profile_version) is not int or self.profile_version < 1):
                raise ValueError('Choose a saved export profile version.')
        elif self.profile_version is not None:
            raise ValueError('Choose the profile for this version.')
        # Keep older callers valid, while tickets record the actual file language.
        object.__setattr__(self, 'language', 'en')

    def section(self, document):
        presentation = document.presentation
        weekly = presentation.mode == 'weekly'
        image = self.format in ('png', 'jpg')
        effective_limit = self.limit
        if self.profile is not None:
            from nicegui_app.services.weekly_output import normalize_roster, profile_date_limit
            visible = normalize_roster(presentation, self.profile).dates
            indexes = [i for i, day in enumerate(presentation.days) if day.duty_date in visible]
            presentation = replace(presentation,
                days=tuple(presentation.days[i] for i in indexes),
                rows=tuple(replace(row, cells=tuple(row.cells[i] for i in indexes)) for row in presentation.rows))
            effective_limit = profile_date_limit(self.profile, self.limit)
        if self.format == 'xlsx' and (not supports_workbook(presentation) or self.style == 'custom'):
            raise ValueError('Excel requires a saved dated roster and the school layout.')
        if self.profile is None and self.style == 'fixed' and not weekly and self.format != 'xlsx':
            raise ValueError('The fixed school layout requires an ordinary weekly roster.')
        if self.style != 'saved' and ((not image or not weekly) and self.variant != 'whatsapp'):
            raise ValueError('Choose the image layout for a regular roster image only.')
        if image and self.profile is not None:
            pages = (len(presentation.days) + effective_limit - 1) // effective_limit
            if self.page > pages:
                raise ValueError('Choose a page from the actual date range.')
            start = (self.page - 1) * effective_limit
            return replace(presentation, days=presentation.days[start:start + effective_limit],
                rows=tuple(replace(row, cells=row.cells[start:start + effective_limit]) for row in presentation.rows)), pages
        if image and not weekly:
            pages = presentation.date_pages(effective_limit)
            if self.page > len(pages):
                raise ValueError('Choose a page from the actual date range.')
            return pages[self.page - 1], len(pages)
        if self.page != 1 or (self.profile is None and self.limit != 10):
            raise ValueError('Set the page and date count only for CP/custom images.')
        return presentation, 1


@dataclass(frozen=True)
class PreparedHeadRosterExport:
    digest: str
    options: HeadRosterExportOptions
    file: tuple[str, str, bytes]


def supports_workbook(presentation):
    from nicegui_app.services.weekly_output import workbook_matrix
    try:
        workbook_matrix(presentation)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class HeadRosterDownloadAuthority:
    subject: str
    identity: str
    version: int
    digest: str
    scope_token: str | None = None
    options: HeadRosterExportOptions | None = None

    def __post_init__(self):
        import re
        if (type(self.subject) is not str or not 1<=len(self.subject)<=256
                or type(self.identity) is not str or not self.identity.startswith(('DRAFT-','ROSTER-'))
                or type(self.version) is not int or self.version<1
                or type(self.digest) is not str or re.fullmatch('[0-9a-f]{64}',self.digest) is None
                or self.options is not None and type(self.options) is not HeadRosterExportOptions):
            raise ValueError('Use the exact Head export source authority.')


def document_digest(document):
    value=document.snapshot
    raw=encode_publication(value) if hasattr(value,'identity') else encode_draft(value.draft)
    return hashlib.sha256(raw.encode('utf8')).hexdigest()


def capture(portal,identity,expected_version, *, for_group=False):
    if type(identity) is not str or type(expected_version) is not int or expected_version<1:
        raise ValueError('Select an exact weekly roster version.')
    typed=PublicationId(identity) if identity.startswith('ROSTER-') else identity
    def read():
        value=current_dated_snapshot(portal._workflow,typed)
        if isinstance(typed,PublicationId) and value.status!='published':
            raise ValueError('Only a current saved draft or published roster can be exported here.')
        if isinstance(typed,PublicationId):
            from roster_core.publication import effective_occupancy
            if any(item.team_id!='study_prefects' for item in effective_occupancy((value,))):
                raise PermissionError('This roster belongs to another team.')
        if value.version!=expected_version:
            raise WorkflowConflictError('The roster changed. Reload it before exporting.')
        return dated_document(value)
    workspace = portal.roster_workspace()
    target = workspace._target(publication=typed if isinstance(typed, PublicationId) else None,
                               draft=None if isinstance(typed, PublicationId) else typed)
    if not for_group:
        return portal._head_roster_call(read, operations=(), target=target)

    # Use the same authority clock as My duties and the exact revision, not the
    # original draft date, the newest revision of a different roster or device time.
    def group_target(session, year):
        nonlocal published_at, clock
        from sqlalchemy import select
        from nicegui_app.persistence.models import PublicationRevisionRecord as Revision
        from nicegui_app.services.member_authorization import member_business_time

        target(session, year)
        if isinstance(typed, PublicationId):
            clock = member_business_time(session)
            published_at = session.scalar(select(Revision.created_at).where(
                Revision.schedule_id == identity, Revision.version == expected_version))

    published_at = clock = None
    document = portal._head_roster_call(read, operations=(), target=group_target)
    return document, published_at, clock


def render(document, *, format, variant='whatsapp', language='en', page=1,
           limit=None, style='saved', appearance=None, profile=None, profile_version=None):
    options = HeadRosterExportOptions(format, variant, language, page, limit, style, appearance,
                                     profile, profile_version)
    options.section(document)
    language = options.language
    limit = options.limit
    if profile is not None:
        if format == 'xlsx':
            from nicegui_app.services.weekly_output import render_weekly_xlsx
            return render_weekly_xlsx(document, profile=profile)
        from nicegui_app.services.weekly_output import render_profile_file
        return render_profile_file(document, profile=profile, format=format,
                                   page=page, limit=limit, variant=variant)
    if style != 'saved':
        from nicegui_app.services.weekly_format import PRESET
        document = replace(document, presentation=replace(document.presentation,
            output_style=PRESET if style == 'fixed' else None))
    if format=='xlsx':
        from nicegui_app.services.weekly_output import render_weekly_xlsx
        return render_weekly_xlsx(document)
    if format=='pdf':
        from nicegui_app.services.roster_export import render_roster_pdf
        value=render_roster_pdf(document, language=language, appearance=appearance)
        return value.filename,'application/pdf',value.content
    if document.presentation.status == 'draft' and style == 'saved':
        raise ValueError('Choose an explicit layout for draft images.')
    if document.presentation.status not in ('draft', 'published'):
        raise ValueError('Choose a saved draft or current published roster.')
    if document.presentation.mode != 'weekly':
        from nicegui_app.services.roster_image_export import render_calendar_png_page, roster_jpeg
        value = render_calendar_png_page(document, page=page, limit=limit, language=language, appearance=appearance)
        if format == 'jpg':
            value = roster_jpeg(value)
    else:
        from nicegui_app.services.roster_image_export import render_roster_png_file, roster_jpeg
        value = render_roster_png_file(document, variant=variant, language=language, appearance=appearance)
        if format == 'jpg':
            value = roster_jpeg(value)
    filename = ('DRAFT_' if document.presentation.status == 'draft' else '') + value.filename
    return filename, value.media_type, value.content


def share_document(document):
    """Remove private assignments before rendering, while retaining the original source for authorization."""
    from nicegui_app.services.dated_document import internal_only_duties
    source = document.snapshot
    plan = source.draft if hasattr(source, 'draft') else source.plan
    return replace(document, presentation=document.presentation.for_sharing(internal_only_duties(plan)))


def prepare_group_image(shared, options):
    from nicegui_app.services.weekly_output import render_profile_file
    if options.format != 'png' or options.variant != 'whatsapp':
        raise ValueError('Share a roster PNG.')
    from nicegui_app.services.roster_export_profile import built_in_profile
    profile = options.profile or replace(built_in_profile(), dates_per_page=options.limit)
    _, media, content = render_profile_file(shared, format='png', compact=True, profile=profile,
        appearance=options.appearance, page=options.page, limit=options.limit)
    # Neither the internal profile label nor the download token belongs in a group.
    first = shared.presentation.week_start
    prefix = 'DRAFT_' if shared.presentation.status == 'draft' else ''
    name = f'{prefix}Duty_Roster_{first:%Y%m%d}_v{shared.presentation.version}_p{options.page}.png'
    return PreparedHeadRosterExport(document_digest(shared), options, (name, media, content))


def prepare(document, options):
    if type(options) is not HeadRosterExportOptions:
        raise ValueError('Use explicit, validated Head roster export choices.')
    return PreparedHeadRosterExport(document_digest(document), options, render(
        document, format=options.format, variant=options.variant, language=options.language,
        page=options.page, limit=options.limit, style=options.style, appearance=options.appearance,
        profile=options.profile, profile_version=options.profile_version))


def issue(portal,document,file):
    principal=portal._guard()
    if principal.mode is not AccessMode.MEMBER:raise PermissionError('A current Member-mode Head is required.')
    identity=document.presentation.roster_week_id
    # Presentation's identifier is also the exact source selected for revalidation.
    current=capture(portal,identity,document.snapshot.version)
    if current!=document:raise WorkflowConflictError('The export source changed; prepare it again.')
    digest = document_digest(document)
    options = None
    if type(file) is PreparedHeadRosterExport:
        options = file.options
        options.section(current)
        if file.digest != digest:
            raise WorkflowConflictError('The prepared export differs from the authorized source.')
        if options.profile is not None:
            saved = portal.roster_workspace().export_profile(
                options.profile.profile_id, version=options.profile_version)
            if saved.profile != options.profile:
                raise WorkflowConflictError('The selected profile differs from its saved version.')
        file = file.file
    filename,media_type,content=file
    if options is not None:
        media = {'pdf': 'application/pdf', 'png': 'image/png', 'jpg': 'image/jpeg',
                 'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
        if media_type != media[options.format] or not filename.lower().endswith('.' + options.format):
            raise ValueError('The prepared file differs from the selected format.')
    authority=HeadRosterDownloadAuthority(principal.subject,identity,document.snapshot.version,digest,portal.study_scope_token,options)
    ticket=guest_download_registry().issue(access_mode=AccessMode.MEMBER,session_id=principal.session_id,
        filename=filename,media_type=media_type,content=content,head_roster=authority)
    return ticket


def authorize(portal,authority):
    if (type(authority) is not HeadRosterDownloadAuthority or portal._guard().subject != authority.subject
            or authority.scope_token != portal.study_scope_token):
        raise PermissionError('This is not your Head roster download.')
    document=capture(portal,authority.identity,authority.version)
    if document_digest(document)!=authority.digest:raise WorkflowConflictError('The prepared roster is stale.')
    if authority.options is not None:
        authority.options.section(document)
    return True
