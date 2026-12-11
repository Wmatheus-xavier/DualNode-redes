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
import time

_log = logging.getLogger("dualnode.ui")

# ---------------------------------------------------------------- constantes

KEYMAP = {
    curses.KEY_UP: "U", ord("w"): "U", ord("W"): "U",
    curses.KEY_DOWN: "D", ord("s"): "D", ord("S"): "D",
    curses.KEY_LEFT: "L", ord("a"): "L", ord("A"): "L",
    curses.KEY_RIGHT: "R", ord("d"): "R", ord("D"): "R",
}
QUIT_KEYS = (ord("q"), ord("Q"))

REASON_TEXT = {
    "WALL": "bateu na parede",
    "TRAIL": "bateu em um rastro",
    "HEAD": "colisao frontal",
    "DISC": "desconectou",
}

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
        from common.game_logic import (
            MAX_TRAIL_LENGTH_MAPA2,
            gerar_obstaculos_mapa2,
            gerar_boost_pads_mapa2,
            gerar_portais_mapa2,
        )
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
        self.boost_timers = {}
        if "boost_timers" in state:
            self.boost_timers = {int(k): v for k, v in state["boost_timers"].items()}
        self.portal_cooldowns = {}
        if "portal_cooldowns" in state:
            self.portal_cooldowns = {int(k): v for k, v in state["portal_cooldowns"].items()}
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
        from common.game_logic import MAX_TRAIL_LENGTH_MAPA2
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
                self.portals[(pr[0], pr[1])] = (pr[2], pr[3])
        self.boost_timers = {}
        if "boost_timers" in estado:
            self.boost_timers = {int(k): v for k, v in estado["boost_timers"].items()}
        self.portal_cooldowns = {}
        if "portal_cooldowns" in estado:
            self.portal_cooldowns = {int(k): v for k, v in estado["portal_cooldowns"].items()}
        self._notify("RESET", self.snapshot())

    def apply_record(self, rec):
        """rec = um registro de ciclo: {"n", "mv", "el", "end", "portals_used", "boosts_activated"}.

        Deve ser chamado uma vez por ciclo, em ordem (a camada de rede garante).
        """
        delta_dir = {(0, -1): "U", (0, 1): "D", (-1, 0): "L", (1, 0): "R"}
        self.tick = rec["n"]
        for pid, x, y in rec["mv"]:
            antigo = self.heads.get(pid)
            if antigo is not None:
                d = delta_dir.get((x - antigo[0], y - antigo[1]))
                if d is not None:
                    self.dirs[pid] = d
            self.heads[pid] = (x, y)
            # IMPORTANTE: Portais NÃO deixam rastro na entrada (corte limpo)
            # A célula de saída JÁ está em mv e será adicionada
            # Se houver portals_used, a entrada não está em mv -> não vira rastro
            self.cells[(x, y)] = pid
            trail = self.trails.setdefault(pid, [])
            trail.append((x, y))
            if self.max_trail_length is not None:
                while len(trail) > self.max_trail_length:
                    oldest = trail.pop(0)
                    if self.cells.get(oldest) == pid:
                        del self.cells[oldest]
        for pid, reason in rec["el"]:
            self.alive[pid] = False
            self.reasons[pid] = reason
            texto = f"ciclo {rec['n']}: {self.name(pid)} {REASON_TEXT.get(reason, reason)}"
            self.events.append(texto)
        self.events = self.events[-4:]
        if rec["end"]:
            self.result = rec["end"]
        # Atualiza boost timers
        for pid in self.boost_timers:
            if self.boost_timers[pid] > 0:
                self.boost_timers[pid] = max(0, self.boost_timers[pid] - 1)
        for pid in self.portal_cooldowns:
            if self.portal_cooldowns[pid] > 0:
                self.portal_cooldowns[pid] = max(0, self.portal_cooldowns[pid] - 1)
        if "boosts_activated" in rec:
            for pid in rec["boosts_activated"]:
                self.boost_timers[pid] = 30
        if "portals_used" in rec:
            for pid, _, _, _, _ in rec["portals_used"]:
                self.portal_cooldowns[pid] = 20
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

    def __enter__(self):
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

    def poll_input(self):
        """Le o teclado SEM bloquear.

        Retorna 'U', 'D', 'L', 'R', 'QUIT' ou None (nenhuma tecla relevante).
        Se varias teclas foram apertadas desde a ultima chamada, vale a ultima.
        """
        direcao = None
        while True:
            k = self.scr.getch()
            if k == -1:
                break
            if k in QUIT_KEYS:
                return "QUIT"
            if k in KEYMAP:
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

        # Rastros: dígito do jogador
        for (x, y), pid in view.cells.items():
            if vx0 <= x < vx1 and vy0 <= y < vy1:
                self._put(y - vy0 + 1, x - vx0 + 1, str(pid), self._attr(pid))

        # Motos: '@' viva, 'X' eliminada
        for pid, (x, y) in view.heads.items():
            if vx0 <= x < vx1 and vy0 <= y < vy1:
                if view.alive.get(pid):
                    attr = self._attr(pid) | curses.A_BOLD
                    if view.boost_timers.get(pid, 0) > 0:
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
            voce = " (voce)" if pid == view.my_pid else ""
            estado = "vivo" if view.alive[pid] else "eliminado"
            boost_info = f" BOOST:{view.boost_timers.get(pid,0)}" if view.boost_timers.get(pid, 0) > 0 else ""
            portal_cd = f" PCD:{view.portal_cooldowns.get(pid,0)}" if view.portal_cooldowns.get(pid, 0) > 0 else ""
            texto_jog = f"{pid} {view.name(pid)}{voce}: {estado}{boost_info}{portal_cd}"
            self._put(linha, px, texto_jog[:PANEL_WIDTH], self._attr(pid))
            linha += 1
        linha += 1
        self._put(linha, px, "W/A/S/D ou setas: virar"[:PANEL_WIDTH])
        self._put(linha + 1, px, "Q: sair"[:PANEL_WIDTH])
        linha += 3
        for ev in view.events:
            self._put(linha, px, ev[:PANEL_WIDTH])
            linha += 1

        # Legenda do mapa (se houver espaço)
        if view.obstacles or view.boost_pads or view.portals:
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
    """Demonstracao LOCAL, sem rede, so para testar a tela.

    Usa Mapa 2.2 (200x140 - Arquipélago) com spawns corretos e features do jogo.
    A 'simulacao' abaixo e apenas um enfeite para gerar registros de ciclo;
    NAO e a logica oficial do jogo (essa fica em common/game_logic.py).
    """
    import random
    from collections import Counter
    from common.game_logic import (
        celulas_cauda_liberadas,
        posicoes_iniciais,
        gerar_obstaculos_mapa2,
        gerar_boost_pads_mapa2,
        gerar_portais_mapa2,
    )

    W, H = 200, 140  # Mapa 2.2 - Arquipélago
    spawns = posicoes_iniciais(W, H)
    inicio = {p: (x, y, d) for p, (x, y, d) in spawns.items()}

    delta = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}
    oposto = {"U": "D", "D": "U", "L": "R", "R": "L"}

    view = GameView(0, {0: "Voce", 1: "Bot1", 2: "Bot2", 3: "Bot3"})

    view.load_welcome({"width": W, "height": H, "tick_ms": 100, "players": [
        {"pid": p, "x": x, "y": y, "dir": d} for p, (x, y, d) in inicio.items()]})
    direcao = {p: d for p, (_, _, d) in inicio.items()}

    # Carrega features do Mapa 2.2 para colisão na demo
    view.obstacles = gerar_obstaculos_mapa2(W, H)
    view.boost_pads = gerar_boost_pads_mapa2(W, H)
    view.portals = gerar_portais_mapa2(W, H)

    def livre(pid, d):
        x, y = view.heads[pid]
        nx, ny = x + delta[d][0], y + delta[d][1]
        if not (0 <= nx < W and 0 <= ny < H):
            return False
        caudas_livres = celulas_cauda_liberadas(
            view.alive, view.trails, view.max_trail_length, view.cells
        )
        if (nx, ny) in view.cells and (nx, ny) not in caudas_livres:
            return False
        if (nx, ny) in view.obstacles:
            return False
        return True

    with (ui if ui is not None else TerminalUI()) as ui_ctx:
        n = 0
        ui_ctx.draw(view)
        while view.result is None:
            tecla = ui_ctx.poll_input()
            if tecla == "QUIT":
                return
            if tecla and tecla != oposto[direcao[0]]:
                direcao[0] = tecla
            for bot in (1, 2, 3):
                if view.alive[bot] and (not livre(bot, direcao[bot]) or random.random() < 0.08):
                    opcoes = [d for d in "UDLR" if d != oposto[direcao[bot]] and livre(bot, d)]
                    if opcoes:
                        direcao[bot] = random.choice(opcoes)
            n += 1
            alvos = {}
            for p in view.alive:
                if view.alive[p]:
                    x, y = view.heads[p]
                    alvos[p] = (x + delta[direcao[p]][0], y + delta[direcao[p]][1])
            cont = Counter(alvos.values())
            caudas_livres = celulas_cauda_liberadas(
                view.alive, view.trails, view.max_trail_length, view.cells
            )
            mv, el = [], []
            for p, (x, y) in alvos.items():
                if not (0 <= x < W and 0 <= y < H):
                    el.append([p, "WALL"])
                elif (x, y) in view.cells and (x, y) not in caudas_livres:
                    el.append([p, "TRAIL"])
                elif (x, y) in view.obstacles:
                    el.append([p, "WALL"])
                elif cont[(x, y)] > 1:
                    el.append([p, "HEAD"])
                else:
                    mv.append([p, x, y])
            vivas = sum(view.alive.values()) - len(el)
            fim = None
            if vivas == 0:
                fim = {"result": "DRAW"}
            elif vivas == 1:
                eliminados_ids = {e[0] for e in el}
                vencedor = [p for p in alvos if p not in eliminados_ids][0]
                fim = {"result": "WIN", "winner": vencedor}
            view.apply_record({"n": n, "mv": mv, "el": el, "end": fim})
            ui_ctx.draw(view)
            time.sleep(0.1)
        ui_ctx.wait_key()


if __name__ == "__main__":
    demo()