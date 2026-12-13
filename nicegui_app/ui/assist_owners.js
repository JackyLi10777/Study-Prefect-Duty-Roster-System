export default {
  props: {initial: Array, people: Array, labels: Object, rotation: Object, allowRotation: Boolean, fridayPeople: Array, fairOrder: Array},
  emits: ["change"],
  data() {
    const priorities = this.rotation?.friday_priorities;
    const ordered = priorities?.[0] === "rotation_priority";
    return {rows: this.initial.map((value, key) => ({key, value: [...value]})), next: this.initial.length, options: this.people,
    mixed: !!this.rotation, fixed: [0,1,2,3].map(day => this.initial.find(row => row[0] === day && row[1] === 1)?.[2] || null),
    friday: [...(this.rotation?.friday_order || [])], substitute: this.rotation?.preferred_substitute || null,
    fridayOptions: this.fridayPeople || [],
    fridayMode: ordered ? "ordered" : "fair",
    priorities: [...(priorities && !ordered ? priorities : this.fairOrder || [])],
    fallbackGroups: (this.rotation?.fallback_groups || []).map((members,key) => ({key,members:[...members],query:""})),
    nextGroup: (this.rotation?.fallback_groups || []).length}; },
  computed: {
    snapshot() { return JSON.stringify(this.mixed ? this.fixed.flatMap((person,day) => person ? [[day,1,person]] : []) : this.rows.map(row => row.value)); },
    rotationSnapshot() { return JSON.stringify(this.mixed ? {friday_order:this.friday, preferred_substitute:this.substitute,
      friday_priorities: this.fridayMode === "ordered" ? ["rotation_priority"] : this.priorities,
      fallback_groups:this.fallbackGroups.map(group => [...group.members])} : null); },
    days() { return this.labels.days.map((label, value) => ({label, value})); },
  },
  methods: {
    changed() { this.$emit("change", {mixed: this.mixed}); },
    add() { if (this.rows.length < 100) { this.rows.push({key: this.next++, value: [null, null, null]}); this.changed(); } },
    remove(key) { this.rows = this.rows.filter(row => row.key !== key); this.changed(); },
    filter(value, update) { update(() => { this.options = this.people.filter(person => person.label.toLocaleLowerCase().includes(value.toLocaleLowerCase())); }); },
    filterFriday(value, update) { update(() => { this.fridayOptions = this.fridayPeople.filter(person => person.label.toLocaleLowerCase().includes(value.toLocaleLowerCase())); }); },
    personName(identity) { return this.fridayPeople.find(person => person.value === identity)?.label || this.labels.missing; },
    removeFriday(index) { this.friday.splice(index, 1); this.changed(); },
    move(index, delta, items = this.friday) {
      const target = index + delta;
      if (target < 0 || target >= items.length) return;
      [items[index], items[target]] = [items[target], items[index]];
      this.changed();
    },
    addFallback() { if (this.fallbackGroups.length < 8) {
      this.fallbackGroups.push({key:this.nextGroup++,members:[],query:""});this.changed(); } },
    removeFallback(key) { this.fallbackGroups=this.fallbackGroups.filter(group => group.key!==key);this.changed(); },
    moveFallback(index, delta) { this.move(index, delta, this.fallbackGroups); },
    filterFallback(group, value, update) { update(() => { group.query=value; }); },
    fallbackChoices(group) { const selected=new Set(this.fallbackGroups.filter(other=>other.key!==group.key).flatMap(other=>other.members));
      return this.fridayPeople.filter(person => !selected.has(person.value) && person.label.toLocaleLowerCase().includes(group.query.toLocaleLowerCase())); },
  },
  template: `<div class="w-full" data-testid="assist-owners">
    <input type="hidden" data-assist-owners :value="snapshot">
    <input v-if="allowRotation" type="hidden" data-supervisor-rotation :value="rotationSnapshot">
    <q-checkbox v-if="allowRotation" v-model="mixed" :label="labels.mixed" @update:model-value="changed" data-testid="supervisor-mixed" />
    <section v-if="mixed" class="q-gutter-y-md" data-testid="supervisor-rotation">
      <p>{{labels.scope}}</p>
      <q-select v-for="(person,day) in fixed" :key="day" v-model="fixed[day]" :options="options" emit-value map-options use-input input-debounce="0" clearable
        :label="labels.days[day]+' · '+labels.fixed" :data-testid="'supervisor-fixed-'+day" @filter="filter" @update:model-value="changed" />
      <section class="q-gutter-y-sm" data-testid="supervisor-fallback-groups">
        <h3 class="text-subtitle1 text-weight-medium q-my-none">{{labels.fallbackTitle}}</h3>
        <q-select v-model="substitute" :options="options" emit-value map-options use-input input-debounce="0" clearable :label="labels.fallback" @filter="filter" @update:model-value="changed" />
        <p class="text-caption q-my-sm">{{labels.fallbackOrder}}</p>
        <div v-for="(group,index) in fallbackGroups" :key="group.key" :data-testid="'supervisor-fallback-group-'+index" class="q-py-sm" style="border-top:1px solid var(--sy-line);min-width:0">
          <div class="row items-center no-wrap" style="min-width:0">
            <span class="col text-weight-medium">{{labels.fallbackGroup}} {{index+1}}</span>
            <q-btn flat round icon="arrow_upward" :disable="index===0" :data-testid="'supervisor-fallback-up-'+index" :aria-label="labels.up+' '+labels.fallbackGroup+' '+(index+1)" @click="moveFallback(index,-1)" style="min-height:44px;min-width:44px" />
            <q-btn flat round icon="arrow_downward" :disable="index===fallbackGroups.length-1" :data-testid="'supervisor-fallback-down-'+index" :aria-label="labels.down+' '+labels.fallbackGroup+' '+(index+1)" @click="moveFallback(index,1)" style="min-height:44px;min-width:44px" />
            <q-btn flat round icon="close" :data-testid="'supervisor-fallback-remove-'+index" :aria-label="labels.fallbackRemove+' '+(index+1)" @click="removeFallback(group.key)" style="min-height:44px;min-width:44px" />
          </div>
          <q-select v-model="group.members" :options="fallbackChoices(group)" emit-value map-options use-input multiple use-chips input-debounce="0"
            :label="labels.fallbackPeople" :hint="group.members.length ? undefined : labels.fallbackEmpty" :data-testid="'supervisor-fallback-select-'+index"
            @filter="(value,update)=>filterFallback(group,value,update)" @update:model-value="changed" />
        </div>
        <q-btn outline :label="labels.fallbackAdd" @click="addFallback" :disable="fallbackGroups.length>=8" data-testid="supervisor-fallback-add" style="min-height:44px" />
        <p class="text-caption q-my-sm">{{labels.fallbackScope}}</p>
      </section>
      <h3 class="text-subtitle1 text-weight-medium q-my-none">{{labels.fridayMode}}</h3>
      <q-btn-toggle v-model="fridayMode" :options="labels.modes" :aria-label="labels.fridayMode" spread no-caps unelevated
        toggle-color="primary" style="min-height:44px" @update:model-value="changed" data-testid="supervisor-friday-mode" />
      <template v-if="fridayMode === 'fair'">
        <p class="text-caption q-mb-xs">{{labels.ranking}}</p>
        <ol data-testid="supervisor-friday-priorities" style="padding-left:1.5rem;margin-block:0">
          <li v-for="(key,index) in priorities" :key="key">
            <div class="row items-center no-wrap">
              <span class="col" style="min-width:0;overflow-wrap:anywhere">{{labels.criteria[key]}}</span>
              <q-btn flat round icon="arrow_upward" :disable="index===0" :aria-label="labels.up+' '+labels.criteria[key]"
                @click="move(index,-1,priorities)" style="min-height:44px;min-width:44px" />
              <q-btn flat round icon="arrow_downward" :disable="index===priorities.length-1" :aria-label="labels.down+' '+labels.criteria[key]"
                @click="move(index,1,priorities)" style="min-height:44px;min-width:44px" />
            </div>
          </li>
        </ol>
      </template>
      <p v-else class="text-caption q-mb-xs">{{labels.ordered}}</p>
      <q-select v-model="friday" :options="fridayOptions" emit-value map-options use-input multiple hide-selected input-debounce="0"
        :label="labels.friday+' ('+friday.length+')'"
        @filter="filterFriday" @update:model-value="changed" data-testid="supervisor-friday" />
      <ol style="padding-left:1.5rem" data-testid="supervisor-friday-members">
        <li v-for="(person,index) in friday" :key="person">
          <div class="row items-center no-wrap" style="min-width:0">
            <span class="col" style="min-width:0;overflow-wrap:anywhere">{{personName(person)}}</span>
            <q-btn flat round icon="arrow_upward" :disable="index===0" :aria-label="labels.up+' '+personName(person)" @click="move(index,-1)" style="min-height:44px;min-width:44px" />
            <q-btn flat round icon="arrow_downward" :disable="index===friday.length-1" :aria-label="labels.down+' '+personName(person)" @click="move(index,1)" style="min-height:44px;min-width:44px" />
            <q-btn flat round icon="close" :aria-label="labels.removeFriday+' '+personName(person)" @click="removeFriday(index)" style="min-height:44px;min-width:44px" />
          </div>
        </li>
      </ol>
    </section>
    <template v-else>
    <div v-for="row in rows" :key="row.key" :data-testid="'assist-owner-row-'+row.key" class="q-py-sm" style="border-bottom:1px solid var(--sy-border);min-width:0">
      <div class="text-caption q-mb-xs">{{labels.day}}</div>
      <q-btn-toggle v-model="row.value[0]" :options="days" :aria-label="labels.day" spread flat toggle-color="primary" @update:model-value="changed" style="min-height:44px" />
      <q-input v-model.number="row.value[1]" type="number" min="1" max="20" step="1" :label="labels.seat" @update:model-value="changed" input-style="font-size:16px" />
      <q-select v-model="row.value[2]" :options="options" emit-value map-options use-input input-debounce="0" :label="labels.person" @filter="filter" @update:model-value="changed" style="font-size:16px" />
      <q-btn flat :label="labels.remove" @click="remove(row.key)" style="min-height:44px" />
    </div>
    <q-btn outline :label="labels.add" @click="add" :disable="rows.length>=100" class="q-mt-sm" style="min-height:44px" />
    </template>
  </div>`,
};
