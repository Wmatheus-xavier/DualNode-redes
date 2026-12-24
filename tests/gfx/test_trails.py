"""Testes unitários dos rastros de luz (puros para RibbonBuilder e offscreen isolado para TrailManager)."""

import math
import multiprocessing
import subprocess
import sys
import time
import unittest

from peer.gfx.motion import MotionModel
from peer.gfx.palette import DIR_DELTA, DIR_HEADING, TAIL_OFFSET
from peer.gfx.scene import ArenaScene, grid_to_world
from peer.gfx.state import PHASE_PLAYING, PHASE_WAITING, BikeState, FrameState, Pose
from peer.gfx.trails import (
    INDICES_PER_SEGMENT,
    TRAIL_HEIGHT,
    TRAIL_Z_BASE,
    VERTS_PER_POINT,
    RibbonBuilder,
    TrailManager,
    emission_point_grid,
    reconstruct_cell_chains,
)


class _DummyScene:
    def __init__(self, width: int = 40, height: int = 20) -> None:
        self.width = width
        self.height = height

    def grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        return grid_to_world(gx, gy, self.width, self.height)


def _worker_trail_offscreen(q) -> None:
    """Executa validação real do TrailManager em ShowBase offscreen em processo isolado."""
    import builtins
    from direct.showbase.ShowBase import ShowBase
    from panda3d.core import loadPrcFileData

    loadPrcFileData(
        "test-trails-off",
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
        loadPrcFileData("test-trails-off-fb", "load-display p3tinydisplay")
        base = ShowBase()

    try:
        scene = ArenaScene(base, 40, 20, quality="low")
        trails = TrailManager(base, scene, quality="medium")
        trails.reset(40, 20)

        for step in range(15):
            ang = step * 0.08
            p0 = Pose(
                x=5.0 + step * 0.25,
                y=5.0 + step * step * 0.02,
                heading_deg=270.0 - ang * 20.0,
                roll_deg=-15.0,
                speed=10.0,
                alive=True,
            )
            p1 = Pose(
                x=34.0 - step * 0.25,
                y=14.0,
                heading_deg=90.0,
                roll_deg=0.0,
                speed=10.0,
                alive=(step < 8),
            )
            frame = FrameState(
                width=40,
                height=20,
                tick_ms=100,
                tick=step,
                alpha=0.5,
                phase=PHASE_PLAYING,
                countdown_s=0.0,
                bikes={
                    0: BikeState(0, (5, 5), (int(p0.x), int(p0.y)), "R", True),
                    1: BikeState(1, (34, 14), (int(p1.x), int(p1.y)), "L", step < 8),
                },
                events=[],
                my_pid=0,
                names={0: "A", 1: "B"},
                status="",
                result=None,
                confirming=False,
            )
            if step == 8:
                trails.on_eliminated(1)
            trails.update({0: p0, 1: p1}, frame)
            base.taskMgr.step()

        pts0 = trails._tracks[0].builder.point_count
        elim1 = trails._tracks[1].eliminated
        for _ in range(50):
            trails._tracks[1].update_visual_state(0.02, 1.0)
        inten1 = trails._tracks[1].intensity

        # Migração de host via rebuild_from_cells sem heads
        trails.reset(40, 20)
        trails.rebuild_from_cells({(5, 5): 0, (6, 5): 0, (7, 5): 0, (8, 5): 0})
        rebuilt_pts = trails._tracks[0].builder.point_count

        trails.destroy()
        scene.destroy()
        q.put(("ok", pts0, elim1, inten1, rebuilt_pts))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        base.destroy()


def _max_segment_turn_deg(pts: list[tuple[float, float]]) -> float:
    max_ang = 0.0
    for i in range(1, len(pts) - 1):
        v1x = pts[i][0] - pts[i - 1][0]
        v1y = pts[i][1] - pts[i - 1][1]
        v2x = pts[i + 1][0] - pts[i][0]
        v2y = pts[i + 1][1] - pts[i][1]
        m1 = math.hypot(v1x, v1y)
        m2 = math.hypot(v2x, v2y)
        if m1 > 1e-6 and m2 > 1e-6:
            dot = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (m1 * m2)))
            max_ang = max(max_ang, math.degrees(math.acos(dot)))
    return max_ang


def _worker_trail_cinematica_offscreen(q) -> None:
    """Valida TrailManager acoplado a MotionModel a 60 fps em spawn, curvas, zigue-zague, boost 2x e portal."""
    import builtins
    from direct.showbase.ShowBase import ShowBase
    from panda3d.core import loadPrcFileData

    loadPrcFileData(
        "test-trails-kin-off",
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
        loadPrcFileData("test-trails-kin-off-fb", "load-display p3tinydisplay")
        base = ShowBase()

    try:
        scene = ArenaScene(base, 40, 20, quality="low")
        trails = TrailManager(base, scene, quality="medium")
        dt = 1.0 / 60.0

        def _mf(tick, alpha, bikes, phase=PHASE_PLAYING, portals=None):
            return FrameState(
                width=40,
                height=20,
                tick_ms=100,
                tick=tick,
                alpha=alpha,
                phase=phase,
                countdown_s=0.0,
                bikes=bikes,
                events=[],
                my_pid=0,
                names={pid: f"P{pid}" for pid in bikes},
                status="",
                result=None,
                confirming=False,
                portals_used=portals or [],
            )

        # 1) Spawn nas 4 direções: sem dobra para trás e ponta sempre colada na traseira
        for d_dir in ("U", "D", "L", "R"):
            dx, dy = DIR_DELTA[d_dir]
            trails.reset(40, 20)
            mm = MotionModel(100)
            f0 = _mf(0, 0.0, {0: BikeState(0, (15, 10), (15, 10), d_dir, True)}, phase=PHASE_WAITING)
            mm.reset(f0)
            p0 = mm.update(f0, 0.0)
            trails.update(p0, f0)
            for k in range(1, 7):
                f = _mf(1, k / 6.0, {0: BikeState(0, (15, 10), (15 + dx, 10 + dy), d_dir, True)})
                poses = mm.update(f, dt)
                trails.update(poses, f)
                tip_exp = scene.grid_to_world(*emission_point_grid(poses[0]))
                tip_act = trails._tracks[0].builder.last_point
                assert tip_act is not None
                assert math.hypot(tip_act[0] - tip_exp[0], tip_act[1] - tip_exp[1]) < 1e-4

            pts = trails._tracks[0].builder.points
            assert len(pts) >= 2
            rad = math.radians(float(DIR_HEADING[d_dir]))
            fwd_w = (-math.sin(rad), math.cos(rad))
            for a_pt, b_pt in zip(pts, pts[1:]):
                assert (b_pt[0] - a_pt[0]) * fwd_w[0] + (b_pt[1] - a_pt[1]) * fwd_w[1] > 0.0

        # 2) Curva simples, zigue-zague e boost 2x a 60 fps
        cenarios = [
            (
                "curva",
                [(1, (8, 10), (9, 10), "R"), (2, (9, 10), (9, 11), "D")]
                + [(3 + i, (9, 11 + i), (9, 12 + i), "D") for i in range(4)],
            ),
            (
                "zigzag",
                [
                    (1, (4, 5), (5, 5), "R"),
                    (2, (5, 5), (5, 6), "D"),
                    (3, (5, 6), (6, 6), "R"),
                    (4, (6, 6), (6, 7), "D"),
                    (5, (6, 7), (5, 7), "L"),
                    (6, (5, 7), (5, 6), "U"),
                ],
            ),
            (
                "boost2x",
                [(1, (10, 8), (12, 8), "R"), (2, (12, 8), (12, 10), "D")]
                + [(3 + i, (12, 10 + 2 * i), (12, 12 + 2 * i), "D") for i in range(3)],
            ),
        ]
        for cname, steps in cenarios:
            trails.reset(40, 20)
            mm = MotionModel(100)
            c_ini = steps[0][1]
            d_ini = steps[0][3]
            mm.reset(_mf(0, 0.0, {0: BikeState(0, c_ini, c_ini, d_ini, True)}, phase=PHASE_WAITING))
            for tick, cp, cc, d in steps:
                for k in range(1, 7):
                    f = _mf(tick, k / 6.0, {0: BikeState(0, cp, cc, d, True)})
                    poses = mm.update(f, dt)
                    trails.update(poses, f)
                    tip_exp = scene.grid_to_world(*emission_point_grid(poses[0]))
                    tip_act = trails._tracks[0].builder.last_point
                    assert math.hypot(tip_act[0] - tip_exp[0], tip_act[1] - tip_exp[1]) < 1e-4, cname
            max_ang = _max_segment_turn_deg(trails._tracks[0].builder.points)
            assert max_ang < 24.0, f"{cname} quina abrupta: {max_ang}"

        # 3) Portal (pose.discontinuous = True): corte limpo sem triângulo cruzando a arena
        trails.reset(40, 20)
        mm = MotionModel(100)
        mm.reset(_mf(0, 0.0, {0: BikeState(0, (5, 5), (5, 5), "R", True)}, phase=PHASE_WAITING))
        for k in range(1, 7):
            f = _mf(1, k / 6.0, {0: BikeState(0, (5, 5), (6, 5), "R", True)})
            trails.update(mm.update(f, dt), f)
        pts_antes = trails._tracks[0].builder.point_count
        assert pts_antes >= 2

        for k in range(1, 7):
            f_port = _mf(
                2,
                k / 6.0,
                {0: BikeState(0, (6, 5), (34, 15), "L", True)},
                portals=[(0, 6.0, 5.0, 34.0, 15.0)],
            )
            poses_p = mm.update(f_port, dt)
            trails.update(poses_p, f_port)
            tip_exp = scene.grid_to_world(*emission_point_grid(poses_p[0]))
            tip_act = trails._tracks[0].builder.last_point
            assert math.hypot(tip_act[0] - tip_exp[0], tip_act[1] - tip_exp[1]) < 1e-4

        for k in range(1, 7):
            f_post = _mf(3, k / 6.0, {0: BikeState(0, (34, 15), (33, 15), "L", True)})
            poses_post = mm.update(f_post, dt)
            trails.update(poses_post, f_post)

        b = trails._tracks[0].builder
        assert len(b._polylines) == 2
        split_pt = b._polylines[1]
        for k in range(0, len(b.indices), 3):
            tri = b.indices[k : k + 3]
            pt_indices = [idx // VERTS_PER_POINT for idx in tri]
            lados = {0 if pi < split_pt else 1 for pi in pt_indices}
            assert len(lados) == 1, f"Triângulo ligou antes/depois do portal: {pt_indices}"

        trails.destroy()
        scene.destroy()
        q.put(("ok",))
    except Exception as exc:
        q.put(("err", repr(exc)))
    finally:
        base.destroy()


class TestRibbonBuilderPuro(unittest.TestCase):
    def test_modulo_trails_nao_importa_panda3d(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.trails; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_ordem_vertices_indices_e_degrade_vertical(self):
        b = RibbonBuilder(color=(0.0, 0.9, 1.0), base_half_width=0.1)
        b.push_point(0.0, 0.0)
        b.push_point(2.0, 0.0)

        self.assertEqual(b.point_count, 2)
        self.assertEqual(b.vertex_count, 2 * VERTS_PER_POINT)
        self.assertEqual(len(b.indices), INDICES_PER_SEGMENT)
        self.assertEqual(b.triangle_count, INDICES_PER_SEGMENT // 3)

        verts = b.vertices
        for idx in b.indices:
            self.assertGreaterEqual(idx, 0)
            self.assertLess(idx, b.vertex_count)

        self.assertAlmostEqual(verts[0][1], -0.1, places=5)
        self.assertAlmostEqual(verts[1][1], 0.1, places=5)
        self.assertAlmostEqual(verts[0][2], TRAIL_Z_BASE, places=5)

        base_v = verts[2]
        mid_v = verts[3]
        top_v = verts[4]
        self.assertAlmostEqual(base_v[2], TRAIL_Z_BASE, places=5)
        self.assertAlmostEqual(top_v[2], TRAIL_Z_BASE + TRAIL_HEIGHT, places=5)
        self.assertGreater(base_v[3], 0.4)
        self.assertAlmostEqual(base_v[6], 1.0, places=5)
        self.assertGreaterEqual(mid_v[6], 0.45)
        self.assertLessEqual(mid_v[6], 0.65)
        self.assertGreaterEqual(top_v[6], 0.85)
        self.assertAlmostEqual(top_v[8], 1.0, places=5)

        p0, p1, p2 = verts[0][:2], verts[5][:2], verts[6][:2]
        cross_z = (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])
        self.assertGreater(cross_z, 0.0)

    def test_fusao_de_segmentos_colineares_e_crescimento_incremental(self):
        b = RibbonBuilder(color=(1.0, 0.7, 0.0))
        b.push_point(0.0, 0.0)
        b.push_point(0.2, 0.0)
        b.clear_dirty()

        for i in range(2, 62):
            b.push_point(i * 0.2, 0.0)

        self.assertEqual(b.point_count, 2)
        self.assertEqual(b.triangle_count, 6)
        pt_start, pt_end, idx_start, idx_reset = b.dirty_range()
        self.assertFalse(idx_reset)
        self.assertEqual(idx_start, len(b.indices))
        self.assertEqual(pt_start, 0)
        self.assertEqual(pt_end, 2)
        self.assertAlmostEqual(b.points[-1][0], 61 * 0.2, places=5)

    def test_curva_suave_gera_subsegmentos_e_volta_a_fundir_em_reta(self):
        b = RibbonBuilder()
        for i in range(10):
            b.push_point(i * 0.25, 0.0)
        self.assertEqual(b.point_count, 2)

        b.clear_dirty()
        cx, cy, r = 2.25, 2.0, 2.0
        for step in range(1, 13):
            ang = -math.pi * 0.5 + (step / 12.0) * (math.pi * 0.5)
            b.push_point(cx + math.cos(ang) * r, cy + math.sin(ang) * r)

        curva_pts = b.point_count
        self.assertGreater(curva_pts, 6)

        b.clear_dirty()
        last_x, last_y = b.points[-1]
        for step in range(1, 20):
            b.push_point(last_x, last_y + step * 0.25)

        self.assertEqual(b.point_count, curva_pts + 1)

    def test_multiplas_polilinhas_nao_criam_triangulos_conectando_trechos(self):
        b = RibbonBuilder()
        b.push_polyline([(0.0, 0.0), (5.0, 0.0)])
        tris_antes = b.triangle_count
        b.push_polyline([(10.0, 10.0), (15.0, 10.0)])

        self.assertEqual(b.point_count, 4)
        self.assertEqual(b.triangle_count, tris_antes * 2)
        for k in range(0, len(b.indices), 3):
            tri = b.indices[k : k + 3]
            grupos = {idx // (2 * VERTS_PER_POINT) for idx in tri}
            self.assertEqual(len(grupos), 1)

    def test_quatro_trilhas_2000_pontos_rapido(self):
        builders = [RibbonBuilder() for _ in range(4)]
        t0 = time.monotonic()
        for b_idx, b in enumerate(builders):
            for i in range(2000):
                ang = i * 0.15
                rad = 2.0 + i * 0.01 + b_idx * 0.5
                b.push_point(math.cos(ang) * rad, math.sin(ang) * rad)
                b.clear_dirty()
        dur = time.monotonic() - t0
        for b in builders:
            self.assertEqual(b.point_count, 2000)
        self.assertLess(dur, 1.0)

    def test_emissao_pose_coincide_com_traseira_para_todas_direcoes(self):
        casos = [
            ("U", 0.0, (5.0, 5.0 + TAIL_OFFSET), (0.0, -TAIL_OFFSET)),
            ("D", 180.0, (5.0, 5.0 - TAIL_OFFSET), (0.0, TAIL_OFFSET)),
            ("L", 90.0, (5.0 + TAIL_OFFSET, 5.0), (TAIL_OFFSET, 0.0)),
            ("R", 270.0, (5.0 - TAIL_OFFSET, 5.0), (-TAIL_OFFSET, 0.0)),
        ]
        scene = _DummyScene(40, 20)
        cx_w, cy_w = scene.grid_to_world(5.0, 5.0)
        for direcao, heading, esp_grid, esp_world_delta in casos:
            with self.subTest(direcao=direcao):
                pose = Pose(x=5.0, y=5.0, heading_deg=heading, roll_deg=0.0, speed=10.0, alive=True)
                gx, gy = emission_point_grid(pose)
                self.assertAlmostEqual(gx, esp_grid[0], places=6)
                self.assertAlmostEqual(gy, esp_grid[1], places=6)
                wx, wy = scene.grid_to_world(gx, gy)
                self.assertAlmostEqual(wx - cx_w, esp_world_delta[0], places=6)
                self.assertAlmostEqual(wy - cy_w, esp_world_delta[1], places=6)

    def test_ribbon_motion_model_60fps_curva_zigue_zague_boost_e_portal(self):
        """Alimenta RibbonBuilder.push_arc_point com MotionModel a 60 fps em curva, zigue-zague, boost e portal."""
        dt = 1.0 / 60.0

        def _mf(tick, alpha, bikes, phase=PHASE_PLAYING, portals=None):
            return FrameState(
                width=40,
                height=20,
                tick_ms=100,
                tick=tick,
                alpha=alpha,
                phase=phase,
                countdown_s=0.0,
                bikes=bikes,
                events=[],
                my_pid=0,
                names={0: "A"},
                status="",
                result=None,
                confirming=False,
                portals_used=portals or [],
            )

        cenarios = [
            (
                "curva",
                [(1, (10, 10), (11, 10), "R"), (2, (11, 10), (11, 11), "D")]
                + [(3 + i, (11, 11 + i), (11, 12 + i), "D") for i in range(4)],
            ),
            (
                "zigzag",
                [
                    (1, (4, 5), (5, 5), "R"),
                    (2, (5, 5), (5, 6), "D"),
                    (3, (5, 6), (6, 6), "R"),
                    (4, (6, 6), (6, 7), "D"),
                    (5, (6, 7), (5, 7), "L"),
                    (6, (5, 7), (5, 6), "U"),
                ],
            ),
            (
                "boost2x",
                [(1, (10, 8), (12, 8), "R"), (2, (12, 8), (12, 10), "D")]
                + [(3 + i, (12, 10 + 2 * i), (12, 12 + 2 * i), "D") for i in range(3)],
            ),
        ]
        for cname, steps in cenarios:
            with self.subTest(cenario=cname):
                mm = MotionModel(100)
                c0 = steps[0][1]
                d0 = steps[0][3]
                mm.reset(_mf(0, 0.0, {0: BikeState(0, c0, c0, d0, True)}, phase=PHASE_WAITING))
                rb = RibbonBuilder()
                for tick, cp, cc, d in steps:
                    for k in range(1, 7):
                        p = mm.update(_mf(tick, k / 6.0, {0: BikeState(0, cp, cc, d, True)}), dt)[0]
                        tx, ty = emission_point_grid(p)
                        wx, wy = grid_to_world(tx, ty, 40, 20)
                        rad = math.radians(p.heading_deg)
                        rb.push_arc_point(wx, wy, dir_xy=(-math.sin(rad), math.cos(rad)))
                        self.assertIsNotNone(rb.last_point)
                        self.assertLess(math.hypot(rb.last_point[0] - wx, rb.last_point[1] - wy), 1e-4)
                self.assertLess(_max_segment_turn_deg(rb.points), 24.0)

        # Portal com pose.discontinuous=True: corta polilinha sem triângulos cruzando o salto
        mm = MotionModel(100)
        mm.reset(_mf(0, 0.0, {0: BikeState(0, (5, 5), (5, 5), "R", True)}, phase=PHASE_WAITING))
        rb = RibbonBuilder()
        for k in range(1, 7):
            p = mm.update(_mf(1, k / 6.0, {0: BikeState(0, (5, 5), (6, 5), "R", True)}), dt)[0]
            wx, wy = grid_to_world(*emission_point_grid(p), 40, 20)
            rad = math.radians(p.heading_deg)
            rb.push_arc_point(wx, wy, dir_xy=(-math.sin(rad), math.cos(rad)))

        for tick, cp, cc, d, ports in (
            (2, (6, 5), (35, 14), "L", [(0, 6.0, 5.0, 35.0, 14.0)]),
            (3, (35, 14), (34, 14), "L", []),
        ):
            for k in range(1, 7):
                p = mm.update(_mf(tick, k / 6.0, {0: BikeState(0, cp, cc, d, True)}, portals=ports), dt)[0]
                if p.discontinuous:
                    rb.start_polyline()
                wx, wy = grid_to_world(*emission_point_grid(p), 40, 20)
                rad = math.radians(p.heading_deg)
                rb.push_arc_point(wx, wy, dir_xy=(-math.sin(rad), math.cos(rad)))
                self.assertLess(math.hypot(rb.last_point[0] - wx, rb.last_point[1] - wy), 1e-4)

        self.assertEqual(len(rb._polylines), 2)
        split_pt = rb._polylines[1]
        for k in range(0, len(rb.indices), 3):
            tri = rb.indices[k : k + 3]
            lados = {0 if (idx // VERTS_PER_POINT) < split_pt else 1 for idx in tri}
            self.assertEqual(len(lados), 1)


class TestReconstructCellChains(unittest.TestCase):
    def test_caminho_em_l_com_head_conhecido(self):
        cells = {(5, 5), (6, 5), (7, 5), (7, 6), (7, 7)}
        chains = reconstruct_cell_chains(cells, head=(7, 7))
        self.assertEqual(len(chains), 1)
        self.assertEqual(chains[0], [(5, 5), (6, 5), (7, 5), (7, 6), (7, 7)])

    def test_trechos_paralelos_adjacentes_preservam_todas_celulas_sem_atalho_falso(self):
        cells = {
            (5, 5), (6, 5), (7, 5), (8, 5),
            (8, 6), (7, 6), (6, 6), (5, 6),
        }
        chains = reconstruct_cell_chains(cells, head=(5, 6), head_dir="L")
        visitadas = [c for ch in chains for c in ch]
        self.assertEqual(set(visitadas), cells)
        self.assertEqual(len(visitadas), len(cells))
        for ch in chains:
            for i in range(1, len(ch)):
                dist = abs(ch[i][0] - ch[i - 1][0]) + abs(ch[i][1] - ch[i - 1][1])
                self.assertEqual(dist, 1)

    def test_last_polyline_endpoints_usa_ultima_cadeia_em_multiplas_polilinhas(self):
        rb = RibbonBuilder()
        rb.push_polyline([(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)])
        rb.push_polyline([(10.0, 5.0), (11.0, 5.0), (12.0, 5.0)])
        self.assertEqual(rb.last_polyline_endpoints(), ((10.0, 5.0), (12.0, 5.0)))
        rb.reverse_current_polyline()
        self.assertEqual(rb.last_polyline_endpoints(), ((12.0, 5.0), (10.0, 5.0)))

    def test_tip_u_reflete_comprimento_ativo_em_polilinha_unica(self):
        rb = RibbonBuilder()
        self.assertLess(rb.tip_u, 0.0)
        rb.push_point(0.0, 0.0)
        rb.push_point(3.5, 0.0)
        self.assertAlmostEqual(rb.tip_u, 3.5, places=5)
        rb.push_polyline([(10.0, 0.0), (12.0, 0.0)])
        self.assertLess(rb.tip_u, 0.0)


class TestTrailManagerOffscreen(unittest.TestCase):
    def test_ciclo_completo_com_panda3d_offscreen_isolado(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=_worker_trail_offscreen, args=(q,))
        proc.start()
        proc.join(timeout=20.0)
        self.assertEqual(proc.exitcode, 0)
        res = q.get(timeout=5.0)
        self.assertEqual(res[0], "ok")
        _, pts0, elim1, inten1, rebuilt_pts = res
        self.assertGreater(pts0, 2)
        self.assertTrue(elim1)
        self.assertAlmostEqual(inten1, 0.50, places=2)
        self.assertEqual(rebuilt_pts, 2)

    def test_trail_manager_curva_zigue_zague_boost_spawn_e_portal(self):
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=_worker_trail_cinematica_offscreen, args=(q,))
        proc.start()
        proc.join(timeout=20.0)
        self.assertEqual(proc.exitcode, 0)
        res = q.get(timeout=5.0)
        self.assertEqual(res[0], "ok", msg=str(res))


if __name__ == "__main__":
    unittest.main()
