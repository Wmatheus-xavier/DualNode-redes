"""Constantes visuais e convenções compartilhadas da interface 3D do DualNode.

Este módulo é puro (não importa Panda3D) e pode ser importado livremente por
qualquer camada lógica, visual ou de testes.
"""

# Tamanho de cada célula da grade no espaço 3D (unidades do Panda3D)
CELL_SIZE = 1.0

# Distância atrás do centro da moto onde nasce o rastro (em células, alinhado à traseira da TRON MOTO SDC)
TAIL_OFFSET = 0.74

# Orientação (heading H no Panda3D, em graus anti-horário visto de cima)
DIR_HEADING = {
    "U": 0,
    "L": 90,
    "D": 180,
    "R": 270,
}

# Deslocamentos na grade (x cresce para a direita, y cresce para baixo)
DIR_DELTA = {
    "U": (0, -1),
    "D": (0, 1),
    "L": (-1, 0),
    "R": (1, 0),
}
DELTA_TO_DIR = {delta: nome for nome, delta in DIR_DELTA.items()}
OPPOSITE_DIR = {"U": "D", "D": "U", "L": "R", "R": "L"}

# Cores neon RGB (0..1) por pid, alinhadas à identidade do terminal
PLAYER_COLORS = {
    0: (0.0, 0.9, 1.0),    # ciano
    1: (1.0, 0.7, 0.0),    # amarelo/laranja
    2: (0.22, 1.0, 0.08),  # verde
    3: (1.0, 0.17, 0.84),  # magenta
}

# Cores de ambiente cinematográfico V2 (arena industrial fechada com neblina azul-petróleo e piso espelhado escuro)
BG_COLOR = (0.072, 0.148, 0.198)
FLOOR_COLOR = (0.016, 0.025, 0.036)
GRID_COLOR = (0.08, 0.16, 0.22)
WALL_COLOR = (0.00, 0.84, 1.00)

# Índices de bitmask de câmera (sem importar Panda3D)
MAIN_CAM_BIT = 0
REFL_CAM_BIT = 1

# Opções válidas de qualidade, modo de câmera e interface
QUALITY_LEVELS = ("low", "medium", "high")
CAMERA_MODES = ("OVERVIEW", "CHASE", "FIRST_PERSON", "CINEMATIC", "SPECTATE")
UI_MODES = ("3d", "terminal")

# Defaults temporais
DEFAULT_TICK_MS = 100
DEFAULT_COUNTDOWN_MS = 3000

# Textos amigáveis para motivos de eliminação
REASON_LABELS = {
    "WALL": "bateu na parede",
    "TRAIL": "bateu em um rastro",
    "HEAD": "colisao frontal",
    "DISC": "desconectou",
    "BULLET": "atingido por bala",
}

# Cores dos totens de super poderes (Balas, Super Velocidade, Sem Colisão)
POWERUP_COLORS = {
    "BULLET": (1.0, 0.24, 0.14),
    "SPEED": (1.0, 0.88, 0.12),
    "GHOST": (0.74, 0.46, 1.0),
}


def player_color(pid: int) -> tuple[float, float, float]:
    """Devolve a cor neon RGB (0..1) associada ao jogador `pid`."""
    if pid in PLAYER_COLORS:
        return PLAYER_COLORS[pid]
    return PLAYER_COLORS[pid % len(PLAYER_COLORS)]


def player_rgba(pid: int, alpha: float = 1.0) -> tuple[float, float, float, float]:
    """Devolve a cor neon RGBA (0..1) associada ao jogador `pid`."""
    r, g, b = player_color(pid)
    return (r, g, b, alpha)
