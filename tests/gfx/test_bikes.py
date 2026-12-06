"""Testes do gerenciador visual `BikeManager` em Panda3D offscreen isolado (Agente 3)."""

import builtins
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest

import peer.gfx as gfx_mod
from peer.gfx.palette import QUALITY_LEVELS, player_color
from peer.gfx.scene import ArenaScene
from peer.gfx.state import PHASE_PLAYING, BikeState, FrameState, Pose


def _abrir_showbase_teste():
    from panda3d.core import loadPrcFileData

    loadPrcFileData("test-bikes-base", "audio-library-name null")
    loadPrcFileData("test-bikes-base", "sync-video false")
    loadPrcFileData("test-bikes-base", "win-size 320 240")
    loadPrcFileData("test-bikes-base", "window-type offscreen")
    loadPrcFileData("test-bikes-base", "load-display p3headlessgl")
    loadPrcFileData("test-bikes-base", "notify-level error")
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
        loadPrcFileData("test-bikes-fb", "load-display p3tinydisplay")
        return ShowBase()


def _make_frame(my_pid: int | None, names: dict[int, str], bikes: dict[int, BikeState]) -> FrameState:
    return FrameState(
        width=40,
        height=20,
        tick_ms=100,
        tick=2,
        alpha=0.5,
        phase=PHASE_PLAYING,
        countdown_s=0.0,
        bikes=bikes,
        events=[],
        my_pid=my_pid,
        names=names,
        status="",
        result=None,
        confirming=False,
    )


def _worker_bikes_offscreen(q) -> None:
    """Executa bateria de validação real do `BikeManager` em processo Panda3D isolado."""
    base = _abrir_showbase_teste()
    scene = None
    try:
        from peer.gfx.bikes import BikeManager

        scene = ArenaScene(base, 40, 20, quality="low")

        # 1) spawn, apply com 1 argumento, posição/heading/roll e âncoras sem roll
        bm = BikeManager(base, scene, quality="medium")
        bm.spawn(0, player_color(0))
        bm.spawn(1, player_color(1))
        poses = {
            0: Pose(x=10.5, y=7.25, heading_deg=225.0, roll_deg=18.5, speed=10.0, alive=True),
            1: Pose(x=25.0, y=12.0, heading_deg=90.0, roll_deg=-12.0, speed=10.0, alive=True),
        }
        bm.apply(poses)
        v0 = bm._bikes[0]
        wx0, wy0 = scene.grid_to_world(10.5, 7.25)
        assert abs(v0.root.getX() - wx0) < 1e-4
        assert abs(v0.root.getY() - wy0) < 1e-4
        assert abs((v0.root.getH() % 360.0) - 225.0) < 1e-3
        assert abs(v0.body_pivot.getR() - 18.5) < 1e-3
        assert abs(v0.ground_fx.getR()) < 1e-4
        assert abs(v0.name_anchor.getR()) < 1e-4
        bm.destroy()

        # 2) rotação das rodas proporcional à velocidade
        bm = BikeManager(base, scene, quality="medium")
        bm.spawn(0, player_color(0))
        p_mov = {0: Pose(x=5.0, y=5.0, heading_deg=270.0, roll_deg=0.0, speed=10.0, alive=True)}
        bm.apply(p_mov, dt=0.05)
        pitch_1 = bm._bikes[0].rear_wheel.getP()
        assert abs(pitch_1) > 1.0
        bm.apply(p_mov, dt=0.05)
        pitch_2 = bm._bikes[0].rear_wheel.getP()
        assert abs(pitch_2 - pitch_1) > 1.0
        bm.apply({0: Pose(5.0, 5.0, 270.0, 0.0, 0.0, True)}, dt=0.05)
        assert abs(bm._bikes[0].rear_wheel.getP() - pitch_2) < 1e-4
        bm.destroy()

        # 3) destaque my_pid e billboard de nomes
        bm = BikeManager(base, scene, quality="medium")
        bm.spawn(0, player_color(0))
        bm.spawn(1, player_color(1))
        frame = _make_frame(
            my_pid=1,
            names={0: "Alice", 1: "Bruno"},
            bikes={
                0: BikeState(0, (5, 5), (6, 5), "R", True),
                1: BikeState(1, (34, 14), (33, 14), "L", True),
            },
        )
        bm.apply(
            {
                0: Pose(5.5, 5.0, 270.0, 0.0, 10.0, True),
                1: Pose(33.5, 14.0, 90.0, 0.0, 10.0, True),
            },
            frame=frame,
            dt=0.016,
        )
        assert bm._bikes[0].highlight.isHidden()
        assert not bm._bikes[1].highlight.isHidden()
        assert bm._bikes[0].label_text == "Alice"
        assert bm._bikes[1].label_text == "Bruno"
        bm.set_meta(my_pid=0)
        assert not bm._bikes[0].highlight.isHidden()
        assert bm._bikes[1].highlight.isHidden()
        bm.destroy()

        # 4) kill colisão (apaga emissivos) e DISC (glitch + ocultação final)
        bm = BikeManager(base, scene, quality="medium")
        bm.spawn(0, player_color(0))
        bm.spawn(1, player_color(1))
        bm.set_meta(my_pid=0, names={0: "P0", 1: "P1"})
        dead_poses = {
            0: Pose(10.5, 5.0, 270.0, 0.0, 0.0, False),
            1: Pose(20.0, 10.0, 90.0, 0.0, 0.0, False),
        }
        bm.kill(0, "WALL")
        bm.kill(1, "DISC")
        bm.apply(dead_poses, dt=0.05)
        v0 = bm._bikes[0]
        assert not v0.alive
        assert not v0.root.isHidden()
        assert v0.headlight.isHidden()
        assert v0.underglow.isHidden()
        assert v0.highlight.isHidden()
        assert tuple(v0.strips.getMaterial().getEmission()) == (0.0, 0.0, 0.0, 1.0)
        assert tuple(v0.rear_rim.getMaterial().getEmission()) == (0.0, 0.0, 0.0, 1.0)
        v1 = bm._bikes[1]
        for _ in range(15):
            bm.apply(dead_poses, dt=0.05)
        assert v1.root.isHidden()
        bm.destroy()

        # 5) todos os níveis de qualidade e destroy limpo
        for qual in QUALITY_LEVELS:
            bm = BikeManager(base, scene, quality=qual)
            bm.spawn(0, player_color(0))
            bm.apply({0: Pose(5.0, 5.0, 270.0, 10.0, 10.0, True)}, dt=0.016)
            base.taskMgr.step()
            assert not bm.root.isEmpty()
            bm.destroy()
            assert bm.root.isEmpty()

        q.put(("ok",))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        if scene is not None:
            scene.destroy()
        base.destroy()


@unittest.skipUnless(gfx_mod.panda3d_disponivel(), "Panda3D indisponivel")
class TestBikeManagerOffscreen(unittest.TestCase):
    def test_suite_offscreen_em_processo_isolado(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=_worker_bikes_offscreen, args=(q,), daemon=True)
        proc.start()
        proc.join(timeout=20.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2.0)
            self.fail("Worker offscreen de BikeManager travou")
        self.assertEqual(proc.exitcode, 0)
        self.assertFalse(q.empty())
        res = q.get_nowait()
        self.assertEqual(res[0], "ok", msg=str(res))

    def test_preview_zigzag_salva_png(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out = os.path.join(tmpdir, "preview_test.png")
            res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "peer.gfx.bikes_preview",
                    "--offscreen",
                    "--scenario",
                    "zigzag",
                    "--frames",
                    "8",
                    "--save",
                    out,
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertTrue(os.path.isfile(out))
            self.assertGreater(os.path.getsize(out), 1000)


if __name__ == "__main__":
    unittest.main()
