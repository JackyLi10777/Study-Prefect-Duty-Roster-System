"""Batch dated availability, reviewed and committed as one Head operation."""
from datetime import date
from uuid import uuid4
from urllib.parse import urlencode

from nicegui import run, ui
from roster_core.command_backup_policy import receipt_backup_valid
from nicegui_app.ui.components import dialog
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.identity_scheduling import DAY_NAMES
from nicegui_app.services.workflow_types import WorkflowConflictError


async def open_head_dated_batch(portal, parent):
    if parent.blocked():
        return
    with dialog(title=L('批量設定指定日期', 'Set dates for several prefects'),
                description=L('一次選擇人員及日期；恆常可當值星期不變。',
                              'Choose people and dates together; recurring weekdays stay unchanged.'),
                presentation='sheet',test_id='head-date-batch') as modal:
        state={'busy':False,'review':None,'intent':None,'options':{},'page':1,'pages':1}
        def invalidate(_=None):
            state['review']=state['intent']=None
            preview.clear();confirmed.set_value(False);sync()
        def sync():
            locked=state['busy'] or mutation.blocked()
            for control in controls:
                control.set_enabled(not locked)
            save.set_enabled(not locked and state['review'] is not None and bool(confirmed.value))
            if locked:modal.props('persistent')
            else:modal.props(remove='persistent')
        search=ui.input(L('搜尋姓名或班別', 'Search name or class')).classes('w-full').props('data-testid=batch-date-search')
        people=ui.select({},multiple=True,with_input=True,label=L('選擇風紀（可選多人）', 'Choose prefects (multiple)'),
                         on_change=invalidate).classes('w-full').props('use-chips data-testid=batch-date-people')
        async def load(page=1):
            if state['busy'] or mutation.blocked():return
            state['busy']=True;sync()
            try:
                result=await run.io_bound(portal.head_availability_people,query=search.value or '',page=page)
                if not mutation.alive():return
                retained={key:value for key,value in state['options'].items() if key in (people.value or [])}
                retained.update({row['id']:f"{row['name']} · {row['className']}" for row in result['items']})
                state.update(options=retained,page=result['page'],pages=result['pages'])
                people.set_options(retained)
                page_label.set_text(L(f"第 {result['page']}／{result['pages']} 頁",f"Page {result['page']}/{result['pages']}"))
            except PermissionError:mutation.deny()
            except Exception:
                if mutation.alive():mutation.note(L('未能更新人員清單；原選擇保留。','Could not update people; previous selections are retained.'))
            finally:
                state['busy']=False
                if mutation.alive():sync()
        with ui.row().classes('w-full items-center gap-2'):
            find=ui.button(L('搜尋', 'Search'),on_click=lambda:load()).props('outline data-testid=batch-date-find')
            previous=ui.button(icon='chevron_left',on_click=lambda:load(max(1,state['page']-1))).props('flat round aria-label="'+L('上一頁','Previous page')+'"')
            page_label=ui.label().classes('text-sm')
            following=ui.button(icon='chevron_right',on_click=lambda:load(min(state['pages'],state['page']+1))).props('flat round aria-label="'+L('下一頁','Next page')+'"')
        search.on('keydown.enter',lambda:load())
        rule=ui.select({'weekly':L('常規更表','Regular roster'),'cp':'CP Test Revision'},value='weekly',
                       label=L('適用規則','Rules'),on_change=invalidate).classes('w-full').props('data-testid=batch-date-rule')
        with ui.row().classes('w-full gap-2'):
            start=ui.input(L('開始日期','Start date'),on_change=invalidate).props('type=date data-testid=batch-date-start').classes('grow min-w-0')
            end=ui.input(L('結束日期（包括當日）','End date (inclusive)'),on_change=invalidate).props('type=date data-testid=batch-date-end').classes('grow min-w-0')
        days=ui.select({key:L(zh,en) for key,zh,en in DAY_NAMES},multiple=True,
            value=[key for key,_,_ in DAY_NAMES[:5]],label=L('期間內適用星期','Weekdays within the period'),
            on_change=invalidate).classes('w-full').props('use-chips data-testid=batch-date-days')
        allowed=ui.radio({False:L('未能當值','Unavailable'),True:L('可當值','Available')},value=False,
            on_change=invalidate).props('inline data-testid=batch-date-allowed')
        reason=ui.input(L('原因（選填）','Reason (optional)')).classes('w-full').props('maxlength=1000 data-testid=batch-date-reason')
        preview=ui.column().classes('w-full gap-2').props('data-testid=batch-date-preview')
        status=ui.label().props('role=status aria-live=polite data-testid=batch-date-status')
        def receipt_matches(result,attempt):
            return (isinstance(result,dict) and receipt_backup_valid(result)
                and result.get('operation')=='head_dated_availability_batch'
                and result.get('commandId')==attempt['kwargs']['command_id']
                and result.get('review',{}).get('fingerprint')==attempt['expected']['fingerprint']
                and result.get('personIds')==sorted(attempt['args'][0])
                and result.get('baselineUnchanged') is True and result.get('publishedAction')=='KEEP_EXISTING')
        mutation=MemberMutation(modal,status,parent=parent,test_id='batch-date',validator=receipt_matches,concise=True,retry_backup=True,
            describe=lambda result:L(f"已更新 {len(result['changedPersonIds'])} 位風紀的日期設定。",f"Date settings updated for {len(result['changedPersonIds'])} prefects.")
                if result['status']=='saved' else L('所選設定已符合，毋須更改。','The selected settings already match; no changes were needed.'))
        def intent():
            return (tuple(sorted(people.value or [])),date.fromisoformat(start.value or ''),
                    date.fromisoformat(end.value or ''),tuple(days.value or [])),{'allowed':allowed.value,'rule_profile':rule.value}
        def render_affected(reviewed, *, expand=False):
            affected=[(row,duty) for row in reviewed['people'] for duty in row['affected']]
            if not affected:
                ui.label(L('沒有受影響的已發布當值。','No published duties are affected.'))
                return
            ui.label(L(f'{len(affected)} 項已發布當值需另行核對；本次不會自動換人。',
                       f'{len(affected)} published duties need separate review; this action does not replace anyone.')).classes('font-medium')
            with ui.expansion(L('查看受影響當值','View affected duties'),value=expand).classes('w-full'):
                for person,duty in affected:
                    query=urlencode({'publication':duty['scheduleId'],'task':'published'})
                    day=date.fromisoformat(duty['date'])
                    ui.link(f"{person['name']} · {date_range_text(day,day)} · "+L('核對更表','Review roster'),'/members/head?'+query).props('data-testid=batch-date-duty-link')
        async def inspect():
            if state['busy'] or mutation.blocked():return
            state['busy']=True;sync()
            try:
                args,kwargs=intent()
                reviewed=await run.io_bound(lambda:portal.preview_head_dated_batch(*args,**kwargs))
                if not mutation.alive():return
                state.update(review=reviewed,intent=(args,kwargs));confirmed.set_value(False);preview.clear()
                with preview:
                    ui.label(date_range_text(args[1],args[2])).classes('font-semibold')
                    columns=[{'name':'name','field':'name','label':L('風紀','Prefect'),'align':'left'},
                             {'name':'className','field':'className','label':L('班別','Class'),'align':'left'},
                             {'name':'changedDates','field':'changedDates','label':L('變更日數','Changed dates'),'align':'right'}]
                    ui.table(columns=columns,rows=[{key:row[key] for key in ('personId','name','className','changedDates')} for row in reviewed['people']],row_key='personId').classes('w-full').props('dense flat hide-bottom')
                    render_affected(reviewed)
                mutation.note(L('請核對後確認儲存。','Review the changes before saving.'))
            except PermissionError:mutation.deny()
            except (ValueError,TypeError,WorkflowConflictError):
                if mutation.alive():mutation.note(L('請選擇人員、有效日期及適用星期；日期須在現行學年隊籍內。','Choose people, valid dates and weekdays within their current school-year memberships.'))
            finally:
                state['busy']=False
                if mutation.alive():sync()
        async def submit():
            if state['busy'] or mutation.blocked() or not state['review'] or not confirmed.value:return
            args,kwargs=state['intent'];reviewed=state['review']
            if intent()!=(args,kwargs):invalidate();return
            note=await ui.run_javascript(f"(() => {{const el=document.getElementById('c{reason.id}'); return (el.matches('input')?el:el.querySelector('input')).value;}})()",timeout=5)
            command='head-date-batch:'+uuid4().hex
            async def settled(result):
                if mutation.pending_backup():return
                latest=await run.io_bound(lambda:portal.preview_head_dated_batch(*args,**kwargs))
                if not mutation.alive():return
                state['review']=state['intent']=None
                confirmed.set_value(False)
                preview.clear()
                with preview:
                    render_affected(latest,expand=True)
                mutation.projection_loaded()
            async def after_retry():
                if mutation.alive():sync()
            state['busy']=True;sync()
            try:
                await mutation.submit(portal.save_head_dated_batch,args,
                    {**kwargs,'reason':note,'preview_fingerprint':reviewed['fingerprint'],'command_id':command},
                    expected={'fingerprint':reviewed['fingerprint']},after=settled,after_retry=after_retry,result_path=None)
            finally:
                state['busy']=False
                if mutation.alive():sync()
        inspect_button=ui.button(L('預覽整批變更','Preview all changes'),on_click=inspect).props('outline data-testid=batch-date-review')
        confirmed=ui.checkbox(L('我已核對人員、日期及已發布安排','I reviewed the people, dates and published duties'),on_change=lambda _:sync()).props('data-testid=batch-date-confirm')
        with ui.row().classes('w-full gap-2'):
            save=ui.button(L('確認儲存','Save changes'),on_click=submit).props('data-testid=batch-date-save')
            close=ui.button(L('關閉','Close'),on_click=modal.close).props('flat')
        controls=[search,people,find,previous,following,rule,start,end,days,allowed,reason,inspect_button,confirmed,close]
        modal.on('hide',modal.delete)
        modal.open()
        await load()
