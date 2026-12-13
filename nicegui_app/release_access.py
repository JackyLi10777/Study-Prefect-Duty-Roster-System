"""Release-audience admission; independent of identity and business authority.

An absent profile preserves the historical deployment contract. The internal
candidate must opt in explicitly and bind the existing restrictive settings.
This module does not grant teacher authority or settle delivery exclusions.
"""
from collections.abc import Mapping


PROFILE_SETTING = "SING_YIN_RELEASE_PROFILE"


def release_profile(environment: Mapping[str, str]) -> str:
    profile = environment.get(PROFILE_SETTING, "legacy")
    if type(profile) is not str or profile not in {"legacy", "internal"}:
        raise ValueError("SING_YIN_RELEASE_PROFILE must be exactly legacy or internal.")
    return profile


def validate_origin_release(environment: Mapping[str, str]) -> str:
    profile = release_profile(environment)
    if profile == "internal":
        expected = {
            "MEMBER_ACCESS_ENABLED": "1",
            "SING_YIN_REQUIRE_GATEWAY_PRINCIPAL": "1",
            "SING_YIN_LOCAL_MAINTENANCE": "0",
            "SING_YIN_UNIFIED_GUEST": "0",
            "SING_YIN_PUBLIC_ROSTER_VIEWER_ENABLED": "0",
        }
        if any(environment.get(name) != value for name, value in expected.items()):
            raise ValueError("Internal release requires explicit signed Member access and disabled public/Guest/maintenance settings.")
    return profile


def require_origin_release_mode(
    mode: str, environment: Mapping[str, str], *, method: str = "", path: str = "", query: str = "",
) -> None:
    # Existing signed Guest sessions may only be retired, never reused for work.
    # Runtime callback checks supply no route, so cannot use this narrow exception.
    retiring_guest = (mode == "guest" and method == "POST"
                      and path == "/api/auth/session/revoke" and query == "")
    if (validate_origin_release(environment) == "internal"
            and mode not in {"member", "admin"} and not retiring_guest):
        raise PermissionError("This access mode is unavailable in the internal release.")


def require_public_share_creation(environment: Mapping[str, str]) -> None:
    # Revocation and its durable recovery obligations remain separate. Deny both
    # first creation and replay before callers read or mutate share envelopes.
    if validate_origin_release(environment) == "internal":
        raise PermissionError("Public roster sharing is unavailable in the internal release.")
