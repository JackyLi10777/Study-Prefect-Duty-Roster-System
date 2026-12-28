"""Support screenshots keep visible pixels and transparency only."""
from io import BytesIO

from PIL import Image, ImageCms

from nicegui_app.services.support_incidents import _sanitize_png


def test_screenshot_removes_embedded_profile_and_keeps_transparency() -> None:
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image = Image.new("RGBA", (2, 1), (36, 76, 102, 255))
    image.putpixel((1, 0), (21, 75, 48, 64))
    upload = BytesIO()
    image.save(upload, format="PNG", icc_profile=profile)
    with Image.open(upload) as original:
        assert original.info["icc_profile"] == profile

    cleaned = _sanitize_png(upload.getvalue())
    with Image.open(BytesIO(cleaned)) as result:
        assert result.mode == image.mode
        assert result.size == image.size
        assert result.tobytes() == image.tobytes()
        assert "icc_profile" not in result.info
