// A native modal makes even the transparent spotlight inert. Only tour controls act.
const remembered = new Set();

function shouldOffer(key) {
  if (remembered.has(key)) return false;
  let readable = false;
  for (const storage of ['localStorage', 'sessionStorage']) {
    try {
      if (window[storage].getItem(key)) return false;
      readable = true;
    } catch { /* Storage may be disabled in a shared/private browser. */ }
  }
  return readable;
}

function remember(key, outcome) {
  remembered.add(key);
  for (const storage of ['localStorage', 'sessionStorage']) {
    try {window[storage].setItem(key, outcome); return;}
    catch { /* The manual tour also works when storage is unavailable. */ }
  }
}

function rendered(node) {
  return node && node.getClientRects().length && node.checkVisibility({visibilityProperty: true, opacityProperty: true})
    && !node.closest('[hidden],[aria-hidden="true"]');
}

function viewport() {
  const v = window.visualViewport;
  const left = v?.offsetLeft || 0, top = v?.offsetTop || 0;
  return {left, top, right: left + (v?.width || document.documentElement.clientWidth),
    bottom: top + (v?.height || document.documentElement.clientHeight)};
}

const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));

export default {
  props: ['scope','steps','groups','labels','automatic'],
  data() { return {index: 0, routeSteps: [], hasPageGroup: false, availableHint: ''}; },
  computed: {
    current() { return this.routeSteps[this.index]; },
    storageKey() { return 'service-weave.tour.v1.' + this.scope; },
    progress() {
      return this.labels.step.replace('{current}', this.index + 1).replace('{total}', this.routeSteps.length);
    },
  },
  mounted() {
    this.pageUrl = this.routeIdentity();
    this.lifetime = new AbortController();
    const options = {signal: this.lifetime.signal};
    this.cancelAuto = () => {clearTimeout(this.autoTimer); this.autoPending = false;};
    for (const event of ['pointerdown','keydown','input','compositionstart','wheel','touchstart'])
      document.addEventListener(event, this.cancelAuto, {...options, capture:true, passive:true});
    for (const event of ['pagehide','popstate','hashchange','offline'])
      window.addEventListener(event, this.interrupt, options);
    document.addEventListener('visibilitychange', () => { if (document.hidden) this.interrupt(); }, options);
    if (this.groups?.length) {
      // Quasar portals put the publication confirmation outside the global bar.
      // Only a trigger inside the host declared by this page may open its guide.
      document.addEventListener('click', event => {
        const trigger = event.target.closest?.('[data-workflow-tour-open]');
        if (!trigger) return;
        const name = trigger.dataset.workflowTourOpen;
        if (!this.groups.some(group => group.host === name)) return;
        const host = trigger.closest('[data-testid="' + CSS.escape(name) + '"]');
        if (host && rendered(host)) this.start(true, host, trigger);
      }, options);
      const update = () => {
        this.groupFrame = 0;
        this.hasPageGroup = !this.denied() && !!this.groupFor(null);
        if (this.host && !this.host.isConnected) {this.end(null, false); return;}
        if (this.$refs.dialog?.open) this.queueLayout();
      };
      this.groupObserver = new MutationObserver(records => {
        if (!this.groupFrame && records.some(r => !this.$el.contains(r.target) && !this.$refs.dialog?.contains(r.target)))
          this.groupFrame = requestAnimationFrame(update);
      });
      this.groupObserver.observe(document.body,{subtree:true,childList:true,attributes:true,characterData:true});
      update();
    }
    this.autoPending = this.automatic && this.scope && !location.hash && shouldOffer(this.storageKey);
    // Let the shared shell and its socket settle. User interaction always wins.
    this.bindSocket = () => {
      this.socket = window.socket;
      if (!this.socket) {this.bindTimer = setTimeout(this.bindSocket, 150); return;}
      this.socket.on('disconnect', this.interrupt);
      const offer = () => {
        if (!this.autoPending) return;
        if (!window.did_handshake || !this.socket.connected) {
          this.autoTimer = setTimeout(offer, 250);
        } else this.start(false);
      };
      if (this.autoPending) this.autoTimer = setTimeout(offer, 1150);
    };
    this.bindSocket();
  },
  beforeUnmount() {
    this.interrupt();
    this.groupObserver?.disconnect();
    cancelAnimationFrame(this.groupFrame);
    clearTimeout(this.bindTimer);
    this.socket?.off('disconnect', this.interrupt);
    this.lifetime.abort();
  },
  watch: {
    scope() { this.interrupt(); },
    steps() { this.interrupt(); },
  },
  methods: {
    routeIdentity() {
      // The Head workbench canonicalises its initial overview using replaceState.
      return location.pathname === '/members/head' && location.search === '?task=overview'
        ? location.origin + location.pathname + location.hash : location.href;
    },
    interrupt() { this.cancelAuto(); this.end(null, false); },
    groupFor(host) {
      const root = host || document;
      return this.groups?.find(group =>
        (group.host || null) === (host?.dataset.testid || null) &&
        (!group.when || [...root.querySelectorAll(group.when)].some(rendered) || host?.matches(group.when)));
    },
    denied() {
      return document.querySelector('[data-live-state="denied"],[data-live-state="stale"],[data-testid="member-denied"],[data-testid="reader-denied"],[data-testid="reader-stale"],[data-testid="security-denied"],[data-testid="security-management-denied"]');
    },
    blocked(host = this.host) {
      if (document.hidden || !window.socket?.connected || !window.did_handshake || this.routeIdentity() !== this.pageUrl
        || this.denied() || (host && !rendered(host))) return true;
      const conflicts = document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"],.q-menu,:popover-open,[aria-busy="true"]');
      return [...conflicts].some(n => n !== host && n !== this.$refs.dialog && !this.$refs.dialog.contains(n) && rendered(n));
    },
    start(manual, host = null, trigger = this.$refs.trigger) {
      const dialog = this.$refs.dialog;
      if (dialog.open) return;
      // In-page controls can change the task/query without remounting the bar.
      if (manual && this.groups?.length) this.pageUrl = this.routeIdentity();
      if (this.blocked(host)) return;
      if (!manual && (!this.autoPending || document.body.dataset.syFormDirty === 'true' ||
        document.body.dataset.syFormComposing === 'true' || window.__syDraftDirty || window.__syMemberAvailabilityDirty ||
        document.activeElement?.matches('input,textarea,select,[contenteditable=true]'))) return;
      this.cancelAuto();
      this.availableHint = '';
      const used = new Set(), selected = [];
      const group = this.groupFor(host);
      for (const step of this.groups?.length ? group?.steps || [] : this.steps) {
        // Alternatives may include desktop and mobile projections of the same task.
        const node = [...(host || document).querySelectorAll(step.selector)].find(n =>
          rendered(n) && (step.allowDisabled || !n.matches(':disabled,[aria-disabled=true]')) && !used.has(n));
        if (node) {selected.push({...step, node}); used.add(node);}
      }
      if (!selected.length) {if (manual) this.availableHint = this.labels.unavailable; return;}
      this.returnTo = manual ? trigger : document.activeElement;
      this.host = host;
      this.activeGroup = group;
      this.scrollOrigin = {left:window.scrollX, top:window.scrollY};
      this.scrollContainers = new Map();
      for (const {node} of selected) {
        for (let parent=node.parentElement; parent && parent !== document.body; parent=parent.parentElement) {
          if ((parent.scrollHeight > parent.clientHeight || parent.scrollWidth > parent.clientWidth) &&
              !this.scrollContainers.has(parent)) this.scrollContainers.set(parent,[parent.scrollLeft,parent.scrollTop]);
        }
      }
      this.routeSteps = selected;
      this.index = 0;
      if (host) trigger.parentElement.appendChild(dialog); // Keep Quasar's existing focus boundary.
      dialog.showModal();
      this.activeEvents = new AbortController();
      const options = {signal:this.activeEvents.signal, passive:true};
      window.addEventListener('resize', this.queueLayout, options);
      document.addEventListener('scroll', this.queueLayout, {...options,capture:true});
      window.visualViewport?.addEventListener('resize', this.queueLayout, options);
      window.visualViewport?.addEventListener('scroll', this.queueLayout, options);
      if (!this.groupObserver) {
        this.changes = new MutationObserver(records => {
          if (records.some(r => !dialog.contains(r.target))) this.queueLayout();
        });
        this.changes.observe(document.body,{subtree:true,childList:true,attributes:true,
          attributeFilter:['class','style','open','hidden','aria-hidden','aria-busy','data-live-state','disabled']});
      }
      this.sizes = new ResizeObserver(this.queueLayout);
      this.$nextTick(() => {
        if (!dialog.open) return;
        this.sizes.observe(this.$refs.card);
        this.reveal();
        this.$refs.next.focus({preventScroll:true});
      });
    },
    reveal() {
      const node = this.current.node;
      if (!rendered(node)) {this.end(null); return;}
      this.keepInView(node);
      this.sizes.observe(node);
      this.place();
    },
    keepInView(node) {
      const r = node.getBoundingClientRect(), v = viewport();
      const bar = document.querySelector('.trial-global-bar');
      const top = bar && !bar.contains(node) && !node.closest('.trial-site-header') ?
        Math.max(v.top, bar.getBoundingClientRect().bottom) : v.top;
      if (r.top < top || r.bottom > v.bottom || r.left < v.left || r.right > v.right) {
        node.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
        // Pinch zoom can leave the visual viewport smaller than the layout
        // viewport used by scrollIntoView. Centre the remaining offset there.
        const rect = node.getBoundingClientRect(), visible = viewport();
        const dx = rect.right > visible.right || rect.left < visible.left ?
          (rect.left + rect.right - visible.left - visible.right) / 2 : 0;
        const dy = rect.bottom > visible.bottom || rect.top < visible.top ?
          (rect.top + rect.bottom - visible.top - visible.bottom) / 2 : 0;
        if (dx || dy) window.scrollBy({left:dx,top:dy,behavior:'instant'});
      }
    },
    move(delta) {
      if (!this.current || this.blocked() || !rendered(this.current.node)) {this.end(null); return;}
      if (this.index + delta === this.routeSteps.length) {this.end('completed'); return;}
      this.sizes.unobserve(this.current.node);
      this.index = clamp(this.index + delta, 0, this.routeSteps.length - 1);
      this.$nextTick(() => {if (this.$refs.dialog.open) this.reveal();});
    },
    queueLayout() {
      if (!this.frame) this.frame = requestAnimationFrame(() => {this.frame = 0; this.place();});
    },
    place() {
      if (!this.$refs.dialog.open) return;
      if (this.blocked() || !rendered(this.current?.node) ||
          (this.activeGroup && this.groupFor(this.host) !== this.activeGroup)) {this.end(null); return;}
      const {node} = this.current;
      let r = node.getBoundingClientRect(), v = viewport();
      const clippedY = r.height <= v.bottom - v.top && (r.top < v.top - 1 || r.bottom > v.bottom + 1);
      const clippedX = r.width <= v.right - v.left && (r.left < v.left - 1 || r.right > v.right + 1);
      if (clippedX || clippedY || r.bottom <= v.top || r.top >= v.bottom || r.right <= v.left || r.left >= v.right) {
        this.keepInView(node);
        r = node.getBoundingClientRect(); v = viewport();
      }
      const hole = this.$refs.hole, card = this.$refs.card;
      const x = Math.max(v.left, r.left - 4), y = Math.max(v.top, r.top - 4);
      const right = Math.min(v.right, r.right + 4), bottom = Math.min(v.bottom, r.bottom + 4);
      // Resize and visual-viewport scrolling can be delivered in separate frames.
      if (right <= x || bottom <= y) return;
      Object.assign(hole.style,{left:x+'px',top:y+'px',width:(right-x)+'px',height:(bottom-y)+'px'});
      const pad=8, gap=10, width=v.right-v.left-2*pad, height=v.bottom-v.top-2*pad;
      card.style.width = Math.min(348, width)+'px';
      card.style.maxHeight = height+'px';
      const w=card.offsetWidth, h=card.offsetHeight;
      const center=clamp((x+right-w)/2, v.left+pad, v.right-pad-w);
      let left=center, top;
      const below = v.bottom-pad-bottom-gap, above=y-gap-v.top-pad;
      if (below >= h) top=bottom+gap;
      else if (above >= h) top=y-gap-h;
      else if (v.right-pad-right-gap >= w || x-gap-v.left-pad >= w) {
        left = v.right-pad-right-gap >= w ? right+gap : x-gap-w;
        top = clamp((y+bottom-h)/2,v.top+pad,v.bottom-pad-h);
      } else {
        const room = Math.max(below, above);
        // At high zoom the card scrolls separately while the real target stays clear.
        if (room >= 45) {
          card.style.maxHeight = room+'px';
          top = below >= above ? bottom+gap : y-gap-card.offsetHeight;
        } else {
          // Dock the explanation and outline only the visible slice of the target.
          card.style.maxHeight = Math.max(1, Math.floor(height / 2))+'px';
          top = v.bottom-pad-card.offsetHeight;
          const sliceBottom = Math.min(bottom, top-gap);
          if (sliceBottom > Math.max(y, r.top)) {
            hole.style.height = (sliceBottom-y)+'px';
          } else {
            // A target at the lower edge needs the opposite half of the viewport.
            top = v.top+pad;
            const sliceTop = Math.max(y, top+card.offsetHeight+gap);
            if (sliceTop < r.bottom && sliceTop < bottom) {
              Object.assign(hole.style,{top:sliceTop+'px',height:(bottom-sliceTop)+'px'});
            }
          }
        }
      }
      Object.assign(card.style,{left:left+'px',top:top+'px'});
      this.$refs.dialog.dataset.targetId = node.dataset.testid || node.id || '';
    },
    trap(event) {
      if (event.key === 'Escape') {
        // Quasar observes Escape at window on keydown/up. Leave its host open.
        event.preventDefault(); event.stopPropagation();
        this.end('skipped'); return;
      }
      if (event.key !== 'Tab') return;
      const buttons = [...this.$refs.card.querySelectorAll('button:not(:disabled)')];
      const edge = event.shiftKey ? buttons[0] : buttons.at(-1);
      if (document.activeElement === edge) {
        event.preventDefault();
        (event.shiftKey ? buttons.at(-1) : buttons[0]).focus();
      }
    },
    continueTarget() {
      const node = this.current?.node;
      if (!this.current?.continueHere || !rendered(node) || this.blocked()) return null;
      const controls = 'button,a[href],input:not([type=hidden]),textarea,select,[tabindex]';
      const usable = control => rendered(control) && !control.matches(':disabled,[tabindex="-1"]')
        && !control.closest('[inert],[aria-disabled="true"]');
      const candidates = [...(node.matches(controls) ? [node] : []), ...node.querySelectorAll(controls)].filter(usable);
      const v = viewport(), r = this.$refs.hole.getBoundingClientRect();
      return candidates.find(control => {
        const bounds = control.getBoundingClientRect();
        return bounds.left >= Math.max(v.left, r.left) && bounds.right <= Math.min(v.right, r.right)
          && bounds.top >= Math.max(v.top, r.top) && bounds.bottom <= Math.min(v.bottom, r.bottom);
      }) || candidates[0];
    },
    end(outcome, restore = true, destination = null) {
      const dialog = this.$refs.dialog;
      if (!dialog || (!dialog.open && !this.routeSteps.length)) return;
      if (outcome && this.scope && !this.groups?.length) remember(this.storageKey, outcome);
      this.activeEvents?.abort();
      this.sizes?.disconnect();
      this.changes?.disconnect();
      cancelAnimationFrame(this.frame); this.frame = 0;
      if (dialog.open) dialog.close();
      const host = this.host;
      if (host) this.$el.appendChild(dialog);
      this.routeSteps = [];
      if (restore && !this.blocked(host)) {
        if (!destination) {
          for (const [node,[x,y]] of this.scrollContainers) node.scrollTo({left:x,top:y,behavior:'instant'});
          window.scrollTo({...this.scrollOrigin, behavior:'instant'});
        }
        const focus = destination || (this.returnTo === document.body ? this.$refs.trigger : this.returnTo);
        if (rendered(focus)) {
          if (destination) {
            focus.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
            this.keepInView(focus);
          }
          focus.focus({preventScroll:true});
        }
      }
      this.host = null;
      this.activeGroup = null;
      this.scrollContainers = null;
      this.returnTo = null;
    },
  },
  template:`
    <div class="trial-tour">
      <button v-show="!groups?.length || hasPageGroup" ref="trigger" type="button" class="trial-search-trigger" data-testid="product-tour-open"
        aria-haspopup="dialog" :aria-label="labels.replay" :title="labels.replay" @click="start(true)">
        <i class="q-icon material-icons" aria-hidden="true">explore</i><span>{{labels.replay}}</span>
      </button>
      <span v-if="availableHint" role="status">{{availableHint}}</span>
      <dialog ref="dialog" class="sy-tour-layer" data-testid="product-tour-dialog" :aria-label="labels.region"
        @cancel.prevent="end('skipped')" @keydown="trap">
        <div ref="hole" class="sy-tour-hole" data-testid="product-tour-hole" aria-hidden="true"></div>
        <section ref="card" class="sy-tour-card">
          <div v-if="current" role="status" aria-live="polite" aria-atomic="true">
            <span class="sy-tour-step" data-testid="product-tour-step">{{progress}}</span>
            <h2>{{current.title}}</h2><p>{{current.text}}</p>
          </div>
          <button v-if="current?.continueHere && continueTarget()" type="button" class="sy-tour-resume"
            data-testid="product-tour-continue" @click="end(null, true, continueTarget())">{{labels.resume}}</button>
          <footer>
            <button type="button" data-testid="product-tour-skip" @click="end('skipped')">{{labels.skip}}</button>
            <button type="button" data-testid="product-tour-back" :disabled="index===0" @click="move(-1)">{{labels.previous}}</button>
            <button type="button" ref="next" data-testid="product-tour-next" @click="move(1)">
              {{index===routeSteps.length-1 ? labels.finish : labels.next}}
            </button>
          </footer>
        </section>
      </dialog>
    </div>`,
};
