"""Cabine de foto offscreen automatizada para QA visual do DualNode 3D.

Gera 4 capturas full-res (1280x720) + prancha 2x2 (1920x1080) e metricas JSON:
  (A) Close-up 3/4 baixo da moto + piloto detalhado + reflexo no piso
  (B) Vista lateral pura (proporcao das rodas hubless e postura do piloto)
  (C) Vista de gameplay 3/4 (pista azul fluorescente, rastros semitransparentes,
      4 estados de moto e fundo 100% preto com estrelas)
  (D) Vista da borda da arena (ausencia de paredes terminando no vazio) + VFX
      de colisao/desintegracao e propulsao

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

from peer.gfx.bikes import BikeManager
from peer.gfx.fx import FxManager
from peer.gfx.hud import Hud
from peer.gfx.palette import BG_COLOR, QUALITY_LEVELS, player_color
from peer.gfx.scene import ArenaScene
from peer.gfx.state import (
    PHASE_PLAYING,
    BikeState,
    FrameState,
    Pose,
)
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
    """Monta cena rica com 4 estados de moto, rastros e VFX."""
    width, height = scene.width, scene.height
    names = {0: "Voce", 1: "Oponente", 2: "Abatida", 3: "Glitch"}
    bikes.set_meta(my_pid=0, names=names)
    for pid in range(4):
        bikes.spawn(pid, player_color(pid))

    # Constroi rastros realistas (incluindo curvas 90 graus)
    cells: dict[tuple[int, int], int] = {}
    # Player 0 (Ciano): sobe, vira a direita em direcao ao centro
    for gx in range(8, 16):
        cells[(gx, 10)] = 0
    for gy in range(10, 14):
        cells[(15, gy)] = 0
    # Opponent 1 (Laranja): cruza paralelo perto da borda superior/direita
    for gx in range(28, 17, -1):
        cells[(gx, 7)] = 1
    for gy in range(7, 13):
        cells[(18, gy)] = 1
    # Eliminated 2 (Verde): rastro abatido continuo (sem sobrescrever Glitch)
    for gx in range(18, 25):
        cells[(gx, 15)] = 2
    # Glitch 3 (Magenta): rastro antes de desconectar (limpo sobre piso escuro sem colidir com rastro amarelo)
    for gy in range(14, 10, -1):
        cells[(22, gy)] = 3

    heads = {0: (15, 13), 1: (18, 12), 2: (24, 15), 3: (22, 11)}
    trails.reset(width, height)
    trails.rebuild_from_cells(cells, heads=heads)

    frame = FrameState(
        width=width,
        height=height,
        tick_ms=100,
        tick=28,
        alpha=0.5,
        phase=PHASE_PLAYING,
        countdown_s=0.0,
        bikes={
            0: BikeState(0, (15, 12), (15, 13), "D", True),
            1: BikeState(1, (18, 11), (18, 12), "D", True),
            2: BikeState(2, (23, 15), (24, 15), "R", False, reason="TRAIL"),
            3: BikeState(3, (22, 12), (22, 11), "U", False, reason="DISC"),
        },
        events=[],
        my_pid=0,
        names=names,
        status="",
        result=None,
        confirming=False,
    )

    poses = {
        0: Pose(x=15.0, y=13.2, heading_deg=218.0, roll_deg=-20.0, speed=11.0, alive=True),
        1: Pose(x=18.2, y=12.4, heading_deg=180.0, roll_deg=0.0, speed=10.5, alive=True),
        2: Pose(x=24.2, y=15.0, heading_deg=270.0, roll_deg=0.0, speed=0.0, alive=False),
        3: Pose(x=22.0, y=10.8, heading_deg=0.0, roll_deg=0.0, speed=0.0, alive=False),
    }

    bikes.kill(2, "TRAIL")
    trails.on_eliminated(2)
    bikes.kill(3, "DISC")
    trails.on_eliminated(3)

    # Dispara faiscas de curva + propulsor no player 0/1, faiscas residuais na abatida e glitch DISC
    for pid_v in (0, 1):
        wx_v, wy_v = scene.grid_to_world(poses[pid_v].x, poses[pid_v].y)
        fx.emit_thruster_pulse(pid_v, (wx_v, wy_v), poses[pid_v].heading_deg, poses[pid_v].speed, player_color(pid_v))
    wx0, wy0 = scene.grid_to_world(poses[0].x, poses[0].y)
    fx.emit_curve_sparks(0, (wx0, wy0), poses[0].heading_deg, poses[0].roll_deg, player_color(0))
    wx2, wy2 = scene.grid_to_world(poses[2].x, poses[2].y)
    fx.emit_wreck_sparks(2, (wx2, wy2), player_color(2))
    wx3, wy3 = scene.grid_to_world(poses[3].x, poses[3].y)
    fx.explode(3, (wx3, wy3), player_color(3), "DISC")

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
    prefix: str = "qa",
    backend: str = "auto",
) -> dict:
    """Renderiza as 4 vistas de QA, gera a prancha 2x2 e salva metricas."""
    os.makedirs(out_dir, exist_ok=True)
    base, used_backend = _open_offscreen_base(backend=backend)
    scene = None
    bikes = None
    trails = None
    fx = None
    hud = None

    path_a = os.path.join(out_dir, f"{prefix}_a_closeup.png")
    path_b = os.path.join(out_dir, f"{prefix}_b_side.png")
    path_c = os.path.join(out_dir, f"{prefix}_c_gameplay.png")
    path_d = os.path.join(out_dir, f"{prefix}_d_edge_vfx.png")
    path_sheet = os.path.join(out_dir, f"{prefix}_sheet.png")
    path_metrics = os.path.join(out_dir, f"{prefix}_metrics.json")

    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)
        if getattr(base, "camLens", None) is not None:
            base.camLens.setFov(42.0)
            base.camLens.setNear(0.05)
            base.camLens.setFar(1200.0)

        scene = ArenaScene(base, 40, 20, quality=quality)
        bikes = BikeManager(base, scene, quality=quality)
        trails = TrailManager(base, scene, quality=quality)
        fx = FxManager(base, scene, quality=quality)
        hud = Hud(base, quality=quality)

        # ---- VISTAS A & B: Moto heroica isolada em close-up 3/4 e lateral pura ----
        bikes.set_meta(my_pid=0, names={0: "PILOTO-01"})
        bikes.spawn(0, player_color(0))
        hero_pose = {0: Pose(x=20.0, y=10.0, heading_deg=270.0, roll_deg=-10.0, speed=11.0, alive=True)}
        hero_frame = FrameState(
            width=40,
            height=20,
            tick_ms=100,
            tick=10,
            alpha=0.5,
            phase=PHASE_PLAYING,
            countdown_s=0.0,
            bikes={0: BikeState(0, (19, 10), (20, 10), "R", True)},
            events=[],
            my_pid=0,
            names={0: "PILOTO-01"},
            status="",
            result=None,
            confirming=False,
        )
        # Curto rastro saindo exatamente do emissor traseiro da moto heroica
        trails.reset(40, 20)
        trails.rebuild_from_cells({(16, 10): 0, (17, 10): 0, (18, 10): 0, (19, 10): 0, (20, 10): 0}, heads={0: (20, 10)})

        # Esconde HUD 2D e etiqueta 3D apenas nos closes de estudio A e B (visiveis em C e D)
        if getattr(hud, "_root", None) is not None and not hud._root.isEmpty():
            hud._root.hide()
        if 0 in bikes._bikes:
            bikes._bikes[0].name_anchor.hide()

        wx_h, wy_h = scene.grid_to_world(20.0, 10.0)
        # Vista A: Close-up 3/4 frontal-lateral baixo mostrando moto + piloto + reflexo completo no piso
        base.camera.setPos(wx_h + 1.50, wy_h - 1.24, 0.58)
        base.camera.lookAt(wx_h + 0.16, wy_h, 0.24)
        fx.emit_curve_sparks(0, (wx_h, wy_h), 270.0, -18.0, player_color(0))
        _step_frames(base, scene, bikes, trails, fx, None, hero_pose, hero_frame, count=8)
        _capture_png(base, path_a)

        # Vista B: Vista lateral pura (sem inclinacao para inspecionar proporcao de rodas hubless + piloto + reflexo)
        hero_pose_flat = {0: Pose(x=20.0, y=10.0, heading_deg=270.0, roll_deg=0.0, speed=11.0, alive=True)}
        base.camera.setPos(wx_h + 0.16, wy_h - 1.98, 0.30)
        base.camera.lookAt(wx_h + 0.16, wy_h, 0.25)
        _step_frames(base, scene, bikes, trails, fx, None, hero_pose_flat, hero_frame, count=6)
        _capture_png(base, path_b)

        # ---- VISTA C: Gameplay 3/4 com 4 estados, rastros, estrelas e HUD ----
        fx.reset()
        bikes.destroy()
        bikes = BikeManager(base, scene, quality=quality)
        frame_c, poses_c = _build_showcase_state(scene, bikes, trails, fx)
        if getattr(hud, "_root", None) is not None and not hud._root.isEmpty():
            hud._root.show()
        cx, cy = scene.grid_to_world(19.5, 11.5)
        base.camera.setPos(cx - 10.5, cy - 15.5, 9.2)
        base.camera.lookAt(cx, cy + 1.0, 0.4)
        frame_ms = _step_frames(base, scene, bikes, trails, fx, hud, poses_c, frame_c, count=14)
        _capture_png(base, path_c)

        # ---- VISTA D: Borda da arena (sem parede) + vazio espacial + explosao VFX ----
        if getattr(hud, "_root", None) is not None and not hud._root.isEmpty():
            hud._root.hide()
        # Moto 1 chegando perto da borda leste + explosao WALL na borda
        ex, ey = scene.grid_to_world(39.4, 9.5)
        fx.explode(1, (ex, ey), player_color(1), "WALL")
        poses_d = dict(poses_c)
        poses_d[0] = Pose(x=36.8, y=10.5, heading_deg=270.0, roll_deg=-14.0, speed=12.0, alive=True)
        # Camera posicionada fora do canto sudeste olhando ao longo da borda para o vazio
        base.camera.setPos(ex + 4.2, ey - 5.2, 2.2)
        base.camera.lookAt(ex - 2.5, ey + 2.0, 0.2)
        _step_frames(base, scene, bikes, trails, fx, None, poses_d, frame_c, count=8)
        _capture_png(base, path_d)

        # Prancha 2x2
        _compose_2x2_sheet([path_a, path_b, path_c, path_d], path_sheet)

        invariants = _check_scene_invariants(scene, bikes)
        space_d_upper = _measure_space_luminance(path_d, (0.02, 0.02, 0.45, 0.25))
        space_d_right = _measure_space_luminance(path_d, (0.68, 0.02, 0.98, 0.35))

        metrics = {
            "backend": used_backend,
            "quality": quality,
            "avg_frame_ms": round(frame_ms, 2),
            "approx_fps": round(1000.0 / max(frame_ms, 0.01), 1),
            "invariants": invariants,
            "space_lum_d_upper": space_d_upper,
            "space_lum_d_right": space_d_right,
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


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI da cabine de QA visual offscreen."""
    parser = argparse.ArgumentParser(description="Renderiza prancha 2x2 de QA visual do DualNode 3D")
    parser.add_argument("--quality", choices=QUALITY_LEVELS, default="high")
    parser.add_argument("--out-dir", default="tmp")
    parser.add_argument("--prefix", default="qa")
    parser.add_argument("--backend", choices=("auto", "headlessgl", "tinydisplay"), default="auto")
    args = parser.parse_args(argv)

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
