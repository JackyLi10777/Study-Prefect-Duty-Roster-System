export default {
  props: {initial:Object, labels:Object, people:Array, loaded:Boolean, loading:Boolean, error:String, fieldIndex:Number, rolesOnly:Boolean, manageTraining:Boolean},
  emits: ['change', 'loadPeople'],
  data() { return {enabled:this.initial.enabled, roles:[...this.initial.roles],
    included:[...this.initial.included_ids], excluded:[...this.initial.excluded_ids],
    showPeople:!!(this.initial.included_ids.length || this.initial.excluded_ids.length), query:'',
    trainingRequired:this.initial.training_required, trainingRecords:(this.initial.training_records || []).map(row=>[...row]),
    trainingPerson:null, completed:'', expires:'', trainingError:''}; },
  mounted() { if (this.showPeople && !this.rolesOnly) this.$emit('loadPeople'); },
  computed: {
    snapshot() { return JSON.stringify({enabled:this.enabled,roles:this.roles,included_ids:this.included,excluded_ids:this.excluded,
      ...(this.manageTraining ? {training_required:this.trainingRequired,training_records:this.trainingRecords} : {})}); },
    roleOptions() { return [{value:'study_prefect',label:this.labels.study},{value:'assistant_head',label:this.labels.assist}]; },
    memberOptions() {
      const result=[...this.people]; const known=new Set(result.map(p=>p.value));
      for (const id of [...this.included,...this.excluded]) if(!known.has(id)) {
        result.push({value:id,label:this.labels.unavailable,disable:true});known.add(id);
      }
      return result;
    },
    filtered() { return this.memberOptions.filter(p=>p.label.toLocaleLowerCase().includes(this.query)); },
    overlapping() { return this.included.some(id=>this.excluded.includes(id)); },
    nativeFields() { return this.fieldIndex == null ? [] : [
      ['eligibility_enabled',String(this.enabled)], ['eligible_roles',JSON.stringify(this.roles)],
      ['eligible_members',JSON.stringify(this.included)], ['excluded_members',JSON.stringify(this.excluded)]]
        .map(([key,value])=>({key:`rule_${key}_${this.fieldIndex}`,value})); },
  },
  methods: {
    change() { this.$emit('change'); this.$nextTick(()=>this.$el.dispatchEvent(new Event('input',{bubbles:true}))); },
    filter(value,update) { update(()=>{this.query=value.trim().toLocaleLowerCase();}); },
    openPeople() { this.showPeople=true; this.$emit('loadPeople'); },
    openTraining(event) { if (event.target.open && !this.loaded) this.$emit('loadPeople'); },
    addTraining() {
      const person=this.trainingPerson, start=this.completed, end=this.expires || null;
      if (!person || !start || (end && end<start) || this.trainingRecords.some(([id,from,to])=>
        id===person && (!to || start<=to) && (!end || from<=end))) {
        this.trainingError=this.labels.trainingInvalid;
        return;
      }
      this.trainingRecords.push([person,start,end]);
      this.trainingPerson=null; this.completed=''; this.expires=''; this.trainingError='';
      this.change();
    },
    removeTraining(index) { this.trainingRecords.splice(index,1); this.trainingError=''; this.change(); },
    trainedName(id) { return this.people.find(person=>person.value===id)?.label || this.labels.unavailable; },
  },
  template: `<section class="w-full service-eligibility" style="min-width:0" :aria-label="labels.title">
    <input type="hidden" data-eligibility :value="snapshot">
    <input v-for="field in nativeFields" :key="field.key" type="hidden" :data-cp-field="field.key" :value="field.value">
    <q-checkbox v-model="enabled" :label="labels.customise" @update:model-value="change" data-testid="eligibility-enabled" style="min-height:44px" />
    <p v-if="!enabled" class="text-sm q-my-xs">{{labels.default}}</p>
    <div v-else class="q-mt-sm column q-gutter-sm" style="margin-left:0;min-width:0">
      <span class="text-weight-medium">{{labels.roles}}</span>
      <div class="row wrap">
        <q-checkbox v-for="role in roleOptions" :key="role.value" v-model="roles" :val="role.value" :label="role.label"
          :data-testid="'eligibility-role-'+role.value" @update:model-value="change" style="min-height:44px" />
      </div>
      <template v-if="!rolesOnly">
        <q-btn v-if="!showPeople || !loaded" flat no-caps color="primary" :label="labels.people" :loading="loading"
          @click="openPeople" data-testid="eligibility-load-people" style="align-self:flex-start;min-height:44px" />
        <p v-if="error" role="status">{{error}}</p>
        <template v-if="showPeople">
          <q-select v-model="included" :options="filtered" :label="labels.include" multiple use-chips use-input emit-value map-options
            :disable="!loaded" @filter="filter" @update:model-value="change" :input-debounce="0" data-testid="eligibility-included" />
          <q-select v-model="excluded" :options="filtered" :label="labels.exclude" multiple use-chips use-input emit-value map-options
            :disable="!loaded" @filter="filter" @update:model-value="change" :input-debounce="0" data-testid="eligibility-excluded" />
        </template>
        <p class="text-sm">{{labels.scope}}</p>
      </template>
      <p v-if="overlapping" role="status">{{labels.conflict}}</p>
      <p v-else-if="!roles.length && !included.length" role="status">{{labels.empty}}</p>
    </div>
    <details v-if="manageTraining" class="q-mt-sm" @toggle="openTraining" data-testid="service-training">
      <summary class="q-py-sm">{{labels.training}} · {{trainingRecords.length}}</summary>
      <q-checkbox v-model="trainingRequired" :label="labels.trainingRequired" @update:model-value="change"
        data-testid="training-required" style="min-height:44px" />
      <p class="text-sm">{{labels.trainingHelp}}</p>
      <q-btn v-if="!loaded" flat no-caps :label="labels.people" :loading="loading"
        @click="$emit('loadPeople')" data-testid="training-load" />
      <p v-if="error" role="status">{{error}}</p>
      <template v-if="loaded">
        <span>{{labels.trainingPerson}}</span>
        <q-select v-model="trainingPerson" :options="filtered" :aria-label="labels.trainingPerson"
          outlined use-input emit-value map-options @filter="filter" :input-debounce="0" data-testid="training-person" />
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,9rem),1fr));gap:8px;margin-top:8px">
          <label style="min-width:0">{{labels.trainingCompleted}}
            <input type="date" class="sy-native-select w-full" style="box-sizing:border-box;min-width:0;max-width:100%"
              v-model="completed" data-testid="training-completed">
          </label>
          <label style="min-width:0">{{labels.trainingExpires}}
            <input type="date" class="sy-native-select w-full" style="box-sizing:border-box;min-width:0;max-width:100%"
              v-model="expires" :min="completed || undefined" data-testid="training-expires">
          </label>
        </div>
        <q-btn outline no-caps color="primary" :label="labels.trainingAdd" @click="addTraining" data-testid="training-add"
          style="min-height:44px;margin-top:8px" />
        <p v-if="trainingError" role="status">{{trainingError}}</p>
      </template>
      <p v-if="!trainingRecords.length" class="text-sm">{{labels.trainingEmpty}}</p>
      <ul v-else class="q-pa-none" style="list-style:none">
        <li v-for="([person,from,to],index) in trainingRecords" :key="person+from"
          class="row items-center justify-between q-py-xs" style="border-top:1px solid var(--sy-line);gap:8px">
          <span style="overflow-wrap:anywhere">{{trainedName(person)}}<br><small>{{from}} – {{to || labels.trainingOngoing}}</small></span>
          <q-btn flat no-caps :label="labels.trainingRemove" :aria-label="labels.trainingRemove+' '+trainedName(person)+' '+from"
            @click="removeTraining(index)" style="min-height:44px" />
        </li>
      </ul>
    </details>
  </section>`,
};
