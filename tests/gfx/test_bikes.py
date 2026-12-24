"""Testes do gerenciador visual `BikeManager` em Panda3D offscreen isolado (Agente 3)."""

import builtins
import math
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
        # Piloto articulado acoplado + etiquetas e floor-FX ocultos da câmera de reflexo
        assert bm._bikes[0].pilot is not None and not bm._bikes[0].pilot.root.isEmpty()
        assert bm._bikes[0].name_anchor.isHidden(scene.refl_mask)
        assert bm._bikes[0].ground_fx.isHidden(scene.refl_mask)
        lights = bm.active_bike_lights(frame)
        assert len(lights) == 2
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
        assert v0.pilot is not None and not v0.pilot.root.isEmpty()
        assert len(bm.active_bike_lights()) == 0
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

        # 6) V2 asset real: recoloracao cirurgica apenas em neon_emissive, ocultacao de rotulo em CHASE e fallback procedural
        bm_real = BikeManager(base, scene, quality="medium", use_real_asset=True)
        bm_real.spawn(0, player_color(0))
        bm_real.spawn(1, player_color(1))
        rv0 = bm_real._bikes[0]
        rv1 = bm_real._bikes[1]
        assert rv0.is_real_asset and rv1.is_real_asset
        assert len(rv0.real_neon_nodes) > 0 and len(rv0.real_chassis_nodes) > 0
        c0_neon = tuple(rv0.real_neon_nodes[0].getColor())
        c1_neon = tuple(rv1.real_neon_nodes[0].getColor())
        assert c0_neon != c1_neon
        # Chassi glossy/matte permanece escuro neutro (sem tingir carroceria inteira com a cor do jogador)
        c0_body = tuple(rv0.real_chassis_nodes[0].getColor())
        c1_body = tuple(rv1.real_chassis_nodes[0].getColor())
        assert c0_body == c1_body
        frame_chase = _make_frame(
            my_pid=0,
            names={0: "Alice", 1: "Bob"},
            bikes={
                0: BikeState(0, (5, 5), (6, 5), "R", True),
                1: BikeState(1, (8, 5), (9, 5), "R", True),
            },
        )
        poses_chase = {
            0: Pose(6.0, 5.0, 270.0, 0.0, 12.0, True),
            1: Pose(9.0, 5.0, 270.0, 0.0, 12.0, True),
        }
        bm_real.apply(poses_chase, frame=frame_chase, dt=0.016, camera_mode="CHASE")
        assert rv0.name_np is not None and rv0.name_np.isHidden()
        assert rv1.name_np is not None and not rv1.name_np.isHidden()
        # Em FIRST_PERSON oculta piloto e rótulo local apenas em MAIN_CAM_BIT (mantendo reflexo)
        from panda3d.core import BitMask32
        from peer.gfx.palette import MAIN_CAM_BIT
        main_mask = BitMask32.bit(MAIN_CAM_BIT)
        bm_real.apply(poses_chase, frame=frame_chase, dt=0.016, camera_mode="FIRST_PERSON")
        assert rv0.name_np is not None and rv0.name_np.isHidden()
        assert rv0.pilot.root.isHidden(main_mask)
        assert not rv0.pilot.root.isHidden(scene.refl_mask)
        assert not rv1.pilot.root.isHidden(main_mask)
        # Ao sair para CHASE ou kill(), piloto volta a ser visível na câmera principal
        bm_real.apply(poses_chase, frame=frame_chase, dt=0.016, camera_mode="CHASE")
        assert not rv0.pilot.root.isHidden(main_mask)
        bm_real.apply(poses_chase, frame=frame_chase, dt=0.016, camera_mode="FIRST_PERSON")
        assert rv0.pilot.root.isHidden(main_mask)
        bm_real.kill(0, "WALL")
        assert not rv0.pilot.root.isHidden(main_mask)
        bm_real.apply(poses_chase, frame=frame_chase, dt=0.016, camera_mode="OVERVIEW")
        assert not rv0.name_np.isHidden()
        bm_real.destroy()

        bm_fb = BikeManager(base, scene, quality="medium", use_real_asset=False)
        bm_fb.spawn(0, player_color(0))
        assert bm_fb._bikes[0].is_real_asset is False
        bm_fb.destroy()

        q.put(("ok",))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        if scene is not None:
            scene.destroy()
        base.destroy()


def _worker_lean_pivot_e_piloto_offscreen(q) -> None:
    """Valida contato no piso com `GeomVertexReader` em asset real e fallback, piloto e `kill()`."""
    base = _abrir_showbase_teste()
    scene = None
    try:
        from panda3d.core import GeomVertexReader
        from peer.gfx.bikes import BikeManager

        scene = ArenaScene(base, 40, 20, quality="low")
        rolls = (-42.0, -38.0, -20.0, 0.0, 20.0, 38.0, 42.0)

        for use_real in (True, False):
            bm = BikeManager(base, scene, quality="medium", use_real_asset=use_real)
            bm.spawn(0, player_color(0))
            v = bm._bikes[0]
            assert v.is_real_asset is use_real

            # 1) Nenhum vértice (moto nem piloto) atravessa z=0 para roll em [-42°, +42°]
            for roll in rolls:
                bm.apply(
                    {
                        0: Pose(
                            x=10.0,
                            y=10.0,
                            heading_deg=270.0,
                            roll_deg=roll,
                            speed=10.0,
                            alive=True,
                            turn_rate_deg_s=roll * 4.0,
                        )
                    },
                    dt=0.016,
                )
                bp_mat = v.body_pivot.getMat(v.root)
                min_z_world = float("inf")
                checked_verts = 0
                for gn_np in v.body_pivot.findAllMatches("**/+GeomNode"):
                    mat_to_root = gn_np.getMat(v.root)
                    mat_to_bp = gn_np.getMat(v.body_pivot)
                    gn = gn_np.node()
                    for i in range(gn.getNumGeoms()):
                        reader = GeomVertexReader(gn.getGeom(i).getVertexData(), "vertex")
                        while not reader.isAtEnd():
                            p_local = reader.getData3()
                            p_bp = mat_to_bp.xformPoint(p_local)
                            p_root_via_bp = bp_mat.xformPoint(p_bp)
                            p_root = mat_to_root.xformPoint(p_local)
                            assert abs(p_root_via_bp.z - p_root.z) < 1e-4
                            min_z_world = min(min_z_world, float(p_root.z))
                            checked_verts += 1
                assert checked_verts > 100
                assert min_z_world >= -1e-4, f"use_real={use_real} roll={roll} min_z={min_z_world}"
                assert min_z_world <= 0.01, f"use_real={use_real} roll={roll} flutuou={min_z_world}"

                # Piloto acompanha tronco e cabeça conforme roll e turn_rate_deg_s
                if abs(roll) > 10.0:
                    tr = v.pilot.torso_pivot.getR()
                    hr = v.pilot.head_pivot.getR()
                    hh = v.pilot.head_pivot.getH()
                    assert tr * roll > 0.0 and abs(tr) > 1.0
                    assert hr * roll < 0.0 and abs(hr) > 5.0
                    assert hh * roll < 0.0 and abs(hh) > 5.0

            # Verifica influência explícita de turn_rate_deg_s no olhar da cabeça
            bm.apply(
                {0: Pose(10.0, 10.0, 270.0, 20.0, 10.0, True, turn_rate_deg_s=0.0)},
                dt=0.016,
            )
            h_zero_rate = v.pilot.head_pivot.getH()
            bm.apply(
                {0: Pose(10.0, 10.0, 270.0, 20.0, 10.0, True, turn_rate_deg_s=300.0)},
                dt=0.016,
            )
            h_high_rate = v.pilot.head_pivot.getH()
            assert h_high_rate < h_zero_rate - 2.0

            # 2) kill() reseta pivôs do piloto e apply() não sobrescreve posição pós-kill
            bm.kill(0, "WALL")
            assert tuple(abs(c) for c in v.pilot.torso_pivot.getHpr()) < (1e-4, 1e-4, 1e-4)
            assert tuple(abs(c) for c in v.pilot.head_pivot.getHpr()) < (1e-4, 1e-4, 1e-4)
            wreck_pos = tuple(float(c) for c in v.body_pivot.getPos())
            wreck_hpr = tuple(float(c) for c in v.body_pivot.getHpr())

            for _ in range(5):
                bm.apply(
                    {
                        0: Pose(
                            x=10.5,
                            y=10.0,
                            heading_deg=270.0,
                            roll_deg=35.0,
                            speed=0.0,
                            alive=False,
                            turn_rate_deg_s=120.0,
                        )
                    },
                    dt=0.03,
                )
            for a, b in zip(v.body_pivot.getPos(), wreck_pos):
                assert abs(float(a) - b) < 1e-5
            for a, b in zip(v.body_pivot.getHpr(), wreck_hpr):
                assert abs(float(a) - b) < 1e-5
            bm.destroy()

        q.put(("ok",))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        if scene is not None:
            scene.destroy()
        base.destroy()


class TestMeshBuilderEPilotPuros(unittest.TestCase):
    def test_mesh_builder_e_pilot_nao_importam_panda3d_no_topo(self):
        for mod in ("peer.gfx.mesh_builder", "peer.gfx.pilot"):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"import sys, {mod}; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{mod}: {proc.stderr}")

    def test_smooth_mesh_builder_gera_normais_unitarias_para_fora(self):
        from peer.gfx.mesh_builder import SmoothMeshBuilder, catmull_rom_chain

        chain = catmull_rom_chain([(0.0, 0.0, 0.0), (1.0, 0.0, 0.5), (2.0, 0.0, 0.0)], subdivs=3)
        self.assertGreater(len(chain), 5)

        mb = SmoothMeshBuilder("esfera_teste")
        mb.add_ellipsoid((0.0, 0.0, 0.0), (0.2, 0.3, 0.2), segs_u=10, segs_v=6)
        self.assertGreater(len(mb._tris), 20)
        outward = 0
        for a, b, c in mb._tris:
            cx = (a[0] + b[0] + c[0]) / 3.0
            cy = (a[1] + b[1] + c[1]) / 3.0
            cz = (a[2] + b[2] + c[2]) / 3.0
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            nx = uy * vz - uz * vy
            ny = uz * vx - ux * vz
            nz = ux * vy - uy * vx
            if (nx * cx + ny * cy + nz * cz) > 0.0:
                outward += 1
        self.assertEqual(outward, len(mb._tris))


@unittest.skipUnless(gfx_mod.panda3d_disponivel(), "Panda3D indisponivel")
class TestLeanPivotPuro(unittest.TestCase):
    def test_compute_lower_envelope_xz_casco_inferior_e_fallback(self):
        from peer.gfx.bikes import compute_lower_envelope_xz

        pts = [
            (-0.15, 0.20),
            (-0.10, 0.00),
            (0.00, 0.05),  # côncavo acima da linha de contato: deve ser descartado do casco
            (0.00, 0.30),
            (0.10, 0.00),
            (0.15, 0.20),
        ]
        hull = compute_lower_envelope_xz(pts)
        self.assertEqual(hull, ((-0.15, 0.20), (-0.10, 0.00), (0.10, 0.00), (0.15, 0.20)))
        self.assertTrue(all(hull[i][0] < hull[i + 1][0] for i in range(len(hull) - 1)))

        fallback = compute_lower_envelope_xz([])
        self.assertGreaterEqual(len(fallback), 3)

    def test_compute_lean_pivot_transform_continuo_e_contato_piso(self):
        from peer.gfx.bikes import compute_lean_pivot_transform, compute_lower_envelope_xz

        env = compute_lower_envelope_xz([(-0.10, 0.0), (0.10, 0.0), (-0.16, 0.03), (0.16, 0.03)])
        hw = 0.08
        ox0, oz0 = compute_lean_pivot_transform(0.0, env, hw)
        self.assertEqual((ox0, oz0), (0.0, 0.0))

        # Continuidade em torno de roll = 0° (sem degrau na transição direita <-> esquerda)
        ox_pos, oz_pos = compute_lean_pivot_transform(0.1, env, hw)
        ox_neg, oz_neg = compute_lean_pivot_transform(-0.1, env, hw)
        self.assertLess(abs(ox_pos - ox0), 1e-4)
        self.assertLess(abs(oz_pos - oz0), 1e-3)
        self.assertAlmostEqual(ox_pos, -ox_neg, places=9)
        self.assertAlmostEqual(oz_pos, oz_neg, places=9)

        # Em [-45°, +45°], desloca para dentro da curva e mantém min_z >= 0.0 rente ao piso
        for r_deg in range(-45, 46, 5):
            ox, oz = compute_lean_pivot_transform(float(r_deg), env, hw)
            if r_deg > 0:
                self.assertGreater(ox, 0.0)
            elif r_deg < 0:
                self.assertLess(ox, 0.0)
            rad = math.radians(float(r_deg))
            min_z = min(oz - x * math.sin(rad) + z * math.cos(rad) for (x, z) in env)
            self.assertGreaterEqual(min_z, 0.0)
            self.assertLessEqual(min_z, 0.005)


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

    def test_lean_pivot_contato_piso_piloto_e_kill_offscreen(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=_worker_lean_pivot_e_piloto_offscreen, args=(q,), daemon=True)
        proc.start()
        proc.join(timeout=25.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2.0)
            self.fail("Worker offscreen de lean pivot travou")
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
