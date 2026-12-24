"""Render uploaded logos as browser icons with transparent, rounded corners."""
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageOps


def rounded_favicon(path):
    size = 64
    with Image.open(path) as source:
        icon = ImageOps.contain(source.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)

    scale = 4
    mask = Image.new("L", (icon.width * scale, icon.height * scale))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, mask.width - 1, mask.height - 1), radius=round(min(mask.size) * 14 / size), fill=255,
    )
    mask = mask.resize(icon.size, Image.Resampling.LANCZOS)
    icon.putalpha(ImageChops.multiply(icon.getchannel("A"), mask))
    canvas = Image.new("RGBA", (size, size))
    canvas.paste(icon, ((size - icon.width) // 2, (size - icon.height) // 2))

    png = BytesIO()
    canvas.save(png, format="PNG")
    png.seek(0)
    return png
