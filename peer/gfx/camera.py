"""Controle de câmera 3D da arena e perseguição às motos (Agente 5).

Separa toda a matemática de enquadramento, projeção NDC, parallax, perseguição,
voo cinemático e shake em funções puras (sem importar Panda3D) para permitir
validação unitária completa sem GPU.
"""

import logging
import math

from peer.gfx.palette import CAMERA_MODES, DIR_HEADING
from peer.gfx.state import (
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    FrameState,
    Pose,
)

log = logging.getLogger("dualnode.gfx.camera")

# Margens seguras da arena em coordenadas NDC [-1, 1]^2 para não sobrepor o HUD
# Topo >= 0.68 reservado ao placar/feed/debug; base <= -0.82 reservada ao status
HUD_SAFE_NDC: tuple[float, float, float, float] = (-0.90, 0.90, -0.78, 0.64)

DEFAULT_VFOV_DEG = 42.0
CHASE_VFOV_DEG = 47.0
CHASE_DEFAULT_BACK = 2.82
CHASE_DEFAULT_HEIGHT = 0.80
CHASE_DEFAULT_LOOK_AHEAD = 6.2
CHASE_MIN_BACK = 1.35
CHASE_MAX_BACK = 8.50
CHASE_ZOOM_STEP = 0.45
CHASE_ZOOM_RATE = 12.0
MOUSE_LOOK_SENSITIVITY_DEG_PER_PX = 0.18
CHASE_MIN_PITCH_DEG = -45.0
CHASE_MAX_PITCH_DEG = 20.0
FP_VFOV_DEG = 62.0
FP_NEAR_CLIP = 0.08
FP_EYE_FWD = 0.20
FP_EYE_Z = 0.56
FP_ROLL_FOLLOW = 0.35
FP_MAX_ROLL_DEG = 15.0
FP_ROLL_RATE = 10.0
FP_MAX_YAW_DEG = 105.0
FP_MIN_PITCH_DEG = -22.0
FP_MAX_PITCH_DEG = 28.0
CHASE_HEADING_RATE = 5.5
CHASE_HEADING_CATCHUP_DEG = 35.0
CHASE_HEADING_CATCHUP_GAIN = 0.08
CHASE_ROLL_FOLLOW = 0.11
CHASE_MAX_ROLL_DEG = 4.5
CHASE_ROLL_RATE = 6.0
CHASE_LAT_GAIN = 0.014
CHASE_MAX_LAT = 0.42
CHASE_LAT_RATE = 5.5
CHASE_LOOK_INTO_TURN = 0.35
CHASE_POS_RATE = 10.5
CHASE_TGT_RATE = 12.5
OVERVIEW_PITCH_DEG = 48.0
DEFAULT_ASPECT = 16.0 / 9.0

MAX_SHAKE_TRAUMA = 1.0
SHAKE_DECAY_RATE = 8.5
MAX_SHAKE_OFFSET = 0.28
MAX_SHAKE_ROLL_DEG = 1.5


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _exp_alpha(rate: float, dt: float) -> float:
    if dt <= 0.0:
        return 0.0
    if rate <= 0.0:
        return 1.0
    return 1.0 - math.exp(-rate * dt)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _angle_diff_deg(target: float, source: float) -> float:
    return ((target - source + 180.0) % 360.0) - 180.0


def _lerp_vec3(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )


def _normalize_bounds(
    bounds: tuple[float, float, float, float, float] | None,
) -> tuple[float, float, float, float, float]:
    if not bounds or len(bounds) < 5:
        return (-20.0, 20.0, -10.0, 10.0, 1.5)
    min_x, max_x, min_y, max_y, wall_h = (float(v) for v in bounds[:5])
    if max_x <= min_x:
        min_x, max_x = -20.0, 20.0
    if max_y <= min_y:
        min_y, max_y = -10.0, 10.0
    wall_h = max(0.1, wall_h)
    return (min_x, max_x, min_y, max_y, wall_h)


def heading_to_forward_xy(heading_deg: float) -> tuple[float, float]:
    """Converte heading H do Panda3D (graus anti-horário, U=0 -> +Y) para vetor unitário XY."""
    rad = math.radians(float(heading_deg))
    return (-math.sin(rad), math.cos(rad))


def effective_fov_deg(aspect_ratio: float, min_vfov_deg: float = DEFAULT_VFOV_DEG) -> tuple[float, float]:
    """Calcula `(hfov_deg, vfov_deg)` mantendo FOV vertical consistente em widescreen."""
    asp = max(0.25, float(aspect_ratio or DEFAULT_ASPECT))
    if asp >= 1.0:
        vfov = float(min_vfov_deg)
        tan_v = math.tan(math.radians(vfov * 0.5))
        hfov = math.degrees(2.0 * math.atan(asp * tan_v))
        return (hfov, vfov)
    hfov = float(min_vfov_deg)
    tan_h = math.tan(math.radians(hfov * 0.5))
    vfov = math.degrees(2.0 * math.atan(tan_h / asp))
    return (hfov, vfov)


def _camera_basis(
    cam_pos: tuple[float, float, float],
    look_target: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Devolve base ortonormal `(right, cam_up, forward)` alinhada ao `lookAt` do Panda3D."""
    fx = look_target[0] - cam_pos[0]
    fy = look_target[1] - cam_pos[1]
    fz = look_target[2] - cam_pos[2]
    fnorm = math.sqrt(fx * fx + fy * fy + fz * fz)
    if fnorm < 1e-8:
        forward = (0.0, 1.0, 0.0)
    else:
        forward = (fx / fnorm, fy / fnorm, fz / fnorm)

    # right = normalize(forward x world_up(0, 0, 1)) = (fy, -fx, 0)
    rx, ry, rz = forward[1], -forward[0], 0.0
    rnorm = math.sqrt(rx * rx + ry * ry)
    if rnorm < 1e-8:
        right = (1.0, 0.0, 0.0)
    else:
        right = (rx / rnorm, ry / rnorm, 0.0)

    # cam_up = right x forward
    ux = right[1] * forward[2] - right[2] * forward[1]
    uy = right[2] * forward[0] - right[0] * forward[2]
    uz = right[0] * forward[1] - right[1] * forward[0]
    return (right, (ux, uy, uz), forward)


def project_point_ndc(
    point_xyz: tuple[float, float, float],
    cam_pos: tuple[float, float, float],
    look_target: tuple[float, float, float],
    aspect_ratio: float,
    vfov_deg: float = DEFAULT_VFOV_DEG,
) -> tuple[float, float, float]:
    """Projeta um ponto 3D para `(ndc_x, ndc_y, depth)` sem depender do Panda3D."""
    hfov_deg, eff_vfov = effective_fov_deg(aspect_ratio, vfov_deg)
    tan_hx = math.tan(math.radians(hfov_deg * 0.5))
    tan_vy = math.tan(math.radians(eff_vfov * 0.5))

    right, cam_up, forward = _camera_basis(cam_pos, look_target)
    vx = point_xyz[0] - cam_pos[0]
    vy = point_xyz[1] - cam_pos[1]
    vz = point_xyz[2] - cam_pos[2]

    px = vx * right[0] + vy * right[1] + vz * right[2]
    py = vx * cam_up[0] + vy * cam_up[1] + vz * cam_up[2]
    pz = vx * forward[0] + vy * forward[1] + vz * forward[2]

    if pz <= 1e-6:
        return (0.0, 0.0, pz)
    return (px / (pz * tan_hx), py / (pz * tan_vy), pz)


def compute_overview_framing(
    bounds: tuple[float, float, float, float, float],
    aspect_ratio: float,
    vfov_deg: float = DEFAULT_VFOV_DEG,
    pitch_deg: float = OVERVIEW_PITCH_DEG,
    margins: tuple[float, float, float, float] = HUD_SAFE_NDC,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Calcula `(cam_pos, look_target)` enquadrando os 8 cantos da arena no retângulo seguro."""
    min_x, max_x, min_y, max_y, wall_h = _normalize_bounds(bounds)
    rx_min, rx_max, ry_min, ry_max = margins
    rx_abs = min(abs(rx_min), abs(rx_max))
    ry_pos = max(0.1, float(ry_max))
    ry_neg = max(0.1, float(-ry_min))
    ry_mid = 0.5 * (ry_min + ry_max)

    hfov_deg, eff_vfov = effective_fov_deg(aspect_ratio, vfov_deg)
    tan_hx = math.tan(math.radians(hfov_deg * 0.5))
    tan_vy = math.tan(math.radians(eff_vfov * 0.5))

    pitch = math.radians(_clamp(pitch_deg, 15.0, 85.0))
    sin_p = math.sin(pitch)
    cos_p = math.cos(pitch)

    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    cz = wall_h * 0.25

    corners = [
        (x, y, z)
        for x in (min_x, max_x)
        for y in (min_y, max_y)
        for z in (0.0, wall_h)
    ]

    shift = -ry_mid * max(max_x - min_x, max_y - min_y) * 0.5 * tan_vy
    dist = 20.0
    for _ in range(6):
        tx = cx
        ty = cy + shift * sin_p
        tz = cz + shift * cos_p
        req = 2.0
        for qx, qy, qz in corners:
            dx = qx - tx
            dy = (qy - ty) * sin_p + (qz - tz) * cos_p
            dz0 = (qy - ty) * cos_p - (qz - tz) * sin_p
            req = max(
                req,
                (dx / (rx_abs * tan_hx)) - dz0,
                (-dx / (rx_abs * tan_hx)) - dz0,
                (dy / (ry_pos * tan_vy)) - dz0,
                (-dy / (ry_neg * tan_vy)) - dz0,
                1.5 - dz0,
            )
        dist = req
        cam_y = ty - dist * cos_p
        cam_z = tz + dist * sin_p
        ys = []
        for qx, qy, qz in corners:
            vy = (qy - cam_y) * sin_p + (qz - cam_z) * cos_p
            vz = (qy - cam_y) * cos_p - (qz - cam_z) * sin_p
            ys.append(vy / (max(vz, 1e-4) * tan_vy))
        actual_mid = 0.5 * (min(ys) + max(ys))
        shift += (actual_mid - ry_mid) * dist * tan_vy

    tx = cx
    ty = cy + shift * sin_p
    tz = cz + shift * cos_p
    req = 2.0
    for qx, qy, qz in corners:
        dx = qx - tx
        dy = (qy - ty) * sin_p + (qz - tz) * cos_p
        dz0 = (qy - ty) * cos_p - (qz - tz) * sin_p
        req = max(
            req,
            (dx / (rx_abs * tan_hx)) - dz0,
            (-dx / (rx_abs * tan_hx)) - dz0,
            (dy / (ry_pos * tan_vy)) - dz0,
            (-dy / (ry_neg * tan_vy)) - dz0,
            1.5 - dz0,
        )
    dist = req
    cam_pos = (tx, ty - dist * cos_p, tz + dist * sin_p)
    return (cam_pos, (tx, ty, tz))


def compute_parallax_offset(
    focus_world_xy: tuple[float, float] | None,
    bounds: tuple[float, float, float, float, float],
    max_shift_x: float = 0.85,
    max_shift_y: float = 0.45,
) -> tuple[float, float]:
    """Calcula deslocamento suave e limitado para o parallax no modo OVERVIEW."""
    if focus_world_xy is None:
        return (0.0, 0.0)
    min_x, max_x, min_y, max_y, _ = _normalize_bounds(bounds)
    half_w = max(0.5 * (max_x - min_x), 1.0)
    half_h = max(0.5 * (max_y - min_y), 1.0)
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)

    nx = _clamp((focus_world_xy[0] - cx) / half_w, -1.0, 1.0)
    ny = _clamp((focus_world_xy[1] - cy) / half_h, -1.0, 1.0)

    # Limita a <= 3.5% da meia-largura/altura para manter folga segura dentro do HUD
    lim_x = min(max_shift_x, half_w * 0.035)
    lim_y = min(max_shift_y, half_h * 0.035)
    return (nx * lim_x, ny * lim_y)


def compute_chase_zoom_height(back_dist: float) -> float:
    """Escala a altura da câmera de perseguição proporcionalmente à distância do zoom."""
    dist = max(0.5, float(back_dist))
    return max(0.45, CHASE_DEFAULT_HEIGHT * (dist / CHASE_DEFAULT_BACK) ** 0.85)


def compute_chase_pose(
    bike_world_xy: tuple[float, float],
    heading_deg: float,
    bounds: tuple[float, float, float, float, float],
    back_dist: float = CHASE_DEFAULT_BACK,
    height: float = CHASE_DEFAULT_HEIGHT,
    look_ahead: float = CHASE_DEFAULT_LOOK_AHEAD,
    lat_offset: float = 0.0,
    look_heading_deg: float | None = None,
    yaw_offset_deg: float = 0.0,
    pitch_offset_deg: float = 0.0,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Calcula `(cam_pos, look_target)` atrás da moto com suporte a zoom e mouse-look."""
    _normalize_bounds(bounds)
    bx, by = float(bike_world_xy[0]), float(bike_world_xy[1])
    yaw_off = float(yaw_offset_deg)
    pitch_off = _clamp(float(pitch_offset_deg), CHASE_MIN_PITCH_DEG, CHASE_MAX_PITCH_DEG)
    fx, fy = heading_to_forward_xy(heading_deg)
    rx, ry = fy, -fx

    if abs(yaw_off) < 1e-6 and abs(pitch_off) < 1e-6:
        lfx, lfy = heading_to_forward_xy(
            look_heading_deg if look_heading_deg is not None else heading_deg
        )
        cam_z = max(0.35, float(height))
        cam_pos = (
            bx - fx * back_dist + rx * lat_offset,
            by - fy * back_dist + ry * lat_offset,
            cam_z,
        )
        look_target = (
            bx + lfx * look_ahead + rx * (lat_offset * 0.25),
            by + lfy * look_ahead + ry * (lat_offset * 0.25),
            0.56,
        )
        return (cam_pos, look_target)

    view_heading = (float(heading_deg) + yaw_off) % 360.0
    vfx, vfy = heading_to_forward_xy(view_heading)
    pr = math.radians(pitch_off)
    horiz_back = float(back_dist) * math.cos(pr)
    cam_z = max(0.35, float(height) - float(back_dist) * math.sin(pr))
    cam_pos = (
        bx - vfx * horiz_back + rx * lat_offset,
        by - vfy * horiz_back + ry * lat_offset,
        cam_z,
    )
    if look_heading_deg is not None and abs(yaw_off) < 1e-6:
        lfx, lfy = heading_to_forward_xy(look_heading_deg)
    else:
        lfx, lfy = vfx, vfy
    if pr >= 0.0:
        look_z = 0.56 + look_ahead * math.sin(pr)
    else:
        look_z = max(0.15, 0.56 + look_ahead * math.sin(pr) * 0.45)
    look_target = (
        bx + lfx * look_ahead * math.cos(pr) + rx * (lat_offset * 0.25),
        by + lfy * look_ahead * math.cos(pr) + ry * (lat_offset * 0.25),
        look_z,
    )
    return (cam_pos, look_target)


def compute_first_person_pose(
    bike_world_xy: tuple[float, float],
    heading_deg: float,
    bike_roll_deg: float = 0.0,
    look_yaw_offset_deg: float = 0.0,
    look_pitch_deg: float = 0.0,
    eye_fwd: float = FP_EYE_FWD,
    eye_z: float = FP_EYE_Z,
    look_dist: float = 8.0,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Calcula `(cam_pos, look_target)` no cockpit 1ª pessoa acompanhando a inclinação."""
    bx, by = float(bike_world_xy[0]), float(bike_world_xy[1])
    roll = float(bike_roll_deg)
    rad = math.radians(roll)
    ox = math.copysign(0.095 * (1.0 - math.cos(abs(rad))), roll) if abs(roll) > 1e-6 else 0.0
    oz = max(0.0, 0.11 * math.sin(abs(rad)))

    lx = float(eye_z) * math.sin(rad) + ox
    ly = float(eye_fwd)
    lz = max(0.32, float(eye_z) * math.cos(rad) + oz)

    fx, fy = heading_to_forward_xy(heading_deg)
    rx, ry = fy, -fx
    cam_pos = (
        bx + fx * ly + rx * lx,
        by + fy * ly + ry * lx,
        lz,
    )

    clamped_yaw = _clamp(float(look_yaw_offset_deg), -FP_MAX_YAW_DEG, FP_MAX_YAW_DEG)
    clamped_pitch = _clamp(float(look_pitch_deg), FP_MIN_PITCH_DEG, FP_MAX_PITCH_DEG)
    view_heading = (float(heading_deg) + clamped_yaw) % 360.0
    vfx, vfy = heading_to_forward_xy(view_heading)
    pr = math.radians(clamped_pitch)
    look_target = (
        cam_pos[0] + vfx * float(look_dist) * math.cos(pr),
        cam_pos[1] + vfy * float(look_dist) * math.cos(pr),
        cam_pos[2] + float(look_dist) * math.sin(pr),
    )
    return (cam_pos, look_target)


def compute_cinematic_pose(
    bounds: tuple[float, float, float, float, float],
    aspect_ratio: float,
    progress: float,
    vfov_deg: float = DEFAULT_VFOV_DEG,
    pitch_deg: float = OVERVIEW_PITCH_DEG,
    margins: tuple[float, float, float, float] = HUD_SAFE_NDC,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Voo de entrada suave durante a contagem regressiva, terminando exatamente no OVERVIEW."""
    p = _clamp(progress, 0.0, 1.0)
    smooth = p * p * (3.0 - 2.0 * p)

    ov_pos, ov_tgt = compute_overview_framing(
        bounds, aspect_ratio, vfov_deg=vfov_deg, pitch_deg=pitch_deg, margins=margins
    )
    min_x, max_x, min_y, max_y, wall_h = _normalize_bounds(bounds)
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    span = max(max_x - min_x, max_y - min_y)

    # Começa em um ângulo diagonal baixo varrendo a arena e sobe até o OVERVIEW
    dx = ov_pos[0] - ov_tgt[0]
    dy = ov_pos[1] - ov_tgt[1]
    dz = ov_pos[2] - ov_tgt[2]
    horiz_r = math.hypot(dx, dy)

    ang_offset = math.radians(-38.0 * (1.0 - smooth))
    base_ang = math.atan2(dy, dx)
    ang = base_ang + ang_offset
    r = horiz_r * (0.68 + 0.32 * smooth)
    z = max(wall_h + 3.5, dz * (0.48 + 0.52 * smooth) + span * 0.04 * (1.0 - smooth))

    start_tgt = (cx, cy, 0.4)
    tgt = _lerp_vec3(start_tgt, ov_tgt, smooth)
    pos = (tgt[0] + r * math.cos(ang), tgt[1] + r * math.sin(ang), tgt[2] + z)
    return (pos, tgt)


def compute_spectate_winner_pose(
    winner_world_xy: tuple[float, float],
    angle_rad: float,
    bounds: tuple[float, float, float, float, float],
    radius: float = 7.4,
    height: float = 4.2,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Órbita próxima em volta do vencedor no fim da partida, deixando a moto abaixo do cartão final."""
    _, _, _, _, wall_h = _normalize_bounds(bounds)
    wx, wy = float(winner_world_xy[0]), float(winner_world_xy[1])
    cam_z = max(height, wall_h + 2.2)
    cam_pos = (
        wx + math.cos(angle_rad) * radius,
        wy + math.sin(angle_rad) * radius,
        cam_z,
    )
    return (cam_pos, (wx, wy, 1.25))


def compute_shake_offset(
    trauma: float,
    clock_s: float,
) -> tuple[tuple[float, float, float], float]:
    """Calcula deslocamento `(dx, dy, dz)` e roll em graus com limite anti-enjoo."""
    tr = _clamp(trauma, 0.0, MAX_SHAKE_TRAUMA)
    if tr <= 1e-4:
        return ((0.0, 0.0, 0.0), 0.0)
    intensity = tr * tr
    dx = math.sin(clock_s * 47.0) * MAX_SHAKE_OFFSET * intensity
    dy = math.cos(clock_s * 53.0) * MAX_SHAKE_OFFSET * 0.75 * intensity
    dz = math.sin(clock_s * 61.0) * MAX_SHAKE_OFFSET * 0.5 * intensity
    roll = math.sin(clock_s * 41.0) * MAX_SHAKE_ROLL_DEG * intensity
    return ((dx, dy, dz), roll)


class CameraRig:
    """Gerencia modos (`OVERVIEW`, `CHASE`, `FIRST_PERSON`, `CINEMATIC`, `SPECTATE`), zoom, mouse-look e shake."""

    def __init__(self, base, scene) -> None:
        self.base = base
        self.scene = scene
        self.mode = "CHASE"

        self._manual_mode = False
        self._was_alive: bool | None = None
        self._spectate_pid: int | None = None
        self._countdown_total_s = 3.0
        self._clock_s = 0.0
        self._shake_trauma = 0.0
        self._last_aspect: float | None = None
        self._last_vfov: float | None = None
        self._default_near: float = self._read_default_near()
        self._last_near: float | None = None

        self._chase_target_back: float = CHASE_DEFAULT_BACK
        self._chase_back: float = CHASE_DEFAULT_BACK
        self._look_yaw_deg: float = 0.0
        self._look_pitch_deg: float = 0.0

        self._cam_pos: tuple[float, float, float] | None = None
        self._look_target: tuple[float, float, float] | None = None
        self._smooth_heading: float | None = None
        self._smooth_roll: float = 0.0
        self._smooth_lat: float = 0.0
        self._last_target_world_xy: tuple[float, float] | None = None
        self._last_frame: FrameState | None = None

        self._sync_lens(self._get_aspect_ratio())
        self._snap_to_overview()

    def _read_default_near(self) -> float:
        cam_lens = getattr(self.base, "camLens", None)
        if cam_lens is not None and hasattr(cam_lens, "getNear"):
            try:
                val = float(cam_lens.getNear())
                if val > 0.01:
                    return val
            except Exception:
                pass
        return 1.0

    @property
    def chase_distance(self) -> float:
        """Distância alvo atual da câmera de perseguição (ajustada pela roda do mouse)."""
        return self._chase_target_back

    @property
    def look_yaw_deg(self) -> float:
        """Deslocamento horizontal atual do olhar aplicado pelo mouse (em graus)."""
        return self._look_yaw_deg

    def set_scene(self, scene) -> None:
        """Atualiza a referência de `ArenaScene` (ex.: após um `RESET` recriar a arena)."""
        self.scene = scene
        self._manual_mode = False
        self._was_alive = None
        self._spectate_pid = None
        self._countdown_total_s = 3.0
        self._shake_trauma = 0.0
        self._smooth_heading = None
        self._smooth_roll = 0.0
        self._smooth_lat = 0.0
        self._look_yaw_deg = 0.0
        self._look_pitch_deg = 0.0
        self._last_target_world_xy = None
        if self.mode in ("OVERVIEW", "SPECTATE", "CINEMATIC"):
            self.mode = "CHASE"
        self._snap_to_overview()

    def set_mode(self, mode: str) -> None:
        """Alterna o modo ativo (`OVERVIEW`, `CHASE`, `FIRST_PERSON`, `CINEMATIC`, `SPECTATE`)."""
        norm = str(mode or "OVERVIEW").strip().upper()
        if norm not in CAMERA_MODES:
            log.warning("Modo de câmera desconhecido '%s'; mantendo '%s'", mode, self.mode)
            return
        prev_mode = self.mode
        self.mode = norm
        self._manual_mode = True
        if norm != prev_mode:
            self._last_target_world_xy = None
            self._smooth_heading = None
            self._smooth_roll = 0.0
            self._smooth_lat = 0.0
            self._look_yaw_deg = 0.0
            self._look_pitch_deg = 0.0
        if norm == "SPECTATE" and self._spectate_pid is None and self._last_frame is not None:
            self.next_spectate_target(self._last_frame)

    def cycle_mode(self) -> str:
        """Alterna entre `OVERVIEW` e `CHASE` (acionado pela tecla `C`)."""
        if self.mode in ("CHASE", "FIRST_PERSON"):
            self.set_mode("OVERVIEW")
        else:
            frame = self._last_frame
            if frame is not None and frame.my_pid is not None:
                bike = frame.bikes.get(frame.my_pid)
                if bike is not None and not bike.alive:
                    if self.mode == "OVERVIEW":
                        self.set_mode("SPECTATE")
                    else:
                        self.set_mode("OVERVIEW")
                    return self.mode
            self.set_mode("CHASE")
        return self.mode

    def toggle_first_person(self) -> str:
        """Alterna entre cockpit `FIRST_PERSON` e `CHASE` (acionado pela tecla `V`)."""
        if self.mode == "FIRST_PERSON":
            self.set_mode("CHASE")
            return self.mode
        frame = self._last_frame
        if frame is not None and frame.my_pid is not None:
            bike = frame.bikes.get(frame.my_pid)
            if bike is not None and not bike.alive:
                if self.mode == "SPECTATE":
                    self.set_mode("OVERVIEW")
                else:
                    self.set_mode("SPECTATE")
                return self.mode
        self.set_mode("FIRST_PERSON")
        return self.mode

    def adjust_zoom(self, steps: float) -> float:
        """Aproxima (`steps > 0`) ou afasta (`steps < 0`) a distância da câmera `CHASE`/`SPECTATE`."""
        self._chase_target_back = _clamp(
            self._chase_target_back - float(steps) * CHASE_ZOOM_STEP,
            CHASE_MIN_BACK,
            CHASE_MAX_BACK,
        )
        return self._chase_target_back

    def apply_mouse_look(self, dyaw_deg: float, dpitch_deg: float) -> tuple[float, float]:
        """Aplica deslocamento angular do olhar do mouse sem alterar a direção da moto."""
        if self.mode == "FIRST_PERSON":
            self._look_yaw_deg = _clamp(
                self._look_yaw_deg + float(dyaw_deg),
                -FP_MAX_YAW_DEG,
                FP_MAX_YAW_DEG,
            )
            self._look_pitch_deg = _clamp(
                self._look_pitch_deg + float(dpitch_deg),
                FP_MIN_PITCH_DEG,
                FP_MAX_PITCH_DEG,
            )
        elif self.mode in ("CHASE", "SPECTATE"):
            self._look_yaw_deg = _angle_diff_deg(self._look_yaw_deg + float(dyaw_deg), 0.0)
            self._look_pitch_deg = _clamp(
                self._look_pitch_deg + float(dpitch_deg),
                CHASE_MIN_PITCH_DEG,
                CHASE_MAX_PITCH_DEG,
            )
        return (self._look_yaw_deg, self._look_pitch_deg)

    def reset_mouse_look(self) -> None:
        """Centraliza novamente a direção do olhar atrás/à frente da moto."""
        self._look_yaw_deg = 0.0
        self._look_pitch_deg = 0.0

    def next_spectate_target(self, frame: FrameState | None = None) -> int | None:
        """Seleciona a próxima moto viva no modo `SPECTATE` (acionado por `TAB`)."""
        ref = frame or self._last_frame
        if ref is None or not ref.bikes:
            self._spectate_pid = None
            self._last_target_world_xy = None
            return None
        vivos = sorted(pid for pid, b in ref.bikes.items() if b.alive)
        if not vivos:
            self._spectate_pid = None
            self._last_target_world_xy = None
            return None
        if self._spectate_pid in vivos:
            idx = (vivos.index(self._spectate_pid) + 1) % len(vivos)
            self._spectate_pid = vivos[idx]
        else:
            self._spectate_pid = vivos[0]
        self._smooth_heading = None
        self._last_target_world_xy = None
        return self._spectate_pid

    def shake(self, strength: float = 1.0) -> None:
        """Aplica impulso temporário de tremor na câmera (limitado para evitar enjoo)."""
        val = max(0.0, float(strength))
        self._shake_trauma = min(MAX_SHAKE_TRAUMA, self._shake_trauma + val * 0.65)

    def _get_aspect_ratio(self) -> float:
        try:
            if hasattr(self.base, "getAspectRatio"):
                asp = float(self.base.getAspectRatio())
                if asp > 0.1:
                    return asp
        except Exception:
            pass
        try:
            win = getattr(self.base, "win", None)
            if win is not None and hasattr(win, "getXSize") and hasattr(win, "getYSize"):
                h = win.getYSize()
                if h > 0:
                    return float(win.getXSize()) / float(h)
        except Exception:
            pass
        return DEFAULT_ASPECT

    def _sync_lens(
        self,
        aspect: float,
        vfov_deg: float | None = None,
        near_clip: float | None = None,
    ) -> None:
        cam_lens = getattr(self.base, "camLens", None)
        if vfov_deg is not None:
            target_vfov = float(vfov_deg)
        elif self.mode == "FIRST_PERSON":
            target_vfov = FP_VFOV_DEG
        elif self.mode in ("CHASE", "SPECTATE"):
            target_vfov = CHASE_VFOV_DEG
        else:
            target_vfov = DEFAULT_VFOV_DEG
        target_near = float(
            near_clip
            if near_clip is not None
            else (FP_NEAR_CLIP if self.mode == "FIRST_PERSON" else self._default_near)
        )
        if cam_lens is None:
            self._last_aspect = aspect
            self._last_vfov = target_vfov
            self._last_near = target_near
            return
        aspect_ok = self._last_aspect is not None and abs(aspect - self._last_aspect) < 1e-4
        vfov_ok = self._last_vfov is not None and abs(target_vfov - self._last_vfov) < 1e-2
        near_ok = self._last_near is not None and abs(target_near - self._last_near) < 1e-4
        if aspect_ok and vfov_ok and near_ok:
            return
        self._last_aspect = aspect
        self._last_vfov = target_vfov
        self._last_near = target_near
        try:
            if hasattr(cam_lens, "setAspectRatio") and not aspect_ok:
                cam_lens.setAspectRatio(aspect)
            if hasattr(cam_lens, "setMinFov") and not vfov_ok:
                cam_lens.setMinFov(target_vfov)
            elif hasattr(cam_lens, "setFov") and (not vfov_ok or not aspect_ok):
                hfov, vfov = effective_fov_deg(aspect, target_vfov)
                cam_lens.setFov(hfov, vfov)
            if hasattr(cam_lens, "setNear") and not near_ok:
                cam_lens.setNear(target_near)
        except Exception:
            pass

    def _get_bounds(self) -> tuple[float, float, float, float, float]:
        if self.scene is not None and hasattr(self.scene, "bounds"):
            return _normalize_bounds(self.scene.bounds())
        return (-20.0, 20.0, -10.0, 10.0, 1.5)

    def _grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        if self.scene is not None and hasattr(self.scene, "grid_to_world"):
            return self.scene.grid_to_world(gx, gy)
        return (float(gx), -float(gy))

    def _snap_to_overview(self) -> None:
        bounds = self._get_bounds()
        aspect = self._get_aspect_ratio()
        pos, tgt = compute_overview_framing(bounds, aspect)
        self._cam_pos = pos
        self._look_target = tgt
        self._apply_camera_transform(pos, tgt, 0.0)

    def _apply_camera_transform(
        self,
        cam_pos: tuple[float, float, float],
        look_target: tuple[float, float, float],
        roll_deg: float,
    ) -> None:
        cam = getattr(self.base, "camera", None)
        if cam is None:
            return
        cam.setPos(cam_pos[0], cam_pos[1], cam_pos[2])
        cam.lookAt(look_target[0], look_target[1], look_target[2])
        if hasattr(cam, "setR"):
            cam.setR(roll_deg)

    def _resolve_pose(
        self,
        pid: int | None,
        frame: FrameState,
        poses: dict[int, Pose],
    ) -> tuple[tuple[float, float], float, bool] | None:
        if pid is None:
            return None
        pose = poses.get(pid) if poses else None
        if pose is not None:
            return (self._grid_to_world(pose.x, pose.y), float(pose.heading_deg), bool(pose.alive))
        bike = frame.bikes.get(pid)
        if bike is None:
            return None
        px, py = bike.prev_cell
        cx, cy = bike.cell
        a = _clamp(frame.alpha, 0.0, 1.0)
        gx = px + (cx - px) * a
        gy = py + (cy - py) * a
        heading = float(DIR_HEADING.get(bike.dir, 0))
        return (self._grid_to_world(gx, gy), heading, bool(bike.alive))

    def _pick_alive_pid(self, frame: FrameState, preferred: int | None = None) -> int | None:
        if preferred is not None and preferred in frame.bikes and frame.bikes[preferred].alive:
            return preferred
        for pid in sorted(frame.bikes):
            if frame.bikes[pid].alive:
                return pid
        return None

    def _update_mode_transitions(self, frame: FrameState) -> None:
        for ev in frame.events:
            if ev.kind == EVENT_RESET:
                self._manual_mode = False
                self._was_alive = None
                self._spectate_pid = None
                self._smooth_heading = None
                self._smooth_roll = 0.0
                self._smooth_lat = 0.0
                self._look_yaw_deg = 0.0
                self._look_pitch_deg = 0.0
                self._last_target_world_xy = None
                self._countdown_total_s = max(3.0, float(frame.countdown_s or 0.0))

        if frame.phase == PHASE_COUNTDOWN:
            self._countdown_total_s = max(self._countdown_total_s, float(frame.countdown_s or 0.0), 0.5)
            if not self._manual_mode and self.mode in ("OVERVIEW", "CHASE") and frame.countdown_s > 0.05:
                self.mode = "CINEMATIC"
        elif frame.phase == PHASE_PLAYING and self.mode == "CINEMATIC":
            self.mode = "CHASE" if not self._manual_mode else "OVERVIEW"

        if frame.my_pid is not None and frame.my_pid in frame.bikes:
            my_alive = bool(frame.bikes[frame.my_pid].alive)
            if (
                (self._was_alive is True or self.mode in ("CHASE", "FIRST_PERSON"))
                and not my_alive
                and frame.phase == PHASE_PLAYING
                and self._pick_alive_pid(frame) is not None
            ):
                self.mode = "SPECTATE"
                self._spectate_pid = self._pick_alive_pid(frame)
                self._smooth_heading = None
                self._look_yaw_deg = 0.0
                self._look_pitch_deg = 0.0
                self._last_target_world_xy = None
            self._was_alive = my_alive

        if self.mode == "SPECTATE":
            prev_sp = self._spectate_pid
            self._spectate_pid = self._pick_alive_pid(frame, preferred=self._spectate_pid)
            if self._spectate_pid != prev_sp:
                self._smooth_heading = None
                self._last_target_world_xy = None

    def _smooth_angle_deg(self, cur: float | None, target: float, rate: float, dt: float) -> float:
        if cur is None:
            return target
        diff = _angle_diff_deg(target, cur)
        return (cur + diff * _exp_alpha(rate, dt)) % 360.0

    def update(self, dt: float, frame: FrameState, poses: dict[int, Pose]) -> None:
        """Atualiza posição e orientação da câmera suavemente no frame."""
        step_dt = max(0.0, min(float(dt), 0.1))
        self._clock_s += step_dt
        self._last_frame = frame

        aspect = self._get_aspect_ratio()
        self._sync_lens(aspect)
        bounds = self._get_bounds()

        self._update_mode_transitions(frame)

        desired_pos: tuple[float, float, float]
        desired_tgt: tuple[float, float, float]
        pos_rate = 8.0
        tgt_rate = 10.0
        snap_immediate = False

        if step_dt > 0.0:
            self._chase_back = _lerp(
                self._chase_back,
                self._chase_target_back,
                _exp_alpha(CHASE_ZOOM_RATE, step_dt),
            )
        else:
            self._chase_back = self._chase_target_back

        if self.mode == "CINEMATIC":
            self._last_target_world_xy = None
            if frame.phase == PHASE_COUNTDOWN:
                progress = 1.0 - _clamp(
                    float(frame.countdown_s) / max(self._countdown_total_s, 0.1), 0.0, 1.0
                )
            else:
                progress = 1.0
            desired_pos, desired_tgt = compute_cinematic_pose(bounds, aspect, progress)
            pos_rate = 12.0
            tgt_rate = 12.0

        elif self.mode == "FIRST_PERSON":
            if frame.phase == PHASE_ENDED:
                self._last_target_world_xy = None
                self._sync_lens(aspect, vfov_deg=DEFAULT_VFOV_DEG, near_clip=self._default_near)
                winner = frame.result.get("winner") if isinstance(frame.result, dict) else None
                w_info = self._resolve_pose(winner, frame, poses)
                if w_info is not None:
                    desired_pos, desired_tgt = compute_spectate_winner_pose(
                        w_info[0], self._clock_s * 0.45, bounds
                    )
                else:
                    desired_pos, desired_tgt = compute_overview_framing(bounds, aspect)
                pos_rate = 4.5
                tgt_rate = 6.0
                self._smooth_roll = _lerp(self._smooth_roll, 0.0, _exp_alpha(6.0, step_dt))
            else:
                info = self._resolve_pose(frame.my_pid, frame, poses)
                if info is not None:
                    world_xy, heading_deg, _ = info
                    pose_obj = poses.get(frame.my_pid) if poses else None
                    bike_roll = float(pose_obj.roll_deg) if pose_obj is not None else 0.0
                    speed = float(pose_obj.speed) if pose_obj is not None else 10.0
                    dyn_vfov = FP_VFOV_DEG + _clamp((speed - 10.0) * 0.35, 0.0, 3.5)
                    self._sync_lens(aspect, vfov_deg=dyn_vfov, near_clip=FP_NEAR_CLIP)
                    desired_pos, desired_tgt = compute_first_person_pose(
                        world_xy,
                        heading_deg,
                        bike_roll_deg=bike_roll,
                        look_yaw_offset_deg=self._look_yaw_deg,
                        look_pitch_deg=self._look_pitch_deg,
                    )
                    roll_scale = math.cos(math.radians(self._look_yaw_deg))
                    target_roll = _clamp(
                        bike_roll * FP_ROLL_FOLLOW, -FP_MAX_ROLL_DEG, FP_MAX_ROLL_DEG
                    ) * roll_scale
                    self._smooth_roll = (
                        _lerp(self._smooth_roll, target_roll, _exp_alpha(FP_ROLL_RATE, step_dt))
                        if step_dt > 0.0
                        else target_roll
                    )
                    self._last_target_world_xy = world_xy
                    snap_immediate = True
                else:
                    self._last_target_world_xy = None
                    self._sync_lens(aspect, vfov_deg=DEFAULT_VFOV_DEG, near_clip=self._default_near)
                    desired_pos, desired_tgt = compute_overview_framing(bounds, aspect)
                    self._smooth_roll = _lerp(self._smooth_roll, 0.0, _exp_alpha(6.0, step_dt))

        elif self.mode in ("CHASE", "SPECTATE"):
            if frame.phase == PHASE_ENDED:
                self._last_target_world_xy = None
                self._sync_lens(aspect, vfov_deg=DEFAULT_VFOV_DEG, near_clip=self._default_near)
                winner = frame.result.get("winner") if isinstance(frame.result, dict) else None
                w_info = self._resolve_pose(winner, frame, poses)
                if w_info is not None:
                    desired_pos, desired_tgt = compute_spectate_winner_pose(
                        w_info[0], self._clock_s * 0.45, bounds
                    )
                else:
                    desired_pos, desired_tgt = compute_overview_framing(bounds, aspect)
                pos_rate = 4.5
                tgt_rate = 6.0
                self._smooth_roll = _lerp(self._smooth_roll, 0.0, _exp_alpha(6.0, step_dt))
            else:
                target_pid = (
                    frame.my_pid
                    if self.mode == "CHASE"
                    else self._pick_alive_pid(frame, preferred=self._spectate_pid)
                )
                info = self._resolve_pose(target_pid, frame, poses)
                if info is not None and (info[2] or self.mode == "CHASE"):
                    world_xy, heading_deg, _ = info
                    pose_obj = poses.get(target_pid) if poses else None
                    bike_roll = float(pose_obj.roll_deg) if pose_obj is not None else 0.0
                    speed = float(pose_obj.speed) if pose_obj is not None else 10.0

                    dyn_vfov = CHASE_VFOV_DEG + _clamp((speed - 10.0) * 0.35, 0.0, 2.5)
                    self._sync_lens(aspect, vfov_deg=dyn_vfov, near_clip=self._default_near)
                    zoom_dist = self._chase_back
                    zoom_h = compute_chase_zoom_height(zoom_dist)

                    jumped = bool(getattr(pose_obj, "discontinuous", False))
                    if not jumped and self._last_target_world_xy is not None:
                        last_x, last_y = self._last_target_world_xy
                        if math.hypot(world_xy[0] - last_x, world_xy[1] - last_y) > 5.0:
                            jumped = True

                    if jumped:
                        self._smooth_heading = heading_deg
                        self._smooth_roll = 0.0
                        self._smooth_lat = 0.0
                        desired_pos, desired_tgt = compute_chase_pose(
                            world_xy,
                            heading_deg,
                            bounds,
                            back_dist=zoom_dist,
                            height=zoom_h,
                            lat_offset=0.0,
                            yaw_offset_deg=self._look_yaw_deg,
                            pitch_offset_deg=self._look_pitch_deg,
                        )
                        self._cam_pos = desired_pos
                        self._look_target = desired_tgt
                        snap_immediate = True
                    else:
                        if self._smooth_heading is None:
                            self._smooth_heading = heading_deg
                            raw_diff = 0.0
                        else:
                            raw_diff = _angle_diff_deg(heading_deg, self._smooth_heading)

                        eff_rate = (
                            CHASE_HEADING_RATE
                            + max(0.0, abs(raw_diff) - CHASE_HEADING_CATCHUP_DEG)
                            * CHASE_HEADING_CATCHUP_GAIN
                        )
                        self._smooth_heading = self._smooth_angle_deg(
                            self._smooth_heading, heading_deg, rate=eff_rate, dt=step_dt
                        )
                        ang_diff = _angle_diff_deg(heading_deg, self._smooth_heading)
                        look_heading = (
                            self._smooth_heading + ang_diff * CHASE_LOOK_INTO_TURN
                        ) % 360.0

                        target_roll = _clamp(
                            bike_roll * CHASE_ROLL_FOLLOW,
                            -CHASE_MAX_ROLL_DEG,
                            CHASE_MAX_ROLL_DEG,
                        )
                        self._smooth_roll = _lerp(
                            self._smooth_roll, target_roll, _exp_alpha(CHASE_ROLL_RATE, step_dt)
                        )

                        target_lat = _clamp(
                            ang_diff * CHASE_LAT_GAIN, -CHASE_MAX_LAT, CHASE_MAX_LAT
                        )
                        self._smooth_lat = _lerp(
                            self._smooth_lat, target_lat, _exp_alpha(CHASE_LAT_RATE, step_dt)
                        )

                        use_look_hdg = look_heading if abs(self._look_yaw_deg) < 1e-3 else None
                        desired_pos, desired_tgt = compute_chase_pose(
                            world_xy,
                            self._smooth_heading,
                            bounds,
                            back_dist=zoom_dist,
                            height=zoom_h,
                            lat_offset=self._smooth_lat,
                            look_heading_deg=use_look_hdg,
                            yaw_offset_deg=self._look_yaw_deg,
                            pitch_offset_deg=self._look_pitch_deg,
                        )
                        pos_rate = CHASE_POS_RATE
                        tgt_rate = CHASE_TGT_RATE

                    self._last_target_world_xy = world_xy
                else:
                    self._last_target_world_xy = None
                    desired_pos, desired_tgt = compute_overview_framing(bounds, aspect)
                    self._smooth_roll = _lerp(self._smooth_roll, 0.0, _exp_alpha(6.0, step_dt))

        else:
            # OVERVIEW (padrão)
            self._last_target_world_xy = None
            base_pos, base_tgt = compute_overview_framing(bounds, aspect)
            focus_pid = frame.my_pid if frame.my_pid in frame.bikes else self._pick_alive_pid(frame)
            focus_info = self._resolve_pose(focus_pid, frame, poses)
            focus_xy = focus_info[0] if focus_info is not None else None
            px_off, py_off = compute_parallax_offset(focus_xy, bounds)
            desired_pos = (base_pos[0] + px_off, base_pos[1] + py_off, base_pos[2])
            desired_tgt = (base_tgt[0] + px_off * 0.65, base_tgt[1] + py_off * 0.65, base_tgt[2])
            pos_rate = 6.5
            tgt_rate = 7.5

        if snap_immediate or self._cam_pos is None or self._look_target is None:
            self._cam_pos = desired_pos
            self._look_target = desired_tgt
        else:
            ap = _exp_alpha(pos_rate, step_dt) if step_dt > 0.0 else 1.0
            at = _exp_alpha(tgt_rate, step_dt) if step_dt > 0.0 else 1.0
            self._cam_pos = _lerp_vec3(self._cam_pos, desired_pos, ap)
            self._look_target = _lerp_vec3(self._look_target, desired_tgt, at)

        shake_xyz, shake_roll = compute_shake_offset(self._shake_trauma, self._clock_s)
        if step_dt > 0.0 and self._shake_trauma > 0.0:
            self._shake_trauma *= math.exp(-SHAKE_DECAY_RATE * step_dt)
            if self._shake_trauma < 1e-4:
                self._shake_trauma = 0.0

        final_pos = (
            self._cam_pos[0] + shake_xyz[0],
            self._cam_pos[1] + shake_xyz[1],
            self._cam_pos[2] + shake_xyz[2],
        )
        final_tgt = (
            self._look_target[0] + shake_xyz[0] * 0.4,
            self._look_target[1] + shake_xyz[1] * 0.4,
            self._look_target[2] + shake_xyz[2] * 0.4,
        )
        cam_roll = (
            self._smooth_roll
            if self.mode in ("CHASE", "FIRST_PERSON", "SPECTATE")
            else 0.0
        ) + shake_roll
        self._apply_camera_transform(final_pos, final_tgt, cam_roll)

    def destroy(self) -> None:
        """Libera referências internas da câmera."""
        self._last_frame = None
        self._last_target_world_xy = None
        self.scene = None


__all__ = [
    "CHASE_DEFAULT_BACK",
    "CHASE_DEFAULT_HEIGHT",
    "CHASE_DEFAULT_LOOK_AHEAD",
    "CHASE_HEADING_CATCHUP_DEG",
    "CHASE_HEADING_CATCHUP_GAIN",
    "CHASE_HEADING_RATE",
    "CHASE_LAT_GAIN",
    "CHASE_LAT_RATE",
    "CHASE_LOOK_INTO_TURN",
    "CHASE_MAX_BACK",
    "CHASE_MAX_LAT",
    "CHASE_MAX_PITCH_DEG",
    "CHASE_MAX_ROLL_DEG",
    "CHASE_MIN_BACK",
    "CHASE_MIN_PITCH_DEG",
    "CHASE_POS_RATE",
    "CHASE_ROLL_FOLLOW",
    "CHASE_ROLL_RATE",
    "CHASE_TGT_RATE",
    "CHASE_VFOV_DEG",
    "CHASE_ZOOM_RATE",
    "CHASE_ZOOM_STEP",
    "CameraRig",
    "DEFAULT_ASPECT",
    "DEFAULT_VFOV_DEG",
    "FP_EYE_FWD",
    "FP_EYE_Z",
    "FP_MAX_PITCH_DEG",
    "FP_MAX_ROLL_DEG",
    "FP_MAX_YAW_DEG",
    "FP_MIN_PITCH_DEG",
    "FP_NEAR_CLIP",
    "FP_ROLL_FOLLOW",
    "FP_ROLL_RATE",
    "FP_VFOV_DEG",
    "HUD_SAFE_NDC",
    "MAX_SHAKE_OFFSET",
    "MAX_SHAKE_ROLL_DEG",
    "MAX_SHAKE_TRAUMA",
    "MOUSE_LOOK_SENSITIVITY_DEG_PER_PX",
    "OVERVIEW_PITCH_DEG",
    "compute_chase_pose",
    "compute_chase_zoom_height",
    "compute_cinematic_pose",
    "compute_first_person_pose",
    "compute_overview_framing",
    "compute_parallax_offset",
    "compute_shake_offset",
    "compute_spectate_winner_pose",
    "effective_fov_deg",
    "heading_to_forward_xy",
    "project_point_ndc",
]
