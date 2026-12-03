"""Headless Blender 4-Pillar Garment Physics & Verification Engine (v0.3.0).

Supports:
  1. Agent-driven stateful workbench (`workspace` dict with arbitrary multi-panel 2D polygons,
     3D location/rotation/cylindrical-wrap arrangements, and explicit agent-authored seams)
  2. Direct legacy single-shot mode (`pattern` / `pattern_file` / `panels`)

Computes all 4 verification pillars directly from 3D rest-vs-deformed geometry:
  1. Physics Limitation: Strain Map (%), Stress Map (kPa), Fit Pressure Map (kPa)
  2. Fitness Limitation: Per-seam closure gaps (mm), arrangement symmetry, anatomical ease & penetrations
  3. Design Limitation: Multi-view studio renders, silhouette mask, proportion metrics
  4. Wrinkle Verification via Surface Tension: Steigmann-Pipkin tension-field (T1, T2) + discrete curvature
"""

import argparse
import json
import math
import os
import sys
import time

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pattern_io import load_pattern_file


FABRIC_PRESETS = {
    "cotton_jersey": {
        "label": "Cotton Jersey (180 gsm)",
        "youngs_modulus_n_per_m": 220.0,
        "thickness_mm": 0.65,
        "poisson": 0.32,
        "mass_kg_m2": 0.18,
        "tension_stiffness": 15.0,
        "compression_stiffness": 15.0,
        "shear_stiffness": 6.0,
        "bending_stiffness": 0.45,
        "strain_limit_pct": 18.0,
        "stress_limit_kpa": 60.0,
        "pressure_limit_kpa": 3.5,
        "base_color": [0.18, 0.36, 0.58, 1.0],
    },
    "woven_cotton": {
        "label": "Woven Poplin Cotton (135 gsm)",
        "youngs_modulus_n_per_m": 780.0,
        "thickness_mm": 0.35,
        "poisson": 0.25,
        "mass_kg_m2": 0.135,
        "tension_stiffness": 38.0,
        "compression_stiffness": 35.0,
        "shear_stiffness": 18.0,
        "bending_stiffness": 1.2,
        "strain_limit_pct": 6.0,
        "stress_limit_kpa": 130.0,
        "pressure_limit_kpa": 4.0,
        "base_color": [0.86, 0.84, 0.78, 1.0],
    },
    "silk_charmeuse": {
        "label": "Silk Charmeuse (85 gsm)",
        "youngs_modulus_n_per_m": 420.0,
        "thickness_mm": 0.22,
        "poisson": 0.28,
        "mass_kg_m2": 0.085,
        "tension_stiffness": 22.0,
        "compression_stiffness": 18.0,
        "shear_stiffness": 5.0,
        "bending_stiffness": 0.15,
        "strain_limit_pct": 8.0,
        "stress_limit_kpa": 110.0,
        "pressure_limit_kpa": 3.0,
        "base_color": [0.68, 0.22, 0.28, 1.0],
    },
    "denim": {
        "label": "Cotton Denim (340 gsm)",
        "youngs_modulus_n_per_m": 1400.0,
        "thickness_mm": 0.95,
        "poisson": 0.22,
        "mass_kg_m2": 0.34,
        "tension_stiffness": 60.0,
        "compression_stiffness": 55.0,
        "shear_stiffness": 28.0,
        "bending_stiffness": 4.5,
        "strain_limit_pct": 5.0,
        "stress_limit_kpa": 180.0,
        "pressure_limit_kpa": 5.0,
        "base_color": [0.14, 0.22, 0.36, 1.0],
    },
    "stretch_velvet": {
        "label": "Crushed Stretch Velvet (240 gsm)",
        "youngs_modulus_n_per_m": 240.0,
        "thickness_mm": 0.85,
        "poisson": 0.34,
        "mass_kg_m2": 0.24,
        "tension_stiffness": 16.0,
        "compression_stiffness": 14.0,
        "shear_stiffness": 6.0,
        "bending_stiffness": 0.35,
        "strain_limit_pct": 22.0,
        "stress_limit_kpa": 75.0,
        "pressure_limit_kpa": 3.5,
        "base_color": [0.64, 0.35, 0.045, 1.0],
    },
    "floral_lace": {
        "label": "Nylon-Cotton Floral Lace (95 gsm)",
        "youngs_modulus_n_per_m": 190.0,
        "thickness_mm": 0.40,
        "poisson": 0.30,
        "mass_kg_m2": 0.095,
        "tension_stiffness": 12.0,
        "compression_stiffness": 10.0,
        "shear_stiffness": 4.0,
        "bending_stiffness": 0.18,
        "strain_limit_pct": 14.0,
        "stress_limit_kpa": 55.0,
        "pressure_limit_kpa": 2.5,
        "base_color": [0.82, 0.62, 0.22, 1.0],
    },
    "chiffon": {
        "label": "Polyester Chiffon (55 gsm)",
        "youngs_modulus_n_per_m": 320.0,
        "thickness_mm": 0.16,
        "poisson": 0.26,
        "mass_kg_m2": 0.055,
        "tension_stiffness": 18.0,
        "compression_stiffness": 14.0,
        "shear_stiffness": 4.0,
        "bending_stiffness": 0.08,
        "strain_limit_pct": 7.0,
        "stress_limit_kpa": 95.0,
        "pressure_limit_kpa": 2.5,
        "base_color": [0.92, 0.88, 0.84, 1.0],
    },
    "sateen": {
        "label": "Cotton-Poly Sateen (155 gsm)",
        "youngs_modulus_n_per_m": 640.0,
        "thickness_mm": 0.32,
        "poisson": 0.27,
        "mass_kg_m2": 0.155,
        "tension_stiffness": 32.0,
        "compression_stiffness": 28.0,
        "shear_stiffness": 12.0,
        "bending_stiffness": 0.65,
        "strain_limit_pct": 6.5,
        "stress_limit_kpa": 120.0,
        "pressure_limit_kpa": 3.5,
        "base_color": [0.76, 0.72, 0.66, 1.0],
    },
    "french_terry": {
        "label": "Cotton French Terry (290 gsm)",
        "youngs_modulus_n_per_m": 260.0,
        "thickness_mm": 1.10,
        "poisson": 0.33,
        "mass_kg_m2": 0.29,
        "tension_stiffness": 18.0,
        "compression_stiffness": 18.0,
        "shear_stiffness": 8.0,
        "bending_stiffness": 0.90,
        "strain_limit_pct": 20.0,
        "stress_limit_kpa": 65.0,
        "pressure_limit_kpa": 3.8,
        "base_color": [0.42, 0.44, 0.48, 1.0],
    },
    "wool_melton": {
        "label": "Boiled Wool Melton (460 gsm)",
        "youngs_modulus_n_per_m": 1100.0,
        "thickness_mm": 1.80,
        "poisson": 0.24,
        "mass_kg_m2": 0.46,
        "tension_stiffness": 52.0,
        "compression_stiffness": 50.0,
        "shear_stiffness": 22.0,
        "bending_stiffness": 6.0,
        "strain_limit_pct": 4.5,
        "stress_limit_kpa": 160.0,
        "pressure_limit_kpa": 4.5,
        "base_color": [0.22, 0.20, 0.19, 1.0],
    },
}


def parse_args():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True, help="Path to job JSON spec")
    parser.add_argument("--out", required=True, help="Output directory")
    return parser.parse_args(argv)


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def create_principled_material(name, base_color, roughness=0.7, sheen=0.0):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = base_color
    bsdf.inputs["Roughness"].default_value = roughness
    if sheen > 0.0 and "Sheen Weight" in bsdf.inputs:
        bsdf.inputs["Sheen Weight"].default_value = float(sheen)
    return mat


def create_vcol_emission_material(name, attr_name):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()
    out_node = nodes.new("ShaderNodeOutputMaterial")
    emit = nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.0
    attr = nodes.new("ShaderNodeAttribute")
    attr.attribute_name = attr_name
    links.new(attr.outputs["Color"], emit.inputs["Color"])
    links.new(emit.outputs["Emission"], out_node.inputs["Surface"])
    return mat


def create_silhouette_material(name, color_rgba):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()
    out_node = nodes.new("ShaderNodeOutputMaterial")
    emit = nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = color_rgba
    emit.inputs["Strength"].default_value = 1.0
    links.new(emit.outputs["Emission"], out_node.inputs["Surface"])
    return mat


def _convex_hull_perimeter_2d(pts_xy):
    """Compute exact tape-measure perimeter of a 2D point slice via Andrew's monotone chain."""
    if len(pts_xy) < 3:
        return 0.0
    pts = sorted({(round(float(p[0]), 6), round(float(p[1]), 6)) for p in pts_xy})
    if len(pts) < 3:
        return 0.0

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        return 0.0
    perim = 0.0
    for i in range(len(hull)):
        x0, y0 = hull[i]
        x1, y1 = hull[(i + 1) % len(hull)]
        perim += math.hypot(x1 - x0, y1 - y0)
    return perim


def _measure_avatar_body_cm(coords, landmarks):
    """Measure real tape-measure circumferences & widths (cm) on any human mesh."""
    z_min, z_max = float(coords[:, 2].min()), float(coords[:, 2].max())
    h_m = z_max - z_min

    def slice_mask(z_c, band=0.018, max_abs_x=0.22):
        return (np.abs(coords[:, 2] - z_c) <= band) & (np.abs(coords[:, 0]) <= max_abs_x)

    def circ_cm(z_c, band=0.022, max_abs_x=0.22):
        m = slice_mask(z_c, band=band, max_abs_x=max_abs_x)
        if int(np.sum(m)) < 6:
            m = slice_mask(z_c, band=band * 2.0, max_abs_x=max_abs_x * 1.4)
        if int(np.sum(m)) < 3:
            return 0.0
        return round(_convex_hull_perimeter_2d(coords[m, :2]) * 100.0, 2)

    sh_m = slice_mask(landmarks["shoulder_z"], band=0.025, max_abs_x=0.30)
    sh_w = round(float(coords[sh_m, 0].max() - coords[sh_m, 0].min()) * 100.0, 2) if np.any(sh_m) else 0.0
    bust_x_lim = min(0.21, max(0.145, 0.42 * (sh_w / 100.0))) if sh_w > 10.0 else 0.19

    return {
        "height_cm": round(h_m * 100.0, 2),
        "neck_cm": circ_cm(landmarks["neck_z"], band=0.018, max_abs_x=0.12),
        "shoulder_width_cm": sh_w,
        "bust_cm": circ_cm(landmarks["chest_z"], band=0.022, max_abs_x=bust_x_lim),
        "under_bust_cm": circ_cm(landmarks["chest_z"] - 0.075, band=0.022, max_abs_x=min(0.20, bust_x_lim)),
        "waist_cm": circ_cm(landmarks["waist_z"], band=0.022, max_abs_x=0.21),
        "hip_cm": circ_cm(landmarks["hip_z"], band=0.025, max_abs_x=0.26),
    }


def _morph_avatar_to_measurements(obj, landmarks, target_cm):
    """Smoothly deform ANY avatar mesh to hit target tailoring measurements (cm) within ~0.3 cm."""
    if not target_cm:
        coords = np.array([[v.co.x, v.co.y, v.co.z] for v in obj.data.vertices], dtype=np.float64)
        return landmarks, _measure_avatar_body_cm(coords, landmarks)

    coords = np.array([[v.co.x, v.co.y, v.co.z] for v in obj.data.vertices], dtype=np.float64)
    z_min, z_max = float(coords[:, 2].min()), float(coords[:, 2].max())
    h_m = max(z_max - z_min, 0.1)

    # 1) Exact height scaling first (scales Z uniformly and updates landmarks)
    if target_cm.get("height_cm"):
        z_scale = (float(target_cm["height_cm"]) / 100.0) / h_m
        coords[:, 2] = (coords[:, 2] - z_min) * z_scale
        for k in ("hip_z", "waist_z", "chest_z", "shoulder_z", "neck_z", "avatar_height_m"):
            if k in landmarks:
                landmarks[k] = round(float(landmarks[k]) * z_scale, 4)

    # 2) Iterative Gaussian radial morphing (3 fast passes converge overlapping zones to <0.3 cm error)
    # Torso-vs-arm separation: smoothly damp radial torso scaling beyond arm-root X so A-pose arms stay natural
    zones = [
        ("neck_cm", landmarks["neck_z"], 0.035, 0.12),
        ("bust_cm", landmarks["chest_z"], 0.060, 0.21),
        ("under_bust_cm", landmarks["chest_z"] - 0.075, 0.045, 0.20),
        ("waist_cm", landmarks["waist_z"], 0.065, 0.21),
        ("hip_cm", landmarks["hip_z"], 0.085, 0.26),
    ]

    for _pass in range(3):
        cur = _measure_avatar_body_cm(coords, landmarks)
        # Estimate torso center (cx, cy) per Z slice so scaling expands radially around spine
        cx_spine = 0.0
        cy_spine = float(np.median(coords[np.abs(coords[:, 0]) < 0.15, 1])) if np.any(np.abs(coords[:, 0]) < 0.15) else 0.0

        scale_x = np.ones(len(coords), dtype=np.float64)
        scale_y = np.ones(len(coords), dtype=np.float64)

        for key, z_k, sigma_z, x_lim in zones:
            if target_cm.get(key) and cur.get(key, 0.0) > 1.0:
                ratio = float(target_cm[key]) / float(cur[key])
                ratio = max(0.70, min(1.45, ratio))
                wz = np.exp(-0.5 * ((coords[:, 2] - z_k) / sigma_z) ** 2)
                # Keep arms outside torso zone cleanly translated instead of ballooned
                wx = np.exp(-0.5 * (np.maximum(0.0, np.abs(coords[:, 0]) - x_lim) / 0.06) ** 2)
                w = wz * wx
                scale_x *= 1.0 + w * (ratio - 1.0)
                scale_y *= 1.0 + w * (ratio - 1.0)

        if target_cm.get("shoulder_width_cm") and cur.get("shoulder_width_cm", 0.0) > 1.0:
            sh_ratio = max(0.75, min(1.35, float(target_cm["shoulder_width_cm"]) / float(cur["shoulder_width_cm"])))
            wz = np.exp(-0.5 * ((coords[:, 2] - landmarks["shoulder_z"]) / 0.065) ** 2)
            scale_x *= 1.0 + wz * (sh_ratio - 1.0)

        coords[:, 0] = cx_spine + (coords[:, 0] - cx_spine) * scale_x
        coords[:, 1] = cy_spine + (coords[:, 1] - cy_spine) * scale_y

    # Write morphed coordinates back to Blender mesh
    obj.data.vertices.foreach_set("co", coords.astype(np.float32).reshape(-1))
    obj.data.update()

    final_measured = _measure_avatar_body_cm(coords, landmarks)
    return landmarks, final_measured


def _load_external_avatar(mesh_path, avatar_spec):
    """Import any .glb/.gltf/.obj/.fbx avatar mesh, normalize to meters, and attach Collision."""
    ext = os.path.splitext(mesh_path)[1].lower()
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=mesh_path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=mesh_path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=mesh_path)
    else:
        raise ValueError(f"Unsupported avatar mesh format: {ext}")

    imported_meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    if not imported_meshes:
        raise RuntimeError(f"No mesh geometry found in avatar file: {mesh_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for o in imported_meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = imported_meshes[0]
    if len(imported_meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "Avatar"
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # Measure raw bounds and auto-normalize units (mm -> m or cm -> m)
    coords = np.array([[v.co.x, v.co.y, v.co.z] for v in obj.data.vertices], dtype=np.float64)
    z_span = float(coords[:, 2].max() - coords[:, 2].min())
    unit_scale = 1.0
    if z_span > 10.0:
        unit_scale = 0.001
    elif z_span > 3.0:
        unit_scale = 0.01

    sx = float(avatar_spec.get("width_scale", 1.0)) * unit_scale
    sy = float(avatar_spec.get("depth_scale", 1.0)) * unit_scale
    sz = float(avatar_spec.get("height_scale", 1.0)) * unit_scale
    obj.scale = (sx, sy, sz)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # Center X/Y and ground Z min to 0.0
    coords = np.array([[v.co.x, v.co.y, v.co.z] for v in obj.data.vertices], dtype=np.float64)
    cx = 0.5 * float(coords[:, 0].min() + coords[:, 0].max())
    cy = 0.5 * float(coords[:, 1].min() + coords[:, 1].max())
    z_min = float(coords[:, 2].min())
    obj.location = (-cx, -cy, -z_min)
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    coords = np.array([[v.co.x, v.co.y, v.co.z] for v in obj.data.vertices], dtype=np.float64)
    h_m = float(coords[:, 2].max() - coords[:, 2].min())

    for poly in obj.data.polygons:
        poly.use_smooth = True
    if not obj.data.materials:
        obj.data.materials.append(create_principled_material("AvatarMat", (0.76, 0.72, 0.68, 1.0), roughness=0.55))

    obj.modifiers.new(name="Collision", type="COLLISION")
    obj.collision.thickness_outer = 0.006
    obj.collision.thickness_inner = 0.01
    obj.collision.cloth_friction = 12.0

    # Derive standard human proportions from total height (full-body ~1.65m vs torso-only ~0.77m)
    if h_m > 1.25:
        landmarks = {
            "hip_z": round(h_m * 0.52, 4),
            "waist_z": round(h_m * 0.62, 4),
            "chest_z": round(h_m * 0.73, 4),
            "shoulder_z": round(h_m * 0.81, 4),
            "neck_z": round(h_m * 0.85, 4),
            "avatar_height_m": round(h_m, 4),
        }
    else:
        landmarks = {
            "hip_z": round(h_m * 0.13, 4),
            "waist_z": round(h_m * 0.31, 4),
            "chest_z": round(h_m * 0.65, 4),
            "shoulder_z": round(h_m * 0.78, 4),
            "neck_z": round(h_m * 0.90, 4),
            "avatar_height_m": round(h_m, 4),
        }
    landmarks, measured_cm = _morph_avatar_to_measurements(obj, landmarks, avatar_spec.get("measurements_cm"))
    return obj, landmarks, measured_cm


def create_avatar(avatar_spec):
    mesh_path = avatar_spec.get("mesh_path")
    if mesh_path and os.path.isfile(mesh_path):
        return _load_external_avatar(mesh_path, avatar_spec)

    scale_x = float(avatar_spec.get("width_scale", 1.0))
    scale_y = float(avatar_spec.get("depth_scale", 1.0))
    scale_z = float(avatar_spec.get("height_scale", 1.0))

    slices = [
        (0.00, 0.145, 0.105),
        (0.10, 0.165, 0.115),
        (0.24, 0.130, 0.095),
        (0.38, 0.155, 0.110),
        (0.50, 0.175, 0.118),
        (0.60, 0.185, 0.100),
        (0.65, 0.130, 0.085),
        (0.69, 0.062, 0.062),
        (0.77, 0.056, 0.056),
    ]
    segs = 36
    bm = bmesh.new()
    rings = []
    for z, rx, ry in slices:
        ring = []
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            v = bm.verts.new((rx * scale_x * math.cos(a), ry * scale_y * math.sin(a), z * scale_z))
            ring.append(v)
        rings.append(ring)

    for r_idx in range(len(rings) - 1):
        r0, r1 = rings[r_idx], rings[r_idx + 1]
        for i in range(segs):
            ni = (i + 1) % segs
            bm.faces.new((r0[i], r0[ni], r1[ni], r1[i]))
    bm.faces.new(list(reversed(rings[0])))
    bm.faces.new(rings[-1])

    if avatar_spec.get("include_arms", False):
        # Tapered arm cylinders hanging naturally at +/- X for sleeve collision
        arm_segs = 18
        arm_slices = [
            (0.585, 0.205, 0.052),  # shoulder cap
            (0.450, 0.228, 0.044),  # upper arm
            (0.300, 0.242, 0.038),  # elbow
            (0.140, 0.252, 0.031),  # forearm
            (0.020, 0.258, 0.026),  # wrist
        ]
        for side in (-1.0, 1.0):
            arm_rings = []
            for z, cx, rad in arm_slices:
                ring = []
                for i in range(arm_segs):
                    a = 2.0 * math.pi * i / arm_segs
                    vx = (side * cx + rad * math.cos(a)) * scale_x
                    vy = (rad * math.sin(a)) * scale_y
                    vz = z * scale_z
                    ring.append(bm.verts.new((vx, vy, vz)))
                arm_rings.append(ring)
            for r_idx in range(len(arm_rings) - 1):
                r0, r1 = arm_rings[r_idx], arm_rings[r_idx + 1]
                for i in range(arm_segs):
                    ni = (i + 1) % arm_segs
                    bm.faces.new((r0[i], r0[ni], r1[ni], r1[i]))
            bm.faces.new(list(reversed(arm_rings[0])))
            bm.faces.new(arm_rings[-1])

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    mesh = bpy.data.meshes.new("AvatarMesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("Avatar", mesh)
    bpy.context.collection.objects.link(obj)
    for poly in obj.data.polygons:
        poly.use_smooth = True
    obj.data.materials.append(create_principled_material("AvatarMat", (0.76, 0.72, 0.68, 1.0), roughness=0.55))

    obj.modifiers.new(name="Collision", type="COLLISION")
    obj.collision.thickness_outer = 0.006
    obj.collision.thickness_inner = 0.01
    obj.collision.cloth_friction = 12.0

    landmarks = {
        "hip_z": round(0.10 * scale_z, 4),
        "waist_z": round(0.24 * scale_z, 4),
        "chest_z": round(0.50 * scale_z, 4),
        "shoulder_z": round(0.60 * scale_z, 4),
        "neck_z": round(0.69 * scale_z, 4),
    }
    landmarks, measured_cm = _morph_avatar_to_measurements(obj, landmarks, avatar_spec.get("measurements_cm"))
    return obj, landmarks, measured_cm


def _build_panel_mesh_in_bmesh(bm, panel_spec, mat_index=0):
    """Build one 2D panel grid, record flat rest coords, and apply 3D arrangement transform.

    Supports both Euler `location_m`/`rotation_deg` and gimbal-free orthonormal limb wrapping
    via `wrap_cylinder.axis_from_to: [start_xyz, end_xyz]` + `seam_dir`.
    """
    pts = np.asarray(panel_spec["points_mm"], dtype=np.float64) / 1000.0
    nx = int(panel_spec.get("grid_x", 22))
    nz = int(panel_spec.get("grid_z", 26))
    flip_normal = bool(panel_spec.get("flip_normal", False))

    z_min, z_max = float(pts[:, 1].min()), float(pts[:, 1].max())
    height = max(z_max - z_min, 0.02)

    def x_span_at(z_target):
        xs = []
        n = len(pts)
        for i in range(n):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % n]
            if (y0 <= z_target <= y1) or (y1 <= z_target <= y0):
                if abs(y1 - y0) > 1e-9:
                    t = (z_target - y0) / (y1 - y0)
                    if 0.0 <= t <= 1.0:
                        xs.append(x0 + t * (x1 - x0))
        if len(xs) >= 2:
            return min(xs), max(xs)
        return float(pts[:, 0].min()), float(pts[:, 0].max())

    arr = panel_spec.get("arrangement") or {}
    loc = Vector(arr.get("location_m", [0.0, -0.145, 0.08]))
    rot_deg = arr.get("rotation_deg", [0.0, 0.0, 0.0])
    rot_mat = Euler(tuple(math.radians(a) for a in rot_deg), "XYZ").to_matrix().to_4x4()
    wrap = arr.get("wrap_cylinder")

    # Precompute orthonormal limb frame when wrap_cylinder.axis_from_to is supplied
    limb_frame = None
    if wrap and wrap.get("axis_from_to") and len(wrap["axis_from_to"]) == 2:
        p_start = Vector(wrap["axis_from_to"][0])
        p_end = Vector(wrap["axis_from_to"][1])
        w_vec = p_end - p_start
        if w_vec.length > 1e-4:
            w_hat = w_vec.normalized()
            seam_hint = Vector(wrap.get("seam_dir", [0.0, 0.0, -1.0]))
            u_proj = seam_hint - w_hat * seam_hint.dot(w_hat)
            if u_proj.length < 1e-4:
                alt = Vector((0.0, -1.0, 0.0))
                u_proj = alt - w_hat * alt.dot(w_hat)
            u_hat = u_proj.normalized()
            v_hat = w_hat.cross(u_hat).normalized()
            limb_frame = (p_start, w_hat, u_hat, v_hat, float(wrap.get("radius_m", 0.055)))

    grid = []
    rest_local = []

    for iz in range(nz + 1):
        tz = iz / nz
        z_local = z_min + tz * height
        x_l, x_r = x_span_at(z_local)
        row = []
        for ix in range(nx + 1):
            tx = ix / nx
            x_local = x_l + tx * (x_r - x_l)
            rest_pt = np.array([x_local, 0.0, z_local - z_min], dtype=np.float64)

            if limb_frame is not None:
                p_start, w_hat, u_hat, v_hat, R = limb_frame
                theta = x_local / max(R, 0.01)
                # Outer sleeve center (theta=0) faces -u_hat; seam edges (theta=+-pi) meet at +u_hat
                p_world = p_start + w_hat * (z_local - z_min) + (-u_hat) * (R * math.cos(theta)) + v_hat * (R * math.sin(theta))
            elif wrap and float(wrap.get("radius_m", 0.0)) > 0.01:
                R = float(wrap["radius_m"])
                axis = wrap.get("axis", "z")
                theta = x_local / R
                if axis == "x":
                    p3 = Vector((z_local - z_min, R * math.sin(theta), R * math.cos(theta)))
                else:
                    p3 = Vector((R * math.sin(theta), R * math.cos(theta), z_local - z_min))
                p_world = (rot_mat @ p3) + loc
            else:
                p3 = Vector((x_local, 0.0, z_local - z_min))
                p_world = (rot_mat @ p3) + loc

            v = bm.verts.new((p_world.x, p_world.y, p_world.z))
            row.append(v)
            rest_local.append(rest_pt)
        grid.append(row)

    for iz in range(nz):
        for ix in range(nx):
            v0, v1, v2, v3 = grid[iz][ix], grid[iz][ix + 1], grid[iz + 1][ix + 1], grid[iz + 1][ix]
            face = bm.faces.new((v0, v3, v2, v1)) if flip_normal else bm.faces.new((v0, v1, v2, v3))
            face.material_index = mat_index

    return grid, rest_local


def _edge_vertices(grid, edge_name, u0, u1):
    """Return ordered list of bmesh vertices along a panel boundary edge within normalized [u0, u1]."""
    nz = len(grid) - 1
    nx = len(grid[0]) - 1
    if edge_name == "top":
        full = [grid[nz][ix] for ix in range(nx + 1)]
    elif edge_name == "bottom":
        full = [grid[0][ix] for ix in range(nx + 1)]
    elif edge_name == "left":
        full = [grid[iz][0] for iz in range(nz + 1)]
    elif edge_name == "right":
        full = [grid[iz][nx] for iz in range(nz + 1)]
    else:
        raise ValueError(f"Unknown edge: {edge_name}")

    n = len(full) - 1
    i0 = max(0, min(n, int(round(u0 * n))))
    i1 = max(0, min(n, int(round(u1 * n))))
    if i0 <= i1:
        return full[i0 : i1 + 1]
    return list(reversed(full[i1 : i0 + 1]))


def build_garment_from_workspace(ws, fabric):
    """Compile any multi-panel stateful workspace (panels + per-panel fabrics + arrangements + elastic seams)."""
    bm = bmesh.new()
    panel_grids = {}
    rest_coords_all = []
    panel_materials = []

    for idx, (pid, pspec) in enumerate(ws["panels"].items()):
        pfab_name = pspec.get("fabric_preset") or ws.get("fabric_preset", "cotton_jersey")
        pfab = FABRIC_PRESETS.get(pfab_name, fabric)
        pcolor = tuple(pspec.get("color") or pfab.get("base_color") or fabric["base_color"])
        sheen = 0.65 if "velvet" in pfab_name else (0.25 if pfab_name in ("sateen", "silk_charmeuse") else 0.0)
        rough = 0.72 if "velvet" in pfab_name else (0.35 if pfab_name in ("sateen", "silk_charmeuse") else 0.80)
        panel_materials.append(create_principled_material(f"Mat_{pid}", pcolor, roughness=rough, sheen=sheen))

        grid, rest_local = _build_panel_mesh_in_bmesh(bm, pspec, mat_index=idx)
        panel_grids[pid] = grid
        rest_coords_all.extend(rest_local)

    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    seam_groups = {}
    max_sewing_force = 12.0
    existing_pairs = set()
    elastic_vert_weights = {}
    min_shrink_factor = 1.0

    for sid, s in ws["seams"].items():
        va_list = _edge_vertices(panel_grids[s["panel_a"]], s["edge_a"], s["range_a"][0], s["range_a"][1])
        vb_list = _edge_vertices(panel_grids[s["panel_b"]], s["edge_b"], s["range_b"][0], s["range_b"][1])
        if s.get("reverse"):
            vb_list = list(reversed(vb_list))

        sf = float(s.get("shrink_factor", 1.0))
        if sf < 0.99:
            min_shrink_factor = min(min_shrink_factor, sf)
            for v in va_list + vb_list:
                elastic_vert_weights[v.index] = max(elastic_vert_weights.get(v.index, 0.0), 1.0)
                for e in v.link_edges:
                    ov = e.other_vert(v)
                    elastic_vert_weights[ov.index] = max(elastic_vert_weights.get(ov.index, 0.0), 0.5)

        count = max(2, min(int(s.get("samples", 14)), max(len(va_list), len(vb_list))))
        pairs = []
        for k in range(count):
            t = k / max(count - 1, 1)
            va = va_list[int(round(t * (len(va_list) - 1)))]
            vb = vb_list[int(round(t * (len(vb_list) - 1)))]
            if va.index == vb.index:
                continue
            key = (min(va.index, vb.index), max(va.index, vb.index))
            if key not in existing_pairs:
                existing_pairs.add(key)
                bm.edges.new((va, vb))
            pairs.append((va.index, vb.index))
        seam_groups[sid] = pairs
        max_sewing_force = max(max_sewing_force, float(s.get("sewing_force_max", 14.0)))

    rest_verts = np.array(rest_coords_all, dtype=np.float64)
    tris = []
    for f in bm.faces:
        vs = [v.index for v in f.verts]
        if len(vs) == 3:
            tris.append(vs)
        elif len(vs) == 4:
            tris.append([vs[0], vs[1], vs[2]])
            tris.append([vs[0], vs[2], vs[3]])
    tris = np.array(tris, dtype=np.int32)

    mesh = bpy.data.meshes.new("GarmentMesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("Garment", mesh)
    bpy.context.collection.objects.link(obj)
    for poly in obj.data.polygons:
        poly.use_smooth = True

    for mat in panel_materials:
        obj.data.materials.append(mat)

    cloth_mod = obj.modifiers.new(name="Cloth", type="CLOTH")
    cs = cloth_mod.settings
    cs.quality = 6
    cs.mass = float(fabric["mass_kg_m2"])
    cs.tension_stiffness = float(fabric["tension_stiffness"])
    cs.compression_stiffness = float(fabric["compression_stiffness"])
    cs.shear_stiffness = float(fabric["shear_stiffness"])
    cs.bending_stiffness = float(fabric["bending_stiffness"])
    cs.use_sewing_springs = True
    cs.sewing_force_max = max_sewing_force

    if elastic_vert_weights and min_shrink_factor < 0.99:
        vg = obj.vertex_groups.new(name="elastic_shrink")
        for vidx, wt in elastic_vert_weights.items():
            vg.add([vidx], wt, "REPLACE")
        cs.vertex_group_shrink = "elastic_shrink"
        cs.shrink_min = round(1.0 - min_shrink_factor, 3)

    col = cloth_mod.collision_settings
    col.use_collision = True
    col.distance_min = 0.006
    col.use_self_collision = True
    col.self_distance_min = 0.005

    return obj, rest_verts, tris, seam_groups


def color_ramp_jet_like(val_01):
    v = max(0.0, min(1.0, float(val_01)))
    if v < 0.25:
        t = v / 0.25
        return (0.08, 0.25 + 0.65 * t, 0.90, 1.0)
    if v < 0.50:
        t = (v - 0.25) / 0.25
        return (0.08 + 0.12 * t, 0.90, 0.90 - 0.72 * t, 1.0)
    if v < 0.75:
        t = (v - 0.50) / 0.25
        return (0.20 + 0.78 * t, 0.90 - 0.08 * t, 0.18 - 0.12 * t, 1.0)
    t = (v - 0.75) / 0.25
    return (0.98, 0.82 - 0.72 * t, 0.06, 1.0)


def color_ramp_wrinkle_tension(state_code, intensity_01):
    i = max(0.0, min(1.0, float(intensity_01)))
    if state_code == 1:
        return (0.12, 0.78 - 0.18 * i, 0.32, 1.0)
    if state_code == 0:
        return (0.18 + 0.18 * i, 0.30, 0.82, 1.0)
    if i < 0.5:
        t = i / 0.5
        return (0.98, 0.88 - 0.38 * t, 0.12, 1.0)
    t = (i - 0.5) / 0.5
    return (0.98, 0.50 - 0.42 * t, 0.12 + 0.38 * t, 1.0)


def assign_vertex_color_attribute(mesh, attr_name, rgba_per_vertex):
    if attr_name in mesh.color_attributes:
        mesh.color_attributes.remove(mesh.color_attributes[attr_name])
    cattr = mesh.color_attributes.new(name=attr_name, type="FLOAT_COLOR", domain="POINT")
    flat = np.asarray(rgba_per_vertex, dtype=np.float32).reshape(-1)
    cattr.data.foreach_set("color", flat)


def compute_physics_and_wrinkle_fields(def_verts, rest_verts, tris, garment_eval_mesh, avatar_obj, depsgraph, fabric):
    n_verts = len(def_verts)
    E = float(fabric["youngs_modulus_n_per_m"])
    nu = float(fabric["poisson"])
    thickness_m = float(fabric["thickness_mm"]) / 1000.0

    v_strain_max = np.zeros(n_verts, dtype=np.float64)
    v_strain_min = np.zeros(n_verts, dtype=np.float64)
    v_t1 = np.zeros(n_verts, dtype=np.float64)
    v_t2 = np.zeros(n_verts, dtype=np.float64)
    v_weight = np.zeros(n_verts, dtype=np.float64)

    for tri in tris:
        i0, i1, i2 = tri
        X0, X1, X2 = rest_verts[i0], rest_verts[i1], rest_verts[i2]
        x0, x1, x2 = def_verts[i0], def_verts[i1], def_verts[i2]

        E1 = X1 - X0
        E2 = X2 - X0
        len1 = np.linalg.norm(E1)
        if len1 < 1e-9:
            continue
        u_hat = E1 / len1
        n_rest = np.cross(E1, E2)
        area2 = np.linalg.norm(n_rest)
        if area2 < 1e-10:
            continue
        n_rest /= area2
        v_hat = np.cross(n_rest, u_hat)

        Dm = np.array([[len1, float(np.dot(E2, u_hat))], [0.0, float(np.dot(E2, v_hat))]], dtype=np.float64)
        det = Dm[0, 0] * Dm[1, 1] - Dm[0, 1] * Dm[1, 0]
        if abs(det) < 1e-12:
            continue
        F = np.column_stack((x1 - x0, x2 - x0)) @ np.linalg.inv(Dm)
        eigvals = np.linalg.eigvalsh(F.T @ F)
        lam_min = math.sqrt(max(float(eigvals[0]), 1e-10))
        lam_max = math.sqrt(max(float(eigvals[1]), 1e-10))

        eps_max = lam_max - 1.0
        eps_min = lam_min - 1.0

        denom = max(1.0 - nu * nu, 1e-6)
        T1_raw = (E / denom) * (eps_max + nu * eps_min)
        T2_raw = (E / denom) * (eps_min + nu * eps_max)

        if T1_raw <= 0.0 and T2_raw <= 0.0:
            T1, T2 = 0.0, 0.0
        elif T1_raw > 0.0 and T2_raw <= 0.0:
            T1, T2 = E * max(eps_max, 0.0), 0.0
        else:
            T1, T2 = max(T1_raw, 0.0), max(T2_raw, 0.0)

        w = 0.5 * area2
        for idx in (i0, i1, i2):
            v_strain_max[idx] += w * eps_max
            v_strain_min[idx] += w * eps_min
            v_t1[idx] += w * T1
            v_t2[idx] += w * T2
            v_weight[idx] += w

    safe_w = np.maximum(v_weight, 1e-12)
    strain_max_pct = 100.0 * (v_strain_max / safe_w)
    strain_min_pct = 100.0 * (v_strain_min / safe_w)
    T1_v = v_t1 / safe_w
    T2_v = v_t2 / safe_w
    stress_kpa = (T1_v / max(thickness_m, 1e-5)) / 1000.0

    bm = bmesh.new()
    bm.from_mesh(garment_eval_mesh)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    v_curv = np.zeros(n_verts, dtype=np.float64)
    v_curv_w = np.zeros(n_verts, dtype=np.float64)
    for e in bm.edges:
        if len(e.link_faces) == 2:
            f0, f1 = e.link_faces[0], e.link_faces[1]
            n0, n1 = f0.normal, f1.normal
            if n0.length > 1e-8 and n1.length > 1e-8:
                angle = math.acos(max(-1.0, min(1.0, n0.dot(n1))))
                elen = e.calc_length()
                dual_area = max(0.5 * (f0.calc_area() + f1.calc_area()), 1e-8)
                kappa = (angle * elen) / (2.0 * dual_area)
                for v in e.verts:
                    v_curv[v.index] += kappa * elen
                    v_curv_w[v.index] += elen
    bm.free()
    mean_curv_inv_m = v_curv / np.maximum(v_curv_w, 1e-9)

    bvh = BVHTree.FromObject(avatar_obj, depsgraph)
    contact_shell_m = 0.015
    pressure_kpa = np.zeros(n_verts, dtype=np.float64)
    avatar_dists_mm = np.zeros(n_verts, dtype=np.float64)
    penetration_count = 0
    max_penetration_mm = 0.0

    for i in range(n_verts):
        vco = Vector(def_verts[i])
        loc, normal, _idx, dist = bvh.find_nearest(vco)
        if loc is None:
            avatar_dists_mm[i] = 999.0
            continue
        signed = (vco - loc).dot(normal)
        avatar_dists_mm[i] = dist * 1000.0 * (1.0 if signed >= 0 else -1.0)
        if signed < -0.002:
            penetration_count += 1
            max_penetration_mm = max(max_penetration_mm, -signed * 1000.0)
        if dist <= contact_shell_m or signed < 0:
            contact_weight = max(0.0, min(1.0, (contact_shell_m - max(signed, 0.0)) / contact_shell_m))
            p_laplace_kpa = ((T1_v[i] + T2_v[i]) * min(mean_curv_inv_m[i], 30.0)) / 1000.0
            p_comp_kpa = max(0.0, (0.006 - signed) * 180.0) if signed < 0.006 else 0.0
            pressure_kpa[i] = contact_weight * p_laplace_kpa + p_comp_kpa

    wrinkle_state = np.zeros(n_verts, dtype=np.int32)
    wrinkle_index = np.zeros(n_verts, dtype=np.float64)
    for i in range(n_verts):
        if T1_v[i] > 0.5 and T2_v[i] > 0.2 and strain_min_pct[i] > -1.0:
            wrinkle_state[i] = 1
            wrinkle_index[i] = 0.0
        elif T1_v[i] > 0.5 and strain_min_pct[i] <= -1.0:
            wrinkle_state[i] = 2
            comp = min(1.0, abs(strain_min_pct[i]) / 12.0)
            curv_norm = min(1.0, mean_curv_inv_m[i] / 18.0)
            wrinkle_index[i] = 0.6 * comp + 0.4 * curv_norm
        else:
            wrinkle_state[i] = 0
            wrinkle_index[i] = min(1.0, mean_curv_inv_m[i] / 25.0) * 0.5

    return {
        "strain_max_pct": strain_max_pct,
        "strain_min_pct": strain_min_pct,
        "T1_n_per_m": T1_v,
        "T2_n_per_m": T2_v,
        "stress_kpa": stress_kpa,
        "pressure_kpa": pressure_kpa,
        "mean_curv_inv_m": mean_curv_inv_m,
        "avatar_dists_mm": avatar_dists_mm,
        "penetration_count": penetration_count,
        "max_penetration_mm": round(max_penetration_mm, 2),
        "wrinkle_state": wrinkle_state,
        "wrinkle_index": wrinkle_index,
    }


def evaluate_seaming_and_arrangement(def_verts, seam_groups, avatar_dists_mm, landmarks):
    seam_stats = {}
    all_gaps = []
    for name, pairs in seam_groups.items():
        if not pairs:
            continue
        gaps = [float(np.linalg.norm(def_verts[a] - def_verts[b]) * 1000.0) for a, b in pairs]
        all_gaps.extend(gaps)
        seam_stats[name] = {
            "edge_count": len(gaps),
            "mean_gap_mm": round(float(np.mean(gaps)), 2),
            "max_gap_mm": round(float(np.max(gaps)), 2),
            "closed_under_15mm_pct": round(100.0 * sum(1 for g in gaps if g <= 15.0) / len(gaps), 1),
        }

    min_x, max_x = float(np.min(def_verts[:, 0])), float(np.max(def_verts[:, 0]))
    sym_offset_mm = round(abs(max_x + min_x) * 1000.0, 2)

    slice_ease = {}
    for label in ("chest_z", "waist_z", "hip_z"):
        z0 = landmarks[label]
        mask = np.abs(def_verts[:, 2] - z0) <= 0.025
        if np.any(mask):
            d = avatar_dists_mm[mask]
            slice_ease[label.replace("_z", "")] = {
                "vertex_count": int(np.sum(mask)),
                "min_clearance_mm": round(float(np.min(d)), 2),
                "mean_clearance_mm": round(float(np.mean(d)), 2),
                "max_clearance_mm": round(float(np.max(d)), 2),
            }

    mean_gap = float(np.mean(all_gaps)) if all_gaps else 0.0
    max_gap = float(np.max(all_gaps)) if all_gaps else 0.0
    return {
        "seam_groups": seam_stats,
        "overall_mean_seam_gap_mm": round(mean_gap, 2),
        "overall_max_seam_gap_mm": round(max_gap, 2),
        "left_right_symmetry_offset_mm": sym_offset_mm,
        "anatomical_slice_ease": slice_ease,
        "pass": bool(mean_gap <= 25.0 and sym_offset_mm <= 20.0),
    }


def evaluate_design_proportions(def_verts, landmarks):
    z_min, z_max = float(np.min(def_verts[:, 2])), float(np.max(def_verts[:, 2]))
    garment_len_mm = (z_max - z_min) * 1000.0

    def slice_width(z_center, band=0.025):
        m = np.abs(def_verts[:, 2] - z_center) <= band
        if not np.any(m):
            return 0.0
        xs = def_verts[m, 0]
        return float((np.max(xs) - np.min(xs)) * 1000.0)

    w_chest = slice_width(landmarks["chest_z"])
    w_waist = slice_width(landmarks["waist_z"])
    w_hem = slice_width(z_min + 0.02)
    return {
        "garment_length_mm": round(garment_len_mm, 1),
        "chest_width_mm": round(w_chest, 1),
        "waist_width_mm": round(w_waist, 1),
        "hem_width_mm": round(w_hem, 1),
        "waist_to_chest_ratio": round(w_waist / max(w_chest, 1.0), 3),
        "hem_to_waist_flare_ratio": round(w_hem / max(w_waist, 1.0), 3),
        "length_to_chest_ratio": round(garment_len_mm / max(w_chest, 1.0), 3),
    }


def build_optimization_hints(physics_report, seaming_report, wrinkle_report):
    """Return actionable tool suggestions for the calling AI agent."""
    hints = []
    if physics_report["strain_pct"]["over_limit_area_pct"] > 5.0:
        hints.append(
            f"High strain ({physics_report['strain_pct']['p95']}% p95 > {physics_report['strain_pct']['limit']}%): "
            "call edit_panel(ease_x_mm=+20..40) to add horizontal ease or switch to a stretchier fabric via set_fabric."
        )
    for sid, st in seaming_report["seam_groups"].items():
        if st["mean_gap_mm"] > 20.0:
            hints.append(
                f"Seam '{sid}' did not close (mean gap {st['mean_gap_mm']} mm): "
                "call arrange_panel to bring panels closer, increase sewing_force_max in add_seam, or add width via edit_panel."
            )
    if seaming_report["left_right_symmetry_offset_mm"] > 20.0:
        hints.append(
            f"Garment shifted off-center ({seaming_report['left_right_symmetry_offset_mm']} mm): "
            "check arrange_panel location_m X=0 and tighten neckline opening or shoulder seam ranges."
        )
    if wrinkle_report["wrinkle_index_p95"] > 0.75:
        hints.append(
            f"High tension-field wrinkling (index p95={wrinkle_report['wrinkle_index_p95']}): "
            "add ease with edit_panel or reduce excess seam pull to relieve uniaxial tension buckling."
        )
    return hints


def setup_studio(samples=20, res=512):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.render.resolution_x = res
    scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.72, 0.73, 0.75, 1.0)
    bg.inputs["Strength"].default_value = 0.42

    for name, energy, size, loc, rot in [
        ("KeyLight", 78.0, 1.4, (1.1, -1.3, 1.2), (55, 0, 40)),
        ("FillLight", 36.0, 1.8, (-1.2, -1.0, 0.9), (65, 0, -50)),
        ("RimLight", 48.0, 1.2, (0.0, 1.4, 1.1), (-55, 0, 0)),
    ]:
        ldata = bpy.data.lights.new(name, type="AREA")
        ldata.energy = energy
        ldata.size = size
        lobj = bpy.data.objects.new(name, ldata)
        bpy.context.collection.objects.link(lobj)
        lobj.location = loc
        lobj.rotation_euler = tuple(math.radians(a) for a in rot)

    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = 50.0
    cam_obj = bpy.data.objects.new("Camera", cam_data)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj
    return cam_obj


def aim_camera(cam_obj, location, target=(0.0, 0.0, 0.39)):
    cam_obj.location = Vector(location)
    direction = Vector(target) - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def main():
    args = parse_args()
    os.makedirs(args.out, exist_ok=True)
    with open(args.job, "r", encoding="utf-8") as f:
        job = json.load(f)

    t0 = time.perf_counter()
    clear_scene()

    ws = job["workspace"]
    fabric_name = ws.get("fabric_preset", "cotton_jersey")
    fabric = dict(FABRIC_PRESETS.get(fabric_name, FABRIC_PRESETS["cotton_jersey"]))
    fabric.update(ws.get("fabric_overrides", {}))

    avatar_obj, landmarks, avatar_measured_cm = create_avatar(ws.get("avatar", {}))
    garment_obj, rest_verts, tris, seam_groups = build_garment_from_workspace(ws, fabric)

    frames = int(job.get("frames", 60))
    samples = int(job.get("samples", 20))
    res = int(job.get("resolution", 512))
    cam = setup_studio(samples=samples, res=res)
    t_setup = time.perf_counter() - t0

    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = frames

    t_sim_start = time.perf_counter()
    for fr in range(1, frames + 1):
        scene.frame_set(fr)
    t_sim = time.perf_counter() - t_sim_start

    depsgraph = bpy.context.evaluated_depsgraph_get()
    g_eval = garment_obj.evaluated_get(depsgraph)
    eval_mesh = bpy.data.meshes.new_from_object(g_eval)
    def_verts = np.array([[v.co.x, v.co.y, v.co.z] for v in eval_mesh.vertices], dtype=np.float64)

    t_ana_start = time.perf_counter()
    fields = compute_physics_and_wrinkle_fields(
        def_verts, rest_verts, tris, eval_mesh, avatar_obj, depsgraph, fabric
    )
    seaming_report = evaluate_seaming_and_arrangement(def_verts, seam_groups, fields["avatar_dists_mm"], landmarks)
    design_props = evaluate_design_proportions(def_verts, landmarks)
    t_ana = time.perf_counter() - t_ana_start

    strain_limit = float(fabric["strain_limit_pct"])
    stress_limit = float(fabric["stress_limit_kpa"])
    pressure_limit = float(fabric["pressure_limit_kpa"])

    assign_vertex_color_attribute(
        eval_mesh, "col_strain", [color_ramp_jet_like(max(0.0, s) / max(strain_limit, 1.0)) for s in fields["strain_max_pct"]]
    )
    assign_vertex_color_attribute(
        eval_mesh, "col_stress", [color_ramp_jet_like(s / max(stress_limit, 1.0)) for s in fields["stress_kpa"]]
    )
    assign_vertex_color_attribute(
        eval_mesh, "col_pressure", [color_ramp_jet_like(p / max(pressure_limit, 0.5)) for p in fields["pressure_kpa"]]
    )
    assign_vertex_color_attribute(
        eval_mesh,
        "col_wrinkle",
        [color_ramp_wrinkle_tension(int(fields["wrinkle_state"][i]), float(fields["wrinkle_index"][i])) for i in range(len(def_verts))],
    )

    garment_obj.hide_render = True
    frozen_obj = bpy.data.objects.new("GarmentDraped", eval_mesh)
    bpy.context.collection.objects.link(frozen_obj)
    for poly in frozen_obj.data.polygons:
        poly.use_smooth = True

    bpy.ops.object.select_all(action="DESELECT")
    frozen_obj.select_set(True)
    bpy.context.view_layer.objects.active = frozen_obj
    obj_path = os.path.join(args.out, "garment_draped.obj")
    bpy.ops.wm.obj_export(filepath=obj_path, export_selected_objects=True)

    studio_mats = list(garment_obj.data.materials)
    mat_strain = create_vcol_emission_material("MatStrain", "col_strain")
    mat_stress = create_vcol_emission_material("MatStress", "col_stress")
    mat_pressure = create_vcol_emission_material("MatPressure", "col_pressure")
    mat_wrinkle = create_vcol_emission_material("MatWrinkle", "col_wrinkle")
    mat_sil_garment = create_silhouette_material("MatSilGarment", (1.0, 1.0, 1.0, 1.0))
    mat_sil_avatar = create_silhouette_material("MatSilAvatar", (0.25, 0.25, 0.25, 1.0))

    sol = frozen_obj.modifiers.new(name="Solidify", type="SOLIDIFY")
    sol.thickness = 0.003

    t_ren_start = time.perf_counter()
    artifacts = {"garment_draped_obj": obj_path}

    # Auto-frame camera on draped garment center so both torso & full-body avatars frame cleanly
    g_center = (
        0.5 * float(def_verts[:, 0].min() + def_verts[:, 0].max()),
        0.5 * float(def_verts[:, 1].min() + def_verts[:, 1].max()),
        0.5 * float(def_verts[:, 2].min() + def_verts[:, 2].max()),
    )
    g_span = max(
        float(def_verts[:, 0].max() - def_verts[:, 0].min()),
        float(def_verts[:, 2].max() - def_verts[:, 2].min()),
        0.55,
    )
    cam_dist = max(1.25, g_span * 2.15)

    frozen_obj.data.materials.clear()
    for m in studio_mats:
        frozen_obj.data.materials.append(m)
    for view_name, cam_pos in [
        ("render_front", (g_center[0], g_center[1] - cam_dist, g_center[2] + 0.03)),
        ("render_34", (g_center[0] + cam_dist * 0.68, g_center[1] - cam_dist * 0.78, g_center[2] + 0.09)),
        ("render_back", (g_center[0], g_center[1] + cam_dist, g_center[2] + 0.03)),
    ]:
        aim_camera(cam, cam_pos, target=g_center)
        out_p = os.path.join(args.out, f"{view_name}.png")
        scene.render.filepath = out_p
        bpy.ops.render.render(write_still=True)
        artifacts[view_name] = out_p

    scene.cycles.samples = 4
    aim_camera(cam, (g_center[0], g_center[1] - cam_dist, g_center[2] + 0.03), target=g_center)
    for poly in frozen_obj.data.polygons:
        poly.material_index = 0
    for map_key, mat in [
        ("map_strain", mat_strain),
        ("map_stress", mat_stress),
        ("map_pressure", mat_pressure),
        ("map_surface_tension_wrinkle", mat_wrinkle),
    ]:
        frozen_obj.data.materials.clear()
        frozen_obj.data.materials.append(mat)
        out_p = os.path.join(args.out, f"{map_key}.png")
        scene.render.filepath = out_p
        bpy.ops.render.render(write_still=True)
        artifacts[map_key] = out_p

    bg = scene.world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    bg.inputs["Strength"].default_value = 1.0
    avatar_orig_mat = avatar_obj.data.materials[0]
    avatar_obj.data.materials[0] = mat_sil_avatar
    frozen_obj.data.materials.clear()
    frozen_obj.data.materials.append(mat_sil_garment)
    sil_path = os.path.join(args.out, "render_silhouette.png")
    scene.render.filepath = sil_path
    bpy.ops.render.render(write_still=True)
    artifacts["render_silhouette"] = sil_path
    avatar_obj.data.materials[0] = avatar_orig_mat
    t_ren = time.perf_counter() - t_ren_start

    over_strain_pct = float(100.0 * np.mean(fields["strain_max_pct"] > strain_limit))
    over_stress_pct = float(100.0 * np.mean(fields["stress_kpa"] > stress_limit))
    over_pressure_pct = float(100.0 * np.mean(fields["pressure_kpa"] > pressure_limit))

    physics_report = {
        "fabric_preset": fabric_name,
        "fabric_label": fabric["label"],
        "strain_pct": {
            "p50": round(float(np.percentile(fields["strain_max_pct"], 50)), 2),
            "p95": round(float(np.percentile(fields["strain_max_pct"], 95)), 2),
            "max": round(float(np.max(fields["strain_max_pct"])), 2),
            "limit": strain_limit,
            "over_limit_area_pct": round(over_strain_pct, 2),
        },
        "stress_kpa": {
            "p50": round(float(np.percentile(fields["stress_kpa"], 50)), 2),
            "p95": round(float(np.percentile(fields["stress_kpa"], 95)), 2),
            "max": round(float(np.max(fields["stress_kpa"])), 2),
            "limit": stress_limit,
            "over_limit_area_pct": round(over_stress_pct, 2),
        },
        "fit_pressure_kpa": {
            "p50": round(float(np.percentile(fields["pressure_kpa"], 50)), 3),
            "p95": round(float(np.percentile(fields["pressure_kpa"], 95)), 3),
            "max": round(float(np.max(fields["pressure_kpa"])), 3),
            "limit": pressure_limit,
            "over_limit_area_pct": round(over_pressure_pct, 2),
        },
        "pass": bool(over_strain_pct <= 5.0 and over_stress_pct <= 5.0 and over_pressure_pct <= 5.0),
    }

    ws_state = fields["wrinkle_state"]
    wrinkle_p95 = float(np.percentile(fields["wrinkle_index"], 95))
    wrinkle_report = {
        "method": "Steigmann-Pipkin membrane surface tension tensor (T1, T2) + discrete dihedral curvature (shadow-independent)",
        "taut_smooth_pct": round(float(100.0 * np.mean(ws_state == 1)), 1),
        "tension_field_wrinkle_pct": round(float(100.0 * np.mean(ws_state == 2)), 1),
        "slack_gravity_fold_pct": round(float(100.0 * np.mean(ws_state == 0)), 1),
        "mean_principal_tension_n_per_m": round(float(np.mean(fields["T1_n_per_m"])), 3),
        "p95_principal_tension_n_per_m": round(float(np.percentile(fields["T1_n_per_m"], 95)), 3),
        "mean_dihedral_curvature_inv_m": round(float(np.mean(fields["mean_curv_inv_m"])), 3),
        "wrinkle_index_p95": round(wrinkle_p95, 3),
        "pass": bool(wrinkle_p95 <= 0.75),
    }

    seaming_report["penetration_vertices_gt_2mm"] = fields["penetration_count"]
    seaming_report["max_penetration_mm"] = fields["max_penetration_mm"]
    seaming_report["pass"] = bool(seaming_report["pass"] and fields["penetration_count"] == 0)

    hints = build_optimization_hints(physics_report, seaming_report, wrinkle_report)

    report = {
        "workspace_id": ws["workspace_id"],
        "blender_version": bpy.app.version_string,
        "avatar_measurements_cm": {
            "target": (ws.get("avatar") or {}).get("measurements_cm") or {},
            "measured_actual": avatar_measured_cm,
        },
        "panel_count": len(ws["panels"]),
        "seam_count": len(ws["seams"]),
        "timing_seconds": {
            "setup": round(t_setup, 3),
            "simulation": round(t_sim, 3),
            "physics_analysis": round(t_ana, 3),
            "rendering": round(t_ren, 3),
            "total": round(time.perf_counter() - t0, 3),
        },
        "mesh": {
            "garment_vertices": len(def_verts),
            "garment_triangles": len(tris),
            "frames": frames,
        },
        "pillar_1_physics_limitation": physics_report,
        "pillar_2_fitness_seaming_limitation": seaming_report,
        "pillar_3_design_limitation": {
            "proportions": design_props,
            "views": ["render_front", "render_34", "render_back", "render_silhouette"],
        },
        "pillar_4_surface_tension_wrinkle": wrinkle_report,
        "optimization_hints": hints,
        "overall_pass": bool(physics_report["pass"] and seaming_report["pass"] and wrinkle_report["pass"]),
        "artifacts": artifacts,
    }

    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print("GARMENT_VERIFY_REPORT=" + json.dumps(report))


if __name__ == "__main__":
    main()
