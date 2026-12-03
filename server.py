#!/usr/bin/env python3
"""blender-tailor-mcp (v0.3.0): Stateful Headless Blender 3D Tailor Workbench MCP Server.

Agents interactively Build, Edit, Arrange, Seam, and Verify multi-panel 3D garments
with zero hardcoded sewing scripts and zero external Python dependencies.

Supports:
  - Streamable HTTP MCP (`/mcp`, `/health`, `/artifacts/<workspace_id>/<run_id>/<file>`)
  - Standard MCP stdio (`--transport stdio`)
"""

import argparse
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
from blame import diagnose_5way_blame
from design_spec import (
    DESIGN_SPEC_MCP_TOOLS,
    analyze_design_image,
    create_design_spec,
    load_and_compile_design_spec,
    validate_design_spec,
)
from pattern_export import export_production_pattern
from pattern_io import load_pattern_file
from workspace import WorkspaceStore


SERVER_INFO = {
    "name": "blender-tailor-mcp",
    "version": "0.9.0",
}
FABRIC_ENUM = [
    "cotton_jersey", "woven_cotton", "silk_charmeuse", "denim",
    "stretch_velvet", "floral_lace", "chiffon", "sateen", "french_terry", "wool_melton",
]
PROTOCOL_VERSION = "2025-03-26"

ENGINE_PATH = os.path.join(BASE_DIR, "engine.py")
COMPARE_PATH = os.path.join(BASE_DIR, "design_compare.py")
DEFAULT_WORK_DIR = os.environ.get("BLENDER_TAILOR_WORKDIR", os.path.expanduser("~/.local/share/blender-tailor-mcp/workspaces"))
DEFAULT_BLENDER_BIN = os.environ.get("BLENDER_BIN", os.path.expanduser("~/.local/bin/blender"))


TOOLS = [
    {
        "name": "get_capabilities",
        "description": "Return Blender version, fabric presets, supported 2D formats, and the Build/Edit/Arrange/Seam/Verify tool workflow.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "import_pattern_preview",
        "description": "Parse a FreeSewing-compatible SVG or ASCII DXF file and preview detected 2D panels and dimensions (mm).",
        "inputSchema": {
            "type": "object",
            "properties": {"pattern_file": {"type": "string"}},
            "required": ["pattern_file"],
        },
    },
    {
        "name": "create_workspace",
        "description": "Create a new stateful 3D garment workbench session with avatar scale and fabric preset.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "garment"},
                "avatar": {"type": "object", "description": "{mesh_path?: '/abs/path/avatar.glb|.obj|.fbx', include_arms?: bool, torso_base_z_m?: float, width_scale, depth_scale, height_scale}"},
                "fabric_preset": {"type": "string", "enum": FABRIC_ENUM, "default": "cotton_jersey"},
                "fabric_overrides": {"type": "object"},
            },
        },
    },
    {
        "name": "get_workspace",
        "description": "Inspect the full current state of a workspace (panels, dimensions, 3D arrangements, seams, fabric, and past runs).",
        "inputSchema": {
            "type": "object",
            "properties": {"workspace_id": {"type": "string"}},
            "required": ["workspace_id"],
        },
    },
    {
        "name": "add_panel",
        "description": "Add a 2D garment panel (explicit points_mm polygon or preset_shape: tunic|sleeve|collar) to a workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "panel_id": {"type": "string"},
                "points_mm": {"type": "array", "description": "List of [x_mm, y_mm] 2D polygon vertices."},
                "preset_shape": {"type": "string", "enum": ["tunic", "sleeve", "collar"]},
                "grid_x": {"type": "integer", "default": 22},
                "grid_z": {"type": "integer", "default": 26},
                "flip_normal": {"type": "boolean", "default": False},
                "arrangement": {"type": "object", "description": "{location_m:[x,y,z], rotation_deg:[rx,ry,rz], wrap_cylinder:{radius_m,axis,axis_from_to,seam_dir}}"},
                "color": {"type": "array", "description": "Optional linear RGBA [r,g,b,a] in 0..1 (e.g. DesignSpec blender_rgba_linear)."},
                "fabric_preset": {"type": "string", "enum": FABRIC_ENUM, "description": "Optional per-panel fabric preset override (e.g. floral_lace trim on stretch_velvet bodice)."},
            },
            "required": ["workspace_id", "panel_id"],
        },
    },
    {
        "name": "import_pattern_panels",
        "description": "Import all 2D panels from a FreeSewing SVG or ASCII DXF file directly into a workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "pattern_file": {"type": "string"},
                "z_top_m": {"type": "number", "default": 0.67},
                "y_offset_m": {"type": "number", "default": 0.145},
            },
            "required": ["workspace_id", "pattern_file"],
        },
    },
    {
        "name": "edit_panel",
        "description": "Edit an existing 2D panel in-place: add horizontal/vertical ease (ease_x_mm, ease_y_mm), scale, replace polygon points, or refine mesh density.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "panel_id": {"type": "string"},
                "scale_x": {"type": "number"},
                "scale_y": {"type": "number"},
                "ease_x_mm": {"type": "number", "description": "Positive adds width ease in mm; negative tightens."},
                "ease_y_mm": {"type": "number", "description": "Positive adds length in mm; negative shortens."},
                "replace_points_mm": {"type": "array"},
                "grid_x": {"type": "integer"},
                "grid_z": {"type": "integer"},
                "flip_normal": {"type": "boolean"},
                "color": {"type": "array"},
                "fabric_preset": {"type": "string", "enum": FABRIC_ENUM},
            },
            "required": ["workspace_id", "panel_id"],
        },
    },
    {
        "name": "remove_panel",
        "description": "Remove a panel and any seams attached to it from a workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "panel_id": {"type": "string"},
            },
            "required": ["workspace_id", "panel_id"],
        },
    },
    {
        "name": "arrange_panel",
        "description": "Position, rotate, or cylindrically wrap a panel in 3D space around the avatar before simulation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "panel_id": {"type": "string"},
                "location_m": {"type": "array", "description": "[x, y, z] in meters"},
                "rotation_deg": {"type": "array", "description": "[rx, ry, rz] Euler XYZ in degrees"},
                "wrap_cylinder": {"type": "object", "description": "{radius_m: float, axis: 'z'|'x'} or null"},
            },
            "required": ["workspace_id", "panel_id"],
        },
    },
    {
        "name": "add_seam",
        "description": "Create or update a sewing spring connection between any two panel boundary edges and normalized arc ranges [0.0..1.0].",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "seam_id": {"type": "string"},
                "panel_a": {"type": "string"},
                "edge_a": {"type": "string", "enum": ["top", "bottom", "left", "right"]},
                "range_a": {"type": "array", "description": "[u0, u1] in 0..1", "default": [0.0, 1.0]},
                "panel_b": {"type": "string"},
                "edge_b": {"type": "string", "enum": ["top", "bottom", "left", "right"]},
                "range_b": {"type": "array", "description": "[v0, v1] in 0..1", "default": [0.0, 1.0]},
                "reverse": {"type": "boolean", "default": False},
                "samples": {"type": "integer", "default": 14},
                "sewing_force_max": {"type": "number", "default": 14.0},
                "shrink_factor": {"type": "number", "default": 1.0, "description": "Elastic shrinkage ratio (0.35..1.0, e.g. 0.65 from DesignSpec elastic_ratio) for ruching/smocking."},
            },
            "required": ["workspace_id", "seam_id", "panel_a", "edge_a", "panel_b", "edge_b"],
        },
    },
    {
        "name": "remove_seam",
        "description": "Remove a seam connection from a workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "seam_id": {"type": "string"},
            },
            "required": ["workspace_id", "seam_id"],
        },
    },
    {
        "name": "list_arrange_points",
        "description": "List named anatomical 3D arrangement points on the avatar (torso_front, torso_back, left_arm_sleeve, right_arm_sleeve, neck_collar) with wrap radii and inward seam orientations.",
        "inputSchema": {
            "type": "object",
            "properties": {"workspace_id": {"type": "string"}},
            "required": ["workspace_id"],
        },
    },
    {
        "name": "arrange_panel_to_point",
        "description": "Snap a panel to a named anatomical arrangement point (e.g. left_arm_sleeve) with automatic inward-facing seam orientation and cylindrical wrap.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "panel_id": {"type": "string"},
                "point_id": {"type": "string"},
                "z_offset_m": {"type": "number", "default": 0.0},
                "y_offset_m": {"type": "number", "default": 0.0},
                "radius_override_m": {"type": "number"},
            },
            "required": ["workspace_id", "panel_id", "point_id"],
        },
    },
    {
        "name": "get_seam_lengths",
        "description": "Pre-check exact 2D rest seam edge lengths (mm) and gathering/ease ratios for every seam in a workspace before simulation.",
        "inputSchema": {
            "type": "object",
            "properties": {"workspace_id": {"type": "string"}},
            "required": ["workspace_id"],
        },
    },
    {
        "name": "set_avatar_measurements",
        "description": (
            "Parametrically morph ANY avatar (procedural or external .glb/.obj/.fbx) to exact human body measurements in cm "
            "(height_cm, neck_cm, shoulder_width_cm, bust_cm, under_bust_cm, waist_cm, hip_cm) or a standard size_preset (XS..XXL)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "size_preset": {"type": "string", "enum": ["XS", "S", "M", "L", "XL", "XXL"]},
                "measurements_cm": {
                    "type": "object",
                    "description": "Exact body measurements in cm: {height_cm, neck_cm, shoulder_width_cm, bust_cm, under_bust_cm, waist_cm, hip_cm}.",
                },
                "mesh_path": {"type": "string", "description": "Optional external avatar .glb/.obj/.fbx path."},
            },
            "required": ["workspace_id"],
        },
    },
    {
        "name": "set_fabric",
        "description": "Change fabric preset or tune physical parameters (Young's modulus, thickness, mass, bending stiffness, pass/fail limits).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "fabric_preset": {"type": "string", "enum": FABRIC_ENUM},
                "fabric_overrides": {"type": "object"},
            },
            "required": ["workspace_id"],
        },
    },
    {
        "name": "simulate_and_verify",
        "description": (
            "Compile the workspace into headless Blender, run cloth + sewing simulation, and return all 4 verification pillars "
            "(Strain/Stress/Pressure maps, Seaming/Fitness, Design renders/proportions, Surface-Tension Wrinkles) plus optimization_hints."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "frames": {"type": "integer", "default": 60, "minimum": 10, "maximum": 180},
                "samples": {"type": "integer", "default": 20, "minimum": 4, "maximum": 128},
                "resolution": {"type": "integer", "default": 512, "minimum": 256, "maximum": 1024},
            },
            "required": ["workspace_id"],
        },
    },
    {
        "name": "compare_with_design_image",
        "description": "Compare a workspace verification run against a conceptual design image (silhouette IoU, aspect ratio delta, CIE76 Delta-E, 3-panel PNG).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "run_id": {"type": "string", "description": "Optional run_id; defaults to latest run in the workspace."},
                "design_image_path": {"type": "string"},
            },
            "required": ["workspace_id", "design_image_path"],
        },
    },
    {
        "name": "diagnose_and_blame",
        "description": (
            "Run deterministic 5-way root-cause blame attribution across [specs, pattern, seaming, arrangement, fabric] "
            "using a workspace's 4-pillar verification report, seam lengths, and optional design comparison. "
            "Returns primary_blame, ranked findings, disambiguation rationale, and exact MCP tool calls to fix the root cause."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "run_id": {"type": "string", "description": "Optional run_id; defaults to latest run in the workspace."},
            },
            "required": ["workspace_id"],
        },
    },
    {
        "name": "export_production_pattern",
        "description": (
            "Export factory-ready 2D patterns from a workspace: industry-standard ASCII AAMA-DXF "
            "(layers: 1=cut boundary with seam allowance, 8=net sewline, 7=grainline, 4=notches, 19=labels) "
            "plus 1:1 mm production SVG."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "seam_allowance_mm": {"type": "number", "default": 10.0},
                "base_name": {"type": "string"},
            },
            "required": ["workspace_id"],
        },
    },
] + DESIGN_SPEC_MCP_TOOLS


def get_blender_version(blender_bin):
    try:
        out = subprocess.check_output([blender_bin, "--background", "--version"], text=True, timeout=15)
        return out.splitlines()[0].strip() if out.splitlines() else "unknown"
    except Exception as exc:
        return f"unavailable: {exc}"


def run_simulate_and_verify(store, args, blender_bin, base_url=None):
    ws_id = args["workspace_id"]
    ws = store.load(ws_id)
    if not ws["panels"]:
        raise ValueError("Workspace has no panels. Call add_panel or import_pattern_panels first.")

    run_id = f"run_{len(ws['runs']) + 1:02d}_{uuid.uuid4().hex[:6]}"
    run_dir = os.path.join(store.work_dir, os.path.basename(ws_id), run_id)
    os.makedirs(run_dir, exist_ok=True)

    job_payload = {
        "workspace": ws,
        "frames": int(args.get("frames", 60)),
        "samples": int(args.get("samples", 20)),
        "resolution": int(args.get("resolution", 512)),
    }
    job_path = os.path.join(run_dir, "job.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job_payload, f, indent=2)

    cmd = [
        blender_bin, "--background", "--python-exit-code", "1",
        "--python", ENGINE_PATH, "--", "--job", job_path, "--out", run_dir,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"Blender exited with code {proc.returncode}: {(proc.stderr or proc.stdout)[-1200:]}")

    report_path = os.path.join(run_dir, "report.json")
    with open(report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    report["run_id"] = run_id
    if base_url:
        report["artifact_urls"] = {
            k: f"{base_url.rstrip('/')}/artifacts/{ws_id}/{run_id}/{os.path.basename(v)}"
            for k, v in report.get("artifacts", {}).items()
        }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    store.record_run(
        ws_id,
        {
            "run_id": run_id,
            "overall_pass": report["overall_pass"],
            "strain_p95": report["pillar_1_physics_limitation"]["strain_pct"]["p95"],
            "mean_seam_gap_mm": report["pillar_2_fitness_seaming_limitation"]["overall_mean_seam_gap_mm"],
            "wrinkle_index_p95": report["pillar_4_surface_tension_wrinkle"]["wrinkle_index_p95"],
            "total_seconds": report["timing_seconds"]["total"],
        },
    )
    return report


def run_compare_with_design_image(store, args, blender_bin, base_url=None):
    ws_id = os.path.basename(str(args["workspace_id"]))
    ws = store.load(ws_id)
    run_id = args.get("run_id") or (ws["runs"][-1]["run_id"] if ws["runs"] else None)
    if not run_id:
        raise ValueError("No simulation runs found in workspace. Call simulate_and_verify first.")
    run_dir = os.path.join(store.work_dir, ws_id, os.path.basename(run_id))
    render_path = os.path.join(run_dir, "render_front.png")
    sil_path = os.path.join(run_dir, "render_silhouette.png")
    design_path = str(args["design_image_path"])

    cmd = [
        blender_bin, "--background", "--python-exit-code", "1",
        "--python", COMPARE_PATH, "--",
        "--design", design_path, "--render", render_path, "--silhouette", sil_path, "--out", run_dir,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"Design comparison failed: {(proc.stderr or proc.stdout)[-1000:]}")

    with open(os.path.join(run_dir, "design_comparison.json"), "r", encoding="utf-8") as f:
        res = json.load(f)
    res["workspace_id"] = ws_id
    res["run_id"] = run_id
    if base_url:
        res["comparison_sheet_url"] = f"{base_url.rstrip('/')}/artifacts/{ws_id}/{run_id}/design_comparison.png"
    return res


def handle_mcp_request(req, store, blender_bin, base_url=None):
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO},
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        a = params.get("arguments") or {}
        try:
            if name == "get_capabilities":
                data = {
                    "server": SERVER_INFO,
                    "blender_version": get_blender_version(blender_bin),
                    "workflow": (
                        "analyze_design_image -> create_design_spec -> compile_design_spec -> create_workspace "
                        "-> add_panel/import_pattern_panels -> list_arrange_points -> arrange_panel_to_point "
                        "-> add_seam -> get_seam_lengths -> simulate_and_verify -> compare_with_design_image -> diagnose_and_blame"
                    ),
                    "avatar_formats": ["procedural", "glb", "gltf", "obj", "fbx"],
                    "fabric_presets": FABRIC_ENUM,
                    "tools": [t["name"] for t in TOOLS],
                }
            elif name == "import_pattern_preview":
                panels = load_pattern_file(a["pattern_file"])
                data = {
                    "pattern_file": a["pattern_file"],
                    "panel_count": len(panels),
                    "panels": [
                        {"name": p["name"], "side": p["side"], "width_mm": p["width_mm"], "height_mm": p["height_mm"], "vertex_count": p["vertex_count"]}
                        for p in panels
                    ],
                }
            elif name == "create_workspace":
                data = store.create(
                    name=a.get("name", "garment"),
                    avatar=a.get("avatar"),
                    fabric_preset=a.get("fabric_preset", "cotton_jersey"),
                    fabric_overrides=a.get("fabric_overrides"),
                )
            elif name == "get_workspace":
                data = store.load(a["workspace_id"])
            elif name == "add_panel":
                data = store.add_panel(
                    workspace_id=a["workspace_id"],
                    panel_id=a["panel_id"],
                    points_mm=a.get("points_mm"),
                    preset_shape=a.get("preset_shape"),
                    grid_x=a.get("grid_x", 22),
                    grid_z=a.get("grid_z", 26),
                    flip_normal=a.get("flip_normal", False),
                    arrangement=a.get("arrangement"),
                    color=a.get("color"),
                    fabric_preset=a.get("fabric_preset"),
                )
            elif name == "import_pattern_panels":
                data = store.import_pattern_panels(
                    workspace_id=a["workspace_id"],
                    pattern_file=a["pattern_file"],
                    z_top_m=a.get("z_top_m", 0.67),
                    y_offset_m=a.get("y_offset_m", 0.145),
                )
            elif name == "edit_panel":
                data = store.edit_panel(
                    workspace_id=a["workspace_id"],
                    panel_id=a["panel_id"],
                    scale_x=a.get("scale_x"),
                    scale_y=a.get("scale_y"),
                    ease_x_mm=a.get("ease_x_mm"),
                    ease_y_mm=a.get("ease_y_mm"),
                    replace_points_mm=a.get("replace_points_mm"),
                    grid_x=a.get("grid_x"),
                    grid_z=a.get("grid_z"),
                    flip_normal=a.get("flip_normal"),
                    color=a.get("color"),
                    fabric_preset=a.get("fabric_preset"),
                )
            elif name == "remove_panel":
                data = store.remove_panel(a["workspace_id"], a["panel_id"])
            elif name == "arrange_panel":
                data = store.arrange_panel(
                    workspace_id=a["workspace_id"],
                    panel_id=a["panel_id"],
                    location_m=a.get("location_m"),
                    rotation_deg=a.get("rotation_deg"),
                    wrap_cylinder=a.get("wrap_cylinder"),
                )
            elif name == "add_seam":
                data = store.add_seam(
                    workspace_id=a["workspace_id"],
                    seam_id=a["seam_id"],
                    panel_a=a["panel_a"],
                    edge_a=a["edge_a"],
                    panel_b=a["panel_b"],
                    edge_b=a["edge_b"],
                    range_a=a.get("range_a"),
                    range_b=a.get("range_b"),
                    reverse=a.get("reverse", False),
                    samples=a.get("samples", 14),
                    sewing_force_max=a.get("sewing_force_max", 14.0),
                    shrink_factor=a.get("shrink_factor", 1.0),
                )
            elif name == "remove_seam":
                data = store.remove_seam(a["workspace_id"], a["seam_id"])
            elif name == "list_arrange_points":
                data = store.list_arrange_points(a["workspace_id"])
            elif name == "arrange_panel_to_point":
                data = store.arrange_panel_to_point(
                    workspace_id=a["workspace_id"],
                    panel_id=a["panel_id"],
                    point_id=a["point_id"],
                    z_offset_m=a.get("z_offset_m", 0.0),
                    y_offset_m=a.get("y_offset_m", 0.0),
                    radius_override_m=a.get("radius_override_m"),
                )
            elif name == "get_seam_lengths":
                data = store.get_seam_lengths(a["workspace_id"])
            elif name == "set_avatar_measurements":
                data = store.set_avatar_measurements(
                    workspace_id=a["workspace_id"],
                    size_preset=a.get("size_preset"),
                    measurements_cm=a.get("measurements_cm"),
                    mesh_path=a.get("mesh_path"),
                )
            elif name == "set_fabric":
                data = store.set_fabric(
                    workspace_id=a["workspace_id"],
                    fabric_preset=a.get("fabric_preset"),
                    fabric_overrides=a.get("fabric_overrides"),
                )
            elif name == "simulate_and_verify":
                data = run_simulate_and_verify(store, a, blender_bin, base_url=base_url)
            elif name == "compare_with_design_image":
                data = run_compare_with_design_image(store, a, blender_bin, base_url=base_url)
            elif name == "diagnose_and_blame":
                ws_id = os.path.basename(str(a["workspace_id"]))
                ws = store.load(ws_id)
                run_id = a.get("run_id") or (ws["runs"][-1]["run_id"] if ws["runs"] else None)
                if not run_id:
                    raise ValueError("No simulation runs found in workspace. Call simulate_and_verify first.")
                run_dir = os.path.join(store.work_dir, ws_id, os.path.basename(run_id))
                with open(os.path.join(run_dir, "report.json"), "r", encoding="utf-8") as f:
                    rep = json.load(f)
                cmp_path = os.path.join(run_dir, "design_comparison.json")
                cmp_data = json.load(open(cmp_path, "r", encoding="utf-8")) if os.path.isfile(cmp_path) else None
                seam_lens = store.get_seam_lengths(ws_id)["seam_lengths"]
                data = diagnose_5way_blame(ws, rep, seam_lengths=seam_lens, design_comparison=cmp_data)
                data["workspace_id"] = ws_id
                data["run_id"] = run_id
            elif name == "analyze_design_image":
                data = analyze_design_image(
                    image_path=a["image_path"],
                    size_preset=a.get("size_preset", "M"),
                    garment_category=a.get("garment_category", "blouse"),
                )
            elif name == "create_design_spec":
                ws_id = a.get("workspace_id")
                out_path = a.get("output_path")
                if not out_path and ws_id:
                    out_path = os.path.join(store.work_dir, os.path.basename(str(ws_id)), "design_spec.json")
                data = create_design_spec(a["spec"], output_path=out_path)
                if ws_id:
                    spec_file = (data.get("saved_files") or {}).get("design_spec_json")
                    store.attach_design_spec(ws_id, data["spec"], spec_path=spec_file)
                    data["attached_workspace_id"] = ws_id
            elif name == "validate_design_spec":
                target = a.get("spec_path") if a.get("spec_path") else a.get("spec")
                if target is None:
                    raise ValueError("Provide either 'spec_path' or 'spec'.")
                data = validate_design_spec(target)
            elif name == "compile_design_spec":
                target = a.get("spec_path") if a.get("spec_path") else a.get("spec")
                if target is None:
                    raise ValueError("Provide either 'spec_path' or 'spec'.")
                data = load_and_compile_design_spec(target)
                ws_id = a.get("workspace_id")
                if ws_id and a.get("apply_to_workspace"):
                    bp = data["blender_tailor_plan"]
                    store.set_avatar_measurements(
                        workspace_id=ws_id,
                        size_preset=bp["set_avatar_measurements"]["size_preset"],
                        measurements_cm=bp["set_avatar_measurements"]["measurements_cm"],
                    )
                    store.set_fabric(
                        workspace_id=ws_id,
                        fabric_preset=bp["create_workspace"]["fabric_preset"],
                    )
                    spec_obj = validate_design_spec(target)["spec"]
                    store.attach_design_spec(ws_id, spec_obj, spec_path=a.get("spec_path"))
                    data["applied_to_workspace_id"] = ws_id
            elif name == "export_production_pattern":
                ws_id = os.path.basename(str(a["workspace_id"]))
                ws = store.load(ws_id)
                out_dir = os.path.join(store.work_dir, ws_id, "production_pattern")
                data = export_production_pattern(
                    ws,
                    out_dir=out_dir,
                    seam_allowance_mm=float(a.get("seam_allowance_mm", 10.0)),
                    base_name=a.get("base_name"),
                )
                data["workspace_id"] = ws_id
                if base_url:
                    data["dxf_url"] = f"{base_url.rstrip('/')}/artifacts/{ws_id}/production_pattern/{os.path.basename(data['dxf_path'])}"
                    data["svg_url"] = f"{base_url.rstrip('/')}/artifacts/{ws_id}/production_pattern/{os.path.basename(data['svg_path'])}"
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
                    "structuredContent": data,
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
            }

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio(store, blender_bin):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle_mcp_request(json.loads(line), store, blender_bin, base_url=None)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def run_http(host, port, store, blender_bin):
    sessions = set()
    lock = threading.Lock()

    class MCPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write(f"[blender-tailor-mcp] {self.address_string()} - {fmt % args}\n")

        def _send_json(self, code, payload, extra_headers=None):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"status": "ok", "server": SERVER_INFO, "blender": get_blender_version(blender_bin)})
                return
            if parsed.path.startswith("/artifacts/"):
                parts = parsed.path.split("/")
                if len(parts) == 5:
                    fpath = os.path.join(store.work_dir, os.path.basename(parts[2]), os.path.basename(parts[3]), os.path.basename(parts[4]))
                    if os.path.isfile(fpath):
                        ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
                        with open(fpath, "rb") as f:
                            data = f.read()
                        self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self._send_json(404, {"error": "artifact_not_found"})
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/mcp":
                self._send_json(404, {"error": "use /mcp"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            host_hdr = self.headers.get("Host") or f"{host}:{port}"
            scheme = self.headers.get("X-Forwarded-Proto", "http")
            base_url = f"{scheme}://{host_hdr}"

            extra = {}
            if req.get("method") == "initialize":
                sid = uuid.uuid4().hex
                with lock:
                    sessions.add(sid)
                extra["Mcp-Session-Id"] = sid
            elif self.headers.get("Mcp-Session-Id"):
                extra["Mcp-Session-Id"] = self.headers.get("Mcp-Session-Id")

            resp = handle_mcp_request(req, store, blender_bin, base_url=base_url)
            if resp is None:
                self.send_response(202)
                self.end_headers()
                return
            self._send_json(200, resp, extra_headers=extra)

    server = ThreadingHTTPServer((host, port), MCPHandler)
    sys.stderr.write(f"[blender-tailor-mcp] Listening on http://{host}:{port}/mcp\n")
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="blender-tailor-mcp: Stateful Headless Blender Garment Workbench MCP")
    parser.add_argument("--transport", choices=["http", "stdio"], default="http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=57381)
    parser.add_argument("--blender", default=DEFAULT_BLENDER_BIN)
    parser.add_argument("--workdir", default=DEFAULT_WORK_DIR)
    args = parser.parse_args()

    store = WorkspaceStore(args.workdir)
    if args.transport == "stdio":
        run_stdio(store, args.blender)
    else:
        run_http(args.host, args.port, store, args.blender)


if __name__ == "__main__":
    main()
