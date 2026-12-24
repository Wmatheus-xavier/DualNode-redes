"""Testes puros de enquadramento, modos e shake de `peer/gfx/camera.py`."""

import math
import subprocess
import sys
import unittest

from peer.gfx.camera import (
    CHASE_DEFAULT_BACK,
    CHASE_MAX_BACK,
    CHASE_MAX_PITCH_DEG,
    CHASE_MAX_ROLL_DEG,
    CHASE_MIN_BACK,
    CHASE_MIN_PITCH_DEG,
    FP_EYE_FWD,
    FP_EYE_Z,
    FP_MAX_PITCH_DEG,
    FP_MAX_ROLL_DEG,
    FP_MAX_YAW_DEG,
    FP_MIN_PITCH_DEG,
    FP_NEAR_CLIP,
    HUD_SAFE_NDC,
    MAX_SHAKE_OFFSET,
    MAX_SHAKE_ROLL_DEG,
    CameraRig,
    compute_chase_pose,
    compute_chase_zoom_height,
    compute_cinematic_pose,
    compute_first_person_pose,
    compute_overview_framing,
    compute_parallax_offset,
    compute_shake_offset,
    heading_to_forward_xy,
    project_point_ndc,
)
from peer.gfx.motion import MotionModel
from peer.gfx.scene import grid_to_world
from peer.gfx.state import (
    EVENT_RESET,
    PHASE_COUNTDOWN,
    PHASE_ENDED,
    PHASE_PLAYING,
    PHASE_WAITING,
    BikeState,
    FrameState,
    GfxEvent,
    Pose,
)


class _FakeCamLens:
    def __init__(self, aspect: float = 16.0 / 9.0):
        self.aspect = aspect
        self.min_fov = 42.0
        self.near = 1.0

    def getAspectRatio(self):
        return self.aspect

    def setAspectRatio(self, aspect: float):
        self.aspect = aspect

    def setMinFov(self, fov: float):
        self.min_fov = fov

    def getNear(self):
        return self.near

    def setNear(self, near: float):
        self.near = float(near)


class _FakeCameraNode:
    def __init__(self):
        self.pos = (0.0, 0.0, 0.0)
        self.look_at = (0.0, 0.0, 0.0)
        self.roll = 0.0

    def setPos(self, x, y, z):
        self.pos = (float(x), float(y), float(z))

    def lookAt(self, x, y, z):
        self.look_at = (float(x), float(y), float(z))

    def setR(self, r):
        self.roll = float(r)


class _FakeBase:
    def __init__(self, aspect: float = 16.0 / 9.0):
        self.aspect = aspect
        self.camLens = _FakeCamLens(aspect)
        self.camera = _FakeCameraNode()

    def getAspectRatio(self):
        return self.aspect


class _FakeScene:
    def __init__(self, width: int = 40, height: int = 20, wall_height: float = 1.5):
        self.width = width
        self.height = height
        self.wall_height = wall_height

    def grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        return grid_to_world(gx, gy, self.width, self.height)

    def bounds(self) -> tuple[float, float, float, float, float]:
        return (-self.width / 2.0, self.width / 2.0, -self.height / 2.0, self.height / 2.0, self.wall_height)


def _make_frame(
    *,
    width: int = 40,
    height: int = 20,
    tick: int = 1,
    phase: str = PHASE_PLAYING,
    countdown_s: float = 0.0,
    bikes: dict[int, BikeState] | None = None,
    events: list[GfxEvent] | None = None,
    my_pid: int | None = 0,
    result: dict | None = None,
) -> FrameState:
    if bikes is None:
        bikes = {
            0: BikeState(0, (5, 5), (6, 5), "R", True),
            1: BikeState(1, (34, 14), (33, 14), "L", True),
            2: BikeState(2, (20, 1), (20, 2), "D", True),
        }
    return FrameState(
        width=width,
        height=height,
        tick_ms=100,
        tick=tick,
        alpha=0.5,
        phase=phase,
        countdown_s=countdown_s,
        bikes=bikes,
        events=events or [],
        my_pid=my_pid,
        names={0: "Alice", 1: "Bob", 2: "Carol"},
        status="",
        result=result,
        confirming=False,
        cells={},
    )


class TestCameraPureza(unittest.TestCase):
    def test_nao_importa_panda3d(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.camera; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            check=False,
        )
        self.assertEqual(proc.returncode, 0)


class TestOverviewFraming(unittest.TestCase):
    def test_enquadra_todos_os_cantos_sem_sobrepor_hud_em_varias_proporcoes(self):
        arenas = [
            (40, 20, 1.5),
            (80, 40, 1.5),
            (20, 20, 1.5),
            (20, 40, 1.5),
            (12, 12, 1.5),
        ]
        aspects = {
            "4:3": 4.0 / 3.0,
            "16:9": 16.0 / 9.0,
            "21:9": 21.0 / 9.0,
        }
        for w, h, wh in arenas:
            bounds = (-w / 2.0, w / 2.0, -h / 2.0, h / 2.0, wh)
            corners = [
                (x, y, z)
                for x in (bounds[0], bounds[1])
                for y in (bounds[2], bounds[3])
                for z in (0.0, bounds[4])
            ]
            for label, asp in aspects.items():
                with self.subTest(arena=f"{w}x{h}", aspect=label):
                    cam_pos, look_target = compute_overview_framing(bounds, asp)
                    ndcs = [project_point_ndc(c, cam_pos, look_target, asp) for c in corners]
                    for nx, ny, depth in ndcs:
                        self.assertGreater(depth, 1.0)
                        self.assertGreaterEqual(nx, HUD_SAFE_NDC[0] - 1e-4)
                        self.assertLessEqual(nx, HUD_SAFE_NDC[1] + 1e-4)
                        self.assertGreaterEqual(ny, HUD_SAFE_NDC[2] - 1e-4)
                        self.assertLessEqual(ny, HUD_SAFE_NDC[3] + 1e-4)
                        # Garante margem explícita em relação às faixas reservadas do HUD (>= 0.68 e <= -0.82)
                        self.assertLess(ny, 0.68)
                        self.assertGreater(ny, -0.82)

    def test_parallax_mantem_arena_fora_do_hud(self):
        bounds = (-20.0, 20.0, -10.0, 10.0, 1.5)
        corners = [
            (x, y, z)
            for x in (bounds[0], bounds[1])
            for y in (bounds[2], bounds[3])
            for z in (0.0, bounds[4])
        ]
        for asp in (4.0 / 3.0, 16.0 / 9.0, 21.0 / 9.0):
            base_pos, base_tgt = compute_overview_framing(bounds, asp)
            for fx, fy in ((-20.0, -10.0), (20.0, 10.0), (-20.0, 10.0), (20.0, -10.0)):
                px, py = compute_parallax_offset((fx, fy), bounds)
                cam_pos = (base_pos[0] + px, base_pos[1] + py, base_pos[2])
                tgt = (base_tgt[0] + px * 0.65, base_tgt[1] + py * 0.65, base_tgt[2])
                for c in corners:
                    nx, ny, _ = project_point_ndc(c, cam_pos, tgt, asp)
                    self.assertLess(abs(nx), 0.96)
                    self.assertLess(ny, 0.68)
                    self.assertGreater(ny, -0.82)


class TestChaseCinematicEShake(unittest.TestCase):
    def test_heading_para_vetor_mundo(self):
        self.assertAlmostEqual(heading_to_forward_xy(0.0)[0], 0.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(0.0)[1], 1.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(90.0)[0], -1.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(90.0)[1], 0.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(180.0)[0], 0.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(180.0)[1], -1.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(270.0)[0], 1.0, places=5)
        self.assertAlmostEqual(heading_to_forward_xy(270.0)[1], 0.0, places=5)

    def test_chase_fica_atras_da_moto_e_olha_a_frente(self):
        bounds = (-20.0, 20.0, -10.0, 10.0, 1.5)
        # Moto indo para a direita (H=270, +X) em (0, 0)
        cam_pos, tgt = compute_chase_pose((0.0, 0.0), 270.0, bounds)
        self.assertLess(cam_pos[0], 0.0)
        self.assertGreater(tgt[0], 0.0)
        self.assertGreater(cam_pos[2], 0.4)
        self.assertLess(cam_pos[2], 1.5)

    def test_cinematic_converge_exatamente_para_overview(self):
        bounds = (-20.0, 20.0, -10.0, 10.0, 1.5)
        ov_pos, ov_tgt = compute_overview_framing(bounds, 16.0 / 9.0)
        end_pos, end_tgt = compute_cinematic_pose(bounds, 16.0 / 9.0, 1.0)
        for a, b in zip(ov_pos, end_pos):
            self.assertAlmostEqual(a, b, places=4)
        for a, b in zip(ov_tgt, end_tgt):
            self.assertAlmostEqual(a, b, places=4)

    def test_shake_respeita_limite_maximo(self):
        for t in (0.0, 0.05, 0.13, 0.77, 1.23):
            (dx, dy, dz), roll = compute_shake_offset(10.0, t)
            self.assertLessEqual(abs(dx), MAX_SHAKE_OFFSET + 1e-6)
            self.assertLessEqual(abs(dy), MAX_SHAKE_OFFSET + 1e-6)
            self.assertLessEqual(abs(dz), MAX_SHAKE_OFFSET + 1e-6)
            self.assertLessEqual(abs(roll), MAX_SHAKE_ROLL_DEG + 1e-6)


class TestCameraRigStateMachine(unittest.TestCase):
    def test_countdown_entra_em_cinematic_e_retorna_para_chase(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)
        self.assertEqual(rig.mode, "CHASE")

        f_cd = _make_frame(tick=0, phase=PHASE_COUNTDOWN, countdown_s=2.5, events=[GfxEvent(EVENT_RESET, 0)])
        rig.update(0.016, f_cd, {})
        self.assertEqual(rig.mode, "CINEMATIC")

        f_play = _make_frame(tick=1, phase=PHASE_PLAYING, countdown_s=0.0)
        rig.update(0.016, f_play, {})
        self.assertEqual(rig.mode, "CHASE")

    def test_cycle_mode_e_redimensionamento(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)
        self.assertEqual(rig.mode, "CHASE")
        # Tecla C alterna para OVERVIEW e volta para CHASE
        self.assertEqual(rig.cycle_mode(), "OVERVIEW")
        f_play = _make_frame(tick=1, phase=PHASE_PLAYING)
        poses = {0: Pose(6.0, 5.0, 270.0, 0.0, 10.0, True)}
        rig.update(0.016, f_play, poses)
        pos_16_9 = base.camera.pos

        # Redimensionar para 4:3 em OVERVIEW afasta a câmera para manter a arena 40x20 inteira
        base.aspect = 4.0 / 3.0
        for _ in range(40):
            rig.update(0.03, f_play, poses)
        pos_4_3 = base.camera.pos
        self.assertGreater(pos_4_3[2], pos_16_9[2] + 3.0)
        self.assertAlmostEqual(base.camLens.aspect, 4.0 / 3.0, places=3)

        self.assertEqual(rig.cycle_mode(), "CHASE")
        rig.update(0.05, f_play, poses)

    def test_eliminacao_entra_em_spectate_tab_alterna_e_fim_foca_vencedor(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)

        f1 = _make_frame(tick=5, phase=PHASE_PLAYING)
        rig.update(0.016, f1, {})

        # Jogador 0 morre; 1 e 2 continuam vivos
        bikes_dead = {
            0: BikeState(0, (6, 5), (6, 5), "R", False, "TRAIL"),
            1: BikeState(1, (33, 14), (32, 14), "L", True),
            2: BikeState(2, (20, 2), (20, 3), "D", True),
        }
        f2 = _make_frame(tick=6, phase=PHASE_PLAYING, bikes=bikes_dead)
        rig.update(0.016, f2, {})
        self.assertEqual(rig.mode, "SPECTATE")
        primeiro = rig._spectate_pid
        self.assertIn(primeiro, (1, 2))

        segundo = rig.next_spectate_target(f2)
        self.assertIn(segundo, (1, 2))
        self.assertNotEqual(primeiro, segundo)

        # Fim de partida: close no vencedor (pid 1)
        bikes_end = {
            0: BikeState(0, (6, 5), (6, 5), "R", False, "TRAIL"),
            1: BikeState(1, (32, 14), (31, 14), "L", True),
            2: BikeState(2, (20, 3), (20, 3), "D", False, "WALL"),
        }
        f_end = _make_frame(
            tick=10,
            phase=PHASE_ENDED,
            bikes=bikes_end,
            result={"result": "WIN", "winner": 1},
        )
        poses_end = {1: Pose(31.0, 14.0, 90.0, 0.0, 10.0, True)}
        for _ in range(30):
            rig.update(0.05, f_end, poses_end)
        wx, wy = scene.grid_to_world(31.0, 14.0)
        self.assertAlmostEqual(base.camera.look_at[0], wx, delta=0.5)
        self.assertAlmostEqual(base.camera.look_at[1], wy, delta=0.5)

    def test_shake_decai_rapidamente(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)
        rig.shake(5.0)
        self.assertLessEqual(rig._shake_trauma, 1.0)
        f = _make_frame(tick=1, phase=PHASE_PLAYING)
        for _ in range(30):
            rig.update(0.02, f, {})
        self.assertLess(rig._shake_trauma, 0.02)


class TestCameraChaseMotionIntegration(unittest.TestCase):
    @staticmethod
    def _angle_diff(a: float, b: float) -> float:
        return ((a - b + 180.0) % 360.0) - 180.0

    def test_chase_segue_motion_model_com_atraso_suave_roll_anti_enjoo_e_snap_portal(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)
        mm = MotionModel(100)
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
                names={0: "Alice"},
                status="",
                result=None,
                confirming=False,
                cells={},
                portals_used=portals or [],
            )

        f0 = _mf(0, 0.0, {0: BikeState(0, (5, 10), (5, 10), "R", True)}, phase=PHASE_WAITING)
        mm.reset(f0)

        # 1) Curva simples R -> D + 6 ciclos retos na saída a 60 fps
        steps_curva = [
            (1, (5, 10), (6, 10), "R"),
            (2, (6, 10), (7, 10), "R"),
            (3, (7, 10), (7, 11), "D"),
        ] + [(4 + i, (7, 11 + i), (7, 12 + i), "D") for i in range(6)]

        lags = []
        rolls = []
        for tick, cp, cc, d in steps_curva:
            for k in range(1, 7):
                f = _mf(tick, k / 6.0, {0: BikeState(0, cp, cc, d, True)})
                poses = mm.update(f, dt)
                rig.update(dt, f, poses)
                p = poses[0]
                lag = abs(self._angle_diff(p.heading_deg, rig._smooth_heading))
                lags.append(lag)
                rolls.append(base.camera.roll)
                self.assertLessEqual(abs(base.camera.roll), CHASE_MAX_ROLL_DEG + 1e-6)

        # Acompanha com leve atraso angular na curva e alcança na reta de saída
        self.assertGreater(max(lags), 10.0)
        self.assertLess(lags[-1], 3.0)
        # Rolagem anti-enjoo presente, porém suave e limitada a <= CHASE_MAX_ROLL_DEG
        self.assertGreater(max(abs(r) for r in rolls), 1.5)
        for ra, rb in zip(rolls, rolls[1:]):
            self.assertLessEqual(abs(rb - ra), 0.6)

        # 2) Zigue-zague R -> D -> R -> D: rolagem suave sem oscilações bruscas
        steps_zz = [
            (10, (7, 17), (8, 17), "R"),
            (11, (8, 17), (8, 18), "D"),
            (12, (8, 18), (9, 18), "R"),
            (13, (9, 18), (9, 19), "D"),
        ]
        prev_r = rolls[-1]
        zz_rolls = []
        for tick, cp, cc, d in steps_zz:
            for k in range(1, 7):
                f = _mf(tick, k / 6.0, {0: BikeState(0, cp, cc, d, True)})
                poses = mm.update(f, dt)
                rig.update(dt, f, poses)
                self.assertLessEqual(abs(base.camera.roll), CHASE_MAX_ROLL_DEG + 1e-6)
                self.assertLessEqual(abs(base.camera.roll - prev_r), 0.6)
                zz_rolls.append(base.camera.roll)
                prev_r = base.camera.roll
        self.assertGreater(max(abs(r) for r in zz_rolls), 0.3)

        # 3) Portal (pose.discontinuous=True): snap imediato (< 1e-4) sem interpolar através da arena
        f_port = _mf(
            14,
            1.0 / 6.0,
            {0: BikeState(0, (9, 19), (35, 3), "L", True)},
            portals=[(0, 9.0, 19.0, 35.0, 3.0)],
        )
        poses_port = mm.update(f_port, dt)
        self.assertTrue(poses_port[0].discontinuous)
        rig.update(dt, f_port, poses_port)

        exp_pos, exp_tgt = compute_chase_pose(
            scene.grid_to_world(poses_port[0].x, poses_port[0].y),
            poses_port[0].heading_deg,
            scene.bounds(),
        )
        for a, b in zip(base.camera.pos, exp_pos):
            self.assertLess(abs(a - b), 1e-4)
        for a, b in zip(base.camera.look_at, exp_tgt):
            self.assertLess(abs(a - b), 1e-4)
        self.assertLess(abs(base.camera.roll), 1e-4)


class TestFirstPersonZoomEMouseLook(unittest.TestCase):
    def test_first_person_toggle_near_clip_olho_inclinado_e_morte(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)

        self.assertEqual(rig.toggle_first_person(), "FIRST_PERSON")
        f_play = _make_frame(tick=2, phase=PHASE_PLAYING)
        wx, wy = scene.grid_to_world(6.0, 5.0)
        poses = {0: Pose(6.0, 5.0, 270.0, 38.0, 12.0, True)}
        rig.update(0.016, f_play, poses)

        self.assertAlmostEqual(base.camLens.near, FP_NEAR_CLIP, places=4)
        self.assertGreater(base.camera.pos[0], wx + FP_EYE_FWD - 0.05)
        self.assertGreater(base.camera.pos[2], FP_EYE_Z - 0.15)
        self.assertLessEqual(abs(base.camera.roll), FP_MAX_ROLL_DEG + 1e-6)

        # Sair para CHASE restaura near plane padrão
        self.assertEqual(rig.toggle_first_person(), "CHASE")
        rig.update(0.016, f_play, poses)
        self.assertAlmostEqual(base.camLens.near, 1.0, places=4)

        # Morte em FIRST_PERSON transiciona para SPECTATE
        rig.toggle_first_person()
        f_dead = _make_frame(
            tick=3,
            phase=PHASE_PLAYING,
            bikes={
                0: BikeState(0, (6, 5), (6, 5), "R", False, "WALL"),
                1: BikeState(1, (34, 14), (33, 14), "L", True),
            },
        )
        rig.update(0.016, f_dead, poses)
        self.assertEqual(rig.mode, "SPECTATE")

    def test_first_person_pose_limita_yaw_e_pitch(self):
        pos0, tgt0 = compute_first_person_pose((0.0, 0.0), 0.0, 0.0, 0.0, 0.0)
        self.assertAlmostEqual(pos0[1], FP_EYE_FWD, places=5)
        self.assertAlmostEqual(pos0[2], FP_EYE_Z, places=5)
        self.assertGreater(tgt0[1], pos0[1] + 5.0)

        _, tgt_yaw = compute_first_person_pose((0.0, 0.0), 0.0, 0.0, 220.0, 90.0)
        self.assertLessEqual(tgt_yaw[2] - pos0[2], 8.0 * math.sin(math.radians(FP_MAX_PITCH_DEG)) + 1e-4)

    def test_zoom_roda_mouse_clamp_e_altura_proporcional(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)

        self.assertAlmostEqual(rig.chase_distance, CHASE_DEFAULT_BACK, places=4)
        self.assertLess(rig.adjust_zoom(20.0), CHASE_DEFAULT_BACK)
        self.assertAlmostEqual(rig.chase_distance, CHASE_MIN_BACK, places=4)
        self.assertAlmostEqual(rig.adjust_zoom(-40.0), CHASE_MAX_BACK, places=4)
        self.assertGreater(
            compute_chase_zoom_height(CHASE_MAX_BACK),
            compute_chase_zoom_height(CHASE_MIN_BACK),
        )

    def test_mouse_look_chase_orbita_360_e_first_person_clampa_pescoco(self):
        base = _FakeBase(16.0 / 9.0)
        scene = _FakeScene()
        rig = CameraRig(base, scene)
        bounds = (-20.0, 20.0, -10.0, 10.0, 1.5)

        yaw, pitch = rig.apply_mouse_look(180.0, -90.0)
        self.assertAlmostEqual(abs(yaw), 180.0, places=3)
        self.assertAlmostEqual(pitch, CHASE_MIN_PITCH_DEG, places=3)
        cam_pos, _ = compute_chase_pose(
            (0.0, 0.0), 270.0, bounds, yaw_offset_deg=yaw, pitch_offset_deg=pitch
        )
        self.assertGreater(cam_pos[0], 0.0)  # olhando de frente
        self.assertGreaterEqual(cam_pos[2], 0.35)

        _, pitch_hi = rig.apply_mouse_look(0.0, 200.0)
        self.assertAlmostEqual(pitch_hi, CHASE_MAX_PITCH_DEG, places=3)
        rig.reset_mouse_look()
        self.assertEqual((rig._look_yaw_deg, rig._look_pitch_deg), (0.0, 0.0))

        rig.set_mode("FIRST_PERSON")
        fp_yaw, fp_pitch = rig.apply_mouse_look(250.0, -90.0)
        self.assertAlmostEqual(fp_yaw, FP_MAX_YAW_DEG, places=3)
        self.assertAlmostEqual(fp_pitch, FP_MIN_PITCH_DEG, places=3)


if __name__ == "__main__":
    unittest.main()
