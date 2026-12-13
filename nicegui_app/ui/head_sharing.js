export default {
  props: {labels: Object, lease: Number, maxSize: Number},
  emits: ['prepare'],
  data: () => ({page: 1, pages: 1, sequence: 0, busy: false, handingOff: false,
                notice: '', caption: '', link: '', suggestion: null, message: '', feedback: '', privateRows: false, file: null, image: '', preview: '', native: false, zoom: false}),
  computed: {
    edited() {return this.suggestion && this.message !== this.suggestion.text;},
    outgoing() {return this.suggestion ? this.message.trim() : this.caption;},
  },
  mounted() {
    this.dialog = this.$el.closest('dialog');
    this.dialog.addEventListener('close', this.release);
    window.addEventListener('pagehide', this.release);
    window.addEventListener('offline', this.expire);
    window.socket?.on('disconnect', this.expire);
  },
  beforeUnmount() {
    this.release();
    this.dialog.removeEventListener('close', this.release);
    window.removeEventListener('pagehide', this.release);
    window.removeEventListener('offline', this.expire);
    window.socket?.off('disconnect', this.expire);
  },
  methods: {
    release() {
      ++this.sequence;
      clearTimeout(this.timer);
      this.controller?.abort();
      if (this.image) URL.revokeObjectURL(this.image);
      this.image = this.preview = '';
      this.file = null;
      this.native = this.busy = this.zoom = this.handingOff = false;
    },
    addLink() {
      this.setMessage(this.outgoing ? this.outgoing + '\n\n' + this.link : this.link);
    },
    setMessage(value) {
      this.message = value;
      this.feedback = '';
    },
    async copy() {
      const text = this.outgoing;
      if (!text) return;
      if (performance.now() >= this.checkBy) {
        this.expire();
        return;
      }
      try {
        await navigator.clipboard.writeText(text);
        if (text === this.outgoing) this.feedback = this.labels.copied;
      } catch {
        if (text !== this.outgoing || !this.$refs.message) return;
        this.$refs.message.focus();
        this.$refs.message.select();
        this.feedback = this.labels.manual;
      }
    },
    expire() {
      this.release();
      this.notice = performance.now() >= this.checkBy ? this.labels.checkTime : this.labels.expired;
    },
    load(page) {
      if (this.busy || this.handingOff) return;
      if (page !== this.page) {
        this.suggestion = null;
        this.setMessage('');
      }
      this.release();
      this.page = page;
      this.busy = true;
      this.notice = this.labels.loading;
      this.requested = performance.now();
      this.privateRows = false;
      if (!this.suggestion) this.caption = '';
      this.timer = setTimeout(() => {
        this.release();
        this.notice = this.labels.unavailable;
      }, 30000);
      this.$emit('prepare', {page, sequence: this.sequence});
    },
    async receive(sequence, result) {
      if (sequence !== this.sequence || !this.dialog.open) return;
      try {
        if (!result) throw Error();
        this.pages = result.pages;
        this.caption = result.caption;
        this.link = result.link;
        this.checkBy = result.message?.validFor == null ? Infinity : this.requested + result.message.validFor * 1000;
        if (result.message) {
          // Refresh suggestions at the school cutoff without overwriting a Head's own words.
          const extra = this.link && this.message.endsWith('\n\n' + this.link) ? '\n\n' + this.link : '';
          const original = extra ? this.message.slice(0, -extra.length) : this.message;
          if (!this.suggestion || original === this.suggestion.text) this.setMessage(result.message.text + extra);
          else if (original === this.suggestion.online) this.setMessage((result.message.online || result.message.text) + extra);
          else if (this.suggestion.text !== result.message.text || this.suggestion.online !== result.message.online) this.feedback = this.labels.reviewText;
        }
        this.suggestion = result.message;
        this.privateRows = result.private;
        if (!result.file) {
          this.release();
          this.notice = this.labels.empty;
          return;
        }
        this.controller = new AbortController();
        const response = await fetch(result.file.url, {
          credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error',
          signal: this.controller.signal
        });
        if (!response.ok || response.headers.get('content-type') !== 'image/png') throw Error();
        const blob = await response.blob();
        if (sequence !== this.sequence) return;
        if (!blob.size || blob.size > this.maxSize) throw Error();
        // img-src permits data: images. Keep Blob URLs local to downloads.
        const preview = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = reject;
          reader.readAsDataURL(blob);
        });
        if (sequence !== this.sequence) return;
        this.preview = preview;
        this.file = new File([blob], result.file.filename, {type: 'image/png'});
        this.image = URL.createObjectURL(this.file);
        this.native = typeof navigator.share === 'function' && !!navigator.canShare?.({files: [this.file]});
        this.busy = false;
        this.notice = '';
        clearTimeout(this.timer);
        this.deadline = Math.min(performance.now() + this.lease, this.checkBy);
        this.timer = setTimeout(this.expire, this.deadline - performance.now());
      } catch {
        if (sequence !== this.sequence) return;
        this.release();
        this.notice = this.labels.unavailable;
      }
    },
    usable() {
      if (this.file && !this.handingOff && performance.now() < this.deadline) return true;
      this.expire();
      return false;
    },
    async share() {
      if (!this.usable()) return;
      const sequence = this.sequence;
      this.handingOff = true;
      clearTimeout(this.timer);
      try {
        // Keep transient activation. Only a local File and a caption leave the page.
        const data = {files: [this.file]};
        if (this.outgoing) data.text = this.outgoing;
        await navigator.share(data);
        if (sequence !== this.sequence) return;
        this.release();
        this.notice = this.labels.done;
      } catch (error) {
        if (sequence !== this.sequence) return;
        this.handingOff = false;
        if (!this.usable()) return;
        if (error.name === 'AbortError') this.notice = this.labels.cancel;
        else {
          this.native = false;
          this.notice = '';
        }
        this.timer = setTimeout(this.expire, this.deadline - performance.now());
      }
    },
  },
  template: `<section class="sy-message sy-share-image" :aria-busy="busy">
    <div class="sy-share-heading">
      <div class="sy-share-caption"><span v-for="(line,i) in caption.split('\\n')" :key="i">{{line}}</span></div>
      <button v-if="image" type="button" class="sy-share-magnify" :aria-label="zoom ? labels.fit : labels.zoom"
        :aria-pressed="zoom" @click="zoom = !zoom">
        <i class="q-icon material-icons" aria-hidden="true">{{zoom ? 'zoom_out' : 'zoom_in'}}</i>
      </button>
    </div>
    <div v-if="pages > 1" class="sy-message-actions sy-share-pages">
      <button type="button" :disabled="page <= 1 || busy || handingOff" @click="load(page - 1)">{{labels.previous}}</button>
      <span>{{page}} / {{pages}}</span>
      <button type="button" :disabled="page >= pages || busy || handingOff" @click="load(page + 1)">{{labels.next}}</button>
    </div>
    <div v-if="privateRows">{{labels.private}}</div>
    <template v-if="image">
      <div class="sy-share-scroll" :class="{'sy-share-zoom':zoom}">
        <button type="button" :aria-label="caption" :aria-pressed="zoom"
          @click="zoom = !zoom"><img :src="preview" :alt="caption" data-testid="share-image-preview">
        </button>
      </div>
    </template>
    <div v-if="suggestion" class="sy-group-message">
      <div class="sy-message-heading">
        <label for="sy-group-message">{{labels.message}}</label>
        <button type="button" data-testid="share-message-copy" @click="copy" :disabled="!outgoing || handingOff || busy || notice === labels.unavailable">
          <i class="q-icon material-icons" aria-hidden="true">content_copy</i>{{labels.copy}}
        </button>
      </div>
      <textarea ref="message" id="sy-group-message" lang="en-GB" data-testid="share-message-text"
        :value="message" :readonly="handingOff" :rows="message.length > 112 ? 7 : 2"
        @input="setMessage($event.target.value)"></textarea>
      <div class="sy-message-options" v-if="edited || suggestion.online || link">
        <button v-if="edited" type="button" @click="setMessage(suggestion.text)" data-testid="share-message-original"
          :disabled="handingOff">{{labels.original}}</button>
        <button v-else-if="suggestion.online" type="button" @click="setMessage(suggestion.online)"
          data-testid="share-message-online" :disabled="handingOff">{{labels.onlineSwap}}</button>
        <button v-if="link && !message.includes(link)" type="button" :disabled="handingOff"
          data-testid="share-message-link" @click="addLink">{{labels.addLink}}</button>
      </div>
      <div role="status" data-testid="share-message-feedback">{{feedback}}</div>
    </div>
    <div v-if="image">{{native ? labels.instructions : labels.fallback}}</div>
    <div role="status" aria-live="polite" data-testid="share-image-status">{{notice}}</div>
    <div class="sy-message-actions">
      <button type="button" class="sy-share-primary" v-if="native" :disabled="handingOff"
        data-testid="share-image-choose" @click="share">{{outgoing ? labels.choose : labels.imageOnly}}</button>
      <a v-if="image && !handingOff" :class="{'sy-share-primary':!native}" :href="image"
        :download="file.name" @click="usable() || $event.preventDefault()" data-testid="share-image-download">{{labels.download}}</a>
      <button type="button" v-if="!image && !busy" @click="load(page)" data-testid="share-image-refresh">{{labels.refresh}}</button>
      <button type="button" class="sy-message-close" data-testid="share-image-close" :aria-label="labels.close" @click="dialog.close()"><i class="q-icon material-icons" aria-hidden="true">close</i></button>
    </div>
  </section>`,
};
