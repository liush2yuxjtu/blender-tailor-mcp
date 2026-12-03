"""Zero-dependency conceptual design image comparison for Pillar 3 verification.

Invoked inside Blender Python (uses bpy.data.images + numpy):
  blender --background --python-exit-code 1 --python design_compare.py -- \
      --design /path/to/concept.png --render /path/to/render_front.png \
      --silhouette /path/to/render_silhouette.png --out /path/to/out_dir
"""

import argparse
import json
import math
import os
import sys

import bpy
import numpy as np


def parse_args():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    p = argparse.ArgumentParser()
    p.add_argument("--design", required=True)
    p.add_argument("--render", required=True)
    p.add_argument("--silhouette", required=True)
    p.add_argument("--out", required=True)
    return p.parse_args(argv)


def load_rgba(path):
    img = bpy.data.images.load(path)
    w, h = img.size[0], img.size[1]
    arr = np.array(img.pixels[:], dtype=np.float32).reshape((h, w, 4))
    bpy.data.images.remove(img)
    return arr  # bottom-up RGBA in [0, 1]


def save_rgba(arr, path):
    h, w, _ = arr.shape
    img = bpy.data.images.new("CompareOut", width=w, height=h, alpha=True)
    img.pixels.foreach_set(np.clip(arr, 0.0, 1.0).astype(np.float32).reshape(-1))
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    bpy.data.images.remove(img)


def segment_foreground(rgba):
    """Extract foreground mask via alpha channel or border-color distance."""
    alpha = rgba[:, :, 3]
    if float(np.min(alpha)) < 0.95:
        return alpha > 0.5
    rgb = rgba[:, :, :3]
    # Sample 4 corners as background reference
    h, w, _ = rgb.shape
    corners = np.array([rgb[0, 0], rgb[0, w - 1], rgb[h - 1, 0], rgb[h - 1, w - 1]])
    bg = np.median(corners, axis=0)
    dist = np.linalg.norm(rgb - bg[None, None, :], axis=2)
    return dist > 0.12


def bbox_from_mask(mask):
    ys, xs = np.where(mask)
    if len(xs) == 0:
        return (0, 0, mask.shape[1], mask.shape[0])
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def resize_nearest(arr, out_h, out_w):
    h, w = arr.shape[:2]
    yi = np.clip((np.arange(out_h) * h // out_h), 0, h - 1)
    xi = np.clip((np.arange(out_w) * w // out_w), 0, w - 1)
    return arr[np.ix_(yi, xi)]


def srgb_to_lab(rgb):
    """Convert single sRGB [0..1] triple to CIE Lab (D65)."""
    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = lin(float(rgb[0])), lin(float(rgb[1])), lin(float(rgb[2]))
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t):
        return t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t + 16.0 / 116.0)

    fx, fy, fz = f(x), f(y), f(z)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_val = 200.0 * (fy - fz)
    return (L, a, b_val)


def main():
    args = parse_args()
    os.makedirs(args.out, exist_ok=True)

    design_rgba = load_rgba(args.design)
    render_rgba = load_rgba(args.render)
    sil_rgba = load_rgba(args.silhouette)

    # Garment silhouette mask (white > 0.6 in render_silhouette.png)
    render_mask = sil_rgba[:, :, 0] > 0.6
    design_mask = segment_foreground(design_rgba)

    rx0, ry0, rx1, ry1 = bbox_from_mask(render_mask)
    dx0, dy0, dx1, dy1 = bbox_from_mask(design_mask)

    render_aspect = (rx1 - rx0) / max(ry1 - ry0, 1)
    design_aspect = (dx1 - dx0) / max(dy1 - dy0, 1)
    aspect_delta = abs(render_aspect - design_aspect)

    # Crop both masks to their bounding boxes and compare on a canonical 128x128 grid
    r_crop = resize_nearest(render_mask[ry0:ry1, rx0:rx1].astype(np.float32), 128, 128) > 0.5
    d_crop = resize_nearest(design_mask[dy0:dy1, dx0:dx1].astype(np.float32), 128, 128) > 0.5
    inter = float(np.sum(r_crop & d_crop))
    union = float(np.sum(r_crop | d_crop))
    iou = inter / max(union, 1.0)

    # Pose-decoupled Torso IoU (central 55% X band isolates bodice/waist/hem from A-pose vs arms-down sleeves)
    t0, t1 = int(128 * 0.225), int(128 * 0.775)
    r_torso = r_crop[:, t0:t1]
    d_torso = d_crop[:, t0:t1]
    torso_iou = float(np.sum(r_torso & d_torso)) / max(float(np.sum(r_torso | d_torso)), 1.0)

    # Dominant garment color comparison (median RGB inside mask -> CIE76 Delta-E)
    r_rgb = np.median(render_rgba[render_mask][:, :3], axis=0) if np.any(render_mask) else np.array([0.5, 0.5, 0.5])
    d_rgb = np.median(design_rgba[design_mask][:, :3], axis=0) if np.any(design_mask) else np.array([0.5, 0.5, 0.5])
    lab_r = srgb_to_lab(r_rgb)
    lab_d = srgb_to_lab(d_rgb)
    delta_e = math.sqrt(sum((lab_r[k] - lab_d[k]) ** 2 for k in range(3)))

    # Compose 3-panel side-by-side comparison PNG (concept | silhouette overlap | 3D avatar render)
    panel_h, panel_w = 512, 512
    p_design = resize_nearest(design_rgba, panel_h, panel_w)
    p_render = resize_nearest(render_rgba, panel_h, panel_w)

    # Overlay mask panel: green = match, red = design only, blue = render only
    overlay = np.zeros((panel_h, panel_w, 4), dtype=np.float32)
    overlay[:, :, 3] = 1.0
    ov_r = resize_nearest(r_crop.astype(np.float32), panel_h, panel_w) > 0.5
    ov_d = resize_nearest(d_crop.astype(np.float32), panel_h, panel_w) > 0.5
    overlay[ov_r & ov_d] = [0.16, 0.78, 0.36, 1.0]
    overlay[ov_d & ~ov_r] = [0.92, 0.28, 0.24, 1.0]
    overlay[ov_r & ~ov_d] = [0.22, 0.48, 0.92, 1.0]

    sheet = np.concatenate([p_design, overlay, p_render], axis=1)
    sheet_path = os.path.join(args.out, "design_comparison.png")
    save_rgba(sheet, sheet_path)

    result = {
        "silhouette_iou": round(iou, 3),
        "torso_iou": round(torso_iou, 3),
        "design_aspect_ratio": round(design_aspect, 3),
        "render_aspect_ratio": round(render_aspect, 3),
        "aspect_ratio_delta": round(aspect_delta, 3),
        "design_dominant_rgb": [round(float(c), 3) for c in d_rgb],
        "render_dominant_rgb": [round(float(c), 3) for c in r_rgb],
        "color_delta_e_cie76": round(delta_e, 2),
        "comparison_sheet_path": sheet_path,
        "pass": bool(max(iou, torso_iou) >= 0.60 and (aspect_delta <= 0.20 or torso_iou >= 0.72)),
    }
    out_json = os.path.join(args.out, "design_comparison.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print("DESIGN_COMPARE_JSON=" + json.dumps(result))


if __name__ == "__main__":
    main()
