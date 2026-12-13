/** Browser-only projection of one already decrypted, validated snapshot.
 * Kept self-contained because worker.js embeds this function in its existing
 * viewer script. No network, persistence, policy decisions or extra runtime.
 */
export function createRosterReader(root) {
  const document = root.ownerDocument;
  const window = document.defaultView;
  const controls = root.querySelector('#rosterControls');
  const dailyButton = root.querySelector('#rosterDailyButton');
  const weeklyButton = root.querySelector('#rosterWeeklyButton');
  const dates = root.querySelector('#rosterDays');
  const daily = root.querySelector('#rosterDayView');
  const dailyHeading = root.querySelector('#rosterSelectedDay');
  const dailyRows = root.querySelector('#rosterDayRows');
  const weekly = root.querySelector('#rosterWeekView');
  const table = root.querySelector('#rosterTable');
  let snapshot = null;
  let mode = window.matchMedia('(max-width: 767px)').matches ? 'day' : 'week';
  let selected = 0;
  let printing = false;

  function text(tag, className, value) {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = String(value ?? '');
    return node;
  }

  function position(node, row, context) {
    if (context) row = {...row, ...context, dutyTime: context.serviceTime};
    node.append(text('span', '', row.labelZh || row.postCode));
    node.append(text('span', 'duty-en', row.labelEn));
    if (row.dutyTime?.start && row.dutyTime?.end) {
      node.append(text('span', 'duty-time', row.dutyTime.start + '–' + row.dutyTime.end));
    }
  }

  function assignment(node, cell, day) {
    if (cell?.state === 'not_applicable') {
      node.classList.add('cell--not-applicable');
    } else if (day.state === 'day_closed' || cell?.state === 'day_closed') {
      node.classList.add('cell--day-closed');
      node.append(text('span', 'cell-status', '全天不開放 · Closed all day'));
    } else if (cell?.status === 'assigned' && cell.nameZh) {
      node.append(text('span', 'prefect-name', cell.nameZh));
      if (cell.occupancyException === true || cell.assignmentException === true) {
        node.append(text('span', 'cell-status', cell.occupancyException === true
          ? '行政衝突例外 · Admin conflict exception' : '行政規則例外 · Admin rule exception'));
      }
    } else if (cell?.state === 'unavailable') {
      node.classList.add('cell--closed', 'cell--unavailable');
      node.append(text('span', 'cell-status', '本週不開放 · Unavailable'));
    } else if (cell?.status === 'closed') {
      node.classList.add('cell--closed');
      node.append(text('span', 'cell-status', '不開放 · Closed'));
    } else {
      node.classList.add('cell--vacant');
      node.append(text('span', 'cell-status', '待補 · Vacancy'));
    }
  }

  function renderDay() {
    const day = snapshot.days[selected];
    dailyHeading.textContent = (day.labelZh || day.code || '') + ' · ' + day.date;
    const rows = document.createDocumentFragment();
    for (const row of snapshot.rows) {
      if (row.cells[selected]?.state === 'not_applicable') continue;
      const item = text('div', 'roster-day-row', '');
      const label = text('dt', 'roster-day-position', '');
      position(label, row, row.cells[selected]?.context);
      const value = text('dd', 'roster-day-assignment', '');
      assignment(value, row.cells[selected], day);
      item.append(label, value);
      rows.append(item);
    }
    dailyRows.replaceChildren(rows);
    for (const button of dates.children) {
      button.setAttribute('aria-pressed', String(Number(button.dataset.day) === selected));
    }
  }

  function renderWeek() {
    if (table.tBodies.length) return;
    const caption = text('caption', 'sr-only', '導學風紀每週值班表 · Weekly Study Prefect Duty Roster');
    const head = document.createElement('thead');
    const headingRow = document.createElement('tr');
    const dutyHeading = text('th', '', '值班位置');
    dutyHeading.scope = 'col';
    dutyHeading.append(text('span', 'day-en', 'Duty position'));
    headingRow.append(dutyHeading);
    for (const day of snapshot.days) {
      const heading = text('th', '', day.labelZh || day.code);
      heading.scope = 'col';
      heading.append(text('span', 'day-en', day.labelEn));
      heading.append(text('span', 'day-date', day.date));
      if (day.state === 'day_closed') {
        heading.classList.add('cell--day-closed');
        heading.append(text('span', 'cell-status', '全天不開放 · Closed all day'));
      }
      headingRow.append(heading);
    }
    head.append(headingRow);
    const body = document.createElement('tbody');
    for (const row of snapshot.rows) {
      const varying = row.cells.some(cell => cell.context && (
        cell.context.labelEn !== row.labelEn || cell.context.serviceTime?.start !== row.dutyTime?.start
        || cell.context.serviceTime?.end !== row.dutyTime?.end));
      const item = document.createElement('tr');
      const heading = text('th', '', '');
      heading.scope = 'row';
      if (varying) {
        const names = [...new Set(row.cells.map(cell => cell.context?.businessName).filter(Boolean))];
        position(heading, {...row, labelZh: names.join(' / ') || row.labelZh, labelEn: '', dutyTime: null});
      } else position(heading, row);
      item.append(heading);
      row.cells.forEach((cell, index) => {
        const value = document.createElement('td');
        assignment(value, cell, snapshot.days[index]);
        if (varying && cell.context && cell.state !== 'not_applicable') {
          const context = cell.context;
          value.append(text('span', 'duty-time', context.labelEn || context.labelZh));
          value.append(text('span', 'duty-time', context.serviceTime.start + '–' + context.serviceTime.end));
        }
        item.append(value);
      });
      body.append(item);
    }
    table.replaceChildren(caption, head, body);
  }

  function updateView() {
    if (!snapshot) return;
    const byDay = mode === 'day';
    dailyButton.setAttribute('aria-pressed', String(byDay));
    weeklyButton.setAttribute('aria-pressed', String(!byDay));
    dates.hidden = !byDay;
    daily.hidden = !byDay;
    weekly.hidden = byDay;
    if (byDay) {
      renderDay();
      if (!printing) table.replaceChildren();
    } else {
      dailyRows.replaceChildren();
      renderWeek();
    }
  }

  dailyButton.addEventListener('click', () => { mode = 'day'; updateView(); });
  weeklyButton.addEventListener('click', () => { mode = 'week'; updateView(); });
  dates.addEventListener('click', event => {
    const button = event.target.closest('button[data-day]');
    if (!snapshot || !button || !dates.contains(button)) return;
    const index = Number(button.dataset.day);
    if (!Number.isInteger(index) || index < 0 || index >= snapshot.days.length) return;
    selected = index;
    renderDay();
  });
  window.addEventListener('beforeprint', () => {
    printing = true;
    if (snapshot) renderWeek();
  });
  window.addEventListener('afterprint', () => {
    printing = false;
    if (snapshot) updateView();
  });

  return {
    render(value) {
      snapshot = value;
      selected = Math.min(selected, value.days.length - 1);
      table.replaceChildren();
      dates.replaceChildren();
      value.days.forEach((day, index) => {
        const button = text('button', 'roster-day-button', '');
        button.type = 'button';
        button.dataset.day = String(index);
        button.setAttribute('aria-controls', 'rosterDayView');
        button.setAttribute('aria-label', (day.labelZh || day.code || '') + ' · ' + day.date + ' · ' + (day.labelEn || ''));
        button.append(text('span', '', day.labelZh || day.code));
        button.append(text('span', 'roster-day-date', String(day.date).slice(5)));
        dates.append(button);
      });
      controls.hidden = false;
      updateView();
    },
    clear() {
      snapshot = null;
      controls.hidden = true;
      daily.hidden = true;
      weekly.hidden = true;
      dailyHeading.textContent = '';
      dailyRows.replaceChildren();
      table.replaceChildren();
      dates.replaceChildren();
    },
  };
}
