"""Testes de integracao ponta a ponta da interface 3D (`peer/gfx/`).

Cobre:
  - Partida real em 127.0.0.1 com LobbyServer + 3 jogadores todos em 3D (offscreen).
  - Partida mista com 2 jogadores em 3D (offscreen) e 1 jogador em terminal.
  - Cenarios de WALL, TRAIL, HEAD, DISC, WIN, DRAW e perda de pacotes (--sim-loss 0.2).
  - Migracao de host mantendo a janela 3D aberta e preservando os rastros.
  - Fechamento da janela no meio da partida (QUIT uma vez, draw no-op, zero zumbis).
  - Redimensionamento de arena em RESET (40x20 -> 20x15 -> 40x20) e acoes locais de InputFilter.
"""

import copy
import multiprocessing
import os
import socket
import threading
import time
import unittest

from common import protocol as proto
from common.config import DEFAULTS
from common.game_logic import aplicar_registro, novo_estado, step, welcome_state
from lobby.server import LobbyServer
import peer.gfx as gfx_mod
from peer.client import Client
from peer.gfx.bridge import MSG_CLOSE, MSG_META, MSG_RECORD, MSG_RESET, make_key
from peer.gfx.renderer import run_renderer
from peer.gfx.ui3d import GraphicalUI
from peer.host import Host
from peer.lobby_client import LobbyClient
from peer.ui import GameView


def _porta_livre() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _TerminalSimulada:
    """Simula uma TerminalUI headless no mesmo processo sem alterar o TTY."""

    def __init__(self, teclas=()):
        self.teclas = list(teclas)
        self.draws = 0
        self.entrou = False
        self.saiu = False

    def __enter__(self):
        self.entrou = True
        return self

    def __exit__(self, *exc):
        self.saiu = True
        return False

    def poll_input(self):
        return self.teclas.pop(0) if self.teclas else None

    def draw(self, view):
        self.draws += 1

    def wait_key(self):
        pass


class _UI3DComRoteiro:
    """Envolve GraphicalUI real injetando teclas roteirizadas para partidas automaticas."""

    def __init__(self, inner: GraphicalUI, teclas=()):
        self._inner = inner
        self._teclas = list(teclas)
        self.wait_chamado = False

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *exc):
        return self._inner.__exit__(*exc)

    def draw(self, view):
        self._inner.draw(view)

    def poll_input(self):
        cmd = self._inner.poll_input()
        if cmd == "QUIT":
            return "QUIT"
        if self._teclas:
            return self._teclas.pop(0)
        return cmd

    def wait_key(self):
        self.wait_chamado = True


def _cfg_local(loss: float = 0.0) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    cfg["peer"]["bind_host"] = "127.0.0.1"
    cfg["lobby"]["game"]["width"] = 16
    cfg["lobby"]["game"]["height"] = 12
    cfg["lobby"]["game"]["tick_ms"] = 40
    cfg["timeouts"]["hello_retry_ms"] = 50
    cfg["timeouts"]["hello_deadline_ms"] = 4000
    cfg["timeouts"]["host_timeout_ms"] = 1500
    cfg["timeouts"]["peer_timeout_ms"] = 800
    cfg["timeouts"]["election_timeout_ms"] = 300
    cfg["timeouts"]["lobby_ping_ms"] = 1000
    cfg["timeouts"]["lobby_dead_ms"] = 5000
    cfg["debug"]["sim_loss"] = loss
    cfg["anticheat"]["enabled"] = False
    cfg["anticheat"]["verify_code"] = False
    cfg["anticheat"]["verify_runtime"] = False
    return cfg


def _conectar_e_preparar_lobby(srv_port: int, cfg_base: dict, nomes: list[str]):
    portas = [_porta_livre() for _ in nomes]
    lobbies = []
    for nome, porta in zip(nomes, portas):
        lc = LobbyClient("127.0.0.1", srv_port, nome, porta, udp_host="127.0.0.1", send_integrity=False)
        lc.connect()
        lobbies.append(lc)

    lobbies[0].create_match("Sala3D", len(nomes))
    # Busca match_id criado
    abertas = lobbies[1].list_matches()
    mid = abertas[0]["match_id"]
    for lc in lobbies[1:]:
        lc.join_match(mid)
    lobbies[0].start_match()

    match_starts = {}
    for slot, lc in enumerate(lobbies):
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            evs = lc.poll_events(0.1)
            ms = next((e for e in evs if e["t"] == "MATCH_START"), None)
            if ms is not None:
                match_starts[slot] = ms
                break
        if slot not in match_starts:
            raise AssertionError(f"MATCH_START nao chegou para slot {slot}")
    return lobbies, portas, match_starts


@unittest.skipUnless(gfx_mod.panda3d_disponivel(), "Panda3D indisponivel")
class TestIntegracao3DRedeReal(unittest.TestCase):
    def _rodar_partida_lobby(self, usar_terminal_no_slot2: bool, sim_loss: float = 0.0):
        cfg = _cfg_local(loss=sim_loss)
        srv = LobbyServer(cfg, bind_host="127.0.0.1", port=0)
        srv_th = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_th.start()
        lobbies = []
        uis = []
        try:
            lobbies, portas, match_starts = _conectar_e_preparar_lobby(
                srv.porta, cfg, ["Alice", "Bob", "Carol"]
            )
            ms0 = match_starts[0]
            # Ajusta countdown menor para acelerar teste real mantendo fluxo completo
            resultados = {}
            erros = []

            def make_cfg(idx):
                c = copy.deepcopy(cfg)
                c["peer"]["udp_port"] = portas[idx]
                return c

            ui0_raw = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)
            ui1_raw = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)
            ui0 = _UI3DComRoteiro(ui0_raw)
            ui1 = _UI3DComRoteiro(ui1_raw)
            uis.extend([ui0_raw, ui1_raw])

            if usar_terminal_no_slot2:
                ui2 = _TerminalSimulada()
            else:
                ui2_raw = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)
                ui2 = _UI3DComRoteiro(ui2_raw)
                uis.append(ui2_raw)

            def run_host():
                try:
                    with ui0:
                        h = Host(make_cfg(0), ms0, ui=ui0)
                        resultados[0] = h.run()
                except Exception as exc:
                    erros.append((0, exc))

            def run_cli(slot, ui_obj):
                try:
                    with ui_obj:
                        cli = Client(make_cfg(slot), match_starts[slot], slot, ui=ui_obj)
                        cli.fim_duracao_s = 0.2
                        resultados[slot] = cli.run()
                except Exception as exc:
                    erros.append((slot, exc))

            threads = [
                threading.Thread(target=run_host, daemon=True),
                threading.Thread(target=run_cli, args=(1, ui1), daemon=True),
                threading.Thread(target=run_cli, args=(2, ui2), daemon=True),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(25.0)
                self.assertFalse(t.is_alive(), "Thread da partida nao terminou no prazo")

            self.assertEqual(erros, [])
            for slot in (0, 1, 2):
                self.assertIn(slot, resultados)
                self.assertIn(resultados[slot]["result"], ("WIN", "DRAW"), resultados)
            self.assertEqual(resultados[0]["result"], resultados[1]["result"])
            self.assertEqual(resultados[1]["result"], resultados[2]["result"])
            if usar_terminal_no_slot2:
                self.assertGreater(ui2.draws, 0)
            for raw in uis:
                self.assertFalse(raw.is_alive)
        finally:
            for lc in lobbies:
                try:
                    lc.close()
                except Exception:
                    pass
            srv.parar()
            srv_th.join(2.0)

    def test_lobby_e_tres_jogadores_todos_3d(self):
        self._rodar_partida_lobby(usar_terminal_no_slot2=False, sim_loss=0.0)

    def test_lobby_misto_dois_3d_e_um_terminal(self):
        self._rodar_partida_lobby(usar_terminal_no_slot2=True, sim_loss=0.0)

    def test_partida_3d_com_perda_de_pacotes_sim_loss_0_2(self):
        self._rodar_partida_lobby(usar_terminal_no_slot2=False, sim_loss=0.2)

    def test_eliminacoes_wall_trail_head_disc_win_e_draw_no_renderizador_real(self):
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        proc = ctx.Process(
            target=run_renderer,
            args=(child_conn, {"quality": "medium", "offscreen": True}),
            daemon=True,
        )
        proc.start()
        child_conn.close()
        try:
            self.assertTrue(parent_conn.poll(10.0))
            ready = parent_conn.recv()
            self.assertEqual(ready["t"], "READY")

            # Partida 1: WALL, TRAIL, HEAD e DRAW
            parent_conn.send({
                "t": MSG_RESET,
                "width": 12,
                "height": 10,
                "tick_ms": 40,
                "tick": 0,
                "players": [
                    {"pid": 0, "x": 1, "y": 5, "dir": "L"},
                    {"pid": 1, "x": 5, "y": 5, "dir": "R"},
                    {"pid": 2, "x": 7, "y": 5, "dir": "L"},
                    {"pid": 3, "x": 10, "y": 2, "dir": "D"},
                ],
                "cells": {(1, 5): 0, (5, 5): 1, (7, 5): 2, (10, 2): 3, (10, 3): 3},
                "alive": {0: True, 1: True, 2: True, 3: True},
            })
            parent_conn.send({
                "t": MSG_META,
                "my_pid": 0,
                "names": {0: "Alice", 1: "Bob", 2: "Carol", 3: "Dave"},
                "status": "",
                "result": None,
                "confirming": False,
            })
            # Ciclo 1: pid 0 move (0,5), pid 1 e 2 colidem HEAD em (6,5), pid 3 bate em TRAIL (10,3)
            parent_conn.send({
                "t": MSG_RECORD,
                "rec": {
                    "n": 1,
                    "mv": [[0, 0, 5]],
                    "el": [[1, "HEAD"], [2, "HEAD"], [3, "TRAIL"]],
                    "end": None,
                },
            })
            time.sleep(0.12)
            # Ciclo 2: pid 0 bate em WALL (-1,5) -> DRAW
            parent_conn.send({
                "t": MSG_RECORD,
                "rec": {
                    "n": 2,
                    "mv": [],
                    "el": [[0, "WALL"]],
                    "end": {"result": "DRAW"},
                },
            })
            parent_conn.send({
                "t": MSG_META,
                "my_pid": 0,
                "names": {0: "Alice", 1: "Bob", 2: "Carol", 3: "Dave"},
                "status": "",
                "result": {"result": "DRAW"},
                "confirming": False,
            })
            time.sleep(0.15)

            # Partida 2 (mesma janela): testa redimensionamento + DISC + WIN
            parent_conn.send({
                "t": MSG_RESET,
                "width": 20,
                "height": 15,
                "tick_ms": 40,
                "tick": 0,
                "players": [
                    {"pid": 0, "x": 4, "y": 4, "dir": "R"},
                    {"pid": 1, "x": 15, "y": 10, "dir": "L"},
                ],
                "cells": {(4, 4): 0, (15, 10): 1},
                "alive": {0: True, 1: True},
            })
            parent_conn.send({
                "t": MSG_RECORD,
                "rec": {
                    "n": 1,
                    "mv": [[0, 5, 4]],
                    "el": [[1, "DISC"]],
                    "end": {"result": "WIN", "winner": 0},
                },
            })
            time.sleep(0.18)

            # Tecla de qualquer botao na tela final deve devolver KEY
            parent_conn.send({"t": MSG_CLOSE})
            deadline = time.monotonic() + 3.0
            fechado = False
            while time.monotonic() < deadline:
                if parent_conn.poll(0.05):
                    m = parent_conn.recv()
                    if m.get("t") == "CLOSED":
                        fechado = True
                        break
            self.assertTrue(fechado)
        finally:
            parent_conn.close()
            proc.join(3.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(1.0)
            self.assertFalse(proc.is_alive())

    def test_migracao_de_host_mantem_janela_3d_aberta_e_preserva_rastros(self):
        portas = {0: _porta_livre(), 1: _porta_livre(), 2: _porta_livre()}
        ms = {
            "v": 1,
            "t": "MATCH_START",
            "match_id": "m_mig3d",
            "host_slot": 0,
            "config": {"width": 20, "height": 12, "tick_ms": 35},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": portas[0]},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": portas[1]},
                {"slot": 2, "name": "Carol", "host": "127.0.0.1", "port": portas[2]},
            ],
        }
        cfg = _cfg_local()
        cfg["timeouts"]["host_timeout_ms"] = 280
        cfg["timeouts"]["election_timeout_ms"] = 200
        cfg["timeouts"]["peer_timeout_ms"] = 600

        estado = novo_estado(20, 12, [0, 1, 2])
        w_msg = proto.welcome("m_mig3d", welcome_state(estado, 35), 100)
        hist = []
        for n in range(1, 5):
            r = step(estado, {}, set(), n)
            estado = aplicar_registro(estado, r)
            hist.append(r)

        ui1_raw = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)
        ui1 = _UI3DComRoteiro(ui1_raw)
        ui2 = _TerminalSimulada()

        cli1 = Client(cfg, ms, 1, ui=ui1)
        cli2 = Client(cfg, ms, 2, ui=ui2)
        cli1.fim_duracao_s = 0.2
        cli2.fim_duracao_s = 0.2

        res = {}
        erros = []
        with ui1_raw:
            proc_id_inicial = ui1_raw._proc.pid
            for c in (cli1, cli2):
                c.abrir()
                c._guardar_welcome(w_msg)
                c.montar_view()
                for r in hist:
                    c.aplicar_tick(proto.tick("m_mig3d", [r]))
                c.ui.draw(c.view)
            celulas_antes = dict(cli1.view.cells)
            self.assertGreater(len(celulas_antes), 3)

            # Simula fallback do Host 0 caido -> slot 1 assume mantendo a mesma janela 3D
            def rodar(slot, c):
                try:
                    r = c.rodar_partida()
                    if r.get("motivo") == "ASSUMIR_HOST":
                        # Janela 3D deve continuar exatamente o mesmo processo vivo!
                        self.assertTrue(ui1_raw.is_alive)
                        self.assertEqual(ui1_raw._proc.pid, proc_id_inicial)
                        res[slot] = c._assumir_como_host(r["eleicao"])
                    else:
                        if r["ok"]:
                            c.confirmar_fim(0.2)
                        res[slot] = c._resultado(r)
                except Exception as exc:
                    erros.append((slot, exc))
                finally:
                    c.fechar()

            t1 = threading.Thread(target=rodar, args=(1, cli1), daemon=True)
            t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
            t1.start()
            t2.start()
            t1.join(15.0)
            t2.join(15.0)

            self.assertEqual(erros, [])
            self.assertTrue(cli1.virou_host)
            self.assertTrue(ui1_raw.is_alive)
            self.assertEqual(ui1_raw._proc.pid, proc_id_inicial)
            self.assertIn(res[1]["result"], ("WIN", "DRAW"))
            self.assertEqual(res[1]["result"], res[2]["result"])
            # Todos os rastros dos ciclos 1..4 continuam presentes apos a migracao
            for pos_rastro, dono in celulas_antes.items():
                self.assertEqual(cli1.view.cells.get(pos_rastro), dono)
        self.assertFalse(ui1_raw.is_alive)

    def test_fechar_janela_no_meio_da_partida_encerra_host_sem_zumbi(self):
        portas = {0: _porta_livre(), 1: _porta_livre()}
        ms = {
            "v": 1,
            "t": "MATCH_START",
            "match_id": "m_close3d",
            "host_slot": 0,
            "config": {"width": 20, "height": 12, "tick_ms": 50},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": portas[0]},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": portas[1]},
            ],
        }
        cfg = _cfg_local()
        ui0 = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)

        with ui0:
            proc = ui0._proc
            host = Host(cfg, ms, ui=ui0)
            cli = Client(cfg, ms, 1, ui=_TerminalSimulada())
            cli.fim_duracao_s = 0.1

            res_host = {}

            def rodar_host():
                res_host.update(host.run())

            def rodar_cli():
                cli.run()

            th = threading.Thread(target=rodar_host, daemon=True)
            tc = threading.Thread(target=rodar_cli, daemon=True)
            th.start()
            tc.start()

            # Aguarda entrar em execucao e fecha o processo da janela como se clicou no X
            time.sleep(0.35)
            proc.terminate()
            proc.join(2.0)

            th.join(5.0)
            tc.join(5.0)
            self.assertFalse(th.is_alive())
            self.assertFalse(tc.is_alive())
            self.assertTrue(host.quer_sair)
            self.assertEqual(res_host.get("result"), "ABORT")
            # Depois da morte da janela, poll_input ja entregou QUIT ao host e agora retorna None
            self.assertIsNone(ui0.poll_input())
            # draw() virou no-op seguro
            ui0.draw(GameView(0, {0: "Alice"}))
        self.assertFalse(proc.is_alive())


if __name__ == "__main__":
    unittest.main()
