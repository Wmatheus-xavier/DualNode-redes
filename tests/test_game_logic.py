"""Testes unitários de common/game_logic.py (regras determinísticas, B01-02, B01-06, T15-08)."""

import copy
import unittest

from common.game_logic import aplicar_registro, novo_estado, posicoes_iniciais, step, welcome_state


def _criar_estado(motos, width=10, height=10):
    e = novo_estado(width, height, [])
    for pid, x, y, d in motos:
        e["heads"][pid] = (x, y)
        e["dirs"][pid] = d
        e["alive"][pid] = True
        e["cells"][(x, y)] = pid
        e["trails"][pid] = [(x, y)]
        e["boost_timers"][pid] = 0
        e["portal_cooldowns"][pid] = 0
    return e


class TestGameLogicRegrasBasicas(unittest.TestCase):
    def test_parede_e_eliminada_nao_avanca(self):
        e = _criar_estado([(0, 9, 5, "R"), (1, 2, 2, "R"), (2, 2, 8, "R")])
        r = step(e, {}, set(), 1)
        self.assertEqual(r["el"], [[0, "WALL"]])
        self.assertEqual(r["mv"], [[1, 3, 2], [2, 3, 8]])
        self.assertIsNone(r["end"])

    def test_rastro_e_troca_frente_a_frente(self):
        e = _criar_estado([(0, 4, 5, "R"), (1, 5, 5, "L"), (2, 8, 1, "D"), (3, 1, 8, "U")])
        r = step(e, {}, set(), 1)
        self.assertEqual(r["el"], [[0, "TRAIL"], [1, "TRAIL"]])
        self.assertIsNone(r["end"])

    def test_colisao_frontal_head_vitoria_e_empate(self):
        e = _criar_estado([(0, 2, 5, "R"), (1, 4, 5, "L"), (2, 8, 1, "D")])
        r = step(e, {}, set(), 1)
        self.assertEqual(r["el"], [[0, "HEAD"], [1, "HEAD"]])
        self.assertEqual(r["end"], {"result": "WIN", "winner": 2})

        e2 = _criar_estado([(0, 2, 5, "R"), (1, 4, 5, "L")])
        r2 = step(e2, {}, set(), 1)
        self.assertEqual(r2["el"], [[0, "HEAD"], [1, "HEAD"]])
        self.assertEqual(r2["mv"], [])
        self.assertEqual(r2["end"], {"result": "DRAW"})

    def test_inversao_ignorada_e_desconectado(self):
        e = _criar_estado([(0, 5, 5, "R"), (1, 1, 1, "D"), (2, 2, 8, "R")])
        r = step(e, {0: "L"}, {2}, 1)
        self.assertEqual(r["el"], [[2, "DISC"]])
        self.assertEqual(r["mv"], [[0, 6, 5], [1, 1, 2]])

    def test_step_e_pura(self):
        e = _criar_estado([(0, 2, 5, "R"), (1, 4, 5, "L"), (2, 8, 1, "D")])
        antes = copy.deepcopy(e)
        step(e, {0: "U"}, {2}, 1)
        self.assertEqual(e, antes)

    def test_b01_02_celula_intermediaria_do_boost_validada_antes_da_final(self):
        # Moto 0 em (8, 5) indo para "R" com boost ativo:
        # intermediária (9, 5) tem rastro (TRAIL); final (10, 5) está fora da arena (WALL).
        # Como passa por (9, 5) antes, o motivo deve ser TRAIL (não WALL).
        e = _criar_estado([(0, 8, 5, "R"), (1, 1, 1, "D")], width=10, height=10)
        e["boost_timers"][0] = 5
        e["cells"][(9, 5)] = 1
        r = step(e, {}, set(), 1)
        self.assertEqual(r["el"], [[0, "TRAIL"]])
        self.assertEqual(r["end"], {"result": "WIN", "winner": 1})

    def test_b01_06_boost_dura_30_ciclos_exatos_e_portal_cooldown_20_ciclos_exatos(self):
        # Arena larga para evitar colisões durante 35 ciclos
        e = _criar_estado([(0, 1, 5, "R"), (1, 1, 15, "R")], width=100, height=30)
        e["boost_pads"].add((2, 5))
        # Ciclo 1: entra em (2, 5) e ativa boost (boost_timers[0] = 30)
        r1 = step(e, {}, set(), 1)
        self.assertIn(0, r1.get("boosts_activated", []))
        e = aplicar_registro(e, r1)
        self.assertEqual(e["boost_timers"][0], 30)

        # Ciclos 2..31: exatamente 30 ciclos com passo de 2 células
        passos_boost = 0
        for n in range(2, 33):
            x_antes = e["heads"][0][0]
            r = step(e, {}, set(), n)
            e = aplicar_registro(e, r)
            dx = e["heads"][0][0] - x_antes
            if n <= 31:
                self.assertEqual(dx, 2, f"ciclo {n} deveria mover 2 células com boost")
                passos_boost += 1
            else:
                self.assertEqual(dx, 1, f"ciclo {n} deveria voltar para 1 célula após 30 ciclos")
        self.assertEqual(passos_boost, 30)

        # Portal cooldown: portal usado no ciclo 1 -> bloqueado por 20 ciclos (2..21), liberado no ciclo 22
        ep = _criar_estado([(0, 4, 5, "R"), (1, 1, 25, "R")], width=100, height=30)
        ep["portals"] = {(5, 5): (10, 10), (10, 10): (5, 5)}
        rp1 = step(ep, {}, set(), 1)
        self.assertEqual(len(rp1.get("portals_used", [])), 1)
        ep = aplicar_registro(ep, rp1)
        self.assertEqual(ep["portal_cooldowns"][0], 20)

        # Posiciona um par de portais logo à frente nos ciclos 2..21 (20 ciclos bloqueados)
        for n in range(2, 22):
            nx = ep["heads"][0][0] + 1
            ny = ep["heads"][0][1]
            ep["portals"] = {(nx, ny): (nx, 20), (nx, 20): (nx, ny)}
            rn = step(ep, {}, set(), n)
            self.assertNotIn("portals_used", rn, f"portal deveria estar em cooldown no ciclo {n}")
            ep = aplicar_registro(ep, rn)
        self.assertEqual(ep["portal_cooldowns"][0], 0)

        # No ciclo 22 (após 20 ciclos de cooldown), portal volta a funcionar
        nx = ep["heads"][0][0] + 1
        ny = ep["heads"][0][1]
        ep["portals"] = {(nx, ny): (nx, 20), (nx, 20): (nx, ny)}
        r22 = step(ep, {}, set(), 22)
        self.assertEqual(len(r22.get("portals_used", [])), 1)

    def test_spawns_e_welcome_state(self):
        e = novo_estado(200, 140, [0, 1, 2, 3])
        ws = welcome_state(e, 100)
        self.assertEqual(len(ws["players"]), 4)
        self.assertEqual(posicoes_iniciais(200, 140)[0], (45, 70, "R"))


if __name__ == "__main__":
    unittest.main()
