"""Testes de regressao para todas as correcoes do relatorio docs/BUG_AUDIT_REPORT.md."""

import copy
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from common import protocol as proto
from common.anticheat import RuntimeAntiCheat
from common.config import ConfigError, DEFAULTS, load_config
from common.game_logic import novo_estado, posicoes_iniciais, welcome_state
from common.simnet import SimSocket
from lobby.server import LobbyServer
from peer.client import Client, ErroPreparacao, ler_match_start
from peer.host import Host, configurar_log
from peer.lobby_client import LobbyClient, LobbyError
from peer.lobby_ui import WIDTH, box, choose_match
from peer.ui import GameView, ask_choice, ask_int


def _porta_livre():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestBugfixesCommon(unittest.TestCase):
    def test_bug14_versao_booleana_rejeitada(self):
        self.assertIsNone(proto.decode(b'{"v":true,"t":"HELLO","m":"m1","pid":1}'))
        self.assertIsNone(proto.decode_line(b'{"v":true,"t":"PING"}'))
        msg, code = proto.classify_line(b'{"v":true,"t":"PING"}')
        self.assertIsNone(msg)
        self.assertEqual(code, "BAD_FORMAT")

    def test_bug34_line_buffer_limpa_apos_line_too_long(self):
        buf = proto.LineBuffer()
        with self.assertRaises(proto.LineTooLong):
            buf.feed(b"a" * (proto.MAX_LINE_SIZE + 10))
        self.assertEqual(buf._buf, b"")
        res = buf.feed(proto.encode_line(proto.ping()))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["t"], "PING")

    def test_bug04_arenas_pequenas_geram_spawns_validos(self):
        for w, h in ((5, 5), (10, 10), (20, 15), (40, 20)):
            est = novo_estado(w, h, [0, 1, 2, 3])
            ws = welcome_state(est, 100)
            coords = set()
            for p in ws["players"]:
                self.assertTrue(0 <= p["x"] < w, (w, h, p))
                self.assertTrue(0 <= p["y"] < h, (w, h, p))
                self.assertNotIn((p["x"], p["y"]), coords)
                coords.add((p["x"], p["y"]))
            aud = RuntimeAntiCheat({"width": w, "height": h, "tick_ms": 100}, [0, 1, 2, 3])
            self.assertTrue(aud.verify_welcome(ws).ok, (w, h))
        self.assertEqual(posicoes_iniciais(40, 20)[0], (5, 5, "R"))

    def test_bug28_e_36_validacoes_config(self):
        def _carregar(dados):
            f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
            json.dump(dados, f)
            f.close()
            self.addCleanup(os.remove, f.name)
            return load_config(["--config", f.name])

        with self.assertRaises(ConfigError):
            _carregar({"peer": {"name": 123}})
        with self.assertRaises(ConfigError):
            _carregar({"peer": {"name": True}})
        with self.assertRaises(ConfigError):
            _carregar({"debug": {"log_level": "VERBOSE"}})
        with self.assertRaises(ConfigError):
            _carregar({"peer": {"advertise_host": "localhost"}})
        with self.assertRaises(ConfigError):
            _carregar({"peer": {"advertise_host": "0.0.0.0"}})
        with self.assertRaises(ConfigError):
            _carregar({"timeouts": {"hello_retry_ms": 5000, "hello_deadline_ms": 1000}})

    def test_bug09_simsocket_resiliente_a_oserror_e_fecha_socket(self):
        class FakeSock:
            def __init__(self):
                self.closed = False

            def sendto(self, dados, addr):
                raise OSError("network unreachable")

            def recvfrom(self, n):
                raise BlockingIOError

            def close(self):
                self.closed = True

        fake = FakeSock()
        sim = SimSocket(fake, loss=0.0, delay_ms=10.0)
        sim.sendto(b"oi", ("127.0.0.1", 9999))
        time.sleep(0.02)
        with self.assertRaises(BlockingIOError):
            sim.recvfrom(2048)
        sim.sendto(b"oi2", ("127.0.0.1", 9999))
        sim.close()
        self.assertTrue(fake.closed)


class TestBugfixesLobby(unittest.TestCase):
    def setUp(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["timeouts"]["lobby_ping_ms"] = 200
        cfg["timeouts"]["lobby_dead_ms"] = 1000
        cfg["anticheat"]["enabled"] = False
        self.srv = LobbyServer(cfg, bind_host="127.0.0.1", port=0)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.socks = []

    def tearDown(self):
        for s in self.socks:
            try:
                s.close()
            except OSError:
                pass
        self.srv.parar()
        self.th.join(2)

    def _raw(self):
        s = socket.create_connection(("127.0.0.1", self.srv.porta), timeout=2)
        self.socks.append(s)
        return s

    def _ler_uma(self, s):
        buf = proto.LineBuffer()
        s.settimeout(2.0)
        while True:
            dados = s.recv(4096)
            for m in buf.feed(dados):
                if m and m["t"] != "PING":
                    return m

    def test_bug01_udp_host_nao_string_rejeitado(self):
        s = self._raw()
        for ruim in (True, 167772161, ["127.0.0.1"]):
            linha = json.dumps({"v": 1, "t": "REGISTER", "name": "Evil",
                                "udp_port": 6001, "udp_host": ruim}).encode() + b"\n"
            s.sendall(linha)
            resp = self._ler_uma(s)
            self.assertEqual(resp["t"], "ERROR")
            self.assertEqual(resp["code"], "INVALID_PARAM")

    def test_bug08_advertise_host_loopback_explicito_preservado(self):
        self.srv.ip_lan = "192.168.99.10"
        c = LobbyClient("127.0.0.1", self.srv.porta, "Local", 6001,
                        udp_host="127.0.0.1", send_integrity=False)
        c.connect()
        try:
            j = next(o for o in self.srv.jogadores.values() if o.nome == "Local")
            self.assertEqual(j.udp_host, "127.0.0.1")
        finally:
            c.close()

    def test_bug27_nome_sala_com_caracteres_de_controle_rejeitado(self):
        c = LobbyClient("127.0.0.1", self.srv.porta, "Ana", 6001, send_integrity=False)
        c.connect()
        try:
            with self.assertRaises(LobbyError) as ctx:
                c.create_match("sala\x1b[31m", 3)
            self.assertEqual(ctx.exception.code, "INVALID_PARAM")
        finally:
            c.close()

    def test_bug16_connect_fecha_socket_em_erro(self):
        a = LobbyClient("127.0.0.1", self.srv.porta, "Dup", 6001, send_integrity=False)
        a.connect()
        b = LobbyClient("127.0.0.1", self.srv.porta, "Dup", 6002, send_integrity=False)
        try:
            with self.assertRaises(LobbyError):
                b.connect()
            self.assertIsNone(b.sock)
        finally:
            a.close()
            b.close()

    def test_bug06_eventos_antigos_nao_vazam_para_proxima_sala(self):
        a = LobbyClient("127.0.0.1", self.srv.porta, "A", 6001, send_integrity=False)
        a.connect()
        try:
            a.eventos.append(proto.match_cancelled("sala velha"))
            a.create_match("sala_nova", 3)
            self.assertEqual(a.poll_events(0), [])
        finally:
            a.close()


class TestBugfixesPeerUI(unittest.TestCase):
    def test_bug02_host_usa_debug_sim_loss_e_delay(self):
        p0, p1 = _porta_livre(), _porta_livre()
        ms = {
            "v": 1, "t": "MATCH_START", "match_id": "msim", "host_slot": 0,
            "config": {"width": 200, "height": 140, "tick_ms": 100},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": p0},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": p1},
            ],
        }
        cfg = copy.deepcopy(DEFAULTS)
        cfg["peer"]["bind_host"] = "127.0.0.1"
        cfg["debug"]["sim_loss"] = 0.25
        cfg["debug"]["sim_delay_ms"] = 40
        h = Host(cfg, ms)
        h._abrir_socket()
        try:
            self.assertIsInstance(h.sock, SimSocket)
            self.assertAlmostEqual(h.sock.loss, 0.25)
            self.assertAlmostEqual(h.sock.delay, 0.04)
        finally:
            h.sock.close()

    def test_bug29_configurar_log_sem_diretorio_e_com_nivel(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                configurar_log("simples.log", nivel="WARNING")
                self.assertTrue(os.path.exists("simples.log"))
            finally:
                os.chdir(cwd)

    def test_bug23_ler_match_start_valida_config(self):
        ms = {
            "v": 1, "t": "MATCH_START", "match_id": "m1", "host_slot": 0,
            "config": {"width": 200, "height": 140, "tick_ms": 0},
            "players": [
                {"slot": 0, "name": "A", "host": "127.0.0.1", "port": 6001},
                {"slot": 1, "name": "B", "host": "127.0.0.1", "port": 6002},
            ],
        }
        with self.assertRaises(ErroPreparacao):
            ler_match_start(ms, 1)

    def test_bug13_client_receber_nao_trava_sob_flood(self):
        p0, p1 = _porta_livre(), _porta_livre()
        ms = {
            "v": 1, "t": "MATCH_START", "match_id": "mflood", "host_slot": 0,
            "config": {"width": 200, "height": 140, "tick_ms": 100},
            "players": [
                {"slot": 0, "name": "A", "host": "127.0.0.1", "port": p0},
                {"slot": 1, "name": "B", "host": "127.0.0.1", "port": p1},
            ],
        }
        cfg = {"peer": {"bind_host": "127.0.0.1"}}
        cli = Client(cfg, ms, 1)
        cli.abrir()
        atacante = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for _ in range(120):
                atacante.sendto(b"lixo", ("127.0.0.1", p1))
            t0 = time.monotonic()
            res = cli.receber(0.05)
            self.assertIsNone(res)
            self.assertLess(time.monotonic() - t0, 0.5)
        finally:
            atacante.close()
            cli.fechar()

    def test_bug37_gameview_load_welcome_limpa_estado_anterior(self):
        v = GameView(0, {0: "A", 1: "B"})
        v.load_welcome({"width": 40, "height": 20, "players": [
            {"pid": 0, "x": 5, "y": 5, "dir": "R"},
            {"pid": 1, "x": 34, "y": 14, "dir": "L"},
        ]})
        v.apply_record({"n": 1, "mv": [[0, 6, 5]], "el": [[1, "WALL"]],
                        "end": {"result": "WIN", "winner": 0}})
        v.load_welcome({"width": 40, "height": 20, "players": [
            {"pid": 0, "x": 5, "y": 5, "dir": "R"},
        ]})
        self.assertEqual(v.tick, 0)
        self.assertIsNone(v.result)
        self.assertEqual(v.events, [])
        self.assertEqual(list(v.heads.keys()), [0])
        self.assertEqual(list(v.cells.keys()), [(5, 5)])

    def test_bug25_e_27_unicode_digit_e_truncamento_box(self):
        with mock.patch("builtins.input", side_effect=["²", "1"]):
            self.assertEqual(ask_choice("Menu", ["Um", "Dois"]), 0)
        with mock.patch("builtins.input", side_effect=["²", "3"]):
            self.assertEqual(ask_int("Max", 3, 4), 3)
        with mock.patch("builtins.input", side_effect=["²", "1"]):
            mid = choose_match([{"match_id": "m1", "name": "A" * 24,
                                 "host_name": "B" * 16, "players": 1, "max_players": 4}])
            self.assertEqual(mid, "m1")
        caixa = box("T" * 100, ["L" * 100])
        for linha in caixa.splitlines():
            self.assertEqual(len(linha), WIDTH)

    def test_bug15_readme_sem_marcadores_de_conflito(self):
        with open("README.md", encoding="utf-8") as f:
            txt = f.read()
        self.assertNotIn("<<<<<<<", txt)
        self.assertNotIn(">>>>>>>", txt)


if __name__ == "__main__":
    unittest.main()
