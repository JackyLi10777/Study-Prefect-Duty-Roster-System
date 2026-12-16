"""Page-owned captured commands and a public NiceGUI form component."""
from uuid import uuid4

from nicegui import run
from nicegui.element import Element
from nicegui_app.services.availability_collection_types import SubmitIntent
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.preferences import preference_set
from nicegui_app.ui.sound import cue_for_receipt, sound_event


def labels(locale):
    if locale not in ('zh-HK', 'en'):
        raise ValueError('Unsupported form locale')
    return {key: zh if locale == 'zh-HK' else en for key, zh, en in (
        ('title', '可當值日登記', 'Register available days'),
        ('pastTitle', '過往可當值日問卷', 'Previous availability questionnaire'),
        ('pastAnswer', '這段任期已結束，回覆只供查閱。', 'This term has ended. You can still read your response.'),
        ('pastEmpty', '這段任期已結束，沒有已儲存的回覆。', 'This term has ended. No response was saved.'),
        ('pastDraft', '這段任期已結束，無法再提交。需要保留內容的話，請先複製。', 'This term has ended. You can no longer submit changes. Copy anything you wish to keep.'),
        ('discard', '捨棄未儲存的修改', 'Discard unsaved changes'),
        ('currentForm', '前往本學年問卷', 'Go to this year’s questionnaire'),
        ('intro', '選擇能準時到達當值的日子。少選日子不代表減少當值。',
            'Select days you can reliably arrive on time, taking regular commitments into account. Fewer days does not mean fewer duties.'),
        ('name', '中文姓名', 'Chinese name'), ('className', '班別', 'Class'),
        ('identityHelp', '資料有誤？請先聯絡 Head 核對，再提交。', 'Details incorrect? Ask your Head to arrange a correction before submitting.'),
        ('firstEver', '這是你首次擔任導學風紀的學年嗎？（必填）', 'Is this your first academic year as a Study Prefect? (required)'),
        ('yes', '是', 'Yes'), ('no', '否', 'No'), ('days', '可當值日子（必填）', 'Available weekdays (required)'),
        ('MONDAY', '星期一', 'Monday'), ('TUESDAY', '星期二', 'Tuesday'), ('WEDNESDAY', '星期三', 'Wednesday'),
        ('THURSDAY', '星期四', 'Thursday'), ('FRIDAY', '星期五', 'Friday'),
        ('none', '暫無可當值日', 'No available weekday'),
        ('explanation', '未能當值日子／特殊情況（必填）', 'Unavailable days / special circumstances (required)'),
        ('explanationHelp', '簡述排班原因（上限 1,000 字元），勿填病歷、證件號碼或他人私隱。全週均可且無其他情況，可填「無」或「N/A」。',
            'Brief scheduling reason only (max 1,000 characters). No medical details, ID numbers or others’ private information. If available all week with nothing else to add, enter “None” or “N/A”.'),
        ('effect', '適用於常規及 Duty Supervisor 排表。CP 須另選日子。已發布的當值維持不變，如有衝突由 Head 跟進。',
            'Select days for regular and Duty Supervisor duties here, and choose CP dates separately. Published duties stay the same. The Head will follow up on any clashes.'),
        ('noneEffect', '「暫無可當值日」生效後，不能安排常規、Duty Supervisor 或 CP 當值。',
            'Once no availability takes effect, regular, Duty Supervisor and CP duties cannot be scheduled.'),
        ('submit', '提交可當值日', 'Submit available days'), ('correct', '儲存可當值日修改', 'Save availability changes'),
        ('firstRequired', '請選擇「是」或「否」。', 'Select Yes or No.'),
        ('daysRequired', '請選可當值日子，或選「暫無可當值日」。', 'Select available weekdays or “No available weekday”.'),
        ('reasonRequired', '請簡述未能當值的原因；只有全週均可且無其他情況才可填「無」或「N/A」。',
            'Briefly explain why you cannot attend. “None” or “N/A” is only for availability all week with nothing else to add.'),
        ('overflow', '請縮短至 1,000 字元以內；內容仍保留。', 'Shorten this to 1,000 characters or fewer. Your text is retained.'),
        ('unicode', '文字含有無效字元，請修正後再提交。', 'The text contains invalid characters. Correct them before submitting.'),
        ('invalid', '資料未提交，請修正標示的項目。', 'Nothing submitted. Correct the marked fields.'),
        ('submitting', '正在提交，請等候結果。', 'Submitting. Wait for the result.'),
        ('committed', '回覆已儲存。', 'Response saved.'),
        ('clarify', '已收到資料，請留意 Head 跟進。', 'Details received; check for Head follow-up.'),
        ('applicationApplied', '常規及 Duty Supervisor 的可當值日已生效；CP 仍須另選日子。', 'Availability for regular and Duty Supervisor duties is now in effect; choose CP dates separately.'),
        ('applicationNone', '「暫無可當值日」已生效，不能安排常規、Duty Supervisor 或 CP 當值。', 'No availability is now in effect; regular, Duty Supervisor and CP duties cannot be scheduled.'),
        ('applicationPending', '更改尚未生效，待 Head 跟進。排更仍以已確認的可當值日為準，已發布的當值不變。',
            'Head follow-up needed. Changes have not taken effect. Any previously confirmed availability still applies. Published duties are unchanged.'),
        ('applicationUnknown', '未能確認可當值日是否已生效。請重新讀取回覆。', 'We could not confirm your availability. Refresh your response.'),
        ('applicationReceiptPrefix', '本次提交：', 'This submission: '),
        ('applicationSavedPrefix', '已儲存回覆：', 'Saved response: '),
        ('contextRequired', '未能取得最新回覆，請重新讀取。', 'Could not check the saved response. Refresh to try again.'),
        ('added', '新增：', 'Add: '), ('removed', '減少：', 'Remove: '),
        ('firstChanged', '首次擔任：', 'First year: '), ('reasonChanged', '已修改原因', 'Reason changed'),
        ('undo', '還原變更', 'Undo changes'), ('outcome', '回覆狀態', 'Response status'),
        ('savedFirst', '首次擔任', 'First year'), ('savedDays', '可當值日', 'Available days'),
        ('savedReason', '原因', 'Reason'),
        ('remoteChanged', '已儲存的資料有變，請核對差異再確認。', 'The saved details changed. Check the differences before saving.'),
        ('replace', '確認更新回覆', 'Confirm changes'),
        ('notRequired', '此操作不另建備份。', 'This action does not require an additional backup.'),
        ('verified', '備份已核實。', 'Backup verified.'),
        ('reference', '上次提交收據', 'Last submission receipt'),
        ('commandReference', '操作參考編號', 'Command reference'),
        ('pending', '資料已儲存，備份待處理。請保留收據，不要重複提交。', 'Details are saved; backup repair is pending. Keep the receipt and do not submit again.'),
        ('notCommitted', '此次資料未儲存，輸入仍保留。', 'This response was not saved. Your input is retained.'),
        ('conflict', '資料有變，本次修改尚未儲存。', 'Details changed. Your edits have not been saved.'),
        ('unknown', '暫時未能確認是否儲存。請查閱原提交結果，不要重複提交。', 'We cannot yet confirm whether this was saved. Check the original submission result; do not submit again.'),
        ('lookup', '查閱提交結果', 'Check submission result'), ('checking', '正在核對…', 'Checking…'),
        ('unsaved', '尚未儲存', 'Unsaved changes'),
        ('reload', '重新讀取回覆', 'Refresh response'),
        ('currentSaved', '已儲存的回覆', 'Saved response'),
        ('closed', '問卷已暫停收集，仍可查看已儲存資料。', 'Collection is closed. Saved responses remain available.'),
        ('disconnected', '連線已中斷，輸入仍在這裏。', 'Disconnected. Your input is still here.'),
        ('denied', '登入或權限已失效，請重新驗證。這不表示剛才的提交已取消。', 'Your sign-in or access is no longer valid. Verify again; this does not mean the previous submission was cancelled.'),
        ('signIn', '重新登入', 'Sign in again'), ('signOut', '登出／重試登出', 'Sign out / retry sign-out'),
        ('leave', '本頁資料尚未儲存。', 'There are unsaved changes on this page.'),
    )}


def command_error(error):
    if isinstance(error, PermissionError):
        return {'outcome': 'denied'}
    outcome = failure_outcome(error)
    if outcome.evidence == 'committed':
        return {'outcome': 'committed', 'receipt': outcome.receipt}
    if outcome.evidence == 'not_committed':
        return {'outcome': 'not_committed', 'code': 'conflict' if isinstance(error, WorkflowConflictError) else 'notCommitted'}
    return {'outcome': 'unknown'}


class AvailabilityForm(Element, component='availability_form.js', dependencies=['availability_form_validation.js']):
    def __init__(self, service, snapshot, locale, *, shared_controls=False):
        super().__init__()
        self.generation = str(uuid4())
        self.service = service
        self.collection_id = snapshot['collection']['collectionId']
        self.captured = None
        self.resolved = True
        self.busy = False
        self.disposed = False
        self.refresh_navigation = None
        self.refresh_page_labels = None
        self._props.update(initial=snapshot, initialGeneration=self.generation, initialLocale=locale,
                           labels=labels(locale), sharedControls=shared_controls)
        self.on('submit', self.submit)
        self.on('lookup', self.lookup)
        self.on('reload_context', self.reload_context)
        self.on('change_locale', self.change_locale)
        self.on('dispose', lambda e: self.dispose() if self._packet(e) else None)
        self.on('ready', lambda e: self._release_initial() if self._packet(e) else None)
        self.on('sign_out', self.sign_out)
        self.client.on_delete(self.dispose)

    def _release_initial(self):
        self._props['initial'] = {}
        self.update()

    def _packet(self, event):
        value = event.args
        return value if type(value) is dict and value.get('generation') == self.generation else None

    def _reply(self, command_id, result, *, sound=False):
        if not self.disposed and not self.is_deleted:
            if sound and self.captured and command_id == self.captured.command_id:
                receipt = result.get('receipt')
                cue = None
                if (result.get('outcome') == 'committed' and type(receipt) is dict
                        and receipt.get('committed') is True and receipt.get('commandId') == command_id
                        and receipt.get('collectionId') == self.captured.collection_id
                        and receipt.get('personId') == self.captured.identity.person_id
                        and receipt.get('membershipId') == self.captured.identity.membership_id
                        and type(receipt.get('responseRevision')) is int
                        and receipt['responseRevision'] == self.captured.expected_response_revision + 1):
                    cue = cue_for_receipt(receipt)
                elif result.get('outcome') == 'not_committed':
                    cue = 'error'
                if cue:
                    # Only the component's accepted reply and DOM update may play it.
                    result = {**result, '_sound': sound_event(cue, command_id)}
            self.run_method('acknowledge', self.generation, command_id, result)

    async def submit(self, event):
        packet = self._packet(event)
        if not packet or self.disposed or self.busy:
            return
        try:
            intent = SubmitIntent.from_transport(packet['intent'])
            if intent.collection_id != self.collection_id:
                raise ValueError('Wrong page scope')
        except (KeyError, TypeError, ValueError):
            self._reply(packet.get('intent', {}).get('commandId'), {'outcome': 'invalid'})
            return
        if self.captured is not None and (not self.resolved or intent.command_id == self.captured.command_id):
            # No automatic or duplicate mutation retry; explicit lookup retains the old intent.
            self._reply(intent.command_id, {'outcome': 'unknown'})
            return
        self.captured, self.resolved, self.busy = intent, False, True
        service = self.service
        try:
            receipt = await run.io_bound(service.submit, intent)
            result = {'outcome': 'committed', 'receipt': receipt}
        except Exception as error:
            result = command_error(error)
        finally:
            self.busy = False
        self.resolved = result['outcome'] in ('committed', 'not_committed', 'invalid')
        self._reply(intent.command_id, result, sound=True)
        if result['outcome'] == 'denied':
            self.dispose()

    async def lookup(self, event):
        packet = self._packet(event)
        if not packet or self.disposed or self.captured is None:
            return
        if self.busy:
            self._reply(self.captured.command_id, {'outcome': 'unknown'})
            return
        try:
            incoming = SubmitIntent.from_transport(packet['intent'])
            if incoming != self.captured:
                raise ValueError('Lookup is bound to the retained capture')
        except (KeyError, TypeError, ValueError):
            self._reply(self.captured.command_id, {'outcome': 'unknown'})
            return
        intent, service = self.captured, self.service
        self.busy = True
        try:
            result = await run.io_bound(service.lookup, self.collection_id, intent.command_id, captured_intent=intent)
        except PermissionError:
            result = {'outcome': 'denied'}
        except Exception:
            result = {'outcome': 'unknown'}
        finally:
            self.busy = False
        # A temporarily unavailable read cannot revoke an authoritative settlement.
        self.resolved = self.resolved or result['outcome'] == 'committed'
        self._reply(intent.command_id, result)
        if result['outcome'] == 'denied':
            self.dispose()

    async def reload_context(self, event):
        packet = self._packet(event)
        if not packet or self.disposed:
            return
        read_id, epoch = packet.get('readId'), packet.get('connectionEpoch')
        if type(read_id) is not str or len(read_id) != 36 or type(epoch) is not int or epoch < 0:
            return
        if self.busy:
            self.run_method('contextResult', self.generation, {'state': 'unavailable'}, read_id, epoch)
            return
        self.busy = True
        service = self.service
        try:
            view = await run.io_bound(service.load, self.collection_id)
        except PermissionError:
            view = {'state': 'denied'}
        except Exception:
            view = {'state': 'unavailable'}
        finally:
            self.busy = False
        if not self.disposed and not self.is_deleted:
            self.run_method('contextResult', self.generation, view, read_id, epoch)
        if view['state'] in ('denied', 'activation_required'):
            self.dispose()

    def change_header_language(self, refresh_navigation):
        if self.disposed or self.is_deleted:
            return False
        self.refresh_navigation = refresh_navigation
        self.run_method('changeLocale')
        return True

    def change_locale(self, event):
        packet = self._packet(event)
        if not packet or self.disposed or packet.get('locale') not in ('zh-HK', 'en'):
            return
        try:
            self.service.portal._guard()
            preference_set('locale', packet['locale'])
            words = labels(packet['locale'])
            if self.refresh_page_labels:
                self.refresh_page_labels(words, self.refresh_navigation)
            self.run_method('localeResult', self.generation, packet['locale'], words)
        except PermissionError:
            self._reply(self.captured.command_id if self.captured else None, {'outcome': 'denied'})
            self.dispose()

    def sign_out(self, event):
        # This remains usable after local cleanup or a failed gateway logout.
        if self._packet(event):
            from nicegui_app.ui.shell import _sign_out
            self.dispose()
            _sign_out()

    def dispose(self):
        self.disposed = True
        self.captured = None
        self.service = None
        self.refresh_page_labels = self.refresh_navigation = None
        self._props['initial'] = {}
