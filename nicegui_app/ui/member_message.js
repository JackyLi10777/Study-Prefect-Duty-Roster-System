export default {
  props: {labels: Object}, emits: ['prepare'],
  data: () => ({draft: null, busy: false, notice: '', sequence: 0}),
  mounted() {
    this.clearDraft = () => {this.draft = null; this.busy = false; this.sequence++; clearTimeout(this.watchdog);};
    window.addEventListener('blur', this.clearDraft);
    window.addEventListener('offline', this.clearDraft);
  },
  beforeUnmount() {clearTimeout(this.watchdog); window.removeEventListener('blur', this.clearDraft); window.removeEventListener('offline', this.clearDraft);},
  methods: {
    prepare() {
      if (this.busy) return; this.draft = null; this.notice = ''; this.busy = true;
      const sequence = ++this.sequence;
      this.watchdog = setTimeout(() => {if (sequence === this.sequence) {this.sequence++; this.busy = false; this.notice = this.labels.unavailable;}}, 15000);
      this.$emit('prepare', {sequence});
    },
    receive(sequence, draft) {if (sequence !== this.sequence) return; clearTimeout(this.watchdog); this.busy = false; this.draft = draft?.text ? draft : null; this.notice = draft?.blocked || (draft ? '' : this.labels.unavailable);},
    async copy() {
      try {await navigator.clipboard.writeText(this.draft.text); this.notice = this.labels.copied;}
      catch {this.notice = this.labels.fallback; this.$refs.text?.focus(); this.$refs.text?.select();}
    },
  },
  template: `<section data-testid="exchange-reminder" class="member-live">
    <button type="button" :disabled="busy" @click="prepare" data-testid="reminder-prepare">{{labels.prepare}}</button>
    <p role="status" aria-live="polite">{{notice}}</p>
    <template v-if="draft">
      <label>{{labels.draft}}<textarea ref="text" :value="draft.text" readonly rows="9" data-testid="reminder-text" /></label>
      <a v-if="draft.url" :href="draft.url" target="_blank" rel="noopener noreferrer" data-testid="reminder-whatsapp">{{labels.open}} · {{draft.recipient}}</a>
      <p v-else data-testid="reminder-mapping">{{labels.mapping}}</p>
      <button type="button" @click="copy" data-testid="reminder-copy">{{labels.copy}}</button>
      <p>{{labels.review}}</p>
    </template>
  </section>`,
};
