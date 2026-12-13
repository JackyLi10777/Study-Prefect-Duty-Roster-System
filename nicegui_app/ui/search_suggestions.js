export default {
  props: {inputId: String, label: String, remote: Boolean},
  emits: ["suggest", "lookup"],
  template: `
    <div v-show="options.length" :id="listId" role="listbox" :aria-label="label"
      class="w-full flex flex-wrap gap-1" data-testid="search-suggestions">
      <button v-for="(option, i) in options" :key="option" type="button" tabindex="-1"
        role="option" :id="listId + '-' + i" :aria-selected="selected === i"
        class="q-btn q-btn--outline q-btn--rectangle rounded-borders q-px-sm"
        :class="{'bg-primary text-white': selected === i}"
        style="text-transform:none;min-height:36px;max-width:100%;overflow-wrap:anywhere"
        @pointerdown.prevent @click="choose(i)">{{option}}</button>
    </div>`,
  data() { return {options: [], selected: -1, sequence: 0, query: "", composing: false}; },
  computed: {listId() { return this.inputId + "-suggestions"; }},
  mounted() {
    const host = document.getElementById(this.inputId);
    this.field = host?.matches("input") ? host : host?.querySelector("input");
    if (!this.field) return;
    const field = this.field;
    this.events = new AbortController();
    const listen = (name, fn, capture = false) => field.addEventListener(name, fn,
      {signal: this.events.signal, capture});
    field.setAttribute("role", "combobox");
    field.setAttribute("aria-autocomplete", "list");
    // NiceGUI assigns the component root its own DOM id.
    field.setAttribute("aria-controls", this.$el.id);
    field.setAttribute("aria-expanded", "false");
    listen("input", () => this.search());
    listen("focus", () => this.search());
    // The suggestions occupy space. Collapsing them on pointer-down moves the
    // next control out from under the pointer before it can receive the click.
    const capture = {capture: true, signal: this.events.signal};
    window.addEventListener("pointerdown", event => {
      this.pressing = event.isPrimary && this.options.length > 0 && !this.$el.contains(event.target);
    }, capture);
    const release = event => {
      if (!event.isPrimary || !this.pressing) return;
      this.pressing = false;
      if (document.activeElement !== field) {
        requestAnimationFrame(() => {
          if (document.activeElement !== field) this.dismiss();
        });
      }
    };
    window.addEventListener("pointerup", release, capture);
    window.addEventListener("pointercancel", release, capture);
    listen("blur", () => { if (!this.pressing) this.dismiss(); });
    listen("compositionstart", () => { this.composing = true; this.dismiss(); });
    listen("compositionend", () => { this.composing = false; this.search(); });
    listen("keydown", e => this.key(e), true);
    window.addEventListener("sy:account-exit", this.dismiss, {signal:this.events.signal});
    window.addEventListener("offline", this.dismiss, {signal:this.events.signal});
    window.socket?.on("disconnect", this.dismiss);
  },
  beforeUnmount() {
    this.events?.abort();
    window.socket?.off("disconnect", this.dismiss);
    this.dismiss();
    for (const attr of ["role", "aria-autocomplete", "aria-controls", "aria-expanded"])
      this.field?.removeAttribute(attr);
  },
  methods: {
    dismiss() {
      this.pressing = false;
      clearTimeout(this.timer);
      this.sequence++;
      this.options = [];
      this.openFor = null;
      this.selected = -1;
      this.field?.setAttribute("aria-expanded", "false");
      this.field?.removeAttribute("aria-activedescendant");
    },
    search() {
      this.dismiss();
      const term = this.field.value;
      if (this.composing || !term.trim() || term.length > 120 || this.field.disabled) return;
      this.openFor = term;
      if (!this.remote) return;
      const sequence = this.sequence;
      this.timer = setTimeout(() => this.$emit("suggest", {sequence, term}), 180);
    },
    offerLoaded(term, values) {
      if (typeof term === "string" && term.trim()) this.offer(this.sequence, term, values);
    },
    offer(sequence, term, values) {
      if (sequence !== this.sequence || this.composing || !this.field || !this.field.isConnected ||
          this.field.disabled || this.openFor !== term || document.activeElement !== this.field || this.field.value !== term) return;
      this.query = term;
      this.options = values;
      this.field.setAttribute("aria-expanded", values.length ? "true" : "false");
    },
    choose(index) {
      if (!this.field || this.field.disabled || this.composing || !this.options[index] ||
          this.field.value !== this.query) return;
      this.field.value = this.options[index];
      this.field.dispatchEvent(new Event("input", {bubbles:true}));
      this.dismiss();
    },
    key(event) {
      if (event.isComposing || this.composing || event.keyCode === 229 ||
          event.altKey || event.metaKey || event.ctrlKey) return;
      if (event.key === "Enter" && this.remote && this.selected < 0) {
        this.dismiss();
        if (!event.repeat) this.$emit("lookup");
      } else if (!this.options.length) return;
      else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        this.selected = event.key === "ArrowDown" ? (this.selected + 1) % this.options.length :
          (this.selected <= 0 ? this.options.length - 1 : this.selected - 1);
        this.field.setAttribute("aria-activedescendant", this.listId + "-" + this.selected);
      } else if (event.key === "Enter" && this.selected >= 0) this.choose(this.selected);
      else if (event.key === "Escape") this.dismiss();
      else return;
      event.preventDefault();
      event.stopImmediatePropagation();
    },
  },
};
