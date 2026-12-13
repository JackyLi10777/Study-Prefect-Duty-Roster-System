"""One immutable appearance contract for PDF and PNG; no global renderer state."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from nicegui_app.utils.colors import hex_color


def _luminance(value: str) -> float:
    components = [int(hex_color(value)[offset:offset + 2], 16) / 255 for offset in (1, 3, 5)]
    linear = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in components]
    return sum(weight * part for weight, part in zip((.2126, .7152, .0722), linear, strict=True))


def contrast_ratio(first: str, second: str) -> float:
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + .05) / (low + .05)


@dataclass(frozen=True, slots=True)
class ExportAppearance:
    layout: str = "classic"
    primary: str = "#147E76"
    background: str = "#FFFFFF"
    text: str = "#17333A"
    # Business identity, never translated room name, owns each row color.
    row_colors: tuple[tuple[str, str], ...] = (
        ("assist_in_charge", "#FFF9E7"), ("study_room", "#EEF9F2"),
        ("homework_completion", "#FFF3F3"), ("form_1_study_group", "#FFF8ED"),
        ("cp_form_1", "#EEF9F2"), ("cp_form_2", "#FFF3F3"), ("cp_form_3", "#FFF8ED"),
    )

    def __post_init__(self):
        if self.layout not in {"classic", "minimal", "banded", "excel_v5"}:
            raise ValueError("Choose a supported export layout.")
        for field in ("primary", "background", "text"):
            object.__setattr__(self, field, hex_color(getattr(self, field)))
        from roster_policy.configurable import BusinessId
        rows = tuple(self.row_colors)
        if any(type(row) is not tuple or len(row) != 2 or type(row[0]) is not str for row in rows):
            raise ValueError("Row colors require explicit business/color pairs.")
        if len(rows) != len(BusinessId) or {key for key, _ in rows} != {item.value for item in BusinessId}:
            raise ValueError("Every business requires one color; duplicate/unknown business colors are not allowed.")
        object.__setattr__(self, "row_colors", tuple(sorted((key, hex_color(color)) for key, color in rows)))
        if any(contrast_ratio(self.text, surface) < 4.5 for surface in (self.background, *(color for _, color in self.row_colors))):
            raise ValueError("Text needs at least 4.5:1 contrast against the page and row colors.")

    @property
    def header_text(self) -> str:
        return max(("#000000", "#FFFFFF"), key=lambda color: contrast_ratio(color, self.primary))

    @property
    def fingerprint(self) -> str:
        return sha256(encode_appearance(self).encode()).hexdigest()

    @property
    def heading_background(self) -> str:
        return self.background if self.layout == "minimal" else self.primary

    @property
    def heading_text(self) -> str:
        return self.text if self.layout == "minimal" else self.header_text

    def row_color(self, business) -> str:
        key = getattr(business, "value", business)
        legacy = {"ASSIST_IN_CHARGE": "assist_in_charge", "ROOM_302": "study_room",
                  "ROOM_303": "homework_completion", "ROOM_202": "form_1_study_group"}
        key = legacy.get(getattr(business, "name", ""), key)
        palette = dict(self.row_colors)
        if key not in palette:
            raise ValueError("Unknown export business color.")
        if self.layout == "minimal" or (self.layout == "banded" and list(palette).index(key) % 2):
            return self.background
        return palette[key]


def encode_appearance(value: ExportAppearance) -> str:
    if not isinstance(value, ExportAppearance):
        raise ValueError("An explicit export appearance is required.")
    return json.dumps({"schemaVersion": 1, **asdict(value)}, sort_keys=True, separators=(",", ":"))


def decode_appearance(document: str) -> ExportAppearance:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate appearance field.")
            result[key] = value
        return result
    if type(document) is not str or len(document) > 4096:
        raise ValueError("Appearance preferences require bounded JSON text.")
    try:
        raw = json.loads(document, object_pairs_hook=unique)
        if type(raw) is not dict or set(raw) != {"schemaVersion", "layout", "primary", "background", "text", "row_colors"}:
            raise ValueError("Unsupported appearance fields.")
        version = raw.pop("schemaVersion")
        if type(version) is not int or version != 1:
            raise ValueError("Unsupported appearance schema.")
        if type(raw["row_colors"]) is not list or any(type(row) is not list for row in raw["row_colors"]):
            raise ValueError("Row colors must be a list of pairs.")
        raw["row_colors"] = tuple(tuple(row) for row in raw["row_colors"])
        return ExportAppearance(**raw)
    except (TypeError, KeyError, RecursionError) as error:
        raise ValueError("Invalid export appearance.") from error
