# 🧵 blender-tailor-mcp

**Headless AI Tailor Workbench over MCP.** Give any AI agent real **Build, Edit, Arrange, Seam, and 4-Pillar Verify** tools inside native Linux Blender 4.2 LTS — **~5 seconds per iteration on a plain CPU**, zero CLO3D/Style3D license, zero Wine, zero GPU required.

Instead of a rigid hardcoded sewing script, `blender-tailor-mcp` exposes a **stateful 3D garment workbench** (`Streamable HTTP` + `stdio`, zero external Python dependencies) so agents can construct multi-panel garments, run physics verification, read structured failure diagnostics, and iteratively optimize their own patterns & arrangement.

---

## Agent Optimization Loop

```text
analyze_design_image (extract visual cues + color palette + body table)
  → create_design_spec / validate_design_spec / compile_design_spec (canonical design_spec.json)
  → create_workspace (avatar + fabric)
  → add_panel / import_pattern_panels (FreeSewing SVG, ASCII DXF, or 2D JSON polygons)
  → arrange_panel / arrange_panel_to_point (3D position, rotation, cylindrical wrap around torso / arms / neck)
  → add_seam (connect any panel A edge [u0..u1] ↔ panel B edge [v0..v1] with sewing force)
  → simulate_and_verify (4-pillar physics + renders + optimization_hints)
  → compare_with_design_image → diagnose_and_blame (5-way root-cause blame)
  → edit_panel / arrange_panel / set_fabric / update design_spec.json
  → simulate_and_verify (re-verify until all 4 pillars pass)
  → export_production_pattern (factory AAMA-DXF + 1:1 mm SVG)
```

---

## 4 Verification Pillars (Computed Directly from 3D Mesh Physics)

| Pillar | What It Verifies | Method (Zero Fake Shading) | Outputs |
|---|---|---|---|
| **1. Physics Limitation** | Does the fabric survive wear without tearing or pinching? | Rest-vs-deformed triangle deformation gradient $F$, membrane stress $\sigma = E \varepsilon$, Laplace contact pressure $P = (T_1 + T_2)\kappa_n$ | `map_strain.png`, `map_stress.png`, `map_pressure.png`, JSON percentiles |
| **2. Fitness & Seaming** | Do seams close cleanly and arrange symmetrically on the avatar? | Per-seam-group gap (mm), L/R symmetry offset, chest/waist/hip ease slices, BVH penetration check (`> 2 mm`) | `seam_groups`, `anatomical_slice_ease`, `penetration_vertices_gt_2mm` |
| **3. Design Limitation** | Does the draped avatar match the conceptual design image? | Multi-angle renders + binary silhouette mask + bounding-box IoU, aspect ratio delta, CIE76 color $\Delta E$ | `render_front.png`, `render_34.png`, `render_back.png`, `render_silhouette.png`, `design_comparison.png` |
| **4. Surface-Tension Wrinkles** | Are wrinkles real physical buckling — not just lighting shadows? | **Steigmann-Pipkin tension-field theory** $(T_1, T_2)$ + discrete dihedral curvature $|H|$ rendered with unlit Emission shader | `map_surface_tension_wrinkle.png` (Green = taut, Yellow/Magenta = tension wrinkle, Blue = slack fold) |

---

## Real 4-Pillar Output (6.6s on 4 vCPU / 8 GB Linux CPU)

| Draped Render | Strain Map (%) | Stress Map (kPa) | Fit Pressure (kPa) | Surface-Tension Wrinkles |
|---|---|---|---|---|
| ![Front Render](assets/render_front.png) | ![Strain Map](assets/map_strain.png) | ![Stress Map](assets/map_stress.png) | ![Pressure Map](assets/map_pressure.png) | ![Surface-Tension Wrinkles](assets/map_surface_tension_wrinkle.png) |

---

## MCP Toolset (24 Tools)

| Category | Tools |
|---|---|
| **Design Spec** | `analyze_design_image` (zero-dep visual cues + Hex/RGB255/Linear RGB palette), `create_design_spec` (canonical DesignSpec v1 + elastic shrinkage math), `validate_design_spec` (engineering invariants), `compile_design_spec` (dual Blender + Style3D plans) |
| **Build & Avatar** | `create_workspace`, `set_avatar_measurements` (`XS`–`XXL` or exact cm morphing on any `.glb`/`.obj`/`.fbx` or procedural avatar), `add_panel`, `import_pattern_panels`, `get_workspace`, `import_pattern_preview` |
| **Edit** | `edit_panel` (`ease_x_mm`, `ease_y_mm`, `scale_x/y`, `replace_points_mm`), `remove_panel`, `set_fabric` (10 open textile presets) |
| **Arrange & Seam** | `list_arrange_points`, `arrange_panel_to_point`, `arrange_panel` (`location_m`, `rotation_deg`, `wrap_cylinder`), `add_seam`, `remove_seam`, `get_seam_lengths` |
| **Verify, Blame & Export** | `simulate_and_verify` (4 pillars + maps), `compare_with_design_image` (IoU, aspect delta, CIE76 $\Delta E$), `diagnose_and_blame` (5-way root-cause blame across `specs`, `pattern`, `seaming`, `arrangement`, `fabric`), `export_production_pattern` (AAMA-DXF + 1:1 mm SVG), `get_capabilities` |

### Installable Agent Skills

- `skills/design-image-to-spec/SKILL.md`: teaches any AI agent to convert a conceptual design image into a validated `design_spec.json` and dual-backend plans before patterning.
- `skills/garment-verify-and-blame/SKILL.md`: teaches any AI agent the 4-gate runtime verification loop and 5-way root-cause blame decision tree.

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

### 3. Or Connect Locally via `stdio` MCP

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

## License

MIT
