"""Regras do jogo DualNode (ciclo determinístico).

Este módulo não usa rede, tela nem relógio: só recebe dados e devolve dados.
O estado do jogo é um dicionário com estas chaves (as mesmas que o host usa):
    width, height : tamanho da arena
    heads         : {pid: (x, y)}  posição atual da moto
    dirs          : {pid: "U"/"D"/"L"/"R"}  direção atual
    alive         : {pid: True/False}  se a moto ainda está viva
    cells         : {(x, y): pid}  células ocupadas por rastro
    obstacles     : {(x, y)}  células bloqueadas (paredes/pilares fixos)
    trails        : {pid: [(x, y), ...]}  rastro ordenado por jogador (FIFO, cabeça no final)
    max_trail_length : int  comprimento máximo do rastro por jogador
    trail_fade_percent : float  porcentagem do rastro que faz fade (0.0-1.0)
"""

import math

# Direção contrária de cada uma (usada para ignorar a inversão)
OPOSTO = {"U": "D", "D": "U", "L": "R", "R": "L"}

# Quanto cada direção mexe em (x, y). O y cresce para baixo, por isso "U" é -1.
DELTA = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}

# Spawns padrão para Mapa 2.1 (140x100) - 4 jogadores nas 4 áreas principais
# Spawn 0: Oeste (corredor oeste) - virado para Leste
# Spawn 1: Leste (corredor leste) - virado para Oeste
# Spawn 2: Norte (avenida norte, acima da galeria de pilares) - virado para Sul
# Spawn 3: Sul (avenida sul, abaixo da galeria de pilares) - virado para Norte
START_MAPA21 = {
    0: (15, 50, "R"),   # Oeste - corredor oeste (livre)
    1: (124, 50, "L"),  # Leste - corredor leste (livre)
    2: (70, 8, "D"),    # Norte - avenida norte, acima da galeria de pilares (y=15-23)
    3: (70, 90, "U"),   # Sul - avenida sul, abaixo da galeria de pilares (y=84-92)
}

# Fallback para arenas pequenas/retangulares (compatibilidade)
START = {0: (5, 5, "R"), 1: (34, 14, "L"), 2: (20, 1, "D"), 3: (20, 18, "U")}


def gerar_mapa_21(width: int, height: int) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """
    Gera o mapa 2.1 determinístico (não-retangular com obstáculos).
    
    Retorna: (obstacles, spawn_zones)
    - obstacles: set de (x, y) células bloqueadas (paredes externas + pilares internos)
    - spawn_zones: set de (x, y) células válidas para spawn (áreas livres)
    """
    obstacles = set()
    
    if width != 140 or height != 100:
        # Para outras dimensões, retorna arena retangular simples com bordas
        for x in range(width):
            obstacles.add((x, 0))
            obstacles.add((x, height - 1))
        for y in range(height):
            obstacles.add((0, y))
            obstacles.add((width - 1, y))
        return obstacles, set()
    
    # === MAPA 2.1: 140x100 ===
    
    # 1. Paredes externas - SILHUETA OCTOGONAL COM RECORTES
    # Bordas superior e inferior (com recortes nos cantos)
    for x in range(3, 137):  # Deixa recortes de 3 células nos cantos
        obstacles.add((x, 0))
        obstacles.add((x, 99))
    
    # Bordas laterais (com recortes nos cantos)
    for y in range(3, 97):
        obstacles.add((0, y))
        obstacles.add((139, y))
    
    # Cantos chanfrados (recortes diagonais de 3 células)
    for i in range(3):
        obstacles.discard((i, i))           # canto sup-esq
        obstacles.discard((139-i, i))       # canto sup-dir
        obstacles.discard((i, 99-i))        # canto inf-esq
        obstacles.discard((139-i, 99-i))    # canto inf-dir
    
    # Recortes laterais (indentations de 5 células nas laterais)
    for y in range(45, 55):
        obstacles.add((0, y))      # recorte lateral esquerdo
        obstacles.add((139, y))    # recorte lateral direito
    for x in range(65, 75):
        obstacles.add((x, 0))      # recorte topo central
        obstacles.add((x, 99))     # recorte base central
    
    # 2. Paredes internas - CÂMARA DO REATOR CENTRAL (aprox. centro 70,50)
    # Anel de 8 pilares ao redor do centro (raio ~8 células)
    reator_cx, reator_cy = 70, 50
    raio_pilares = 8
    for i in range(8):
        angle = i * (2 * 3.14159 / 8)
        px = int(round(reator_cx + raio_pilares * math.cos(angle)))
        py = int(round(reator_cy + raio_pilares * math.sin(angle)))
        # Pilar 3x3
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                obstacles.add((px + dx, py + dy))
    
    # Entradas/saídas do reator (4 aberturas cardeais no anel)
    for dx, dy in [(0, -1), (1, 0), (0, 1), (-1, 0)]:
        ex = int(round(reator_cx + (raio_pilares + 2) * dx))
        ey = int(round(reator_cy + (raio_pilares + 2) * dy))
        for dx2 in (-1, 0, 1):
            for dy2 in (-1, 0, 1):
                obstacles.discard((ex + dx2, ey + dy2))
    
    # 3. GALERIA DE PILARES NORTE (slalom) - acima do reator
    # 12 pilares em duas fileiras (slalom N-S)
    for row in range(2):
        for col in range(6):
            px = 25 + col * 15 + (row * 7)  # zigzag
            py = 15 + row * 8
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    obstacles.add((px + dx, py + dy))
    
    # 4. GALERIA DE PILARES SUL (espelhada) - abaixo do reator
    for row in range(2):
        for col in range(6):
            px = 25 + col * 15 + (row * 7)
            py = 84 - row * 8
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    obstacles.add((px + dx, py + dy))
    
    # 5. CORREDOR LESTE (ponte de flanqueamento) - x ~120-135, y 30-70
    for x in range(120, 135):
        for y in range(30, 70):
            if x == 120 or x == 134 or y == 30 or y == 69:
                obstacles.add((x, y))  # paredes do corredor
    
    # 6. CORREDOR OESTE (espelhado) - x ~5-19, y 30-70
    for x in range(5, 20):
        for y in range(30, 70):
            if x == 5 or x == 19 or y == 30 or y == 69:
                obstacles.add((x, y))
    
    # 7. Recortes laterais internos (indentations nas laterais do mapa)
    for y in range(45, 55):
        if (0, y) in obstacles:
            obstacles.remove((0, y))      # abre passagem no recorte esq
        if (139, y) in obstacles:
            obstacles.remove((139, y))    # abre passagem no recorte dir
    
    # Áreas válidas para spawn (livres de obstáculos, com margem)
    spawn_zones = set()
    for x in range(5, 135):
        for y in range(5, 95):
            if (x, y) not in obstacles:
                # Verifica se tem espaço 3x3 livre ao redor
                livre = True
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        if (x + dx, y + dy) in obstacles:
                            livre = False
                            break
                if livre:
                    spawn_zones.add((x, y))
    
    return obstacles, spawn_zones


def posicoes_iniciais(width, height):
    """Devolve {pid: (x, y, dir)} dentro de [0, width) x [0, height).
    
    Para Mapa 2.1 (140x100): usa spawns fixos do START_MAPA21.
    Para arenas >= 35x19 preserva exatamente as coordenadas padrão START.
    Para arenas menores (mínimo 5x5), escala proporcionalmente com margem
    segura para que nenhum jogador nasça fora do tabuleiro ou sobreposto.
    """
    if width == 140 and height == 100:
        return dict(START_MAPA21)
    if width >= 35 and height >= 19:
        return dict(START)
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


def novo_estado(width, height, pids, max_trail_length=50, trail_fade_percent=0.15):
    """Monta o estado inicial para os jogadores da lista `pids`."""
    spawns = posicoes_iniciais(width, height)
    heads, dirs, alive, cells = {}, {}, {}, {}
    trails = {}
    obstacles = set()
    
    if width == 140 and height == 100:
        obstacles, _ = gerar_mapa_21(width, height)
    
    for p in pids:
        x, y, d = spawns[p]
        heads[p] = (x, y)
        dirs[p] = d
        alive[p] = True
        cells[(x, y)] = p  # a célula inicial já conta como rastro
        trails[p] = [(x, y)]  # rastro FIFO (cabeça no final)
    
    return {
        "width": width,
        "height": height,
        "heads": heads,
        "dirs": dirs,
        "alive": alive,
        "cells": cells,
        "obstacles": obstacles,
        "trails": trails,
        "max_trail_length": max_trail_length,
        "trail_fade_percent": trail_fade_percent,
    }


def welcome_state(estado, tick_ms):
    """Resume o estado no formato que vai dentro da mensagem WELCOME."""
    # Não envia obstacles/trails no WELCOME (são determinísticos pelo tamanho da arena)
    # O cliente gera localmente via gerar_mapa_21()
    return {"width": estado["width"], "height": estado["height"], "tick_ms": tick_ms,
            "players": [{"pid": p, "x": estado["heads"][p][0],
                         "y": estado["heads"][p][1], "dir": estado["dirs"][p]}
                        for p in sorted(estado["heads"])]}


def step(estado, direcoes, desconectados, n):
    """Calcula um ciclo do jogo e devolve o registro {n, mv, el, end}.
    
    É uma função pura: lê `estado`, mas NÃO altera nada dele. Quem quiser o
    estado novo usa `aplicar_registro` (próximo passo).
    
    Novidades Mapa 2.1:
    - Obstáculos (paredes/pilares) causam WALL
    - Rastro finito com expiração FIFO (max_trail_length)
    - Trail fade na cauda (trail_fade_percent)
    """
    max_trail_length = estado.get("max_trail_length", 50)
    trail_fade_percent = estado.get("trail_fade_percent", 0.15)
    obstacles = estado.get("obstacles", set())
    trails = estado.get("trails", {})
    
    eliminados = {}  # pid -> motivo da eliminação neste ciclo

    # 1) Desconectados morrem primeiro e não se mexem neste ciclo
    for p in sorted(estado["alive"]):
        if estado["alive"][p] and p in desconectados:
            eliminados[p] = "DISC"

    # 2) Direção efetiva e célula-alvo de cada moto viva
    alvos = {}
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
        alvos[p] = (x + dx, y + dy)

    # 3) Obstáculos, parede e rastro (olham só o estado do INÍCIO do ciclo)
    for p, (x, y) in alvos.items():
        # Obstáculos (paredes/pilares fixos)
        if (x, y) in estado.get("obstacles", set()):
            eliminados[p] = "WALL"
        # Parede (fora da arena)
        elif not (0 <= x < estado["width"] and 0 <= y < estado["height"]):
            eliminados[p] = "WALL"
        # Rastro (inclui próprio rastro e de outros)
        elif (x, y) in estado["cells"]:
            eliminados[p] = "TRAIL"

    # 4) Mesma célula: agrupa as motos que sobraram por célula-alvo
    por_alvo = {}
    for p, alvo in alvos.items():
        if p not in eliminados:
            por_alvo.setdefault(alvo, []).append(p)
    for pids in por_alvo.values():
        if len(pids) >= 2:  # duas ou mais na mesma célula: todas morrem
            for p in pids:
                eliminados[p] = "HEAD"

    # 5) Atualiza rastros FIFO para quem sobreviveu
    trails_novos = {}
    for p in estado["alive"]:
        if p in eliminados:
            # Para eliminados, mantém o rastro congelado (não adiciona nova posição)
            if p in estado.get("trails", {}):
                trails_novos[p] = estado["trails"][p]
            continue
        # Adiciona nova posição da cabeça ao rastro
        trail_atual = estado.get("trails", {}).get(p, [])
        novo_trail = trail_atual + [estado["heads"][p]]  # posição ANTIGA vira rastro
        # Se moveu, adiciona nova posição
        novo_x, novo_y = alvos[p]
        novo_trail.append((novo_x, novo_y))
        # FIFO: remove cauda se excedeu max_trail_length
        if len(novo_trail) > estado.get("max_trail_length", 50):
            novo_trail = novo_trail[-estado["max_trail_length"]:]
        trails_novos[p] = novo_trail

    # 5) Monta o registro
    mv = [[p, x, y] for p, (x, y) in sorted(alvos.items()) if p not in eliminados]
    el = [[p, motivo] for p, motivo in sorted(eliminados.items())]

    # 6) Fim da partida: quem sobrou vivo depois deste ciclo
    vivos = [p for p in sorted(alvos) if p not in eliminados]
    fim = None
    if not vivos:
        fim = {"result": "DRAW"}
    elif len(vivos) == 1:
        fim = {"result": "WIN", "winner": vivos[0]}

    # Inclui info de trail fade no registro para o cliente
    trail_fade_info = {}
    fade_len = max(1, int(estado.get("max_trail_length", 50) * estado.get("trail_fade_percent", 0.15)))
    for p, trail in trails_novos.items():
        if len(trail) > fade_len:
            trail_fade_info[p] = trail[-fade_len:]  # células em fade (cauda)

    registro = {"n": n, "mv": mv, "el": el, "end": fim}
    if trail_fade_info:
        registro["trail_fade"] = trail_fade_info
    return registro


def aplicar_registro(estado, registro):
    """Devolve um estado NOVO com o registro aplicado. Não altera o original.
    
    Atualiza:
    - heads, dirs, alive, cells (como antes)
    - trails: FIFO com expiração da cauda (max_trail_length)
    """
    heads = dict(estado["heads"])
    dirs = dict(estado["dirs"])
    alive = dict(estado["alive"])
    cells = dict(estado["cells"])
    trails = dict(estado.get("trails", {}))
    obstacles = estado.get("obstacles", set())
    max_trail_length = estado.get("max_trail_length", 50)

    # Quem se moveu: atualiza posição, rastro e direção
    for p, x, y in registro["mv"]:
        antigo_x, antigo_y = heads[p]
        # A direção é deduzida de quanto a moto andou (ex.: +1 em x = "R")
        for nome, delta in DELTA.items():
            if delta == (x - antigo_x, y - antigo_y):
                dirs[p] = nome
        heads[p] = (x, y)
        cells[(x, y)] = p

    # Atualiza rastros FIFO
    trails_novos = {}
    for p in heads:
        if p in registro.get("trail_fade", {}):
            # Jogador tem fade info - reconstruir trail completo não é necessário
            # apenas mantemos o trail existente (o host já fez a poda)
            trail_atual = trails.get(p, [])
            # Adiciona nova cabeça
            trail_atual.append((x, y))
            if len(trail_atual) > max_trail_length:
                trail_atual = trail_atual[-max_trail_length:]
            trails_novos[p] = trail_atual
        elif p in trails:
            # Sem movimento novo, mantém trail existente
            trails_novos[p] = trails[p]
    
    # Quem foi eliminado: marca como morto (o rastro permanece no estado.trails)
    for p, motivo in registro["el"]:
        alive[p] = False
        if p in trails:
            trails_novos[p] = trails[p]  # rastro congelado permanece

    # Mescla trails antigos para quem não está em trails_novos
    for p, trail in trails.items():
        if p not in trails_novos:
            trails_novos[p] = trail

    return {"width": estado["width"], "height": estado["height"],
            "heads": heads, "dirs": dirs, "alive": alive, "cells": cells,
            "obstacles": obstacles, "trails": trails_novos,
            "max_trail_length": estado.get("max_trail_length", 50),
            "trail_fade_percent": estado.get("trail_fade_percent", 0.15)}