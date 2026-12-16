"""Cabine de foto offscreen automatizada para QA visual V2 do DualNode 3D.

Gera 4 capturas full-res (1280x720) + prancha 2x2 (1920x1080) e metricas JSON
comparaveis diretamente com `docs/references/target_look.jpg`:
  (A) Gameplay Chase-Cam Baixa (moto azul + moto recolorida dourada lado a lado,
      rastros incandescentes, piso espelhado, pilares, teto e neblina)
  (B) Close-up Traseiro/3-4 (qualidade do modelo 3D real, encaixe do piloto
      e recoloracao cirurgica apenas nos neons mantendo chassi preto)
  (C) Curva Dinamica em Chase-Cam (banking de camera, lag lateral, faiscas)
  (D) Vista Ampla da Megaestrutura (pilares, raios eletricos, teto estrutural,
      piso espelhado e profundidade atmosferica)

Uso:
    .venv/bin/python3 scripts/render_visual_qa.py --quality high --out-dir tmp
"""

from __future__ import annotations

import argparse
import builtins
import json
import os
import sys
import time

# Permite executar diretamente via `python3 scripts/render_visual_qa.py`
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from peer.gfx.ascii_post import AsciiPostFX
from peer.gfx.bench import DEFAULT_NAMES, gerar_partida_sintetica
from peer.gfx.bikes import BikeManager
from peer.gfx.camera import CameraRig
from peer.gfx.fx import FxManager
from peer.gfx.hud import Hud
from peer.gfx.motion import MotionModel
from peer.gfx.palette import BG_COLOR, QUALITY_LEVELS, WALL_COLOR, player_color
from peer.gfx.scene import ArenaScene
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_END,
    PHASE_PLAYING,
    BikeState,
    FrameState,
    Pose,
)
from peer.gfx.timeline import Timeline
from peer.gfx.trails import TrailManager


def _open_offscreen_base(backend: str = "auto", width: int = 1280, height: int = 720):
    """Abre ShowBase offscreen com fallback seguro para p3tinydisplay."""
    from panda3d.core import loadPrcFileData, unloadPrcFile

    os.makedirs("logs", exist_ok=True)
    panda_log = os.path.join("logs", f"panda3d_qa_{os.getpid()}.log")
    loadPrcFileData("qa-base", "audio-library-name null")
    loadPrcFileData("qa-base", "window-type offscreen")
    loadPrcFileData("qa-base", "sync-video false")
    loadPrcFileData("qa-base", f"win-size {width} {height}")
    loadPrcFileData("qa-base", f"notify-output {panda_log}")
    loadPrcFileData("qa-base", "notify-level warning")

    prefer = "p3tinydisplay" if backend == "tinydisplay" else "p3headlessgl"
    page = loadPrcFileData("qa-display", f"load-display {prefer}")

    from direct.showbase.ShowBase import ShowBase

    try:
        base = ShowBase()
        return base, prefer
    except Exception:
        if backend == "headlessgl":
            raise
        ant = getattr(builtins, "base", None)
        if ant is not None:
            try:
                ant.destroy()
            except Exception:
                pass
        try:
            unloadPrcFile(page)
        except Exception:
            pass
        loadPrcFileData("qa-display-fb", "load-display p3tinydisplay")
        base = ShowBase()
        return base, "p3tinydisplay"


def _step_frames(
    base,
    scene: ArenaScene,
    bikes: BikeManager,
    trails: TrailManager,
    fx: FxManager,
    hud: Hud | None,
    poses: dict[int, Pose],
    frame: FrameState,
    count: int = 6,
    dt: float = 1.0 / 60.0,
    camera_mode: str = "CHASE",
) -> float:
    """Avanca `count` frames completos e devolve o tempo medio de frame em ms."""
    t0 = time.monotonic()
    for _ in range(count):
        for pid, pose in poses.items():
            wx, wy = scene.grid_to_world(pose.x, pose.y)
            if pose.alive:
                fx.emit_curve_sparks(pid, (wx, wy), pose.heading_deg, pose.roll_deg, player_color(pid))
                fx.emit_thruster_pulse(pid, (wx, wy), pose.heading_deg, pose.speed, player_color(pid))
            else:
                bike_st = frame.bikes.get(pid) if frame is not None else None
                if bike_st is not None and bike_st.reason != "DISC":
                    fx.emit_wreck_sparks(pid, (wx, wy), player_color(pid))
        try:
            bikes.apply(poses, frame=frame, dt=dt, camera_mode=camera_mode)
        except TypeError:
            bikes.apply(poses, frame=frame, dt=dt)
        trails.update(poses, frame)
        if hasattr(scene, "set_bike_lights") and hasattr(bikes, "active_bike_lights"):
            scene.set_bike_lights(bikes.active_bike_lights(frame))
        scene.update(dt, frame)
        fx.update(dt)
        if hud is not None:
            hud.update(frame, dt)
        base.taskMgr.step()
    base.graphicsEngine.renderFrame()
    elapsed_ms = ((time.monotonic() - t0) * 1000.0) / max(1, count)
    return elapsed_ms


def _capture_png(base, path: str) -> None:
    from panda3d.core import Filename

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    base.graphicsEngine.renderFrame()
    base.win.saveScreenshot(Filename.fromOsSpecific(os.path.abspath(path)))


def _compose_2x2_sheet(paths: list[str], out_path: str, cell_w: int = 960, cell_h: int = 540) -> None:
    """Monta prancha 2x2 em PNG usando PNMImage nativo do Panda3D (com fallback Pillow)."""
    from panda3d.core import Filename, PNMImage

    sheet = PNMImage(cell_w * 2, cell_h * 2, 3)
    sheet.fill(0.0, 0.0, 0.0)

    offsets = [(0, 0), (cell_w, 0), (0, cell_h), (cell_w, cell_h)]
    for path, (ox, oy) in zip(paths, offsets):
        src = PNMImage()
        if not src.read(Filename.fromOsSpecific(os.path.abspath(path))):
            continue
        scaled = PNMImage(cell_w, cell_h, 3)
        scaled.quickFilterFrom(src)
        sheet.copySubImage(scaled, ox, oy, 0, 0, cell_w, cell_h)

    # Divisoria fina entre quadrantes para leitura limpa
    for x in range(cell_w * 2):
        for dy in (-1, 0, 1):
            y = max(0, min(cell_h * 2 - 1, cell_h + dy))
            sheet.setXel(x, y, 0.08, 0.30, 0.55)
    for y in range(cell_h * 2):
        for dx in (-1, 0, 1):
            x = max(0, min(cell_w * 2 - 1, cell_w + dx))
            sheet.setXel(x, y, 0.08, 0.30, 0.55)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.write(Filename.fromOsSpecific(os.path.abspath(out_path)))


def _measure_space_luminance(png_path: str, sample_box: tuple[float, float, float, float]) -> dict:
    """Mede luminancia media/maxima em uma caixa normalizada (u0, v0, u1, v1) do PNG."""
    from panda3d.core import Filename, PNMImage

    img = PNMImage()
    if not img.read(Filename.fromOsSpecific(os.path.abspath(png_path))):
        return {"mean_lum": -1.0, "max_lum": -1.0, "p95_lum": -1.0}
    w, h = img.getXSize(), img.getYSize()
    x0 = max(0, int(w * sample_box[0]))
    y0 = max(0, int(h * sample_box[1]))
    x1 = min(w, int(w * sample_box[2]))
    y1 = min(h, int(h * sample_box[3]))
    lums: list[float] = []
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            r = img.getRed(x, y)
            g = img.getGreen(x, y)
            b = img.getBlue(x, y)
            lums.append(0.2126 * r + 0.7152 * g + 0.0722 * b)
    if not lums:
        return {"mean_lum": -1.0, "max_lum": -1.0, "p95_lum": -1.0}
    lums.sort()
    p50 = lums[len(lums) // 2]
    p95 = lums[int(len(lums) * 0.95)]
    return {
        "mean_lum": round(sum(lums) / len(lums), 5),
        "median_lum": round(p50, 5),
        "p95_lum": round(p95, 5),
        "max_lum": round(lums[-1], 5),
    }


def _build_showcase_state(scene: ArenaScene, bikes: BikeManager, trails: TrailManager, fx: FxManager):
    """Monta corrida lado a lado estilo target_look.jpg (Azul vs Dourado + oponentes)."""
    width, height = scene.width, scene.height
    names = {0: "Voce", 1: "Oponente", 2: "Verde", 3: "Magenta"}
    bikes.set_meta(my_pid=0, names=names)
    for pid in range(4):
        bikes.spawn(pid, player_color(pid))

    # Pista 40x20: Player 0 (Azul/Ciano) e Player 1 (Dourado) correndo para +X (R) lado a lado
    cells: dict[tuple[int, int], int] = {}
    for gx in range(7, 22):
        cells[(gx, 10)] = 0
    for gx in range(9, 23):
        cells[(gx, 9)] = 1
    # Player 2 (Verde) a frente em paralelo; Player 3 (Magenta) em curva mais distante
    for gx in range(18, 29):
        cells[(gx, 5)] = 2
    for gy in range(13, 17):
        cells[(27, gy)] = 3

    heads = {0: (21, 10), 1: (22, 9), 2: (28, 5), 3: (27, 16)}
    trails.reset(width, height)
    trails.rebuild_from_cells(cells, heads=heads)

    frame = FrameState(
        width=width,
        height=height,
        tick_ms=100,
        tick=42,
        alpha=0.5,
        phase=PHASE_PLAYING,
        countdown_s=0.0,
        bikes={
            0: BikeState(0, (20, 10), (21, 10), "R", True),
            1: BikeState(1, (21, 9), (22, 9), "R", True),
            2: BikeState(2, (27, 5), (28, 5), "R", True),
            3: BikeState(3, (27, 15), (27, 16), "D", True),
        },
        events=[],
        my_pid=0,
        names=names,
        status="",
        result=None,
        confirming=False,
    )

    # Moto 0 e Moto 1 lado a lado em alta velocidade (+X, heading=270), alinhadas com target_look.jpg
    poses = {
        0: Pose(x=21.2, y=10.0, heading_deg=270.0, roll_deg=-6.0, speed=14.0, alive=True),
        1: Pose(x=22.4, y=9.05, heading_deg=270.0, roll_deg=4.0, speed=14.0, alive=True),
        2: Pose(x=28.4, y=5.0, heading_deg=270.0, roll_deg=0.0, speed=12.0, alive=True),
        3: Pose(x=27.0, y=16.2, heading_deg=180.0, roll_deg=-12.0, speed=12.0, alive=True),
    }

    return frame, poses


def _check_scene_invariants(scene: ArenaScene, bikes: BikeManager) -> dict:
    """Inspeciona invariantes tecnicos de cena e mascaras de reflexo."""
    from panda3d.core import BitMask32

    refl_mask = getattr(scene, "refl_mask", getattr(scene, "_refl_mask", BitMask32.bit(1)))
    max_wall_z = 0.0
    for wnp in getattr(scene, "_wall_nodes", []):
        if wnp is not None and not wnp.isEmpty():
            bounds = wnp.getTightBounds()
            if bounds is not None:
                max_wall_z = max(max_wall_z, float(bounds[1].z))

    billboards_hidden = True
    for vis in bikes._bikes.values():
        if vis.name_anchor is None or vis.name_anchor.isEmpty():
            continue
        if not vis.name_anchor.isHidden(refl_mask):
            billboards_hidden = False

    return {
        "max_wall_z": round(max_wall_z, 4),
        "billboards_hidden_from_refl": billboards_hidden,
        "has_glsl": bool(getattr(scene, "_use_glsl", False)),
        "has_reflection": getattr(scene, "_refl_tex", None) is not None,
        "has_bloom": getattr(scene, "_filters", None) is not None,
    }


def run_qa(
    quality: str = "high",
    out_dir: str = "tmp",
    prefix: str = "qa_v2",
    backend: str = "auto",
) -> dict:
    """Renderiza as 4 vistas de QA V2, gera a prancha 2x2 e salva metricas."""
    os.makedirs(out_dir, exist_ok=True)
    base, used_backend = _open_offscreen_base(backend=backend)
    scene = None
    bikes = None
    trails = None
    fx = None
    hud = None

    path_a = os.path.join(out_dir, f"{prefix}_a_chase.png")
    path_b = os.path.join(out_dir, f"{prefix}_b_recolor_closeup.png")
    path_c = os.path.join(out_dir, f"{prefix}_c_corner_chase.png")
    path_d = os.path.join(out_dir, f"{prefix}_d_megastructure.png")
    path_sheet = os.path.join(out_dir, f"{prefix}_sheet.png")
    path_metrics = os.path.join(out_dir, f"{prefix}_metrics.json")

    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)
        if getattr(base, "camLens", None) is not None:
            base.camLens.setMinFov(47.0)
            base.camLens.setNear(0.05)
            base.camLens.setFar(1200.0)

        scene = ArenaScene(base, 40, 20, quality=quality)
        bikes = BikeManager(base, scene, quality=quality)
        trails = TrailManager(base, scene, quality=quality)
        fx = FxManager(base, scene, quality=quality)
        hud = Hud(base, quality=quality)

        # ---- VISTA A: Gameplay Chase-Cam Baixa (espelho de target_look.jpg) ----
        frame_a, poses_a = _build_showcase_state(scene, bikes, trails, fx)
        if getattr(hud, "_root", None) is not None and not hud._root.isEmpty():
            hud._root.show()
        rig = CameraRig(base, scene)
        rig.set_mode("CHASE")
        hud.set_camera_mode("CHASE")
        for _ in range(10):
            rig.update(0.05, frame_a, poses_a)
        # Garante enquadramento baixo proximo ao chao mesmo se CameraRig ainda estiver na Fase 0
        if base.camera.getZ() > 1.5:
            wx0, wy0 = scene.grid_to_world(poses_a[0].x, poses_a[0].y)
            base.camera.setPos(wx0 - 2.35, wy0 - 0.35, 0.76)
            base.camera.lookAt(wx0 + 5.6, wy0 + 0.35, 0.56)
            base.camera.setR(-3.5)
        frame_ms = _step_frames(
            base, scene, bikes, trails, fx, hud, poses_a, frame_a, count=10, camera_mode="CHASE"
        )
        _capture_png(base, path_a)

        # ---- VISTA B: Close-up Traseiro/3-4 (Asset real + Piloto + Recoloracao cirurgica) ----
        if getattr(hud, "_root", None) is not None and not hud._root.isEmpty():
            hud._root.hide()
        wx0, wy0 = scene.grid_to_world(poses_a[0].x, poses_a[0].y)
        base.camera.setPos(wx0 - 1.15, wy0 - 1.48, 0.66)
        base.camera.lookAt(wx0 + 0.55, wy0 + 0.45, 0.32)
        base.camera.setR(0.0)
        _step_frames(base, scene, bikes, trails, fx, None, poses_a, frame_a, count=6, camera_mode="CHASE")
        _capture_png(base, path_b)

        # ---- VISTA C: Curva Dinamica dirigida pelo CameraRig real ----
        fx.reset()
        trails.reset(40, 20)
        cells_c: dict[tuple[int, int], int] = {}
        for gx in range(8, 18):
            cells_c[(gx, 12)] = 0
        for gy in range(12, 7, -1):
            cells_c[(17, gy)] = 0
        for gx in range(10, 21):
            cells_c[(gx, 9)] = 1
        trails.rebuild_from_cells(cells_c, heads={0: (17, 8), 1: (20, 9)})
        poses_c = dict(poses_a)
        poses_c[0] = Pose(x=17.3, y=7.9, heading_deg=330.0, roll_deg=-24.0, speed=14.0, alive=True)
        poses_c[1] = Pose(x=20.4, y=9.0, heading_deg=270.0, roll_deg=0.0, speed=14.0, alive=True)
        rig_c = CameraRig(base, scene)
        rig_c.set_mode("CHASE")
        # Pré-aquece com reta anterior para gerar lag lateral e banking reais na curva
        rig_c.update(0.05, frame_a, {0: Pose(x=17.0, y=9.5, heading_deg=285.0, roll_deg=-10.0, speed=14.0, alive=True)})
        for _ in range(8):
            rig_c.update(0.025, frame_a, poses_c)
        _step_frames(base, scene, bikes, trails, fx, None, poses_c, frame_a, count=10, camera_mode="CHASE")
        rig_c.destroy()
        _capture_png(base, path_c)

        # ---- VISTA D: Vista Ampla da Megaestrutura (pilares, raios, teto, piso espelhado) ----
        base.camera.setPos(-16.5, -14.5, 3.6)
        base.camera.lookAt(8.0, 2.0, 3.2)
        base.camera.setR(0.0)
        _step_frames(base, scene, bikes, trails, fx, None, poses_a, frame_a, count=8, camera_mode="OVERVIEW")
        _capture_png(base, path_d)

        _compose_2x2_sheet([path_a, path_b, path_c, path_d], path_sheet)

        invariants = _check_scene_invariants(scene, bikes)
        rig.destroy()

        metrics = {
            "backend": used_backend,
            "quality": quality,
            "avg_frame_ms": round(frame_ms, 2),
            "approx_fps": round(1000.0 / max(frame_ms, 0.01), 1),
            "invariants": invariants,
            "outputs": {
                "sheet": path_sheet,
                "view_a": path_a,
                "view_b": path_b,
                "view_c": path_c,
                "view_d": path_d,
            },
        }
        with open(path_metrics, "w", encoding="utf-8") as fh:
            json.dump(metrics, fh, indent=2)
        return metrics
    finally:
        if hud is not None:
            hud.destroy()
        if fx is not None:
            fx.destroy()
        if trails is not None:
            trails.destroy()
        if bikes is not None:
            bikes.destroy()
        if scene is not None:
            scene.destroy()
        base.destroy()


def run_ascii_qa(
    quality: str = "high",
    out_dir: str = "docs/img",
    backend: str = "auto",
) -> dict:
    """Captura pares ANTES/DEPOIS dos 4 momentos de partida com `AsciiPostFX`."""
    os.makedirs(out_dir, exist_ok=True)
    base, used_backend = _open_offscreen_base(backend=backend)
    scene = bikes = trails = fx = camera = hud = post = None
    outputs: dict[str, str] = {}

    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)
        if getattr(base, "camLens", None) is not None:
            base.camLens.setMinFov(47.0)
            base.camLens.setNear(0.05)
            base.camLens.setFar(1200.0)

        width, height = 40, 20
        welcome, registros = gerar_partida_sintetica(width=width, height=height)
        tick_ms = int(welcome.get("tick_ms", 60))
        timeline = Timeline(tick_ms=tick_ms)
        motion = MotionModel(tick_ms=tick_ms)

        scene = ArenaScene(base, width, height, quality=quality)
        bikes = BikeManager(base, scene, quality=quality)
        trails = TrailManager(base, scene, quality=quality)
        camera = CameraRig(base, scene)
        fx = FxManager(base, scene, quality=quality, on_shake=camera.shake)
        hud = Hud(base, quality=quality)
        post = AsciiPostFX(preset=quality, enabled=False)
        post.setup(base, base.render, base.cam)

        t_sim = 100.0
        timeline.reset(width, height, welcome["players"], tick_ms=tick_ms, countdown_ms=2600, t_welcome=t_sim, now=t_sim)
        timeline.set_meta(my_pid=0, names=DEFAULT_NAMES, status="", result=None, confirming=False, now=t_sim)
        f0 = timeline.sample(t_sim)
        motion.reset(f0)
        for pid in f0.bikes:
            bikes.spawn(pid, player_color(pid))
        trails.reset(width, height)

        sim_dt = 1.0 / 60.0
        reg_idx = 0
        next_push_t = t_sim + 18 * sim_dt
        saved: set[str] = set()
        post_elim = 0

        def _cap_pair(tag: str, slug: str) -> None:
            p_bef = os.path.join(out_dir, f"ascii_post_{slug}_before.png")
            p_aft = os.path.join(out_dir, f"ascii_post_{slug}_after.png")
            post.set_params(enabled=False)
            _capture_png(base, p_bef)
            post.set_params(enabled=True)
            _capture_png(base, p_aft)
            post.set_params(enabled=False)
            outputs[f"{tag}_before"] = p_bef
            outputs[f"{tag}_after"] = p_aft
            saved.add(tag)

        for i in range(260):
            t_sim += sim_dt
            if i >= 18 and reg_idx < len(registros) and t_sim >= next_push_t:
                timeline.push_record(registros[reg_idx], now=t_sim)
                reg_idx += 1
                next_push_t = t_sim + (tick_ms / 1000.0) * 0.9

            frame = timeline.sample(now=t_sim)
            poses = motion.update(frame, sim_dt)
            saw_elim = False
            for ev in frame.events:
                if ev.kind == EVENT_ELIMINATED and ev.pid is not None:
                    saw_elim = True
                    bikes.kill(ev.pid, ev.reason)
                    trails.on_eliminated(ev.pid)
                    if ev.cell is not None:
                        wx, wy = scene.grid_to_world(ev.cell[0], ev.cell[1])
                        fx.explode(ev.pid, (wx, wy), player_color(ev.pid), ev.reason)
                        scene.flash((wx, wy), player_color(ev.pid), strength=1.0)
                elif ev.kind == EVENT_END and ev.result is not None:
                    winner = ev.result.get("winner") if isinstance(ev.result, dict) else None
                    if winner is not None and winner in frame.bikes:
                        c = frame.bikes[winner].cell
                        wx, wy = scene.grid_to_world(c[0], c[1])
                        fx.celebrate(winner, (wx, wy), player_color(winner))
                    else:
                        fx.celebrate(None, (0.0, 0.0), WALL_COLOR)

            scene.set_bike_lights(bikes.active_bike_lights(frame))
            scene.update(sim_dt, frame)
            bikes.apply(poses, frame=frame, dt=sim_dt, camera_mode=camera.mode)
            trails.update(poses, frame)
            fx.update(sim_dt)
            camera.update(sim_dt, frame, poses)
            hud.set_camera_mode(camera.mode)
            hud.update(frame, sim_dt)
            base.taskMgr.step()

            if i == 3 and "01" not in saved:
                camera.set_mode("CHASE")
                camera.update(0.1, frame, poses)
                base.camera.setPos(0.0, -16.0, 6.8)
                base.camera.lookAt(0.0, 0.0, 0.4)
                hud.set_camera_mode("OVERVIEW")
                hud.update(frame, 0.0)
                base.taskMgr.step()
                _cap_pair("01", "01_arena_vazia")
            elif i >= 72 and frame.tick >= 16 and "02" not in saved and not saw_elim:
                camera.set_mode("CHASE")
                for _ in range(6):
                    camera.update(0.05, frame, poses)
                hud.set_camera_mode("CHASE")
                hud.update(frame, 0.0)
                base.taskMgr.step()
                _cap_pair("02", "02_meio_partida")
            if saw_elim and "03" not in saved:
                post_elim = 1
            elif post_elim > 0 and "03" not in saved:
                post_elim += 1
                if post_elim >= 3:
                    camera.set_mode("CHASE")
                    camera.update(0.05, frame, poses)
                    base.taskMgr.step()
                    _cap_pair("03", "03_explosao")
            if frame.phase == "ENDED" and "04" not in saved:
                camera.set_mode("CHASE")
                camera.update(0.05, frame, poses)
                base.camera.setPos(0.0, -15.0, 6.2)
                base.camera.lookAt(0.0, 0.0, 0.6)
                base.taskMgr.step()
                _cap_pair("04", "04_tela_final")
                break

        return {"backend": used_backend, "quality": quality, "outputs": outputs}
    finally:
        for obj in (post, hud, fx, trails, bikes, camera, scene):
            if obj is not None:
                obj.destroy()
        base.destroy()


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI da cabine de QA visual offscreen."""
    parser = argparse.ArgumentParser(description="Renderiza prancha 2x2 de QA visual do DualNode 3D")
    parser.add_argument("--quality", choices=QUALITY_LEVELS, default="high")
    parser.add_argument("--out-dir", default="tmp")
    parser.add_argument("--prefix", default="qa_v2")
    parser.add_argument("--backend", choices=("auto", "headlessgl", "tinydisplay"), default="auto")
    parser.add_argument("--ascii-post", choices=("on", "off"), default="on")
    parser.add_argument("--ascii-qa", action="store_true", help="gera pares ANTES/DEPOIS dos 4 momentos ASCII")
    args = parser.parse_args(argv)

    if args.ascii_qa:
        metrics = run_ascii_qa(quality=args.quality, out_dir=args.out_dir, backend=args.backend)
    else:
        metrics = run_qa(
            quality=args.quality,
            out_dir=args.out_dir,
            prefix=args.prefix,
            backend=args.backend,
        )
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
