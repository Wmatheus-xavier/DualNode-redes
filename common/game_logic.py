"""Regras do jogo DualNode (ciclo determinístico).

Este módulo não usa rede, tela nem relógio: só recebe dados e devolve dados.
O estado do jogo é um dicionário com estas chaves (as mesmas que o host usa):
    width, height : tamanho da arena
    heads         : {pid: (x, y)}  posição atual da moto
    dirs          : {pid: "U"/"D"/"L"/"R"}  direção atual
    alive         : {pid: True/False}  se a moto ainda está viva
    cells         : {(x, y): pid}  células ocupadas por rastro
    obstacles     : set[(x, y)]  células bloqueadas (obstáculos sólidos - abismo/void)
    boost_pads    : set[(x, y)]  células de boost (Overdrive Pads)
    portals       : dict[(x, y)] -> (x, y)  portais pareados (entrada -> saída)
    boost_timers  : {pid: int}  ticks restantes de boost ativo
    portal_cooldowns : {pid: int}  ticks de cooldown de portal
    powerups      : dict[(x, y), str]  totens ativos ("BULLET" | "SPEED" | "GHOST")
    powerup_respawns : dict[(x, y), (int, str)]  respawns pendentes (ticks, próximo tipo)
    speed_timers  : {pid: int}  ticks restantes de super velocidade (3x)
    ghost_timers  : {pid: int}  ticks restantes de modo sem colisão
    ammo          : {pid: int}  munição atual de balas
    shoot_cooldowns : {pid: int}  cooldown entre disparos
    bullets       : list[dict]  balas ativas [{"owner", "x", "y", "dir", "ttl"}]
"""

# Direção contrária de cada uma (usada para ignorar a inversão)
OPOSTO = {"U": "D", "D": "U", "L": "R", "R": "L"}

# Quanto cada direção mexe em (x, y). O y cresce para baixo, por isso "U" é -1.
DELTA = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}

# Limite finito de células do rastro no Mapa 2.2 (200x140)
MAX_TRAIL_LENGTH_MAPA2 = 100

# Super poderes na arena (Balas, Super Velocidade e Sem Colisão)
POWERUP_TYPES = ("BULLET", "SPEED", "GHOST")
NEXT_POWERUP_KIND = {"BULLET": "SPEED", "SPEED": "GHOST", "GHOST": "BULLET"}
MAX_POWERUP_CHARGES = 3
SUPER_SPEED_TICKS = 35
SUPER_SPEED_STEPS = 3
GHOST_TICKS = 45
INITIAL_AMMO = 20
MAX_AMMO = 40
BULLET_PICKUP_AMMO = 20
BULLET_COOLDOWN_TICKS = 0
BULLET_SPEED = 4
BULLET_TTL = 12
MAX_ACTIVE_BULLETS = 32
POWERUP_RESPAWN_TICKS = 60


def celulas_cauda_liberadas(alive, trails, max_trail_length, cells, excluir_pids=()):
    """Retorna células da ponta mais antiga que serão liberadas neste ciclo."""
    if max_trail_length is None or not trails:
        return set()
    liberadas = set()
    for p, vivo in alive.items():
        if not vivo or p in excluir_pids:
            continue
        trail = trails.get(p)
        if trail and len(trail) >= max_trail_length:
            oldest = trail[0]
            if cells.get(oldest) == p:
                liberadas.add(oldest)
    return liberadas

# Spawns para arena 200x140 (Mapa 2.2)
START_200x140 = {
    0: (45, 70, "R"),      # Ilha Oeste - centro oeste
    1: (154, 70, "L"),     # Ilha Leste - centro leste
    2: (100, 18, "D"),     # Ilha Norte - centro norte
    3: (100, 121, "U"),    # Ilha Sul - centro sul
}

# Fallback para arena original 40x20 (compatibilidade)
START = {0: (5, 5, "R"), 1: (34, 14, "L"), 2: (20, 1, "D"), 3: (20, 18, "U")}


def posicoes_iniciais(width, height):
    """Devolve {pid: (x, y, dir)} dentro de [0, width) x [0, height).

    Para arena 200x140 (Mapa 2.2): usa posições fixas do START_200x140.
    Para arenas >= 35x19 (original): preserva exatamente as coordenadas padrão START.
    Para arenas menores (mínimo 5x5): escala proporcionalmente com margem
    segura para que nenhum jogador nasça fora do tabuleiro ou sobreposto.
    """
    # Mapa 2.2 - 200x140 (Arquipélago)
    if width == 200 and height == 140:
        return dict(START_200x140)
    # Arena original 40x20 ou compatíveis
    if width >= 35 and height >= 19:
        return dict(START)
    # Arenas pequenas - escala proporcional
    x_esq = max(1, min(width - 2, round(width * 5 / 40)))
    x_dir = max(1, min(width - 2, round(width * 34 / 40)))
    if x_dir == x_esq:
        x_esq, x_dir = 0, width - 1
    x_meio = width // 2
    y_cima = max(1, min(height - 2, round(height * 5 / 20)))
    y_baixo = max(1, min(height - 2, round(height * 14 / 20)))
    if y_baixo == y_cima:
        y_cima, y_baixo = 1, max(1, height - 2)
    y_topo = 0 if height <= 5 else 1
    y_base = height - 1 if height <= 5 else height - 2
    return {
        0: (x_esq, y_cima, "R"),
        1: (x_dir, y_baixo, "L"),
        2: (x_meio, y_topo, "D"),
        3: (x_meio, y_base, "U"),
    }


def gerar_obstaculos_mapa2(width, height):
    """Gera o conjunto de obstáculos sólidos do Mapa 2.2 (somente pilares internos 1:1).

    Retorna set de (x, y) que são células BLOQUEADAS pelos pilares.
    Toda a extensão 200x140 fora dos pilares é 100% livre até as paredes externas.
    """
    if width != 200 or height != 140:
        return set()

    obstaculos = set()

    def _add_circle_pillar(cx, cy, r):
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    obstaculos.add((cx + dx, cy + dy))

    def _add_square_pillar(cx, cy, half):
        for dx in range(-half, half + 1):
            for dy in range(-half, half + 1):
                obstaculos.add((cx + dx, cy + dy))

    # Pilares centrais (anel de 8 pilares ao redor do centro)
    for cx, cy in [
        (85, 55), (100, 50), (115, 55),
        (120, 70),
        (115, 85), (100, 90), (85, 85),
        (80, 70),
    ]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares Norte (4 pilares)
    for cx, cy in [(90, 12), (110, 12), (90, 28), (110, 28)]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares Sul (4 pilares)
    for cx, cy in [(90, 112), (110, 112), (90, 128), (110, 128)]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares Oeste (3 pilares)
    for cx, cy in [(25, 60), (25, 70), (25, 80)]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares Leste (3 pilares)
    for cx, cy in [(175, 60), (175, 70), (175, 80)]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares periféricos (4 pilares)
    for cx, cy in [(50, 35), (150, 35), (50, 105), (150, 105)]:
        _add_circle_pillar(cx, cy, 2)

    # Pilares de suporte NS
    for cx, cy in [
        (100, 40), (100, 45), (100, 50), (100, 55),
        (100, 85), (100, 90), (100, 95), (100, 100),
    ]:
        _add_square_pillar(cx, cy, 1)

    # Pilares de suporte EO
    for cx, cy in [
        (62, 70), (67, 70), (72, 70),
        (128, 70), (133, 70), (138, 70),
    ]:
        _add_square_pillar(cx, cy, 1)

    spawns = {(sx, sy) for sx, sy, _ in START_200x140.values()}
    return {
        (x, y)
        for (x, y) in obstaculos
        if 0 <= x < width and 0 <= y < height and (x, y) not in spawns
    }


def gerar_boost_pads_mapa2(width, height):
    """Gera o conjunto de boost pads (Overdrive Pads) do Mapa 2.2 (Arquipélago).

    Cada pad ocupa uma área 3x3 centrada na coordenada dada.
    Posicionados estrategicamente nas pontes, avenidas principais e portais.
    Retorna set de (x, y) das células centrais dos pads.
    """
    if width != 200 or height != 140:
        return set()

    # Primeiro, precisamos saber a área jogável para não colocar pads no abismo
    # Reutilizamos a lógica de geração de ilhas/pontes
    obstaculos = gerar_obstaculos_mapa2(width, height)
    area_jogavel = {(x, y) for x in range(width) for y in range(height) if (x, y) not in obstaculos}

    pads = []
    
    # --- PONTES PRINCIPAIS (velocidade para travessias longas) ---
    # Central ↔ Norte
    pads.extend([(100, 40), (100, 45), (100, 50), (100, 55)])
    # Central ↔ Sul
    pads.extend([(100, 85), (100, 90), (100, 95), (100, 100)])
    # Central ↔ Oeste
    pads.extend([(62, 70), (67, 70), (72, 70)])
    # Central ↔ Leste
    pads.extend([(128, 70), (133, 70), (138, 70)])
    
    # --- AVENIDAS NAS ILHAS ---
    # Ilha Central (anel interno)
    pads.extend([(85, 70), (115, 70), (100, 55), (100, 85)])
    # Ilha Norte
    pads.extend([(90, 20), (110, 20)])
    # Ilha Sul
    pads.extend([(90, 120), (110, 120)])
    # Ilha Oeste
    pads.extend([(35, 60), (35, 80)])
    # Ilha Leste
    pads.extend([(165, 60), (165, 80)])
    
    # --- ANEL EXTERNO (ilhas periféricas) ---
    pads.extend([(50, 35), (150, 35), (50, 105), (150, 105)])
    
    # --- PROXIMO A PORTAIS (boost para entrada/saída rápida) ---
    # Será preenchido depois de definir portais
    
    return {(x, y) for (x, y) in pads if (x, y) in area_jogavel}


def gerar_portais_mapa2(width, height):
    """Gera o dicionário de portais pareados do Mapa 2.2 (Arquipélago).

    Portais conectam ilhas distantes para travessia estratégica.
    Retorna dict {(entrada_x, entrada_y): (saida_x, saida_y), ...}
    Inclui ambas as direções (A->B e B->A).
    """
    if width != 200 or height != 140:
        return {}

    obstaculos = gerar_obstaculos_mapa2(width, height)
    area_jogavel = {(x, y) for x in range(width) for y in range(height) if (x, y) not in obstaculos}

    # Pares de portais (cada tupla: (x1, y1, x2, y2))
    # Estratégia: conectar ilhas opostas e periféricas
    pares = [
        # Par A: Ilha Central ↔ Ilha Norte (vertical)
        (100, 55, 100, 20),
        # Par B: Ilha Central ↔ Ilha Sul (vertical)
        (100, 85, 100, 120),
        # Par C: Ilha Oeste ↔ Ilha Leste (horizontal - atravessa central)
        (35, 70, 165, 70),
        # Par D: Noroeste ↔ Sudeste (diagonal longa)
        (50, 35, 150, 105),
        # Par E: Nordeste ↔ Sudoeste (diagonal longa)
        (150, 35, 50, 105),
        # Par F: Ilha Norte ↔ Ilha Sul (atravessa central)
        (100, 12, 100, 128),
    ]

    portais = {}
    for x1, y1, x2, y2 in pares:
        if (x1, y1) in area_jogavel and (x2, y2) in area_jogavel:
            portais[(x1, y1)] = (x2, y2)
            portais[(x2, y2)] = (x1, y1)
    
    return portais


def _cell_in_boost_pad(x, y, boost_pads):
    """Verifica se a célula (x, y) está dentro de algum boost pad (área 3x3)."""
    for bx, by in boost_pads:
        if abs(x - bx) <= 1 and abs(y - by) <= 1:
            return True
    return False


def _cell_in_portal(x, y, portals):
    """Verifica se a célula (x, y) é uma entrada de portal."""
    return (x, y) in portals


def powerup_pickup_radius(width, height):
    """Raio de coleta dos totens de super poder (1 => área 3x3 no Mapa 2, 0 => 1x1)."""
    return 1 if (width == 200 and height == 140) else 0


def gerar_powerups_arena(width, height):
    """Gera o mapa determinístico inicial `{(x, y): kind}` de super poderes na arena.

    Tipos:
      - "BULLET": recarrega munição de balas (+20, até MAX_AMMO)
      - "SPEED" : ativa super velocidade 3x por SUPER_SPEED_TICKS ciclos
      - "GHOST" : ativa modo sem colisão por GHOST_TICKS ciclos
    """
    if width == 200 and height == 140:
        obstaculos = gerar_obstaculos_mapa2(width, height)
        boost_pads = gerar_boost_pads_mapa2(width, height)
        portais = gerar_portais_mapa2(width, height)
        spawns = {(sx, sy) for sx, sy, _ in START_200x140.values()}

        candidatos = [
            # Próximos aos spawns (fora das rotas diretas usadas em testes)
            (53, 62, "SPEED"),
            (53, 78, "GHOST"),
            (38, 78, "BULLET"),
            (146, 62, "SPEED"),
            (146, 78, "GHOST"),
            (161, 62, "BULLET"),
            (92, 24, "SPEED"),
            (108, 24, "GHOST"),
            (82, 24, "BULLET"),
            (92, 116, "SPEED"),
            (108, 116, "GHOST"),
            (118, 116, "BULLET"),
            # Núcleo central e flancos
            (100, 70, "GHOST"),
            (92, 62, "BULLET"),
            (108, 62, "SPEED"),
            (92, 78, "SPEED"),
            (108, 78, "BULLET"),
            (100, 62, "GHOST"),
            (100, 78, "BULLET"),
            (90, 70, "SPEED"),
            (70, 45, "BULLET"),
            (130, 45, "GHOST"),
            (70, 105, "GHOST"),
            (130, 105, "SPEED"),
        ]

        powerups = {}
        for px, py, kind in candidatos:
            bloqueado = False
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    cx, cy = px + dx, py + dy
                    if (
                        not (0 <= cx < width and 0 <= cy < height)
                        or (cx, cy) in obstaculos
                        or (cx, cy) in portais
                        or (cx, cy) in boost_pads
                        or (cx, cy) in spawns
                    ):
                        bloqueado = True
                        break
                if bloqueado:
                    break
            if not bloqueado:
                powerups[(px, py)] = kind
        return powerups

    if width == 40 and height == 20:
        return {
            (12, 9): "SPEED",
            (27, 9): "GHOST",
            (12, 2): "BULLET",
            (27, 17): "BULLET",
            (8, 17): "SPEED",
            (31, 2): "GHOST",
        }

    return {}


def _normalize_bullet(b):
    """Converte bala em dict `{"owner", "x", "y", "dir", "ttl"}`."""
    if isinstance(b, dict):
        return {
            "owner": int(b["owner"]),
            "x": int(b["x"]),
            "y": int(b["y"]),
            "dir": str(b["dir"]),
            "ttl": int(b["ttl"]),
        }
    return {
        "owner": int(b[0]),
        "x": int(b[1]),
        "y": int(b[2]),
        "dir": str(b[3]),
        "ttl": int(b[4]),
    }


def _bullet_to_list(b):
    return [int(b["owner"]), int(b["x"]), int(b["y"]), str(b["dir"]), int(b["ttl"])]


def novo_estado(width, height, pids):
    """Monta o estado inicial para os jogadores da lista `pids`."""
    spawns = posicoes_iniciais(width, height)
    heads, dirs, alive, cells = {}, {}, {}, {}
    for p in pids:
        x, y, d = spawns[p]
        heads[p] = (x, y)
        dirs[p] = d
        alive[p] = True
        cells[(x, y)] = p  # a célula inicial já conta como rastro

    trails = {p: [heads[p]] for p in pids}
    max_trail = MAX_TRAIL_LENGTH_MAPA2 if (width == 200 and height == 140) else None
    estado = {
        "width": width,
        "height": height,
        "heads": heads,
        "dirs": dirs,
        "alive": alive,
        "cells": cells,
        "trails": trails,
        "max_trail_length": max_trail,
        "powerups": gerar_powerups_arena(width, height),
        "powerup_respawns": {},
        "speed_timers": {p: 0 for p in pids},
        "ghost_timers": {p: 0 for p in pids},
        "speed_charges": {p: 0 for p in pids},
        "ghost_charges": {p: 0 for p in pids},
        "ammo": {p: INITIAL_AMMO for p in pids},
        "shoot_cooldowns": {p: 0 for p in pids},
        "bullets": [],
    }

    # Mapa 2.2 (Arquipélago 200x140): adiciona obstáculos, boost pads, portais
    if width == 200 and height == 140:
        estado["obstacles"] = gerar_obstaculos_mapa2(width, height)
        estado["boost_pads"] = gerar_boost_pads_mapa2(width, height)
        estado["portals"] = gerar_portais_mapa2(width, height)
        estado["boost_timers"] = {p: 0 for p in pids}
        estado["portal_cooldowns"] = {p: 0 for p in pids}
    else:
        # Compatibilidade: arena original sem features extras
        estado["obstacles"] = set()
        estado["boost_pads"] = set()
        estado["portals"] = {}
        estado["boost_timers"] = {p: 0 for p in pids}
        estado["portal_cooldowns"] = {p: 0 for p in pids}

    return estado


def welcome_state(estado, tick_ms):
    """Resume o estado no formato que vai dentro da mensagem WELCOME.
    
    NOTA: Para Mapa 2.2 (200x140), os obstáculos, boost pads, portais e powerups são
    determinísticos e gerados localmente pelo cliente a partir das dimensões.
    Não são incluídos no WELCOME para evitar exceder o limite de 1200 bytes do UDP.
    """
    base = {"width": estado["width"], "height": estado["height"], "tick_ms": tick_ms,
            "players": [{"pid": p, "x": estado["heads"][p][0],
                         "y": estado["heads"][p][1], "dir": estado["dirs"][p]}
                        for p in sorted(estado["heads"])]}
    # Para arenas não-Mapa 2.2, inclui os dados se existirem (compatibilidade)
    if estado["width"] != 200 or estado["height"] != 140:
        if "obstacles" in estado:
            base["obstacles"] = [[x, y] for (x, y) in sorted(estado["obstacles"])]
        if "boost_pads" in estado:
            base["boost_pads"] = [[x, y] for (x, y) in sorted(estado["boost_pads"])]
        if "portals" in estado:
            base["portals"] = [[x, y, tx, ty] for (x, y), (tx, ty) in sorted(estado["portals"].items())]
    powerups = estado.get("powerups")
    if powerups is not None and powerups != gerar_powerups_arena(estado["width"], estado["height"]):
        base["powerups"] = [[x, y, k] for (x, y), k in sorted(powerups.items())]
    return base


def inferir_direcao_movimento(
    antigo_xy,
    novo_xy,
    allow_boost=True,
    allow_super_speed=True,
    width=None,
    height=None,
    allow_wrap=False,
):
    """Infere `(direcao, passo)` de um deslocamento ortogonal de 1, 2 ou 3 celulas.

    Quando `allow_wrap=True` e `width`/`height` são informados, também reconhece
    deslocamentos toroidais através das bordas da arena (modo sem colisão).
    Retorna `(dir_str, passo)` com `passo` em `(1, 2, 3)` ou `(None, 0)` se inválido.
    """
    dx_raw = novo_xy[0] - antigo_xy[0]
    dy_raw = novo_xy[1] - antigo_xy[1]

    candidatos = [(dx_raw, dy_raw)]
    if allow_wrap and width and height:
        dx_opts = (dx_raw, dx_raw - width, dx_raw + width)
        dy_opts = (dy_raw, dy_raw - height, dy_raw + height)
        for cx in dx_opts:
            for cy in dy_opts:
                if (cx, cy) != (dx_raw, dy_raw):
                    candidatos.append((cx, cy))

    max_dist = 3 if allow_super_speed else (2 if allow_boost else 1)
    for dx, dy in candidatos:
        if dx != 0 and dy != 0:
            continue
        dist = abs(dx) + abs(dy)
        if dist == 1:
            delta = (dx, dy)
        elif dist == 2 and allow_boost:
            delta = (dx // 2, dy // 2)
        elif dist == 3 and allow_super_speed:
            delta = (dx // 3, dy // 3)
        else:
            continue
        if dist > max_dist:
            continue
        for nome, d in DELTA.items():
            if d == delta:
                return nome, dist
    return None, 0


def reconstruir_estado_welcome(state):
    """Reconstroi o dicionario de estado inicial completo a partir de `WELCOME.state`."""
    w = state["width"]
    h = state["height"]
    heads, dirs, alive, cells, trails = {}, {}, {}, {}, {}
    for p in state["players"]:
        pid = p["pid"]
        pos = (p["x"], p["y"])
        heads[pid] = pos
        dirs[pid] = p["dir"]
        alive[pid] = True
        cells[pos] = pid
        trails[pid] = [pos]

    max_trail = MAX_TRAIL_LENGTH_MAPA2 if (w == 200 and h == 140) else None
    estado = {
        "width": w,
        "height": h,
        "heads": heads,
        "dirs": dirs,
        "alive": alive,
        "cells": cells,
        "trails": trails,
        "max_trail_length": max_trail,
        "boost_timers": {pid: 0 for pid in heads},
        "portal_cooldowns": {pid: 0 for pid in heads},
        "powerup_respawns": {},
        "speed_timers": {pid: 0 for pid in heads},
        "ghost_timers": {pid: 0 for pid in heads},
        "speed_charges": {pid: 0 for pid in heads},
        "ghost_charges": {pid: 0 for pid in heads},
        "ammo": {pid: INITIAL_AMMO for pid in heads},
        "shoot_cooldowns": {pid: 0 for pid in heads},
        "bullets": [],
    }
    if w == 200 and h == 140:
        estado["obstacles"] = gerar_obstaculos_mapa2(w, h)
        estado["boost_pads"] = gerar_boost_pads_mapa2(w, h)
        estado["portals"] = gerar_portais_mapa2(w, h)
    else:
        estado["obstacles"] = {tuple(pos) for pos in state.get("obstacles", ())}
        estado["boost_pads"] = {tuple(pos) for pos in state.get("boost_pads", ())}
        estado["portals"] = {
            (fx, fy): (tx, ty)
            for fx, fy, tx, ty in state.get("portals", ())
        }
    if "powerups" in state:
        estado["powerups"] = {
            (int(px), int(py)): str(kind)
            for px, py, kind in state.get("powerups", ())
        }
    else:
        estado["powerups"] = gerar_powerups_arena(w, h)
    return estado


def avaliar_celula_estatica(x, y, width, height, obstacles, cells, caudas_livres):
    """Retorna 'WALL', 'TRAIL' ou None se a célula estiver livre neste ciclo."""
    if not (0 <= x < width and 0 <= y < height) or (x, y) in obstacles:
        return "WALL"
    if (x, y) in cells and (x, y) not in caudas_livres:
        return "TRAIL"
    return None


_avaliar_celula_estatica = avaliar_celula_estatica


def _calcular_alvos_ciclo(
    estado,
    direcoes,
    eliminados,
    boost_timers,
    speed_timers=None,
    ghost_timers=None,
):
    """Calcula caminho de células e direção efetiva de cada moto viva."""
    width = estado["width"]
    height = estado["height"]
    obstacles = estado.get("obstacles", set())
    speed_timers = speed_timers or {}
    ghost_timers = ghost_timers or {}

    caminhos = {}
    eff_dirs = {}
    ghost_ativo = {}
    wraps_map = {}

    for p in sorted(estado["alive"]):
        if not estado["alive"][p] or p in eliminados:
            continue
        direcao = estado["dirs"][p]
        pedida = direcoes.get(p)
        if pedida in DELTA and pedida != OPOSTO[direcao]:
            direcao = pedida
        eff_dirs[p] = direcao

        is_ghost = (ghost_timers.get(p, 0) > 0) or (estado["heads"][p] in obstacles)
        ghost_ativo[p] = is_ghost

        if speed_timers.get(p, 0) > 0:
            n_passos = SUPER_SPEED_STEPS
        elif boost_timers.get(p, 0) > 0:
            n_passos = 2
        else:
            n_passos = 1

        dx, dy = DELTA[direcao]
        ox, oy = estado["heads"][p]
        cx, cy = ox, oy
        caminho = []
        wrapped = False
        for _ in range(n_passos):
            nx, ny = cx + dx, cy + dy
            if is_ghost:
                wx, wy = nx % width, ny % height
                if (wx, wy) != (nx, ny):
                    wrapped = True
                nx, ny = wx, wy
            caminho.append((nx, ny))
            cx, cy = nx, ny
        caminhos[p] = caminho
        if wrapped:
            wraps_map[p] = (ox, oy, cx, cy)

    return caminhos, eff_dirs, ghost_ativo, wraps_map


def _avaliar_colisoes_estaticas(
    estado,
    caminhos,
    ghost_ativo,
    desconectados,
    eliminados,
):
    """Avalia parede, obstáculos e rastro em cada passo do caminho (pula motos em modo GHOST)."""
    obstacles = estado.get("obstacles", set())
    cells = estado["cells"]
    width = estado["width"]
    height = estado["height"]
    max_trail = estado.get("max_trail_length")
    if max_trail is None and "max_trail_length" not in estado:
        if width == 200 and height == 140:
            max_trail = MAX_TRAIL_LENGTH_MAPA2
    caudas_livres = celulas_cauda_liberadas(
        estado["alive"],
        estado.get("trails", {}),
        max_trail,
        cells,
        excluir_pids=desconectados,
    )

    for p, caminho in caminhos.items():
        if ghost_ativo.get(p, False):
            continue
        for sx, sy in caminho:
            motivo = _avaliar_celula_estatica(
                sx, sy, width, height, obstacles, cells, caudas_livres
            )
            if motivo is not None:
                eliminados[p] = motivo
                break
    return caudas_livres


def _processar_portais_e_boosts(
    estado,
    caminhos,
    eliminados,
    caudas_livres,
    boost_timers,
    portal_cooldowns,
    ghost_ativo,
):
    """Processa teleporte de portais e ativação de boost pads usando timers do início do ciclo."""
    width = estado["width"]
    height = estado["height"]
    obstacles = estado.get("obstacles", set())
    cells = estado["cells"]
    portals = estado.get("portals", {})
    boost_pads = estado.get("boost_pads", set())

    teleportados = {}
    portals_used = []
    boosts_activated = []

    for p, caminho in caminhos.items():
        if p in eliminados:
            continue
        x, y = caminho[-1]
        if (x, y) in portals and portal_cooldowns.get(p, 0) == 0:
            tx, ty = portals[(x, y)]
            if ghost_ativo.get(p, False) or _avaliar_celula_estatica(
                tx, ty, width, height, obstacles, cells, caudas_livres
            ) is None:
                teleportados[p] = (tx, ty)
                portals_used.append((p, x, y, tx, ty))
                # IMPORTANTE: NÃO adiciona célula de entrada do portal ao rastro
                # O rastro é cortado - não há segmento conectando antes/depois do portal

    for p, caminho in caminhos.items():
        if p in eliminados or p in teleportados:
            continue
        x, y = caminho[-1]
        if boost_timers.get(p, 0) == 0 and _cell_in_boost_pad(x, y, boost_pads):
            boosts_activated.append(p)

    return teleportados, portals_used, boosts_activated


def _avancar_balas(
    bullets_list,
    width,
    height,
    obstacles,
    heads_prev,
    caminhos,
    alvos_finais,
    teleportados,
    eliminados,
    ghost_ativo,
    decrementar_ttl=True,
):
    """Avança um conjunto de balas `BULLET_SPEED` células e resolve impactos simetricamente."""
    pre_eliminados = set(eliminados)
    bike_cells = {}
    for q in alvos_finais:
        if q in pre_eliminados or ghost_ativo.get(q, False):
            continue
        if q in teleportados:
            bike_cells[q] = {alvos_finais[q]}
        else:
            bike_cells[q] = set(caminhos[q])

    surviving = []
    hits = []
    killed = {}

    for b in bullets_list:
        owner = int(b["owner"])
        bx = int(b["x"])
        by = int(b["y"])
        bdir = str(b["dir"])
        ttl = int(b["ttl"]) - (1 if decrementar_ttl else 0)
        if ttl < 0 or bdir not in DELTA:
            continue
        bdx, bdy = DELTA[bdir]
        bateu = False
        for _ in range(BULLET_SPEED):
            prev_bx, prev_by = bx, by
            bx += bdx
            by += bdy
            if not (0 <= bx < width and 0 <= by < height) or (bx, by) in obstacles:
                hits.append([owner, bx, by, "WALL"])
                bateu = True
                break
            alvos_atingidos = [
                q
                for q, bcells in sorted(bike_cells.items())
                if q != owner
                and ((bx, by) in bcells or ((bx, by) == heads_prev[q] and (prev_bx, prev_by) in bcells))
            ]
            if alvos_atingidos:
                for q in alvos_atingidos:
                    killed[q] = "BULLET"
                hits.append([owner, bx, by, "BIKE"])
                bateu = True
                break
        if not bateu and ttl > 0:
            surviving.append({"owner": owner, "x": bx, "y": by, "dir": bdir, "ttl": ttl})

    return surviving, hits, killed


def _coletar_powerups(
    width,
    height,
    caminhos,
    teleportados,
    eliminados,
    powerups_avail,
):
    """Processa coleta determinística de totens de super poder no ciclo."""
    raio = powerup_pickup_radius(width, height)
    picked = []
    if not powerups_avail:
        return picked

    for p in sorted(caminhos):
        if p in eliminados:
            continue
        visitadas = [teleportados[p]] if p in teleportados else caminhos[p]
        for cx, cy in visitadas:
            encontrado = None
            for (px, py) in sorted(powerups_avail):
                if abs(cx - px) <= raio and abs(cy - py) <= raio:
                    encontrado = (px, py)
                    break
            if encontrado is not None:
                kind = powerups_avail.pop(encontrado)
                picked.append([p, encontrado[0], encontrado[1], kind])
    return picked


def step(
    estado,
    direcoes,
    desconectados,
    n,
    disparos=(),
    ativar_speed=(),
    ativar_ghost=(),
):
    """Calcula um ciclo do jogo e devolve o registro determinístico do ciclo `n`.

    É uma função pura: lê `estado`, mas NÃO altera nada dele. Quem quiser o
    estado novo usa `aplicar_registro` (próximo passo).

    Super poderes suportados:
    - `"BULLET"`: disparos com TTL/velocidade próprios que eliminam motos rivais (`"BULLET"`)
    - `"SPEED"`: carga guardada que ativa super velocidade 3x por `SUPER_SPEED_TICKS` ciclos
    - `"GHOST"`: carga guardada que ativa modo sem colisão por `GHOST_TICKS` ciclos
    """
    width = estado["width"]
    height = estado["height"]
    obstacles = estado.get("obstacles", set())
    eliminados = {}  # pid -> motivo da eliminação neste ciclo

    # 1) Desconectados morrem primeiro e não se mexem neste ciclo
    for p in sorted(estado["alive"]):
        if estado["alive"][p] and p in desconectados:
            eliminados[p] = "DISC"

    # Timers e cargas são lidos no início do ciclo; aplicar_registro faz o consumo/decremento.
    boost_timers = estado.get("boost_timers", {})
    portal_cooldowns = estado.get("portal_cooldowns", {})
    speed_timers = estado.get("speed_timers", {})
    ghost_timers = estado.get("ghost_timers", {})
    speed_charges = estado.get("speed_charges", {})
    ghost_charges = estado.get("ghost_charges", {})
    ammo = estado.get("ammo", {})
    shoot_cooldowns = estado.get("shoot_cooldowns", {})
    disparos_set = set(disparos or ())
    ativar_speed_set = set(ativar_speed or ())
    ativar_ghost_set = set(ativar_ghost or ())

    # 1b) Ativação sob demanda de superpoderes guardados (efeito imediato neste ciclo)
    eff_speed_timers = dict(speed_timers)
    eff_ghost_timers = dict(ghost_timers)
    speed_activated = []
    ghost_activated = []
    for p in sorted(estado["alive"]):
        if not estado["alive"][p] or p in eliminados:
            continue
        if (
            p in ativar_speed_set
            and speed_charges.get(p, 0) > 0
            and speed_timers.get(p, 0) == 0
        ):
            speed_activated.append(p)
            eff_speed_timers[p] = SUPER_SPEED_TICKS
        if (
            p in ativar_ghost_set
            and ghost_charges.get(p, 0) > 0
            and ghost_timers.get(p, 0) == 0
        ):
            ghost_activated.append(p)
            eff_ghost_timers[p] = GHOST_TICKS

    # 2) Direção efetiva e caminho de cada moto viva
    caminhos, eff_dirs, ghost_ativo, wraps_map = _calcular_alvos_ciclo(
        estado, direcoes, eliminados, boost_timers, eff_speed_timers, eff_ghost_timers
    )

    # 3) Parede, obstáculos e rastro (motos GHOST ignoram colisões estáticas)
    caudas_livres = _avaliar_colisoes_estaticas(
        estado, caminhos, ghost_ativo, desconectados, eliminados
    )

    # 4) Portais e boost pads
    teleportados, portals_used, boosts_activated = _processar_portais_e_boosts(
        estado,
        caminhos,
        eliminados,
        caudas_livres,
        boost_timers,
        portal_cooldowns,
        ghost_ativo,
    )

    # 5) Mesma célula: apenas motos não-fantasmas colidem HEAD
    alvos_finais = {
        p: teleportados.get(p, caminho[-1])
        for p, caminho in caminhos.items()
        if p not in eliminados
    }
    por_alvo = {}
    for p, alvo_final in alvos_finais.items():
        if ghost_ativo.get(p, False):
            continue
        por_alvo.setdefault(alvo_final, []).append(p)
    for pids in por_alvo.values():
        if len(pids) >= 2:
            for p in pids:
                eliminados[p] = "HEAD"

    # 6) Avanço de balas já existentes em voo
    existing_bullets = [_normalize_bullet(b) for b in estado.get("bullets", ())]
    surv_existing, hits_existing, killed_existing = _avancar_balas(
        existing_bullets,
        width,
        height,
        obstacles,
        estado["heads"],
        caminhos,
        alvos_finais,
        teleportados,
        eliminados,
        ghost_ativo,
        decrementar_ttl=True,
    )
    eliminados.update(killed_existing)

    # 7) Novos disparos manuais + avanço imediato das novas balas
    bullets_fired = []
    new_bullets = []
    for p in sorted(alvos_finais):
        if p in eliminados:
            continue
        if (
            p in disparos_set
            and ammo.get(p, 0) > 0
            and shoot_cooldowns.get(p, 0) == 0
            and (len(surv_existing) + len(new_bullets)) < MAX_ACTIVE_BULLETS
        ):
            bullets_fired.append(p)
            ax, ay = alvos_finais[p]
            new_bullets.append(
                {
                    "owner": p,
                    "x": ax,
                    "y": ay,
                    "dir": eff_dirs[p],
                    "ttl": BULLET_TTL,
                }
            )

    surv_new, hits_new, killed_new = _avancar_balas(
        new_bullets,
        width,
        height,
        obstacles,
        estado["heads"],
        caminhos,
        alvos_finais,
        teleportados,
        eliminados,
        ghost_ativo,
        decrementar_ttl=False,
    )
    eliminados.update(killed_new)

    all_bullets = surv_existing + surv_new
    all_hits = hits_existing + hits_new

    # 8) Coleta de power-ups pelos sobreviventes
    powerups_avail = dict(estado.get("powerups", {}))
    powerups_picked = _coletar_powerups(
        width, height, caminhos, teleportados, eliminados, powerups_avail
    )

    # Garante invariante: listas de movimento/eventos de movimento contêm apenas sobreviventes
    portals_used = [item for item in portals_used if item[0] not in eliminados]
    boosts_activated = [p for p in boosts_activated if p not in eliminados]
    wraps_used = [
        [p, ox, oy, fx, fy]
        for p, (ox, oy, fx, fy) in sorted(wraps_map.items())
        if p not in eliminados and p not in teleportados
    ]

    # 9) Monta o registro
    mv = []
    for p in sorted(caminhos):
        if p in eliminados:
            continue
        alvo_final = alvos_finais[p]
        mv.append([p, alvo_final[0], alvo_final[1]])

    el = [[p, motivo] for p, motivo in sorted(eliminados.items())]

    # 10) Fim da partida: quem sobrou vivo depois deste ciclo
    vivos = [p for p in sorted(caminhos) if p not in eliminados]
    fim = None
    if not vivos:
        fim = {"result": "DRAW"}
    elif len(vivos) == 1:
        fim = {"result": "WIN", "winner": vivos[0]}

    registro = {"n": n, "mv": mv, "el": el, "end": fim}
    if portals_used:
        registro["portals_used"] = portals_used
    if boosts_activated:
        registro["boosts_activated"] = boosts_activated
    if powerups_picked:
        registro["powerups_picked"] = powerups_picked
    if speed_activated:
        registro["speed_activated"] = speed_activated
    if ghost_activated:
        registro["ghost_activated"] = ghost_activated
    if bullets_fired:
        registro["bullets_fired"] = bullets_fired
    if all_bullets:
        registro["bullets"] = [_bullet_to_list(b) for b in all_bullets]
    if all_hits:
        registro["bullet_hits"] = all_hits
    if wraps_used:
        registro["wraps_used"] = wraps_used
    return registro


def aplicar_movimento_rastro(
    pid,
    antigo_xy,
    novo_xy,
    width,
    height,
    obstacles,
    cells,
    trails,
    max_trail_length,
    *,
    usado_portal=False,
    ghost_ativo=False,
):
    """Aplica o avanço da moto `pid` sobre `cells` e `trails`, devolvendo a direção inferida."""
    nova_dir, passo = inferir_direcao_movimento(
        antigo_xy,
        novo_xy,
        allow_boost=True,
        allow_super_speed=True,
        width=width,
        height=height,
        allow_wrap=ghost_ativo,
    )

    if not usado_portal and nova_dir is not None and passo == SUPER_SPEED_STEPS:
        dx, dy = DELTA[nova_dir]
        cx, cy = antigo_xy
        celulas_passo = []
        for _ in range(passo):
            cx += dx
            cy += dy
            if ghost_ativo and width and height:
                cx %= width
                cy %= height
            celulas_passo.append((cx, cy))
    else:
        celulas_passo = [novo_xy]

    trail = trails.setdefault(pid, [])
    for pos in celulas_passo:
        if ghost_ativo and (pos in obstacles or pos in cells):
            continue
        cells[pos] = pid
        trail.append(pos)
        if max_trail_length is not None:
            while len(trail) > max_trail_length:
                oldest = trail.pop(0)
                if cells.get(oldest) == pid:
                    del cells[oldest]

    return nova_dir


def _atualizar_powerups_e_timers(
    powerups,
    powerup_respawns,
    boost_timers,
    portal_cooldowns,
    speed_timers,
    ghost_timers,
    ammo,
    shoot_cooldowns,
    registro,
    speed_charges=None,
    ghost_charges=None,
):
    """Atualiza timers, cooldowns, cargas guardadas, munição e respawns a partir de `registro`."""
    # Ativações sob demanda entram antes do decremento para valerem exatamente N ciclos (incluindo este)
    for p in registro.get("speed_activated", ()):
        if speed_charges is not None:
            speed_charges[p] = max(0, speed_charges.get(p, 0) - 1)
        speed_timers[p] = SUPER_SPEED_TICKS
    for p in registro.get("ghost_activated", ()):
        if ghost_charges is not None:
            ghost_charges[p] = max(0, ghost_charges.get(p, 0) - 1)
        ghost_timers[p] = GHOST_TICKS

    for p in boost_timers:
        if boost_timers[p] > 0:
            boost_timers[p] = max(0, boost_timers[p] - 1)
    for p in portal_cooldowns:
        if portal_cooldowns[p] > 0:
            portal_cooldowns[p] = max(0, portal_cooldowns[p] - 1)
    for p in speed_timers:
        if speed_timers[p] > 0:
            speed_timers[p] = max(0, speed_timers[p] - 1)
    for p in ghost_timers:
        if ghost_timers[p] > 0:
            ghost_timers[p] = max(0, ghost_timers[p] - 1)
    for p in shoot_cooldowns:
        if shoot_cooldowns[p] > 0:
            shoot_cooldowns[p] = max(0, shoot_cooldowns[p] - 1)

    for pos in list(powerup_respawns):
        rem, next_kind = powerup_respawns[pos]
        rem -= 1
        if rem <= 0:
            del powerup_respawns[pos]
            powerups[pos] = next_kind
        else:
            powerup_respawns[pos] = (rem, next_kind)

    for p in registro.get("bullets_fired", ()):
        ammo[p] = max(0, ammo.get(p, 0) - 1)
        shoot_cooldowns[p] = BULLET_COOLDOWN_TICKS

    for p in registro.get("boosts_activated", ()):
        boost_timers[p] = 30
    for item in registro.get("portals_used", ()):
        portal_cooldowns[item[0]] = 20

    for item in registro.get("powerups_picked", ()):
        p, px, py, kind = item[0], int(item[1]), int(item[2]), str(item[3])
        powerups.pop((px, py), None)
        next_kind = NEXT_POWERUP_KIND.get(kind, "BULLET")
        powerup_respawns[(px, py)] = (POWERUP_RESPAWN_TICKS, next_kind)
        if kind == "SPEED":
            if speed_charges is not None:
                speed_charges[p] = min(MAX_POWERUP_CHARGES, speed_charges.get(p, 0) + 1)
        elif kind == "GHOST":
            if ghost_charges is not None:
                ghost_charges[p] = min(MAX_POWERUP_CHARGES, ghost_charges.get(p, 0) + 1)
        elif kind == "BULLET":
            ammo[p] = min(MAX_AMMO, ammo.get(p, 0) + BULLET_PICKUP_AMMO)


def aplicar_registro(estado, registro):
    """Devolve um estado NOVO com o registro aplicado. Não altera o original."""
    width = estado["width"]
    height = estado["height"]
    obstacles = estado.get("obstacles", set())
    heads = dict(estado["heads"])
    dirs = dict(estado["dirs"])
    alive = dict(estado["alive"])
    cells = dict(estado["cells"])
    trails = {p: list(t) for p, t in estado.get("trails", {}).items()}
    max_trail = estado.get("max_trail_length")
    if max_trail is None and "max_trail_length" not in estado:
        if width == 200 and height == 140:
            max_trail = MAX_TRAIL_LENGTH_MAPA2
    boost_timers = dict(estado.get("boost_timers", {}))
    portal_cooldowns = dict(estado.get("portal_cooldowns", {}))
    speed_timers = dict(estado.get("speed_timers", {}))
    ghost_timers = dict(estado.get("ghost_timers", {}))
    speed_charges = dict(estado.get("speed_charges", {pid: 0 for pid in heads}))
    ghost_charges = dict(estado.get("ghost_charges", {pid: 0 for pid in heads}))
    ammo = dict(estado.get("ammo", {pid: INITIAL_AMMO for pid in heads}))
    shoot_cooldowns = dict(estado.get("shoot_cooldowns", {pid: 0 for pid in heads}))
    powerups = dict(estado.get("powerups", {}))
    powerup_respawns = dict(estado.get("powerup_respawns", {}))

    portais_usados = {item[0] for item in registro.get("portals_used", ())}
    ghost_act_set = set(registro.get("ghost_activated", ()))

    # Quem se moveu: atualiza posição, rastro e direção
    for p, x, y in registro["mv"]:
        ghost_ativo = (
            (ghost_timers.get(p, 0) > 0)
            or (p in ghost_act_set)
            or (heads[p] in obstacles)
        )
        nova_dir = aplicar_movimento_rastro(
            p,
            heads[p],
            (x, y),
            width,
            height,
            obstacles,
            cells,
            trails,
            max_trail,
            usado_portal=(p in portais_usados),
            ghost_ativo=ghost_ativo,
        )
        if nova_dir is not None:
            dirs[p] = nova_dir
        heads[p] = (x, y)

    # Quem foi eliminado: marca como morto (o rastro permanece)
    for p, _motivo in registro["el"]:
        alive[p] = False

    _atualizar_powerups_e_timers(
        powerups,
        powerup_respawns,
        boost_timers,
        portal_cooldowns,
        speed_timers,
        ghost_timers,
        ammo,
        shoot_cooldowns,
        registro,
        speed_charges=speed_charges,
        ghost_charges=ghost_charges,
    )

    bullets = [_normalize_bullet(b) for b in registro.get("bullets", ())]

    return {
        "width": width,
        "height": height,
        "heads": heads,
        "dirs": dirs,
        "alive": alive,
        "cells": cells,
        "trails": trails,
        "max_trail_length": max_trail,
        "obstacles": obstacles,
        "boost_pads": estado.get("boost_pads", set()),
        "portals": estado.get("portals", {}),
        "boost_timers": boost_timers,
        "portal_cooldowns": portal_cooldowns,
        "powerups": powerups,
        "powerup_respawns": powerup_respawns,
        "speed_timers": speed_timers,
        "ghost_timers": ghost_timers,
        "speed_charges": speed_charges,
        "ghost_charges": ghost_charges,
        "ammo": ammo,
        "shoot_cooldowns": shoot_cooldowns,
        "bullets": bullets,
    }