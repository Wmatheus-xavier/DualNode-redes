"""Testes unitários puros e offscreen para `peer/gfx/ascii_textures.py` e minimapa ASCII."""

from __future__ import annotations

import subprocess
import sys
import unittest

from peer.gfx import panda3d_disponivel
from peer.gfx.ascii_textures import (
    ASCII_FONT_8X8,
    ATLAS_CHARS,
    GLSL_ASCII_HELPER,
    build_ascii_flash_texture,
    build_ascii_fx_beam_texture,
    build_ascii_fx_ring_texture,
    build_ascii_grid_texture,
    build_ascii_headlight_cone_texture,
    build_ascii_player_aura_texture,
    build_ascii_trail_texture,
    build_ascii_underglow_texture,
    make_ascii_atlas_texture,
    validate_ascii_table,
)
from peer.gfx.hud import (
    build_minimap_base_rgba,
    minimap_texture_dims,
    render_minimap_rgba,
)
from peer.gfx.state import BikeState


class TestAsciiTexturesPure(unittest.TestCase):
    """Valida pureza de importação, tabela ASCII 7-bit e minimapa ASCII."""

    def test_nao_importa_panda3d_no_topo(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.ascii_textures; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_tabela_estritamente_ascii_imprimivel(self):
        self.assertTrue(validate_ascii_table())
        self.assertEqual(len(ATLAS_CHARS), 64)
        for ch in ATLAS_CHARS:
            self.assertEqual(len(ch), 1)
            self.assertGreaterEqual(ord(ch), 32)
            self.assertLessEqual(ord(ch), 126)
            self.assertIn(ch, ASCII_FONT_8X8)
        for ch, rows in ASCII_FONT_8X8.items():
            self.assertGreaterEqual(ord(ch), 32)
            self.assertLessEqual(ord(ch), 126)
            self.assertEqual(len(rows), 8)
            for row_val in rows:
                self.assertGreaterEqual(row_val, 0)
                self.assertLessEqual(row_val, 255)

    def test_glsl_helper_sem_operacoes_proibidas_glsl120(self):
        self.assertIn("uniform sampler2D u_ascii_atlas;", GLSL_ASCII_HELPER)
        self.assertIn("ascii_glyph", GLSL_ASCII_HELPER)
        self.assertIn("ascii_ramp", GLSL_ASCII_HELPER)
        self.assertIn("triplanar_ascii_uv", GLSL_ASCII_HELPER)
        self.assertNotIn("texelFetch", GLSL_ASCII_HELPER)

    def test_minimapa_ascii_dimensoes_e_buffer(self):
        tex_w, tex_h = minimap_texture_dims(200, 140)
        self.assertEqual((tex_w, tex_h), (256, 128))
        base = build_minimap_base_rgba(200, 140, obstacles={(20, 20)}, portals={(50, 50): (150, 90)})
        self.assertEqual(len(base), tex_w * tex_h * 4)

        bikes = {
            0: BikeState(0, (10, 10), (11, 10), "R", True),
            1: BikeState(1, (30, 30), (29, 30), "L", True),
        }
        rendered = render_minimap_rgba(
            200,
            140,
            base,
            cells={(10, 10): 0, (11, 10): 0, (30, 30): 1},
            bikes=bikes,
            my_pid=0,
        )
        self.assertEqual(len(rendered), tex_w * tex_h * 4)
        self.assertNotEqual(bytes(rendered), base)


@unittest.skipUnless(panda3d_disponivel(), "Panda3D indisponível")
class TestAsciiTexturesPanda3D(unittest.TestCase):
    """Verifica geração das Texture Panda3D ASCII."""

    def test_builders_geram_texturas_validas(self):
        atlas = make_ascii_atlas_texture()
        self.assertEqual(atlas.getXSize(), 128)
        self.assertEqual(atlas.getYSize(), 64)

        for tex, expected in (
            (build_ascii_grid_texture(128), (128, 128)),
            (build_ascii_flash_texture(96), (96, 96)),
            (build_ascii_underglow_texture(64), (64, 64)),
            (build_ascii_headlight_cone_texture(64), (64, 64)),
            (build_ascii_player_aura_texture(64), (64, 64)),
            (build_ascii_trail_texture(64), (64, 64)),
            (build_ascii_fx_ring_texture(64), (64, 64)),
            (build_ascii_fx_beam_texture(64), (64, 64)),
        ):
            self.assertEqual((tex.getXSize(), tex.getYSize()), expected)
            self.assertGreater(len(tex.getRamImage()), 0)


if __name__ == "__main__":
    unittest.main()
