"""Optional completions for existing search inputs, using their own read scope."""
from itertools import islice

from nicegui import run
from nicegui.element import Element

from nicegui_app.ui.i18n import ZH_HK, current_locale


class SearchSuggestions(Element, component="search_suggestions.js"):
    def __init__(self, field, *, remote):
        super().__init__()
        self._props.update(inputId=field.html_id, remote=remote,
                           label="搜尋建議" if current_locale() == ZH_HK else "Search suggestions")


def _terms(values):
    seen = set()
    for value in values:
        if isinstance(value, str) and value.strip() and len(value) <= 120 and value not in seen:
            seen.add(value)
            yield value


def attach_loaded_suggestions(field):
    """Present the results of a search the page is already performing."""
    panel = SearchSuggestions(field, remote=False)

    def offer(term, values):
        if not panel.is_deleted:
            panel.run_method("offerLoaded", term, list(islice(_terms(values), 6)))

    def clear():
        if not panel.is_deleted:
            panel.run_method("dismiss")

    return offer, clear


def attach_suggestions(field, lookup, *, submit, active=None, scope=None, recheck=None, on_denied=None):
    """Enter accepts a highlighted suggestion or runs the same lookup as the button."""
    field.props("enterkeyhint=search")
    panel = SearchSuggestions(field, remote=True)
    generation = 0

    def available():
        return not panel.is_deleted and field.enabled and (active is None or active())

    def clear():
        nonlocal generation
        generation += 1
        if not panel.is_deleted:
            panel.run_method("dismiss")

    async def suggest(event):
        nonlocal generation
        data = event.args
        if not isinstance(data, dict):
            return
        term, sequence = data.get("term"), data.get("sequence")
        if not isinstance(term, str) or not 1 <= len(term.strip()) <= 120 or len(term) > 120 or type(sequence) is not int:
            return
        generation += 1
        revision = generation
        if not available():
            return
        context = scope() if scope else None

        def read():
            rows = lookup(term.strip(), context) if scope else lookup(term.strip())
            return list(islice(_terms(rows), 6))

        try:
            values = await run.io_bound(read)
            if recheck and revision == generation and available():
                await recheck()
        except PermissionError:
            if on_denied and available():
                on_denied()
                return
            values = []
        except Exception:
            # Suggestions are optional. The original search owns error reporting and retry.
            values = []
        if revision == generation and available() and (not scope or scope() == context):
            panel.run_method("offer", sequence, term, values)

    panel.on("suggest", suggest)
    panel.on("lookup", lambda: submit() if available() else None)
    return clear
