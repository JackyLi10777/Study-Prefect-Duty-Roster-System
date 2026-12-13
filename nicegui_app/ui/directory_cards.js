export default {
  props: {rows: Array, labels: Object, order: Object, focusSort: String},
  methods: {act(action, id) { this.$emit('action', {action, id}); }},
  mounted() {
    if (this.focusSort) this.$refs[this.focusSort]?.focus();
  },
  template: `<section data-testid="prefect-inline-directory" role="region" tabindex="0"
      class="sy-table sy-responsive-table sy-responsive-table--wide sy-directory-live w-full" :aria-label="labels.directory">
    <table>
      <thead>
        <tr>
          <th scope="col" :aria-sort="order.name">
            <button ref="name" type="button" class="sy-table-sort" @click="$emit('sort','name')"
                :title="labels.nameHint">{{labels.name}}<span class="sy-table-sort-icon" aria-hidden="true"></span></button>
          </th>
          <th scope="col" :aria-sort="order.grade">
            <button ref="grade" type="button" class="sy-table-sort" @click="$emit('sort','grade')">
              {{labels.grade}}<span class="sy-table-sort-icon" aria-hidden="true"></span>
            </button>
          </th>
          <th scope="col" :aria-sort="order.className">
            <button ref="className" type="button" class="sy-table-sort" @click="$emit('sort','className')"
                :title="labels.classHint">
              {{labels.className}}<span class="sy-table-sort-icon" aria-hidden="true"></span>
            </button>
          </th>
          <th scope="col" :aria-sort="order.role">
            <button ref="role" type="button" class="sy-table-sort" @click="$emit('sort','role')">
              {{labels.role}}<span class="sy-table-sort-icon" aria-hidden="true"></span>
            </button>
          </th>
          <th scope="col">{{labels.availability}}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id" :data-prefect-id="row.id">
          <th scope="row">
            <button type="button" class="sy-directory-person" :aria-label="labels.edit + ' ' + row.name"
                :data-testid="'edit-prefect-'+row.id" @click="act('edit',row.id)">
              <span>{{row.name}}<small v-if="row.nameEn">{{row.nameEn}}</small></span>
              <span class="material-icons" aria-hidden="true">edit</span>
            </button>
            <p v-if="row.pending" role="status" class="sy-status-badge sy-tone-attention">{{labels.pending}}</p>
            <template v-if="row.conflict">
              <p role="status" class="sy-status-badge sy-tone-danger">{{labels.conflict}}</p>
              <p>{{row.conflict}}</p>
              <div class="flex gap-2 flex-wrap">
                <button type="button" class="sy-native-action" @click="act('latest',row.id)">{{labels.latest}}</button>
                <button type="button" class="sy-native-action" @click="act('reapply',row.id)">{{labels.reapply}}</button>
              </div>
            </template>
          </th>
          <td>{{row.grade}}</td>
          <td>{{row.className}}</td>
          <td>{{row.role}}</td>
          <td>{{row.availability}}</td>
        </tr>
      </tbody>
    </table>
  </section>`
};
