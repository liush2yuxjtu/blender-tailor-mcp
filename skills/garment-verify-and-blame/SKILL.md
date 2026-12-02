---
name: garment-verify-and-blame
description: Teach any AI agent how to verify a 2D-to-3D garment at runtime against a reference design image using blender-tailor-mcp, run deterministic 5-way root-cause blame attribution across [specs, pattern, seaming, arrangement, fabric], and apply the exact minimal fix in causal order.
---

# Runtime Garment Verification & 5-Way Root-Cause Blame (`blender-tailor-mcp`)

Use this skill whenever you convert a **conceptual design image** into a **2D pattern + 3D simulated garment** using `blender-tailor-mcp`. Never guess whether a garment works from 2D coordinates alone—always simulate, inspect all 4 verification pillars, run `diagnose_and_blame`, and fix the **actual root cause** rather than blindly stretching the pattern.

## 1. The 4-Gate Runtime Verification Loop

Always execute these tools in order for every iteration:

1. **Pre-Sim Geometry & Size Check**:
   - `set_avatar_measurements(workspace_id, size_preset="M" | measurements_cm={...})` — confirm avatar matches target body specs.
   - `get_seam_lengths(workspace_id)` — confirm every seam's `gather_ratio_a_to_b` is intentional (`~1.0` for plain seams, `1.05–1.12` for sleeve cap ease, `1.35–1.80` for intentional ruching/bishop cuff gathering).
2. **Gate 1–3 Simulation (`simulate_and_verify`)**:
   - **Gate 1 (Fitness & Seaming)**: `overall_mean_seam_gap_mm <= 25 mm`, `left_right_symmetry_offset_mm <= 20 mm`, `penetration_vertices_gt_2mm == 0`.
   - **Gate 2 (Physics Limitation)**: `strain_pct`, `stress_kpa`, `fit_pressure_kpa` over-limit areas `<= 5.0%`. Inspect `map_strain.png`, `map_stress.png`, `map_pressure.png`.
   - **Gate 3 (Surface-Tension Wrinkles — Shadow-Independent)**: `wrinkle_index_p95 <= 0.75`. Inspect `map_surface_tension_wrinkle.png` (green = taut smooth, yellow/magenta = uniaxial tension buckling, blue = slack gravity fold).
3. **Gate 4 (Reference Design Comparison)**:
   - `compare_with_design_image(workspace_id, design_image_path)` — inspect `design_comparison.png`, `silhouette_iou`, `aspect_ratio_delta`, and `color_delta_e_cie76`.
4. **5-Way Blame Attribution**:
   - `diagnose_and_blame(workspace_id)` — read `primary_blame`, `blame_ranking`, `why_not_other`, and `recommended_tools`.

## 2. How to Decide Who to Blame (5-Way Decision Matrix)

**Strict Causal Fix Order:** `4. arrangement` → `3. seaming` → `5. fabric` → `2. pattern` → `1. specs`.
Always eliminate lower-level 3D setup bugs (`arrangement`, `seaming`) BEFORE modifying `pattern` or `specs`.

| Blame Layer | Runtime Evidence Signature | Why NOT Other Layers | Exact MCP Fix Tool |
|---|---|---|---|
| **4. `arrangement`** | High `sym_mm > 20 mm`, `penetrations > 0`, OR extreme localized `strain_max > 120%` while median body `strain_p50 < 10%` (e.g., sleeve misaligned with A-pose arm axis). | Median body strain is comfortable, so 2D ease (`pattern`) and `fabric` are fine. The panel started off-axis or inside-out. | `list_arrange_points` → `arrange_panel` / `arrange_panel_to_point` (`location_m`, `rotation_deg`, `wrap_cylinder`). |
| **3. `seaming`** | Specific seams stay open (`mean_gap_mm > 20 mm`), twisted mesh along a seam, or `get_seam_lengths` shows unintended ratio (`> 1.8x` or `< 0.55x`). | Panel placement is reasonable, but seam direction (`reverse`), edge `[u0, u1]` range, or `sewing_force_max` is wrong. | `add_seam` (fix `range_a`/`range_b`, flip `reverse`, tune `sewing_force_max`) or `remove_seam`. |
| **5. `fabric`** | `stress_kpa` exceeds limit while `strain_p50` is modest; OR `slack_gravity_fold_pct > 50%` (too limp); OR `color_delta_e_cie76 > 18` vs reference design. | 2D ease and seams are healthy; the constitutive modulus, bending stiffness, or linear RGB color does not match the design's drape/look. | `set_fabric(fabric_preset, fabric_overrides)` or `edit_panel(..., color=[r_lin, g_lin, b_lin, 1.0])`. |
| **2. `pattern`** | Global tightness (`strain_p50 > 0.55 * limit` AND `strain_over > 5%`), high `fit_pressure_kpa` hotspots (e.g., bust apex), or tension-field pull lines (`tension_wrinkle_pct > 65%` + high strain). | Arrangement is symmetric and seams closed cleanly, proving the 2D panel genuinely lacks ease, dart volume, or length. | `edit_panel(ease_x_mm, ease_y_mm, replace_points_mm)` or `add_panel` (e.g., add separate cuff/trim/gore). |
| **1. `specs`** | Seams, physics, and fabric all pass, yet `design_comparison` still fails (`silhouette_iou < 0.60` or `aspect_ratio_delta > 0.25`) or avatar measurements differ from target size. | The garment is physically valid, so the mismatch comes from target size spec, garment length/flare spec, or avatar pose vs concept image. | `set_avatar_measurements(size_preset | measurements_cm)` or revise target silhouette proportions with the user. |

## 3. Stopping Criteria

Stop iterating and deliver the 2D SVG pattern + 3D OBJ + 4-pillar report when:
- `diagnose_and_blame` reports `overall_pass: true` (or any remaining delta is a documented pose difference such as A-pose avatar vs arms-down dress form), AND
- Visual inspection of `render_front.png`, `map_strain.png`, `map_surface_tension_wrinkle.png`, and `design_comparison.png` confirms zero unflagged artifacts.
