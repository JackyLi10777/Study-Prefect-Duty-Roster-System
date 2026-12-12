"""Preview a proposed policy against saved rosters without scheduling activation."""
from datetime import date
from nicegui import ui
from nicegui_app.ui.components import dialog
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.roster_context import roster_route
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def open_policy_impact(workflow, base, proposed, *, run_action):
    first, last = date(base.year_start,9,1), date(base.year_start+1,8,31)
    initial = min(last,max(first,date.today()))
    labels = {
        'staffing':('所需人數','Staffing'), 'availability':('開放／停開','Open / closed'),
        'location':('地點','Location'), 'name':('崗位名稱','Post name'), 'hours':('時段','Hours'),
        'fixed_person':('固定人選','Fixed assignee'), 'rotation':('星期五輪值','Friday rotation'),
        'fallback':('固定日替補次序','Fixed-day replacement order'),
        'opening':('開放時段','Opening hours'), 'service':('當值時段','Duty hours'),
        'display_position':('更表顯示次序','Roster display order'),
        'name_zh':('中文名稱','Chinese name'),
        'workload_weight':('每次當值分值','Duty workload points'),
        'eligibility':('當值資格','Duty eligibility'),
        'training':('培訓資格','Training qualification'),
        'allocation':('普通服務分配方式','Ordinary service allocation'),
        'archived':('封存狀態','Archived'),
        'public_visible':('對外分享','Public sharing'),
    }
    with dialog(title=L('預覽更表影響','Preview roster impact'),
                description=L('比較本頁設定與已保存更表。日期只供預覽，不會排程套用、改表或發送通知。',
                    'Compare this form’s settings with saved rosters. This date is for preview only; it does not schedule activation, change rosters or send notices.'),
                presentation='sheet',test_id='policy-impact-dialog') as modal:
        selected = ui.input(L('從此日期起比較','Compare duties from'),value=initial.isoformat()).props(
            f'type=date min={first.isoformat()} max={last.isoformat()} data-testid=policy-impact-date').classes('w-full')
        status = ui.label().props('role=status aria-live=polite data-testid=policy-impact-status')
        results = ui.column().classes('w-full').style('min-width:0').props('data-testid=policy-impact-results')
        async def preview():
            check.disable();results.clear()
            try:
                value = await ui.run_javascript(f"(() => {{const el=document.getElementById('c{selected.id}'); return (el.matches('input')?el:el.querySelector('input')).value;}})()")
                start = date.fromisoformat(value)
                if not first <= start <= last:raise ValueError()
            except (ValueError, TypeError, TimeoutError):
                if modal.is_deleted:return
                status.set_text(L('請選擇本學年內的有效日期。','Choose a valid date within this school year.'))
                check.enable();return
            if modal.is_deleted:return
            status.set_text(L('正在比較已保存安排…','Comparing saved arrangements…'))
            data = await run_action(lambda:workflow.policy_impact_preview(base.year_start,proposed,start))
            if modal.is_deleted:return
            check.enable()
            if data is _OPERATION_FAILED:
                status.set_text(L('未能讀取目前安排；設定及更表未改動。','Could not read the current arrangements. Settings and rosters are unchanged.'))
                return
            status.set_text(L(f'{len(data)} 份更表需要重新核對。' if data else '沒有已保存的常規更表受影響。',
                              f'{len(data)} rosters need review.' if data else 'No saved regular rosters are affected.'))
            with results:
                for index,item in enumerate(data):
                    kind = L('已發布','Published') if item.kind == 'published' else L('草稿','Draft')
                    title = f'{kind} · {date_range_text(item.dates[0],item.dates[-1])} · v{item.version}'
                    with ui.expansion(title,value=index==0).classes('w-full'):
                        if item.conflict:
                            ui.label(L('現有停開／重新開放安排與新設定不相容，須先在原更表核對。',
                                       'Existing closure or reopening exceptions conflict with these settings. Review the original roster first.'))
                        if item.duties:
                            def change_text(duty):
                                def value(key, text):
                                    if key == 'archived':
                                        return L('已封存', 'Archived') if text == 'true' else L('未封存', 'Not archived')
                                    if key == 'public_visible':
                                        return L('列入分享', 'Included') if text == 'true' else L('只供內部', 'Internal only')
                                    return text
                                descriptions = [f'{L(*labels[key])}：{value(key, old)} → {value(key, new)}' for key,old,new in duty.details]
                                described = {key for key,_,_ in duty.details}
                                if {'opening','service'} & described:described.add('hours')
                                return '\n'.join(descriptions + [L(*labels[key]) for key in duty.changes if key not in described])
                            rows = [dict(id=n,date=f'{d.duty_date.day}/{d.duty_date.month}',post=business_label(d.business, d.display_name or next((p.display_name for p in proposed.businesses if p.business == d.business), None)),
                                         duty=d.seat_index,changes=change_text(d))
                                    for n,d in enumerate(item.duties)]
                            table = ui.table(columns=[dict(name=k,field=k,label=L(*label),align='left',
                                style='white-space:nowrap' if k in ('date','duty') else 'white-space:pre-line') for k,label in (
                                ('date',('日期','Date')),('post',('崗位','Post')),('duty',('項次','Duty')),('changes',('需核對','Review')))],
                                rows=rows,row_key='id',pagination=10).classes('w-full sy-settings-diff').props('flat dense wrap-cells')
                            if len(rows) <= 10:
                                table.props('hide-bottom')
                            else:
                                table.props(f'rows-per-page-label="{L("每頁顯示", "Rows per page")}"')
                                table.props(':pagination-label="(first,last,total) => first + \'–\' + last + \' / \' + total"')
                        ui.link(L('在新分頁檢視原更表','View original roster in a new tab'),
                                roster_route('/rosters/'+item.identity),new_tab=True).classes('text-primary')
        check = ui.button(L('比較影響','Compare impact'),on_click=preview).props('outline data-testid=policy-impact-check')
        ui.button(L('返回設定','Back to settings'),on_click=modal.close).props('flat data-testid=policy-impact-close')
    modal.on('hide',modal.delete)
    modal.open()
