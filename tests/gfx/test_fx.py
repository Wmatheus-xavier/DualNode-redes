"""Testes unitários de efeitos e object pooling (`FxSimulation` puro e offscreen isolado)."""

import multiprocessing
import subprocess
import sys
import unittest

from peer.gfx.fx import (
    QUALITY_FX_CONFIG,
    SHAPE_CUBE,
    SHAPE_GLITCH,
    SHAPE_SPARK,
    SHAPE_TRI,
    FxManager,
    FxSimulation,
)
from peer.gfx.scene import ArenaScene


class _FakeScene:
    def __init__(self, width: int = 40, height: int = 20) -> None:
        self.width = width
        self.height = height
        self.flashes: list[tuple[tuple[float, float], tuple[float, float, float], float]] = []

    def bounds(self) -> tuple[float, float, float, float, float]:
        return (-self.width * 0.5, self.width * 0.5, -self.height * 0.5, self.height * 0.5, 1.2)

    def flash(self, world_xy, color, strength=1.0) -> None:
        self.flashes.append((world_xy, color, strength))


def _worker_fx_offscreen(q) -> None:
    """Executa validação real do FxManager em ShowBase offscreen em processo isolado."""
    import builtins
    from direct.showbase.ShowBase import ShowBase
    from panda3d.core import loadPrcFileData

    loadPrcFileData(
        "test-fx-off",
        "window-type offscreen\naudio-library-name null\nnotify-level fatal\nload-display p3headlessgl",
    )
    try:
        base = ShowBase()
    except Exception:
        base_ant = getattr(builtins, "base", None)
        if base_ant is not None:
            try:
                base_ant.destroy()
            except Exception:
                pass
        loadPrcFileData("test-fx-off-fb", "load-display p3tinydisplay")
        base = ShowBase()

    try:
        shakes = []
        scene = ArenaScene(base, 40, 20, quality="low")
        fx = FxManager(base, scene, quality="medium", on_shake=shakes.append)

        fx.explode(0, (19.8, 0.0), (0.0, 0.9, 1.0), "WALL")
        fx.explode(1, (-3.0, 2.0), (1.0, 0.7, 0.0), "TRAIL")
        fx.explode(2, (0.0, 0.0), (0.22, 1.0, 0.08), "HEAD")
        fx.explode(3, (5.0, -3.0), (1.0, 0.17, 0.84), "DISC")
        fx.emit_curve_sparks(0, (-2.0, -2.0), 90.0, 24.0, (0.0, 0.9, 1.0))
        fx.celebrate(0, (0.0, 0.0), (0.0, 0.9, 1.0))

        for _ in range(20):
            fx.update(1.0 / 60.0)
            base.taskMgr.step()

        beam_hidden_active = fx._beam_np.isHidden()
        fx.reset()
        beam_hidden_reset = fx._beam_np.isHidden()
        active_after_reset = fx.sim.active_particle_count()

        fx.destroy()
        scene.destroy()
        q.put(("ok", len(shakes), beam_hidden_active, beam_hidden_reset, active_after_reset))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        base.destroy()


class TestFxPoolingEPresets(unittest.TestCase):
    def test_modulo_fx_nao_importa_panda3d(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.fx; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_pool_nao_realoca_sob_saturacao(self):
        sim = FxSimulation(quality="low", seed=42)
        ids_iniciais = [id(s) for s in sim.particles]
        ring_ids_iniciais = [id(r) for r in sim.rings]
        self.assertEqual(len(sim.particles), QUALITY_FX_CONFIG["low"]["max_particles"])

        for i in range(25):
            sim.explode(i % 4, (0.0, 0.0), (0.0, 0.9, 1.0), "HEAD")
            sim.update(0.016)

        self.assertEqual([id(s) for s in sim.particles], ids_iniciais)
        self.assertEqual([id(r) for r in sim.rings], ring_ids_iniciais)

        sim.reset()
        self.assertEqual(sim.active_particle_count(), 0)
        self.assertEqual(sim.active_ring_count(), 0)
        self.assertEqual([id(s) for s in sim.particles], ids_iniciais)

    def test_presets_escalam_contagens_corretamente(self):
        low = FxSimulation(quality="low", seed=1)
        med = FxSimulation(quality="medium", seed=1)
        high = FxSimulation(quality="high", seed=1)

        self.assertLess(low.max_particles, med.max_particles)
        self.assertLess(med.max_particles, high.max_particles)
        self.assertLess(low.ambient_count, med.ambient_count)
        self.assertLess(med.ambient_count, high.ambient_count)

    def test_motivos_wall_trail_head_disc_tem_comportamentos_distintos(self):
        shakes: list[float] = []
        scene = _FakeScene()
        fx = FxManager(base=None, scene=scene, quality="medium", on_shake=shakes.append)

        fx.explode(0, (19.9, 0.0), (0.0, 0.9, 1.0), "WALL")
        wall_slots = [p for p in fx.sim.particles if p.active]
        self.assertGreater(len(wall_slots), 0)
        # Borda abissal sem parede: desintegração lança partículas para fora no vazio (+X na borda leste)
        self.assertTrue(all(p.vx > 0.0 for p in wall_slots))
        self.assertTrue(all(p.allow_abyss for p in wall_slots))
        self.assertEqual(fx.sim.active_ring_count(), 0)
        self.assertEqual(len(scene.flashes), 1)
        self.assertEqual(len(shakes), 1)
        wall_count = len(wall_slots)

        fx.reset()
        scene.flashes.clear()
        shakes.clear()
        fx.explode(0, (0.0, 0.0), (0.0, 0.9, 1.0), "HEAD")
        head_slots = [p for p in fx.sim.particles if p.active]
        self.assertGreater(len(head_slots), wall_count)
        self.assertEqual(fx.sim.active_ring_count(), 0)
        self.assertGreater(shakes[0], 0.9)
        self.assertGreater(scene.flashes[0][2], 1.2)
        avg_r = sum(p.r for p in head_slots) / len(head_slots)
        self.assertGreater(avg_r, 0.55)

        fx.reset()
        fx.explode(1, (-2.0, 1.0), (1.0, 0.7, 0.0), "TRAIL")
        shapes = {p.shape for p in fx.sim.particles if p.active}
        self.assertIn(SHAPE_CUBE, shapes)
        self.assertIn(SHAPE_TRI, shapes)
        self.assertIn(SHAPE_SPARK, shapes)

        fx.reset()
        scene.flashes.clear()
        shakes.clear()
        fx.explode(3, (1.0, 1.0), (1.0, 0.17, 0.84), "DISC")
        disc_slots = [p for p in fx.sim.particles if p.active]
        self.assertGreater(len(disc_slots), 0)
        self.assertTrue(all(p.shape == SHAPE_GLITCH and p.flicker_hz > 0.0 for p in disc_slots))
        self.assertEqual(fx.sim.active_ring_count(), 0)
        self.assertEqual(len(shakes), 0)
        self.assertEqual(len(scene.flashes), 0)

    def test_gravidade_quique_e_expiracao_de_particulas(self):
        sim = FxSimulation(quality="medium", seed=7)
        sim.explode(1, (0.0, 0.0), (1.0, 0.7, 0.0), "TRAIL")
        self.assertGreater(sim.active_particle_count(), 0)

        for _ in range(35):
            sim.update(0.05)

        self.assertEqual(sim.active_particle_count(), 0)
        self.assertEqual(sim.active_ring_count(), 0)

    def test_faiscas_em_curva_respeitam_limiar_e_cooldown(self):
        sim = FxSimulation(quality="medium", seed=3)
        self.assertEqual(sim.emit_curve_sparks(0, (0.0, 0.0), 0.0, 5.0, (0.0, 0.9, 1.0)), 0)
        n1 = sim.emit_curve_sparks(0, (0.0, 0.0), 0.0, 22.0, (0.0, 0.9, 1.0))
        self.assertGreater(n1, 0)
        self.assertEqual(sim.emit_curve_sparks(0, (0.0, 0.0), 0.0, 22.0, (0.0, 0.9, 1.0)), 0)
        sim.update(0.05)
        n2 = sim.emit_curve_sparks(0, (0.0, 0.0), 0.0, -22.0, (0.0, 0.9, 1.0))
        self.assertGreater(n2, 0)

    def test_propulsor_e_faiscas_de_carcaca_respeitam_limites(self):
        low = FxSimulation(quality="low", seed=5)
        self.assertEqual(low.emit_thruster_pulse(0, (0.0, 0.0), 270.0, 10.0, (0.0, 0.9, 1.0)), 0)

        high = FxSimulation(quality="high", seed=5)
        self.assertEqual(high.emit_thruster_pulse(0, (0.0, 0.0), 270.0, 1.0, (0.0, 0.9, 1.0)), 0)
        self.assertEqual(high.emit_thruster_pulse(0, (0.0, 0.0), 270.0, 10.0, (0.0, 0.9, 1.0)), 1)
        self.assertEqual(high.emit_thruster_pulse(0, (0.0, 0.0), 270.0, 10.0, (0.0, 0.9, 1.0)), 0)
        high.update(0.04)
        self.assertEqual(high.emit_thruster_pulse(0, (0.0, 0.0), 270.0, 10.0, (0.0, 0.9, 1.0)), 1)

        n_wreck = high.emit_wreck_sparks(2, (2.0, 2.0), (0.22, 1.0, 0.08))
        self.assertGreater(n_wreck, 0)
        self.assertEqual(high.emit_wreck_sparks(2, (2.0, 2.0), (0.22, 1.0, 0.08)), 0)

    def test_celebrate_vencedor_e_empate(self):
        scene = _FakeScene()
        fx = FxManager(base=None, scene=scene, quality="medium")
        fx.celebrate(2, (3.0, -2.0), (0.22, 1.0, 0.08))
        self.assertTrue(fx.sim.celebration.active)
        self.assertFalse(fx.sim.celebration.is_draw)
        self.assertGreater(fx.sim.active_particle_count(), 0)
        self.assertEqual(len(scene.flashes), 1)

        fx.update(0.5)
        self.assertTrue(fx.sim.celebration.active)

        fx.reset()
        self.assertFalse(fx.sim.celebration.active)

        fx.celebrate(None, (0.0, 0.0), (0.14, 0.45, 0.85))
        self.assertTrue(fx.sim.celebration.active)
        self.assertTrue(fx.sim.celebration.is_draw)


class TestFxManagerOffscreen(unittest.TestCase):
    def test_fx_manager_com_panda3d_offscreen_isolado(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=_worker_fx_offscreen, args=(q,))
        proc.start()
        proc.join(timeout=20.0)
        self.assertEqual(proc.exitcode, 0)
        res = q.get(timeout=5.0)
        self.assertEqual(res[0], "ok")
        _, num_shakes, beam_hidden_active, beam_hidden_reset, active_after_reset = res
        self.assertEqual(num_shakes, 3)
        self.assertFalse(beam_hidden_active)
        self.assertTrue(beam_hidden_reset)
        self.assertEqual(active_after_reset, 0)


if __name__ == "__main__":
    unittest.main()
