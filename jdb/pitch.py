"""Campo da calcio in SVG con le formazioni disposte secondo il modulo (come mplsoccer, ma senza dipendenze).
La griglia 'riga:colonna' arriva dalla fonte: riga 1 = portiere, poi difesa, centrocampo, attacco."""
from __future__ import annotations

import html


def _short(name: str) -> str:
    parts = (name or "").split()
    return parts[-1] if parts else ""


def _positions(players: list[dict], home: bool) -> list[tuple[float, float, dict]]:
    rows: dict[int, list[dict]] = {}
    for p in players:
        try:
            r, c = (int(x) for x in str(p.get("grid") or "").split(":"))
        except ValueError:
            continue
        rows.setdefault(r, []).append({**p, "_c": c})
    if not rows:
        return []
    nrows = max(rows)
    out = []
    for r, ps in rows.items():
        x = 4 + (r - 1) / max(1, nrows - 1) * 38 if nrows > 1 else 10
        if not home:
            x = 100 - x
        ps.sort(key=lambda p: p["_c"])
        for i, p in enumerate(ps):
            y = (i + 1) / (len(ps) + 1) * 64
            if not home:
                y = 64 - y
            out.append((x, y, p))
    return out


def lineup_svg(home: dict, away: dict) -> str | None:
    """home/away: {'name', 'formation', 'players': [{'name','number','grid','is_captain'}]} (solo titolari)."""
    pos_h, pos_a = _positions(home["players"], True), _positions(away["players"], False)
    if not pos_h and not pos_a:
        return None
    line = 'stroke="#CFEDE8" stroke-width="0.35" fill="none" opacity="0.75"'
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 72" width="100%">',
         '<rect x="0" y="0" width="100" height="72" fill="#0E1B19"/>',
         '<rect x="0" y="4" width="100" height="64" rx="1.5" fill="#1D5A40"/>',
         *[f'<rect x="{i * 10}" y="4" width="5" height="64" fill="#1F6144"/>' for i in range(10)],
         f'<rect x="1" y="5" width="98" height="62" {line}/>', f'<line x1="50" y1="5" x2="50" y2="67" {line}/>',
         f'<circle cx="50" cy="36" r="7" {line}/>', f'<rect x="1" y="21" width="13" height="30" {line}/>',
         f'<rect x="86" y="21" width="13" height="30" {line}/>', f'<rect x="1" y="29" width="4.5" height="14" {line}/>',
         f'<rect x="94.5" y="29" width="4.5" height="14" {line}/>']
    for team, fill, txt, anchor, xt in ((home, "#2EC4B6", "#0B1715", "start", 1.5), (away, "#F2F1EC", "#0B1715", "end", 98.5)):
        title = f"{team['name']} · {team.get('formation') or 'n.d.'}"
        s.append(f'<text x="{xt}" y="2.9" font-size="2.4" font-family="Segoe UI, Arial, sans-serif" font-weight="700" '
                 f'fill="{fill}" text-anchor="{anchor}">{html.escape(title)}</text>')
    for pos, fill in ((pos_h, "#2EC4B6"), (pos_a, "#F2F1EC")):
        for x, y, p in pos:
            y = y + 4
            s.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.3" fill="{fill}" stroke="#0B1715" stroke-width="0.3"/>')
            s.append(f'<text x="{x:.2f}" y="{y + 0.8:.2f}" font-size="2.1" font-weight="700" text-anchor="middle" '
                     f'font-family="Arial, sans-serif" fill="#0B1715">{html.escape(str(p.get("number") or ""))}</text>')
            cap = " (C)" if p.get("is_captain") else ""
            s.append(f'<text x="{x:.2f}" y="{y + 4.6:.2f}" font-size="1.75" text-anchor="middle" '
                     f'font-family="Segoe UI, Arial, sans-serif" fill="#F2F1EC">{html.escape(_short(p.get("name")) + cap)}</text>')
    s.append("</svg>")
    return "".join(s)
