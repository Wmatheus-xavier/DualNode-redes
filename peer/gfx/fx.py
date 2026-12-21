"""Gerenciador de efeitos visuais e partículas com object pooling (Agente 4).

Separa a lógica pura de simulação e pool pré-alocado (`FxSimulation`) da
camada Panda3D (`FxManager`), permitindo testes determinísticos sem GPU e
execução em tempo real sem alocações por frame.
"""

from __future__ import annotations

import logging
import math
import random

from peer.gfx.ascii_textures import build_ascii_fx_beam_texture, build_ascii_fx_ring_texture
from peer.gfx.palette import CELL_SIZE, REFL_CAM_BIT

log = logging.getLogger("dualnode.gfx.fx")

# Formas geométricas no pool unificado de partículas
SHAPE_CUBE = 0
SHAPE_TRI = 1
SHAPE_SPARK = 2
SHAPE_GLITCH = 3

VERTS_PER_PARTICLE = 8
INDICES_PER_PARTICLE = 36

QUALITY_FX_CONFIG: dict[str, dict[str, float | int]] = {
    "low": {
        "max_particles": 120,
        "max_rings": 4,
        "ambient_count": 8,
        "burst_scale": 0.55,
        "curve_sparks": 1,
        "celebrate_rate": 12.0,
    },
    "medium": {
        "max_particles": 260,
        "max_rings": 8,
        "ambient_count": 24,
        "burst_scale": 1.0,
        "curve_sparks": 2,
        "celebrate_rate": 26.0,
    },
    "high": {
        "max_particles": 440,
        "max_rings": 12,
        "ambient_count": 44,
        "burst_scale": 1.5,
        "curve_sparks": 3,
        "celebrate_rate": 42.0,
    },
}


class ParticleSlot:
    """Slot pré-alocado no pool de partículas (zero alocação em runtime)."""

    __slots__ = (
        "active",
        "gpu_dirty",
        "shape",
        "x",
        "y",
        "z",
        "vx",
        "vy",
        "vz",
        "gravity",
        "drag",
        "bounce",
        "rot",
        "vrot",
        "pitch",
        "vpitch",
        "size",
        "end_size",
        "r",
        "g",
        "b",
        "alpha",
        "age",
        "max_age",
        "flicker_hz",
        "allow_abyss",
    )

    def __init__(self) -> None:
        self.active = False
        self.gpu_dirty = False
        self.shape = SHAPE_CUBE
        self.x = 0.0
        self.y = 0.0
        self.z = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self.vz = 0.0
        self.gravity = 14.0
        self.drag = 0.8
        self.bounce = 0.4
        self.rot = 0.0
        self.vrot = 0.0
        self.pitch = 0.0
        self.vpitch = 0.0
        self.size = 0.1
        self.end_size = 0.02
        self.r = 1.0
        self.g = 1.0
        self.b = 1.0
        self.alpha = 1.0
        self.age = 0.0
        self.max_age = 1.0
        self.flicker_hz = 0.0
        self.allow_abyss = False


class ShockwaveSlot:
    """Slot pré-alocado de anel de choque expansivo no chão."""

    __slots__ = (
        "active",
        "x",
        "y",
        "radius",
        "max_radius",
        "r",
        "g",
        "b",
        "alpha",
        "age",
        "max_age",
    )

    def __init__(self) -> None:
        self.active = False
        self.x = 0.0
        self.y = 0.0
        self.radius = 0.2
        self.max_radius = 3.0
        self.r = 1.0
        self.g = 1.0
        self.b = 1.0
        self.alpha = 1.0
        self.age = 0.0
        self.max_age = 0.45


class AmbientSlot:
    """Partícula atmosférica discreta pré-alocada."""

    __slots__ = ("x", "y", "z", "vx", "vy", "vz", "size", "alpha", "phase")

    def __init__(self) -> None:
        self.x = 0.0
        self.y = 0.0
        self.z = 1.0
        self.vx = 0.0
        self.vy = 0.0
        self.vz = 0.0
        self.size = 0.045
        self.alpha = 0.16
        self.phase = 0.0


class CelebrationState:
    """Estado da coluna de luz e emissão festiva no fim da partida."""

    __slots__ = ("active", "is_draw", "x", "y", "r", "g", "b", "age", "emit_acc")

    def __init__(self) -> None:
        self.active = False
        self.is_draw = False
        self.x = 0.0
        self.y = 0.0
        self.r = 1.0
        self.g = 1.0
        self.b = 1.0
        self.age = 0.0
        self.emit_acc = 0.0


class FxSimulation:
    """Simulação pura de partículas, explosões, faíscas, celebração e ambiente."""

    def __init__(
        self,
        quality: str = "medium",
        bounds: tuple[float, float, float, float] = (-20.0, 20.0, -10.0, 10.0),
        seed: int | None = None,
    ) -> None:
        q = str(quality or "medium").lower()
        self.quality = q if q in QUALITY_FX_CONFIG else "medium"
        cfg = QUALITY_FX_CONFIG[self.quality]

        self.max_particles = int(cfg["max_particles"])
        self.max_rings = int(cfg["max_rings"])
        self.ambient_count = int(cfg["ambient_count"])
        self.burst_scale = float(cfg["burst_scale"])
        self.curve_sparks = int(cfg["curve_sparks"])
        self.celebrate_rate = float(cfg["celebrate_rate"])

        self.curve_roll_threshold = 10.0
        self.curve_spark_cooldown = 0.032

        self._rng = random.Random(seed)
        self._bounds = (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3]))

        # Pools pré-alocados uma única vez
        self.particles: list[ParticleSlot] = [ParticleSlot() for _ in range(self.max_particles)]
        self.rings: list[ShockwaveSlot] = [ShockwaveSlot() for _ in range(self.max_rings)]
        self.ambient: list[AmbientSlot] = [AmbientSlot() for _ in range(self.ambient_count)]
        self.celebration = CelebrationState()

        self._p_cursor = 0
        self._r_cursor = 0
        self._sim_time = 0.0
        self._curve_last_emit: dict[int, float] = {}
        self._wreck_last_emit: dict[int, float] = {}
        self._thruster_last_emit: dict[int, float] = {}

        self._init_ambient()

    def set_bounds(self, bounds: tuple[float, float, float, float]) -> None:
        self._bounds = (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3]))

    def _init_ambient(self) -> None:
        min_x, max_x, min_y, max_y = self._bounds
        for slot in self.ambient:
            slot.x = self._rng.uniform(min_x * 0.92, max_x * 0.92)
            slot.y = self._rng.uniform(min_y * 0.92, max_y * 0.92)
            slot.z = self._rng.uniform(0.05, 0.32)
            slot.vx = self._rng.uniform(-0.14, 0.14)
            slot.vy = self._rng.uniform(-0.14, 0.14)
            slot.vz = self._rng.uniform(0.02, 0.08)
            slot.size = self._rng.uniform(0.006, 0.011)
            slot.alpha = self._rng.uniform(0.04, 0.08)
            slot.phase = self._rng.uniform(0.0, math.tau)

    def _alloc_particle(self) -> ParticleSlot:
        """Obtém o próximo slot livre do pool (ou recicla o mais antigo em anel)."""
        n = self.max_particles
        for _ in range(n):
            slot = self.particles[self._p_cursor]
            self._p_cursor = (self._p_cursor + 1) % n
            if not slot.active:
                return slot
        # Pool saturado: sobrescreve o slot do cursor sem alocar
        slot = self.particles[self._p_cursor]
        self._p_cursor = (self._p_cursor + 1) % n
        return slot

    def _alloc_ring(self) -> ShockwaveSlot:
        n = self.max_rings
        for _ in range(n):
            slot = self.rings[self._r_cursor]
            self._r_cursor = (self._r_cursor + 1) % n
            if not slot.active:
                return slot
        slot = self.rings[self._r_cursor]
        self._r_cursor = (self._r_cursor + 1) % n
        return slot

    def _spawn_particle(
        self,
        *,
        shape: int,
        x: float,
        y: float,
        z: float,
        vx: float,
        vy: float,
        vz: float,
        gravity: float,
        drag: float,
        bounce: float,
        size: float,
        end_size: float,
        r: float,
        g: float,
        b: float,
        max_age: float,
        flicker_hz: float = 0.0,
        allow_abyss: bool = False,
        base_alpha: float = 0.82,
    ) -> ParticleSlot:
        slot = self._alloc_particle()
        slot.active = True
        slot.gpu_dirty = True
        slot.shape = shape
        slot.x = x
        slot.y = y
        slot.z = z
        slot.vx = vx
        slot.vy = vy
        slot.vz = vz
        slot.gravity = gravity
        slot.drag = drag
        slot.bounce = bounce
        slot.rot = self._rng.uniform(0.0, math.tau)
        slot.vrot = self._rng.uniform(-9.0, 9.0)
        slot.pitch = self._rng.uniform(0.0, math.tau)
        slot.vpitch = self._rng.uniform(-8.0, 8.0)
        slot.size = size
        slot.end_size = end_size
        slot.r = r
        slot.g = g
        slot.b = b
        slot.alpha = base_alpha
        slot.age = 0.0
        slot.max_age = max(0.05, max_age)
        slot.flicker_hz = flicker_hz
        slot.allow_abyss = allow_abyss
        return slot

    def _spawn_ring(
        self,
        x: float,
        y: float,
        max_radius: float,
        color: tuple[float, float, float],
        max_age: float,
    ) -> ShockwaveSlot:
        slot = self._alloc_ring()
        slot.active = True
        slot.x = x
        slot.y = y
        slot.radius = 0.25
        slot.max_radius = max_radius
        slot.r, slot.g, slot.b = color
        slot.alpha = 0.95
        slot.age = 0.0
        slot.max_age = max(0.08, max_age)
        return slot

    def active_particle_count(self) -> int:
        return sum(1 for p in self.particles if p.active)

    def active_ring_count(self) -> int:
        return sum(1 for r in self.rings if r.active)

    def _wall_normal_at(self, wx: float, wy: float) -> tuple[float, float]:
        """Estima a normal interna da parede mais próxima de `(wx, wy)`."""
        min_x, max_x, min_y, max_y = self._bounds
        dists = (
            (abs(wx - min_x), (1.0, 0.0)),
            (abs(max_x - wx), (-1.0, 0.0)),
            (abs(wy - min_y), (0.0, 1.0)),
            (abs(max_y - wy), (0.0, -1.0)),
        )
        _, normal = min(dists, key=lambda item: item[0])
        return normal

    def explode(
        self,
        pid: int,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
        reason: str | None = None,
    ) -> tuple[float, tuple[float, float, float], float]:
        """Gera partículas e anéis conforme o motivo e retorna `(flash_strength, flash_color, shake)`."""
        wx, wy = float(world_xy[0]), float(world_xy[1])
        r, g, b = float(color[0]), float(color[1]), float(color[2])
        motivo = (reason or "TRAIL").upper()

        if motivo == "DISC":
            # Glitch digital: micro-filamentos holográficos finos em torno da moto (preserva 100% da silhueta)
            count = max(8, int(round(12 * self.burst_scale)))
            for i in range(count):
                ang = (math.tau * i) / float(count) + self._rng.uniform(-0.2, 0.2)
                rad = self._rng.uniform(0.36, 0.72)
                ox = math.cos(ang) * rad
                oy = math.sin(ang) * rad
                oz = self._rng.uniform(0.10, 0.44)
                mix_w = 0.42 if i % 3 == 0 else 0.18
                pr = min(1.0, r * (1.0 - mix_w) + 0.50 * mix_w) * 0.80
                pg = min(1.0, g * (1.0 - mix_w) + 0.96 * mix_w) * 0.80
                pb = min(1.0, b * (1.0 - mix_w) + 1.00 * mix_w) * 0.80
                self._spawn_particle(
                    shape=SHAPE_GLITCH,
                    x=wx + ox,
                    y=wy + oy,
                    z=oz,
                    vx=math.cos(ang) * self._rng.uniform(0.22, 0.75),
                    vy=math.sin(ang) * self._rng.uniform(0.22, 0.75),
                    vz=self._rng.uniform(0.35, 1.25),
                    gravity=-0.18,
                    drag=1.5,
                    bounce=0.0,
                    size=self._rng.uniform(0.018, 0.036),
                    end_size=0.005,
                    r=pr,
                    g=pg,
                    b=pb,
                    max_age=self._rng.uniform(0.45, 0.85),
                    flicker_hz=self._rng.uniform(22.0, 42.0),
                    base_alpha=0.40,
                )
            return (0.0, color, 0.0)

        if motivo == "HEAD":
            # Maior e mais brilhante: colisão frontal em micro-estilhaços 3D e agulhas de plasma
            count = max(24, int(round(68 * self.burst_scale)))
            for i in range(count):
                ang = self._rng.uniform(0.0, math.tau)
                spd = self._rng.uniform(3.2, 12.5)
                vz = self._rng.uniform(2.5, 10.5)
                is_white = (i % 3 != 0)
                mix_w = self._rng.uniform(0.60, 0.94) if is_white else 0.25
                pr = min(1.0, r * (1.0 - mix_w) + mix_w)
                pg = min(1.0, g * (1.0 - mix_w) + mix_w)
                pb = min(1.0, b * (1.0 - mix_w) + mix_w)
                shape = (
                    SHAPE_SPARK if i % 2 == 0 else (SHAPE_CUBE if i % 4 == 1 else SHAPE_TRI)
                )
                sz = self._rng.uniform(0.022, 0.044) if shape == SHAPE_SPARK else self._rng.uniform(0.012, 0.024)
                self._spawn_particle(
                    shape=shape,
                    x=wx + self._rng.uniform(-0.18, 0.18),
                    y=wy + self._rng.uniform(-0.18, 0.18),
                    z=self._rng.uniform(0.15, 0.45),
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd,
                    vz=vz,
                    gravity=14.5,
                    drag=0.55,
                    bounce=0.45,
                    size=sz,
                    end_size=0.005,
                    r=pr,
                    g=pg,
                    b=pb,
                    max_age=self._rng.uniform(0.55, 1.15),
                )
            return (1.5, (1.0, 0.97, 0.92), 1.0)

        if motivo == "WALL":
            # Saída de borda sem parede: micro-voxels 3D facetados + agulhas de plasma lançadas ao vazio
            wnx, wny = self._wall_normal_at(wx, wy)
            out_x, out_y = -wnx, -wny
            wtx, wty = -wny, wnx
            count = max(28, int(round(62 * self.burst_scale)))
            for i in range(count):
                tang_spd = self._rng.uniform(-4.6, 4.6)
                out_spd = self._rng.uniform(5.8, 15.2)
                vx = wtx * tang_spd + out_x * out_spd
                vy = wty * tang_spd + out_y * out_spd
                vz = self._rng.uniform(-1.8, 4.4)
                if i % 7 == 0:
                    shape = SHAPE_CUBE
                    mix_w = 0.08
                    sz = self._rng.uniform(0.009, 0.018)
                elif i % 5 == 0:
                    shape = SHAPE_TRI
                    mix_w = 0.18
                    sz = self._rng.uniform(0.009, 0.018)
                elif i % 6 == 0:
                    shape = SHAPE_GLITCH
                    mix_w = 0.28
                    sz = self._rng.uniform(0.014, 0.026)
                else:
                    shape = SHAPE_SPARK
                    mix_w = 0.36 if i % 2 == 0 else 0.14
                    sz = self._rng.uniform(0.020, 0.044)
                # Estritamente na paleta da moto (núcleo quente -> cor saturada, sem confete aleatório)
                pr = min(1.0, r * (1.0 - mix_w) + 1.00 * mix_w) * 0.88
                pg = min(1.0, g * (1.0 - mix_w) + 0.94 * mix_w) * 0.88
                pb = min(1.0, b * (1.0 - mix_w) + 0.84 * mix_w) * 0.88
                spawn_off = self._rng.uniform(0.18, 0.58)
                self._spawn_particle(
                    shape=shape,
                    x=wx + out_x * spawn_off + wtx * self._rng.uniform(-0.24, 0.24),
                    y=wy + out_y * spawn_off + wty * self._rng.uniform(-0.24, 0.24),
                    z=self._rng.uniform(0.06, 0.42),
                    vx=vx,
                    vy=vy,
                    vz=vz,
                    gravity=3.6,
                    drag=0.36,
                    bounce=0.0,
                    size=sz,
                    end_size=0.003,
                    r=pr,
                    g=pg,
                    b=pb,
                    max_age=self._rng.uniform(0.45, 1.05),
                    flicker_hz=self._rng.uniform(18.0, 34.0) if shape == SHAPE_GLITCH else 0.0,
                    allow_abyss=True,
                    base_alpha=0.68,
                )
            return (0.80, color, 0.55)

        if motivo == "BULLET":
            self._spawn_ring(wx, wy, 3.2, color, 0.38)
            count = max(20, int(round(48 * self.burst_scale)))
            for i in range(count):
                ang = self._rng.uniform(0.0, math.tau)
                spd = self._rng.uniform(3.4, 11.2)
                vz = self._rng.uniform(1.8, 8.4)
                shape = SHAPE_SPARK if i % 3 != 0 else SHAPE_CUBE
                mix_w = 0.72 if i % 3 == 0 else 0.38
                pr = min(1.0, r * (1.0 - mix_w) + 1.00 * mix_w)
                pg = min(1.0, g * (1.0 - mix_w) + 0.52 * mix_w)
                pb = min(1.0, b * (1.0 - mix_w) + 0.18 * mix_w)
                sz = self._rng.uniform(0.022, 0.044) if shape == SHAPE_SPARK else self._rng.uniform(0.012, 0.024)
                self._spawn_particle(
                    shape=shape,
                    x=wx + self._rng.uniform(-0.14, 0.14),
                    y=wy + self._rng.uniform(-0.14, 0.14),
                    z=self._rng.uniform(0.12, 0.38),
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd,
                    vz=vz,
                    gravity=12.0,
                    drag=0.45,
                    bounce=0.35,
                    size=sz,
                    end_size=0.004,
                    r=pr,
                    g=pg,
                    b=pb,
                    max_age=self._rng.uniform(0.40, 0.88),
                    base_alpha=0.90,
                )
            return (1.35, (1.0, 0.55, 0.25), 0.90)

        # TRAIL (padrão): chuva energética de micro-estilhaços 3D + agulhas de plasma
        count = max(18, int(round(44 * self.burst_scale)))
        for i in range(count):
            ang = self._rng.uniform(0.0, math.tau)
            spd = self._rng.uniform(2.2, 8.8)
            vz = self._rng.uniform(2.2, 7.6)
            shape = SHAPE_CUBE if i % 4 == 0 else (SHAPE_TRI if i % 4 == 1 else SHAPE_SPARK)
            mix_w = 0.28 if i % 4 == 0 else 0.12
            pr = min(1.0, r * (1.0 - mix_w) + mix_w) * 0.88
            pg = min(1.0, g * (1.0 - mix_w) + mix_w) * 0.88
            pb = min(1.0, b * (1.0 - mix_w) + mix_w) * 0.88
            sz = self._rng.uniform(0.018, 0.038) if shape == SHAPE_SPARK else self._rng.uniform(0.010, 0.020)
            self._spawn_particle(
                shape=shape,
                x=wx + math.cos(ang) * self._rng.uniform(0.15, 0.45),
                y=wy + math.sin(ang) * self._rng.uniform(0.15, 0.45),
                z=self._rng.uniform(0.10, 0.36),
                vx=math.cos(ang) * spd,
                vy=math.sin(ang) * spd,
                vz=vz,
                gravity=13.0,
                drag=0.55,
                bounce=0.42,
                size=sz,
                end_size=0.004,
                r=pr,
                g=pg,
                b=pb,
                max_age=self._rng.uniform(0.50, 0.95),
                base_alpha=0.68,
            )
        return (1.0, color, 0.65)

    def emit_curve_sparks(
        self,
        pid: int,
        world_xy: tuple[float, float],
        heading_deg: float,
        roll_deg: float,
        color: tuple[float, float, float],
    ) -> int:
        """Emite faíscas atrás da moto quando a inclinação passa de `curve_roll_threshold`."""
        if abs(float(roll_deg)) < self.curve_roll_threshold:
            return 0
        last_t = self._curve_last_emit.get(pid, -999.0)
        if (self._sim_time - last_t) < self.curve_spark_cooldown:
            return 0
        self._curve_last_emit[pid] = self._sim_time

        rad = math.radians(heading_deg)
        fwd_x = -math.sin(rad)
        fwd_y = math.cos(rad)
        right_x = fwd_y
        right_y = -fwd_x

        tail_dist = 0.21 * CELL_SIZE
        wx = float(world_xy[0]) - fwd_x * tail_dist
        wy = float(world_xy[1]) - fwd_y * tail_dist
        side_sign = 1.0 if roll_deg >= 0.0 else -1.0

        r, g, b = float(color[0]), float(color[1]), float(color[2])
        emitted = 0
        for i in range(self.curve_sparks):
            back_spd = self._rng.uniform(2.2, 4.6)
            lat_spd = -side_sign * self._rng.uniform(1.1, 2.7) + self._rng.uniform(-0.35, 0.35)
            hot = (i % 2 == 0)
            self._spawn_particle(
                shape=SHAPE_SPARK,
                x=wx + right_x * (-side_sign * 0.08),
                y=wy + right_y * (-side_sign * 0.08),
                z=0.022,
                vx=-fwd_x * back_spd + right_x * lat_spd,
                vy=-fwd_y * back_spd + right_y * lat_spd,
                vz=self._rng.uniform(0.75, 2.1),
                gravity=11.5,
                drag=0.85,
                bounce=0.35,
                size=self._rng.uniform(0.015, 0.028),
                end_size=0.003,
                r=1.0 if hot else min(1.0, r * 0.55 + 0.45),
                g=0.90 if hot else min(1.0, g * 0.55 + 0.45),
                b=0.58 if hot else min(1.0, b * 0.55 + 0.45),
                max_age=self._rng.uniform(0.15, 0.26),
                base_alpha=0.86,
            )
            emitted += 1
        return emitted

    def emit_thruster_pulse(
        self,
        pid: int,
        world_xy: tuple[float, float],
        heading_deg: float,
        speed: float,
        color: tuple[float, float, float],
    ) -> int:
        """Emite fluxo contínuo de micro-faíscas de plasma do propulsor traseiro."""
        if self.quality == "low" or float(speed) < 3.5:
            return 0
        cooldown = 0.025 if self.quality == "high" else 0.036
        last_t = self._thruster_last_emit.get(pid, -999.0)
        if (self._sim_time - last_t) < cooldown:
            return 0
        self._thruster_last_emit[pid] = self._sim_time

        rad = math.radians(heading_deg)
        fwd_x = -math.sin(rad)
        fwd_y = math.cos(rad)
        right_x = fwd_y
        right_y = -fwd_x

        nozzle_dist = 0.42 * CELL_SIZE
        wx = float(world_xy[0]) - fwd_x * nozzle_dist
        wy = float(world_xy[1]) - fwd_y * nozzle_dist
        r, g, b = float(color[0]), float(color[1]), float(color[2])
        back_spd = self._rng.uniform(2.8, 5.2)
        lat_jit = self._rng.uniform(-0.18, 0.18)
        self._spawn_particle(
            shape=SHAPE_SPARK,
            x=wx + right_x * self._rng.uniform(-0.010, 0.010),
            y=wy + right_y * self._rng.uniform(-0.010, 0.010),
            z=0.165 + self._rng.uniform(-0.010, 0.010),
            vx=-fwd_x * back_spd + right_x * lat_jit,
            vy=-fwd_y * back_spd + right_y * lat_jit,
            vz=self._rng.uniform(-0.14, 0.22),
            gravity=0.3,
            drag=2.0,
            bounce=0.0,
            size=self._rng.uniform(0.011, 0.019),
            end_size=0.002,
            r=min(1.0, r * 0.45 + 0.55),
            g=min(1.0, g * 0.45 + 0.55),
            b=min(1.0, b * 0.45 + 0.55),
            max_age=self._rng.uniform(0.10, 0.17),
            base_alpha=0.80,
        )
        return 1

    def emit_wreck_sparks(
        self,
        pid: int,
        world_xy: tuple[float, float],
        color: tuple[float, float, float] = (1.0, 0.52, 0.12),
    ) -> int:
        """Emite arcos elétricos residuais visíveis em carcaças abatidas."""
        last_t = self._wreck_last_emit.get(pid, -999.0)
        if (self._sim_time - last_t) < 0.085:
            return 0
        self._wreck_last_emit[pid] = self._sim_time
        wx, wy = float(world_xy[0]), float(world_xy[1])
        count = 2 if self.quality == "low" else 5
        for i in range(count):
            ang = self._rng.uniform(0.0, math.tau)
            spd = self._rng.uniform(0.8, 2.6)
            is_arc = (i % 3 == 0)
            self._spawn_particle(
                shape=SHAPE_SPARK,
                x=wx + self._rng.uniform(-0.16, 0.16),
                y=wy + self._rng.uniform(-0.16, 0.16),
                z=self._rng.uniform(0.10, 0.24),
                vx=math.cos(ang) * spd,
                vy=math.sin(ang) * spd,
                vz=self._rng.uniform(1.1, 3.0),
                gravity=9.5,
                drag=0.75,
                bounce=0.25,
                size=self._rng.uniform(0.022, 0.038),
                end_size=0.004,
                r=0.65 if is_arc else 1.00,
                g=0.92 if is_arc else self._rng.uniform(0.54, 0.80),
                b=1.00 if is_arc else 0.16,
                max_age=self._rng.uniform(0.28, 0.46),
                flicker_hz=28.0,
                base_alpha=0.92,
            )
        return count

    def emit_bullet_hit(
        self,
        world_xy: tuple[float, float],
        color: tuple[float, float, float] = (1.0, 0.35, 0.15),
    ) -> int:
        """Emite centelhas e pequeno anel de impacto quando uma bala atinge algo."""
        wx, wy = float(world_xy[0]), float(world_xy[1])
        r, g, b = float(color[0]), float(color[1]), float(color[2])
        self._spawn_ring(wx, wy, 1.5, color, 0.22)
        count = max(8, int(round(16 * self.burst_scale)))
        for i in range(count):
            ang = self._rng.uniform(0.0, math.tau)
            spd = self._rng.uniform(2.2, 6.5)
            shape = SHAPE_SPARK if i % 2 == 0 else SHAPE_TRI
            self._spawn_particle(
                shape=shape,
                x=wx + self._rng.uniform(-0.08, 0.08),
                y=wy + self._rng.uniform(-0.08, 0.08),
                z=self._rng.uniform(0.18, 0.36),
                vx=math.cos(ang) * spd,
                vy=math.sin(ang) * spd,
                vz=self._rng.uniform(1.2, 4.5),
                gravity=10.0,
                drag=0.70,
                bounce=0.30,
                size=self._rng.uniform(0.018, 0.032),
                end_size=0.004,
                r=min(1.0, r * 0.65 + 0.35),
                g=min(1.0, g * 0.65 + 0.35),
                b=min(1.0, b * 0.65 + 0.35),
                max_age=self._rng.uniform(0.18, 0.38),
                base_alpha=0.90,
            )
        return count

    def emit_powerup_pickup(
        self,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
    ) -> int:
        """Emite anel ascendente e partículas ao coletar um totem de super poder."""
        wx, wy = float(world_xy[0]), float(world_xy[1])
        r, g, b = float(color[0]), float(color[1]), float(color[2])
        self._spawn_ring(wx, wy, 2.2, color, 0.30)
        count = max(10, int(round(20 * self.burst_scale)))
        for i in range(count):
            ang = (math.tau * i) / float(count)
            rad = self._rng.uniform(0.12, 0.38)
            self._spawn_particle(
                shape=SHAPE_GLITCH if i % 3 == 0 else SHAPE_SPARK,
                x=wx + math.cos(ang) * rad,
                y=wy + math.sin(ang) * rad,
                z=self._rng.uniform(0.12, 0.42),
                vx=math.cos(ang) * self._rng.uniform(0.6, 2.2),
                vy=math.sin(ang) * self._rng.uniform(0.6, 2.2),
                vz=self._rng.uniform(2.5, 5.8),
                gravity=-1.2,
                drag=0.55,
                bounce=0.0,
                size=self._rng.uniform(0.022, 0.042),
                end_size=0.005,
                r=min(1.0, r * 0.75 + 0.25),
                g=min(1.0, g * 0.75 + 0.25),
                b=min(1.0, b * 0.75 + 0.25),
                max_age=self._rng.uniform(0.32, 0.60),
                flicker_hz=18.0,
                base_alpha=0.92,
            )
        return count

    def celebrate(
        self,
        pid: int | None,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
    ) -> float:
        """Ativa coluna de luz e chuva de celebração no vencedor (ou empate)."""
        wx, wy = float(world_xy[0]), float(world_xy[1])
        r, g, b = float(color[0]), float(color[1]), float(color[2])
        c = self.celebration
        c.active = True
        c.is_draw = pid is None
        c.x = wx
        c.y = wy
        c.r = r
        c.g = g
        c.b = b
        c.age = 0.0
        c.emit_acc = 0.0

        burst = max(10, int(round((14 if c.is_draw else 30) * self.burst_scale)))
        for i in range(burst):
            ang = self._rng.uniform(0.0, math.tau)
            rad = self._rng.uniform(0.05, 0.65)
            mix_w = 0.55 if i % 2 == 0 else 0.15
            self._spawn_particle(
                shape=SHAPE_TRI if i % 2 == 0 else SHAPE_SPARK,
                x=wx + math.cos(ang) * rad,
                y=wy + math.sin(ang) * rad,
                z=self._rng.uniform(0.05, 0.4),
                vx=math.cos(ang) * self._rng.uniform(0.4, 2.2),
                vy=math.sin(ang) * self._rng.uniform(0.4, 2.2),
                vz=self._rng.uniform(2.5, 6.2),
                gravity=1.2 if c.is_draw else -0.8,
                drag=0.5,
                bounce=0.0,
                size=self._rng.uniform(0.055, 0.11),
                end_size=0.015,
                r=min(1.0, r * (1.0 - mix_w) + mix_w),
                g=min(1.0, g * (1.0 - mix_w) + mix_w),
                b=min(1.0, b * (1.0 - mix_w) + mix_w),
                max_age=self._rng.uniform(0.9, 1.9),
            )
        return 0.6 if c.is_draw else 1.2

    def reset(self) -> None:
        """Desativa todos os efeitos temporários mantendo o pool pré-alocado."""
        for slot in self.particles:
            if slot.active:
                slot.active = False
                slot.gpu_dirty = True
        for ring in self.rings:
            ring.active = False
        self.celebration.active = False
        self._curve_last_emit.clear()
        self._wreck_last_emit.clear()
        self._thruster_last_emit.clear()
        self._sim_time = 0.0
        self._init_ambient()

    def update(self, dt: float) -> None:
        """Avança partículas, anéis, celebração e deriva de ambiente em `dt` segundos."""
        dt = max(0.0, min(float(dt), 0.1))
        if dt <= 0.0:
            return
        self._sim_time += dt

        # 1) Partículas principais
        for slot in self.particles:
            if not slot.active:
                continue
            slot.age += dt
            if slot.age >= slot.max_age:
                slot.active = False
                slot.gpu_dirty = True
                continue

            slot.gpu_dirty = True
            damp = max(0.0, 1.0 - slot.drag * dt)
            slot.vx *= damp
            slot.vy *= damp
            slot.vz = (slot.vz - slot.gravity * dt) * damp

            slot.x += slot.vx * dt
            slot.y += slot.vy * dt
            slot.z += slot.vz * dt

            min_x, max_x, min_y, max_y = self._bounds
            inside_arena = (min_x <= slot.x <= max_x) and (min_y <= slot.y <= max_y)
            if slot.z < 0.03 and slot.vz < 0.0 and (inside_arena or not slot.allow_abyss):
                slot.z = 0.03
                if slot.bounce > 0.0:
                    slot.vz = -slot.vz * slot.bounce
                    slot.vx *= 0.78
                    slot.vy *= 0.78
                else:
                    slot.vz = 0.0

            slot.rot += slot.vrot * dt
            slot.pitch += slot.vpitch * dt

            t = slot.age / slot.max_age
            base_alpha = max(0.0, (1.0 - t * t) * 0.68)
            if slot.flicker_hz > 0.0:
                gate = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(slot.age * slot.flicker_hz * math.tau))
                slot.alpha = base_alpha * gate
            else:
                slot.alpha = base_alpha

        # 2) Anéis de choque
        for ring in self.rings:
            if not ring.active:
                continue
            ring.age += dt
            if ring.age >= ring.max_age:
                ring.active = False
                continue
            t = ring.age / ring.max_age
            ease = 1.0 - (1.0 - t) * (1.0 - t)
            ring.radius = 0.25 + (ring.max_radius - 0.25) * ease
            ring.alpha = max(0.0, (1.0 - t) ** 1.35)

        # 3) Celebração contínua (primeiros 4.5s de partículas ascendentes)
        cel = self.celebration
        if cel.active:
            cel.age += dt
            if not cel.is_draw and cel.age < 4.5:
                cel.emit_acc += dt * self.celebrate_rate
                while cel.emit_acc >= 1.0:
                    cel.emit_acc -= 1.0
                    ang = self._rng.uniform(0.0, math.tau)
                    rad = self._rng.uniform(0.08, 0.58)
                    mix_w = 0.65 if self._rng.random() < 0.35 else 0.15
                    self._spawn_particle(
                        shape=SHAPE_SPARK if self._rng.random() < 0.6 else SHAPE_TRI,
                        x=cel.x + math.cos(ang) * rad,
                        y=cel.y + math.sin(ang) * rad,
                        z=0.1,
                        vx=-math.sin(ang) * 0.6,
                        vy=math.cos(ang) * 0.6,
                        vz=self._rng.uniform(2.8, 5.4),
                        gravity=-0.6,
                        drag=0.3,
                        bounce=0.0,
                        size=self._rng.uniform(0.045, 0.085),
                        end_size=0.012,
                        r=min(1.0, cel.r * (1.0 - mix_w) + mix_w),
                        g=min(1.0, cel.g * (1.0 - mix_w) + mix_w),
                        b=min(1.0, cel.b * (1.0 - mix_w) + mix_w),
                        max_age=self._rng.uniform(0.8, 1.5),
                    )

        # 4) Ambiente discreto
        min_x, max_x, min_y, max_y = self._bounds
        for amb in self.ambient:
            amb.x += amb.vx * dt
            amb.y += amb.vy * dt
            amb.z += amb.vz * dt
            amb.phase += dt * 1.4
            if amb.x < min_x:
                amb.x = max_x
            elif amb.x > max_x:
                amb.x = min_x
            if amb.y < min_y:
                amb.y = max_y
            elif amb.y > max_y:
                amb.y = min_y
            if amb.z > 0.38:
                amb.z = 0.05
                amb.x = self._rng.uniform(min_x * 0.92, max_x * 0.92)
                amb.y = self._rng.uniform(min_y * 0.92, max_y * 0.92)


# Coordenadas locais dos 8 cantos de cubo unitário
_CUBE_CORNERS = (
    (-1.0, -1.0, -1.0),
    (1.0, -1.0, -1.0),
    (1.0, 1.0, -1.0),
    (-1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0),
    (1.0, -1.0, 1.0),
    (1.0, 1.0, 1.0),
    (-1.0, 1.0, 1.0),
)

# Tetraedro/estilhaço afiado mapeado nos mesmos 8 vértices (3==2, 4..7==ápice)
_TRI_CORNERS = (
    (-1.0, -0.8, -0.4),
    (1.0, -0.8, -0.4),
    (0.0, 1.1, -0.4),
    (0.0, 1.1, -0.4),
    (0.0, 0.0, 1.85),
    (0.0, 0.0, 1.85),
    (0.0, 0.0, 1.85),
    (0.0, 0.0, 1.85),
)

_CUBE_TRIS = (
    (0, 3, 2), (0, 2, 1),
    (4, 5, 6), (4, 6, 7),
    (0, 1, 5), (0, 5, 4),
    (2, 3, 7), (2, 7, 6),
    (3, 0, 4), (3, 4, 7),
    (1, 2, 6), (1, 6, 5),
)


class FxManager:
    """Gerenciador Panda3D de explosões, faíscas, anéis de choque, celebração e ambiente."""

    def __init__(self, base, scene, quality: str = "medium", on_shake=None) -> None:
        self.base = base
        self.scene = scene
        q = str(quality or "medium").lower()
        self.quality = q if q in QUALITY_FX_CONFIG else "medium"
        self.on_shake = on_shake

        bounds = self._extract_bounds(scene)
        self.sim = FxSimulation(quality=self.quality, bounds=bounds)

        self._root = None
        self._p_vdata = None
        self._amb_vdata = None
        self._ring_nps: list = []
        self._beam_np = None
        self._destroyed = False

        if base is not None and getattr(base, "render", None) is not None:
            self._init_panda(base)

    @staticmethod
    def _extract_bounds(scene) -> tuple[float, float, float, float]:
        if scene is not None and hasattr(scene, "bounds"):
            try:
                b = scene.bounds()
                return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            except Exception as exc:
                log.debug("Falha ao ler bounds da cena; usando padrao: %s", exc)
        return (-20.0, 20.0, -10.0, 10.0)

    def _init_panda(self, base) -> None:
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            OmniBoundingVolume,
        )

        self._root = base.render.attachNewNode("fx_root")
        self._root.setLightOff()
        self._root.setTwoSided(True)
        self._root.setDepthWrite(False)
        self._root.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.MAdd,
                ColorBlendAttrib.OIncomingAlpha,
                ColorBlendAttrib.OOne,
            )
        )
        self._root.setBin("transparent", 15)

        # 1) Geom único pré-alocado para todas as partículas do pool
        p_count = self.sim.max_particles
        self._p_vdata = GeomVertexData("fx_particles_vd", GeomVertexFormat.getV3c4(), Geom.UHDynamic)
        self._p_vdata.setNumRows(p_count * VERTS_PER_PARTICLE)
        p_tris = GeomTriangles(Geom.UHStatic)
        p_tris.setIndexType(Geom.NTUint32)
        for s_idx in range(p_count):
            off = s_idx * VERTS_PER_PARTICLE
            for a, b, c in _CUBE_TRIS:
                p_tris.addVertices(off + a, off + b, off + c)

        p_geom = Geom(self._p_vdata)
        p_geom.addPrimitive(p_tris)
        p_node = GeomNode("fx_particles_node")
        p_node.addGeom(p_geom)
        p_node.setBounds(OmniBoundingVolume())
        p_node.setFinal(True)
        self._root.attachNewNode(p_node)
        self._zero_all_particle_verts()

        # 2) Geom único pré-alocado para partículas ambiente (tetraedros mínimos)
        if self.sim.ambient_count > 0:
            self._amb_vdata = GeomVertexData(
                "fx_ambient_vd", GeomVertexFormat.getV3c4(), Geom.UHDynamic
            )
            self._amb_vdata.setNumRows(self.sim.ambient_count * 4)
            amb_tris = GeomTriangles(Geom.UHStatic)
            for s_idx in range(self.sim.ambient_count):
                o = s_idx * 4
                amb_tris.addVertices(o + 0, o + 1, o + 2)
                amb_tris.addVertices(o + 0, o + 1, o + 3)
                amb_tris.addVertices(o + 1, o + 2, o + 3)
                amb_tris.addVertices(o + 2, o + 0, o + 3)
            amb_geom = Geom(self._amb_vdata)
            amb_geom.addPrimitive(amb_tris)
            amb_node = GeomNode("fx_ambient_node")
            amb_node.addGeom(amb_geom)
            amb_node.setBounds(OmniBoundingVolume())
            amb_node.setFinal(True)
            self._root.attachNewNode(amb_node)
            self._sync_ambient_gpu()

        # 3) Pool de anéis de choque pré-criados compartilhando o mesmo GeomNode (ocultos do reflexo planar)
        from panda3d.core import BitMask32

        refl_mask = getattr(self.scene, "refl_mask", BitMask32.bit(REFL_CAM_BIT))
        rings_root = self._root.attachNewNode("fx_rings_root")
        rings_root.hide(refl_mask)
        rings_root.setTexture(build_ascii_fx_ring_texture(64))
        ring_gnode = self._build_ring_geom_node()
        for i in range(self.sim.max_rings):
            r_np = rings_root.attachNewNode(ring_gnode)
            r_np.setName(f"fx_ring_{i}")
            r_np.hide()
            self._ring_nps.append(r_np)

        # 4) Coluna de luz de celebração pré-criada
        beam_gnode = self._build_beam_geom_node()
        self._beam_np = self._root.attachNewNode(beam_gnode)
        self._beam_np.setName("fx_victory_beam")
        self._beam_np.setTexture(build_ascii_fx_beam_texture(64))
        self._beam_np.hide()

    def _build_ring_geom_node(self):
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        segs = 32
        vdata = GeomVertexData("fx_ring_vd", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
        vdata.setNumRows(segs * 3)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")
        tw = GeomVertexWriter(vdata, "texcoord")
        tris = GeomTriangles(Geom.UHStatic)

        r_in, r_mid, r_out = 0.68, 0.88, 1.0
        for i in range(segs):
            ang = (i / segs) * math.tau
            u = (i / segs) * 24.0
            ca, sa = math.cos(ang), math.sin(ang)
            vw.addData3(ca * r_in, sa * r_in, 0.0)
            cw.addData4(1.0, 1.0, 1.0, 0.0)
            tw.addData2(u, 0.0)
            vw.addData3(ca * r_mid, sa * r_mid, 0.0)
            cw.addData4(1.0, 1.0, 1.0, 1.0)
            tw.addData2(u, 0.5)
            vw.addData3(ca * r_out, sa * r_out, 0.0)
            cw.addData4(1.0, 1.0, 1.0, 0.0)
            tw.addData2(u, 1.0)

        for i in range(segs):
            n = (i + 1) % segs
            i0, i1, i2 = i * 3, i * 3 + 1, i * 3 + 2
            n0, n1, n2 = n * 3, n * 3 + 1, n * 3 + 2
            tris.addVertices(i0, n0, n1)
            tris.addVertices(i0, n1, i1)
            tris.addVertices(i1, n1, n2)
            tris.addVertices(i1, n2, i2)

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("fx_ring_shared")
        gnode.addGeom(geom)
        return gnode

    def _build_beam_geom_node(self):
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        segs = 24
        # 2 cilindros concêntricos (externo + núcleo interno) com 3 anéis de altura cada
        vdata = GeomVertexData("fx_beam_vd", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
        vdata.setNumRows(segs * 6)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")
        tw = GeomVertexWriter(vdata, "texcoord")
        tris = GeomTriangles(Geom.UHStatic)

        layers = [
            # (radius, [ (z, brightness, alpha, v), ... ])
            (0.70, ((0.02, 0.9, 0.72, 0.0), (1.8, 0.85, 0.40, 2.5), (9.5, 0.4, 0.0, 10.0))),
            (0.26, ((0.02, 1.0, 0.95, 0.0), (2.2, 1.0, 0.55, 2.5), (10.5, 0.6, 0.0, 10.0))),
        ]

        base_row = 0
        for radius, rings_z in layers:
            for i in range(segs):
                ang = (i / segs) * math.tau
                u = (i / segs) * 16.0
                cx, cy = math.cos(ang) * radius, math.sin(ang) * radius
                for z, bright, alpha, tv in rings_z:
                    vw.addData3(cx, cy, z)
                    cw.addData4(bright, bright, bright, alpha)
                    tw.addData2(u, tv)
            for i in range(segs):
                n = (i + 1) % segs
                a = base_row + i * 3
                b = base_row + n * 3
                tris.addVertices(a + 0, b + 0, b + 1)
                tris.addVertices(a + 0, b + 1, a + 1)
                tris.addVertices(a + 1, b + 1, b + 2)
                tris.addVertices(a + 1, b + 2, a + 2)
            base_row += segs * 3

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("fx_beam_shared")
        gnode.addGeom(geom)
        return gnode

    def _zero_all_particle_verts(self) -> None:
        from panda3d.core import GeomVertexWriter

        if self._p_vdata is None:
            return
        vw = GeomVertexWriter(self._p_vdata, "vertex")
        cw = GeomVertexWriter(self._p_vdata, "color")
        for _ in range(self.sim.max_particles * VERTS_PER_PARTICLE):
            vw.setData3(0.0, 0.0, -50.0)
            cw.setData4(0.0, 0.0, 0.0, 0.0)

    def _write_slot_verts(self, vw, cw, idx: int, slot: ParticleSlot) -> None:
        base_row = idx * VERTS_PER_PARTICLE
        vw.setRow(base_row)
        cw.setRow(base_row)

        if not slot.active:
            for _ in range(VERTS_PER_PARTICLE):
                vw.setData3(0.0, 0.0, -50.0)
                cw.setData4(0.0, 0.0, 0.0, 0.0)
            slot.gpu_dirty = False
            return

        t = slot.age / slot.max_age
        scale = slot.size + (slot.end_size - slot.size) * t

        if slot.shape == SHAPE_SPARK:
            # Alinha o eixo Z local com o vetor velocidade para alongar a faísca
            vmag = math.sqrt(slot.vx * slot.vx + slot.vy * slot.vy + slot.vz * slot.vz)
            if vmag > 1e-4:
                uz_x, uz_y, uz_z = slot.vx / vmag, slot.vy / vmag, slot.vz / vmag
            else:
                uz_x, uz_y, uz_z = 0.0, 0.0, 1.0
            # Vetor perpendicular auxiliar
            if abs(uz_z) < 0.9:
                ax, ay, az = 0.0, 0.0, 1.0
            else:
                ax, ay, az = 1.0, 0.0, 0.0
            ux_x = ay * uz_z - az * uz_y
            ux_y = az * uz_x - ax * uz_z
            ux_z = ax * uz_y - ay * uz_x
            umag = math.sqrt(ux_x * ux_x + ux_y * ux_y + ux_z * ux_z) or 1.0
            ux_x, ux_y, ux_z = ux_x / umag, ux_y / umag, ux_z / umag
            uy_x = uz_y * ux_z - uz_z * ux_y
            uy_y = uz_z * ux_x - uz_x * ux_z
            uy_z = uz_x * ux_y - uz_y * ux_x

            # Agulha de plasma afilada (ponta fina à frente, cauda pontiaguda atrás — zero barra grossa)
            sz = scale * 1.95
            r, g, b, a = slot.r, slot.g, slot.b, slot.alpha
            for lx, ly, lz in _CUBE_CORNERS:
                taper = 0.068 if lz > 0.0 else 0.016
                sxy = scale * taper
                lum = 1.05 if lz > 0.0 else 0.52
                wx = slot.x + ux_x * lx * sxy + uy_x * ly * sxy + uz_x * lz * sz
                wy = slot.y + ux_y * lx * sxy + uy_y * ly * sxy + uz_y * lz * sz
                wz = slot.z + ux_z * lx * sxy + uy_z * ly * sxy + uz_z * lz * sz
                vw.setData3(wx, wy, wz)
                cw.setData4(min(1.0, r * lum), min(1.0, g * lum), min(1.0, b * lum), a * (1.0 if lz > 0.0 else 0.55))
            return

        if slot.shape == SHAPE_GLITCH:
            # Filamento horizontal fino de scanline holográfico
            sx = scale * 1.35
            sy = scale * 0.14
            sz = scale * 0.08
            cr, sr = math.cos(slot.rot * 0.25), math.sin(slot.rot * 0.25)
            r, g, b, a = slot.r, slot.g, slot.b, slot.alpha
            for lx, ly, lz in _CUBE_CORNERS:
                rx = lx * sx
                ry = ly * sy
                wx = slot.x + rx * cr - ry * sr
                wy = slot.y + rx * sr + ry * cr
                wz = slot.z + lz * sz
                vw.setData3(wx, wy, wz)
                cw.setData4(r, g, b, a)
            return

        corners = _TRI_CORNERS if slot.shape == SHAPE_TRI else _CUBE_CORNERS
        cr, sr = math.cos(slot.rot), math.sin(slot.rot)
        cp, sp = math.cos(slot.pitch), math.sin(slot.pitch)
        r, g, b, a = slot.r, slot.g, slot.b, slot.alpha
        for lx, ly, lz in corners:
            x0 = lx * scale
            y0 = ly * scale
            z0 = lz * scale
            # Rotação em pitch (X) seguida de yaw (Z)
            y1 = y0 * cp - z0 * sp
            z1 = y0 * sp + z0 * cp
            x2 = x0 * cr - y1 * sr
            y2 = x0 * sr + y1 * cr
            # Sombreamento direcional por faceta 3D para que micro-voxels tenham volume real
            shade = 0.72 + 0.36 * max(-0.5, min(1.0, (z1 / max(1e-5, scale)) * 0.7 + (x2 / max(1e-5, scale)) * 0.3))
            vw.setData3(slot.x + x2, slot.y + y2, slot.z + z1)
            cw.setData4(min(1.0, r * shade), min(1.0, g * shade), min(1.0, b * shade), a)

    def _sync_particles_gpu(self) -> None:
        if self._p_vdata is None:
            return
        if not any(slot.active or slot.gpu_dirty for slot in self.sim.particles):
            return
        from panda3d.core import GeomVertexWriter

        vw = GeomVertexWriter(self._p_vdata, "vertex")
        cw = GeomVertexWriter(self._p_vdata, "color")
        for idx, slot in enumerate(self.sim.particles):
            if slot.active or slot.gpu_dirty:
                self._write_slot_verts(vw, cw, idx, slot)

    def _sync_ambient_gpu(self) -> None:
        from panda3d.core import GeomVertexWriter

        if self._amb_vdata is None or self.sim.ambient_count == 0:
            return
        vw = GeomVertexWriter(self._amb_vdata, "vertex")
        cw = GeomVertexWriter(self._amb_vdata, "color")
        for amb in self.sim.ambient:
            s = amb.size
            pulse = 0.72 + 0.28 * math.sin(amb.phase)
            a = amb.alpha * pulse
            x, y, z = amb.x, amb.y, amb.z
            vw.setData3(x, y + s, z)
            cw.setData4(0.35, 0.75, 1.0, a)
            vw.setData3(x - s, y - s * 0.6, z)
            cw.setData4(0.35, 0.75, 1.0, a)
            vw.setData3(x + s, y - s * 0.6, z)
            cw.setData4(0.35, 0.75, 1.0, a)
            vw.setData3(x, y, z + s * 1.4)
            cw.setData4(0.65, 0.90, 1.0, a)

    def _sync_rings_and_beam_gpu(self) -> None:
        for slot, r_np in zip(self.sim.rings, self._ring_nps):
            if slot.active:
                r_np.show()
                r_np.setPos(slot.x, slot.y, 0.04)
                r_np.setScale(slot.radius, slot.radius, 1.0)
                r_np.setColorScale(slot.r, slot.g, slot.b, slot.alpha)
            elif not r_np.isHidden():
                r_np.hide()

        if self._beam_np is not None:
            cel = self.sim.celebration
            if cel.active:
                self._beam_np.show()
                self._beam_np.setPos(cel.x, cel.y, 0.0)
                pulse = 1.0 + 0.14 * math.sin(cel.age * 4.2)
                xy_scale = (0.75 if cel.is_draw else 1.0) * pulse
                z_scale = 0.55 if cel.is_draw else 1.0
                self._beam_np.setScale(xy_scale, xy_scale, z_scale)
                self._beam_np.setH(cel.age * 36.0)
                fade_in = min(1.0, cel.age / 0.25)
                self._beam_np.setColorScale(cel.r, cel.g, cel.b, fade_in)
            elif not self._beam_np.isHidden():
                self._beam_np.hide()

    def _sync_bounds(self) -> None:
        self.sim.set_bounds(self._extract_bounds(self.scene))

    def explode(
        self,
        pid: int,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
        reason: str | None = None,
    ) -> None:
        """Dispara explosão de estilhaços, anel de choque, flash na arena e shake."""
        if self._destroyed:
            return
        self._sync_bounds()
        flash_strength, flash_color, shake_strength = self.sim.explode(
            pid, world_xy, color, reason
        )

        if flash_strength > 0.0 and self.scene is not None and hasattr(self.scene, "flash"):
            try:
                self.scene.flash(world_xy, flash_color, strength=flash_strength)
            except Exception as exc:
                log.warning("Falha ao disparar scene.flash: %s", exc)

        if shake_strength > 0.0 and self.on_shake is not None:
            try:
                self.on_shake(shake_strength)
            except Exception as exc:
                log.warning("Falha ao disparar on_shake: %s", exc)

        self._sync_particles_gpu()
        self._sync_rings_and_beam_gpu()

    def emit_curve_sparks(
        self,
        pid: int,
        world_xy: tuple[float, float],
        heading_deg: float,
        roll_deg: float,
        color: tuple[float, float, float],
    ) -> None:
        """Emite faíscas atrás da moto quando a inclinação em curva passa do limite."""
        if self._destroyed:
            return
        self.sim.emit_curve_sparks(pid, world_xy, heading_deg, roll_deg, color)

    def emit_wreck_sparks(
        self,
        pid: int,
        world_xy: tuple[float, float],
        color: tuple[float, float, float] = (1.0, 0.52, 0.12),
    ) -> None:
        """Emite faíscas elétricas residuais em carcaças abatidas visíveis."""
        if self._destroyed:
            return
        self.sim.emit_wreck_sparks(pid, world_xy, color)

    def emit_thruster_pulse(
        self,
        pid: int,
        world_xy: tuple[float, float],
        heading_deg: float,
        speed: float,
        color: tuple[float, float, float],
    ) -> None:
        """Emite micro-faíscas de plasma do propulsor traseiro em motos vivas."""
        if self._destroyed:
            return
        self.sim.emit_thruster_pulse(pid, world_xy, heading_deg, speed, color)

    def emit_bullet_hit(
        self,
        world_xy: tuple[float, float],
        color: tuple[float, float, float] = (1.0, 0.35, 0.15),
    ) -> None:
        """Emite faíscas e anel curto quando uma bala colide na arena."""
        if self._destroyed:
            return
        self._sync_bounds()
        self.sim.emit_bullet_hit(world_xy, color)
        self._sync_particles_gpu()
        self._sync_rings_and_beam_gpu()

    def emit_powerup_pickup(
        self,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
    ) -> None:
        """Emite pulso e partículas ao coletar um totem de super poder."""
        if self._destroyed:
            return
        self._sync_bounds()
        self.sim.emit_powerup_pickup(world_xy, color)
        self._sync_particles_gpu()
        self._sync_rings_and_beam_gpu()

    def celebrate(
        self,
        pid: int | None,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
    ) -> None:
        """Dispara coluna de luz e chuva de partículas de vitória/empate."""
        if self._destroyed:
            return
        self._sync_bounds()
        flash_strength = self.sim.celebrate(pid, world_xy, color)
        if self.scene is not None and hasattr(self.scene, "flash"):
            try:
                self.scene.flash(world_xy, color, strength=flash_strength)
            except Exception as exc:
                log.warning("Falha ao disparar scene.flash na celebração: %s", exc)
        self._sync_particles_gpu()
        self._sync_rings_and_beam_gpu()

    def reset(self) -> None:
        """Limpa efeitos temporários mantendo os objetos pré-alocados no pool."""
        if self._destroyed:
            return
        self._sync_bounds()
        self.sim.reset()
        self._sync_particles_gpu()
        self._sync_ambient_gpu()
        self._sync_rings_and_beam_gpu()

    def update(self, dt: float) -> None:
        """Avança partículas, anéis de choque, celebração e partículas de ambiente."""
        if self._destroyed:
            return
        self.sim.update(dt)
        self._sync_particles_gpu()
        self._sync_ambient_gpu()
        self._sync_rings_and_beam_gpu()

    def destroy(self) -> None:
        """Remove todos os nós e recursos de efeitos da cena."""
        if self._destroyed:
            return
        self._destroyed = True
        self._ring_nps.clear()
        self._beam_np = None
        self._p_vdata = None
        self._amb_vdata = None
        if self._root is not None:
            self._root.removeNode()
            self._root = None
