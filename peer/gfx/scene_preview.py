"""Ferramenta de pré-visualização da cena 3D da arena DualNode (Agente 2).

Permite inspecionar visualmente a arena (`ArenaScene`) sem motos/HUD, com câmera
em órbita suave, suporte a presets `--quality low|medium|high`, tamanhos
`--size WxH` (ex.: `40x20`, `80x40`), execução offscreen (`--offscreen` ou
`DUALNODE_OFFSCREEN=1`) e salvamento de captura (`--save docs/img/...`).

Uso típico:
    python3 -m peer.gfx.scene_preview --quality high --size 40x20
    DUALNODE_OFFSCREEN=1 python3 -m peer.gfx.scene_preview --quality medium --save docs/img/scene_medium.png
"""

from __future__ import annotations

import argparse
import builtins
import logging
import math
import os
import sys
import time

from peer.gfx.palette import QUALITY_LEVELS, player_color
from peer.gfx.scene import ArenaScene

log = logging.getLogger("dualnode.gfx.scene_preview")


def parse_size(texto: str) -> tuple[int, int]:
    """Converte string `WxH` (ex.: `'40x20'`) em tupla `(width, height)`."""
    limpo = str(texto).strip().lower()
    if "x" not in limpo:
        raise argparse.ArgumentTypeError(f"Tamanho inválido '{texto}'; use o formato LxA (ex.: 40x20)")
    partes = limpo.split("x", 1)
    try:
        w = int(partes[0])
        h = int(partes[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Tamanho inválido '{texto}'; use inteiros LxA") from exc
    if w < 3 or h < 3 or w > 200 or h > 200:
        raise argparse.ArgumentTypeError("Dimensões devem estar entre 3x3 e 200x200")
    return (w, h)


def _env_flag(nome: str) -> bool:
    return os.environ.get(nome, "").strip().lower() in ("1", "true", "yes", "on")


def _abrir_showbase(offscreen: bool):
    """Inicializa `ShowBase` (onscreen ou offscreen com fallback para p3tinydisplay)."""
    from panda3d.core import loadPrcFileData

    loadPrcFileData("dualnode-preview", "audio-library-name null")
    loadPrcFileData("dualnode-preview", "window-title DualNode Arena Preview")
    loadPrcFileData("dualnode-preview", "sync-video false")
    loadPrcFileData("dualnode-preview", "win-size 1280 720")
    loadPrcFileData("dualnode-preview", "notify-level warning")

    if offscreen:
        loadPrcFileData("dualnode-preview-offscreen", "window-type offscreen")
        loadPrcFileData("dualnode-preview-offscreen", "load-display p3headlessgl")
        from direct.showbase.ShowBase import ShowBase

        try:
            return ShowBase()
        except Exception as exc:
            log.warning("p3headlessgl falhou (%s); tentando p3tinydisplay", exc)
            base_ant = getattr(builtins, "base", None)
            if base_ant is not None:
                try:
                    base_ant.destroy()
                except Exception:
                    pass
            loadPrcFileData("dualnode-preview-tiny", "load-display p3tinydisplay")
            return ShowBase()

    from direct.showbase.ShowBase import ShowBase

    return ShowBase()


def _posicionar_camera_orbita(
    base,
    scene: ArenaScene,
    ang_deg: float,
    view_mode: str = "orbit",
) -> None:
    """Posiciona a câmera orbitando em volta do centro usando `scene.bounds()`."""
    min_x, max_x, min_y, max_y, wall_h = scene.bounds()
    span_x = max_x - min_x
    span_y = max_y - min_y
    span = max(span_x, span_y * 1.45, 10.0)

    rad = math.radians(ang_deg)
    if view_mode == "low":
        dist = span * 0.78
        elev = max(3.4, wall_h * 2.8)
        cx = math.sin(rad) * dist
        cy = -math.cos(rad) * dist
        base.camera.setPos(cx, cy, elev)
        base.camera.lookAt(0.0, 0.0, wall_h * 1.4)
        return

    dist = span * 1.04
    elev = span * 0.62 + wall_h * 1.2
    cx = math.sin(rad) * dist
    cy = -math.cos(rad) * dist
    base.camera.setPos(cx, cy, elev)
    base.camera.lookAt(0.0, 0.0, wall_h * 0.15)


def run_preview(
    quality: str = "medium",
    width: int = 40,
    height: int = 20,
    offscreen: bool = False,
    save_path: str | None = None,
    frames: int | None = None,
    angle_deg: float = -34.0,
    orbit_speed: float = 16.0,
    demo_flash: bool = False,
    view_mode: str = "orbit",
) -> int:
    """Executa o loop de pré-visualização da cena e retorna código de saída."""
    base = _abrir_showbase(offscreen)
    scene: ArenaScene | None = None

    try:
        base.disableMouse()
        if base.camLens is not None:
            base.camLens.setFov(52.0)
            base.camLens.setNearFar(0.4, 1500.0)

        current_quality = quality
        scene = ArenaScene(base, width, height, quality=current_quality)
        running = True
        ang = float(angle_deg)
        frame_idx = 0
        max_frames = frames
        if max_frames is None and (offscreen or save_path):
            max_frames = 18

        def _stop(*_args) -> None:
            nonlocal running
            running = False

        if base.win is not None and hasattr(base.win, "setCloseRequestEvent"):
            base.win.setCloseRequestEvent("preview-close")
            base.accept("preview-close", _stop)

        def _switch_quality(new_q: str) -> None:
            nonlocal scene, current_quality
            if new_q == current_quality:
                return
            if scene is not None:
                scene.destroy()
            current_quality = new_q
            scene = ArenaScene(base, width, height, quality=current_quality)

        def _trigger_demo_flashes() -> None:
            if scene is None:
                return
            min_x, max_x, min_y, max_y, _ = scene.bounds()
            pontos = [
                (min_x * 0.45, max_y * 0.35, 0),
                (max_x * 0.45, min_y * 0.35, 1),
                (0.0, max_y * 0.55, 2),
                (0.0, min_y * 0.55, 3),
            ]
            for wx, wy, pid in pontos:
                scene.flash((wx, wy), player_color(pid), strength=1.15)

        base.accept("escape", _stop)
        base.accept("q", _stop)
        base.accept("1", _switch_quality, ["low"])
        base.accept("2", _switch_quality, ["medium"])
        base.accept("3", _switch_quality, ["high"])
        base.accept("f", _trigger_demo_flashes)

        prev_t = time.monotonic()
        target_dt = 1.0 / 60.0

        while running:
            if base.win is None or (hasattr(base.win, "isClosed") and base.win.isClosed()):
                break

            now = time.monotonic()
            dt = target_dt if offscreen else max(0.001, min(now - prev_t, 0.05))
            prev_t = now

            if demo_flash and frame_idx == 6:
                _trigger_demo_flashes()

            ang = (ang + orbit_speed * dt) % 360.0
            _posicionar_camera_orbita(base, scene, ang, view_mode=view_mode)
            scene.update(dt, None)

            base.taskMgr.step()
            frame_idx += 1

            if max_frames is not None and frame_idx >= max_frames:
                if save_path:
                    from panda3d.core import Filename

                    abs_path = os.path.abspath(save_path)
                    parent = os.path.dirname(abs_path)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    base.win.saveScreenshot(Filename.fromOsSpecific(abs_path))
                    log.info("Captura salva em %s (quality=%s, size=%dx%d)", abs_path, current_quality, width, height)
                break

            if not offscreen:
                rest = target_dt - (time.monotonic() - now)
                if rest > 0.001:
                    time.sleep(rest)

        return 0
    finally:
        if scene is not None:
            try:
                scene.destroy()
            except Exception:
                pass
        try:
            base.destroy()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m peer.gfx.scene_preview",
        description="Pré-visualização 3D da cena da arena DualNode",
    )
    parser.add_argument(
        "--quality",
        choices=QUALITY_LEVELS,
        default="medium",
        help="Preset de qualidade visual (padrão: medium)",
    )
    parser.add_argument(
        "--size",
        type=parse_size,
        default=(40, 20),
        help="Tamanho da arena LxA (padrão: 40x20)",
    )
    parser.add_argument(
        "--offscreen",
        action="store_true",
        help="Renderiza em janela offscreen (p3headlessgl/p3tinydisplay)",
    )
    parser.add_argument(
        "--save",
        default=None,
        help="Salva captura PNG no caminho indicado",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=None,
        help="Número de quadros a renderizar antes de encerrar",
    )
    parser.add_argument(
        "--angle",
        type=float,
        default=-34.0,
        help="Ângulo inicial da órbita em graus",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=16.0,
        help="Velocidade de órbita em graus/s",
    )
    parser.add_argument(
        "--demo-flash",
        action="store_true",
        help="Dispara pulsos luminosos de demonstração no chão",
    )
    parser.add_argument(
        "--view",
        choices=("orbit", "low"),
        default="orbit",
        help="Ângulo da câmera: 'orbit' (panorâmica) ou 'low' (rente à arena/horizonte)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    offscreen = bool(args.offscreen or _env_flag("DUALNODE_OFFSCREEN"))
    w, h = args.size
    return run_preview(
        quality=args.quality,
        width=w,
        height=h,
        offscreen=offscreen,
        save_path=args.save,
        frames=args.frames,
        angle_deg=args.angle,
        orbit_speed=args.speed,
        demo_flash=args.demo_flash,
        view_mode=args.view,
    )


if __name__ == "__main__":
    sys.exit(main())
