"""HUD 2D responsivo sobreposto à janela 3D do DualNode (Agente 5).

Separa layout, formatação de textos, feed de eventos temporizado e rastreador
de FPS em funções/classes puras (sem importar Panda3D no topo) para permitir
testes unitários sem GPU. Na janela Panda3D usa apenas `aspect2d`, `TextNode`,
`CardMaker` e `LineSegs` (sem assets externos).
"""

from dataclasses import dataclass
import logging
import math

from peer.gfx.palette import REASON_LABELS, player_color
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
}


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
        return "TAB: trocar moto  |  C: Overview  |  F3: debug  |  Q/Esc: sair"
    if cam == "CHASE":
        return "A/D ou Esq/Dir: girar  |  C: Overview  |  F3: debug  |  Q/Esc: sair"
    return "WASD / Setas: mover  |  C: Chase  |  F3: debug  |  Q/Esc: sair"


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

    # Feed de eventos na faixa logo abaixo dos cartões, ainda acima de 0.68
    feed_positions = [
        (-asp + margin_x, 0.805),
        (-asp + margin_x, 0.748),
    ]

    # Painel F3 no canto superior direito, abaixo do badge e acima de 0.68
    dbg_w = min(0.86, asp * 0.56)
    debug_box = (asp - margin_x - dbg_w, asp - margin_x, 0.710, 0.816)
    debug_text_pos = (asp - margin_x - 0.02, 0.753)

    # Barra inferior abaixo de -0.82
    status_pos = (0.0, -0.882)
    status_pill_half_w = min(asp - margin_x, 1.35)
    controls_pos = (0.0, -0.955)

    # Sobreposições centrais (contagem e tela final)
    end_half_w = min(0.82, asp * 0.62)
    end_box = (-end_half_w, end_half_w, -0.24, 0.28)

    return {
        "aspect": asp,
        "cards": cards,
        "badge": (badge_x0, badge_x1, top_z0, top_z1),
        "feed_positions": feed_positions,
        "debug_box": debug_box,
        "debug_text_pos": debug_text_pos,
        "status_pos": status_pos,
        "status_pill_half_w": status_pill_half_w,
        "controls_pos": controls_pos,
        "countdown_pos": (0.0, 0.02),
        "end_box": end_box,
    }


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

        self._feed = EventFeed()
        self._fps = FpsTracker()
        self._go_timer = 0.0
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
        self._controls_tn = None
        self._controls_np = None
        self._last_controls_txt: str = ""
        self._countdown_tn = None
        self._countdown_np = None
        self._end_group: dict = {}

        if getattr(self.base, "aspect2d", None) is not None:
            self._build_nodes()
            self._apply_layout(self._get_aspect_ratio(), 4)

    def toggle_debug(self) -> bool:
        """Liga ou desliga o painel de depuração (`F3`)."""
        self.debug_visible = not self.debug_visible
        return self.debug_visible

    def set_camera_mode(self, mode: str) -> None:
        """Atualiza o modo de câmera exibido no badge e na barra de controles."""
        if mode:
            self.camera_mode = str(mode).upper()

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
            c_grp, "hud_controls", "center", 0.029, 12, font=hud_font
        )
        self._controls_tn.setTextColor(0.76, 0.88, 0.96, 0.78)
        self._controls_group = {"root": c_grp, "bg": c_bg, "border": c_bd}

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

        sx, sz = lay["status_pos"]
        self._status_group["root"].setPos(sx, 0.0, sz)
        self._status_group["bg"].setScale(lay["status_pill_half_w"], 1.0, 1.0)
        self._status_group["border"].setScale(lay["status_pill_half_w"], 1.0, 1.0)
        self._status_group["np"].setPos(0.0, 0.0, -0.012)

        cx, cz = lay["controls_pos"]
        self._controls_group["root"].setPos(cx, 0.0, cz + 0.010)
        self._controls_np.setPos(0.0, 0.0, -0.010)
        self._sync_controls_pill_width(lay["aspect"])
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
            if cam_display == "CHASE":
                cam_display = "SPECTATE"
        self._badge["cam_tn"].setText(f"CAM: {cam_display}")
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
        self._debug_group["tn"].setText(
            f"FPS {self._fps.fps:5.1f} | {self._fps.frame_ms:4.1f} ms | {self.camera_mode} | {frame.phase}"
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
            half_w = min(max_hw, max(0.32, 0.5 * txt_w * 0.030 + 0.055))
        else:
            half_w = min(max_hw, 0.56)
        self._controls_group["bg"].setScale(half_w, 1.0, 1.0)
        self._controls_group["border"].setScale(half_w, 1.0, 1.0)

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
        self._update_countdown(frame, step_dt)
        self._update_end_overlay(frame)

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
        self._end_group.clear()


class Minimap:
    """Minimapa tático top-down em tempo real via textura dinâmica (PNMImage/Texture).
    
    Renderiza em uma textura unica atualizada por frame:
    - Planta estatica do mapa (silhueta, paredes, pilares) - cacheada
    - Rastros dos jogadores (cores neon) - atualizado por frame
    - Posicoes/direcoes das motos - atualizado por frame
    - Seta/chevron indicando direcao do jogador local
    """

    def __init__(self, base, scene, size: int = 200, quality: str = "medium") -> None:
        self.base = base
        self.scene = scene
        self.size = max(128, min(512, int(size)))
        self.quality = quality
        self._root = None
        self._card_np = None
        self._texture = None
        self._pnm_image = None
        self._static_cache = None  # cache da planta estatica (paredes/pilares)
        self._static_dirty = True
        self._world_to_uv = None  # funcao de conversao mundo -> UV [0,1]
        self._uv_to_tex = None    # escala para coordenadas de textura
        self._local_pid = None
        
        if base is not None and getattr(base, "aspect2d", None) is not None:
            self._build_nodes()

    def _build_nodes(self) -> None:
        from panda3d.core import (
            CardMaker, PNMImage, Texture, TransparencyAttrib, NodePath
        )
        
        self._root = self.base.aspect2d.attachNewNode("hud_minimap_root")
        # Posicao no canto superior direito (area segura do HUD)
        # Sera ajustado em update() via compute_hud_layout
        self._root.setBin("fixed", 30)
        
        # Cria PNMImage para textura dinamica
        self._pnm_image = PNMImage(self.size, self.size, 4)
        # fill so aceita grayscale ou RGB; para RGBA preenchemos canal a canal
        for y in range(self.size):
            for x in range(self.size):
                self._pnm_image.setXelA(x, y, 0.006, 0.014, 0.028, 0.92)
        
        self._texture = Texture("hud_minimap_tex")
        self._texture.load(self._pnm_image)
        self._texture.setMinfilter(Texture.FT_linear)
        self._texture.setMagfilter(Texture.FT_linear)
        self._texture.setWrapU(Texture.WM_clamp)
        self._texture.setWrapV(Texture.WM_clamp)
        
        # Card para exibir a textura
        cm = CardMaker("hud_minimap_card")
        cm.setFrame(-1, 1, -1, 1)
        card_np = self._root.attachNewNode(cm.generate())
        card_np.setTexture(self._texture)
        card_np.setTransparency(TransparencyAttrib.M_alpha)
        card_np.setBin("fixed", 31)
        self._card_np = card_np
        
        # Borda do minimapa
        from panda3d.core import LineSegs
        border = LineSegs("hud_minimap_border")
        border.setThickness(2.0)
        border.setColor(0.04, 0.82, 1.0, 0.6)
        hw = 1.0
        border.moveTo(-hw, 0, -hw)
        border.drawTo(hw, 0, -hw)
        border.drawTo(hw, 0, hw)
        border.drawTo(-hw, 0, hw)
        border.drawTo(-hw, 0, -hw)
        border_np = self._root.attachNewNode(border.create())
        border_np.setBin("fixed", 32)
        border_np.setTransparency(TransparencyAttrib.M_alpha)

    def set_local_pid(self, pid: int | None) -> None:
        """Define o PID do jogador local para destacar sua seta."""
        self._local_pid = pid

    def _compute_world_to_uv(self) -> None:
        """Calcula conversao de coordenadas mundo -> UV [0,1] na textura."""
        if self.scene is None:
            return
        # Arena bounds em mundo
        half_w = self.scene.width * self.scene._cell_size * 0.5 if hasattr(self.scene, '_cell_size') else 35.0
        half_h = self.scene.height * self.scene._cell_size * 0.5 if hasattr(self.scene, '_cell_size') else 25.0
        # Usa bounds da cena se disponivel
        if hasattr(self.scene, 'bounds'):
            try:
                b = self.scene.bounds()
                min_x, max_x, min_y, max_y = float(b[0]), float(b[1]), float(b[2]), float(b[3])
            except Exception:
                min_x, max_x, min_y, max_y = -half_w, half_w, -half_h, half_h
        else:
            min_x, max_x, min_y, max_y = -half_w, half_w, -half_h, half_h
        
        world_w = max_x - min_x
        world_h = max_y - min_y
        # Adiciona margem de 10%
        margin = 0.1
        world_w *= (1 + 2 * margin)
        world_h *= (1 + 2 * margin)
        center_x = (min_x + max_x) * 0.5
        center_y = (min_y + max_y) * 0.5
        min_x = center_x - world_w * 0.5
        max_x = center_x + world_w * 0.5
        min_y = center_y - world_h * 0.5
        max_y = center_y + world_h * 0.5
        
        def world_to_uv(wx: float, wy: float) -> tuple[float, float]:
            u = (wx - min_x) / (max_x - min_x)
            v = 1.0 - (wy - min_y) / (max_y - min_y)  # Inverte Y para top-down
            return (max(0.0, min(1.0, u)), max(0.0, min(1.0, v)))
        
        self._world_to_uv = world_to_uv
        self._tex_min_x, self._tex_max_x = min_x, max_x
        self._tex_min_y, self._tex_max_y = min_y, max_y

    def _draw_static_map(self) -> None:
        """Desenha a planta estatica do mapa (paredes, pilares) no cache."""
        from panda3d.core import PNMImage
        if self._static_cache is not None and not self._static_dirty:
            return
        if self._world_to_uv is None:
            self._compute_world_to_uv()
        
        # Cria nova imagem para o cache estatico
        self._static_cache = PNMImage(self.size, self.size, 4)
        for y in range(self.size):
            for x in range(self.size):
                self._static_cache.setXelA(x, y, 0, 0, 0, 0)
        
        if self.scene is None:
            return
            
        # Cores
        wall_col = (0.10, 0.20, 0.30, 0.9)
        pillar_col = (0.04, 0.55, 0.72, 0.95)
        grid_col = (0.04, 0.25, 0.40, 0.25)
        
        # Desenha grade de fundo suave
        step = max(1, self.size // 20)
        for i in range(0, self.size, step):
            for j in range(0, self.size, step):
                if (i + j) % (step * 2) == 0:
                    self._static_cache.setXelA(i, j, *grid_col)
        
        # Desenha obstaculos (paredes e pilares)
        for (gx, gy) in self.scene.obstacles:
            wx, wy = self.scene.grid_to_world(gx, gy)
            u, v = self._world_to_uv(wx, wy)
            px = int(u * (self.size - 1))
            py = int(v * (self.size - 1))
            # Verifica se e borda (parede externa) ou pilar interno
            is_boundary = (gx <= 2 or gx >= self.scene.width - 3 or 
                          gy <= 2 or gy >= self.scene.height - 3)
            col = wall_col if is_boundary else pillar_col
            # Desenha quadrado 2x2 para cada celula
            for dx in range(2):
                for dy in range(2):
                    x = max(0, min(self.size - 1, px + dx))
                    y = max(0, min(self.size - 1, py + dy))
                    self._static_cache.setXelA(x, y, *col)
        
        self._static_dirty = False

    def update(self, frame: FrameState, dt: float) -> None:
        """Atualiza o minimapa com rastros e posicoes atuais."""
        from panda3d.core import PNMImage
        if self._root is None or self._card_np is None:
            return
        
        if self._world_to_uv is None:
            self._compute_world_to_uv()
        
        # Desenha planta estatica se necessario
        self._draw_static_map()
        
        # Copia cache estatico para imagem de trabalho
        work_img = PNMImage(self._static_cache)
        
        # Cores dos rastros por jogador
        trail_colors = {}
        for pid in frame.bikes:
            r, g, b = player_color(pid)
            trail_colors[pid] = (r, g, b, 0.85)
        
        # Desenha rastros (trails) - usa frame.cells que contem todas as celulas de rastro
        for (gx, gy), pid in frame.cells.items():
            if pid in trail_colors:
                wx, wy = self.scene.grid_to_world(gx, gy)
                u, v = self._world_to_uv(wx, wy)
                px = int(u * (self.size - 1))
                py = int(v * (self.size - 1))
                r, g, b, a = trail_colors[pid]
                # Desenha ponto do rastro (1-2 pixels)
                for dx in range(2):
                    for dy in range(2):
                        x = max(0, min(self.size - 1, px + dx))
                        y = max(0, min(self.size - 1, py + dy))
                        # Blend com cor existente
                        cr, cg, cb, ca = work_img.getXelA(x, y)
                        na = min(1.0, ca + a * 0.6)
                        nr = (cr * ca + r * a * 0.6) / max(0.001, na)
                        ng = (cg * ca + g * a * 0.6) / max(0.001, na)
                        nb = (cb * ca + b * a * 0.6) / max(0.001, na)
                        work_img.setXelA(x, y, nr, ng, nb, na)
        
        # Desenha motos oponentes
        for pid, bike in frame.bikes.items():
            if not bike.alive:
                continue
            wx, wy = self.scene.grid_to_world(bike.cell[0], bike.cell[1])
            u, v = self._world_to_uv(wx, wy)
            px = int(u * (self.size - 1))
            py = int(v * (self.size - 1))
            r, g, b = player_color(pid)
            # Desenha quadrado 3x3 para moto
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    x = max(0, min(self.size - 1, px + dx))
                    y = max(0, min(self.size - 1, py + dy))
                    work_img.setXelA(x, y, r, g, b, 0.95)
        
        # Desenha seta/chevron do jogador local (maior e brilhante)
        if self._local_pid is not None and self._local_pid in frame.bikes:
            bike = frame.bikes[self._local_pid]
            if bike.alive:
                wx, wy = self.scene.grid_to_world(bike.cell[0], bike.cell[1])
                u, v = self._world_to_uv(wx, wy)
                px = int(u * (self.size - 1))
                py = int(v * (self.size - 1))
                r, g, b = player_color(self._local_pid)
                # Desenha seta direcional (chevron)
                dir_vec = {
                    "U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)
                }.get(bike.dir, (0, 0))
                # Corpo da moto (4x4)
                for dx in range(-2, 3):
                    for dy in range(-2, 3):
                        x = max(0, min(self.size - 1, px + dx))
                        y = max(0, min(self.size - 1, py + dy))
                        work_img.setXelA(x, y, min(1.0, r + 0.3), min(1.0, g + 0.3), min(1.0, b + 0.3), 1.0)
                # Ponta da seta (indicador de direcao)
                tx, ty = px + dir_vec[0] * 3, py + dir_vec[1] * 3
                tx = max(0, min(self.size - 1, tx))
                ty = max(0, min(self.size - 1, ty))
                work_img.setXelA(tx, ty, 1.0, 1.0, 1.0, 1.0)
        
        # Atualiza textura na GPU
        self._pnm_image.copyFrom(work_img)
        self._texture.load(self._pnm_image)

    def set_scale_and_pos(self, scale: float, x: float, y: float) -> None:
        """Ajusta escala e posicao do minimapa no HUD."""
        if self._root is not None:
            self._root.setScale(scale)
            self._root.setPos(x, 0, y)

    def destroy(self) -> None:
        if self._root is not None:
            self._root.removeNode()
            self._root = None
        self._card_np = None
        self._texture = None
        self._pnm_image = None
        self._static_cache = None


__all__ = [
    "HUD_BOTTOM_BAND_MAX_Z",
    "HUD_TOP_BAND_MIN_Z",
    "EventFeed",
    "FeedItem",
    "FpsTracker",
    "Hud",
    "Minimap",
    "compute_hud_layout",
    "controls_hint_text",
    "format_countdown_text",
    "format_reason_text",
    "format_result_texts",
    "format_short_reason",
    "truncate_name",
]
