"""Testes puros da Timeline, estados e convenções geométricas (sem GPU/Panda3D)."""

import unittest

from peer.gfx.palette import CELL_SIZE, DIR_HEADING, PLAYER_COLORS
from peer.gfx.scene import grid_to_world
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_END,
    EVENT_MOVE,
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    PHASE_WAITING,
)
from peer.gfx.timeline import Timeline

PLAYERS_3 = [
    {"pid": 0, "x": 5, "y": 5, "dir": "R"},
    {"pid": 1, "x": 34, "y": 14, "dir": "L"},
    {"pid": 2, "x": 20, "y": 1, "dir": "D"},
]


class TestConvencoes(unittest.TestCase):
    def test_grid_to_world_centro_e_cantos(self):
        # Arena 40x20: centro da grade fica entre 19 e 20 em X, e entre 9 e 10 em Y
        wx0, wy0 = grid_to_world(0, 0, 40, 20)
        wx1, wy1 = grid_to_world(39, 19, 40, 20)
        self.assertAlmostEqual(wx0, -19.5 * CELL_SIZE)
        self.assertAlmostEqual(wy0, 9.5 * CELL_SIZE)
        self.assertAlmostEqual(wx1, 19.5 * CELL_SIZE)
        self.assertAlmostEqual(wy1, -9.5 * CELL_SIZE)
        # Avancar para baixo (+y em grade) reduz Y no Panda3D
        _, y_cima = grid_to_world(10, 2, 40, 20)
        _, y_baixo = grid_to_world(10, 3, 40, 20)
        self.assertLess(y_baixo, y_cima)

    def test_headings_e_cores(self):
        self.assertEqual(DIR_HEADING, {"U": 0, "L": 90, "D": 180, "R": 270})
        self.assertEqual(set(PLAYER_COLORS.keys()), {0, 1, 2, 3})


class TestTimelineBasico(unittest.TestCase):
    def test_reset_inicial_e_evento_unico(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=10.0)
        tl.set_meta(my_pid=0, names={0: "Alice", 1: "Bob", 2: "Carol"}, status="Aguardando...")

        f1 = tl.sample(10.05)
        self.assertEqual(f1.width, 40)
        self.assertEqual(f1.height, 20)
        self.assertEqual(f1.tick, 0)
        self.assertEqual(f1.alpha, 0.0)
        self.assertEqual(f1.phase, PHASE_WAITING)
        self.assertEqual(f1.countdown_s, 0.0)
        self.assertEqual(f1.bikes[0].cell, (5, 5))
        self.assertEqual(f1.bikes[0].prev_cell, (5, 5))
        self.assertEqual(f1.cells[(5, 5)], 0)
        self.assertEqual([e.kind for e in f1.events], [EVENT_RESET])

        # Evento RESET e consumido no primeiro sample
        f2 = tl.sample(10.10)
        self.assertEqual(f2.events, [])

    def test_interpolacao_um_ciclo_atrasado_sem_previsao(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=0.0)
        tl.sample(0.0)

        rec1 = {"n": 1, "mv": [[0, 6, 5], [1, 33, 14], [2, 20, 2]], "el": [], "end": None}
        tl.push_record(rec1, now=1.0)

        f0 = tl.sample(1.00)
        self.assertEqual(f0.tick, 1)
        self.assertAlmostEqual(f0.alpha, 0.0)
        self.assertEqual(f0.phase, PHASE_PLAYING)
        self.assertEqual(f0.bikes[0].prev_cell, (5, 5))
        self.assertEqual(f0.bikes[0].cell, (6, 5))
        self.assertEqual(sum(1 for e in f0.events if e.kind == EVENT_MOVE), 3)

        f_mid = tl.sample(1.05)
        self.assertEqual(f_mid.tick, 1)
        self.assertAlmostEqual(f_mid.alpha, 0.5)
        self.assertEqual(f_mid.events, [])
        # Celula (6,5) so entra em cells quando a transicao conclui
        self.assertNotIn((6, 5), f_mid.cells)

        # Se o ciclo 2 atrasar, alpha trava em 1.0 sem extrapolar
        f_late = tl.sample(1.25)
        self.assertEqual(f_late.tick, 1)
        self.assertAlmostEqual(f_late.alpha, 1.0)
        self.assertEqual(f_late.cells[(6, 5)], 0)

        # Registro 2 comeca de (6,5) para (7,5)
        rec2 = {"n": 2, "mv": [[0, 7, 5]], "el": [], "end": None}
        tl.push_record(rec2, now=1.25)
        f2 = tl.sample(1.30)
        self.assertEqual(f2.tick, 2)
        self.assertAlmostEqual(f2.alpha, 0.5)
        self.assertEqual(f2.bikes[0].prev_cell, (6, 5))
        self.assertEqual(f2.bikes[0].cell, (7, 5))

    def test_duplicatas_ignoradas_e_direcao_deduzida(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=0.0)
        tl.push_record({"n": 1, "mv": [[0, 5, 4]], "el": [], "end": None}, now=0.1)
        # Duplicata com mesmo n deve ser ignorada
        tl.push_record({"n": 1, "mv": [[0, 9, 9]], "el": [], "end": None}, now=0.11)
        f = tl.sample(0.15)
        self.assertEqual(f.bikes[0].cell, (5, 4))
        self.assertEqual(f.bikes[0].dir, "U")

    def test_rajada_com_mais_de_dois_ciclos_acelera_catchup(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=0.0)
        tl.sample(0.0)

        # Empurra 6 registros de uma vez (600 ms nominais)
        for n in range(1, 7):
            tl.push_record({"n": n, "mv": [[0, 5 + n, 5]], "el": [], "end": None}, now=1.0)

        # Em apenas 250 ms ja deve ter consumido mais que os 2.5 ciclos nominais
        f = tl.sample(1.25)
        self.assertGreaterEqual(f.tick, 5)
        # Depois de mais 300 ms, toda a rajada foi drenada
        f_end = tl.sample(1.55)
        self.assertEqual(f_end.tick, 6)
        self.assertAlmostEqual(f_end.alpha, 1.0)
        self.assertEqual(tl.queue_size, 0)

    def test_eliminacao_e_fim_espera_fim_da_interpolacao(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=0.0)
        tl.sample(0.0)

        rec_fim = {
            "n": 1,
            "mv": [[0, 6, 5]],
            "el": [[1, "WALL"], [2, "TRAIL"]],
            "end": {"result": "WIN", "winner": 0},
        }
        tl.push_record(rec_fim, now=1.0)
        # Simula chegada imediata de META com result antes da interpolacao concluir
        tl.set_meta(result={"result": "WIN", "winner": 0}, confirming=True)

        f_ini = tl.sample(1.0)
        self.assertFalse(f_ini.bikes[1].alive)
        self.assertEqual(f_ini.bikes[1].reason, "WALL")
        self.assertEqual(f_ini.bikes[1].cell, (34, 14))  # morre na celula onde estava
        self.assertEqual(f_ini.phase, PHASE_PLAYING)
        self.assertIsNone(f_ini.result)
        elims = [e for e in f_ini.events if e.kind == EVENT_ELIMINATED]
        self.assertEqual(len(elims), 2)

        f_fim = tl.sample(1.10)
        self.assertEqual(f_fim.phase, PHASE_ENDED)
        self.assertEqual(f_fim.result, {"result": "WIN", "winner": 0})
        self.assertTrue(f_fim.confirming)
        self.assertTrue(any(e.kind == EVENT_END for e in f_fim.events))

        # Evento END nao repete no proximo frame
        f_dep = tl.sample(1.15)
        self.assertEqual(f_dep.events, [])


class TestTimelineCountdownEMigracao(unittest.TestCase):
    def test_countdown_do_host_por_status(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, now=0.0)
        tl.set_meta(status="Aguardando jogadores...")
        self.assertEqual(tl.sample(0.1).phase, PHASE_WAITING)

        tl.set_meta(status="Começa em 3 s")
        f1 = tl.sample(0.2)
        self.assertEqual(f1.phase, PHASE_COUNTDOWN)
        self.assertAlmostEqual(f1.countdown_s, 3.0)

        f2 = tl.sample(0.7)
        self.assertEqual(f2.phase, PHASE_COUNTDOWN)
        self.assertAlmostEqual(f2.countdown_s, 2.5)

        tl.set_meta(status="Começa em 2 s")
        f3 = tl.sample(1.2)
        self.assertEqual(f3.phase, PHASE_COUNTDOWN)
        self.assertAlmostEqual(f3.countdown_s, 2.0)

        tl.set_meta(status="VAI!")
        f4 = tl.sample(3.2)
        self.assertEqual(f4.phase, PHASE_COUNTDOWN)
        self.assertEqual(f4.countdown_s, 0.0)

        tl.push_record({"n": 1, "mv": [[0, 6, 5]], "el": [], "end": None}, now=3.3)
        self.assertEqual(tl.sample(3.35).phase, PHASE_PLAYING)

    def test_countdown_do_client_por_welcome(self):
        tl = Timeline()
        tl.reset(40, 20, PLAYERS_3, 100, countdown_ms=3000, t_welcome=10.0, now=10.0)
        tl.set_meta(status="Conectado! Aguardando o inicio da partida...")

        f1 = tl.sample(10.5)
        self.assertEqual(f1.phase, PHASE_COUNTDOWN)
        self.assertAlmostEqual(f1.countdown_s, 2.5)

        # Se passar dos 3s sem records (outro peer lento), volta para WAITING
        f2 = tl.sample(13.5)
        self.assertEqual(f2.phase, PHASE_WAITING)
        self.assertEqual(f2.countdown_s, 0.0)

    def test_reset_com_tick_migrado_entra_em_playing(self):
        tl = Timeline()
        cells = {(5, 5): 0, (6, 5): 0, (34, 14): 1}
        tl.reset(
            40,
            20,
            {0: (6, 5, "R"), 1: (34, 14, "L")},
            100,
            tick=15,
            cells=cells,
            alive={0: True, 1: False},
            reasons={1: "DISC"},
            now=5.0,
        )
        f = tl.sample(5.0)
        self.assertEqual(f.tick, 15)
        self.assertEqual(f.phase, PHASE_PLAYING)
        self.assertAlmostEqual(f.alpha, 1.0)
        self.assertEqual(f.cells, cells)
        self.assertFalse(f.bikes[1].alive)
        self.assertEqual(f.bikes[1].reason, "DISC")

    def test_bridge_e_timeline_preservam_portais_e_boosts(self):
        from peer.gfx.bridge import make_record

        rec = {
            "n": 1,
            "mv": [[0, 20, 10]],
            "el": [],
            "end": None,
            "portals_used": [[0, 5, 5, 20, 10]],
            "boosts_activated": [0],
        }
        msg = make_record(rec)
        tl = Timeline()
        tl.reset(40, 20, {0: (4, 5, "R")}, 100, now=1.0)
        tl.push_record(msg["rec"], now=1.0)
        self.assertEqual(tl._active_portals_used, [(0, 5.0, 5.0, 20.0, 10.0)])
        self.assertEqual(tl._active_boosts_activated, [0])

    def test_direcao_atualiza_em_curva_com_boost_2x(self):
        from peer.ui import GameView

        tl = Timeline()
        tl.reset(40, 20, {0: (10, 10, "R")}, 100, now=1.0)
        tl.push_record({"n": 1, "mv": [[0, 10, 12]], "el": [], "end": None}, now=1.0)
        f = tl.sample(1.0)
        self.assertEqual(f.bikes[0].dir, "D")

        gv = GameView(my_pid=0, names={0: "Alice"})
        gv.heads = {0: (10, 10)}
        gv.dirs = {0: "R"}
        gv.apply_record({"n": 1, "mv": [[0, 10, 12]], "el": [], "end": None})
        self.assertEqual(gv.dirs[0], "D")


if __name__ == "__main__":
    unittest.main()
