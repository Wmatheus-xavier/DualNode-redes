"""Auditor determinístico em tempo de execução (Camada 2 do Anti-Cheat).

Mesmo que um Host malicioso consiga falsificar a resposta de hash de arquivos
da Camada 1, cada Client audita independentemente o WELCOME e todos os TICKs
publicados pelo Host contra as regras determinísticas de `common/game_logic.py`.

Detecta:
  - Alteração do estado inicial no WELCOME (arena, tick_ms, spawns ou jogadores)
  - Pulos/retrocessos de número de ciclo (n) ou ticks após o fim da partida
  - Teleporte, movimento diagonal ou permanência parada de moto viva
  - Inversão ilegal de 180 graus (OPOSTO)
  - Atravessar paredes (WALL) ou rastros (TRAIL) sem ser eliminado
  - Sobreviver a colisão frontal (HEAD) na mesma célula
  - Ressurreição de jogador morto ou eliminação duplicada
  - Congelamento/omissão ilegal de jogador vivo
  - Eliminação falsa (WALL/TRAIL/HEAD fisicamente impossível naquele ciclo)
  - Declaração falsa de vencedor, empate ou fim prematuro/tardio
"""

from dataclasses import dataclass

from common.game_logic import DELTA, OPOSTO, posicoes_iniciais

DELTA_TO_DIR = {delta: d for d, delta in DELTA.items()}
VALID_REASONS = ("WALL", "TRAIL", "HEAD", "DISC")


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


class RuntimeAntiCheat:
    """Espelha o estado do jogo no cliente e valida cada transição do Host."""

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
        self.heads = {}
        self.dirs = {}
        self.alive = {}
        self.cells = {}
        self.trails = {}
        self.max_trail_length = None
        self.boost_timers = {}  # pid -> ticks restantes de boost ativo
        self.boost_pads = set()  # centros dos boost pads (para Mapa 2.0)
        self.portals = {}  # (x, y) -> (tx, ty)

    def verify_welcome(self, state):
        """Valida o estado inicial do WELCOME contra MATCH_START e game_logic.START."""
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

        spawns_esperados = posicoes_iniciais(w, h)
        heads, dirs, alive, cells = {}, {}, {}, {}
        for p in lista:
            if not isinstance(p, dict):
                return AuditResult(False, "WELCOME_INVALIDO", "Entrada de jogador mal formada no WELCOME")
            pid, x, y, d = p.get("pid"), p.get("x"), p.get("y"), p.get("dir")
            if not (_is_int(pid) and _is_int(x) and _is_int(y)) or d not in DELTA:
                return AuditResult(False, "WELCOME_INVALIDO", f"Dados iniciais inválidos para jogador {pid!r}")
            if pid in heads:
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
            if (x, y) in cells:
                return AuditResult(
                    False,
                    "SPAWN_SOBREPOSTO",
                    f"Jogadores {cells[(x, y)]} e {pid} na mesma célula inicial ({x},{y})",
                    player_id=pid,
                )
            heads[pid] = (x, y)
            dirs[pid] = d
            alive[pid] = True
            cells[(x, y)] = pid

        if sorted(heads) != self.expected_pids:
            return AuditResult(
                False,
                "JOGADORES_DIVERGENTES",
                f"Jogadores no WELCOME ({sorted(heads)}) divergem do MATCH_START ({self.expected_pids})",
            )

        self.width = w
        self.height = h
        self.tick_ms = tick_ms
        self.heads = heads
        self.dirs = dirs
        self.alive = alive
        self.cells = cells
        self.trails = {pid: [heads[pid]] for pid in heads}
        self.last_tick = 0
        self.finished = False
        self.initialized = True
        self.boost_timers = {pid: 0 for pid in self.expected_pids}

        # Mapa 2.0: carrega boost pads, portais e obstáculos determinísticos para 200x140
        if w == 200 and h == 140:
            from common.game_logic import (
                MAX_TRAIL_LENGTH_MAPA2,
                gerar_boost_pads_mapa2,
                gerar_portais_mapa2,
                gerar_obstaculos_mapa2,
            )
            self.boost_pads = gerar_boost_pads_mapa2(w, h)
            self.portals = gerar_portais_mapa2(w, h)
            self.obstacles = gerar_obstaculos_mapa2(w, h)
            self.max_trail_length = MAX_TRAIL_LENGTH_MAPA2
        else:
            self.boost_pads = set()
            self.portals = {}
            self.obstacles = set()
            self.max_trail_length = None

        return AuditResult(True, "OK", "Estado inicial válido", tick=0)

    def _possible_targets(self, pid):
        """Retorna as células-alvo legalmente alcançáveis por `pid` neste ciclo.
        
        Com boost ativo, o jogador pode mover 1 ou 2 células na mesma direção.
        """
        ox, oy = self.heads[pid]
        cur_dir = self.dirs[pid]
        oposto = OPOSTO[cur_dir]
        alvos = []
        boost_ativo = self.boost_timers.get(pid, 0) > 0
        
        for d, (dx, dy) in DELTA.items():
            if d != oposto:
                # Movimento normal (1 célula)
                alvos.append((ox + dx, oy + dy))
                # Movimento com boost (2 células na mesma direção)
                if boost_ativo:
                    alvos.append((ox + 2*dx, oy + 2*dy))
        return alvos

    def _can_form_head_collisions(self, head_pids, occupied_by_movers):
        """Verifica exatamente se existe atribuição legal de movimentos para `head_pids`
        em que toda célula escolhida receba >= 2 motos (colisão frontal real)."""
        if len(head_pids) < 2:
            return False

        opcoes = {}
        for pid in head_pids:
            livres = [
                (tx, ty)
                for (tx, ty) in self._possible_targets(pid)
                if 0 <= tx < self.width
                and 0 <= ty < self.height
                and (tx, ty) not in self.cells
                and (tx, ty) not in occupied_by_movers
            ]
            if not livres:
                return False
            opcoes[pid] = livres

        # Backtracking exato (no máximo 4 jogadores x 3 direções = 81 combinações)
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

    def verify_record(self, rec):
        """Audita um registro de ciclo {n, mv, el, end} e atualiza o estado espelho se válido."""
        if not self.initialized:
            return AuditResult(False, "SEM_WELCOME", "TICK recebido antes de validar WELCOME")
        if self.finished:
            return AuditResult(False, "TICK_APOS_FIM", "Host enviou registros após o fim da partida")
        if not isinstance(rec, dict):
            return AuditResult(False, "REGISTRO_INVALIDO", "Registro de ciclo inválido")

        n = rec.get("n")

        # Decrementa timers de boost
        for pid in self.boost_timers:
            if self.boost_timers[pid] > 0:
                self.boost_timers[pid] -= 1

        # Processa boosts ativados neste ciclo
        if "boosts_activated" in rec:
            for pid in rec["boosts_activated"]:
                if pid in self.boost_timers:
                    self.boost_timers[pid] = 30  # 3s @ 100ms/tick

        # Processa portais usados neste ciclo - cria mapa de teleportes válidos
        portal_teleports = {}  # pid -> (from_pos, to_pos)
        if "portals_used" in rec:
            for pid, fx, fy, tx, ty in rec["portals_used"]:
                portal_teleports[pid] = ((fx, fy), (tx, ty))
                if pid in self.boost_timers:
                    # Portal não reseta boost, mantém o timer
                    pass

        # Verifica ativação de boost ao passar sobre boost pad
        # (feito após o movimento ser validado, para saber a nova posição)
        if not _is_int(n) or n != self.last_tick + 1:
            return AuditResult(
                False,
                "TICK_FORA_DE_SEQUENCIA",
                f"Número de ciclo inesperado: recebido {n!r}, esperado {self.last_tick + 1}",
                tick=n if _is_int(n) else None,
            )

        mv = rec.get("mv")
        el = rec.get("el")
        fim = rec.get("end")
        if not isinstance(mv, list) or not isinstance(el, list) or "end" not in rec:
            return AuditResult(False, "REGISTRO_INVALIDO", f"Campos obrigatórios ausentes no ciclo {n}", tick=n)

        mv_map = {}
        for item in mv:
            if not (isinstance(item, (list, tuple)) and len(item) == 3 and all(_is_int(v) for v in item)):
                return AuditResult(False, "REGISTRO_INVALIDO", f"Movimento mal formado no ciclo {n}", tick=n)
            pid, nx, ny = item
            if pid not in self.alive:
                return AuditResult(False, "JOGADOR_DESCONHECIDO", f"Movimento de jogador inexistente {pid}", tick=n, player_id=pid)
            if pid in mv_map:
                return AuditResult(False, "MOVIMENTO_DUPLICADO", f"Jogador {pid} movido duas vezes no ciclo {n}", tick=n, player_id=pid)
            mv_map[pid] = (nx, ny)

        el_map = {}
        for item in el:
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and _is_int(item[0]) and item[1] in VALID_REASONS):
                return AuditResult(False, "REGISTRO_INVALIDO", f"Eliminação mal formada no ciclo {n}", tick=n)
            pid, motivo = item
            if pid not in self.alive:
                return AuditResult(False, "JOGADOR_DESCONHECIDO", f"Eliminação de jogador inexistente {pid}", tick=n, player_id=pid)
            if pid in el_map:
                return AuditResult(False, "ELIMINACAO_DUPLICADA", f"Jogador {pid} eliminado duas vezes no ciclo {n}", tick=n, player_id=pid)
            if pid in mv_map:
                return AuditResult(
                    False,
                    "MOVIDO_E_ELIMINADO",
                    f"Jogador {pid} aparece em mv e el no mesmo ciclo {n}",
                    tick=n,
                    player_id=pid,
                )
            el_map[pid] = motivo

        # 1) Jogadores mortos não podem se mover (ressurreição) nem ser eliminados novamente
        for pid, vivo in self.alive.items():
            if not vivo:
                if pid in mv_map:
                    return AuditResult(
                        False,
                        "RESSURREICAO",
                        f"Jogador morto {pid} voltou a se mover no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )
                if pid in el_map:
                    return AuditResult(
                        False,
                        "ELIMINACAO_DUPLICADA",
                        f"Jogador já morto {pid} foi eliminado novamente no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )

        # 2) Todo jogador vivo precisa ter exatamente um destino: mv OU el (sem congelamento)
        vivos_antes = {pid for pid, vivo in self.alive.items() if vivo}
        contabilizados = set(mv_map) | set(el_map)
        omitidos = sorted(vivos_antes - contabilizados)
        if omitidos:
            return AuditResult(
                False,
                "JOGADOR_CONGELADO",
                f"Jogador(es) vivo(s) {omitidos} congelado(s)/omitido(s) no ciclo {n}",
                tick=n,
                player_id=omitidos[0],
            )

        # 3) Validação física de cada movimento em mv
        from common.game_logic import celulas_cauda_liberadas
        disc_pids = {pid for pid, m in el_map.items() if m == "DISC"}
        caudas_livres = celulas_cauda_liberadas(
            self.alive,
            self.trails,
            self.max_trail_length,
            self.cells,
            excluir_pids=disc_pids,
        )
        novas_dirs = {}
        alvos_mv = {}
        for pid, (nx, ny) in mv_map.items():
            ox, oy = self.heads[pid]
            dx, dy = nx - ox, ny - oy

            # Verifica se é um teleporte de portal
            is_portal = pid in portal_teleports
            if is_portal:
                from_pos, to_pos = portal_teleports[pid]
                # Verifica se o destino do teleporte corresponde
                if (nx, ny) != to_pos:
                    return AuditResult(
                        False,
                        "PORTAL_INVALIDO",
                        f"Jogador {pid} teleportou para ({nx},{ny}) mas portal sai em {to_pos}",
                        tick=n,
                        player_id=pid,
                    )
                # Verifica se o jogador podia alcançar a entrada do portal a partir da posição anterior
                # (movimento normal de 1 célula ou boost de 2 células)
                fx, fy = from_pos
                p_dx, p_dy = fx - ox, fy - oy
                p_dist = abs(p_dx) + abs(p_dy)
                boost_ativo = self.boost_timers.get(pid, 0) > 0
                max_dist = 2 if boost_ativo else 1
                if p_dist > max_dist or p_dist == 0:
                    return AuditResult(
                        False,
                        "PORTAL_INVALIDO",
                        f"Jogador {pid} em ({ox},{oy}) não alcança entrada do portal ({fx},{fy}) no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )
                # Verifica se a direção para o portal é válida (não é reversão)
                if p_dx != 0:
                    p_dir = "R" if p_dx > 0 else "L"
                elif p_dy != 0:
                    p_dir = "D" if p_dy > 0 else "U"
                else:
                    p_dir = None
                if p_dir and p_dir == OPOSTO[self.dirs[pid]]:
                    return AuditResult(
                        False,
                        "REVERSAO_ILEGAL",
                        f"Jogador {pid} fez inversão ilegal para entrar no portal no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )
                # Portal válido - direção preservada, rastro na SAÍDA (entrada não vira rastro)
                novas_dirs[pid] = self.dirs[pid]
                alvos_mv[(nx, ny)] = pid
                continue

            # Verifica se o jogador tem boost ativo
            boost_ativo = self.boost_timers.get(pid, 0) > 0

            if boost_ativo:
                # Com boost, movimento pode ser de 2 células na mesma direção
                # Encontra a direção unitária
                if dx != 0:
                    ux = 1 if dx > 0 else -1
                    uy = 0
                elif dy != 0:
                    ux = 0
                    uy = 1 if dy > 0 else -1
                else:
                    ux = uy = 0
                
                # Verifica se o movimento é de 2 células na mesma direção
                if (dx, dy) == (2 * ux, 2 * uy) or (dx, dy) == (ux, uy):
                    # Movimento válido com boost (1 ou 2 células)
                    if (dx, dy) == (2 * ux, 2 * uy):
                        nova_dir = DELTA_TO_DIR.get((ux, uy))
                        # Célula intermediária para verificação de colisão
                        mx, my = ox + ux, oy + uy
                        # Verifica célula intermediária
                        if not (0 <= mx < self.width and 0 <= my < self.height):
                            return AuditResult(
                                False,
                                "ATRAVESSOU_PAREDE",
                                f"Jogador {pid} boostou através da parede em ({mx},{my}) no ciclo {n}",
                                tick=n,
                                player_id=pid,
                            )
                        if (mx, my) in self.cells and (mx, my) not in caudas_livres:
                            return AuditResult(
                                False,
                                "ATRAVESSOU_RASTRO",
                                f"Jogador {pid} boostou através de rastro em ({mx},{my}) no ciclo {n}",
                                tick=n,
                                player_id=pid,
                            )
                    else:
                        nova_dir = DELTA_TO_DIR.get((dx, dy))
                else:
                    nova_dir = None
            else:
                # Sem boost: movimento normal de 1 célula
                nova_dir = DELTA_TO_DIR.get((dx, dy))

            if nova_dir is None:
                return AuditResult(
                    False,
                    "TELEPORTE",
                    f"Movimento ilegal do jogador {pid} no ciclo {n}: ({ox},{oy}) -> ({nx},{ny})",
                    tick=n,
                    player_id=pid,
                )
            if nova_dir == OPOSTO[self.dirs[pid]]:
                return AuditResult(
                    False,
                    "REVERSAO_ILEGAL",
                    f"Jogador {pid} fez inversão ilegal de 180° ({self.dirs[pid]} -> {nova_dir}) no ciclo {n}",
                    tick=n,
                    player_id=pid,
                )
            if not (0 <= nx < self.width and 0 <= ny < self.height):
                return AuditResult(
                    False,
                    "ATRAVESSOU_PAREDE",
                    f"Jogador {pid} sobreviveu fora da arena em ({nx},{ny}) no ciclo {n}",
                    tick=n,
                    player_id=pid,
                )
            if (nx, ny) in self.cells and (nx, ny) not in caudas_livres:
                return AuditResult(
                    False,
                    "ATRAVESSOU_RASTRO",
                    f"Jogador {pid} atravessou rastro em ({nx},{ny}) sem morrer no ciclo {n}",
                    tick=n,
                    player_id=pid,
                )
            if (nx, ny) in alvos_mv:
                outro = alvos_mv[(nx, ny)]
                return AuditResult(
                    False,
                    "SOBREVIVEU_COLISAO_FRONTAL",
                    f"Jogadores {outro} e {pid} ocuparam ({nx},{ny}) no ciclo {n} sem colisão HEAD",
                    tick=n,
                    player_id=pid,
                )
            alvos_mv[(nx, ny)] = pid
            novas_dirs[pid] = nova_dir

        # 4) Validação de plausibilidade física das eliminações
        head_pids = []
        for pid, motivo in el_map.items():
            if motivo == "WALL":
                alvos = self._possible_targets(pid)
                # WALL é válido se o alvo está fora da arena OU é um obstáculo
                wall_valido = any(
                    not (0 <= tx < self.width and 0 <= ty < self.height) or (tx, ty) in self.obstacles
                    for tx, ty in alvos
                )
                if not wall_valido:
                    return AuditResult(
                        False,
                        "ELIMINACAO_FALSA_WALL",
                        f"Eliminação WALL impossível para jogador {pid} em {self.heads[pid]} no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )
            elif motivo == "TRAIL":
                alvos = self._possible_targets(pid)
                # Verifica também a célula intermediária de boost do ciclo atual, se houver
                boost_intermediate = None
                old_pos = self.heads.get(pid)
                if old_pos is not None:
                    for p, pos in mv_map.items():
                        if p == pid:
                            ox, oy = old_pos
                            nx, ny = pos
                            dx, dy = nx - ox, ny - oy
                            if abs(dx) + abs(dy) == 2 and (dx == 0 or dy == 0):
                                mx, my = ox + dx // 2, oy + dy // 2
                                boost_intermediate = (mx, my)
                                break
                
                trail_hit = any((tx, ty) in self.cells and (tx, ty) not in caudas_livres for tx, ty in alvos)
                if boost_intermediate is not None:
                    trail_hit = trail_hit or (boost_intermediate in self.cells and boost_intermediate not in caudas_livres)
                
                if not trail_hit:
                    return AuditResult(
                        False,
                        "ELIMINACAO_FALSA_TRAIL",
                        f"Eliminação TRAIL impossível para jogador {pid} em {self.heads[pid]} no ciclo {n}",
                        tick=n,
                        player_id=pid,
                    )
            elif motivo == "HEAD":
                head_pids.append(pid)

        if head_pids and not self._can_form_head_collisions(head_pids, set(alvos_mv)):
            return AuditResult(
                False,
                "ELIMINACAO_FALSA_HEAD",
                f"Colisão HEAD impossível para jogador(es) {sorted(head_pids)} no ciclo {n}",
                tick=n,
                player_id=head_pids[0],
            )

        # 5) Validação da condição de fim de partida e vencedor
        vivos_depois = sorted(p for p in vivos_antes if p not in el_map)
        if not vivos_depois:
            fim_esperado = {"result": "DRAW"}
        elif len(vivos_depois) == 1:
            fim_esperado = {"result": "WIN", "winner": vivos_depois[0]}
        else:
            fim_esperado = None

        if fim != fim_esperado:
            return AuditResult(
                False,
                "RESULTADO_FALSO",
                f"Resultado adulterado no ciclo {n}: recebido {fim!r}, esperado {fim_esperado!r}",
                tick=n,
            )

        # 6) Tudo válido: aplica a transição ao estado espelho
        # Primeiro, determina células intermediárias de boost para adicionar ao rastro
        intermediate_cells = set()
        for pid, pos in mv_map.items():
            old_pos = self.heads.get(pid)
            if old_pos is not None:
                ox, oy = old_pos
                nx, ny = pos
                dx, dy = nx - ox, ny - oy
                # Se movimento for de 2 células na mesma direção (boost), adiciona célula intermediária
                if abs(dx) + abs(dy) == 2 and (dx == 0 or dy == 0):
                    mx, my = ox + dx // 2, oy + dy // 2
                    intermediate_cells.add((mx, my))
        
        for pid, pos in mv_map.items():
            self.heads[pid] = pos
            self.dirs[pid] = novas_dirs[pid]
            self.cells[pos] = pid
            trail = self.trails.setdefault(pid, [])
            trail.append(pos)
            if self.max_trail_length is not None:
                while len(trail) > self.max_trail_length:
                    oldest = trail.pop(0)
                    if self.cells.get(oldest) == pid:
                        del self.cells[oldest]
        
        # Adiciona células intermediárias de boost ao rastro
        for cell in intermediate_cells:
            self.cells[cell] = -1  # -1 indica rastro de boost intermediário (sem dono específico)
        
        # Verifica ativação de boost pads (após movimento aplicado)
        for pid, pos in mv_map.items():
            if pos in self.boost_pads:
                # Jogador passou sobre o centro do boost pad (área 3x3)
                for bx, by in self.boost_pads:
                    if abs(pos[0] - bx) <= 1 and abs(pos[1] - by) <= 1:
                        self.boost_timers[pid] = 30
                        break
        
        for pid in el_map:
            self.alive[pid] = False
        self.last_tick = n
        if fim is not None:
            self.finished = True
        return AuditResult(True, "OK", "Ciclo válido", tick=n)
