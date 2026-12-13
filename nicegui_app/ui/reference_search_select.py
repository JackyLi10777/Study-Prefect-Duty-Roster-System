"""A NiceGUI selector that searches known references without displaying them."""
from nicegui.elements.select import Select


class ReferenceSearchSelect(Select):
    def __init__(self, options, *, reference=str, with_input=True, **kwargs):
        self._reference = reference
        self._option_revision = 0
        self._option_keys = {}
        super().__init__(options, with_input=with_input, **kwargs)
        # Keep the person's full name and duty in wrapping text. Only the
        # search query belongs in the single-line input.
        self.props("option-label=display", remove="hide-selected fill-input").classes("sy-choice-wrap")

    def set_options(self, options, *, value=...):
        self._option_revision += 1
        return super().set_options(options, value=value)

    def _option_token(self, index):
        return f"{self._option_revision}:{index}"

    def _update_options(self):
        super()._update_options()
        self._option_keys = {self._option_token(i): key for i, key in enumerate(self._values)}
        # NiceGUI searches label; Quasar renders display. A delayed selection
        # must never use its old index in a newly populated list.
        options = []
        for option in self._props["options"]:
            index, label = option["value"], option["label"]
            search = f"{label} {self._reference(self._values[index])}" if self._reference is not None else label
            options.append(dict(value=self._option_token(index), display=label, label=search))
        self._props["options"] = options

    def _value_to_model_value(self, value):
        option = super()._value_to_model_value(value)
        if option is None:
            return None
        return {**option, "value": self._option_token(option["value"]), "display": option["label"]}

    def _event_args_to_value(self, event):
        if event.args is None:
            return None
        token = event.args.get("value") if type(event.args) is dict else None
        return self._option_keys.get(token, self.value) if type(token) is str else self.value
