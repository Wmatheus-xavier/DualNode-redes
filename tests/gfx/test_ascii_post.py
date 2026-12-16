"""Testes unitários puros e de integração offscreen para `peer/gfx/ascii_post.py`."""

from __future__ import annotations

import builtins
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest

from peer.gfx import panda3d_disponivel
from peer.gfx.ascii_post import (
    ASCII_RAMPS,
    PRESET_ORDER,
    QUALITY_PRESETS,
    RAMP_NAMES,
    AsciiPostFX,
    build_ramp,
    compute_grid,
    parse_ascii_post_flag,
    ramp_to_atlas_indices,
    render_ascii_cpu_frame,
)
from peer.gfx.ascii_textures import ATLAS_CHARS


def _abrir_base_offscreen(prefer_tiny: bool = False):
    """Abre um `ShowBase` offscreen em processo isolado."""
    from panda3d.core import loadPrcFileData

    loadPrcFileData("dualnode-test-ascii-post", "audio-library-name null")
    loadPrcFileData("dualnode-test-ascii-post", "window-type offscreen")
    loadPrcFileData("dualnode-test-ascii-post", "sync-video false")
    loadPrcFileData("dualnode-test-ascii-post", "win-size 640 360")
    loadPrcFileData("dualnode-test-ascii-post", "notify-level fatal")
    backend = "p3tinydisplay" if prefer_tiny else "p3headlessgl"
    loadPrcFileData("dualnode-test-ascii-post", f"load-display {backend}")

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
        loadPrcFileData("dualnode-test-ascii-post-fb", "load-display p3tinydisplay")
        return ShowBase()


def _worker_ascii_post_glsl(queue) -> None:
    """Testa pipeline GLSL completo com e sem bloom, resize, hud_ascii e destroy."""
    base = None
    try:
        from panda3d.core import Filename
        from peer.gfx.hud import Hud
        from peer.gfx.scene import ArenaScene
        from peer.gfx.state import PHASE_PLAYING, FrameState

        base = _abrir_base_offscreen(prefer_tiny=False)
        base.disableMouse()
        base.camera.setPos(0.0, -35.0, 22.0)
        base.camera.lookAt(0.0, 0.0, 0.0)

        for scene_quality in ("medium", "low"):
            scene = ArenaScene(base, 40, 20, quality=scene_quality)
            hud = Hud(base, quality=scene_quality)
            post = AsciiPostFX(preset=scene_quality, enabled=True)
            try:
                assert post.setup(base, base.render, base.cam)
                assert post.active
                assert post.backend == "glsl"

                frame = FrameState(40, 20, 100, 5, 0.5, PHASE_PLAYING, 0.0, {}, [], 0, {0: "A"}, "", None, False)
                scene.update(0.016, frame)
                hud.update(frame, 0.016)
                base.taskMgr.step()

                with tempfile.TemporaryDirectory() as tmpdir:
                    p_on = os.path.join(tmpdir, f"on_{scene_quality}.png")
                    p_off = os.path.join(tmpdir, f"off_{scene_quality}.png")
                    base.win.saveScreenshot(Filename.fromOsSpecific(p_on))
                    assert post.toggle() is False
                    base.taskMgr.step()
                    base.win.saveScreenshot(Filename.fromOsSpecific(p_off))
                    with open(p_on, "rb") as f1, open(p_off, "rb") as f2:
                        assert f1.read() != f2.read(), "Toggle deve alterar a imagem renderizada"

                assert post.toggle() is True
                assert post.cycle_preset() in PRESET_ORDER
                assert post.cycle_ramp() in RAMP_NAMES
                post.set_params(hud_ascii=True)
                base.taskMgr.step()
                post.set_params(hud_ascii=False)
                post.resize(800, 600)
                base.taskMgr.step()
                post.resize(640, 360)
                base.taskMgr.step()
            finally:
                post.destroy()
                post.destroy()  # idempotente
                hud.destroy()
                scene.destroy()

        # Zero vazamento de janelas/buffers/tasks
        base_tasks = [t.getName() for t in base.taskMgr.getAllTasks() if "ascii_post" in t.getName()]
        assert not base_tasks
        assert base.graphicsEngine.getNumWindows() == 1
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


def _worker_ascii_post_tinydisplay(queue) -> None:
    """Valida fallback CPU/desativação segura em `p3tinydisplay` (sem GLSL)."""
    base = None
    try:
        from peer.gfx.scene import ArenaScene

        base = _abrir_base_offscreen(prefer_tiny=True)
        base.disableMouse()
        base.camera.setPos(0.0, -35.0, 22.0)
        base.camera.lookAt(0.0, 0.0, 0.0)

        scene = ArenaScene(base, 40, 20, quality="high")
        post = AsciiPostFX(preset="medium", enabled=True)
        try:
            post.setup(base, base.render, base.cam)
            assert post.backend in ("cpu", "off")
            for _ in range(3):
                scene.update(0.016, None)
                base.taskMgr.step()
            post.toggle()
            base.taskMgr.step()
        finally:
            post.destroy()
            scene.destroy()
        queue.put(("ok", post.backend))
    except Exception as exc:
        import traceback

        queue.put(("err", f"{exc}\n{traceback.format_exc()}"))
    finally:
        if base is not None:
            try:
                base.destroy()
            except Exception:
                pass


class TestAsciiPostPure(unittest.TestCase):
    """Testes puros sem necessidade de GPU ou Panda3D."""

    def test_nao_importa_panda3d_no_topo(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.ascii_post; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_compute_grid_varias_resolucoes_e_invalidos(self):
        self.assertEqual(compute_grid(1280, 720, 6, 10), (213, 72))
        self.assertEqual(compute_grid(1280, 720, 6, 8), (213, 90))
        self.assertEqual(compute_grid(1920, 1080, 8, 12), (240, 90))
        self.assertEqual(compute_grid(640, 360, 6, 10), (106, 36))
        self.assertEqual(compute_grid(4, 4, 8, 12), (1, 1))

        for bad in ((0, 720, 6, 10), (1280, -1, 6, 10), (1280, 720, 0, 10), (True, 720, 6, 10)):
            with self.assertRaises(ValueError):
                compute_grid(*bad)

    def test_build_ramp_somente_ascii_imprimivel_e_no_atlas(self):
        for name in RAMP_NAMES:
            ramp = build_ramp(name)
            self.assertGreaterEqual(len(ramp), 8)
            for ch in ramp:
                self.assertGreaterEqual(ord(ch), 0x20)
                self.assertLessEqual(ord(ch), 0x7E)
                self.assertIn(ch, ATLAS_CHARS)
            indices = ramp_to_atlas_indices(ramp)
            self.assertEqual(len(indices), len(ramp))

        for bad in ("", "   ", "inexistente", None):
            with self.assertRaises(ValueError):
                build_ramp(bad)  # type: ignore[arg-type]

    def test_quality_presets_validos(self):
        self.assertEqual(set(QUALITY_PRESETS.keys()), {"low", "medium", "high"})
        for name, cfg in QUALITY_PRESETS.items():
            self.assertIn(name, PRESET_ORDER)
            self.assertGreater(cfg["cell_w"], 0)
            self.assertGreater(cfg["cell_h"], 0)
            self.assertIn(cfg["samples"], (1, 4, 9))
            self.assertIsInstance(cfg["edges"], bool)

    def test_set_params_valida_e_rejeita_invalidos(self):
        post = AsciiPostFX(preset="medium", ramp="detailed", enabled=True)
        params = post.set_params(cell_w=8, cell_h=12, samples=9, saturation=1.5, hud_ascii=True)
        self.assertEqual(params["cell_w"], 8)
        self.assertEqual(params["samples"], 9)
        self.assertTrue(params["hud_ascii"])

        self.assertFalse(post.toggle())
        self.assertTrue(post.toggle())
        self.assertEqual(post.cycle_preset(), "high")
        self.assertEqual(post.cycle_ramp(), "classic")

        for bad_kwargs in (
            {"cell_w": 0},
            {"cell_h": True},
            {"samples": 5},
            {"edges": "yes"},
            {"saturation": 9.0},
            {"brightness": -1.0},
            {"preset": "ultra"},
            {"ramp": "desconhecida"},
            {"chave_invalida": 123},
        ):
            with self.assertRaises(ValueError):
                post.set_params(**bad_kwargs)

    def test_parse_ascii_post_flag(self):
        self.assertTrue(parse_ascii_post_flag(None, default=True))
        self.assertTrue(parse_ascii_post_flag("", default=True))
        self.assertFalse(parse_ascii_post_flag("0"))
        self.assertFalse(parse_ascii_post_flag("off"))
        self.assertFalse(parse_ascii_post_flag("false"))
        self.assertTrue(parse_ascii_post_flag("1"))
        self.assertTrue(parse_ascii_post_flag("on"))

    def test_render_ascii_cpu_frame_numpy(self):
        import numpy as np

        rgb = np.zeros((4, 6, 3), dtype=np.uint8)
        rgb[1:3, 2:4] = (0, 220, 255)
        indices = ramp_to_atlas_indices(ASCII_RAMPS["classic"])
        out = render_ascii_cpu_frame(rgb, indices)
        self.assertEqual(out.shape, (32, 48, 4))
        self.assertEqual(out.dtype, np.uint8)
        self.assertGreater(int(out[:, :, 2].max()), 200)


@unittest.skipUnless(panda3d_disponivel(), "Panda3D indisponível no ambiente")
class TestAsciiPostPanda3D(unittest.TestCase):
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

    def test_glsl_pipeline_com_e_sem_bloom_resize_e_destroy(self):
        self._run_worker(_worker_ascii_post_glsl)

    def test_fallback_tinydisplay_sem_glsl_nao_quebra(self):
        self._run_worker(_worker_ascii_post_tinydisplay)


if __name__ == "__main__":
    unittest.main()
