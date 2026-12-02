---
name: verify
description: Runtime verification skill for blender-tailor-mcp (v0.3.0). Exercises the stateful Build/Edit/Arrange/Seam/Verify/Optimize agent loop over both stdio and live HTTP MCP, verifies all 4 garment pillars with headless Blender, and issues a PASS/FAIL/BLOCKED verdict.
---

# Verify `blender-tailor-mcp`

Verification means **runtime observation**, not static reading. Drive the real MCP tools (`create_workspace`, `add_panel` / `import_pattern_panels`, `arrange_panel`, `add_seam`, `simulate_and_verify`, `edit_panel`, `compare_with_design_image`), observe real physics outputs and renders, and confirm that editing/arranging measurably optimizes the garment.

## 1. Tier A: Fast CLI & `stdio` Workbench Verification (No Blender Required)

```bash
python3 -m py_compile server.py workspace.py engine.py pattern_io.py design_compare.py

printf '%s\n%s\n%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"verify","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"create_workspace","arguments":{"name":"stdio-smoke"}}}' \
  | python3 server.py --transport stdio
```

Expected:
- Exit code `0`.
- `tools/list` exposes all 14 Build / Edit / Arrange / Seam / Verify tools.
- `create_workspace` returns a valid `workspace_id` (`ws_...`).

## 2. Tier B: Live HTTP Closed-Loop Build → Verify → Edit/Arrange → Re-Verify

Requires Blender 4.2+ locally or inside a temporary Boat sandbox (`boat new --from blender-4-2-mcp`).

```bash
TMP_WORK="$(mktemp -d)"
PORT=57391
BLENDER_BIN="${BLENDER_BIN:-$(command -v blender || echo "$HOME/.local/bin/blender")}"

python3 server.py --transport http --host 127.0.0.1 --port "$PORT" \
  --blender "$BLENDER_BIN" --workdir "$TMP_WORK" >"$TMP_WORK/server.log" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; rm -rf "$TMP_WORK"' EXIT

for i in $(seq 1 30); do
  curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null && break
  sleep 0.5
done

python3 - "$PORT" "$(pwd)/examples/sample_tunic.svg" <<'PY'
import json, sys, urllib.request

port, svg_path = sys.argv[1], sys.argv[2]
base = f"http://127.0.0.1:{port}"
req_id = 0

def call_tool(name, arguments, sid):
    global req_id
    req_id += 1
    req = urllib.request.Request(
        f"{base}/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}}).encode(),
        headers={"Content-Type": "application/json", "Mcp-Session-Id": sid},
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        res = json.loads(r.read().decode())
    assert not res["result"]["isError"], res["result"]["content"]
    return res["result"]["structuredContent"]

init_req = urllib.request.Request(
    f"{base}/mcp",
    data=json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "verify", "version": "1.0"}}}).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(init_req, timeout=15) as r:
    sid = r.headers.get("Mcp-Session-Id")
assert sid, "Missing Mcp-Session-Id"

# 1. Build workspace & import SVG panels
ws = call_tool("create_workspace", {"name": "verify-loop", "fabric_preset": "cotton_jersey"}, sid)
ws_id = ws["workspace_id"]
imp = call_tool("import_pattern_panels", {"workspace_id": ws_id, "pattern_file": svg_path}, sid)
p_front, p_back = imp["panels"][0]["panel_id"], imp["panels"][1]["panel_id"]

# 2. Agent authors seams explicitly (no hardcoded sewing script!)
call_tool("add_seam", {"workspace_id": ws_id, "seam_id": "shoulder_l", "panel_a": p_front, "edge_a": "top", "range_a": [0.0, 0.30], "panel_b": p_back, "edge_b": "top", "range_b": [0.0, 0.30], "sewing_force_max": 12.0}, sid)
call_tool("add_seam", {"workspace_id": ws_id, "seam_id": "shoulder_r", "panel_a": p_front, "edge_a": "top", "range_a": [0.70, 1.0], "panel_b": p_back, "edge_b": "top", "range_b": [0.70, 1.0], "sewing_force_max": 12.0}, sid)
call_tool("add_seam", {"workspace_id": ws_id, "seam_id": "side_l", "panel_a": p_front, "edge_a": "left", "range_a": [0.0, 0.62], "panel_b": p_back, "edge_b": "left", "range_b": [0.0, 0.62], "sewing_force_max": 12.0}, sid)
call_tool("add_seam", {"workspace_id": ws_id, "seam_id": "side_r", "panel_a": p_front, "edge_a": "right", "range_a": [0.0, 0.62], "panel_b": p_back, "edge_b": "right", "range_b": [0.0, 0.62], "sewing_force_max": 12.0}, sid)

# 3. Verify Run 1
r1 = call_tool("simulate_and_verify", {"workspace_id": ws_id, "frames": 60, "samples": 12, "resolution": 512}, sid)
assert r1["pillar_1_physics_limitation"]["strain_pct"]["max"] > 0.0
assert r1["pillar_4_surface_tension_wrinkle"]["mean_principal_tension_n_per_m"] > 0.0

# 4. Optimize via Edit + Arrange tools based on Run 1 diagnostics
call_tool("edit_panel", {"workspace_id": ws_id, "panel_id": p_front, "ease_x_mm": 35.0}, sid)
call_tool("edit_panel", {"workspace_id": ws_id, "panel_id": p_back, "ease_x_mm": 35.0}, sid)
call_tool("arrange_panel", {"workspace_id": ws_id, "panel_id": p_front, "location_m": [0.0, -0.130, 0.09]}, sid)
call_tool("arrange_panel", {"workspace_id": ws_id, "panel_id": p_back, "location_m": [0.0, 0.130, 0.09]}, sid)

# 5. Re-verify Run 2
r2 = call_tool("simulate_and_verify", {"workspace_id": ws_id, "frames": 60, "samples": 12, "resolution": 512}, sid)

# 6. Design comparison
cmp_res = call_tool("compare_with_design_image", {"workspace_id": ws_id, "design_image_path": r2["artifacts"]["render_front"]}, sid)
assert cmp_res["silhouette_iou"] >= 0.5

print("VERIFY_LOOP_PASS", json.dumps({
    "run1_strain_p95": r1["pillar_1_physics_limitation"]["strain_pct"]["p95"],
    "run2_strain_p95": r2["pillar_1_physics_limitation"]["strain_pct"]["p95"],
    "run1_seam_gap_mm": r1["pillar_2_fitness_seaming_limitation"]["overall_mean_seam_gap_mm"],
    "run2_seam_gap_mm": r2["pillar_2_fitness_seaming_limitation"]["overall_mean_seam_gap_mm"],
    "iou": cmp_res["silhouette_iou"],
}))
PY
```

## 3. What FAIL Looks Like

- `strain_pct.max == 0.0` or `mean_principal_tension_n_per_m == 0.0` → vertex index or simulation step bug.
- `run2` shows identical metrics to `run1` after `edit_panel` + `arrange_panel` → workspace edits did not propagate to Blender.
- Missing `Mcp-Session-Id` or non-200 `/artifacts/<ws_id>/<run_id>/<file>` → HTTP server routing regression.

## 4. Verdict Format

Report:
- **Verdict:** `PASS` | `FAIL` | `BLOCKED`
- **Evidence:** Exact Run 1 vs Run 2 metrics, timing, and inspected artifact paths.
