"""Testes abrangentes para super poderes na arena: Balas, Super Velocidade e Sem Colisao."""

import copy
import multiprocessing
import socket
import unittest

from common import game_logic as gl
from common import protocol as proto
from common.anticheat import RuntimeAntiCheat
from common.config import DEFAULTS
from peer.client import Client, validar_registro
from peer.election import clonar_estado, estado_do_welcome
from peer.gfx import panda3d_disponivel
from peer.gfx.bridge import make_record
from peer.gfx.fx import FxSimulation
from peer.gfx.hud import (
    build_minimap_base_rgba,
    controls_hint_text,
    format_reason_text,
    format_short_reason,
    render_minimap_rgba,
)
from peer.gfx.motion import MotionModel
from peer.gfx.state import PHASE_ENDED, PHASE_PLAYING
from peer.gfx.timeline import Timeline
from peer.host import Host
from peer.ui import GameView, TerminalUI


def _porta_livre():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestPowerupsArenaGeneration(unittest.TestCase):
    def test_arena_pequena_40x20_e_mapa2_200x140(self):
        self.assertEqual(gl.gerar_powerups_arena(10, 10), {})
        p40 = gl.gerar_powerups_arena(40, 20)
        self.assertEqual(len(p40), 6)
        self.assertEqual(gl.powerup_pickup_radius(40, 20), 0)

        p200 = gl.gerar_powerups_arena(200, 140)
        self.assertGreaterEqual(len(p200), 6)
        self.assertEqual(gl.powerup_pickup_radius(200, 140), 1)
        obs = gl.gerar_obstaculos_mapa2(200, 140)
        boosts = gl.gerar_boost_pads_mapa2(200, 140)
        portals = gl.gerar_portais_mapa2(200, 140)
        for pos in p200:
            self.assertNotIn(pos, obs)
            self.assertNotIn(pos, boosts)
            self.assertNotIn(pos, portals)

    def test_welcome_state_compacto_udp(self):
        st = gl.novo_estado(200, 140, [0, 1, 2, 3])
        msg = proto.welcome("1", gl.welcome_state(st, 100), 3000)
        raw = proto.encode(msg)
        self.assertLessEqual(len(raw), proto.MAX_UDP_SIZE)


class TestSuperSpeedPowerup(unittest.TestCase):
    def test_super_velocidade_move_3x_grava_3_celulas_e_precedencia_boost(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["cells"] = {(5, 10): 0, (35, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(35, 10)]}
        st["heads"][1] = (35, 10)
        st["dirs"][1] = "L"
        st["boost_timers"][0] = 10
        st["speed_timers"][0] = 5

        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        st = gl.aplicar_registro(st, rec)
        self.assertEqual(st["heads"][0], (8, 10))
        for cx in (6, 7, 8):
            self.assertEqual(st["cells"].get((cx, 10)), 0)
        self.assertEqual(st["speed_timers"][0], 4)

    def test_super_velocidade_colide_em_rastro_intermediario(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (30, 15)
        st["dirs"][1] = "L"
        st["cells"] = {(5, 10): 0, (30, 15): 1, (7, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(7, 10), (30, 15)]}
        st["speed_timers"][0] = 4

        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        self.assertIn([0, "TRAIL"], rec["el"])


class TestGhostPowerup(unittest.TestCase):
    def test_ghost_atravessa_obstaculo_rastro_bala_e_nao_escreve_em_pilar(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["obstacles"] = {(6, 10)}
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (8, 10)
        st["dirs"][1] = "L"
        st["cells"] = {(5, 10): 0, (8, 10): 1, (7, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(7, 10), (8, 10)]}
        st["ghost_timers"][0] = 6

        # Ciclo 1: moto 0 passa por obstáculo (6, 10), moto 1 dispara bala contra moto 0
        rec1 = gl.step(st, {0: "R", 1: "L"}, set(), 1, disparos=[1])
        st = gl.aplicar_registro(st, rec1)
        self.assertTrue(st["alive"][0])
        self.assertEqual(st["heads"][0], (6, 10))
        self.assertNotIn((6, 10), st["cells"])

        # Ciclo 2: atravessa rastro (7, 10) e ignora bala rival / HEAD, preservando rastro de 1
        rec2 = gl.step(st, {0: "R", 1: "L"}, set(), 2)
        st = gl.aplicar_registro(st, rec2)
        self.assertTrue(st["alive"][0])
        self.assertEqual(st["heads"][0], (7, 10))
        self.assertEqual(st["cells"].get((7, 10)), 1)

    def test_ghost_faz_wrap_toroidal_e_registra_wraps_used(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["heads"][0] = (39, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (10, 5)
        st["dirs"][1] = "L"
        st["cells"] = {(39, 10): 0, (10, 5): 1}
        st["trails"] = {0: [(39, 10)], 1: [(10, 5)]}
        st["ghost_timers"][0] = 5

        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        st = gl.aplicar_registro(st, rec)
        self.assertTrue(st["alive"][0])
        self.assertEqual(st["heads"][0], (0, 10))
        self.assertEqual(rec["wraps_used"], [[0, 39, 10, 0, 10]])

    def test_ghost_grace_quando_acaba_dentro_de_obstaculo(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["obstacles"] = {(6, 10), (7, 10)}
        st["heads"][0] = (6, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (20, 15)
        st["dirs"][1] = "L"
        st["cells"] = {(20, 15): 1}
        st["trails"] = {0: [], 1: [(20, 15)]}
        st["ghost_timers"][0] = 0

        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        self.assertTrue(st["alive"][0])
        self.assertNotIn([0, "WALL"], rec["el"])


class TestBulletsAndRespawn(unittest.TestCase):
    def test_disparo_municao_cooldown_colisao_parede_e_eliminacao(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (14, 10)
        st["dirs"][1] = "R"
        st["cells"] = {(5, 10): 0, (14, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(14, 10)]}

        # Modo metralhadora (cooldown 0): dispara em ciclos consecutivos até acabar munição
        self.assertEqual(gl.BULLET_COOLDOWN_TICKS, 0)
        rec1 = gl.step(st, {0: "R", 1: "R"}, set(), 1, disparos=[0])
        st = gl.aplicar_registro(st, rec1)
        self.assertEqual(st["ammo"][0], gl.INITIAL_AMMO - 1)
        self.assertEqual(len(rec1["bullets_fired"]), 1)
        self.assertEqual(st["shoot_cooldowns"][0], 0)

        rec2 = gl.step(st, {0: "R", 1: "R"}, set(), 2, disparos=[0])
        st = gl.aplicar_registro(st, rec2)
        self.assertEqual(len(rec2["bullets_fired"]), 1)
        self.assertEqual(st["ammo"][0], gl.INITIAL_AMMO - 2)
        self.assertEqual(len(rec2["bullets"]), 2)

        # Sem munição não dispara mais
        st_sem = copy.deepcopy(st)
        st_sem["ammo"][0] = 0
        rec_empty = gl.step(st_sem, {0: "R", 1: "R"}, set(), 3, disparos=[0])
        self.assertNotIn("bullets_fired", rec_empty)

        # Avança ciclo 3 -> primeira bala atinge moto 1 em (17, 10)
        rec3 = gl.step(st, {0: "R", 1: "R"}, set(), 3)
        st = gl.aplicar_registro(st, rec3)
        self.assertIn([1, "BULLET"], rec3["el"])
        self.assertFalse(st["alive"][1])
        self.assertEqual(rec3["end"], {"result": "WIN", "winner": 0})
        self.assertTrue(any(h[3] == "BIKE" for h in rec3.get("bullet_hits", ())))

    def test_bala_para_em_obstaculo_e_duelo_mutuo(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["obstacles"] = {(10, 10)}
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (15, 10)
        st["dirs"][1] = "R"
        st["cells"] = {(5, 10): 0, (15, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(15, 10)]}

        rec = gl.step(st, {0: "R", 1: "R"}, set(), 1, disparos=[0])
        st = gl.aplicar_registro(st, rec)
        self.assertIn([0, 10, 10, "WALL"], rec["bullet_hits"])
        self.assertEqual(rec.get("bullets", []), [])

        # Duelo simultâneo frontal a curta distância: ambos disparando no mesmo tick -> DRAW
        st2 = gl.novo_estado(40, 20, [0, 1])
        st2["heads"][0] = (10, 10)
        st2["dirs"][0] = "R"
        st2["heads"][1] = (13, 10)
        st2["dirs"][1] = "L"
        st2["cells"] = {(10, 10): 0, (13, 10): 1}
        st2["trails"] = {0: [(10, 10)], 1: [(13, 10)]}
        rec_duel = gl.step(st2, {0: "R", 1: "L"}, set(), 1, disparos=[0, 1])
        st2 = gl.aplicar_registro(st2, rec_duel)
        self.assertEqual(sorted(rec_duel["el"]), [[0, "BULLET"], [1, "BULLET"]])
        self.assertEqual(rec_duel["end"], {"result": "DRAW"})

    def test_coleta_powerup_e_ciclo_de_respawn_60_ticks(self):
        st = gl.novo_estado(40, 20, [0, 1])
        pos_totem = (8, 10)
        st["powerups"] = {pos_totem: "BULLET"}
        st["ammo"][0] = gl.MAX_AMMO - 2
        st["heads"][0] = (7, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (30, 15)
        st["dirs"][1] = "L"
        st["cells"] = {(7, 10): 0, (30, 15): 1}
        st["trails"] = {0: [(7, 10)], 1: [(30, 15)]}

        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        st = gl.aplicar_registro(st, rec)
        self.assertEqual(rec["powerups_picked"], [[0, 8, 10, "BULLET"]])
        self.assertEqual(st["ammo"][0], gl.MAX_AMMO)  # cap em MAX_AMMO (40)
        self.assertNotIn(pos_totem, st["powerups"])
        self.assertEqual(st["powerup_respawns"][pos_totem], (gl.POWERUP_RESPAWN_TICKS, "SPEED"))

        # Avança 60 ciclos mantendo motos em trajetórias livres até respawnar como SPEED
        st["powerups"] = {}
        st["heads"][0] = (2, 1)
        st["dirs"][0] = "R"
        st["heads"][1] = (37, 18)
        st["dirs"][1] = "L"
        st["cells"] = {(2, 1): 0, (37, 18): 1}
        st["trails"] = {0: [(2, 1)], 1: [(37, 18)]}
        for idx in range(gl.POWERUP_RESPAWN_TICKS):
            d0 = "R" if idx < 34 else ("D" if idx == 34 else "L")
            d1 = "L" if idx < 34 else ("U" if idx == 34 else "R")
            r = gl.step(st, {0: d0, 1: d1}, set(), idx + 2)
            st = gl.aplicar_registro(st, r)
            if r["end"] is not None:
                self.fail(f"Partida encerrou cedo no tick {r['n']}: {r}")
        self.assertEqual(st["powerups"].get(pos_totem), "SPEED")


class TestAntiCheatAndElectionSuperpowers(unittest.TestCase):
    def _cfg(self, w=40, h=20):
        return {"width": w, "height": h, "tick_ms": 100}

    def test_anticheat_aceita_partida_legitima_e_rejeita_trapas(self):
        st = gl.novo_estado(40, 20, [0, 1])
        ws = gl.welcome_state(st, 100)
        ac = RuntimeAntiCheat(self._cfg(40, 20), [0, 1])
        self.assertTrue(ac.verify_welcome(ws).ok)

        rec1 = gl.step(st, {0: "R", 1: "L"}, set(), 1, disparos=[0])
        st = gl.aplicar_registro(st, rec1)
        res1 = ac.verify_record(rec1)
        self.assertTrue(res1.ok, res1.reason)

        # Rajada consecutiva (metralhadora) aceita pelo anti-cheat
        rec2 = gl.step(st, {0: "R", 1: "L"}, set(), 2, disparos=[0])
        st = gl.aplicar_registro(st, rec2)
        res2 = ac.verify_record(rec2)
        self.assertTrue(res2.ok, res2.reason)

        # Tentativa de forjar bala extra pelo host (sem corresponder à simulação) -> BALA_INVALIDA
        rec_fake_fire = {
            "n": rec2["n"] + 1,
            "mv": [[0, st["heads"][0][0] + 1, st["heads"][0][1]],
                   [1, st["heads"][1][0] - 1, st["heads"][1][1]]],
            "el": [],
            "end": None,
            "bullets_fired": [0],
            "bullets": list(rec2["bullets"]),
        }
        res_bad_fire = ac.verify_record(rec_fake_fire)
        self.assertFalse(res_bad_fire.ok)
        self.assertEqual(res_bad_fire.code, "BALA_INVALIDA")

        # Tentativa de forjar coleta de powerup -> POWERUP_INVALIDO
        rec_fake_pu = {
            "n": rec2["n"] + 1,
            "mv": [[0, st["heads"][0][0] + 1, st["heads"][0][1]],
                   [1, st["heads"][1][0] - 1, st["heads"][1][1]]],
            "el": [],
            "end": None,
            "powerups_picked": [[0, 1, 1, "GHOST"]],
        }
        res_bad_pu = ac.verify_record(rec_fake_pu)
        self.assertFalse(res_bad_pu.ok)
        self.assertEqual(res_bad_pu.code, "POWERUP_INVALIDO")

    def test_anticheat_rejeita_eliminacao_falsa_por_bala(self):
        st = gl.novo_estado(40, 20, [0, 1])
        ws = gl.welcome_state(st, 100)
        ac = RuntimeAntiCheat(self._cfg(40, 20), [0, 1])
        self.assertTrue(ac.verify_welcome(ws).ok)

        rec_bad = {
            "n": 1,
            "mv": [[0, st["heads"][0][0] + 1, st["heads"][0][1]]],
            "el": [[1, "BULLET"]],
            "end": {"result": "WIN", "winner": 0},
        }
        res = ac.verify_record(rec_bad)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ELIMINACAO_FALSA_BULLET")

    def test_clonar_estado_e_reconstruir_welcome_preservam_campos(self):
        st = gl.novo_estado(200, 140, [0, 1])
        ws = gl.welcome_state(st, 100)
        rebuilt = estado_do_welcome(ws)
        self.assertEqual(rebuilt["ammo"], st["ammo"])
        self.assertEqual(rebuilt["powerups"], st["powerups"])

        st["speed_timers"][0] = 12
        st["ghost_timers"][1] = 8
        st["bullets"] = [{"owner": 0, "x": 20, "y": 20, "dir": "R", "ttl": 5}]
        clone = clonar_estado(st)
        clone["speed_timers"][0] = 0
        clone["bullets"][0]["x"] = 21
        self.assertEqual(st["speed_timers"][0], 12)
        self.assertEqual(st["bullets"][0]["x"], 20)

    def test_superpoderes_guardados_ativacao_sob_demanda_e_anticheat(self):
        st = gl.novo_estado(40, 20, [0, 1])
        st["powerups"] = {(6, 5): "SPEED", (7, 5): "GHOST", (8, 5): "SPEED", (9, 5): "SPEED", (10, 5): "SPEED"}
        ws = gl.welcome_state(st, 100)
        ac = RuntimeAntiCheat(self._cfg(40, 20), [0, 1])
        self.assertTrue(ac.verify_welcome(ws).ok)

        # Coleta SPEED sem auto-ativar
        rec1 = gl.step(st, {0: "R", 1: "L"}, set(), 1)
        self.assertNotIn("speed_activated", rec1)
        self.assertTrue(ac.verify_record(rec1).ok)
        st = gl.aplicar_registro(st, rec1)
        self.assertEqual(st["speed_charges"][0], 1)
        self.assertEqual(st["speed_timers"][0], 0)
        self.assertEqual(st["heads"][0], (6, 5))

        # Coleta GHOST sem auto-ativar
        rec2 = gl.step(st, {0: "R", 1: "L"}, set(), 2)
        self.assertTrue(ac.verify_record(rec2).ok)
        st = gl.aplicar_registro(st, rec2)
        self.assertEqual(st["ghost_charges"][0], 1)
        self.assertEqual(st["ghost_timers"][0], 0)

        # Respeita teto MAX_POWERUP_CHARGES ao pegar mais SPEED
        for n in (3, 4, 5):
            rn = gl.step(st, {0: "R", 1: "L"}, set(), n)
            self.assertTrue(ac.verify_record(rn).ok)
            st = gl.aplicar_registro(st, rn)
        self.assertEqual(st["speed_charges"][0], gl.MAX_POWERUP_CHARGES)

        # Forjar ativação de quem não tem carga -> POWERUP_INVALIDO
        rec_fake = {
            "n": 6,
            "mv": [[0, st["heads"][0][0] + 1, st["heads"][0][1]],
                   [1, st["heads"][1][0] - 1, st["heads"][1][1]]],
            "el": [],
            "end": None,
            "speed_activated": [1],
        }
        res_fake = ac.verify_record(rec_fake)
        self.assertFalse(res_fake.ok)
        self.assertEqual(res_fake.code, "POWERUP_INVALIDO")

        # Ativação legítima de SPEED age no mesmo ciclo (3 células!) e consome 1 carga
        x_antes = st["heads"][0][0]
        rec6 = gl.step(st, {0: "R", 1: "L"}, set(), 6, ativar_speed=[0])
        self.assertEqual(rec6["speed_activated"], [0])
        res6 = ac.verify_record(rec6)
        self.assertTrue(res6.ok, res6.reason)
        st = gl.aplicar_registro(st, rec6)
        self.assertEqual(st["heads"][0][0], x_antes + gl.SUPER_SPEED_STEPS)
        self.assertEqual(st["speed_charges"][0], gl.MAX_POWERUP_CHARGES - 1)
        self.assertEqual(st["speed_timers"][0], gl.SUPER_SPEED_TICKS - 1)

        # Tentar ativar SPEED de novo enquanto já está ativo não consome carga
        rec7 = gl.step(st, {0: "R", 1: "L"}, set(), 7, ativar_speed=[0])
        self.assertNotIn("speed_activated", rec7)
        self.assertTrue(ac.verify_record(rec7).ok)
        st = gl.aplicar_registro(st, rec7)
        self.assertEqual(st["speed_charges"][0], gl.MAX_POWERUP_CHARGES - 1)

        # GHOST ativado antes de obstáculo salva a moto no mesmo ciclo
        st_g = gl.novo_estado(40, 20, [0, 1])
        st_g["obstacles"] = {(6, 5)}
        st_g["ghost_charges"][0] = 1
        rec_g = gl.step(st_g, {0: "R", 1: "L"}, set(), 1, ativar_ghost=[0])
        self.assertEqual(rec_g["ghost_activated"], [0])
        st_g = gl.aplicar_registro(st_g, rec_g)
        self.assertTrue(st_g["alive"][0])
        self.assertEqual(st_g["heads"][0], (6, 5))
        self.assertEqual(st_g["ghost_charges"][0], 0)
        self.assertEqual(st_g["ghost_timers"][0], gl.GHOST_TICKS - 1)

        # GameView e clonar_estado preservam speed_charges e ghost_charges
        st_g["speed_charges"][0] = 2
        clone = clonar_estado(st_g)
        clone["speed_charges"][0] = 0
        self.assertEqual(st_g["speed_charges"][0], 2)

        gv = GameView(0, {0: "A", 1: "B"})
        st_gv = gl.novo_estado(40, 20, [0, 1])
        st_gv["powerups"] = {(6, 5): "GHOST"}
        gv.load_welcome(gl.welcome_state(st_gv, 100))
        r_pick = gl.step(st_gv, {0: "R", 1: "L"}, set(), 1)
        st_gv = gl.aplicar_registro(st_gv, r_pick)
        gv.apply_record(make_record(r_pick)["rec"])
        self.assertEqual(gv.ghost_charges, st_gv["ghost_charges"])
        self.assertEqual(gv.ghost_timers[0], 0)
        r_act = gl.step(st_gv, {0: "R", 1: "L"}, set(), 2, ativar_ghost=[0])
        st_gv = gl.aplicar_registro(st_gv, r_act)
        gv.apply_record(make_record(r_act)["rec"])
        self.assertEqual(gv.ghost_charges, st_gv["ghost_charges"])
        self.assertEqual(gv.ghost_timers, st_gv["ghost_timers"])

    def test_protocol_sseq_gseq_host_e_client(self):
        msg = proto.input_msg("m1", 1, 3, "L", 2, fseq=4, sseq=2, gseq=1)
        dec = proto.decode(proto.encode(msg))
        self.assertEqual(dec["sseq"], 2)
        self.assertEqual(dec["gseq"], 1)

        p_host = _porta_livre()
        p_cli = _porta_livre()
        match_start = {
            "match_id": "88",
            "host_slot": 0,
            "config": {"width": 40, "height": 20, "tick_ms": 50},
            "players": [
                {"slot": 0, "name": "Host", "host": "127.0.0.1", "port": p_host},
                {"slot": 1, "name": "Peer", "host": "127.0.0.1", "port": p_cli},
            ],
        }
        cfg = copy.deepcopy(DEFAULTS)
        host = Host(cfg, match_start, host_slot=0)
        cli = Client(cfg, match_start, meu_pid=1)
        host.jog[1]["presente"] = True
        host._tratar_input(1, proto.input_msg("88", 1, 1, "L", 0, sseq=1, gseq=1))
        self.assertTrue(host.jog[1]["speed_pending"])
        self.assertTrue(host.jog[1]["ghost_pending"])
        host.jog[1]["speed_pending"] = False
        host.jog[1]["ghost_pending"] = False
        # Mesmo sseq/gseq repetido não re-arma
        host._tratar_input(1, proto.input_msg("88", 1, 2, "L", 0, sseq=1, gseq=1))
        self.assertFalse(host.jog[1]["speed_pending"])
        self.assertFalse(host.jog[1]["ghost_pending"])

        class _PowerUI:
            def __init__(self):
                self.s = True
                self.g = True

            def poll_input(self):
                return "L"

            def consume_speed(self):
                v, self.s = self.s, False
                return v

            def consume_ghost(self):
                v, self.g = self.g, False
                return v

        cli.ui = _PowerUI()
        cli.ler_teclado()
        self.assertEqual(cli.sseq, 1)
        self.assertEqual(cli.gseq, 1)
        cli._adotar_novo_host(0, 2)
        self.assertEqual(cli.sseq, 0)
        self.assertEqual(cli.gseq, 0)

        self.assertTrue(validar_registro({"n": 1, "mv": [], "el": [], "end": None, "speed_activated": [0], "ghost_activated": [1]}))
        self.assertFalse(validar_registro({"n": 1, "mv": [], "el": [], "end": None, "speed_activated": ["0"]}))


class TestNetworkingFireFseqAndValidation(unittest.TestCase):
    def test_protocol_input_fseq_e_validar_registro(self):
        msg_sem = proto.input_msg("match1", 0, 1, "R", 0)
        self.assertNotIn("fseq", msg_sem)
        msg_com = proto.input_msg("match1", 0, 2, "R", 0, fseq=1)
        self.assertEqual(msg_com["fseq"], 1)
        dec = proto.decode(proto.encode(msg_com))
        self.assertEqual(dec["fseq"], 1)

        rec_ok = {
            "n": 1,
            "mv": [[0, 6, 10]],
            "el": [[1, "BULLET"]],
            "end": {"result": "WIN", "winner": 0},
            "powerups_picked": [[0, 6, 10, "SPEED"]],
            "bullets_fired": [0],
            "bullets": [[0, 10, 10, "R", 13]],
            "bullet_hits": [[0, 14, 10, "BIKE"]],
            "wraps_used": [[0, 39, 10, 0, 10]],
        }
        self.assertTrue(validar_registro(rec_ok))
        bad = copy.deepcopy(rec_ok)
        bad["powerups_picked"] = [[0, 6, 10, "LASER"]]
        self.assertFalse(validar_registro(bad))

    def test_host_client_processam_fseq_e_disparo(self):
        p_host = _porta_livre()
        p_cli = _porta_livre()
        match_start = {
            "match_id": "77",
            "host_slot": 0,
            "config": {"width": 40, "height": 20, "tick_ms": 50},
            "players": [
                {"slot": 0, "name": "Host", "host": "127.0.0.1", "port": p_host},
                {"slot": 1, "name": "Peer", "host": "127.0.0.1", "port": p_cli},
            ],
        }
        cfg = copy.deepcopy(DEFAULTS)
        host = Host(cfg, match_start, host_slot=0)
        cli = Client(cfg, match_start, meu_pid=1)

        host.jog[1]["presente"] = True
        msg_in = proto.input_msg("77", 1, 1, "L", 0, fseq=1)
        host._tratar_input(1, msg_in)
        self.assertEqual(host.jog[1]["fseq"], 1)
        self.assertTrue(host.jog[1]["fire_pending"])

        # Envio repetido com mesmo fseq não re-arma disparo
        msg_dup = proto.input_msg("77", 1, 2, "L", 0, fseq=1)
        host._tratar_input(1, msg_dup)
        self.assertTrue(host.jog[1]["fire_pending"])

        class _FakeUI:
            def __init__(self):
                self._fired = True

            def poll_input(self):
                return "L"

            def consume_fire(self):
                v, self._fired = self._fired, False
                return v

        cli.ui = _FakeUI()
        cli.ler_teclado()
        self.assertEqual(cli.fseq, 1)
        self.assertEqual(cli.dir_desejada, "L")

        # Countdown/eleição não incrementa fseq mas consome o disparo da UI
        cli.ui._fired = True
        cli.ler_teclado(permitir_disparo=False)
        self.assertEqual(cli.fseq, 1)
        self.assertFalse(cli.ui._fired)

        # Jogador morto assistindo também não incrementa fseq
        cli.view = GameView(1, {0: "Host", 1: "Peer"})
        cli.view.alive[1] = False
        cli.ui._fired = True
        cli.ler_teclado()
        self.assertEqual(cli.fseq, 1)
        self.assertFalse(cli.ui._fired)

        # Adotar novo host zera fseq para evitar disparo fantasma pós-migração
        cli._adotar_novo_host(0, 2)
        self.assertEqual(cli.fseq, 0)

    def test_terminal_ui_extra_attr_sem_cores(self):
        ui = TerminalUI()
        ui.colors = False
        ui._has_extra_colors = False
        self.assertEqual(ui._extra_attr(5, 2), 0)

    def test_demo_tem_contagem_regressiva_e_aceita_quit(self):
        from peer.ui import demo

        statuses = []

        class _DemoUI:
            def __init__(self):
                self._polls = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def draw(self, view):
                statuses.append(view.status)

            def poll_input(self):
                self._polls += 1
                if self._polls == 1:
                    return "U"
                if self._polls >= 2:
                    return "QUIT"
                return None

            def consume_fire(self):
                return False

            def wait_key(self):
                pass

        demo(ui=_DemoUI())
        self.assertTrue(statuses and statuses[0].startswith("Começa em 3 s"))


class TestGfxPureSuperpowersPipeline(unittest.TestCase):
    def test_timeline_interpola_balas_e_commit_3x_rastro(self):
        tl = Timeline(tick_ms=100)
        tl.reset(
            40,
            20,
            {0: (10, 10, "R"), 1: (30, 10, "L")},
            100,
            speed_timers={0: 5},
            now=0.0,
        )
        tl.set_meta(my_pid=0, names={0: "P0", 1: "P1"})

        rec = {
            "n": 1,
            "mv": [[0, 13, 10], [1, 29, 10]],
            "el": [],
            "end": None,
            "powerups_picked": [],
            "bullets_fired": [0],
            "bullets": [[0, 17, 10, "R", 13]],
            "bullet_hits": [],
            "wraps_used": [],
        }
        tl.push_record(rec, now=0.0)

        frame_mid = tl.sample(0.05)  # alpha = 0.5: bala em 17 - 4*0.5 = 15.0
        self.assertEqual(len(frame_mid.bullets), 1)
        self.assertAlmostEqual(frame_mid.bullets[0][1], 15.0, places=3)

        frame_end = tl.sample(0.11)  # commit concluído
        self.assertIn((11, 10), frame_end.cells)
        self.assertIn((12, 10), frame_end.cells)
        self.assertIn((13, 10), frame_end.cells)

    def test_motion_bullet_impact_e_wrap_snap(self):
        tl = Timeline(tick_ms=100)
        tl.reset(40, 20, {0: (39, 10, "R"), 1: (10, 10, "L")}, 100, ghost_timers={0: 5}, now=0.0)
        mm = MotionModel()
        mm.reset(tl.sample(0.0))

        rec = {
            "n": 1,
            "mv": [[0, 0, 10]],
            "el": [[1, "BULLET"]],
            "end": {"result": "WIN", "winner": 0},
            "wraps_used": [[0, 39, 10, 0, 10]],
        }
        tl.push_record(rec, now=0.0)
        frame = tl.sample(0.05)
        poses = mm.update(frame, 0.05)
        # Wrap faz snap imediato em (0, 10) sem interpolar atravessando o mapa
        self.assertAlmostEqual(poses[0].x, 0.0, places=4)
        self.assertAlmostEqual(poses[0].y, 10.0, places=4)
        # Morte por bala dispara impacto imediato no local sem andar 0.5 célula
        impacts = mm.pop_impacts()
        self.assertEqual(impacts, [(1, (10.0, 10.0), "BULLET")])

    def test_fx_hud_e_gameview_integracao(self):
        sim = FxSimulation(quality="medium")
        strength, _col, shake = sim.explode(1, (0.0, 0.0), (0.0, 1.0, 1.0), "BULLET")
        self.assertGreater(strength, 1.0)
        self.assertGreater(shake, 0.5)
        self.assertGreater(sim.emit_bullet_hit((1.0, 1.0)), 0)
        self.assertGreater(sim.emit_powerup_pickup((2.0, 2.0), (1.0, 0.9, 0.1)), 0)

        self.assertEqual(format_short_reason("BULLET"), "BALA")
        self.assertEqual(format_reason_text("BULLET"), "atingido por bala")
        self.assertIn("Espaço/F", controls_hint_text(PHASE_PLAYING, "CHASE", True))
        self.assertIn("Qualquer tecla", controls_hint_text(PHASE_ENDED, "OVERVIEW", True))

        base = build_minimap_base_rgba(40, 20)
        rgba = render_minimap_rgba(
            40, 20, base, {}, None,
            powerups={(20, 10): "BULLET"},
            bullets=[(0, 15.0, 10.0, "R", 10)],
        )
        self.assertEqual(len(rgba), len(base))

        # Bridge preserva campos e GameView sincroniza idêntico ao motor
        st = gl.novo_estado(40, 20, [0, 1])
        gv = GameView(0, {0: "A", 1: "B"})
        gv.load_welcome(gl.welcome_state(st, 100))
        rec = gl.step(st, {0: "R", 1: "L"}, set(), 1, disparos=[0])
        st = gl.aplicar_registro(st, rec)
        gv.apply_record(make_record(rec)["rec"])
        self.assertEqual(gv.ammo, st["ammo"])
        self.assertEqual(gv.bullets, [list(gl._bullet_to_list(b)) for b in st["bullets"]])
        self.assertEqual(gv.cells, st["cells"])


def _worker_3d_superpowers(queue) -> None:
    """Executa pipeline 3D offscreen completo com balas, powerups, Ghost, wrap e kill."""
    import builtins
    base = None
    try:
        from panda3d.core import loadPrcFileData

        loadPrcFileData("dualnode-test-sp3d", "audio-library-name null")
        loadPrcFileData("dualnode-test-sp3d", "window-type offscreen")
        loadPrcFileData("dualnode-test-sp3d", "sync-video false")
        loadPrcFileData("dualnode-test-sp3d", "win-size 640 360")
        loadPrcFileData("dualnode-test-sp3d", "notify-level fatal")
        loadPrcFileData("dualnode-test-sp3d", "load-display p3headlessgl")

        from direct.showbase.ShowBase import ShowBase
        from peer.gfx.bikes import BikeManager
        from peer.gfx.fx import FxManager
        from peer.gfx.hud import Hud
        from peer.gfx.palette import POWERUP_COLORS, player_color
        from peer.gfx.scene import ArenaScene
        from peer.gfx.trails import TrailManager

        try:
            base = ShowBase()
        except Exception:
            ant = getattr(builtins, "base", None)
            if ant is not None:
                try:
                    ant.destroy()
                except Exception:
                    pass
            loadPrcFileData("dualnode-test-sp3d-fb", "load-display p3tinydisplay")
            base = ShowBase()

        st = gl.novo_estado(40, 20, [0, 1])
        st["heads"][0] = (5, 10)
        st["dirs"][0] = "R"
        st["heads"][1] = (13, 10)
        st["dirs"][1] = "R"
        st["cells"] = {(5, 10): 0, (13, 10): 1}
        st["trails"] = {0: [(5, 10)], 1: [(13, 10)]}
        st["powerups"] = {(6, 10): "GHOST", (7, 10): "SPEED"}

        scene = ArenaScene(base, 40, 20, quality="medium")
        bikes = BikeManager(base, scene, quality="medium")
        trails = TrailManager(base, scene, quality="medium")
        fx = FxManager(base, scene, quality="medium")
        hud = Hud(base, quality="medium")
        tl = Timeline(tick_ms=100)
        tl.reset(
            40,
            20,
            {0: (5, 10, "R"), 1: (13, 10, "R")},
            100,
            powerups=st["powerups"],
            now=0.0,
        )
        tl.set_meta(my_pid=0, names={0: "P0", 1: "P1"})
        mm = MotionModel()
        mm.reset(tl.sample(0.0))
        for pid in (0, 1):
            bikes.spawn(pid, player_color(pid))

        try:
            # Ciclo 1: moto 0 dispara bala e coleta/guarda GHOST em (6, 10)
            rec1 = gl.step(st, {0: "R", 1: "R"}, set(), 1, disparos=[0])
            st = gl.aplicar_registro(st, rec1)
            assert st["ghost_charges"][0] == 1 and st["ghost_timers"][0] == 0
            tl.push_record(rec1, now=0.0)
            for t_now in (0.05, 0.11):
                f = tl.sample(t_now)
                poses = mm.update(f, 0.05)
                for owner, hx, hy, _k in f.bullet_hits:
                    fx.emit_bullet_hit(scene.grid_to_world(hx, hy), player_color(owner))
                for _ppid, px, py, kind in f.powerups_picked:
                    fx.emit_powerup_pickup(scene.grid_to_world(px, py), POWERUP_COLORS[kind])
                bikes.apply(poses, frame=f, dt=0.05, camera_mode="CHASE")
                scene.update(0.05, f)
                trails.update(poses, f)
                fx.update(0.05)
                hud.update(f, 0.05)
                base.taskMgr.step()

            # Ciclo 2: moto 0 ativa GHOST guardado, coleta/guarda SPEED em (7, 10), bala atinge moto 1
            rec2 = gl.step(st, {0: "R", 1: "R"}, set(), 2, ativar_ghost=[0])
            st = gl.aplicar_registro(st, rec2)
            assert st["ghost_charges"][0] == 0 and st["ghost_timers"][0] == gl.GHOST_TICKS - 1
            assert st["speed_charges"][0] == 1 and st["speed_timers"][0] == 0
            tl.push_record(rec2, now=0.11)
            f2 = tl.sample(0.16)
            poses2 = mm.update(f2, 0.05)
            for pid, impact_xy, reason in mm.pop_impacts():
                bikes.kill(pid, reason)
                trails.on_eliminated(pid)
                fx.explode(pid, scene.grid_to_world(impact_xy[0], impact_xy[1]), player_color(pid), reason)
            for owner, hx, hy, _k in f2.bullet_hits:
                fx.emit_bullet_hit(scene.grid_to_world(hx, hy), player_color(owner))
            for _ppid, px, py, kind in f2.powerups_picked:
                fx.emit_powerup_pickup(scene.grid_to_world(px, py), POWERUP_COLORS[kind])
            bikes.apply(poses2, frame=f2, dt=0.05, camera_mode="CHASE")
            scene.update(0.05, f2)
            trails.update(poses2, f2)
            fx.update(0.05)
            hud.update(f2, 0.05)
            base.taskMgr.step()

            # Kill durante Ghost limpa transparência/glitch corretamente
            assert bikes._bikes[0].ghost_visual_active
            bikes.kill(0, "DISC")
            assert not bikes._bikes[0].ghost_visual_active
            base.taskMgr.step()
        finally:
            hud.destroy()
            fx.destroy()
            trails.destroy()
            bikes.destroy()
            scene.destroy()

        queue.put(("ok", None))
    except Exception as exc:
        import traceback

        queue.put(("err", f"{exc}\n{traceback.format_exc()}"))
    finally:
        if base is not None:
            try:
                base.destroy()
            except Exception:
                pass


@unittest.skipUnless(panda3d_disponivel(), "Panda3D indisponível no ambiente")
class TestGfx3DOffscreenSuperpowers(unittest.TestCase):
    def test_pipeline_3d_superpowers_sem_crash(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        p = ctx.Process(target=_worker_3d_superpowers, args=(q,), daemon=True)
        p.start()
        p.join(timeout=25.0)
        if p.is_alive():
            p.terminate()
            p.join(timeout=2.0)
            self.fail("Worker offscreen 3D excedeu tempo limite")
        self.assertEqual(p.exitcode, 0)
        status, payload = q.get(timeout=2.0)
        if status != "ok":
            self.fail(f"Falha no worker offscreen 3D:\n{payload}")


if __name__ == "__main__":
    unittest.main()
