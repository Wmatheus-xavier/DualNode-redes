"""Testes puros de layout responsivo, textos, feed e FPS de `peer/gfx/hud.py`."""

import subprocess
import sys
import unittest

from peer.gfx.hud import (
    HUD_BOTTOM_BAND_MAX_Z,
    HUD_TOP_BAND_MIN_Z,
    EventFeed,
    FpsTracker,
    Hud,
    compute_hud_layout,
    controls_hint_text,
    format_countdown_text,
    format_powerup_buttons,
    format_reason_text,
    format_result_texts,
    format_short_reason,
    truncate_name,
)
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    PHASE_WAITING,
    BikeState,
    FrameState,
    GfxEvent,
)
from peer.ui import REASON_TEXT


class _FakeBaseSemAspect2d:
    aspect2d = None

    def getAspectRatio(self):
        return 16.0 / 9.0


class TestHudPureza(unittest.TestCase):
    def test_nao_importa_panda3d(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.hud; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            check=False,
        )
        self.assertEqual(proc.returncode, 0)


class TestHudLayoutResponsivo(unittest.TestCase):
    def test_faixas_nao_invadem_arena_nem_colidem_em_4_3_16_9_ultrawide(self):
        aspects = {"4:3": 4.0 / 3.0, "16:9": 16.0 / 9.0, "21:9": 21.0 / 9.0}
        for nome, asp in aspects.items():
            for n_jog in (2, 3, 4):
                with self.subTest(aspect=nome, jogadores=n_jog):
                    lay = compute_hud_layout(asp, num_players=n_jog)
                    cards = lay["cards"][:n_jog]
                    badge = lay["badge"]

                    # Cartões dentro da tela, sem sobreposição entre si nem com o badge
                    for i, (x0, x1, z0, z1) in enumerate(cards):
                        self.assertGreaterEqual(x0, -asp)
                        self.assertLess(x1, badge[0])
                        self.assertGreater(x1 - x0, 0.35)
                        self.assertGreaterEqual(z0, HUD_TOP_BAND_MIN_Z)
                        self.assertLessEqual(z1, 1.0)
                        if i + 1 < len(cards):
                            self.assertLess(x1, cards[i + 1][0])

                    # Badge e debug dentro da faixa superior (>= 0.68)
                    self.assertGreaterEqual(badge[2], HUD_TOP_BAND_MIN_Z)
                    self.assertLessEqual(badge[1], asp)
                    dbg = lay["debug_box"]
                    self.assertGreaterEqual(dbg[2], HUD_TOP_BAND_MIN_Z)
                    self.assertLessEqual(dbg[1], asp)

                    # Feed de eventos acima de 0.68
                    for fx, fz in lay["feed_positions"]:
                        self.assertGreaterEqual(fx, -asp)
                        self.assertGreater(fz, HUD_TOP_BAND_MIN_Z)

                    # Status, controles e botões de superpoderes estritamente abaixo de -0.82
                    self.assertLess(lay["status_pos"][1] + 0.034, HUD_BOTTOM_BAND_MAX_Z)
                    self.assertLess(lay["controls_pos"][1], lay["status_pos"][1])
                    pbtns = lay["power_buttons"]
                    self.assertEqual(len(pbtns), 3)
                    for j, (bx0, bx1, bz0, bz1) in enumerate(pbtns):
                        self.assertGreaterEqual(bx0, -asp)
                        self.assertLessEqual(bx1, asp)
                        self.assertLess(bz1, HUD_BOTTOM_BAND_MAX_Z)
                        self.assertGreater(bz0, lay["controls_pos"][1] + 0.020)
                        if j + 1 < len(pbtns):
                            self.assertLess(bx1, pbtns[j + 1][0])


class TestHudFormatacaoEFeed(unittest.TestCase):
    def test_reaproveita_reason_text_da_peer_ui(self):
        for motivo, esperado in REASON_TEXT.items():
            self.assertEqual(format_reason_text(motivo), esperado)
        self.assertEqual(format_short_reason("WALL"), "PAREDE")
        self.assertEqual(format_short_reason("HEAD"), "COLISÃO")
        self.assertEqual(truncate_name("NomeMuitoComprido", 8), "NomeMui…")

    def test_contagem_regressiva_3_2_1_vai(self):
        self.assertEqual(format_countdown_text(PHASE_COUNTDOWN, 2.9), "3")
        self.assertEqual(format_countdown_text(PHASE_COUNTDOWN, 1.4), "2")
        self.assertEqual(format_countdown_text(PHASE_COUNTDOWN, 0.5), "1")
        self.assertEqual(format_countdown_text(PHASE_COUNTDOWN, 0.0), "VAI!")
        self.assertEqual(format_countdown_text(PHASE_PLAYING, 0.0, go_timer=0.4), "VAI!")
        self.assertEqual(format_countdown_text(PHASE_PLAYING, 0.0, go_timer=0.0), "")
        self.assertEqual(format_countdown_text(PHASE_WAITING, 0.0), "")

    def test_tela_final_vitoria_derrota_empate_e_confirming(self):
        names = {0: "Alice", 1: "Bob"}
        self.assertEqual(
            format_result_texts({"result": "WIN", "winner": 0}, 0, names, True),
            ("VOCÊ VENCEU!", "Confirmando resultado..."),
        )
        self.assertEqual(
            format_result_texts({"result": "WIN", "winner": 1}, 0, names, False),
            ("Bob venceu!", "Pressione qualquer tecla para continuar"),
        )
        self.assertEqual(
            format_result_texts({"result": "DRAW"}, 0, names, False),
            ("EMPATE!", "Pressione qualquer tecla para continuar"),
        )

    def test_feed_expira_sozinho_e_limita_quantidade(self):
        feed = EventFeed(max_items=2, ttl_s=3.0)
        feed.push("Alice bateu na parede", (0.0, 0.9, 1.0))
        feed.push("Bob bateu em um rastro", (1.0, 0.7, 0.0))
        feed.push("Carol colisao frontal", (0.2, 1.0, 0.1))
        self.assertEqual(len(feed.items), 2)
        self.assertEqual(feed.items[0].text, "Bob bateu em um rastro")

        feed.step(2.5)
        self.assertEqual(len(feed.items), 2)
        self.assertLess(feed.items[0].alpha(), 1.0)

        feed.step(0.6)
        self.assertEqual(len(feed.items), 0)

    def test_fps_tracker_e_hud_sem_gpu(self):
        fps = FpsTracker(alpha=0.5)
        fps.update(1.0 / 60.0)
        fps.update(1.0 / 60.0)
        self.assertAlmostEqual(fps.fps, 60.0, places=2)
        self.assertAlmostEqual(fps.frame_ms, 1000.0 / 60.0, places=2)

        hud = Hud(_FakeBaseSemAspect2d(), quality="medium")
        self.assertFalse(hud.debug_visible)
        self.assertTrue(hud.toggle_debug())

        f_cd = FrameState(
            width=40,
            height=20,
            tick_ms=100,
            tick=0,
            alpha=0.0,
            phase=PHASE_COUNTDOWN,
            countdown_s=1.2,
            bikes={0: BikeState(0, (5, 5), (5, 5), "R", True)},
            events=[GfxEvent(EVENT_RESET, 0)],
            my_pid=0,
            names={0: "Alice"},
            status="",
            result=None,
            confirming=False,
        )
        hud.update(f_cd, dt=0.016)

        f_el = FrameState(
            width=40,
            height=20,
            tick_ms=100,
            tick=5,
            alpha=0.2,
            phase=PHASE_PLAYING,
            countdown_s=0.0,
            bikes={
                0: BikeState(0, (5, 5), (6, 5), "R", True),
                1: BikeState(1, (34, 14), (34, 14), "L", False, "WALL"),
            },
            events=[GfxEvent(EVENT_ELIMINATED, 5, pid=1, cell=(34, 14), reason="WALL")],
            my_pid=0,
            names={0: "Alice", 1: "Bob"},
            status="",
            result=None,
            confirming=False,
        )
        hud.update(f_el, dt=0.016, camera_mode="CHASE")
        self.assertEqual(hud.camera_mode, "CHASE")
        self.assertGreater(hud._go_timer, 0.0)
        self.assertEqual(len(hud._feed.items), 1)
        self.assertIn("Bob bateu na parede", hud._feed.items[0].text)
        self.assertIn("A/D", controls_hint_text(PHASE_PLAYING, "CHASE", True))
        self.assertIn("V: Chase", controls_hint_text(PHASE_PLAYING, "FIRST_PERSON", True))
        self.assertIn("Mouse: olhar", controls_hint_text(PHASE_PLAYING, "FIRST_PERSON", True))
        self.assertIn("Qualquer tecla", controls_hint_text(PHASE_ENDED, "OVERVIEW", True))
        hud.destroy()

    def test_format_powerup_buttons_vazio_pronto_e_ativo(self):
        frame = FrameState(
            width=40,
            height=20,
            tick_ms=100,
            tick=4,
            alpha=0.0,
            phase=PHASE_PLAYING,
            countdown_s=0.0,
            bikes={0: BikeState(0, (5, 5), (6, 5), "R", True)},
            events=[],
            my_pid=0,
            names={0: "Alice"},
            status="",
            result=None,
            confirming=False,
            ammo={0: 15},
            speed_charges={0: 2},
            ghost_charges={0: 0},
            speed_timers={0: 0},
            ghost_timers={0: 25},
        )
        btns = format_powerup_buttons(frame)
        self.assertEqual([b["key"] for b in btns], ["F", "E", "R"])
        self.assertTrue(btns[0]["ready"])
        self.assertEqual(btns[0]["state_text"], "x15")
        self.assertTrue(btns[1]["ready"])
        self.assertEqual(btns[1]["state_text"], "PRONTO x2")
        self.assertTrue(btns[2]["active"])
        self.assertEqual(btns[2]["state_text"], "ATIVO 2.5s")


if __name__ == "__main__":
    unittest.main()
