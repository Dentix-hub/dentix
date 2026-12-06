"""Offline Ed25519 QR helper using bundled qrcode (zero CDN)."""

from __future__ import annotations

import base64
from io import BytesIO

import qrcode
import qrcode.image.svg


def make_qr_svg_data_uri(payload: str) -> str:
    """Render payload as a standalone data:image/svg+xml;base64,... URI."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = BytesIO()
    img.save(buf)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"
