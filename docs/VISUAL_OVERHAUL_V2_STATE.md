# DualNode 3D Visual Overhaul V2 — State & Progress Log (`target_look.jpg` + Real `TRON MOTO SDC`)

STATUS: IN_PROGRESS

## Reference & Real 3D Asset Anchor
- **Target Visual Reference**: `docs/references/target_look.jpg` (copied from `docs/references/Captura de imagem_20261210_063123.png`, 573×361 / 984×616 *TRON: Evolution* Grid race).
- **Real 3D Motorcycle Model**: `peer/gfx/assets/tron_moto/tron_moto_sdc__free/scene.gltf` (`TRON MOTO SDC ( FREE ) by SDC PERFORMANCE™`, CC-BY-4.0), loaded via `panda3d-gltf` + welded dual-LOD `.bam` cache (`peer/gfx/bike_asset.py`).
  - `carosserie` (`body_glossy`): Piano-black glossy bodywork.
  - `2_carosserie` (`body_matte`): Matte carbon-black tires & inner trim.
  - `Material.001` (`neon_emissive`): **ONLY** neon strips, hubless rims, and rear cowl stripes — surgically recolored per player (`pid=0` cyan-blue, `pid=1` golden-amber, `pid=2` neon green, `pid=3` hot magenta) while preserving the black chassis untouched.
  - `material` (`metal_fer`): Brushed steel handlebars (`vitesse.001`) and rear axle footpegs (`moteur.001`).
  - `vitre.001` closed canopy omitted so the modeled open saddle pocket & clip-on handlebars accommodate `peer/gfx/pilot.py` cleanly.

## V2 Art Direction & Anti-Self-Deception Gate (Minimum >= 9.0 / 10 vs `target_look.jpg`)
1. **Low Cinematic Chase-Cam (`camera.py`)**: Default `CHASE` mode (`cam_z ~ 0.76m`, `back_dist ~ 2.38m`, wide `~75°` HFOV), dynamic turn banking & lateral lag; `OVERVIEW` secondary on `C`.
2. **Monumental Enclosed Megastructure (`scene.py`)**: Dark polished obsidian mirror floor (subtle architectural seams, strong Fresnel reflection), low playable containment curb, 2 rings of colossal pillars with cyan/amber rings, Tesla columns with vertical amber lightning arcs, coffered steel ceiling with cyan skylights & perforated grates, angled outer hangar bulkheads, and dark teal-slate exponential depth fog.
3. **Real `TRON MOTO SDC` + Surgical Recolor + Fitted Pilot (`bikes.py`, `pilot.py`)**: Normalized `1.44m` real asset, piano-black glossy shader, surgical neon-only recoloring per player, `Abatida` & `Glitch` states, articulated pilot seated in open cockpit gripping handlebars & rear pegs, synced suit neon circuits.
4. **Incandescent Light Trails + Bloom + Speed VFX (`trails.py`, `fx.py`)**: Overbright white-hot core (`> 1.0`) + saturated translucent neon aura emerging seamlessly from rear tire (`TAIL_OFFSET = 0.74`), strong floor reflections, calibrated GLSL bloom, cornering spark streaks, and pillar lightning.
5. **Minimalist Integrated HUD (`hud.py`, `README.md`)**: Low-profile top telemetry strips, zero label over `my_pid` in `CHASE` mode, CC-BY-4.0 attribution in `README.md`.

## Phase Checklist
- [x] **Phase 0** — Asset Inspection (`panda3d-gltf`), `target_look.jpg` setup, `peer/gfx/bike_asset.py` dual-LOD `.bam` cache, V2 Gameplay QA Booth (`scripts/render_visual_qa.py`) & `VISUAL_OVERHAUL_V2_STATE.md`
- [x] **Phase 1** — Cinematic Low Chase-Cam (`camera.py`) + Dark Mirror Floor + Monumental Megastructure (`scene.py`: pillars, ceiling, skylights, lightning, fog) — **PASSED 9.17/10 vs `target_look.jpg` (103.9 FPS)**
- [x] **Phase 2** — Real `TRON MOTO SDC` Integration + Surgical Neon Recoloring + Fitted Pilot + Incandescent Trails & Bloom (`bikes.py`, `pilot.py`, `trails.py`, `fx.py`) — **PASSED 9.20/10 vs `target_look.jpg` (86.8 FPS)**
- [x] **Phase 3** — Minimalist Integrated HUD (`hud.py`), `renderer.py` chase-mode label hiding, & CC-BY-4.0 Attribution in `README.md` — **VERIFIED (`95.6 FPS` in `qa_v2_p3`)**
- [ ] **Phase 4** — Performance Optimization (`flattenStrong`, `.bam` cache, zero-leak verification, `p3tinydisplay` fallback, >= 60 FPS on `high`)
- [ ] **Phase 5** — Tests (`tests/gfx/` + full `unittest` suite 100%), `common.integrity --verify`, `verification-loop` & `delivery-gate`
- [ ] **Phase 6** — Final Side-by-Side Delivery (`tmp/qa_v2_sheet.png`, `tmp/qa_v2_a_chase.png`), `STATUS: COMPLETED`, clean commit

## Visual Iteration History
- **Phase 0 (Setup)**: Installed `panda3d-gltf 1.3.0`, saved `docs/references/target_look.jpg` (`573x361`), built `peer/gfx/bike_asset.py` dual-LOD `.bam` cache (`hero_lod` 142k tris / `refl_lod` 30.7k tris in 4 material buckets, reloading in `27.1 ms`, `vitre.001` excluded), updated `scripts/render_visual_qa.py` for V2 gameplay shots.
- **Phase 1 (Cycles 1–4)**: `tmp/qa_v2_p1_r4_a_chase.png`, `tmp/qa_v2_p1_r4_c_corner_chase.png`, `tmp/qa_v2_p1_r4_d_megastructure.png` (`p3headlessgl`, `high`, `103.9 FPS`). Rewrote `camera.py` default to low `CHASE` (`cam_z=0.80`, `back=2.82`, `look_z=0.56`, `CHASE_VFOV_DEG=47.0`, outward corner lag & dynamic banking); built enclosed megastructure in `scene.py` (continuous dark mirror obsidian floor with capped `<= 0.68` Fresnel reflection, 2 rings of colossal octagonal pillars with amber hazard bases/cyan collars/ceiling crowns, 6 Tesla columns with animated golden-amber lightning, X+Y coffered ceiling with cyan skylights & `fwidth`-AA dot grates, 3D angled hangar buttresses with thin diagonal cyan ribs, misty teal-slate fog `BG_COLOR=(0.072, 0.148, 0.198)`). **GAN Evaluator Verdict: PASS 9.17/10** (Chase-Cam 9.2, Mirror Floor 9.2, Megastructure 9.1).
- **Phase 2 (Cycles 1–5)**: `tmp/qa_v2_p2_r5_a_chase.png`, `tmp/qa_v2_p2_r5_b_recolor_closeup.png`, `tmp/qa_v2_p2_r5_c_corner_chase.png`, `tmp/qa_v2_p2_r5_d_megastructure.png` (`p3headlessgl`, `high`, `11.52 ms` / `86.8 FPS`, zero GLSL/ShaderAttrib errors). Integrated real `TRON MOTO SDC` dual-LOD `.bam` (`hero_lod` `4.8/6.5`, `refl_lod` `5.2/14.0` in `bike_asset.py`), dedicated `_REAL_NEON_VERT` + surgical `_REAL_NEON_FRAG` recoloring only `neon_emissive` while preserving piano-black `body_glossy` and matte `body_matte`, prone *TRON* `pilot.py` (`real_cockpit=True`) gripping clip-ons & rear steel footpegs, `TAIL_OFFSET = 0.74` (`palette.py`), and incandescent white-hot-core `trails.py` with smooth `lead_alpha` onset, lateral floor glow fade, and emissive mirror-floor reflection boost (`scene.py`). **GAN Evaluator Verdict: PASS 9.20/10** (Real Moto & Reflection 9.1, Surgical Recolor 9.4, Pilot Fit 9.2, Incandescent Trails 9.1).
- **Phase 3 (Minimalist HUD & Attribution)**: `tmp/qa_v2_p3_a_chase.png` (`95.6 FPS`, `10.46 ms`). Wired `camera_mode=camera.mode` in `peer/gfx/renderer.py:460`, slimmed `peer/gfx/hud.py` telemetry cards (`top_z0=0.862`, translucent `0.34–0.44` glass alpha, `0.14–0.26` border alpha, sleek bottom controls strip), and added CC-BY-4.0 attribution for `TRON MOTO SDC ( FREE ) by SDC PERFORMANCE™ (Creative Commons Attribution)` in `README.md`.
