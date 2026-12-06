"""Preview interativo e offscreen de rastros (`TrailManager`) e efeitos (`FxManager`).

Uso interativo:
    python3 -m peer.gfx.fx_preview

Teclas no modo interativo:
    1: explosao WALL (parede)
    2: explosao TRAIL (rastro)
    3: explosao HEAD (colisao frontal)
    4: efeito DISC (glitch sem explosao)
    5 / C: celebracao de vitoria (coluna de luz)
    6 / S: faiscas em curva
    Space: 4 explosoes simultaneas (teste de estresse)
    R / 0: reinicia pista de demonstracao
    Esc / Q: sair

Uso offscreen (ex.: validacao visual sem display X11):
    .venv/bin/python3 -m peer.gfx.fx_preview --offscreen --trigger wall --frames 60 --save docs/img/fx_explode_wall.png
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import time

from peer.gfx.fx import FxManager
from peer.gfx.palette import BG_COLOR, player_color
from peer.gfx.scene import ArenaScene
from peer.gfx.state import PHASE_PLAYING, BikeState, FrameState, Pose
from peer.gfx.trails import TrailManager

log = logging.getLogger("dualnode.gfx.fx_preview")


def _abrir_showbase(offscreen: bool):
    import builtins
    from panda3d.core import loadPrcFileData

    os.makedirs("logs", exist_ok=True)
    panda_log = os.path.join("logs", f"fx_preview_panda_{os.getpid()}.log")
    loadPrcFileData("fxprev-base", "audio-library-name null")
    loadPrcFileData("fxprev-base", "window-title DualNode FX Preview")
    loadPrcFileData("fxprev-base", "sync-video false")
    loadPrcFileData("fxprev-base", "win-size 1280 720")
    loadPrcFileData("fxprev-base", f"notify-output {panda_log}")
    loadPrcFileData("fxprev-base", "notify-level warning")

    from direct.showbase.ShowBase import ShowBase

    if offscreen:
        loadPrcFileData("fxprev-off", "window-type offscreen")
        loadPrcFileData("fxprev-off", "load-display p3headlessgl")
        try:
            return ShowBase()
        except Exception:
            base_ant = getattr(builtins, "base", None)
            if base_ant is not None:
                try:
                    base_ant.destroy()
                except Exception:
                    pass
            loadPrcFileData("fxprev-off-fb", "load-display p3tinydisplay")
            return ShowBase()
    return ShowBase()


def _criar_marcador_moto(root, color: tuple[float, float, float]):
    """Pequeno bloco direcional representando a moto para visualizar o TAIL_OFFSET."""
    from panda3d.core import CardMaker

    np = root.attachNewNode("preview_bike")
    cm = CardMaker("bike_body")
    cm.setFrame(-0.24, 0.24, -0.40, 0.40)
    top = np.attachNewNode(cm.generate())
    top.setP(-90)
    top.setZ(0.28)
    top.setColor(
        min(1.0, color[0] + 0.28),
        min(1.0, color[1] + 0.28),
        min(1.0, color[2] + 0.28),
        1.0,
    )
    top.setLightOff()
    return np


def _pose_de_arco(
    x0: float,
    y0: float,
    h0_deg: float,
    t: float,
    speed: float,
    turn_rate_deg: float,
    turn_start: float = 0.25,
    turn_dur: float = 0.70,
    alive: bool = True,
) -> Pose:
    """Integra uma trajetória suave com reta inicial seguida de curva contínua."""
    steps = max(1, int(math.ceil(t / 0.02)))
    dt = t / steps
    x, y = x0, y0
    h = h0_deg
    roll = 0.0
    cur_t = 0.0
    for _ in range(steps):
        cur_t += dt
        if turn_start <= cur_t <= turn_start + turn_dur:
            u = (cur_t - turn_start) / turn_dur
            bell = math.sin(u * math.pi)
            omega = turn_rate_deg * bell * (math.pi * 0.5)
            h += omega * dt
            roll = max(-30.0, min(30.0, -omega * 0.22))
        else:
            roll *= 0.85
        rad = math.radians(h)
        x += -math.sin(rad) * speed * dt
        y += -math.cos(rad) * speed * dt
    return Pose(x=x, y=y, heading_deg=h, roll_deg=roll, speed=speed, alive=alive)


def _simular_poses_demo(t: float) -> tuple[dict[int, Pose], dict[int, BikeState]]:
    """Gera 4 motos com curvas suaves (pid 3 é eliminada em t>=0.85)."""
    poses: dict[int, Pose] = {}
    bikes: dict[int, BikeState] = {}

    p0 = _pose_de_arco(5.0, 5.0, 270.0, t, speed=11.0, turn_rate_deg=-105.0, turn_start=0.25, turn_dur=0.80)
    poses[0] = p0
    bikes[0] = BikeState(pid=0, prev_cell=(5, 5), cell=(int(round(p0.x)), int(round(p0.y))), dir="R", alive=True)

    p1 = _pose_de_arco(34.0, 14.0, 90.0, t, speed=11.0, turn_rate_deg=-115.0, turn_start=0.20, turn_dur=0.85)
    poses[1] = p1
    bikes[1] = BikeState(pid=1, prev_cell=(34, 14), cell=(int(round(p1.x)), int(round(p1.y))), dir="L", alive=True)

    p2 = _pose_de_arco(20.0, 1.0, 180.0, t, speed=10.5, turn_rate_deg=110.0, turn_start=0.18, turn_dur=0.75)
    poses[2] = p2
    bikes[2] = BikeState(pid=2, prev_cell=(20, 1), cell=(int(round(p2.x)), int(round(p2.y))), dir="D", alive=True)

    t3 = min(t, 0.85)
    alive3 = t < 0.85
    p3 = _pose_de_arco(
        20.0,
        18.0,
        0.0,
        t3,
        speed=10.0,
        turn_rate_deg=85.0,
        turn_start=0.22,
        turn_dur=0.55,
        alive=alive3,
    )
    poses[3] = p3
    bikes[3] = BikeState(pid=3, prev_cell=(20, 18), cell=(int(round(p3.x)), int(round(p3.y))), dir="U", alive=alive3)

    return poses, bikes


def run_preview(
    *,
    quality: str = "medium",
    offscreen: bool = False,
    trigger: str = "curves",
    frames: int = 75,
    trigger_offset: int = 10,
    save_path: str | None = None,
) -> dict[str, float]:
    """Executa o preview (interativo ou offscreen) e retorna métricas de desempenho."""
    base = _abrir_showbase(offscreen)
    base.disableMouse()
    base.setBackgroundColor(*BG_COLOR, 1.0)

    scene = ArenaScene(base, 40, 20, quality=quality)
    trails = TrailManager(base, scene, quality=quality)
    shake_val = [0.0]

    def on_shake(strength: float) -> None:
        shake_val[0] = max(shake_val[0], float(strength))

    fx = FxManager(base, scene, quality=quality, on_shake=on_shake)
    markers_root = base.render.attachNewNode("preview_markers")
    bike_markers = {pid: _criar_marcador_moto(markers_root, player_color(pid)) for pid in range(4)}

    base_cam_pos = (0.0, -34.0, 25.5)
    base.camera.setPos(*base_cam_pos)
    base.camera.lookAt(0.0, 0.0, 0.0)

    hud_np = None
    if not offscreen:
        from direct.gui.OnscreenText import OnscreenText
        from panda3d.core import TextNode

        hud_np = OnscreenText(
            text="[1]WALL [2]TRAIL [3]HEAD [4]DISC [5]CELEBRATE [SPACE]STRESS [R]RESET [ESC]SAIR",
            pos=(-1.28, 0.92),
            scale=0.042,
            fg=(0.82, 0.95, 1.0, 1.0),
            align=TextNode.ALeft,
            mayChange=False,
        )

    state = {
        "running": True,
        "sim_t": 0.0,
        "elim_done": False,
        "triggered": False,
    }

    def reset_demo() -> None:
        trails.reset(40, 20)
        fx.reset()
        state["sim_t"] = 0.0
        state["elim_done"] = False
        state["triggered"] = False

    def disparar_acao(acao: str) -> None:
        a = acao.lower()
        if a == "wall":
            _, _, _, max_y, _ = scene.bounds()
            fx.explode(0, (-6.0, max_y - 0.12), player_color(0), "WALL")
        elif a == "trail":
            fx.explode(1, (-3.5, -1.0), player_color(1), "TRAIL")
        elif a == "head":
            fx.explode(0, (0.0, 0.5), player_color(0), "HEAD")
        elif a == "disc":
            fx.explode(3, (3.0, -2.5), player_color(3), "DISC")
        elif a == "celebrate":
            fx.celebrate(2, (2.5, 2.0), player_color(2))
        elif a == "stress":
            _, max_x, _, _, _ = scene.bounds()
            fx.explode(0, (max_x - 0.2, 2.0), player_color(0), "WALL")
            fx.explode(1, (-4.0, -2.0), player_color(1), "TRAIL")
            fx.explode(2, (0.5, 1.5), player_color(2), "HEAD")
            fx.explode(3, (5.0, -3.0), player_color(3), "DISC")

    if not offscreen:
        base.accept("escape", lambda: state.__setitem__("running", False))
        base.accept("q", lambda: state.__setitem__("running", False))
        base.accept("1", disparar_acao, ["wall"])
        base.accept("2", disparar_acao, ["trail"])
        base.accept("3", disparar_acao, ["head"])
        base.accept("4", disparar_acao, ["disc"])
        base.accept("5", disparar_acao, ["celebrate"])
        base.accept("c", disparar_acao, ["celebrate"])
        base.accept("space", disparar_acao, ["stress"])
        base.accept("r", reset_demo)
        base.accept("0", reset_demo)

    trails.reset(40, 20)
    dt_fixed = 1.0 / 60.0
    t_start = time.monotonic()
    prev_t = t_start
    frame_idx = 0
    trigger_frame = (
        max(1, frames - max(2, int(trigger_offset)))
        if trigger in ("wall", "trail", "head", "disc", "celebrate", "stress")
        else 999999
    )

    try:
        while state["running"]:
            if offscreen and frame_idx >= frames:
                break
            if base.win is None or (hasattr(base.win, "isClosed") and base.win.isClosed()):
                break

            now = time.monotonic()
            dt = dt_fixed if offscreen else max(0.001, min(now - prev_t, 0.05))
            prev_t = now
            state["sim_t"] += dt

            poses, bikes = _simular_poses_demo(state["sim_t"])
            if state["sim_t"] >= 0.85 and not state["elim_done"]:
                state["elim_done"] = True
                trails.on_eliminated(3)
                if trigger == "curves":
                    wx3, wy3 = scene.grid_to_world(poses[3].x, poses[3].y)
                    fx.explode(3, (wx3, wy3), player_color(3), "TRAIL")

            if offscreen and frame_idx == trigger_frame and not state["triggered"]:
                state["triggered"] = True
                disparar_acao(trigger)

            frame = FrameState(
                width=40,
                height=20,
                tick_ms=100,
                tick=int(state["sim_t"] * 10),
                alpha=0.5,
                phase=PHASE_PLAYING,
                countdown_s=0.0,
                bikes=bikes,
                events=[],
                my_pid=0,
                names={0: "P0", 1: "P1", 2: "P2", 3: "P3"},
                status="",
                result=None,
                confirming=False,
            )

            scene.update(dt, frame)
            trails.update(poses, frame)
            for pid, pose in poses.items():
                wx, wy = scene.grid_to_world(pose.x, pose.y)
                m = bike_markers[pid]
                m.setPos(wx, wy, 0.0)
                m.setHpr(pose.heading_deg, 0.0, pose.roll_deg)
                if pose.alive:
                    m.setScale(1.0, 1.0, 1.0)
                    fx.emit_curve_sparks(pid, (wx, wy), pose.heading_deg, pose.roll_deg, player_color(pid))
                else:
                    m.setScale(0.7, 0.7, 0.3)

            fx.update(dt)
            if shake_val[0] > 0.001:
                amp = shake_val[0] * 0.35
                base.camera.setPos(
                    base_cam_pos[0] + math.sin(frame_idx * 1.9) * amp,
                    base_cam_pos[1] + math.cos(frame_idx * 2.3) * amp,
                    base_cam_pos[2] + math.sin(frame_idx * 3.1) * amp * 0.5,
                )
                shake_val[0] *= 0.85
            else:
                base.camera.setPos(*base_cam_pos)
            base.camera.lookAt(0.0, 0.0, 0.0)

            base.taskMgr.step()
            frame_idx += 1

            if not offscreen:
                elapsed = time.monotonic() - now
                if elapsed < dt_fixed - 0.001:
                    time.sleep(dt_fixed - elapsed)

        if save_path:
            from panda3d.core import Filename

            out_dir = os.path.dirname(os.path.abspath(save_path))
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)
            base.win.saveScreenshot(Filename.fromOsSpecific(os.path.abspath(save_path)))

        total_s = max(1e-6, time.monotonic() - t_start)
        return {
            "frames": float(frame_idx),
            "elapsed_s": total_s,
            "fps": frame_idx / total_s,
        }
    finally:
        if hud_np is not None:
            hud_np.destroy()
        fx.destroy()
        trails.destroy()
        markers_root.removeNode()
        scene.destroy()
        base.destroy()


def _parse_args(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Preview visual dos rastros e efeitos 3D do DualNode")
    parser.add_argument("--quality", choices=("low", "medium", "high"), default="medium")
    parser.add_argument("--offscreen", action="store_true")
    parser.add_argument(
        "--trigger",
        choices=("none", "curves", "wall", "trail", "head", "disc", "celebrate", "stress"),
        default="curves",
    )
    parser.add_argument("--frames", type=int, default=65)
    parser.add_argument("--trigger-offset", type=int, default=12)
    parser.add_argument("--save", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    off = args.offscreen or os.environ.get("DUALNODE_OFFSCREEN", "").lower() in ("1", "true", "yes")
    stats = run_preview(
        quality=args.quality,
        offscreen=off,
        trigger=args.trigger,
        frames=args.frames,
        trigger_offset=args.trigger_offset,
        save_path=args.save,
    )
    print(f"Preview concluido: {int(stats['frames'])} frames em {stats['elapsed_s']:.3f}s ({stats['fps']:.1f} FPS)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
