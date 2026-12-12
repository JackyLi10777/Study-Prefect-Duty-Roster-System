"""Optional precompressed, byte-verified public dependency assets.

No request-time compressor or framework lifecycle patch. A wheel mismatch falls
through to NiceGUI; private HTML/API responses never enter this allowlist.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from starlette.responses import Response

STATIC_FILES = (
    "vue.esm-browser.prod.js", "quasar.umd.prod.js", "quasar.unimportant.prod.css",
    "quasar.important.prod.css", "nicegui.js", "socket.io.min.js",
    "unocss/preset-wind3.global.js", "unocss/core.global.js", "fonts.css", "nicegui.css",
)
GENERATED = Path(__file__).parent / "assets" / "vendor" / "nicegui-compressed"


@dataclass(frozen=True)
class EncodedAsset:
    body: bytes
    media_type: str
    etag: str


def load_assets(*, directory=GENERATED, static_root=None, version=None):
    import nicegui
    static_root = static_root or Path(nicegui.__file__).parent / "static"
    version = version or nicegui.__version__
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["version"] != version or set(manifest["files"]) != set(STATIC_FILES):
            return {}
        assets = {}
        for name in STATIC_FILES:
            entry = manifest["files"][name]
            source = (static_root / name).read_bytes()
            encoded = (directory / (name.replace("/", "--") + ".br")).read_bytes()
            if hashlib.sha256(source).hexdigest() != entry["source_sha256"]:
                return {}
            digest = hashlib.sha256(encoded).hexdigest()
            if digest != entry["encoded_sha256"]:
                return {}
            assets[f"/_nicegui/{version}/static/{name}"] = EncodedAsset(
                encoded, "text/css" if name.endswith(".css") else "text/javascript", f'"{digest}"')
        return assets
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def accepts_brotli(value: str) -> bool:
    """Require explicit support; honour br;q=0 and malformed quality values."""
    for token in value.lower().split(","):
        parts = [part.strip() for part in token.split(";")]
        if parts[0] != "br":
            continue
        try:
            quality = [float(part[2:]) for part in parts[1:] if part.startswith("q=")]
            return not quality or len(quality) == 1 and 0 < quality[0] <= 1
        except ValueError:
            return False
    return False


class PrecompressedStaticMiddleware:
    def __init__(self, app, *, assets):
        self.app = app
        self.assets = assets

    async def __call__(self, scope, receive, send):
        headers = {key.lower(): value for key, value in scope.get("headers", ())}
        asset = self.assets.get(scope.get("path"))
        if (scope["type"] != "http" or scope.get("method") not in {"GET", "HEAD"}
                or asset is None or b"range" in headers
                or not accepts_brotli(headers.get(b"accept-encoding", b"").decode("latin-1"))):
            return await self.app(scope, receive, send)
        response_headers = {"Content-Encoding": "br", "Vary": "Accept-Encoding",
            "Cache-Control": "public, max-age=3600", "ETag": asset.etag,
            "X-Content-Type-Options": "nosniff"}
        if asset.etag in headers.get(b"if-none-match", b"").decode("latin-1").split(", "):
            response = Response(status_code=304, headers=response_headers)
        else:
            response_headers["Content-Length"] = str(len(asset.body))
            response = Response(asset.body if scope["method"] == "GET" else b"",
                media_type=asset.media_type, headers=response_headers)
        await response(scope, receive, send)
