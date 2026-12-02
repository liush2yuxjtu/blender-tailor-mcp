"""Factory-ready 2D Pattern Exporter for blender-tailor-mcp (AAMA-DXF + Production SVG).

Zero external dependencies (pure Python 3 stdlib).
Generates:
  1. Industry-standard ASCII AAMA-DXF (units: mm) with standard apparel CAD layers:
       - Layer 1:  Cut boundary (net pattern + outward seam allowance offset)
       - Layer 8:  Sewline (net pattern boundary)
       - Layer 7:  Grainline arrow (vertical warp direction)
       - Layer 4:  Seam alignment notches
       - Layer 19: Piece annotation text (panel_id, size, dimensions)
  2. 1:1 mm Production SVG showing net sewline (dashed), cut line with seam allowance (solid),
     grainline arrow, and notches.
"""

import math
import os


def _polygon_area_signed(pts):
    area = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return 0.5 * area


def _offset_polygon_outward(pts, offset_mm):
    """Miter-clamped outward polygon offset in mm for seam allowance."""
    if offset_mm <= 0.0 or len(pts) < 3:
        return [list(p) for p in pts]
    # Ensure CCW winding so right-hand normal points outward
    work = [list(p) for p in pts]
    if _polygon_area_signed(work) < 0:
        work.reverse()

    n = len(work)
    normals = []
    for i in range(n):
        x0, y0 = work[i]
        x1, y1 = work[(i + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        elen = math.hypot(dx, dy)
        if elen < 1e-6:
            normals.append((0.0, 0.0))
        else:
            # For CCW polygon, outward normal is (dy, -dx) / len
            normals.append((dy / elen, -dx / elen))

    out = []
    for i in range(n):
        n_prev = normals[(i - 1) % n]
        n_curr = normals[i]
        bx = n_prev[0] + n_curr[0]
        by = n_prev[1] + n_curr[1]
        blen = math.hypot(bx, by)
        if blen < 1e-6:
            nx, ny = n_curr
            dist = offset_mm
        else:
            nx, ny = bx / blen, by / blen
            cos_half = max(0.35, nx * n_curr[0] + ny * n_curr[1])  # miter clamp
            dist = min(offset_mm * 2.2, offset_mm / cos_half)
        out.append([round(work[i][0] + nx * dist, 2), round(work[i][1] + ny * dist, 2)])
    return out


def _dxf_line(layer, x0, y0, x1, y1):
    return (
        f"0\nLINE\n8\n{layer}\n"
        f"10\n{x0:.3f}\n20\n{y0:.3f}\n30\n0.0\n"
        f"11\n{x1:.3f}\n21\n{y1:.3f}\n31\n0.0\n"
    )


def _dxf_lwpolyline(layer, pts, closed=True):
    lines = [f"0\nLWPOLYLINE\n8\n{layer}\n90\n{len(pts)}\n70\n{1 if closed else 0}\n"]
    for x, y in pts:
        lines.append(f"10\n{x:.3f}\n20\n{y:.3f}\n")
    return "".join(lines)


def _dxf_text(layer, x, y, height, text):
    return (
        f"0\nTEXT\n8\n{layer}\n"
        f"10\n{x:.3f}\n20\n{y:.3f}\n30\n0.0\n"
        f"40\n{height:.2f}\n1\n{text}\n"
    )


def export_production_pattern(ws, out_dir, seam_allowance_mm=10.0, base_name=None):
    """Export both AAMA-DXF and 1:1 mm Production SVG for all panels in a workspace."""
    os.makedirs(out_dir, exist_ok=True)
    stem = base_name or ws.get("name") or ws["workspace_id"]
    dxf_path = os.path.join(out_dir, f"{stem}.dxf")
    svg_path = os.path.join(out_dir, f"{stem}_production.svg")

    dxf_entities = []
    svg_groups = []

    x_cursor = 40.0
    max_h = 0.0
    piece_summary = []

    for pid, panel in ws["panels"].items():
        pts = [[float(p[0]), float(p[1])] for p in panel["points_mm"]]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        w, h = max_x - min_x, max_y - min_y
        max_h = max(max_h, h + 2.0 * seam_allowance_mm)

        # Shift piece into layout coordinates (Y-up for DXF)
        net_dxf = [[round(x_cursor + (p[0] - min_x), 2), round(40.0 + (p[1] - min_y), 2)] for p in pts]
        cut_dxf = _offset_polygon_outward(net_dxf, float(seam_allowance_mm))

        # Layer 1: Cut boundary (with seam allowance); Layer 8: Net sewline
        dxf_entities.append(_dxf_lwpolyline("1", cut_dxf, closed=True))
        dxf_entities.append(_dxf_lwpolyline("8", net_dxf, closed=True))

        # Layer 7: Grainline (vertical arrow at piece center, 60% of piece height)
        cx = x_cursor + 0.5 * w
        gy0 = 40.0 + 0.20 * h
        gy1 = 40.0 + 0.80 * h
        dxf_entities.append(_dxf_line("7", cx, gy0, cx, gy1))
        dxf_entities.append(_dxf_line("7", cx, gy1, cx - 6.0, gy1 - 12.0))
        dxf_entities.append(_dxf_line("7", cx, gy1, cx + 6.0, gy1 - 12.0))

        # Layer 4: Mid-edge alignment notches (5 mm ticks inward on each polygon edge >= 60 mm)
        notches_dxf = []
        n_pts = len(net_dxf)
        for i in range(n_pts):
            x0, y0 = net_dxf[i]
            x1, y1 = net_dxf[(i + 1) % n_pts]
            elen = math.hypot(x1 - x0, y1 - y0)
            if elen >= 60.0:
                mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
                # Inward normal toward piece centroid
                nx, ny = -(y1 - y0) / elen, (x1 - x0) / elen
                if (cx - mx) * nx + ((40.0 + 0.5 * h) - my) * ny < 0:
                    nx, ny = -nx, -ny
                n_end = (mx + nx * 6.0, my + ny * 6.0)
                dxf_entities.append(_dxf_line("4", mx, my, n_end[0], n_end[1]))
                notches_dxf.append((mx, my, n_end[0], n_end[1]))

        # Layer 19: Annotation text
        label = f"{pid} ({w:.0f}x{h:.0f}mm SA+{seam_allowance_mm:.0f}mm)"
        dxf_entities.append(_dxf_text("19", x_cursor + 10.0, 40.0 + 0.5 * h, 10.0, label))

        piece_summary.append({
            "panel_id": pid,
            "net_width_mm": round(w, 1),
            "net_height_mm": round(h, 1),
            "seam_allowance_mm": float(seam_allowance_mm),
            "notch_count": len(notches_dxf),
            "net_dxf": net_dxf,
            "cut_dxf": cut_dxf,
            "grainline": (cx, gy0, gy1),
            "notches": notches_dxf,
            "label": label,
        })
        x_cursor += w + 2.0 * seam_allowance_mm + 45.0

    # Write ASCII AAMA-DXF (R12/AC1009 compatible, mm units)
    dxf_content = (
        "0\nSECTION\n2\nHEADER\n"
        "9\n$INSUNITS\n70\n4\n"
        "0\nENDSEC\n"
        "0\nSECTION\n2\nENTITIES\n"
        + "".join(dxf_entities)
        + "0\nENDSEC\n0\nEOF\n"
    )
    with open(dxf_path, "w", encoding="utf-8") as f:
        f.write(dxf_content)

    # Write 1:1 mm Production SVG (flip Y for SVG coordinate space)
    total_w = x_cursor + 20.0
    total_h = max_h + 100.0
    for ps in piece_summary:
        def to_svg_pts(coords):
            return " ".join(f"{x:.1f},{total_h - y:.1f}" for x, y in coords)

        cx, gy0, gy1 = ps["grainline"]
        notch_svg = "\n".join(
            f'    <line x1="{x0:.1f}" y1="{total_h - y0:.1f}" x2="{x1:.1f}" y2="{total_h - y1:.1f}" stroke="#c0392b" stroke-width="1.5"/>'
            for x0, y0, x1, y1 in ps["notches"]
        )
        svg_groups.append(
            f'  <g id="{ps["panel_id"]}">\n'
            f'    <polygon points="{to_svg_pts(ps["cut_dxf"])}" fill="#fdf6e3" stroke="#111111" stroke-width="1.8"/>\n'
            f'    <polygon points="{to_svg_pts(ps["net_dxf"])}" fill="none" stroke="#1f618d" stroke-width="1.2" stroke-dasharray="6,4"/>\n'
            f'    <line x1="{cx:.1f}" y1="{total_h - gy0:.1f}" x2="{cx:.1f}" y2="{total_h - gy1:.1f}" stroke="#27ae60" stroke-width="1.5"/>\n'
            f'    <polyline points="{cx - 5:.1f},{total_h - gy1 + 10:.1f} {cx:.1f},{total_h - gy1:.1f} {cx + 5:.1f},{total_h - gy1 + 10:.1f}" fill="none" stroke="#27ae60" stroke-width="1.5"/>\n'
            f'{notch_svg}\n'
            f'    <text x="{cx:.1f}" y="{total_h - 0.5 * (gy0 + gy1):.1f}" text-anchor="middle" font-family="sans-serif" font-size="13" fill="#222">{ps["panel_id"]}</text>\n'
            f'    <text x="{cx:.1f}" y="{total_h - 0.5 * (gy0 + gy1) + 17:.1f}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#555">{ps["net_width_mm"]:.0f}x{ps["net_height_mm"]:.0f}mm (SA+{ps["seam_allowance_mm"]:.0f}mm)</text>\n'
            f'  </g>'
        )

    svg_content = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w:.0f}mm" height="{total_h:.0f}mm" viewBox="0 0 {total_w:.0f} {total_h:.0f}">\n'
        f'  <rect width="100%" height="100%" fill="#ffffff"/>\n'
        + "\n".join(svg_groups)
        + "\n</svg>\n"
    )
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(svg_content)

    return {
        "dxf_path": dxf_path,
        "svg_path": svg_path,
        "seam_allowance_mm": float(seam_allowance_mm),
        "panel_count": len(piece_summary),
        "dxf_layers": {"1": "cut_boundary_with_sa", "8": "net_sewline", "7": "grainline", "4": "notches", "19": "labels"},
        "pieces": [
            {k: v for k, v in ps.items() if k in ("panel_id", "net_width_mm", "net_height_mm", "seam_allowance_mm", "notch_count")}
            for ps in piece_summary
        ],
    }
