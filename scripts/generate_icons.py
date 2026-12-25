"""Generate crisp original Krikbuzz Live PWA icons using Pillow."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "public" / "icons"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def render_icon(size: int, *, maskable: bool = False) -> Image.Image:
    scale = 4
    S = size * scale
    img = Image.new("RGBA", (S, S), (5, 46, 38, 255) if maskable else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Rounded emerald squircle background (full-bleed for maskable)
    if not maskable:
        radius = int(S * 0.23)
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=radius, fill=(5, 46, 38, 255))

    # Subtle glowing lime ring behind ball
    pad = int(S * (0.24 if maskable else 0.16))
    ball_box = [pad, pad, S - pad, S - pad]
    glow_pad = int(S * 0.04)
    d.ellipse(
        [pad - glow_pad, pad - glow_pad, S - pad + glow_pad, S - pad + glow_pad],
        fill=(200, 250, 117, 45),
    )

    # Main stylized cricket ball (emerald-lime contrast)
    d.ellipse(ball_box, fill=(8, 122, 87, 255), outline=(200, 250, 117, 255), width=max(4, S // 38))

    # Crisp diagonal seam stitches
    cx, cy = S // 2, S // 2
    r = (S - 2 * pad) // 2
    seam_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(seam_layer)
    w_seam = max(4, S // 30)
    sd.line([(cx - int(r * 0.18), cy - int(r * 0.96)), (cx - int(r * 0.18), cy + int(r * 0.96))], fill=(200, 250, 117, 255), width=w_seam)
    sd.line([(cx + int(r * 0.18), cy - int(r * 0.96)), (cx + int(r * 0.18), cy + int(r * 0.96))], fill=(245, 247, 245, 255), width=w_seam)
    # Dashed stitch ticks
    tick_w = max(3, S // 52)
    for y in range(cy - int(r * 0.72), cy + int(r * 0.75), max(10, int(r * 0.2))):
        sd.line([(cx - int(r * 0.34), y - tick_w), (cx - int(r * 0.02), y + tick_w)], fill=(255, 255, 255, 230), width=tick_w)
        sd.line([(cx + int(r * 0.02), y - tick_w), (cx + int(r * 0.34), y + tick_w)], fill=(200, 250, 117, 240), width=tick_w)

    # Rotate seam and alpha-composite cleanly clipped to circle
    rot = seam_layer.rotate(-28, resample=Image.Resampling.BICUBIC)
    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    inset = max(4, S // 38)
    md.ellipse([pad + inset, pad + inset, S - pad - inset, S - pad - inset], fill=255)
    from PIL import ImageChops
    clipped_alpha = ImageChops.multiply(rot.split()[3], mask)
    rot.putalpha(clipped_alpha)
    img.alpha_composite(rot)

    # Live pulse dot accent in top-right
    dot_r = int(S * (0.075 if maskable else 0.095))
    dx = int(S * (0.70 if maskable else 0.78))
    dy = int(S * (0.28 if maskable else 0.22))
    d.ellipse([dx - dot_r - 6, dy - dot_r - 6, dx + dot_r + 6, dy + dot_r + 6], fill=(5, 46, 38, 255))
    d.ellipse([dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r], fill=(200, 250, 117, 255))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    render_icon(192).save(OUT_DIR / "icon-192.png", "PNG")
    render_icon(512).save(OUT_DIR / "icon-512.png", "PNG")
    render_icon(512, maskable=True).save(OUT_DIR / "icon-maskable-512.png", "PNG")
    render_icon(180).save(OUT_DIR / "apple-touch-180.png", "PNG")
    render_icon(96).save(OUT_DIR / "badge-96.png", "PNG")
    print("Generated icons in", OUT_DIR)


if __name__ == "__main__":
    main()
