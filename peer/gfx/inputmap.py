"""Mapeamento puro de teclado e filtro anti-repetição/flood para a UI 3D (Agente 5).

Este módulo é puro (não importa Panda3D) para permitir testes completos em
CPU sem servidor gráfico. Converte eventos do Panda3D em comandos de direção
do DualNode (`U`/`D`/`L`/`R`), saída (`QUIT`), confirmação na tela final (`ANY`)
e ações locais de interface (`TOGGLE_CAMERA`, `SPECTATE_NEXT`, `TOGGLE_DEBUG`,
`TOGGLE_MUTE`).
"""

from collections import deque
import time

from peer.gfx.palette import OPPOSITE_DIR

# Teclas de movimentação absoluta no modo OVERVIEW
_KEY_DIRS: dict[str, str] = {
    "arrow_up": "U",
    "w": "U",
    "arrow_down": "D",
    "s": "D",
    "arrow_left": "L",
    "a": "L",
    "arrow_right": "R",
    "d": "R",
}

# Conversão de giro relativo (usada nos modos CHASE e FIRST_PERSON)
_CCW_RING: tuple[str, ...] = ("U", "L", "D", "R")
_REL_OFFSET: dict[str, int] = {"U": 0, "L": 1, "D": 2, "R": 3}

# Teclas de saída da partida
_QUIT_KEYS = frozenset({"q", "escape"})

# Teclas de disparo de bala e ativação de superpoderes guardados
_FIRE_KEYS = frozenset({"space", "f"})
_SPEED_KEYS = frozenset({"e"})
_GHOST_KEYS = frozenset({"r"})

# Ações locais tratadas dentro do processo do renderizador (não vão para a rede)
UI_ACTION_KEYS: dict[str, str] = {
    "c": "TOGGLE_CAMERA",
    "v": "TOGGLE_FIRST_PERSON",
    "tab": "SPECTATE_NEXT",
    "f3": "TOGGLE_DEBUG",
    "m": "TOGGLE_MUTE",
}

# Ações de mouse tratadas localmente pela câmera (sem gerar tecla de jogo)
_MOUSE_ACTIONS: dict[str, str] = {
    "wheel_up": "ZOOM_IN",
    "wheel_down": "ZOOM_OUT",
    "mouse3": "RESET_LOOK",
    "mouse1": "FOCUS_LOOK",
}

# Teclas modificadoras/sistema que nunca devem gerar direção ou ANY acidental
_IGNORED_MODIFIER_KEYS = frozenset({
    "shift",
    "lshift",
    "rshift",
    "control",
    "lcontrol",
    "rcontrol",
    "alt",
    "lalt",
    "ralt",
    "meta",
    "lmeta",
    "rmeta",
    "caps_lock",
    "num_lock",
    "scroll_lock",
    "print_screen",
    "pause",
    "sys_req",
    "window-event",
})


_MODIFIER_PREFIXES = ("shift-", "control-", "alt-", "meta-")


def _normalize_event(event_name: str | None) -> tuple[str, str]:
    """Normaliza nome de evento Panda3D para `(tecla_base, tipo)`.

    `tipo` é um de `'down'`, `'up'`, `'repeat'` ou `'ignore'`.
    Remove prefixos de modificadores (`shift-`, `control-`, `alt-`, `meta-`).
    """
    if not event_name:
        return "", "ignore"
    nome = str(event_name).strip().lower()
    if not nome:
        return "", "ignore"
    kind = "down"
    if nome.endswith("-repeat"):
        nome = nome[:-7]
        kind = "repeat"
    elif nome.endswith("-up"):
        nome = nome[:-3]
        kind = "up"
    mudou = True
    while mudou:
        mudou = False
        for pref in _MODIFIER_PREFIXES:
            if nome.startswith(pref):
                nome = nome[len(pref):]
                mudou = True
    if not nome:
        return "", "ignore"
    if nome.startswith("mouse") or nome.startswith("wheel_"):
        return nome, "ignore"
    return nome, kind


def fire_key_base(event_name: str | None) -> str | None:
    """Retorna a tecla base de disparo (`'space'` ou `'f'`) para down/up/repeat, ou None."""
    base, kind = _normalize_event(event_name)
    if kind in ("down", "up", "repeat") and base in _FIRE_KEYS:
        return base
    return None


def map_ui_action(event_name: str | None) -> str | None:
    """Mapeia atalhos locais do renderizador (`C`, `V`, `TAB`, `F3`, `M`).

    Retorna `'TOGGLE_CAMERA' | 'TOGGLE_FIRST_PERSON' | 'SPECTATE_NEXT' | 'TOGGLE_DEBUG' | 'TOGGLE_MUTE' | None`.
    Ignora eventos de soltura (`*-up`) e repetição automática (`*-repeat`).
    """
    base, kind = _normalize_event(event_name)
    if kind != "down":
        return None
    return UI_ACTION_KEYS.get(base)


def map_mouse_action(event_name: str | None) -> str | None:
    """Mapeia eventos de roda/botões do mouse em ações locais da câmera.

    Retorna `'ZOOM_IN' | 'ZOOM_OUT' | 'RESET_LOOK' | 'FOCUS_LOOK' | None`.
    Ignora eventos de soltura (`*-up`) e repetição (`*-repeat`).
    """
    if not event_name:
        return None
    nome = str(event_name).strip().lower()
    if not nome or nome.endswith("-up") or nome.endswith("-repeat"):
        return None
    mudou = True
    while mudou:
        mudou = False
        for pref in _MODIFIER_PREFIXES:
            if nome.startswith(pref):
                nome = nome[len(pref):]
                mudou = True
    return _MOUSE_ACTIONS.get(nome)


def map_key(
    event_name: str,
    my_dir: str | None = None,
    camera_mode: str = "OVERVIEW",
    view_yaw_offset_deg: float = 0.0,
) -> str | None:
    """Converte um evento de tecla do Panda3D em `'U'|'D'|'L'|'R'|'QUIT'|'ANY'|None`.

    Regras principais:
    - Ignora soltura (`*-up`), repetição automática (`*-repeat`), cliques/roda do
      mouse, modificadores puros (Shift/Ctrl/Alt) e atalhos locais da UI (`C`,
      `V`, `TAB`, `F3`, `M` — tratados por `map_ui_action`, evitando `ANY` indevido).
    - `Q` e `Esc` devolvem `'QUIT'`.
    - `Espaço`/`F` devolvem `'FIRE'`, `E` devolve `'USE_SPEED'`, `R` devolve `'USE_GHOST'`.
    - No modo `CHASE` (considerando `view_yaw_offset_deg` do mouse-look) e em
      `FIRST_PERSON` (relativo ao guidão), `WASD`/setas giram em relação à
      orientação atual da visão, bloqueando inversão de 180 graus (`None`).
    - Em qualquer modo, se `my_dir` for conhecido, nunca solicita inversão de
      180 graus (devolve `None`).
    - Qualquer outra tecla comum devolve `'ANY'` (usado por `wait_key()`).
    """
    base, kind = _normalize_event(event_name)
    if kind != "down" or not base:
        return None
    if base in _IGNORED_MODIFIER_KEYS or base in UI_ACTION_KEYS:
        return None
    if base in _QUIT_KEYS:
        return "QUIT"
    if base in _FIRE_KEYS:
        return "FIRE"
    if base in _SPEED_KEYS:
        return "USE_SPEED"
    if base in _GHOST_KEYS:
        return "USE_GHOST"

    raw_dir = _KEY_DIRS.get(base)
    if raw_dir is not None:
        cam = str(camera_mode or "OVERVIEW").strip().upper()
        cur_dir = my_dir.strip().upper() if isinstance(my_dir, str) else None
        if cur_dir not in OPPOSITE_DIR:
            cur_dir = None

        if cam in ("CHASE", "FIRST_PERSON") and cur_dir is not None:
            quad = int(round(float(view_yaw_offset_deg) / 90.0)) % 4 if cam == "CHASE" else 0
            base_idx = _CCW_RING.index(cur_dir)
            desired = _CCW_RING[(base_idx + quad + _REL_OFFSET[raw_dir]) % 4]
            if desired == OPPOSITE_DIR[cur_dir]:
                return None
            return desired

        if cur_dir is not None and raw_dir == OPPOSITE_DIR[cur_dir]:
            return None
        return raw_dir

    return "ANY"


class InputFilter:
    """Filtro anti-repetição e anti-flood para eventos de teclado no renderizador.

    Garante que:
    1. Eventos `*-repeat` sejam sempre descartados.
    2. Uma tecla mantida pressionada não dispare novamente antes de `on_button_up`
       (ou evento `*-up`).
    3. Oscilações ou rajadas artificiais não excedam o limite de taxa configurado.
    """

    def __init__(
        self,
        same_key_cooldown_s: float = 0.04,
        window_s: float = 0.25,
        max_events: int = 10,
        track_held: bool = True,
    ) -> None:
        self.same_key_cooldown_s = max(0.0, float(same_key_cooldown_s))
        self.window_s = max(0.01, float(window_s))
        self.max_events = max(1, int(max_events))
        self.track_held = bool(track_held)
        self._held: set[str] = set()
        self._last_key_time: dict[str, float] = {}
        self._recent_timestamps: deque[float] = deque()

    def reset(self) -> None:
        """Limpa todo o estado de teclas pressionadas e histórico recente."""
        self._held.clear()
        self._last_key_time.clear()
        self._recent_timestamps.clear()

    def on_button_up(self, event_name: str | None) -> None:
        """Registra a soltura de uma tecla (aceita `'w'` ou `'w-up'`)."""
        base, kind = _normalize_event(event_name)
        if base and kind in ("down", "up"):
            self._held.discard(base)

    def is_held(self, event_name: str | None) -> bool:
        """Indica se a tecla base está atualmente marcada como pressionada."""
        base, _ = _normalize_event(event_name)
        return base in self._held

    def accept_event(self, event_name: str | None, now: float | None = None) -> bool:
        """Valida se o evento deve ser aceito ou filtrado como repetição/flood."""
        base, kind = _normalize_event(event_name)
        if kind == "up":
            if base:
                self._held.discard(base)
            return False
        if kind != "down" or not base or base in _IGNORED_MODIFIER_KEYS:
            return False
        if self.track_held and base in self._held:
            return False

        agora = time.monotonic() if now is None else float(now)
        ultimo = self._last_key_time.get(base)
        if ultimo is not None and (agora - ultimo) < self.same_key_cooldown_s:
            return False

        limite = agora - self.window_s
        while self._recent_timestamps and self._recent_timestamps[0] < limite:
            self._recent_timestamps.popleft()
        if len(self._recent_timestamps) >= self.max_events:
            return False

        if self.track_held:
            self._held.add(base)
        self._last_key_time[base] = agora
        self._recent_timestamps.append(agora)
        return True

    def process_event(
        self,
        event_name: str | None,
        my_dir: str | None = None,
        camera_mode: str = "OVERVIEW",
        now: float | None = None,
        view_yaw_offset_deg: float = 0.0,
    ) -> tuple[str | None, str | None]:
        """Processa um evento retornando `(comando_jogo, acao_ui)` já filtrados."""
        if not self.accept_event(event_name, now=now):
            return (None, None)
        ui_action = map_ui_action(event_name)
        if ui_action is not None:
            return (None, ui_action)
        cmd = map_key(
            event_name,
            my_dir=my_dir,
            camera_mode=camera_mode,
            view_yaw_offset_deg=view_yaw_offset_deg,
        )
        return (cmd, None)


__all__ = [
    "InputFilter",
    "UI_ACTION_KEYS",
    "fire_key_base",
    "map_key",
    "map_mouse_action",
    "map_ui_action",
]
