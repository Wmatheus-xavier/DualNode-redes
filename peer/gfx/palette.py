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

# Cores neon RGB (0..1) por pid — paleta Cyberpunk × Gachiakuta (agressiva e distinta)
PLAYER_COLORS = {
    0: (0.0, 0.88, 1.0),    # ciano elétrico
    1: (1.0, 0.56, 0.04),   # âmbar / laranja radioativo
    2: (0.24, 1.0, 0.08),   # verde ácido
    3: (1.0, 0.14, 0.78),   # magenta punk
}

# Cores de ambiente industrial sujo (concreto escuro, fuligem, carvão e ferrugem/ocre queimado)
BG_COLOR = (0.055, 0.048, 0.045)
FLOOR_COLOR = (0.024, 0.022, 0.020)
GRID_COLOR = (0.18, 0.12, 0.08)
WALL_COLOR = (1.00, 0.42, 0.06)

# Índices de bitmask de câmera (sem importar Panda3D)
MAIN_CAM_BIT = 0
REFL_CAM_BIT = 1

# Opções válidas de qualidade, modo de câmera e interface
QUALITY_LEVELS = ("low", "medium", "high")
CAMERA_MODES = ("OVERVIEW", "CHASE", "CINEMATIC", "SPECTATE")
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
