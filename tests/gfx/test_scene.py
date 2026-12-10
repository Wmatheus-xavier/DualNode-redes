"""Testes unitários puros e de integração offscreen isolada para `peer/gfx/scene.py`."""

import builtins
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from peer.gfx import panda3d_disponivel
from peer.gfx.palette import CELL_SIZE, PLAYER_COLORS
from peer.gfx.scene import (
    FLASH_DURATION,
    MAX_FLASHES,
    WALL_HEIGHT,
    ArenaScene,
    grid_to_world,
    normalizar_qualidade,
    world_to_grid,
)
from peer.gfx.scene_preview import parse_size
from peer.gfx.state import PHASE_COUNTDOWN, PHASE_PLAYING, FrameState


def _abrir_base_offscreen(prefer_tiny: bool = False):
    """Abre um `ShowBase` offscreen em processo isolado."""
    from panda3d.core import loadPrcFileData

    loadPrcFileData("dualnode-test-scene", "audio-library-name null")
    loadPrcFileData("dualnode-test-scene", "window-type offscreen")
    loadPrcFileData("dualnode-test-scene", "sync-video false")
    loadPrcFileData("dualnode-test-scene", "win-size 640 360")
    loadPrcFileData("dualnode-test-scene", "notify-level fatal")
    backend = "p3tinydisplay" if prefer_tiny else "p3headlessgl"
    loadPrcFileData("dualnode-test-scene", f"load-display {backend}")

    from direct.showbase.ShowBase import ShowBase

    try:
        return ShowBase()
    except Exception:
        ant = getattr(builtins, "base", None)
        if ant is not None:
            try:
                ant.destroy()
            except Exception:
                pass
        loadPrcFileData("dualnode-test-scene-fb", "load-display p3tinydisplay")
        return ShowBase()


def _frame_sintetico(width: int = 40, height: int = 20, phase: str = PHASE_PLAYING) -> FrameState:
    return FrameState(
        width=width,
        height=height,
        tick_ms=100,
        tick=12,
        alpha=0.5,
        phase=phase,
        countdown_s=2.0 if phase == PHASE_COUNTDOWN else 0.0,
        bikes={},
        events=[],
        my_pid=0,
        names={0: "Alice", 1: "Bob"},
        status="",
        result=None,
        confirming=False,
    )


def _worker_scene_suite(queue) -> None:
    """Executa a suíte completa de `ArenaScene` offscreen em processo isolado."""
    base = None
    try:
        from panda3d.core import Filename, FogAttrib, LightAttrib
        from common.game_logic import posicoes_iniciais
        from peer.gfx.scene_preview import _posicionar_camera_orbita

        base = _abrir_base_offscreen(prefer_tiny=False)
        base.disableMouse()
        base.camera.setPos(0.0, -35.0, 22.0)
        base.camera.lookAt(0.0, 0.0, 0.0)

        # 1) Bounds, conversão e nós esperados no grafo (arena espacial sem paredes nem skyline)
        scene = ArenaScene(base, 40, 20, quality="low")
        try:
            assert scene.bounds() == (-20.0, 20.0, -10.0, 10.0, WALL_HEIGHT)
            assert abs(WALL_HEIGHT - 0.042) < 1e-6
            assert scene.grid_to_world(0, 0) == grid_to_world(0, 0, 40, 20)
            assert scene.world_to_grid(0.0, 0.0) == world_to_grid(0.0, 0.0, 40, 20)
            assert not scene.root.find("**/arena_floor").isEmpty()
            assert not scene.root.find("**/arena_megastructure").isEmpty()
            assert scene.root.find("**/arena_skyline").isEmpty()
            assert len(scene._wall_nodes) == 4
            for wn in scene._wall_nodes:
                bmin, bmax = wn.getTightBounds()
                assert bmax.z <= 0.06, f"Borda deve ser contencao baixa rente ao piso, z={bmax.z}"
            assert set(posicoes_iniciais(40, 20).keys()) == {0, 1, 2, 3}
        finally:
            scene.destroy()

        # 2) Tamanhos extremos e update(dt, None) + update(dt, FrameState) + zero vazamento de camList
        cam_count_antes = len(base.camList)
        for w, h in ((5, 5), (80, 40), (100, 60)):
            sc = ArenaScene(base, w, h, quality="medium")
            try:
                min_x, max_x, min_y, max_y, wall_h = sc.bounds()
                assert abs((max_x - min_x) - w * CELL_SIZE) < 1e-6
                assert abs((max_y - min_y) - h * CELL_SIZE) < 1e-6
                assert abs(wall_h - WALL_HEIGHT) < 1e-6
                sc.update(0.016, None)
                sc.update(0.016, _frame_sintetico(w, h, PHASE_COUNTDOWN))
                sc.update(0.016, _frame_sintetico(w, h, PHASE_PLAYING))
                base.taskMgr.step()
            finally:
                sc.destroy()
        assert len(base.camList) == cam_count_antes, "Vazamento de camera de reflexo em base.camList!"

        # 3) Até 8 flashes simultâneos, reciclagem do mais antigo e decaimento (~0,4 s)
        sc_f = ArenaScene(base, 40, 20, quality="medium")
        try:
            sc_f.flash((0.0, 0.0), PLAYER_COLORS[0], strength=0.0)
            assert sum(1 for s in sc_f._flash_slots if s is not None) == 0

            for i in range(MAX_FLASHES):
                sc_f.flash((float(i - 4), 0.0), PLAYER_COLORS[i % 4], strength=1.0)
                sc_f.update(0.02, None)
            assert sum(1 for s in sc_f._flash_slots if s is not None) == MAX_FLASHES

            sc_f.flash((9.0, 2.0), PLAYER_COLORS[2], strength=1.2)
            assert sum(1 for s in sc_f._flash_slots if s is not None) == MAX_FLASHES
            assert any(s is not None and s["wx"] == 9.0 for s in sc_f._flash_slots)

            sc_f.update(FLASH_DURATION + 0.05, None)
            assert sum(1 for s in sc_f._flash_slots if s is not None) == 0
        finally:
            sc_f.destroy()

        # 4) Fallback procedural quando GLSL falha
        with mock.patch.object(ArenaScene, "_detectar_glsl", return_value=False):
            sc_fb = ArenaScene(base, 40, 20, quality="high")
            try:
                assert sc_fb._use_glsl is False
                assert sc_fb._filters is None
                assert sc_fb._refl_buf is None
                assert len(sc_fb._fallback_flash_nodes) == MAX_FLASHES

                sc_fb.flash((2.0, -1.0), PLAYER_COLORS[1], strength=1.0)
                sc_fb.update(0.05, None)
                assert not sc_fb._fallback_flash_nodes[0].isHidden()
                base.taskMgr.step()

                sc_fb.update(FLASH_DURATION + 0.05, None)
                assert all(n.isHidden() for n in sc_fb._fallback_flash_nodes)
            finally:
                sc_fb.destroy()

        # 5) Troca repetida de presets e destroy() sem vazamento
        render = base.render
        base_children = render.getNumChildren()
        base_windows = base.graphicsEngine.getNumWindows()
        base_tasks = len(base.taskMgr.getAllTasks())
        base_light_attr = render.getAttrib(LightAttrib.getClassType())
        base_lights = base_light_attr.getNumOnLights() if base_light_attr is not None else 0

        for preset in ("low", "medium", "high", "medium", "low", "high"):
            sc_p = ArenaScene(base, 40, 20, quality=preset)
            sc_p.flash((0.0, 0.0), PLAYER_COLORS[0], strength=1.0)
            sc_p.update(0.016, None)
            base.taskMgr.step()
            sc_p.destroy()
            sc_p.destroy()  # idempotente

        assert render.getNumChildren() == base_children
        assert base.graphicsEngine.getNumWindows() == base_windows
        assert len(base.taskMgr.getAllTasks()) == base_tasks
        cur_light_attr = render.getAttrib(LightAttrib.getClassType())
        cur_lights = cur_light_attr.getNumOnLights() if cur_light_attr is not None else 0
        assert cur_lights == base_lights
        assert render.getAttrib(FogAttrib.getClassType()) is None

        # 6) Captura PNG via helper de preview e smoke de FPS
        with tempfile.TemporaryDirectory() as tmpdir:
            out_png = os.path.join(tmpdir, "preview_test.png")
            sc_prev = ArenaScene(base, 40, 20, quality="medium")
            try:
                _posicionar_camera_orbita(base, sc_prev, -30.0)
                for _ in range(3):
                    sc_prev.update(1.0 / 60.0, None)
                    base.taskMgr.step()
                base.win.saveScreenshot(Filename.fromOsSpecific(out_png))
                assert os.path.isfile(out_png) and os.path.getsize(out_png) > 1000

                t0 = time.monotonic()
                n_frames = 30
                for _ in range(n_frames):
                    sc_prev.update(1.0 / 60.0, None)
                    base.taskMgr.step()
                fps = n_frames / max(time.monotonic() - t0, 1e-6)
                assert fps > 20.0, f"FPS baixo no smoke offscreen: {fps:.1f}"
            finally:
                sc_prev.destroy()

        queue.put(("ok", fps))
    except Exception as exc:
        import traceback

        queue.put(("err", f"{exc}\n{traceback.format_exc()}"))
    finally:
        if base is not None:
            try:
                base.destroy()
            except Exception:
                pass


def _worker_tinydisplay_fallback(queue) -> None:
    """Valida fallback real em backend `p3tinydisplay` (sem GLSL)."""
    base = None
    try:
        base = _abrir_base_offscreen(prefer_tiny=True)
        base.disableMouse()
        base.camera.setPos(0.0, -35.0, 22.0)
        base.camera.lookAt(0.0, 0.0, 0.0)

        scene = ArenaScene(base, 40, 20, quality="high")
        try:
            assert scene._use_glsl is False
            scene.flash((0.0, 0.0), PLAYER_COLORS[0], strength=1.0)
            for _ in range(3):
                scene.update(0.05, None)
                base.taskMgr.step()
        finally:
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


class TestConversoesPuras(unittest.TestCase):
    """Testes puros sem necessidade de GPU ou ShowBase."""

    def test_importar_scene_nao_carrega_panda3d(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; import peer.gfx.scene; assert 'panda3d' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_grid_to_world_roundtrip_e_cantos(self):
        for w, h in ((5, 5), (40, 20), (80, 40), (100, 60)):
            for gx, gy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w / 2.0, h / 2.0), (2.35, 3.75)):
                wx, wy = grid_to_world(gx, gy, w, h)
                rx, ry = world_to_grid(wx, wy, w, h)
                self.assertAlmostEqual(rx, gx, places=6)
                self.assertAlmostEqual(ry, gy, places=6)

            min_x, _ = grid_to_world(-0.5, 0, w, h)
            max_x, _ = grid_to_world(w - 0.5, 0, w, h)
            _, max_y = grid_to_world(0, -0.5, w, h)
            _, min_y = grid_to_world(0, h - 0.5, w, h)
            self.assertAlmostEqual(min_x, -w * CELL_SIZE / 2.0)
            self.assertAlmostEqual(max_x, w * CELL_SIZE / 2.0)
            self.assertAlmostEqual(min_y, -h * CELL_SIZE / 2.0)
            self.assertAlmostEqual(max_y, h * CELL_SIZE / 2.0)

    def test_orientacao_eixos(self):
        wx0, wy0 = grid_to_world(10, 5, 40, 20)
        wx1, wy1 = grid_to_world(11, 6, 40, 20)
        self.assertGreater(wx1, wx0)  # x cresce para a direita
        self.assertLess(wy1, wy0)     # y da grade cresce para baixo (-Y no Panda3D)

    def test_cell_size_invalido(self):
        with self.assertRaises(ValueError):
            grid_to_world(0, 0, 40, 20, cell_size=0.0)
        with self.assertRaises(ValueError):
            world_to_grid(0, 0, 40, 20, cell_size=-1.0)

    def test_normalizar_qualidade_e_parse_size(self):
        self.assertEqual(normalizar_qualidade("LOW"), "low")
        self.assertEqual(normalizar_qualidade("Medium"), "medium")
        self.assertEqual(normalizar_qualidade("high"), "high")
        self.assertEqual(normalizar_qualidade("ultra"), "medium")
        self.assertEqual(normalizar_qualidade(None), "medium")

        self.assertEqual(parse_size("40x20"), (40, 20))
        self.assertEqual(parse_size("80X40"), (80, 40))
        self.assertEqual(parse_size("5x5"), (5, 5))
        for invalido in ("40", "abc", "2x2", "500x500"):
            with self.assertRaises(Exception):
                parse_size(invalido)


@unittest.skipUnless(panda3d_disponivel(), "Panda3D indisponível no ambiente")
class TestArenaSceneOffscreen(unittest.TestCase):
    """Testes offscreen isolados em processo filho com `spawn`."""

    def _run_worker(self, fn):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        p = ctx.Process(target=fn, args=(q,), daemon=True)
        p.start()
        p.join(timeout=25.0)
        if p.is_alive():
            p.terminate()
            p.join(timeout=2.0)
            self.fail("Worker offscreen excedeu tempo limite")
        self.assertEqual(p.exitcode, 0, "Worker offscreen terminou com código != 0")
        status, payload = q.get(timeout=2.0)
        if status != "ok":
            self.fail(f"Falha no worker offscreen:\n{payload}")
        return payload

    def test_suite_arena_scene_offscreen(self):
        fps = self._run_worker(_worker_scene_suite)
        self.assertGreater(fps, 20.0)

    def test_fallback_real_tinydisplay_sem_glsl(self):
        self._run_worker(_worker_tinydisplay_fallback)

    def test_cli_scene_preview_offscreen_salva_imagem(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_png = os.path.join(tmpdir, "cli_scene.png")
            env = dict(os.environ)
            env["DUALNODE_OFFSCREEN"] = "1"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "peer.gfx.scene_preview",
                    "--quality",
                    "medium",
                    "--size",
                    "40x20",
                    "--frames",
                    "4",
                    "--save",
                    out_png,
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.isfile(out_png))
            self.assertGreater(os.path.getsize(out_png), 1000)


if __name__ == "__main__":
    unittest.main()
