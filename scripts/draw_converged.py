"""Draws the README 'converged' graphic into docs/images, showing one node
and three nodes. Self-contained SVG on a dark panel
(reads on GitHub's light and dark themes), system fonts only (an <img> SVG
cannot load web fonts). Run: python scripts/draw_converged.py"""
import os
import sys

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "images")
os.makedirs(OUT, exist_ok=True)

FONT = "'Segoe UI', system-ui, -apple-system, 'Helvetica Neue', Arial, sans-serif"
MONO = "ui-monospace, 'Cascadia Code', Menlo, Consolas, monospace"
BG, PANEL, EDGE = "#101416", "#161b1e", "#283034"
CREAM, MUTED, DIM = "#F7F4EA", "#97a0a4", "#5f696e"
AMBER, BLUE, GREEN, RED = "#F8B84E", "#5AA7FF", "#3DDC91", "#FF6B6B"


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def t(x, y, s, size=15, fill=CREAM, weight=400, anchor="start", family=FONT, ls=None, opacity=None):
    extra = f' letter-spacing="{ls}"' if ls else ""
    extra += f' opacity="{opacity}"' if opacity is not None else ""
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}"{extra}>{esc(s)}</text>')


def rect(x, y, w, h, rx=0, fill="none", stroke=None, sw=1.5, fo=None, so=None, dash=None, opacity=None):
    a = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}"'
    if fo is not None:
        a += f' fill-opacity="{fo}"'
    if stroke:
        a += f' stroke="{stroke}" stroke-width="{sw}"'
        if so is not None:
            a += f' stroke-opacity="{so}"'
    if dash:
        a += f' stroke-dasharray="{dash}"'
    if opacity is not None:
        a += f' opacity="{opacity}"'
    return a + "/>"


def path(d, stroke, sw=2, dash=None, fill="none", marker=None, opacity=None, cap="round"):
    a = f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="{cap}" stroke-linejoin="round"'
    if dash:
        a += f' stroke-dasharray="{dash}"'
    if marker:
        a += f' marker-end="url(#{marker})"'
    if opacity is not None:
        a += f' opacity="{opacity}"'
    return a + "/>"


def svg(pfx, w, h, label, body, extra_defs=""):
    defs = (f'<marker id="{pfx}-arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M1 1 9 5 1 9z" fill="{AMBER}"/></marker>'
            f'<marker id="{pfx}-garr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
            f'<path d="M1 1 9 5 1 9z" fill="{GREEN}"/></marker>'
            f'<linearGradient id="{pfx}-sky" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#FFD166"/><stop offset="1" stop-color="#F59E0B"/></linearGradient>'
            + extra_defs)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{esc(label)}">'
            f'<title>{esc(label)}</title><defs>{defs}</defs>'
            f'{rect(0, 0, w, h, 24, BG)}{body}</svg>')


# The same workload in every picture.
APPS_ONE = [("Homestead", "hs"), ("Jellyfin", "app"), ("Home Assistant", "app"), ("Windows 11", "vm")]
APPS_THREE = [[("Homestead", "hs"), ("Jellyfin", "app")], [("Home Assistant", "app")], [("Windows 11", "vm")]]
VOLUMES = ["media", "config", "win11"]


def chip(x, y, w, h, name, kind, size=14):
    out = []
    if kind == "hs":
        out.append(rect(x, y, w, h, 7, AMBER))
        # the mark, small
        mx, my = x + 10, y + h / 2
        out.append(path(f"M{mx} {my - 1} {mx + 7} {my - 7} {mx + 14} {my - 1}V{my + 7}H{mx}Z", BG, 2.2))
        out.append(t(x + 32, y + h / 2 + size * 0.36, name, size, BG, 650))
    else:
        out.append(rect(x, y, w, h, 7, AMBER, AMBER, 1.3, fo=0.14, so=0.55))
        out.append(t(x + 12, y + h / 2 + size * 0.36, name, size, CREAM, 500))
        if kind == "vm":
            out.append(rect(x + w - 36, y + h / 2 - 9, 28, 18, 5, AMBER, fo=0.9))
            out.append(t(x + w - 22, y + h / 2 + 4.5, "VM", 11.5, BG, 750, "middle"))
    return "".join(out)


def replicas(x, y, w=50, h=44, gap=8, dim=False, size=12.5):
    out = []
    for i, v in enumerate(VOLUMES):
        bx = x + i * (w + gap)
        out.append(rect(bx, y, w, h, 8, GREEN, GREEN, 1.3, fo=0.2, so=0.7, opacity=0.3 if dim else None))
        out.append(t(bx + w / 2, y + h / 2 + 4.5, v, size, CREAM, 550, "middle", opacity=0.3 if dim else None))
    return "".join(out)


def vip_pill(cx, y, w=230, h=38):
    return (rect(cx - w / 2, y, w, h, h / 2, BLUE, BLUE, 1.5, fo=0.14, so=0.9)
            + f'<circle cx="{cx - w / 2 + 22}" cy="{y + h / 2}" r="5" fill="{BLUE}"/>'
            + t(cx - w / 2 + 36, y + h / 2 + 5, "VIP", 13, BLUE, 700, ls=1)
            + t(cx - w / 2 + 72, y + h / 2 + 5.5, "192.0.2.200", 16, CREAM, 600, family=MONO))


def join_arrow(pfx, x1, x2, y):
    cx = (x1 + x2) / 2
    return (path(f"M{x1} {y}H{x2}", AMBER, 2.5, marker=f"{pfx}-arr")
            + t(cx, y - 16, "add two nodes", 15, CREAM, 600, "middle")
            + t(cx, y + 28, "install.sh", 13, MUTED, 400, "middle", family=MONO)
            + t(cx, y + 46, "→ Join", 13, MUTED, 400, "middle", family=MONO))


def blend():
    """The houses of B with the labelled layers of A: the gable is the
    network, the rooms are compute and storage, the foundation is the host."""
    P, W, H = "d", 1200, 640
    NW, PEAK, WALL, BASE = 200, 150, 240, 518
    GABLE, COMP, STOR, HOST = (PEAK, WALL), (254, 148), (410, 96), (524, 30)
    b = []

    def house(x, name, holder, apps, copies):
        cx = x + NW / 2
        o = [rect(x - 6, HOST[0], NW + 12, HOST[1], 8, EDGE, fo=0.8)]
        o.append(t(cx, HOST[0] + 20, "Linux · k3s / RKE2", 13, MUTED, 500, "middle", family=MONO))
        o.append(path(f"M{x} {WALL}L{cx} {PEAK}L{x + NW} {WALL}V{BASE}H{x}Z", f"url(#{P}-sky)", 7, fill=PANEL))
        gy = WALL - 10
        o.append(t(cx, WALL - 34, name, 16, CREAM, 650, "middle"))
        if holder:
            o.append(f'<circle cx="{cx - 50}" cy="{gy - 5}" r="5.5" fill="{BLUE}"/>')
            o.append(t(cx - 38, gy, "holds the VIP", 14, CREAM, 500))
            o.append(f'<circle cx="{cx}" cy="{PEAK - 20}" r="6" fill="{BLUE}"/>')
            for r in (13, 21):
                o.append(path(f"M{cx - r} {PEAK - 20 - r * 0.2}A{r} {r} 0 0 1 {cx + r} {PEAK - 20 - r * 0.2}", BLUE, 2, opacity=0.8))
        else:
            # every node runs apps; one answers ARP for the VIP and hands
            # traffic to wherever the app is
            o.append(f'<circle cx="{cx - 62}" cy="{gy - 5}" r="5" fill="none" stroke="{BLUE}" stroke-width="1.5"/>')
            o.append(t(cx - 50, gy, "reached via the VIP", 14, CREAM, 500))
            o.append(f'<circle cx="{cx}" cy="{PEAK - 20}" r="5" fill="none" stroke="{BLUE}" stroke-width="1.5" opacity="0.7"/>')
        for (y, h), c in ((COMP, AMBER), (STOR, GREEN)):
            o.append(rect(x + 14, y, NW - 28, h, 10, c, c, 1, fo=0.07, so=0.28))
        for i, (n, k) in enumerate(apps):
            o.append(chip(x + 22, COMP[0] + 10 + i * 34, NW - 44, 28, n, k))
        o.append(t(x + 24, STOR[0] + 22, "Longhorn", 13, GREEN, 650))
        o.append(t(x + NW - 24, STOR[0] + 22, copies, 13, MUTED, 400, "end"))
        o.append(replicas(x + 24, STOR[0] + 36, 46, 44, 7, size=12))
        return "".join(o)

    for (y, h), label, c in (((WALL - 24, 20), "NETWORK", BLUE), (COMP, "COMPUTE", AMBER),
                             (STOR, "STORAGE", GREEN), (HOST, "HOST", MUTED)):
        b.append(t(40, y + h / 2 + 4.5, label, 12.5, c, 700, ls=1.6))

    lx = 160
    b.append(t(lx + NW / 2, 34, "ONE NODE", 13, MUTED, 700, "middle", ls=2))
    b.append(vip_pill(lx + NW / 2, 50, 210))
    b.append(path(f"M{lx + NW / 2} 88V{PEAK - 48}", BLUE, 2))
    b.append(house(lx, "node-1", True, APPS_ONE, "1 copy each"))

    b.append(join_arrow(P, 386, 500, 340))

    xs = [520, 740, 960]
    mid = xs[1] + NW / 2
    b.append(t(mid, 34, "THREE NODES", 13, MUTED, 700, "middle", ls=2))
    b.append(vip_pill(mid, 50))
    b.append(path(f"M{mid} 88V100H{xs[0] + NW / 2}V{PEAK - 46}", BLUE, 2))
    b.append(path(f"M{mid} 100V{PEAK - 26}", BLUE, 1.5, opacity=0.8))
    b.append(path(f"M{mid} 100H{xs[2] + NW / 2}V{PEAK - 26}", BLUE, 1.5, opacity=0.8))
    for i, x in enumerate(xs):
        b.append(house(x, f"node-{i + 1}", i == 0, APPS_THREE[i], "3 copies each"))
    for x in xs[:2]:
        y = STOR[0] + 58
        b.append(path(f"M{x + NW - 12} {y}H{x + NW + 32}", GREEN, 2, marker=f"{P}-garr"))
        b.append(f'<circle cx="{x + NW - 12}" cy="{y}" r="2.5" fill="{GREEN}"/>')

    b.append(t(lx + NW / 2, 594, "Everything under one roof", 16, CREAM, 650, "middle"))
    b.append(t(lx + NW / 2, 617, "one copy of your data", 14, MUTED, 400, "middle"))
    b.append(t(mid, 594, "Any node can go dark", 16, CREAM, 650, "middle"))
    b.append(t(mid, 617, "the VIP moves next door, apps restart there, and every volume still has two copies", 14, MUTED, 400, "middle"))
    return svg(P, W, H, "Every Homestead node is a house with the network in its gable, apps and VMs and Longhorn data in its rooms and the host as its foundation; three houses share one VIP and keep three copies of every volume", "".join(b))


with open(os.path.join(OUT, "converged-blend.svg"), "w", encoding="utf-8") as fh:
    fh.write(blend())
print("ok")
