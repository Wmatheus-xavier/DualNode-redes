"""Linha do tempo pura para interpolação suave dos ciclos do DualNode.

Mantém a exibição atrasada em um ciclo para interpolar sem prever o futuro,
enfileira rajadas de registros e acelera o consumo quando o atraso passa de
2 ciclos. Não importa Panda3D nem usa I/O.
"""

from collections import deque
import re
import time

from peer.gfx.palette import DEFAULT_TICK_MS, DELTA_TO_DIR
from common.game_logic import MAX_TRAIL_LENGTH_MAPA2, inferir_direcao_movimento
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_END,
    EVENT_MOVE,
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    PHASE_WAITING,
    BikeState,
    FrameState,
    GfxEvent,
)

_UNSET = object()
_RE_HOST_COUNTDOWN = re.compile(r"Come[cç]a em\s+(\d+)\s*s", re.IGNORECASE)


class Timeline:
    """Fila e interpolador temporal de registros de ciclo do DualNode."""

    def __init__(self, tick_ms: int = DEFAULT_TICK_MS) -> None:
        self._width = 0
        self._height = 0
        self._tick_ms = max(int(tick_ms or DEFAULT_TICK_MS), 1)
        self._tick = 0
        self._alpha = 0.0
        self._bikes: dict[int, BikeState] = {}
        self._cells: dict[tuple[int, int], int] = {}
        self._trails: dict[int, list[tuple[int, int]]] = {}
        self._max_trail_length: int | None = None
        self._queue: deque[dict] = deque()
        self._active: dict | None = None
        self._active_finished = False
        self._last_enqueued_n = 0
        self._cursor_t: float | None = None
        self._pending_events: list[GfxEvent] = []

        # Metadados da visualização
        self._my_pid: int | None = None
        self._names: dict[int, str] = {}
        self._status: str = ""
        self._result: dict | None = None
        self._deferred_result: dict | None = None
        self._confirming: bool = False

        # Contagem regressiva (host via status; client via countdown_ms/t_welcome)
        self._host_countdown_active = False
        self._host_countdown_secs: int | None = None
        self._pending_host_countdown_secs: int | None = None
        self._host_countdown_end_t: float | None = None
        self._host_go_received = False
        self._client_countdown_end_t: float | None = None
        self._pending_client_countdown_ms: int | None = None

        # Mapa 2.0: portais e boosts do ciclo ativo
        self._active_portals_used: list[tuple[int, float, float, float, float]] = []
        self._active_boosts_activated: list[int] = []

    @property
    def queue_size(self) -> int:
        """Quantidade de registros ainda aguardando na fila (além do ativo)."""
        return len(self._queue)

    @property
    def pending_cycles(self) -> int:
        """Total de ciclos pendentes de conclusão (ativo em andamento + fila)."""
        ativo = 1 if (self._active is not None and not self._active_finished) else 0
        return ativo + len(self._queue)

    def reset(
        self,
        width: int,
        height: int,
        players,
        tick_ms: int = DEFAULT_TICK_MS,
        *,
        tick: int = 0,
        cells: dict[tuple[int, int], int] | None = None,
        alive: dict[int, bool] | None = None,
        reasons: dict[int, str | None] | None = None,
        result: dict | None = None,
        countdown_ms: int | None = None,
        t_welcome: float | None = None,
        now: float | None = None,
    ) -> None:
        """Reinicia toda a timeline a partir do estado inicial ou de um snapshot."""
        self._width = int(width)
        self._height = int(height)
        self._tick_ms = max(int(tick_ms or DEFAULT_TICK_MS), 1)
        self._tick = max(int(tick), 0)
        self._queue.clear()
        self._active = None
        self._active_finished = self._tick > 0
        self._alpha = 1.0 if self._tick > 0 else 0.0
        self._last_enqueued_n = self._tick
        self._cursor_t = float(now) if now is not None else None
        self._result = dict(result) if isinstance(result, dict) else result
        self._deferred_result = None

        self._bikes = {}
        self._cells = {}
        self._trails = {}
        self._max_trail_length = (
            MAX_TRAIL_LENGTH_MAPA2
            if (self._width == 200 and self._height == 140)
            else None
        )
        alive_map = alive or {}
        reasons_map = reasons or {}

        for pid, x, y, d in self._normalizar_jogadores(players):
            pos = (int(x), int(y))
            vivo = bool(alive_map.get(pid, True))
            motivo = reasons_map.get(pid)
            self._bikes[pid] = BikeState(
                pid=pid,
                prev_cell=pos,
                cell=pos,
                dir=d,
                alive=vivo,
                reason=motivo,
            )
            self._cells[pos] = pid
            self._trails[pid] = [pos]

        if cells is not None:
            self._cells = {(int(cx), int(cy)): int(cpid) for (cx, cy), cpid in cells.items()}

        self._host_countdown_active = False
        self._host_countdown_secs = None
        self._pending_host_countdown_secs = None
        self._host_countdown_end_t = None
        self._host_go_received = False
        self._client_countdown_end_t = None
        self._pending_client_countdown_ms = None

        if self._tick == 0 and self._result is None and countdown_ms is not None and countdown_ms > 0:
            dur_s = countdown_ms / 1000.0
            if t_welcome is not None:
                if now is None or (-5.0 <= (now - t_welcome) <= 30.0):
                    self._client_countdown_end_t = float(t_welcome) + dur_s
                else:
                    self._client_countdown_end_t = float(now) + dur_s
            elif now is not None:
                self._client_countdown_end_t = float(now) + dur_s
            else:
                self._pending_client_countdown_ms = int(countdown_ms)

        self._pending_events = [GfxEvent(kind=EVENT_RESET, tick=self._tick)]

    def _normalizar_jogadores(self, players):
        """Aceita lista de dicts (WELCOME) ou dicionário {pid: dados}."""
        if isinstance(players, dict):
            itens = []
            for pid in sorted(players):
                info = players[pid]
                if isinstance(info, BikeState):
                    itens.append((pid, info.cell[0], info.cell[1], info.dir))
                elif isinstance(info, dict):
                    itens.append((pid, info["x"], info["y"], info.get("dir", "R")))
                else:
                    x, y = info[0], info[1]
                    d = info[2] if len(info) > 2 else "R"
                    itens.append((pid, x, y, d))
            return itens

        itens = []
        for p in players:
            if isinstance(p, BikeState):
                itens.append((p.pid, p.cell[0], p.cell[1], p.dir))
            else:
                itens.append((int(p["pid"]), p["x"], p["y"], p.get("dir", "R")))
        itens.sort(key=lambda item: item[0])
        return itens

    def push_record(self, rec: dict, now: float | None = None) -> None:
        """Enfileira um novo registro de ciclo mantendo ordem estrita por `n`."""
        agora = time.monotonic() if now is None else float(now)
        n = int(rec["n"])
        if n <= self._last_enqueued_n:
            return
        self._last_enqueued_n = n

        copia = {
            "n": n,
            "mv": [list(m) for m in rec.get("mv", ())],
            "el": [list(e) for e in rec.get("el", ())],
            "end": dict(rec["end"]) if isinstance(rec.get("end"), dict) else rec.get("end"),
        }
        if "portals_used" in rec:
            copia["portals_used"] = [list(p) for p in rec["portals_used"]]
        if "boosts_activated" in rec:
            copia["boosts_activated"] = [int(pid) for pid in rec["boosts_activated"]]

        if self._active is None or self._active_finished:
            self._activate_record(copia, agora)
        else:
            self._queue.append(copia)

    def set_meta(
        self,
        my_pid=_UNSET,
        names=_UNSET,
        status=_UNSET,
        result=_UNSET,
        confirming=_UNSET,
        now: float | None = None,
    ) -> None:
        """Atualiza metadados da partida vindos da view (nome, status, resultado)."""
        if my_pid is not _UNSET:
            self._my_pid = my_pid
        if names is not _UNSET:
            self._names = {int(k): str(v) for k, v in (names or {}).items()}
        if result is not _UNSET:
            copia_res = dict(result) if isinstance(result, dict) else result
            if copia_res is None:
                self._result = None
                self._deferred_result = None
            elif (self._active is not None and not self._active_finished) or self._queue:
                # Aguarda o ciclo final terminar sua interpolação antes de exibir ENDED
                self._deferred_result = copia_res
            else:
                self._result = copia_res
                self._deferred_result = None
        if confirming is not _UNSET:
            self._confirming = bool(confirming)
        if status is not _UNSET:
            self._status = "" if status is None else str(status)
            self._processar_status_countdown(self._status, now)

    def _processar_status_countdown(self, status: str, now: float | None) -> None:
        if self._tick > 0 or self._active is not None or self._result is not None:
            return
        m = _RE_HOST_COUNTDOWN.search(status)
        if m:
            secs = int(m.group(1))
            self._host_countdown_active = True
            self._host_go_received = False
            if self._host_countdown_secs != secs:
                self._host_countdown_secs = secs
                if now is not None:
                    self._host_countdown_end_t = float(now) + float(secs)
                else:
                    self._pending_host_countdown_secs = secs
        elif status.strip().upper().startswith("VAI") and self._host_countdown_active:
            self._host_go_received = True
            self._pending_host_countdown_secs = None
            self._host_countdown_end_t = float(now) if now is not None else 0.0

    def _activate_record(self, rec: dict, now: float) -> None:
        for bike in self._bikes.values():
            bike.prev_cell = bike.cell

        self._active = rec
        self._active_finished = False
        self._alpha = 0.0
        self._tick = rec["n"]
        if self._cursor_t is None or self._cursor_t < now:
            self._cursor_t = now

        # Ao começar os ciclos reais, encerra qualquer estado residual de contagem
        self._host_countdown_active = False
        self._pending_host_countdown_secs = None
        self._client_countdown_end_t = None
        self._pending_client_countdown_ms = None

        # Mapa 2.0: extrai portais e boosts deste registro
        self._active_portals_used = []
        if "portals_used" in rec:
            for p_data in rec["portals_used"]:
                pid, fx, fy, tx, ty = p_data
                self._active_portals_used.append((int(pid), float(fx), float(fy), float(tx), float(ty)))
        self._active_boosts_activated = []
        if "boosts_activated" in rec:
            self._active_boosts_activated = [int(pid) for pid in rec["boosts_activated"]]

        for pid, x, y in rec["mv"]:
            pid = int(pid)
            nx, ny = int(x), int(y)
            bike = self._bikes.get(pid)
            if bike is None:
                bike = BikeState(pid=pid, prev_cell=(nx, ny), cell=(nx, ny), dir="R", alive=True)
                self._bikes[pid] = bike
            ox, oy = bike.cell
            bike.prev_cell = (ox, oy)
            bike.cell = (nx, ny)
            deduzida, _ = inferir_direcao_movimento((ox, oy), (nx, ny), allow_boost=True)
            if deduzida is not None:
                bike.dir = deduzida
            self._pending_events.append(
                GfxEvent(kind=EVENT_MOVE, tick=rec["n"], pid=pid, cell=(nx, ny))
            )

        for pid, reason in rec["el"]:
            pid = int(pid)
            bike = self._bikes.get(pid)
            cell = None
            if bike is not None:
                bike.alive = False
                bike.reason = reason
                cell = bike.cell
            self._pending_events.append(
                GfxEvent(
                    kind=EVENT_ELIMINATED,
                    tick=rec["n"],
                    pid=pid,
                    cell=cell,
                    reason=reason,
                )
            )

    def _commit_active(self) -> None:
        if self._active is None or self._active_finished:
            return
        self._alpha = 1.0
        self._active_finished = True
        for pid, x, y in self._active["mv"]:
            ipid = int(pid)
            pos = (int(x), int(y))
            self._cells[pos] = ipid
            trail = self._trails.setdefault(ipid, [])
            trail.append(pos)
            if self._max_trail_length is not None:
                while len(trail) > self._max_trail_length:
                    oldest = trail.pop(0)
                    if self._cells.get(oldest) == ipid:
                        del self._cells[oldest]
        end = self._active.get("end")
        if end is not None:
            fim = dict(end) if isinstance(end, dict) else end
            self._result = fim
            self._deferred_result = None
            self._pending_events.append(
                GfxEvent(kind=EVENT_END, tick=self._active["n"], result=fim)
            )
        elif not self._queue and self._deferred_result is not None:
            self._result = self._deferred_result
            self._deferred_result = None

    def _catchup_speed(self) -> float:
        """Retorna fator de velocidade (>1 quando o atraso passa de 2 ciclos)."""
        pending = self.pending_cycles
        if pending <= 2:
            return 1.0
        return min(8.0, 1.0 + 0.75 * (pending - 2))

    def _resolver_fase_e_countdown(self, now: float) -> tuple[str, float]:
        if self._result is not None:
            return PHASE_ENDED, 0.0
        if self._tick > 0 or self._active is not None:
            return PHASE_PLAYING, 0.0

        if self._host_countdown_active:
            if self._host_go_received:
                return PHASE_COUNTDOWN, 0.0
            if self._pending_host_countdown_secs is not None:
                alvo = now + float(self._pending_host_countdown_secs)
                if self._host_countdown_end_t is None:
                    self._host_countdown_end_t = alvo
                else:
                    # Evita voltar para trás ao receber novo segundo inteiro do host
                    self._host_countdown_end_t = min(self._host_countdown_end_t, alvo)
                self._pending_host_countdown_secs = None
            rem = max(0.0, (self._host_countdown_end_t or now) - now)
            return PHASE_COUNTDOWN, rem

        if self._pending_client_countdown_ms is not None:
            self._client_countdown_end_t = now + self._pending_client_countdown_ms / 1000.0
            self._pending_client_countdown_ms = None

        if self._client_countdown_end_t is not None:
            rem = self._client_countdown_end_t - now
            if rem > 0.0:
                return PHASE_COUNTDOWN, rem
            return PHASE_WAITING, 0.0

        return PHASE_WAITING, 0.0

    def sample(self, now: float | None = None) -> FrameState:
        """Avança a linha do tempo até `now` e devolve o `FrameState` atual."""
        agora = time.monotonic() if now is None else float(now)
        if self._cursor_t is None:
            self._cursor_t = agora

        dt_rem = max(0.0, agora - self._cursor_t)
        self._cursor_t = agora

        tick_s = self._tick_ms / 1000.0
        while dt_rem > 0.0 and self._active is not None and not self._active_finished:
            speed = self._catchup_speed()
            rate = speed / tick_s
            need_dt = (1.0 - self._alpha) / rate
            if dt_rem < need_dt:
                self._alpha += dt_rem * rate
                dt_rem = 0.0
            else:
                dt_rem -= need_dt
                self._commit_active()
                if self._queue:
                    proximo = self._queue.popleft()
                    self._activate_record(proximo, agora)
                else:
                    break

        # Se a transição acabou no limite exato e já há próximo na fila, ativa-o
        if self._active_finished and self._queue:
            proximo = self._queue.popleft()
            self._activate_record(proximo, agora)

        phase, countdown_s = self._resolver_fase_e_countdown(agora)

        bikes_copy = {
            pid: BikeState(
                pid=b.pid,
                prev_cell=b.prev_cell,
                cell=b.cell,
                dir=b.dir,
                alive=b.alive,
                reason=b.reason,
            )
            for pid, b in self._bikes.items()
        }
        events = self._pending_events
        self._pending_events = []

        return FrameState(
            width=self._width,
            height=self._height,
            tick_ms=self._tick_ms,
            tick=self._tick,
            alpha=max(0.0, min(1.0, self._alpha)),
            phase=phase,
            countdown_s=countdown_s,
            bikes=bikes_copy,
            events=events,
            my_pid=self._my_pid,
            names=dict(self._names),
            status=self._status,
            result=dict(self._result) if isinstance(self._result, dict) else self._result,
            confirming=self._confirming,
            cells=dict(self._cells),
            trail_tails={
                pid: t[0]
                for pid, t in self._trails.items()
                if t and self._max_trail_length is not None and len(t) >= self._max_trail_length
            },
            portals_used=list(self._active_portals_used),
            boosts_activated=list(self._active_boosts_activated),
        )
