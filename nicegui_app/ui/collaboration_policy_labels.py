"""Shared visible field names for collaboration settings and readiness messages."""
from nicegui_app.ui.member_surface import L


_FIELDS = {
    "general_review": ("一般審核", "General review"),
    "application_mode": ("套用方式", "Application"),
    "timezone": ("學校業務時區", "School business timezone"),
    "reply_timeout_enabled": ("回覆期限", "Reply timeout"),
    "ordinary_cutoff_minutes": ("一般截止", "Ordinary cutoff"),
    "final_cutoff_minutes": ("最終截止", "Final cutoff"),
    "pending_boundary": ("待處理申請跨時間界線", "Pending request boundary"),
    "exchange_scope": ("成員互調範圍", "Member swap scope"),
    "return_consent": ("補當值確認方式", "Return consent"),
    "return_scope": ("可補當值的範圍", "Return scope"),
    "interval_composition": ("指定期間可當值日規則", "Date-specific availability rules"),
    "self_service_version_2": ("新申請的處理方式（新版自助）", "Processing for new requests (self-service)"),
}


def missing_policy_settings(keys):
    labels = dict.fromkeys(L(*_FIELDS.get(key, ("其他協作設定", "Other collaboration settings"))) for key in keys)
    return L("、", ", ").join(labels)
