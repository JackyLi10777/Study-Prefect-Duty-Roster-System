"""Independent reviewed setting editors using public NiceGUI elements."""
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
import json
from nicegui import run, ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.profile_setting_attempt import SettingAttempt
from roster_core.member_profile_settings import canonical, contact_values, CONTACT_OPERATION
from nicegui_app.ui.sound import cue_for_receipt, play_interface_sound


def classification_label(value):
    return {'new': L('新任導學風紀', 'New Study Prefect'), 'returning': L('曾任導學風紀', 'Returning Study Prefect'),
        'unclassified': L('尚待核實', 'Awaiting response or history'), 'automatic': L('按紀錄自動判定', 'Use recorded history')}[value]


class SettingEditor:
    def __init__(self, service, operation, snapshot, *, membership_id=None, owner=None):
        self.service, self.operation, self.snapshot = service, operation, snapshot
        self.membership_id = membership_id
        self.owner = owner
        self.attempt = None
        self.generation = 0
        self.busy = self.disposed = self.denied = False
        self.client = ui.context.client
        self.client.on_delete(self.dispose)
        self.root = ui.column().classes('w-full gap-3').props('data-testid=profile-setting-editor')
        with self.root:
            scope = snapshot['scope']
            school_year = f"{scope['yearStart']}–{scope['yearStart']+1}"
            contact = operation == CONTACT_OPERATION
            if contact:
                ui.label(L('Head 聯絡方式', 'How members contact the Head')).classes('text-xl font-semibold').props('role=heading aria-level=2')
                ui.label(L('已登入的成員可在「使用說明」查看，向你查詢或更正資料。',
                           'Signed-in members can find these details in Help to ask you about their records.'))
                self.current = ui.label().props('data-testid=profile-setting-current').style('overflow-wrap:anywhere')
                self.contact_link = ui.link(L('查看成員所見的聯絡方式', 'See saved contact details in the user guide'),
                    '/members/help#contacts', new_tab=True).classes('min-h-11 inline-flex items-center').props('rel=noopener')
                values = snapshot['values']
                self.email = ui.input(L('聯絡電郵（必填）', 'Contact email (required)'), value=values['email'],
                    on_change=self.changed).props('type=email data-testid=head-contact-email').classes('w-full')
                self.phone = ui.input(L('聯絡電話（選填）', 'Contact phone (optional)'), value=values['phone'],
                    on_change=self.changed).props('type=tel data-testid=head-contact-phone').classes('w-full')
                self.controls = [self.email, self.phone]
            else:
                ui.label(school_year)
                ui.label(snapshot['name']).classes('text-xl font-semibold')
                self.automatic = ui.label().classes('text-sm')
                self.effective = ui.label().props('data-testid=classification-effective')
                ui.label(L('此設定不改問卷答案、支援需要或排班資格。', 'This setting does not change answers, support needs or scheduling eligibility.'))
                self.choice = ui.select({v: classification_label(v) for v in ('automatic', 'new', 'returning')},
                    value=snapshot['effective'] if snapshot['manual'] else 'automatic', label=L('分類', 'Classification'), on_change=self.changed).props('data-testid=classification-choice').classes('w-full')
                self.reason = ui.input(L('調整原因（選填）', 'Adjustment reason (optional)'), on_change=self.changed).props('data-testid=classification-reason').classes('w-full')
                self.controls = [self.choice, self.reason]
            self.saved_values = self.editor_values()
            self.root.on('compositionstart', js_handler="event => {event.currentTarget.dataset.settingComposing='true';}")
            self.root.on('compositionend', js_handler="event => {event.currentTarget.dataset.settingComposing='false';}")
            self.draft = ui.label().props('role=status data-testid=profile-setting-draft')
            self.review_area = ui.column().classes('w-full gap-1').props('data-testid=profile-setting-review')
            confirm_label = L('我已核對成員將看到的聯絡資料', 'I checked the contact details members will see') if contact else L('我已核對這位成員的學年及分類', 'I checked the member, year and classification')
            self.confirm = ui.checkbox(confirm_label).props('data-testid=profile-setting-confirm')
            with ui.row().classes('w-full items-center gap-2'):
                review = L('核對聯絡資料', 'Review contact details') if contact else L('核對分類', 'Review classification')
                self.review_button = ui.button(review, on_click=self.preview).props('data-testid=profile-setting-preview')
                save_label = L('確認保存聯絡資料', 'Confirm and save contact details') if contact else L('確認保存分類', 'Confirm and save classification')
                self.save_button = ui.button(save_label, on_click=self.save).props('data-testid=profile-setting-save')
                self.undo_button = ui.button(L('還原變更', 'Undo changes'), on_click=self.restore).props('flat data-testid=profile-setting-undo')
            self.status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=profile-setting-status').style('overflow-wrap:anywhere')
            self.retry_button = ui.button(L('重試上次保存', 'Retry last save'), on_click=self.retry).props('outline data-testid=profile-setting-retry')
            self.retry_button.set_visibility(False)
            self.save_button.disable()
            self.render_current(snapshot)
            self.show_review(False)
            self.confirm.on_value_change(lambda _: self.save_button.set_enabled(bool(self.attempt and self.attempt.outcome == 'unsubmitted' and self.confirm.value and not self.busy)) if self.alive() else None)

    def editor_values(self):
        if self.operation == CONTACT_OPERATION:
            return {'email': self.email.value or '', 'phone': self.phone.value or ''}
        return {'choice': self.choice.value, 'reason': self.reason.value or ''}

    async def pending_changes(self):
        """Read this editor's native text before a caller discards its scope.

        None means composition or a concurrent editor operation prevents a
        stable decision; the caller must retain this editor and its selectors.
        """
        if not self.alive() or self.busy or self.attempt and self.attempt.outcome in {'unknown', 'in_flight'}:
            return None
        generation, baseline = self.generation, dict(self.saved_values)
        fields = ('email', 'phone') if self.operation == CONTACT_OPERATION else ('reason',)
        ids = {name: getattr(self, name).id for name in fields}
        native = await self.client.run_javascript("""(() => {
          const root=document.getElementById('c%s');
          if(!root || root.dataset.settingComposing==='true')return null;
          const ids=%s, values={};
          for(const [name,id] of Object.entries(ids)){
            const el=document.getElementById('c'+id);
            const input=el?.matches('input,textarea')?el:el?.querySelector('input,textarea');
            if(!input)return null; values[name]=input.value;
          }
          return values;
        })()""" % (self.root.id, json.dumps(ids)))
        if (not self.alive() or self.busy or generation != self.generation or baseline != self.saved_values
                or self.attempt and self.attempt.outcome in {'unknown', 'in_flight'}
                or type(native) is not dict or set(native) != set(fields)
                or not all(type(value) is str for value in native.values())):
            return None
        values = self.editor_values()
        values.update(native)
        return values != baseline or bool(self.attempt and self.attempt.outcome == 'unsubmitted')

    def alive(self):
        return (not self.disposed and not self.denied and not self.root.is_deleted
            and (self.owner is None or self.owner.alive()))

    def render_current(self, snapshot):
        if self.operation == CONTACT_OPERATION:
            values = snapshot['values']
            self.contact_link.set_visibility(bool(values['email']))
            self.current.set_text(
                L('已保存的聯絡方式 · ', 'Saved contact details · ') + ' · '.join(filter(None, (values['email'], values['phone'])))
                if values['email'] else L('尚未設定成員聯絡方式', 'Member contact details have not been set'))
        else:
            self.automatic.set_visibility(snapshot['manual'])
            self.automatic.set_text(L('按紀錄判定：', 'From recorded history: ') + classification_label(snapshot['automatic']['value']))
            self.effective.set_text(L('目前分類：', 'Effective: ') + classification_label(snapshot['effective']))

    def dispose(self):
        self.disposed = True
        self.generation += 1

    def invalidate(self):
        if not self.alive():
            return
        if self.owner is not None:
            self.denied = True
            self.owner.deny()
            return
        try:
            ui.run_javascript('window.SingYinInterfaceSound?.accountExit();')
        except Exception:
            pass
        self.denied = True
        if not self.root.is_deleted:
            self.root.clear()
            with self.root:
                ui.label(L('權限已失效；請重新登入。原指令結果不能因此視為取消。',
                    'Access changed; sign in again. This does not cancel the original command.')).props('role=alert')

    def show_review(self, visible):
        dirty = self.editor_values() != self.saved_values
        blocked = self.busy or (self.attempt is not None and self.attempt.outcome in ('in_flight', 'unknown'))
        self.confirm.set_visibility(visible)
        self.save_button.set_visibility(visible)
        self.review_area.set_visibility(visible)
        self.review_button.set_visibility(dirty and not visible and not blocked)
        self.undo_button.set_visibility(dirty and not blocked)
        self.draft.set_visibility(dirty and not visible and not (self.attempt and self.attempt.outcome == 'unknown'))
        self.draft.set_text(L('正在儲存…', 'Saving…') if self.attempt and self.attempt.outcome == 'in_flight'
                            else L('尚未儲存', 'Unsaved changes') if dirty else '')
        if self.operation == CONTACT_OPERATION:
            self.current.set_visibility(dirty or not self.snapshot['values']['email'])

    def restore(self):
        if not self.alive() or self.busy or (self.attempt and self.attempt.outcome in ('unknown', 'in_flight')):
            return
        for key, value in self.saved_values.items():
            getattr(self, key).set_value(value)

    def changed(self):
        if not self.alive():
            return
        self.generation += 1
        if not self.attempt or self.attempt.outcome == 'not_committed' or (
            self.attempt.outcome == 'committed' and self.attempt.receipt['backupStatus'] != 'pending'
        ):
            self.status.set_text('')
        if hasattr(self, 'confirm'):
            self.confirm.set_value(False)
            self.save_button.disable()
            self.review_area.clear()
            self.show_review(False)
        # Attempted work remains independent of editable fields.
        if self.attempt and self.attempt.outcome == 'unsubmitted':
            self.attempt = None

    async def preview(self):
        if not self.alive() or self.busy or self.editor_values() == self.saved_values:
            return
        if self.attempt and self.attempt.outcome == 'unknown':
            self.status.set_text(L('先核對上次保存的結果。新輸入會保留。', 'Check the last save first. Your new input will be kept.'))
            return
        generation = self.generation
        self.busy = True
        self.review_button.disable()
        try:
            if self.operation == CONTACT_OPERATION:
                try:
                    contact = contact_values(**self.editor_values())
                except ValueError:
                    self.status.set_text(L('請填寫有效的聯絡電郵。電話可留空，或填寫電話號碼。',
                        'Enter a valid contact email. Leave the phone blank or enter a phone number.'))
                    return
                fresh = await run.io_bound(self.service.contact_snapshot)
                result = await run.io_bound(self.service.preview_contact, expected_revision=fresh['revision'], **contact)
            else:
                fresh = await run.io_bound(self.service.classification, self.membership_id)
                result = await run.io_bound(self.service.preview_classification, self.membership_id,
                    expected_revision=fresh['revision'], choice=self.choice.value, reason=self.reason.value or '')
            if not self.alive() or generation != self.generation:
                return
            previous = self.snapshot
            self.snapshot = fresh
            self.render_current(fresh)
            if self.operation == CONTACT_OPERATION:
                self.saved_values = dict(fresh['values'])
            elif fresh['revision'] != previous['revision']:
                self.saved_values = {'choice': fresh['effective'] if fresh['manual'] else 'automatic', 'reason': ''}
            if self.editor_values() == self.saved_values:
                self.status.set_text(L('已是目前設定。', 'This setting is already in use.'))
                return
            self.attempt = SettingAttempt(self.operation, canonical(result['review']), result['fingerprint'], 'profile-setting:'+uuid4().hex)
            self.reviewed_values = self.editor_values()
            self.review_area.clear()
            with self.review_area:
                ui.label(L('請核對以下修改，尚未儲存。', 'Review these unsaved changes.'))
                values = result['review']['values']
                if self.operation == CONTACT_OPERATION:
                    ui.label(L('成員看到的聯絡電郵 · ', 'Contact email shown to members · ') + values['email']).style('overflow-wrap:anywhere')
                    ui.label(L('聯絡電話 · ', 'Contact phone · ') +
                        (values['phone'] or L('不顯示', 'Hidden'))).style('overflow-wrap:anywhere')
                else:
                    target = values['choice']
                    if target == 'automatic':
                        target = result['review']['automatic']['value']
                    ui.label(classification_label(fresh['effective']) + ' → ' + classification_label(target))
                    if values['reason']:
                        ui.label(L('原因：', 'Reason: ') + values['reason']).style('overflow-wrap:anywhere')
            self.status.set_text('')
            self.confirm.set_value(False)
        except PermissionError:
            self.invalidate()
        except Exception:
            if self.alive():
                self.status.set_text(L('未能核對，請檢查輸入後重試。', 'Check your entries and review again.'))
        finally:
            self.busy = False
            if self.alive():
                self.review_button.enable()
                self.show_review(bool(self.attempt and self.attempt.outcome == 'unsubmitted'))

    async def save(self):
        if self.attempt and self.attempt.outcome == 'unsubmitted' and self.confirm.value:
            await self.dispatch(self.attempt)

    async def retry(self):
        if self.attempt and self.attempt.outcome == 'unknown':
            await self.dispatch(self.attempt)

    async def dispatch(self, attempt):
        if not self.alive() or self.busy or self.attempt is not attempt:
            return
        self.busy = True
        self.save_button.disable()
        attempt.started()
        self.show_review(False)
        self.retry_button.set_visibility(False)
        try:
            writer = self.service.save_contact if self.operation == CONTACT_OPERATION else self.service.save_classification
            try:
                receipt = await run.io_bound(writer, review=attempt.review, fingerprint=attempt.fingerprint, confirmed=True, command_id=attempt.command_id)
                attempt.completed(receipt)
            except Exception as error:
                attempt.failed(error)
                if isinstance(error, PermissionError):
                    self.invalidate()
            if not self.alive() or self.attempt is not attempt:
                return
            if attempt.outcome == 'committed':
                self.saved_values = dict(getattr(self, 'reviewed_values', attempt.review['values']))
                self.review_area.clear()
                saved = L('聯絡資料已保存。', 'Contact details saved.') if self.operation == CONTACT_OPERATION else L('設定已保存。', 'Setting saved.')
                message = (saved + ' ' +
                    (backup_label(attempt.receipt, L('備份已核對。', 'Backup verified.'), L('備份待修復。', 'Backup repair pending.'))))
                self.status.set_text(message)
                self.confirm.set_value(False)
                cue = cue_for_receipt(attempt.receipt)
                if cue:
                    play_interface_sound(cue, event_id=attempt.command_id)
                # Current projection comes from a fresh read, never a historical replay receipt.
                try:
                    fresh = await run.io_bound(self.service.contact_snapshot) if self.operation == CONTACT_OPERATION else await run.io_bound(self.service.classification, self.membership_id)
                    if self.alive():
                        self.snapshot = fresh
                        self.render_current(fresh)
                        await ui.run_javascript(f"document.getElementById('{self.status.html_id}')?.focus()")
                except PermissionError:
                    self.invalidate()
                except Exception:
                    if self.alive():
                        self.status.set_text(message + ' ' + L('目前畫面未能更新。', 'Current view could not refresh.'))
            elif attempt.outcome == 'not_committed':
                self.status.set_text(L('已確認此次未保存；請重新核對。', 'This attempt did not commit; review again.'))
                play_interface_sound('error', event_id=attempt.command_id)
            else:
                self.status.set_text(L('上次保存結果未明。請留在此頁重試，只會提交上次核對的內容。',
                    'The last save could not be confirmed. Retry here using the details you reviewed.'))
                self.retry_button.set_visibility(True)
        finally:
            self.busy = False
            if attempt.outcome == 'in_flight':
                attempt.outcome = 'unknown'
                if self.alive() and self.attempt is attempt:
                    self.status.set_text(L('未能確認上次保存的結果，請重試。',
                        'The original outcome is unknown; explicitly retry the original command.'))
                    self.retry_button.set_visibility(True)
            if self.alive() and self.attempt is attempt:
                self.show_review(False)
