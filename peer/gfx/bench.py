"""Benchmark sintético e capturas offscreen de QA da interface 3D (Agente 5).

Uso CLI:
    python3 -m peer.gfx.bench
    python3 -m peer.gfx.bench --quality medium --width 40 --height 20 --frames 300
    python3 -m peer.gfx.bench --quality medium --capture-qa docs/img
"""

import argparse
import builtins
import json
import math
import os
import random
import subprocess
import sys
import time
import tracemalloc

from common.game_logic import DELTA, OPOSTO, aplicar_registro, novo_estado, step, welcome_state
from peer.gfx.bikes import BikeManager
from peer.gfx.camera import CameraRig
from peer.gfx.fx import FxManager
from peer.gfx.hud import Hud
from peer.gfx.motion import MotionModel
from peer.gfx.palette import (
    BG_COLOR,
    CELL_SIZE,
    DIR_HEADING,
    FLOOR_COLOR,
    GRID_COLOR,
    QUALITY_LEVELS,
    WALL_COLOR,
    player_color,
)
from peer.gfx.scene import ArenaScene
from peer.gfx.state import EVENT_ELIMINATED, EVENT_END, FrameState, Pose
from peer.gfx.timeline import Timeline
from peer.gfx.trails import TrailManager

DEFAULT_NAMES = {0: "Voce", 1: "Bot1", 2: "Bot2", 3: "Bot3"}


def _sample_rss_kb() -> float:
    """Lê RSS atual do processo em KB (Linux /proc/self/statm ou fallback resource)."""
    try:
        with open("/proc/self/statm", "r", encoding="utf-8") as fp:
            partes = fp.read().split()
        if len(partes) >= 2:
            pages = int(partes[1])
            page_sz = os.sysconf("SC_PAGE_SIZE")
            return (pages * page_sz) / 1024.0
    except OSError:
        pass
    try:
        import resource

        ru = resource.getrusage(resource.RUSAGE_SELF)
        # macOS retorna bytes; Linux retorna KB
        return float(ru.ru_maxrss) / 1024.0 if sys.platform == "darwin" else float(ru.ru_maxrss)
    except Exception:
        return 0.0


def gerar_partida_sintetica(
    width: int = 40,
    height: int = 20,
    max_ticks: int = 120,
    seed: int = 42,
) -> tuple[dict, list[dict]]:
    """Gera estado inicial + lista determinística de registros `{n, mv, el, end}` com 4 motos."""
    rng = random.Random(seed)
    estado = novo_estado(width, height, [0, 1, 2, 3])
    welcome = welcome_state(estado, tick_ms=60)
    registros: list[dict] = []

    def celula_livre(est: dict, pid: int, d: str) -> bool:
        x, y = est["heads"][pid]
        dx, dy = DELTA[d]
        nx, ny = x + dx, y + dy
        return 0 <= nx < width and 0 <= ny < height and (nx, ny) not in est["cells"]

    for n in range(1, max_ticks + 1):
        desejadas: dict[int, str] = {}
        for pid in sorted(estado["alive"]):
            if not estado["alive"][pid]:
                continue
            atual = estado["dirs"][pid]
            # Força algumas eliminações escalonadas para exercitar FX, feed e placar
            forcar_colisao = (pid == 3 and n >= 26) or (pid == 2 and n >= 48) or (pid == 1 and n >= 70)
            if forcar_colisao:
                perigosas = [
                    d for d in ("U", "D", "L", "R")
                    if d != OPOSTO[atual] and not celula_livre(estado, pid, d)
                ]
                if perigosas:
                    desejadas[pid] = perigosas[0]
                    continue

            if not celula_livre(estado, pid, atual) or (n % 7 == pid and rng.random() < 0.65):
                opcoes = [
                    d for d in ("U", "D", "L", "R")
                    if d != OPOSTO[atual] and celula_livre(estado, pid, d)
                ]
                if opcoes:
                    # Mantém pid 0 com preferência por espaço livre no início para evitar morte precoce na captura 03
                    if pid == 0:
                        def _espaco(cand: str) -> int:
                            hx, hy = estado["heads"][0]
                            cx, cy = hx + DELTA[cand][0], hy + DELTA[cand][1]
                            return sum(
                                1 for d2 in DELTA.values()
                                if 0 <= cx + d2[0] < width and 0 <= cy + d2[1] < height
                                and (cx + d2[0], cy + d2[1]) not in estado["cells"]
                            )
                        opcoes.sort(key=_espaco, reverse=True)
                        desejadas[pid] = opcoes[0]
                    else:
                        desejadas[pid] = rng.choice(opcoes)
                    continue
            # Se pid 0 ainda está prestes a colidir frontalmente antes do ciclo 28, tenta desviar
            if pid == 0 and n < 28:
                hx, hy = estado["heads"][0]
                nx, ny = hx + DELTA[atual][0], hy + DELTA[atual][1]
                proximos = {
                    (estado["heads"][op][0] + DELTA[estado["dirs"][op]][0],
                     estado["heads"][op][1] + DELTA[estado["dirs"][op]][1])
                    for op in estado["alive"] if op != 0 and estado["alive"][op]
                }
                if (nx, ny) in proximos:
                    seguros = [
                        d for d in ("U", "D", "L", "R")
                        if d != OPOSTO[atual] and celula_livre(estado, 0, d)
                        and (hx + DELTA[d][0], hy + DELTA[d][1]) not in proximos
                    ]
                    if seguros:
                        desejadas[0] = seguros[0]
                        continue
            desejadas[pid] = atual

        rec = step(estado, desejadas, set(), n)
        estado = aplicar_registro(estado, rec)
        registros.append(rec)
        if rec["end"] is not None:
            break

    return welcome, registros


class _ReferenceStubStage:
    """Visualização mínima de fallback usada no benchmark apenas se os módulos 2–4 forem stubs."""

    def __init__(self, base, scene: ArenaScene) -> None:
        from panda3d.core import CardMaker, LineSegs

        self.root = base.render.attachNewNode("bench_ref_stage")
        self.trail_root = self.root.attachNewNode("bench_ref_trails")
        self._scene = scene
        self._bikes: dict[int, object] = {}
        self._trails: dict[tuple[int, int], object] = {}

        min_x, max_x, min_y, max_y, wall_h = scene.bounds()
        cm = CardMaker("ref_floor")
        cm.setFrame(min_x, max_x, min_y, max_y)
        floor = self.root.attachNewNode(cm.generate())
        floor.setP(-90)
        floor.setZ(0.0)
        floor.setColor(*FLOOR_COLOR, 1.0)

        segs = LineSegs("ref_grid")
        segs.setThickness(1.0)
        segs.setColor(*GRID_COLOR, 1.0)
        for ix in range(scene.width + 1):
            wx = min_x + ix * CELL_SIZE
            segs.moveTo(wx, min_y, 0.015)
            segs.drawTo(wx, max_y, 0.015)
        for iy in range(scene.height + 1):
            wy = min_y + iy * CELL_SIZE
            segs.moveTo(min_x, wy, 0.015)
            segs.drawTo(max_x, wy, 0.015)
        self.root.attachNewNode(segs.create()).setLightOff()

        border = LineSegs("ref_border")
        border.setThickness(2.5)
        border.setColor(*WALL_COLOR, 1.0)
        for z in (0.04, wall_h):
            border.moveTo(min_x, min_y, z)
            border.drawTo(max_x, min_y, z)
            border.drawTo(max_x, max_y, z)
            border.drawTo(min_x, max_y, z)
            border.drawTo(min_x, min_y, z)
        for cx, cy in ((min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)):
            border.moveTo(cx, cy, 0.04)
            border.drawTo(cx, cy, wall_h)
        self.root.attachNewNode(border.create()).setLightOff()

    def update(self, frame: FrameState, poses: dict[int, Pose]) -> None:
        from panda3d.core import CardMaker

        for cell, pid in frame.cells.items():
            if cell not in self._trails:
                cm = CardMaker(f"ref_t_{cell[0]}_{cell[1]}")
                s = CELL_SIZE * 0.36
                cm.setFrame(-s, s, -s, s)
                np = self.trail_root.attachNewNode(cm.generate())
                wx, wy = self._scene.grid_to_world(cell[0], cell[1])
                np.setPos(wx, wy, 0.03)
                np.setP(-90)
                np.setLightOff()
                r, g, b = player_color(pid)
                np.setColor(r * 0.78, g * 0.78, b * 0.78, 1.0)
                self._trails[cell] = np

        for pid, bike in frame.bikes.items():
            np = self._bikes.get(pid)
            if np is None:
                cm = CardMaker(f"ref_b_{pid}")
                cm.setFrame(-0.32, 0.32, -0.45, 0.45)
                np = self.root.attachNewNode(cm.generate())
                np.setP(-90)
                np.setLightOff()
                self._bikes[pid] = np
            pose = poses[pid]
            wx, wy = self._scene.grid_to_world(pose.x, pose.y)
            np.setPos(wx, wy, 0.12)
            np.setH(pose.heading_deg)
            r, g, b = player_color(pid)
            if pose.alive:
                np.setColor(r, g, b, 1.0)
                np.setScale(1.0)
            else:
                np.setColor(r * 0.35, g * 0.35, b * 0.35, 1.0)
                np.setScale(0.75)

    def destroy(self) -> None:
        self.root.removeNode()


def _fallback_poses(frame: FrameState) -> dict[int, Pose]:
    poses: dict[int, Pose] = {}
    for pid, bike in frame.bikes.items():
        px, py = bike.prev_cell
        cx, cy = bike.cell
        a = max(0.0, min(1.0, frame.alpha))
        poses[pid] = Pose(
            x=px + (cx - px) * a,
            y=py + (cy - py) * a,
            heading_deg=float(DIR_HEADING.get(bike.dir, 0)),
            roll_deg=0.0,
            speed=10.0 if bike.alive else 0.0,
            alive=bike.alive,
        )
    return poses


def _abrir_showbase_bench(offscreen: bool, win_size: tuple[int, int]):
    from panda3d.core import loadPrcFileData

    os.makedirs("logs", exist_ok=True)
    panda_log = os.path.join("logs", f"panda3d_bench_{os.getpid()}.log")
    loadPrcFileData("dualnode-bench", "audio-library-name null")
    loadPrcFileData("dualnode-bench", "sync-video false")
    loadPrcFileData("dualnode-bench", f"win-size {int(win_size[0])} {int(win_size[1])}")
    loadPrcFileData("dualnode-bench", f"notify-output {panda_log}")
    loadPrcFileData("dualnode-bench", "notify-level warning")

    from direct.showbase.ShowBase import ShowBase

    if offscreen:
        loadPrcFileData("dualnode-bench-off", "window-type offscreen")
        loadPrcFileData("dualnode-bench-off", "load-display p3headlessgl")
        try:
            return ShowBase(), "p3headlessgl"
        except Exception:
            base_ant = getattr(builtins, "base", None)
            if base_ant is not None:
                try:
                    base_ant.destroy()
                except Exception:
                    pass
            loadPrcFileData("dualnode-bench-tiny", "load-display p3tinydisplay")
            return ShowBase(), "p3tinydisplay"

    return ShowBase(), "onscreen"


def run_benchmark(
    quality: str = "medium",
    width: int = 40,
    height: int = 20,
    frames: int = 300,
    offscreen: bool = True,
    win_size: tuple[int, int] = (1280, 720),
    capture_qa_dir: str | None = None,
    show_debug_hud: bool = False,
) -> dict:
    """Executa uma partida sintética acelerada em Panda3D e devolve métricas de FPS, p95 e memória."""
    q = str(quality or "medium").lower()
    if q not in QUALITY_LEVELS:
        q = "medium"
    total_frames = max(10, int(frames))

    tracemalloc.start()
    mem_start_kb = _sample_rss_kb()
    py_start_kb = tracemalloc.get_traced_memory()[0] / 1024.0

    try:
        base, backend = _abrir_showbase_bench(offscreen=offscreen, win_size=win_size)
    except Exception as exc:
        tracemalloc.stop()
        return {
            "quality": q,
            "width": int(width),
            "height": int(height),
            "frames": 0,
            "avg_fps": 0.0,
            "min_fps": 0.0,
            "p95_ms": 0.0,
            "avg_ms": 0.0,
            "max_ms": 0.0,
            "mem_start_kb": round(mem_start_kb, 1),
            "mem_mid_kb": round(mem_start_kb, 1),
            "mem_end_kb": round(mem_start_kb, 1),
            "mem_peak_kb": round(mem_start_kb, 1),
            "mem_delta_kb": 0.0,
            "py_peak_kb": round(py_start_kb, 1),
            "window_size": [int(win_size[0]), int(win_size[1])],
            "backend": "unavailable",
            "error": str(exc),
            "qa_captures": [],
        }

    scene = None
    bikes = None
    trails = None
    fx = None
    camera = None
    hud = None
    ref_stage = None
    qa_captures: list[str] = []

    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)

        welcome, registros = gerar_partida_sintetica(width=width, height=height)
        tick_ms = int(welcome.get("tick_ms", 60))

        timeline = Timeline(tick_ms=tick_ms)
        motion = MotionModel(tick_ms=tick_ms)
        before_children = base.render.getNumChildren()

        scene = ArenaScene(base, width, height, quality=q)
        has_real_scene = base.render.getNumChildren() > before_children
        bikes = BikeManager(base, scene, quality=q)
        trails = TrailManager(base, scene, quality=q)
        camera = CameraRig(base, scene)
        fx = FxManager(base, scene, quality=q, on_shake=camera.shake)
        hud = Hud(base, quality=q)
        if show_debug_hud:
            hud.toggle_debug()

        if not has_real_scene:
            ref_stage = _ReferenceStubStage(base, scene)

        # Inicia com contagem regressiva curta para testar transição CINEMATIC -> OVERVIEW
        t_sim = 100.0
        timeline.reset(
            width,
            height,
            welcome["players"],
            tick_ms=tick_ms,
            countdown_ms=2600,
            t_welcome=t_sim,
            now=t_sim,
        )
        timeline.set_meta(my_pid=0, names=DEFAULT_NAMES, status="", result=None, confirming=False, now=t_sim)
        f0 = timeline.sample(t_sim)
        motion.reset(f0)
        for pid in f0.bikes:
            bikes.spawn(pid, player_color(pid))
        trails.reset(width, height)

        countdown_frames = max(12, total_frames // 8)
        sim_dt = 1.0 / 60.0
        reg_idx = 0
        next_push_t = t_sim + countdown_frames * sim_dt

        frame_ms_list: list[float] = []
        mem_init_kb = _sample_rss_kb()
        mem_mid_kb = mem_init_kb
        mem_peak_kb = mem_init_kb
        saved_stages: set[str] = set()
        post_elim_frames = 0

        def _salvar_qa(tag: str, filename: str) -> None:
            if not capture_qa_dir or tag in saved_stages:
                return
            from panda3d.core import Filename

            os.makedirs(capture_qa_dir, exist_ok=True)
            out_path = os.path.abspath(os.path.join(capture_qa_dir, filename))
            base.win.saveScreenshot(Filename.fromOsSpecific(out_path))
            qa_captures.append(out_path)
            saved_stages.add(tag)

        for i in range(total_frames):
            t_sim += sim_dt

            # Alimenta registros de forma acelerada e em rajadas a partir do fim da contagem
            if i >= countdown_frames and reg_idx < len(registros) and t_sim >= next_push_t:
                # Rajada periódica de 3 registros para exercitar catchup da Timeline
                burst = 3 if (reg_idx % 12 == 5) else 1
                for _ in range(burst):
                    if reg_idx < len(registros):
                        timeline.push_record(registros[reg_idx], now=t_sim)
                        reg_idx += 1
                next_push_t = t_sim + (tick_ms / 1000.0) * (0.9 if burst == 1 else 1.8)

            f_start = time.perf_counter()

            frame = timeline.sample(now=t_sim)
            poses = motion.update(frame, sim_dt)
            if not poses and frame.bikes:
                poses = _fallback_poses(frame)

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

            scene.update(sim_dt, frame)
            bikes.apply(poses)
            trails.update(poses, frame)
            fx.update(sim_dt)
            camera.update(sim_dt, frame, poses)
            hud.set_camera_mode(camera.mode)
            hud.update(frame, sim_dt)
            if ref_stage is not None:
                ref_stage.update(frame, poses)

            base.taskMgr.step()
            f_end = time.perf_counter()

            frame_ms_list.append((f_end - f_start) * 1000.0)

            if i == total_frames // 2:
                mem_mid_kb = _sample_rss_kb()
                mem_peak_kb = max(mem_peak_kb, mem_mid_kb)

            # Capturas QA nos 4 momentos chave
            if capture_qa_dir:
                if i == 2 and "01" not in saved_stages:
                    # Força pose OVERVIEW estável na captura inicial da arena vazia
                    prev_mode = camera.mode
                    camera.set_mode("OVERVIEW")
                    camera.update(0.1, frame, poses)
                    hud.set_camera_mode(camera.mode)
                    hud.update(frame, 0.0)
                    base.taskMgr.step()
                    _salvar_qa("01", "qa_01_arena_vazia.png")
                    camera.set_mode(prev_mode)
                elif i >= countdown_frames + 45 and frame.tick >= 16 and "02" not in saved_stages and not saw_elim:
                    _salvar_qa("02", "qa_02_meio_partida.png")
                if saw_elim and "03" not in saved_stages:
                    post_elim_frames = 1
                elif post_elim_frames > 0 and "03" not in saved_stages:
                    post_elim_frames += 1
                    if post_elim_frames >= 3:
                        _salvar_qa("03", "qa_03_explosao.png")
                if frame.phase == "ENDED" and "04" not in saved_stages:
                    _salvar_qa("04", "qa_04_tela_final.png")

            # Se o benchmark ainda tem frames após acabar a partida, garante captura 04 e reinicia ciclo sintético
            if frame.phase == "ENDED" and i < total_frames - 20 and reg_idx >= len(registros):
                if capture_qa_dir and "04" not in saved_stages:
                    _salvar_qa("04", "qa_04_tela_final.png")
                timeline.reset(width, height, welcome["players"], tick_ms=tick_ms, now=t_sim)
                f_res = timeline.sample(t_sim)
                motion.reset(f_res)
                trails.reset(width, height)
                for pid in f_res.bikes:
                    bikes.spawn(pid, player_color(pid))
                reg_idx = 0
                next_push_t = t_sim + 0.05

        mem_end_kb = _sample_rss_kb()
        mem_peak_kb = max(mem_peak_kb, mem_end_kb)
        py_peak_kb = tracemalloc.get_traced_memory()[1] / 1024.0
        tracemalloc.stop()

        sorted_ms = sorted(frame_ms_list)
        n_ms = len(sorted_ms)
        avg_ms = sum(sorted_ms) / n_ms if n_ms else 0.0
        p95_idx = min(n_ms - 1, int(math.ceil(0.95 * n_ms)) - 1) if n_ms else 0
        p95_ms = sorted_ms[p95_idx] if n_ms else 0.0
        max_ms = sorted_ms[-1] if n_ms else 0.0
        avg_fps = (1000.0 / avg_ms) if avg_ms > 0.0 else 0.0
        min_fps = (1000.0 / max_ms) if max_ms > 0.0 else 0.0

        return {
            "quality": q,
            "width": int(width),
            "height": int(height),
            "frames": n_ms,
            "avg_fps": round(avg_fps, 2),
            "min_fps": round(min_fps, 2),
            "avg_ms": round(avg_ms, 3),
            "p95_ms": round(p95_ms, 3),
            "max_ms": round(max_ms, 3),
            "mem_start_kb": round(mem_start_kb, 1),
            "mem_init_kb": round(mem_init_kb, 1),
            "mem_mid_kb": round(mem_mid_kb, 1),
            "mem_end_kb": round(mem_end_kb, 1),
            "mem_peak_kb": round(mem_peak_kb, 1),
            "mem_delta_kb": round(mem_end_kb - mem_init_kb, 1),
            "py_peak_kb": round(py_peak_kb, 1),
            "window_size": [int(win_size[0]), int(win_size[1])],
            "backend": backend,
            "stub_scene": not has_real_scene,
            "qa_captures": qa_captures,
        }
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        for obj in (ref_stage, hud, fx, trails, bikes, camera, scene):
            if obj is not None:
                try:
                    obj.destroy()
                except Exception:
                    pass
        try:
            base.destroy()
        except Exception:
            pass


def _run_preset_subprocess(args, quality: str) -> dict:
    cmd = [
        sys.executable,
        "-m",
        "peer.gfx.bench",
        "--quality",
        quality,
        "--width",
        str(args.width),
        "--height",
        str(args.height),
        "--frames",
        str(args.frames),
        "--win-size",
        str(args.win_size[0]),
        str(args.win_size[1]),
        "--json",
    ]
    if not args.offscreen:
        cmd.append("--onscreen")
    if args.capture_qa and quality == "medium":
        cmd.extend(["--capture-qa", args.capture_qa])
    if args.show_debug:
        cmd.append("--show-debug")

    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    for line in reversed(res.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    return {
        "quality": quality,
        "frames": 0,
        "avg_fps": 0.0,
        "p95_ms": 0.0,
        "mem_start_kb": 0.0,
        "mem_end_kb": 0.0,
        "backend": "error",
        "error": res.stderr.strip() or f"exitcode={res.returncode}",
    }


def _imprimir_relatorio(resultados: list[dict]) -> None:
    print(f"DualNode 3D Benchmark ({resultados[0].get('width', 40)}x{resultados[0].get('height', 20)}, "
          f"win={resultados[0].get('window_size', [1280, 720])})")
    print(f"{'Preset':<8} {'Backend':<13} {'Frames':>6} {'FPS med':>8} {'p95(ms)':>8} "
          f"{'Mem ini(MB)':>11} {'Mem fim(MB)':>11} {'Delta(MB)':>10}")
    print("-" * 82)
    for r in resultados:
        if r.get("backend") in ("unavailable", "error"):
            print(f"{r['quality']:<8} {r.get('backend', '?'):<13} {'-':>6} {'N/A':>8} {'N/A':>8} "
                  f"AVISO: {r.get('error', 'GPU/display indisponivel')}")
            continue
        mi = r.get("mem_init_kb", r["mem_start_kb"]) / 1024.0
        mf = r["mem_end_kb"] / 1024.0
        md = r["mem_delta_kb"] / 1024.0
        print(f"{r['quality']:<8} {r['backend']:<13} {r['frames']:>6d} {r['avg_fps']:>8.1f} "
              f"{r['p95_ms']:>8.2f} {mi:>11.1f} {mf:>11.1f} {md:>+10.2f}")
        if r.get("qa_captures"):
            print("  Capturas QA:", ", ".join(r["qa_captures"]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Benchmark e capturas offscreen do DualNode 3D")
    ap.add_argument("--quality", choices=("low", "medium", "high", "all"), default="all")
    ap.add_argument("--width", type=int, default=40)
    ap.add_argument("--height", type=int, default=20)
    ap.add_argument("--frames", type=int, default=240)
    ap.add_argument("--win-size", type=int, nargs=2, default=[1280, 720], metavar=("W", "H"))
    ap.add_argument("--onscreen", action="store_true", help="abre janela normal em vez de offscreen")
    ap.add_argument("--capture-qa", default=None, help="diretório para salvar as 4 capturas PNG de QA")
    ap.add_argument("--show-debug", action="store_true", help="ativa painel F3 durante a execução")
    ap.add_argument("--json", action="store_true", help="imprime resultado bruto em JSON")
    args = ap.parse_args(argv)
    args.offscreen = not args.onscreen

    if args.quality == "all":
        resultados = [_run_preset_subprocess(args, q) for q in QUALITY_LEVELS]
        if args.json:
            print(json.dumps(resultados))
        else:
            _imprimir_relatorio(resultados)
        return 0

    res = run_benchmark(
        quality=args.quality,
        width=args.width,
        height=args.height,
        frames=args.frames,
        offscreen=args.offscreen,
        win_size=(args.win_size[0], args.win_size[1]),
        capture_qa_dir=args.capture_qa,
        show_debug_hud=args.show_debug,
    )
    if args.json:
        print(json.dumps(res))
    else:
        _imprimir_relatorio([res])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
