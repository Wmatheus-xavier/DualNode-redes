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

# Spawns para arena 200x140 (Mapa 2.2 - Arquipélago)
# 4 jogadores nas ilhas principais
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


def _circle_cells(cx, cy, r):
    """Retorna células dentro de um círculo centrado em (cx, cy) com raio r."""
    cells = set()
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            if dx * dx + dy * dy <= r * r:
                cells.add((cx + dx, cy + dy))
    return cells


def _ellipse_cells(cx, cy, rx, ry):
    """Retorna células dentro de uma elipse centrada em (cx, cy) com raios rx, ry."""
    cells = set()
    for dx in range(-rx, rx + 1):
        for dy in range(-ry, ry + 1):
            if (dx * dx) * (ry * ry) + (dy * dy) * (rx * rx) <= (rx * rx) * (ry * ry):
                cells.add((cx + dx, cy + dy))
    return cells


def _rect_cells(x0, y0, x1, y1):
    """Retorna células dentro de um retângulo inclusivo."""
    cells = set()
    for x in range(min(x0, x1), max(x0, x1) + 1):
        for y in range(min(y0, y1), max(y0, y1) + 1):
            cells.add((x, y))
    return cells


def _line_cells(x0, y0, x1, y1, width):
    """Retorna células de uma linha grossa (largura = width células) entre dois pontos."""
    cells = set()
    # Bresenham para linha
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    
    x, y = x0, y0
    half_w = width // 2
    while True:
        for wx in range(-half_w, half_w + 1):
            for wy in range(-half_w, half_w + 1):
                cells.add((x + wx, y + wy))
        if x == x1 and y == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x += sx
        if e2 < dx:
            err += dx
            y += sy
    return cells


def area_jogavel_mapa2(width, height):
    """Área jogável (ilhas ∪ pontes) do Mapa 2.2. Fonte única para lógica e render."""
    if width != 200 or height != 140:
        return set()

    # ============================================================
    # DEFINIÇÃO DO ARQUIPÉLAGO - ILHAS E PONTES (células JOGÁVEIS)
    # ============================================================
    # Tudo que NÃO estiver nestas áreas será preenchido como obstáculo (abismo)
    
    ilhas = set()
    pontes = set()
    
    # --- ILHA CENTRAL: Octogonal gigante no centro (100, 70) ---
    # Octógono aproximado: retângulo central + cantos chanfrados
    cx, cy = 100, 70
    # Corpo principal: elipse 50x35
    ilhas.update(_ellipse_cells(cx, cy, 50, 35))
    # Cantos chanfrados (remover extremidades para formar octógono)
    for dx, dy in [(-50, -35), (50, -35), (-50, 35), (50, 35)]:
        for ddx in range(-8, 9):
            for ddy in range(-8, 9):
                ilhas.discard((cx + dx + ddx, cy + dy + ddy))
    
    # --- ILHA NORTE: Acima da central (100, ~20) ---
    cx_n, cy_n = 100, 20
    ilhas.update(_ellipse_cells(cx_n, cy_n, 28, 18))
    
    # --- ILHA SUL: Abaixo da central (100, ~120) ---
    cx_s, cy_s = 100, 120
    ilhas.update(_ellipse_cells(cx_s, cy_s, 28, 18))
    
    # --- ILHA OESTE: Esquerda da central (~35, 70) ---
    cx_w, cy_w = 35, 70
    ilhas.update(_ellipse_cells(cx_w, cy_w, 22, 25))
    
    # --- ILHA LESTE: Direita da central (~165, 70) ---
    cx_e, cy_e = 165, 70
    ilhas.update(_ellipse_cells(cx_e, cy_e, 22, 25))
    
    # --- ILHA NOROESTE (periférica) ---
    ilhas.update(_circle_cells(50, 35, 15))
    
    # --- ILHA NORDESTE (periférica) ---
    ilhas.update(_circle_cells(150, 35, 15))
    
    # --- ILHA SUDOESTE (periférica) ---
    ilhas.update(_circle_cells(50, 105, 15))
    
    # --- ILHA SUDESTE (periférica) ---
    ilhas.update(_circle_cells(150, 105, 15))
    
    # --- PONTES LARGAS (6-10 células) CONECTANDO AS ILHAS ---
    
    # Central ↔ Norte (ponte vertical larga)
    pontes.update(_rect_cells(92, 38, 108, 55))  # 17 células largura
    
    # Central ↔ Sul (ponte vertical larga)
    pontes.update(_rect_cells(92, 85, 108, 102))  # 17 células largura
    
    # Central ↔ Oeste (ponte horizontal larga)
    pontes.update(_rect_cells(57, 62, 77, 78))  # 17 células largura
    
    # Central ↔ Leste (ponte horizontal larga)
    pontes.update(_rect_cells(123, 62, 143, 78))  # 17 células largura
    
    # Norte ↔ Noroeste (ponte diagonal aproximada)
    pontes.update(_line_cells(72, 32, 55, 35, 8))
    
    # Norte ↔ Nordeste (ponte diagonal aproximada)
    pontes.update(_line_cells(128, 32, 145, 35, 8))
    
    # Sul ↔ Sudoeste (ponte diagonal aproximada)
    pontes.update(_line_cells(72, 108, 55, 105, 8))
    
    # Sul ↔ Sudeste (ponte diagonal aproximada)
    pontes.update(_line_cells(128, 108, 145, 105, 8))
    
    # Oeste ↔ Noroeste
    pontes.update(_line_cells(45, 55, 50, 38, 8))
    
    # Leste ↔ Nordeste
    pontes.update(_line_cells(155, 55, 150, 38, 8))
    
    # Oeste ↔ Sudoeste
    pontes.update(_line_cells(45, 85, 50, 102, 8))
    
    # Leste ↔ Sudeste
    pontes.update(_line_cells(155, 85, 150, 102, 8))
    
    # Anel externo conectando ilhas periféricas (pontes curvas)
    # Noroeste → Nordeste (topo)
    pontes.update(_line_cells(50, 25, 150, 25, 6))
    # Nordeste → Sudeste (direita)
    pontes.update(_line_cells(160, 35, 160, 105, 6))
    # Sudeste → Sudoeste (baixo)
    pontes.update(_line_cells(150, 115, 50, 115, 6))
    # Sudoeste → Noroeste (esquerda)
    pontes.update(_line_cells(40, 105, 40, 35, 6))
    
    # ============================================================
    # ÁREA JOGÁVEL = ILHAS ∪ PONTES
    # ============================================================
    return {(x, y) for (x, y) in (ilhas | pontes) if 0 <= x < width and 0 <= y < height}


def gerar_obstaculos_mapa2(width, height):
    """Gera o conjunto de obstáculos sólidos do Mapa 2.2 (Arquipélago TRON).

    TUDO que NÃO for ilha ou ponte = ABISMO (obstáculo sólido / WALL).
    Retorna set de (x, y) que são células BLOQUEADAS (void/abismo).
    Inclui: vazio fora das ilhas/pontes + pilares internos nas ilhas.
    """
    if width != 200 or height != 140:
        return set()

    area_jogavel = area_jogavel_mapa2(width, height)

    # ============================================================
    # OBSTÁCULOS = TUDO FORA DA ÁREA JOGÁVEL (ABISMO) + PILARES INTERNOS
    # ============================================================
    obstaculos = set()
    
    # 1. Abismo: todas as células fora da área jogável
    for x in range(width):
        for y in range(height):
            if (x, y) not in area_jogavel:
                obstaculos.add((x, y))
    
    # 2. Pilares Monumentais DENTRO das ilhas (obstáculos internos jogáveis)
    # Pilares na Ilha Central (anel de 8 pilares ao redor do centro)
    pilares_centro = [
        (85, 55), (100, 50), (115, 55),  # topo
        (120, 70),                        # direita
        (115, 85), (100, 90), (85, 85),  # base
        (80, 70),                         # esquerda
    ]
    for cx, cy in pilares_centro:
        # Pilar raio 2 (círculo 5x5)
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares na Ilha Norte (4 pilares)
    for cx, cy in [(90, 12), (110, 12), (90, 28), (110, 28)]:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares na Ilha Sul (4 pilares)
    for cx, cy in [(90, 112), (110, 112), (90, 128), (110, 128)]:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares na Ilha Oeste (3 pilares)
    for cx, cy in [(25, 60), (25, 70), (25, 80)]:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares na Ilha Leste (3 pilares)
    for cx, cy in [(175, 60), (175, 70), (175, 80)]:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares nas ilhas periféricas (1 pilar central cada)
    for cx, cy in [(50, 35), (150, 35), (50, 105), (150, 105)]:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:
                    px, py = cx + dx, cy + dy
                    if (px, py) in area_jogavel:
                        obstaculos.add((px, py))
    
    # Pilares nas pontes (bases de suporte - pilares alongados)
    # Pontes NS (central-norte e central-sul)
    for cx, cy in [(100, 40), (100, 45), (100, 50), (100, 55),
                    (100, 85), (100, 90), (100, 95), (100, 100)]:
        for dx in range(-1, 2):
            for dy in range(-1, 2):
                px, py = cx + dx, cy + dy
                if (px, py) in area_jogavel:
                    obstaculos.add((px, py))
    
    # Pontes EO (central-oeste e central-leste)
    for cx, cy in [(62, 70), (67, 70), (72, 70),
                    (128, 70), (133, 70), (138, 70)]:
        for dx in range(-1, 2):
            for dy in range(-1, 2):
                px, py = cx + dx, cy + dy
                if (px, py) in area_jogavel:
                    obstaculos.add((px, py))
    
    # Filtrar apenas os que estão dentro da arena
    return {(x, y) for (x, y) in obstaculos if 0 <= x < width and 0 <= y < height}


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

    estado = {
        "width": width,
        "height": height,
        "heads": heads,
        "dirs": dirs,
        "alive": alive,
        "cells": cells,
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
    portals_used = []  # [(pid, from_x, from_y, to_x, to_y), ...]
    boosts_activated = []  # [pid, ...]

    # 1) Desconectados morrem primeiro e não se mexem neste ciclo
    for p in sorted(estado["alive"]):
        if estado["alive"][p] and p in desconectados:
            eliminados[p] = "DISC"

    # 2) Decrementa timers de boost e cooldowns de portal
    boost_timers = dict(estado.get("boost_timers", {}))
    portal_cooldowns = dict(estado.get("portal_cooldowns", {}))
    for p in boost_timers:
        if boost_timers[p] > 0:
            boost_timers[p] -= 1
    for p in portal_cooldowns:
        if portal_cooldowns[p] > 0:
            portal_cooldowns[p] -= 1

    # 3) Direção efetiva e célula-alvo de cada moto viva
    alvos = {}  # pid -> (x, y) célula alvo ANTES de portal
    teleportados = {}  # pid -> (x, y) célula final DEPOIS de portal (se aplicável)

    for p in sorted(estado["alive"]):
        if not estado["alive"][p] or p in eliminados:
            continue
        direcao = estado["dirs"][p]
        pedida = direcoes.get(p)
        # Só vale se for uma direção válida e não for a inversa da atual
        if pedida in DELTA and pedida != OPOSTO[direcao]:
            direcao = pedida
        dx, dy = DELTA[direcao]
        x, y = estado["heads"][p]

        # Boost ativo: move 2 células por tick (salta uma célula intermediária)
        boost_ativo = boost_timers.get(p, 0) > 0
        if boost_ativo:
            # Primeira célula
            x1, y1 = x + dx, y + dy
            # Segunda célula
            x2, y2 = x1 + dx, y1 + dy
            alvos[p] = (x2, y2)
            # Guarda célula intermediária para colisão
            alvos[p + 1000] = (x1, y1)  # sentinela para célula intermediária
        else:
            alvos[p] = (x + dx, y + dy)

    # 4) Parede, obstáculos e rastro (olham só o estado do INÍCIO do ciclo)
    obstacles = estado.get("obstacles", set())
    cells = estado["cells"]
    width = estado["width"]
    height = estado["height"]

    for p, (x, y) in list(alvos.items()):
        if p >= 1000:  # pula sentinelas de célula intermediária de boost
            continue
        # Fora da arena = parede
        if not (0 <= x < width and 0 <= y < height):
            eliminados[p] = "WALL"
        # Obstáculo sólido (abismo ou pilar)
        elif (x, y) in obstacles:
            eliminados[p] = "WALL"
        # Rastro
        elif (x, y) in cells:
            eliminados[p] = "TRAIL"

    # Verifica células intermediárias de boost (colisão na célula "saltada")
    for p, (x, y) in list(alvos.items()):
        if p < 1000:
            continue
        real_p = p - 1000
        if real_p in eliminados:
            continue
        if not (0 <= x < width and 0 <= y < height):
            eliminados[real_p] = "WALL"
        elif (x, y) in obstacles:
            eliminados[real_p] = "WALL"
        elif (x, y) in cells:
            eliminados[real_p] = "TRAIL"

    # 5) Portais: teleporte preservando direção, corta rastro
    portals = estado.get("portals", {})
    for p in list(alvos.keys()):
        if p >= 1000 or p in eliminados:
            continue
        x, y = alvos[p]
        if (x, y) in portals and portal_cooldowns.get(p, 0) == 0:
            tx, ty = portals[(x, y)]
            # Verifica se destino do portal é válido (não parede/obstáculo/rastro)
            if (0 <= tx < width and 0 <= ty < height and
                (tx, ty) not in obstacles and (tx, ty) not in cells):
                teleportados[p] = (tx, ty)
                portals_used.append((p, x, y, tx, ty))
                portal_cooldowns[p] = 20  # 2s cooldown
                # IMPORTANTE: NÃO adiciona célula de entrada do portal ao rastro
                # O rastro é cortado - não há segmento conectando antes/depois do portal
            else:
                # Portal bloqueado: trata como colisão normal na entrada
                eliminados[p] = "WALL"

    # 6) Boost pads: ativa boost se passar por cima (e não está em cooldown)
    boost_pads = estado.get("boost_pads", set())
    for p in list(alvos.keys()):
        if p >= 1000 or p in eliminados or p in teleportados:
            continue
        x, y = alvos[p]
        # Verifica se a célula alvo OU a célula intermediária (boost) está em pad
        cells_to_check = [(x, y)]
        if boost_timers.get(p, 0) > 0:
            # Já tem boost ativo, não reativa
            pass
        elif _cell_in_boost_pad(x, y, boost_pads):
            boost_timers[p] = 30  # 3s @ 100ms/tick
            boosts_activated.append(p)
        # Célula intermediária para boost ativo
        if p + 1000 in alvos:
            ix, iy = alvos[p + 1000]
            if _cell_in_boost_pad(ix, iy, boost_pads) and boost_timers.get(p, 0) == 0:
                boost_timers[p] = 30
                boosts_activated.append(p)

    # 7) Mesma célula: agrupa as motos que sobraram por célula-alvo FINAL
    # (após portal, a célula final é a de saída do portal)
    por_alvo = {}
    for p, alvo in alvos.items():
        if p >= 1000 or p in eliminados:
            continue
        alvo_final = teleportados.get(p, alvo)
        por_alvo.setdefault(alvo_final, []).append(p)
    for pids in por_alvo.values():
        if len(pids) >= 2:  # duas ou mais na mesma célula: todas morrem
            for p in pids:
                eliminados[p] = "HEAD"

    # 8) Monta o registro
    mv = []
    for p, (x, y) in sorted(alvos.items()):
        if p >= 1000 or p in eliminados:
            continue
        alvo_final = teleportados.get(p, (x, y))
        mv.append([p, alvo_final[0], alvo_final[1]])

    el = [[p, motivo] for p, motivo in sorted(eliminados.items())]

    # 9) Fim da partida: quem sobrou vivo depois deste ciclo
    vivos = [p for p in sorted(alvos) if p < 1000 and p not in eliminados]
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
    boost_timers = dict(estado.get("boost_timers", {}))
    portal_cooldowns = dict(estado.get("portal_cooldowns", {}))

    # Quem se moveu: atualiza posição, rastro e direção
    for p, x, y in registro["mv"]:
        antigo_x, antigo_y = heads[p]
        # A direção é deduzida de quanto a moto andou (ex.: +1 em x = "R")
        for nome, delta in DELTA.items():
            if delta == (x - antigo_x, y - antigo_y):
                dirs[p] = nome
                break
        heads[p] = (x, y)
        cells[(x, y)] = p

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
            "obstacles": estado.get("obstacles", set()),
            "boost_pads": estado.get("boost_pads", set()),
            "portals": estado.get("portals", {}),
            "boost_timers": boost_timers,
            "portal_cooldowns": portal_cooldowns}
    return novo