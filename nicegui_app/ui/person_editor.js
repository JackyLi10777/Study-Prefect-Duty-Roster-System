// This component owns client-side input until a generation-scoped snapshot is
// acknowledged. It deliberately does not use NiceGUI ValueElement loopback.
// Vue exposes reactive proxies, which structuredClone cannot clone. This wire
// contract contains JSON values only; JSON copying also detaches emitted data.
const copy = value => JSON.parse(JSON.stringify(value));
export default {
  props: {binding: Object, labels: Object, fields: Array},
  emits: ["editor-snapshot"],
  data() {
    return {
      owner: null, values: {}, visible: false, sequence: 0, finalPacket: null,
      hydrating: false, composing: false, deferredAction: null, error: "",
      returnFocus: null, returnScroll: null, skipRestore: false, previousOverflow: null,
      mountedFieldNames: [], detailsOpen: false,
    };
  },
  watch: {
    binding: {
      immediate: true,
      handler(binding) {
        if (!binding || binding.generation === this.owner?.generation) return;
        this.releaseScroll();
        this.hydrating = true;
        this.owner = copy(binding);
        this.values = copy(binding.values);
        // A role-specific picker is constructed only when a binding needs it.
        // Thereafter keep the same control across people, just like shared fields.
        this.detailsOpen = false;
        const primaryNames = this.fields.filter(field => !field.secondary && Object.hasOwn(binding.values, field.name)).map(field => field.name);
        this.mountedFieldNames = [...new Set([...this.mountedFieldNames, ...primaryNames])];
        this.sequence = 0;
        this.finalPacket = null;
        this.composing = false;
        this.deferredAction = null;
        this.error = "";
        this.skipRestore = false;
        this.returnFocus = document.activeElement;
        this.returnScroll = {left: window.scrollX, top: window.scrollY};
        this.visible = true;
        this.$nextTick(() => {
          this.$refs.sheet?.showModal();
          this.previousOverflow = document.documentElement.style.overflow;
          document.documentElement.style.overflow = "hidden";
          this.hydrating = false;
        });
      },
    },
  },
  computed: {
    busy() {return this.hydrating || !!this.finalPacket;},
    activeFields() {
      return this.fields.filter(field => Object.hasOwn(this.values, field.name));
    },
    mountedFields() {
      return this.fields.filter(field => this.mountedFieldNames.includes(field.name))
        .sort((a, b) => Number(!!a.secondary) - Number(!!b.secondary));
    },
    hasDetails() {return this.activeFields.some(field => field.secondary);},
  },
  beforeUnmount() {this.releaseScroll();},
  methods: {
    toggleDetails() {
      if (this.busy) return;
      this.detailsOpen = !this.detailsOpen;
      if (this.detailsOpen) {
        this.mountedFieldNames = [...new Set([...this.mountedFieldNames, ...Object.keys(this.values)])];
      }
    },
    nativeClosed() {
      // Native close events are queued. An old close event must not finalize a
      // newly opened binding whose dialog is already open again.
      if (!this.visible || this.$refs.sheet?.open) return;
      this.$refs.sheet?.showModal();
      this.requestFinish("close");
    },
    releaseScroll() {
      if (this.previousOverflow === null) return;
      document.documentElement.style.overflow = this.previousOverflow;
      this.previousOverflow = null;
    },
    backdropClick(event) {
      if (event.target !== this.$refs.sheet) return;
      const rect = event.target.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
        this.requestFinish("close");
      }
    },
    changed(field, value) {
      if (this.busy || !this.visible || !Object.hasOwn(this.values, field)) return;
      this.values[field] = value;
      if (!this.composing) this.publish("change");
    },
    checked(field, option, enabled) {
      const values = this.values[field] || [];
      this.changed(field, enabled ? [...new Set([...values, option])] : values.filter(value => value !== option));
    },
    packet(action) {
      return {
        personId: this.owner.personId, generation: this.owner.generation,
        schemaRevision: this.owner.schemaRevision, sequence: ++this.sequence,
        action, values: copy(this.values),
      };
    },
    publish(action) {
      const packet = this.packet(action);
      if (action !== "change") this.finalPacket = packet;
      this.$emit("editor-snapshot", packet);
    },
    async requestFinish(action = "close") {
      if (this.busy || !this.visible) return;
      const generation = this.owner.generation;
      if (this.composing) {
        this.deferredAction = action;
        document.activeElement?.blur();
        return;
      }
      // Quasar applies model changes on this tick. Read the native text value
      // too, so a paste or final keystroke immediately followed by Done survives.
      await this.$nextTick();
      if (this.busy || !this.visible || generation !== this.owner.generation) return;
      if (this.composing) {
        this.deferredAction = action;
        document.activeElement?.blur();
        return;
      }
      for (const field of this.activeFields) {
        if (field.kind !== "text") continue;
        const ref = this.$refs[field.name];
        const control = Array.isArray(ref) ? ref[0] : ref;
        const input = control?.tagName === "INPUT" ? control : control?.$el?.querySelector("input,textarea");
        if (input) this.values[field.name] = input.value;
      }
      this.publish(action);
    },
    async compositionEnded() {
      this.composing = false;
      await this.$nextTick();
      const action = this.deferredAction;
      this.deferredAction = null;
      if (action) this.requestFinish(action);
      else if (!this.busy && this.visible) this.publish("change");
    },
    retry() {
      if (this.finalPacket) this.$emit("editor-snapshot", copy(this.finalPacket));
    },
    acknowledge(receipt) {
      if (!receipt.accepted || receipt.generation !== this.owner?.generation || receipt.personId !== this.owner?.personId) return;
      if (!this.finalPacket || receipt.sequence !== this.finalPacket.sequence || receipt.action !== this.finalPacket.action) return;
      this.skipRestore = receipt.action === "full_edit";
      this.finalPacket = null;
      this.visible = false;
      this.error = "";
      this.$refs.sheet?.close();
      this.releaseScroll();
      this.restoreFocus();
    },
    reject(generation, sequence, message) {
      if (generation !== this.owner?.generation) return;
      if (this.finalPacket && sequence !== this.finalPacket.sequence) return;
      this.finalPacket = null;
      this.error = message;
    },
    restoreFocus() {
      if (this.skipRestore) return;
      const generation = this.owner?.generation;
      const restore = () => {
        if (this.skipRestore || this.visible || this.owner?.generation !== generation) return;
        // The server acknowledgement can refresh the changed read-only card.
        // Recover its logical trigger rather than focusing a detached node or BODY.
        const trigger = document.querySelector(`[data-testid="edit-prefect-${CSS.escape(String(this.owner.personId))}"]`);
        const search = document.querySelector('[data-testid="prefect-directory-search"]');
        const previous = this.returnFocus?.isConnected
          && this.returnFocus !== document.body && this.returnFocus !== document.documentElement
          ? this.returnFocus : null;
        const target = trigger || previous
          || (search?.matches("input") ? search : search?.querySelector("input"));
        target?.focus({preventScroll: true});
        if (this.returnScroll) window.scrollTo({...this.returnScroll, behavior: "instant"});
      };
      restore();
      // Let a same-message Vue card refresh finish; never steal a new binding's focus.
      requestAnimationFrame(() => requestAnimationFrame(() => {
        restore();
        if (!this.visible && this.owner?.generation === generation) {
          // A card refresh may detach the old trigger and its entire subtree.
          // Keep it only until restoration completes, not for the editor lifetime.
          this.returnFocus = null;
          this.returnScroll = null;
        }
      }));
    },
  },
  template: `
    <dialog ref="sheet" class="sy-person-editor" @cancel.prevent="requestFinish('close')" @close="nativeClosed" @click="backdropClick"
      style="width:100%;max-width:36rem;max-height:min(90dvh,var(--sy-visual-viewport-height,100dvh));margin:auto auto 0;top:auto;bottom:var(--sy-visual-viewport-bottom-inset,0px);border:0;padding:0;border-radius:20px 20px 0 0;color:inherit;background:var(--sy-surface)"
      aria-modal="true" :aria-labelledby="'person-editor-title-' + $attrs.id"
      data-testid="prefect-editor-sheet" :data-person-id="owner?.personId" :data-generation="owner?.generation">
      <div style="width:100%;max-width:36rem;max-height:inherit;overflow:auto;overscroll-behavior:contain;padding:20px;padding-bottom:max(20px,env(safe-area-inset-bottom))"
        @compositionstart.capture="composing = true" @compositionend.capture="compositionEnded">
        <div class="sy-person-heading">
          <div style="min-width:0;overflow-wrap:anywhere">
            <h2 :id="'person-editor-title-' + $attrs.id" style="font-size:20px;font-weight:650;line-height:1.4;margin:0">{{owner?.title}}</h2>
            <div>{{owner?.subtitle}}</div>
          </div>
          <button type="button" :aria-label="labels.close" :disabled="busy" @click="requestFinish('close')" class="sy-person-close">×</button>
        </div>
        <button v-if="hasDetails" type="button" :disabled="busy" :aria-expanded="detailsOpen"
          @click="toggleDetails" data-testid="person-editor-details" class="sy-person-details">{{labels.details}}<i class="material-icons" aria-hidden="true">{{detailsOpen ? "expand_less" : "expand_more"}}</i></button>
        <div v-for="field in mountedFields" :key="field.name" v-show="Object.hasOwn(values, field.name) && (!field.secondary || detailsOpen)" :data-editor-field="field.name" class="q-mb-md">
          <label v-if="field.kind === 'text'" style="display:block">{{field.label}}<input :ref="field.name"
            :value="values[field.name]" :disabled="busy" style="display:block;min-height:44px;width:100%;font-size:16px;border:1px solid var(--sy-line);border-radius:8px;padding:8px;color:inherit;background:var(--sy-surface)"
            @input="event => changed(field.name, event.target.value)" /></label>
          <label v-else-if="field.kind === 'boolean'" style="display:flex;align-items:center;gap:8px;min-height:44px"><input type="checkbox" :checked="values[field.name]"
            :disabled="busy" @change="event => changed(field.name, event.target.checked)" />{{field.label}}</label>
          <fieldset v-else-if="field.kind === 'multiple' || field.kind === 'choice'" style="border:0;padding:0;margin:0;min-width:0">
            <legend>{{field.label}}</legend>
            <div class="sy-person-options">
              <label v-for="option in field.options" :key="option.value"><input :aria-label="option.label"
              :type="field.kind === 'multiple' ? 'checkbox' : 'radio'" :name="$attrs.id + '-' + field.name" :disabled="busy"
              :checked="field.kind === 'multiple' ? (values[field.name] || []).includes(option.value) : values[field.name] === option.value"
              @change="event => field.kind === 'multiple' ? checked(field.name, option.value, event.target.checked) : changed(field.name, option.value)" />{{option.shortLabel || option.label}}</label>
            </div>
          </fieldset>
          <label v-else-if="field.kind === 'select'" style="display:block">
            {{field.label}}
            <!-- Keep the picker in the native modal's top layer; a Quasar menu
                 teleported to body would be behind/inert outside this dialog. -->
            <select :value="values[field.name]" :disabled="busy" @change="event => changed(field.name, event.target.value)"
              style="display:block;min-height:44px;width:100%;font-size:16px;color:inherit;background:var(--sy-surface);border:1px solid currentColor;border-radius:8px;padding:8px">
              <option v-for="option in field.options" :key="option.value" :value="option.value">{{option.label}}</option>
            </select>
          </label>
        </div>
        <p role="status" aria-live="polite" :class="{'sy-person-error':error}">{{error || (finalPacket ? labels.waiting : labels.buffered)}}</p>
        <div class="sy-person-actions">
          <button type="button" :disabled="busy" @click="requestFinish('full_edit')" style="min-height:44px">{{labels.fullEdit}}</button>
          <button v-if="finalPacket" type="button" @click="retry" style="min-height:44px">{{labels.retry}}</button>
          <button v-else type="button" :disabled="hydrating" @click="requestFinish('close')" data-testid="close-prefect-editor" class="sy-person-done">{{labels.done}}</button>
        </div>
      </div>
    </dialog>`.replace(/>\s+</g, "><"),
};
