"""Field identity for the existing CP/Custom form validation boundary."""
from datetime import date


class CreationFieldError(ValueError):
    def __init__(self, field, code, message):
        super().__init__(message)
        self.field = field
        self.code = code


def form_date(value, field):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError) as error:
        raise CreationFieldError(field, "date", "Enter a valid date.") from error
