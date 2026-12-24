"""Ponte de comunicação via Pipe entre a interface do jogo e o renderizador 3D.

Garante que `draw()` nunca bloqueie a thread de rede (buffer limitado com
coalescência de `META` e descarte com ressicronização via `RESET` quando o
pipe enche). Não importa Panda3D.
"""

from collections import deque
import logging
import os
import pickle
import selectors
import threading
import time

log = logging.getLogger("dualnode.gfx.bridge")

# Tipos de mensagem: UI -> Renderizador
MSG_RESET = "RESET"
MSG_RECORD = "RECORD"
MSG_META = "META"
MSG_CLOSE = "CLOSE"

# Tipos de mensagem: Renderizador -> UI
MSG_READY = "READY"
MSG_KEY = "KEY"
MSG_CLOSED = "CLOSED"


def make_reset(snapshot: dict) -> dict:
    """Monta mensagem RESET a partir de um snapshot de `GameView`."""
    msg = dict(snapshot)
    msg["t"] = MSG_RESET
    return msg


def make_record(rec: dict) -> dict:
    """Monta mensagem RECORD com cópia rasa do registro de ciclo."""
    copia = {
        "n": int(rec["n"]),
        "mv": [list(m) for m in rec.get("mv", ())],
        "el": [list(e) for e in rec.get("el", ())],
        "end": dict(rec["end"]) if isinstance(rec.get("end"), dict) else rec.get("end"),
    }
    if "portals_used" in rec:
        copia["portals_used"] = [list(p) for p in rec["portals_used"]]
    if "boosts_activated" in rec:
        copia["boosts_activated"] = [int(pid) for pid in rec["boosts_activated"]]
    if "powerups_picked" in rec:
        copia["powerups_picked"] = [list(p) for p in rec["powerups_picked"]]
    if "speed_activated" in rec:
        copia["speed_activated"] = [int(pid) for pid in rec["speed_activated"]]
    if "ghost_activated" in rec:
        copia["ghost_activated"] = [int(pid) for pid in rec["ghost_activated"]]
    if "bullets_fired" in rec:
        copia["bullets_fired"] = [int(pid) for pid in rec["bullets_fired"]]
    if "bullets" in rec:
        copia["bullets"] = [list(b) for b in rec["bullets"]]
    if "bullet_hits" in rec:
        copia["bullet_hits"] = [list(h) for h in rec["bullet_hits"]]
    if "wraps_used" in rec:
        copia["wraps_used"] = [list(w) for w in rec["wraps_used"]]
    return {
        "t": MSG_RECORD,
        "rec": copia,
    }


def make_meta(my_pid, names, status, result, confirming) -> dict:
    """Monta mensagem META com informações de placar, status e fim."""
    return {
        "t": MSG_META,
        "my_pid": my_pid,
        "names": dict(names or {}),
        "status": "" if status is None else str(status),
        "result": dict(result) if isinstance(result, dict) else result,
        "confirming": bool(confirming),
    }


def make_close() -> dict:
    """Monta mensagem CLOSE pedindo encerramento limpo do renderizador."""
    return {"t": MSG_CLOSE}


def make_ready(info: dict | None = None) -> dict:
    """Monta mensagem READY enviada pelo renderizador após abrir a janela."""
    return {"t": MSG_READY, "info": dict(info or {})}


def make_key(key: str) -> dict:
    """Monta mensagem KEY enviada pelo renderizador para a UI."""
    return {"t": MSG_KEY, "key": key}


def make_closed(reason: str = "") -> dict:
    """Monta mensagem CLOSED indicando encerramento ou falha da janela 3D."""
    return {"t": MSG_CLOSED, "reason": str(reason)}


def _valid_fd(conn) -> int | None:
    """Devolve o descritor POSIX utilizável com `select`, ou None."""
    if os.name == "nt":
        return None
    fileno_fn = getattr(conn, "fileno", None)
    if fileno_fn is None:
        return None
    try:
        fd = fileno_fn()
    except (OSError, ValueError, TypeError):
        return None
    return fd if isinstance(fd, int) and fd >= 0 else None


class BridgeParent:
    """Lado pai (thread de rede) do Pipe não bloqueante para o renderizador 3D."""

    def __init__(self, conn, max_pending: int = 64) -> None:
        self._conn = conn
        self._max_pending = max(int(max_pending), 4)
        self._queue: deque[dict] = deque()
        self._lock = threading.Lock()
        self._wakeup = threading.Condition(self._lock)
        self._stop = False
        self._closed = False
        self._needs_resync = False
        self._writer = threading.Thread(
            target=self._writer_loop,
            name="dualnode-gfx-writer",
            daemon=True,
        )
        self._writer.start()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def needs_resync(self) -> bool:
        with self._lock:
            return self._needs_resync

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def consume_resync(self) -> bool:
        """Retorna e limpa a flag de necessidade de reenvio completo (`RESET`)."""
        with self._lock:
            valor = self._needs_resync
            self._needs_resync = False
            return valor

    def send_reset(self, msg: dict) -> bool:
        """Enfileira RESET descartando registros e resets pendentes obsoletos."""
        with self._lock:
            if self._closed or self._stop:
                return False
            self._queue.clear()
            self._queue.append(msg)
            self._needs_resync = False
            self._wakeup.notify()
            return True

    def send_record(self, msg: dict) -> bool:
        """Enfileira RECORD sem bloquear; se encher, descarta e marca resync."""
        with self._lock:
            if self._closed or self._stop:
                return False
            if self._needs_resync:
                return False
            if len(self._queue) >= self._max_pending:
                # Pipe/renderizador congestionado: descarta fila e força RESET no próximo draw()
                self._queue.clear()
                self._needs_resync = True
                self._wakeup.notify()
                return False
            self._queue.append(msg)
            self._wakeup.notify()
            return True

    def send_meta(self, msg: dict) -> bool:
        """Enfileira META coalescendo com qualquer META já pendente na fila."""
        with self._lock:
            if self._closed or self._stop:
                return False
            if self._queue:
                filtrada = deque(item for item in self._queue if item.get("t") != MSG_META)
                self._queue = filtrada
            self._queue.append(msg)
            self._wakeup.notify()
            return True

    def send_close(self) -> bool:
        """Enfileira pedido de fechamento do renderizador sem bloquear."""
        with self._lock:
            if self._closed or self._stop:
                return False
            self._queue.clear()
            self._queue.append(make_close())
            self._wakeup.notify()
            return True

    def poll_incoming(self) -> list[dict]:
        """Lê todas as mensagens já disponíveis do renderizador sem bloquear."""
        if self.closed:
            return []
        msgs: list[dict] = []
        while True:
            try:
                if not self._conn.poll(0):
                    break
                msgs.append(self._conn.recv())
            except (EOFError, BrokenPipeError, OSError, ValueError):
                self._mark_closed()
                break
        return msgs

    def wait_incoming(self, timeout: float = 0.05) -> list[dict]:
        """Aguarda até `timeout` segundos por mensagens do renderizador."""
        if self.closed:
            return []
        try:
            if self._conn.poll(max(0.0, float(timeout))):
                return self.poll_incoming()
        except (EOFError, BrokenPipeError, OSError, ValueError):
            self._mark_closed()
        return []

    def close(self, flush_timeout: float = 0.15) -> None:
        """Encerra a thread escritora e fecha a ponta local do Pipe."""
        with self._lock:
            if not self._stop and not self._closed and self._queue and flush_timeout > 0:
                self._wakeup.notify()
        if flush_timeout > 0 and self._writer.is_alive():
            limite = time.monotonic() + flush_timeout
            while time.monotonic() < limite:
                with self._lock:
                    if not self._queue or self._closed:
                        break
                time.sleep(0.01)

        with self._lock:
            self._stop = True
            self._closed = True
            self._queue.clear()
            self._wakeup.notify_all()

        if self._writer.is_alive():
            self._writer.join(timeout=0.5)

        if self._writer.is_alive():
            log.warning("Thread escritora do Pipe nao encerrou a tempo; evitando fechamento concorrente")
            return

        try:
            self._conn.close()
        except OSError:
            pass

    def _mark_closed(self) -> None:
        with self._lock:
            self._closed = True
            self._queue.clear()
            self._wakeup.notify_all()

    def _writer_loop(self) -> None:
        try:
            while True:
                with self._lock:
                    while not self._queue and not self._stop:
                        self._wakeup.wait(timeout=0.05)
                    if self._stop and not self._queue:
                        break
                    if self._stop and self._queue and self._queue[0].get("t") != MSG_CLOSE:
                        break
                    msg = self._queue.popleft()
                if not self._write_one(msg):
                    self._mark_closed()
                    break
        except Exception:
            log.exception("Erro inesperado na thread escritora do BridgeParent")
            self._mark_closed()

    def _write_one(self, msg: dict) -> bool:
        fd = _valid_fd(self._conn)
        if fd is not None:
            try:
                sel = selectors.DefaultSelector()
                sel.register(fd, selectors.EVENT_WRITE)
            except (OSError, ValueError):
                return False
            try:
                while True:
                    with self._lock:
                        if self._stop and msg.get("t") != MSG_CLOSE:
                            return False
                    try:
                        events = sel.select(timeout=0.05)
                    except (OSError, ValueError):
                        return False
                    if events:
                        break
                    with self._lock:
                        if self._stop:
                            return False
            finally:
                try:
                    sel.close()
                except OSError:
                    pass
        try:
            self._conn.send(msg)
            return True
        except (BrokenPipeError, EOFError, OSError, ValueError):
            return False
        except (pickle.PicklingError, TypeError) as exc:
            log.error("Falha ao serializar mensagem do Pipe (%s): %s", msg.get("t"), exc)
            return False


def drain_pipe(conn) -> tuple[list[dict], bool]:
    """Lê todas as mensagens pendentes no lado filho do Pipe sem bloquear.

    Retorna `(mensagens, pipe_fechado)`.
    """
    msgs: list[dict] = []
    fechado = False
    while True:
        try:
            if not conn.poll(0):
                break
            msgs.append(conn.recv())
        except (EOFError, BrokenPipeError, OSError, ValueError):
            fechado = True
            break
    return msgs, fechado
