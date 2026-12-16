"""Draw a ``graph.Diagram`` as an SVG: the DUT in the middle, its peers in two columns.

Each connected DUT port is a row in the DUT box, on the side its peer is drawn; each far
port is a row in the peer's box; an orthogonal line joins the two rows. Peers are stacked
in the same order as the DUT's rows, so lines never cross.

Colours come from CSS (classes + NetBox/Tabler custom properties), never fill/stroke
attributes, so the inline SVG follows NetBox's light and dark themes. The fallbacks in
``STYLE`` only apply when the SVG is opened on its own (the download).
"""

from __future__ import annotations

import svgwrite

from .graph import HOST, KIND_LABELS, KIND_ORDER, LOGICAL, MARKED, PARTIAL, Diagram, Edge, Peer

KIND_COLORS = {
    "power": "#e8590c",
    "uart": "#1c7ed6",
    "jtag": "#ae3ec9",
    "sd": "#2f9e44",
    "ethernet": "#0c8599",
    "host": "#1c7ed6",
    "other": "#868e96",
}

STYLE = """
.ndut { font-family: var(--tblr-font-sans-serif, system-ui, sans-serif); font-size: 12px; }
.ndut text { fill: var(--tblr-body-color, #1d273b); }
.ndut .muted { fill: var(--tblr-secondary, #667382); }
.ndut .halo { paint-order: stroke; stroke: var(--tblr-bg-surface, #ffffff); stroke-width: 4px; stroke-linejoin: round; }
.ndut .box { fill: var(--tblr-bg-surface, #ffffff); stroke: var(--tblr-border-color-dark, #9aa4b2); stroke-width: 1; }
.ndut .dut { stroke: var(--tblr-primary, #0054a6); stroke-width: 2; }
.ndut .head { fill: var(--tblr-bg-surface-secondary, #f1f3f5); }
.ndut .row:hover rect.hit { fill: var(--tblr-active-bg, rgba(0, 84, 166, .08)); }
.ndut rect.hit { fill: transparent; }
.ndut .title { font-weight: 600; font-size: 13px; }
.ndut .edge { fill: none; stroke-width: 2; }
.ndut .edge.partial, .ndut .edge.marked, .ndut .edge.logical { stroke-dasharray: 6 4; }
.ndut .dot { stroke: none; }
.ndut .pill { fill: var(--tblr-bg-surface, #ffffff); stroke: var(--tblr-border-color-dark, #9aa4b2); }
.ndut .dut-st { stroke: var(--tblr-bg-surface, #ffffff); stroke-width: 1.5px; }
.ndut .dut-st-pass { fill: var(--tblr-success, #2fb344); }
.ndut .dut-st-drift { fill: var(--tblr-warning, #f59f00); }
.ndut .dut-st-fail { fill: var(--tblr-danger, #d63939); }
.ndut .dut-st-unknown { fill: var(--tblr-secondary, #667382); }
.ndut .logical-box { stroke-dasharray: 5 4; }
.ndut a text { text-decoration: none; }
.ndut a:hover text.link { text-decoration: underline; }
""" + "".join(
    f".ndut .k-{k} {{ stroke: {c}; }} .ndut .f-{k} {{ fill: {c}; }}\n" for k, c in KIND_COLORS.items()
)

ROW = 22  # row height
HEAD = 30  # box title height
PAD = 8
CHAR = 6.6  # average glyph width at 12px
PEER_W, DUT_W, GAP = 230, 280, 180
LABEL_W = 80  # room for an edge label beside the DUT, before the first vertical run
TRACK = 12  # spacing of vertical runs
GAP_Y = 14
LEGEND_H = 28


def _fit(text: str, width: float) -> str:
    n = max(3, int(width / CHAR))
    return text if len(text) <= n else text[: n - 1] + "…"


class _Svg:
    def __init__(self, width: float, height: float, inline: bool):
        # Inline: scale to the card's width (height follows the viewBox); download: fixed px.
        size = ("100%", None) if inline else (f"{width}px", f"{height}px")
        self.d = svgwrite.Drawing(size=size, debug=False, profile="full")
        self.d.viewbox(0, 0, width, height)
        self.d.attribs["class"] = "ndut"
        self.d.attribs["role"] = "img"
        self.d.defs.add(self.d.style(STYLE))

    def link(self, parent, url):
        if not url:
            return parent
        a = self.d.a(href=url, target="_top")
        parent.add(a)
        return a

    def text(self, parent, xy, text, width, *, cls="", anchor="start", url=None, title=None):
        target = self.link(parent, url)
        shown = _fit(text, width)
        t = self.d.text(shown, insert=xy, text_anchor=anchor, class_=(cls + (" link" if url else "")).strip())
        if title or shown != text:
            t.set_desc(title=title or text)
        target.add(t)
        return t


def _peer_height(peer: Peer) -> float:
    rows = sum(2 if e.detail else 1 for e in peer.edges)
    return HEAD + rows * ROW + PAD


def _column_height(peers: list[Peer]) -> float:
    return sum(_peer_height(p) for p in peers) + GAP_Y * max(0, len(peers) - 1)


def _edge_label(edge: Edge) -> str:
    """The cable's own label if it has one, else the kind (the colour says it too)."""
    if edge.cable and not edge.cable.startswith("#"):
        return edge.cable
    return "Host" if edge.kind == HOST else KIND_LABELS[edge.kind]


def render(
    diagram: Diagram,
    max_unconnected: int = 12,
    inline: bool = True,
    edge_status: dict[tuple[str, str], str] | None = None,
) -> str:
    """``edge_status`` maps ``(kind, dut_port)`` to pass/drift/fail/unknown; each match gets a dot."""
    dut = diagram.dut
    fields = dut.fields()
    left_edges = [(p, e) for p in diagram.left for e in p.edges]
    right_edges = [(p, e) for p in diagram.right for e in p.edges]
    shown_unc = diagram.unconnected[:max_unconnected]
    more_unc = len(diagram.unconnected) - len(shown_unc)
    unc_rows = (1 + len(shown_unc) + (1 if more_unc else 0)) if diagram.unconnected else 0

    head_h = HEAD + len(fields) * 18 + PAD
    port_rows = max(len(left_edges), len(right_edges), 1)
    dut_h = head_h + port_rows * ROW + PAD + unc_rows * 18 + (PAD if unc_rows else 0)

    x_left = 0
    x_dut = PEER_W + GAP
    x_right = x_dut + DUT_W + GAP
    width = x_right + PEER_W
    body_h = max(dut_h, _column_height(diagram.left), _column_height(diagram.right))
    height = body_h + LEGEND_H + PAD

    svg = _Svg(width, height, inline)
    d = svg.d
    edges_layer = d.g(id="edges")
    boxes_layer = d.g(id="boxes")
    d.add(edges_layer)
    d.add(boxes_layer)

    # --- DUT ----------------------------------------------------------------------------
    y_dut = (body_h - dut_h) / 2
    g = d.g(id="dut")
    boxes_layer.add(g)
    g.add(d.rect((x_dut, y_dut), (DUT_W, dut_h), rx=6, class_="box dut"))
    g.add(d.rect((x_dut + 1, y_dut + 1), (DUT_W - 2, HEAD - 2), rx=5, class_="head"))
    svg.text(g, (x_dut + DUT_W / 2, y_dut + 20), dut.name, DUT_W - 2 * PAD, cls="title", anchor="middle", url=dut.url)
    for i, (label, value) in enumerate(fields):
        y = y_dut + HEAD + 14 + i * 18
        svg.text(g, (x_dut + PAD, y), label, 70, cls="muted")
        svg.text(g, (x_dut + 80, y), value, DUT_W - 80 - PAD)
    y_ports = y_dut + head_h

    def dut_row(i: int, side: str, edge: Edge) -> tuple[float, float]:
        y = y_ports + i * ROW + ROW / 2
        half = DUT_W / 2 - PAD
        if side == "left":
            svg.text(g, (x_dut + PAD + 8, y + 4), edge.dut_port, half - 8, url=edge.dut_port_url)
            g.add(d.circle((x_dut, y), 4, class_=f"dot f-{edge.kind}"))
            return x_dut, y
        svg.text(g, (x_dut + DUT_W - PAD - 8, y + 4), edge.dut_port, half - 8, anchor="end", url=edge.dut_port_url)
        g.add(d.circle((x_dut + DUT_W, y), 4, class_=f"dot f-{edge.kind}"))
        return x_dut + DUT_W, y

    dut_anchor = {}
    for i, (_, e) in enumerate(left_edges):
        dut_anchor[id(e)] = dut_row(i, "left", e)
    for i, (_, e) in enumerate(right_edges):
        dut_anchor[id(e)] = dut_row(i, "right", e)

    if diagram.unconnected:
        y = y_ports + port_rows * ROW + PAD + 14
        svg.text(g, (x_dut + PAD, y), "Not connected", DUT_W, cls="muted title")
        for i, link in enumerate(shown_unc, 1):
            svg.text(g, (x_dut + PAD + 8, y + i * 18), link.port, DUT_W - 3 * PAD, cls="muted", url=link.port_url)
        if more_unc:
            svg.text(g, (x_dut + PAD + 8, y + (len(shown_unc) + 1) * 18), f"+{more_unc} more (see table)", DUT_W, cls="muted")

    # --- peers ----------------------------------------------------------------------------
    far_anchor = {}
    for side, peers, x_peer in (("left", diagram.left, x_left), ("right", diagram.right, x_right)):
        y = (body_h - _column_height(peers)) / 2
        for peer in peers:
            h = _peer_height(peer)
            pg = d.g(class_="peer")
            boxes_layer.add(pg)
            box_cls = "box logical-box" if peer.logical else "box"
            pg.add(d.rect((x_peer, y), (PEER_W, h), rx=6, class_=box_cls))
            pg.add(d.rect((x_peer + 1, y + 1), (PEER_W - 2, HEAD - 2), rx=5, class_="head"))
            pg.add(d.rect((x_peer + 1, y + 4), (4, HEAD - 8), class_=f"dot f-{peer.kind}"))
            role = f" ({peer.role})" if peer.role else (" (exporter_host)" if peer.logical else "")
            svg.text(pg, (x_peer + PAD + 6, y + 20), peer.name, PEER_W - 2 * PAD - 6, cls="title", url=peer.url, title=peer.name + role)
            ry = y + HEAD
            for e in peer.edges:
                cy = ry + ROW / 2
                near = x_peer + PEER_W if side == "left" else x_peer
                port = e.far_port or {MARKED: "marked connected", LOGICAL: "SSH target"}.get(e.state, "?")
                tx, anchor = (x_peer + PEER_W - PAD - 8, "end") if side == "left" else (x_peer + PAD + 8, "start")
                svg.text(pg, (tx, cy + 4), port, PEER_W - 2 * PAD - 8, anchor=anchor, url=e.far_port_url, cls="" if e.far_port else "muted")
                pg.add(d.circle((near, cy), 4, class_=f"dot f-{e.kind}"))
                ry += ROW
                if e.detail:
                    svg.text(pg, (tx, ry + ROW / 2 + 4), e.detail, PEER_W - 2 * PAD - 8, anchor=anchor, cls="muted")
                    ry += ROW
                far_anchor[id(e)] = (near, cy)
            y += h + GAP_Y

    # --- edges --------------------------------------------------------------------------
    for side, edges in (("left", left_edges), ("right", right_edges)):
        tracks = _tracks([(dut_anchor[id(e)], far_anchor[id(e)], e) for _, e in edges])
        for _, e in edges:
            _draw_edge(svg, edges_layer, dut_anchor[id(e)], far_anchor[id(e)], e, side, tracks.get(id(e), LABEL_W),
                   (edge_status or {}).get((e.kind, e.dut_port)))

    # --- legend -------------------------------------------------------------------------
    lg = d.g(id="legend")
    d.add(lg)
    x = 0
    ly = body_h + PAD + 14
    for kind in diagram.kinds:
        lg.add(d.line((x, ly - 4), (x + 22, ly - 4), class_=f"edge k-{kind}"))
        lg.add(d.text(KIND_LABELS[kind], insert=(x + 28, ly)))
        x += 40 + len(KIND_LABELS[kind]) * CHAR
    if any(e.state in (PARTIAL, MARKED, LOGICAL) for _, e in diagram.edges):
        lg.add(d.line((x, ly - 4), (x + 22, ly - 4), class_="edge k-other partial"))
        lg.add(d.text("partial / marked / logical", insert=(x + 28, ly), class_="muted"))
    return d.tostring()


def _tracks(edges) -> dict[int, float]:
    """Distance from the DUT of each edge's vertical run, so no two runs overlap or cross.

    Rows on each side are in the same order as their peers, so an edge running up never
    shares a y-range with one running down; within each direction, the edge whose DUT row
    is nearer its peers gets the run nearest the DUT.
    """
    up = sorted((e for e in edges if e[1][1] < e[0][1] - 0.5), key=lambda e: e[0][1])
    down = sorted((e for e in edges if e[1][1] > e[0][1] + 0.5), key=lambda e: -e[0][1])
    n = max(len(up), len(down), 1)
    step = min(TRACK, (GAP - LABEL_W - 50) / max(n - 1, 1))
    out = {}
    for group in (up, down):
        for k, (_, _, edge) in enumerate(group):
            out[id(edge)] = LABEL_W + k * step
    return out


def _draw_edge(svg: _Svg, layer, a, b, edge: Edge, side: str, dist: float, status: str | None = None):
    d = svg.d
    (x1, y1), (x2, y2) = a, b
    sign = -1 if side == "left" else 1
    xm = x1 + sign * dist
    g = d.g(class_="conn")
    layer.add(g)
    path = d.path(d=f"M {x1} {y1} H {xm} V {y2} H {x2}", class_=f"edge k-{edge.kind} {edge.state}")
    if edge.cable_color:  # the cable's own colour, as recorded in NetBox
        path.attribs["style"] = f"stroke: #{edge.cable_color}"
    tip = [f"{KIND_LABELS[edge.kind]}: {edge.dut_port} → {edge.far_port or edge.state}"]
    if edge.via:
        tip.append(f"via {edge.via_text}")
    if edge.cable:
        tip.append(f"cable {edge.cable}")
    path.set_desc(title="\n".join(tip))
    svg.link(g, edge.cable_url).add(path)

    # Label beside the DUT, above its horizontal run; via pill on the run into the peer.
    svg.text(g, (x1 + sign * 8, y1 - 5), _edge_label(edge), LABEL_W - 14,
             anchor="end" if side == "left" else "start", cls="muted halo", url=edge.cable_url,
             title="\n".join(tip))
    if status:
        dot = d.circle((x1 + sign * (LABEL_W - 14), y1), 5, class_=f"dut-st dut-st-{status}")
        dot.set_desc(title=f"check: {status}")
        g.add(dot)
    if edge.via:
        text = "via " + edge.via_text
        room = abs(x2 - xm) - 16
        w = min(room, len(text) * CHAR + 14)
        cx = (xm + x2) / 2
        g.add(d.rect((cx - w / 2, y2 - 9), (w, 18), rx=9, class_="pill"))
        svg.text(g, (cx, y2 + 4), text, w - 12, anchor="middle", cls="muted", title=text)


__all__ = ["render", "KIND_COLORS", "KIND_ORDER"]
