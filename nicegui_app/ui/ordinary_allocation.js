export default {
  props: {initial:Object, labels:Object, choices:Array, customFields:Boolean, initialOrders:Array,
    fieldIndex:Number, scopes:Array, people:Array, capacity:Number, loaded:Boolean, loading:Boolean},
  emits: ['change', 'loadPeople'],
  data() {
    const orders = this.initialOrders ?? [];
    const service = orders.find(([day]) => day === -1)?.[1];
    return {orders, scope:-1, method:this.methodFor(service), owners:this.ownersIn(service),
    rotationMembers:this.groupIn(service,'rotation'), backupMembers:this.groupIn(service,'backups'), peopleQuery:'',
    enabled:this.initialOrders ? Boolean(service) : this.initial.allocation_enabled,
    priorities:[...(Array.isArray(service) ? service : this.initial.allocation_priorities)],
    history:this.initial.allocation_history_window, weeks:this.initial.allocation_rolling_weeks || '4',
    weekLimit:this.initial.allocation_max_duties_per_week, periodLimit:this.initial.allocation_max_duties_per_period,
    announcement:''}; },
  computed: {
    values() { return {allocation_enabled:this.enabled, allocation_priorities:this.priorities,
      allocation_history_window:this.history, allocation_rolling_weeks:this.history==='rolling_weeks' ? String(this.weeks ?? '') : '',
      allocation_max_duties_per_week:String(this.weekLimit ?? ''), allocation_max_duties_per_period:String(this.periodLimit ?? '')}; },
    snapshot() { return JSON.stringify(this.initialOrders ? this.orders : this.values); },
    nativeFields() {
      if (this.fieldIndex != null) return [{key:'rule_allocation_orders_'+this.fieldIndex, value:this.snapshot}];
      return this.customFields ? Object.entries(this.values).map(([key,value])=>({key:'rule_'+key,
        value:typeof value==='string' ? value : JSON.stringify(value)})) : [];
    },
    serviceOrder() { return this.orders.find(([day]) => day === -1)?.[1]; },
    scopeChoices() {
      return this.scopes.map(option => {
        const order = this.orders.find(([day]) => day === option.value)?.[1];
        const method = this.methodFor(order);
        return order ? {...option, label:option.label+' · '+(method === 'ranked' ? this.labels.customised : this.labels[method])} : option;
      });
    },
    methods() { return ['ranked', 'manual', 'fixed', 'rotation'].map(value => ({value, label:this.labels[value]})); },
    groupKind() { return this.method === 'fixed' ? 'backup' : 'rotation'; },
    groupMembers() { return this.method === 'fixed' ? this.backupMembers : this.rotationMembers; },
    groupOptions() {
      return this.people.filter(({value,label})=>!this.groupMembers.includes(value) &&
        label.toLocaleLowerCase().includes(this.peopleQuery));
    },
    fixedPositions() {
      const count = Math.max(this.capacity, ...this.owners.map(([seat]) => seat));
      return Array.from({length:Math.min(count, 20)}, (_, index) => index+1);
    },
    remaining() { return this.optionsFor(-1); },
  },
  mounted() { this.loadNamedDirectory(); },
  methods: {
    inputId(name) { return 'allocation-'+this.$.uid+'-'+name; },
    methodFor(order) {
      if (order === 'manual') return 'manual';
      if (Array.isArray(order?.fixed)) return 'fixed';
      return Array.isArray(order?.rotation) ? 'rotation' : 'ranked';
    },
    ownersIn(order) { return Array.isArray(order?.fixed) ? order.fixed : []; },
    groupIn(order, field) { return Array.isArray(order?.[field]) ? order[field] : []; },
    loadNamedDirectory() {
      if (this.enabled && ['fixed','rotation'].includes(this.method) && !this.loaded && !this.loading) this.$emit('loadPeople');
    },
    owner(seat) { return this.owners.find(([position]) => position === seat)?.[1] ?? null; },
    ownerLabel(seat) {
      const value = this.owner(seat);
      return this.people.find(person => person.value === value)?.label
        ?? (value ? this.labels.fixed_unavailable : this.labels.fixed_empty);
    },
    ownerOptions(seat) {
      const assigned = this.owners.filter(([position]) => position !== seat).map(([, id]) => id);
      return this.people.filter(({value, label}) => !assigned.includes(value) && label.toLocaleLowerCase().includes(this.peopleQuery));
    },
    filterOwners(value, update) { update(() => { this.peopleQuery = value.trim().toLocaleLowerCase(); }); },
    setOwner(seat, person) {
      const owners = this.owners.filter(([position]) => position !== seat);
      if (person) owners.push([seat, person]);
      this.owners = owners.sort(([a], [b]) => a-b);
      this.change();
    },
    groupName(id) {
      return this.people.find(person=>person.value === id)?.label
        ?? this.labels[this.loaded ? 'rotation_unavailable' : 'rotation_selected'];
    },
    setGroup(members) {
      if (this.method === 'fixed') this.backupMembers = members;
      else this.rotationMembers = members;
      this.change();
    },
    addGroupMember(id) {
      if (id != null && !this.groupMembers.includes(id)) this.setGroup([...this.groupMembers, id]);
    },
    removeGroupMember(index) {
      this.setGroup(this.groupMembers.filter((_, position)=>position !== index));
    },
    moveGroupMember(index, delta) {
      const target = index + delta, group = [...this.groupMembers];
      if (target < 0 || target >= group.length) return;
      [group[index], group[target]] = [group[target], group[index]];
      this.announcement = this.groupName(group[target])+' · '+this.labels.moved.replace('{n}',target+1);
      this.setGroup(group);
      this.$nextTick(()=>this.$el.querySelector('[data-testid="allocation-'+this.groupKind+'-row-'+target+'"] [data-move="'+
        (target===0?'down':target===group.length-1?'up':delta<0?'up':'down')+'"]')?.focus());
    },
    change() {
      if (this.initialOrders) {
        const orders = this.orders.filter(([day]) => day !== this.scope);
        const fixed = {fixed:this.owners};
        if (this.backupMembers.length) fixed.backups = this.backupMembers;
        const order = {manual:'manual', fixed, rotation:{rotation:this.rotationMembers},
          ranked:[...this.priorities]}[this.method];
        if (this.enabled) orders.push([this.scope, order]);
        this.orders = orders.sort(([a], [b]) => a - b);
      }
      this.loadNamedDirectory();
      this.$emit('change');
      this.$nextTick(()=>this.$el.dispatchEvent(new Event('input',{bubbles:true})));
    },
    setScope(scope) {
      this.scope = scope;
      const order = this.orders.find(([day]) => day === scope)?.[1];
      const effectiveOrder = order ?? this.serviceOrder;
      this.enabled = Boolean(order);
      this.method = this.methodFor(effectiveOrder);
      this.owners = this.ownersIn(effectiveOrder);
      this.rotationMembers = this.groupIn(effectiveOrder,'rotation');
      this.backupMembers = this.groupIn(effectiveOrder,'backups');
      this.priorities = [...(Array.isArray(effectiveOrder) ? effectiveOrder : this.initial.allocation_priorities)];
      this.announcement = '';
      this.loadNamedDirectory();
    },
    title(index) { return this.labels.criterion.replace('{n}',index+1); },
    name(value) { return this.choices.find(choice=>choice.value===value)?.label || ''; },
    optionsFor(index) {
      const selected=this.priorities.filter((_,i)=>i!==index);
      return this.choices.filter(choice=>!selected.includes(choice.value) &&
        !(choice.value.startsWith('grade_') && selected.some(value=>value.startsWith('grade_'))));
    },
    add() { if(this.remaining.length) { this.priorities.push(this.remaining[0].value);this.change(); } },
    remove(index) { if(this.priorities.length>1) { this.priorities.splice(index,1);this.change(); } },
    move(index,offset) {
      const to=index+offset;
      if(to<0 || to>=this.priorities.length) return;
      const value=this.priorities[index];this.priorities[index]=this.priorities[to];this.priorities[to]=value;
      this.announcement=this.name(value)+' · '+this.labels.moved.replace('{n}',to+1);this.change();
      this.$nextTick(()=>this.$el.querySelector('[data-priority="'+value+'"] [data-move="'+
        (to===0?'down':to===this.priorities.length-1?'up':offset<0?'up':'down')+'"]')?.focus());
    },
    integerError(value,max,optional) {
      const text=String(value ?? '').trim();
      return !(optional && !text) && (!/^[1-9][0-9]*$/.test(text) || Number(text)>max);
    },
  },
  template: `<section class="ordinary-allocation w-full" style="min-width:0" :aria-label="labels.title">
    <input type="hidden" data-allocation :value="snapshot">
    <input v-for="field in nativeFields" :key="field.key" type="hidden" :data-cp-field="field.key" :value="field.value">
    <div v-if="initialOrders" class="sy-field">
      <label :for="inputId('scope')" class="sy-field-label">{{labels.scope}}</label>
      <q-select :model-value="scope" :options="scopeChoices" :input-id="inputId('scope')" :aria-label="labels.scope"
        emit-value map-options outlined @update:model-value="setScope" data-testid="allocation-scope" />
    </div>
    <q-checkbox v-model="enabled" :label="initialOrders ? labels.scoped_enable : labels.enable" @update:model-value="change" data-testid="allocation-enabled" style="min-height:44px" />
    <div v-if="enabled && initialOrders" class="sy-field">
      <label :for="inputId('method')" class="sy-field-label">{{labels.method}}</label>
      <q-select v-model="method" :options="methods"
        :input-id="inputId('method')" :aria-label="labels.method" emit-value map-options outlined
        @update:model-value="change" data-testid="allocation-method" />
    </div>
    <p v-if="!enabled" class="text-sm q-my-xs">{{initialOrders ? (scope !== -1 && serviceOrder ? labels.inherit_service : labels.inherit_default) : labels.default}}</p>
    <p v-else-if="initialOrders && method === 'manual'" class="text-sm q-my-xs">{{labels.manual_hint}}</p>
    <template v-else-if="initialOrders && (method === 'fixed' || method === 'rotation')">
    <div v-if="method === 'fixed'" class="column q-mt-sm" style="gap:10px;min-width:0">
      <p class="text-sm q-my-none">{{labels.fixed_hint}}</p>
      <q-btn v-if="!loaded" outline no-caps color="primary" :loading="loading" :label="labels.fixed_people"
        style="align-self:flex-start;min-height:44px" @click="$emit('loadPeople')" data-testid="allocation-load-fixed-people" />
      <div class="sy-field" v-for="seat in fixedPositions" :key="seat">
        <label :for="inputId('owner-'+seat)" class="sy-field-label">{{labels.fixed_duty.replace('{n}',seat)}}</label>
        <q-select :model-value="owner(seat)" :display-value="ownerLabel(seat)" :options="ownerOptions(seat)"
          :input-id="inputId('owner-'+seat)" :aria-label="labels.fixed_duty.replace('{n}',seat)"
          :disable="!loaded" :clearable="owner(seat) !== null" outlined use-input map-options emit-value
          input-debounce="0" @filter="filterOwners" @update:model-value="setOwner(seat,$event)"
          :data-testid="'allocation-fixed-owner-'+seat" />
      </div>
      <p v-if="!owners.length" class="text-sm q-my-none">{{labels.fixed_required}}</p>
      <p v-else-if="owners.some(([seat])=>seat>capacity)" role="status" class="text-sm q-my-none">{{labels.fixed_capacity}}</p>
    </div>
    <component :is="method === 'fixed' ? 'q-expansion-item' : 'div'" :key="method+'-'+scope" class="q-mt-sm"
      v-bind="method==='fixed' ? {label:labels.backup_group+(groupMembers.length ? ' · '+groupMembers.length : ''),headerClass:'q-px-none'} : {}"
      :data-testid="'allocation-'+groupKind+'-group'">
      <div class="column q-mt-sm" style="gap:10px;min-width:0">
      <p class="text-sm q-my-none">{{labels[groupKind+'_hint']}}</p>
      <q-btn v-if="!loaded && method === 'rotation'" outline no-caps color="primary" :loading="loading" :label="labels.fixed_people"
        style="align-self:flex-start;min-height:44px" @click="$emit('loadPeople')" />
      <ol v-if="groupMembers.length" class="q-my-none" style="padding-inline-start:1.5rem;list-style:decimal">
        <li v-for="(id,index) in groupMembers" :key="id" :data-testid="'allocation-'+groupKind+'-row-'+index">
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:4px;min-width:0">
            <span style="flex:1 1 5rem;overflow-wrap:anywhere">{{groupName(id)}}</span>
            <div style="display:flex;margin-inline-start:auto">
              <q-btn flat icon="arrow_upward" :disable="index===0" :aria-label="labels.up+' '+groupName(id)"
                @click="moveGroupMember(index,-1)" data-move="up" style="width:44px;height:44px;padding:0" />
              <q-btn flat icon="arrow_downward" :disable="index===groupMembers.length-1" :aria-label="labels.down+' '+groupName(id)"
                @click="moveGroupMember(index,1)" data-move="down" style="width:44px;height:44px;padding:0" />
              <q-btn flat icon="remove" :aria-label="labels.remove+' '+groupName(id)"
                @click="removeGroupMember(index)" style="width:44px;height:44px;padding:0" />
            </div>
          </div>
        </li>
      </ol>
      <div class="sy-field">
        <label :for="inputId('group-member')" class="sy-field-label">{{labels[groupKind+'_add']}}</label>
        <q-select :model-value="null" :options="groupOptions" :input-id="inputId('group-member')"
          :aria-label="labels[groupKind+'_add']" :disable="!loaded" emit-value use-input outlined input-debounce="0"
          @filter="filterOwners" @update:model-value="addGroupMember" :data-testid="'allocation-'+groupKind+'-add'" />
      </div>
      <p v-if="method==='rotation' && groupMembers.length<2" class="text-sm q-my-none">{{labels.rotation_minimum}}</p>
      <span role="status" aria-live="polite" class="text-sm">{{announcement}}</span>
      </div>
    </component>
    </template>
    <div v-else class="column q-gutter-sm" style="margin-left:0;min-width:0">
      <span class="text-weight-medium">{{labels.priorities}}</span>
      <p class="text-sm q-my-none">{{labels.ordering}}</p>
      <div v-for="(value,index) in priorities" :key="value" :data-priority="value" role="group" :aria-label="title(index)"
        style="display:flex;flex-wrap:wrap;gap:2px;align-items:center;min-width:0">
        <div style="flex:1 1 12rem;min-width:min(100%,12rem)">
        <label :for="inputId('priority-'+index)" class="sy-field-label">{{title(index)}}</label>
        <q-select :model-value="value" :options="optionsFor(index)" :input-id="inputId('priority-'+index)" :aria-label="title(index)" emit-value map-options outlined
          @update:model-value="priorities[index]=$event;change()" :data-testid="'allocation-priority-'+index"
          style="min-width:0">
          <template v-slot:selected><span style="white-space:normal;overflow-wrap:anywhere">{{name(value)}}</span></template>
        </q-select>
        </div>
        <div style="display:flex;gap:2px;margin-left:auto">
        <q-btn flat no-caps icon="arrow_upward" :disable="index===0" :aria-label="labels.up+' '+name(value)"
          @click="move(index,-1)" data-move="up" :data-testid="'allocation-up-'+value" style="width:44px;height:44px;min-width:44px;padding:0" />
        <q-btn flat no-caps icon="arrow_downward" :disable="index===priorities.length-1" :aria-label="labels.down+' '+name(value)"
          @click="move(index,1)" data-move="down" :data-testid="'allocation-down-'+value" style="width:44px;height:44px;min-width:44px;padding:0" />
        <q-btn flat no-caps icon="remove" :disable="priorities.length===1" :aria-label="labels.remove+' '+name(value)"
          @click="remove(index)" :data-testid="'allocation-remove-'+value" style="width:44px;height:44px;min-width:44px;padding:0" />
        </div>
      </div>
      <q-btn v-if="remaining.length" flat no-caps icon="add" color="primary" :label="labels.add" @click="add"
        data-testid="allocation-add" style="align-self:flex-start;min-height:44px" />
      <div role="status" aria-live="polite" class="text-sm">{{announcement}}</div>
      <div v-if="!initialOrders" class="sy-field">
        <label :for="inputId('history')" class="sy-field-label">{{labels.history}}</label>
        <q-select v-model="history" :options="[{value:'school_year',label:labels.year},{value:'rolling_weeks',label:labels.recent}]"
          :input-id="inputId('history')" :aria-label="labels.history" emit-value map-options outlined @update:model-value="change" data-testid="allocation-history" />
      </div>
      <div v-if="!initialOrders && history==='rolling_weeks'" class="sy-field">
        <label :for="inputId('weeks')" class="sy-field-label">{{labels.weeks}}</label>
        <q-input v-model="weeks" type="number" min="1" max="52" step="1" :input-id="inputId('weeks')" :aria-label="labels.weeks" outlined hide-bottom-space
          :error="integerError(weeks,52,false)" :error-message="labels.week_error" @update:model-value="change" data-testid="allocation-weeks" />
      </div>
      <p v-if="!initialOrders" class="text-sm q-my-xs">{{labels.basis}}</p>
      <p v-if="priorities.includes('mentoring_support')" class="text-sm q-my-xs" data-testid="allocation-mentoring-basis">{{labels.mentoring}}</p>
      <p v-if="priorities.includes('same_service_experience')" class="text-sm q-my-xs" data-testid="allocation-experience-basis">{{labels.experience}}</p>
      <p v-if="priorities.includes('longest_wait')" class="text-sm q-my-xs">{{labels.unknown}}</p>
      <div v-if="!initialOrders" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:12px;min-width:0">
        <div class="sy-field">
        <label :for="inputId('week-limit')" class="sy-field-label">{{labels.week_limit}}</label>
        <q-input v-model="weekLimit" type="number" min="1" max="2147483647" step="1" :input-id="inputId('week-limit')" :aria-label="labels.week_limit" outlined hide-bottom-space
          :error="integerError(weekLimit,2147483647,true)" :error-message="labels.limit_error"
          @update:model-value="change" data-testid="allocation-week-limit" />
        </div>
        <div class="sy-field">
        <label :for="inputId('period-limit')" class="sy-field-label">{{labels.period_limit}}</label>
        <q-input v-model="periodLimit" type="number" min="1" max="2147483647" step="1" :input-id="inputId('period-limit')" :aria-label="labels.period_limit" outlined hide-bottom-space
          :error="integerError(periodLimit,2147483647,true)" :error-message="labels.limit_error"
          @update:model-value="change" data-testid="allocation-period-limit" />
        </div>
      </div>
      <p v-if="!initialOrders" class="text-sm q-my-xs">{{labels.limits}}</p>
    </div>
  </section>`,
};
