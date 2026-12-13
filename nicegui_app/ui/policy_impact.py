"""Preview a proposed policy against saved rosters without scheduling activation."""
from datetime import date
from nicegui import ui
from roster_core.effective_policy import PolicyCalendar
from nicegui_app.ui.components import dialog
from nicegui_app.services.roster_presentation import display_business_name, standard_weekly_label
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.roster_context import roster_route
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def _post_title(duty, name, *, prior=False):
    custom = duty.prior_custom_display if prior else duty.custom_display
    label = display_business_name(duty.business, name, custom_display=custom)
    return standard_weekly_label(duty.business, label, custom_display=custom)


def _change_text(duty, labels):
    def value(key, text, *, prior=False):
        if key == 'name':
            return _post_title(duty, text, prior=prior)
        if key == 'availability':
            return {
                'required': L('開放', 'Open'),
                'day_closed': L('整日停開', 'Day closed'),
                'business_closed': L('服務停開', 'Service closed'),
                'unavailable': L('此席停開', 'Position closed'),
            }[text]
        if key == 'archived':
            return L('已封存', 'Archived') if text == 'true' else L('未封存', 'Not archived')
        if key == 'public_visible':
            return L('列入分享', 'Included') if text == 'true' else L('只供內部', 'Internal only')
        return text
    descriptions = []
    for key, old, new in duty.details:
        if key == 'rotation':
            descriptions.append(L('輪值人數', 'Friday pool') + f' {old}\u00a0→\u00a0{new}')
        elif key == 'staffing':
            descriptions.append(L('新增一席', 'Added') if new == '1' else L('減少一席', 'Removed'))
        else:
            prefix = '' if key == 'availability' else L(labels[key][0] + '：', labels[key][1] + ' ')
            descriptions.append(f'{prefix}{value(key, old, prior=True)} → {value(key, new)}')
    described = {key for key,_,_ in duty.details}
    if {'opening','service'} & described:described.add('hours')
    return '\n'.join(descriptions + [L(*labels[key]) for key in duty.changes if key not in described])


def open_policy_impact(workflow, base, proposed, *, run_action, return_focus_id=None):
    calendar = isinstance(proposed, PolicyCalendar)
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
                description=(L('按日曆逐日比較常規更表。原有草稿及已發布安排會保留。',
                               'Compare regular rosters by duty date. Drafts and published duties stay unchanged.')
                             if calendar else L('按本頁設定比較常規更表。預覽不會改表或發送通知。',
                                                'Compare regular rosters with these settings. No changes or notices are sent.')),
                presentation='sheet',test_id='policy-impact-dialog') as modal:
        modal.classes('sy-impact-modal')
        ui.add_css('''
        .sy-impact-modal .sy-dialog{max-width:680px}
        .sy-impact-modal .sy-settings-diff td{font-variant-numeric:tabular-nums;word-break:keep-all;overflow-wrap:anywhere}
        .sy-impact-table .q-table td:first-child{width:1%}
        .sy-impact-table .q-table td:nth-child(2){min-width:6.4em}
        .sy-impact-table .q-table td:last-child{min-width:6em;word-break:normal}
        @media(max-width:400px){
            .sy-impact-modal .q-expansion-item>.q-expansion-item__container>.q-item{padding-inline:4px}
            .sy-impact-modal .nicegui-expansion-content{padding-inline:0}
            .sy-impact-modal .sy-settings-diff .q-table :is(td,th){padding-inline:4px}
        }
        ''')
        selected = ui.input(L('從此日期起比較','Compare duties from'),value=initial.isoformat()).props(
            f'type=date min={first.isoformat()} max={last.isoformat()} data-testid=policy-impact-date').classes('w-full')
        status = ui.label().classes('text-sm mt-2').props('role=status aria-live=polite data-testid=policy-impact-status')
        results = ui.column().classes('w-full').style('min-width:0').props('data-testid=policy-impact-results')
        async def preview():
            check.disable()
            results.clear()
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
            selected.disable()
            data = await run_action(lambda:workflow.policy_impact_preview(base.year_start,proposed,start))
            if modal.is_deleted:return
            selected.enable()
            check.enable()
            if data is _OPERATION_FAILED:
                status.set_text(L('未能讀取目前安排；設定及更表未改動。','Could not read the current arrangements. Settings and rosters are unchanged.'))
                return
            if not data:
                status.set_text(L('沒有已儲存的常規更表受影響。', 'No saved regular rosters are affected.'))
                return
            status.set_text(L(f'{len(data)} 份常規更表有差異。',
                              '1 regular roster differs.' if len(data) == 1 else f'{len(data)} regular rosters differ.'))
            from nicegui_app.ui.policy_calendar import calendar_service_names
            post_names = {}
            with results:
                for index,item in enumerate(data):
                    kind = L('已發布','Published') if item.kind == 'published' else L('草稿','Draft')
                    title = date_range_text(item.dates[0], item.dates[-1])
                    with ui.expansion(title, caption=f'{kind} · v{item.version}', value=index==0).classes('w-full'):
                        if item.conflict:
                            ui.label(L('現有停開／重新開放安排與新設定不相容，須先在原更表核對。',
                                       'Existing closure or reopening exceptions conflict with these settings. Review the original roster first.'))
                        if item.duties:
                            rows = []
                            for n, duty in enumerate(item.duties):
                                if duty.duty_date not in post_names:
                                    policy = proposed.for_date(duty.duty_date).policy if calendar else proposed
                                    post_names[duty.duty_date] = calendar_service_names((policy,))
                                name = (post_names[duty.duty_date].get(duty.business.value)
                                        or _post_title(duty, duty.display_name))
                                if duty.multiple:
                                    name += L(f' · 第\u00a0{duty.seat_index}\u00a0席', f' · #{duty.seat_index}')
                                rows.append(dict(id=n, date=f'{duty.duty_date.day}/{duty.duty_date.month}',
                                                 post=name, changes=_change_text(duty, labels)))
                            table = ui.table(columns=[dict(name=k, field=k, label=L(*label), align='left',
                                style='white-space:nowrap' if k == 'date' else 'white-space:pre-line') for k,label in (
                                ('date',('日期','Date')), ('post',('崗位','Post')), ('changes',('變動','Changes')))],
                                rows=rows,row_key='id',pagination=10).classes('w-full sy-settings-diff sy-impact-table').props('flat dense wrap-cells')
                            if len(rows) <= 10:
                                table.props('hide-bottom')
                            else:
                                table.props(f'rows-per-page-label="{L("每頁顯示", "Rows per page")}"')
                                table.props(':pagination-label="(first,last,total) => first + \'–\' + last + \' / \' + total"')
                        ui.link(L('在新分頁檢視原更表','View original roster in a new tab'),
                                roster_route('/rosters/'+item.identity),new_tab=True).classes('text-primary')
        check = ui.button(L('比較影響','Compare impact'),on_click=preview).props('outline data-testid=policy-impact-check')
        back = L('返回日曆', 'Back to calendar') if calendar else L('返回設定', 'Back to settings')
        ui.button(back, on_click=modal.close).props('flat data-testid=policy-impact-close')
        def changed():
            results.clear()
            status.set_text('')
        selected.on_value_change(changed)
    if calendar:
        modal.on('show', preview)
    def closed():
        modal.delete()
        if return_focus_id is not None:
            ui.run_javascript(f"document.getElementById('c{return_focus_id}')?.focus({{preventScroll:true}})")
    modal.on('hide', closed)
    modal.on('keydown', modal.close, js_handler="""event => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return;
      event.preventDefault(); event.stopPropagation(); emit();
    }""")
    modal.open()
