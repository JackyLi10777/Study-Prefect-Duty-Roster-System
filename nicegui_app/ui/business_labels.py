"""Shared user-facing post names; stable business IDs stay in the contracts."""
from nicegui_app.services.roster_presentation import SERVICE_NAMES, display_business_name, standard_weekly_label
from nicegui_app.ui.i18n import current_locale

# Existing verification consumers select either locale from a pair.
NAMES = {post.value: (name, name) for post, name in SERVICE_NAMES.items()}


def business_label(business, original=None, original_zh=None):
    if original_zh and current_locale() != 'en':
        return original_zh
    # An empty optional name in an editor still means the built-in service name.
    if not original and business in SERVICE_NAMES:
        return standard_weekly_label(business, SERVICE_NAMES[business], custom_display=False)
    return display_business_name(business, original)
