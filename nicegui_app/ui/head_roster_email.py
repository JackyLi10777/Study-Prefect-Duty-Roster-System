"""One deliberate notification after publication. No auto-send on page load or retry."""
from nicegui import run, ui
from sqlalchemy.exc import SQLAlchemyError

from nicegui_app.ui.components import action, native_dialog
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.member_surface import L


async def open_roster_email(portal, owner, publication):
    from nicegui_app.ui.head_sharing import mount_dialog
    if not owner.alive() or owner.navigation_locked() or getattr(owner, '_head_export_request', None):
        return
    identity, version = publication.identity.value, publication.version
    dates = publication.plan.schedule.dates
    service = portal.roster_email()
    generation, review, sending = 0, None, False

    def alive():
        return not dialog.is_deleted and owner.alive()

    async def refresh():
        nonlocal generation, review
        if sending or not alive():
            return
        generation += 1
        current = generation
        review = None
        send.disable()
        send.set_visibility(False)
        retry.set_visibility(False)
        detail.clear()
        status.set_text(L('正在核對收件人…', 'Checking recipients…'))
        try:
            result = await run.io_bound(service.preview, identity, version, audience.value)
        except PermissionError:
            if alive():
                dialog.run_method('close')
                owner.deny()
            return
        except (ValueError, RuntimeError, SQLAlchemyError, OSError):
            if alive() and current == generation:
                status.set_text(L('未能核對此版本。請重新載入已發布更表。', 'Reload the published roster to check the current version.'))
            return
        if current != generation or not alive():
            return
        review = result
        ready, total = result['ready'], result['total']
        if not total:
            status.set_text(L('這份更表沒有人當值。如須通知停開安排，可選全隊。',
                              'No one is assigned. Choose the whole team to announce a closure.'))
            return
        status.set_text(L(f'可寄給 {ready} 人，共 {total} 人', f'{ready} of {total} can be emailed') if result['enabled']
                        else L(f'{total} 人中有 {ready} 人可收電郵', f'{ready} of {total} have an eligible address'))
        with detail:
            for key, zh, en in (
                ('missing', '人沒有可用的電郵地址', 'No verified email available'),
                ('accepted', '封已獲郵件服務接收，不會重寄', 'Accepted by the mail service, excluded'),
                ('unknown', '封待核對，暫不重寄', 'Delivery uncertain, excluded'),
                ('retry', '封上次被拒，今次會重試', 'Previously refused, included for retry'),
                ('overlap', '人已獲寄登入連結，今次會補寄個人安排', 'Sent the team link earlier, now adding their own duties'),
            ):
                if not (count := result[key]):
                    continue
                summary = L(f'{count} {zh}', f'{en} · {count}')
                if recipients := result['followUp'].get(key):
                    with ui.element('details').classes('sy-mail-follow-up').props(f'data-testid="roster-mail-{key}"'):
                        with ui.element('summary'):
                            ui.label(summary)
                        with ui.element('ul'):
                            for name, school_class in recipients:
                                with ui.element('li'):
                                    ui.label(name)
                                    ui.label(school_class)
                else:
                    ui.label(summary)
            if not result['enabled']:
                ui.label(L('電郵服務尚未啟用，只供預覽。', 'Email is not enabled. Preview only.')).props('data-testid=roster-mail-off')
            if result['sample']:
                label = L('電郵樣本 · 每人只看到自己的安排', 'Sample · each recipient sees only their own duties') if result['mode'] == 'assigned' else L(
                    '電郵樣本 · 逐人寄出，不附當值名單', 'Sample · sent individually, without the team list')
                ui.label(label).classes('sy-mail-example')
                ui.label(result['subject']).classes('font-semibold').props('lang=en data-testid=roster-mail-subject')
                ui.label(result['sample']).classes('sy-mail-body').props('data-testid=roster-mail-sample')
        if ready and result['enabled']:
            follow_up = result['overlap'] == ready
            send.set_text(L(f'補寄個人安排給 {ready} 人', f'Send duties to {ready}') if follow_up else
                          L(f'寄給 {ready} 人', f'Email {ready}'))
            send.enable()
            send.set_visibility(True)

    async def deliver():
        nonlocal sending
        if (sending or not alive() or owner.navigation_locked() or not review or review['mode'] != audience.value
                or not review['enabled'] or not review['ready']):
            return
        sending = True
        audience.disable()
        send.disable()
        status.set_text(L('逐一寄送中，請稍候…', 'Sending individual messages…'))
        try:
            outcome = await run.io_bound(service.send, identity, version, review['mode'],
                                          fingerprint=review['fingerprint'], confirmed=True)
        except (PermissionError, ValueError, RuntimeError, SQLAlchemyError, OSError):
            if alive():
                status.set_text(L('寄送中斷。請先核對寄送紀錄，毋須重新發布。',
                                  'Sending interrupted. Check the results before trying again.'))
        else:
            if alive():
                parts = [L(f"郵件服務已接收 {outcome['accepted']} 封", f"Mail service accepted {outcome['accepted']}")]
                for key, zh, en in (('failed', '未獲接收', 'refused'), ('unknown', '結果待核對', 'unconfirmed'),
                                    ('remaining', '尚未處理', 'not processed')):
                    if count := outcome[key]:
                        parts.append(L(f'{count} 封{zh}', f'{count} {en}'))
                status.set_text(' · '.join(parts))
        finally:
            sending = False
            if alive():
                detail.clear()
                audience.enable()
                send.set_visibility(False)
                retry.set_visibility(True)
                status.run_method('focus')

    with native_dialog(title=L('電郵通知', 'Notify by email'), description='', test_id='roster-mail-dialog') as dialog:
        dialog.classes('sy-roster-mail')
        with ui.element('div').classes('sy-mail-review'):
            ui.label(f'{date_range_text(dates[0], dates[-1])} · v{version}').classes('sy-mail-period')
            audience = ui.radio({'assigned': L('有當值的風紀', 'Assigned prefects'), 'team': L('全隊', 'Whole team')},
                value='assigned', on_change=refresh).props('inline data-testid=roster-mail-audience aria-label="' +
                    L('收件人', 'Recipients') + '"')
            status = ui.label().classes('sy-mail-status').props('data-testid=roster-mail-status role=status aria-live=polite tabindex=-1')
            detail = ui.column().classes('sy-mail-details')
        with ui.row().classes('sy-mail-actions'):
            send = action('', on_click=deliver, test_id='roster-mail-send')
            retry = action(L('核對寄送紀錄', 'Check sending history'), on_click=refresh, variant='secondary', test_id='roster-mail-history')
            action(L('關閉', 'Close'), on_click=lambda: dialog.run_method('close'), variant='quiet', test_id='roster-mail-close')
    mount_dialog(owner, dialog)
    await refresh()
