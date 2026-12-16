import {validateResponse, normalizeExplanation, countCodePoints, ResponseValidationError} from 'availability_form_validation';

const DAYS = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY'];
// These are JSON transport values. Vue proxies are not structured-cloneable.
const copy = value => JSON.parse(JSON.stringify(value));
const blank = () => ({firstEver: null, answerKind: null, weekdays: [], explanation: ''});
const draftFrom = response => response ? {firstEver: response.firstEver, answerKind: response.answerKind,
  weekdays: [...response.weekdays], explanation: response.explanation} : blank();
const freeze = value => {Object.values(value).forEach(x => {if (x && typeof x === 'object') freeze(x);}); return Object.freeze(value);};

export default {
  props: {initial: Object, initialGeneration: String, initialLocale: String, labels: Object, sharedControls: Boolean},
  emits: ['ready', 'submit', 'lookup', 'reload_context', 'change_locale', 'dispose', 'sign_out'],
  data() {
    const view = copy(this.initial);
    return {view, draft: draftFrom(view.response), saved: view.response, words: this.labels, locale: this.initialLocale,
      generation: this.initialGeneration, days: DAYS, errors: {}, editSequence: 0, capturedSequence: 0, captured: null,
      receipt: null, state: 'editing', notice: '', dirty: false, reviewTimer: null, newerSaved: false, checking: false, requiresCheck: false, contextValid: true,
      disposed: false, connected: false, connectionEpoch: 0, pendingReadId: null, timer: null, socketTimer: null, listeners: [], channel: null, socket: null};
  },
  computed: {
    unresolved() {return !!this.captured && ['submitting', 'unknown'].includes(this.state);},
    canSubmit() {return !this.disposed && this.connected && this.contextValid && !this.requiresCheck && !this.unresolved && !this.checking && this.view?.state === 'ready';},
    committedReceipt() {return !!this.receipt;},
    receiptIsLatest() {
      return this.committedReceipt && this.receipt.responseRevision > (this.view.response?.revision || 0);
    },
    changes() {
      if (!this.saved || !this.dirty) return [];
      const before = draftFrom(this.saved);
      const added = this.draft.weekdays.filter(day => !before.weekdays.includes(day));
      const removed = before.weekdays.filter(day => !this.draft.weekdays.includes(day));
      const words = this.words;
      const describe = days => days.map(d => words[d]).join(this.locale === 'en' ? ', ' : '、');
      const changes = [];
      if (added.length) changes.push(words.added + describe(added));
      if (removed.length) changes.push(words.removed + describe(removed));
      if (before.firstEver !== this.draft.firstEver) changes.push(words.firstChanged + (this.draft.firstEver ? words.yes : words.no));
      if (normalizeExplanation(before.explanation) !== normalizeExplanation(this.draft.explanation)) changes.push(words.reasonChanged);
      return changes;
    },
    count() {try {return countCodePoints(normalizeExplanation(this.draft.explanation));} catch {return '—';}},
    resultText() {
      if (this.state === 'committed' && (!this.receiptIsLatest || this.dirty)) return '';
      if (this.state === 'committed') return this.words[this.receipt?.needsClarification ? 'clarify' : 'committed'];
      if (this.state === 'not_committed' && (this.notice === 'reloaded' || this.newerSaved)) return '';
      return this.words[this.state === 'not_committed' ? (this.notice || 'notCommitted') : this.state] || '';
    },
    applicationText() {
      const application = this.receiptIsLatest ? this.receipt.application : this.saved?.application;
      const prefix = this.words[this.receiptIsLatest ? 'applicationReceiptPrefix' : 'applicationSavedPrefix'];
      if (application?.status === 'pending') return prefix + this.words.applicationPending;
      if (application?.status === 'applied' && Array.isArray(application.afterDays))
        return prefix + this.words[application.afterDays.length ? 'applicationApplied' : 'applicationNone'];
      return this.saved ? prefix + this.words.applicationUnknown : '';
    },
  },
  mounted() {
    for (const key of Object.keys(this.initial)) delete this.initial[key];
    this.bind(window, 'offline', () => this.disconnect());
    this.bind(window, 'online', () => {this.connected = window.socket?.connected === true;});
    this.bind(window, 'pagehide', () => this.invalidate('disposed'));
    this.bind(window, 'beforeunload', event => {if (this.dirty || this.unresolved) {event.preventDefault(); event.returnValue = '';}});
    this.bind(window, 'sy-member-session-invalidated', () => this.invalidate('denied'));
    this.bindSocket();
    if (typeof BroadcastChannel === 'function') {
      this.channel = new BroadcastChannel('sing-yin-guest-session-v1');
      this.channel.onmessage = event => {if (event.data?.type === 'session-ended') this.invalidate('denied');};
    }
    // Public prop ownership is released once this component has its own draft.
    this.$emit('ready', {generation: this.generation});
  },
  beforeUnmount() {this.invalidate('disposed');},
  methods: {
    bindSocket() {
      if (this.disposed) return;
      this.socketTimer = null;
      this.socket = window.socket;
      // Same one-time attachment pattern as MemberLive; no read or new socket.
      if (!this.socket) {this.socketTimer = setTimeout(() => this.bindSocket(), 100); return;}
      this.onDisconnect = () => this.disconnect();
      this.onConnect = () => {if (!this.disposed) this.connected = true;};
      this.socket.on('disconnect', this.onDisconnect);
      this.socket.on('connect', this.onConnect);
      this.connected = this.socket.connected === true;
    },
    draftMatchesSaved() {
      const saved = draftFrom(this.saved);
      try {
        return this.draft.firstEver === saved.firstEver && this.draft.answerKind === saved.answerKind &&
          JSON.stringify(this.draft.weekdays) === JSON.stringify(saved.weekdays) &&
          normalizeExplanation(this.draft.explanation) === normalizeExplanation(saved.explanation);
      } catch {return false;}
    },
    bind(target, name, callback) {target.addEventListener(name, callback); this.listeners.push([target, name, callback]);},
    edited() {
      if (this.disposed) return;
      this.editSequence++;
      this.errors = {};
      if (this.state === 'invalid') this.state = 'editing';
      this.dirty = !this.draftMatchesSaved();
      if (!this.dirty && !this.unresolved) {
        this.newerSaved = false;
        if (this.state === 'not_committed') this.state = 'editing';
      }
      this.checkBeforeCorrection();
    },
    restore() {
      if (this.disposed || this.unresolved || this.checking || (!this.saved && !this.view.appointmentEnded)) return;
      this.draft = draftFrom(this.saved);
      this.newerSaved = false;
      this.edited();
      if (this.view.appointmentEnded) this.$nextTick(() =>
        (this.$el.querySelector('[data-testid=form-current-year]') || this.$el.querySelector('[data-testid=form-closed]'))?.focus());
    },
    checkBeforeCorrection() {
      clearTimeout(this.reviewTimer);
      this.reviewTimer = null;
      // One fresh read after a save. Subsequent edits compare locally against that response.
      if (!this.dirty || !this.committedReceipt || this.contextValid || this.requiresCheck || !this.connected || this.checking) return;
      this.reviewTimer = setTimeout(() => {
        this.reviewTimer = null;
        this.reloadContext();
      }, 180);
    },
    toggleNone(checked) {
      this.draft.answerKind = checked ? 'none_available' : null;
      if (checked) this.draft.weekdays = [];
      this.edited();
    },
    toggleDay(day, checked) {
      const selected = new Set(this.draft.weekdays);
      if (checked) selected.add(day); else selected.delete(day);
      this.draft.weekdays = DAYS.filter(d => selected.has(d));
      this.draft.answerKind = this.draft.weekdays.length ? 'weekdays' : null;
      this.edited();
    },
    validate() {
      const errors = {};
      if (typeof this.draft.firstEver !== 'boolean') errors.firstEver = 'firstRequired';
      if (!['weekdays', 'none_available'].includes(this.draft.answerKind) ||
          this.draft.answerKind === 'weekdays' && !this.draft.weekdays.length ||
          this.draft.answerKind === 'none_available' && this.draft.weekdays.length) errors.days = 'daysRequired';
      let normalized;
      try {normalized = validateResponse(this.draft);}
      catch (error) {
        if (!(error instanceof ResponseValidationError)) throw error;
        if (error.message.includes('code-point limit')) errors.explanation = 'overflow';
        else if (error.message.includes('Unicode')) errors.explanation = 'unicode';
        else if (error.message.includes('Explanation') || error.message.includes('explanation')) errors.explanation = 'reasonRequired';
      }
      this.errors = errors;
      if (!normalized || Object.keys(errors).length) {
        this.state = 'invalid';
        this.$nextTick(() => this.$el.querySelector('[aria-invalid="true"]')?.focus());
        return null;
      }
      return normalized;
    },
    submit() {
      if (!this.canSubmit || (this.saved && !this.dirty)) return;
      const response = this.validate();
      if (!response) return;
      const intent = freeze({collectionId: this.view.collection.collectionId,
        expectedCollectionVersion: this.view.collection.version, expectedResponseRevision: this.saved?.revision || 0,
        identity: copy(this.view.identity), definitionVersion: this.view.collection.definitionVersion,
        response, commandId: 'availability-response:' + crypto.randomUUID()});
      this.captured = intent; this.capturedSequence = this.editSequence; this.receipt = null;
      this.state = 'submitting'; this.notice = ''; this.newerSaved = false;
      const generation = this.generation;
      this.timer = setTimeout(() => {this.timer = null; if (!this.disposed && this.generation === generation && this.state === 'submitting') this.state = 'unknown';}, 20000);
      this.$emit('submit', {generation, editSequence: this.capturedSequence, intent: copy(intent)});
    },
    acknowledge(generation, commandId, result) {
      if (this.disposed || generation !== this.generation) return;
      if (result.outcome === 'denied') {this.invalidate('denied'); return;}
      if (!this.captured || commandId !== this.captured.commandId) return;
      clearTimeout(this.timer); this.timer = null; this.checking = false;
      if (result.outcome === 'committed' && result.receipt?.committed === true && result.receipt.commandId === commandId &&
          result.receipt.collectionId === this.view.collection.collectionId && result.receipt.personId === this.view.identity.personId) {
        this.receipt = copy(result.receipt); this.state = 'committed'; this.contextValid = false;
        // A read started before this commit cannot establish the next intent's context.
        this.pendingReadId = null;
        if (!this.saved || result.receipt.responseRevision > this.saved.revision)
          this.saved = {...copy(this.captured.response), revision: result.receipt.responseRevision,
            receivedAt: result.receipt.receivedAt, application: result.receipt.application ? copy(result.receipt.application) : null};
        this.dirty = !this.draftMatchesSaved();
        this.checkBeforeCorrection();
      } else if (result.outcome === 'not_committed' || result.outcome === 'invalid') {
        this.state = result.outcome; this.notice = result.code || 'notCommitted';
        if (result.code === 'conflict') {
          this.requiresCheck = true;
          this.contextValid = false;
          this.reloadContext();
        }
      } else if (!['committed', 'not_committed', 'invalid'].includes(this.state)) this.state = 'unknown';
      if (result._sound && ['committed', 'not_committed'].includes(this.state)) {
        const packet = result._sound;
        this.$nextTick(() => {
          if (this.disposed || generation !== this.generation || commandId !== this.captured?.commandId
              || !['committed', 'not_committed'].includes(this.state)) return;
          try {window.SingYinInterfaceSound?.play(packet.kind, packet.event);} catch {}
        });
      }
    },
    lookup() {
      if (this.disposed || !this.connected || !this.captured || this.checking || this.state === 'submitting') return;
      clearTimeout(this.reviewTimer); this.reviewTimer = null;
      this.checking = true;
      this.$emit('lookup', {generation: this.generation, intent: copy(this.captured)});
    },
    reloadContext() {
      if (this.disposed || !this.connected || this.checking || this.state === 'submitting') return;
      clearTimeout(this.reviewTimer); this.reviewTimer = null;
      this.checking = true;
      this.pendingReadId = crypto.randomUUID();
      this.$emit('reload_context', {generation: this.generation, readId: this.pendingReadId, connectionEpoch: this.connectionEpoch});
    },
    contextResult(generation, view, readId, connectionEpoch) {
      if (this.disposed || generation !== this.generation) return;
      if (['denied', 'activation_required'].includes(view.state)) {this.invalidate('denied'); return;}
      if (readId !== this.pendingReadId) return;
      this.checking = false; this.pendingReadId = null;
      if (connectionEpoch !== this.connectionEpoch) {this.requiresCheck = true; this.contextValid = false; return;}
      if (!['ready', 'closed'].includes(view.state) || view.collection?.collectionId !== this.view.collection.collectionId ||
          view.identity?.personId !== this.view.identity.personId ||
          (view.response?.revision || 0) < (this.saved?.revision || 0)) {this.requiresCheck = true; this.contextValid = false; return;}
      if (view.response?.contentDisposition === 'LOGICALLY_ERASED') {this.invalidate('denied'); return;}
      const changed = (view.response?.revision || 0) !== (this.saved?.revision || 0);
      this.view = copy(view); this.saved = this.view.response; this.requiresCheck = false; this.contextValid = true;
      this.dirty = !this.draftMatchesSaved();
      this.newerSaved = !view.appointmentEnded && this.dirty && (changed || this.newerSaved);
      if (!this.dirty && this.state === 'not_committed') this.state = 'editing';
      if (view.appointmentEnded || this.notice !== 'conflict') this.notice = 'reloaded';
      // An authorized latest read does not settle the separately retained command.
    },
    changeLocale() {
      if (!this.disposed) this.$emit('change_locale', {generation: this.generation, locale: this.locale === 'zh-HK' ? 'en' : 'zh-HK'});
    },
    localeResult(generation, locale, wording) {
      if (this.disposed || generation !== this.generation) return;
      this.locale = locale; this.words = wording;
      document.documentElement.lang = locale === 'en' ? 'en' : 'zh-Hant-HK';
    },
    disconnect() {
      if (this.disposed) return;
      clearTimeout(this.reviewTimer); this.reviewTimer = null;
      this.connectionEpoch++;
      this.connected = false; this.requiresCheck = true; this.contextValid = false;
      if (this.state === 'submitting') this.state = 'unknown';
      clearTimeout(this.timer); this.timer = null;
      this.checking = false;
    },
    signOut() {const generation = this.initialGeneration; this.invalidate('denied'); this.$emit('sign_out', {generation});},
    invalidate(reason) {
      if (reason === 'denied') {try {window.SingYinInterfaceSound?.accountExit();} catch {}}
      if (this.disposed) return;
      const generation = this.generation;
      this.disposed = true; this.generation = null;
      clearTimeout(this.reviewTimer); this.reviewTimer = null;
      clearTimeout(this.timer); this.timer = null;
      clearTimeout(this.socketTimer); this.socketTimer = null;
      for (const [target, name, callback] of this.listeners) target.removeEventListener(name, callback);
      this.listeners = [];
      if (this.socket) {this.socket.off('disconnect', this.onDisconnect); this.socket.off('connect', this.onConnect);}
      this.socket = null; this.onConnect = this.onDisconnect = null;
      if (this.channel) {this.channel.onmessage = null; this.channel.close(); this.channel = null;}
      this.view = this.saved = this.captured = this.receipt = null;
      this.pendingReadId = null; this.contextValid = false;
      this.draft = blank(); this.errors = {}; this.checking = false; this.dirty = false; this.state = reason;
      this.$emit('dispose', {generation});
    },
  },
  template: `<section class="availability-form" :lang="locale === 'en' ? 'en' : 'zh-Hant-HK'" data-testid="availability-form">
    <div v-if="!sharedControls" class="availability-toolbar"><button type="button" @click="changeLocale" :disabled="disposed" data-testid="form-language">{{locale === 'en' ? '中文' : 'English'}}</button>
      <button type="button" @click="signOut" data-testid="form-sign-out">{{words.signOut}}</button></div>
    <template v-if="view">
      <header class="availability-title">
        <h1>{{view.appointmentEnded ? words.pastTitle : words.title}}</h1>
        <span>{{view.collection.yearStart}}/{{view.collection.yearStart + 1}} · {{locale === 'en' ? 'Study Prefects' : '導學風紀'}}</span>
      </header>
      <dl class="availability-identity">
        <div><dt>{{words.name}}</dt><dd data-testid="form-name">{{view.identity.displayName}}</dd></div>
        <div><dt>{{words.className}}</dt><dd>{{view.identity.className}}</dd></div>
      </dl>
      <p v-if="view.state === 'ready'" class="availability-hint">{{words.identityHelp}}</p>
      <p v-else role="status" tabindex="-1" data-testid="form-closed">
        {{view.appointmentEnded ? (dirty ? words.pastDraft : saved ? words.pastAnswer : words.pastEmpty) : words.closed}}
      </p>
      <a v-if="view.currentCollectionId && !dirty && !unresolved" :href="'/members/availability-collections/' + view.currentCollectionId"
        data-testid="form-current-year">{{words.currentForm}}</a>
      <div class="availability-content">
      <form v-if="!view.appointmentEnded || dirty || unresolved" @submit.prevent="submit" novalidate>
        <fieldset :disabled="view.state === 'closed'"><legend>{{words.firstEver}}</legend>
          <label><input type="radio" :name="generation+'-first'" :value="true" v-model="draft.firstEver" @change="edited" :aria-invalid="!!errors.firstEver" :aria-describedby="errors.firstEver ? generation+'-first-error' : undefined" data-testid="form-first-yes">{{words.yes}}</label>
          <label><input type="radio" :name="generation+'-first'" :value="false" v-model="draft.firstEver" @change="edited" :aria-invalid="!!errors.firstEver" :aria-describedby="errors.firstEver ? generation+'-first-error' : undefined" data-testid="form-first-no">{{words.no}}</label>
          <p v-if="errors.firstEver" :id="generation+'-first-error'" class="availability-error">{{words[errors.firstEver]}}</p>
        </fieldset>
        <fieldset :disabled="view.state === 'closed'"><legend>{{words.days}}</legend><p :id="generation+'-days-help'" class="availability-hint">{{words.intro}}</p><div class="availability-days">
          <label v-for="day in days" :key="day"><input type="checkbox" :aria-label="words[day]" :checked="draft.weekdays.includes(day)" @change="toggleDay(day,$event.target.checked)" :aria-invalid="!!errors.days" :aria-describedby="generation+'-days-help'+(errors.days ? ' '+generation+'-days-error' : '')" :data-testid="'form-day-'+day"><span class="long-name">{{words[day]}}</span><span class="short-name">{{locale === 'en' ? words[day].slice(0,3) : '週'+words[day].slice(-1)}}</span></label>
        </div><label><input type="checkbox" :checked="draft.answerKind === 'none_available'" @change="toggleNone($event.target.checked)" :aria-invalid="!!errors.days" :aria-describedby="generation+'-days-help'+(draft.answerKind === 'none_available' ? ' '+generation+'-none-help' : '')+(errors.days ? ' '+generation+'-days-error' : '')" data-testid="form-none">{{words.none}}</label>
          <p v-if="draft.answerKind === 'none_available'" :id="generation+'-none-help'" class="availability-hint">{{words.noneEffect}}</p>
          <p v-if="errors.days" :id="generation+'-days-error'" class="availability-error">{{words[errors.days]}}</p>
        </fieldset>
        <label :for="generation+'-explanation'" class="availability-field-label">{{words.explanation}}</label>
        <p :id="generation+'-explanation-help'" class="availability-hint">{{words.explanationHelp}}</p>
        <textarea :disabled="view.state === 'closed' && !view.appointmentEnded" :readonly="view.appointmentEnded" :id="generation+'-explanation'" v-model="draft.explanation" @input="edited" rows="3" :aria-invalid="!!errors.explanation" :aria-describedby="generation+'-explanation-help '+generation+'-explanation-error'" data-testid="form-explanation"></textarea>
        <div class="availability-counts">
          <p :id="generation+'-explanation-error'" class="availability-error">{{words[errors.explanation] || ''}}</p>
          <span class="availability-counter">{{count}} / 1,000</span>
        </div>
        <p v-if="view.state === 'ready' && (!saved || dirty)" class="availability-hint">{{words.effect}}</p>
        <div class="availability-draft" role="status" data-testid="form-draft">
          <strong v-if="dirty && !unresolved">{{words.unsaved}}</strong>
          <span v-for="item in changes" :key="item">{{item}}</span>
          <span v-if="!connected">{{words.disconnected}}</span>
          <span v-else-if="checking">{{words.checking}}</span>
          <span v-else-if="requiresCheck" data-testid="form-context-required">{{words.contextRequired}}</span>
          <span v-else-if="newerSaved">{{words.remoteChanged}}</span>
        </div>
        <div class="availability-toolbar">
          <button v-if="view.state === 'ready' && (!saved || dirty || unresolved)" type="submit" :disabled="!canSubmit" data-testid="form-submit">{{saved ? (newerSaved ? words.replace : words.correct) : words.submit}}</button>
          <button v-if="(saved || view.appointmentEnded) && dirty && !unresolved" @click="restore" :disabled="checking" type="button" data-testid="form-undo">{{view.appointmentEnded ? words.discard : words.undo}}</button>
        </div>
        </form>
        <aside v-if="saved || state !== 'editing' || requiresCheck" class="availability-outcome" :aria-label="words.outcome">
          <div role="status" aria-live="polite" tabindex="-1" data-testid="form-result">
            <p v-if="resultText">{{resultText}}</p>
            <p v-if="saved && !view.appointmentEnded" data-testid="form-application-status">{{applicationText}}</p>
            <p v-if="committedReceipt && receipt.backupStatus === 'pending'">{{words.pending}}</p>
            <details v-if="saved" data-testid="form-saved" :open="newerSaved">
              <summary>{{words.currentSaved}} · {{saved.answerKind === 'none_available' ? words.none : saved.weekdays.map(d=>words[d]).join(locale === 'en' ? ', ' : '、')}}</summary>
              <dl class="availability-answers">
                <div><dt>{{words.savedFirst}}</dt><dd>{{saved.firstEver === null ? '—' : saved.firstEver ? words.yes : words.no}}</dd></div>
                <div><dt>{{words.savedDays}}</dt><dd>{{saved.answerKind === 'none_available' ? words.none : saved.weekdays.map(d=>words[d]).join(' · ')}}</dd></div>
                <div><dt>{{words.savedReason}}</dt><dd class="availability-private-text">{{saved.explanation}}</dd></div>
              </dl>
            </details>
            <details v-if="committedReceipt" data-testid="form-receipt">
              <summary>{{words.reference}} · <small>v{{receipt.responseRevision}}</small></summary>
              <p v-if="receipt.backupStatus !== 'pending'">{{words[receipt.backupStatus === 'not_required' && receipt.backupPolicyVersion === 2 ? 'notRequired' : receipt.backupStatus === 'verified' ? 'verified' : 'pending']}}</p>
              <p class="availability-private-text">{{words.commandReference}} · {{receipt.commandId}}</p>
              <button v-if="receipt.backupStatus !== 'pending'" type="button" @click="lookup" :disabled="!connected || checking" data-testid="form-lookup">{{words.lookup}}</button>
            </details>
          </div>
          <button v-if="captured && (state === 'unknown' || (committedReceipt && receipt.backupStatus === 'pending'))" type="button" @click="lookup" :disabled="!connected || checking" data-testid="form-lookup">{{words.lookup}}</button>
          <button v-if="!unresolved" type="button" @click="reloadContext" :disabled="!connected || checking" data-testid="form-reload">{{words.reload}}</button>
        </aside>
        </div>
    </template>
    <template v-else><p role="alert" data-testid="form-denied">{{words.denied}}</p><a href="/auth/member">{{words.signIn}}</a></template>
  </section>`,
};
