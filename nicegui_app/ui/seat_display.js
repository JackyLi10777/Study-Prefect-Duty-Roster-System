export default {
  props: {initial: Array, labels: Object},
  emits: ["seat-display-change"],
  data() {
    return {rows: this.initial.map((value, key) => ({key, value: [...value]})), next: this.initial.length};
  },
  computed: {
    definition() {return JSON.stringify(this.rows.map(({value}) => [value[0] === '' ? null : Number(value[0]), value[1] || null, value[2] || null]));},
  },
  methods: {
    changed() {
      this.$emit("seat-display-change");
      this.$refs.snapshot.dispatchEvent(new Event("change", {bubbles: true}));
    },
    add() {
      if (this.rows.length >= 20) return;
      const taken = new Set(this.rows.map(row => Number(row.value[0])));
      const seat = Array.from({length: 20}, (_, index) => index + 1).find(value => !taken.has(value));
      this.rows.push({key: this.next++, value: [seat, "", ""]});
      this.changed();
    },
    remove(key) {
      this.rows = this.rows.filter(row => row.key !== key);
      this.changed();
    },
  },
  template: `<div>
    <input ref="snapshot" type="hidden" :value="definition">
    <details>
      <summary class="q-py-sm">{{labels.title}} · {{rows.length}}</summary>
      <p class="text-caption">{{labels.help}}</p>
      <div v-for="row in rows" :key="row.key" class="row q-col-gutter-sm items-end q-mb-md">
        <label class="col-12 col-sm-2">{{labels.seat}}
          <input class="sy-native-select w-full" type="number" min="1" max="20" step="1" v-model="row.value[0]" @input="changed">
        </label>
        <label class="col-12 col-sm">{{labels.name}}
          <input class="sy-native-select w-full" maxlength="80" v-model="row.value[1]" @input="changed">
        </label>
        <label class="col-12 col-sm">{{labels.location}}
          <input class="sy-native-select w-full" maxlength="80" v-model="row.value[2]" @input="changed">
        </label>
        <q-btn flat :label="labels.remove" @click="remove(row.key)" type="button"/>
      </div>
      <q-btn outline :label="labels.add" :disable="rows.length >= 20" @click="add" type="button"/>
    </details>
  </div>`,
};
