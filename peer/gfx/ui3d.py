"""Interface gráfica 3D (`GraphicalUI`) em processo separado com fallback seguro.

Implementa exatamente a mesma interface da `TerminalUI` (`__enter__`,
`__exit__`, `draw`, `poll_input`, `wait_key`) para funcionar por duck typing
em `main.py`, `peer/host.py`, `peer/client.py` e `peer/ui.py:demo()`.
"""

import logging
import multiprocessing
import os
import sys
import time

from peer.gfx.bridge import (
    MSG_CLOSED,
    MSG_KEY,
    MSG_READY,
    BridgeParent,
    make_meta,
    make_record,
    make_reset,
)
from peer.gfx.palette import DEFAULT_TICK_MS, QUALITY_LEVELS

log = logging.getLogger("dualnode.gfx.ui3d")

_DIR_KEYS = {"U", "D", "L", "R"}


def _default_terminal_ui():
    from peer.ui import TerminalUI
    return TerminalUI()


def _env_flag(nome: str) -> bool:
    return os.environ.get(nome, "").strip().lower() in ("1", "true", "yes", "on")


def _freeze_result(res):
    if isinstance(res, dict):
        return tuple(sorted(res.items()))
    return res


def _snapshot_from_view(view) -> dict:
    """Extrai um snapshot completo de `GameView` (ou objeto compatível)."""
    if hasattr(view, "snapshot"):
        return view.snapshot()

    heads = getattr(view, "heads", {}) or {}
    dirs = getattr(view, "dirs", {}) or {}
    initial_dirs = getattr(view, "initial_dirs", {}) or {}
    players = []
    for pid in sorted(heads):
        x, y = heads[pid]
        d = dirs.get(pid) or initial_dirs.get(pid) or "R"
        players.append({"pid": pid, "x": x, "y": y, "dir": d})

    snap = {
        "width": int(getattr(view, "width", 0)),
        "height": int(getattr(view, "height", 0)),
        "tick_ms": int(getattr(view, "tick_ms", DEFAULT_TICK_MS) or DEFAULT_TICK_MS),
        "tick": int(getattr(view, "tick", 0)),
        "players": players,
        "cells": dict(getattr(view, "cells", {}) or {}),
        "alive": dict(getattr(view, "alive", {}) or {}),
        "reasons": dict(getattr(view, "reasons", {}) or {}),
        "countdown_ms": getattr(view, "countdown_ms", None),
        "t_welcome": getattr(view, "t_welcome", None),
        "result": getattr(view, "result", None),
    }
    for attr in (
        "powerups",
        "powerup_respawns",
        "speed_timers",
        "ghost_timers",
        "speed_charges",
        "ghost_charges",
        "ammo",
        "shoot_cooldowns",
        "bullets",
        "boost_timers",
        "portal_cooldowns",
    ):
        val = getattr(view, attr, None)
        if val is not None:
            snap[attr] = list(val) if isinstance(val, list) else dict(val)
    return snap


def _spawn_renderer_process(child_conn, options: dict):
    """Cria e inicia o processo filho usando `multiprocessing.get_context('spawn')`."""
    from peer.gfx.renderer import run_renderer

    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=run_renderer,
        args=(child_conn, options),
        name="dualnode-renderer-3d",
        daemon=False,
    )
    proc.start()
    return proc


class GraphicalUI:
    """Tela 3D do DualNode com a mesma API da `TerminalUI`."""

    def __init__(
        self,
        quality: str = "medium",
        offscreen: bool | None = None,
        fallback: bool = True,
        startup_timeout: float = 10.0,
        max_pending: int = 64,
        fallback_factory=None,
        process_factory=None,
    ) -> None:
        q = str(quality or "medium").lower()
        self.quality = q if q in QUALITY_LEVELS else "medium"
        self.offscreen = _env_flag("DUALNODE_OFFSCREEN") if offscreen is None else bool(offscreen)
        self.fallback = bool(fallback)
        self.startup_timeout = float(startup_timeout)
        self._max_pending = max(int(max_pending), 4)
        self._fallback_factory = fallback_factory or _default_terminal_ui
        self._process_factory = process_factory

        self._proc = None
        self._bridge: BridgeParent | None = None
        self._fallback_ui = None

        self._dead = False
        self._quit_pending = False
        self._quit_emitted = False
        self._pending_dir: str | None = None
        self._fire_pending: bool = False
        self._speed_pending: bool = False
        self._ghost_pending: bool = False
        self._any_key_seen = False

        self._observed_view = None
        self._observer_cb = None
        self._needs_reset = True
        self._last_meta = None
        self._last_tick_seen = 0

    @property
    def using_fallback(self) -> bool:
        """True se a interface caiu para o modo terminal."""
        return self._fallback_ui is not None

    @property
    def is_alive(self) -> bool:
        """True enquanto a janela 3D (ou fallback) estiver operacional."""
        if self._fallback_ui is not None:
            return True
        if self._dead or self._bridge is None:
            return False
        if self._proc is not None and not self._proc.is_alive():
            return False
        return not self._bridge.closed

    def __enter__(self):
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        options = {
            "quality": self.quality,
            "offscreen": self.offscreen,
        }
        proc = None
        try:
            if self._process_factory is not None:
                proc = self._process_factory(child_conn, options)
            else:
                proc = _spawn_renderer_process(child_conn, options)
        except Exception as exc:
            for c in (parent_conn, child_conn):
                try:
                    c.close()
                except OSError:
                    pass
            return self._handle_startup_failure(f"falha ao iniciar processo 3D: {exc}")

        try:
            child_conn.close()
        except OSError:
            pass

        pronto, motivo = self._aguardar_ready(proc, parent_conn)
        if not pronto:
            self._encerrar_processo(proc, parent_conn)
            return self._handle_startup_failure(motivo)

        self._proc = proc
        self._bridge = BridgeParent(parent_conn, max_pending=self._max_pending)
        self._dead = False
        self._quit_pending = False
        self._quit_emitted = False
        self._pending_dir = None
        self._fire_pending = False
        self._speed_pending = False
        self._ghost_pending = False
        self._any_key_seen = False
        self._needs_reset = True
        self._last_meta = None
        self._last_tick_seen = 0
        return self

    def _aguardar_ready(self, proc, conn) -> tuple[bool, str]:
        limite = time.monotonic() + max(self.startup_timeout, 0.1)
        while time.monotonic() < limite:
            try:
                if conn.poll(0.02):
                    msg = conn.recv()
                    tipo = msg.get("t") if isinstance(msg, dict) else None
                    if tipo == MSG_READY:
                        return True, ""
                    if tipo == MSG_CLOSED:
                        motivo = msg.get("reason") or "janela 3D fechada durante abertura"
                        return False, str(motivo)
            except (EOFError, BrokenPipeError, OSError, ValueError) as exc:
                return False, f"pipe fechado na inicializacao: {exc}"

            if proc is not None and not proc.is_alive():
                return False, f"renderizador encerrou prematuramente (exitcode={proc.exitcode})"

        return False, "tempo esgotado aguardando abertura da janela 3D"

    def _handle_startup_failure(self, motivo: str):
        if logging.getLogger().handlers:
            log.warning("UI 3D indisponivel (%s); ativando fallback", motivo)
        if not self.fallback:
            raise RuntimeError(f"Interface 3D falhou ao iniciar: {motivo}")
        print(f"[AVISO UI 3D] {motivo}. Voltando para TerminalUI.", file=sys.stderr)
        fb = self._fallback_factory()
        entered = fb.__enter__()
        self._fallback_ui = entered if entered is not None else fb
        self._fallback_ctx = fb
        return self

    def _encerrar_processo(self, proc, conn=None) -> None:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        if proc is None:
            return
        try:
            if proc.is_alive():
                proc.join(timeout=0.3)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=0.5)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=0.5)
        except Exception:
            pass

    def __exit__(self, *exc):
        self._detach_observer()

        if self._fallback_ui is not None:
            ctx_obj = getattr(self, "_fallback_ctx", self._fallback_ui)
            self._fallback_ui = None
            self._fallback_ctx = None
            return ctx_obj.__exit__(*exc)

        bridge, self._bridge = self._bridge, None
        proc, self._proc = self._proc, None

        if bridge is not None:
            if not self._dead:
                bridge.send_close()
            # Dá tempo para o filho receber CLOSE e sair normalmente antes do terminate
            if proc is not None:
                if proc.is_alive():
                    deadline = time.monotonic() + 0.2
                    while (
                        proc.is_alive()
                        and bridge.pending_count > 0
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.01)
                    try:
                        proc.join(timeout=1.0)
                    except Exception:
                        pass
                if proc.is_alive():
                    try:
                        proc.terminate()
                        proc.join(timeout=0.5)
                    except Exception:
                        pass
                if proc.is_alive():
                    try:
                        proc.kill()
                        proc.join(timeout=0.5)
                    except Exception:
                        pass
            bridge.close(flush_timeout=0.0)
        elif proc is not None:
            self._encerrar_processo(proc)

        self._dead = True
        return False

    # -- observação da GameView e sincronização --

    def _detach_observer(self) -> None:
        if self._observed_view is not None and self._observer_cb is not None:
            obs = getattr(self._observed_view, "observers", None)
            if isinstance(obs, list) and self._observer_cb in obs:
                obs.remove(self._observer_cb)
        self._observed_view = None
        self._observer_cb = None

    def _attach_observer(self, view) -> None:
        self._detach_observer()
        obs = getattr(view, "observers", None)
        if not isinstance(obs, list):
            self._observed_view = view
            self._observer_cb = None
            return

        def _on_event(kind: str, payload) -> None:
            if self._dead or self._bridge is None:
                return
            if self._bridge.closed:
                self._mark_dead()
                return
            if kind == "RESET":
                self._bridge.send_reset(make_reset(payload))
                self._needs_reset = False
                self._last_meta = None
                self._last_tick_seen = int(payload.get("tick", 0))
            elif kind == "RECORD":
                self._bridge.send_record(make_record(payload))
                self._last_tick_seen = int(payload.get("n", self._last_tick_seen))

        obs.append(_on_event)
        self._observed_view = view
        self._observer_cb = _on_event

    def _mark_dead(self) -> None:
        if not self._dead:
            self._dead = True
            if not self._quit_emitted:
                self._quit_pending = True

    def _drain_incoming(self) -> None:
        if self._bridge is None:
            return
        if self._proc is not None and not self._proc.is_alive():
            # Drena últimas mensagens antes de marcar como morto
            msgs = self._bridge.poll_incoming()
            self._processar_recebidas(msgs)
            self._mark_dead()
            return
        msgs = self._bridge.poll_incoming()
        self._processar_recebidas(msgs)
        if self._bridge.closed:
            self._mark_dead()

    def _processar_recebidas(self, msgs: list[dict]) -> None:
        for msg in msgs:
            if not isinstance(msg, dict):
                continue
            tipo = msg.get("t")
            if tipo == MSG_KEY:
                key = msg.get("key")
                if key == "QUIT":
                    if not self._quit_emitted:
                        self._quit_pending = True
                    self._any_key_seen = True
                elif key == "FIRE":
                    self._fire_pending = True
                    self._any_key_seen = True
                elif key == "USE_SPEED":
                    self._speed_pending = True
                    self._any_key_seen = True
                elif key == "USE_GHOST":
                    self._ghost_pending = True
                    self._any_key_seen = True
                elif key in _DIR_KEYS:
                    self._pending_dir = key
                    self._any_key_seen = True
                elif key is not None:
                    self._any_key_seen = True
            elif tipo == MSG_CLOSED:
                self._mark_dead()

    # -- API pública idêntica à TerminalUI --

    def draw(self, view) -> None:
        """Envia atualizações incrementais (ou RESET) ao renderizador sem bloquear."""
        if self._fallback_ui is not None:
            return self._fallback_ui.draw(view)
        if self._dead or self._bridge is None:
            return

        self._drain_incoming()
        if self._dead:
            return

        if self._bridge.consume_resync():
            self._needs_reset = True

        if view is not self._observed_view:
            self._attach_observer(view)
            self._needs_reset = True

        tick_atual = int(getattr(view, "tick", 0))
        if tick_atual < self._last_tick_seen:
            self._needs_reset = True

        if self._needs_reset:
            snap = _snapshot_from_view(view)
            if not self._bridge.send_reset(make_reset(snap)):
                if self._bridge.closed:
                    self._mark_dead()
                return
            self._needs_reset = False
            self._last_meta = None

        self._last_tick_seen = tick_atual

        my_pid = getattr(view, "my_pid", None)
        names = getattr(view, "names", {}) or {}
        status = getattr(view, "status", "") or ""
        result = getattr(view, "result", None)
        confirming = bool(getattr(view, "confirming", False))

        meta_key = (
            my_pid,
            tuple(sorted(names.items())),
            status,
            _freeze_result(result),
            confirming,
        )
        if meta_key != self._last_meta:
            if not self._bridge.send_meta(make_meta(my_pid, names, status, result, confirming)):
                if self._bridge.closed:
                    self._mark_dead()
                return
            self._last_meta = meta_key

    def poll_input(self) -> str | None:
        """Lê comandos vindos da janela 3D sem bloquear."""
        if self._fallback_ui is not None:
            return self._fallback_ui.poll_input()
        if self._bridge is None:
            if self._quit_pending and not self._quit_emitted:
                self._quit_emitted = True
                self._quit_pending = False
                return "QUIT"
            return None

        self._drain_incoming()

        if self._quit_pending and not self._quit_emitted:
            self._quit_emitted = True
            self._quit_pending = False
            self._pending_dir = None
            return "QUIT"

        direcao = self._pending_dir
        self._pending_dir = None
        return direcao

    def consume_fire(self) -> bool:
        """Retorna True uma vez se a tecla de disparo foi pressionada na janela 3D."""
        if self._fallback_ui is not None:
            fn = getattr(self._fallback_ui, "consume_fire", None)
            return bool(fn()) if callable(fn) else False
        if self._dead:
            return False
        if self._bridge is not None:
            self._drain_incoming()
        if self._fire_pending:
            self._fire_pending = False
            return True
        return False

    def consume_speed(self) -> bool:
        """Retorna True uma vez se a tecla de super velocidade (E) foi pressionada na janela 3D."""
        if self._fallback_ui is not None:
            fn = getattr(self._fallback_ui, "consume_speed", None)
            return bool(fn()) if callable(fn) else False
        if self._dead:
            return False
        if self._bridge is not None:
            self._drain_incoming()
        if self._speed_pending:
            self._speed_pending = False
            return True
        return False

    def consume_ghost(self) -> bool:
        """Retorna True uma vez se a tecla de sem colisão (R) foi pressionada na janela 3D."""
        if self._fallback_ui is not None:
            fn = getattr(self._fallback_ui, "consume_ghost", None)
            return bool(fn()) if callable(fn) else False
        if self._dead:
            return False
        if self._bridge is not None:
            self._drain_incoming()
        if self._ghost_pending:
            self._ghost_pending = False
            return True
        return False

    def wait_key(self) -> None:
        """Aguarda o jogador pressionar qualquer tecla na janela 3D ou fechá-la."""
        if self._fallback_ui is not None:
            return self._fallback_ui.wait_key()
        if self._dead or self._bridge is None:
            return

        self._drain_incoming()
        if self._dead:
            return

        # Descarta teclas acumuladas antes da tela final (como curses.flushinp())
        self._any_key_seen = False
        self._pending_dir = None
        self._fire_pending = False
        self._speed_pending = False
        self._ghost_pending = False
        self._quit_pending = False

        while not self._dead:
            if self._proc is not None and not self._proc.is_alive():
                self._mark_dead()
                break
            msgs = self._bridge.wait_incoming(timeout=0.05)
            self._processar_recebidas(msgs)
            if self._any_key_seen or self._dead or self._bridge.closed:
                break
