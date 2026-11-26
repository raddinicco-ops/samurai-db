"""Grafica della schedina in stile Samurai Bets (PNG 1080x1350, formato post Instagram)."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BG, CARD, TEAL, CREAM, MUTED, DARK = "#0E1B19", "#17302C", "#2EC4B6", "#F2F1EC", "#9FD8CF", "#0B1715"
FONT_CANDIDATES = {
    True: ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "/System/Library/Fonts/Supplemental/Arial Bold.ttf"],
    False: ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf"],
}
LOGO = Path(__file__).resolve().parent.parent / "dashboard" / "assets" / "logo.png"


def font(size: int, bold: bool = False):
    for path in FONT_CANDIDATES[bold]:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _fit(draw, text, max_w, size, bold=False):
    while size > 18:
        f = font(size, bold)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return font(size, bold)


def slip_image(picks: list[dict], title: str = "SCHEDINA DEL GIORNO", subtitle: str | None = None,
               total_odds: float | None = None, handle: str | None = None) -> bytes:
    """picks: [{'partita','mercato','esito','quota' (facoltativa),'orario' (facoltativo)}]"""
    W, H = 1080, 1350
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    y = 50
    if LOGO.exists():
        logo = Image.open(LOGO).convert("RGBA")
        logo.thumbnail((230, 230))
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, *logo.size], radius=36, fill=255)
        img.paste(logo, (60, y), mask)
        tx = 60 + logo.size[0] + 40
    else:
        tx = 60
    d.text((tx, y + 40), "SAMURAI BETS", font=font(64, True), fill=TEAL)
    d.text((tx, y + 120), title, font=_fit(d, title, W - tx - 60, 40, True), fill=CREAM)
    if subtitle:
        d.text((tx, y + 175), subtitle, font=font(30), fill=MUTED)
    y = 330
    n = max(1, len(picks))
    card_h = min(170, (H - y - 230) // n - 18)
    block = min(n, 8) * (card_h + 18)
    y += max(0, (H - 230 - y - block) // 2)       # carte centrate nello spazio disponibile
    for p in picks[:8]:
        d.rounded_rectangle([50, y, W - 50, y + card_h], radius=26, fill=CARD, outline="#24463F", width=2)
        d.rounded_rectangle([50, y, 62, y + card_h], radius=6, fill=TEAL)
        top = p.get("orario")
        d.text((90, y + 18), p["partita"], font=_fit(d, p["partita"], W - 420, 38, True), fill=CREAM)
        bet = f"{p['mercato']}: {p['esito']}"
        d.text((90, y + 18 + card_h * 0.42), bet, font=_fit(d, bet, W - 420, 32), fill=MUTED)
        if top:
            d.text((90, y + card_h - 40), top, font=font(24), fill="#6FA89F")
        if p.get("quota"):
            q = f"{float(p['quota']):.2f}"
            fq = font(54, True)
            qw = d.textlength(q, font=fq)
            d.rounded_rectangle([W - 90 - qw - 40, y + card_h / 2 - 45, W - 80, y + card_h / 2 + 45], radius=22, fill=TEAL)
            d.text((W - 80 - qw - 20, y + card_h / 2 - 34), q, font=fq, fill=DARK)
        y += card_h + 18
    if total_odds:
        d.rounded_rectangle([50, H - 210, W - 50, H - 110], radius=26, fill=TEAL)
        d.text((90, H - 188), "QUOTA TOTALE", font=font(40, True), fill=DARK)
        t = f"{total_odds:.2f}"
        ft = font(60, True)
        d.text((W - 90 - d.textlength(t, font=ft), H - 196), t, font=ft, fill=DARK)
    foot = "Gioca responsabilmente · 18+" + (f" · {handle}" if handle else "")
    d.text(((W - d.textlength(foot, font=font(26))) / 2, H - 70), foot, font=font(26), fill="#6FA89F")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
