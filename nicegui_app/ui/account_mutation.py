"""Two account forms share the existing mutation owner and idle control sync."""
from nicegui_app.ui.member_mutation import MemberMutation


class AccountMutation(MemberMutation):
    def __init__(self, *args, on_idle, **kwargs):
        self.on_idle = on_idle
        super().__init__(*args, **kwargs)

    async def retry_original(self):
        try:
            await super().retry_original()
        finally:
            # Reapply the form's lifetime-aware controls after the existing
            # owner has settled. No timer or second dispatch owner is added.
            self.on_idle()
