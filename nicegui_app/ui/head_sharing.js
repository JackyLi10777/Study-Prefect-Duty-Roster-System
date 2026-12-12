export default {
  props: {labels: Object, lease: Number, maxSize: Number},
  emits: ['prepare'],
  data: () => ({page: 1, pages: 1, sequence: 0, busy: false, handingOff: false,
                notice: '', caption: '', link: '', privateRows: false, file: null, image: '', preview: '', native: false, zoom: false}),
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
    expire() {
      this.release();
      this.notice = this.labels.expired;
    },
    load(page) {
      if (this.busy || this.handingOff) return;
      this.release();
      this.page = page;
      this.busy = true;
      this.notice = this.labels.loading;
      this.privateRows = false;
      this.caption = '';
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
        this.deadline = performance.now() + this.lease;
        this.timer = setTimeout(this.expire, this.lease);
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
        await navigator.share({files: [this.file], text: this.link ? this.caption + '\n' + this.link : this.caption});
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
      <div class="sy-share-caption">{{caption}}</div>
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
      <div v-if="link" class="sy-share-link">{{link}}</div>
      <div>{{native ? labels.instructions : labels.fallback}}</div>
    </template>
    <div role="status" aria-live="polite" data-testid="share-image-status">{{notice}}</div>
    <div class="sy-message-actions">
      <button type="button" class="sy-share-primary" v-if="native" :disabled="handingOff"
        data-testid="share-image-choose" @click="share">{{labels.choose}}</button>
      <a v-if="image && !handingOff" :class="{'sy-share-primary':!native}" :href="image"
        :download="file.name" @click="usable() || $event.preventDefault()" data-testid="share-image-download">{{labels.download}}</a>
      <button type="button" v-if="!image && !busy" @click="load(page)" data-testid="share-image-refresh">{{labels.refresh}}</button>
      <button type="button" class="sy-message-close" data-testid="share-image-close" :aria-label="labels.close" @click="dialog.close()"><i class="q-icon material-icons" aria-hidden="true">close</i></button>
    </div>
  </section>`,
};
