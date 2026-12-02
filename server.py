#!/usr/bin/env python3
"""blender-tailor-mcp: Standalone, project-agnostic headless Blender Garment MCP Server.

Supports both:
  1. Streamable HTTP MCP (`/mcp`) + artifact download (`/artifacts/<job_id>/<file>`) + `/health`
  2. Standard MCP stdio (`--transport stdio`) for local agent clients

Zero external Python dependencies (pure Python 3 stdlib).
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
from pattern_io import load_pattern_file


SERVER_INFO = {
    "name": "blender-tailor-mcp",
    "version": "0.2.0",
}
PROTOCOL_VERSION = "2025-03-26"

ENGINE_PATH = os.path.join(BASE_DIR, "engine.py")
COMPARE_PATH = os.path.join(BASE_DIR, "design_compare.py")
DEFAULT_WORK_DIR = os.environ.get("BLENDER_TAILOR_WORKDIR", os.path.expanduser("~/.local/share/blender-tailor-mcp/jobs"))
DEFAULT_BLENDER_BIN = os.environ.get("BLENDER_BIN", os.path.expanduser("~/.local/bin/blender"))


TOOLS = [
    {
        "name": "get_capabilities",
        "description": (
            "Return Blender version, fabric presets, supported 2D pattern formats (SVG/DXF/JSON), "
            "and the 4-pillar garment verification capabilities."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "import_pattern_preview",
        "description": (
            "Parse a FreeSewing-compatible SVG or ASCII DXF 2D garment pattern file and return "
            "detected panels, side assignment (front/back), dimensions in mm, and vertex counts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern_file": {"type": "string", "description": "Absolute path to an .svg or .dxf pattern file."},
            },
            "required": ["pattern_file"],
        },
    },
    {
        "name": "run_garment_verification",
        "description": (
            "Run headless Blender 2D-to-3D garment sewing & cloth simulation and compute all 4 verification pillars: "
            "(1) Strain, Stress, and Fit Pressure maps; "
            "(2) Seaming closure, arrangement symmetry, and anatomical ease/penetration checks; "
            "(3) Multi-angle studio renders and silhouette proportions; "
            "(4) Shadow-independent wrinkle verification using principal membrane surface tension (T1, T2) and curvature."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_name": {"type": "string"},
                "pattern_file": {"type": "string", "description": "Optional path to .svg or .dxf 2D pattern file."},
                "panels": {"type": "array", "description": "Optional inline 2D panels [{name, side, points_mm}]."},
                "fabric_preset": {
                    "type": "string",
                    "enum": ["cotton_jersey", "woven_cotton", "silk_charmeuse", "denim"],
                    "default": "cotton_jersey",
                },
                "fabric_overrides": {"type": "object"},
                "pattern": {"type": "object"},
                "avatar": {"type": "object"},
                "frames": {"type": "integer", "default": 60, "minimum": 10, "maximum": 180},
                "samples": {"type": "integer", "default": 20, "minimum": 4, "maximum": 128},
                "resolution": {"type": "integer", "default": 512, "minimum": 256, "maximum": 1024},
            },
        },
    },
    {
        "name": "compare_with_design_image",
        "description": (
            "Compare a completed job's draped avatar render & silhouette against a conceptual design image. "
            "Returns silhouette IoU, aspect ratio delta, dominant color CIE76 Delta-E, and a 3-panel comparison PNG."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "design_image_path": {"type": "string", "description": "Absolute path to the conceptual design PNG/JPG."},
            },
            "required": ["job_id", "design_image_path"],
        },
    },
    {
        "name": "get_job_report",
        "description": "Read back the structured 4-pillar verification report and artifact paths/URLs for a completed job_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "list_jobs",
        "description": "List recent garment verification jobs stored by this MCP server.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
]


def get_blender_version(blender_bin):
    try:
        out = subprocess.check_output([blender_bin, "--background", "--version"], text=True, timeout=15)
        return out.splitlines()[0].strip() if out.splitlines() else "unknown"
    except Exception as exc:
        return f"unavailable: {exc}"


def tool_get_capabilities(blender_bin, work_dir):
    return {
        "server": SERVER_INFO,
        "blender_bin": blender_bin,
        "blender_version": get_blender_version(blender_bin),
        "work_dir": work_dir,
        "pattern_formats": ["svg", "dxf", "inline_json", "parametric_presets"],
        "fabric_presets": ["cotton_jersey", "woven_cotton", "silk_charmeuse", "denim"],
        "verification_pillars": {
            "pillar_1_physics": ["map_strain.png", "map_stress.png", "map_pressure.png"],
            "pillar_2_fitness": ["seam_groups", "left_right_symmetry_offset_mm", "anatomical_slice_ease", "penetration_vertices_gt_2mm"],
            "pillar_3_design": ["render_front.png", "render_34.png", "render_back.png", "render_silhouette.png", "compare_with_design_image"],
            "pillar_4_wrinkle_surface_tension": ["map_surface_tension_wrinkle.png", "taut_smooth_pct", "tension_field_wrinkle_pct", "slack_gravity_fold_pct", "wrinkle_index_p95"],
        },
    }


def tool_import_pattern_preview(args):
    path = args["pattern_file"]
    panels = load_pattern_file(path)
    return {
        "pattern_file": path,
        "panel_count": len(panels),
        "panels": [
            {
                "name": p["name"],
                "side": p["side"],
                "width_mm": p["width_mm"],
                "height_mm": p["height_mm"],
                "vertex_count": p["vertex_count"],
            }
            for p in panels
        ],
    }


def tool_run_garment_verification(args, blender_bin, work_dir, base_url=None):
    os.makedirs(work_dir, exist_ok=True)
    job_id = f"job_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    job_dir = os.path.join(work_dir, job_id)
    os.makedirs(job_dir, exist_ok=True)

    job_spec_path = os.path.join(job_dir, "job.json")
    with open(job_spec_path, "w", encoding="utf-8") as f:
        json.dump(args or {}, f, indent=2)

    cmd = [
        blender_bin, "--background", "--python-exit-code", "1",
        "--python", ENGINE_PATH, "--", "--job", job_spec_path, "--out", job_dir,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"Blender exited with code {proc.returncode}: {(proc.stderr or proc.stdout)[-1200:]}")

    report_path = os.path.join(job_dir, "report.json")
    with open(report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    report["job_id"] = job_id
    if base_url:
        report["artifact_urls"] = {
            k: f"{base_url.rstrip('/')}/artifacts/{job_id}/{os.path.basename(v)}"
            for k, v in report.get("artifacts", {}).items()
        }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return report


def tool_compare_with_design_image(args, blender_bin, work_dir, base_url=None):
    job_id = os.path.basename(str(args["job_id"]))
    design_path = str(args["design_image_path"])
    job_dir = os.path.join(work_dir, job_id)
    render_path = os.path.join(job_dir, "render_front.png")
    sil_path = os.path.join(job_dir, "render_silhouette.png")
    if not os.path.isfile(render_path) or not os.path.isfile(sil_path):
        raise FileNotFoundError(f"Render artifacts not found for {job_id}")
    if not os.path.isfile(design_path):
        raise FileNotFoundError(f"Design image not found: {design_path}")

    cmd = [
        blender_bin, "--background", "--python-exit-code", "1",
        "--python", COMPARE_PATH, "--",
        "--design", design_path, "--render", render_path, "--silhouette", sil_path, "--out", job_dir,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"Design comparison failed: {(proc.stderr or proc.stdout)[-1000:]}")

    with open(os.path.join(job_dir, "design_comparison.json"), "r", encoding="utf-8") as f:
        result = json.load(f)
    result["job_id"] = job_id
    if base_url:
        result["comparison_sheet_url"] = f"{base_url.rstrip('/')}/artifacts/{job_id}/design_comparison.png"
    return result


def tool_get_job_report(args, work_dir):
    job_id = os.path.basename(str(args["job_id"]))
    report_path = os.path.join(work_dir, job_id, "report.json")
    if not os.path.isfile(report_path):
        raise FileNotFoundError(f"Job report not found for {job_id}")
    with open(report_path, "r", encoding="utf-8") as f:
        return json.load(f)


def tool_list_jobs(args, work_dir):
    limit = int((args or {}).get("limit", 20))
    if not os.path.isdir(work_dir):
        return {"jobs": []}
    jobs = []
    for entry in sorted(os.listdir(work_dir), reverse=True)[:limit]:
        rp = os.path.join(work_dir, entry, "report.json")
        if os.path.isfile(rp):
            with open(rp, "r", encoding="utf-8") as f:
                r = json.load(f)
            jobs.append({
                "job_id": entry,
                "overall_pass": r.get("overall_pass"),
                "fabric_preset": r.get("pillar_1_physics_limitation", {}).get("fabric_preset"),
                "total_seconds": r.get("timing_seconds", {}).get("total"),
            })
    return {"jobs": jobs}


def handle_mcp_request(req, blender_bin, work_dir, base_url=None):
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name == "get_capabilities":
                data = tool_get_capabilities(blender_bin, work_dir)
            elif name == "import_pattern_preview":
                data = tool_import_pattern_preview(arguments)
            elif name == "run_garment_verification":
                data = tool_run_garment_verification(arguments, blender_bin, work_dir, base_url=base_url)
            elif name == "compare_with_design_image":
                data = tool_compare_with_design_image(arguments, blender_bin, work_dir, base_url=base_url)
            elif name == "get_job_report":
                data = tool_get_job_report(arguments, work_dir)
            elif name == "list_jobs":
                data = tool_list_jobs(arguments, work_dir)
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


def run_stdio(blender_bin, work_dir):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle_mcp_request(json.loads(line), blender_bin, work_dir, base_url=None)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def run_http(host, port, blender_bin, work_dir):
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
                if len(parts) == 4:
                    fpath = os.path.join(work_dir, os.path.basename(parts[2]), os.path.basename(parts[3]))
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

            resp = handle_mcp_request(req, blender_bin, work_dir, base_url=base_url)
            if resp is None:
                self.send_response(202)
                self.end_headers()
                return
            self._send_json(200, resp, extra_headers=extra)

    server = ThreadingHTTPServer((host, port), MCPHandler)
    sys.stderr.write(f"[blender-tailor-mcp] Listening on http://{host}:{port}/mcp\n")
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="blender-tailor-mcp: Headless Blender Garment Verification MCP Server")
    parser.add_argument("--transport", choices=["http", "stdio"], default="http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=57381)
    parser.add_argument("--blender", default=DEFAULT_BLENDER_BIN)
    parser.add_argument("--workdir", default=DEFAULT_WORK_DIR)
    args = parser.parse_args()

    if args.transport == "stdio":
        run_stdio(args.blender, args.workdir)
    else:
        run_http(args.host, args.port, args.blender, args.workdir)


if __name__ == "__main__":
    main()
