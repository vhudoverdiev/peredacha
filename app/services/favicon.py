"""Render uploaded logos as browser icons with transparent, rounded corners."""
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw


def rounded_favicon(path):
    size = 64
    with Image.open(path) as source:
        icon = source.convert("RGBA")
    icon.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size))
    canvas.paste(icon, ((size - icon.width) // 2, (size - icon.height) // 2))

    scale = 4
    mask = Image.new("L", (size * scale, size * scale))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size * scale - 1, size * scale - 1), radius=14 * scale, fill=255,
    )
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    canvas.putalpha(ImageChops.multiply(canvas.getchannel("A"), mask))

    png = BytesIO()
    canvas.save(png, format="PNG")
    png.seek(0)
    return png
