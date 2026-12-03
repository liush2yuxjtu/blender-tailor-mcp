"""Deterministic 5-Way Root-Cause Blame Attribution Engine for blender-tailor-mcp.

Maps 4-pillar garment verification failures to the exact responsible layer:
  1. specs       - Target silhouette / body size / garment spec mismatch
  2. pattern     - 2D panel geometry (width/ease, length, neckline, sleeve cap, gather ratio)
  3. seaming     - Seam pairing, edge direction (reverse), open seams, sewing force
  4. arrangement - 3D initial placement, tilt/rotation, cylindrical wrap radius, arm alignment
  5. fabric      - Material stiffness, mass/drape, stretch limits, color calibration

Disambiguation order follows garment engineering causality:
  arrangement -> seaming -> fabric -> pattern -> specs
so agents never distort a valid 2D pattern when the root cause is a 3D arrangement or seam bug.
"""


def diagnose_5way_blame(workspace, report, seam_lengths=None, design_comparison=None):
    """Analyze a completed verification run and return ranked 5-way root-cause blame."""
    p1 = report.get("pillar_1_physics_limitation") or {}
    p2 = report.get("pillar_2_fitness_seaming_limitation") or {}
    p3 = report.get("pillar_3_design_limitation") or {}
    p4 = report.get("pillar_4_surface_tension_wrinkle") or {}
    seam_lengths = seam_lengths or {}

    findings = []
    blame_scores = {"specs": 0.0, "pattern": 0.0, "seaming": 0.0, "arrangement": 0.0, "fabric": 0.0}

    strain = p1.get("strain_pct") or {}
    stress = p1.get("stress_kpa") or {}
    pressure = p1.get("fit_pressure_kpa") or {}

    strain_p50 = float(strain.get("p50", 0.0))
    strain_p95 = float(strain.get("p95", 0.0))
    strain_max = float(strain.get("max", 0.0))
    strain_lim = float(strain.get("limit", 18.0))
    strain_over = float(strain.get("over_limit_area_pct", 0.0))

    stress_p95 = float(stress.get("p95", 0.0))
    stress_lim = float(stress.get("limit", 60.0))
    stress_over = float(stress.get("over_limit_area_pct", 0.0))

    press_over = float(pressure.get("over_limit_area_pct", 0.0))
    press_max = float(pressure.get("max", 0.0))

    mean_gap = float(p2.get("overall_mean_seam_gap_mm", 0.0))
    sym_mm = float(p2.get("left_right_symmetry_offset_mm", 0.0))
    penetrations = int(p2.get("penetration_vertices_gt_2mm", 0))
    seam_groups = p2.get("seam_groups") or {}

    wrinkle_p95 = float(p4.get("wrinkle_index_p95", 0.0))
    tension_wrinkle_pct = float(p4.get("tension_field_wrinkle_pct", 0.0))
    slack_pct = float(p4.get("slack_gravity_fold_pct", 0.0))

    # --- 1. ARRANGEMENT vs SEAMING vs PATTERN disambiguation ---
    # Localized extreme strain spike (max >> p50) OR high symmetry offset OR penetrations -> ARRANGEMENT
    if sym_mm > 20.0 or penetrations > 0 or (strain_max > 120.0 and strain_p50 < 10.0):
        conf = 0.90 if (sym_mm > 35.0 or (strain_max > 150.0 and strain_p50 < 8.0)) else 0.78
        blame_scores["arrangement"] += conf
        findings.append({
            "blame": "arrangement",
            "severity": "high",
            "confidence": round(conf, 2),
            "symptom": f"Asymmetric drape (sym={sym_mm}mm), penetrations={penetrations}, or localized strain spike (max={strain_max}% while median p50={strain_p50}%).",
            "why_not_other": "Median body strain is low, so global pattern ease and fabric modulus are NOT the primary cause; one or more panels started misaligned with the avatar/arm axis or wrapped inside-out.",
            "recommended_tools": [
                "list_arrange_points(workspace_id) -> verify torso/arm coordinate frames",
                "arrange_panel(workspace_id, panel_id, location_m, rotation_deg, wrap_cylinder) -> align tilted A-pose sleeves and center panels symmetrically",
            ],
        })

    # Open seams check: distinguish SEAMING (reversed/weak force/mismatch) vs ARRANGEMENT (too far apart)
    open_seams = {sid: st for sid, st in seam_groups.items() if float(st.get("mean_gap_mm", 0.0)) > 20.0}
    if open_seams:
        bad_ratios = {
            sid: seam_lengths[sid]["gather_ratio_a_to_b"]
            for sid in open_seams
            if sid in seam_lengths and (seam_lengths[sid]["gather_ratio_a_to_b"] > 1.8 or seam_lengths[sid]["gather_ratio_a_to_b"] < 0.55)
        }
        if bad_ratios:
            blame_scores["seaming"] += 0.85
            findings.append({
                "blame": "seaming",
                "severity": "high",
                "confidence": 0.85,
                "symptom": f"Open seams {list(open_seams.keys())} with extreme edge-length ratios {bad_ratios}.",
                "why_not_other": "Seam edge ranges have incompatible arc lengths (>1.8x or <0.55x) before simulation starts.",
                "recommended_tools": [
                    "get_seam_lengths(workspace_id) -> check gather_ratio_a_to_b",
                    "add_seam(workspace_id, seam_id, range_a, range_b, reverse, sewing_force_max) -> fix edge ranges or flip direction",
                ],
            })
        else:
            blame_scores["seaming"] += 0.65
            blame_scores["arrangement"] += 0.55
            findings.append({
                "blame": "seaming",
                "severity": "medium",
                "confidence": 0.65,
                "symptom": f"Open seams { {k: v['mean_gap_mm'] for k, v in open_seams.items()} } (threshold <= 20mm).",
                "why_not_other": "Edge lengths match, so either sewing_force_max is too weak/reversed or panels started too far apart.",
                "recommended_tools": [
                    "add_seam(..., sewing_force_max=16.0, reverse=...) -> strengthen or flip seam",
                    "arrange_panel(...) -> reduce initial gap between panels before frame 1",
                ],
            })

    # --- 2. PATTERN vs FABRIC disambiguation for global strain/stress/pressure ---
    if strain_over > 5.0 or press_over > 5.0:
        if strain_p50 > strain_lim * 0.55 or press_over > 5.0:
            # Whole garment is globally tight -> PATTERN ease deficit
            blame_scores["pattern"] += 0.88
            findings.append({
                "blame": "pattern",
                "severity": "high",
                "confidence": 0.88,
                "symptom": f"Global tightness: strain p50={strain_p50}%, p95={strain_p95}% (limit {strain_lim}%, over-limit area {strain_over}%), pressure max={press_max} kPa.",
                "why_not_other": "Both median and p95 strain are elevated across the garment body, indicating insufficient 2D pattern ease relative to avatar circumferences.",
                "recommended_tools": [
                    "edit_panel(workspace_id, panel_id, ease_x_mm=+25) -> add horizontal ease to front/back panels",
                ],
            })
        elif stress_over > 5.0 and strain_p50 <= strain_lim * 0.45:
            # Moderate strain but high stress -> FABRIC too stiff (Young's modulus)
            blame_scores["fabric"] += 0.82
            findings.append({
                "blame": "fabric",
                "severity": "medium",
                "confidence": 0.82,
                "symptom": f"Stress exceeds limit (p95={stress_p95} kPa > {stress_lim} kPa, area {stress_over}%) while median strain is modest ({strain_p50}%).",
                "why_not_other": "2D ease is mostly adequate, but the chosen fabric's Young's modulus or stretch limit is too rigid for this fitted silhouette.",
                "recommended_tools": [
                    "set_fabric(workspace_id, fabric_preset='stretch_velvet'|'cotton_jersey', fabric_overrides={...}) -> switch to stretchier knit/velvet",
                ],
            })

    # --- 3. Surface-Tension Wrinkle attribution (PATTERN vs FABRIC) ---
    if wrinkle_p95 > 0.75:
        if tension_wrinkle_pct > 65.0 and strain_p95 > strain_lim:
            blame_scores["pattern"] += 0.70
            findings.append({
                "blame": "pattern",
                "severity": "medium",
                "confidence": 0.70,
                "symptom": f"Tension-field buckling wrinkles cover {tension_wrinkle_pct}% of mesh (wrinkle_index_p95={wrinkle_p95}).",
                "why_not_other": "Uniaxial tension (T1>0, T2<=0) coupled with high strain indicates pull-lines from tight/unbalanced pattern geometry rather than soft gravity drape.",
                "recommended_tools": [
                    "edit_panel(workspace_id, panel_id, ease_x_mm=+20) -> relieve uniaxial pull-lines",
                ],
            })
        elif slack_pct > 50.0:
            blame_scores["fabric"] += 0.65
            findings.append({
                "blame": "fabric",
                "severity": "low",
                "confidence": 0.65,
                "symptom": f"Excessive slack gravity folds ({slack_pct}% of mesh) with wrinkle_index_p95={wrinkle_p95}.",
                "why_not_other": "Tension is near zero; fabric bending_stiffness is too low or pattern is overly loose.",
                "recommended_tools": [
                    "set_fabric(workspace_id, fabric_overrides={'bending_stiffness': 0.8}) -> add body/structure to fabric",
                ],
            })

    # --- 4. Conceptual Design Comparison attribution (SPECS vs FABRIC vs ARRANGEMENT) ---
    if design_comparison:
        iou = float(design_comparison.get("silhouette_iou", 1.0))
        torso_iou = float(design_comparison.get("torso_iou", iou))
        aspect_delta = float(design_comparison.get("aspect_ratio_delta", 0.0))
        delta_e = float(design_comparison.get("color_delta_e_cie76", 0.0))

        if delta_e > 18.0:
            blame_scores["fabric"] += 0.80
            findings.append({
                "blame": "fabric",
                "severity": "low",
                "confidence": 0.80,
                "symptom": f"Color mismatch vs concept image (CIE76 Delta-E={delta_e} > 18.0; render RGB={design_comparison.get('render_dominant_rgb')} vs design RGB={design_comparison.get('design_dominant_rgb')}).",
                "why_not_other": "Color difference is purely a material/shader appearance property (use blender_rgba_linear from DesignSpec v1).",
                "recommended_tools": [
                    "edit_panel(..., color=design_spec.zones[i].color.blender_rgba_linear) or set_fabric(..., fabric_overrides={'base_color': [...]})",
                ],
            })

        if max(iou, torso_iou) < 0.60 or (aspect_delta > 0.25 and torso_iou < 0.72):
            blame_scores["specs"] += 0.78
            findings.append({
                "blame": "specs",
                "severity": "medium",
                "confidence": 0.78,
                "symptom": f"Silhouette mismatch vs concept design (full IoU={iou}, torso IoU={torso_iou}, aspect_ratio_delta={aspect_delta}).",
                "why_not_other": "Even the pose-decoupled torso silhouette diverges from the concept design spec; verify target length, flare, or avatar size.",
                "recommended_tools": [
                    "set_avatar_measurements(workspace_id, ...) -> verify avatar size matches DesignSpec v1",
                    "edit_panel(workspace_id, ..., ease_y_mm=...) -> adjust garment length / hem flare",
                ],
            })

    # --- 5. DesignSpec v1 Construction Invariant Check (elastic_ratio -> seam shrink_factor) ---
    dspec = (workspace or {}).get("design_spec") or {}
    elastic_details = [d for d in dspec.get("construction_details", []) if d.get("elastic_ratio") and float(d["elastic_ratio"]) < 0.95]
    if elastic_details:
        has_shrink_seam = any(float(s.get("shrink_factor", 1.0)) < 0.95 for s in (workspace.get("seams") or {}).values())
        if not has_shrink_seam:
            blame_scores["seaming"] += 0.75
            findings.append({
                "blame": "seaming",
                "severity": "medium",
                "confidence": 0.75,
                "symptom": f"DesignSpec v1 requires elastic shrinkage ({[d['detail_id'] for d in elastic_details]}), but no seam sets shrink_factor < 1.0.",
                "why_not_other": "Without seam shrink_factor matching DesignSpec elastic_ratio, Blender Cloth will drape a flat seam instead of ruching/smocking.",
                "recommended_tools": [
                    "add_seam(..., shrink_factor=detail['elastic_ratio']) -> enable native Blender Cloth elastic shrinkage",
                ],
            })

    # Rank blame categories using severity-weighted confidence so high-severity structural bugs
    # (arrangement/seaming/pattern) always outrank low-severity cosmetic findings (e.g. color Delta-E).
    sev_weight = {"high": 1.5, "medium": 1.0, "low": 0.4}
    weighted_scores = {"specs": 0.0, "pattern": 0.0, "seaming": 0.0, "arrangement": 0.0, "fabric": 0.0}
    for f in findings:
        weighted_scores[f["blame"]] += float(f["confidence"]) * sev_weight.get(f["severity"], 1.0)
    # Include secondary arrangement contribution when seams are open with normal ratios
    if open_seams and not bad_ratios:
        weighted_scores["arrangement"] += 0.45

    ranked = sorted(
        [{"category": k, "score": round(v, 2)} for k, v in weighted_scores.items() if v > 0.0],
        key=lambda x: x["score"],
        reverse=True,
    )
    primary = ranked[0]["category"] if ranked else "none"

    return {
        "overall_pass": bool(report.get("overall_pass")) and (design_comparison.get("pass", True) if design_comparison else True),
        "primary_blame": primary,
        "blame_ranking": ranked,
        "findings": sorted(findings, key=lambda x: x["confidence"], reverse=True),
        "fix_priority_order": ["arrangement", "seaming", "fabric", "pattern", "specs"],
    }
