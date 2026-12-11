#!/usr/bin/env python3
from common.anticheat import RuntimeAntiCheat
from common import game_logic

CFG = {"width": 140, "height": 100, "tick_ms": 100, "game": {"max_trail_length": 50, "trail_fade_percent": 0.15}}

# Create state with player at y=0 (at the top wall)
estado = game_logic.novo_estado(140, 100, [2])
estado["heads"][2] = (70, 0)
estado["dirs"][2] = "U"
estado["cells"][(70, 0)] = 2
estado["trails"][2] = [(70, 8), (70, 7), (70, 6), (70, 5), (70, 4), (70, 3), (70, 2), (70, 1), (70, 0)]

CFG = {"width": 140, "height": 100, "tick_ms": 100, "game": {"max_trail_length": 50, "trail_fade_percent": 0.15}}

# Create auditor and validate welcome state
auditor = RuntimeAntiCheat(CFG, [2])
welcome_state = {
    'width': 140, 'height': 100,
    'heads': {2: (70, 0)},
    'dirs': {2: 'U'},
    'alive': {2: True},
    'cells': {(70, 0): 2},
    'trails': {2: [(70, 8), (70, 7), (70, 6), (70, 5), (70, 4), (70, 3), (70, 2), (70, 1), (70, 0)]},
    'width': 140, 'height': 100
}

auditor = RuntimeAntiCheat(CFG, [2])
res = auditor.verify_welcome(game_logic.welcome_state({
    'width': 140, 'height': 100,
    'heads': {2: (70, 0)},
    'dirs': {2: 'U'},
    'alive': {2: True},
    'cells': {(70, 0): 2},
    'trails': {2: [(70, 8), (70, 7), (70, 6), (70, 5), (70, 4), (70, 3), (70, 2), (70, 1), (70, 0)]},
    'width': 140, 'height': 100
}, 100))
print('Welcome:', res)

# Manually set auditor's last_tick to 50 to simulate 50 cycles passed
auditor.last_tick = 50

# Test cheat: try to move from y=0 to y=-1
cheat = {
    'n': 51,
    'mv': [[2, 70, -1]],
    'el': [],
    'end': None
}

res = auditor.verify_record(cheat)
print(f'Cheat result: {res}')
