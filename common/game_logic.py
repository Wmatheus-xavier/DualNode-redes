"""Regras do jogo DualNode (ciclo determinístico).

Este módulo não usa rede, tela nem relógio: só recebe dados e devolve dados.
O estado do jogo é um dicionário com estas chaves (as mesmas que o host usa):
    width, height : tamanho da arena
    heads         : {pid: (x, y)}  posição atual da moto
    dirs          : {pid: "U"/"D"/"L"/"R"}  direção atual
    alive         : {pid: True/False}  se a moto ainda está viva
    cells         : {(x, y): pid}  células ocupadas por rastro
    obstacles     : set[(x, y)]  células bloqueadas (obstáculos sólidos)
    boost_pads    : set[(x, y)]  células de boost (Overdrive Pads)
    portals       : dict[(x, y)] -> (x, y)  portais pareados (entrada -> saída)
    boost_timers  : {pid: int}  ticks restantes de boost ativo
    portal_cooldowns : {pid: int}  ticks de cooldown de portal
"""

# Direção contrária de cada uma (usada para ignorar a inversão)
OPOSTO = {"U": "D", "D": "U", "L": "R", "R": "L"}

# Quanto cada direção mexe em (x, y). O y cresce para baixo, por isso "U" é -1.
DELTA = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}

# Posição e direção inicial de cada jogador: pid -> (x, y, direção)
# Para arena 200x140 (Mapa 2.0)
START_200x140 = {
    0: (15, 20, "R"),      # Oeste, setor industrial
    1: (184, 119, "L"),    # Leste, setor tecnológico
    2: (100, 5, "D"),      # Norte, avenida principal
    3: (100, 134, "U"),    # Sul, avenida principal
}

# Fallback para arena original 40x20 (compatibilidade)
START = {0: (5, 5, "R"), 1: (34, 14, "L"), 2: (20, 1, "D"), 3: (20, 18, "U")}


def posicoes_iniciais(width, height):
    """Devolve {pid: (x, y, dir)} dentro de [0, width) x [0, height).

    Para arena 200x140 (Mapa 2.0): usa posições fixas do START_200x140.
    Para arenas >= 35x19 (original): preserva exatamente as coordenadas padrão START.
    Para arenas menores (mínimo 5x5): escala proporcionalmente com margem
    segura para que nenhum jogador nasça fora do tabuleiro ou sobreposto.
    """
    # Mapa 2.0 - 200x140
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
    """Gera o conjunto de obstáculos sólidos do Mapa 2.0 (determinístico).

    Retorna set de (x, y) que são células bloqueadas.
    Inclui: pilares do núcleo, pilares dos corredores, bases das pontes.
    """
    if width != 200 or height != 140:
        return set()

    obstaculos = set()

    # --- NÚCLEO CENTRAL: 4 pilares monumentais (raio 2) nos cantos internos ---
    # Área do núcleo: [80:120, 50:90], cantos internos com margem 5
    pilares_nucleo = [
        (85, 55), (114, 55),  # topo esquerdo/direito
        (85, 84), (114, 84),  # base esquerdo/direito
    ]
    for cx, cy in pilares_nucleo:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if dx*dx + dy*dy <= 4:  # raio 2 (círculo)
                    obstaculos.add((cx + dx, cy + dy))

    # --- CORREDORES DE PILARES: Grade 6x10 cada lado (espaçamento 8) ---
    # Oeste: x em [24, 32, 40, 48, 56, 64], y em [24, 32, 40, 48, 56, 64, 72, 80, 88, 96]
    # Leste: espelhado em x = 200 - 1 - x_oeste
    cols_oeste = [24, 32, 40, 48, 56, 64]
    rows = [24, 32, 40, 48, 56, 64, 72, 80, 88, 96]
    for cx in cols_oeste:
        for cy in rows:
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    if dx*dx + dy*dy <= 1:  # raio 1 (cruz + centro)
                        obstaculos.add((cx + dx, cy + dy))
    # Leste espelhado
    for cx in cols_oeste:
        for cy in rows:
            mx = 199 - cx
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    if dx*dx + dy*dy <= 1:
                        obstaculos.add((mx + dx, cy + dy))

    # --- PONTES/GARGALOS: 4 bases de pilares (raio 3) ---
    # Ponte NS Norte: [95:105, 30:50] -> bases em (100, 35) e (100, 45)
    # Ponte NS Sul: [95:105, 90:110] -> bases em (100, 95) e (100, 105)
    # Ponte EO Oeste: [30:50, 65:75] -> bases em (40, 70) e (50, 70)
    # Ponte EO Leste: [150:170, 65:75] -> bases em (160, 70) e (150, 70)
    bases_pontes = [
        (100, 35), (100, 45),  # Ponte NS Norte
        (100, 95), (100, 105), # Ponte NS Sul
        (40, 70), (50, 70),    # Ponte EO Oeste
        (160, 70), (150, 70),  # Ponte EO Leste
    ]
    for cx, cy in bases_pontes:
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                if dx*dx + dy*dy <= 9:  # raio 3
                    obstaculos.add((cx + dx, cy + dy))

    # Filtrar apenas os que estão dentro da arena
    return {(x, y) for (x, y) in obstaculos if 0 <= x < width and 0 <= y < height}


def gerar_boost_pads_mapa2(width, height):
    """Gera o conjunto de boost pads (Overdrive Pads) do Mapa 2.0.

    Cada pad ocupa uma área 3x3 centrada na coordenada dada.
    Retorna set de (x, y) das células centrais dos pads.
    """
    if width != 200 or height != 140:
        return set()

    # Centros dos 12 boost pads
    pads = [
        # Núcleo Central - cruzamento
        (100, 65), (100, 75),
        # Avenidas N/S
        (100, 7), (100, 132),
        # Avenidas E/W
        (7, 70), (192, 70),
        # Pontes NS
        (100, 40), (100, 100),
        # Pontes EO
        (45, 70), (155, 70),
        # Corredores de Pilares (pontos estratégicos)
        (40, 60), (159, 60),
    ]
    return {(x, y) for (x, y) in pads if 0 <= x < width and 0 <= y < height}


def gerar_portais_mapa2(width, height):
    """Gera o dicionário de portais pareados do Mapa 2.0.

    Retorna dict {(entrada_x, entrada_y): (saida_x, saida_y), ...}
    Inclui ambas as direções (A->B e B->A).
    """
    if width != 200 or height != 140:
        return {}

    # Pares de portais (cada tupla: (x1, y1, x2, y2))
    pares = [
        # Par A: Centro ↔ Norte
        (100, 70, 100, 10),
        # Par B: Oeste ↔ Leste (atravessa pilares)
        (10, 70, 190, 70),
        # Par C: Ponte NS Norte ↔ Ponte NS Sul
        (100, 35, 100, 105),
        # Par D: Ponte EO Oeste ↔ Ponte EO Leste
        (40, 70, 160, 70),
    ]

    portais = {}
    for x1, y1, x2, y2 in pares:
        if 0 <= x1 < width and 0 <= y1 < height and 0 <= x2 < width and 0 <= y2 < height:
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

    # Mapa 2.0: adiciona obstáculos, boost pads, portais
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
    
    NOTA: Para Mapa 2.0 (200x140), os obstáculos, boost pads e portais são
    determinísticos e gerados localmente pelo cliente a partir das dimensões.
    Não são incluídos no WELCOME para evitar exceder o limite de 1200 bytes do UDP.
    """
    base = {"width": estado["width"], "height": estado["height"], "tick_ms": tick_ms,
            "players": [{"pid": p, "x": estado["heads"][p][0],
                         "y": estado["heads"][p][1], "dir": estado["dirs"][p]}
                        for p in sorted(estado["heads"])]}
    # Para arenas não-Mapa 2.0, inclui os dados se existirem (compatibilidade)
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

    Novidades Mapa 2.0:
    - Obstáculos sólidos bloqueiam movimento (eliminação WALL)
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
        # Obstáculo sólido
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
    # Se houver portals_used, a entrada do portal NÃO vira rastro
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