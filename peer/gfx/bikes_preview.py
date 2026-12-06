"""Preview visual isolado das motos 3D e do movimento em zigue-zague (Agente 3).

Uso:
    python3 -m peer.gfx.bikes_preview
    python3 -m peer.gfx.bikes_preview --offscreen --save docs/img/bikes_preview.png
    python3 -m peer.gfx.bikes_preview --offscreen --scenario showcase --save docs/img/bikes_showcase.png
    python3 -m peer.gfx.bikes_preview --offscreen --scenario closeup --save docs/img/bikes_closeup.png
"""

import argparse
import builtins
import logging
import math
import os
import sys
import time

from peer.gfx.bikes import BikeManager
from peer.gfx.motion import MotionModel
from peer.gfx.palette import (
    BG_COLOR,
    CELL_SIZE,
    DIR_DELTA,
    FLOOR_COLOR,
    GRID_COLOR,
    QUALITY_LEVELS,
    TAIL_OFFSET,
    WALL_COLOR,
    player_color,
)
from peer.gfx.scene import ArenaScene
from peer.gfx.state import (
    EVENT_ELIMINATED,
    PHASE_PLAYING,
    PHASE_WAITING,
    BikeState,
    FrameState,
    GfxEvent,
    Pose,
)
from peer.gfx.timeline import Timeline

_log = logging.getLogger("dualnode.gfx.bikes_preview")


def _abrir_showbase_preview(offscreen: bool):
    from panda3d.core import loadPrcFileData

    os.makedirs("logs", exist_ok=True)
    panda_log = os.path.join("logs", f"panda3d_preview_{os.getpid()}.log")
    loadPrcFileData("preview-base", "audio-library-name null")
    loadPrcFileData("preview-base", "window-title DualNode Bikes Preview")
    loadPrcFileData("preview-base", "sync-video false")
    loadPrcFileData("preview-base", "win-size 1280 720")
    loadPrcFileData("preview-base", f"notify-output {panda_log}")
    loadPrcFileData("preview-base", "notify-level warning")

    if offscreen:
        loadPrcFileData("preview-offscreen", "window-type offscreen")
        loadPrcFileData("preview-offscreen", "load-display p3headlessgl")
        from direct.showbase.ShowBase import ShowBase

        try:
            return ShowBase()
        except Exception:
            base_ant = getattr(builtins, "base", None)
            if base_ant is not None:
                try:
                    base_ant.destroy()
                except Exception:
                    pass
            loadPrcFileData("preview-offscreen-fb", "load-display p3tinydisplay")
            return ShowBase()

    from direct.showbase.ShowBase import ShowBase

    return ShowBase()


def _criar_chao_e_luzes_preview(base, scene: ArenaScene, width: int, height: int):
    """Cria palco de fallback caso `ArenaScene` seja um stub sem geometria própria."""
    if getattr(scene, "root", None) is not None:
        return base.render.attachNewNode("preview_stage")

    from panda3d.core import AmbientLight, CardMaker, DirectionalLight, LineSegs

    root = base.render.attachNewNode("preview_stage")

    amb = AmbientLight("prev_amb")
    amb.setColor((0.35, 0.40, 0.52, 1.0))
    amb_np = root.attachNewNode(amb)
    base.render.setLight(amb_np)

    d1 = DirectionalLight("prev_key")
    d1.setColor((1.15, 1.18, 1.25, 1.0))
    d1_np = root.attachNewNode(d1)
    d1_np.setHpr(35, -52, 0)
    base.render.setLight(d1_np)

    d2 = DirectionalLight("prev_rim")
    d2.setColor((0.35, 0.55, 0.85, 1.0))
    d2_np = root.attachNewNode(d2)
    d2_np.setHpr(-145, -25, 0)
    base.render.setLight(d2_np)

    half_w = width * CELL_SIZE * 0.5
    half_h = height * CELL_SIZE * 0.5

    cm = CardMaker("prev_floor")
    cm.setFrame(-half_w, half_w, -half_h, half_h)
    floor = root.attachNewNode(cm.generate())
    floor.setP(-90)
    floor.setZ(0.0)
    floor.setColor(*FLOOR_COLOR, 1.0)

    segs = LineSegs("prev_grid")
    segs.setThickness(1.0)
    segs.setColor(*GRID_COLOR, 1.0)
    for ix in range(width + 1):
        wx = -half_w + ix * CELL_SIZE
        segs.moveTo(wx, -half_h, 0.004)
        segs.drawTo(wx, half_h, 0.004)
    for iy in range(height + 1):
        wy = -half_h + iy * CELL_SIZE
        segs.moveTo(-half_w, wy, 0.004)
        segs.drawTo(half_w, wy, 0.004)
    grid_np = root.attachNewNode(segs.create())
    grid_np.setLightOff()

    borda = LineSegs("prev_border")
    borda.setThickness(2.2)
    borda.setColor(*WALL_COLOR, 1.0)
    for z in (0.01, 0.65):
        borda.moveTo(-half_w, -half_h, z)
        borda.drawTo(half_w, -half_h, z)
        borda.drawTo(half_w, half_h, z)
        borda.drawTo(-half_w, half_h, z)
        borda.drawTo(-half_w, -half_h, z)
    border_np = root.attachNewNode(borda.create())
    border_np.setLightOff()

    return root


class _DebugTailRibbon:
    """Fita fina auxiliar do preview para inspecionar a continuidade do rastro na curva."""

    def __init__(self, parent, scene: ArenaScene, color: tuple[float, float, float]) -> None:
        self.parent = parent
        self.scene = scene
        self.color = color
        self.points: list[tuple[float, float]] = []
        self.node = None

    def add_pose(self, pose: Pose) -> None:
        rad = math.radians(pose.heading_deg)
        fx, fy = -math.sin(rad), -math.cos(rad)
        tx = pose.x - TAIL_OFFSET * fx
        ty = pose.y - TAIL_OFFSET * fy
        wx, wy = self.scene.grid_to_world(tx, ty)
        if self.points:
            px, py = self.points[-1]
            if math.hypot(wx - px, wy - py) < 0.03:
                return
        self.points.append((wx, wy))
        if len(self.points) > 180:
            self.points = self.points[-180:]
        self._rebuild()

    def _rebuild(self) -> None:
        if len(self.points) < 2:
            return
        from panda3d.core import LineSegs

        if self.node is not None:
            self.node.removeNode()
        segs = LineSegs("debug_tail")
        segs.setThickness(3.5)
        r, g, b = self.color
        segs.setColor(r, g, b, 0.95)
        segs.moveTo(self.points[0][0], self.points[0][1], 0.08)
        for wx, wy in self.points[1:]:
            segs.drawTo(wx, wy, 0.08)
        self.node = self.parent.attachNewNode(segs.create())
        self.node.setLightOff()


def _zigzag_next_dir(step_idx: int) -> str:
    """Padrão contínuo em zigue-zague que alterna curvas suaves D/R/U/R/D/L."""
    ciclo = (
        "R", "R",
        "D", "D",
        "R", "R",
        "U", "U",
        "R", "R",
        "D", "D",
        "L", "L",
        "D", "D",
        "L", "L",
        "U", "U",
        "L", "L",
        "U", "U",
    )
    return ciclo[step_idx % len(ciclo)]


def _executar_zigzag(base, scene: ArenaScene, bikes: BikeManager, stage_root, args) -> None:
    width, height = scene.width, scene.height
    start_x, start_y, start_d = 4, 6, "R"
    tl = Timeline(tick_ms=110)
    tl.reset(width, height, [{"pid": 0, "x": start_x, "y": start_y, "dir": start_d}], 110, now=0.0)
    tl.set_meta(my_pid=0, names={0: "Voce (Zigue-Zague)"})

    motion = MotionModel(110)
    f0 = tl.sample(0.0)
    motion.reset(f0)
    bikes.spawn(0, player_color(0))

    ribbon = _DebugTailRibbon(stage_root, scene, player_color(0))
    cur_x, cur_y = start_x, start_y
    next_push_t = 0.0
    tick_n = 0
    sim_t = 0.0
    dt = 1.0 / 60.0

    # Pré-aquece e avança até o quadro alvo para captura ou segue contínuo se interativo
    target_frames = args.frames if args.save else 600
    running = True

    def on_close(*_a):
        nonlocal running
        running = False

    if base.win is not None and hasattr(base.win, "setCloseRequestEvent"):
        base.win.setCloseRequestEvent("prev-close")
        base.accept("prev-close", on_close)
    base.accept("escape", on_close)
    base.accept("q", on_close)

    frame_i = 0
    while running:
        if base.win is None or (hasattr(base.win, "isClosed") and base.win.isClosed()):
            break

        while sim_t >= next_push_t:
            tick_n += 1
            d = _zigzag_next_dir(tick_n - 1)
            dx, dy = DIR_DELTA[d]
            nx = max(1, min(width - 2, cur_x + dx))
            ny = max(1, min(height - 2, cur_y + dy))
            if (nx, ny) == (cur_x, cur_y):
                d = "L" if cur_x >= width - 2 else "R"
                dx, dy = DIR_DELTA[d]
                nx, ny = cur_x + dx, cur_y + dy
            cur_x, cur_y = nx, ny
            tl.push_record({"n": tick_n, "mv": [[0, cur_x, cur_y]], "el": [], "end": None}, now=sim_t)
            next_push_t += 0.11

        frame = tl.sample(sim_t)
        poses = motion.update(frame, dt)
        bikes.apply(poses, frame=frame, dt=dt)
        scene.update(dt, frame)

        p0 = poses.get(0)
        if p0 is not None:
            ribbon.add_pose(p0)
            wx, wy = scene.grid_to_world(p0.x, p0.y)
            # Câmera acompanha suavemente a moto em ângulo 3/4 baixo para ver curva e roll
            base.camera.setPos(wx - 2.2, wy - 3.0, 1.85)
            base.camera.lookAt(wx + 0.25, wy + 0.15, 0.20)

        base.taskMgr.step()
        frame_i += 1
        sim_t += dt

        if args.save and frame_i >= target_frames:
            break
        if not args.offscreen:
            time.sleep(max(0.0, dt * 0.5))


def _executar_showcase(base, scene: ArenaScene, bikes: BikeManager, stage_root, args) -> None:
    """Cenário estático/animado com 4 motos: curva + destaque, reta, abatida e glitch DISC."""
    tl = Timeline(tick_ms=100)
    players = [
        {"pid": 0, "x": 8, "y": 5, "dir": "R"},
        {"pid": 1, "x": 10, "y": 4, "dir": "D"},
        {"pid": 2, "x": 12, "y": 6, "dir": "L"},
        {"pid": 3, "x": 10, "y": 8, "dir": "U"},
    ]
    tl.reset(scene.width, scene.height, players, 100, now=0.0)
    names = {0: "Voce", 1: "Laranja", 2: "Abatida", 3: "Glitch"}
    tl.set_meta(my_pid=0, names=names)

    mm = MotionModel(100)
    mm.reset(tl.sample(0.0))
    for pid in range(4):
        bikes.spawn(pid, player_color(pid))

    # Ciclo 1: pid 0 e 1 avançam; pid 2 entra em rota de colisão; pid 3 é abatido por DISC
    tl.push_record(
        {"n": 1, "mv": [[0, 9, 5], [1, 10, 5], [2, 11, 6]], "el": [[3, "DISC"]], "end": None},
        now=0.0,
    )
    # Ciclo 2: pid 0 faz curva de 90° para baixo (9,5)->(9,6) inclinando para dentro; pid 2 bate (TRAIL)
    tl.push_record(
        {"n": 2, "mv": [[0, 9, 6], [1, 10, 6]], "el": [[2, "TRAIL"]], "end": None},
        now=0.1,
    )

    ribbon = _DebugTailRibbon(stage_root, scene, player_color(0))
    dt = 1.0 / 60.0
    sim_t = 0.0
    total_frames = args.frames if args.save else 22
    for _ in range(total_frames):
        frame = tl.sample(sim_t)
        poses = mm.update(frame, dt)
        for pid, _pt, reason in mm.pop_impacts():
            bikes.kill(pid, reason)
        for ev in frame.events:
            if ev.kind == EVENT_ELIMINATED and ev.reason == "DISC" and ev.pid is not None:
                bikes.kill(ev.pid, "DISC")
        bikes.apply(poses, frame=frame, dt=dt)
        if 0 in poses:
            ribbon.add_pose(poses[0])
        sim_t += dt

    cx, cy = scene.grid_to_world(10.0, 6.2)
    base.camera.setPos(cx - 3.2, cy - 5.2, 3.4)
    base.camera.lookAt(cx, cy, 0.25)
    scene.update(dt, frame)
    base.taskMgr.step()


def _executar_closeup(base, scene: ArenaScene, bikes: BikeManager, args) -> None:
    """Close-up 3/4 de uma moto inclinada em curva para inspeção da geometria."""
    bikes.spawn(0, player_color(0))
    bikes.set_meta(my_pid=0, names={0: "DualNode-P0"})
    pose = Pose(x=10.0, y=5.0, heading_deg=235.0, roll_deg=22.0, speed=12.0, alive=True)
    frame = FrameState(
        width=scene.width,
        height=scene.height,
        tick_ms=100,
        tick=3,
        alpha=0.5,
        phase=PHASE_PLAYING,
        countdown_s=0.0,
        bikes={0: BikeState(0, (10, 5), (10, 6), "D", True)},
        events=[],
        my_pid=0,
        names={0: "DualNode-P0"},
        status="",
        result=None,
        confirming=False,
    )
    for _ in range(max(4, args.frames)):
        bikes.apply({0: pose}, frame=frame, dt=1.0 / 60.0)
        wx, wy = scene.grid_to_world(pose.x, pose.y)
        base.camera.setPos(wx - 1.35, wy - 1.48, 0.90)
        base.camera.lookAt(wx, wy, 0.26)
        scene.update(1.0 / 60.0, frame)
        base.taskMgr.step()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preview 3D das motos e curvas do DualNode")
    parser.add_argument(
        "--quality",
        choices=QUALITY_LEVELS,
        default="medium",
        help="Nivel de detalhe procedural da moto",
    )
    parser.add_argument(
        "--scenario",
        choices=("zigzag", "showcase", "closeup"),
        default="zigzag",
        help="Cenario de preview (zigzag, showcase ou closeup)",
    )
    parser.add_argument(
        "--offscreen",
        action="store_true",
        default=os.environ.get("DUALNODE_OFFSCREEN", "").strip().lower() in ("1", "true", "yes"),
        help="Renderiza offscreen sem abrir janela",
    )
    parser.add_argument("--save", default=None, help="Salva captura PNG no caminho indicado")
    parser.add_argument("--frames", type=int, default=20, help="Frames antes da captura offscreen")
    args = parser.parse_args(argv)

    base = _abrir_showbase_preview(args.offscreen)
    scene = None
    bikes = None
    stage_root = None
    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)
        width, height = 22, 14
        scene = ArenaScene(base, width, height, quality=args.quality)
        stage_root = _criar_chao_e_luzes_preview(base, scene, width, height)
        bikes = BikeManager(base, scene, quality=args.quality)

        if args.scenario == "zigzag":
            _executar_zigzag(base, scene, bikes, stage_root, args)
        elif args.scenario == "showcase":
            _executar_showcase(base, scene, bikes, stage_root, args)
        else:
            _executar_closeup(base, scene, bikes, args)

        if args.save:
            from panda3d.core import Filename

            out_abs = os.path.abspath(args.save)
            os.makedirs(os.path.dirname(out_abs), exist_ok=True)
            base.win.saveScreenshot(Filename.fromOsSpecific(out_abs))
    finally:
        if bikes is not None:
            bikes.destroy()
        if scene is not None:
            scene.destroy()
        if stage_root is not None:
            stage_root.removeNode()
        base.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
