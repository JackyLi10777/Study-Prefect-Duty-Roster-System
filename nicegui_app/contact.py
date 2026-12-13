"""Protected operator contacts and a separate public name/email projection."""

from __future__ import annotations

from urllib.parse import quote, urlencode
import os
from roster_core.member_profile_settings import contact_values, text


def operator_contact():
    name = os.environ.get('SING_YIN_OPERATOR_NAME', '')
    email = os.environ.get('SING_YIN_OPERATOR_EMAIL', '')
    phone = os.environ.get('SING_YIN_OPERATOR_PHONE', '')
    if not name or not email:
        return {'configured': False, 'name': '', 'email': '', 'phone': ''}
    return {'configured': True, 'name': text(name, limit=120), **contact_values(email, phone)}


def public_operator_contact():
    # Public consumers never receive the private phone field.
    name, email = os.environ.get('SING_YIN_OPERATOR_NAME', ''), os.environ.get('SING_YIN_OPERATOR_EMAIL', '')
    if not name or not email:
        return {'configured': False, 'name': '', 'email': ''}
    return {'configured': True, 'name': text(name, limit=120), 'email': contact_values(email)['email']}


def mailto_href(email, **headers):
    """Keep a validated recipient separate from the fixed draft fields."""
    address = quote(email, safe='@')
    query = urlencode(headers, quote_via=quote)
    return f"mailto:{address}" + (f"?{query}" if query else "")


FEEDBACK_EMAIL = public_operator_contact()['email']
FEEDBACK_SUBJECT = "Sing Yin Roster feedback / 導學風紀值班系統反饋"
FEEDBACK_MAILTO_URL = mailto_href(FEEDBACK_EMAIL, subject=FEEDBACK_SUBJECT)
GITHUB_REPOSITORY_URL = "https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System"
