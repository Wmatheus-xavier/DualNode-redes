"""Testes da ponte, ciclo de vida da GraphicalUI, fallback e modo offscreen."""

import multiprocessing
import os
import sys
import time
import unittest
from unittest import mock

import main as main_mod
import peer.gfx as gfx_mod
from peer.gfx import (
    configurar_ui,
    criar_ui,
    resetar_config_ui,
    resolver_modo_ui,
    resolver_qualidade,
)
from peer.gfx.bridge import (
    MSG_CLOSE,
    MSG_META,
    MSG_RECORD,
    MSG_RESET,
    BridgeParent,
    make_closed,
    make_key,
    make_ready,
    make_record,
    make_reset,
)
from peer.gfx.ui3d import GraphicalUI
from peer.ui import GameView, TerminalUI


class _FakeTerminalUI:
    def __init__(self):
        self.entrou = False
        self.saiu = False
        self.draws = 0
        self.teclas = ["R"]

    def __enter__(self):
        self.entrou = True
        return self

    def __exit__(self, *exc):
        self.saiu = True
        return False

    def draw(self, view):
        self.draws += 1

    def poll_input(self):
        return self.teclas.pop(0) if self.teclas else None

    def wait_key(self):
        pass


class _FakeProcess:
    def __init__(self, alive=True, exitcode=0):
        self._alive = alive
        self.exitcode = exitcode
        self.terminated = False
        self.killed = False
        self.joined = 0

    def is_alive(self):
        return self._alive

    def join(self, timeout=None):
        self.joined += 1

    def terminate(self):
        self.terminated = True
        self._alive = False

    def kill(self):
        self.killed = True
        self._alive = False


def _stub_ready_worker(child_conn, options):
    """Processo spawn simples de teste que simula o protocolo do renderizador."""
    child_conn.send(make_ready({"stub": True}))
    try:
        while True:
            if not child_conn.poll(0.05):
                continue
            msg = child_conn.recv()
            if msg.get("t") == MSG_CLOSE:
                break
            if msg.get("t") == MSG_META and msg.get("status") == "PING_KEY":
                child_conn.send(make_key("U"))
                child_conn.send(make_key("L"))
    except (EOFError, BrokenPipeError):
        pass
    finally:
        child_conn.close()


def _stub_hanging_worker(child_conn, options):
    """Processo que envia READY mas ignora CLOSE e nao drena o pipe."""
    child_conn.send(make_ready({"stub": True}))
    try:
        time.sleep(10.0)
    except Exception:
        pass


def _spawn_helper(target, child_conn, options):
    ctx = multiprocessing.get_context("spawn")
    p = ctx.Process(target=target, args=(child_conn, options), daemon=True)
    p.start()
    return p


class TestSelecaoEFallback(unittest.TestCase):
    def setUp(self):
        resetar_config_ui()

    def tearDown(self):
        resetar_config_ui()

    def test_selecao_por_cli_e_env(self):
        with mock.patch.dict(os.environ, {"DUALNODE_UI": "terminal", "DUALNODE_QUALITY": "high"}):
            self.assertEqual(resolver_modo_ui(), "terminal")
            self.assertEqual(resolver_qualidade(), "high")
            configurar_ui(ui_mode="3d", quality="low")
            self.assertEqual(resolver_modo_ui(), "3d")
            self.assertEqual(resolver_qualidade(), "low")
            self.assertIsInstance(criar_ui(modo="terminal"), TerminalUI)

    def test_fallback_quando_panda3d_ausente(self):
        with mock.patch.dict(sys.modules, {"panda3d": None, "panda3d.core": None}):
            self.assertFalse(gfx_mod.panda3d_disponivel())
            ui = criar_ui(modo="3d")
            self.assertIsInstance(ui, TerminalUI)

    def test_main_parse_args_aceita_ui_e_quality(self):
        with mock.patch.object(sys, "argv", ["main.py", "--ui", "terminal", "--quality", "high"]):
            cfg, args = main_mod.parse_args()
        self.assertEqual(args.ui, "terminal")
        self.assertEqual(args.quality, "high")
        self.assertEqual(cfg["lobby"]["port"], 5000)

    def test_fallback_quando_janela_falha_no_enter(self):
        fake_fb = _FakeTerminalUI()

        def fail_factory(child_conn, options):
            child_conn.send(make_closed("Could not open window."))
            child_conn.close()
            return _FakeProcess(alive=False, exitcode=0)

        ui = GraphicalUI(
            fallback=True,
            startup_timeout=1.0,
            fallback_factory=lambda: fake_fb,
            process_factory=fail_factory,
        )
        with ui as ctx:
            self.assertTrue(ui.using_fallback)
            self.assertTrue(fake_fb.entrou)
            view = GameView(0, {0: "A"})
            ctx.draw(view)
            self.assertEqual(fake_fb.draws, 1)
            self.assertEqual(ctx.poll_input(), "R")
        self.assertTrue(fake_fb.saiu)

    def test_fallback_automatico_onscreen_sem_display_real(self):
        if not gfx_mod.panda3d_disponivel():
            self.skipTest("Panda3D indisponivel")
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            # No sandbox sem socket grafico, ShowBase onscreen falha mesmo com env var
            pass
        fake_fb = _FakeTerminalUI()
        with mock.patch.dict(os.environ, {"DUALNODE_OFFSCREEN": ""}):
            ui = GraphicalUI(
                quality="low",
                offscreen=False,
                fallback=True,
                startup_timeout=5.0,
                fallback_factory=lambda: fake_fb,
            )
            with ui as ctx:
                if not ui.using_fallback:
                    self.skipTest("Display grafico disponivel neste ambiente")
                self.assertTrue(fake_fb.entrou)
                ctx.draw(GameView(0, {0: "A"}))
                self.assertEqual(fake_fb.draws, 1)
            self.assertTrue(fake_fb.saiu)


class TestBridgeENaoBloqueio(unittest.TestCase):
    def test_pipe_cheio_descarta_records_sem_bloquear_e_pede_resync(self):
        # Fake conn lento/bloqueado que segura envios para encher a fila interna
        class _SlowConn:
            def __init__(self):
                self.sent = []
                self.gate = False

            def send(self, obj):
                while not self.gate:
                    time.sleep(0.01)
                self.sent.append(obj)

            def poll(self, timeout=0):
                return False

            def close(self):
                self.gate = True

        conn = _SlowConn()
        bridge = BridgeParent(conn, max_pending=5)
        try:
            t0 = time.monotonic()
            for n in range(1, 200):
                bridge.send_record(make_record({"n": n, "mv": [[0, n, 5]], "el": [], "end": None}))
            dur = time.monotonic() - t0
            self.assertLess(dur, 0.2)
            self.assertTrue(bridge.consume_resync())

            # RESET limpa a fila e libera novamente
            self.assertTrue(bridge.send_reset(make_reset({"width": 40, "height": 20, "players": []})))
            self.assertFalse(bridge.needs_resync)
        finally:
            conn.gate = True
            bridge.close(flush_timeout=0.05)


class TestGraphicalUILifecycle(unittest.TestCase):
    def test_observers_gameview_antes_do_primeiro_draw_e_migracao(self):
        # Usa process_factory em memoria com Pipe real para inspecionar mensagens enviadas
        pipes = {}

        def fake_proc(child_conn, options):
            from multiprocessing.connection import Connection
            dup_conn = Connection(os.dup(child_conn.fileno()))
            pipes["child"] = dup_conn
            dup_conn.send(make_ready({"stub": True}))
            return _FakeProcess(alive=True)

        ui = GraphicalUI(fallback=False, startup_timeout=2.0, process_factory=fake_proc)
        try:
            with ui:
                child = pipes["child"]
                view = GameView(0, {0: "Alice", 1: "Bob"})
                view.load_welcome({
                    "width": 40,
                    "height": 20,
                    "tick_ms": 100,
                    "players": [
                        {"pid": 0, "x": 5, "y": 5, "dir": "R"},
                        {"pid": 1, "x": 34, "y": 14, "dir": "L"},
                    ],
                })
                # Primeira chamada a draw envia RESET completo mesmo com load_welcome antes
                ui.draw(view)
                time.sleep(0.05)
                msgs = []
                while child.poll(0.02):
                    msgs.append(child.recv())
                tipos = [m["t"] for m in msgs]
                self.assertEqual(tipos[0], MSG_RESET)
                self.assertIn(MSG_META, tipos)

                # apply_record dispara RECORD automaticamente via observer
                view.apply_record({"n": 1, "mv": [[0, 6, 5]], "el": [], "end": None})
                ui.draw(view)
                time.sleep(0.05)
                msgs2 = []
                while child.poll(0.02):
                    msgs2.append(child.recv())
                self.assertTrue(any(m["t"] == MSG_RECORD and m["rec"]["n"] == 1 for m in msgs2))

                # load_state (migracao) dispara RESET completo
                view.load_state({
                    "width": 40,
                    "height": 20,
                    "heads": {0: (6, 5), 1: (34, 14)},
                    "cells": {(5, 5): 0, (6, 5): 0, (34, 14): 1},
                    "alive": {0: True, 1: False},
                }, tick=1)
                time.sleep(0.05)
                msgs3 = []
                while child.poll(0.02):
                    msgs3.append(child.recv())
                self.assertTrue(any(m["t"] == MSG_RESET and m["tick"] == 1 for m in msgs3))

                # Botões de superpoderes chegam via consume_speed() e consume_ghost()
                child.send(make_key("USE_SPEED"))
                child.send(make_key("USE_GHOST"))
                time.sleep(0.03)
                self.assertTrue(ui.consume_speed())
                self.assertFalse(ui.consume_speed())
                self.assertTrue(ui.consume_ghost())
                self.assertFalse(ui.consume_ghost())

                # Fechamento pelo filho faz poll_input devolver QUIT uma unica vez e draw virar no-op
                child.send(make_key("U"))
                child.send(make_key("R"))
                self.assertEqual(ui.poll_input(), "R")
                child.send(make_closed("window_closed"))
                time.sleep(0.03)
                self.assertEqual(ui.poll_input(), "QUIT")
                self.assertIsNone(ui.poll_input())
                ui.draw(view)  # nao quebra e vira no-op
        finally:
            if "child" in pipes:
                pipes["child"].close()

    def test_spawn_real_e_terminate_sem_zumbi(self):
        ui = GraphicalUI(
            fallback=False,
            startup_timeout=5.0,
            process_factory=lambda cc, opts: _spawn_helper(_stub_ready_worker, cc, opts),
        )
        with ui:
            view = GameView(0, {0: "Voce"})
            view.load_welcome({"width": 40, "height": 20, "players": [{"pid": 0, "x": 5, "y": 5, "dir": "R"}]})
            view.status = "PING_KEY"
            ui.draw(view)
            deadline = time.monotonic() + 2.0
            recebido = None
            while time.monotonic() < deadline:
                recebido = ui.poll_input()
                if recebido is not None:
                    break
                time.sleep(0.02)
            self.assertEqual(recebido, "L")
            proc = ui._proc
        self.assertFalse(proc.is_alive())

    def test_processo_teimoso_e_encerrado_com_terminate_no_exit(self):
        ui = GraphicalUI(
            fallback=False,
            startup_timeout=5.0,
            process_factory=lambda cc, opts: _spawn_helper(_stub_hanging_worker, cc, opts),
        )
        with ui:
            proc = ui._proc
            self.assertTrue(proc.is_alive())
        self.assertFalse(proc.is_alive())

    def test_wait_key_descarta_teclas_antigas_e_libera_com_any(self):
        pipes = {}

        def fake_proc(child_conn, options):
            from multiprocessing.connection import Connection
            dup_conn = Connection(os.dup(child_conn.fileno()))
            pipes["child"] = dup_conn
            dup_conn.send(make_ready({"stub": True}))
            return _FakeProcess(alive=True)

        ui = GraphicalUI(fallback=False, startup_timeout=2.0, process_factory=fake_proc)
        try:
            with ui:
                child = pipes["child"]
                child.send(make_key("U"))
                time.sleep(0.02)

                def enviar_tarde():
                    time.sleep(0.08)
                    child.send(make_key("ANY"))

                import threading
                t = threading.Thread(target=enviar_tarde, daemon=True)
                t.start()
                t0 = time.monotonic()
                ui.wait_key()
                dur = time.monotonic() - t0
                t.join(1.0)
                self.assertGreaterEqual(dur, 0.05)
        finally:
            if "child" in pipes:
                pipes["child"].close()

    def test_offscreen_real_com_panda3d(self):
        if not gfx_mod.panda3d_disponivel():
            self.skipTest("Panda3D indisponivel")
        ui = GraphicalUI(quality="low", offscreen=True, fallback=False, startup_timeout=10.0)
        with ui:
            self.assertTrue(ui.is_alive)
            self.assertFalse(ui.using_fallback)
            view = GameView(0, {0: "Voce", 1: "Bot"})
            view.load_welcome({
                "width": 40,
                "height": 20,
                "tick_ms": 100,
                "players": [
                    {"pid": 0, "x": 5, "y": 5, "dir": "R"},
                    {"pid": 1, "x": 34, "y": 14, "dir": "L"},
                ],
            })
            ui.draw(view)
            view.apply_record({"n": 1, "mv": [[0, 6, 5], [1, 33, 14]], "el": [], "end": None})
            ui.draw(view)
            time.sleep(0.15)
            proc = ui._proc
        self.assertFalse(proc.is_alive())

    def test_draw_nunca_bloqueia_e_reenvia_reset_apos_overflow(self):
        pipes = {}

        def fake_proc(child_conn, options):
            from multiprocessing.connection import Connection
            dup_conn = Connection(os.dup(child_conn.fileno()))
            pipes["child"] = dup_conn
            dup_conn.send(make_ready({"stub": True}))
            return _FakeProcess(alive=True)

        ui = GraphicalUI(
            fallback=False,
            startup_timeout=2.0,
            max_pending=4,
            process_factory=fake_proc,
        )
        try:
            with ui:
                child = pipes["child"]
                view = GameView(0, {0: "Alice"})
                view.load_welcome({
                    "width": 40,
                    "height": 20,
                    "tick_ms": 100,
                    "players": [{"pid": 0, "x": 5, "y": 5, "dir": "R"}],
                })
                ui.draw(view)
                # Drena RESET/META iniciais e simula pipe congestionado no writer
                time.sleep(0.03)
                while child.poll(0.01):
                    child.recv()

                import threading
                liberar = threading.Event()
                orig_send = ui._bridge._conn.send

                class _ConnProxy:
                    def __init__(self, real):
                        self._real = real

                    def send(self, obj):
                        liberar.wait(timeout=1.0)
                        return self._real.send(obj)

                    def poll(self, timeout=0):
                        return self._real.poll(timeout)

                    def recv(self):
                        return self._real.recv()

                    def close(self):
                        liberar.set()
                        return self._real.close()

                ui._bridge._conn = _ConnProxy(ui._bridge._conn)
                t0 = time.monotonic()
                for n in range(1, 30):
                    view.apply_record({"n": n, "mv": [[0, 5 + (n % 30), 5]], "el": [], "end": None})
                dur = time.monotonic() - t0
                self.assertLess(dur, 0.2)
                self.assertTrue(ui._bridge.needs_resync)

                liberar.set()
                ui.draw(view)
                time.sleep(0.05)
                ultimos = []
                while child.poll(0.02):
                    ultimos.append(child.recv())
                self.assertTrue(any(m["t"] == MSG_RESET and m["tick"] == 29 for m in ultimos))
                # Restaura referencia real antes de fechar
                ui._bridge._conn = ui._bridge._conn._real
                self.assertIsNotNone(orig_send)
        finally:
            if "child" in pipes:
                pipes["child"].close()

    def test_criar_ui_sem_panda3d_respeita_fallback_false(self):
        with unittest.mock.patch("peer.gfx.panda3d_disponivel", return_value=False):
            with self.assertRaises(RuntimeError):
                criar_ui(modo="3d", fallback=False)

    def test_bridge_payload_nao_serializavel_marca_fechado_com_seguranca(self):
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        bridge = BridgeParent(parent_conn, max_pending=8)
        try:
            with self.assertLogs("dualnode.gfx.bridge", level="ERROR"):
                bridge.send_reset({"t": MSG_RESET, "bad": lambda x: x})
                limite = time.monotonic() + 1.0
                while not bridge.closed and time.monotonic() < limite:
                    time.sleep(0.01)
            self.assertTrue(bridge.closed)
        finally:
            bridge.close()
            child_conn.close()

    def test_gameview_notify_registra_log_quando_observador_falha(self):
        view = GameView(0, {0: "A"})

        def _quebrado(_kind, _payload):
            raise RuntimeError("falha simulada")

        view.observers.append(_quebrado)
        with self.assertLogs("dualnode.ui", level="ERROR"):
            view.load_welcome({"width": 10, "height": 10, "players": [{"pid": 0, "x": 1, "y": 1, "dir": "R"}]})

    def test_parse_int_opt_rejeita_bool_negativos_e_texto_invalido(self):
        import logging
        from peer.gfx.renderer import _parse_int_opt

        lg = logging.getLogger("dualnode.gfx.renderer.test")
        self.assertEqual(_parse_int_opt("25", 18, "F", lg, min_val=1), 25)
        self.assertEqual(_parse_int_opt("0", None, "T", lg, min_val=0), 0)
        self.assertEqual(_parse_int_opt(True, 18, "F", lg, min_val=1), 18)
        self.assertEqual(_parse_int_opt(-5, 18, "F", lg, min_val=1), 18)
        self.assertIsNone(_parse_int_opt("abc", None, "T", lg, min_val=0))


if __name__ == "__main__":
    unittest.main()
