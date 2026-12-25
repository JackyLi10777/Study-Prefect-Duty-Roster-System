export default {
  props: {rows: Array, people: Array, period: String, pending: Boolean, labels: Object, busy: Boolean},
  data() { return {values: this.rows.map(row => ({...row, mode: row.mode, person: row.person}))}; },
  computed: {
    snapshot() { return JSON.stringify(this.values.map(row => [row.key, row.mode, row.person])); },
    dirty() { return this.values.some((row, index) => row.mode !== this.rows[index].mode || row.person !== this.rows[index].person); },
  },
  template: `<fieldset :disabled="busy && !pending" data-testid="daily-assist-controls" style="border:0;padding:0;margin:0;min-width:0;width:100%">
    <legend class="sr-only">{{labels.title}}</legend>
    <input type="hidden" data-daily-assist :value="snapshot">
    <div class="sy-daily-heading">
      <span>{{period}}</span>
      <span role="status" aria-live="polite" data-testid="daily-assist-dirty">{{pending ? labels.submitted : dirty ? labels.unsaved : labels.original}}</span>
    </div>
    <template v-for="row in values" :key="row.key">
      <div class="sy-daily-line" :data-daily-seat="row.key">
        <div>
          <strong>{{row.title}}</strong>
          <div v-if="row.actual && !pending" class="sy-daily-current">{{row.actual}}</div>
        </div>
        <span v-if="pending" data-daily-submitted>{{row.mode === 'fixed' ? people.find(p => p.value === row.person)?.label || labels.invalid : labels[row.mode]}}</span>
        <div v-else class="sy-daily-fields">
          <select v-model="row.mode" data-daily-mode class="sy-native-select" :aria-label="row.title + ' · ' + labels.mode">
            <option value="inherit">{{labels.inherit}}</option>
            <option value="random" :disabled="row.inactive">{{labels.random}}</option>
            <option value="fixed" :disabled="row.inactive">{{labels.fixed}}</option>
            <option v-if="row.mode === 'superseded' || row.history" value="superseded" disabled>{{labels.superseded}}</option>
          </select>
          <select v-if="row.mode === 'fixed'" v-model="row.person" data-daily-person class="sy-native-select" :disabled="row.inactive" :aria-label="row.title + ' · ' + labels.person">
            <option value="">{{labels.choose}}</option>
            <option v-if="row.person && !people.some(p => p.value === row.person)" :value="row.person">{{labels.invalid}}</option>
            <option v-for="person in people" :key="person.value" :value="person.value">{{person.label}}</option>
          </select>
        </div>
        <div v-if="row.inactive && !pending" role="note">{{labels.inactive}}</div>
        <div v-if="row.history" role="note">{{row.history}} <span v-if="row.historyName">{{row.historyName}}</span></div>
        <div v-if="!pending && row.mode === 'fixed' && !people.length" role="alert">{{labels.none}}</div>
      </div>
    </template>
  </fieldset>`,
};
