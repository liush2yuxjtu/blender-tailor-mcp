"""Stateful 3D Garment Workbench state manager for blender-tailor-mcp.

Allows any AI agent to iteratively Build, Edit, Arrange, Seam, and Verify
multi-panel 2D-to-3D garments without hardcoded sewing scripts.
"""

import json
import math
import os
import time
import uuid

from pattern_io import load_pattern_file


def _default_tunic_points(half_w_top=210.0, half_w_waist=200.0, half_w_hem=215.0, height=590.0):
    """Return a clean clockwise 2D polygon in mm (X centered at 0, Y in [0, height])."""
    return [
        [-half_w_hem, 0.0],
        [half_w_hem, 0.0],
        [half_w_waist, height * 0.35],
        [half_w_top, height],
        [-half_w_top, height],
        [-half_w_waist, height * 0.35],
    ]


def compute_panel_bbox(points_mm):
    xs = [float(p[0]) for p in points_mm]
    ys = [float(p[1]) for p in points_mm]
    return {
        "min_x": round(min(xs), 2),
        "max_x": round(max(xs), 2),
        "min_y": round(min(ys), 2),
        "max_y": round(max(ys), 2),
        "width_mm": round(max(xs) - min(xs), 2),
        "height_mm": round(max(ys) - min(ys), 2),
    }


class WorkspaceStore:
    def __init__(self, work_dir):
        self.work_dir = os.path.abspath(work_dir)
        os.makedirs(self.work_dir, exist_ok=True)

    def _ws_dir(self, workspace_id):
        return os.path.join(self.work_dir, os.path.basename(workspace_id))

    def _ws_file(self, workspace_id):
        return os.path.join(self._ws_dir(workspace_id), "workspace.json")

    def create(self, name="untitled", avatar=None, fabric_preset="cotton_jersey", fabric_overrides=None):
        ws_id = f"ws_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        ws_dir = self._ws_dir(ws_id)
        os.makedirs(ws_dir, exist_ok=True)
        ws = {
            "workspace_id": ws_id,
            "name": name,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "avatar": avatar or {"width_scale": 1.0, "depth_scale": 1.0, "height_scale": 1.0},
            "fabric_preset": fabric_preset,
            "fabric_overrides": fabric_overrides or {},
            "panels": {},
            "seams": {},
            "runs": [],
        }
        self.save(ws)
        return ws

    def load(self, workspace_id):
        path = self._ws_file(workspace_id)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Workspace not found: {workspace_id}")
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def save(self, ws):
        path = self._ws_file(ws["workspace_id"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(ws, f, indent=2)
        return ws

    def add_panel(
        self,
        workspace_id,
        panel_id,
        points_mm=None,
        preset_shape=None,
        grid_x=22,
        grid_z=26,
        flip_normal=False,
        arrangement=None,
        color=None,
        fabric_preset=None,
    ):
        ws = self.load(workspace_id)
        if points_mm is None:
            if preset_shape == "sleeve":
                points_mm = [[-130.0, 0.0], [130.0, 0.0], [165.0, 420.0], [-165.0, 420.0]]
            elif preset_shape == "collar":
                points_mm = [[-190.0, 0.0], [190.0, 0.0], [190.0, 45.0], [-190.0, 45.0]]
            else:
                points_mm = _default_tunic_points()

        pts = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in points_mm]
        if len(pts) < 3:
            raise ValueError("Panel must have at least 3 2D points in mm")

        arr = arrangement or {
            "location_m": [0.0, -0.145, 0.08],
            "rotation_deg": [0.0, 0.0, 0.0],
            "wrap_cylinder": None,
        }
        panel = {
            "panel_id": panel_id,
            "points_mm": pts,
            "bbox": compute_panel_bbox(pts),
            "grid_x": int(grid_x),
            "grid_z": int(grid_z),
            "flip_normal": bool(flip_normal),
            "arrangement": arr,
            "color": color,
            "fabric_preset": fabric_preset,
        }
        ws["panels"][panel_id] = panel
        self.save(ws)
        return panel

    def import_pattern_panels(self, workspace_id, pattern_file, z_top_m=0.67, y_offset_m=0.145):
        ws = self.load(workspace_id)
        parsed = load_pattern_file(pattern_file)
        added = []
        for idx, p in enumerate(parsed):
            pid = p["name"]
            if pid in ws["panels"]:
                pid = f"{pid}_{idx}"
            side = p.get("side", "front" if idx % 2 == 0 else "back")
            y_val = -abs(y_offset_m) if side == "front" else abs(y_offset_m)
            z_base = round(z_top_m - (p["height_mm"] / 1000.0), 4)
            panel = self.add_panel(
                workspace_id=workspace_id,
                panel_id=pid,
                points_mm=p["points_mm"],
                flip_normal=(side == "back"),
                arrangement={
                    "location_m": [0.0, y_val, z_base],
                    "rotation_deg": [0.0, 0.0, 0.0],
                    "wrap_cylinder": None,
                },
            )
            added.append({"panel_id": pid, "side": side, "bbox": panel["bbox"]})
        return {"workspace_id": workspace_id, "imported_count": len(added), "panels": added}

    def edit_panel(
        self,
        workspace_id,
        panel_id,
        scale_x=None,
        scale_y=None,
        ease_x_mm=None,
        ease_y_mm=None,
        replace_points_mm=None,
        grid_x=None,
        grid_z=None,
        flip_normal=None,
        color=None,
        fabric_preset=None,
    ):
        ws = self.load(workspace_id)
        if panel_id not in ws["panels"]:
            raise KeyError(f"Panel not found: {panel_id}")
        panel = ws["panels"][panel_id]

        pts = replace_points_mm if replace_points_mm is not None else panel["points_mm"]
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        cx = 0.5 * (min(xs) + max(xs))
        cy = 0.5 * (min(ys) + max(ys))
        w = max(max(xs) - min(xs), 1.0)
        h = max(max(ys) - min(ys), 1.0)

        sx = float(scale_x) if scale_x is not None else 1.0
        sy = float(scale_y) if scale_y is not None else 1.0
        if ease_x_mm is not None:
            sx *= (w + float(ease_x_mm)) / w
        if ease_y_mm is not None:
            sy *= (h + float(ease_y_mm)) / h

        new_pts = []
        for x, y in pts:
            nx = cx + (float(x) - cx) * sx
            ny = (float(y) - min(ys)) * sy
            new_pts.append([round(nx, 3), round(ny, 3)])

        panel["points_mm"] = new_pts
        panel["bbox"] = compute_panel_bbox(new_pts)
        if grid_x is not None:
            panel["grid_x"] = int(grid_x)
        if grid_z is not None:
            panel["grid_z"] = int(grid_z)
        if flip_normal is not None:
            panel["flip_normal"] = bool(flip_normal)
        if color is not None:
            panel["color"] = color
        if fabric_preset is not None:
            panel["fabric_preset"] = fabric_preset

        self.save(ws)
        return panel

    def remove_panel(self, workspace_id, panel_id):
        ws = self.load(workspace_id)
        if panel_id not in ws["panels"]:
            raise KeyError(f"Panel not found: {panel_id}")
        del ws["panels"][panel_id]
        removed_seams = [
            sid for sid, s in ws["seams"].items()
            if s["panel_a"] == panel_id or s["panel_b"] == panel_id
        ]
        for sid in removed_seams:
            del ws["seams"][sid]
        self.save(ws)
        return {"removed_panel": panel_id, "removed_seams": removed_seams}

    def arrange_panel(self, workspace_id, panel_id, location_m=None, rotation_deg=None, wrap_cylinder=None):
        ws = self.load(workspace_id)
        if panel_id not in ws["panels"]:
            raise KeyError(f"Panel not found: {panel_id}")
        arr = ws["panels"][panel_id]["arrangement"]
        if location_m is not None:
            arr["location_m"] = [round(float(v), 4) for v in location_m]
        if rotation_deg is not None:
            arr["rotation_deg"] = [round(float(v), 2) for v in rotation_deg]
        if wrap_cylinder is not None:
            arr["wrap_cylinder"] = wrap_cylinder
        self.save(ws)
        return {"panel_id": panel_id, "arrangement": arr}

    def add_seam(
        self,
        workspace_id,
        seam_id,
        panel_a,
        edge_a,
        panel_b,
        edge_b,
        range_a=None,
        range_b=None,
        reverse=False,
        samples=14,
        sewing_force_max=14.0,
        shrink_factor=1.0,
    ):
        ws = self.load(workspace_id)
        for pid in (panel_a, panel_b):
            if pid not in ws["panels"]:
                raise KeyError(f"Panel not found: {pid}")
        for edge in (edge_a, edge_b):
            if edge not in ("top", "bottom", "left", "right"):
                raise ValueError(f"Unsupported edge '{edge}' (use top, bottom, left, right)")

        ra = [float(range_a[0]), float(range_a[1])] if range_a else [0.0, 1.0]
        rb = [float(range_b[0]), float(range_b[1])] if range_b else [0.0, 1.0]
        sf = max(0.35, min(1.20, float(shrink_factor)))
        seam = {
            "seam_id": seam_id,
            "panel_a": panel_a,
            "edge_a": edge_a,
            "range_a": ra,
            "panel_b": panel_b,
            "edge_b": edge_b,
            "range_b": rb,
            "reverse": bool(reverse),
            "samples": max(2, int(samples)),
            "sewing_force_max": float(sewing_force_max),
            "shrink_factor": round(sf, 3),
        }
        ws["seams"][seam_id] = seam
        self.save(ws)
        return seam

    def remove_seam(self, workspace_id, seam_id):
        ws = self.load(workspace_id)
        if seam_id not in ws["seams"]:
            raise KeyError(f"Seam not found: {seam_id}")
        del ws["seams"][seam_id]
        self.save(ws)
        return {"removed_seam": seam_id}

    def set_fabric(self, workspace_id, fabric_preset=None, fabric_overrides=None):
        ws = self.load(workspace_id)
        if fabric_preset is not None:
            ws["fabric_preset"] = fabric_preset
        if fabric_overrides is not None:
            ws["fabric_overrides"].update(fabric_overrides)
        self.save(ws)
        return {"fabric_preset": ws["fabric_preset"], "fabric_overrides": ws["fabric_overrides"]}

    def set_avatar_measurements(self, workspace_id, size_preset=None, measurements_cm=None, mesh_path=None):
        """Morph the avatar dynamically to a standard size preset (XS..XXL) or exact human measurements in cm."""
        SIZE_PRESETS_CM = {
            "XS": {"height_cm": 160.0, "neck_cm": 32.0, "shoulder_width_cm": 36.5, "bust_cm": 80.0, "under_bust_cm": 68.0, "waist_cm": 60.0, "hip_cm": 86.0},
            "S":  {"height_cm": 164.0, "neck_cm": 33.0, "shoulder_width_cm": 37.5, "bust_cm": 84.0, "under_bust_cm": 72.0, "waist_cm": 64.0, "hip_cm": 90.0},
            "M":  {"height_cm": 168.0, "neck_cm": 34.5, "shoulder_width_cm": 39.0, "bust_cm": 89.0, "under_bust_cm": 76.0, "waist_cm": 69.0, "hip_cm": 95.0},
            "L":  {"height_cm": 171.0, "neck_cm": 36.0, "shoulder_width_cm": 40.5, "bust_cm": 95.0, "under_bust_cm": 82.0, "waist_cm": 76.0, "hip_cm": 102.0},
            "XL": {"height_cm": 174.0, "neck_cm": 37.5, "shoulder_width_cm": 42.0, "bust_cm": 103.0, "under_bust_cm": 89.0, "waist_cm": 85.0, "hip_cm": 110.0},
            "XXL": {"height_cm": 176.0, "neck_cm": 39.0, "shoulder_width_cm": 43.5, "bust_cm": 112.0, "under_bust_cm": 97.0, "waist_cm": 94.0, "hip_cm": 119.0},
        }
        ws = self.load(workspace_id)
        av = ws.setdefault("avatar", {})
        cur_m = dict(av.get("measurements_cm") or {})
        if size_preset:
            key = str(size_preset).upper()
            if key not in SIZE_PRESETS_CM:
                raise ValueError(f"Unknown size_preset '{size_preset}'. Available: {list(SIZE_PRESETS_CM.keys())}")
            cur_m.update(SIZE_PRESETS_CM[key])
        if measurements_cm:
            for k, v in measurements_cm.items():
                cur_m[k] = round(float(v), 2)
        av["measurements_cm"] = cur_m
        if mesh_path is not None:
            av["mesh_path"] = mesh_path
        self.save(ws)
        return {"workspace_id": workspace_id, "avatar": av}

    def list_arrange_points(self, workspace_id):
        """Return Style3D-style named anatomical arrangement points on the avatar."""
        ws = self.load(workspace_id)
        av = ws.get("avatar") or {}
        sx = float(av.get("width_scale", 1.0))
        sy = float(av.get("depth_scale", 1.0))
        sz = float(av.get("height_scale", 1.0))
        # Default z_origin: 0.0 for torso-only mannequin, or user-provided torso_base_z_m for full-body avatar
        z0 = float(av.get("torso_base_z_m", 0.0))

        points = {
            "torso_front": {"location_m": [0.0, round(-0.132 * sy, 4), round(z0 + 0.11 * sz, 4)], "rotation_deg": [0.0, 0.0, 0.0], "wrap_cylinder": None, "description": "Centered front bodice panel"},
            "torso_front_left": {"location_m": [round(-0.005 * sx, 4), round(-0.130 * sy, 4), round(z0 + 0.11 * sz, 4)], "rotation_deg": [0.0, 0.0, 0.0], "wrap_cylinder": None, "description": "Left front bodice panel (for split/V-neck/button fronts)"},
            "torso_front_right": {"location_m": [round(0.005 * sx, 4), round(-0.130 * sy, 4), round(z0 + 0.11 * sz, 4)], "rotation_deg": [0.0, 0.0, 0.0], "wrap_cylinder": None, "description": "Right front bodice panel"},
            "torso_back": {"location_m": [0.0, round(0.132 * sy, 4), round(z0 + 0.11 * sz, 4)], "rotation_deg": [0.0, 0.0, 0.0], "wrap_cylinder": None, "description": "Centered back bodice panel"},
            "left_arm_sleeve": {"location_m": [round(-0.238 * sx, 4), 0.0, round(z0 + 0.03 * sz, 4)], "rotation_deg": [0.0, 0.0, 90.0], "wrap_cylinder": {"radius_m": round(0.052 * sx, 4), "axis": "z"}, "description": "Vertical cylindrical wrap around left arm"},
            "right_arm_sleeve": {"location_m": [round(0.238 * sx, 4), 0.0, round(z0 + 0.03 * sz, 4)], "rotation_deg": [0.0, 0.0, -90.0], "wrap_cylinder": {"radius_m": round(0.052 * sx, 4), "axis": "z"}, "description": "Vertical cylindrical wrap around right arm"},
            "left_arm_apose_sleeve": {
                "location_m": [0.0, 0.0, 0.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "wrap_cylinder": {
                    "radius_m": round(0.058 * sx, 4),
                    "axis_from_to": [[round(-0.45 * sx, 4), -0.02, round(z0 + 0.22 * sz, 4)], [round(-0.18 * sx, 4), -0.02, round(z0 + 0.58 * sz, 4)]],
                    "seam_dir": [0.0, 0.0, -1.0],
                },
                "description": "Orthonormal limb wrap along A-pose left arm (wrist -> shoulder) with underarm seam facing downward/inward",
            },
            "right_arm_apose_sleeve": {
                "location_m": [0.0, 0.0, 0.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "wrap_cylinder": {
                    "radius_m": round(0.058 * sx, 4),
                    "axis_from_to": [[round(0.45 * sx, 4), -0.02, round(z0 + 0.22 * sz, 4)], [round(0.18 * sx, 4), -0.02, round(z0 + 0.58 * sz, 4)]],
                    "seam_dir": [0.0, 0.0, -1.0],
                },
                "description": "Orthonormal limb wrap along A-pose right arm (wrist -> shoulder) with underarm seam facing downward/inward",
            },
            "neck_collar": {"location_m": [0.0, round(-0.072 * sy, 4), round(z0 + 0.67 * sz, 4)], "rotation_deg": [0.0, 0.0, 0.0], "wrap_cylinder": {"radius_m": round(0.072 * sx, 4), "axis": "z"}, "description": "Cylindrical wrap around neck base"},
        }
        return {"workspace_id": workspace_id, "arrange_points": points}

    def arrange_panel_to_point(self, workspace_id, panel_id, point_id, z_offset_m=0.0, y_offset_m=0.0, radius_override_m=None):
        pts = self.list_arrange_points(workspace_id)["arrange_points"]
        if point_id not in pts:
            raise KeyError(f"Unknown arrange point '{point_id}'. Available: {list(pts.keys())}")
        p = dict(pts[point_id])
        loc = list(p["location_m"])
        loc[1] = round(loc[1] + float(y_offset_m), 4)
        loc[2] = round(loc[2] + float(z_offset_m), 4)
        wrap = dict(p["wrap_cylinder"]) if p["wrap_cylinder"] else None
        if wrap and radius_override_m is not None:
            wrap["radius_m"] = round(float(radius_override_m), 4)
        return self.arrange_panel(workspace_id, panel_id, location_m=loc, rotation_deg=p["rotation_deg"], wrap_cylinder=wrap)

    def get_seam_lengths(self, workspace_id):
        """Pre-check exact 2D rest seam edge lengths (mm) and gathering ratios before simulation."""
        ws = self.load(workspace_id)

        def edge_length_mm(panel, edge_name, u_range):
            bb = panel["bbox"]
            span = bb["width_mm"] if edge_name in ("top", "bottom") else bb["height_mm"]
            return round(abs(float(u_range[1]) - float(u_range[0])) * span, 2)

        out = {}
        for sid, s in ws["seams"].items():
            la = edge_length_mm(ws["panels"][s["panel_a"]], s["edge_a"], s["range_a"])
            lb = edge_length_mm(ws["panels"][s["panel_b"]], s["edge_b"], s["range_b"])
            ratio = round(la / max(lb, 0.1), 3)
            out[sid] = {
                "panel_a": s["panel_a"],
                "edge_a_mm": la,
                "panel_b": s["panel_b"],
                "edge_b_mm": lb,
                "gather_ratio_a_to_b": ratio,
            }
        return {"workspace_id": workspace_id, "seam_lengths": out}

    def record_run(self, workspace_id, run_summary):
        ws = self.load(workspace_id)
        ws["runs"].append(run_summary)
        self.save(ws)
        return ws

    def attach_design_spec(self, workspace_id, spec, spec_path=None):
        ws = self.load(workspace_id)
        ws["design_spec_path"] = spec_path
        ws["design_spec"] = {
            "name": spec.get("name"),
            "schema_version": spec.get("schema_version"),
            "size_preset": spec.get("size_preset"),
            "fit_intent": spec.get("fit_intent"),
            "reference_image_path": spec.get("reference_image_path"),
            "silhouette": spec.get("silhouette"),
            "derived_dimensions": spec.get("derived_dimensions"),
            "panel_count": len(spec.get("panels") or []),
            "seam_count": len(spec.get("seams") or []),
        }
        self.save(ws)
        return ws
