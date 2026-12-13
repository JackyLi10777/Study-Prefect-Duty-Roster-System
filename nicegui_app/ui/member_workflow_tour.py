"""Read-only tour targets for the authenticated member's actual request form."""
import re

from nicegui import ui

from nicegui_app.ui.member_surface import L
from nicegui_app.ui.trial_navigation import guarded_navigation_link


def unavailable_duty(message, *, alert=True):
    with ui.column().classes('gap-1') as panel:
        ui.label(message).props(f'role={"alert" if alert else "status"} data-testid=duty-request-unavailable')
        guarded_navigation_link(ui.link(L('返回我的當值', 'Back to my duties'), '/members')).props(
            'data-testid=duty-request-back')
    return panel


def member_tour_groups(context, path, query, word):
    if context.get('readerOnly') or context.get('role') == 'operator':
        return []

    def target(name, zh, en, hint, explanation, *, focus=False, selector=None):
        return dict(selector=selector or f'[data-testid="{name}"]', title=word(zh, en),
                    text=word(hint, explanation), continueHere=focus)

    def group(when, *steps):
        return dict(when=f'[data-testid="{when}"]', steps=list(steps))

    if re.fullmatch(r'/members/exchanges/[a-f0-9-]{36}', path):
        return [group('exchange-state',
            target('exchange-state', '申請狀態', 'Request status',
                   '核對目前是待回覆、已結束，還是安排已生效。', 'Check whether the request is awaiting a reply, has closed, or has taken effect.'),
            target('exchange-next-actor', '下一步', 'Who acts next',
                   '按這裏顯示的當前狀態，查看輪到誰處理。', 'Check who can act at this stage.'),
            target('exchange-reply-deadline', '處理期限', 'Deadline',
                   '先看這一步的期限。回覆後，請留意最後套用時間。', 'Check the deadline for this step. After a reply, check the final cutoff.',
                   selector='[data-testid="exchange-reply-deadline"],[data-testid="exchange-final-deadline"]'))]

    swap = path == '/members/exchanges/new'
    repay = path == '/members/reciprocal/new'
    if not swap and not repay and path != '/members/cover/new':
        return []
    prefix = 'exchange' if swap else 'cover'
    result = 'exchange-open-result' if swap else 'cover-result'
    status = target(prefix+'-receipt', '操作收據', 'Action receipt',
                    '按收據核對本次操作有沒有提交。', 'Check the result to see whether the request was submitted.')
    source = target('exchange-source', '原有當值', 'Your original duty',
                    '先核對日期、時間、房間和崗位。', 'Check the date, time, room and post of the assignment you opened.')
    selection = (target('exchange-target', '對方的當值', 'Counterpart duty',
                        '選擇要互調的當值，核對日期及崗位；送出後等候對方回覆。',
                        'Choose the duty to swap and check its date and post. The counterpart replies after submission.', focus=True)
                 if swap else target('cover-recipient', '代崗人選', 'Covering member',
                        '選擇一位人選，預覽時會再核對資格。', 'Choose a member. Eligibility is checked again at preview.', focus=True))
    terms = target('cover-return-dates', '補當值條件', 'Return terms',
                   '請列出你可以補當值的日期、時段和崗位。',
                   'Set the return date range, then choose acceptable posts and service hours.', focus=True)
    reason = target(prefix+'-reason', '填寫原因', 'Reason for the request',
                    '對方及 Head 可見這段原因。', 'The counterpart and Head can read this reason.', focus=True)
    preview = target(prefix+'-submit', '預覽安排', 'Preview the arrangement',
                     '按預覽核對安排；這一步尚未送出邀請。', 'Preview the arrangement before sending an invitation.', focus=True)
    review = (target('exchange-before', '目前安排', 'Current arrangement',
                     '核對目前當值的人選、日期和崗位。', 'Check who currently holds this duty, its date and post.') if swap else
              target('request-reviewed-arrangement', '核對提案', 'Review the proposal',
                     '對照目前及建議的當值人選。', 'Compare who holds this duty now with the proposed covering member.'))
    consent = target(prefix+'-consent', '本人同意', 'Your consent',
                     '核對後由你親自勾選。', 'Only tick this once you have reviewed the proposal.', focus=True)
    send = target(prefix+'-submit', '送出邀請', 'Send the invitation',
                  '按確認才會送交對方。以收據或申請狀態核對結果。',
                  'Confirm to send the invitation. Check its receipt or request status afterwards.', focus=True)
    return [
        group(result, status, target(result, '已提交的申請', 'Submitted request',
              '開啟申請，核對狀態、期限及下一步。', 'Open the saved request to see its status, deadlines and next step.', focus=True)),
        group(prefix+'-retry', status, target(prefix+'-retry', '核對原操作', 'Recheck the original action',
              '結果未明時，請留在本頁重試原操作。', 'If the outcome is unknown, stay on this page and retry the original action.')),
        group('duty-request-unavailable',
              target('duty-request-unavailable', '目前未能選擇', 'Selection unavailable',
                     '查看畫面所列原因。', 'Read the reason shown on this form.'),
              target('cover-search', '核對搜尋條件', 'Review your search',
                     '已輸入搜尋字詞時，可修改或清除，再核對候選名單。',
                     'If you entered a search term, change or clear it and check the list again.', focus=True),
              target('duty-request-back', '返回我的當值', 'Back to my duties',
                     '從自己的現行當值重新核對。', 'Start again from your own current assignment.', focus=True)),
        group('exchange-before' if swap else 'request-reviewed-arrangement', review,
              *([target('exchange-after', '提議安排', 'Proposed arrangement',
                        '查看互調後的人選，再核對下方另一項當值。',
                        'Check who would hold this duty after the swap, then review the second duty below.')] if swap else []),
              target('request-mode-terms', '本次條件', 'Terms of this proposal',
                     '這次只需代崗，毋須補當值。' if not repay else '以這次預覽列出的補當值日期、崗位及服務時段為準。',
                     'One-way cover creates no return duty.' if not repay else 'Check the return dates, posts and service hours in this preview.'),
              target('exchange-weekday-consent', '單次例外', 'One-off exception',
                     '同意只適用於這一更，不會更改可當值設定。', 'Your consent applies only to this duty. Your other availability stays the same.', focus=True), consent, send),
        group(prefix+'-reason', source, selection, *([terms] if repay else []), reason, preview),
    ]
