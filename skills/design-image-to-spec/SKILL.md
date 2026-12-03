---
name: design-image-to-spec
description: Convert a conceptual garment design image into a validated, engineering-grade DesignSpec v1 JSON and dual-backend build plans for both blender-tailor-mcp (Boat Blender) and Style3D Studio (boat-cloandstyle3d).
---

# Design Image to Design Spec Workflow

Use this skill **before** drafting 2D pattern polygons or creating a 3D garment in either `blender-tailor-mcp` or `Style3D Studio`. Never jump directly from an image to ad-hoc 2D coordinates without a validated `design_spec.json`.

## 1. The 4-Step Image-to-Spec Pipeline

Execute these MCP tools in order (exposed identically by both `blender-tailor-mcp` and `garment-verify-mcp`):

1. **Extract Objective Visual Cues (`analyze_design_image`)**
   - Pass `image_path`, `size_preset` (read dress-form label if visible, e.g. `SIZE M`), and `garment_category`.
   - Read back:
     - `visual_cues.dominant_color` & `visual_cues.palette` (`hex`, `rgb_255`, `srgb_01`, `blender_rgba_linear`)
     - `visual_cues.silhouette_aspect_ratio`, `width_profile_10_to_90pct`, and `left_right_symmetry_iou`
     - `body_reference.measurements_cm`
     - `design_spec_template` and `agent_extraction_checklist`
2. **Inspect the Image Semantically + Build Spec (`create_design_spec`)**
   - Combine your visual reading of the reference image with the extracted palette & body table to populate `spec`:
     - `silhouette`: `hem_landmark`, `finished_cb_length_cm`, `finished_cf_length_cm`, `neckline_type`, `neckline_drop_cm`, `sleeve_type`, `finished_sleeve_length_cm`, `cuff_height_cm`
     - `zones`: every distinct fabric/trim zone mapped to a valid `FABRIC_CATALOG` preset (`stretch_velvet`, `floral_lace`, `cotton_jersey`, `woven_cotton`, `silk_charmeuse`, `chiffon`, `sateen`, `french_terry`, `denim`, `wool_melton`) and extracted color
     - `construction_details`: any elastic ruching, smocking, or gathering (`elastic_ratio`, `finished_length_mm`, `affects_panels`)
     - `panels`: every 2D pattern piece with `panel_id`, `zone_id`, `flat_width_mm`, `finished_height_mm` (or `flat_height_mm`), `elastic_ratio`, and `arrange_point`
     - `seams`: every seam pair with `panel_a`, `edge_a`, `range_a`, `panel_b`, `edge_b`, `range_b`, and `gather_intent` (`plain` | `ease` | `gather` | `ruching` | `smocking`)
   - Pass `output_path` so `design_spec.json` and `design_spec_summary.md` are saved on disk.
3. **Verify Engineering Invariants (`validate_design_spec`)**
   - Confirm `validation.valid == true` before drafting 2D patterns.
   - Fix any errors caught automatically:
     - **Elastic shrinkage under-compensation**: `flat_height_mm` must satisfy `flat_height_mm >= finished_height_mm / elastic_ratio` so ruching does not crop the hem.
     - **Plain seam mismatch**: structural (`plain`) seams must stay within `[0.92, 1.15]` ratio.
     - **Ease vs fabric stretch**: non-stretch fabrics cannot use negative bust ease.
     - **Neckline / cuff bounds**: neckline drop cannot exceed finished CF length.
4. **Compile Dual-Backend Plans (`compile_design_spec`)**
   - Read `blender_tailor_plan` (for `blender-tailor-mcp`, or set `apply_to_workspace=true` with `workspace_id` to configure avatar size and primary fabric automatically).
   - Read `style3d_plan` (for `Style3D Studio` + `garment-verify-mcp`, including `tint_rgb_255`, `remove_diffuse_map_before_tint` warnings, `fabricRoles`, `expectedSeamCount`, and Gate 1–4 thresholds).

## 2. Closed Loop with 5-Way Blame (`1. specs`)

Whenever `diagnose_and_blame` (`blender-tailor-mcp`) or `diagnose_and_attribute_blame` (`garment-verify-mcp`) blames **`1. specs`**:

1. Update the target dimension or shrinkage ratio in `design_spec.json`.
2. Re-run `validate_design_spec` and `compile_design_spec`.
3. Only after the updated spec passes validation, regenerate/edit 2D pattern panels and re-simulate.
