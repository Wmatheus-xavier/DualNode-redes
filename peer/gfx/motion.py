"""Modelo de movimento contínuo das motos em coordenadas de grade.

Este módulo é puro (não importa Panda3D) e é a fonte única de `Pose` para
moto, rastro, câmera e efeitos.

Convenções:
- Coordenadas de grade em float: o centro da célula `(x, y)` fica em `(x, y)`,
  com `x` crescendo para a direita e `y` crescendo para baixo.
- Orientação contínua interna `theta_rad` em radianos de grade
  (`R: 0`, `D: +pi/2`, `L: pi`, `U: -pi/2`), convertida para Panda3D via
  `heading_deg = _wrap_angle_deg(270.0 - math.degrees(theta_rad))`:
  `U: 0`, `L: 90`, `D: 180`, `R: 270`.
- Roll em graus: positivo inclina o topo da moto para a direita (curva à direita),
  negativo inclina para a esquerda (curva à esquerda).
- Curvas suaves multi-ciclo: posição criticamente amortecida com limite rígido
  `MAX_LOGICAL_DEVIATION`, direção não-holonômica (`wb` derivado de
  `TURN_DURATION_S`, desacoplado de `TAIL_OFFSET`) e inclinação superamortecida
  (`ROLL_DAMPING > 1.0`), com `TAIL_OFFSET` usado apenas para calcular
  `(tail_x, tail_y)` a partir de `(x, y, heading_deg)`.
"""

from dataclasses import dataclass
import logging
import math

from peer.gfx.palette import (
    DEFAULT_TICK_MS,
    DIR_DELTA,
    DIR_HEADING,
    OPPOSITE_DIR,
    TAIL_OFFSET,
)
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_MOVE,
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_WAITING,
    BikeState,
    FrameState,
    Pose,
)

__all__ = [
    "Pose",
    "MotionModel",
    "TURN_DURATION_S",
    "TURN_RADIUS_CELLS",
    "MAX_LOGICAL_DEVIATION",
    "MAX_ROLL_DEG",
    "ROLL_TAU_IN_S",
    "ROLL_TAU_OUT_S",
    "ROLL_TAU_REV_S",
    "ROLL_DAMPING",
]

_log = logging.getLogger("dualnode.gfx.motion")

# Constantes ajustáveis públicas da cinemática de curvas (desacopladas de TAIL_OFFSET)
TURN_DURATION_S = 0.30
TURN_RADIUS_CELLS = 0.42
MAX_LOGICAL_DEVIATION = 0.56
MAX_ROLL_DEG = 41.0
ROLL_TAU_IN_S = 0.028
ROLL_TAU_OUT_S = 0.044
ROLL_TAU_REV_S = 0.024
ROLL_DAMPING = 1.05

_SUBSTEP_MAX_DT_S = 1.0 / 240.0
_CATCHUP_SPEED_MULT = 8.5
_IMPACT_ALPHA = 0.5
_COLLISION_REASONS = ("WALL", "TRAIL", "HEAD")

_DIR_THETA: dict[str, float] = {
    "R": 0.0,
    "D": 0.5 * math.pi,
    "L": math.pi,
    "U": -0.5 * math.pi,
}


def _wrap_angle_deg(angle: float) -> float:
    """Normaliza ângulo em graus para `[0.0, 360.0)` sem `-0.0`."""
    res = angle % 360.0
    if abs(res - 360.0) < 1e-9 or abs(res) < 1e-9:
        return 0.0
    return res


def _wrap_angle_rad(angle: float) -> float:
    """Normaliza ângulo em radianos para `(-pi, pi]`."""
    res = (angle + math.pi) % (2.0 * math.pi) - math.pi
    if res <= -math.pi:
        res += 2.0 * math.pi
    return res


def _shortest_angle_diff(target_deg: float, source_deg: float) -> float:
    """Menor diferença angular assinada `target - source` em `(-180, 180]`."""
    diff = (target_deg - source_deg + 180.0) % 360.0 - 180.0
    if diff <= -180.0:
        diff += 360.0
    return diff


def _shortest_angle_rad(target_rad: float, source_rad: float) -> float:
    """Menor diferença angular assinada `target - source` em `(-pi, pi]`."""
    return _wrap_angle_rad(target_rad - source_rad)


def _dir_theta(direction: str) -> float:
    return float(_DIR_THETA.get(direction, 0.0))


def _theta_to_heading_deg(theta_rad: float) -> float:
    return _wrap_angle_deg(270.0 - math.degrees(theta_rad))


def _dir_heading(direction: str) -> float:
    return float(DIR_HEADING.get(direction, 270.0))


def _dir_delta(direction: str) -> tuple[int, int]:
    return DIR_DELTA.get(direction, (1, 0))


def _tail_xy(x: float, y: float, heading_deg: float) -> tuple[float, float]:
    """Calcula `(tail_x, tail_y)` na grade a `TAIL_OFFSET` atrás do centro."""
    rad = math.radians(heading_deg)
    fx = -math.sin(rad)
    fy = -math.cos(rad)
    return (x - TAIL_OFFSET * fx, y - TAIL_OFFSET * fy)


def _make_pose(
    *,
    x: float,
    y: float,
    heading_deg: float,
    roll_deg: float,
    speed: float,
    alive: bool,
    turn_rate_deg_s: float = 0.0,
    turn_progress: float = 0.0,
    discontinuous: bool = False,
) -> Pose:
    """Constrói `Pose` populando `tail_x` e `tail_y` de forma consistente."""
    tx, ty = _tail_xy(x, y, heading_deg)
    return Pose(
        x=x,
        y=y,
        heading_deg=heading_deg,
        roll_deg=roll_deg,
        speed=speed,
        alive=alive,
        turn_rate_deg_s=turn_rate_deg_s,
        turn_progress=max(0.0, min(1.0, turn_progress)),
        tail_x=tx,
        tail_y=ty,
        discontinuous=discontinuous,
    )


@dataclass
class _BikeTrack:
    """Estado cinemático contínuo persistente por moto entre frames e ciclos."""

    pid: int
    last_tick: int
    max_alpha: float
    cycle_start: tuple[int, int]
    cycle_end: tuple[int, int]
    entry_dir: str
    exit_dir: str
    x: float
    y: float
    vx: float
    vy: float
    theta_rad: float
    omega_rad_s: float
    heading_deg: float
    roll_deg: float
    roll_rate_deg_s: float
    speed: float
    alive: bool
    prev_lx: float
    prev_ly: float
    last_logic_dir: str
    active_turn_sign: float = 0.0
    last_teleport_tick: int = -1
    eliminated: bool = False
    death_tick: int = 0
    death_reason: str | None = None
    death_cell: tuple[int, int] = (0, 0)
    death_dir: str = "R"
    death_start_xy: tuple[float, float] = (0.0, 0.0)
    death_start_hdg: float = 270.0
    impact_xy: tuple[float, float] | None = None
    impact_emitted: bool = False
    max_death_alpha: float = 0.0


class MotionModel:
    """Interpola posições, curvas suaves multi-ciclo e inclinação por moto."""

    def __init__(self, tick_ms: int = DEFAULT_TICK_MS) -> None:
        self.tick_ms = max(int(tick_ms or DEFAULT_TICK_MS), 1)
        self._tracks: dict[int, _BikeTrack] = {}
        self._poses: dict[int, Pose] = {}
        self._pending_impacts: list[tuple[int, tuple[float, float], str]] = []
        self._last_frame_tick: int = -1

    def reset(self, frame: FrameState) -> None:
        """Reinicia o estado cinemático a partir de um `FrameState` inicial ou migrado."""
        self.tick_ms = max(int(frame.tick_ms or DEFAULT_TICK_MS), 1)
        self._tracks.clear()
        self._poses.clear()
        self._pending_impacts.clear()
        self._last_frame_tick = int(frame.tick)

        for pid, bike in frame.bikes.items():
            track = self._criar_track_inicial(bike, frame.tick, frame.alpha)
            self._tracks[pid] = track
            self._poses[pid] = _make_pose(
                x=track.x,
                y=track.y,
                heading_deg=track.heading_deg,
                roll_deg=track.roll_deg,
                speed=track.speed,
                alive=track.alive,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=True,
            )

    def _criar_track_inicial(
        self, bike: BikeState, tick: int, alpha: float
    ) -> _BikeTrack:
        cx, cy = float(bike.cell[0]), float(bike.cell[1])
        theta_rad = _dir_theta(bike.dir)
        hdg = _theta_to_heading_deg(theta_rad)
        vivo = bool(bike.alive)
        if not vivo:
            return _BikeTrack(
                pid=bike.pid,
                last_tick=tick,
                max_alpha=max(0.0, min(1.0, float(alpha))),
                cycle_start=bike.prev_cell,
                cycle_end=bike.cell,
                entry_dir=bike.dir,
                exit_dir=bike.dir,
                x=cx,
                y=cy,
                vx=0.0,
                vy=0.0,
                theta_rad=theta_rad,
                omega_rad_s=0.0,
                heading_deg=hdg,
                roll_deg=0.0,
                roll_rate_deg_s=0.0,
                speed=0.0,
                alive=False,
                prev_lx=cx,
                prev_ly=cy,
                last_logic_dir=bike.dir,
                active_turn_sign=0.0,
                eliminated=True,
                death_tick=tick,
                death_reason=bike.reason,
                death_cell=bike.cell,
                death_dir=bike.dir,
                death_start_xy=(cx, cy),
                death_start_hdg=hdg,
                impact_xy=None,
                impact_emitted=True,
                max_death_alpha=1.0,
            )
        return _BikeTrack(
            pid=bike.pid,
            last_tick=tick,
            max_alpha=max(0.0, min(1.0, float(alpha))),
            cycle_start=bike.prev_cell,
            cycle_end=bike.cell,
            entry_dir=bike.dir,
            exit_dir=bike.dir,
            x=cx,
            y=cy,
            vx=0.0,
            vy=0.0,
            theta_rad=theta_rad,
            omega_rad_s=0.0,
            heading_deg=hdg,
            roll_deg=0.0,
            roll_rate_deg_s=0.0,
            speed=0.0,
            alive=True,
            prev_lx=cx,
            prev_ly=cy,
            last_logic_dir=bike.dir,
            active_turn_sign=0.0,
        )

    def impact_point(self, pid: int) -> tuple[float, float] | None:
        """Devolve o ponto de impacto estimado `(gx, gy)` em grade para `pid`, se houver."""
        track = self._tracks.get(pid)
        if track is None:
            return None
        return track.impact_xy

    def pop_impacts(self) -> list[tuple[int, tuple[float, float], str]]:
        """Consome e devolve lista de `(pid, (gx, gy), reason)` recém-impactados."""
        if not self._pending_impacts:
            return []
        out = list(self._pending_impacts)
        self._pending_impacts.clear()
        return out

    def update(self, frame: FrameState, dt: float) -> dict[int, Pose]:
        """Calcula e devolve `{pid: Pose}` contínuos para o `FrameState` atual."""
        if frame.tick_ms:
            self.tick_ms = max(int(frame.tick_ms), 1)
        dt_s = max(0.0, float(dt))
        alpha = max(0.0, min(1.0, float(frame.alpha)))
        tick = int(frame.tick)

        has_reset = any(ev.kind == EVENT_RESET for ev in frame.events)
        if has_reset or (self._last_frame_tick >= 0 and tick < self._last_frame_tick):
            self.reset(frame)
            return dict(self._poses)
        self._last_frame_tick = tick

        moves_by_pid: dict[int, list[tuple[int, tuple[int, int]]]] = {}
        elims_by_pid: dict[int, tuple[int, str]] = {}
        for ev in frame.events:
            if ev.pid is None:
                continue
            if ev.kind == EVENT_MOVE and ev.cell is not None:
                moves_by_pid.setdefault(ev.pid, []).append((int(ev.tick), ev.cell))
            elif ev.kind == EVENT_ELIMINATED:
                elims_by_pid[ev.pid] = (int(ev.tick), ev.reason or "WALL")

        for pid in list(self._tracks.keys()):
            if pid not in frame.bikes:
                del self._tracks[pid]
                self._poses.pop(pid, None)

        portal_pids = {int(p[0]) for p in getattr(frame, "portals_used", ())}
        wrap_pids = {int(w[0]) for w in getattr(frame, "wraps_used", ())}

        v_nom = 1000.0 / float(self.tick_ms)
        tick_s = float(self.tick_ms) / 1000.0

        for pid, bike in frame.bikes.items():
            track = self._tracks.get(pid)
            if track is None:
                track = self._criar_track_inicial(
                    BikeState(
                        pid=bike.pid,
                        prev_cell=bike.prev_cell,
                        cell=bike.prev_cell,
                        dir=bike.dir,
                        alive=True,
                    ),
                    max(0, tick - 1),
                    0.0,
                )
                self._tracks[pid] = track

            pose = self._atualizar_moto(
                track=track,
                bike=bike,
                frame=frame,
                tick=tick,
                alpha=alpha,
                dt_s=dt_s,
                v_nom=v_nom,
                tick_s=tick_s,
                pid_moves=moves_by_pid.get(pid, ()),
                pid_elim=elims_by_pid.get(pid),
                is_portal_or_wrap=(pid in portal_pids or pid in wrap_pids),
            )
            self._poses[pid] = pose

        return dict(self._poses)

    def _atualizar_moto(
        self,
        track: _BikeTrack,
        bike: BikeState,
        frame: FrameState,
        tick: int,
        alpha: float,
        dt_s: float,
        v_nom: float,
        tick_s: float,
        pid_moves: list[tuple[int, tuple[int, int]]] | tuple,
        pid_elim: tuple[int, str] | None,
        is_portal_or_wrap: bool,
    ) -> Pose:
        if not bike.alive and not track.eliminated:
            elim_tick, elim_reason = (
                pid_elim if pid_elim is not None else (tick, bike.reason or "WALL")
            )
            self._iniciar_eliminacao(track, bike, elim_tick, elim_reason)

        if track.eliminated:
            return self._atualizar_morte(track, tick, alpha, dt_s, v_nom, tick_s)

        if frame.phase in (PHASE_WAITING, PHASE_COUNTDOWN) or (
            tick == 0 and bike.prev_cell == bike.cell
        ):
            theta_rad = _dir_theta(bike.dir)
            hdg = _theta_to_heading_deg(theta_rad)
            track.last_tick = tick
            track.max_alpha = alpha
            track.cycle_start = bike.prev_cell
            track.cycle_end = bike.cell
            track.entry_dir = bike.dir
            track.exit_dir = bike.dir
            track.x = float(bike.cell[0])
            track.y = float(bike.cell[1])
            track.vx = 0.0
            track.vy = 0.0
            track.theta_rad = theta_rad
            track.omega_rad_s = 0.0
            track.heading_deg = hdg
            track.roll_deg = 0.0
            track.roll_rate_deg_s = 0.0
            track.speed = 0.0
            track.alive = True
            track.prev_lx = track.x
            track.prev_ly = track.y
            track.last_logic_dir = bike.dir
            track.active_turn_sign = 0.0
            return _make_pose(
                x=track.x,
                y=track.y,
                heading_deg=hdg,
                roll_deg=0.0,
                speed=0.0,
                alive=True,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=False,
            )

        ciclo_mudou = (
            tick != track.last_tick
            or bike.prev_cell != track.cycle_start
            or bike.cell != track.cycle_end
        )
        salto_descontinuo = (
            is_portal_or_wrap
            or abs(bike.cell[0] - bike.prev_cell[0]) > 4
            or abs(bike.cell[1] - bike.prev_cell[1]) > 4
        )
        prev_logic_dir = track.last_logic_dir
        prev_cycle_end = track.cycle_end
        if ciclo_mudou:
            track.last_tick = tick
            track.max_alpha = alpha
            track.cycle_start = bike.prev_cell
            track.cycle_end = bike.cell
            track.entry_dir = prev_logic_dir
            track.exit_dir = bike.dir
        else:
            if alpha < track.max_alpha:
                alpha = track.max_alpha
            else:
                track.max_alpha = alpha

        dir_theta = _dir_theta(bike.dir)
        if salto_descontinuo:
            is_first_teleport = ciclo_mudou or (track.last_teleport_tick != tick)
            track.last_teleport_tick = tick
            dx, dy = _dir_delta(bike.dir)
            hdg = _theta_to_heading_deg(dir_theta)
            track.x = float(bike.cell[0])
            track.y = float(bike.cell[1])
            track.theta_rad = dir_theta
            track.heading_deg = hdg
            track.vx = dx * v_nom
            track.vy = dy * v_nom
            track.omega_rad_s = 0.0
            track.roll_deg = 0.0
            track.roll_rate_deg_s = 0.0
            track.active_turn_sign = 0.0
            track.prev_lx = track.x
            track.prev_ly = track.y
            track.last_logic_dir = bike.dir
            track.speed = 0.0 if frame.phase == PHASE_ENDED else v_nom
            track.alive = True
            return _make_pose(
                x=track.x,
                y=track.y,
                heading_deg=hdg,
                roll_deg=0.0,
                speed=track.speed,
                alive=True,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=is_first_teleport,
            )

        sx, sy = float(track.cycle_start[0]), float(track.cycle_start[1])
        ex, ey = float(track.cycle_end[0]), float(track.cycle_end[1])
        cur_lx = sx + (ex - sx) * alpha
        cur_ly = sy + (ey - sy) * alpha
        seg_cells = math.hypot(ex - sx, ey - sy)
        v_seg = (seg_cells / tick_s) if seg_cells > 1e-9 else v_nom

        turn_sign_new = (
            self._detectar_curva(prev_logic_dir, prev_cycle_end, bike, pid_moves)
            if ciclo_mudou
            else None
        )

        dist_to_cur = math.hypot(cur_lx - track.x, cur_ly - track.y)
        catchup_thresh = max(0.75, _CATCHUP_SPEED_MULT * v_nom * dt_s)

        if dist_to_cur > catchup_thresh:
            # Anti-teleporte em rajadas diretas: limita o avanço por frame mantendo curvas/roll contínuos
            if turn_sign_new is not None:
                track.active_turn_sign = turn_sign_new
            track.last_logic_dir = bike.dir
            max_step = max(0.25, _CATCHUP_SPEED_MULT * v_nom * dt_s)
            dt_eff = dt_s if dt_s > 1e-9 else (max_step / max(v_nom, 1e-6))
            ux = (cur_lx - track.x) / dist_to_cur
            uy = (cur_ly - track.y) / dist_to_cur
            p0x, p0y = track.x, track.y
            p1x, p1y = p0x + ux * max_step, p0y + uy * max_step
            last_v_logic = max_step / dt_eff
            self._integrar_segmento(
                track=track,
                p0=(p0x, p0y),
                p1=(p1x, p1y),
                seg_dt=dt_eff,
                seg_dir_theta=dir_theta,
                v_seg=max(v_seg, last_v_logic),
                phase_ended=(frame.phase == PHASE_ENDED),
            )
            moved = math.hypot(track.x - p0x, track.y - p0y)
            if moved > max_step:
                sc_step = max_step / moved
                track.x = p0x + (track.x - p0x) * sc_step
                track.y = p0y + (track.y - p0y) * sc_step
            track.prev_lx = cur_lx
            track.prev_ly = cur_ly
            track.speed = 0.0 if frame.phase == PHASE_ENDED else min(
                math.hypot(track.x - p0x, track.y - p0y) / dt_eff, 10.0 * v_nom
            )
            return self._finalizar_pose_viva(
                track, frame, cur_lx, cur_ly, dir_theta, last_v_logic, dt_s
            )

        # Caminho contíguo normal (invariante ao FPS)
        last_v_logic = 0.0
        if ciclo_mudou:
            d1 = math.hypot(sx - track.prev_lx, sy - track.prev_ly)
            d2 = math.hypot(cur_lx - sx, cur_ly - sy)
            tot = d1 + d2
            if dt_s <= 1e-9 and tot <= 1e-9:
                if turn_sign_new is not None:
                    track.active_turn_sign = turn_sign_new
                track.last_logic_dir = bike.dir
                return self._pose_atual_sem_avanco(track, frame, cur_lx, cur_ly, dir_theta, dt_s)

            dt_eff = dt_s if dt_s > 1e-9 else (tot / max(v_nom, 1e-6))
            if tot > 1e-9:
                prev_dir_theta = _dir_theta(prev_logic_dir)
                if d1 > 1e-9:
                    dt_1 = dt_eff * (d1 / tot)
                    self._integrar_segmento(
                        track=track,
                        p0=(track.prev_lx, track.prev_ly),
                        p1=(sx, sy),
                        seg_dt=dt_1,
                        seg_dir_theta=prev_dir_theta,
                        v_seg=v_seg,
                        phase_ended=(frame.phase == PHASE_ENDED),
                    )
                    last_v_logic = d1 / dt_1
                if turn_sign_new is not None:
                    track.active_turn_sign = turn_sign_new
                track.last_logic_dir = bike.dir
                if d2 > 1e-9:
                    dt_2 = dt_eff * (d2 / tot)
                    self._integrar_segmento(
                        track=track,
                        p0=(sx, sy),
                        p1=(cur_lx, cur_ly),
                        seg_dt=dt_2,
                        seg_dir_theta=dir_theta,
                        v_seg=v_seg,
                        phase_ended=(frame.phase == PHASE_ENDED),
                    )
                    last_v_logic = d2 / dt_2
            else:
                if turn_sign_new is not None:
                    track.active_turn_sign = turn_sign_new
                track.last_logic_dir = bike.dir
                if alpha >= 1.0 - 1e-6 and dt_eff > 1e-9:
                    self._integrar_segmento(
                        track=track,
                        p0=(cur_lx, cur_ly),
                        p1=(cur_lx, cur_ly),
                        seg_dt=dt_eff,
                        seg_dir_theta=dir_theta,
                        v_seg=v_seg,
                        phase_ended=(frame.phase == PHASE_ENDED),
                    )
                    last_v_logic = 0.0
        else:
            track.last_logic_dir = bike.dir
            dist_l = math.hypot(cur_lx - track.prev_lx, cur_ly - track.prev_ly)
            if dt_s <= 1e-9 and dist_l <= 1e-9:
                return self._pose_atual_sem_avanco(track, frame, cur_lx, cur_ly, dir_theta, dt_s)

            dt_eff = dt_s if dt_s > 1e-9 else (dist_l / max(v_nom, 1e-6))
            if dist_l > 1e-9:
                self._integrar_segmento(
                    track=track,
                    p0=(track.prev_lx, track.prev_ly),
                    p1=(cur_lx, cur_ly),
                    seg_dt=dt_eff,
                    seg_dir_theta=dir_theta,
                    v_seg=v_seg,
                    phase_ended=(frame.phase == PHASE_ENDED),
                )
                last_v_logic = dist_l / dt_eff
            elif alpha >= 1.0 - 1e-6:
                self._integrar_segmento(
                    track=track,
                    p0=(cur_lx, cur_ly),
                    p1=(cur_lx, cur_ly),
                    seg_dt=dt_eff,
                    seg_dir_theta=dir_theta,
                    v_seg=v_seg,
                    phase_ended=(frame.phase == PHASE_ENDED),
                )
                last_v_logic = 0.0
            else:
                return self._pose_atual_sem_avanco(track, frame, cur_lx, cur_ly, dir_theta, dt_s)

        track.prev_lx = cur_lx
        track.prev_ly = cur_ly
        return self._finalizar_pose_viva(
            track, frame, cur_lx, cur_ly, dir_theta, last_v_logic, dt_s
        )

    def _detectar_curva(
        self,
        prev_logic_dir: str,
        prev_cycle_end: tuple[int, int],
        bike: BikeState,
        pid_moves: list[tuple[int, tuple[int, int]]] | tuple,
    ) -> float | None:
        """Detecta sinal da curva (+1 direita, -1 esquerda) independente de 1x/2x/3x."""
        new_dir = bike.dir
        if new_dir == prev_logic_dir:
            return None
        if OPPOSITE_DIR.get(prev_logic_dir) != new_dir:
            ox, oy = _dir_delta(prev_logic_dir)
            nx, ny = _dir_delta(new_dir)
            cross = ox * ny - oy * nx
            if cross != 0:
                return 1.0 if cross > 0 else -1.0
            return None

        # Rajada de 2+ ticks no mesmo frame formando U-turn (ex.: R -> D -> L)
        if len(pid_moves) >= 2 and pid_moves[-1][1] == bike.cell:
            c_before = pid_moves[-3][1] if len(pid_moves) >= 3 else prev_cycle_end
            dx_m = bike.prev_cell[0] - c_before[0]
            dy_m = bike.prev_cell[1] - c_before[1]
            if (dx_m == 0) != (dy_m == 0):
                ox = 0 if dx_m == 0 else (1 if dx_m > 0 else -1)
                oy = 0 if dy_m == 0 else (1 if dy_m > 0 else -1)
                nx, ny = _dir_delta(new_dir)
                cross = ox * ny - oy * nx
                if cross != 0:
                    return 1.0 if cross > 0 else -1.0
        return None

    def _integrar_segmento(
        self,
        *,
        track: _BikeTrack,
        p0: tuple[float, float],
        p1: tuple[float, float],
        seg_dt: float,
        seg_dir_theta: float,
        v_seg: float,
        phase_ended: bool,
    ) -> None:
        """Integra um segmento lógico por subpassos (`<= 1/240 s`)."""
        if seg_dt <= 1e-9:
            return

        p0x, p0y = p0
        p1x, p1y = p1
        lvx = (p1x - p0x) / seg_dt
        lvy = (p1y - p0y) / seg_dt
        v_logic = math.hypot(lvx, lvy)

        err_th_entry = abs(_shortest_angle_rad(seg_dir_theta, track.theta_rad))
        pos_err_entry = math.hypot(track.x - p0x, track.y - p0y)
        aligned_straight = (
            track.active_turn_sign == 0.0
            and err_th_entry < 1e-5
            and abs(track.roll_deg) < 1e-4
        )
        if aligned_straight:
            if pos_err_entry < 1e-4 and (
                v_logic <= 1e-4
                or (lvx * math.cos(seg_dir_theta) + lvy * math.sin(seg_dir_theta)) > 0.99 * v_logic
            ):
                track.x = p1x
                track.y = p1y
                track.vx = lvx if v_logic > 1e-4 else 0.0
                track.vy = lvy if v_logic > 1e-4 else 0.0
                track.theta_rad = seg_dir_theta
                track.omega_rad_s = 0.0
                track.roll_deg = 0.0
                track.roll_rate_deg_s = 0.0
                track.speed = 0.0 if phase_ended else (v_logic if v_logic > 1e-4 else 0.0)
                return
            # Fim de catchup reto (v_logic == 0): alcança destino sem ultrapassar nem frear brusco
            dx_rem = p1x - track.x
            dy_rem = p1y - track.y
            dist_rem = math.hypot(dx_rem, dy_rem)
            lat_rem = abs(-dx_rem * math.sin(seg_dir_theta) + dy_rem * math.cos(seg_dir_theta))
            if v_logic <= 1e-4 and lat_rem < 1e-4 and math.hypot(track.vx, track.vy) * seg_dt >= dist_rem:
                track.x = p1x
                track.y = p1y
                track.vx = 0.0
                track.vy = 0.0
                track.theta_rad = seg_dir_theta
                track.omega_rad_s = 0.0
                track.roll_deg = 0.0
                track.roll_rate_deg_s = 0.0
                track.speed = 0.0
                return

        n_sub = max(1, math.ceil(seg_dt / _SUBSTEP_MAX_DT_S))
        h = seg_dt / float(n_sub)

        x, y = track.x, track.y
        vx, vy = track.vx, track.vy
        theta = track.theta_rad
        omega = track.omega_rad_s
        roll = track.roll_deg
        roll_rate = track.roll_rate_deg_s

        v_ref = max(v_seg, v_logic) if v_logic > 1e-4 else v_seg
        wb = max(0.35, min(1.0, TURN_DURATION_S * 2.4))
        w_pos = max(8.0, (math.sqrt(2.0) / math.e) * v_ref / max(TURN_RADIUS_CELLS, 1e-4))
        spd_scale = max(0.5, v_ref / 10.0)
        turn_sign = track.active_turn_sign

        step_vx, step_vy = vx, vy
        for s in range(1, n_sub + 1):
            lx_eval = p0x + (p1x - p0x) * ((s - 1) / float(n_sub))
            ly_eval = p0y + (p1y - p0y) * ((s - 1) / float(n_sub))
            lx_end = p0x + (p1x - p0x) * (s / float(n_sub))
            ly_end = p0y + (p1y - p0y) * (s / float(n_sub))

            if v_logic <= 1e-4:
                dx_t = lx_eval - x
                dy_t = ly_eval - y
                dist_t = math.hypot(dx_t, dy_t)
                if dist_t < 1e-6:
                    x, y = lx_eval, ly_eval
                    vx, vy = 0.0, 0.0
                    step_vx, step_vy = 0.0, 0.0
                else:
                    ux, uy = dx_t / dist_t, dy_t / dist_t
                    v_along = vx * ux + vy * uy
                    max_v = w_pos * dist_t
                    if v_along > max_v:
                        vx -= (v_along - max_v) * ux
                        vy -= (v_along - max_v) * uy
                    ax = w_pos * w_pos * dx_t + 2.0 * w_pos * (-vx)
                    ay = w_pos * w_pos * dy_t + 2.0 * w_pos * (-vy)
                    vx += ax * h
                    vy += ay * h
                    step_vx, step_vy = vx, vy
                    x += step_vx * h
                    y += step_vy * h
                    if (lx_eval - x) * dx_t + (ly_eval - y) * dy_t < 0.0 and math.hypot(x - lx_eval, y - ly_eval) < 1e-3:
                        x, y = lx_eval, ly_eval
                        vx, vy = 0.0, 0.0
                        step_vx, step_vy = 0.0, 0.0
            else:
                ax = w_pos * w_pos * (lx_eval - x) + 2.0 * w_pos * (lvx - vx)
                ay = w_pos * w_pos * (ly_eval - y) + 2.0 * w_pos * (lvy - vy)
                vx += ax * h
                vy += ay * h
                cur_spd = math.hypot(vx, vy)
                if cur_spd > 1e-6:
                    target_spd = cur_spd + (v_logic - cur_spd) * 0.50
                    sc = target_spd / cur_spd
                    step_vx, step_vy = vx * sc, vy * sc
                else:
                    step_vx, step_vy = vx, vy
                x += step_vx * h
                y += step_vy * h

            dev = math.hypot(x - lx_end, y - ly_end)
            if dev > MAX_LOGICAL_DEVIATION:
                sc_d = MAX_LOGICAL_DEVIATION / dev
                x = lx_end + (x - lx_end) * sc_d
                y = ly_end + (y - ly_end) * sc_d

            if v_logic > 1e-4 and math.hypot(step_vx, step_vy) > 1e-4:
                v_perp = -step_vx * math.sin(theta) + step_vy * math.cos(theta)
                omega = v_perp / wb
                theta += omega * h
            else:
                err_th = _shortest_angle_rad(seg_dir_theta, theta)
                omega = err_th * 12.0
                theta += omega * h

            norm_omega = omega / spd_scale
            if turn_sign != 0.0 and norm_omega * turn_sign < 0.0:
                norm_omega_roll = 0.0
            else:
                norm_omega_roll = norm_omega
            x_r = norm_omega_roll / 3.45
            sat = x_r / ((1.0 + abs(x_r) ** 2.6) ** (1.0 / 2.6))
            target_roll = 0.0 if (phase_ended or v_logic <= 1e-4) else (MAX_ROLL_DEG * sat)

            if target_roll * roll < -0.5:
                tau_r = ROLL_TAU_REV_S / (spd_scale ** 0.55)
            elif abs(target_roll) > abs(roll):
                tau_r = ROLL_TAU_IN_S / (spd_scale ** 0.60)
            else:
                tau_r = ROLL_TAU_OUT_S / (spd_scale ** 0.35)
            w_r = 1.0 / max(0.014, tau_r)
            roll_acc = (
                w_r * w_r * (target_roll - roll)
                - 2.0 * ROLL_DAMPING * w_r * roll_rate
            )
            roll_rate += roll_acc * h
            roll += roll_rate * h

        track.x = x
        track.y = y
        track.vx = vx
        track.vy = vy
        track.theta_rad = _wrap_angle_rad(theta)
        track.omega_rad_s = omega
        track.roll_deg = roll
        track.roll_rate_deg_s = roll_rate
        track.speed = 0.0 if phase_ended else math.hypot(step_vx, step_vy)

    def _pose_atual_sem_avanco(
        self,
        track: _BikeTrack,
        frame: FrameState,
        cur_lx: float,
        cur_ly: float,
        dir_theta: float,
        dt_s: float,
    ) -> Pose:
        if frame.phase == PHASE_ENDED:
            track.speed = 0.0
            if dt_s <= 1e-6:
                track.roll_deg = 0.0
                track.roll_rate_deg_s = 0.0
        track.heading_deg = _theta_to_heading_deg(track.theta_rad)
        pos_err = math.hypot(track.x - cur_lx, track.y - cur_ly)
        err_th = abs(_shortest_angle_rad(dir_theta, track.theta_rad))
        turn_progress = self._calcular_turn_progress(track, pos_err, err_th)
        return _make_pose(
            x=track.x,
            y=track.y,
            heading_deg=track.heading_deg,
            roll_deg=track.roll_deg,
            speed=track.speed,
            alive=True,
            turn_rate_deg_s=math.degrees(track.omega_rad_s),
            turn_progress=turn_progress,
            discontinuous=False,
        )

    def _finalizar_pose_viva(
        self,
        track: _BikeTrack,
        frame: FrameState,
        cur_lx: float,
        cur_ly: float,
        dir_theta: float,
        last_v_logic: float,
        dt_s: float,
    ) -> Pose:
        pos_err = math.hypot(track.x - cur_lx, track.y - cur_ly)
        err_th = abs(_shortest_angle_rad(dir_theta, track.theta_rad))
        # Snap limpo em reta estabilizada: limpa resíduos < 1e-6
        if (
            pos_err < 1e-6
            and err_th < 1e-5
            and abs(track.roll_deg) < 1e-4
            and (
                last_v_logic <= 1e-4
                or (abs(track.omega_rad_s) < 1e-4 and abs(track.roll_rate_deg_s) < 1e-2)
            )
        ):
            track.x = cur_lx
            track.y = cur_ly
            track.theta_rad = dir_theta
            track.omega_rad_s = 0.0
            track.roll_deg = 0.0
            track.roll_rate_deg_s = 0.0
            track.active_turn_sign = 0.0
            if last_v_logic <= 1e-4:
                track.vx = 0.0
                track.vy = 0.0
                track.speed = 0.0
            else:
                dx, dy = _dir_delta(track.last_logic_dir)
                track.vx = dx * last_v_logic
                track.vy = dy * last_v_logic
                track.speed = last_v_logic
            pos_err = 0.0
            err_th = 0.0

        if frame.phase == PHASE_ENDED:
            track.speed = 0.0
            if dt_s <= 1e-6:
                track.roll_deg = 0.0
                track.roll_rate_deg_s = 0.0

        track.heading_deg = _theta_to_heading_deg(track.theta_rad)
        track.alive = True
        turn_progress = self._calcular_turn_progress(track, pos_err, err_th)
        return _make_pose(
            x=track.x,
            y=track.y,
            heading_deg=track.heading_deg,
            roll_deg=track.roll_deg,
            speed=track.speed,
            alive=True,
            turn_rate_deg_s=math.degrees(track.omega_rad_s),
            turn_progress=turn_progress,
            discontinuous=False,
        )

    def _calcular_turn_progress(
        self, track: _BikeTrack, pos_err: float, err_th: float
    ) -> float:
        if pos_err < 1e-6 and err_th < 1e-5 and abs(track.roll_deg) < 1e-4:
            return 0.0
        if track.active_turn_sign == 0.0 and err_th < 1e-5 and abs(track.roll_deg) < 1e-4:
            return 0.0
        th_frac = min(1.0, err_th / (0.5 * math.pi))
        roll_frac = min(1.0, abs(track.roll_deg) / max(MAX_ROLL_DEG, 1e-6))
        dev_frac = min(1.0, pos_err / max(MAX_LOGICAL_DEVIATION, 1e-6))
        return max(0.0, min(1.0, max(th_frac, roll_frac, dev_frac)))

    def _amortecer_roll_morte(self, track: _BikeTrack, dt_s: float) -> float:
        if dt_s <= 0.0:
            return track.roll_deg + (0.0 - track.roll_deg) * 0.35
        n_sub = max(1, math.ceil(dt_s / _SUBSTEP_MAX_DT_S))
        h = dt_s / float(n_sub)
        w_r = 1.0 / max(0.014, ROLL_TAU_OUT_S)
        roll = track.roll_deg
        roll_rate = track.roll_rate_deg_s
        for _ in range(n_sub):
            roll_acc = -w_r * w_r * roll - 2.0 * ROLL_DAMPING * w_r * roll_rate
            roll_rate += roll_acc * h
            roll += roll_rate * h
        track.roll_rate_deg_s = roll_rate
        if abs(roll) < 1e-4 and abs(roll_rate) < 1e-2:
            track.roll_rate_deg_s = 0.0
            return 0.0
        return roll

    def _iniciar_eliminacao(
        self,
        track: _BikeTrack,
        bike: BikeState,
        elim_tick: int,
        reason: str,
    ) -> None:
        """Configura o trajeto terminal desde a pose contínua atual até o impacto."""
        death_dir = bike.dir
        cx, cy = int(bike.cell[0]), int(bike.cell[1])
        dx, dy = _dir_delta(death_dir)

        death_start_xy = (track.x, track.y)
        death_start_hdg = track.heading_deg

        if reason in ("DISC", "BULLET"):
            impact_xy = death_start_xy
        else:
            impact_xy = (float(cx) + 0.5 * dx, float(cy) + 0.5 * dy)

        track.eliminated = True
        track.death_tick = int(elim_tick)
        track.death_reason = str(reason)
        track.death_cell = (cx, cy)
        track.death_dir = death_dir
        track.death_start_xy = death_start_xy
        track.death_start_hdg = death_start_hdg
        track.impact_xy = impact_xy
        track.impact_emitted = False
        track.max_death_alpha = 0.0
        _log.debug(
            "Moto %d eliminada (%s) no tick %d: celula=%s dir=%s start=%s impacto=%s",
            track.pid,
            reason,
            elim_tick,
            track.death_cell,
            death_dir,
            death_start_xy,
            impact_xy,
        )

    def _atualizar_morte(
        self,
        track: _BikeTrack,
        tick: int,
        alpha: float,
        dt_s: float,
        v_nom: float,
        tick_s: float,
    ) -> Pose:
        """Avança suavemente até o ponto de impacto e congela com `alive=False`."""
        ix, iy = (
            track.impact_xy
            if track.impact_xy is not None
            else (float(track.death_cell[0]), float(track.death_cell[1]))
        )
        target_hdg = (
            _dir_heading(track.death_dir)
            if (track.death_reason or "WALL") in _COLLISION_REASONS
            else track.death_start_hdg
        )

        if track.impact_emitted:
            track.x, track.y = ix, iy
            track.heading_deg = target_hdg
            track.roll_deg = self._amortecer_roll_morte(track, dt_s) if dt_s > 0.0 else 0.0
            track.speed = 0.0
            track.alive = False
            return _make_pose(
                x=ix,
                y=iy,
                heading_deg=target_hdg,
                roll_deg=track.roll_deg,
                speed=0.0,
                alive=False,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=False,
            )

        reason = track.death_reason or "WALL"
        if reason not in _COLLISION_REASONS:
            track.x, track.y = ix, iy
            track.heading_deg = target_hdg
            track.omega_rad_s = 0.0
            track.roll_deg = 0.0
            track.roll_rate_deg_s = 0.0
            track.speed = 0.0
            track.alive = False
            track.impact_emitted = True
            self._pending_impacts.append((track.pid, (ix, iy), reason))
            return _make_pose(
                x=ix,
                y=iy,
                heading_deg=target_hdg,
                roll_deg=0.0,
                speed=0.0,
                alive=False,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=False,
            )

        if tick > track.death_tick:
            prog = 1.0
        else:
            alpha_mono = max(track.max_death_alpha, alpha)
            track.max_death_alpha = alpha_mono
            prog = min(1.0, alpha_mono / _IMPACT_ALPHA)

        if prog >= 1.0 - 1e-9:
            track.x, track.y = ix, iy
            track.heading_deg = target_hdg
            track.theta_rad = _dir_theta(track.death_dir)
            track.omega_rad_s = 0.0
            track.roll_deg = 0.0
            track.roll_rate_deg_s = 0.0
            track.speed = 0.0
            track.alive = False
            track.impact_emitted = True
            self._pending_impacts.append((track.pid, (ix, iy), reason))
            return _make_pose(
                x=ix,
                y=iy,
                heading_deg=target_hdg,
                roll_deg=0.0,
                speed=0.0,
                alive=False,
                turn_rate_deg_s=0.0,
                turn_progress=0.0,
                discontinuous=False,
            )

        sx, sy = track.death_start_xy
        nx = sx + (ix - sx) * prog
        ny = sy + (iy - sy) * prog
        dh = _shortest_angle_diff(target_hdg, track.death_start_hdg)
        nhdg = _wrap_angle_deg(track.death_start_hdg + dh * prog)
        new_roll = self._amortecer_roll_morte(track, dt_s)
        impact_dur_s = max(1e-6, _IMPACT_ALPHA * tick_s)
        turn_rate_deg_s = (-dh / impact_dur_s) if abs(dh) > 1e-6 else 0.0
        turn_prog = min(1.0, max(abs(dh) / 90.0, abs(new_roll) / max(MAX_ROLL_DEG, 1e-6)))
        track.x, track.y = nx, ny
        track.heading_deg = nhdg
        track.roll_deg = new_roll
        track.speed = v_nom
        track.alive = True
        return _make_pose(
            x=nx,
            y=ny,
            heading_deg=nhdg,
            roll_deg=new_roll,
            speed=v_nom,
            alive=True,
            turn_rate_deg_s=turn_rate_deg_s,
            turn_progress=turn_prog,
            discontinuous=False,
        )
