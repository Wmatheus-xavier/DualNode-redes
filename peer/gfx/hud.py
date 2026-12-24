"""HUD 2D responsivo sobreposto à janela 3D do DualNode (Agente 5).

Separa layout, formatação de textos, feed de eventos temporizado e rastreador
de FPS em funções/classes puras (sem importar Panda3D no topo) para permitir
testes unitários sem GPU. Na janela Panda3D usa apenas `aspect2d`, `TextNode`,
`CardMaker` e `LineSegs` (sem assets externos).
"""

from dataclasses import dataclass
import logging
import math

from common.game_logic import BULLET_PICKUP_AMMO
from peer.gfx.ascii_textures import stamp_glyph_bgra
from peer.gfx.palette import POWERUP_COLORS, REASON_LABELS, player_color
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    PHASE_WAITING,
    FrameState,
)

try:
    from peer.ui import REASON_TEXT as _UI_REASON_TEXT
except Exception:
    _UI_REASON_TEXT = {}

log = logging.getLogger("dualnode.gfx.hud")

# Faixas reservadas para o HUD em aspect2d (coordenadas Z em [-1, 1]):
# Mantém concordância estrita com CameraRig.HUD_SAFE_NDC (arena <= 0.64 e >= -0.78)
HUD_TOP_BAND_MIN_Z = 0.68
HUD_BOTTOM_BAND_MAX_Z = -0.82

DEFAULT_ASPECT = 16.0 / 9.0
MAX_FEED_ITEMS = 2
FEED_TTL_S = 4.0
FEED_FADE_S = 0.8
GO_FLASH_S = 0.65

_SHORT_REASON_TAG = {
    "WALL": "PAREDE",
    "TRAIL": "RASTRO",
    "HEAD": "COLISÃO",
    "DISC": "DESC",
    "BULLET": "BALA",
}

_POWERUP_FEED_LABELS = {
    "BULLET": f"+{BULLET_PICKUP_AMMO} BALAS",
    "SPEED": "VELOCIDADE 3X",
    "GHOST": "SEM COLISÃO",
}
_POWERUP_MINIMAP_CHAR = {"BULLET": "B", "SPEED": "S", "GHOST": "G"}


def format_reason_text(reason: str | None) -> str:
    """Devolve descrição amigável da eliminação usando `peer.ui.REASON_TEXT` (com fallback)."""
    if not reason:
        return "eliminado"
    chave = str(reason).strip().upper()
    return _UI_REASON_TEXT.get(chave) or REASON_LABELS.get(chave, str(reason))


def format_short_reason(reason: str | None) -> str:
    """Devolve rótulo curto do motivo para caber no cartão do placar."""
    if not reason:
        return "ELIMINADO"
    chave = str(reason).strip().upper()
    return _SHORT_REASON_TAG.get(chave, chave[:8])


def truncate_name(name: str, max_chars: int = 10) -> str:
    """Trunca nomes longos preservando legibilidade no cartão do placar."""
    txt = str(name or "").strip()
    if len(txt) <= max_chars:
        return txt
    return txt[: max(1, max_chars - 1)] + "…"


def format_countdown_text(
    phase: str,
    countdown_s: float,
    go_timer: float = 0.0,
) -> str:
    """Formata o texto grande central de contagem regressiva (`3`, `2`, `1`, `VAI!`)."""
    if phase == PHASE_COUNTDOWN:
        if countdown_s > 0.05:
            return str(max(1, math.ceil(countdown_s)))
        return "VAI!"
    if phase == PHASE_PLAYING and go_timer > 0.0:
        return "VAI!"
    return ""


def format_result_texts(
    result: dict | None,
    my_pid: int | None,
    names: dict[int, str],
    confirming: bool,
) -> tuple[str, str]:
    """Formata título e subtítulo da tela final (`VOCÊ VENCEU!`, `X venceu!`, `EMPATE!`)."""
    if not result:
        return ("", "")
    tipo = result.get("result") if isinstance(result, dict) else None
    if tipo == "DRAW":
        titulo = "EMPATE!"
    elif tipo == "WIN":
        winner = result.get("winner")
        if winner == my_pid:
            titulo = "VOCÊ VENCEU!"
        else:
            nome = names.get(winner, f"J{winner}") if winner is not None else "?"
            titulo = f"{nome} venceu!"
    else:
        titulo = "FIM DE JOGO"

    subtitulo = (
        "Confirmando resultado..."
        if confirming
        else "Pressione qualquer tecla para continuar"
    )
    return (titulo, subtitulo)


def controls_hint_text(phase: str, camera_mode: str, my_alive: bool = True) -> str:
    """Texto curto da barra inferior de controles adaptado ao estado e modo da câmera."""
    if phase == PHASE_ENDED:
        return "Qualquer tecla continua  |  F3: depuração  |  Q/Esc: sair"
    cam = str(camera_mode or "OVERVIEW").upper()
    if not my_alive or cam == "SPECTATE":
        return "TAB: trocar moto  |  Mouse: olhar  |  Roda: zoom  |  C: Overview  |  F3: debug  |  Q/Esc: sair"
    if cam == "FIRST_PERSON":
        return "WASD (A/D): mover  |  Mouse: olhar  |  Espaço/F: balas  |  E: veloc  |  R: fant  |  V: Chase  |  C: mapa  |  Q: sair"
    if cam == "CHASE":
        return "WASD (A/D): mover  |  Mouse: olhar  |  Roda: zoom  |  Espaço/F: balas  |  E: veloc  |  R: fant  |  V: 1ª pess  |  C: mapa  |  Q: sair"
    return "WASD/Setas: mover  |  Espaço/F: balas  |  E: veloc  |  R: fant  |  V: 1ª pess  |  C: Chase  |  Q: sair"


def format_powerup_buttons(frame: FrameState) -> list[dict]:
    """Descreve os 3 botões de superpoderes do jogador local para renderização no HUD."""
    pid = frame.my_pid
    tick_s = max(1, int(getattr(frame, "tick_ms", 100) or 100)) / 1000.0
    ammo = int(getattr(frame, "ammo", {}).get(pid, 0)) if pid is not None else 0
    speed_charges = int(getattr(frame, "speed_charges", {}).get(pid, 0)) if pid is not None else 0
    ghost_charges = int(getattr(frame, "ghost_charges", {}).get(pid, 0)) if pid is not None else 0
    speed_ticks = int(getattr(frame, "speed_timers", {}).get(pid, 0)) if pid is not None else 0
    ghost_ticks = int(getattr(frame, "ghost_timers", {}).get(pid, 0)) if pid is not None else 0

    def _entry(kind: str, key: str, label: str, count: int, active_ticks: int) -> dict:
        active = active_ticks > 0
        ready = (count > 0) and not active
        if kind == "BULLET":
            state_txt = f"x{count}" if count > 0 else "VAZIO"
            ready = count > 0
        elif active:
            state_txt = f"ATIVO {active_ticks * tick_s:.1f}s"
        elif count > 0:
            state_txt = f"PRONTO x{count}"
        else:
            state_txt = "VAZIO"
        return {
            "kind": kind,
            "key": key,
            "label": label,
            "count": count,
            "active_ticks": active_ticks,
            "state_text": state_txt,
            "ready": ready,
            "active": active,
            "color": POWERUP_COLORS.get(kind, (1.0, 1.0, 1.0)),
        }

    return [
        _entry("BULLET", "F", "BALAS", ammo, 0),
        _entry("SPEED", "E", "VELOC 3X", speed_charges, speed_ticks),
        _entry("GHOST", "R", "FANTASMA", ghost_charges, ghost_ticks),
    ]


def compute_hud_layout(aspect_ratio: float, num_players: int = 4) -> dict:
    """Calcula posições responsivas em `aspect2d` respeitando as faixas seguras do HUD.

    Funciona para 4:3 (1.333), 16:9 (1.778) e ultrawide 21:9 (2.333+) garantindo
    que placar, feed de eventos, badge de ciclo, painel F3 e barra de status
    permaneçam estritamente dentro de `Z >= 0.68` ou `Z <= -0.82`.
    """
    asp = max(0.9, float(aspect_ratio or DEFAULT_ASPECT))
    margin_x = min(0.05, asp * 0.035)
    slots = max(1, min(4, int(num_players or 4)))

    # Badge de ciclo + câmera no canto superior direito
    badge_w = min(0.52, asp * 0.34)
    badge_x1 = asp - margin_x
    badge_x0 = badge_x1 - badge_w
    top_z1 = 0.968
    top_z0 = 0.862

    # Cartões do placar distribuídos da esquerda até antes do badge
    cards_left = -asp + margin_x
    cards_right_limit = badge_x0 - 0.035
    avail_w = max(0.6, cards_right_limit - cards_left)
    gap = 0.025
    card_w = min(0.56, (avail_w - (slots - 1) * gap) / 4.0 if slots <= 4 else 0.45)
    # Se há menos de 4 jogadores em tela larga, ainda mantém largura agradável
    if slots < 4:
        card_w = min(0.56, (avail_w - max(slots - 1, 0) * gap) / slots)

    cards = []
    for i in range(4):
        x0 = cards_left + i * (card_w + gap)
        x1 = x0 + card_w
        cards.append((x0, x1, top_z0, top_z1))

    # Minimapa no canto superior esquerdo, abaixo dos cartões do placar
    map_x0 = -asp + margin_x
    map_w = min(0.46, asp * 0.27)
    map_h = map_w * 0.70
    map_z1 = 0.838
    map_z0 = map_z1 - map_h
    map_x1 = map_x0 + map_w

    # Feed de eventos na faixa logo abaixo dos cartões, à direita do minimapa
    feed_x = map_x1 + 0.03
    feed_positions = [
        (feed_x, 0.805),
        (feed_x, 0.748),
    ]

    # Painel F3 no canto superior direito, abaixo do badge e acima de 0.68
    dbg_w = min(0.86, asp * 0.56)
    debug_box = (asp - margin_x - dbg_w, asp - margin_x, 0.710, 0.816)
    debug_text_pos = (asp - margin_x - 0.02, 0.753)

    # Barra inferior abaixo de -0.82
    status_pos = (0.0, -0.882)
    status_pill_half_w = min(asp - margin_x, 1.35)
    controls_pos = (0.0, -0.955)

    # 3 botões dedicados de superpoderes centralizados estritamente abaixo de -0.82
    btn_w = min(0.42, max(0.32, (2.0 * asp - 0.16) / 3.2))
    btn_gap = 0.03
    total_bw = 3.0 * btn_w + 2.0 * btn_gap
    bx_start = -0.5 * total_bw
    power_buttons = [
        (bx_start + i * (btn_w + btn_gap), bx_start + i * (btn_w + btn_gap) + btn_w, -0.914, -0.826)
        for i in range(3)
    ]

    # Sobreposições centrais (contagem e tela final)
    end_half_w = min(0.82, asp * 0.62)
    end_box = (-end_half_w, end_half_w, -0.24, 0.28)

    return {
        "aspect": asp,
        "cards": cards,
        "badge": (badge_x0, badge_x1, top_z0, top_z1),
        "minimap": (map_x0, map_x1, map_z0, map_z1),
        "feed_positions": feed_positions,
        "debug_box": debug_box,
        "debug_text_pos": debug_text_pos,
        "status_pos": status_pos,
        "status_pill_half_w": status_pill_half_w,
        "controls_pos": controls_pos,
        "power_buttons": power_buttons,
        "countdown_pos": (0.0, 0.02),
        "end_box": end_box,
    }


def minimap_texture_dims(width: int, height: int) -> tuple[int, int]:
    """Devolve `(tex_w, tex_h)` potência-de-2 em pixels para a grade ASCII 8x8 do minimapa."""
    w = max(1, int(width))
    h = max(1, int(height))
    cols = 16 if w <= 16 else 32
    rows = 16 if h <= 16 else 16
    if w >= 2 * h:
        rows = 16
    return (cols * 8, rows * 8)


def _map_grid_to_ascii_cell(
    gx: float,
    gy: float,
    width: int,
    height: int,
    cols: int,
    rows: int,
) -> tuple[int, int]:
    """Mapeia coordenada da arena `(gx, gy)` para célula interior `(cx, cy)` do minimapa."""
    w = max(1, int(width))
    h = max(1, int(height))
    cx = 1 + int((max(0.0, min(float(w - 1), float(gx))) / max(1.0, float(w))) * max(1, cols - 2))
    cy = 1 + int((max(0.0, min(float(h - 1), float(gy))) / max(1.0, float(h))) * max(1, rows - 2))
    return (max(1, min(cols - 2, cx)), max(1, min(rows - 2, cy)))


def build_minimap_base_rgba(
    width: int,
    height: int,
    obstacles: set[tuple[int, int]] | None = None,
    portals: dict[tuple[int, int], tuple[int, int]] | None = None,
) -> bytes:
    """Constrói buffer RGBA (bottom-up para Panda3D) em glifos ASCII 8x8."""
    w = max(1, int(width))
    h = max(1, int(height))
    tex_w, tex_h = minimap_texture_dims(w, h)
    cols, rows = tex_w // 8, tex_h // 8
    buf = bytearray(tex_w * tex_h * 4)
    # Fundo escuro semitransparente (BGRA para Panda3D FRgba)
    bg_u8 = (8, 16, 28, 220)
    bg = bytes((bg_u8[2], bg_u8[1], bg_u8[0], bg_u8[3]))
    for i in range(0, len(buf), 4):
        buf[i : i + 4] = bg

    # Grade sutil em '.' a cada 5 celulas ASCII
    for cx in range(1, cols - 1):
        for cy in range(1, rows - 1):
            if cx % 5 == 0 or cy % 5 == 0:
                stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, ".", (56, 36, 16, 225), bg_u8)

    # Borda externa ASCII ('+', '-', '|') em ciano
    border_col = (40, 220, 255, 255)
    for cx in range(cols):
        stamp_glyph_bgra(buf, tex_w, tex_h, cx, 0, "+", border_col, bg_u8) if cx in (0, cols - 1) else stamp_glyph_bgra(buf, tex_w, tex_h, cx, 0, "-", border_col, bg_u8)
        stamp_glyph_bgra(buf, tex_w, tex_h, cx, rows - 1, "+", border_col, bg_u8) if cx in (0, cols - 1) else stamp_glyph_bgra(buf, tex_w, tex_h, cx, rows - 1, "-", border_col, bg_u8)
    for cy in range(1, rows - 1):
        stamp_glyph_bgra(buf, tex_w, tex_h, 0, cy, "|", border_col, bg_u8)
        stamp_glyph_bgra(buf, tex_w, tex_h, cols - 1, cy, "|", border_col, bg_u8)

    # Pilares '#'
    if obstacles:
        for gx, gy in obstacles:
            cx, cy = _map_grid_to_ascii_cell(gx, gy, w, h, cols, rows)
            stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "#", (210, 160, 80, 255), bg_u8)

    # Portais 'O'
    if portals:
        for px, py in portals:
            cx, cy = _map_grid_to_ascii_cell(px, py, w, h, cols, rows)
            stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "O", (60, 220, 255, 255), bg_u8)

    return bytes(buf)


def render_minimap_rgba(
    width: int,
    height: int,
    base_rgba: bytes,
    cells: dict[tuple[int, int], int] | None,
    bikes: dict | None,
    my_pid: int | None = None,
    powerups: dict[tuple[int, int], str] | None = None,
    bullets: list | tuple | None = None,
) -> bytearray:
    """Pinta rastros ('0'..'3'), totens ('B'/'S'/'G'), balas ('o') e motos ('@') no minimapa."""
    w = max(1, int(width))
    h = max(1, int(height))
    tex_w, tex_h = minimap_texture_dims(w, h)
    cols, rows = tex_w // 8, tex_h // 8
    buf = bytearray(base_rgba)

    if cells:
        for (gx, gy), pid in cells.items():
            cx, cy = _map_grid_to_ascii_cell(gx, gy, w, h, cols, rows)
            if pid < 0:
                stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "*", (180, 220, 255, 255))
            else:
                cr, cg, cb = player_color(int(pid))
                ch = str(int(pid) % 10)
                stamp_glyph_bgra(
                    buf,
                    tex_w,
                    tex_h,
                    cx,
                    cy,
                    ch,
                    (
                        max(0, min(255, int(cr * 255))),
                        max(0, min(255, int(cg * 255))),
                        max(0, min(255, int(cb * 255))),
                        255,
                    ),
                )

    if powerups:
        for (px, py), kind in powerups.items():
            cx, cy = _map_grid_to_ascii_cell(px, py, w, h, cols, rows)
            ch = _POWERUP_MINIMAP_CHAR.get(kind, "?")
            pr, pg, pb = POWERUP_COLORS.get(kind, (1.0, 1.0, 1.0))
            stamp_glyph_bgra(
                buf,
                tex_w,
                tex_h,
                cx,
                cy,
                ch,
                (
                    max(0, min(255, int(pr * 255))),
                    max(0, min(255, int(pg * 255))),
                    max(0, min(255, int(pb * 255))),
                    255,
                ),
            )

    if bullets:
        for b in bullets:
            if len(b) >= 3:
                cx, cy = _map_grid_to_ascii_cell(b[1], b[2], w, h, cols, rows)
                stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "o", (255, 195, 95, 255))

    if bikes:
        for pid, bike in bikes.items():
            if not getattr(bike, "alive", False):
                continue
            bx, by = bike.cell
            cx, cy = _map_grid_to_ascii_cell(bx, by, w, h, cols, rows)
            cr, cg, cb = player_color(int(pid))
            r8 = max(0, min(255, int(min(1.0, cr * 0.65 + 0.35) * 255)))
            g8 = max(0, min(255, int(min(1.0, cg * 0.65 + 0.35) * 255)))
            b8 = max(0, min(255, int(min(1.0, cb * 0.65 + 0.35) * 255)))
            if my_pid is not None and int(pid) == int(my_pid):
                stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "@", (255, 255, 255, 255), (r8, g8, b8, 255))
            else:
                stamp_glyph_bgra(buf, tex_w, tex_h, cx, cy, "@", (r8, g8, b8, 255))

    return buf


@dataclass
class FeedItem:
    """Mensagem temporária exibida no feed de eventos do HUD."""

    text: str
    color: tuple[float, float, float]
    age_s: float = 0.0
    ttl_s: float = FEED_TTL_S

    def alpha(self) -> float:
        rem = self.ttl_s - self.age_s
        if rem <= 0.0:
            return 0.0
        if rem < FEED_FADE_S:
            return max(0.0, min(1.0, rem / FEED_FADE_S))
        return 1.0


class EventFeed:
    """Gerencia mensagens curtas de eventos que expiram automaticamente."""

    def __init__(self, max_items: int = MAX_FEED_ITEMS, ttl_s: float = FEED_TTL_S) -> None:
        self.max_items = max(1, int(max_items))
        self.ttl_s = max(0.2, float(ttl_s))
        self.items: list[FeedItem] = []

    def clear(self) -> None:
        self.items.clear()

    def push(self, text: str, color: tuple[float, float, float] = (0.9, 0.95, 1.0)) -> None:
        if not text:
            return
        self.items.append(FeedItem(text=text, color=color, age_s=0.0, ttl_s=self.ttl_s))
        if len(self.items) > self.max_items:
            self.items = self.items[-self.max_items :]

    def step(self, dt: float) -> None:
        step_dt = max(0.0, float(dt))
        if step_dt <= 0.0:
            return
        vivos: list[FeedItem] = []
        for item in self.items:
            item.age_s += step_dt
            if item.age_s < item.ttl_s:
                vivos.append(item)
        self.items = vivos


class FpsTracker:
    """Calcula FPS suavizado e tempo de frame em ms para o painel F3."""

    def __init__(self, alpha: float = 0.12) -> None:
        self.alpha = max(0.01, min(1.0, float(alpha)))
        self.avg_dt: float = 1.0 / 60.0
        self.samples: int = 0

    @property
    def fps(self) -> float:
        if self.avg_dt <= 1e-6:
            return 0.0
        return 1.0 / self.avg_dt

    @property
    def frame_ms(self) -> float:
        return self.avg_dt * 1000.0

    def update(self, dt: float) -> None:
        if dt <= 0.0:
            return
        clamped = min(float(dt), 0.5)
        if self.samples == 0:
            self.avg_dt = clamped
        else:
            self.avg_dt = self.avg_dt * (1.0 - self.alpha) + clamped * self.alpha
        self.samples += 1


def _make_card_np(parent, name: str, frame: tuple[float, float, float, float], rgba, bin_order: int):
    from panda3d.core import CardMaker, TransparencyAttrib

    cm = CardMaker(name)
    cm.setFrame(frame[0], frame[1], frame[2], frame[3])
    np = parent.attachNewNode(cm.generate())
    np.setTransparency(TransparencyAttrib.MAlpha)
    np.setColor(*rgba)
    np.setBin("fixed", bin_order)
    return np


def _make_border_np(
    parent,
    name: str,
    frame: tuple[float, float, float, float],
    rgba,
    thickness: float,
    bin_order: int,
):
    from panda3d.core import LineSegs, TransparencyAttrib

    x0, x1, z0, z1 = frame
    segs = LineSegs(name)
    segs.setThickness(thickness)
    segs.setColor(1.0, 1.0, 1.0, 1.0)
    segs.moveTo(x0, 0.0, z0)
    segs.drawTo(x1, 0.0, z0)
    segs.drawTo(x1, 0.0, z1)
    segs.drawTo(x0, 0.0, z1)
    segs.drawTo(x0, 0.0, z0)
    np = parent.attachNewNode(segs.create())
    np.setTransparency(TransparencyAttrib.MAlpha)
    np.setColorScale(*rgba)
    np.setBin("fixed", bin_order)
    return np


def _make_text_node(
    parent,
    name: str,
    align: str = "left",
    scale: float = 0.04,
    bin_order: int = 12,
    font=None,
):
    from panda3d.core import TextNode

    tn = TextNode(name)
    if font is not None:
        tn.setFont(font)
    if align == "center":
        tn.setAlign(TextNode.ACenter)
    elif align == "right":
        tn.setAlign(TextNode.ARight)
    else:
        tn.setAlign(TextNode.ALeft)
    tn.setShadow(0.05, 0.05)
    tn.setShadowColor(0.0, 0.0, 0.0, 0.88)
    np = parent.attachNewNode(tn)
    np.setScale(scale)
    np.setBin("fixed", bin_order)
    return tn, np


class Hud:
    """Exibe placar, contagem regressiva, avisos de eliminação, status e resultado."""

    def __init__(self, base, quality: str = "medium") -> None:
        self.base = base
        self.quality = quality
        self.debug_visible = False
        self.camera_mode = "OVERVIEW"
        self.camera_distance: float | None = None

        self._feed = EventFeed()
        self._fps = FpsTracker()
        self._go_timer = 0.0
        self._anim_t = 0.0
        self._prev_phase = PHASE_WAITING
        self._prev_countdown_digit: str = ""
        self._countdown_pop_timer = 0.0
        self._last_aspect: float | None = None
        self._last_player_count: int = 4

        self._root = None
        self._cards: list[dict] = []
        self._badge: dict = {}
        self._feed_nodes: list[tuple] = []
        self._debug_group: dict = {}
        self._status_group: dict = {}
        self._controls_group: dict = {}
        self._power_buttons: list[dict] = []
        self._controls_tn = None
        self._controls_np = None
        self._last_controls_txt: str = ""
        self._countdown_tn = None
        self._countdown_np = None
        self._end_group: dict = {}
        self._minimap: dict = {}
        self._minimap_base: bytes = b""
        self._minimap_dims: tuple[int, int] = (0, 0)
        self._minimap_last_tick: int = -1

        if getattr(self.base, "aspect2d", None) is not None:
            self._build_nodes()
            self._apply_layout(self._get_aspect_ratio(), 4)

    def toggle_debug(self) -> bool:
        """Liga ou desliga o painel de depuração (`F3`)."""
        self.debug_visible = not self.debug_visible
        return self.debug_visible

    def set_camera_mode(self, mode: str, distance: float | None = None) -> None:
        """Atualiza o modo de câmera exibido no badge, no F3 e na barra de controles."""
        if mode:
            self.camera_mode = str(mode).upper()
        if distance is not None:
            self.camera_distance = float(distance)

    def _get_aspect_ratio(self) -> float:
        try:
            if hasattr(self.base, "getAspectRatio"):
                asp = float(self.base.getAspectRatio())
                if asp > 0.1:
                    return asp
        except Exception as exc:
            log.debug("getAspectRatio indisponível no base; tentando janela: %s", exc)
        try:
            win = getattr(self.base, "win", None)
            if win is not None and hasattr(win, "getXSize") and hasattr(win, "getYSize"):
                h = win.getYSize()
                if h > 0:
                    return float(win.getXSize()) / float(h)
        except Exception as exc:
            log.debug("Fallback de aspect ratio via janela falhou: %s", exc)
        return DEFAULT_ASPECT

    def _build_nodes(self) -> None:
        from panda3d.core import TextNode

        hud_font = None
        base_font = TextNode.getDefaultFont()
        if base_font is not None and hasattr(base_font, "makeCopy") and hasattr(base_font, "setPixelsPerUnit"):
            try:
                fcopy = base_font.makeCopy()
                fcopy.clear()
                fcopy.setPixelsPerUnit(72.0)
                hud_font = fcopy
            except Exception as exc:
                log.debug("Fonte HiDPI do HUD indisponível; usando padrão: %s", exc)
        self._hud_font = hud_font

        self._root = self.base.aspect2d.attachNewNode("dualnode_hud_root")

        # 4 cartões de placar pré-alocados (faixas minimalistas translúcidas)
        for i in range(4):
            grp = self._root.attachNewNode(f"hud_card_{i}")
            bg = _make_card_np(grp, f"card_bg_{i}", (0.0, 1.0, 0.0, 1.0), (0.006, 0.014, 0.028, 0.38), 10)
            bar = _make_card_np(grp, f"card_bar_{i}", (0.0, 0.032, 0.0, 1.0), (0.0, 0.9, 1.0, 0.96), 11)
            border = _make_border_np(grp, f"card_bd_{i}", (0.0, 1.0, 0.0, 1.0), (0.14, 0.56, 0.96, 0.18), 1.2, 11)
            name_tn, name_np = _make_text_node(grp, f"card_name_{i}", "left", 0.035, 12, font=hud_font)
            state_tn, state_np = _make_text_node(grp, f"card_state_{i}", "left", 0.028, 12, font=hud_font)
            grp.hide()
            self._cards.append({
                "root": grp,
                "bg": bg,
                "bar": bar,
                "border": border,
                "name_tn": name_tn,
                "name_np": name_np,
                "state_tn": state_tn,
                "state_np": state_np,
                "frame": (0.0, 1.0, 0.0, 1.0),
                "highlight": None,
            })

        # Badge de ciclo + modo de câmera (canto superior direito)
        b_grp = self._root.attachNewNode("hud_badge")
        b_bg = _make_card_np(b_grp, "badge_bg", (0.0, 1.0, 0.0, 1.0), (0.006, 0.014, 0.028, 0.38), 10)
        b_bd = _make_border_np(b_grp, "badge_bd", (0.0, 1.0, 0.0, 1.0), (0.12, 0.62, 1.00, 0.22), 1.2, 11)
        tick_tn, tick_np = _make_text_node(b_grp, "badge_tick", "center", 0.036, 12, font=hud_font)
        cam_tn, cam_np = _make_text_node(b_grp, "badge_cam", "center", 0.028, 12, font=hud_font)
        self._badge = {
            "root": b_grp,
            "bg": b_bg,
            "border": b_bd,
            "tick_tn": tick_tn,
            "tick_np": tick_np,
            "cam_tn": cam_tn,
            "cam_np": cam_np,
        }

        # Feed de eventos (máx 2 linhas logo abaixo dos cartões)
        for i in range(MAX_FEED_ITEMS):
            tn, np = _make_text_node(self._root, f"hud_feed_{i}", "left", 0.034, 12, font=hud_font)
            tn.setCardColor(0.006, 0.014, 0.028, 0.38)
            tn.setCardAsMargin(0.18, 0.24, 0.06, 0.06)
            tn.setCardDecal(True)
            np.hide()
            self._feed_nodes.append((tn, np))

        # Painel de depuração (F3)
        d_grp = self._root.attachNewNode("hud_debug")
        d_bg = _make_card_np(d_grp, "dbg_bg", (0.0, 1.0, 0.0, 1.0), (0.006, 0.014, 0.028, 0.56), 10)
        d_bd = _make_border_np(d_grp, "dbg_bd", (0.0, 1.0, 0.0, 1.0), (0.18, 0.86, 0.60, 0.32), 1.2, 11)
        d_tn, d_np = _make_text_node(d_grp, "dbg_txt", "right", 0.031, 12, font=hud_font)
        d_grp.hide()
        self._debug_group = {"root": d_grp, "bg": d_bg, "border": d_bd, "tn": d_tn, "np": d_np}

        # Minimapa no canto superior esquerdo
        from panda3d.core import CardMaker, SamplerState, Texture, TransparencyAttrib

        m_grp = self._root.attachNewNode("hud_minimap")
        m_bg = _make_card_np(m_grp, "minimap_bg", (0.0, 1.0, 0.0, 1.0), (0.008, 0.016, 0.036, 0.62), 10)
        m_bd = _make_border_np(m_grp, "minimap_bd", (0.0, 1.0, 0.0, 1.0), (0.08, 0.80, 1.0, 0.55), 1.4, 12)
        m_tex = Texture("hud_minimap_tex")
        m_tex.setMagfilter(SamplerState.FTNearest)
        m_tex.setMinfilter(SamplerState.FTNearest)
        m_tex.setWrapU(SamplerState.WMClamp)
        m_tex.setWrapV(SamplerState.WMClamp)
        cm = CardMaker("minimap_quad")
        cm.setFrame(0.0, 1.0, 0.0, 1.0)
        m_quad = m_grp.attachNewNode(cm.generate())
        m_quad.setTexture(m_tex)
        m_quad.setTransparency(TransparencyAttrib.MAlpha)
        m_quad.setBin("fixed", 11)
        m_grp.hide()
        self._minimap = {"root": m_grp, "bg": m_bg, "border": m_bd, "quad": m_quad, "tex": m_tex}

        # Linha de status + dica de controles na faixa inferior
        s_grp = self._root.attachNewNode("hud_status")
        s_bg = _make_card_np(s_grp, "status_bg", (-1.0, 1.0, -0.032, 0.032), (0.008, 0.018, 0.038, 0.48), 10)
        s_bd = _make_border_np(s_grp, "status_bd", (-1.0, 1.0, -0.032, 0.032), (0.14, 0.64, 1.00, 0.36), 1.2, 11)
        s_tn, s_np = _make_text_node(s_grp, "status_txt", "center", 0.038, 12, font=hud_font)
        s_grp.hide()
        self._status_group = {"root": s_grp, "bg": s_bg, "border": s_bd, "tn": s_tn, "np": s_np}

        c_grp = self._root.attachNewNode("hud_controls_grp")
        c_bg = _make_card_np(c_grp, "ctrl_bg", (-1.0, 1.0, -0.022, 0.022), (0.006, 0.014, 0.028, 0.34), 10)
        c_bd = _make_border_np(c_grp, "ctrl_bd", (-1.0, 1.0, -0.022, 0.022), (0.14, 0.60, 0.96, 0.18), 1.0, 11)
        self._controls_tn, self._controls_np = _make_text_node(
            c_grp, "hud_controls", "center", 0.025, 12, font=hud_font
        )
        self._controls_tn.setTextColor(0.76, 0.88, 0.96, 0.78)
        self._controls_group = {"root": c_grp, "bg": c_bg, "border": c_bd}

        # 3 botões dedicados de superpoderes (Balas, Super Velocidade, Fantasma)
        self._power_buttons = []
        for i in range(3):
            p_grp = self._root.attachNewNode(f"hud_power_btn_{i}")
            p_bg = _make_card_np(p_grp, f"pbtn_bg_{i}", (0.0, 1.0, 0.0, 1.0), (0.008, 0.016, 0.032, 0.52), 10)
            p_bd = _make_border_np(p_grp, f"pbtn_bd_{i}", (0.0, 1.0, 0.0, 1.0), (0.35, 0.50, 0.68, 0.45), 1.6, 11)
            k_bg = _make_card_np(p_grp, f"pbtn_keybg_{i}", (0.0, 1.0, 0.0, 1.0), (0.12, 0.18, 0.28, 0.85), 11)
            k_tn, k_np = _make_text_node(p_grp, f"pbtn_key_{i}", "center", 0.036, 12, font=hud_font)
            n_tn, n_np = _make_text_node(p_grp, f"pbtn_name_{i}", "left", 0.027, 12, font=hud_font)
            s_tn, s_np = _make_text_node(p_grp, f"pbtn_state_{i}", "left", 0.025, 12, font=hud_font)
            p_grp.hide()
            self._power_buttons.append({
                "root": p_grp,
                "bg": p_bg,
                "border": p_bd,
                "key_bg": k_bg,
                "key_tn": k_tn,
                "key_np": k_np,
                "name_tn": n_tn,
                "name_np": n_np,
                "state_tn": s_tn,
                "state_np": s_np,
            })

        # Contagem regressiva grande central
        self._countdown_tn, self._countdown_np = _make_text_node(
            self._root, "hud_countdown", "center", 0.24, 22, font=hud_font
        )
        self._countdown_np.hide()

        # Cartão de tela final
        e_grp = self._root.attachNewNode("hud_end")
        e_bg = _make_card_np(e_grp, "end_bg", (-0.8, 0.8, -0.24, 0.28), (0.008, 0.016, 0.046, 0.84), 20)
        e_bd = _make_border_np(e_grp, "end_bd", (-0.8, 0.8, -0.24, 0.28), (0.04, 0.85, 1.0, 0.95), 2.5, 21)
        title_tn, title_np = _make_text_node(e_grp, "end_title", "center", 0.105, 22, font=hud_font)
        info_tn, info_np = _make_text_node(e_grp, "end_info", "center", 0.040, 22, font=hud_font)
        sub_tn, sub_np = _make_text_node(e_grp, "end_sub", "center", 0.044, 22, font=hud_font)
        e_grp.hide()
        self._end_group = {
            "root": e_grp,
            "bg": e_bg,
            "border": e_bd,
            "title_tn": title_tn,
            "title_np": title_np,
            "info_tn": info_tn,
            "info_np": info_np,
            "sub_tn": sub_tn,
            "sub_np": sub_np,
            "last_color": None,
        }

    def _rebuild_box(self, parent, old_bg, old_bd, name: str, rect: tuple[float, float, float, float], bg_rgba, bd_rgba, thickness: float, bin_base: int):
        old_bg.removeNode()
        old_bd.removeNode()
        new_bg = _make_card_np(parent, f"{name}_bg", rect, bg_rgba, bin_base)
        new_bd = _make_border_np(parent, f"{name}_bd", rect, bd_rgba, thickness, bin_base + 1)
        return new_bg, new_bd

    def _apply_layout(self, aspect: float, num_players: int) -> None:
        if self._root is None:
            return
        self._last_aspect = aspect
        self._last_player_count = num_players
        lay = compute_hud_layout(aspect, num_players=num_players)

        for i, rect in enumerate(lay["cards"]):
            c = self._cards[i]
            x0, x1, z0, z1 = rect
            w = x1 - x0
            h = z1 - z0
            c["frame"] = rect
            c["bg"].setPos(x0, 0.0, z0)
            c["bg"].setScale(w, 1.0, h)
            c["bar"].setPos(x0, 0.0, z0)
            c["bar"].setScale(min(0.55, w), 1.0, h)
            c["border"].setPos(x0, 0.0, z0)
            c["border"].setScale(w, 1.0, h)

            name_scale = 0.035 if w >= 0.48 else 0.031
            state_scale = 0.028 if w >= 0.48 else 0.025
            c["name_np"].setScale(name_scale)
            c["name_np"].setPos(x0 + 0.034, 0.0, z1 - 0.042)
            c["state_np"].setScale(state_scale)
            c["state_np"].setPos(x0 + 0.034, 0.0, z0 + 0.022)

        bx0, bx1, bz0, bz1 = lay["badge"]
        bw, bh = bx1 - bx0, bz1 - bz0
        self._badge["bg"].setPos(bx0, 0.0, bz0)
        self._badge["bg"].setScale(bw, 1.0, bh)
        self._badge["border"].setPos(bx0, 0.0, bz0)
        self._badge["border"].setScale(bw, 1.0, bh)
        b_cx = 0.5 * (bx0 + bx1)
        self._badge["tick_np"].setScale(0.036 if bw >= 0.44 else 0.031)
        self._badge["tick_np"].setPos(b_cx, 0.0, bz1 - 0.043)
        self._badge["cam_np"].setScale(0.028 if bw >= 0.44 else 0.024)
        self._badge["cam_np"].setPos(b_cx, 0.0, bz0 + 0.021)

        for i, (fx, fz) in enumerate(lay["feed_positions"]):
            if i < len(self._feed_nodes):
                self._feed_nodes[i][1].setPos(fx, 0.0, fz)

        dx0, dx1, dz0, dz1 = lay["debug_box"]
        self._debug_group["bg"].setPos(dx0, 0.0, dz0)
        self._debug_group["bg"].setScale(dx1 - dx0, 1.0, dz1 - dz0)
        self._debug_group["border"].setPos(dx0, 0.0, dz0)
        self._debug_group["border"].setScale(dx1 - dx0, 1.0, dz1 - dz0)
        self._debug_group["np"].setPos(lay["debug_text_pos"][0], 0.0, lay["debug_text_pos"][1])

        if self._minimap:
            mx0, mx1, mz0, mz1 = lay["minimap"]
            mw, mh = mx1 - mx0, mz1 - mz0
            self._minimap["root"].setPos(mx0, 0.0, mz0)
            self._minimap["bg"].setScale(mw, 1.0, mh)
            self._minimap["border"].setScale(mw, 1.0, mh)
            self._minimap["quad"].setScale(mw, 1.0, mh)

        sx, sz = lay["status_pos"]
        self._status_group["root"].setPos(sx, 0.0, sz)
        self._status_group["bg"].setScale(lay["status_pill_half_w"], 1.0, 1.0)
        self._status_group["border"].setScale(lay["status_pill_half_w"], 1.0, 1.0)
        self._status_group["np"].setPos(0.0, 0.0, -0.012)

        cx, cz = lay["controls_pos"]
        self._controls_group["root"].setPos(cx, 0.0, cz + 0.010)
        self._controls_np.setPos(0.0, 0.0, -0.009)
        self._sync_controls_pill_width(lay["aspect"])
        for i, rect in enumerate(lay["power_buttons"]):
            if i >= len(self._power_buttons):
                break
            pb = self._power_buttons[i]
            bx0, bx1, bz0, bz1 = rect
            bw, bh = bx1 - bx0, bz1 - bz0
            pb["root"].setPos(bx0, 0.0, bz0)
            pb["bg"].setScale(bw, 1.0, bh)
            pb["border"].setScale(bw, 1.0, bh)
            pad = 0.010
            kw = min(0.088, bw * 0.24)
            kh = max(0.030, bh - 2.0 * pad)
            pb["key_bg"].setPos(pad, 0.0, pad)
            pb["key_bg"].setScale(kw, 1.0, kh)
            pb["key_np"].setPos(pad + 0.5 * kw, 0.0, 0.5 * bh - 0.012)
            pb["name_np"].setPos(pad + kw + 0.020, 0.0, bh - 0.033)
            pb["state_np"].setPos(pad + kw + 0.020, 0.0, 0.018)
        self._countdown_np.setPos(lay["countdown_pos"][0], 0.0, lay["countdown_pos"][1])

        ex0, ex1, ez0, ez1 = lay["end_box"]
        e_scale_x = (ex1 - ex0) / 1.6
        self._end_group["root"].setPos(0.0, 0.0, 0.02)
        self._end_group["bg"].setScale(e_scale_x, 1.0, 1.0)
        self._end_group["border"].setScale(e_scale_x, 1.0, 1.0)
        self._end_group["title_np"].setPos(0.0, 0.0, 0.10)
        self._end_group["info_np"].setPos(0.0, 0.0, -0.01)
        self._end_group["sub_np"].setPos(0.0, 0.0, -0.13)

    def _process_events(self, frame: FrameState, dt: float) -> None:
        self._feed.step(dt)
        for ev in frame.events:
            if ev.kind == EVENT_RESET:
                self._feed.clear()
                self._go_timer = 0.0
                self._prev_countdown_digit = ""
            elif ev.kind == EVENT_ELIMINATED and ev.pid is not None:
                nome = frame.names.get(ev.pid, f"J{ev.pid}")
                motivo = format_reason_text(ev.reason)
                r, g, b = player_color(ev.pid)
                # Clareia levemente a cor do texto sobre o fundo escuro
                cor_texto = (0.35 + 0.65 * r, 0.35 + 0.65 * g, 0.35 + 0.65 * b)
                self._feed.push(f"{nome} {motivo}", cor_texto)

        for pk in getattr(frame, "powerups_picked", ()):
            if len(pk) >= 4:
                p_pid, _px, _py, kind = pk[0], pk[1], pk[2], pk[3]
                nome = frame.names.get(int(p_pid), f"J{p_pid}")
                label = _POWERUP_FEED_LABELS.get(kind, str(kind))
                pr, pg, pb = POWERUP_COLORS.get(kind, (0.9, 0.95, 1.0))
                cor_p = (0.30 + 0.70 * pr, 0.30 + 0.70 * pg, 0.30 + 0.70 * pb)
                if kind == "SPEED":
                    self._feed.push(f"{nome}: guardou {label} [E]", cor_p)
                elif kind == "GHOST":
                    self._feed.push(f"{nome}: guardou {label} [R]", cor_p)
                else:
                    self._feed.push(f"{nome}: {label}", cor_p)

        for spid in getattr(frame, "speed_activated", ()):
            nome = frame.names.get(int(spid), f"J{spid}")
            pr, pg, pb = POWERUP_COLORS["SPEED"]
            self._feed.push(f"{nome}: ativou VELOCIDADE 3X", (0.30 + 0.70 * pr, 0.30 + 0.70 * pg, 0.30 + 0.70 * pb))
        for gpid in getattr(frame, "ghost_activated", ()):
            nome = frame.names.get(int(gpid), f"J{gpid}")
            pr, pg, pb = POWERUP_COLORS["GHOST"]
            self._feed.push(f"{nome}: ativou SEM COLISÃO", (0.30 + 0.70 * pr, 0.30 + 0.70 * pg, 0.30 + 0.70 * pb))

        if self._prev_phase == PHASE_COUNTDOWN and frame.phase == PHASE_PLAYING:
            self._go_timer = GO_FLASH_S
        elif frame.phase != PHASE_PLAYING:
            self._go_timer = 0.0
        elif self._go_timer > 0.0:
            self._go_timer = max(0.0, self._go_timer - max(0.0, dt))
        self._prev_phase = frame.phase

    def _update_scoreboard(self, frame: FrameState) -> None:
        pids = sorted(frame.bikes)[:4]
        for idx, card in enumerate(self._cards):
            if idx >= len(pids):
                card["root"].hide()
                continue
            pid = pids[idx]
            bike = frame.bikes[pid]
            card["root"].show()

            r, g, b = player_color(pid)
            is_me = pid == frame.my_pid
            vivo = bool(bike.alive)

            nome_base = frame.names.get(pid, f"J{pid}")
            nome_txt = truncate_name(nome_base, 9) + (" *" if is_me else "")
            card["name_tn"].setText(nome_txt)

            if vivo:
                card["name_tn"].setTextColor(0.95, 0.98, 1.0, 1.0)
                ammo_val = getattr(frame, "ammo", {}).get(pid)
                sc = getattr(frame, "speed_charges", {}).get(pid, 0)
                gc = getattr(frame, "ghost_charges", {}).get(pid, 0)
                st = getattr(frame, "speed_timers", {}).get(pid, 0)
                gt = getattr(frame, "ghost_timers", {}).get(pid, 0)
                if ammo_val is not None or sc > 0 or gc > 0 or st > 0 or gt > 0:
                    tags = []
                    if ammo_val is not None:
                        tags.append(f"B:{ammo_val}")
                    if sc > 0:
                        tags.append(f"V:{sc}")
                    if gc > 0:
                        tags.append(f"G:{gc}")
                    if st > 0:
                        tags.append(f"3X:{st}")
                    if gt > 0:
                        tags.append(f"F:{gt}")
                    prefix = "VOCÊ" if is_me else "VIVO"
                    card["state_tn"].setText(f"{prefix} • {' '.join(tags)}")
                else:
                    card["state_tn"].setText("VOCÊ • VIVO" if is_me else "VIVO")
                card["state_tn"].setTextColor(0.32 + 0.68 * r, 0.32 + 0.68 * g, 0.32 + 0.68 * b, 1.0)
                card["bar"].setColor(r, g, b, 0.96)
                card["bg"].setColor(
                    0.010 + 0.028 * r if is_me else 0.006,
                    0.022 + 0.032 * g if is_me else 0.014,
                    0.052 + 0.036 * b if is_me else 0.028,
                    0.44 if is_me else 0.34,
                )
                card["border"].setColorScale(
                    r if is_me else r * 0.72,
                    g if is_me else g * 0.72,
                    b if is_me else b * 0.72,
                    0.26 if is_me else 0.14,
                )
            else:
                card["name_tn"].setTextColor(0.76, 0.80, 0.88, 0.94)
                tag = format_short_reason(bike.reason)
                card["state_tn"].setText(f"ELIM ({tag})")
                card["state_tn"].setTextColor(1.00, 0.50, 0.50, 0.96)
                card["bar"].setColor(r * 0.55, g * 0.55, b * 0.55, 0.88)
                card["bg"].setColor(0.012, 0.016, 0.028, 0.34)
                card["border"].setColorScale(0.62, 0.28, 0.34, 0.20)

    def _update_badge(self, frame: FrameState) -> None:
        if frame.tick > 0:
            self._badge["tick_tn"].setText(f"CICLO {frame.tick}")
        elif frame.phase == PHASE_COUNTDOWN:
            self._badge["tick_tn"].setText("CONTAGEM")
        else:
            self._badge["tick_tn"].setText("PRONTO")
        self._badge["tick_tn"].setTextColor(0.92, 0.97, 1.0, 1.0)

        cam_display = self.camera_mode
        if frame.my_pid is not None and frame.my_pid in frame.bikes and not frame.bikes[frame.my_pid].alive:
            if cam_display in ("CHASE", "FIRST_PERSON"):
                cam_display = "SPECTATE"
        if cam_display == "FIRST_PERSON":
            cam_label = "1ª PESSOA"
        else:
            cam_label = cam_display
        self._badge["cam_tn"].setText(f"CAM: {cam_label}")
        self._badge["cam_tn"].setTextColor(0.35, 0.88, 1.0, 0.95)

    def _update_feed_nodes(self) -> None:
        for i, (tn, np) in enumerate(self._feed_nodes):
            if i >= len(self._feed.items):
                np.hide()
                continue
            item = self._feed.items[-(i + 1)]
            alpha = item.alpha()
            if alpha <= 0.01:
                np.hide()
                continue
            r, g, b = item.color
            tn.setText(f"> {item.text}")
            tn.setTextColor(r, g, b, alpha)
            tn.setCardColor(0.008, 0.020, 0.045, 0.42 * alpha)
            np.show()

    def _update_debug_panel(self, frame: FrameState) -> None:
        if not self.debug_visible:
            self._debug_group["root"].hide()
            return
        self._debug_group["root"].show()
        dist_txt = (
            f" {self.camera_distance:.1f}m"
            if self.camera_distance is not None and self.camera_mode in ("CHASE", "SPECTATE")
            else ""
        )
        self._debug_group["tn"].setText(
            f"FPS {self._fps.fps:5.1f} | {self._fps.frame_ms:4.1f} ms | {self.camera_mode}{dist_txt} | {frame.phase}"
        )
        self._debug_group["tn"].setTextColor(0.42, 1.0, 0.72, 0.96)

    def _update_status_and_controls(self, frame: FrameState) -> None:
        status_txt = (frame.status or "").strip()
        if status_txt:
            self._status_group["root"].show()
            self._status_group["tn"].setText(status_txt)
            upper = status_txt.upper()
            if "ANTI-CHEAT" in upper or "CAIU" in upper or "PAROU" in upper:
                self._status_group["tn"].setTextColor(1.0, 0.45, 0.35, 1.0)
                self._status_group["border"].setColorScale(1.0, 0.35, 0.25, 0.90)
            elif "ELIMINADO" in upper:
                self._status_group["tn"].setTextColor(1.0, 0.80, 0.32, 1.0)
                self._status_group["border"].setColorScale(1.0, 0.70, 0.20, 0.85)
            else:
                self._status_group["tn"].setTextColor(0.88, 0.96, 1.0, 1.0)
                self._status_group["border"].setColorScale(0.20, 0.65, 0.95, 0.78)
        else:
            self._status_group["root"].hide()

        my_alive = True
        if frame.my_pid is not None and frame.my_pid in frame.bikes:
            my_alive = bool(frame.bikes[frame.my_pid].alive)
        ctrl_txt = controls_hint_text(frame.phase, self.camera_mode, my_alive=my_alive)
        if ctrl_txt != self._last_controls_txt:
            self._last_controls_txt = ctrl_txt
            self._controls_tn.setText(ctrl_txt)
            self._sync_controls_pill_width(self._last_aspect or DEFAULT_ASPECT)

    def _sync_controls_pill_width(self, aspect: float) -> None:
        if not self._controls_group or self._controls_tn is None:
            return
        max_hw = max(0.42, float(aspect) - 0.06)
        txt_w = max(0.0, float(self._controls_tn.getRight()) - float(self._controls_tn.getLeft()))
        if txt_w > 0.01:
            half_w = min(max_hw, max(0.36, 0.5 * txt_w * 0.026 + 0.055))
        else:
            half_w = min(max_hw, 0.56)
        self._controls_group["bg"].setScale(half_w, 1.0, 1.0)
        self._controls_group["border"].setScale(half_w, 1.0, 1.0)

    def _update_powerup_buttons(self, frame: FrameState) -> None:
        if not self._power_buttons:
            return
        status_txt = (frame.status or "").strip()
        my_alive = (
            frame.my_pid is not None
            and frame.my_pid in frame.bikes
            and bool(frame.bikes[frame.my_pid].alive)
        )
        if frame.phase != PHASE_PLAYING or not my_alive or bool(status_txt):
            for pb in self._power_buttons:
                pb["root"].hide()
            return
        buttons = format_powerup_buttons(frame)
        pulse = 0.72 + 0.28 * math.sin(self._anim_t * 10.0)
        for pb, info in zip(self._power_buttons, buttons):
            r, g, b = info["color"]
            pb["root"].show()
            pb["key_tn"].setText(info["key"])
            pb["name_tn"].setText(info["label"])
            pb["state_tn"].setText(info["state_text"])
            if info["active"]:
                pb["bg"].setColor(0.03 + 0.14 * r, 0.04 + 0.14 * g, 0.06 + 0.14 * b, 0.72)
                pb["border"].setColorScale(r, g, b, min(1.0, 0.75 + 0.25 * pulse))
                pb["key_bg"].setColor(r, g, b, 0.92)
                pb["key_tn"].setTextColor(0.04, 0.06, 0.10, 1.0)
                pb["name_tn"].setTextColor(1.0, 1.0, 1.0, 1.0)
                pb["state_tn"].setTextColor(0.35 + 0.65 * r, 0.35 + 0.65 * g, 0.35 + 0.65 * b, 1.0)
            elif info["ready"]:
                pb["bg"].setColor(0.012 + 0.06 * r, 0.020 + 0.06 * g, 0.040 + 0.06 * b, 0.58)
                pb["border"].setColorScale(r, g, b, 0.85)
                pb["key_bg"].setColor(0.08 + 0.36 * r, 0.10 + 0.36 * g, 0.14 + 0.36 * b, 0.92)
                pb["key_tn"].setTextColor(0.96, 0.98, 1.0, 1.0)
                pb["name_tn"].setTextColor(0.94, 0.97, 1.0, 0.98)
                pb["state_tn"].setTextColor(0.32 + 0.68 * r, 0.32 + 0.68 * g, 0.32 + 0.68 * b, 0.98)
            else:
                pb["bg"].setColor(0.008, 0.014, 0.028, 0.36)
                pb["border"].setColorScale(0.32, 0.42, 0.54, 0.32)
                pb["key_bg"].setColor(0.09, 0.13, 0.19, 0.65)
                pb["key_tn"].setTextColor(0.56, 0.64, 0.74, 0.72)
                pb["name_tn"].setTextColor(0.58, 0.66, 0.76, 0.68)
                pb["state_tn"].setTextColor(0.48, 0.54, 0.62, 0.62)

    def _update_countdown(self, frame: FrameState, dt: float) -> None:
        txt = format_countdown_text(frame.phase, frame.countdown_s, self._go_timer)
        if not txt:
            self._countdown_np.hide()
            self._prev_countdown_digit = ""
            return

        if txt != self._prev_countdown_digit:
            self._prev_countdown_digit = txt
            self._countdown_pop_timer = 0.25
        elif self._countdown_pop_timer > 0.0:
            self._countdown_pop_timer = max(0.0, self._countdown_pop_timer - max(0.0, dt))

        pop = 1.0 + 0.22 * (self._countdown_pop_timer / 0.25)
        self._countdown_np.setScale(0.24 * pop)
        self._countdown_tn.setText(txt)

        if txt == "VAI!":
            alpha = 1.0
            if frame.phase == PHASE_PLAYING and GO_FLASH_S > 0.0:
                alpha = max(0.0, min(1.0, self._go_timer / (GO_FLASH_S * 0.5)))
            self._countdown_tn.setTextColor(0.35, 1.0, 0.55, alpha)
        else:
            self._countdown_tn.setTextColor(0.0, 0.95, 1.0, 0.98)
        self._countdown_np.show()

    def _update_end_overlay(self, frame: FrameState) -> None:
        if frame.phase != PHASE_ENDED or not frame.result:
            self._end_group["root"].hide()
            return

        titulo, subtitulo = format_result_texts(
            frame.result, frame.my_pid, frame.names, frame.confirming
        )
        is_dict = isinstance(frame.result, dict)
        winner = frame.result.get("winner") if is_dict else None
        if winner is not None:
            r, g, b = player_color(winner)
        elif is_dict and frame.result.get("result") == "DRAW":
            r, g, b = (1.0, 0.72, 0.20)
        else:
            r, g, b = (0.0, 0.9, 1.0)

        vivos = sum(1 for b_st in frame.bikes.values() if b_st.alive)
        total = len(frame.bikes)
        info_txt = f"Ciclo final: {frame.tick}  •  Sobreviventes: {vivos}/{total}"

        self._end_group["title_tn"].setText(titulo)
        self._end_group["title_tn"].setTextColor(0.35 + 0.65 * r, 0.35 + 0.65 * g, 0.35 + 0.65 * b, 1.0)
        self._end_group["info_tn"].setText(info_txt)
        self._end_group["info_tn"].setTextColor(0.82, 0.90, 0.98, 0.95)
        self._end_group["sub_tn"].setText(subtitulo)
        if frame.confirming:
            self._end_group["sub_tn"].setTextColor(1.0, 0.80, 0.32, 0.98)
        else:
            self._end_group["sub_tn"].setTextColor(0.45, 0.95, 1.0, 0.98)
        self._end_group["border"].setColorScale(r, g, b, 0.95)
        self._end_group["root"].show()

    def update(
        self,
        frame: FrameState,
        dt: float = 0.0,
        camera_mode: str | None = None,
    ) -> None:
        """Atualiza textos e elementos de interface a partir do `FrameState`."""
        if camera_mode is not None:
            self.set_camera_mode(camera_mode)

        step_dt = max(0.0, float(dt))
        self._anim_t += step_dt
        self._fps.update(step_dt)
        self._process_events(frame, step_dt)

        if self._root is None:
            return

        aspect = self._get_aspect_ratio()
        num_players = max(1, min(4, len(frame.bikes) or 4))
        if (
            self._last_aspect is None
            or abs(aspect - self._last_aspect) > 1e-4
            or num_players != self._last_player_count
        ):
            self._apply_layout(aspect, num_players)

        self._update_scoreboard(frame)
        self._update_badge(frame)
        self._update_feed_nodes()
        self._update_debug_panel(frame)
        self._update_status_and_controls(frame)
        self._update_powerup_buttons(frame)
        self._update_countdown(frame, step_dt)
        self._update_end_overlay(frame)
        self._update_minimap(frame)

    def _update_minimap(self, frame: FrameState) -> None:
        if not self._minimap:
            return
        w, h = int(getattr(frame, "width", 0) or 0), int(getattr(frame, "height", 0) or 0)
        if w <= 0 or h <= 0:
            self._minimap["root"].hide()
            return
        self._minimap["root"].show()
        tex = self._minimap["tex"]
        if (w, h) != self._minimap_dims:
            from panda3d.core import Texture
            obs = set()
            portals = {}
            if w == 200 and h == 140:
                from common.game_logic import gerar_obstaculos_mapa2, gerar_portais_mapa2
                obs = gerar_obstaculos_mapa2(w, h)
                portals = gerar_portais_mapa2(w, h)
            self._minimap_base = build_minimap_base_rgba(w, h, obs, portals)
            self._minimap_dims = (w, h)
            self._minimap_last_tick = -1
            tex_w, tex_h = minimap_texture_dims(w, h)
            tex.setup2dTexture(tex_w, tex_h, Texture.TUnsignedByte, Texture.FRgba)

        bullets = getattr(frame, "bullets", None) or ()
        powerups = getattr(frame, "powerups", None) or {}
        sig = (frame.tick, len(bullets), len(powerups))
        if sig == self._minimap_last_tick:
            return
        self._minimap_last_tick = sig
        rgba = render_minimap_rgba(
            w,
            h,
            self._minimap_base,
            getattr(frame, "cells", None),
            getattr(frame, "bikes", None),
            getattr(frame, "my_pid", None),
            powerups=powerups,
            bullets=bullets,
        )
        tex.setRamImage(bytes(rgba))

    def destroy(self) -> None:
        """Remove os nós de HUD da árvore 2D do Panda3D."""
        if self._root is not None:
            self._root.removeNode()
            self._root = None
        self._cards.clear()
        self._badge.clear()
        self._feed_nodes.clear()
        self._debug_group.clear()
        self._status_group.clear()
        self._power_buttons.clear()
        self._end_group.clear()
        self._minimap.clear()


__all__ = [
    "HUD_BOTTOM_BAND_MAX_Z",
    "HUD_TOP_BAND_MIN_Z",
    "EventFeed",
    "FeedItem",
    "FpsTracker",
    "Hud",
    "build_minimap_base_rgba",
    "compute_hud_layout",
    "controls_hint_text",
    "format_countdown_text",
    "format_powerup_buttons",
    "format_reason_text",
    "format_result_texts",
    "format_short_reason",
    "render_minimap_rgba",
    "truncate_name",
]
