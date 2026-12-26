// The browser owns navigation and focus. Only server-acknowledged proposals
// change roster data; neither component props nor events assert a database save.
function filterCandidates(people, query, reasons) {
  const term = query.trim().toLowerCase();
  if (!term) return people;
  return people.filter(person => (person.name + " " + person.detail).toLowerCase().includes(term)
    || (reasons && person.reasons.some(key => reasons[key].toLowerCase().includes(term))));
}

export default {
  props: {model: Object, labels: Object, readerToday: String, eligibilityLinks: {type: Array, default: () => []}},
  emits: ["workspace-action"],
  data() {
    return {compact: window.innerWidth < 1100, view: "auto", day: this.model.days.find(day => day.id === (this.model.initialDay || this.readerToday))?.id || this.model.days[0]?.id,
      selected: null, sequence: 0, candidateSequence: 0, activeAction: null,
      people: [], excluded: [], ruleDetails: null, showRanking: false, showExcluded: false, candidateLimit: 20, excludedLimit: 20,
      loading: false, candidateStale: false, error: "", query: "", eligibilityReview: false, moving: null, dragging: null, dropTarget: null,
      moveFeedback: "", moveSequence: null, dragPointer: null, returnId: null,
      rangeStart: null, rangeEnd: null, rangePicking: false, focusedSeat: null, lastSeat: null, copied: null, pasteTarget: null,
      batch: null, rangeRequest: null, rangeMessage: "", rangeReturn: null,
      hiddenDates: [], hiddenPosts: [], compactRows: false};
  },
  computed: {
    daily() {return this.view === "day" || (this.view === "auto" && this.compact);},
    cellMap() {return Object.fromEntries(this.model.cells.map(cell => [cell.day + ":" + cell.row, cell]));},
    daySummaries() {
      return Object.fromEntries(this.model.days.map(day => {
        const cells = this.model.cells.filter(cell => cell.day === day.id && cell.state !== 'not_applicable');
        const pending = cells.filter(cell => cell.pending).length;
        const parts = pending ? [`${pending} ${this.labels.pending}`] : [];
        if (cells.length && cells.every(cell => cell.state === "day_closed")) parts.push(this.labels.day_closed);
        else for (const state of ["vacant", "unavailable"]) {
          const count = cells.filter(cell => cell.state === state).length;
          if (count) parts.push(`${count} ${this.labels[state]}`);
        }
        return [day.id, parts.join(" · ")];
      }));
    },
    activeCell() {return this.model.cells.find(cell => cell.id === this.selected);},
    activeDay() {return this.model.days.find(day => day.id === this.activeCell?.day);},
    moveSource() {return this.model.cells.find(cell => cell.id === this.moving);},
    activeRow() {const row = this.model.rows.find(row => row.id === this.activeCell?.row);
      return row && {...row, ...this.activeCell?.context};},
    canLoadCandidates() {
      return this.model.editable && this.interactive(this.activeCell) && this.activeCell.state !== "unavailable";
    },
    searchTerm() {return this.query.trim().toLowerCase();},
    matchingPeople() {return filterCandidates(this.people, this.query);},
    shownPeople() {return this.matchingPeople.slice(0, this.candidateLimit);},
    matchingExcluded() {return filterCandidates(this.excluded, this.query, this.labels.reasons);},
    onlyExcluded() {return !!this.searchTerm && !this.matchingPeople.length && this.matchingExcluded.length > 0;},
    shownExcluded() {return this.matchingExcluded.slice(0, this.excludedLimit);},
    disabled() {return this.model.busy || this.activeAction !== null;},
    posts() {
      return this.model.viewFilters ? [...new Map(this.model.rows.map(row => [row.business, row.businessTitle]))] : [];
    },
    visibleDays() {return this.model.days.filter(day => !this.hiddenDates.includes(day.id));},
    visibleRows() {return this.model.rows.filter(row => !this.hiddenPosts.includes(row.business));},
    dailyRows() {return this.visibleRows.filter(row => this.cell(this.day, row.id)?.state !== 'not_applicable')
      .map(row => ({...row, ...this.cell(this.day, row.id)?.context}));},
    visiblePostCount() {return new Set(this.visibleRows.map(row => row.business)).size;},
    filtersActive() {return this.visibleDays.length !== this.model.days.length || this.visibleRows.length !== this.model.rows.length;},
    fullVacancies() {return this.model.cells.filter(cell => cell.state === "vacant").length;},
    viewEditable() {return this.model.rangeEdit === true && !this.disabled && !this.selected && !this.moving && !this.batch;},
    rangeEnabled() {return this.viewEditable && !this.filtersActive;},
    tabSeat() {
      const last = this.model.cells.find(cell => cell.id === this.focusedSeat && (!this.daily || cell.day === this.day));
      if (last && last.state !== 'not_applicable' && this.visibleDays.some(day => day.id === last.day) && this.visibleRows.some(row => row.id === last.row)) return last.id;
      for (const day of (this.daily ? [{id:this.day}] : this.visibleDays)) {
        for (const row of this.visibleRows) {
          const cell = this.cell(day.id, row.id);
          if (cell && cell.state !== 'not_applicable') return cell.id;
        }
      }
      return null;
    },
    rangeSeats() {
      const first = this.position(this.rangeStart);
      const last = this.position(this.rangeEnd);
      if (!first || !last) return new Set();
      const seats = new Set();
      for (let row = Math.min(first.row, last.row); row <= Math.max(first.row, last.row); row++) {
        for (let day = Math.min(first.day, last.day); day <= Math.max(first.day, last.day); day++) {
          const cell = this.cell(this.visibleDays[day].id, this.visibleRows[row].id);
          if (cell && cell.state !== 'not_applicable') seats.add(cell.id);
        }
      }
      return seats;
    },
  },
  watch: {
    daily(value) {if (value && this.readerSize) this.$nextTick(() => this.revealReaderDay());},
    query() {this.candidateLimit = 20; this.excludedLimit = 20; this.showExcluded = this.onlyExcluded;},
    "model.days"(days) {
      this.hiddenDates = this.hiddenDates.filter(id => days.some(day => day.id === id));
      if (this.hiddenDates.length === days.length) this.hiddenDates = [];
      this.keepVisibleDay();
    },
    "model.rows"(rows) {
      this.hiddenPosts = this.hiddenPosts.filter(id => rows.some(row => row.business === id));
      if (rows.every(row => this.hiddenPosts.includes(row.business))) this.hiddenPosts = [];
    },
    "model.generation"() {
      this.cancelSwap(false);
      if (this.selected) this.closePanel();
      this.invalidateRange();
    },
    "model.version"() {this.cancelSwap(false); this.invalidateRange();},
    "model.rangeEdit"(value) {if (!value) this.invalidateRange();},
    "model.busy"(value) {
      if (value) {this.cancelSwap(false); if (this.selected) this.closePanel(); this.invalidateRange();}
    },
  },
  mounted() {
    if (this.readerToday || this.model.initialDay) {
      // A reader panel can mount while another roster is visible.
      this.readerSize = new ResizeObserver(() => this.revealReaderDay());
      this.readerSize.observe(this.$el);
    }
    this.media = matchMedia("(max-width:1099px)");
    this.resize = () => {
      this.compact = this.media.matches;
      if (this.selected) this.$nextTick(() => this.showPanel());
    };
    this.media.addEventListener("change", this.resize);
    this.resumeEligibility = () => {
      if (this.eligibilityReview) this.retry();
    };
    window.addEventListener("focus", this.resumeEligibility);
  },
  beforeUnmount() {this.readerSize?.disconnect(); this.media?.removeEventListener("change", this.resize); window.removeEventListener("focus", this.resumeEligibility);
    this.$refs.panel?.close(); this.$refs.batchDialog?.close();},
  methods: {
    cell(day, row) {return this.cellMap[day + ":" + row];},
    revealReaderDay() {
      const bar = this.$refs.datebar;
      const selected = bar?.querySelector('[aria-pressed="true"]');
      if (!selected || bar.scrollWidth <= bar.clientWidth) return;
      // Move only the strip of dates. A long roster must not pull the whole page down.
      const date = selected.getBoundingClientRect(), bounds = bar.getBoundingClientRect();
      if (date.left < bounds.left || date.right > bounds.right)
        bar.scrollLeft += date.left - bounds.left - (bounds.width - date.width) / 2;
    },
    keepVisibleDay() {
      if (!this.visibleDays.some(day => day.id === this.day)) this.day = this.visibleDays[0]?.id;
    },
    setVisibility(axis, id, visible) {
      if (this.disabled || this.batch || !this.model.viewFilters) return;
      const days = axis === "days";
      const key = days ? "hiddenDates" : "hiddenPosts";
      const available = days ? this.visibleDays.length : this.visiblePostCount;
      if (!visible && available <= 1) return;
      this[key] = visible ? this[key].filter(value => value !== id) : [...this[key], id];
      this.filtersChanged();
    },
    restoreView() {
      this.hiddenDates = [];
      this.hiddenPosts = [];
      this.filtersChanged();
    },
    filtersChanged() {
      this.invalidateRange();
      this.cancelSwap(false);
      if (this.selected) this.closePanel(false);
      this.keepVisibleDay();
    },
    position(id) {
      const cell = this.model.cells.find(cell => cell.id === id);
      if (!cell) return null;
      const day = this.visibleDays.findIndex(day => day.id === cell.day);
      const row = this.visibleRows.findIndex(row => row.id === cell.row);
      return day >= 0 && row >= 0 ? {day, row} : null;
    },
    clearRange() {
      this.rangeStart = null; this.rangeEnd = null; this.rangePicking = false;
      this.copied = null; this.pasteTarget = null; this.rangeMessage = ""; this.error = "";
    },
    invalidateRange() {
      this.clearRange();
      if (this.batch && !this.rangeRequest) {
        this.closeBatch();
        this.rangeMessage = this.labels.batchStale;
      }
    },
    rangeLabel(cell) {
      if (this.pasteTarget === cell.id) return this.labels.batchDestinationSeat;
      return this.rangeStart === cell.id ? this.labels.rangeAnchor : "";
    },
    beginSelection() {
      if (!this.rangeEnabled) return;
      this.clearRange();
      this.rangePicking = true;
      if (this.tabSeat) this.focusCell(this.tabSeat, true);
    },
    chooseCell(event, cell) {
      if (!cell || cell.state === 'not_applicable') return;
      if (this.rangeEnabled && event.detail !== 0 && (this.rangePicking || this.copied || event.shiftKey)) {
        if (this.copied) {
          this.pasteTarget = cell.id;
          this.rangeMessage = this.accessible(cell);
        } else if (this.rangePicking && !this.rangeStart) {
          this.rangeStart = cell.id; this.rangeEnd = cell.id;
        } else {
          this.rangeStart ||= this.position(this.lastSeat) ? this.lastSeat : cell.id;
          this.rangeEnd = cell.id; this.rangePicking = false;
        }
        this.lastSeat = cell.id;
        return;
      }
      this.lastSeat = cell.id;
      this.select(cell);
    },
    copyRange() {
      if (!this.rangeEnabled || !this.rangeEnd) return;
      this.copied = {key: this.rangeStart, end: this.rangeEnd};
      this.rangePicking = false; this.pasteTarget = null;
      this.rangeMessage = this.labels.batchCopied;
      const end = this.model.cells.find(cell => cell.id === this.rangeEnd);
      const visible = end && this.daily ? this.cell(this.day, end.row) : end;
      if (visible) this.focusCell(visible.id, true);
    },
    requestBatch(operation, event) {
      if (!this.rangeEnabled) return;
      const bounds = operation === "paste" ? this.copied : {key: this.rangeStart, end: this.rangeEnd};
      if (!bounds?.key || !bounds.end || (operation === "paste" && !this.pasteTarget)) return;
      this.rangeReturn = event.currentTarget;
      this.error = "";
      this.rangeRequest = this.activeAction = this.emitAction("batch-preview",
        {operation, ...bounds, target: operation === "paste" ? this.pasteTarget : null});
    },
    receiveBatch(sequence, version, generation, token, differences, skipped) {
      if (sequence !== this.rangeRequest || sequence !== this.activeAction) return;
      this.rangeRequest = null; this.activeAction = null;
      if (!this.model.rangeEdit || this.model.busy || version !== this.model.version || generation !== this.model.generation) {
        this.rangeMessage = this.labels.batchStale;
        return;
      }
      this.batch = {token, differences, skipped, key: this.pasteTarget || this.rangeStart};
      this.$nextTick(() => {
        if (!this.batch) return;
        this.$refs.batchDialog.showModal();
        this.$refs.batchCancel.focus({preventScroll: true});
      });
    },
    closeBatch(restoreFocus = true) {
      const key = this.batch?.key;
      this.$refs.batchDialog?.close();
      this.batch = null;
      if (restoreFocus) this.$nextTick(() => {
        if (this.rangeReturn?.isConnected && !this.rangeReturn.disabled) this.rangeReturn.focus({preventScroll: true});
        else if (key) this.focusCell(key, true);
      });
    },
    applyBatch() {
      if (!this.batch || this.disabled || !this.model.rangeEdit) return;
      this.rangeRequest = this.activeAction = this.emitAction("batch-confirm", {key: this.batch.key, token: this.batch.token});
      this.$nextTick(() => this.$refs.batchStatus?.focus({preventScroll: true}));
    },
    cancelBatch(event) {
      event?.stopPropagation();
      if (!this.disabled) this.closeBatch();
    },
    escape(event) {
      if (event.isComposing || event.keyCode === 229 || this.batch || event.defaultPrevented
          || event.target.closest("input,textarea,select,[contenteditable]:not([contenteditable=false])")) return;
      if (this.selected) this.closePanel();
      else if (this.moving) this.cancelSwap();
      else if (!this.disabled && (this.rangeStart || this.rangePicking || this.copied)) this.clearRange();
      else return;
      event.preventDefault(); event.stopPropagation();
    },
    text(cell) {
      if (cell?.manualAssignment) return this.labels.manualAssignment;
      if (cell?.fixedAssignment) return this.labels.fixedAssignment;
      if (cell?.rotationAssignment) return this.labels.rotationAssignment;
      return cell?.state === 'not_applicable' ? '' : cell?.name || this.labels[cell?.state] || "";
    },
    rosterText(cell) {return !this.model.editable && cell?.state === "day_closed" ? "" : this.text(cell);},
    seatStatus(cell) {
      if (!cell || cell.state === 'not_applicable') return '';
      if (cell.locked) return this.model.editable ? this.labels.lockHint : (this.labels.publishedLockHint || this.labels.locked);
      if (cell.started) return this.labels.dutyStarted;
      const opening = this.model.openSeatActions?.[cell.id];
      if (opening) return opening === "reopen" ? this.labels.openPublishedSeat : this.labels.fillPublishedSeat;
      if (this.model.dragSwap && cell.state === "business_closed") return this.labels.publishedClosedHint || "";
      return "";
    },
    accessible(cell) {
      if (!cell || cell.state === 'not_applicable') return '';
      const row = {...this.model.rows.find(row => row.id === cell.row), ...cell.context};
      return [cell.day, row.displayLabel || row.title, "Seat " + row.seat, cell.context ? row.time : '', this.text(cell), cell.occupancyException ? this.labels.occupancyException : "", cell.assignmentException ? this.labels.assignmentException : "", this.seatStatus(cell), cell.pending ? this.labels.pending : "", this.moveLabel(cell), this.rangeLabel(cell)].filter(Boolean).join(" · ");
    },
    contextText(cell) {
      const row = this.model.rows.find(row => row.id === cell.row);
      return row?.variableContext && cell.context && cell.state !== 'not_applicable'
        ? [cell.context.displayLabel || cell.context.title, cell.context.time].filter(Boolean).join(' · ') : '';
    },
    interactive(cell) {
      if (!cell || this.model.readOnly) return false;
      if (cell.state === 'not_applicable') return false;
      if (this.model.openSeatActions?.[cell.id]) return true;
      if (this.model.registration) return cell.state === 'assigned' && !cell.locked && !cell.started;
      return !this.model.openSeatOnly && ["assigned", "vacant", "unavailable"].includes(cell.state);
    },
    seatDisabled(cell) {
      if (this.model.readOnly) return null;
      if (!cell || cell.state === 'not_applicable') return true;
      if (this.disabled) return true;
      if (this.rangeEnabled && (this.rangePicking || this.copied)) return false;
      return !this.interactive(cell) || (Boolean(this.moving) && this.moving !== cell.id && !this.moveTarget(cell));
    },
    emitAction(action, extra = {}) {
      if (this.model.readOnly) return null;
      const sequence = ++this.sequence;
      this.$emit("workspace-action", {action, sequence, generation: this.model.generation,
        version: this.model.version, key: this.selected, ...extra});
      return sequence;
    },
    focusCell(id, reveal = false) {
      if (this.model.cells.find(cell => cell.id === id)?.state === 'not_applicable') return;
      this.$nextTick(() => {
        const target = [...this.$el.querySelectorAll("[data-seat]")].find(node => node.dataset.seat === id);
        target?.focus({preventScroll: true});
      if (reveal) target?.scrollIntoView({block:'nearest',behavior:'instant'});
      });
    },
    locateVacancy(id, version, generation) {
      this.locateSeat(id, version, generation, true);
    },
    locateSeat(id, version, generation, vacantOnly = false) {
      const cell = this.model.cells.find(item => item.id === id);
      if (!this.model.editable || !this.interactive(cell) || this.disabled || (vacantOnly && cell.state !== "vacant")
          || this.model.version !== version || this.model.generation !== generation) return;
      this.cancelSwap(false);
      this.moveFeedback = "";
      if (!this.position(id)) this.restoreView();
      this.day = cell.day;
      this.focusCell(id, true);
      this.select(cell);
    },
    chooseDay(day) {if (this.selected) this.closePanel(); this.day = day;},
    chooseView(view) {if (this.selected) this.closePanel(); this.view = view;},
    swapHandle(cell) {
      return this.model.dragSwap === true && !this.model.readOnly && !this.model.editable
        && cell?.state === 'assigned' && cell.person && !cell.locked && !cell.started;
    },
    moveTarget(cell) {
      const source = this.moveSource;
      if (this.disabled || !source?.person || !this.interactive(cell) || cell.id === source.id) return false;
      if (this.model.dragSwap) return this.swapHandle(source) && this.swapHandle(cell) && source.person !== cell.person;
      return this.model.editable && !source.locked && !cell.locked && ['assigned', 'vacant'].includes(cell.state);
    },
    moveLabel(cell) {
      if (this.moving === cell.id) return this.labels.moveSource;
      if (this.moveTarget(cell)) return this.dropTarget === cell.id ? this.labels.dropHere : this.labels.moveTarget;
      return '';
    },
    startSwap(cell) {
      if (this.disabled || !this.swapHandle(cell)) return;
      if (this.moving === cell.id) {this.cancelSwap(); return;}
      this.error = ''; this.moveFeedback = ''; this.moving = cell.id; this.returnId = cell.id;
      this.focusCell(cell.id);
    },
    cancelSwap(restoreFocus = true) {
      const source = this.moving;
      if (!source) return;
      this.moving = null; this.dragging = null; this.dropTarget = null;
      this.error = ''; this.moveFeedback = this.labels.moveCancelled;
      if (restoreFocus) {
        const cell = this.model.cells.find(cell => cell.id === source);
        if (this.daily && cell) this.day = cell.day;
        this.focusCell(source);
      }
    },
    dragStart(event, cell) {
      if (this.dragPointer === 'touch' || this.disabled || !this.swapHandle(cell)) {event.preventDefault(); return;}
      this.moving = cell.id; this.dragging = cell.id; this.dropTarget = null;
      this.error = ''; this.moveFeedback = ''; this.returnId = cell.id;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', cell.id);
    },
    dragOver(event, cell) {
      if (!this.dragging || this.dragging !== this.moving || !this.moveTarget(cell)) return;
      event.preventDefault(); event.dataTransfer.dropEffect = 'move'; this.dropTarget = cell.id;
    },
    dragLeave(event, cell) {
      if (!event.currentTarget.contains(event.relatedTarget) && this.dropTarget === cell.id) this.dropTarget = null;
    },
    dropSwap(event, cell) {
      if (!this.dragging || this.dragging !== this.moving || !this.moveTarget(cell)) return;
      event.preventDefault(); this.dragging = null; this.select(cell);
    },
    dragEnd() {if (this.dragging) this.cancelSwap(false);},
    select(cell) {
      if (!this.interactive(cell) || this.disabled || this.batch) return;
      if (this.moving) {
        if (cell.id === this.moving) {this.cancelSwap(); return;}
        if (!this.moveTarget(cell)) {
          this.error = this.model.dragSwap ? this.labels.swapUnavailable : this.labels.moveUnavailable;
          return;
        }
        this.moveSequence = this.activeAction = this.emitAction("transfer", {key: this.moving, target: cell.id});
        this.error = ''; this.moveFeedback = this.labels.busy;
        this.moving = null; this.dragging = null; this.dropTarget = null;
        return;
      }
      this.moveFeedback = "";
      this.returnId = cell.id; this.selected = cell.id; this.candidateStale = false; this.error = ""; this.query = ""; this.people = [];
      this.eligibilityReview = false;
      if (this.model.openSeatActions?.[cell.id]) {
        this.emitAction("open-seat");
        this.selected = null;
        return;
      }
      if (!this.model.editable && ["assigned", "vacant"].includes(cell.state)) {
        this.activeAction = this.emitAction("adjust");
        this.selected = null;
        return;
      }
      this.excluded = []; this.ruleDetails = null; this.showRanking = false; this.showExcluded = false;
      this.candidateLimit = 20; this.excludedLimit = 20;
      this.loading = false;
      this.retry();
      this.$nextTick(() => this.showPanel());
    },
    showPanel() {
      const panel = this.$refs.panel;
      if (!panel || !this.selected) return;
      if (panel.open) panel.close();
      if (this.compact) panel.showModal(); else panel.show();
      // Focus the close button, not a search field that would summon a phone keyboard.
      this.$refs.close?.focus({preventScroll: true});
    },
    closePanel(restoreFocus = true) {
      const returning = this.returnId;
      this.$refs.panel?.close(); this.selected = null; this.loading = false; this.candidateStale = false;
      this.eligibilityReview = false;
      this.candidateSequence = ++this.sequence;
      if (restoreFocus && returning) this.focusCell(returning);
    },
    retry() {
      if (!this.canLoadCandidates || this.disabled || this.loading) return;
      this.eligibilityReview = false;
      this.error = "";
      this.people = []; this.excluded = []; this.ruleDetails = null;
      this.loading = true;
      this.candidateSequence = this.emitAction("candidates");
    },
    receiveCandidates(sequence, generation, key, people, error, excluded = [], rules = null, stale = false) {
      if (sequence !== this.candidateSequence || generation !== this.model.generation || key !== this.selected) return;
      this.candidateStale = stale;
      this.people = people; this.excluded = excluded; this.ruleDetails = rules; this.error = error; this.loading = false;
      this.showExcluded = this.onlyExcluded;
    },
    stage(person) {if (!this.disabled) this.activeAction = this.emitAction("stage", {person});},
    toggleLock() {if (!this.disabled) this.activeAction = this.emitAction("lock", {locked: !this.activeCell.locked});},
    transfer() {
      if (this.disabled || !this.activeCell?.person || this.activeCell.locked) return;
      const key = this.selected; this.closePanel(); this.moving = key; this.error = ""; this.moveFeedback = "";
    },
    external(action) {
      if (this.disabled) return;
      this.emitAction(action); this.closePanel();
    },
    settle(sequence, error) {
      if (sequence !== this.activeAction) return;
      this.activeAction = null; this.error = error;
      if (sequence === this.rangeRequest) {
        this.rangeRequest = null;
        if (this.batch) {
          const key = this.batch.key;
          this.closeBatch(false);
          this.focusCell(key, true);
          if (!error) this.rangeMessage = this.labels.batchApplied;
        }
        return;
      }
      if (sequence === this.moveSequence) {
        this.moveSequence = null; this.moveFeedback = '';
      } else if (!error) this.closePanel();
    },
    keyMove(event) {
      const id = event.target.dataset.seat;
      if (!id || this.model.readOnly || !this.model.editable || this.disabled || this.selected || this.batch
          || event.isComposing || event.keyCode === 229 || event.altKey || event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey) {
        const key = event.key.toLowerCase();
        const action = key === "z" ? (event.shiftKey ? "redo" : "undo") : key === "y" && !event.shiftKey ? "redo" : null;
        if (!this.viewEditable || !action) return;
        event.preventDefault();
        event.stopPropagation();
        if (event.repeat || !(action === "undo" ? this.model.canUndo : this.model.canRedo)) return;
        this.rangeRequest = this.activeAction = this.emitAction(action, {key: id});
        return;
      }
      // Preserve the native button's Enter activation. Space can mark a seat in range mode.
      if (event.key === " " && this.rangeEnabled && (this.rangePicking || this.copied)) {
        event.preventDefault();
        this.chooseCell({detail: 1, shiftKey: false}, this.model.cells.find(cell => cell.id === id));
        return;
      }
      const moves = {ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1]};
      if (!(event.key in moves)) return;
      const position = this.position(id);
      if (!position) return;
      const [dx, dy] = moves[event.key];
      if (this.daily && dx) return;
      event.preventDefault();
      event.stopPropagation();
      let x = position.day + dx, y = position.row + dy, next = null;
      while (this.visibleDays[x] && this.visibleRows[y]) {
        const candidate = this.cell(this.visibleDays[x].id, this.visibleRows[y].id);
        if (candidate && candidate.state !== 'not_applicable') {next = candidate; break;}
        x += dx; y += dy;
      }
      if (!next) return;
      if (event.shiftKey && this.rangeEnabled && !this.copied) {
        this.rangeStart ||= id;
        this.rangeEnd = next.id;
        this.rangePicking = false;
      }
      this.lastSeat = next.id;
      this.focusCell(next.id, true);
    },
  },
  template: `
    <section class="weave-workspace" :class="{'weave-compact-rows':compactRows}" data-testid="roster-workspace" :aria-busy="model.busy" @keydown.esc="escape">
      <div :class="model.viewFilters || model.rangeEdit ? 'weave-edit-tools' : 'weave-viewbar'">
        <div class="weave-view-switch" :aria-label="labels.week">
          <button type="button" :aria-pressed="daily" @click="chooseView('day')" data-testid="workspace-day-view">{{labels.day}}</button>
          <button type="button" :aria-pressed="!daily" @click="chooseView('week')" data-testid="workspace-week-view">{{labels.week}}</button>
        </div>
        <span v-if="model.showVersion !== false" class="weave-version">v{{model.version}}</span>
        <details v-if="model.viewFilters" class="weave-view-filters">
          <summary>{{labels.viewFilters}}</summary>
          <p class="weave-note">{{labels.filterNote}}</p>
          <label><input type="checkbox" v-model="compactRows"> {{labels.compactRows}}</label>
          <fieldset :disabled="disabled || Boolean(batch)">
            <legend>{{labels.displayDates}}</legend>
            <div class="weave-filter-choices">
              <label v-for="value in model.days" :key="value.id">
                <input type="checkbox" :checked="!hiddenDates.includes(value.id)"
                  :disabled="!hiddenDates.includes(value.id) && visibleDays.length === 1"
                  @change="setVisibility('days', value.id, $event.target.checked)">
                {{value.name}} {{value.label}}
              </label>
            </div>
          </fieldset>
          <fieldset :disabled="disabled || Boolean(batch)">
            <legend>{{labels.displayPosts}}</legend>
            <div class="weave-filter-choices">
              <label v-for="[id, title] in posts" :key="id">
                <input type="checkbox" :checked="!hiddenPosts.includes(id)"
                  :disabled="!hiddenPosts.includes(id) && visiblePostCount === 1"
                  @change="setVisibility('posts', id, $event.target.checked)">
                {{title}}
              </label>
            </div>
          </fieldset>
          <button type="button" :disabled="disabled || Boolean(batch) || !filtersActive" @click="restoreView">{{labels.resetFilters}}</button>
        </details>
        <p v-if="model.viewFilters" class="weave-note" role="status" aria-atomic="true">
          {{labels.displayDates}} {{visibleDays.length}}/{{model.days.length}} ·
          {{labels.displayPosts}} {{visiblePostCount}}/{{posts.length}} · {{labels.allVacancies}} {{fullVacancies}}
        </p>
        <p v-if="model.rangeEdit && filtersActive" class="weave-note">{{labels.rangeUnfilter}}</p>
        <div v-if="model.rangeEdit && !filtersActive" class="weave-range-tools">
          <p v-if="rangePicking" class="weave-note">{{labels.rangeTip}}</p>
          <div class="weave-range-actions" role="group" :aria-label="labels.rangeSelect">
            <button type="button" :disabled="!rangeEnabled" :aria-pressed="rangePicking" @click="beginSelection">{{labels.rangeSelect}}</button>
            <button v-if="rangePicking || rangeStart || copied" type="button" :disabled="disabled" @click="clearRange">{{labels.rangeCancel}}</button>
            <template v-if="rangeEnd && !copied && !rangePicking">
              <button type="button" :disabled="!rangeEnabled" @click="requestBatch('clear', $event)">{{labels.batchClear}}</button>
              <button type="button" :disabled="!rangeEnabled" @click="requestBatch('lock', $event)">{{labels.batchLock}}</button>
              <button type="button" :disabled="!rangeEnabled" @click="requestBatch('unlock', $event)">{{labels.batchUnlock}}</button>
              <button type="button" :disabled="!rangeEnabled" @click="copyRange">{{labels.batchCopy}}</button>
            </template>
            <button v-if="copied" type="button" :disabled="!rangeEnabled || !pasteTarget" @click="requestBatch('paste', $event)">{{labels.batchPaste}}</button>
          </div>
          <p class="weave-note" role="status" aria-atomic="true"><template v-if="rangePicking">{{rangeStart ? labels.rangeEnd : labels.rangeStart}}</template>
            <template v-else-if="rangeMessage">{{rangeMessage}}</template>
            <template v-else-if="rangeSeats.size">{{labels.rangeSelected}} · {{rangeSeats.size}}</template>
          </p>
        </div>
      </div>
      <div v-if="daily" ref="datebar" class="weave-datebar" :aria-label="labels.day">
        <button v-for="value in visibleDays" :key="value.id" type="button" :aria-pressed="day === value.id"
          :aria-current="value.id === readerToday ? 'date' : null"
          :aria-label="[value.name, value.label, daySummaries[value.id]].filter(Boolean).join(' ')"
          :data-testid="'workspace-day-' + value.id" @click="chooseDay(value.id)">
          <span>{{compact ? value.name.slice(0, 3) : value.name}}</span><strong>{{value.label}}</strong><small v-if="daySummaries[value.id]">{{daySummaries[value.id]}}</small>
        </button>
      </div>
      <p v-if="model.sharedServiceTime" class="weave-service-time">{{labels.serviceTime}} {{model.sharedServiceTime}}</p>
      <div :class="{'weave-move-hint':moving || moveFeedback}" data-testid="workspace-swap-hint">
        <p role="status" aria-atomic="true"><template v-if="moveSource">
          <strong>{{accessible(moveSource)}}</strong><br>{{model.dragSwap ? labels.swapHint : labels.moveHint}}
        </template>{{moveFeedback}}</p>
        <button v-if="moving && !dragging" type="button" @click="cancelSwap()">{{model.dragSwap ? labels.cancelSwap : labels.cancelMove}}</button>
      </div>
      <p v-if="error && !selected" class="weave-error" role="alert">{{error}}</p>
      <div class="weave-body" :class="{'weave-with-panel': selected && !compact}">
        <div ref="board" class="weave-board" @keydown="keyMove">
          <div v-if="daily" class="weave-day-list" data-testid="workspace-daily">
            <div v-for="row in dailyRows" :key="row.id" class="weave-day-row">
              <div class="weave-post"><strong v-if="row.displayLabel">{{row.displayLabel}}</strong><strong v-else>{{row.room || row.title}}<span v-if="row.seat > 1"> · {{row.seat}}</span></strong>
                <span v-if="!row.displayLabel">{{row.title}}</span><small v-if="!model.sharedServiceTime">{{row.time}}</small></div>
              <div class="weave-seat" :class="{'weave-swap-cell':swapHandle(cell(day,row.id)),'is-move-target':moveTarget(cell(day,row.id))}">
              <component :is="model.readOnly || cell(day,row.id).state === 'not_applicable' ? 'div' : 'button'" :type="model.readOnly || cell(day,row.id).state === 'not_applicable' ? null : 'button'" :role="model.readOnly && cell(day,row.id).state !== 'not_applicable' ? 'group' : null" class="weave-cell" :class="[cell(day,row.id).state, {'is-pending':cell(day,row.id).pending,'is-selected':selected === cell(day,row.id).id,'is-moving':moving === cell(day,row.id).id,'is-range-seat':rangeSeats.has(cell(day,row.id).id),'is-range-anchor':rangeStart === cell(day,row.id).id,'is-paste-target':pasteTarget === cell(day,row.id).id}]"
                :data-seat="cell(day,row.id).id" :data-testid="'workspace-cell-' + cell(day,row.id).id"
                :title="seatStatus(cell(day,row.id)) || null"
                :aria-label="accessible(cell(day,row.id))" :aria-disabled="seatDisabled(cell(day,row.id))"
                :aria-pressed="model.rangeEdit && (rangePicking || rangeStart) ? rangeSeats.has(cell(day,row.id).id) : null"
                 :tabindex="cell(day,row.id).state === 'not_applicable' ? null : model.rangeEdit ? (tabSeat === cell(day,row.id).id ? 0 : -1) : null"
                @focus="focusedSeat = cell(day,row.id).id" @pointerdown.shift="lastSeat = focusedSeat || lastSeat"
                @click="chooseCell($event, cell(day,row.id))">
                <span>{{rosterText(cell(day,row.id))}}</span><small v-if="rangeLabel(cell(day,row.id))">{{rangeLabel(cell(day,row.id))}}</small><small v-if="moveLabel(cell(day,row.id))" class="weave-move-label">{{moveLabel(cell(day,row.id))}}</small><small v-if="cell(day,row.id).occupancyException">{{labels.occupancyException}}</small><small v-if="cell(day,row.id).assignmentException">{{labels.assignmentException}}</small><small v-if="cell(day,row.id).pending">{{labels.pending}}</small>
                <i v-if="cell(day,row.id).locked" class="material-icons" aria-hidden="true">lock</i>
                <i v-if="!cell(day,row.id).locked && interactive(cell(day,row.id)) && !swapHandle(cell(day,row.id))" class="material-icons" aria-hidden="true">chevron_right</i>
              </component>
              <button v-if="swapHandle(cell(day,row.id))" type="button" class="weave-drag-handle weave-swap-click"
                :disabled="disabled" :aria-pressed="moving === cell(day,row.id).id"
                :aria-label="labels.swapSelect + ' · ' + accessible(cell(day,row.id))"
                :title="labels.swapSelect" :data-testid="'workspace-swap-' + cell(day,row.id).id"
                @click.stop="startSwap(cell(day,row.id))">
                <i class="material-icons" aria-hidden="true">swap_horiz</i>
              </button>
              </div>
            </div>
          </div>
          <div v-else class="weave-table-scroll" data-testid="workspace-weekly">
            <table class="weave-table" :class="{'weave-table-draggable':model.dragSwap}" :style="{'--weave-days':visibleDays.length}"><thead><tr><th scope="col">{{labels.post}}</th>
              <th v-for="value in visibleDays" :key="value.id" scope="col" :aria-current="value.id === readerToday ? 'date' : null"><span>{{value.name}}</span><strong>{{value.label}}</strong></th>
            </tr></thead><tbody><tr v-for="row in visibleRows" :key="row.id">
              <th scope="row"><div class="weave-post"><strong v-if="row.variableContext">{{row.businessTitle || row.title}}</strong><strong v-else-if="row.displayLabel">{{row.displayLabel}}</strong><strong v-else>{{row.room || row.title}}<span v-if="row.seat > 1"> · {{row.seat}}</span></strong><span v-if="!row.displayLabel">{{row.title}}</span><small v-if="!model.sharedServiceTime && !row.variableContext">{{row.time}}</small></div></th>
              <td v-for="value in visibleDays" :key="value.id" @dragover="dragOver($event,cell(value.id,row.id))"
                @dragleave="dragLeave($event,cell(value.id,row.id))" @drop="dropSwap($event,cell(value.id,row.id))">
                <div class="weave-seat" :class="{'weave-swap-cell':swapHandle(cell(value.id,row.id)),'is-move-target':moveTarget(cell(value.id,row.id)),'is-drop-target':dropTarget === cell(value.id,row.id).id}">
                <component :is="model.readOnly || cell(value.id,row.id).state === 'not_applicable' ? 'div' : 'button'" :type="model.readOnly || cell(value.id,row.id).state === 'not_applicable' ? null : 'button'" :role="model.readOnly && cell(value.id,row.id).state !== 'not_applicable' ? 'group' : null" class="weave-cell" :class="[cell(value.id,row.id).state, {'is-pending':cell(value.id,row.id).pending,'is-selected':selected === cell(value.id,row.id).id,'is-moving':moving === cell(value.id,row.id).id,'is-range-seat':rangeSeats.has(cell(value.id,row.id).id),'is-range-anchor':rangeStart === cell(value.id,row.id).id,'is-paste-target':pasteTarget === cell(value.id,row.id).id}]"
                  :data-seat="cell(value.id,row.id).id" :data-testid="'workspace-cell-' + cell(value.id,row.id).id"
                  :title="seatStatus(cell(value.id,row.id)) || null"
                  :aria-label="accessible(cell(value.id,row.id))" :aria-disabled="seatDisabled(cell(value.id,row.id))"
                  :aria-pressed="model.rangeEdit && (rangePicking || rangeStart) ? rangeSeats.has(cell(value.id,row.id).id) : null"
                 :tabindex="cell(value.id,row.id).state === 'not_applicable' ? null : model.rangeEdit ? (tabSeat === cell(value.id,row.id).id ? 0 : -1) : null"
                @focus="focusedSeat = cell(value.id,row.id).id" @pointerdown.shift="lastSeat = focusedSeat || lastSeat"
                @click="chooseCell($event, cell(value.id,row.id))">
                  <span>{{rosterText(cell(value.id,row.id))}}</span><small v-if="contextText(cell(value.id,row.id))" class="weave-context">{{contextText(cell(value.id,row.id))}}</small><small v-if="rangeLabel(cell(value.id,row.id))">{{rangeLabel(cell(value.id,row.id))}}</small><small v-if="moveLabel(cell(value.id,row.id))" class="weave-move-label">{{moveLabel(cell(value.id,row.id))}}</small><small v-if="cell(value.id,row.id).occupancyException">{{labels.occupancyException}}</small><small v-if="cell(value.id,row.id).assignmentException">{{labels.assignmentException}}</small><small v-if="cell(value.id,row.id).pending">{{labels.pending}}</small>
                  <i v-if="cell(value.id,row.id).locked" class="material-icons" aria-hidden="true">lock</i>
                  <i v-else-if="model.openSeatActions?.[cell(value.id,row.id).id]" class="material-icons" aria-hidden="true">chevron_right</i>
                </component>
                <button v-if="swapHandle(cell(value.id,row.id))" type="button" class="weave-drag-handle"
                  :disabled="disabled" :draggable="!disabled && dragPointer !== 'touch'" :aria-pressed="moving === cell(value.id,row.id).id"
                  :aria-label="labels.swapHandle + ' · ' + accessible(cell(value.id,row.id))"
                  :title="labels.swapHandle" :data-testid="'workspace-swap-' + cell(value.id,row.id).id"
                  @pointerdown="dragPointer = $event.pointerType" @click.stop="startSwap(cell(value.id,row.id))"
                  @dragstart.stop="dragStart($event,cell(value.id,row.id))" @dragend.stop="dragEnd">
                  <i class="material-icons" aria-hidden="true">drag_indicator</i>
                </button>
                </div>
              </td>
            </tr></tbody></table>
          </div>
        </div>
        <dialog v-if="model.editable" ref="batchDialog" class="weave-batch-dialog" :aria-label="labels.batchPreview"
          @cancel.prevent="cancelBatch">
          <div v-if="batch" class="weave-batch-content">
            <h2>{{labels.batchPreview}} · {{batch.differences.length}}</h2>
            <p class="weave-note">{{labels.local}} <span v-if="batch.skipped">{{labels.batchSkipped}} · {{batch.skipped}}</span></p>
            <ul>
              <li v-for="entry in batch.differences" :key="entry.id">
                <strong>{{entry.seat}}</strong><br>{{entry.before}} → {{entry.after}}
                <small v-if="entry.source">{{labels.batchSource}} {{entry.source}}</small>
              </li>
            </ul>
            <p v-if="disabled" ref="batchStatus" tabindex="-1" class="weave-note">{{labels.busy}}</p>
            <div class="weave-range-actions">
              <button ref="batchCancel" type="button" :disabled="disabled" @click="cancelBatch">{{labels.batchCancel}}</button>
              <button type="button" class="weave-primary" :disabled="disabled || !model.rangeEdit" @click="applyBatch">{{labels.batchApply}}</button>
            </div>
          </div>
        </dialog>
        <dialog ref="panel" class="weave-inspector" :class="{'weave-sheet':compact}" :aria-label="labels.edit"
          @cancel.prevent="closePanel" @click="event => {if (event.target === $refs.panel) closePanel();}">
          <div v-if="activeCell" class="weave-inspector-content">
            <header><h2>{{labels.edit}}</h2><button ref="close" type="button" :aria-label="labels.close" @click="closePanel" data-testid="workspace-close"><i class="material-icons" aria-hidden="true">close</i></button></header>
            <p class="weave-inspector-meta">{{activeDay?.displayDate || activeCell.day}} · {{activeRow.displayLabel || activeRow.title}} · {{activeRow.time}}</p>
            <div class="weave-current"><span>{{labels.selected}}</span><strong>{{text(activeCell)}}</strong></div>
            <template v-if="candidateStale">
              <p class="weave-note" role="status">{{labels.draftChanged}}</p>
              <button type="button" class="weave-primary" :disabled="disabled" @click="external('review-version')"
                data-testid="workspace-review-version">{{labels.reviewVersion}}</button>
            </template>
            <template v-else>
            <template v-if="model.editable && activeCell.person">
              <button type="button" class="weave-text-action" :disabled="disabled" :aria-pressed="activeCell.locked" @click="toggleLock" data-testid="workspace-lock">{{activeCell.locked ? labels.unlock : labels.lock}}</button>
              <p v-if="activeCell.locked" class="weave-note">{{labels.lockHint}}</p>
            </template>
              <div v-if="ruleDetails" class="weave-rule-details">
                <button type="button" class="weave-rule-toggle" :aria-expanded="showRanking" @click="showRanking = !showRanking"
                  data-testid="workspace-rule-toggle">
                  <span>{{labels.ranking}} · {{ruleDetails.method}}</span>
                  <i aria-hidden="true" class="material-icons">{{showRanking ? 'expand_less' : 'expand_more'}}</i>
                </button>
                <template v-if="showRanking">
                  <dl data-testid="workspace-rule-details">
                    <template v-for="entry in ruleDetails.rows" :key="entry.label">
                      <dt>{{entry.label}}</dt><dd>{{entry.value}}</dd>
                    </template>
                  </dl>
                  <p v-if="people.length" class="weave-note">{{labels.rankingHint}}</p>
                </template>
              </div>
            <template v-if="model.editable && activeCell.state !== 'unavailable' && !activeCell.locked">
              <div class="weave-search"><i class="material-icons" aria-hidden="true">search</i>
                <input ref="searchField" v-model="query" type="search" :placeholder="labels.search" :aria-label="labels.search" data-testid="workspace-search" />
                <button v-if="query" type="button" :aria-label="labels.clearSearch" :title="labels.clearSearch"
                  @click="query = ''; $refs.searchField.focus()" data-testid="workspace-clear-search"><span class="material-icons" aria-hidden="true">close</span></button>
              </div>
              <p v-if="loading" role="status" class="weave-note">{{labels.loading}}</p>
              <div v-else-if="!shownPeople.length && !error" class="weave-note" role="status" data-testid="workspace-candidate-empty">
                <p v-if="searchTerm">{{onlyExcluded ? labels.excludedMatch : labels.noMatch}}</p>
                <p v-else>{{labels.empty}} {{ruleDetails?.limitNote}}</p>
              </div>
              <div v-else-if="!error" class="weave-candidates">
                <p v-if="shownPeople[0]?.draftLoad" class="weave-note">{{labels.draftLoadScope}}</p>
                <button v-for="person in shownPeople" :key="person.id" type="button" :disabled="disabled || loading"
                  :data-testid="'workspace-person-' + person.id" @click="stage(person.id)">
                  <strong>{{person.name}}</strong><span v-if="person.detail">{{person.detail}}</span>
                  <span v-if="showRanking && person.historyRank">{{person.historyRank}}</span>
                  <span v-if="person.draftLoad" data-testid="workspace-draft-load">{{person.draftLoad}}</span>
                  <i v-if="person.id === activeCell.person" class="material-icons" aria-hidden="true">check</i>
                </button>
                <button v-if="matchingPeople.length > candidateLimit" type="button" @click="candidateLimit += 20">{{labels.more}} · {{candidateLimit}} / {{matchingPeople.length}}</button>
              </div>
              <details v-if="!loading && !error && matchingExcluded.length" class="weave-excluded" :open="showExcluded" @toggle="showExcluded = $event.target.open" data-testid="workspace-excluded">
                <summary>{{labels.excluded}} · {{matchingExcluded.length}}<template v-if="searchTerm"> / {{excluded.length}}</template></summary>
                <div v-if="showExcluded" class="weave-reasons">
                  <div v-for="person in shownExcluded" :key="person.id" class="weave-excluded-person" :data-testid="'workspace-excluded-' + person.id">
                    <strong>{{person.name}}</strong><span v-if="person.detail">{{person.detail}}</span>
                    <ul><li v-for="reason in person.reasons" :key="reason">{{labels.reasons[reason]}}</li></ul>
                  </div>
                  <div v-if="eligibilityLinks.length" class="weave-eligibility-tools" :class="{'weave-before-results': !searchTerm}">
                    <p v-if="!searchTerm" class="weave-note">{{labels.eligibilityHint}}</p>
                    <a v-for="link in eligibilityLinks" :key="link.href" :href="link.href" target="_blank" rel="noopener"
                      @click="eligibilityReview = true" :title="labels.eligibilityNewTab" data-testid="workspace-eligibility-link">{{link.label}} ↗</a>
                    <button type="button" class="weave-text-action"
                      :disabled="disabled" @click="retry" data-testid="workspace-reload-eligibility">{{labels.retry}}</button>
                  </div>
                  <button v-if="matchingExcluded.length > excludedLimit" type="button" @click="excludedLimit += 20">{{labels.more}} · {{excludedLimit}} / {{matchingExcluded.length}}</button>
                </div>
              </details>
              <div class="weave-edit-actions">
                <button type="button" :disabled="disabled" @click="stage(null)" data-testid="workspace-vacant">{{labels.clear}}</button>
                <button type="button" :disabled="disabled || !activeCell.person || activeCell.locked" @click="transfer" data-testid="workspace-transfer">{{labels.move}}</button>
              </div>
              <button type="button" class="weave-text-action" :disabled="disabled" @click="external('closure')">{{labels.closure}}</button>
              <p v-if="activeCell.pending" class="weave-note">{{labels.local}}</p>
            </template>
            <button v-else-if="!model.editable || activeCell.state === 'unavailable'" type="button" class="weave-primary" :disabled="disabled" @click="external(model.editable ? 'closure' : 'adjust')">{{model.editable ? labels.closure : labels.adjust}}</button>
            <p v-if="activeAction !== null" class="weave-note" role="status">{{labels.busy}}</p>
            <div v-if="error" role="alert" class="weave-error">{{error}}
              <button v-if="canLoadCandidates" type="button" :disabled="disabled || loading" @click="retry">{{labels.retry}}</button>
            </div>
            </template>
          </div>
        </dialog>
      </div>
    </section>`,
};
