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
4. **Incandescent Light Trails + Bloom + Speed VFX (`trails.py`, `fx.py`)**: Overbright white-hot core (`> 1.0`) + saturated translucent neon aura emerging seamlessly from rear tire (`TAIL_OFFSET = 0.62`), strong floor reflections, calibrated GLSL bloom, cornering spark streaks, and pillar lightning.
5. **Minimalist Integrated HUD (`hud.py`, `README.md`)**: Low-profile top telemetry strips, zero label over `my_pid` in `CHASE` mode, CC-BY-4.0 attribution in `README.md`.

## Phase Checklist
- [x] **Phase 0** — Asset Inspection (`panda3d-gltf`), `target_look.jpg` setup, `peer/gfx/bike_asset.py` dual-LOD `.bam` cache, V2 Gameplay QA Booth (`scripts/render_visual_qa.py`) & `VISUAL_OVERHAUL_V2_STATE.md`
- [ ] **Phase 1** — Cinematic Low Chase-Cam (`camera.py`) + Dark Mirror Floor + Monumental Megastructure (`scene.py`: pillars, ceiling, skylights, lightning, fog) — QA >= 9.0/10 vs `target_look.jpg`
- [ ] **Phase 2** — Real `TRON MOTO SDC` Integration + Surgical Neon Recoloring + Fitted Pilot + Incandescent Trails & Bloom (`bikes.py`, `pilot.py`, `trails.py`, `fx.py`) — QA >= 9.0/10 vs `target_look.jpg`
- [ ] **Phase 3** — Minimalist Integrated HUD (`hud.py`), `renderer.py` chase-mode label hiding, & CC-BY-4.0 Attribution in `README.md`
- [ ] **Phase 4** — Performance Optimization (`flattenStrong`, `.bam` cache, zero-leak verification, `p3tinydisplay` fallback, >= 60 FPS on `high`)
- [ ] **Phase 5** — Tests (`tests/gfx/` + full `unittest` suite 100%), `common.integrity --verify`, `verification-loop` & `delivery-gate`
- [ ] **Phase 6** — Final Side-by-Side Delivery (`tmp/qa_v2_sheet.png`, `tmp/qa_v2_a_chase.png`), `STATUS: COMPLETED`, clean commit

## Visual Iteration History
- *(Pending Phase 1 render)*
