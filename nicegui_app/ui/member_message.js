export default {
  props: {labels: Object}, emits: ['prepare'],
  data: () => ({draft: null, busy: false, notice: '', sequence: 0,
                canChoose: typeof navigator.share === 'function'}),
  mounted() {
    window.addEventListener('blur', this.clearDraft);
    window.addEventListener('offline', this.clearDraft);
    window.addEventListener('pagehide', this.clearDraft);
  },
  beforeUnmount() {
    clearTimeout(this.watchdog);
    window.removeEventListener('blur', this.clearDraft);
    window.removeEventListener('offline', this.clearDraft);
    window.removeEventListener('pagehide', this.clearDraft);
  },
  methods: {
    clearDraft() {
      clearTimeout(this.watchdog);
      this.draft = null;
      this.busy = false;
      this.notice = '';
      this.sequence++;
    },
    prepare() {
      if (this.busy) return;
      this.clearDraft();
      this.busy = true;
      const sequence = this.sequence;
      this.watchdog = setTimeout(() => {
        if (sequence === this.sequence) {
          this.clearDraft();
          this.notice = this.labels.unavailable;
        }
      }, 15000);
      this.$emit('prepare', {sequence});
    },
    receive(sequence, draft) {
      if (sequence !== this.sequence) return;
      clearTimeout(this.watchdog);
      this.busy = false;
      this.draft = draft?.text ? draft : null;
      this.notice = draft?.blocked || (this.draft ? '' : this.labels.unavailable);
    },
    async copy() {
      const draft = this.draft;
      try {
        await navigator.clipboard.writeText(draft.text);
        if (draft === this.draft) this.notice = this.labels.copied;
      } catch {
        if (draft !== this.draft) return;
        this.notice = this.labels.fallback;
        this.$refs.text?.focus();
        this.$refs.text?.select();
      }
    },
    async choose() {
      const draft = this.draft;
      try {
        await navigator.share({text: draft.text});
      } catch (error) {
        if (error.name !== 'AbortError' && this.draft === draft) {
          this.canChoose = false;
          this.$refs.copy?.focus();
        }
      }
    },
  },
  template: `<section data-testid="exchange-reminder" class="sy-message" @keydown.esc="clearDraft">
    <div class="sy-message-actions">
      <button type="button" :disabled="busy" @click="prepare" data-testid="reminder-prepare" :aria-expanded="!!draft">
        <i class="q-icon material-icons" aria-hidden="true">send</i>{{busy ? labels.working : labels.prepare}}
      </button>
      <button type="button" class="sy-message-close" v-if="draft" @click="clearDraft">{{labels.close}}</button>
    </div>
    <template v-if="draft">
      <label>{{labels.draft}} · {{draft.recipient}}
        <textarea ref="text" :value="draft.text" readonly rows="4" data-testid="reminder-text"></textarea>
      </label>
      <div class="sy-message-actions">
        <a v-if="draft.url" :href="draft.url" target="_blank" rel="noopener noreferrer" data-testid="reminder-whatsapp">{{labels.open}}</a>
        <button v-else-if="canChoose" type="button" data-testid="reminder-choose" @click="choose">{{labels.choose}}</button>
        <button type="button" ref="copy" @click="copy" data-testid="reminder-copy">{{labels.copy}}</button>
      </div>
      <span v-if="!draft.url" data-testid="reminder-mapping">{{labels.mapping}} </span><span>{{labels.review}}</span>
    </template>
    <div role="status" aria-live="polite">{{notice}}</div>
  </section>`,
};
