export default {
  props: ['labels'],
  emits: ['discover', 'navigate', 'favorite', 'refresh'],
  data() { return {query:'', entries:[], loading:false, available:true, scopeChanged:false, composing:false, sequence:0, announcedStatus:'', favoriteIds:[], personal:false, storeFailed:false, saving:false, timer:null}; },
  computed: {
    favorites() { return this.favoriteIds.map(id=>this.entries.find(entry=>entry.id===id)).filter(Boolean); },
    matches() {
      const words=this.query.normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
      return this.entries.filter(entry=>{
        const text=(entry.label+' '+entry.terms).normalize('NFKC').toLocaleLowerCase();
        return words.every(word=>text.includes(word));
      });
    },
    resultStatus() {
      if (this.composing) return null;
      if (this.loading) return this.labels.loading;
      if (!this.available) return this.scopeChanged ? this.labels.scopeChanged : this.labels.unavailable;
      const count = this.matches.length;
      if (!count) return this.labels.empty;
      return (count === 1 ? this.labels.oneResult : this.labels.manyResults).replace('{count}', String(count));
    },
  },
  watch: {
    resultStatus(message) {
      if (message !== null) this.announcedStatus = message;
    },
  },
  mounted() {
    document.addEventListener('visibilitychange', this.hideInactive);
    window.addEventListener('pagehide', this.close);
    window.addEventListener('offline', this.close);
    window.addEventListener('sy:account-exit', this.close);
    if(typeof BroadcastChannel==='function'){
      this.sessionChannel=new BroadcastChannel('sing-yin-guest-session-v1');
      this.sessionChannel.onmessage=event=>{if(event.data?.type==='session-ended')this.close();};
    }
    window.socket?.on('disconnect', this.close);
  },
  beforeUnmount() {
    document.removeEventListener('visibilitychange', this.hideInactive);
    window.removeEventListener('pagehide', this.close);
    window.removeEventListener('offline', this.close);
    window.removeEventListener('sy:account-exit', this.close);
    this.sessionChannel?.close();
    this.denialObserver?.disconnect();
    window.socket?.off('disconnect', this.close);
    clearInterval(this.timer);
    this.$refs.dialog?.close();
  },
  methods: {
    pageDenied() {
      return document.querySelector('[data-live-state="denied"],[data-testid="member-denied"],[data-testid="reader-denied"],[data-testid="security-denied"],[data-testid="security-management-denied"]');
    },
    open() {
      if(this.$refs.dialog.open || this.pageDenied())return;
      this.loading=true;this.entries=[];this.available=true;this.scopeChanged=false;this.composing=false;
      this.favoriteIds=[];this.personal=false;this.storeFailed=false;this.saving=false;
      this.$refs.dialog.showModal();
      this.denialObserver=new MutationObserver(()=>{if(this.pageDenied())this.close();});
      this.denialObserver.observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['data-live-state','data-testid']});
      clearInterval(this.timer);
      this.timer=setInterval(()=>{
        if(this.$refs.dialog.open && !this.loading && !this.saving && !this.scopeChanged)this.$emit('refresh',{sequence:this.sequence});
      },10000);
      this.$nextTick(()=>this.$refs.input.focus());
      this.$emit('discover',{sequence:++this.sequence});
    },
    supply(sequence,entries,available,favoriteIds,personal,storeFailed,scopeChanged=false) {
      if(sequence!==this.sequence || !this.$refs.dialog.open)return;
      this.entries=entries;this.available=available;this.scopeChanged=scopeChanged;this.loading=false;
      this.favoriteIds=favoriteIds;this.personal=personal;this.storeFailed=storeFailed;this.saving=false;
    },
    retry() {
      if(!this.$refs.dialog.open || this.loading || this.scopeChanged || this.pageDenied())return;
      this.loading=true;
      this.$refs.input.focus({preventScroll:true});
      this.$emit('refresh',{sequence:this.sequence});
    },
    hideInactive() { if(document.hidden)this.close(); },
    close() { if(this.$refs.dialog?.open)this.$refs.dialog.close(); },
    toggleFavorite(entry) {
      if(!this.personal || this.saving || this.loading || !this.available)return;
      this.saving=true;
      this.$emit('favorite',{sequence:this.sequence,id:entry.id,selected:!this.favoriteIds.includes(entry.id)});
    },
    restoreFocus() {
      this.denialObserver?.disconnect();
      clearInterval(this.timer);this.timer=null;this.favoriteIds=[];this.entries=[];this.personal=false;
      this.composing=false;this.$refs.trigger?.focus({preventScroll:true});
    },
    follow(event,entry) {
      if(event.isComposing || this.composing || event.keyCode===229){event.preventDefault();return;}
      event.preventDefault();
      if(this.loading || this.saving || !this.available || !this.$refs.dialog.open || this.pageDenied())return;
      this.loading=true;
      this.$emit('navigate',{sequence:this.sequence,id:entry.id});
    },
    prepareNavigation(sequence) {
      if(sequence!==this.sequence || !this.$refs.dialog.open || this.pageDenied())return false;
      // Release the modal before the editor asks whether to leave its draft.
      this.close();
      return true;
    },
    inputKey(event) {
      if(event.isComposing || this.composing || event.keyCode===229)return;
      // Chromium otherwise consumes the first Escape to clear type=search.
      // Keep the advertised dialog close action; IME cancellation stays native.
      if(event.key==='Escape'){event.preventDefault();event.stopPropagation();this.close();return;}
      if(event.key==='ArrowDown' && this.matches.length){event.preventDefault();this.resultNodes()[0]?.focus();}
      if(event.key==='Enter'){
        event.preventDefault();
        if(this.matches.length)this.follow(event,this.matches[0]);
      }
    },
    resultNodes() { return [...this.$refs.results.querySelectorAll('[data-testid="feature-search-result"]')]; },
    resultKey(event,index) {
      if(event.isComposing || this.composing || event.keyCode===229){if(event.key==='Enter')event.preventDefault();return;}
      const nodes=this.resultNodes();
      if(event.key==='ArrowDown'){event.preventDefault();nodes[Math.min(index+1,nodes.length-1)]?.focus();}
      if(event.key==='ArrowUp'){event.preventDefault();index===0?this.$refs.input.focus():nodes[index-1]?.focus();}
      if(event.key==='Home'){event.preventDefault();nodes[0]?.focus();}
      if(event.key==='End'){event.preventDefault();nodes[nodes.length-1]?.focus();}
    },
  },
  template:`
    <div class="trial-feature-search">
      <button ref="trigger" type="button" class="trial-search-trigger" data-testid="feature-search-open"
              aria-haspopup="dialog" :aria-label="labels.open" :title="labels.open" @click="open">
        <i class="q-icon material-icons" aria-hidden="true">search</i><span>{{labels.open}}</span>
      </button>
      <dialog ref="dialog" class="trial-search-dialog" data-testid="feature-search-dialog"
              :aria-label="labels.open" @close="restoreFocus" @click="e=>{if(e.target===e.currentTarget)close()}">
        <header><h2>{{labels.open}}</h2><button type="button" :aria-label="labels.close" @click="close">
          <i class="q-icon material-icons" aria-hidden="true">close</i></button></header>
        <label for="feature-search-input">{{labels.results}}</label>
        <input ref="input" id="feature-search-input" type="search" v-model="query" autocomplete="off" maxlength="160"
               data-testid="feature-search-input" :placeholder="labels.placeholder" :aria-label="labels.open"
               aria-describedby="feature-search-hint" @keydown="inputKey"
               @compositionstart="composing=true" @compositionend="composing=false">
        <p class="trial-search-hint" id="feature-search-hint">{{labels.hint}} <span class="trial-search-keys">{{labels.keyboardHint}}</span></p>
        <p role="status" aria-live="polite" aria-atomic="true" class="trial-search-hint">{{announcedStatus}}</p>
        <button v-if="!available && !scopeChanged" type="button" class="trial-search-trigger"
                :disabled="loading" @click="retry">{{labels.retry}}</button>
        <section v-if="personal && !query.trim()" class="trial-search-favorites" :aria-label="labels.favorites">
          <h3>{{labels.favorites}} ({{favoriteIds.length}}/4)</h3>
          <p class="trial-search-hint">{{labels.pinHint}}</p>
          <button v-for="entry in favorites" :key="entry.id" type="button" @click="e=>follow(e,entry)">{{entry.label}}</button>
        </section>
        <p v-if="storeFailed" role="status" class="trial-search-hint">{{labels.storeUnavailable}}</p>
        <ul ref="results" class="trial-search-results" data-testid="feature-search-results" :aria-label="labels.results">
          <li v-for="(entry,index) in matches" :key="entry.destination">
            <button type="button" class="trial-result-open" data-sy-guarded-navigation data-trial-primary
               data-testid="feature-search-result" :data-feature-destination="entry.destination"
               @click="e=>follow(e,entry)" @keydown="e=>resultKey(e,index)">
              <span>{{entry.label}}</span><span aria-hidden="true">↗</span>
            </button>
            <button v-if="personal" type="button" class="trial-result-pin"
                    :aria-label="(favoriteIds.includes(entry.id)?labels.unpin:labels.pin)+' · '+entry.label"
                    :title="favoriteIds.includes(entry.id)?labels.unpin:labels.pin"
                    :aria-pressed="favoriteIds.includes(entry.id)"
                    :aria-disabled="loading || saving || (!favoriteIds.includes(entry.id) && favoriteIds.length>=4)"
                    @click="(favoriteIds.includes(entry.id) || favoriteIds.length<4) && toggleFavorite(entry)">
              <i class="q-icon material-icons" aria-hidden="true">{{favoriteIds.includes(entry.id)?'star':'star_border'}}</i>
            </button>
          </li>
        </ul>
      </dialog>
    </div>`,
};
