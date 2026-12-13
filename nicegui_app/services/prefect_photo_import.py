"""Retired photo roster-import entry points; no decoding, provider or key access.

O03 v2 removes this exclusive import capability, not shared image utilities or
unrelated AI features. Stale callbacks fail without inspecting their payload.
"""
from nicegui_app.services.prefect_import_assistant import reject_retired_import


prepare_photo = reject_retired_import
recognize_photo_batch = reject_retired_import
photo_import_status = reject_retired_import
photo_batch_fingerprint = reject_retired_import
