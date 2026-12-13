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
"""

# Direção contrária de cada uma (usada para ignorar a inversão)
OPOSTO = {"U": "D", "D": "U", "L": "R", "R": "L"}

# Quanto cada direção mexe em (x, y). O y cresce para baixo, por isso "U" é -1.
DELTA = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}

# Limite finito de células do rastro no Mapa 2.2 (200x140)
MAX_TRAIL_LENGTH_MAPA2 = 100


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
    
    NOTA: Para Mapa 2.2 (200x140), os obstáculos, boost pads e portais são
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
    return base


def inferir_direcao_movimento(antigo_xy, novo_xy, allow_boost=True):
    """Infere `(direcao, passo)` de um deslocamento ortogonal de 1 ou 2 celulas.

    Retorna `(dir_str, passo)` com `passo` em `(1, 2)` ou `(None, 0)` se invalido.
    """
    dx = novo_xy[0] - antigo_xy[0]
    dy = novo_xy[1] - antigo_xy[1]
    if dx != 0 and dy != 0:
        return None, 0
    dist = abs(dx) + abs(dy)
    if dist == 1:
        delta = (dx, dy)
    elif dist == 2 and allow_boost:
        delta = (dx // 2, dy // 2)
    else:
        return None, 0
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
    return estado


def avaliar_celula_estatica(x, y, width, height, obstacles, cells, caudas_livres):
    """Retorna 'WALL', 'TRAIL' ou None se a célula estiver livre neste ciclo."""
    if not (0 <= x < width and 0 <= y < height) or (x, y) in obstacles:
        return "WALL"
    if (x, y) in cells and (x, y) not in caudas_livres:
        return "TRAIL"
    return None


_avaliar_celula_estatica = avaliar_celula_estatica


def _calcular_alvos_ciclo(estado, direcoes, eliminados, boost_timers):
    """Calcula célula-alvo (e intermediária se boost ativo) de cada moto viva."""
    alvos = {}
    intermediarios = {}
    for p in sorted(estado["alive"]):
        if not estado["alive"][p] or p in eliminados:
            continue
        direcao = estado["dirs"][p]
        pedida = direcoes.get(p)
        if pedida in DELTA and pedida != OPOSTO[direcao]:
            direcao = pedida
        dx, dy = DELTA[direcao]
        x, y = estado["heads"][p]
        if boost_timers.get(p, 0) > 0:
            x1, y1 = x + dx, y + dy
            alvos[p] = (x1 + dx, y1 + dy)
            intermediarios[p] = (x1, y1)
        else:
            alvos[p] = (x + dx, y + dy)
    return alvos, intermediarios


def _avaliar_colisoes_estaticas(estado, alvos, intermediarios, desconectados, eliminados):
    """Avalia parede, obstáculos e rastro (célula intermediária do boost antes da final)."""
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

    for p, (fx, fy) in alvos.items():
        if p in intermediarios:
            ix, iy = intermediarios[p]
            motivo_inter = _avaliar_celula_estatica(
                ix, iy, width, height, obstacles, cells, caudas_livres
            )
            if motivo_inter is not None:
                eliminados[p] = motivo_inter
                continue
        motivo_final = _avaliar_celula_estatica(
            fx, fy, width, height, obstacles, cells, caudas_livres
        )
        if motivo_final is not None:
            eliminados[p] = motivo_final
    return caudas_livres


def _processar_portais_e_boosts(estado, alvos, eliminados, caudas_livres,
                                boost_timers, portal_cooldowns):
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

    for p, (x, y) in alvos.items():
        if p in eliminados:
            continue
        if (x, y) in portals and portal_cooldowns.get(p, 0) == 0:
            tx, ty = portals[(x, y)]
            if _avaliar_celula_estatica(
                tx, ty, width, height, obstacles, cells, caudas_livres
            ) is None:
                teleportados[p] = (tx, ty)
                portals_used.append((p, x, y, tx, ty))
                # IMPORTANTE: NÃO adiciona célula de entrada do portal ao rastro
                # O rastro é cortado - não há segmento conectando antes/depois do portal

    for p, (x, y) in alvos.items():
        if p in eliminados or p in teleportados:
            continue
        if boost_timers.get(p, 0) == 0 and _cell_in_boost_pad(x, y, boost_pads):
            boosts_activated.append(p)

    return teleportados, portals_used, boosts_activated


def step(estado, direcoes, desconectados, n):
    """Calcula um ciclo do jogo e devolve o registro {n, mv, el, end, portals_used, boosts_activated}.

    É uma função pura: lê `estado`, mas NÃO altera nada dele. Quem quiser o
    estado novo usa `aplicar_registro` (próximo passo).

    Novidades Mapa 2.2:
    - Obstáculos sólidos (abismo + pilares) bloqueiam movimento (eliminação WALL)
    - Boost pads ativam velocidade 2x por 30 ticks (3s @ 100ms/tick)
    - Portais teleportam preservando direção, cortam rastro (sem segmento fantasma)
    - Cooldowns: portal 20 ticks (2s), boost pad 50 ticks (5s) por jogador
    """
    eliminados = {}  # pid -> motivo da eliminação neste ciclo

    # 1) Desconectados morrem primeiro e não se mexem neste ciclo
    for p in sorted(estado["alive"]):
        if estado["alive"][p] and p in desconectados:
            eliminados[p] = "DISC"

    # Timers ativos são lidos no início do ciclo; aplicar_registro faz o decremento.
    boost_timers = estado.get("boost_timers", {})
    portal_cooldowns = estado.get("portal_cooldowns", {})

    # 2) Direção efetiva e célula-alvo de cada moto viva
    alvos, intermediarios = _calcular_alvos_ciclo(estado, direcoes, eliminados, boost_timers)

    # 3) Parede, obstáculos e rastro (célula intermediária do boost verificada antes da final)
    caudas_livres = _avaliar_colisoes_estaticas(
        estado, alvos, intermediarios, desconectados, eliminados
    )

    # 4) Portais e boost pads
    teleportados, portals_used, boosts_activated = _processar_portais_e_boosts(
        estado, alvos, eliminados, caudas_livres, boost_timers, portal_cooldowns
    )

    # 5) Mesma célula: agrupa as motos que sobraram por célula-alvo FINAL
    por_alvo = {}
    for p, alvo in alvos.items():
        if p in eliminados:
            continue
        alvo_final = teleportados.get(p, alvo)
        por_alvo.setdefault(alvo_final, []).append(p)
    for pids in por_alvo.values():
        if len(pids) >= 2:  # duas ou mais na mesma célula: todas morrem
            for p in pids:
                eliminados[p] = "HEAD"

    # 6) Monta o registro
    mv = []
    for p, alvo in sorted(alvos.items()):
        if p in eliminados:
            continue
        alvo_final = teleportados.get(p, alvo)
        mv.append([p, alvo_final[0], alvo_final[1]])

    el = [[p, motivo] for p, motivo in sorted(eliminados.items())]

    # 7) Fim da partida: quem sobrou vivo depois deste ciclo
    vivos = [p for p in sorted(alvos) if p not in eliminados]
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
    return registro


def aplicar_registro(estado, registro):
    """Devolve um estado NOVO com o registro aplicado. Não altera o original."""
    heads = dict(estado["heads"])
    dirs = dict(estado["dirs"])
    alive = dict(estado["alive"])
    cells = dict(estado["cells"])
    trails = {p: list(t) for p, t in estado.get("trails", {}).items()}
    max_trail = estado.get("max_trail_length")
    if max_trail is None and "max_trail_length" not in estado:
        if estado["width"] == 200 and estado["height"] == 140:
            max_trail = MAX_TRAIL_LENGTH_MAPA2
    boost_timers = dict(estado.get("boost_timers", {}))
    portal_cooldowns = dict(estado.get("portal_cooldowns", {}))

    # Quem se moveu: atualiza posição, rastro e direção
    for p, x, y in registro["mv"]:
        # A direção é deduzida de quanto a moto andou (1 célula ou 2 com boost)
        nova_dir, _ = inferir_direcao_movimento(heads[p], (x, y))
        if nova_dir is not None:
            dirs[p] = nova_dir
        heads[p] = (x, y)
        cells[(x, y)] = p
        trail = trails.setdefault(p, [])
        trail.append((x, y))
        if max_trail is not None:
            while len(trail) > max_trail:
                oldest = trail.pop(0)
                if cells.get(oldest) == p:
                    del cells[oldest]

    # Portais usados: NÃO adiciona rastro na entrada do portal (corte limpo)
    # A célula de saída JÁ está em `mv` e será adicionada acima
    if "portals_used" in registro:
        for p, from_x, from_y, to_x, to_y in registro["portals_used"]:
            # Remove rastro da entrada do portal se foi adicionado incorretamente
            # (a entrada NÃO está em mv, então não foi adicionada - correto)
            pass

    # Quem foi eliminado: marca como morto (o rastro permanece)
    for p, motivo in registro["el"]:
        alive[p] = False

    # Atualiza timers
    for p in boost_timers:
        if boost_timers[p] > 0:
            boost_timers[p] = max(0, boost_timers[p] - 1)
    for p in portal_cooldowns:
        if portal_cooldowns[p] > 0:
            portal_cooldowns[p] = max(0, portal_cooldowns[p] - 1)
    # Reaplica boosts ativados neste ciclo
    if "boosts_activated" in registro:
        for p in registro["boosts_activated"]:
            boost_timers[p] = 30
    # Reaplica cooldowns de portal
    if "portals_used" in registro:
        for p, _, _, _, _ in registro["portals_used"]:
            portal_cooldowns[p] = 20

    novo = {"width": estado["width"], "height": estado["height"],
            "heads": heads, "dirs": dirs, "alive": alive, "cells": cells,
            "trails": trails, "max_trail_length": max_trail,
            "obstacles": estado.get("obstacles", set()),
            "boost_pads": estado.get("boost_pads", set()),
            "portals": estado.get("portals", {}),
            "boost_timers": boost_timers,
            "portal_cooldowns": portal_cooldowns}
    return novo