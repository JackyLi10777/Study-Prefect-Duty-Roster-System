// Duty dates are calendar dates: never shift them into the device's timezone.
export function dutyDateText(isoDate, locale = 'zh-HK') {
  const [year, month, day] = isoDate.split('-').map(Number);
  if (locale !== 'en') return `${year}年${month}月${day}日`;
  const months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  return `${day} ${months[month - 1]} ${year}`;
}

function dutyRangeText(first, last, locale) {
  if (first === last) return dutyDateText(first, locale);
  const [y, m, d] = first.split('-').map(Number);
  const [ey, em, ed] = last.split('-').map(Number);
  if (locale !== 'en') return dutyDateText(first, locale) + '至' + (y !== ey ? `${ey}年` : '') + (y !== ey || m !== em ? `${em}月` : '') + `${ed}日`;
  if (y !== ey) return dutyDateText(first, locale) + ' – ' + dutyDateText(last, locale);
  return (m === em ? `${d}–` : dutyDateText(first, locale).replace(` ${y}`, '') + ' – ') + dutyDateText(last, locale);
}

export function dutyPeriodText(values, locale = 'zh-HK') {
  const dates = [...new Set(values)].sort();
  const spans = [];
  for (const day of dates) {
    const last = spans.at(-1);
    if (last && Date.parse(day + 'T00:00:00Z') - Date.parse(last[1] + 'T00:00:00Z') === 86400000) last[1] = day;
    else spans.push([day, day]);
  }
  const range = (first, last) => dutyRangeText(first, last, locale);
  function weekdays(first, last) {
    if (Date.parse(last) - Date.parse(first) >= 7 * 86400000) return '';
    const a = new Date(first + 'T00:00:00Z').getUTCDay();
    const b = new Date(last + 'T00:00:00Z').getUTCDay();
    if (locale !== 'en') return '星期' + '日一二三四五六'[a] + (first === last ? '' : '至' + '日一二三四五六'[b]);
    const names = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
    return names[a] + (first === last ? '' : '–' + names[b]);
  }
  if (spans.length === 1) return [range(...spans[0]), weekdays(...spans[0])].filter(Boolean).join(' · ');
  let year;
  const lines = [];
  for (const [first, last] of spans) {
    if (first.slice(0, 4) !== year) {
      year = first.slice(0, 4);
      lines.push(locale === 'en' ? year : `${year}年`);
    }
    let text = range(first, last);
    text = locale === 'en' ? text.replace(new RegExp(` ${year}$`), '') : text.replace(new RegExp(`^${year}年`), '');
    const weekday = weekdays(first, last);
    lines.push(weekday ? text + (locale === 'en' ? ` (${weekday})` : `（${weekday}）`) : text);
  }
  return lines.join(' · ');
}

export function serviceLabel(duty, posts, locale = 'zh-HK') {
  return (locale !== 'en' && duty.postLabelZh) || duty.postLabel || posts[duty.post];
}

// Client check time is an instant, not the school's scheduling reference.
// Keep its raw ISO value in state and name the displayed fixed timezone.
function clientCheckTime(iso) {
  const instant = new Date(iso);
  if (!Number.isFinite(instant.getTime())) return '—';
  const values = Object.fromEntries(new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Hong_Kong', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(instant).map(part => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day} ${values.hour}:${values.minute}`;
}

export function referenceTimeText(iso, locale = 'zh-HK') {
  const formatted = clientCheckTime(iso);
  if (formatted === '—') return formatted;
  const [day, time] = formatted.split(' ');
  return `${dutyDateText(day, locale)} · ${time}`;
}

const rosterWeekday = new Intl.DateTimeFormat('en-GB', {weekday: 'long', timeZone: 'UTC'});

function dutyWeekday(iso, reference, locale) {
  const day = new Date(iso + 'T00:00:00Z');
  const weekday = locale === 'en' ? rosterWeekday.format(day) : '星期' + '日一二三四五六'[day.getUTCDay()];
  const distance = reference ? (day - Date.parse(reference.slice(0, 10) + 'T00:00:00Z')) / 86400000 : null;
  if (distance === 0) return (locale === 'en' ? 'Today · ' : '今天 · ') + weekday;
  if (distance === 1) return (locale === 'en' ? 'Tomorrow · ' : '明天 · ') + weekday;
  return weekday;
}

function rosterDay(isoDate) {
  const [, month, day] = isoDate.split('-');
  return rosterWeekday.format(new Date(isoDate + 'T00:00:00Z')) + ' ' + Number(day) + '/' + Number(month);
}

function dutyException(duty, labels) {
  if (!duty.occupancyException && !duty.assignmentException) return null;
  const {h} = Vue;
  return h('p', {'data-testid': 'member-duty-exception'}, [
    duty.occupancyException ? labels.exception : null,
    duty.occupancyException && duty.assignmentException && labels.locale === 'en' ? ' ' : null,
    duty.assignmentException ? h('span', {'data-testid': 'member-rule-exception'}, labels.assignmentException) : null,
  ]);
}

function externalDutyMessages(duty, labels, paragraph) {
  return ['externalHardConflict', 'externalHardAccepted', 'externalSoftWarning', 'coordinationIncomplete']
    .filter(status => duty[status]).map(status => paragraph(labels[status]));
}

function displayedRoster(vm) {
  if (vm.listRead) return null;
  if (!vm.noticeRequested) return vm.snapshot?.latestPublishedRoster;
  return vm.state === 'ok' && ['assigned', 'empty'].includes(vm.notice?.status)
    ? vm.notice.roster : null;
}

function replyPrompt(reply, labels, reference, posts, checking = false) {
  const {h} = Vue, en = labels.locale === 'en';
  const {sender, action, due, count} = reply;
  const today = reference.slice(0, 10);
  const shortDate = day => {
    if (day.slice(0, 4) !== today.slice(0, 4)) return dutyDateText(day, labels.locale);
    const [, month, date] = day.split('-').map(Number);
    return en ? date + ' ' + ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][month - 1]
      : month + '月' + date + '日';
  };
  let request = action === 'return' ? (en ? 'Return duty request' : '補當值申請') : labels.requestExchange;
  if (sender && reply.date) {
    const invitation = action === 'swap'
      ? (en ? sender + ' would like to swap duties' : sender + '想和你互調')
      : (en ? sender + ' needs cover' : sender + '想請你代崗');
    request = reply.comparison ? invitation : [invitation, ' ', h('time', {class: 'member-reply-day', datetime: reply.date}, shortDate(reply.date))];
  }
  const dueDay = due && (due.slice(0, 10) === today ? (en ? 'today' : '今天') : shortDate(due.slice(0, 10)));
  const title = checking ? h('span', {role: 'status'}, labels.checkingReply) : h('span', {class: 'member-reply-subject'}, [
    h('strong', count > 1 ? labels.replyNeeded + ' (' + count + ')' : labels.replyNeeded),
    h('span', request),
  ]);
  const deadline = due ? h('time', {datetime: due}, en ? 'Reply by ' + due.slice(11, 16) + ' ' + dueDay : dueDay + ' ' + due.slice(11, 16) + ' 前回覆') : null;
  const link = {href: reply.href, 'data-testid': checking ? 'member-checking-reply' : 'member-next-reply'};
  const caption = [labels.viewReply, h('span', {'aria-hidden': 'true'}, ' ›')];
  if (!reply.comparison) return h('a', {...link, class: 'member-reply-prompt'}, [
    title, h('span', {class: 'member-reply-decision'}, [deadline, h('span', {class: 'member-reply-open'}, caption)]),
  ]);

  const {current, proposed} = reply.comparison;
  const hours = d => d.serviceStart + '–' + d.serviceEnd;
  const sameTime = hours(current) === hours(proposed);
  const samePost = current.post === proposed.post && current.room === proposed.room;
  const showSeat = samePost && current.date === proposed.date && current.seatIndex !== proposed.seatIndex;
  const duty = (label, d) => {
    const weekday = dutyWeekday(d.date, null, labels.locale);
    const date = en ? weekday.slice(0, 3) + ' ' + shortDate(d.date) : shortDate(d.date) + '（' + weekday.slice(-1) + '）';
    const place = [serviceLabel(d, posts, labels.locale), d.room, showSeat && labels.calendarSeat + ' ' + d.seatIndex];
    return [h('dt', label), h('dd', [
      h('time', {datetime: d.date}, date), sameTime ? null : h('span', hours(d)),
      h('span', {class: 'member-reply-place'}, place.filter(Boolean).join(' · ')),
    ])];
  };
  return h('div', {class: 'member-reply-prompt member-swap-prompt', key: reply.href}, [
    h('details', {class: 'member-reply-compare'}, [
      h('summary', [title]),
      h('dl', [
        ...duty(en ? 'Current duty' : '目前安排', current),
        ...duty(en ? 'If swapped' : '互調生效後', proposed),
        ...(sameTime ? [h('dt', en ? 'Both shifts' : '當值時間'), h('dd', hours(current))] : []),
      ]),
    ]),
    h('span', {class: 'member-reply-decision'}, [deadline, h('a', {...link, class: 'member-reply-open'}, caption)]),
  ]);
}

function teamDistribution(team, labels) {
  const {h} = Vue, en = labels.locale === 'en';
  const {mine, groups, total, start, end} = team;
  const shortTerm = start.endsWith('-09-01') && Date.parse(end) - Date.parse(start) < 27 * 86400000;
  const duties = n => en ? n + (n === 1 ? ' duty' : ' duties') : n + ' 次';
  const people = n => en ? n + (n === 1 ? ' member' : ' members') : n + ' 人';
  // Keep the compact chart legible. The table always preserves each exact count.
  const bins = groups.length <= 6 ? groups : [...groups.slice(0, 5), {
    count: groups[5].count, people: groups.slice(5).reduce((sum, g) => sum + g.people, 0), more: true,
  }];
  const highest = Math.max(...bins.map(g => g.people));
  return h('aside', {class: 'member-task-rail member-team', 'aria-label': labels.teamDuties}, [
    h('details', {'data-testid': 'member-distribution'}, [
      h('summary', [
        h('span', {class: 'member-team-title'}, labels.teamDuties),
        h('span', {class: 'member-team-data'}, [
          h('span', {class: 'member-team-period'}, shortTerm ? labels.teamSinceTerm : labels.teamPeriod),
          h('span', {class: 'member-team-mine'}, labels.teamMine + (en ? ' · ' : ' ') + duties(mine)),
          h('span', {class: 'member-team-total'}, (en ? '' : '共 ') + people(total)),
        ]),
        h('span', {class: 'member-bars', 'aria-hidden': 'true'}, bins.map(g =>
          h('span', {class: 'member-bin', 'data-mine': (g.more ? mine >= g.count : g.count === mine) || null}, [
            h('span', g.people + (en ? '' : '人')),
            h('span', {class: 'member-column', style: {'--share': g.people / highest}}),
            h('span', g.count + (g.more ? '+' : '') + (en ? '' : '次')),
          ]))),
        h('span', {class: 'member-team-open'}, labels.teamDetails),
        h('span', {class: 'member-team-close'}, labels.teamHide),
      ]),
      h('table', [
        h('caption', dutyRangeText(start, end, labels.locale)),
        h('thead', h('tr', [h('th', {scope: 'col'}, labels.teamCount), h('th', {scope: 'col'}, labels.teamHeadcount)])),
        h('tbody', groups.map(g => h('tr', {'data-mine': g.count === mine || null}, [
          h('th', {scope: 'row'}, [String(g.count), g.count === mine ? ' · ' + labels.teamMine : '']),
          h('td', String(g.people)),
        ]))),
      ]),
      h('p', labels.teamBasis),
    ]),
  ]);
}

// Reads only. No mutation, consent, or command retry is performed by this clock.
export default {
  props: {initial: Object, labels: Object, home: Boolean, presentation: String, trialNavigation: Boolean, shellNavigation: Boolean, shareOrigin: String, noticePublication: String, initialNotice: Object},
  emits: ["refresh", "calendar", "duty_concern", "share_roster"],
  data() {return {snapshot: this.initial, state: "ok", sequence: 0, inFlight: false,
    dutyView: "list", listRead: null, calendarMonth: null, calendarDate: null, calendarSnapshot: null, calendarState: "idle", calendarSequence: 0, calendarPending: false, calendarQueued: false,
    notice: this.initialNotice, noticeSeat: null, noticeReading: false, focusCalendar: false, revealOnLoad: null,
    concern: null, concernSequence: 0, concernReason: 'correction', concernDetail: '', concernFeedback: '', retainedNotes: [],
    queued: false, rosterOpen: this.initialNotice?.status === 'empty' && !!this.initialNotice.roster,
    rosterDate: null, dutiesOpen: !this.trialNavigation && (!this.shellNavigation || !!this.presentation || this.initial.ownDuties?.length <= 2), caption: '', captionNotice: '', checkedAt: new Date().toISOString(), disposed: false, presentationDiscarded: false};},
  mounted() {
    if (this.presentation && !window.__syMemberPresentation?.attach(this)) {this.discardPresentation(); return;}
    this.onFocus = () => this.refresh("focus");
    this.onVisible = () => {if (!document.hidden) this.refresh("visible");};
    this.onOffline = () => {
      if (this.disposed) return;
      clearTimeout(this.watchdog); this.inFlight = false; this.noticeReading = false; this.queued = false;
      this.state = "stale"; this.blockMutation(true);
      this.invalidateCalendarRead();
      this.finishListRead();
      this.failPresentation('OFFLINE');
    };
    this.onPageHide = () => this.dispose();
    window.addEventListener("focus", this.onFocus);
    window.addEventListener("online", this.onFocus);
    window.addEventListener("offline", this.onOffline);
    window.addEventListener("pagehide", this.onPageHide);
    document.addEventListener("visibilitychange", this.onVisible);
    this.timer = setInterval(() => this.refresh("timer"), 30000);
    // NiceGUI's public socket connection is reused; no second connection.
    this.bindSocket = () => {
      if (this.disposed) return;
      this.socket = window.socket;
      if (!this.socket) {this.socketTimer = setTimeout(this.bindSocket, 100); return;}
      this.socket.on("connect", this.onFocus);
      this.socket.on("disconnect", this.onOffline);
      if (this.presentation && this.socket.connected) this.refresh('startup');
    };
    this.bindSocket();
    if (this.noticeRequested) this.$nextTick(() => {
      const context = this.$el.querySelector('[data-testid="trial-notice-duty-context"]');
      context?.scrollIntoView({block: 'nearest'});
      context?.querySelector('h2')?.focus({preventScroll: true});
    });
  },
  beforeUnmount() {this.dispose(); this.invalidatePresentation('DISPOSED');},
  computed: {
    next() {
      if (!this.snapshot?.referenceTime) return null;
      const clock = this.snapshot.referenceTime.slice(0, 16);
      return [...(this.snapshot.ownDuties || [])].filter(d => d.date + "T" + d.serviceEnd > clock)
        .sort((a, b) => (a.date + a.serviceStart + a.seat + a.scheduleId).localeCompare(b.date + b.serviceStart + b.seat + b.scheduleId))[0] || null;
    },
    noticeRequested() {return typeof this.noticePublication === 'string';},
    visibleDuties() {
      if (this.listRead) return [];
      if (this.noticeRequested) return this.dutyView === 'list' && this.state === 'ok' && this.notice?.status === 'assigned' ? this.notice.duties : [];
      if (this.dutyView === "calendar") return [];
      return this.dutiesOpen ? this.snapshot.ownDuties : this.next ? [this.next] : [];
    },
  },
  methods: {
    dutyActions(d, compact = false) {
      if (this.state !== 'ok') return null;
      const {h} = Vue, l = this.labels;
      if (d.reservation) return [
        h('p', {'data-testid': 'member-duty-reserved'}, l.reserved),
        h('a', {href: '/members/exchanges/' + d.reservation.requestId}, l.reviewRequest),
      ];
      if (!d.canSwap) return null;
      const links = h('div', {class: 'member-live-links member-duty-actions'}, [
        h('a', {href: this.href(d), 'data-testid': 'member-propose-exchange'}, l.swap),
        h('a', {href: this.href(d, true), 'data-testid': 'member-propose-cover'}, l.cover),
        h('a', {href: this.href(d, 'oneway'), 'data-testid': 'member-propose-one-way-cover'}, l.oneWayCover),
      ]);
      return compact ? h('details', {class: 'member-calendar-options'}, [h('summary', l.concernExchange), links]) : links;
    },
    concernButton(d) {
      return Vue.h('button', {type: 'button', class: 'member-duty-help-link', 'data-testid': 'duty-concern-open',
        disabled: this.state !== 'ok', onClick: event => this.openConcern(d, event.currentTarget)}, this.labels.concern);
    },
    openConcern(d, trigger) {
      this.concernTrigger = trigger;
      this.concernReason = 'correction'; this.concernDetail = ''; this.concernFeedback = '';
      this.concern = {publication: d.scheduleId, seat: d.seat, version: d.version, date: d.date, status: 'checking'};
      this.$nextTick(() => this.$refs.concernDialog?.showModal());
      this.checkConcern();
    },
    checkConcern(mail = null) {
      if (!this.concern) return;
      const {publication, seat, version} = this.concern;
      this.pendingConcernMail = mail;
      this.concern = {...this.concern, status: 'checking', duty: null, email: null};
      const sequence = ++this.concernSequence;
      this.$emit('duty_concern', {publication, seat, version, sequence});
      clearTimeout(this.concernTimer);
      this.concernTimer = setTimeout(() => this.concernAcknowledge(sequence, {status: 'failed'}), 15000);
    },
    concernAcknowledge(sequence, reply) {
      if (this.disposed) return;
      // Identity denial applies to this whole signed-in page, even if its dialog has closed.
      if (reply.status === 'denied') {this.deny(); return;}
      if (sequence !== this.concernSequence || !this.concern) return;
      clearTimeout(this.concernTimer);
      this.concernSequence++;
      const mail = this.pendingConcernMail;
      this.pendingConcernMail = null;
      if (reply.status === 'inactiveMembership') {
        this.retainedNotes = []; this.concernDetail = '';
        this.closeConcern(); this.refresh('manual'); return;
      }
      this.concern = {...this.concern, status: reply.status, duty: reply.duty, email: reply.email};
      if (!mail || reply.status !== 'ok' || this.state !== 'ok' || document.hidden) return;
      if (!reply.email || reply.email !== mail.address) {
        this.concernFeedback = this.labels.concernContactChanged;
        return;
      }
      const link = document.createElement('a');
      link.href = 'mailto:' + encodeURIComponent(reply.email) + '?subject=' + encodeURIComponent(mail.subject)
        + '&body=' + encodeURIComponent(mail.body);
      link.click();
    },
    closeConcern() {
      clearTimeout(this.concernTimer); this.concernSequence++; this.$refs.concernDialog?.close();
      this.pendingConcernMail = null;
      if (this.concern?.status === 'changed' && this.concernDetail.trim()) {
        const {date, version, seat, publication} = this.concern;
        this.retainedNotes.push({date, version, seat, publication, text: this.concernDetail});
      }
      this.concern = null; this.concernDetail = ''; this.concernFeedback = '';
      this.$nextTick(() => this.concernTrigger?.isConnected && this.concernTrigger.focus());
    },
    originalNote(note, retained) {
      const h = Vue.h, l = this.labels;
      return h('fieldset', {class: 'member-duty-original-note', 'data-testid': retained ? 'retained-duty-note' : 'changed-duty-note'}, [
        h('legend', `${dutyDateText(note.date, l.locale)} · ${l.concernOpenedVersion} v${note.version}`),
        h('label', [l.concernOriginalNote, h('textarea', {readonly: true, rows: 2, value: note.text, 'data-testid': 'duty-concern-original-note'})]),
        h('button', {type: 'button', 'data-testid': 'duty-concern-copy-note', onClick: async event => {
          const box = event.currentTarget.closest('fieldset'), field = box.querySelector('textarea'), feedback = box.querySelector('output');
          try {await navigator.clipboard.writeText(field.value); feedback.textContent = l.concernCopiedNote;}
          catch {field.focus(); field.select(); feedback.textContent = l.concernManualNote;}
        }}, l.concernCopyNote),
        h('output', {'aria-live': 'polite'}),
        retained ? h('button', {type: 'button', onClick: () => {this.retainedNotes = this.retainedNotes.filter(item => item !== note);}}, l.concernDiscardNote) : null,
      ]);
    },
    renderConcern() {
      const c = this.concern;
      if (!c) return null;
      const {h} = Vue, l = this.labels;
      const button = (text, click, props = {}) => h('button', {type: 'button', onClick: click, ...props}, text);
      const status = this.state === 'ok' ? c.status : 'failed';
      const d = c.duty, heading = h('h2', {id: 'member-concern-title'}, l.concern);
      const children = [heading, h('p', `${dutyDateText(c.date, l.locale)} · ${l.concernOpenedVersion} v${c.version}`)];
      if (status === 'ok' && d) {
        children.push(h('label', [l.concernReason, h('select', {value: this.concernReason, 'data-testid': 'duty-concern-reason',
          onChange: e => {this.concernReason = e.target.value; this.concernFeedback = '';}},
          ['correction', 'concernExchange', 'attendanceConcern'].map(key => h('option', {value: key}, l[key])))]));
        if (this.concernReason === 'concernExchange') {
          const link = (href, name) => h('a', {href, target: '_blank', rel: 'noopener'}, name);
          children.push(d.reservation ? link('/members/exchanges/' + d.reservation.requestId, l.reviewRequest)
            : d.canSwap ? h('div', {class: 'member-live-links'}, [h('p', l.concernExchangeHint),
              link(this.href(d), l.swap), link(this.href(d, true), l.cover), link(this.href(d, 'oneway'), l.oneWayCover)])
            : h('p', l.concernExchangeClosed));
        } else {
          const subject = l[this.concernReason];
          const details = [`${dutyDateText(d.date, this.labels.locale)} · ${d.serviceStart}–${d.serviceEnd}`, `${serviceLabel(d, this.snapshot.posts, this.labels.locale)} · ${l.calendarSeat} ${d.seatIndex}`,
            `${d.room || '—'} · ${l.version} v${d.version}`];
          const draft = [this.concernReason === 'correction' ? l.correctionRequest : l.attendanceRequest,
            ...details, this.concernDetail.trim()].filter(Boolean).join('\n');
          children.push(h('label', [l.concernDetail, h('textarea', {value: this.concernDetail, rows: 2, maxlength: 1200,
            onInput: e => {this.concernDetail = e.target.value; this.concernFeedback = '';}, 'data-testid': 'duty-concern-note'})]),
            h('label', [l.concernDraft, h('textarea', {value: draft, readonly: true, rows: 5, ref: 'concernDraft', 'data-testid': 'duty-concern-draft'})]),
            button(l.concernCopy, async () => {
              try {await navigator.clipboard.writeText(draft); this.concernFeedback = l.concernCopied;}
              catch {this.concernFeedback = l.concernCopyManual; this.$refs.concernDraft?.focus(); this.$refs.concernDraft?.select();}
            }, {'data-testid': 'duty-concern-copy'}),
            h('p', {role: 'status', 'data-testid': 'duty-concern-feedback'}, this.concernFeedback),
            c.email ? [h('p', l.concernRecipient + ' ' + c.email),
              button(l.concernMail, () => this.checkConcern({address: c.email, subject, body: draft}),
                     {'data-testid': 'duty-concern-mail'})]
              : [h('p', {'data-testid': 'duty-concern-no-email'}, l.concernNoEmail),
                 button(l.concernCheckContact, () => this.checkConcern())]);
        }
      } else if (status === 'checking') children.push(h('p', {role: 'status'}, l.checking));
      else if (status === 'failed') children.push(h('p', {role: 'status'}, l.concernCheckFailed),
        button(l.refresh, () => {this.refresh('manual'); this.checkConcern();}));
      else children.push(h('p', {role: 'status'}, l.concernChanged),
        this.concernDetail.trim() ? this.originalNote({...c, text: this.concernDetail}, false) : null, button(l.concernCheck, () => {
        this.closeConcern(); this.refresh('notice'); if (this.dutyView === 'calendar') this.refreshCalendar();
      }));
      children.push(button(l.concernClose, this.closeConcern, {'data-testid': 'duty-concern-close'}));
      return h('dialog', {ref: 'concernDialog', 'aria-labelledby': 'member-concern-title', class: 'member-duty-help',
        'data-testid': 'duty-concern', onCancel: e => {e.preventDefault(); this.closeConcern();}}, children);
    },
    monthDays() {
      if (!this.calendarMonth) return [];
      const first = new Date(`${this.calendarMonth}-01T12:00:00Z`);
      const offset = (first.getUTCDay() + 6) % 7;
      const next = new Date(first); next.setUTCMonth(next.getUTCMonth() + 1); next.setUTCDate(0);
      return [...Array(offset).fill(null), ...Array.from({length: next.getUTCDate()}, (_, i) => `${this.calendarMonth}-${String(i + 1).padStart(2, '0')}`)];
    },
    selectDutyView(view, fromDuty = false) {
      if (this.dutyView === view) return;
      this.dutyView = view;
      this.listRead = null;
      this.revealOnLoad = null;
      this.focusCalendar = false;
      if (view === 'calendar') {
        this.calendarMonth ||= this.notice?.duties?.[0]?.date.slice(0, 7) || this.snapshot?.referenceTime?.slice(0, 7) || this.snapshot?.ownDuties?.[0]?.date.slice(0, 7) || null;
        if (this.calendarMonth) this.refreshCalendar();
      } else {
        this.invalidateCalendarRead();
        // The Head may have changed this roster while the calendar was open.
        // Only a read requested after this switch can restore the links.
        this.listRead = {sequence: this.sequence + 1, fromDuty};
        this.refresh('list');
      }
    },
    viewDutyDate(duty) {
      this.listRead = null;
      this.noticeSeat = duty.seat;
      this.dutyView = 'calendar';
      this.calendarMonth = duty.date.slice(0, 7);
      this.calendarDate = duty.date;
      this.calendarSnapshot = null;
      this.focusCalendar = true;
      this.refreshCalendar();
    },
    returnToRoster() {
      this.selectDutyView('list', true);
    },
    finishListRead() {
      const restore = this.listRead?.fromDuty;
      this.listRead = null;
      if (!restore) return;
      this.$nextTick(() => {
        const origin = Array.from(this.$el.querySelectorAll('[data-testid="notice-duty-calendar"]')).find(button => button.dataset.seat === this.noticeSeat);
        (origin || this.$el.querySelector('[data-testid="trial-notice-duty-context"] h2'))?.focus();
      });
    },
    moveMonth(delta) {
      if (!this.calendarMonth) return;
      let [year, month] = this.calendarMonth.split('-').map(Number);
      month += delta;
      if (month === 0) {year--; month = 12;}
      if (month === 13) {year++; month = 1;}
      if (year < 1 || year > 9999) return;
      this.chooseMonth(`${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}`);
    },
    chooseMonth(month) {
      if (!/^[0-9]{4}-(0[1-9]|1[0-2])$/.test(month) || month.startsWith('0000-')) return;
      if (month !== this.calendarMonth) {
        this.calendarMonth = month; this.calendarDate = null; this.revealOnLoad = null; this.calendarSnapshot = null;
      } else if (this.calendarPending) return;
      this.refreshCalendar();
    },
    invalidateCalendarRead() {
      if (!this.calendarMonth) return;
      clearTimeout(this.calendarWatchdog);
      this.revealOnLoad = null;
      this.calendarState = 'stale'; this.calendarPending = false; this.calendarQueued = false;
    },
    refreshCalendar() {
      if (this.disposed || this.state === 'denied' || !this.calendarMonth) return;
      if (!navigator.onLine || this.socket?.disconnected) {this.onOffline(); return;}
      if (this.state !== 'ok') {this.calendarState = 'stale'; this.refresh('manual'); return;}
      if (this.calendarPending) {this.calendarQueued = true; return;}
      this.calendarPending = true; this.calendarState = 'loading';
      const sequence = ++this.calendarSequence;
      this.calendarWatchdog = setTimeout(() => this.calendarAcknowledge(sequence, {status: 'failed'}), 15000);
      this.$emit('calendar', {sequence, month: this.calendarMonth});
    },
    calendarAcknowledge(sequence, reply) {
      if (this.disposed || this.state === 'denied') return;
      if (reply.status === 'denied') {this.deny(); return;}
      if (sequence !== this.calendarSequence || !this.calendarPending) return;
      clearTimeout(this.calendarWatchdog); this.calendarPending = false;
      if (this.calendarQueued) {
        // A newer home revision or date choice already requires a fresh read.
        this.invalidateCalendarRead();
        if (this.dutyView === 'calendar') this.refreshCalendar();
        return;
      }
      const reveal = this.revealOnLoad;
      this.revealOnLoad = null;
      if (this.state !== 'ok' || reply.status !== 'ok' || reply.snapshot?.month !== this.calendarMonth) {
        this.calendarState = 'stale';
        return;
      }
      if (reply.snapshot.rosterRevision && reply.snapshot.rosterRevision !== this.snapshot?.rosterRevision) {
        // Never show new duties under an older roster heading or share link.
        this.calendarState = 'syncing';
        this.revealOnLoad = reveal;
        this.refresh('calendar');
        return;
      }
      this.calendarSnapshot = reply.snapshot; this.calendarState = 'ok';
      if (!this.calendarDate?.startsWith(this.calendarMonth + '-')) {
        const today = this.snapshot?.referenceTime?.slice(0, 10);
        this.calendarDate = today?.startsWith(this.calendarMonth + '-') ? today
          : this.calendarSnapshot.duties[0]?.date || this.calendarMonth + '-01';
      }
      if (reveal && reveal === this.calendarDate) this.revealCalendarDay(reveal);
      if (this.focusCalendar && this.dutyView === 'calendar') {
        this.focusCalendar = false;
        this.$nextTick(() => this.$el.querySelector(`[data-calendar-date="${this.calendarDate}"]`)?.focus());
      }
    },
    deny() {
      try {window.SingYinInterfaceSound?.accountExit();} catch {}
      this.state = 'denied'; this.snapshot = null; this.caption = ''; this.captionNotice = '';
      this.notice = null; this.calendarSnapshot = null; this.dispose(); this.failPresentation('DENIED');
    },
    selectCalendarDay(day) {
      this.calendarDate = day;
      this.focusCalendar = false;
      if (this.calendarPending) this.revealOnLoad = day;
      else this.revealCalendarDay(day);
    },
    revealCalendarDay(day) {
      this.$nextTick(() => {
        const panel = this.$refs.calendarSelected;
        if (!panel || this.calendarDate !== day || this.calendarState !== 'ok') return;
        const first = panel.querySelector('article') || panel;
        if (first.getBoundingClientRect().bottom > window.innerHeight) first.scrollIntoView({block: 'nearest'});
      });
    },
    calendarKey(event, day) {
      const delta = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7}[event.key];
      if (!delta || event.isComposing) return;
      const target = Number(day.slice(-2)) + delta;
      const available = this.monthDays().filter(Boolean);
      if (target < 1 || target > available.length) return;
      event.preventDefault(); this.revealOnLoad = null; this.calendarDate = available[target - 1];
      this.$nextTick(() => this.$el.querySelector(`[data-calendar-date="${this.calendarDate}"]`)?.focus());
    },
    renderCalendar() {
      const {h} = Vue, l = this.labels, data = this.calendarSnapshot;
      const button = (text, click, props = {}) => h('button', {type: 'button', onClick: click, ...props}, text);
      const fresh = this.state === 'ok' && this.calendarState === 'ok' && data?.month === this.calendarMonth;
      const rows = fresh ? data.duties : [];
      const chosen = rows.filter(d => d.date === this.calendarDate);
      const countText = n => n === 1 ? l.calendarOne : n + ' ' + l.calendarCount;
      const checking = this.calendarPending || this.calendarState === 'syncing' || (this.inFlight && this.state !== 'ok');
      const tabDate = this.calendarDate || (this.calendarMonth ? this.calendarMonth + '-01' : null);
      return h('section', {class: 'member-calendar', 'data-testid': 'member-calendar', 'aria-label': l.calendarTitle}, [
        h('div', {class: 'member-calendar-heading'}, [
          h('h2', l.calendarTitle),
          h('span', {class: 'member-read-status', role: 'status', 'aria-live': 'polite', 'data-testid': 'member-calendar-status'},
            checking ? l.calendarLoading : fresh ? countText(rows.length)
              : this.calendarState === 'stale' ? l.calendarStale : !this.calendarMonth ? l.calendarPickMonth : ''),
        ]),
        h('div', {class: 'member-calendar-toolbar'}, [
          button('‹', () => this.moveMonth(-1), {class: 'member-calendar-step', 'aria-label': l.calendarPrevious, title: l.calendarPrevious, disabled: !this.calendarMonth || this.calendarMonth === '0001-01', 'data-testid': 'member-calendar-previous'}),
          h('label', [h('input', {'aria-label': l.calendarMonth, type: 'month', min: '0001-01', max: '9999-12', value: this.calendarMonth || '',
            onChange: e => this.chooseMonth(e.target.value), 'data-testid': 'member-calendar-month'})]),
          button('›', () => this.moveMonth(1), {class: 'member-calendar-step', 'aria-label': l.calendarNext, title: l.calendarNext, disabled: !this.calendarMonth || this.calendarMonth === '9999-12', 'data-testid': 'member-calendar-next'}),
          button(l.calendarToday, () => this.chooseMonth(this.snapshot.referenceTime.slice(0, 7)), {disabled: !this.snapshot.referenceTime, 'data-testid': 'member-calendar-today'}),
          button(l.calendarRetry, () => {if (!checking) this.refreshCalendar();},
            {disabled: !this.calendarMonth, 'aria-disabled': checking ? 'true' : null, 'data-testid': 'member-calendar-refresh'}),
        ]),
        this.calendarMonth ? h('div', {class: 'member-calendar-grid', 'data-testid': 'member-calendar-grid'}, [
          ...['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(name => h('span', {class: 'member-calendar-weekday', 'aria-hidden': 'true'}, l['calendar' + name])),
          ...this.monthDays().map((day, i) => {
            if (!day) return h('span', {key: 'blank' + i, 'aria-hidden': 'true'});
            const duties = rows.filter(d => d.date === day);
            return button([
              h('span', {class: 'member-calendar-day-number'}, String(Number(day.slice(-2)))),
              duties.length ? h('span', {class: 'member-calendar-day-count'}, String(duties.length)) : null,
              h('span', {class: 'member-calendar-day-preview', 'aria-hidden': 'true'}, duties.slice(0, 2).map(d => h('span', `${d.serviceStart} ${serviceLabel(d, this.snapshot.posts, l.locale)} · ${d.room || '—'}`))),
            ], () => this.selectCalendarDay(day), {key: day, class: 'member-calendar-day', 'data-calendar-date': day,
              'aria-label': fresh ? `${dutyDateText(day, l.locale)} · ${countText(duties.length)}` : dutyDateText(day, l.locale), 'aria-pressed': this.calendarDate === day,
              'aria-current': this.snapshot.referenceTime?.slice(0, 10) === day ? 'date' : null,
              tabindex: tabDate === day ? 0 : -1, onKeydown: e => this.calendarKey(e, day)});
          }),
        ]) : null,
        fresh && !rows.length ? h('p', {'data-testid': 'member-calendar-empty-month'}, l.calendarEmptyMonth) : null,
        h('section', {class: 'member-calendar-selected', ref: 'calendarSelected', 'aria-label': this.calendarDate ? dutyDateText(this.calendarDate, l.locale) : l.calendarTitle,
          'aria-busy': checking, 'data-testid': fresh ? 'member-calendar-selected' : null}, [
          this.calendarDate && fresh && rows.length > 0 ? h('h3', dutyDateText(this.calendarDate, l.locale)) : null,
          ...chosen.map(d => h('article', {key: d.scheduleId + d.seat, class: 'member-live-duty', 'data-testid': 'member-calendar-duty', 'data-publication': d.scheduleId, 'data-seat': d.seat}, [
            h('strong', `${d.serviceStart}–${d.serviceEnd}`),
            h('p', {class: 'member-duty-place'}, [
              h('span', `${serviceLabel(d, this.snapshot.posts, l.locale)} · ${l.calendarSeat} ${d.seatIndex} · ${d.room || '—'}`),
              h('span', {class: 'member-live-muted'}, `${l.version} v${d.version}`),
            ]),
            dutyException(d, l),
            ...externalDutyMessages(d, l, message => h('p', message)),
            this.concernButton(d),
            this.dutyActions(d, chosen.length > 1),
          ])),
          fresh && rows.length && !chosen.length ? h('p', l.calendarEmpty) : null,
        ]),
        this.noticeRequested ? button(l.returnRosterDuties, this.returnToRoster, {'data-testid': 'notice-calendar-return'}) : null,
      ]);
    },
    invalidatePresentation(reason) {
      if (!this.presentation) return;
      try {window.__syMemberPresentation?.invalidate(reason);}
      catch {console.error('Member presentation: invalidation failed');}
    },
    failPresentation(reason) {
      // Once live, ordinary stale/offline behavior belongs solely to this component.
      if (!this.presentation || window.__syMemberPresentation?.state === 'LIVE_OWNERSHIP') return;
      this.discardPresentation();
      this.invalidatePresentation(reason);
    },
    discardPresentation() {this.presentationDiscarded = true; this.snapshot = null; this.calendarSnapshot = null; this.caption = ''; this.captionNotice = ''; this.queued = false; this.dispose();},
    dispose() {
      this.retainedNotes = []; this.pendingConcernMail = null;
      clearTimeout(this.concernTimer); this.concern = null; this.concernDetail = '';
      this.inFlight = false; this.noticeReading = false; this.queued = false; this.calendarPending = false; this.calendarQueued = false; clearTimeout(this.calendarWatchdog);
      this.disposed = true; clearInterval(this.timer); clearTimeout(this.socketTimer); clearTimeout(this.watchdog);
      window.removeEventListener("focus", this.onFocus);
      window.removeEventListener("online", this.onFocus);
      window.removeEventListener("offline", this.onOffline);
      window.removeEventListener("pagehide", this.onPageHide);
      document.removeEventListener("visibilitychange", this.onVisible);
      this.socket?.off("connect", this.onFocus);
      this.socket?.off("disconnect", this.onOffline);
    },
    refresh(cause) {
      if (this.disposed || document.hidden || this.state === "denied") return;
      if (this.inFlight) {if (cause !== "timer" && cause !== 'startup') this.queued = true; return;}
      if (!navigator.onLine || this.socket?.disconnected) {this.onOffline(); return;}
      this.inFlight = true;
      this.noticeReading = this.noticeRequested && (!['timer', 'list', 'calendar'].includes(cause) || this.state === 'stale'
        || !this.notice || this.notice.status === 'failed');
      const sequence = this.sequence + 1;
      this.watchdog = setTimeout(() => {
        if (this.sequence !== sequence || this.disposed) return;
        this.inFlight = false; this.noticeReading = false; this.state = "stale"; this.blockMutation(true);
        this.invalidateCalendarRead();
        this.finishListRead();
        this.failPresentation('REFRESH_TIMEOUT');
      }, 15000);
      this.$emit("refresh", {sequence: ++this.sequence, readVersion: this.snapshot?.readVersion, retry: this.state === "stale",
        checkNotice: this.noticeReading});
    },
    acknowledge(sequence, reply) {
      if (this.disposed || sequence !== this.sequence || !this.inFlight) return;
      clearTimeout(this.watchdog);
      this.inFlight = false; this.noticeReading = false; this.state = reply.status;
      this.blockMutation(reply.status !== "ok");
      if (reply.status === "denied") {
        this.deny(); return;
      }
      if (reply.status !== 'ok') {
        this.invalidateCalendarRead();
        this.failPresentation('STALE');
      }
      if (reply.status === "ok") {
        if (reply.changed && this.home && !reply.snapshot.membershipActive) {
          this.retainedNotes = []; this.concernDetail = '';
          if (this.concern) this.closeConcern();
        } else if (reply.changed && this.concern && this.concern.status !== 'changed') this.checkConcern();
        if (reply.changed || (this.noticeRequested && reply.notice)) {this.caption = ''; this.captionNotice = '';}
        this.snapshot = reply.changed && this.home ? reply.snapshot : {...this.snapshot, ...reply.snapshot};
        if (reply.notice) this.notice = reply.notice;
        else if (this.noticeRequested && reply.changed) this.notice = {status: 'failed'};
        this.checkedAt = new Date().toISOString();
        if (this.dutyView === 'calendar' && (reply.changed || ['stale', 'syncing'].includes(this.calendarState))) this.refreshCalendar();
        if (this.presentation) this.$nextTick(() => {
          if (!this.disposed && sequence === this.sequence && this.state === 'ok') window.__syMemberPresentation?.verified(this, sequence);
        });
      }
      if (this.listRead && sequence >= this.listRead.sequence) this.finishListRead();
      if (this.queued) {this.queued = false; this.$nextTick(() => this.refresh("queued"));}
    },
    blockMutation(blocked) {
      if (this.home) return;
      const root = this.$el.closest(".member-surface");
      const submit = root?.querySelector('[data-testid="exchange-submit"]');
      if (submit && blocked) {
        if (!this.blockedButton) this.blockedButton = {node: submit, wasDisabled: submit.disabled};
        submit.setAttribute("disabled", "");
      } else if (this.blockedButton) {
        // The server may keep the same enabled prop, so Vue need not patch a
        // DOM attribute added during disconnection. Release only our own lock.
        if (!this.blockedButton.wasDisabled) this.blockedButton.node.removeAttribute("disabled");
        this.blockedButton = null;
      }
      // Keep fields mounted and editable, but hide stale review/consent controls.
      for (const selector of ['[data-testid="exchange-preview"]', '[data-testid="exchange-consent"]']) {
        const node = root?.querySelector(selector);
        if (node) node.style.visibility = blocked ? "hidden" : "";
      }
    },
    href(duty, cover = false) {
      return (cover === "oneway" ? "/members/cover/new?" : cover ? "/members/reciprocal/new?" : "/members/exchanges/new?") + new URLSearchParams({
        publication: duty.scheduleId, date: duty.date, post: duty.post, index: duty.seatIndex, version: duty.version});
    },
    cell(row, date) {return displayedRoster(this)?.cells.find(c => c.date === date && c.post === row.post && c.seatIndex === row.seatIndex);},
    trackRosterWidth(grid, dates, initialDay) {
      if (dates.length < 2) return;
      // Preserve the date across the compact / full-week transition. Resizing
      // can reset scrollLeft to zero before the browser delivers the resize.
      this.rosterObserver = new ResizeObserver(() => {
        if (grid.clientWidth === this.rosterWidth) return;
        this.rosterWidth = grid.clientWidth;
        this.showRosterDay(grid, dates, dates.includes(this.rosterDate) ? this.rosterDate : initialDay);
      });
      this.rosterWidth = null;
      this.rosterObserver.observe(grid);
    },
    showRosterDay(grid, dates, day) {
      if (!this.$refs.rosterDays?.offsetWidth) return;
      const index = dates.indexOf(day);
      this.selectRosterDay(day, index);
      grid.scrollLeft = (grid.scrollWidth - grid.clientWidth) * index / (dates.length - 1);
    },
    selectRosterDay(day, index) {
      this.rosterDate = day;
      const strip = this.$refs.rosterDays;
      const item = strip.children[index];
      const start = item.offsetLeft - 4;
      const end = item.offsetLeft + item.offsetWidth + 4;
      if (start < strip.scrollLeft) strip.scrollLeft = start;
      else if (end > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = end - strip.clientWidth;
    },
    readRosterDay(grid, dates) {
      const range = grid.scrollWidth - grid.clientWidth;
      if (range <= 0 || grid.clientWidth !== this.rosterWidth || !this.$refs.rosterDays?.offsetWidth) return;
      const index = Math.round(grid.scrollLeft * (dates.length - 1) / range);
      if (dates[index] && dates[index] !== this.rosterDate) this.selectRosterDay(dates[index], index);
    },
    prepareCaption() {
      if (this.state !== 'ok' || !this.snapshot.referenceTime) return;
      const roster = displayedRoster(this);
      if (!roster) return;
      this.captionNotice = '';
      const title = roster.version > 1 ? this.labels.captionUpdated
        : this.noticeRequested ? this.labels.noticeRoster : this.labels.roster;
      const firstIssue = roster.version === 1 && roster.cells.some(c =>
        c.state === 'assigned' && c.date > this.snapshot.referenceTime.slice(0, 10));
      const instructions = firstIssue ? '\n\n' + this.labels.captionPolicy : '';
      const link = this.shareOrigin && roster.scheduleId
        ? `\n${this.shareOrigin}/members?publication=${encodeURIComponent(roster.scheduleId)}` : '';
      this.caption = `${title}\n${dutyPeriodText(roster.dates, this.labels.locale).replaceAll(' · ', '\n')}\nv${roster.version} · ${this.labels.captionSnapshot}: ${referenceTimeText(this.snapshot.referenceTime, this.labels.locale)}${instructions}${link}`;
    },
    toggleCaption() {
      if (this.caption) {
        this.caption = this.captionNotice = '';
        return;
      }
      this.prepareCaption();
      this.$nextTick(() => {
        const field = this.$refs.caption;
        if (!field) return;
        field.style.height = (field.scrollHeight + field.offsetHeight - field.clientHeight) + 'px';
        this.$refs.message.scrollIntoView({block: 'nearest'});
      });
    },
    async copyCaption() {
      if (!this.caption || this.state !== 'ok' || !displayedRoster(this)) return;
      const message = this.caption;
      try {
        await navigator.clipboard.writeText(message);
        if (this.caption === message) this.captionNotice = this.labels.captionCopied;
      } catch {
        if (this.caption !== message) return;
        this.captionNotice = this.labels.captionCopyFailed;
        this.$nextTick(() => {
          this.$refs.caption?.focus();
          this.$refs.caption?.select();
          this.$refs.message?.scrollIntoView({block: 'nearest'});
        });
      }
    },
    cellText(row, date) {
      const c = this.cell(row, date);
      if (c?.state === 'assigned') return c.name + (c.exception ? ' *' : '');
      return ({vacant: 'Vacant', business_closed: 'Closed', unavailable: 'Unavailable'})[c?.state] || '';
    },
    cellContext(row, date) {
      const c = this.cell(row, date);
      if (!row.variableContext || !c?.context || c.state === 'not_applicable' || c.state === 'day_closed') return '';
      return `${c.context.displayLabel} · ${c.context.serviceStart}–${c.context.serviceEnd}`;
    },
  },
  render() {
    const {h} = Vue;
    if (this.presentation && this.presentationDiscarded) return h('section', {class: 'member-live', 'data-testid': 'member-live'});
    const {labels: l, snapshot: s, state} = this;
    const p = (text, props = {}) => h('p', props, text);
    const a = (href, text, props = {}) => h('a', {href, ...props}, text);
    const button = (text, onClick, props = {}) => h('button', {type: 'button', onClick, ...props}, text);
    const roster = displayedRoster(this);
    const today = s?.referenceTime?.slice(0, 10);
    const dates = roster?.dates || [];
    const selectedDay = dates.includes(this.rosterDate) ? this.rosterDate : dates.includes(today) ? today : dates[0];
    const closedDates = new Set();
    const emptyNotice = this.noticeRequested && this.notice?.status === 'empty';
    if (roster && (this.rosterOpen || emptyNotice)) {
      for (const cell of roster.cells) if (cell.state === 'day_closed') closedDates.add(cell.date);
    }
    const allClosed = dates.length > 0 && dates.every(date => closedDates.has(date));
    const firstRow = this.rosterOpen && roster?.rows[0];
    const commonTime = firstRow?.serviceStart && firstRow.serviceEnd && roster.rows.every(row =>
      !row.variableContext && row.serviceStart === firstRow.serviceStart && row.serviceEnd === firstRow.serviceEnd)
      ? `${firstRow.serviceStart}–${firstRow.serviceEnd}` : null;
    const sameRoster = (d, r) => r && d.scheduleId === r.scheduleId && d.version === r.version;
    const noticeRoster = this.noticeRequested && !this.listRead && state === 'ok' ? this.notice : null;
    const dutiesIdentifyRoster = roster && this.visibleDuties.length && this.visibleDuties.every(d => sameRoster(d, roster));
    const currentHome = state === 'ok' && this.home && !this.noticeRequested && s?.membershipActive;
    const team = currentHome ? s.dutyDistribution : null;
    const prompt = currentHome && (s.nextReply || s.checkingReply);
    const hasOtherDuties = this.dutyView === 'list' && !this.listRead && !this.noticeRequested
      && s?.ownDuties?.length > (this.next ? 1 : 0);
    const noticeProblem = this.noticeRequested && (state === 'stale' || this.notice?.status === 'failed');
    const offline = noticeProblem && (!navigator.onLine || this.socket?.disconnected);
    const noticeEnded = ['withdrawn', 'unavailable'].includes(noticeRoster?.status);
    const showDutyViews = !noticeProblem && !noticeEnded && !(emptyNotice && roster);
    const noticeMessage = noticeProblem
      ? (offline ? l.noticeOffline : this.noticeReading ? l.homeChecking : l.relatedFailed)
      : ({empty: allClosed ? l.relatedClosed : l.relatedEmpty, unavailable: l.relatedUnavailable})[noticeRoster?.status];
    const checkingLabel = this.home ? l.homeChecking : l.checking;
    const checkedLabel = this.home ? l.homeChecked : l.checked;
    const compact = this.shellNavigation && !this.presentation && !!s && state === 'ok';
    const displayTime = s?.referenceTime || (compact ? this.checkedAt : null);
    const checkedAt = displayTime ? referenceTimeText(displayTime, l.locale)
      : this.presentation ? l.unknownTime : clientCheckTime(this.checkedAt);
    const children = [
      noticeProblem ? null : h('div', {class: ['member-live-toolbar', {'member-quick-refresh': compact}]}, [
        button(compact ? h('svg', {width: 19, height: 19, viewBox: '0 0 24 24', 'aria-hidden': 'true',
          fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round'},
          [h('path', {d: 'M20 11a8 8 0 1 0-2 6M20 5v6h-6'})]) : this.home ? l.homeRefresh : l.refresh,
          () => {if (!this.inFlight) this.refresh('manual');},
          {disabled: state === 'denied', 'aria-disabled': this.inFlight ? 'true' : null, 'data-testid': 'member-refresh',
           'aria-label': compact ? l.homeRefresh : null, title: compact ? l.homeRefresh : null}),
        h('span', {class: 'member-live-muted member-read-status', role: 'status', title: compact ? checkedAt : null}, this.inFlight ? checkingLabel
          : state === 'ok' ? `${checkedLabel} · ${compact ? checkedAt.split(' · ').at(-1) : checkedAt}` : ''),
      ]),
      state === 'stale' && !noticeProblem ? p(this.home ? l.homeStale : l.stale, {role: 'status', 'data-testid': 'member-stale'}) : null,
      state === 'denied' ? h('div', {role: 'alert', 'data-testid': 'member-denied'}, [l.denied, ' ', a('/auth/member', l.signIn)]) : null,
    ];
    if (this.presentation && this.home && s && state === 'ok') children.push(
      h('div', {class: 'member-b-status', role: 'status'}, [
        h('span', {class: 'member-b-reserve', 'aria-hidden': 'true'}, l.presentationPending),
        h('span', l.presentationReady),
      ]),
    );
    if (this.home && s) children.push(
      h('div', {class: 'member-live-links'}, [
        p(s.name),
        a('/members/notifications', s.unreadCount ? `${l.notifications} · ${s.unreadCount} ${l.unread}` : l.notifications, {'data-testid': 'member-notifications'}),
      ]),
      !s.membershipActive ? p(s.membershipMessage || l.departed, {role: 'status'}) : null,
      prompt ? replyPrompt(prompt, l, s.referenceTime, s.posts, !s.nextReply) : null,
      h('div', {class: 'member-task-grid'}, [
      s.membershipMessage && !this.noticeRequested && !this.retainedNotes.length ? null : h('div', {class: 'member-task-main'}, [
      ...(state === 'ok' ? this.retainedNotes.map(note => this.originalNote(note, true)) : []),
      this.noticeRequested ? h('section', {class: 'trial-notice-context', 'data-testid': 'trial-notice-duty-context'}, [
        h('h2', {tabindex: '-1'}, l.relatedDuty),
        !noticeProblem && noticeRoster?.version && noticeRoster.status !== 'unavailable' ? p([
          ...dutyPeriodText(noticeRoster.dates, l.locale).split(' · ').map(part => h('span', part)),
          noticeEnded ? h('span', {class: 'member-notice-withdrawn', role: 'status', 'data-testid': 'notice-duty-status'},
            [l.relatedWithdrawn, h('span', `v${noticeRoster.version}`)])
            : h('span', `${l.version} v${noticeRoster.version}`),
        ], {class: 'member-notice-period', 'data-testid': 'notice-duty-version'}) : null,
        noticeMessage ? p(noticeMessage, {role: 'status',
          'data-testid': state === 'stale' ? 'member-stale' : 'notice-duty-status'}) : null,
        noticeProblem && !offline ? button(l.noticeRetry, () => this.refresh('notice'),
          {disabled: this.inFlight, 'data-testid': 'notice-duty-retry'}) : null,
        noticeEnded ? a('/members', l.backToDuties, {class: 'member-notice-home', 'data-testid': 'notice-duty-home'}) : null,
      ]) : null,
      !showDutyViews ? null : h('div', {class: 'member-duty-views'}, [
        this.noticeRequested || this.dutyView === 'calendar' ? null : h('h2', {'data-testid': 'member-next-duty'},
          hasOtherDuties && this.dutiesOpen ? (compact && this.next && s.ownDuties.every(
            d => d.date + 'T' + d.serviceEnd > s.referenceTime.slice(0, 16)) ? l.upcoming : l.allDutyHeading)
            : this.next && this.next.date + 'T' + this.next.serviceStart <= s.referenceTime.slice(0, 16) ? l.inProgress : l.next),
        h('div', {class: 'member-live-links member-view-switch', role: 'group', 'aria-label': l.dutyView}, [
          button(l.listView, () => this.selectDutyView('list'), {'aria-pressed': this.dutyView === 'list', 'data-testid': 'member-duty-list-view'}),
          button(l.calendarView, () => this.selectDutyView('calendar'), {'aria-pressed': this.dutyView === 'calendar', 'data-testid': 'member-duty-calendar-view'}),
        ]),
      ]),
      this.listRead || this.noticeRequested || this.dutyView === 'calendar' || state !== 'ok' ? null : !s.referenceTime ? p(l.unknownTime, {role: 'status'}) : !this.next ? p(
        s.ownDuties.length ? (this.dutiesOpen || this.dutyView === "calendar" ? l.empty : l.emptyCollapsed)
          : s.latestPublishedRoster ? l.noAssigned : l.noPublished,
        {'data-testid': 'member-empty'}) : null,
      this.listRead ? p(l.homeChecking, {role: 'status', 'data-testid': 'member-list-checking'}) : null,
      ...this.visibleDuties.map(d => {
        const whenAndWhere = h('span', {class: 'member-duty-info'}, [
          h('span', {class: 'member-duty-when'}, [
            h('time', {datetime: d.date}, dutyWeekday(d.date, state === 'ok' ? s.referenceTime : null, l.locale)),
            h('strong', [h('span', {class: 'member-duty-date'}, dutyDateText(d.date, l.locale)), h('span', {class: 'member-duty-divider'}, ' · '),
              h('span', {class: 'member-duty-hours'}, d.serviceStart + '–' + d.serviceEnd)]),
          ]),
          h('span', {class: 'member-duty-place'}, [
            h('span', `${serviceLabel(d, s.posts, this.labels.locale)} · ${d.room || '—'}${this.noticeRequested ? ' · ' + l.calendarSeat + '\u00a0' + d.seatIndex : ''}`),
            sameRoster(d, noticeRoster) ? null : h('span', {class: 'member-live-muted'}, `${l.version} v${d.version}`),
          ]),
        ]);
        const offerChange = state === 'ok' && d.canSwap && !d.reservation && !this.presentation;
        const actions = this.dutyActions(d);
        return h('article', {key: d.scheduleId + d.seat, 'data-testid': 'member-duty', class: 'member-live-duty',
          'data-seat': d.seat, 'data-publication': d.scheduleId, 'data-notice-match': d.scheduleId === this.noticePublication ? 'true' : null}, [
          offerChange ? h('details', {class: 'member-change-options', 'data-testid': 'member-change-options'}, [
            h('summary', [whenAndWhere, h('span', {class: 'member-change-label'}, l.changeDuty)]), actions,
          ]) : whenAndWhere,
          this.noticeRequested ? h('div', {class: 'member-notice-links'}, [
            button(l.viewCalendarDay, () => this.viewDutyDate(d), {class: 'member-duty-help-link',
              'data-testid': 'notice-duty-calendar', 'data-seat': d.seat,
              'aria-label': `${l.viewCalendarDay} · ${dutyDateText(d.date, l.locale)} · ${d.serviceStart}`}),
            this.concernButton(d),
          ]) : this.concernButton(d),
          dutyException(d, l),
          ...externalDutyMessages(d, l, p),
          offerChange ? null : actions,
        ]);
      }),
      hasOtherDuties ? button(this.dutiesOpen ? l.nextOnly : l.allDuties, () => {this.dutiesOpen = !this.dutiesOpen;}, {'aria-expanded': this.dutiesOpen, 'data-testid': 'member-all-duties'}) : null,
      showDutyViews && this.dutyView === 'calendar' ? this.renderCalendar() : null,
      showDutyViews && (this.noticeRequested ? this.notice?.duties : s.ownDuties)?.length > 0
        && s.blockers.some(b => b.code === 'EXCHANGE_POLICY_REQUIRED') ? p(l.policy, {role: 'status'}) : null,
      ]),
      team ? teamDistribution(team, l) : null,
      roster ? h('div', {class: 'member-roster-preview', 'data-testid': 'member-latest-roster'}, [
        sameRoster(roster, noticeRoster) ? null : p(dutyPeriodText(roster.dates, l.locale)
          + (dutiesIdentifyRoster ? '' : ` · ${l.version} v${roster.version}`),
          {class: 'member-live-muted', 'data-testid': 'member-roster-period'}),
        h('details', {open: this.rosterOpen, onToggle: event => {this.rosterOpen = event.target.open;}}, [
          h('summary', this.noticeRequested ? l.viewNoticeRoster : l.viewRoster),
          p(l.distribution, {class: 'member-live-muted', 'data-testid': 'regular-distribution-policy'}),
          commonTime && !allClosed ? h('p', {class: 'member-roster-time'},
            (closedDates.size ? 'Service time on open days ' : 'Service time ') + commonTime) : null,
          this.rosterOpen && dates.length > 1 ? h('div', {ref: 'rosterDays', class: 'member-roster-days', role: 'group', 'aria-label': l.date},
            dates.map(date => {
              const label = rosterDay(date);
              const closed = closedDates.has(date);
              return button([h('span', label.slice(0, 3)), h('strong', label.split(' ')[1]),
                closed ? h('small', 'Closed') : null], () => this.showRosterDay(this.$refs.rosterGrid, dates, date), {
                  key: date, 'aria-label': closed ? label + ' · Closed all day' : label, 'aria-pressed': selectedDay === date,
                  'aria-current': date === today ? 'date' : null, 'data-roster-date': date});
            })) : null,
          this.rosterOpen ? h('div', {
            class: 'member-live-table', ref: 'rosterGrid', key: roster.scheduleId + dates.join(), tabindex: '0',
            'aria-label': this.noticeRequested ? l.noticeRoster : l.roster,
            onVnodeMounted: ({el}) => this.trackRosterWidth(el, dates, selectedDay),
            onVnodeBeforeUnmount: () => this.rosterObserver?.disconnect(),
            onScroll: event => this.readRosterDay(event.currentTarget, dates),
          }, [
            h('table', [
              h('caption', `Version v${roster.version}`),
              h('thead', [h('tr', [h('th', {scope: 'col'}, [h('span', 'Duty / Location')]), ...dates.map(date =>
                h('th', {key: date, scope: 'col', style: 'white-space: pre-line'}, [
                  h('span', rosterDay(date).replace(' ', '\n') + (closedDates.has(date) ? '\nClosed all day' : '')),
                ]))])]),
              h('tbody', roster.rows.map(row => h('tr', {key: row.post + row.seatIndex}, [
                h('th', {scope: 'row'}, row.variableContext ? (row.postLabel || s.posts[row.post]) :
                  commonTime || allClosed ? [row.displayLabel] : [row.displayLabel, h('br'), `${row.serviceStart}–${row.serviceEnd}`]),
                ...roster.dates.map(date => h('td', {key: date, 'aria-label': this.cell(row, date)?.state === 'day_closed' ? 'Closed all day' : null}, [
                  this.cellText(row, date), this.cellContext(row, date) ? h('small', {class: 'member-live-muted', style: 'display:block'}, this.cellContext(row, date)) : null,
                ])),
              ]))),
            ]),
          ]) : null,
          s.head ? button(l.shareRoster, () => this.$emit('share_roster', [roster.scheduleId, roster.version]),
            {disabled: state !== 'ok', 'data-testid': 'head-share-image'}) :
            h('div', {ref: 'message', class: 'member-group-message'}, [
              button(this.caption ? l.hideCaption : l.caption, this.toggleCaption, {
                'aria-expanded': !!this.caption, disabled: !this.caption && (state !== 'ok' || !s.referenceTime),
                'data-testid': 'group-caption-prepare'}),
              this.caption ? button(l.captionCopy, this.copyCaption, {disabled: state !== 'ok', 'data-testid': 'group-caption-copy'}) : null,
              this.caption ? h('span', {role: 'status'}, this.captionNotice) : null,
              this.caption ? h('textarea', {ref: 'caption', 'aria-label': l.groupMessage, value: this.caption,
                readonly: true, rows: 5, 'data-testid': 'group-caption-text'}) : null,
            ]),
        ]),
      ]) : !this.noticeRequested && s.ownDuties.length ? h('div', {class: 'member-roster-preview'}, [h('h2', l.roster), p(l.noRoster)]) : null,
      !this.shellNavigation && (s.membershipActive || s.requests.length) ? h('section', {class: 'member-task-rail trial-member-secondary member-activity', 'aria-label': l.requests}, [
        s.requests.length ? h('details', {'data-testid': 'member-request-progress'}, [
          h('summary', `${l.requestProgress} (${s.requests.length})`),
          h('ul', s.requests.map(r => h('li', {key: r.type + r.id}, [
            a(r.href, `${r.type === 'exchange' ? l.requestExchange : l.requestAvailability} · ${s.requestLabels[r.id]}`),
          ]))),
        ]) : null,
        s.membershipActive ? h('nav', {class: 'sy-page-shortcuts', 'aria-label': l.dutyShortcuts}, [
          a('/members/exchanges', l.exchangeRequests),
          a('/members/reciprocal', l.obligations, {'data-testid': 'member-obligations'}),
          a('/members/availability', l.availability),
        ]) : null,
        s.head && !this.trialNavigation ? h('nav', {class: 'sy-page-shortcuts', 'aria-label': l.head}, [
          a('/members/head', l.head), a('/members/head/exchanges', l.headReviews), a('/members/head/reciprocal', l.headObligations),
        ]) : null,
      ]) : null,
      this.shellNavigation ? null : h('section', {class: 'member-task-rail trial-member-secondary', 'data-testid': 'member-other-tasks'}, [
        h('h2', l.otherTasks),
        h('nav', {class: 'sy-page-shortcuts', 'aria-label': l.otherTasks}, [
          a('/members/security', l.security, {'data-testid': 'member-security'}),
          a('/members/devotional', l.reading, {'data-testid': 'optional-reading'}),
        ]),
      ]),
      ]),
    );
    if (this.home && s && this.concern) children.push(this.renderConcern());
    return h('section', {class: this.trialNavigation ? 'member-live trial-member-home' : 'member-live', 'data-testid': 'member-live',
      'data-live-state': state, 'data-live-sequence': this.sequence,
      'data-live-in-flight': this.inFlight ? 'true' : 'false'}, children);
  },
};
