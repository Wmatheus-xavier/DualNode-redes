"""Testes puros do mapeamento de teclas e filtro anti-flood (`peer/gfx/inputmap.py`)."""

import ast
import inspect
import subprocess
import sys
import unittest

import peer.gfx.inputmap as inputmap_mod
from peer.gfx.inputmap import InputFilter, fire_key_base, map_key, map_mouse_action, map_ui_action


class TestInputMapPureza(unittest.TestCase):
    def test_nao_importa_panda3d(self):
        fonte = inspect.getsource(inputmap_mod)
        arvore = ast.parse(fonte)
        for no in ast.walk(arvore):
            if isinstance(no, ast.Import):
                for alias in no.names:
                    self.assertFalse(alias.name.startswith(("panda3d", "direct")))
            elif isinstance(no, ast.ImportFrom) and no.module:
                self.assertFalse(no.module.startswith(("panda3d", "direct")))

        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.inputmap; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            check=False,
        )
        self.assertEqual(proc.returncode, 0)


class TestMapKeyOverviewEBasicos(unittest.TestCase):
    def test_setas_e_wasd_sem_direcao_atual(self):
        esperado = {
            "arrow_up": "U",
            "w": "U",
            "W": "U",
            "arrow_down": "D",
            "s": "D",
            "arrow_left": "L",
            "a": "L",
            "arrow_right": "R",
            "d": "R",
        }
        for tecla, cmd in esperado.items():
            with self.subTest(tecla=tecla):
                self.assertEqual(map_key(tecla), cmd)

    def test_quit_keys(self):
        for tecla in ("q", "Q", "escape", " ESCAPE "):
            for cam in ("OVERVIEW", "CHASE", "CINEMATIC", "SPECTATE"):
                for my_dir in (None, "U", "D", "L", "R"):
                    self.assertEqual(map_key(tecla, my_dir=my_dir, camera_mode=cam), "QUIT")

    def test_any_keys_para_wait_key(self):
        for tecla in ("enter", "return", "k", "1", "backspace"):
            self.assertEqual(map_key(tecla), "ANY")

    def test_fire_keys(self):
        for tecla in ("space", " SPACE ", "f", "F"):
            for cam in ("OVERVIEW", "CHASE", "FIRST_PERSON", "CINEMATIC", "SPECTATE"):
                for my_dir in (None, "U", "D", "L", "R"):
                    self.assertEqual(map_key(tecla, my_dir=my_dir, camera_mode=cam), "FIRE")

    def test_powerup_keys_speed_e_ghost(self):
        for cam in ("OVERVIEW", "CHASE", "FIRST_PERSON", "CINEMATIC", "SPECTATE"):
            self.assertEqual(map_key("e", my_dir="R", camera_mode=cam), "USE_SPEED")
            self.assertEqual(map_key("E", my_dir="L", camera_mode=cam), "USE_SPEED")
            self.assertEqual(map_key("r", my_dir="R", camera_mode=cam), "USE_GHOST")
            self.assertEqual(map_key("R", my_dir="D", camera_mode=cam), "USE_GHOST")

    def test_mouse_actions_separados_do_map_key(self):
        self.assertEqual(map_mouse_action("wheel_up"), "ZOOM_IN")
        self.assertEqual(map_mouse_action("wheel_down"), "ZOOM_OUT")
        self.assertEqual(map_mouse_action("mouse3"), "RESET_LOOK")
        self.assertEqual(map_mouse_action("mouse1"), "FOCUS_LOOK")
        self.assertEqual(map_mouse_action("shift-wheel_up"), "ZOOM_IN")
        self.assertIsNone(map_mouse_action("wheel_up-up"))
        self.assertIsNone(map_mouse_action("mouse3-repeat"))
        self.assertIsNone(map_mouse_action("w"))
        self.assertIsNone(map_key("wheel_up"))
        self.assertIsNone(map_key("mouse1"))

    def test_fire_key_base_para_metralhadora(self):
        self.assertEqual(fire_key_base("space"), "space")
        self.assertEqual(fire_key_base("shift-space"), "space")
        self.assertEqual(fire_key_base("space-up"), "space")
        self.assertEqual(fire_key_base("f-repeat"), "f")
        self.assertIsNone(fire_key_base("w"))
        self.assertIsNone(fire_key_base("mouse1"))

    def test_ignora_up_repeat_mouse_modificadores_e_atalhos_ui(self):
        ignoradas = [
            "",
            "   ",
            None,
            "w-up",
            "arrow_up-up",
            "w-repeat",
            "arrow_left-repeat",
            "mouse1",
            "mouse3",
            "wheel_up",
            "lshift",
            "rshift",
            "control",
            "lalt",
            "caps_lock",
            "c",
            "v",
            "tab",
            "f3",
            "m",
        ]
        for ev in ignoradas:
            with self.subTest(evento=ev):
                self.assertIsNone(map_key(ev))

    def test_bloqueia_inversao_180_em_overview(self):
        self.assertIsNone(map_key("arrow_left", my_dir="R", camera_mode="OVERVIEW"))
        self.assertIsNone(map_key("a", my_dir="R", camera_mode="OVERVIEW"))
        self.assertIsNone(map_key("arrow_right", my_dir="L", camera_mode="OVERVIEW"))
        self.assertIsNone(map_key("arrow_down", my_dir="U", camera_mode="OVERVIEW"))
        self.assertIsNone(map_key("arrow_up", my_dir="D", camera_mode="OVERVIEW"))

        # Direções válidas permanecem funcionando
        self.assertEqual(map_key("arrow_up", my_dir="R", camera_mode="OVERVIEW"), "U")
        self.assertEqual(map_key("arrow_down", my_dir="R", camera_mode="OVERVIEW"), "D")
        self.assertEqual(map_key("arrow_right", my_dir="R", camera_mode="OVERVIEW"), "R")


class TestMapKeyChase(unittest.TestCase):
    def test_todas_combinacoes_chase_relativo(self):
        # (my_dir, left_cmd, right_cmd, up_cmd)
        tabela = [
            ("U", "L", "R", "U"),
            ("R", "U", "D", "R"),
            ("D", "R", "L", "D"),
            ("L", "D", "U", "L"),
        ]
        for my_dir, esq, dir_, frente in tabela:
            for cam in ("CHASE", "FIRST_PERSON"):
                with self.subTest(my_dir=my_dir, cam=cam):
                    self.assertEqual(map_key("arrow_left", my_dir=my_dir, camera_mode=cam), esq)
                    self.assertEqual(map_key("a", my_dir=my_dir, camera_mode=cam), esq)
                    self.assertEqual(map_key("arrow_right", my_dir=my_dir, camera_mode=cam), dir_)
                    self.assertEqual(map_key("d", my_dir=my_dir, camera_mode=cam), dir_)
                    self.assertEqual(map_key("arrow_up", my_dir=my_dir, camera_mode=cam), frente)
                    self.assertEqual(map_key("w", my_dir=my_dir, camera_mode=cam), frente)
                    # Baixo em CHASE/FIRST_PERSON seria inversão de 180 graus -> sempre None
                    self.assertIsNone(map_key("arrow_down", my_dir=my_dir, camera_mode=cam))
                    self.assertIsNone(map_key("s", my_dir=my_dir, camera_mode=cam))

    def test_wasd_relativo_ao_mouse_look_em_chase(self):
        # Moto seguindo para U (heading=0): olhar girado +90° (L) faz W=L, A=D (bloqueado por oposto a U!), D=U, S=R
        self.assertEqual(map_key("w", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=90.0), "L")
        self.assertIsNone(map_key("a", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=90.0))
        self.assertEqual(map_key("d", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=90.0), "U")
        self.assertEqual(map_key("s", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=90.0), "R")

        # Olhar girado -90° (R): W=R, A=U, D=D (bloqueado por oposto a U!), S=L
        self.assertEqual(map_key("w", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=-90.0), "R")
        self.assertEqual(map_key("a", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=-90.0), "U")
        self.assertIsNone(map_key("d", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=-90.0))
        self.assertEqual(map_key("s", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=-90.0), "L")

        # Olhar girado 180° (D): S continua frente (U), W seria inversão 180° (D -> None)
        self.assertIsNone(map_key("w", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=180.0))
        self.assertEqual(map_key("s", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=180.0), "U")
        self.assertEqual(map_key("a", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=180.0), "R")
        self.assertEqual(map_key("d", my_dir="U", camera_mode="CHASE", view_yaw_offset_deg=180.0), "L")

        # Em FIRST_PERSON, direção continua presa ao guidão mesmo olhando pelo capacete
        self.assertEqual(map_key("w", my_dir="U", camera_mode="FIRST_PERSON", view_yaw_offset_deg=90.0), "U")
        self.assertEqual(map_key("a", my_dir="U", camera_mode="FIRST_PERSON", view_yaw_offset_deg=90.0), "L")

    def test_chase_sem_my_dir_faz_fallback_seguro(self):
        self.assertEqual(map_key("arrow_left", my_dir=None, camera_mode="CHASE"), "L")
        self.assertEqual(map_key("arrow_right", my_dir=None, camera_mode="CHASE"), "R")


class TestMapUiActionEInputFilter(unittest.TestCase):
    def test_acoes_locais_ui(self):
        self.assertEqual(map_ui_action("c"), "TOGGLE_CAMERA")
        self.assertEqual(map_ui_action("C"), "TOGGLE_CAMERA")
        self.assertEqual(map_ui_action("v"), "TOGGLE_FIRST_PERSON")
        self.assertEqual(map_ui_action("V"), "TOGGLE_FIRST_PERSON")
        self.assertEqual(map_ui_action("tab"), "SPECTATE_NEXT")
        self.assertEqual(map_ui_action("f3"), "TOGGLE_DEBUG")
        self.assertEqual(map_ui_action("m"), "TOGGLE_MUTE")
        self.assertIsNone(map_ui_action("c-up"))
        self.assertIsNone(map_ui_action("f3-repeat"))
        self.assertIsNone(map_ui_action("w"))

    def test_input_filter_ignora_tecla_presa_e_repeat(self):
        f = InputFilter(same_key_cooldown_s=0.04, window_s=0.25, max_events=8)
        self.assertEqual(f.process_event("w", now=1.0), ("U", None))
        # Repetição sem soltura é bloqueada
        self.assertEqual(f.process_event("w", now=1.06), (None, None))
        self.assertEqual(f.process_event("w-repeat", now=1.07), (None, None))
        self.assertTrue(f.is_held("w"))

        # Solta via evento -up e pressiona novamente depois do cooldown
        self.assertEqual(f.process_event("w-up", now=1.08), (None, None))
        self.assertFalse(f.is_held("w"))
        self.assertEqual(f.process_event("w", now=1.15), ("U", None))

        # Soltura explícita via on_button_up
        f.on_button_up("w")
        # Mesmo solta, cooldown impede bounce imediato (< 40ms)
        self.assertEqual(f.process_event("w", now=1.16), (None, None))
        self.assertEqual(f.process_event("w", now=1.20), ("U", None))

    def test_input_filter_permite_curva_rapida_e_bloqueia_flood(self):
        f = InputFilter(same_key_cooldown_s=0.04, window_s=0.25, max_events=4)
        # Curva dupla rápida com teclas diferentes funciona
        self.assertEqual(f.process_event("w", my_dir="R", now=2.00), ("U", None))
        self.assertEqual(f.process_event("d", my_dir="U", now=2.02), ("R", None))
        self.assertEqual(f.process_event("c", now=2.04), (None, "TOGGLE_CAMERA"))
        self.assertEqual(f.process_event("s", my_dir="R", now=2.06), ("D", None))
        # 5o evento na janela de 0.25s é barrado pelo limite anti-flood
        self.assertEqual(f.process_event("a", my_dir="D", now=2.08), (None, None))
        # Após janela expirar, volta a aceitar
        self.assertEqual(f.process_event("a", my_dir="D", now=2.35), ("L", None))

    def test_eventos_com_prefixo_modificador_nao_quebram_nem_travam_tecla(self):
        self.assertEqual(map_key("shift-w"), "U")
        self.assertEqual(map_key("control-shift-q"), "QUIT")
        self.assertEqual(map_ui_action("control-c"), "TOGGLE_CAMERA")
        self.assertIsNone(map_key("shift-mouse1"))
        self.assertIsNone(map_key("shift-w-up"))

        f = InputFilter(same_key_cooldown_s=0.04, window_s=0.25, max_events=8)
        self.assertEqual(f.process_event("shift-w", now=3.00), ("U", None))
        self.assertTrue(f.is_held("w"))
        # Soltar com modificador ativo libera a tecla base 'w'
        f.on_button_up("shift-w-up")
        self.assertFalse(f.is_held("w"))
        self.assertEqual(f.process_event("w", now=3.10), ("U", None))


if __name__ == "__main__":
    unittest.main()
