"""Printable room NFC card artwork.

The card face is deliberately independent of URL/QR encoding, so the visual
template can be replaced without changing the room-specific signed link.
No audio, receiver credentials, third-party requests or external assets are
needed to produce a print card.
"""

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import segno

# Standard ISO ID-1 NFC card dimensions, portrait, at 300 pixels per inch.
DPI = 300
CARD_SIZE = (638, 1011)
QR_BOX = (75, 147, 563, 635)
LOGO = Path(__file__).resolve().parent.parent / "core/static/core/img/logo.png"
# Optional drop-in template, same canvas and reserved white QR rectangle.
# A template owns the static artwork; the room ribbon and QR remain dynamic.
TEMPLATE = Path(__file__).resolve().parent / "nfc_template.png"


def qr_image(url, max_size=500):
    """Rasterize at whole-module boundaries, including the four-module quiet zone."""
    code = segno.make(url, error="m", micro=False)
    width, _ = code.symbol_size(scale=1, border=4)
    scale = max_size // width
    if scale < 1:
        raise ValueError("The selected card is too small for its QR code.")
    result = BytesIO()
    code.save(result, kind="png", scale=scale, border=4, dark="#000000", light="#ffffff")
    result.seek(0)
    with Image.open(result) as image:
        return image.convert("RGB")


def _fit(draw, text, max_width, size, min_size=17):
    """Fit a dynamic label on the printed ribbon, otherwise ellipsize."""
    while size > min_size:
        font = ImageFont.load_default(size=size)
        if draw.textlength(text, font=font) <= max_width:
            return font, text
        size -= 2
    font = ImageFont.load_default(size=min_size)
    if draw.textlength(text, font=font) > max_width:
        while text and draw.textlength(text + "…", font=font) > max_width:
            text = text[:-1]
        text += "…"
    return font, text


def _center(draw, text, xy, *, size, width, color):
    font, text = _fit(draw, text, width, size)
    draw.text(xy, text, font=font, fill=color, anchor="mm")


def card_background(choice):
    """Default artwork, following the CoSound rounded card/ribbon visual."""
    if TEMPLATE.exists():
        with Image.open(TEMPLATE) as supplied:
            if supplied.size != CARD_SIZE:
                raise ValueError("Replacement NFC template has the wrong dimensions.")
            return supplied.convert("RGB")
    dark = "#2d2d2d"
    base = {"1": "#244a32", "0": "#582f36"}.get(choice, "#244a32")
    yellow = "#e9a33a"
    paper = Image.new("RGB", CARD_SIZE, "#ffffff")
    draw = ImageDraw.Draw(paper)
    draw.rounded_rectangle((4, 4, 633, 1006), radius=48, fill=dark)
    draw.rounded_rectangle((17, 17, 620, 993), radius=37, fill=base)
    draw.rounded_rectangle((53, 128, 585, 653), radius=28, fill="#93978c")
    # Solid white region behind the QR, generous border and gold footer.
    draw.rounded_rectangle((64, 137, 574, 642), radius=20, fill="#ffffff")
    draw.rounded_rectangle((64, 644, 574, 663), radius=7, fill=yellow)
    for x in (274, 319, 364):
        draw.ellipse((x-10, 688, x+10, 708), fill="#b9bbb8")
    # Folded gold ribbon and smaller independent CoSound badge.
    draw.polygon([(37, 745), (81, 745), (81, 822), (37, 822), (49, 783)], fill="#a66a20")
    draw.polygon([(601, 745), (557, 745), (557, 822), (601, 822), (589, 783)], fill="#a66a20")
    draw.polygon([(81, 745), (100, 756), (100, 824), (81, 822)], fill="#86551e")
    draw.polygon([(557, 745), (538, 756), (538, 824), (557, 822)], fill="#86551e")
    draw.rounded_rectangle((69, 734, 569, 813), radius=12, fill=yellow)
    draw.polygon([(177, 860), (206, 860), (206, 943), (177, 943), (190, 901)], fill="#66826d")
    draw.polygon([(461, 860), (432, 860), (432, 943), (461, 943), (448, 901)], fill="#66826d")
    draw.rounded_rectangle((200, 851, 438, 951), radius=11, fill="#eae6d6")
    with Image.open(LOGO) as original:
        logo = original.convert("RGBA")
        logo.thumbnail((220, 93), Image.Resampling.LANCZOS)
        paper.paste(logo, ((CARD_SIZE[0] - logo.width) // 2, 854), logo)
    return paper


def render_card(url, room, section="", choice=""):
    image = card_background(choice)
    draw = ImageDraw.Draw(image)
    # Preserve a square, unbroken quiet zone regardless of replacement art.
    draw.rectangle(QR_BOX, fill="#ffffff")
    qr = qr_image(url, QR_BOX[2] - QR_BOX[0])
    x = QR_BOX[0] + (QR_BOX[2] - QR_BOX[0] - qr.width) // 2
    y = QR_BOX[1] + (QR_BOX[3] - QR_BOX[1] - qr.height) // 2
    image.paste(qr, (x, y))
    _center(draw, "SCAN ME", (319, 56), size=55, width=520, color="#ffffff")
    subtitle = {"0": "TAP OR SCAN  ·  DISLIKE", "1": "TAP OR SCAN  ·  LIKE"}.get(choice, "TAP OR SCAN TO VOTE")
    _center(draw, subtitle, (319, 103), size=24, width=510, color="#eae6d6")
    _center(draw, room, (319, 762), size=39, width=474, color="#2d2d2d")
    _center(draw, section or "cosound.ca", (319, 793), size=23, width=462, color="#2d2d2d")
    return image


def encode_image(image, format):
    stream = BytesIO()
    if format == "pdf":
        # One actual-size ID-1 card; print at 100% for the correct dimensions.
        image.save(stream, format="PDF", resolution=DPI)
    else:
        image.save(stream, format="PNG", dpi=(DPI, DPI))
    return stream.getvalue()
