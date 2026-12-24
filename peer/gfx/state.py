"""Estruturas de estado imutáveis/leves usadas entre Timeline, MotionModel e UI 3D.

Este módulo é puro (não importa Panda3D) e define os contratos de dados entre
todos os módulos de `peer/gfx/`.
"""

from dataclasses import dataclass, field

PHASE_WAITING = "WAITING"
PHASE_COUNTDOWN = "COUNTDOWN"
PHASE_PLAYING = "PLAYING"
PHASE_ENDED = "ENDED"
VALID_PHASES = (PHASE_WAITING, PHASE_COUNTDOWN, PHASE_PLAYING, PHASE_ENDED)

EVENT_RESET = "RESET"
EVENT_MOVE = "MOVE"
EVENT_ELIMINATED = "ELIMINATED"
EVENT_END = "END"
EVENT_KINDS = (EVENT_RESET, EVENT_MOVE, EVENT_ELIMINATED, EVENT_END)


@dataclass
class BikeState:
    """Estado de uma moto dentro do ciclo atual da timeline."""

    pid: int
    prev_cell: tuple[int, int]
    cell: tuple[int, int]
    dir: str
    alive: bool
    reason: str | None = None


@dataclass
class GfxEvent:
    """Evento discreto entregue uma única vez pelo `Timeline.sample()`."""

    kind: str
    tick: int
    pid: int | None = None
    cell: tuple[int, int] | None = None
    reason: str | None = None
    result: dict | None = None


@dataclass
class Pose:
    """Posição e orientação contínuas (fonte única para moto, rastro, câmera e FX)."""

    x: float
    y: float
    heading_deg: float
    roll_deg: float
    speed: float
    alive: bool
    turn_rate_deg_s: float = 0.0   # taxa angular assinada (+ direita / CW visto de cima, coincide com roll_deg; - esquerda)
    turn_progress: float = 0.0     # [0.0, 1.0]: 0.0 em reta estabilizada, >0 durante curva/recuperação ativa
    tail_x: float | None = None    # coordenada X na grade do emissor traseiro do rastro
    tail_y: float | None = None    # coordenada Y na grade do emissor traseiro do rastro
    discontinuous: bool = False    # True no frame exato de teleporte (portal/wrap/reset)


@dataclass
class FrameState:
    """Fotografia do estado interpolável de um frame da interface 3D."""

    width: int
    height: int
    tick_ms: int
    tick: int
    alpha: float
    phase: str
    countdown_s: float
    bikes: dict[int, BikeState]
    events: list[GfxEvent]
    my_pid: int | None
    names: dict[int, str]
    status: str
    result: dict | None
    confirming: bool
    cells: dict[tuple[int, int], int] = field(default_factory=dict)
    trail_tails: dict[int, tuple[int, int]] = field(default_factory=dict)
    # Mapa 2.0 features
    portals_used: list[tuple[int, float, float, float, float]] = field(default_factory=list)  # (pid, from_x, from_y, to_x, to_y)
    boosts_activated: list[int] = field(default_factory=list)  # lista de pids
    # Super poderes (Balas, Super Velocidade, Sem Colisao)
    powerups: dict[tuple[int, int], str] = field(default_factory=dict)
    bullets: list[tuple[int, float, float, str, int]] = field(default_factory=list)
    bullet_hits: list[tuple[int, int, int, str]] = field(default_factory=list)
    powerups_picked: list[tuple[int, int, int, str]] = field(default_factory=list)
    wraps_used: list[tuple[int, int, int, int, int]] = field(default_factory=list)
    speed_timers: dict[int, int] = field(default_factory=dict)
    ghost_timers: dict[int, int] = field(default_factory=dict)
    speed_charges: dict[int, int] = field(default_factory=dict)
    ghost_charges: dict[int, int] = field(default_factory=dict)
    speed_activated: list[int] = field(default_factory=list)
    ghost_activated: list[int] = field(default_factory=list)
    ammo: dict[int, int] = field(default_factory=dict)
