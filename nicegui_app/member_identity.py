"""Privacy-bounded exact mailbox matching; no aliases or guessed identities."""
import hashlib
import re
import json


def normalize_member_email(value: str) -> str:
    if (type(value) is not str or not value.isascii() or len(value.strip()) > 254
            or not re.fullmatch(r"[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+\.[^@\s\x00-\x1f]+", value.strip())):
        raise ValueError("Use a valid, explicitly authorized mailbox address.")
    return value.strip().lower()


class SchoolLoginEmailError(ValueError):
    """The school sign-in provider cannot verify this new address."""


def new_login_email(value: str, *, issuer: str) -> str:
    email = normalize_member_email(value)
    if issuer != "synthetic" and not email.endswith(("@syss.edu.hk", "@singyin.edu.hk")):
        raise SchoolLoginEmailError("Use a student or staff school email.")
    return email


def member_subject(email: str) -> str:
    return "member:" + hashlib.sha256(normalize_member_email(email).encode("ascii")).hexdigest()


def valid_member_subject(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"member:[0-9a-f]{64}", value) is not None


def federated_subject(issuer: str, subject: str) -> str:
    if any(type(value) is not str or not value or len(value) > 320 for value in (issuer, subject)):
        raise ValueError("A verified issuer and provider subject are required.")
    return "member:" + hashlib.sha256(json.dumps([issuer, subject], ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()
