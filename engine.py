"""Headless Blender 4-Pillar Garment Physics & Verification Engine.

Invoked by blender-tailor-mcp server:
    blender --background --python-exit-code 1 --python engine.py -- --job job.json --out /path/to/out

Supports:
  - Built-in parametric styles (tunic, fitted_top, a_line_tunic)
  - FreeSewing-compatible SVG / ASCII DXF 2D pattern files (`pattern_file`)
  - Explicit 2D polygon panels (`panels`)

Computes all 4 verification pillars directly from 3D rest-vs-deformed geometry:
  1. Physics Limitation: Strain Map (%), Stress Map (kPa), Fit Pressure Map (kPa)
  2. Fitness Limitation: Seam closure gaps (mm), arrangement symmetry, anatomical ease & penetrations
  3. Design Limitation: Multi-view studio renders, silhouette mask, proportion metrics
  4. Wrinkle Verification via Surface Tension: Principal membrane tension tensor (T1, T2) +
     Steigmann-Pipkin tension-field wrinkling + discrete dihedral curvature (shadow-independent)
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
from mathutils import Vector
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


def create_principled_material(name, base_color, roughness=0.7):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = base_color
    bsdf.inputs["Roughness"].default_value = roughness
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


def create_avatar(avatar_spec):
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
    return obj, landmarks


def _build_panel_grid_from_polygon(bm, pts_mm, y_val, z_base, nx=20, nz=24, flip_normal=False):
    """Rasterize a 2D garment panel polygon (in mm) into a clean simulation quad grid."""
    pts = np.asarray(pts_mm, dtype=np.float64) / 1000.0  # meters: col0=x, col1=z_local
    z_min, z_max = float(pts[:, 1].min()), float(pts[:, 1].max())
    height = max(z_max - z_min, 0.05)

    # For each horizontal slice tz, intersect polygon edges to get [x_left, x_right]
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

    grid = []
    for iz in range(nz + 1):
        tz = iz / nz
        z_local = z_min + tz * height
        x_l, x_r = x_span_at(z_local)
        row = []
        for ix in range(nx + 1):
            tx = ix / nx
            x = x_l + tx * (x_r - x_l)
            v = bm.verts.new((x, y_val, z_base + (z_local - z_min)))
            row.append(v)
        grid.append(row)

    for iz in range(nz):
        for ix in range(nx):
            v0, v1, v2, v3 = grid[iz][ix], grid[iz][ix + 1], grid[iz + 1][ix + 1], grid[iz + 1][ix]
            if flip_normal:
                bm.faces.new((v0, v3, v2, v1))
            else:
                bm.faces.new((v0, v1, v2, v3))
    return grid, z_base, z_base + height


def create_garment_from_pattern(pattern_spec, fabric, pattern_file=None, panels_json=None):
    """Build 2D front & back panels from SVG/DXF, JSON polygons, or parametric style."""
    nx = int(pattern_spec.get("grid_x", 24))
    nz = int(pattern_spec.get("grid_z", 28))
    y_offset = float(pattern_spec.get("panel_offset_y_m", 0.145))
    neck_half_w = float(pattern_spec.get("neck_half_width_m", 0.075))
    armhole_z = float(pattern_spec.get("armhole_z_m", 0.44))

    bm = bmesh.new()
    imported_meta = None

    panels = None
    if pattern_file:
        panels = load_pattern_file(pattern_file)
        imported_meta = {"source": os.path.basename(pattern_file), "panel_count": len(panels)}
    elif panels_json:
        panels = panels_json
        imported_meta = {"source": "inline_json", "panel_count": len(panels)}

    if panels and len(panels) >= 2:
        front_p = next((p for p in panels if p.get("side") == "front"), panels[0])
        back_p = next((p for p in panels if p.get("side") == "back" and p is not front_p), panels[1])
        z_top_target = float(pattern_spec.get("z_top_m", 0.67))
        f_h = max(p[1] for p in front_p["points_mm"]) / 1000.0
        b_h = max(p[1] for p in back_p["points_mm"]) / 1000.0
        z_bot = z_top_target - max(f_h, b_h)
        front, z_bot_f, z_top_f = _build_panel_grid_from_polygon(
            bm, front_p["points_mm"], -y_offset, z_bot, nx=nx, nz=nz, flip_normal=False
        )
        back, _, _ = _build_panel_grid_from_polygon(
            bm, back_p["points_mm"], y_offset, z_bot, nx=nx, nz=nz, flip_normal=True
        )
        z_top = z_top_f
    else:
        style = pattern_spec.get("style", "tunic")
        if style == "fitted_top":
            half_w_top = float(pattern_spec.get("half_width_m", 0.185))
            half_w_waist = float(pattern_spec.get("waist_half_width_m", 0.155))
            half_w_hem = float(pattern_spec.get("hem_half_width_m", 0.180))
            z_bot = float(pattern_spec.get("z_bottom_m", 0.14))
            z_top = float(pattern_spec.get("z_top_m", 0.68))
        elif style == "a_line_tunic":
            half_w_top = float(pattern_spec.get("half_width_m", 0.205))
            half_w_waist = float(pattern_spec.get("waist_half_width_m", 0.215))
            half_w_hem = float(pattern_spec.get("hem_half_width_m", 0.265))
            z_bot = float(pattern_spec.get("z_bottom_m", 0.04))
            z_top = float(pattern_spec.get("z_top_m", 0.68))
        else:
            half_w_top = float(pattern_spec.get("half_width_m", 0.21))
            half_w_waist = float(pattern_spec.get("waist_half_width_m", 0.20))
            half_w_hem = float(pattern_spec.get("hem_half_width_m", 0.215))
            z_bot = float(pattern_spec.get("z_bottom_m", 0.08))
            z_top = float(pattern_spec.get("z_top_m", 0.67))

        front_scoop = float(pattern_spec.get("front_neck_scoop_m", 0.032))

        def half_width_at(tz):
            if tz < 0.35:
                u = tz / 0.35
                return half_w_hem * (1.0 - u) + half_w_waist * u
            u = (tz - 0.35) / 0.65
            return half_w_waist * (1.0 - u) + half_w_top * u

        def make_panel(y_val, flip_normal=False):
            grid = []
            for iz in range(nz + 1):
                row = []
                tz = iz / nz
                z = z_bot + tz * (z_top - z_bot)
                hw = half_width_at(tz)
                for ix in range(nx + 1):
                    tx = ix / nx
                    x = -hw + tx * (2.0 * hw)
                    z_local = z
                    if y_val < 0 and iz == nz and abs(x) < neck_half_w:
                        z_local -= front_scoop * math.cos(0.5 * math.pi * abs(x) / neck_half_w)
                    v = bm.verts.new((x, y_val, z_local))
                    row.append(v)
                grid.append(row)
            for iz in range(nz):
                for ix in range(nx):
                    v0, v1, v2, v3 = grid[iz][ix], grid[iz][ix + 1], grid[iz + 1][ix + 1], grid[iz + 1][ix]
                    if flip_normal:
                        bm.faces.new((v0, v3, v2, v1))
                    else:
                        bm.faces.new((v0, v1, v2, v3))
            return grid

        front = make_panel(-y_offset, flip_normal=False)
        back = make_panel(y_offset, flip_normal=True)

    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    seam_groups = {"shoulder_left": [], "shoulder_right": [], "side_left": [], "side_right": []}

    for ix in range(nx + 1):
        x = front[nz][ix].co.x
        if abs(x) >= neck_half_w:
            bm.edges.new((front[nz][ix], back[nz][ix]))
            key = "shoulder_left" if x < 0 else "shoulder_right"
            seam_groups[key].append((front[nz][ix].index, back[nz][ix].index))

    for iz in range(nz + 1):
        z = front[iz][0].co.z
        if z <= armhole_z:
            bm.edges.new((front[iz][0], back[iz][0]))
            seam_groups["side_left"].append((front[iz][0].index, back[iz][0].index))
            bm.edges.new((front[iz][nx], back[iz][nx]))
            seam_groups["side_right"].append((front[iz][nx].index, back[iz][nx].index))

    rest_verts = np.array([[v.co.x, v.co.y, v.co.z] for v in bm.verts], dtype=np.float64)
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

    base_color = tuple(pattern_spec.get("color", fabric["base_color"]))
    obj.data.materials.append(create_principled_material("GarmentStudioMat", base_color, roughness=0.80))

    cloth_mod = obj.modifiers.new(name="Cloth", type="CLOTH")
    cs = cloth_mod.settings
    cs.quality = int(pattern_spec.get("sim_quality", 6))
    cs.mass = float(fabric["mass_kg_m2"])
    cs.tension_stiffness = float(fabric["tension_stiffness"])
    cs.compression_stiffness = float(fabric["compression_stiffness"])
    cs.shear_stiffness = float(fabric["shear_stiffness"])
    cs.bending_stiffness = float(fabric["bending_stiffness"])
    cs.use_sewing_springs = True
    cs.sewing_force_max = float(pattern_spec.get("sewing_force_max", 12.0))

    col = cloth_mod.collision_settings
    col.use_collision = True
    col.distance_min = 0.006
    col.use_self_collision = True
    col.self_distance_min = 0.005

    return obj, rest_verts, tris, seam_groups, imported_meta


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
    bg.inputs["Color"].default_value = (0.93, 0.94, 0.96, 1.0)
    bg.inputs["Strength"].default_value = 0.85

    for name, energy, size, loc, rot in [
        ("KeyLight", 120.0, 1.4, (1.1, -1.3, 1.2), (55, 0, 40)),
        ("FillLight", 60.0, 1.8, (-1.2, -1.0, 0.9), (65, 0, -50)),
        ("RimLight", 80.0, 1.2, (0.0, 1.4, 1.1), (-55, 0, 0)),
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

    fabric_name = job.get("fabric_preset", "cotton_jersey")
    fabric = dict(FABRIC_PRESETS.get(fabric_name, FABRIC_PRESETS["cotton_jersey"]))
    fabric.update(job.get("fabric_overrides", {}))

    avatar_obj, landmarks = create_avatar(job.get("avatar", {}))
    garment_obj, rest_verts, tris, seam_groups, imported_meta = create_garment_from_pattern(
        job.get("pattern", {}),
        fabric,
        pattern_file=job.get("pattern_file"),
        panels_json=job.get("panels"),
    )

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

    studio_mat = garment_obj.data.materials[0]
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

    frozen_obj.data.materials.clear()
    frozen_obj.data.materials.append(studio_mat)
    for view_name, cam_pos in [
        ("render_front", (0.0, -1.35, 0.41)),
        ("render_34", (0.95, -1.05, 0.48)),
        ("render_back", (0.0, 1.35, 0.41)),
    ]:
        aim_camera(cam, cam_pos)
        out_p = os.path.join(args.out, f"{view_name}.png")
        scene.render.filepath = out_p
        bpy.ops.render.render(write_still=True)
        artifacts[view_name] = out_p

    scene.cycles.samples = 4
    aim_camera(cam, (0.0, -1.35, 0.41))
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

    ws = fields["wrinkle_state"]
    wrinkle_p95 = float(np.percentile(fields["wrinkle_index"], 95))
    wrinkle_report = {
        "method": "Steigmann-Pipkin membrane surface tension tensor (T1, T2) + discrete dihedral curvature (shadow-independent)",
        "taut_smooth_pct": round(float(100.0 * np.mean(ws == 1)), 1),
        "tension_field_wrinkle_pct": round(float(100.0 * np.mean(ws == 2)), 1),
        "slack_gravity_fold_pct": round(float(100.0 * np.mean(ws == 0)), 1),
        "mean_principal_tension_n_per_m": round(float(np.mean(fields["T1_n_per_m"])), 3),
        "p95_principal_tension_n_per_m": round(float(np.percentile(fields["T1_n_per_m"], 95)), 3),
        "mean_dihedral_curvature_inv_m": round(float(np.mean(fields["mean_curv_inv_m"])), 3),
        "wrinkle_index_p95": round(wrinkle_p95, 3),
        "pass": bool(wrinkle_p95 <= 0.75),
    }

    seaming_report["penetration_vertices_gt_2mm"] = fields["penetration_count"]
    seaming_report["max_penetration_mm"] = fields["max_penetration_mm"]
    seaming_report["pass"] = bool(seaming_report["pass"] and fields["penetration_count"] == 0)

    report = {
        "blender_version": bpy.app.version_string,
        "imported_pattern": imported_meta,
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
        "overall_pass": bool(physics_report["pass"] and seaming_report["pass"] and wrinkle_report["pass"]),
        "artifacts": artifacts,
    }

    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print("GARMENT_VERIFY_REPORT=" + json.dumps(report))


if __name__ == "__main__":
    main()
