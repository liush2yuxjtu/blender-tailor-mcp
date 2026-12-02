# 🧵 blender-tailor-mcp

**Headless AI Tailor over MCP.** Turn any 2D garment pattern (FreeSewing SVG / DXF / JSON) and conceptual design image into **physics-verified 3D clothing in ~6 seconds on a plain CPU** — zero CLO3D/Style3D license, zero Wine, zero GPU required.

Built as a **standalone, project-agnostic MCP server** (`Streamable HTTP` + `stdio`, zero external Python dependencies) that any AI agent (Claude Code, Codex, Antigravity, custom orchestrators) can plug in and call directly.

---

## Why `blender-tailor-mcp`?

Most AI fashion pipelines stop at 2D image generation — or get blocked by commercial 3D CAD licenses, Wine/GUI fragility, and GPU requirements. `blender-tailor-mcp` runs **native Linux Blender 4.2 LTS headlessly** and verifies every garment across **4 engineering pillars** before shipping a pattern:

| Pillar | What It Verifies | How It Computes It (No Fake Shading) | Outputs |
|---|---|---|---|
| **1. Physics Limitation** | Does the fabric survive wear without tearing or pinching? | Rest-vs-deformed triangle deformation gradient $F$, membrane stress $\sigma = E \varepsilon$, Laplace contact pressure $P = (T_1 + T_2)\kappa_n$ | `map_strain.png`, `map_stress.png`, `map_pressure.png`, JSON percentiles |
| **2. Fitness & Seaming** | Do seams close cleanly and arrange symmetrically on the avatar? | Per-seam-group gap (mm), L/R symmetry offset, anatomical chest/waist/hip ease slices, BVH penetration check (`> 2 mm`) | `seam_groups`, `anatomical_slice_ease`, `penetration_vertices_gt_2mm` |
| **3. Design Limitation** | Does the draped avatar match the conceptual design image? | Standardized multi-angle renders + silhouette mask + bounding-box IoU, aspect ratio delta, CIE76 color $\Delta E$ | `render_front.png`, `render_34.png`, `render_back.png`, `render_silhouette.png`, `design_comparison.png` |
| **4. Surface-Tension Wrinkles** | Are wrinkles real physical buckling — not just lighting shadows? | **Steigmann-Pipkin tension-field theory** $(T_1, T_2)$ + discrete dihedral curvature $|H|$ rendered with unlit Emission shader | `map_surface_tension_wrinkle.png` (Green = taut, Yellow/Magenta = tension wrinkle, Blue = slack fold) |

---

## Real 4-Pillar Output (6.6s on 4 vCPU / 8 GB Linux CPU)

| Draped Render | Strain Map (%) | Stress Map (kPa) | Fit Pressure (kPa) | Surface-Tension Wrinkles |
|---|---|---|---|---|
| ![Front Render](assets/render_front.png) | ![Strain Map](assets/map_strain.png) | ![Stress Map](assets/map_stress.png) | ![Pressure Map](assets/map_pressure.png) | ![Surface-Tension Wrinkles](assets/map_surface_tension_wrinkle.png) |

---

## Quick Start

### 1. Install Headless Blender 4.2 LTS (Linux x64)

```bash
./scripts/install-blender-linux.sh
```

### 2. Run as Streamable HTTP MCP (Cloud / Boat VM / Docker)

```bash
python3 server.py --transport http --host 127.0.0.1 --port 57381
```

Endpoints:
- `POST /mcp` — Standard MCP JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`)
- `GET /health` — Server + Blender version health check
- `GET /artifacts/<job_id>/<filename>` — Direct PNG/OBJ/JSON artifact download

### 3. Or Connect Locally via `stdio` MCP

Add to your Claude Code / Codex / Antigravity / Cursor MCP config:

```json
{
  "mcpServers": {
    "blender-tailor": {
      "command": "python3",
      "args": ["/path/to/blender-tailor-mcp/server.py", "--transport", "stdio"]
    }
  }
}
```

---

## MCP Tools

| Tool | Description |
|---|---|
| `get_capabilities` | Return Blender version, fabric presets, supported 2D formats, and 4-pillar schema |
| `import_pattern_preview` | Parse a FreeSewing SVG or ASCII DXF file and inspect detected panels & dimensions (mm) |
| `run_garment_verification` | Simulate 2D-to-3D sewing + cloth physics and output all 4 verification pillars + maps |
| `compare_with_design_image` | Compare a completed job against a conceptual design image (IoU, aspect delta, CIE76 $\Delta E$, 3-panel sheet) |
| `get_job_report` | Read back structured JSON report and artifact URLs for any `job_id` |
| `list_jobs` | List recent verification runs |

---

## License

MIT
