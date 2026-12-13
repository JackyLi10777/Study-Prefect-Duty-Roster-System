"""Retired roster-import model boundary (owner O03 v2).

Keep rejection entry points for stale import callbacks. This module deliberately
has no provider client, environment/configuration lookup, fallback or key path.
Deterministic mapping remains in utils.prefect_file_import.
"""


class ImportAssistantError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def reject_retired_import(*_args, **_kwargs):
    raise ImportAssistantError(
        "retired",
        "Intelligent roster import has been retired. Use local CSV/XLSX or JSON/CSV import.",
    )


# Old captured commands are rejected, never converted or queued.
suggest_deepseek_column_mapping = reject_retired_import
import_assistant_status = reject_retired_import
