export default {
  props: {rows: Array, people: Array, labels: Object, busy: Boolean},
  data() { return {values: this.rows.map(row => ({...row, mode: row.mode, person: row.person}))}; },
  computed: {
    snapshot() { return JSON.stringify(this.values.map(row => [row.key, row.mode, row.person])); },
    dirty() { return this.values.some((row, index) => row.mode !== this.rows[index].mode || row.person !== this.rows[index].person); },
  },
  template: `<fieldset :disabled="busy" data-testid="daily-assist-controls" style="border:0;padding:0;margin:0;min-width:0;width:100%">
    <legend class="sr-only">{{labels.title}}</legend>
    <input type="hidden" data-daily-assist :value="snapshot">
    <p role="status" aria-live="polite" data-testid="daily-assist-dirty">{{dirty ? labels.unsaved : labels.original}}</p>
    <div v-for="row in values" :key="row.key" :data-daily-seat="row.key" style="border-bottom:1px solid var(--sy-border);padding:.75rem 0;overflow-wrap:anywhere">
      <p class="font-semibold">{{row.title}}</p>
      <p>{{row.actual}}</p>
      <p v-if="row.inactive" role="note">{{labels.inactive}}</p>
      <p v-if="row.history" role="note">{{row.history}} <span v-if="row.historyName">{{row.historyName}}</span></p>
      <label style="display:block">{{labels.mode}}
        <select v-model="row.mode" data-daily-mode class="sy-native-select" style="width:100%;min-height:44px;font-size:16px">
          <option value="inherit">{{labels.inherit}}</option>
          <option value="random" :disabled="row.inactive">{{labels.random}}</option>
          <option value="fixed" :disabled="row.inactive">{{labels.fixed}}</option>
          <option v-if="row.mode === 'superseded' || row.history" value="superseded" disabled>{{labels.superseded}}</option>
        </select>
      </label>
      <label v-if="row.mode === 'fixed'" style="display:block">{{labels.person}}
        <select v-model="row.person" data-daily-person class="sy-native-select" :disabled="row.inactive" style="width:100%;min-height:44px;font-size:16px">
          <option value="">{{labels.choose}}</option>
          <option v-if="row.person && !people.some(p => p.value === row.person)" :value="row.person">{{labels.invalid}}</option>
          <option v-for="person in people" :key="person.value" :value="person.value">{{person.label}}</option>
        </select>
      </label>
      <p v-if="row.mode === 'fixed' && !people.length" role="alert">{{labels.none}}</p>
    </div>
  </fieldset>`,
};
