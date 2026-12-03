#!/usr/bin/env python3
"""Shared Design-Image-to-Design-Spec Engine (v1.0.0, zero external dependencies).

Used by both `blender-tailor-mcp` (Boat Blender) and `boat-cloandstyle3d` (Boat Style3D)
to bridge conceptual garment design images and 2D/3D pattern engineering:

  1. analyze_design_image  - Extract objective visual cues (bbox, silhouette width profile,
                             symmetry score, dominant garment palette in Hex/sRGB/Linear/RGB255)
                             plus a canonical schema checklist for multimodal agents.
  2. create_design_spec    - Build, enrich, compute flat-pattern shrinkage compensations,
                             validate, and save a canonical `design_spec.json` + summary Markdown.
  3. validate_design_spec  - Deterministically check engineering invariants (seam topology,
                             gather ratios, elastic shrinkage compensation, ease vs stretch class,
                             landmark lengths, neckline/sleeve bounds).
  4. compile_design_spec   - Compile a validated `design_spec.json` into dual-backend execution
                             plans for both `blender-tailor-mcp` and `Style3D Studio` +
                             `garment-verify-mcp`.
"""

import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time
import zlib

SPEC_SCHEMA_VERSION = "1.0.0"

# Body measurement presets matching blender-tailor-mcp/workspace.py plus upper-body landmarks
SIZE_PRESETS_CM = {
    "XS": {
        "height_cm": 160.0, "neck_cm": 32.0, "shoulder_width_cm": 36.5,
        "bust_cm": 80.0, "under_bust_cm": 68.0, "waist_cm": 60.0, "hip_cm": 86.0,
        "back_waist_length_cm": 39.5, "arm_length_cm": 57.0, "bicep_cm": 25.5, "wrist_cm": 14.5,
    },
    "S": {
        "height_cm": 164.0, "neck_cm": 33.0, "shoulder_width_cm": 37.5,
        "bust_cm": 84.0, "under_bust_cm": 72.0, "waist_cm": 64.0, "hip_cm": 90.0,
        "back_waist_length_cm": 40.5, "arm_length_cm": 58.5, "bicep_cm": 27.0, "wrist_cm": 15.0,
    },
    "M": {
        "height_cm": 168.0, "neck_cm": 34.5, "shoulder_width_cm": 39.0,
        "bust_cm": 89.0, "under_bust_cm": 76.0, "waist_cm": 69.0, "hip_cm": 95.0,
        "back_waist_length_cm": 41.5, "arm_length_cm": 60.0, "bicep_cm": 28.5, "wrist_cm": 15.5,
    },
    "L": {
        "height_cm": 171.0, "neck_cm": 36.0, "shoulder_width_cm": 40.5,
        "bust_cm": 95.0, "under_bust_cm": 82.0, "waist_cm": 76.0, "hip_cm": 102.0,
        "back_waist_length_cm": 42.5, "arm_length_cm": 61.5, "bicep_cm": 30.5, "wrist_cm": 16.5,
    },
    "XL": {
        "height_cm": 174.0, "neck_cm": 37.5, "shoulder_width_cm": 42.0,
        "bust_cm": 103.0, "under_bust_cm": 89.0, "waist_cm": 85.0, "hip_cm": 110.0,
        "back_waist_length_cm": 43.5, "arm_length_cm": 62.5, "bicep_cm": 33.0, "wrist_cm": 17.5,
    },
    "XXL": {
        "height_cm": 176.0, "neck_cm": 39.0, "shoulder_width_cm": 43.5,
        "bust_cm": 112.0, "under_bust_cm": 97.0, "waist_cm": 94.0, "hip_cm": 119.0,
        "back_waist_length_cm": 44.5, "arm_length_cm": 63.5, "bicep_cm": 36.0, "wrist_cm": 18.5,
    },
}

# Vertical offset from natural waist (cm); positive = below waist, negative = above waist
HEM_LANDMARK_OFFSET_CM = {
    "cropped": -8.0,
    "natural_waist": 0.0,
    "high_hip": 11.0,
    "low_hip": 20.0,
    "mid_thigh": 38.0,
    "knee": 58.0,
    "midi": 76.0,
    "maxi": 102.0,
}

# Sleeve target fraction of full arm length
SLEEVE_TYPE_FRACTION = {
    "sleeveless": 0.0,
    "cap": 0.16,
    "short": 0.36,
    "elbow": 0.52,
    "three_quarter": 0.75,
    "full": 1.0,
    "bishop": 1.02,
    "puff_full": 1.02,
    "bell": 1.0,
}

# Cross-backend fabric catalog bridging blender-tailor-mcp FABRIC_ENUM and garment-verify-mcp FABRIC_LIMITS
FABRIC_CATALOG = {
    "stretch_velvet": {
        "style3d_role": "velvet",
        "stretch_class": "medium_stretch",
        "min_bust_ease_cm": -2.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 55.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": True,
    },
    "floral_lace": {
        "style3d_role": "lace",
        "stretch_class": "low_stretch",
        "min_bust_ease_cm": 1.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 35.0,
        "pressure_p95_kpa": 7.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "cotton_jersey": {
        "style3d_role": "knit",
        "stretch_class": "high_stretch",
        "min_bust_ease_cm": -4.0,
        "stress_p95_kpa": 22.0,
        "strain_p95_pct": 55.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "french_terry": {
        "style3d_role": "knit",
        "stretch_class": "medium_stretch",
        "min_bust_ease_cm": 2.0,
        "stress_p95_kpa": 22.0,
        "strain_p95_pct": 55.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "woven_cotton": {
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
        "min_bust_ease_cm": 4.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "silk_charmeuse": {
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
        "min_bust_ease_cm": 4.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "chiffon": {
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
        "min_bust_ease_cm": 5.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "sateen": {
        "style3d_role": "woven",
        "stretch_class": "low_stretch",
        "min_bust_ease_cm": 3.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": False,
    },
    "denim": {
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
        "min_bust_ease_cm": 5.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": True,
    },
    "wool_melton": {
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
        "min_bust_ease_cm": 8.0,
        "stress_p95_kpa": 25.0,
        "strain_p95_pct": 18.0,
        "pressure_p95_kpa": 8.0,
        "style3d_remove_diffuse_map_hint": True,
    },
}

FIT_EASE_CM = {
    "skin_tight": {"bust_cm": -2.0, "waist_cm": -2.0, "hip_cm": -2.0},
    "fitted": {"bust_cm": 2.0, "waist_cm": 2.0, "hip_cm": 3.0},
    "semi_fitted": {"bust_cm": 6.0, "waist_cm": 6.0, "hip_cm": 6.0},
    "relaxed": {"bust_cm": 12.0, "waist_cm": 14.0, "hip_cm": 10.0},
    "oversized": {"bust_cm": 22.0, "waist_cm": 26.0, "hip_cm": 18.0},
}

GATHER_RATIO_BOUNDS = {
    "plain": (0.92, 1.15),
    "ease": (1.03, 1.25),
    "gather": (1.25, 2.50),
    "ruching": (1.30, 2.25),
    "smocking": (1.40, 2.80),
}

VALID_ARRANGE_POINTS = {
    "torso_front",
    "torso_front_left",
    "torso_front_right",
    "torso_back",
    "left_arm_sleeve",
    "right_arm_sleeve",
    "neck_collar",
}

VALID_EDGES = {"top", "bottom", "left", "right"}


# ---------------------------------------------------------------------------
# Color Math (sRGB <-> Linear RGB <-> Hex <-> RGB255)
# ---------------------------------------------------------------------------
def srgb_channel_to_linear(c):
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def normalize_color(color_input):
    """Normalize hex string, [r,g,b] (0..1 or 0..255), or dict into all backend formats."""
    if color_input is None:
        return None
    if isinstance(color_input, dict):
        if "hex" in color_input:
            color_input = color_input["hex"]
        elif "rgb_255" in color_input:
            color_input = color_input["rgb_255"]
        elif "srgb_01" in color_input:
            color_input = color_input["srgb_01"]
        else:
            return None

    if isinstance(color_input, str):
        s = color_input.strip().lstrip("#")
        if len(s) == 3:
            s = "".join(ch * 2 for ch in s)
        if len(s) != 6:
            raise ValueError(f"Invalid hex color: {color_input}")
        r255, g255, b255 = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    elif isinstance(color_input, (list, tuple)) and len(color_input) >= 3:
        vals = [float(color_input[0]), float(color_input[1]), float(color_input[2])]
        if max(vals) <= 1.0:
            r255, g255, b255 = (int(round(max(0.0, min(1.0, v)) * 255.0)) for v in vals)
        else:
            r255, g255, b255 = (int(round(max(0.0, min(255.0, v)))) for v in vals)
    else:
        raise ValueError(f"Unsupported color format: {color_input}")

    srgb = [round(r255 / 255.0, 4), round(g255 / 255.0, 4), round(b255 / 255.0, 4)]
    lin = [round(srgb_channel_to_linear(c), 4) for c in srgb]
    return {
        "hex": f"#{r255:02x}{g255:02x}{b255:02x}",
        "rgb_255": [r255, g255, b255],
        "srgb_01": srgb,
        "linear_rgb_01": lin,
        "blender_rgba_linear": [lin[0], lin[1], lin[2], 1.0],
    }


def rgb_to_hsv(r, g, b):
    mx = max(r, g, b)
    mn = min(r, g, b)
    df = mx - mn
    if df == 0:
        h = 0.0
    elif mx == r:
        h = (60.0 * ((g - b) / df) + 360.0) % 360.0
    elif mx == g:
        h = (60.0 * ((b - r) / df) + 120.0) % 360.0
    else:
        h = (60.0 * ((r - g) / df) + 240.0) % 360.0
    s = 0.0 if mx == 0 else df / mx
    return h, s, mx


# ---------------------------------------------------------------------------
# Pure-Python Zero-Dependency PNG Decoder + Optional Non-PNG Converter
# ---------------------------------------------------------------------------
def _paeth_predictor(a, b, c):
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_pure_python(path, max_dim=180):
    """Decode non-interlaced 8-bit PNG using only stdlib struct + zlib and downsample."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    palette = None
    idat_chunks = []

    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _flt, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"PLTE":
            palette = [tuple(chunk[i : i + 3]) for i in range(0, len(chunk), 3)]
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 3, 4, 6):
        raise ValueError(f"Unsupported PNG variant (bit_depth={bit_depth}, color_type={color_type}, interlace={interlace})")

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    bpp = channels
    row_bytes = width * bpp
    raw = zlib.decompress(b"".join(idat_chunks))

    stride_y = max(1, height // max_dim)
    stride_x = max(1, width // max_dim)
    out_rows = []
    prev_row = bytearray(row_bytes)
    offset = 0

    for y in range(height):
        flt = raw[offset]
        offset += 1
        cur = bytearray(raw[offset : offset + row_bytes])
        offset += row_bytes

        if flt == 1:  # Sub
            for i in range(bpp, row_bytes):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif flt == 2:  # Up
            for i in range(row_bytes):
                cur[i] = (cur[i] + prev_row[i]) & 0xFF
        elif flt == 3:  # Average
            for i in range(row_bytes):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif flt == 4:  # Paeth
            for i in range(row_bytes):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + _paeth_predictor(a, b, c)) & 0xFF
        elif flt != 0:
            raise ValueError(f"Unknown PNG filter type: {flt}")

        if y % stride_y == 0:
            sampled = []
            for x in range(0, width, stride_x):
                idx = x * bpp
                if color_type == 2:
                    sampled.append((cur[idx], cur[idx + 1], cur[idx + 2], 255))
                elif color_type == 6:
                    sampled.append((cur[idx], cur[idx + 1], cur[idx + 2], cur[idx + 3]))
                elif color_type == 0:
                    g = cur[idx]
                    sampled.append((g, g, g, 255))
                elif color_type == 4:
                    g = cur[idx]
                    sampled.append((g, g, g, cur[idx + 1]))
                elif color_type == 3 and palette:
                    rgb = palette[cur[idx]] if cur[idx] < len(palette) else (128, 128, 128)
                    sampled.append((rgb[0], rgb[1], rgb[2], 255))
            out_rows.append(sampled)

        prev_row = cur

    return width, height, out_rows


def _load_downsampled_rgba(image_path, max_dim=180):
    """Load any PNG/JPEG/WEBP image into a downsampled 2D list of (r,g,b,a) 0..255 tuples."""
    p = Path(image_path)
    if not p.is_file():
        raise FileNotFoundError(f"Design image not found: {image_path}")

    # Fast path 1: try pure-Python PNG decoder directly
    try:
        return _decode_png_pure_python(str(p), max_dim=max_dim)
    except Exception:
        pass

    # Fallback 2: convert JPEG/WEBP/interlaced PNG to 8-bit PNG via OS tools (sips/ffmpeg/magick)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_png = os.path.join(tmpdir, "converted.png")
        converted = False
        if shutil.which("sips"):
            res = subprocess.run(["sips", "-s", "format", "png", str(p), "--out", tmp_png], capture_output=True)
            converted = res.returncode == 0 and os.path.isfile(tmp_png)
        if not converted and shutil.which("ffmpeg"):
            res = subprocess.run(["ffmpeg", "-y", "-i", str(p), tmp_png], capture_output=True)
            converted = res.returncode == 0 and os.path.isfile(tmp_png)
        if not converted and shutil.which("convert"):
            res = subprocess.run(["convert", str(p), "PNG24:" + tmp_png], capture_output=True)
            converted = res.returncode == 0 and os.path.isfile(tmp_png)
        if converted:
            return _decode_png_pure_python(tmp_png, max_dim=max_dim)

    raise RuntimeError(f"Unable to decode image '{image_path}'. Provide an 8-bit PNG or install sips/ffmpeg/ImageMagick.")


def _median_rgb(pixels):
    if not pixels:
        return (128, 128, 128)
    rs = sorted(p[0] for p in pixels)
    gs = sorted(p[1] for p in pixels)
    bs = sorted(p[2] for p in pixels)
    mid = len(pixels) // 2
    return (rs[mid], gs[mid], bs[mid])


def _rgb_dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


# ---------------------------------------------------------------------------
# Tool 1: analyze_design_image
# ---------------------------------------------------------------------------
def analyze_design_image(image_path, size_preset="M", garment_category="blouse"):
    """Extract objective image cues and return a guided DesignSpec v1 extraction template."""
    size_key = str(size_preset or "M").upper()
    if size_key not in SIZE_PRESETS_CM:
        raise ValueError(f"Unknown size_preset '{size_preset}'. Available: {list(SIZE_PRESETS_CM.keys())}")

    p = Path(image_path)
    sha_short = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    orig_w, orig_h, grid = _load_downsampled_rgba(str(p), max_dim=180)
    gh, gw = len(grid), len(grid[0])

    # Estimate studio background from border ring
    border = []
    for x in range(gw):
        border.append(grid[0][x])
        border.append(grid[gh - 1][x])
    for y in range(gh):
        border.append(grid[y][0])
        border.append(grid[y][gw - 1])
    has_alpha = any(px[3] < 245 for row in grid for px in row)
    bg_rgb = _median_rgb(border)

    # Foreground mask & garment-color mask (distinguishing colorful garment from neutral mannequin)
    fg_mask = [[False] * gw for _ in range(gh)]
    garment_mask = [[False] * gw for _ in range(gh)]
    fg_pixels = []
    garment_pixels = []
    neutral_fg_count = 0

    for y in range(gh):
        for x in range(gw):
            r, g, b, a = grid[y][x]
            is_fg = (a > 128) if has_alpha else (_rgb_dist((r, g, b), bg_rgb) > 28.0)
            if is_fg:
                fg_mask[y][x] = True
                fg_pixels.append((r, g, b))
                _h, sat, val = rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                # Separate garment pixels from neutral grey/cream/beige linen dress-form pixels
                is_linen_form = (sat < 0.36 and val > 0.55)
                if (sat >= 0.36 or val <= 0.28) and not is_linen_form:
                    garment_mask[y][x] = True
                    garment_pixels.append((r, g, b))
                else:
                    neutral_fg_count += 1

    # Use garment_mask if it covers enough area (e.g. colored garment on neutral mannequin);
    # otherwise fall back to full fg_mask (e.g. white/ivory/black garment).
    use_garment_mask = len(garment_pixels) >= max(50, int(0.15 * max(len(fg_pixels), 1)))
    active_mask = garment_mask if use_garment_mask else fg_mask
    active_pixels = garment_pixels if use_garment_mask else fg_pixels

    xs = [x for y in range(gh) for x in range(gw) if active_mask[y][x]]
    ys = [y for y in range(gh) for x in range(gw) if active_mask[y][x]]
    if xs and ys:
        x0, x1 = min(xs), max(xs) + 1
        y0, y1 = min(ys), max(ys) + 1
    else:
        x0, y0, x1, y1 = 0, 0, gw, gh

    bw = max(x1 - x0, 1)
    bh = max(y1 - y0, 1)
    sil_aspect = round((bw / gw * orig_w) / max(bh / gh * orig_h, 1.0), 3)

    # Vertical silhouette width profile across 10%..90% height bands
    width_profile = {}
    for pct_h in range(10, 100, 10):
        ry = min(gh - 1, y0 + int(round((pct_h / 100.0) * (bh - 1))))
        row_xs = [x for x in range(x0, x1) if active_mask[ry][x]]
        span = (max(row_xs) - min(row_xs) + 1) / bw if row_xs else 0.0
        width_profile[f"h_{pct_h:02d}pct"] = round(span, 3)

    # Left-right mirror symmetry IoU inside active bbox
    inter = union = 0
    for y in range(y0, y1):
        for dx in range(bw):
            a_bit = active_mask[y][x0 + dx]
            b_bit = active_mask[y][x1 - 1 - dx]
            if a_bit and b_bit:
                inter += 1
            if a_bit or b_bit:
                union += 1
    sym_score = round(inter / max(union, 1), 3)

    # Quantize active garment pixels into 16-level bins and extract top distinct palette clusters
    bins = Counter()
    bin_sums = {}
    for r, g, b in active_pixels:
        key = (r >> 4, g >> 4, b >> 4)
        bins[key] += 1
        s = bin_sums.get(key)
        if s is None:
            bin_sums[key] = [r, g, b, 1]
        else:
            s[0] += r
            s[1] += g
            s[2] += b
            s[3] += 1

    total_act = max(len(active_pixels), 1)
    clusters = []
    for key, _cnt in bins.most_common(40):
        sr, sg, sb, n = bin_sums[key]
        mean_rgb = [int(round(sr / n)), int(round(sg / n)), int(round(sb / n))]
        merged = False
        for c in clusters:
            if _rgb_dist(mean_rgb, c["rgb"]) < 36.0:
                c["count"] += n
                merged = True
                break
        if not merged:
            clusters.append({"rgb": mean_rgb, "count": n})
        if len(clusters) >= 4:
            break

    palette = []
    for c in sorted(clusters, key=lambda item: item["count"], reverse=True):
        nc = normalize_color(c["rgb"])
        nc["coverage_pct"] = round(c["count"] * 100.0 / total_act, 1)
        palette.append(nc)

    dominant_color = palette[0] if palette else normalize_color([180, 140, 60])
    neutral_ratio = round(neutral_fg_count / max(len(fg_pixels), 1), 3)

    return {
        "schema_version": SPEC_SCHEMA_VERSION,
        "image_info": {
            "path": str(p.resolve()),
            "sha256_short": sha_short,
            "width_px": orig_w,
            "height_px": orig_h,
            "image_aspect_ratio": round(orig_w / max(orig_h, 1), 3),
            "background_rgb_255": list(bg_rgb),
        },
        "visual_cues": {
            "segmentation_mode": "chromatic_garment_over_neutral_form" if use_garment_mask else "full_foreground",
            "detected_neutral_mannequin_ratio": neutral_ratio,
            "foreground_bbox_norm": {
                "x0": round(x0 / gw, 3),
                "y0": round(y0 / gh, 3),
                "x1": round(x1 / gw, 3),
                "y1": round(y1 / gh, 3),
                "width_frac": round(bw / gw, 3),
                "height_frac": round(bh / gh, 3),
            },
            "silhouette_aspect_ratio": sil_aspect,
            "width_profile_10_to_90pct": width_profile,
            "left_right_symmetry_iou": sym_score,
            "dominant_color": dominant_color,
            "palette": palette,
        },
        "body_reference": {
            "size_preset": size_key,
            "measurements_cm": dict(SIZE_PRESETS_CM[size_key]),
        },
        "agent_extraction_checklist": [
            "1. Confirm garment_category, target size_preset (check dress-form label if visible, e.g. SIZE M), and fit_intent.",
            "2. Identify silhouette landmarks: hem_landmark (cropped|natural_waist|high_hip|low_hip|mid_thigh|knee|midi|maxi), neckline_type & neckline_drop_cm, sleeve_type, cuff_height_cm.",
            "3. Segment distinct fabric & trim zones (e.g. primary body stretch_velvet vs neckline/shoulder floral_lace vs scalloped trim) and assign Blender FABRIC_CATALOG presets + extracted hex/linear colors.",
            "4. Capture construction_details that change flat 2D pattern geometry: elastic ruching ratio (e.g. CF elastic_ratio=0.60 requires flat_length = finished_length / 0.60), sleeve puff/bishop gather ratio, smocked cuff rows.",
            "5. List required 2D panels (with target finished dimensions & arrange_point) and seams (with gather_intent: plain|ease|gather|ruching|smocking), then call create_design_spec to validate and compile for Blender + Style3D.",
        ],
        "design_spec_template": {
            "name": f"{garment_category}_{size_key.lower()}",
            "reference_image_path": str(p.resolve()),
            "garment_category": garment_category,
            "size_preset": size_key,
            "fit_intent": "fitted",
            "silhouette": {
                "hem_landmark": "high_hip",
                "finished_cb_length_cm": round(SIZE_PRESETS_CM[size_key]["back_waist_length_cm"] + 11.0, 1),
                "finished_cf_length_cm": round(SIZE_PRESETS_CM[size_key]["back_waist_length_cm"] + 11.0, 1),
                "neckline_type": "deep_v",
                "neckline_drop_cm": 21.0,
                "sleeve_type": "bishop",
                "finished_sleeve_length_cm": SIZE_PRESETS_CM[size_key]["arm_length_cm"],
                "cuff_height_cm": 9.0,
                "symmetry": "symmetric" if sym_score >= 0.85 else "asymmetric",
            },
            "zones": [
                {
                    "zone_id": "main_body",
                    "fabric_preset": "stretch_velvet",
                    "color": dominant_color["hex"],
                    "sheerness": "opaque",
                    "surface_finish": "crushed_velvet",
                }
            ],
            "construction_details": [],
            "panels": [],
            "seams": [],
        },
    }


# ---------------------------------------------------------------------------
# Tool 2 & 3: create_design_spec & validate_design_spec
# ---------------------------------------------------------------------------
def _compute_spec_derivations_and_validate(raw_spec):
    """Normalize, enrich with engineering math, validate invariants, and build dual plans."""
    errors = []
    warnings = []

    spec = json.loads(json.dumps(raw_spec))  # deep copy
    spec["schema_version"] = SPEC_SCHEMA_VERSION
    spec["name"] = str(spec.get("name") or "untitled_garment").strip()
    spec["garment_category"] = str(spec.get("garment_category") or "blouse").strip().lower()
    spec["fit_intent"] = str(spec.get("fit_intent") or "fitted").strip().lower()
    if spec["fit_intent"] not in FIT_EASE_CM:
        errors.append(f"Invalid fit_intent '{spec['fit_intent']}'. Use one of: {list(FIT_EASE_CM.keys())}")

    # 1. Body measurements
    size_key = str(spec.get("size_preset") or "M").upper()
    if size_key not in SIZE_PRESETS_CM:
        errors.append(f"Unknown size_preset '{size_key}'. Use one of: {list(SIZE_PRESETS_CM.keys())}")
        base_meas = dict(SIZE_PRESETS_CM["M"])
    else:
        base_meas = dict(SIZE_PRESETS_CM[size_key])
    spec["size_preset"] = size_key

    custom_meas = spec.get("measurements_cm") or {}
    for k, v in custom_meas.items():
        base_meas[k] = round(float(v), 2)
    spec["measurements_cm"] = base_meas

    # 2. Fabric zones & color normalization
    zones = spec.get("zones") or []
    if not zones:
        errors.append("At least one fabric zone is required in 'zones'.")
    zone_map = {}
    normalized_zones = []
    for z in zones:
        zid = str(z.get("zone_id") or "").strip()
        if not zid:
            errors.append("Every item in 'zones' must define a non-empty 'zone_id'.")
            continue
        preset = str(z.get("fabric_preset") or "woven_cotton").strip()
        if preset not in FABRIC_CATALOG:
            errors.append(f"Zone '{zid}' uses unknown fabric_preset '{preset}'. Valid: {list(FABRIC_CATALOG.keys())}")
            fmeta = FABRIC_CATALOG["woven_cotton"]
        else:
            fmeta = FABRIC_CATALOG[preset]
        color_norm = normalize_color(z.get("color")) if z.get("color") is not None else None
        nz = dict(z)
        nz["zone_id"] = zid
        nz["fabric_preset"] = preset
        nz["style3d_role"] = fmeta["style3d_role"]
        nz["stretch_class"] = fmeta["stretch_class"]
        nz["physics_limits"] = {
            "stress_p95_kpa": fmeta["stress_p95_kpa"],
            "strain_p95_pct": fmeta["strain_p95_pct"],
            "pressure_p95_kpa": fmeta["pressure_p95_kpa"],
        }
        if color_norm:
            nz["color"] = color_norm
        if fmeta["style3d_remove_diffuse_map_hint"]:
            warnings.append(
                f"Zone '{zid}' ({preset}): in Style3D Studio call Fabric.RemoveMap on base diffuse map before Material.ChangeProperty RGB tint so color is not darkened."
            )
        normalized_zones.append(nz)
        zone_map[zid] = nz
    spec["zones"] = normalized_zones

    primary_zone = normalized_zones[0] if normalized_zones else {
        "zone_id": "main_body",
        "fabric_preset": "woven_cotton",
        "style3d_role": "woven",
        "stretch_class": "non_stretch",
    }
    primary_fmeta = FABRIC_CATALOG.get(primary_zone["fabric_preset"], FABRIC_CATALOG["woven_cotton"])

    # 3. Silhouette & landmark derivations
    sil = dict(spec.get("silhouette") or {})
    hem_landmark = str(sil.get("hem_landmark") or "high_hip").strip().lower()
    if hem_landmark not in HEM_LANDMARK_OFFSET_CM:
        errors.append(f"Unknown hem_landmark '{hem_landmark}'. Valid: {list(HEM_LANDMARK_OFFSET_CM.keys())}")
        hem_offset = 11.0
    else:
        hem_offset = HEM_LANDMARK_OFFSET_CM[hem_landmark]
    expected_length_cm = round(base_meas["back_waist_length_cm"] + hem_offset, 1)

    finished_cb_cm = float(sil.get("finished_cb_length_cm", expected_length_cm))
    finished_cf_cm = float(sil.get("finished_cf_length_cm", finished_cb_cm))
    neckline_drop_cm = float(sil.get("neckline_drop_cm", 8.0))
    sleeve_type = str(sil.get("sleeve_type") or "full").strip().lower()
    cuff_height_cm = float(sil.get("cuff_height_cm", 0.0))
    expected_sleeve_cm = round(base_meas["arm_length_cm"] * SLEEVE_TYPE_FRACTION.get(sleeve_type, 1.0), 1)
    finished_sleeve_cm = float(sil.get("finished_sleeve_length_cm", expected_sleeve_cm))

    if neckline_drop_cm < 0 or neckline_drop_cm >= finished_cf_cm - 5.0:
        errors.append(
            f"Invalid neckline_drop_cm ({neckline_drop_cm} cm) relative to finished_cf_length_cm ({finished_cf_cm} cm)."
        )
    if abs(finished_cb_cm - expected_length_cm) > 10.0:
        warnings.append(
            f"finished_cb_length_cm ({finished_cb_cm} cm) differs by >10 cm from '{hem_landmark}' anatomical target ({expected_length_cm} cm)."
        )
    if sleeve_type != "sleeveless" and cuff_height_cm >= finished_sleeve_cm * 0.45:
        errors.append(f"cuff_height_cm ({cuff_height_cm} cm) is implausibly large vs finished_sleeve_length_cm ({finished_sleeve_cm} cm).")

    sil["hem_landmark"] = hem_landmark
    sil["anatomical_target_length_cm"] = expected_length_cm
    sil["finished_cb_length_cm"] = round(finished_cb_cm, 1)
    sil["finished_cf_length_cm"] = round(finished_cf_cm, 1)
    sil["neckline_drop_cm"] = round(neckline_drop_cm, 1)
    sil["sleeve_type"] = sleeve_type
    sil["finished_sleeve_length_cm"] = round(finished_sleeve_cm, 1)
    sil["cuff_height_cm"] = round(cuff_height_cm, 1)
    spec["silhouette"] = sil

    # 4. Target garment circumferences & ease vs fabric stretch check
    fit_ease = FIT_EASE_CM.get(spec["fit_intent"], FIT_EASE_CM["fitted"])
    target_ease = dict(spec.get("ease_cm") or {})
    bust_ease = float(target_ease.get("bust_cm", fit_ease["bust_cm"]))
    waist_ease = float(target_ease.get("waist_cm", fit_ease["waist_cm"]))
    hip_ease = float(target_ease.get("hip_cm", fit_ease["hip_cm"]))

    if bust_ease < primary_fmeta["min_bust_ease_cm"]:
        errors.append(
            f"bust_ease ({bust_ease} cm) is below safe minimum ({primary_fmeta['min_bust_ease_cm']} cm) for primary fabric '{primary_zone['fabric_preset']}' ({primary_fmeta['stretch_class']})."
        )

    derived_garment_cm = {
        "target_bust_cm": round(base_meas["bust_cm"] + bust_ease, 1),
        "target_waist_cm": round(base_meas["waist_cm"] + waist_ease, 1),
        "target_hip_cm": round(base_meas["hip_cm"] + hip_ease, 1),
        "target_cuff_circ_cm": round(base_meas["wrist_cm"] + (1.5 if primary_fmeta["stretch_class"] != "non_stretch" else 3.5), 1),
        "ease_cm": {"bust_cm": bust_ease, "waist_cm": waist_ease, "hip_cm": hip_ease},
    }

    # 5. Construction details (elastic shrinkage compensation math)
    details = spec.get("construction_details") or []
    derived_details = []
    panel_elastic_overrides = {}
    for d in details:
        nd = dict(d)
        ratio = d.get("elastic_ratio")
        fin_mm = d.get("finished_length_mm")
        if ratio is not None:
            ratio = float(ratio)
            if not (0.25 <= ratio <= 1.0):
                errors.append(f"Construction detail '{d.get('detail_id', 'unnamed')}' has invalid elastic_ratio={ratio} (expected 0.25..1.0).")
            elif fin_mm is not None:
                fin_mm = float(fin_mm)
                flat_mm = round(fin_mm / ratio, 1)
                nd["required_flat_length_mm"] = flat_mm
                nd["shrinkage_compensation_mm"] = round(flat_mm - fin_mm, 1)
                for pid in d.get("affects_panels") or []:
                    panel_elastic_overrides[pid] = {
                        "elastic_ratio": ratio,
                        "finished_length_mm": fin_mm,
                        "required_flat_length_mm": flat_mm,
                    }
        derived_details.append(nd)
    spec["construction_details"] = derived_details

    # 6. Panels normalization & shrinkage check
    panels = spec.get("panels") or []
    panel_map = {}
    normalized_panels = []
    for p in panels:
        pid = str(p.get("panel_id") or "").strip()
        if not pid:
            errors.append("Every panel must have a non-empty 'panel_id'.")
            continue
        np = dict(p)
        zid = str(p.get("zone_id") or primary_zone["zone_id"])
        if zid not in zone_map and zone_map:
            errors.append(f"Panel '{pid}' references unknown zone_id '{zid}'.")
        z_info = zone_map.get(zid, primary_zone)
        np["zone_id"] = zid
        np["fabric_preset"] = z_info["fabric_preset"]
        np["style3d_role"] = z_info["style3d_role"]
        if "color" in p and p["color"] is not None:
            np["color"] = normalize_color(p["color"])
        elif "color" in z_info:
            np["color"] = z_info["color"]

        arr_pt = p.get("arrange_point")
        if arr_pt and arr_pt not in VALID_ARRANGE_POINTS:
            warnings.append(f"Panel '{pid}' arrange_point '{arr_pt}' is not a standard blender-tailor-mcp point ({sorted(VALID_ARRANGE_POINTS)}).")

        el_ratio = float(p.get("elastic_ratio", panel_elastic_overrides.get(pid, {}).get("elastic_ratio", 1.0)))
        w_mm = float(p.get("flat_width_mm", p.get("width_mm", 0.0)))
        fin_h_mm = p.get("finished_height_mm")
        flat_h_mm = p.get("flat_height_mm", p.get("height_mm"))

        if flat_h_mm is None and fin_h_mm is not None:
            flat_h_mm = round(float(fin_h_mm) / max(el_ratio, 0.25), 1)
        elif flat_h_mm is not None and fin_h_mm is None:
            flat_h_mm = float(flat_h_mm)
            fin_h_mm = round(flat_h_mm * el_ratio, 1)
        elif flat_h_mm is not None and fin_h_mm is not None:
            flat_h_mm = float(flat_h_mm)
            fin_h_mm = float(fin_h_mm)
            expected_flat = round(fin_h_mm / max(el_ratio, 0.25), 1)
            if el_ratio < 0.99 and flat_h_mm < expected_flat - 15.0:
                errors.append(
                    f"Panel '{pid}' under-compensates elastic shrinkage: flat_height_mm={flat_h_mm} with elastic_ratio={el_ratio} "
                    f"will shrink to {round(flat_h_mm * el_ratio, 1)} mm (below finished_height_mm={fin_h_mm} mm; need >= {expected_flat} mm)."
                )
        else:
            flat_h_mm = 0.0
            fin_h_mm = 0.0
            warnings.append(f"Panel '{pid}' has no height_mm / finished_height_mm specified.")

        if w_mm <= 0.0:
            warnings.append(f"Panel '{pid}' has no positive width_mm / flat_width_mm specified.")

        np["elastic_ratio"] = round(el_ratio, 3)
        np["flat_width_mm"] = round(w_mm, 1)
        np["flat_height_mm"] = round(float(flat_h_mm), 1)
        np["finished_height_mm"] = round(float(fin_h_mm), 1)
        normalized_panels.append(np)
        panel_map[pid] = np
    spec["panels"] = normalized_panels

    # 7. Seams topology & gather ratio validation
    seams = spec.get("seams") or []
    normalized_seams = []
    for s in seams:
        sid = str(s.get("seam_id") or "").strip()
        pa = str(s.get("panel_a") or "").strip()
        pb = str(s.get("panel_b") or "").strip()
        ea = str(s.get("edge_a") or "").strip().lower()
        eb = str(s.get("edge_b") or "").strip().lower()
        intent = str(s.get("gather_intent") or "plain").strip().lower()

        if not sid:
            errors.append("Every seam must have a non-empty 'seam_id'.")
            continue
        if pa not in panel_map:
            errors.append(f"Seam '{sid}' references unknown panel_a '{pa}'.")
        if pb not in panel_map:
            errors.append(f"Seam '{sid}' references unknown panel_b '{pb}'.")
        if ea not in VALID_EDGES:
            errors.append(f"Seam '{sid}' edge_a '{ea}' must be in {sorted(VALID_EDGES)}.")
        if eb not in VALID_EDGES:
            errors.append(f"Seam '{sid}' edge_b '{eb}' must be in {sorted(VALID_EDGES)}.")
        if intent not in GATHER_RATIO_BOUNDS:
            errors.append(f"Seam '{sid}' gather_intent '{intent}' must be in {list(GATHER_RATIO_BOUNDS.keys())}.")

        ra = s.get("range_a") or [0.0, 1.0]
        rb = s.get("range_b") or [0.0, 1.0]
        la = s.get("length_a_mm")
        lb = s.get("length_b_mm")
        if la is None and pa in panel_map and ea in VALID_EDGES:
            span_a = panel_map[pa]["flat_width_mm"] if ea in ("top", "bottom") else panel_map[pa]["flat_height_mm"]
            la = round(abs(float(ra[1]) - float(ra[0])) * span_a, 1)
        if lb is None and pb in panel_map and eb in VALID_EDGES:
            span_b = panel_map[pb]["flat_width_mm"] if eb in ("top", "bottom") else panel_map[pb]["flat_height_mm"]
            lb = round(abs(float(rb[1]) - float(rb[0])) * span_b, 1)

        ratio = None
        if la and lb and float(la) > 0 and float(lb) > 0:
            ratio = round(max(float(la), float(lb)) / min(float(la), float(lb)), 3)
            lo, hi = GATHER_RATIO_BOUNDS.get(intent, (0.92, 1.15))
            if ratio < lo or ratio > hi:
                msg = (
                    f"Seam '{sid}' ({pa}.{ea}={la}mm <-> {pb}.{eb}={lb}mm) ratio={ratio} "
                    f"is outside '{intent}' bounds [{lo}, {hi}]."
                )
                if intent == "plain" and ratio > 1.25:
                    errors.append(msg)
                else:
                    warnings.append(msg)

        ns = dict(s)
        ns["seam_id"] = sid
        ns["panel_a"] = pa
        ns["edge_a"] = ea
        ns["range_a"] = [float(ra[0]), float(ra[1])]
        ns["panel_b"] = pb
        ns["edge_b"] = eb
        ns["range_b"] = [float(rb[0]), float(rb[1])]
        ns["gather_intent"] = intent
        ns["length_a_mm"] = round(float(la), 1) if la is not None else None
        ns["length_b_mm"] = round(float(lb), 1) if lb is not None else None
        ns["computed_gather_ratio"] = ratio
        ns["reverse"] = bool(s.get("reverse", False))
        normalized_seams.append(ns)
    spec["seams"] = normalized_seams

    spec["derived_dimensions"] = derived_garment_cm
    spec["validation"] = {
        "valid": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    spec["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return spec


def compile_design_spec(spec):
    """Compile a validated DesignSpec v1 into ready-to-use Blender & Style3D backend plans."""
    validated = _compute_spec_derivations_and_validate(spec)
    meas = validated["measurements_cm"]
    zones = validated["zones"]
    primary_zone = zones[0] if zones else {"fabric_preset": "woven_cotton", "style3d_role": "woven"}
    primary_color = primary_zone.get("color")

    # Blender-Tailor-MCP plan
    blender_panels = []
    for p in validated["panels"]:
        pcol = p.get("color") or primary_color
        blender_panels.append({
            "panel_id": p["panel_id"],
            "flat_width_mm": p["flat_width_mm"],
            "flat_height_mm": p["flat_height_mm"],
            "finished_height_mm": p["finished_height_mm"],
            "elastic_ratio": p["elastic_ratio"],
            "arrange_point": p.get("arrange_point"),
            "color_linear_rgba": pcol["blender_rgba_linear"] if pcol else None,
            "fabric_preset": p["fabric_preset"],
        })

    blender_seams = [
        {
            "seam_id": s["seam_id"],
            "panel_a": s["panel_a"],
            "edge_a": s["edge_a"],
            "range_a": s["range_a"],
            "panel_b": s["panel_b"],
            "edge_b": s["edge_b"],
            "range_b": s["range_b"],
            "reverse": s["reverse"],
            "gather_intent": s["gather_intent"],
            "expected_ratio": s["computed_gather_ratio"],
        }
        for s in validated["seams"]
    ]

    blender_plan = {
        "backend": "blender-tailor-mcp",
        "create_workspace": {
            "name": validated["name"],
            "fabric_preset": primary_zone["fabric_preset"],
        },
        "set_avatar_measurements": {
            "size_preset": validated["size_preset"],
            "measurements_cm": {
                k: meas[k]
                for k in ("height_cm", "neck_cm", "shoulder_width_cm", "bust_cm", "under_bust_cm", "waist_cm", "hip_cm")
                if k in meas
            },
        },
        "panels": blender_panels,
        "seams": blender_seams,
        "verification_targets": {
            "reference_image_path": validated.get("reference_image_path"),
            "max_mean_seam_gap_mm": 25.0,
            "max_symmetry_offset_mm": 20.0,
            "max_penetration_vertices_gt_2mm": 0,
            "min_silhouette_iou": 0.60,
            "max_color_delta_e_cie76": 18.0,
        },
    }

    # Style3D Studio + garment-verify-mcp plan
    fabric_roles = {p["panel_id"]: p["style3d_role"] for p in validated["panels"]}
    style3d_fabrics = []
    for z in zones:
        fmeta = FABRIC_CATALOG.get(z["fabric_preset"], FABRIC_CATALOG["woven_cotton"])
        zcol = z.get("color")
        style3d_fabrics.append({
            "zone_id": z["zone_id"],
            "fabric_preset": z["fabric_preset"],
            "style3d_role": z["style3d_role"],
            "tint_rgb_255": zcol["rgb_255"] if zcol else None,
            "hex": zcol["hex"] if zcol else None,
            "remove_diffuse_map_before_tint": fmeta["style3d_remove_diffuse_map_hint"],
            "gate1_limits": z.get("physics_limits"),
        })

    style3d_plan = {
        "backend": "style3d-studio + garment-verify-mcp",
        "avatar_size_preset": validated["size_preset"],
        "avatar_measurements_cm": meas,
        "fabrics": style3d_fabrics,
        "panel_count": len(validated["panels"]),
        "expected_seam_count": len(validated["seams"]),
        "verify_seaming_and_arrangement_args": {
            "expectedSeamCount": len(validated["seams"]),
            "maxStructuralSeamRatio": 1.15,
        },
        "verify_physics_and_tension_wrinkles_args": {
            "fabricRoles": fabric_roles,
        },
        "capture_design_comparison_args": {
            "referenceImagePath": validated.get("reference_image_path"),
            "views": ["Front", "Back", "Right"],
        },
        "spec_proportion_targets": {
            "hem_landmark": validated["silhouette"]["hem_landmark"],
            "finished_cb_length_cm": validated["silhouette"]["finished_cb_length_cm"],
            "finished_cf_length_cm": validated["silhouette"]["finished_cf_length_cm"],
            "neckline_drop_cm": validated["silhouette"]["neckline_drop_cm"],
            "finished_sleeve_length_cm": validated["silhouette"]["finished_sleeve_length_cm"],
            "cuff_height_cm": validated["silhouette"]["cuff_height_cm"],
        },
    }

    return {
        "schema_version": SPEC_SCHEMA_VERSION,
        "name": validated["name"],
        "validation": validated["validation"],
        "blender_tailor_plan": blender_plan,
        "style3d_plan": style3d_plan,
    }


def render_spec_markdown(spec):
    """Render a clean human-readable Markdown tech-pack summary from a validated DesignSpec v1."""
    sil = spec.get("silhouette") or {}
    meas = spec.get("measurements_cm") or {}
    der = spec.get("derived_dimensions") or {}
    val = spec.get("validation") or {}

    lines = [
        f"# Design Spec: {spec.get('name')}",
        "",
        f"- **Schema Version**: `{spec.get('schema_version')}`",
        f"- **Category / Size / Fit**: `{spec.get('garment_category')}` / `{spec.get('size_preset')}` / `{spec.get('fit_intent')}`",
        f"- **Reference Image**: `{spec.get('reference_image_path') or 'none'}`",
        f"- **Validation**: `{'PASS' if val.get('valid') else 'FAIL'}` (errors: {val.get('error_count', 0)}, warnings: {val.get('warning_count', 0)})",
        "",
        "## 1. Body & Target Garment Dimensions (cm)",
        "",
        "| Metric | Body (cm) | Ease (cm) | Target Garment (cm) |",
        "|---|---:|---:|---:|",
        f"| Bust | {meas.get('bust_cm')} | {der.get('ease_cm', {}).get('bust_cm')} | {der.get('target_bust_cm')} |",
        f"| Waist | {meas.get('waist_cm')} | {der.get('ease_cm', {}).get('waist_cm')} | {der.get('target_waist_cm')} |",
        f"| Hip | {meas.get('hip_cm')} | {der.get('ease_cm', {}).get('hip_cm')} | {der.get('target_hip_cm')} |",
        "",
        "## 2. Silhouette & Landmarks",
        "",
        f"- **Hem Landmark**: `{sil.get('hem_landmark')}` (anatomical target `{sil.get('anatomical_target_length_cm')} cm`)",
        f"- **Finished CB / CF Length**: `{sil.get('finished_cb_length_cm')} cm` / `{sil.get('finished_cf_length_cm')} cm`",
        f"- **Neckline**: `{sil.get('neckline_type')}` (drop `{sil.get('neckline_drop_cm')} cm`)",
        f"- **Sleeve / Cuff**: `{sil.get('sleeve_type')}` (`{sil.get('finished_sleeve_length_cm')} cm`), cuff height `{sil.get('cuff_height_cm')} cm`",
        "",
        "## 3. Fabric & Trim Zones",
        "",
        "| Zone | Blender Preset | Style3D Role | Stretch | Hex | Linear RGB (Blender) |",
        "|---|---|---|---|---|---|",
    ]
    for z in spec.get("zones") or []:
        c = z.get("color") or {}
        lines.append(
            f"| `{z['zone_id']}` | `{z['fabric_preset']}` | `{z['style3d_role']}` | `{z['stretch_class']}` | `{c.get('hex', '-')}` | `{c.get('linear_rgb_01', '-')}` |"
        )

    lines += [
        "",
        "## 4. Panels (2D Flat vs Finished)",
        "",
        "| Panel | Zone | Flat W x H (mm) | Elastic Ratio | Finished H (mm) | Arrange Point |",
        "|---|---|---:|---:|---:|---|",
    ]
    for p in spec.get("panels") or []:
        lines.append(
            f"| `{p['panel_id']}` | `{p['zone_id']}` | {p['flat_width_mm']} x {p['flat_height_mm']} | {p['elastic_ratio']} | {p['finished_height_mm']} | `{p.get('arrange_point') or '-'}` |"
        )

    lines += [
        "",
        "## 5. Seams & Gather Ratios",
        "",
        "| Seam | Panel A Edge | Panel B Edge | Intent | Ratio |",
        "|---|---|---|---|---:|",
    ]
    for s in spec.get("seams") or []:
        lines.append(
            f"| `{s['seam_id']}` | `{s['panel_a']}.{s['edge_a']}` ({s.get('length_a_mm')} mm) | `{s['panel_b']}.{s['edge_b']}` ({s.get('length_b_mm')} mm) | `{s['gather_intent']}` | {s.get('computed_gather_ratio')} |"
        )

    if val.get("errors") or val.get("warnings"):
        lines += ["", "## 6. Validation Notes", ""]
        for e in val.get("errors") or []:
            lines.append(f"- **ERROR**: {e}")
        for w in val.get("warnings") or []:
            lines.append(f"- **WARN**: {w}")

    return "\n".join(lines) + "\n"


def create_design_spec(spec_payload, output_path=None):
    """Create, enrich, validate, compile, and optionally persist a DesignSpec v1 JSON + Markdown."""
    validated = _compute_spec_derivations_and_validate(spec_payload)
    compiled = compile_design_spec(validated)
    result = {
        "spec": validated,
        "validation": validated["validation"],
        "blender_tailor_plan": compiled["blender_tailor_plan"],
        "style3d_plan": compiled["style3d_plan"],
    }

    if output_path:
        out_p = Path(output_path)
        if out_p.suffix.lower() != ".json":
            out_p.mkdir(parents=True, exist_ok=True)
            json_path = out_p / "design_spec.json"
            md_path = out_p / "design_spec_summary.md"
        else:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            json_path = out_p
            md_path = out_p.with_name(out_p.stem + "_summary.md")

        json_path.write_text(json.dumps(validated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(render_spec_markdown(validated), encoding="utf-8")
        result["saved_files"] = {
            "design_spec_json": str(json_path.resolve()),
            "design_spec_summary_md": str(md_path.resolve()),
        }

    return result


def validate_design_spec(spec_or_path):
    """Validate a DesignSpec v1 dict or JSON file path."""
    if isinstance(spec_or_path, str):
        raw = json.loads(Path(spec_or_path).read_text(encoding="utf-8"))
    else:
        raw = spec_or_path
    validated = _compute_spec_derivations_and_validate(raw)
    return {
        "name": validated["name"],
        "validation": validated["validation"],
        "derived_dimensions": validated["derived_dimensions"],
        "panel_count": len(validated["panels"]),
        "seam_count": len(validated["seams"]),
        "spec": validated,
    }


def load_and_compile_design_spec(spec_or_path):
    if isinstance(spec_or_path, str):
        raw = json.loads(Path(spec_or_path).read_text(encoding="utf-8"))
    else:
        raw = spec_or_path
    return compile_design_spec(raw)


# ---------------------------------------------------------------------------
# MCP Tool Schema Definitions (Shared across blender-tailor-mcp & garment-verify-mcp)
# ---------------------------------------------------------------------------
DESIGN_SPEC_MCP_TOOLS = [
    {
        "name": "analyze_design_image",
        "description": (
            "Extract objective visual cues from a garment design image (foreground bbox, silhouette width profile "
            "at 10%-90% height, L/R symmetry score, dominant garment color palette in Hex/RGB255/sRGB/Blender Linear RGB) "
            "plus body measurements and a guided DesignSpec v1 template for the agent to populate."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Absolute path to the reference garment design image (PNG/JPG)."},
                "size_preset": {"type": "string", "enum": ["XS", "S", "M", "L", "XL", "XXL"], "default": "M"},
                "garment_category": {"type": "string", "default": "blouse", "description": "blouse|top|dress|skirt|pants|jacket|coat"},
            },
            "required": ["image_path"],
        },
    },
    {
        "name": "create_design_spec",
        "description": (
            "Create, enrich, mathematically compute shrinkage/gather compensations, validate, and optionally save "
            "a canonical DesignSpec v1 JSON + Markdown summary with dual-backend plans for blender-tailor-mcp and Style3D."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {
                    "type": "object",
                    "description": (
                        "DesignSpec v1 payload containing name, reference_image_path, garment_category, size_preset, "
                        "fit_intent, silhouette, zones, construction_details, panels, and seams."
                    ),
                },
                "output_path": {
                    "type": "string",
                    "description": "Optional directory or .json file path to persist design_spec.json and design_spec_summary.md.",
                },
                "workspace_id": {
                    "type": "string",
                    "description": "Optional blender-tailor-mcp workspace_id to attach the design spec directly to.",
                },
            },
            "required": ["spec"],
        },
    },
    {
        "name": "validate_design_spec",
        "description": (
            "Validate a DesignSpec v1 JSON file or object against garment engineering invariants: "
            "elastic shrinkage compensation, seam topology & gather ratios, fabric stretch vs bust ease, and anatomical landmarks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_path": {"type": "string", "description": "Absolute path to design_spec.json."},
                "spec": {"type": "object", "description": "Inline DesignSpec v1 object."},
            },
        },
    },
    {
        "name": "compile_design_spec",
        "description": (
            "Compile a validated DesignSpec v1 JSON file or object into ready-to-execute backend blueprints "
            "for both blender-tailor-mcp (avatar measurements, linear RGBA colors, panels, arrange points, seams) "
            "and Style3D Studio + garment-verify-mcp (RGB255 tints, diffuse-map warnings, fabricRoles, expectedSeamCount)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_path": {"type": "string"},
                "spec": {"type": "object"},
                "workspace_id": {
                    "type": "string",
                    "description": "Optional blender-tailor-mcp workspace_id; when apply_to_workspace=true, applies avatar size & primary fabric directly.",
                },
                "apply_to_workspace": {"type": "boolean", "default": False},
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Standalone CLI Entrypoint
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Design-Image-to-Design-Spec CLI (v1.0.0)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser("analyze", help="Extract visual cues and DesignSpec template from a design image")
    p_an.add_argument("--image", required=True)
    p_an.add_argument("--size", default="M")
    p_an.add_argument("--category", default="blouse")

    p_cr = sub.add_parser("create", help="Create, validate, and save a DesignSpec JSON from an input JSON file")
    p_cr.add_argument("--input", required=True)
    p_cr.add_argument("--out", required=True)

    p_val = sub.add_parser("validate", help="Validate an existing design_spec.json")
    p_val.add_argument("--spec", required=True)

    p_cmp = sub.add_parser("compile", help="Compile design_spec.json into Blender + Style3D plans")
    p_cmp.add_argument("--spec", required=True)

    args = parser.parse_args()
    if args.cmd == "analyze":
        out = analyze_design_image(args.image, size_preset=args.size, garment_category=args.category)
    elif args.cmd == "create":
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        out = create_design_spec(raw, output_path=args.out)
    elif args.cmd == "validate":
        out = validate_design_spec(args.spec)
    elif args.cmd == "compile":
        out = load_and_compile_design_spec(args.spec)
    else:
        raise ValueError(f"Unknown command: {args.cmd}")

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
