---
name: verify
description: Runtime verification skill for blender-tailor-mcp. Starts the MCP server (HTTP and stdio), exercises changed branches and all 4 garment verification pillars with real headless Blender execution, inspects quantitative + visual evidence, and issues a PASS/FAIL/BLOCKED verdict.
---

# Verify `blender-tailor-mcp`

Verification means **runtime observation**, not static code reading. Never assume a change works from reading the diff alone. Start the real server, drive the real MCP endpoints, run headless Blender, inspect the actual JSON metrics and rendered maps, and report a clear verdict.

## 1. Diff, Claim, and Plan

Before running commands:
1. Run `git status -sb` and `git diff --stat` to identify what changed.
2. State the **Claim** (what the change is supposed to do) and the **Inference** (what observable runtime behavior must now be true).
3. Pick the smallest verification tier that hits every changed code path:
   - **Tier A (Fast / No Blender required):** `pattern_io.py`, MCP JSON-RPC routing, `stdio` transport, `import_pattern_preview`, `/health`.
   - **Tier B (Full 4-Pillar Runtime — requires Blender 4.2+):** `engine.py`, `design_compare.py`, `run_garment_verification`, `compare_with_design_image`, `/artifacts/<job_id>/*`.

## 2. Tier A: CLI & `stdio` MCP Verification

The handle is direct invocation. The evidence is stdout, stderr, and exit code.

```bash
# Syntax check all modules
python3 -m py_compile server.py engine.py pattern_io.py design_compare.py

# Verify SVG parser directly on bundled FreeSewing-style sample
python3 -c "import json, pattern_io; print(json.dumps(pattern_io.load_pattern_file('examples/sample_tunic.svg'), indent=2))"

# Verify stdio MCP transport (initialize -> tools/list -> import_pattern_preview)
printf '%s\n%s\n%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"verify","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"import_pattern_preview\",\"arguments\":{\"pattern_file\":\"$(pwd)/examples/sample_tunic.svg\"}}}" \
  | python3 server.py --transport stdio
```

Expected:
- Exit code `0` on all commands.
- `tools/list` returns all 6 tools (`get_capabilities`, `import_pattern_preview`, `run_garment_verification`, `compare_with_design_image`, `get_job_report`, `list_jobs`).
- `import_pattern_preview` detects 2 panels (`fs-part-front` and `fs-part-back`, `430.0 x 580.0 mm`).

## 3. Tier B: Live HTTP MCP Lifecycle & 4-Pillar Runtime Verification

The handle is `curl` / Python HTTP client against a live background `server.py`. The evidence is HTTP status, `Mcp-Session-Id` header, JSON report metrics, and rendered PNG maps.

### Local Blender Check (or Boat Fallback)

Check if `blender` is available locally (`~/.local/bin/blender` or `which blender`).
If local `blender` is unavailable and `boat` CLI is installed, run the same verification inside a temporary sandbox from `blender-4-2-mcp` (`boat new --from blender-4-2-mcp`) and stop the sandbox when finished.

### Server Lifecycle & End-to-End Execution

```bash
TMP_WORK="$(mktemp -d)"
PORT=57391
BLENDER_BIN="${BLENDER_BIN:-$(command -v blender || echo "$HOME/.local/bin/blender")}"

python3 server.py --transport http --host 127.0.0.1 --port "$PORT" \
  --blender "$BLENDER_BIN" --workdir "$TMP_WORK" >"$TMP_WORK/server.log" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; rm -rf "$TMP_WORK"' EXIT

# Readiness poll
for i in $(seq 1 30); do
  curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null && break
  sleep 0.5
done

# 1) Health check
curl -sS "http://127.0.0.1:${PORT}/health"

# 2) Drive full MCP workflow (initialize -> run_garment_verification -> compare_with_design_image -> artifact download)
python3 - "$PORT" "$(pwd)/examples/sample_tunic.svg" <<'PY'
import json, sys, urllib.request

port, svg_path = sys.argv[1], sys.argv[2]
base = f"http://127.0.0.1:{port}"

def post(payload, sid=None):
    headers = {"Content-Type": "application/json"}
    if sid:
        headers["Mcp-Session-Id"] = sid
    req = urllib.request.Request(f"{base}/mcp", data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode()), r.headers.get("Mcp-Session-Id")

init_r, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "verify", "version": "1.0"}}})
assert sid, "Missing Mcp-Session-Id header"

run_r, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
    "name": "run_garment_verification",
    "arguments": {"pattern_file": svg_path, "fabric_preset": "cotton_jersey", "frames": 60, "samples": 12, "resolution": 512}
}}, sid)
assert not run_r["result"]["isError"], run_r["result"]["content"]
rep = run_r["result"]["structuredContent"]
job_id = rep["job_id"]

# Verify all 4 pillars are populated and non-degenerate
p1 = rep["pillar_1_physics_limitation"]
p2 = rep["pillar_2_fitness_seaming_limitation"]
p3 = rep["pillar_3_design_limitation"]
p4 = rep["pillar_4_surface_tension_wrinkle"]
assert p1["strain_pct"]["max"] > 0.0, "Degenerate zero strain field (check bmesh vertex index update)"
assert p4["mean_principal_tension_n_per_m"] > 0.0, "Degenerate zero surface tension field"
assert len(p2["seam_groups"]) >= 2, "Missing seam groups"
assert p3["proportions"]["garment_length_mm"] > 100.0, "Collapsed garment mesh"

# Verify Pillar 3 design comparison tool
cmp_r, _ = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
    "name": "compare_with_design_image",
    "arguments": {"job_id": job_id, "design_image_path": rep["artifacts"]["render_front"]}
}}, sid)
assert not cmp_r["result"]["isError"], cmp_r["result"]["content"]
cmp_data = cmp_r["result"]["structuredContent"]
assert cmp_data["silhouette_iou"] >= 0.5, f"Low self-comparison IoU: {cmp_data}"

# Verify HTTP artifact endpoint serves PNGs
art_url = rep["artifact_urls"]["map_surface_tension_wrinkle"]
with urllib.request.urlopen(art_url, timeout=15) as r:
    assert r.status == 200 and len(r.read()) > 10000, "Artifact PNG download failed"

print("VERIFY_PASS", json.dumps({"job_id": job_id, "timing": rep["timing_seconds"], "iou": cmp_data["silhouette_iou"]}))
PY
```

## 4. Visual Evidence Check

When visual or physics map code changed (`engine.py` or `design_compare.py`), inspect the generated images before declaring PASS:
- `render_front.png` — garment rests on avatar without exploding or falling off.
- `map_strain.png` / `map_stress.png` / `map_pressure.png` — unlit color gradients match JSON percentiles.
- `map_surface_tension_wrinkle.png` — unlit Steigmann-Pipkin tension-field regions (green/yellow/magenta/blue) with zero shadow/lighting dependency.
- `design_comparison.png` — 3-panel side-by-side contact sheet renders cleanly.

## 5. What FAIL Looks Like

- `strain_pct.max == 0.0` or `seam_gap_mm == 0.0` everywhere → `bmesh` vertex index bug (`bm.verts.index_update()` missing) or cloth modifier did not step frames.
- `garment_length_mm < 100` or `left_right_symmetry_offset_mm > 150` → garment slipped off avatar shoulders or collapsed.
- Missing `Mcp-Session-Id` header or non-JSON-RPC response → MCP transport regression.
- `/artifacts/<job_id>/<file>` returns 404 or truncated PNG → path resolution or content-length bug.
- Server process left running after script exits → lifecycle cleanup failure.

## 6. Verdict Format

End every `/verify` run with:
- **Verdict:** `PASS` | `FAIL` | `BLOCKED`
- **Evidence:** Exact command outputs, timing, key 4-pillar metrics, and inspected file paths.
- **Failures / Gaps:** Any failed assertion or skipped tier (with reason).
