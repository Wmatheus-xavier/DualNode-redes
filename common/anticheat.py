"""Auditor determinístico em tempo de execução (Camada 2 do Anti-Cheat).

Mesmo que um Host malicioso consiga falsificar a resposta de hash de arquivos
da Camada 1, cada Client audita independentemente o WELCOME e todos os TICKs
publicados pelo Host contra as regras determinísticas de `common/game_logic.py`.

Detecta:
  - Alteração do estado inicial no WELCOME (arena, tick_ms, spawns ou jogadores)
  - Pulos/retrocessos de número de ciclo (n) ou ticks após o fim da partida
  - Teleporte, movimento diagonal ou permanência parada de moto viva
  - Inversão ilegal de 180 graus (OPOSTO)
  - Atravessar paredes, obstáculos ou rastros (inclusive na célula intermediária do boost)
  - Sobreviver a colisão frontal (HEAD) na mesma célula
  - Ressurreição de jogador morto ou eliminação duplicada
  - Congelamento/omissão ilegal de jogador vivo
  - Adulteração ou omissão de portais (portals_used) e boosts (boosts_activated)
  - Eliminação falsa (WALL/TRAIL/HEAD fisicamente impossível naquele ciclo)
  - Declaração falsa de vencedor, empate ou fim prematuro/tardio
"""

from dataclasses import dataclass
import itertools

from common import game_logic
from common.game_logic import (
    DELTA,
    OPOSTO,
    POWERUP_TYPES,
    SUPER_SPEED_STEPS,
    avaliar_celula_estatica,
    celulas_cauda_liberadas,
    inferir_direcao_movimento,
    posicoes_iniciais,
    reconstruir_estado_welcome,
)

DELTA_TO_DIR = {delta: d for d, delta in DELTA.items()}
VALID_REASONS = ("WALL", "TRAIL", "HEAD", "DISC", "BULLET")
MAX_AUDIT_PLAYERS = 4


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass
class AuditResult:
    ok: bool
    code: str
    reason: str
    tick: int = None
    player_id: int = None

    def to_dict(self):
        return {
            "ok": self.ok,
            "code": self.code,
            "reason": self.reason,
            "tick": self.tick,
            "player_id": self.player_id,
        }


def _norm_bullets(bullets):
    out = []
    for b in bullets:
        if isinstance(b, dict):
            out.append((int(b["owner"]), int(b["x"]), int(b["y"]), str(b["dir"]), int(b["ttl"])))
        else:
            out.append((int(b[0]), int(b[1]), int(b[2]), str(b[3]), int(b[4])))
    return out


def _registros_equivalentes(sim, rec, mv_map, el_map):
    if {p: (x, y) for p, x, y in sim["mv"]} != mv_map:
        return False
    if {p: m for p, m in sim["el"]} != el_map:
        return False
    if sim["end"] != rec["end"]:
        return False
    sim_portals = sorted(tuple(x) for x in sim.get("portals_used", ()))
    rec_portals = sorted(tuple(x) for x in rec.get("portals_used", ()))
    if sim_portals != rec_portals:
        return False
    if sorted(sim.get("boosts_activated", ())) != sorted(rec.get("boosts_activated", ())):
        return False
    sim_pu = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in sim.get("powerups_picked", ()))
    rec_pu = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in rec.get("powerups_picked", ()))
    if sim_pu != rec_pu:
        return False
    if sorted(int(x) for x in sim.get("speed_activated", ())) != sorted(int(x) for x in rec.get("speed_activated", ())):
        return False
    if sorted(int(x) for x in sim.get("ghost_activated", ())) != sorted(int(x) for x in rec.get("ghost_activated", ())):
        return False
    if sorted(int(x) for x in sim.get("bullets_fired", ())) != sorted(int(x) for x in rec.get("bullets_fired", ())):
        return False
    if _norm_bullets(sim.get("bullets", ())) != _norm_bullets(rec.get("bullets", ())):
        return False
    sim_hits = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in sim.get("bullet_hits", ()))
    rec_hits = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in rec.get("bullet_hits", ()))
    if sim_hits != rec_hits:
        return False
    sim_wraps = sorted(tuple(int(v) for v in x) for x in sim.get("wraps_used", ()))
    rec_wraps = sorted(tuple(int(v) for v in x) for x in rec.get("wraps_used", ()))
    if sim_wraps != rec_wraps:
        return False
    return True


class RuntimeAntiCheat:
    """Espelha o estado do jogo no cliente e valida cada transição via `game_logic`."""

    def __init__(self, match_config, expected_pids):
        self.expected_width = match_config["width"]
        self.expected_height = match_config["height"]
        self.expected_tick_ms = match_config["tick_ms"]
        self.expected_pids = sorted(expected_pids)

        self.initialized = False
        self.finished = False
        self.last_tick = 0
        self.width = 0
        self.height = 0
        self.tick_ms = 0
        self._estado = None
        self.heads = {}
        self.dirs = {}
        self.alive = {}
        self.cells = {}
        self.trails = {}
        self.max_trail_length = None
        self.boost_timers = {}
        self.portal_cooldowns = {}
        self.speed_timers = {}
        self.ghost_timers = {}
        self.speed_charges = {}
        self.ghost_charges = {}
        self.ammo = {}
        self.shoot_cooldowns = {}
        self.powerups = {}
        self.powerup_respawns = {}
        self.bullets = []
        self.obstacles = set()
        self.boost_pads = set()
        self.portals = {}

    def _sync_refs(self):
        """Mantém aliases diretos para os contêineres de `self._estado`."""
        self.heads = self._estado["heads"]
        self.dirs = self._estado["dirs"]
        self.alive = self._estado["alive"]
        self.cells = self._estado["cells"]
        self.trails = self._estado["trails"]
        self.max_trail_length = self._estado["max_trail_length"]
        self.boost_timers = self._estado["boost_timers"]
        self.portal_cooldowns = self._estado["portal_cooldowns"]
        self.speed_timers = self._estado["speed_timers"]
        self.ghost_timers = self._estado["ghost_timers"]
        self.speed_charges = self._estado["speed_charges"]
        self.ghost_charges = self._estado["ghost_charges"]
        self.ammo = self._estado["ammo"]
        self.shoot_cooldowns = self._estado["shoot_cooldowns"]
        self.powerups = self._estado["powerups"]
        self.powerup_respawns = self._estado["powerup_respawns"]
        self.bullets = self._estado["bullets"]
        self.obstacles = self._estado["obstacles"]
        self.boost_pads = self._estado["boost_pads"]
        self.portals = self._estado["portals"]

    def verify_welcome(self, state):
        """Valida o estado inicial do WELCOME contra MATCH_START e `game_logic`."""
        if not isinstance(state, dict):
            return AuditResult(False, "WELCOME_INVALIDO", "Campo state do WELCOME ausente ou inválido")

        w, h = state.get("width"), state.get("height")
        tick_ms = state.get("tick_ms")
        if w != self.expected_width or h != self.expected_height:
            return AuditResult(
                False,
                "ARENA_ADULTERADA",
                f"Tamanho da arena no WELCOME ({w}x{h}) diverge do MATCH_START "
                f"({self.expected_width}x{self.expected_height})",
            )
        if tick_ms != self.expected_tick_ms:
            return AuditResult(
                False,
                "TICK_MS_ADULTERADO",
                f"tick_ms no WELCOME ({tick_ms}) diverge do MATCH_START ({self.expected_tick_ms})",
            )

        lista = state.get("players")
        if not isinstance(lista, list):
            return AuditResult(False, "WELCOME_INVALIDO", "Lista de jogadores ausente no WELCOME")
        if len(self.expected_pids) > MAX_AUDIT_PLAYERS or len(lista) > MAX_AUDIT_PLAYERS:
            return AuditResult(
                False,
                "WELCOME_INVALIDO",
                f"Quantidade de jogadores excede o limite auditável ({MAX_AUDIT_PLAYERS})",
            )

        spawns_esperados = posicoes_iniciais(w, h)
        vistos = {}
        for p in lista:
            if not isinstance(p, dict):
                return AuditResult(False, "WELCOME_INVALIDO", "Entrada de jogador mal formada no WELCOME")
            pid, x, y, d = p.get("pid"), p.get("x"), p.get("y"), p.get("dir")
            if not (_is_int(pid) and _is_int(x) and _is_int(y)) or d not in DELTA:
                return AuditResult(False, "WELCOME_INVALIDO", f"Dados iniciais inválidos para jogador {pid!r}")
            if pid in vistos:
                return AuditResult(False, "JOGADOR_DUPLICADO", f"Jogador {pid} duplicado no WELCOME", player_id=pid)
            if not (0 <= x < w and 0 <= y < h):
                return AuditResult(
                    False,
                    "SPAWN_FORA_DA_ARENA",
                    f"Posição inicial ({x},{y}) do jogador {pid} fora da arena {w}x{h}",
                    player_id=pid,
                )
            if pid in spawns_esperados and (x, y, d) != spawns_esperados[pid]:
                return AuditResult(
                    False,
                    "SPAWN_ADULTERADO",
                    f"Posição/direção inicial do jogador {pid} adulterada: "
                    f"recebido ({x},{y},{d}), esperado {spawns_esperados[pid]}",
                    player_id=pid,
                )
            if (x, y) in vistos.values():
                dono = next(k for k, pos in vistos.items() if pos == (x, y))
                return AuditResult(
                    False,
                    "SPAWN_SOBREPOSTO",
                    f"Jogadores {dono} e {pid} na mesma célula inicial ({x},{y})",
                    player_id=pid,
                )
            vistos[pid] = (x, y)

        if sorted(vistos) != self.expected_pids:
            return AuditResult(
                False,
                "JOGADORES_DIVERGENTES",
                f"Jogadores no WELCOME ({sorted(vistos)}) divergem do MATCH_START ({self.expected_pids})",
            )

        self.width = w
        self.height = h
        self.tick_ms = tick_ms
        self._estado = reconstruir_estado_welcome(state)
        self._sync_refs()
        self.last_tick = 0
        self.finished = False
        self.initialized = True
        return AuditResult(True, "OK", "Estado inicial válido", tick=0)

    def _validar_cabecalho_e_listas(self, rec):
        """Valida ciclo, presença de campos obrigatórios, mortos e omissões."""
        if not self.initialized:
            return None, AuditResult(False, "SEM_WELCOME", "TICK recebido antes de validar WELCOME")
        if self.finished:
            return None, AuditResult(False, "TICK_APOS_FIM", "Host enviou registros após o fim da partida")
        if not isinstance(rec, dict):
            return None, AuditResult(False, "REGISTRO_INVALIDO", "Registro de ciclo inválido")

        n = rec.get("n")
        if not _is_int(n) or n != self.last_tick + 1:
            return None, AuditResult(
                False,
                "TICK_FORA_DE_SEQUENCIA",
                f"Número de ciclo inesperado: recebido {n!r}, esperado {self.last_tick + 1}",
                tick=n if _is_int(n) else None,
            )

        mv, el = rec.get("mv"), rec.get("el")
        if not isinstance(mv, list) or not isinstance(el, list) or "end" not in rec:
            return None, AuditResult(False, "REGISTRO_INVALIDO", f"Campos obrigatórios ausentes no ciclo {n}", tick=n)

        mv_map = {}
        for item in mv:
            if not (isinstance(item, (list, tuple)) and len(item) == 3 and all(_is_int(v) for v in item)):
                return None, AuditResult(False, "REGISTRO_INVALIDO", f"Movimento mal formado no ciclo {n}", tick=n)
            pid, nx, ny = item
            if pid not in self.alive:
                return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Movimento de jogador inexistente {pid}", tick=n, player_id=pid)
            if pid in mv_map:
                return None, AuditResult(False, "MOVIMENTO_DUPLICADO", f"Jogador {pid} movido duas vezes no ciclo {n}", tick=n, player_id=pid)
            mv_map[pid] = (nx, ny)

        el_map = {}
        for item in el:
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and _is_int(item[0]) and item[1] in VALID_REASONS):
                return None, AuditResult(False, "REGISTRO_INVALIDO", f"Eliminação mal formada no ciclo {n}", tick=n)
            pid, motivo = item
            if pid not in self.alive:
                return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Eliminação de jogador inexistente {pid}", tick=n, player_id=pid)
            if pid in el_map:
                return None, AuditResult(False, "ELIMINACAO_DUPLICADA", f"Jogador {pid} eliminado duas vezes no ciclo {n}", tick=n, player_id=pid)
            if pid in mv_map:
                return None, AuditResult(
                    False,
                    "MOVIDO_E_ELIMINADO",
                    f"Jogador {pid} aparece em mv e el no mesmo ciclo {n}",
                    tick=n,
                    player_id=pid,
                )
            el_map[pid] = motivo

        for pid, vivo in self.alive.items():
            if not vivo:
                if pid in mv_map:
                    return None, AuditResult(False, "RESSURREICAO", f"Jogador morto {pid} voltou a se mover no ciclo {n}", tick=n, player_id=pid)
                if pid in el_map:
                    return None, AuditResult(False, "ELIMINACAO_DUPLICADA", f"Jogador já morto {pid} foi eliminado novamente no ciclo {n}", tick=n, player_id=pid)

        vivos_antes = {pid for pid, vivo in self.alive.items() if vivo}
        omitidos = sorted(vivos_antes - (set(mv_map) | set(el_map)))
        if omitidos:
            return None, AuditResult(
                False,
                "JOGADOR_CONGELADO",
                f"Jogador(es) vivo(s) {omitidos} congelado(s)/omitido(s) no ciclo {n}",
                tick=n,
                player_id=omitidos[0],
            )

        portal_teleports, erro_extras = self._extrair_portais_e_boosts(rec, n, mv_map, vivos_antes)
        if erro_extras is not None:
            return None, erro_extras

        return (n, mv_map, el_map, vivos_antes, portal_teleports), None

    def _extrair_portais_e_boosts(self, rec, n, mv_map, vivos_antes):
        """Valida estrutura de `portals_used`, `boosts_activated`, `powerups_picked`, balas e wraps."""
        portal_teleports = {}
        if "portals_used" in rec:
            raw_portals = rec["portals_used"]
            if not isinstance(raw_portals, list):
                return None, AuditResult(False, "PORTAL_INVALIDO", f"Campo portals_used inválido no ciclo {n}", tick=n)
            for item in raw_portals:
                if not (isinstance(item, (list, tuple)) and len(item) == 5 and all(_is_int(v) for v in item)):
                    return None, AuditResult(False, "PORTAL_INVALIDO", f"Entrada de portal mal formada no ciclo {n}", tick=n)
                pid, fx, fy, tx, ty = item
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Portal para jogador inexistente {pid}", tick=n, player_id=pid)
                if pid in portal_teleports or pid not in mv_map:
                    return None, AuditResult(False, "PORTAL_INVALIDO", f"Portal inconsistente para jogador {pid} no ciclo {n}", tick=n, player_id=pid)
                portal_teleports[pid] = ((fx, fy), (tx, ty))

        if "boosts_activated" in rec:
            raw_boosts = rec["boosts_activated"]
            if not isinstance(raw_boosts, list):
                return None, AuditResult(False, "BOOST_INVALIDO", f"Campo boosts_activated inválido no ciclo {n}", tick=n)
            vistos_boost = set()
            for pid in raw_boosts:
                if not _is_int(pid):
                    return None, AuditResult(False, "BOOST_INVALIDO", f"ID de boost inválido no ciclo {n}", tick=n)
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Boost para jogador inexistente {pid}", tick=n, player_id=pid)
                if pid in vistos_boost or pid not in mv_map:
                    return None, AuditResult(False, "BOOST_INVALIDO", f"Boost inconsistente para jogador {pid} no ciclo {n}", tick=n, player_id=pid)
                vistos_boost.add(pid)

        if "powerups_picked" in rec:
            raw_pu = rec["powerups_picked"]
            if not isinstance(raw_pu, list):
                return None, AuditResult(False, "POWERUP_INVALIDO", f"Campo powerups_picked inválido no ciclo {n}", tick=n)
            vistos_pu = set()
            for item in raw_pu:
                if not (isinstance(item, (list, tuple)) and len(item) == 4 and all(_is_int(v) for v in item[:3]) and item[3] in POWERUP_TYPES):
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"Entrada de powerup mal formada no ciclo {n}", tick=n)
                pid, px, py, kind = item
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Powerup para jogador inexistente {pid}", tick=n, player_id=pid)
                if pid not in mv_map or (px, py) in vistos_pu or self.powerups.get((px, py)) != kind:
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"Powerup inválido para jogador {pid} em ({px},{py}) no ciclo {n}", tick=n, player_id=pid)
                vistos_pu.add((px, py))

        if "speed_activated" in rec:
            raw_sa = rec["speed_activated"]
            if not isinstance(raw_sa, list):
                return None, AuditResult(False, "POWERUP_INVALIDO", f"Campo speed_activated inválido no ciclo {n}", tick=n)
            vistos_sa = set()
            for pid in raw_sa:
                if not _is_int(pid):
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"ID de speed_activated inválido no ciclo {n}", tick=n)
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"speed_activated para jogador inexistente {pid}", tick=n, player_id=pid)
                if (
                    pid in vistos_sa
                    or pid not in vivos_antes
                    or self.speed_charges.get(pid, 0) <= 0
                    or self.speed_timers.get(pid, 0) > 0
                ):
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"Ativação ilegal de SPEED para jogador {pid} no ciclo {n}", tick=n, player_id=pid)
                vistos_sa.add(pid)

        if "ghost_activated" in rec:
            raw_ga = rec["ghost_activated"]
            if not isinstance(raw_ga, list):
                return None, AuditResult(False, "POWERUP_INVALIDO", f"Campo ghost_activated inválido no ciclo {n}", tick=n)
            vistos_ga = set()
            for pid in raw_ga:
                if not _is_int(pid):
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"ID de ghost_activated inválido no ciclo {n}", tick=n)
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"ghost_activated para jogador inexistente {pid}", tick=n, player_id=pid)
                if (
                    pid in vistos_ga
                    or pid not in vivos_antes
                    or self.ghost_charges.get(pid, 0) <= 0
                    or self.ghost_timers.get(pid, 0) > 0
                ):
                    return None, AuditResult(False, "POWERUP_INVALIDO", f"Ativação ilegal de GHOST para jogador {pid} no ciclo {n}", tick=n, player_id=pid)
                vistos_ga.add(pid)

        if "bullets_fired" in rec:
            raw_fired = rec["bullets_fired"]
            if not isinstance(raw_fired, list):
                return None, AuditResult(False, "BALA_INVALIDA", f"Campo bullets_fired inválido no ciclo {n}", tick=n)
            vistos_f = set()
            for pid in raw_fired:
                if not _is_int(pid):
                    return None, AuditResult(False, "BALA_INVALIDA", f"ID de disparo inválido no ciclo {n}", tick=n)
                if pid not in self.alive:
                    return None, AuditResult(False, "JOGADOR_DESCONHECIDO", f"Disparo de jogador inexistente {pid}", tick=n, player_id=pid)
                if pid in vistos_f or pid not in vivos_antes or self.ammo.get(pid, 0) <= 0 or self.shoot_cooldowns.get(pid, 0) > 0:
                    return None, AuditResult(False, "BALA_INVALIDA", f"Disparo ilegal de jogador {pid} no ciclo {n}", tick=n, player_id=pid)
                vistos_f.add(pid)

        if "bullets" in rec:
            raw_bullets = rec["bullets"]
            if not isinstance(raw_bullets, list):
                return None, AuditResult(False, "BALA_INVALIDA", f"Campo bullets inválido no ciclo {n}", tick=n)
            for item in raw_bullets:
                if not (
                    isinstance(item, (list, tuple))
                    and len(item) == 5
                    and _is_int(item[0])
                    and _is_int(item[1])
                    and _is_int(item[2])
                    and item[3] in DELTA
                    and _is_int(item[4])
                    and item[0] in self.alive
                    and 0 <= item[1] < self.width
                    and 0 <= item[2] < self.height
                    and item[4] > 0
                ):
                    return None, AuditResult(False, "BALA_INVALIDA", f"Bala mal formada no ciclo {n}", tick=n)

        if "bullet_hits" in rec:
            raw_hits = rec["bullet_hits"]
            if not isinstance(raw_hits, list):
                return None, AuditResult(False, "BALA_INVALIDA", f"Campo bullet_hits inválido no ciclo {n}", tick=n)
            for item in raw_hits:
                if not (isinstance(item, (list, tuple)) and len(item) == 4 and all(_is_int(v) for v in item[:3]) and item[3] in ("WALL", "BIKE")):
                    return None, AuditResult(False, "BALA_INVALIDA", f"Impacto de bala mal formado no ciclo {n}", tick=n)

        if "wraps_used" in rec:
            raw_wraps = rec["wraps_used"]
            if not isinstance(raw_wraps, list):
                return None, AuditResult(False, "TELEPORTE", f"Campo wraps_used inválido no ciclo {n}", tick=n)
            for item in raw_wraps:
                if not (isinstance(item, (list, tuple)) and len(item) == 5 and all(_is_int(v) for v in item)):
                    return None, AuditResult(False, "TELEPORTE", f"Wrap mal formado no ciclo {n}", tick=n)
                if item[0] not in mv_map:
                    return None, AuditResult(False, "TELEPORTE", f"Wrap de jogador ausente em mv no ciclo {n}", tick=n, player_id=item[0])

        return portal_teleports, None

    def _is_ghost(self, pid, ghost_activated=()):
        return (
            (self.ghost_timers.get(pid, 0) > 0)
            or (pid in ghost_activated)
            or (self.heads[pid] in self.obstacles)
        )

    def _checar_celula_movimento(self, pid, pos, caudas_livres, n, msg_prefixo):
        motivo = avaliar_celula_estatica(
            pos[0], pos[1], self.width, self.height, self.obstacles, self.cells, caudas_livres
        )
        if motivo == "WALL":
            return AuditResult(
                False,
                "ATRAVESSOU_PAREDE",
                f"Jogador {pid} {msg_prefixo} parede/obstáculo em {pos} no ciclo {n}",
                tick=n,
                player_id=pid,
            )
        if motivo == "TRAIL":
            return AuditResult(
                False,
                "ATRAVESSOU_RASTRO",
                f"Jogador {pid} {msg_prefixo} rastro em {pos} sem morrer no ciclo {n}",
                tick=n,
                player_id=pid,
            )
        return None

    def _diagnosticar_movimentos(
        self,
        n,
        mv_map,
        portal_teleports,
        caudas_livres,
        speed_activated=(),
        ghost_activated=(),
    ):
        """Valida movimentos individuais e infere a direção efetiva de cada moto em `mv`."""
        mv_dirs = {}
        alvos_mv_corporeos = {}
        for pid, (nx, ny) in mv_map.items():
            ox, oy = self.heads[pid]
            boost_ativo = self.boost_timers.get(pid, 0) > 0
            speed_ativo = (self.speed_timers.get(pid, 0) > 0) or (pid in speed_activated)
            ghost_ativo = self._is_ghost(pid, ghost_activated)
            passo_esperado = SUPER_SPEED_STEPS if speed_ativo else (2 if boost_ativo else 1)

            if pid in portal_teleports:
                from_pos, to_pos = portal_teleports[pid]
                if (nx, ny) != to_pos or self.portal_cooldowns.get(pid, 0) > 0:
                    return None, None, AuditResult(
                        False, "PORTAL_INVALIDO",
                        f"Portal inválido para jogador {pid} no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                if from_pos not in self.portals or self.portals[from_pos] != to_pos:
                    return None, None, AuditResult(
                        False, "PORTAL_INVALIDO",
                        f"Portal inexistente {from_pos} -> {to_pos} no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                nova_dir, passo = inferir_direcao_movimento(
                    (ox, oy),
                    from_pos,
                    allow_boost=boost_ativo,
                    allow_super_speed=speed_ativo,
                    width=self.width,
                    height=self.height,
                    allow_wrap=ghost_ativo,
                )
                if nova_dir is None or passo != passo_esperado:
                    return None, None, AuditResult(
                        False, "PORTAL_INVALIDO",
                        f"Jogador {pid} em ({ox},{oy}) não alcança entrada do portal {from_pos} no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                if nova_dir == OPOSTO[self.dirs[pid]]:
                    return None, None, AuditResult(
                        False, "REVERSAO_ILEGAL",
                        f"Jogador {pid} fez inversão ilegal para entrar no portal no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                if not ghost_ativo:
                    ux, uy = DELTA[nova_dir]
                    for k in range(1, passo):
                        msg_p = "super-acelerou através de" if passo == 3 else "boostou através de"
                        erro = self._checar_celula_movimento(pid, (ox + k * ux, oy + k * uy), caudas_livres, n, msg_p)
                        if erro is not None:
                            return None, None, erro
                    for celula in (from_pos, (nx, ny)):
                        erro = self._checar_celula_movimento(pid, celula, caudas_livres, n, "atravessou")
                        if erro is not None:
                            return None, None, erro
            else:
                nova_dir, passo = inferir_direcao_movimento(
                    (ox, oy),
                    (nx, ny),
                    allow_boost=boost_ativo,
                    allow_super_speed=speed_ativo,
                    width=self.width,
                    height=self.height,
                    allow_wrap=ghost_ativo,
                )
                if nova_dir is None or passo != passo_esperado:
                    return None, None, AuditResult(
                        False, "TELEPORTE",
                        f"Movimento ilegal do jogador {pid} no ciclo {n}: ({ox},{oy}) -> ({nx},{ny})",
                        tick=n, player_id=pid,
                    )
                if nova_dir == OPOSTO[self.dirs[pid]]:
                    return None, None, AuditResult(
                        False, "REVERSAO_ILEGAL",
                        f"Jogador {pid} fez inversão ilegal de 180° ({self.dirs[pid]} -> {nova_dir}) no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                if not ghost_ativo:
                    ux, uy = DELTA[nova_dir]
                    for k in range(1, passo):
                        msg_p = "super-acelerou através de" if passo == 3 else "boostou através de"
                        erro = self._checar_celula_movimento(pid, (ox + k * ux, oy + k * uy), caudas_livres, n, msg_p)
                        if erro is not None:
                            return None, None, erro
                    erro = self._checar_celula_movimento(pid, (nx, ny), caudas_livres, n, "atravessou")
                    if erro is not None:
                        return None, None, erro

            if not ghost_ativo:
                if (nx, ny) in alvos_mv_corporeos:
                    outro = alvos_mv_corporeos[(nx, ny)]
                    return None, None, AuditResult(
                        False, "SOBREVIVEU_COLISAO_FRONTAL",
                        f"Jogadores {outro} e {pid} ocuparam ({nx},{ny}) no ciclo {n} sem colisão HEAD",
                        tick=n, player_id=pid,
                    )
                alvos_mv_corporeos[(nx, ny)] = pid
            mv_dirs[pid] = nova_dir

        return mv_dirs, alvos_mv_corporeos, None

    def _simular_direcao_individual(
        self,
        pid,
        direcao,
        caudas_livres,
        speed_activated=(),
        ghost_activated=(),
    ):
        """Avalia o desfecho físico de `pid` escolhendo `direcao`: `'WALL'`, `'TRAIL'` ou alvo livre."""
        ox, oy = self.heads[pid]
        ux, uy = DELTA[direcao]
        boost_ativo = self.boost_timers.get(pid, 0) > 0
        speed_ativo = (self.speed_timers.get(pid, 0) > 0) or (pid in speed_activated)
        ghost_ativo = self._is_ghost(pid, ghost_activated)
        n_passos = SUPER_SPEED_STEPS if speed_ativo else (2 if boost_ativo else 1)

        cx, cy = ox, oy
        for _ in range(n_passos):
            cx += ux
            cy += uy
            if ghost_ativo:
                cx %= self.width
                cy %= self.height
            else:
                motivo = avaliar_celula_estatica(
                    cx, cy, self.width, self.height, self.obstacles, self.cells, caudas_livres
                )
                if motivo is not None:
                    return motivo, None

        fx, fy = cx, cy
        if (fx, fy) in self.portals and self.portal_cooldowns.get(pid, 0) == 0:
            tx, ty = self.portals[(fx, fy)]
            if ghost_ativo or avaliar_celula_estatica(
                tx, ty, self.width, self.height, self.obstacles, self.cells, caudas_livres
            ) is None:
                return "OK", (tx, ty)
        return "OK", (fx, fy)

    def _can_form_head_collisions(
        self,
        head_pids,
        occupied_by_movers,
        caudas_livres,
        speed_activated=(),
        ghost_activated=(),
    ):
        """Verifica se `head_pids` podem colidir frontalmente em células livres (>= 2 motos/célula)."""
        if len(head_pids) < 2 or len(head_pids) > MAX_AUDIT_PLAYERS:
            return False

        opcoes = {}
        for pid in head_pids:
            if self._is_ghost(pid, ghost_activated):
                return False
            oposto = OPOSTO[self.dirs[pid]]
            livres = []
            for d in DELTA:
                if d == oposto:
                    continue
                status, alvo = self._simular_direcao_individual(
                    pid, d, caudas_livres, speed_activated, ghost_activated
                )
                if status == "OK" and alvo not in occupied_by_movers:
                    livres.append(alvo)
            if not livres:
                return False
            opcoes[pid] = livres

        contagem = {}

        def _buscar(idx):
            if idx == len(head_pids):
                return all(c >= 2 for c in contagem.values())
            pid = head_pids[idx]
            for alvo in opcoes[pid]:
                contagem[alvo] = contagem.get(alvo, 0) + 1
                if _buscar(idx + 1):
                    return True
                contagem[alvo] -= 1
                if contagem[alvo] == 0:
                    del contagem[alvo]
            return False

        return _buscar(0)

    def _diagnosticar_eliminacoes(
        self,
        n,
        el_map,
        alvos_mv,
        caudas_livres,
        rec=None,
        speed_activated=(),
        ghost_activated=(),
    ):
        """Verifica plausibilidade física das eliminações reportadas para código de erro específico."""
        head_pids = []
        tem_balas = bool(self.bullets) or bool((rec or {}).get("bullets_fired"))
        for pid, motivo in el_map.items():
            if motivo in ("WALL", "TRAIL"):
                if self._is_ghost(pid, ghost_activated):
                    desfechos = []
                else:
                    oposto = OPOSTO[self.dirs[pid]]
                    desfechos = [
                        self._simular_direcao_individual(
                            pid, d, caudas_livres, speed_activated, ghost_activated
                        )[0]
                        for d in DELTA
                        if d != oposto
                    ]
                if motivo == "WALL" and "WALL" not in desfechos:
                    return AuditResult(
                        False, "ELIMINACAO_FALSA_WALL",
                        f"Eliminação WALL impossível para jogador {pid} em {self.heads[pid]} no ciclo {n}",
                        tick=n, player_id=pid,
                    )
                if motivo == "TRAIL" and "TRAIL" not in desfechos:
                    return AuditResult(
                        False, "ELIMINACAO_FALSA_TRAIL",
                        f"Eliminação TRAIL impossível para jogador {pid} em {self.heads[pid]} no ciclo {n}",
                        tick=n, player_id=pid,
                    )
            elif motivo == "HEAD":
                head_pids.append(pid)
            elif motivo == "BULLET":
                if self._is_ghost(pid, ghost_activated) or not tem_balas:
                    return AuditResult(
                        False, "ELIMINACAO_FALSA_BULLET",
                        f"Eliminação BULLET impossível para jogador {pid} no ciclo {n}",
                        tick=n, player_id=pid,
                    )

        if head_pids and not self._can_form_head_collisions(
            head_pids, set(alvos_mv), caudas_livres, speed_activated, ghost_activated
        ):
            return AuditResult(
                False, "ELIMINACAO_FALSA_HEAD",
                f"Colisão HEAD impossível para jogador(es) {sorted(head_pids)} no ciclo {n}",
                tick=n, player_id=head_pids[0],
            )
        return None

    def _validar_transicao_motor(self, n, rec, mv_map, mv_dirs, el_map, desconectados):
        """Confirma existência de combinação legal de inputs em `game_logic.step()` que reproduz `rec`."""
        el_nao_disc = sorted(pid for pid, m in el_map.items() if m != "DISC")
        if len(el_nao_disc) > MAX_AUDIT_PLAYERS:
            return AuditResult(
                False, "REGISTRO_INVALIDO",
                f"Total de eliminações excede limite auditável no ciclo {n}",
                tick=n,
            )

        disparos = tuple(rec.get("bullets_fired", ()))
        ativar_speed = tuple(rec.get("speed_activated", ()))
        ativar_ghost = tuple(rec.get("ghost_activated", ()))
        opcoes_el = [
            [d for d in DELTA if d != OPOSTO[self.dirs[pid]]]
            for pid in el_nao_disc
        ]
        ultimo_sim = None
        for escolha in itertools.product(*opcoes_el):
            direcoes = dict(mv_dirs)
            for pid, d in zip(el_nao_disc, escolha):
                direcoes[pid] = d
            sim = game_logic.step(
                self._estado,
                direcoes,
                desconectados,
                n,
                disparos=disparos,
                ativar_speed=ativar_speed,
                ativar_ghost=ativar_ghost,
            )
            ultimo_sim = sim
            if _registros_equivalentes(sim, rec, mv_map, el_map):
                return None

        if not el_nao_disc and ultimo_sim is not None:
            sim_portals = sorted(tuple(x) for x in ultimo_sim.get("portals_used", ()))
            rec_portals = sorted(tuple(x) for x in rec.get("portals_used", ()))
            if sim_portals != rec_portals:
                return AuditResult(
                    False, "PORTAL_INVALIDO",
                    f"Campo portals_used diverge da simulação oficial no ciclo {n}",
                    tick=n,
                )
            if sorted(ultimo_sim.get("boosts_activated", ())) != sorted(rec.get("boosts_activated", ())):
                return AuditResult(
                    False, "BOOST_INVALIDO",
                    f"Campo boosts_activated diverge da simulação oficial no ciclo {n}",
                    tick=n,
                )
            sim_pu = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in ultimo_sim.get("powerups_picked", ()))
            rec_pu = sorted((int(x[0]), int(x[1]), int(x[2]), str(x[3])) for x in rec.get("powerups_picked", ()))
            if sim_pu != rec_pu:
                return AuditResult(
                    False, "POWERUP_INVALIDO",
                    f"Campo powerups_picked diverge da simulação oficial no ciclo {n}",
                    tick=n,
                )
            if _norm_bullets(ultimo_sim.get("bullets", ())) != _norm_bullets(rec.get("bullets", ())):
                return AuditResult(
                    False, "BALA_INVALIDA",
                    f"Estado das balas diverge da simulação oficial no ciclo {n}",
                    tick=n,
                )

        return AuditResult(
            False, "REGISTRO_DIVERGENTE",
            f"Registro do ciclo {n} diverge das regras determinísticas de game_logic.step()",
            tick=n,
        )

    def verify_record(self, rec):
        """Audita um registro de ciclo `{n, mv, el, end}` e avança `self._estado` via `game_logic`."""
        parsed, erro = self._validar_cabecalho_e_listas(rec)
        if erro is not None:
            return erro

        n, mv_map, el_map, vivos_antes, portal_teleports = parsed
        desconectados = {pid for pid, m in el_map.items() if m == "DISC"}
        caudas_livres = celulas_cauda_liberadas(
            self.alive,
            self.trails,
            self.max_trail_length,
            self.cells,
            excluir_pids=desconectados,
        )

        speed_activated = set(rec.get("speed_activated", ()))
        ghost_activated = set(rec.get("ghost_activated", ()))
        mv_dirs, alvos_mv, erro_mv = self._diagnosticar_movimentos(
            n,
            mv_map,
            portal_teleports,
            caudas_livres,
            speed_activated=speed_activated,
            ghost_activated=ghost_activated,
        )
        if erro_mv is not None:
            return erro_mv

        erro_el = self._diagnosticar_eliminacoes(
            n,
            el_map,
            alvos_mv,
            caudas_livres,
            rec=rec,
            speed_activated=speed_activated,
            ghost_activated=ghost_activated,
        )
        if erro_el is not None:
            return erro_el

        vivos_depois = sorted(p for p in vivos_antes if p not in el_map)
        if not vivos_depois:
            fim_esperado = {"result": "DRAW"}
        elif len(vivos_depois) == 1:
            fim_esperado = {"result": "WIN", "winner": vivos_depois[0]}
        else:
            fim_esperado = None
        if rec["end"] != fim_esperado:
            return AuditResult(
                False, "RESULTADO_FALSO",
                f"Resultado adulterado no ciclo {n}: recebido {rec['end']!r}, esperado {fim_esperado!r}",
                tick=n,
            )

        erro_motor = self._validar_transicao_motor(n, rec, mv_map, mv_dirs, el_map, desconectados)
        if erro_motor is not None:
            return erro_motor

        self._estado = game_logic.aplicar_registro(self._estado, rec)
        self._sync_refs()
        self.last_tick = n
        if fim_esperado is not None:
            self.finished = True
        return AuditResult(True, "OK", "Ciclo válido", tick=n)
