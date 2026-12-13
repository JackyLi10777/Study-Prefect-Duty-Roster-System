// Local, scalar navigation state; server acknowledgement only mounts content.
export default {
  props: {modelValue: [String, Number]},
  emits: ["update:modelValue"],
  data() {return {selected: this.modelValue};},
  watch: {modelValue(value) {this.selected = value;}},
  methods: {
    select(value) {
      this.selected = value;
      this.$emit("update:modelValue", value);
    },
  },
  template: `<q-tabs :model-value="selected" @update:model-value="select"><slot /></q-tabs>`,
};
