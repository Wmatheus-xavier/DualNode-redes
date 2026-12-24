"""
Interface em terminal do DualNode.
Este arquivo cuida SOMENTE da parte visual. Nao ha nenhum codigo de rede aqui.

Como usar na parte de rede:
    view = GameView(my_pid=1, names={0: "Alice", 1: "Bob", 2: "Carol"})
    view.load_welcome(welcome["state"])          # ao receber WELCOME
    ...
    view.apply_record(rec)                       # para cada registro de ciclo do TICK
    ...
    with TerminalUI() as ui:
        while view.result is None:
            key = ui.poll_input()                # 'U','D','L','R','QUIT' ou None
            ...                                  # (rede: enviar INPUT, receber TICK)
            ui.draw(view)
        ui.wait_key()

Menus do lobby (antes da partida) usam input()/print() simples: veja as
funcoes ask_choice, ask_text, ask_int e print_matches no final do arquivo.

Para ver a tela funcionando sem rede:  python -m peer.ui
"""

import curses
import logging
import math

from common.game_logic import (
    BULLET_PICKUP_AMMO,
    DELTA,
    INITIAL_AMMO,
    MAX_TRAIL_LENGTH_MAPA2,
    OPOSTO,
    aplicar_movimento_rastro,
    aplicar_registro,
    avaliar_celula_estatica,
    celulas_cauda_liberadas,
    gerar_boost_pads_mapa2,
    gerar_obstaculos_mapa2,
    gerar_portais_mapa2,
    gerar_powerups_arena,
    novo_estado,
    posicoes_iniciais,
    powerup_pickup_radius,
    step,
    welcome_state,
    _atualizar_powerups_e_timers,
)
import time

_log = logging.getLogger("dualnode.ui")

# ---------------------------------------------------------------- constantes

KEYMAP = {
    curses.KEY_UP: "U", ord("w"): "U", ord("W"): "U",
    curses.KEY_DOWN: "D", ord("s"): "D", ord("S"): "D",
    curses.KEY_LEFT: "L", ord("a"): "L", ord("A"): "L",
    curses.KEY_RIGHT: "R", ord("d"): "R", ord("D"): "R",
}
FIRE_KEYS = (ord(" "), ord("f"), ord("F"))
SPEED_KEYS = (ord("e"), ord("E"))
GHOST_KEYS = (ord("r"), ord("R"))
QUIT_KEYS = (ord("q"), ord("Q"))

REASON_TEXT = {
    "WALL": "bateu na parede",
    "TRAIL": "bateu em um rastro",
    "HEAD": "colisao frontal",
    "DISC": "desconectou",
    "BULLET": "atingido por bala",
}

POWERUP_LABELS = {
    "BULLET": f"+{BULLET_PICKUP_AMMO} BALAS",
    "SPEED": "SUPER VELOCIDADE",
    "GHOST": "SEM COLISAO",
}
POWERUP_CHAR = {"BULLET": "B", "SPEED": "S", "GHOST": "G"}

PANEL_WIDTH = 34  # largura da coluna lateral com placar

# Viewport para mapas grandes (Mapa 2.0)
VIEWPORT_W = 78   # largura visível da arena (células)
VIEWPORT_H = 22   # altura visível da arena (linhas)


# ------------------------------------------------------------ estado visual

class GameView:
    """Copia local do estado da partida, so para desenhar na tela.

    Nao decide nada: apenas aplica o que o host publicou (WELCOME e TICK).
    """

    def __init__(self, my_pid, names):
        self.my_pid = my_pid
        self.names = dict(names)   # {pid: nome}
        self.width = 0
        self.height = 0
        self.cells = {}            # (x, y) -> pid  (rastros)
        self.heads = {}            # pid -> (x, y)  (posicao atual da moto)
        self.alive = {}            # pid -> bool
        self.tick = 0
        self.result = None         # None | {"result":"WIN","winner":pid} | {"result":"DRAW"}
        self.confirming = False    # True enquanto confirma o ack final antes de pedir tecla
        self.events = []           # textos dos ultimos acontecimentos
        self.status = ""           # mensagem livre mostrada na ultima linha
        self.observers = []        # callbacks (kind, payload) para UI externa
        self.tick_ms = 100
        self.countdown_ms = None
        self.t_welcome = None
        self.initial_dirs = {}     # pid -> direcao inicial ("U"|"D"|"L"|"R")
        self.dirs = {}             # pid -> direcao atual conhecida
        self.reasons = {}          # pid -> motivo da eliminacao
        # Mapa 2.0 features
        self.obstacles = set()     # (x, y) obstaculos solidos
        self.boost_pads = set()    # (x, y) centros dos boost pads
        self.portals = {}          # (x, y) -> (tx, ty) portais
        self.boost_timers = {}     # pid -> ticks restantes de boost
        self.portal_cooldowns = {} # pid -> ticks cooldown portal
        self.trails = {}           # pid -> [(x, y), ...] ordem FIFO
        self.max_trail_length = None
        # Super poderes (Balas, Super Velocidade, Sem Colisao)
        self.powerups = {}         # (x, y) -> "BULLET" | "SPEED" | "GHOST"
        self.powerup_respawns = {} # (x, y) -> (ticks_restantes, next_kind)
        self.speed_timers = {}     # pid -> ticks restantes de super velocidade 3x
        self.ghost_timers = {}     # pid -> ticks restantes de modo sem colisao
        self.speed_charges = {}    # pid -> cargas guardadas de super velocidade
        self.ghost_charges = {}    # pid -> cargas guardadas de modo sem colisao
        self.ammo = {}             # pid -> municao atual
        self.shoot_cooldowns = {}  # pid -> cooldown entre disparos
        self.bullets = []          # [[owner, x, y, dir, ttl], ...]
        self.bullet_hits = []      # [[owner, x, y, "WALL" | "BIKE"], ...]
        self.wraps_used = []       # [[pid, ox, oy, fx, fy], ...]

    def _notify(self, kind, payload):
        for obs in list(self.observers):
            try:
                obs(kind, payload)
            except Exception:
                _log.exception("Erro ao notificar observador de GameView (%s)", kind)

    def snapshot(self):
        """Retorna um dicionario serializavel com o estado atual para RESET."""
        players = []
        for pid in sorted(self.heads):
            x, y = self.heads[pid]
            d = self.dirs.get(pid) or self.initial_dirs.get(pid) or "R"
            players.append({"pid": pid, "x": x, "y": y, "dir": d})
        return {
            "width": self.width,
            "height": self.height,
            "tick_ms": self.tick_ms,
            "tick": self.tick,
            "players": players,
            "cells": dict(self.cells),
            "alive": dict(self.alive),
            "reasons": dict(self.reasons),
            "countdown_ms": self.countdown_ms,
            "t_welcome": self.t_welcome,
            "result": self.result,
            "obstacles": [[x, y] for (x, y) in sorted(self.obstacles)],
            "boost_pads": [[x, y] for (x, y) in sorted(self.boost_pads)],
            "portals": [[x, y, tx, ty] for (x, y), (tx, ty) in sorted(self.portals.items())],
            "boost_timers": dict(self.boost_timers),
            "portal_cooldowns": dict(self.portal_cooldowns),
            "powerups": [[x, y, k] for (x, y), k in sorted(self.powerups.items())],
            "powerup_respawns": [
                [x, y, rem, nk]
                for (x, y), (rem, nk) in sorted(self.powerup_respawns.items())
            ],
            "speed_timers": dict(self.speed_timers),
            "ghost_timers": dict(self.ghost_timers),
            "speed_charges": dict(self.speed_charges),
            "ghost_charges": dict(self.ghost_charges),
            "ammo": dict(self.ammo),
            "shoot_cooldowns": dict(self.shoot_cooldowns),
            "bullets": [[int(b[0]), int(b[1]), int(b[2]), str(b[3]), int(b[4])] for b in self.bullets],
        }

    def load_welcome(self, state):
        """state = campo 'state' da mensagem WELCOME."""
        self.width = state["width"]
        self.height = state["height"]
        tick_ms = state.get("tick_ms")
        if isinstance(tick_ms, int) and not isinstance(tick_ms, bool) and tick_ms > 0:
            self.tick_ms = tick_ms
        self.cells = {}
        self.heads = {}
        self.alive = {}
        self.initial_dirs = {}
        self.dirs = {}
        self.reasons = {}
        self.trails = {}
        self.tick = 0
        self.result = None
        self.confirming = False
        self.events = []
        for p in state["players"]:
            pid = p["pid"]
            pos = (p["x"], p["y"])
            d = p.get("dir", "R")
            self.heads[pid] = pos
            self.cells[pos] = pid
            self.trails[pid] = [pos]
            self.alive[pid] = True
            self.initial_dirs[pid] = d
            self.dirs[pid] = d
        # Mapa 2.0 features - gerados localmente de forma determinística para 200x140
        if self.width == 200 and self.height == 140:
            self.obstacles = gerar_obstaculos_mapa2(self.width, self.height)
            self.boost_pads = gerar_boost_pads_mapa2(self.width, self.height)
            self.portals = gerar_portais_mapa2(self.width, self.height)
            self.max_trail_length = MAX_TRAIL_LENGTH_MAPA2
        else:
            # Compatibilidade: arenas antigas recebem do WELCOME (se houver)
            self.obstacles = set()
            self.max_trail_length = None
            if "obstacles" in state:
                for obs in state["obstacles"]:
                    self.obstacles.add((obs[0], obs[1]))
            self.boost_pads = set()
            if "boost_pads" in state:
                for bp in state["boost_pads"]:
                    self.boost_pads.add((bp[0], bp[1]))
            self.portals = {}
            if "portals" in state:
                for pr in state["portals"]:
                    self.portals[(pr[0], pr[1])] = (pr[2], pr[3])
        self.boost_timers = {pid: 0 for pid in self.heads}
        if "boost_timers" in state:
            self.boost_timers.update({int(k): v for k, v in state["boost_timers"].items()})
        self.portal_cooldowns = {pid: 0 for pid in self.heads}
        if "portal_cooldowns" in state:
            self.portal_cooldowns.update({int(k): v for k, v in state["portal_cooldowns"].items()})
        if "powerups" in state:
            self.powerups = {(int(pu[0]), int(pu[1])): str(pu[2]) for pu in state["powerups"]}
        else:
            self.powerups = gerar_powerups_arena(self.width, self.height)
        self.powerup_respawns = {}
        self.speed_timers = {pid: 0 for pid in self.heads}
        if "speed_timers" in state:
            self.speed_timers.update({int(k): int(v) for k, v in state["speed_timers"].items()})
        self.ghost_timers = {pid: 0 for pid in self.heads}
        if "ghost_timers" in state:
            self.ghost_timers.update({int(k): int(v) for k, v in state["ghost_timers"].items()})
        self.speed_charges = {pid: 0 for pid in self.heads}
        if "speed_charges" in state:
            self.speed_charges.update({int(k): int(v) for k, v in state["speed_charges"].items()})
        self.ghost_charges = {pid: 0 for pid in self.heads}
        if "ghost_charges" in state:
            self.ghost_charges.update({int(k): int(v) for k, v in state["ghost_charges"].items()})
        self.ammo = {pid: INITIAL_AMMO for pid in self.heads}
        if "ammo" in state:
            self.ammo.update({int(k): int(v) for k, v in state["ammo"].items()})
        self.shoot_cooldowns = {pid: 0 for pid in self.heads}
        if "shoot_cooldowns" in state:
            self.shoot_cooldowns.update({int(k): int(v) for k, v in state["shoot_cooldowns"].items()})
        self.bullets = []
        self.bullet_hits = []
        self.wraps_used = []
        self._notify("RESET", self.snapshot())

    def load_state(self, estado, tick=0):
        """Carrega um snapshot completo de estado (usado em migracao de host)."""
        self.width = estado["width"]
        self.height = estado["height"]
        tick_ms = estado.get("tick_ms")
        if isinstance(tick_ms, int) and not isinstance(tick_ms, bool) and tick_ms > 0:
            self.tick_ms = tick_ms
        self.heads = dict(estado["heads"])
        self.cells = dict(estado["cells"])
        self.alive = dict(estado["alive"])
        self.trails = {int(k): list(v) for k, v in estado.get("trails", {}).items()}
        self.max_trail_length = estado.get(
            "max_trail_length",
            MAX_TRAIL_LENGTH_MAPA2 if (self.width == 200 and self.height == 140) else None,
        )
        if "dirs" in estado:
            self.dirs = dict(estado["dirs"])
        else:
            for pid in self.heads:
                self.dirs.setdefault(pid, self.initial_dirs.get(pid, "R"))
        self.tick = tick
        if tick > 0:
            self.countdown_ms = None
            self.t_welcome = None
        # Mapa 2.0 features
        self.obstacles = set()
        if "obstacles" in estado:
            for obs in estado["obstacles"]:
                self.obstacles.add((obs[0], obs[1]))
        self.boost_pads = set()
        if "boost_pads" in estado:
            for bp in estado["boost_pads"]:
                self.boost_pads.add((bp[0], bp[1]))
        self.portals = {}
        if "portals" in estado:
            for pr in estado["portals"]:
                if isinstance(estado["portals"], dict):
                    self.portals[tuple(pr)] = tuple(estado["portals"][pr])
                else:
                    self.portals[(pr[0], pr[1])] = (pr[2], pr[3])
        self.boost_timers = {pid: 0 for pid in self.heads}
        if "boost_timers" in estado:
            self.boost_timers.update({int(k): v for k, v in estado["boost_timers"].items()})
        self.portal_cooldowns = {pid: 0 for pid in self.heads}
        if "portal_cooldowns" in estado:
            self.portal_cooldowns.update({int(k): v for k, v in estado["portal_cooldowns"].items()})
        raw_pu = estado.get("powerups")
        if isinstance(raw_pu, dict):
            self.powerups = {(int(k[0]), int(k[1])): str(v) for k, v in raw_pu.items()}
        elif raw_pu is not None:
            self.powerups = {(int(pu[0]), int(pu[1])): str(pu[2]) for pu in raw_pu}
        else:
            self.powerups = gerar_powerups_arena(self.width, self.height)
        raw_resp = estado.get("powerup_respawns", {})
        if isinstance(raw_resp, dict):
            self.powerup_respawns = {
                (int(k[0]), int(k[1])): (int(v[0]), str(v[1]))
                for k, v in raw_resp.items()
            }
        else:
            self.powerup_respawns = {
                (int(r[0]), int(r[1])): (int(r[2]), str(r[3]))
                for r in raw_resp
            }
        self.speed_timers = {pid: 0 for pid in self.heads}
        if "speed_timers" in estado:
            self.speed_timers.update({int(k): int(v) for k, v in estado["speed_timers"].items()})
        self.ghost_timers = {pid: 0 for pid in self.heads}
        if "ghost_timers" in estado:
            self.ghost_timers.update({int(k): int(v) for k, v in estado["ghost_timers"].items()})
        self.speed_charges = {pid: 0 for pid in self.heads}
        if "speed_charges" in estado:
            self.speed_charges.update({int(k): int(v) for k, v in estado["speed_charges"].items()})
        self.ghost_charges = {pid: 0 for pid in self.heads}
        if "ghost_charges" in estado:
            self.ghost_charges.update({int(k): int(v) for k, v in estado["ghost_charges"].items()})
        self.ammo = {pid: INITIAL_AMMO for pid in self.heads}
        if "ammo" in estado:
            self.ammo.update({int(k): int(v) for k, v in estado["ammo"].items()})
        self.shoot_cooldowns = {pid: 0 for pid in self.heads}
        if "shoot_cooldowns" in estado:
            self.shoot_cooldowns.update({int(k): int(v) for k, v in estado["shoot_cooldowns"].items()})
        self.bullets = []
        for b in estado.get("bullets", ()):
            if isinstance(b, dict):
                self.bullets.append([int(b["owner"]), int(b["x"]), int(b["y"]), str(b["dir"]), int(b["ttl"])])
            else:
                self.bullets.append([int(b[0]), int(b[1]), int(b[2]), str(b[3]), int(b[4])])
        self.bullet_hits = []
        self.wraps_used = []
        self._notify("RESET", self.snapshot())

    def apply_record(self, rec):
        """rec = um registro de ciclo: {"n", "mv", "el", "end", ...}.

        Deve ser chamado uma vez por ciclo, em ordem (a camada de rede garante).
        """
        self.tick = rec["n"]
        portais_usados = {item[0] for item in rec.get("portals_used", ())}
        ghost_act = set(rec.get("ghost_activated", ()))
        for pid, x, y in rec["mv"]:
            antigo = self.heads.get(pid)
            ghost_ativo = (
                (self.ghost_timers.get(pid, 0) > 0)
                or (pid in ghost_act)
                or (antigo is not None and antigo in self.obstacles)
            )
            if antigo is not None:
                d = aplicar_movimento_rastro(
                    pid,
                    antigo,
                    (x, y),
                    self.width,
                    self.height,
                    self.obstacles,
                    self.cells,
                    self.trails,
                    self.max_trail_length,
                    usado_portal=(pid in portais_usados),
                    ghost_ativo=ghost_ativo,
                )
                if d is not None:
                    self.dirs[pid] = d
            else:
                self.cells[(x, y)] = pid
                trail = self.trails.setdefault(pid, [])
                trail.append((x, y))
                if self.max_trail_length is not None:
                    while len(trail) > self.max_trail_length:
                        oldest = trail.pop(0)
                        if self.cells.get(oldest) == pid:
                            del self.cells[oldest]
            self.heads[pid] = (x, y)

        for item in rec.get("powerups_picked", ()):
            pid_pu, _px, _py, kind = item[0], item[1], item[2], item[3]
            label = POWERUP_LABELS.get(kind, kind)
            if kind == "SPEED":
                self.events.append(f"ciclo {rec['n']}: {self.name(pid_pu)} guardou {label} [E]")
            elif kind == "GHOST":
                self.events.append(f"ciclo {rec['n']}: {self.name(pid_pu)} guardou {label} [R]")
            else:
                self.events.append(f"ciclo {rec['n']}: {self.name(pid_pu)} pegou {label}")

        for pid_s in rec.get("speed_activated", ()):
            self.events.append(f"ciclo {rec['n']}: {self.name(pid_s)} ativou SUPER VELOCIDADE")
        for pid_g in rec.get("ghost_activated", ()):
            self.events.append(f"ciclo {rec['n']}: {self.name(pid_g)} ativou SEM COLISAO")

        for pid, reason in rec["el"]:
            self.alive[pid] = False
            self.reasons[pid] = reason
            texto = f"ciclo {rec['n']}: {self.name(pid)} {REASON_TEXT.get(reason, reason)}"
            self.events.append(texto)
        self.events = self.events[-4:]
        if rec["end"]:
            self.result = rec["end"]

        _atualizar_powerups_e_timers(
            self.powerups,
            self.powerup_respawns,
            self.boost_timers,
            self.portal_cooldowns,
            self.speed_timers,
            self.ghost_timers,
            self.ammo,
            self.shoot_cooldowns,
            rec,
            speed_charges=self.speed_charges,
            ghost_charges=self.ghost_charges,
        )
        self.bullets = [
            [int(b[0]), int(b[1]), int(b[2]), str(b[3]), int(b[4])]
            for b in rec.get("bullets", ())
        ]
        self.bullet_hits = list(rec.get("bullet_hits", ()))
        self.wraps_used = list(rec.get("wraps_used", ()))
        self._notify("RECORD", rec)

    def name(self, pid):
        return self.names.get(pid, f"J{pid}")

    def result_text(self):
        if not self.result:
            return ""
        sufixo = "  (confirmando resultado...)" if self.confirming else "  (pressione qualquer tecla)"
        if self.result.get("result") == "DRAW":
            return f"FIM: EMPATE!{sufixo}"
        winner = self.result.get("winner")
        if winner == self.my_pid:
            return f"FIM: VOCE VENCEU!{sufixo}"
        return f"FIM: {self.name(winner)} venceu.{sufixo}"


# ----------------------------------------------------------- tela do jogo

class TerminalUI:
    """Tela do jogo usando curses. Use com 'with TerminalUI() as ui:'."""

    def __init__(self):
        self._fire_pending = False
        self._speed_pending = False
        self._ghost_pending = False
        self._has_extra_colors = False

    def __enter__(self):
        self._fire_pending = False
        self._speed_pending = False
        self._ghost_pending = False
        self._has_extra_colors = False
        self.scr = curses.initscr()
        try:
            curses.noecho()
            curses.cbreak()
            self.scr.keypad(True)
            self.scr.nodelay(True)
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            self.colors = curses.has_colors()
            if self.colors:
                try:
                    curses.start_color()
                    curses.use_default_colors()
                    cores = [curses.COLOR_CYAN, curses.COLOR_YELLOW,
                             curses.COLOR_GREEN, curses.COLOR_MAGENTA]
                    for i, cor in enumerate(cores):
                        curses.init_pair(i + 1, cor, -1)
                    try:
                        curses.init_pair(5, curses.COLOR_RED, -1)
                        curses.init_pair(6, curses.COLOR_WHITE, -1)
                        self._has_extra_colors = True
                    except curses.error:
                        self._has_extra_colors = False
                except curses.error:
                    self.colors = False
        except Exception:
            try:
                curses.endwin()
            except curses.error:
                pass
            raise
        return self

    def __exit__(self, *exc):
        try:
            try:
                self.scr.keypad(False)
            except curses.error:
                pass
            try:
                curses.nocbreak()
            except curses.error:
                pass
            try:
                curses.echo()
            except curses.error:
                pass
        finally:
            try:
                curses.endwin()
            except curses.error:
                pass
        return False

    # -- entrada --

    def consume_fire(self):
        """Retorna True uma vez se a tecla de disparo foi pressionada."""
        if self._fire_pending:
            self._fire_pending = False
            return True
        return False

    def consume_speed(self):
        """Retorna True uma vez se a tecla de super velocidade (E) foi pressionada."""
        if self._speed_pending:
            self._speed_pending = False
            return True
        return False

    def consume_ghost(self):
        """Retorna True uma vez se a tecla de modo sem colisao (R) foi pressionada."""
        if self._ghost_pending:
            self._ghost_pending = False
            return True
        return False

    def poll_input(self):
        """Le o teclado SEM bloquear.

        Retorna 'U', 'D', 'L', 'R', 'QUIT' ou None (nenhuma tecla relevante).
        Disparos (Espaco/F) e superpoderes (E/R) sao acumulados para leitura
        via consume_fire(), consume_speed() e consume_ghost().
        Se varias teclas foram apertadas desde a ultima chamada, vale a ultima.
        """
        direcao = None
        while True:
            k = self.scr.getch()
            if k == -1:
                break
            if k in QUIT_KEYS:
                return "QUIT"
            if k in FIRE_KEYS:
                self._fire_pending = True
            elif k in SPEED_KEYS:
                self._speed_pending = True
            elif k in GHOST_KEYS:
                self._ghost_pending = True
            elif k in KEYMAP:
                direcao = KEYMAP[k]
        return direcao

    def wait_key(self):
        """Espera o jogador apertar qualquer tecla (usado na tela final)."""
        curses.flushinp()  # descarta teclas acumuladas (ex.: setas apertadas durante o jogo)
        self.scr.nodelay(False)
        try:
            while True:
                k = self.scr.getch()
                if k not in (-1, getattr(curses, "KEY_RESIZE", -2)):
                    break
        finally:
            self.scr.nodelay(True)

    # -- saida --

    def _attr(self, pid):
        if not self.colors:
            return 0
        return curses.color_pair((pid % 4) + 1)

    def _extra_attr(self, pair_idx, fallback_pair=0):
        if not self.colors:
            return 0
        if self._has_extra_colors:
            return curses.color_pair(pair_idx)
        return curses.color_pair(fallback_pair) if fallback_pair else 0

    def _put(self, y, x, text, attr=0):
        try:
            self.scr.addstr(y, x, text, attr)
        except curses.error:
            pass  # escrever no canto inferior direito da erro no curses; ignorar

    def draw(self, view):
        """Desenha o estado atual (arena + placar). Chame a cada ciclo.
        
        Para mapas grandes (Mapa 2.0 200x140), usa viewport deslizante centrado
        na moto do jogador local. Mostra obstáculos (#), boost pads (*), portais (O).
        """
        self.scr.erase()
        rows, cols = self.scr.getmaxyx()
        
        # Dimensões do viewport (limitado pelo terminal)
        vw = min(VIEWPORT_W, max(20, cols - PANEL_WIDTH - 6))
        vh = min(VIEWPORT_H, max(10, rows - 5))
        
        # Calcula viewport centrado na moto do jogador local
        my_x, my_y = view.heads.get(view.my_pid, (view.width // 2, view.height // 2))
        vx0 = max(0, min(view.width - vw, my_x - vw // 2))
        vy0 = max(0, min(view.height - vh, my_y - vh // 2))
        vx1 = vx0 + vw
        vy1 = vy0 + vh
        
        need_rows, need_cols = vh + 3, vw + 2 + 2 + PANEL_WIDTH
        if rows < need_rows or cols < need_cols:
            aviso = (f"Terminal pequeno: precisa de {need_cols}x{need_rows},"
                     f" tem {cols}x{rows}.")
            self._put(0, 0, aviso[:max(cols - 1, 0)])
            self.scr.refresh()
            return

        # Moldura do viewport
        borda = "+" + "-" * vw + "+"
        self._put(0, 0, borda)
        self._put(vh + 1, 0, borda)
        for y in range(vh):
            self._put(y + 1, 0, "|")
            self._put(y + 1, vw + 1, "|")

        # Indicador de posição do viewport no mapa global (canto superior direito da moldura)
        if view.width > vw or view.height > vh:
            map_indicator = f"[{vx0}:{vx1},{vy0}:{vy1}]"
            self._put(0, max(0, vw + 1 - len(map_indicator)), map_indicator)

        # Desenha obstáculos (#) - apenas os dentro do viewport
        for (ox, oy) in view.obstacles:
            if vx0 <= ox < vx1 and vy0 <= oy < vy1:
                self._put(oy - vy0 + 1, ox - vx0 + 1, "#", curses.A_DIM)

        # Desenha boost pads (*) - área 3x3 centrada no pad
        for (bx, by) in view.boost_pads:
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    px, py = bx + dx, by + dy
                    if vx0 <= px < vx1 and vy0 <= py < vy1:
                        attr = curses.A_BOLD if (dx == 0 and dy == 0) else 0
                        self._put(py - vy0 + 1, px - vx0 + 1, "*", attr | curses.color_pair(3))

        # Desenha portais (O) - entrada do portal
        for (px, py), (tx, ty) in view.portals.items():
            if vx0 <= px < vx1 and vy0 <= py < vy1:
                self._put(py - vy0 + 1, px - vx0 + 1, "O", curses.A_BOLD | curses.color_pair(4))

        # Desenha totens de super poderes (B=Balas, S=Super Velocidade, G=Sem Colisao)
        p_radius = powerup_pickup_radius(view.width, view.height)
        for (px, py), kind in view.powerups.items():
            ch = POWERUP_CHAR.get(kind, "?")
            if kind == "BULLET":
                base_attr = self._extra_attr(5, 2)
            elif kind == "SPEED":
                base_attr = curses.color_pair(2) if self.colors else 0
            else:
                base_attr = curses.color_pair(4) if self.colors else 0
            for dx in range(-p_radius, p_radius + 1):
                for dy in range(-p_radius, p_radius + 1):
                    tx, ty = px + dx, py + dy
                    if vx0 <= tx < vx1 and vy0 <= ty < vy1:
                        attr = base_attr | (curses.A_BOLD if dx == 0 and dy == 0 else curses.A_DIM)
                        self._put(ty - vy0 + 1, tx - vx0 + 1, ch if (dx == 0 and dy == 0) else "+", attr)

        # Rastros: dígito do jogador
        for (x, y), pid in view.cells.items():
            if vx0 <= x < vx1 and vy0 <= y < vy1:
                self._put(y - vy0 + 1, x - vx0 + 1, str(pid), self._attr(pid))

        # Balas ativas ('o')
        b_attr = curses.A_BOLD | self._extra_attr(5, 2)
        for b in view.bullets:
            if len(b) >= 3:
                bx, by = int(b[1]), int(b[2])
                if vx0 <= bx < vx1 and vy0 <= by < vy1:
                    self._put(by - vy0 + 1, bx - vx0 + 1, "o", b_attr)

        # Motos: '@' viva, 'X' eliminada
        for pid, (x, y) in view.heads.items():
            if vx0 <= x < vx1 and vy0 <= y < vy1:
                if view.alive.get(pid):
                    attr = self._attr(pid) | curses.A_BOLD
                    if view.ghost_timers.get(pid, 0) > 0:
                        attr |= curses.A_REVERSE
                    if view.speed_timers.get(pid, 0) > 0 or view.boost_timers.get(pid, 0) > 0:
                        attr |= curses.A_BLINK
                    self._put(y - vy0 + 1, x - vx0 + 1, "@", attr)
                else:
                    self._put(y - vy0 + 1, x - vx0 + 1, "X", curses.A_DIM)

        # Placar (painel lateral)
        px = vw + 4
        self._put(0, px, "DualNode", curses.A_BOLD)
        self._put(1, px, f"Ciclo: {view.tick}")
        if view.width > vw or view.height > vh:
            self._put(2, px, f"Mapa: {view.width}x{view.height} VP:{vw}x{vh}")
        linha = 3
        for pid in sorted(view.alive):
            voce = "*" if pid == view.my_pid else ""
            estado = "vivo" if view.alive[pid] else "elim"
            tags = [f"B:{view.ammo.get(pid, 0)}"]
            sc = view.speed_charges.get(pid, 0)
            gc = view.ghost_charges.get(pid, 0)
            st = view.speed_timers.get(pid, 0)
            gt = view.ghost_timers.get(pid, 0)
            bt = view.boost_timers.get(pid, 0)
            pcd = view.portal_cooldowns.get(pid, 0)
            if sc > 0:
                tags.append(f"V:x{sc}")
            if gc > 0:
                tags.append(f"G:x{gc}")
            if st > 0:
                tags.append(f"VEL:{st}")
            if gt > 0:
                tags.append(f"FANT:{gt}")
            if bt > 0:
                tags.append(f"BST:{bt}")
            if pcd > 0:
                tags.append(f"PCD:{pcd}")
            extras = " " + " ".join(tags) if tags else ""
            texto_jog = f"{pid}{voce} {view.name(pid)}: {estado}{extras}"
            self._put(linha, px, texto_jog[:PANEL_WIDTH], self._attr(pid))
            linha += 1
        linha += 1
        self._put(linha, px, "W/A/S/D ou setas: virar"[:PANEL_WIDTH])
        self._put(linha + 1, px, "Espaco/F:bala E:vel R:fant Q:sair"[:PANEL_WIDTH])
        linha += 3
        for ev in view.events:
            self._put(linha, px, ev[:PANEL_WIDTH])
            linha += 1

        # Legenda do mapa (se houver espaço)
        if view.obstacles or view.boost_pads or view.portals or view.powerups or view.bullets:
            linha += 1
            self._put(linha, px, "Legenda:"[:PANEL_WIDTH])
            linha += 1
            if view.obstacles:
                self._put(linha, px, "# Obstaculo"[:PANEL_WIDTH], curses.A_DIM)
                linha += 1
            if view.boost_pads:
                self._put(linha, px, "* Boost Pad"[:PANEL_WIDTH], curses.color_pair(3) | curses.A_BOLD)
                linha += 1
            if view.portals:
                self._put(linha, px, "O Portal"[:PANEL_WIDTH], curses.color_pair(4) | curses.A_BOLD)
                linha += 1
            if view.powerups or view.powerup_respawns:
                self._put(linha, px, "B/S/G Super Poderes"[:PANEL_WIDTH], self._extra_attr(5, 2) | curses.A_BOLD)
                linha += 1
                self._put(linha, px, "o Bala (Espaco/F)"[:PANEL_WIDTH], b_attr)
                linha += 1

        # Última linha: resultado ou mensagem
        rodape = view.result_text() or view.status
        self._put(vh + 2, 0, rodape[:max(cols - 1, 0)])
        self.scr.refresh()


# ---------------------------------------------------- menus (sem curses)

def ask_choice(titulo, opcoes):
    """Mostra opcoes numeradas e retorna o indice (0..n-1) escolhido."""
    print(f"\n== {titulo} ==")
    for i, op in enumerate(opcoes, 1):
        print(f"  {i}) {op}")
    while True:
        txt = input("> ").strip()
        try:
            n = int(txt) if txt.isascii() else -1
        except ValueError:
            n = -1
        if 1 <= n <= len(opcoes):
            return n - 1
        print("Opcao invalida.")


def ask_text(pergunta, padrao=None):
    sufixo = f" [{padrao}]" if padrao else ""
    txt = input(f"{pergunta}{sufixo}: ").strip()
    return txt or padrao


def ask_int(pergunta, minimo, maximo):
    while True:
        txt = input(f"{pergunta} ({minimo}-{maximo}): ").strip()
        try:
            n = int(txt) if txt.isascii() else None
        except ValueError:
            n = None
        if n is not None and minimo <= n <= maximo:
            return n
        print("Valor invalido.")


def print_matches(matches):
    """matches = campo 'matches' da mensagem MATCH_LIST."""
    if not matches:
        print("  (nenhuma partida aberta)")
        return
    print(f"  {'ID':<6}{'Sala':<18}{'Host':<14}Jogadores")
    for m in matches:
        print(f"  {m['match_id']:<6}{m['name']:<18}{m['host_name']:<14}"
              f"{m['players']}/{m['max_players']}")


def print_room(players):
    """players = lista de {'slot', 'name'} da sala de espera."""
    print("\nJogadores na sala:")
    for p in players:
        print(f"  [{p['slot']}] {p['name']}")


# ------------------------------------------------------------------- demo

def demo(ui=None):
    """Demonstracao LOCAL, sem rede, usando o motor oficial do Mapa 2.2."""
    import random

    W, H = 200, 140  # Mapa 2.2 - Arquipélago
    estado = novo_estado(W, H, [0, 1, 2, 3])
    view = GameView(0, {0: "Voce", 1: "Bot1", 2: "Bot2", 3: "Bot3"})
    view.load_welcome(welcome_state(estado, 100))
    direcao = dict(estado["dirs"])

    def _passos_bot(pid):
        if view.speed_timers.get(pid, 0) > 0:
            return 3
        if view.boost_timers.get(pid, 0) > 0:
            return 2
        return 1

    def _livre(pid, d):
        x, y = view.heads[pid]
        dx, dy = DELTA[d]
        ghost_on = view.ghost_timers.get(pid, 0) > 0
        caudas_livres = celulas_cauda_liberadas(
            view.alive, view.trails, view.max_trail_length, view.cells
        )
        cx, cy = x, y
        for _ in range(_passos_bot(pid)):
            nx, ny = cx + dx, cy + dy
            if ghost_on:
                nx %= W
                ny %= H
            else:
                if not (0 <= nx < W and 0 <= ny < H):
                    return False
                if (nx, ny) in view.obstacles:
                    return False
                if (nx, ny) in view.cells and (nx, ny) not in caudas_livres:
                    return False
            cx, cy = nx, ny
        return True

    def _bot_deve_atirar(pid):
        if view.ammo.get(pid, 0) <= 0 or view.shoot_cooldowns.get(pid, 0) > 0:
            return False
        bx, by = view.heads[pid]
        dx, dy = DELTA[direcao[pid]]
        for passo in range(1, 20):
            tx, ty = bx + dx * passo, by + dy * passo
            if not (0 <= tx < W and 0 <= ty < H) or (tx, ty) in view.obstacles:
                return False
            for outro, (ox, oy) in view.heads.items():
                if outro != pid and view.alive.get(outro) and view.ghost_timers.get(outro, 0) == 0:
                    if (ox, oy) == (tx, ty):
                        return True
        return False

    def _bot_reta_livre(pid, d, passos=6):
        x, y = view.heads[pid]
        dx, dy = DELTA[d]
        caudas_livres = celulas_cauda_liberadas(
            view.alive, view.trails, view.max_trail_length, view.cells
        )
        cx, cy = x, y
        for _ in range(passos):
            cx += dx
            cy += dy
            if not (0 <= cx < W and 0 <= cy < H):
                return False
            if (cx, cy) in view.obstacles:
                return False
            if (cx, cy) in view.cells and (cx, cy) not in caudas_livres:
                return False
        return True

    def _processar_entrada_demo(ui_ctx, permitir_disparo=True):
        tecla = ui_ctx.poll_input()
        if tecla == "QUIT":
            return True, False, False, False
        disparou = False
        usou_speed = False
        usou_ghost = False
        vivo = bool(view.alive.get(0))
        if tecla == "FIRE":
            if permitir_disparo and vivo:
                disparou = True
        elif tecla == "USE_SPEED":
            if permitir_disparo and vivo:
                usou_speed = True
        elif tecla == "USE_GHOST":
            if permitir_disparo and vivo:
                usou_ghost = True
        elif tecla in DELTA and tecla != OPOSTO[direcao[0]]:
            direcao[0] = tecla
        if hasattr(ui_ctx, "consume_fire") and ui_ctx.consume_fire():
            if permitir_disparo and vivo:
                disparou = True
        if hasattr(ui_ctx, "consume_speed") and ui_ctx.consume_speed():
            if permitir_disparo and vivo:
                usou_speed = True
        if hasattr(ui_ctx, "consume_ghost") and ui_ctx.consume_ghost():
            if permitir_disparo and vivo:
                usou_ghost = True
        return False, disparou, usou_speed, usou_ghost

    with (ui if ui is not None else TerminalUI()) as ui_ctx:
        tick_s = 0.1
        total_cd = 30
        for passo in range(total_cd + 1):
            restante = math.ceil((total_cd - passo) * tick_s)
            view.status = f"Começa em {restante} s" if restante > 0 else "VAI!"
            ui_ctx.draw(view)
            fim_passo = time.monotonic() + tick_s
            while time.monotonic() < fim_passo:
                sair, _, _, _ = _processar_entrada_demo(ui_ctx, permitir_disparo=False)
                if sair:
                    return
                time.sleep(min(0.02, max(0.0, fim_passo - time.monotonic())))
        view.status = ""

        n = 0
        ui_ctx.draw(view)
        while view.result is None:
            sair, disparou, usou_speed, usou_ghost = _processar_entrada_demo(
                ui_ctx, permitir_disparo=True
            )
            if sair:
                return
            disparos = [0] if disparou else []
            ativar_speed = [0] if usou_speed else []
            ativar_ghost = [0] if usou_ghost else []

            for bot in (1, 2, 3):
                if not view.alive.get(bot):
                    continue
                opcoes = [d for d in "UDLR" if d != OPOSTO[direcao[bot]] and _livre(bot, d)]
                if not opcoes and view.ghost_charges.get(bot, 0) > 0 and view.ghost_timers.get(bot, 0) == 0:
                    ativar_ghost.append(bot)
                elif not _livre(bot, direcao[bot]) or (opcoes and random.random() < 0.06):
                    if opcoes:
                        # Atrai suavemente para powerup visivel em frente/lados
                        bx, by = view.heads[bot]
                        melhor_dir = None
                        melhor_dist = 25
                        for d in opcoes:
                            dx, dy = DELTA[d]
                            for (px, py) in view.powerups:
                                manh = abs(px - bx) + abs(py - by)
                                if manh < melhor_dist and ((px - bx) * dx + (py - by) * dy) > 0:
                                    melhor_dist = manh
                                    melhor_dir = d
                        direcao[bot] = melhor_dir or random.choice(opcoes)
                if (
                    view.speed_charges.get(bot, 0) > 0
                    and view.speed_timers.get(bot, 0) == 0
                    and _bot_reta_livre(bot, direcao[bot], passos=6)
                    and random.random() < 0.15
                ):
                    ativar_speed.append(bot)
                if _bot_deve_atirar(bot):
                    disparos.append(bot)

            n += 1
            rec = step(
                estado,
                direcao,
                set(),
                n,
                disparos=disparos,
                ativar_speed=ativar_speed,
                ativar_ghost=ativar_ghost,
            )
            estado = aplicar_registro(estado, rec)
            view.apply_record(rec)
            ui_ctx.draw(view)
            time.sleep(0.1)
        ui_ctx.wait_key()


if __name__ == "__main__":
    demo()