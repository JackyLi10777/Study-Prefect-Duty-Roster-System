"""Independent reviewed setting editors using public NiceGUI elements."""
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
import json
from nicegui import run, ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.profile_setting_attempt import SettingAttempt
from roster_core.member_profile_settings import canonical, contact_values, CONTACT_OPERATION, CLASSIFICATION_OPERATION
from nicegui_app.ui.sound import cue_for_receipt, play_interface_sound


def classification_label(value):
    return {'new': L('新 prefect', 'New prefect'), 'returning': L('老 prefect', 'Returning prefect'),
        'unclassified': L('待問卷／紀錄', 'Awaiting response or history'), 'automatic': L('按紀錄自動判定', 'Use recorded history')}[value]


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
            self.status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=profile-setting-status').style('overflow-wrap:anywhere')
            scope = snapshot['scope']
            school_year = f"{scope['yearStart']}–{scope['yearStart']+1}"
            contact = operation == CONTACT_OPERATION
            if contact:
                ui.label(L('成員如何聯絡 Head', 'How members contact the Head')).classes('text-xl font-semibold').props('role=heading aria-level=2')
                ui.label(L('風紀發現姓名、班別或當值安排有誤，可用這些資料聯絡你。保存後，已登入的成員可在「使用說明」查看。',
                    'Members can use these details to contact you about an incorrect name, class or duty. Signed-in members can find the saved details in the user guide.'))
                ui.link(L('在使用說明查看已保存的聯絡方式', 'See saved contact details in the user guide'),
                    '/members/help#contacts', new_tab=True).classes('min-h-11 inline-flex items-center').props('rel=noopener')
                ui.label(L(f'{school_year} 學年', f'{school_year} school year')).classes('text-sm')
            else:
                ui.label(school_year)
            self.current = ui.label().props('data-testid=profile-setting-current').style('overflow-wrap:anywhere')
            if contact:
                values = snapshot['values']
                self.email = ui.input(L('聯絡電郵（必填）', 'Contact email (required)'), value=values['email'],
                    on_change=self.changed).props('type=email data-testid=head-contact-email').classes('w-full')
                self.phone = ui.input(L('聯絡電話（選填）', 'Contact phone (optional)'), value=values['phone'],
                    on_change=self.changed).props('type=tel data-testid=head-contact-phone').classes('w-full')
                self.controls = [self.email, self.phone]
            else:
                ui.label(snapshot['name']).classes('text-xl font-semibold')
                ui.label(L('自動判定：', 'Automatic: ') + classification_label(snapshot['automatic']['value']))
                self.effective = ui.label(L('目前分類：', 'Effective: ') + classification_label(snapshot['effective'])).props('data-testid=classification-effective')
                ui.label(L('此設定不改問卷答案、支援需要或排班資格。', 'This setting does not change answers, support needs or scheduling eligibility.'))
                self.choice = ui.select({v: classification_label(v) for v in ('automatic', 'new', 'returning')},
                    value='automatic', label=L('分類', 'Classification'), on_change=self.changed).props('data-testid=classification-choice').classes('w-full')
                self.reason = ui.input(L('調整原因（選填）', 'Adjustment reason (optional)'), on_change=self.changed).props('data-testid=classification-reason').classes('w-full')
                self.controls = [self.choice, self.reason]
            self.saved_values = self.editor_values()
            self.root.on('compositionstart', js_handler="event => {event.currentTarget.dataset.settingComposing='true';}")
            self.root.on('compositionend', js_handler="event => {event.currentTarget.dataset.settingComposing='false';}")
            self.render_current(snapshot)
            if contact:
                self.review_button = ui.button(L('預覽聯絡資料', 'Preview contact details'), on_click=self.preview).props('data-testid=profile-setting-preview')
            self.review_area = ui.column().classes('w-full').props('data-testid=profile-setting-review')
            confirm_label = L('我已核對將顯示給成員的聯絡資料', 'I reviewed the contact details members will see') if contact else L('我已核對此成員、學年及設定', 'I reviewed this person, year and setting')
            self.confirm = ui.checkbox(confirm_label).props('data-testid=profile-setting-confirm')
            if not contact:
                self.review_button = ui.button(L('核對設定', 'Review setting'), on_click=self.preview).props('outline data-testid=profile-setting-preview')
            save_label = L('確認保存聯絡資料', 'Confirm and save contact details') if contact else L('確認保存', 'Confirm save')
            self.save_button = ui.button(save_label, on_click=self.save).props('data-testid=profile-setting-save')
            self.retry_button = ui.button(L('重試原指令', 'Retry original command'), on_click=self.retry).props('outline data-testid=profile-setting-retry')
            self.retry_button.set_visibility(False)
            self.set_contact_review_visible(False)
            self.save_button.disable()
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
            values=snapshot['values']
            self.current.set_text(
                L('已保存的聯絡方式 · ', 'Saved contact details · ') + ' · '.join(filter(None, (values['email'], values['phone'])))
                if values['email'] else L('尚未設定成員聯絡方式', 'Member contact details have not been set'))
        else:
            self.current.set_text(L('有效分類：', 'Current classification: ') + classification_label(snapshot['effective']))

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

    def set_contact_review_visible(self, visible):
        if self.operation == CONTACT_OPERATION:
            self.confirm.set_visibility(visible)
            self.save_button.set_visibility(visible)

    def changed(self):
        if not self.alive():
            return
        self.generation += 1
        if hasattr(self, 'confirm'):
            self.confirm.set_value(False)
            self.save_button.disable()
            self.review_area.clear()
            self.set_contact_review_visible(False)
        # Attempted work remains independent of editable fields.
        if self.attempt and self.attempt.outcome == 'unsubmitted':
            self.attempt = None

    async def preview(self):
        if not self.alive() or self.busy:
            return
        if self.attempt and self.attempt.outcome == 'unknown':
            self.status.set_text(L('先明確重試原指令；新輸入仍保留。', 'Explicitly retry the original command first; new input is retained.'))
            return
        generation = self.generation
        self.busy = True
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
            self.attempt = SettingAttempt(self.operation, canonical(result['review']), result['fingerprint'], 'profile-setting:'+uuid4().hex)
            self.reviewed_values = self.editor_values()
            self.review_area.clear()
            with self.review_area:
                ui.label(L('已核對，尚未保存。', 'Reviewed; not saved.'))
                values = result['review']['values']
                if self.operation == CONTACT_OPERATION:
                    ui.label(L('成員看到的聯絡電郵 · ', 'Contact email shown to members · ') + values['email']).style('overflow-wrap:anywhere')
                    ui.label(L('聯絡電話 · ', 'Contact phone · ') +
                        (values['phone'] or L('不顯示', 'Hidden'))).style('overflow-wrap:anywhere')
                    self.status.set_text('')
                else:
                    for key, value in values.items():
                        ui.label(f'{key}: {value}').style('overflow-wrap:anywhere')
            self.confirm.set_value(False)
            self.set_contact_review_visible(True)
        except PermissionError:
            self.invalidate()
        except Exception:
            if self.alive():
                self.status.set_text(L('未能核對，請檢查輸入及目前版本。', 'Could not review; check input and current version.'))
        finally:
            self.busy = False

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
        self.set_contact_review_visible(False)
        self.retry_button.set_visibility(False)
        attempt.started()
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
                if self.operation == CONTACT_OPERATION:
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
                        if self.operation == CLASSIFICATION_OPERATION:
                            self.effective.set_text(L('目前分類：', 'Effective: ') + classification_label(fresh['effective']))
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
                self.status.set_text(L('原指令結果未明。明確重試只沿用原設定，可能完成保存或回傳收據。離開本頁不保證保留指令。',
                    'The original outcome is unknown. Explicit retry keeps the original settings and may commit or return its receipt. Recovery is not retained across navigation.'))
                self.retry_button.set_visibility(True)
        finally:
            self.busy = False
            if attempt.outcome == 'in_flight':
                attempt.outcome = 'unknown'
                if self.alive() and self.attempt is attempt:
                    self.status.set_text(L('原指令結果未明；請明確重試原指令。',
                        'The original outcome is unknown; explicitly retry the original command.'))
                    self.retry_button.set_visibility(True)
