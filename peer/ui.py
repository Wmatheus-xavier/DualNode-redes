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
            self.alive[pid] = True
            self.initial_dirs[pid] = d
            self.dirs[pid] = d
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
        if "dirs" in estado:
            self.dirs = dict(estado["dirs"])
        else:
            for pid in self.heads:
                self.dirs.setdefault(pid, self.initial_dirs.get(pid, "R"))
        self.tick = tick
        if tick > 0:
            self.countdown_ms = None
            self.t_welcome = None
        self._notify("RESET", self.snapshot())

    def apply_record(self, rec):
        """rec = um registro de ciclo: {"n", "mv", "el", "end"}.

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
            self.cells[(x, y)] = pid
        for pid, reason in rec["el"]:
            self.alive[pid] = False
            self.reasons[pid] = reason
            texto = f"ciclo {rec['n']}: {self.name(pid)} {REASON_TEXT.get(reason, reason)}"
            self.events.append(texto)
        self.events = self.events[-4:]
        if rec["end"]:
            self.result = rec["end"]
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
        """Desenha o estado atual (arena + placar) com viewport deslizante para mapas grandes."""
        self.scr.erase()
        h, w = view.height, view.width
        rows, cols = self.scr.getmaxyx()
        
        # Area util do terminal para a arena (reserva linhas para placar/rodape)
        max_arena_rows = max(10, rows - 6)  # reserva ~6 linhas para UI
        max_arena_cols = max(20, cols - PANEL_WIDTH - 6)  # reserva colunas para painel lateral
        
        # Calcula viewport centrado na moto do jogador local
        my_x, my_y = view.heads.get(view.my_pid, (w // 2, h // 2))
        vp_x = max(0, min(w - max_arena_cols, my_x - max_arena_cols // 2))
        vp_y = max(0, min(h - max_arena_rows, my_y - max_arena_rows // 2))
        
        # Dimensoes reais da viewport
        vp_w = min(max_arena_cols, w - vp_x)
        vp_h = min(max_arena_rows, h - vp_y)
        
        need_rows, need_cols = vp_h + 3, vp_w + 2 + 2 + PANEL_WIDTH
        if rows < need_rows or cols < need_cols:
            aviso = (f"Terminal pequeno: precisa de {need_cols}x{need_rows},"
                     f" tem {cols}x{rows}.")
            self._put(0, 0, aviso[:max(cols - 1, 0)])
            self.scr.refresh()
            return

        # moldura da arena (viewport)
        borda = "+" + "-" * vp_w + "+"
        self._put(0, 0, borda)
        self._put(vp_h + 1, 0, borda)
        for y in range(vp_h):
            self._put(y + 1, 0, "|")
            self._put(y + 1, vp_w + 1, "|")

        # rastros: so desenha celulas dentro da viewport
        for (x, y), pid in view.cells.items():
            if vp_x <= x < vp_x + vp_w and vp_y <= y < vp_y + vp_h:
                self._put(y - vp_y + 1, x - vp_x + 1, str(pid), self._attr(pid))

        # motos: '@' viva, 'X' eliminada
        for pid, (x, y) in view.heads.items():
            if vp_x <= x < vp_x + vp_w and vp_y <= y < vp_y + vp_h:
                if view.alive.get(pid):
                    self._put(y - vp_y + 1, x - vp_x + 1, "@", self._attr(pid) | curses.A_BOLD)
                else:
                    self._put(y - vp_y + 1, x - vp_x + 1, "X", curses.A_DIM)

        # placar
        px = w + 4
        self._put(0, px, "DualNode", curses.A_BOLD)
        self._put(1, px, f"Ciclo: {view.tick}")
        linha = 3
        for pid in sorted(view.alive):
            voce = " (voce)" if pid == view.my_pid else ""
            estado = "vivo" if view.alive[pid] else "eliminado"
            texto_jog = f"{pid} {view.name(pid)}{voce}: {estado}"
            self._put(linha, px, texto_jog[:PANEL_WIDTH], self._attr(pid))
            linha += 1
        linha += 1
        self._put(linha, px, "W/A/S/D ou setas: virar"[:PANEL_WIDTH])
        self._put(linha + 1, px, "Q: sair"[:PANEL_WIDTH])
        linha += 3
        for ev in view.events:
            self._put(linha, px, ev[:PANEL_WIDTH])
            linha += 1

        # ultima linha: resultado ou mensagem
        rodape = view.result_text() or view.status
        self._put(h + 2, 0, rodape[:max(cols - 1, 0)])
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

    A 'simulacao' abaixo e apenas um enfeite para gerar registros de ciclo;
    NAO e a logica oficial do jogo (essa fica em common/game_logic.py).
    """
    import random
    from collections import Counter

    W, H = 40, 20
    inicio = {0: (5, 5, "R"), 1: (34, 14, "L"), 2: (20, 1, "D")}

    delta = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}
    oposto = {"U": "D", "D": "U", "L": "R", "R": "L"}

    view = GameView(0, {0: "Voce", 1: "Bot1", 2: "Bot2"})

    view.load_welcome({"width": W, "height": H, "tick_ms": 100, "players": [
        {"pid": p, "x": x, "y": y, "dir": d} for p, (x, y, d) in inicio.items()]})
    direcao = {p: d for p, (_, _, d) in inicio.items()}

    def livre(pid, d):
        x, y = view.heads[pid]
        nx, ny = x + delta[d][0], y + delta[d][1]
        return 0 <= nx < W and 0 <= ny < H and (nx, ny) not in view.cells

    with (ui if ui is not None else TerminalUI()) as ui_ctx:
        n = 0
        ui_ctx.draw(view)
        while view.result is None:
            tecla = ui_ctx.poll_input()
            if tecla == "QUIT":
                return
            if tecla and tecla != oposto[direcao[0]]:
                direcao[0] = tecla
            for bot in (1, 2):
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
            mv, el = [], []
            for p, (x, y) in alvos.items():
                if not (0 <= x < W and 0 <= y < H):
                    el.append([p, "WALL"])
                elif (x, y) in view.cells:
                    el.append([p, "TRAIL"])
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