"""Zero-dependency 2D garment pattern importer for SVG (FreeSewing-compatible) and ASCII DXF.

Outputs normalized 2D panel polygons in millimeters:
    [{"name": str, "side": "front"|"back", "points_mm": [[x, y], ...], "width_mm": float, "height_mm": float}]
"""

import math
import os
import re
import xml.etree.ElementTree as ET


def _sample_cubic(p0, p1, p2, p3, steps=8):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append([x, y])
    return pts


def _sample_quad(p0, p1, p2, steps=6):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0]
        y = mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]
        pts.append([x, y])
    return pts


def parse_svg_path_d(d_str):
    """Parse an SVG path `d` attribute into a list of 2D polyline subpaths."""
    tokens = re.findall(r"[MmLlHhVvCcQqZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", d_str)
    subpaths = []
    cur = [0.0, 0.0]
    start = [0.0, 0.0]
    pts = []
    cmd = None
    i = 0

    def next_f():
        nonlocal i
        val = float(tokens[i])
        i += 1
        return val

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
        if cmd in ("M", "m"):
            x, y = next_f(), next_f()
            if cmd == "m":
                x += cur[0]
                y += cur[1]
            if len(pts) >= 3:
                subpaths.append(pts)
            cur = [x, y]
            start = [x, y]
            pts = [[x, y]]
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            x, y = next_f(), next_f()
            if cmd == "l":
                x += cur[0]
                y += cur[1]
            cur = [x, y]
            pts.append([x, y])
        elif cmd in ("H", "h"):
            x = next_f()
            if cmd == "h":
                x += cur[0]
            cur = [x, cur[1]]
            pts.append([cur[0], cur[1]])
        elif cmd in ("V", "v"):
            y = next_f()
            if cmd == "v":
                y += cur[1]
            cur = [cur[0], y]
            pts.append([cur[0], cur[1]])
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x, y = next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
            if cmd == "c":
                x1 += cur[0]; y1 += cur[1]
                x2 += cur[0]; y2 += cur[1]
                x += cur[0]; y += cur[1]
            pts.extend(_sample_cubic(cur, [x1, y1], [x2, y2], [x, y]))
            cur = [x, y]
        elif cmd in ("Q", "q"):
            x1, y1, x, y = next_f(), next_f(), next_f(), next_f()
            if cmd == "q":
                x1 += cur[0]; y1 += cur[1]
                x += cur[0]; y += cur[1]
            pts.extend(_sample_quad(cur, [x1, y1], [x, y]))
            cur = [x, y]
        elif cmd in ("Z", "z"):
            if len(pts) >= 3:
                subpaths.append(pts)
            cur = list(start)
            pts = []
            cmd = None
        else:
            i += 1

    if len(pts) >= 3:
        subpaths.append(pts)
    return subpaths


def _dedupe_polygon(pts, eps=1e-3):
    cleaned = []
    for p in pts:
        if not cleaned or math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > eps:
            cleaned.append([float(p[0]), float(p[1])])
    if len(cleaned) > 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= eps:
        cleaned.pop()
    return cleaned


def _normalize_panel(name, pts_raw, idx, flip_y=True):
    pts = _dedupe_polygon(pts_raw)
    if len(pts) < 3:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx = 0.5 * (min(xs) + max(xs))
    y_min, y_max = min(ys), max(ys)
    # SVG has Y-down; flip so Y-up corresponds to Z-up on avatar
    norm = []
    for x, y in pts:
        nx = x - cx
        ny = (y_max - y) if flip_y else (y - y_min)
        norm.append([round(nx, 3), round(ny, 3)])

    lname = name.lower()
    if "back" in lname:
        side = "back"
    elif "front" in lname:
        side = "front"
    else:
        side = "front" if idx % 2 == 0 else "back"

    return {
        "name": name,
        "side": side,
        "points_mm": norm,
        "width_mm": round(max(xs) - min(xs), 2),
        "height_mm": round(y_max - y_min, 2),
        "vertex_count": len(norm),
    }


def load_svg_panels(svg_path):
    """Load 2D garment panels from an SVG file (supports FreeSewing part groups and standard paths/polygons)."""
    tree = ET.parse(svg_path)
    root = tree.getroot()
    panels = []

    def strip_ns(tag):
        return tag.split("}", 1)[-1] if "}" in tag else tag

    def walk(elem, group_label=None):
        tag = strip_ns(elem.tag)
        label = elem.attrib.get("id") or elem.attrib.get("data-part") or group_label
        if tag == "path" and "d" in elem.attrib:
            subpaths = parse_svg_path_d(elem.attrib["d"])
            for si, sp in enumerate(subpaths):
                pname = f"{label or 'panel'}_{si}" if len(subpaths) > 1 else (label or f"panel_{len(panels)}")
                p = _normalize_panel(pname, sp, len(panels), flip_y=True)
                if p and p["width_mm"] >= 20.0 and p["height_mm"] >= 20.0:
                    panels.append(p)
        elif tag in ("polygon", "polyline") and "points" in elem.attrib:
            nums = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", elem.attrib["points"])]
            pts = [[nums[j], nums[j + 1]] for j in range(0, len(nums) - 1, 2)]
            pname = label or f"panel_{len(panels)}"
            p = _normalize_panel(pname, pts, len(panels), flip_y=True)
            if p and p["width_mm"] >= 20.0 and p["height_mm"] >= 20.0:
                panels.append(p)
        for child in elem:
            walk(child, label)

    walk(root)
    return panels


def load_dxf_panels(dxf_path):
    """Load closed 2D LWPOLYLINE panels from an ASCII DXF file (units assumed mm)."""
    with open(dxf_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = [line.strip() for line in f]

    panels = []
    i = 0
    n = len(lines)
    while i + 1 < n:
        code = lines[i]
        val = lines[i + 1]
        if code == "0" and val == "LWPOLYLINE":
            i += 2
            layer = f"dxf_panel_{len(panels)}"
            pts = []
            cur_x = None
            while i + 1 < n:
                c, v = lines[i], lines[i + 1]
                if c == "0":
                    break
                if c == "8":
                    layer = v
                elif c == "10":
                    cur_x = float(v)
                elif c == "20" and cur_x is not None:
                    pts.append([cur_x, float(v)])
                    cur_x = None
                i += 2
            p = _normalize_panel(layer, pts, len(panels), flip_y=False)
            if p and p["width_mm"] >= 20.0 and p["height_mm"] >= 20.0:
                panels.append(p)
        else:
            i += 2
    return panels


def load_pattern_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".svg":
        return load_svg_panels(path)
    if ext == ".dxf":
        return load_dxf_panels(path)
    raise ValueError(f"Unsupported pattern format: {ext} (expected .svg or .dxf)")
