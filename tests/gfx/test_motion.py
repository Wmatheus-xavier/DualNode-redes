"""Testes puros do modelo de movimento contínuo `MotionModel` (sem GPU/Panda3D)."""

import math
import subprocess
import sys
import unittest
from unittest import mock

from common.game_logic import novo_estado, step, welcome_state
import peer.gfx.motion as motion_mod
from peer.gfx.motion import MotionModel, Pose
from peer.gfx.palette import DIR_DELTA, DIR_HEADING, OPPOSITE_DIR, TAIL_OFFSET
from peer.gfx.state import (
    EVENT_ELIMINATED,
    EVENT_MOVE,
    PHASE_COUNTDOWN,
    PHASE_PLAYING,
    PHASE_WAITING,
    BikeState,
    FrameState,
    GfxEvent,
)
from peer.gfx.timeline import Timeline


def _angle_diff(a: float, b: float) -> float:
    return ((a - b + 180.0) % 360.0) - 180.0


def _tail_from_pose(pose: Pose) -> tuple[float, float]:
    rad = math.radians(pose.heading_deg)
    fx, fy = -math.sin(rad), -math.cos(rad)
    return (pose.x - TAIL_OFFSET * fx, pose.y - TAIL_OFFSET * fy)


def _make_frame(
    *,
    width: int = 40,
    height: int = 20,
    tick_ms: int = 100,
    tick: int = 1,
    alpha: float = 0.0,
    phase: str = PHASE_PLAYING,
    bikes: dict[int, BikeState],
    events: list[GfxEvent] | None = None,
    result: dict | None = None,
) -> FrameState:
    return FrameState(
        width=width,
        height=height,
        tick_ms=tick_ms,
        tick=tick,
        alpha=alpha,
        phase=phase,
        countdown_s=0.0,
        bikes=bikes,
        events=list(events or []),
        my_pid=0,
        names={pid: f"P{pid}" for pid in bikes},
        status="",
        result=result,
        confirming=False,
    )


class TestMotionPuro(unittest.TestCase):
    def test_modulo_nao_importa_panda3d(self):
        self.assertIsNotNone(Pose)
        self.assertIsNotNone(MotionModel)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, peer.gfx.motion; assert 'panda3d' not in sys.modules and 'direct' not in sys.modules",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_waiting_e_countdown_ficam_parados(self):
        mm = MotionModel(100)
        b0 = BikeState(0, (5, 5), (5, 5), "R", True)
        f0 = _make_frame(tick=0, alpha=0.0, phase=PHASE_WAITING, bikes={0: b0})
        mm.reset(f0)

        p_wait = mm.update(f0, 0.016)[0]
        self.assertEqual((p_wait.x, p_wait.y), (5.0, 5.0))
        self.assertEqual(p_wait.heading_deg, DIR_HEADING["R"])
        self.assertEqual(p_wait.roll_deg, 0.0)
        self.assertEqual(p_wait.speed, 0.0)
        self.assertTrue(p_wait.alive)

        f_cd = _make_frame(tick=0, alpha=0.0, phase=PHASE_COUNTDOWN, bikes={0: b0})
        p_cd = mm.update(f_cd, 0.016)[0]
        self.assertEqual((p_cd.x, p_cd.y), (5.0, 5.0))
        self.assertEqual(p_cd.speed, 0.0)

    def test_posicao_final_exata_em_reta_e_curvas(self):
        """Valida convergência exata em retas e após curvas multi-ciclo.

        Nota sobre o modelo legado vs. atual:
        O modelo antigo forçava 100% de uma curva de 90° dentro de 1 único tick
        de 100 ms (fazendo a moto encerrar exatamente no centro da célula de
        saída já ao fim do tick do canto). O modelo atual atravessa múltiplos
        ciclos (~250–350 ms) com dinâmica contínua de posição/heading/roll,
        mantendo o desvio lógico sempre <= 0.6 célula e convergindo exatamente
        para a célula e heading lógicos ao longo dos ciclos retos seguintes.
        """
        mm = MotionModel(100)
        f0 = _make_frame(
            tick=0,
            alpha=0.0,
            phase=PHASE_WAITING,
            bikes={0: BikeState(0, (5, 5), (5, 5), "R", True)},
        )
        mm.reset(f0)

        dt = 1.0 / 60.0
        # Segmento 1: 3 retas R -> chega exato em (8, 5)
        passos_reta_ini = [
            (1, (5, 5), (6, 5), "R"),
            (2, (6, 5), (7, 5), "R"),
            (3, (7, 5), (8, 5), "R"),
        ]
        # Segmento 2: curva D + retas D suficientes para concluir a curva (~600 ms)
        passos_curva_d = [(4 + i, (8, 5 + i), (8, 6 + i), "D") for i in range(6)]
        # Segmento 3: curva L -> curva U + retas U suficientes para drenar e estabilizar exato
        passos_curva_lu = [
            (10, (8, 11), (7, 11), "L"),
            (11, (7, 11), (7, 10), "U"),
        ] + [(12 + i, (7, 10 - i), (7, 9 - i), "U") for i in range(38)]

        def _executar(passos):
            ult = None
            for tick, prev_c, cur_c, d in passos:
                for i in range(1, 7):
                    alpha = i / 6.0
                    lx = prev_c[0] + (cur_c[0] - prev_c[0]) * alpha
                    ly = prev_c[1] + (cur_c[1] - prev_c[1]) * alpha
                    f = _make_frame(
                        tick=tick,
                        alpha=alpha,
                        bikes={0: BikeState(0, prev_c, cur_c, d, True)},
                    )
                    ult = mm.update(f, dt)[0]
                    dev = math.hypot(ult.x - lx, ult.y - ly)
                    self.assertLessEqual(
                        dev,
                        0.6,
                        f"Desvio lógico excedeu 0.6 no tick {tick} alpha={alpha:.2f}: {dev}",
                    )
            return ult

        pose_r = _executar(passos_reta_ini)
        self.assertAlmostEqual(pose_r.x, 8.0, places=7)
        self.assertAlmostEqual(pose_r.y, 5.0, places=7)
        self.assertAlmostEqual(pose_r.heading_deg, float(DIR_HEADING["R"]), places=7)
        self.assertEqual(pose_r.roll_deg, 0.0)

        pose_d = _executar(passos_curva_d)
        self.assertLess(math.hypot(pose_d.x - 8.0, pose_d.y - 11.0), 0.05)
        self.assertLess(abs(_angle_diff(pose_d.heading_deg, float(DIR_HEADING["D"]))), 1.0)
        self.assertLess(abs(pose_d.roll_deg), 0.5)

        pose_u = _executar(passos_curva_lu)
        final_cell = passos_curva_lu[-1][2]
        self.assertAlmostEqual(pose_u.x, float(final_cell[0]), places=7)
        self.assertAlmostEqual(pose_u.y, float(final_cell[1]), places=7)
        self.assertAlmostEqual(pose_u.heading_deg, float(DIR_HEADING["U"]), places=7)
        self.assertAlmostEqual(pose_u.roll_deg, 0.0, places=6)
        self.assertEqual(pose_u.turn_progress, 0.0)

    def test_todas_oito_curvas_suaves_sem_salto_wrap_e_roll_para_dentro(self):
        """Valida todas as 8 curvas de 90° em modelo multi-ciclo (250–350 ms) a 60 fps.

        Nota sobre o modelo legado vs. atual:
        O teste antigo esperava o fim da curva ao término do único tick do canto
        (100 ms). No modelo contínuo atual a curva dura ~250–350 ms atravessando
        múltiplos ciclos: validamos aqui continuidade a 60 fps, que em 100 ms a
        curva ainda está em curso, conclusão efetiva entre 250–350 ms, pico de
        inclinação em [35°, 42°], retorno amortecido sem oscilação, desvio <= 0.6
        célula em 100% dos frames e convergência exata na reta de saída.
        """
        dt = 1.0 / 60.0
        for d_in in ("U", "D", "L", "R"):
            for d_out in ("U", "D", "L", "R"):
                if d_out == d_in or d_out == OPPOSITE_DIR[d_in]:
                    continue
                with self.subTest(curva=f"{d_in}->{d_out}"):
                    mm = MotionModel(100)
                    ux, uy = DIR_DELTA[d_in]
                    vx, vy = DIR_DELTA[d_out]
                    c0 = (10 - ux, 10 - uy)
                    c1 = (10, 10)
                    c2 = (10 + vx, 10 + vy)
                    exit_hdg = float(DIR_HEADING[d_out])

                    mm.reset(
                        _make_frame(
                            tick=0,
                            alpha=0.0,
                            phase=PHASE_WAITING,
                            bikes={0: BikeState(0, c0, c0, d_in, True)},
                        )
                    )
                    # Ciclo 1: entrada em linha reta até o canto (10, 10)
                    for step_i in range(1, 7):
                        p = mm.update(
                            _make_frame(
                                tick=1,
                                alpha=step_i / 6.0,
                                bikes={0: BikeState(0, c0, c1, d_in, True)},
                            ),
                            dt,
                        )[0]

                    # Rastro (TAIL_OFFSET atrás da moto) começa exatamente antes do canto
                    tail_ini = _tail_from_pose(p)
                    self.assertAlmostEqual(tail_ini[0], 10.0 - TAIL_OFFSET * ux, places=5)
                    self.assertAlmostEqual(tail_ini[1], 10.0 - TAIL_OFFSET * uy, places=5)

                    # Ciclos 2..7 (~600 ms a 60 fps): canto + 5 ciclos retos após o canto
                    traj = []  # (t_ms, pose, dev)
                    prev_p = p
                    for tick_off in range(6):
                        tick = 2 + tick_off
                        cp = (10 + tick_off * vx, 10 + tick_off * vy)
                        cc = (10 + (tick_off + 1) * vx, 10 + (tick_off + 1) * vy)
                        for step_i in range(1, 7):
                            alpha = step_i / 6.0
                            lx = cp[0] + (cc[0] - cp[0]) * alpha
                            ly = cp[1] + (cc[1] - cp[1]) * alpha
                            p = mm.update(
                                _make_frame(
                                    tick=tick,
                                    alpha=alpha,
                                    bikes={0: BikeState(0, cp, cc, d_out, True)},
                                ),
                                dt,
                            )[0]
                            dev = math.hypot(p.x - lx, p.y - ly)
                            t_ms = (tick_off * 6 + step_i) * (1000.0 / 60.0)
                            traj.append((t_ms, p, dev))

                            # Continuidade frame-a-frame de posição, heading e roll
                            step_dist = math.hypot(p.x - prev_p.x, p.y - prev_p.y)
                            self.assertGreater(step_dist, 0.05)
                            self.assertLessEqual(step_dist, 0.30)
                            passo_ang = abs(_angle_diff(p.heading_deg, prev_p.heading_deg))
                            self.assertLessEqual(
                                passo_ang, 15.0, f"Salto de heading em {d_in}->{d_out}: {passo_ang}"
                            )
                            self.assertLessEqual(abs(p.roll_deg - prev_p.roll_deg), 12.0)
                            self.assertLessEqual(dev, 0.6, f"Desvio > 0.6 em {d_in}->{d_out}: {dev}")
                            prev_p = p

                    # Centro da moto não passa em ângulo reto seco no canto
                    meio = traj[2][1]  # 50 ms
                    self.assertGreater(math.hypot(meio.x - 10.0, meio.y - 10.0), 0.1)

                    # No fim do tick da curva (100 ms, frame idx 5), a curva ainda está em andamento
                    p_100 = traj[5][1]
                    self.assertGreater(abs(_angle_diff(p_100.heading_deg, exit_hdg)), 20.0)
                    self.assertGreater(abs(p_100.roll_deg), 25.0)
                    self.assertGreater(p_100.turn_progress, 0.5)

                    # Pico de roll para dentro da curva entre 35° e 42°, sem oscilação oposta
                    cross = ux * vy - uy * vx
                    turn_sign = 1.0 if cross > 0 else -1.0
                    peak_idx, (peak_t_ms, peak_pose, _) = max(
                        enumerate(traj), key=lambda item: abs(item[1][1].roll_deg)
                    )
                    peak_abs_roll = abs(peak_pose.roll_deg)
                    self.assertGreaterEqual(peak_abs_roll, 35.0)
                    self.assertLessEqual(peak_abs_roll, 42.0)
                    self.assertGreater(peak_pose.roll_deg * turn_sign, 0.0)
                    for _, q, _ in traj:
                        wrong_side = -q.roll_deg * turn_sign
                        self.assertLessEqual(
                            wrong_side,
                            0.25,
                            f"Oscilação oposta em {d_in}->{d_out}: {q.roll_deg}",
                        )

                    # Duração efetiva entre 250 e 350 ms após o início da curva
                    t_done = next(
                        (
                            t_ms
                            for t_ms, q, _ in traj[peak_idx:]
                            if abs(_angle_diff(q.heading_deg, exit_hdg)) <= 3.5
                            and abs(q.roll_deg) <= 0.50 * peak_abs_roll
                        ),
                        None,
                    )
                    self.assertIsNotNone(t_done, f"Curva não concluiu em 600 ms para {d_in}->{d_out}")
                    self.assertGreaterEqual(t_done, 250.0)
                    self.assertLessEqual(t_done, 350.0)

                    # Em 600 ms (5 ciclos retos após o canto), já está alinhada na reta de saída
                    end_600 = traj[-1][1]
                    c_600 = (10 + 6 * vx, 10 + 6 * vy)
                    self.assertLess(math.hypot(end_600.x - c_600[0], end_600.y - c_600[1]), 0.05)
                    self.assertLess(abs(_angle_diff(end_600.heading_deg, exit_hdg)), 1.0)
                    self.assertLess(abs(end_600.roll_deg), 0.5)

                    # Continua reto até estabilizar e valida convergência exata para célula e heading
                    for tick_off in range(6, 38):
                        tick = 2 + tick_off
                        cp = (10 + tick_off * vx, 10 + tick_off * vy)
                        cc = (10 + (tick_off + 1) * vx, 10 + (tick_off + 1) * vy)
                        for step_i in range(1, 7):
                            p = mm.update(
                                _make_frame(
                                    tick=tick,
                                    alpha=step_i / 6.0,
                                    bikes={0: BikeState(0, cp, cc, d_out, True)},
                                ),
                                dt,
                            )[0]
                    c_final = (10 + 38 * vx, 10 + 38 * vy)
                    self.assertAlmostEqual(p.x, float(c_final[0]), places=7)
                    self.assertAlmostEqual(p.y, float(c_final[1]), places=7)
                    self.assertAlmostEqual(p.heading_deg, exit_hdg, places=7)
                    self.assertAlmostEqual(p.roll_deg, 0.0, places=6)
                    self.assertEqual(p.turn_progress, 0.0)

    def test_ziguezague_continuo_sem_descontinuidade_no_rastro(self):
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (4, 5), (4, 5), "R", True)},
            )
        )
        # R -> D -> R -> D -> L -> U
        caminho = [
            (1, (4, 5), (5, 5), "R"),
            (2, (5, 5), (5, 6), "D"),
            (3, (5, 6), (6, 6), "R"),
            (4, (6, 6), (6, 7), "D"),
            (5, (6, 7), (5, 7), "L"),
            (6, (5, 7), (5, 6), "U"),
        ]
        prev_tail = None
        for tick, c_prev, c_cur, d in caminho:
            for k in range(1, 11):
                p = mm.update(
                    _make_frame(
                        tick=tick,
                        alpha=k / 10.0,
                        bikes={0: BikeState(0, c_prev, c_cur, d, True)},
                    ),
                    0.01,
                )[0]
                tail = _tail_from_pose(p)
                if prev_tail is not None:
                    salto = math.hypot(tail[0] - prev_tail[0], tail[1] - prev_tail[1])
                    self.assertLess(
                        salto,
                        0.16 + 0.36 * TAIL_OFFSET,
                        f"Descontinuidade no rastro no tick {tick}: {salto}",
                    )
                prev_tail = tail

    def test_alpha_atrasado_ou_fora_de_ordem_nao_anda_para_tras(self):
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (5, 5), (5, 5), "R", True)},
            )
        )
        p1 = mm.update(
            _make_frame(tick=1, alpha=0.7, bikes={0: BikeState(0, (5, 5), (6, 5), "R", True)}),
            0.016,
        )[0]
        # Alpha recuando no mesmo tick não pode fazer a moto andar para trás
        p2 = mm.update(
            _make_frame(tick=1, alpha=0.3, bikes={0: BikeState(0, (5, 5), (6, 5), "R", True)}),
            0.016,
        )[0]
        self.assertGreaterEqual(p2.x, p1.x)

    def test_rajada_de_ciclos_sem_teleporte_e_converge_com_timeline(self):
        tl = Timeline()
        players = [{"pid": 0, "x": 5, "y": 5, "dir": "R"}]
        tl.reset(40, 20, players, 100, now=0.0)
        mm = MotionModel(100)
        mm.reset(tl.sample(0.0))

        # Empurra 6 ciclos em rajada
        for n in range(1, 7):
            tl.push_record({"n": n, "mv": [[0, 5 + n, 5]], "el": [], "end": None}, now=1.0)

        poses = []
        t = 1.0
        dt = 1.0 / 60.0
        for _ in range(40):
            f = tl.sample(t)
            p = mm.update(f, dt)[0]
            poses.append(p)
            t += dt

        # Nenhum passo frame-a-frame pode teletransportar nem andar para trás
        for a, b in zip(poses, poses[1:]):
            self.assertGreaterEqual(b.x, a.x - 1e-9)
            self.assertLessEqual(b.x - a.x, 1.5)

        # Ao drenar a rajada, termina exatamente em (11, 5)
        self.assertAlmostEqual(poses[-1].x, 11.0, places=7)
        self.assertAlmostEqual(poses[-1].y, 5.0, places=7)

    def test_rajada_direta_com_salto_de_ticks_limita_passo_por_frame(self):
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (5, 5), (5, 5), "R", True)},
            )
        )
        p0 = mm.update(
            _make_frame(tick=1, alpha=0.5, bikes={0: BikeState(0, (5, 5), (6, 5), "R", True)}),
            0.016,
        )[0]
        # Salta abruptamente para o tick 6 em apenas 16 ms
        ev_moves = [GfxEvent(kind=EVENT_MOVE, tick=k, pid=0, cell=(5 + k, 5)) for k in range(2, 7)]
        f_jump = _make_frame(
            tick=6,
            alpha=1.0,
            bikes={0: BikeState(0, (10, 5), (11, 5), "R", True)},
            events=ev_moves,
        )
        p1 = mm.update(f_jump, 0.016)[0]
        # Não teleporta os 5.5 de uma só vez
        self.assertLess(p1.x - p0.x, 2.0)
        self.assertGreater(p1.x, p0.x)
        # Nos frames seguintes alcança o destino exato sem passar
        for _ in range(10):
            p_cur = mm.update(
                _make_frame(tick=6, alpha=1.0, bikes={0: BikeState(0, (10, 5), (11, 5), "R", True)}),
                0.016,
            )[0]
        self.assertAlmostEqual(p_cur.x, 11.0, places=7)
        self.assertAlmostEqual(p_cur.y, 5.0, places=7)

    def test_morte_wall_avanca_meia_celula_e_dispara_impacto_uma_vez(self):
        tl = Timeline()
        tl.reset(40, 20, [{"pid": 0, "x": 39, "y": 5, "dir": "R"}], 100, now=0.0)
        mm = MotionModel(100)
        mm.reset(tl.sample(0.0))

        tl.push_record({"n": 1, "mv": [], "el": [[0, "WALL"]], "end": {"result": "DRAW"}}, now=1.0)

        # Início do ciclo (alpha = 0.0): ainda não bateu
        p_ini = mm.update(tl.sample(1.0), 0.0)[0]
        self.assertTrue(p_ini.alive)
        self.assertAlmostEqual(p_ini.x, 39.0)
        self.assertEqual(mm.pop_impacts(), [])
        self.assertEqual(mm.impact_point(0), (39.5, 5.0))

        # Meio da aproximação (alpha = 0.25): metade do caminho até a parede
        p_mid = mm.update(tl.sample(1.025), 0.025)[0]
        self.assertTrue(p_mid.alive)
        self.assertAlmostEqual(p_mid.x, 39.25, places=6)
        self.assertEqual(mm.pop_impacts(), [])

        # Exato instante do impacto (alpha = 0.50): para na parede (39.5, 5.0) e dispara evento
        p_hit = mm.update(tl.sample(1.050), 0.025)[0]
        self.assertFalse(p_hit.alive)
        self.assertAlmostEqual(p_hit.x, 39.5, places=6)
        self.assertAlmostEqual(p_hit.y, 5.0, places=6)
        self.assertEqual(p_hit.speed, 0.0)
        impacts = mm.pop_impacts()
        self.assertEqual(impacts, [(0, (39.5, 5.0), "WALL")])
        self.assertEqual(mm.pop_impacts(), [])

        # Depois da morte permanece congelada
        p_after = mm.update(tl.sample(1.10), 0.05)[0]
        self.assertFalse(p_after.alive)
        self.assertAlmostEqual(p_after.x, 39.5, places=6)
        self.assertEqual(mm.pop_impacts(), [])

    def test_morte_trail_e_head_todas_direcoes(self):
        for reason in ("TRAIL", "HEAD"):
            for d, (dx, dy) in DIR_DELTA.items():
                mm = MotionModel(100)
                mm.reset(
                    _make_frame(
                        tick=0,
                        alpha=0.0,
                        phase=PHASE_WAITING,
                        bikes={0: BikeState(0, (10, 10), (10, 10), d, True)},
                    )
                )
                ev = GfxEvent(kind=EVENT_ELIMINATED, tick=1, pid=0, cell=(10, 10), reason=reason)
                p_pre = mm.update(
                    _make_frame(
                        tick=1,
                        alpha=0.3,
                        bikes={0: BikeState(0, (10, 10), (10, 10), d, False, reason)},
                        events=[ev],
                    ),
                    0.03,
                )[0]
                self.assertTrue(p_pre.alive)
                self.assertEqual(mm.pop_impacts(), [])

                p_hit = mm.update(
                    _make_frame(
                        tick=1,
                        alpha=0.6,
                        bikes={0: BikeState(0, (10, 10), (10, 10), d, False, reason)},
                    ),
                    0.03,
                )[0]
                self.assertFalse(p_hit.alive)
                exp_x, exp_y = 10.0 + 0.5 * dx, 10.0 + 0.5 * dy
                self.assertAlmostEqual(p_hit.x, exp_x, places=6)
                self.assertAlmostEqual(p_hit.y, exp_y, places=6)
                self.assertEqual(mm.pop_impacts(), [(0, (exp_x, exp_y), reason)])

    def test_morte_disc_para_no_lugar_sem_avancar(self):
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={1: BikeState(1, (20, 8), (20, 8), "L", True)},
            )
        )
        ev = GfxEvent(kind=EVENT_ELIMINATED, tick=1, pid=1, cell=(20, 8), reason="DISC")
        p = mm.update(
            _make_frame(
                tick=1,
                alpha=0.1,
                bikes={1: BikeState(1, (20, 8), (20, 8), "L", False, "DISC")},
                events=[ev],
            ),
            0.01,
        )[1]
        self.assertFalse(p.alive)
        self.assertEqual((p.x, p.y), (20.0, 8.0))
        self.assertEqual(p.speed, 0.0)
        self.assertEqual(mm.impact_point(1), (20.0, 8.0))
        self.assertEqual(mm.pop_impacts(), [(1, (20.0, 8.0), "DISC")])
        self.assertEqual(mm.pop_impacts(), [])

    def test_morte_em_rajada_quando_tick_ultrapassa_death_tick(self):
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={
                    0: BikeState(0, (5, 5), (5, 5), "R", True),
                    1: BikeState(1, (0, 10), (0, 10), "L", True),
                },
            )
        )
        # Salta diretamente para tick 3 quando a eliminação ocorreu no tick 1
        ev = GfxEvent(kind=EVENT_ELIMINATED, tick=1, pid=1, cell=(0, 10), reason="WALL")
        poses = mm.update(
            _make_frame(
                tick=3,
                alpha=0.1,
                bikes={
                    0: BikeState(0, (7, 5), (8, 5), "R", True),
                    1: BikeState(1, (0, 10), (0, 10), "L", False, "WALL"),
                },
                events=[ev],
            ),
            0.016,
        )
        self.assertFalse(poses[1].alive)
        self.assertEqual((poses[1].x, poses[1].y), (-0.5, 10.0))
        self.assertEqual(mm.pop_impacts(), [(1, (-0.5, 10.0), "WALL")])

    def test_migracao_com_moto_ja_morta_nao_dispara_novo_impacto(self):
        tl = Timeline()
        tl.reset(
            40,
            20,
            {0: (10, 5, "R"), 1: (34, 14, "L")},
            100,
            tick=15,
            alive={0: True, 1: False},
            reasons={1: "TRAIL"},
            now=5.0,
        )
        mm = MotionModel(100)
        f = tl.sample(5.0)
        mm.reset(f)
        poses = mm.update(f, 0.016)
        self.assertTrue(poses[0].alive)
        self.assertFalse(poses[1].alive)
        self.assertEqual((poses[1].x, poses[1].y), (34.0, 14.0))
        self.assertEqual(mm.pop_impacts(), [])

    def test_arena_minima_5x5_integrado_com_game_logic(self):
        estado = novo_estado(5, 5, [0, 1, 2, 3])
        ws = welcome_state(estado, 100)
        tl = Timeline()
        tl.reset(ws["width"], ws["height"], ws["players"], ws["tick_ms"], now=0.0)
        mm = MotionModel(100)
        mm.reset(tl.sample(0.0))

        t = 0.0
        impacts_totais = []
        for n in range(1, 8):
            # Pede curvas e movimentos válidos para testar arena pequena até colisões
            dirs = {0: "D" if n % 2 else "R", 1: "U" if n % 2 else "L", 2: "D", 3: "U"}
            rec = step(estado, dirs, set(), n)
            from common.game_logic import aplicar_registro

            estado = aplicar_registro(estado, rec)
            tl.push_record(rec, now=t)
            for _ in range(5):
                t += 0.02
                f = tl.sample(t)
                poses = mm.update(f, 0.02)
                for pid, pose in poses.items():
                    self.assertTrue(math.isfinite(pose.x))
                    self.assertTrue(math.isfinite(pose.y))
                    self.assertTrue(0.0 <= pose.heading_deg < 360.0)
                impacts_totais.extend(mm.pop_impacts())
            if rec["end"] is not None:
                break

        # Em arena 5x5 alguma colisão deve ter ocorrido dentro de 7 ciclos
        self.assertGreaterEqual(len(impacts_totais), 1)
        for pid, (ix, iy), reason in impacts_totais:
            self.assertIn(reason, ("WALL", "TRAIL", "HEAD", "DISC"))
            self.assertGreaterEqual(ix, -0.5)
            self.assertLessEqual(ix, 4.5)
            self.assertGreaterEqual(iy, -0.5)
            self.assertLessEqual(iy, 4.5)

    def test_continuidade_60fps_velocidade_estavel_e_duracao(self):
        """Valida continuidade a 60 fps, resposta imediata sem atraso, velocidade estável e duração 250–350 ms."""
        mm = MotionModel(100)
        mm.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
            )
        )
        dt = 1.0 / 60.0
        for k in range(1, 7):
            p_entry = mm.update(
                _make_frame(tick=1, alpha=k / 6.0, bikes={0: BikeState(0, (10, 10), (11, 10), "R", True)}),
                dt,
            )[0]

        # Em alpha=0 do tick da curva, intenção já armada (turn_progress == 1.0) sem atraso
        p_alpha0 = mm.update(
            _make_frame(tick=2, alpha=0.0, bikes={0: BikeState(0, (11, 10), (11, 11), "D", True)}),
            0.0,
        )[0]
        self.assertEqual(p_alpha0.turn_progress, 1.0)
        self.assertAlmostEqual(p_alpha0.x, p_entry.x, places=7)

        traj = []
        prev_p = p_alpha0
        for tick_off in range(7):
            tick = 2 + tick_off
            cp = (11, 10 + tick_off)
            cc = (11, 11 + tick_off)
            for k in range(1, 7):
                alpha = k / 6.0
                p = mm.update(
                    _make_frame(tick=tick, alpha=alpha, bikes={0: BikeState(0, cp, cc, "D", True)}),
                    dt,
                )[0]
                t_ms = (tick_off * 6 + k) * (1000.0 / 60.0)
                traj.append((t_ms, p))

                step_dist = math.hypot(p.x - prev_p.x, p.y - prev_p.y)
                self.assertGreaterEqual(step_dist, 0.12)
                self.assertLessEqual(step_dist, 0.22)
                # Sem recuo: avanço sempre tem componente positiva na direção instantânea
                rad = math.radians(p.heading_deg)
                fwd_x, fwd_y = -math.sin(rad), -math.cos(rad)
                self.assertGreater((p.x - prev_p.x) * fwd_x + (p.y - prev_p.y) * fwd_y, 0.0)

                # Velocidade visual estável sem picos nem quedas bruscas
                self.assertGreaterEqual(p.speed, 8.0)
                self.assertLessEqual(p.speed, 11.5)
                if prev_p.speed > 0.0:
                    self.assertLessEqual(abs(p.speed - prev_p.speed), 1.5)

                # Pose.tail_x/tail_y consistentes com TAIL_OFFSET em 100% dos frames
                tx_exp, ty_exp = _tail_from_pose(p)
                self.assertIsNotNone(p.tail_x)
                self.assertIsNotNone(p.tail_y)
                self.assertAlmostEqual(p.tail_x, tx_exp, places=6)
                self.assertAlmostEqual(p.tail_y, ty_exp, places=6)
                prev_p = p

        # Resposta imediata já no primeiro frame do tick da curva (16.7 ms)
        self.assertGreater(traj[0][1].roll_deg, 1.0)
        self.assertLess(traj[0][1].heading_deg, 270.0)

        # Pico de roll entre 35° e 42° e retorno sem oscilação negativa
        peak_idx, (_, peak_p) = max(enumerate(traj), key=lambda it: abs(it[1][1].roll_deg))
        self.assertGreaterEqual(peak_p.roll_deg, 35.0)
        self.assertLessEqual(peak_p.roll_deg, 42.0)
        for _, q in traj:
            self.assertGreaterEqual(q.roll_deg, -0.25)

        t_done = next(
            (
                t_ms
                for t_ms, q in traj[peak_idx:]
                if abs(_angle_diff(q.heading_deg, 180.0)) <= 3.5 and abs(q.roll_deg) <= 0.50 * peak_p.roll_deg
            ),
            None,
        )
        self.assertIsNotNone(t_done)
        self.assertGreaterEqual(t_done, 250.0)
        self.assertLessEqual(t_done, 350.0)

    def test_desacoplamento_tail_offset(self):
        """Prova que a trajetória da moto independe de TAIL_OFFSET (usado só em tail_x/tail_y)."""
        dt = 1.0 / 60.0
        resultados = {}
        for offset in (0.35, 0.74, 1.10):
            with mock.patch.object(motion_mod, "TAIL_OFFSET", offset):
                mm = MotionModel(100)
                mm.reset(
                    _make_frame(
                        tick=0,
                        alpha=0.0,
                        phase=PHASE_WAITING,
                        bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
                    )
                )
                seq = []
                steps = [
                    (1, (10, 10), (11, 10), "R"),
                    (2, (11, 10), (11, 11), "D"),
                    (3, (11, 11), (11, 12), "D"),
                    (4, (11, 12), (11, 13), "D"),
                ]
                for tick, cp, cc, d in steps:
                    for k in range(1, 7):
                        p = mm.update(
                            _make_frame(tick=tick, alpha=k / 6.0, bikes={0: BikeState(0, cp, cc, d, True)}),
                            dt,
                        )[0]
                        seq.append(p)
                resultados[offset] = seq

        base_seq = resultados[0.74]
        for offset in (0.35, 1.10):
            other_seq = resultados[offset]
            self.assertEqual(len(other_seq), len(base_seq))
            for p_base, p_other in zip(base_seq, other_seq):
                self.assertAlmostEqual(p_other.x, p_base.x, places=9)
                self.assertAlmostEqual(p_other.y, p_base.y, places=9)
                self.assertAlmostEqual(p_other.heading_deg, p_base.heading_deg, places=9)
                self.assertAlmostEqual(p_other.roll_deg, p_base.roll_deg, places=9)
                self.assertAlmostEqual(p_other.speed, p_base.speed, places=9)
                self.assertAlmostEqual(p_other.turn_rate_deg_s, p_base.turn_rate_deg_s, places=9)
                self.assertAlmostEqual(p_other.turn_progress, p_base.turn_progress, places=9)

                rad = math.radians(p_other.heading_deg)
                fx, fy = -math.sin(rad), -math.cos(rad)
                self.assertAlmostEqual(p_other.tail_x, p_other.x - offset * fx, places=7)
                self.assertAlmostEqual(p_other.tail_y, p_other.y - offset * fy, places=7)
                self.assertAlmostEqual(
                    math.hypot(p_other.tail_x - p_other.x, p_other.tail_y - p_other.y),
                    offset,
                    places=7,
                )

    def test_zigue_zague_e_uturn_dois_ticks(self):
        """Valida zigue-zague alternando roll entre lados e curva em U em 2 ticks."""
        dt = 1.0 / 60.0
        # 1) Zigue-zague R -> D -> R -> D -> L -> U + saída reta U
        mm_zz = MotionModel(100)
        mm_zz.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (4, 5), (4, 5), "R", True)},
            )
        )
        zigzag = [
            (1, (4, 5), (5, 5), "R"),
            (2, (5, 5), (5, 6), "D"),
            (3, (5, 6), (6, 6), "R"),
            (4, (6, 6), (6, 7), "D"),
            (5, (6, 7), (5, 7), "L"),
            (6, (5, 7), (5, 6), "U"),
            (7, (5, 6), (5, 5), "U"),
            (8, (5, 5), (5, 4), "U"),
        ]
        prev_p = None
        rolls_by_tick = {}
        for tick, cp, cc, d in zigzag:
            rolls_by_tick[tick] = []
            for k in range(1, 7):
                a = k / 6.0
                lx = cp[0] + (cc[0] - cp[0]) * a
                ly = cp[1] + (cc[1] - cp[1]) * a
                p = mm_zz.update(
                    _make_frame(tick=tick, alpha=a, bikes={0: BikeState(0, cp, cc, d, True)}),
                    dt,
                )[0]
                self.assertLessEqual(math.hypot(p.x - lx, p.y - ly), 0.6)
                self.assertLessEqual(abs(p.roll_deg), 42.0)
                if prev_p is not None:
                    self.assertLessEqual(abs(_angle_diff(p.heading_deg, prev_p.heading_deg)), 15.0)
                    self.assertLessEqual(abs(p.roll_deg - prev_p.roll_deg), 18.0)
                rolls_by_tick[tick].append(p.roll_deg)
                prev_p = p
        # Roll transita de direita (+, tick 2) -> esquerda (-, tick 3) -> direita (+, ticks 4-6)
        self.assertGreater(max(rolls_by_tick[2]), 15.0)
        self.assertLess(min(rolls_by_tick[3]), -15.0)
        self.assertGreater(max(rolls_by_tick[4]), 15.0)
        self.assertGreater(max(rolls_by_tick[6]), 30.0)

        # 2) U-turn em 2 ticks (R -> D -> L + retas L) a 60 fps
        mm_u = MotionModel(100)
        mm_u.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
            )
        )
        uturn = [
            (1, (10, 10), (11, 10), "R"),
            (2, (11, 10), (11, 11), "D"),
            (3, (11, 11), (10, 11), "L"),
            (4, (10, 11), (9, 11), "L"),
            (5, (9, 11), (8, 11), "L"),
            (6, (8, 11), (7, 11), "L"),
            (7, (7, 11), (6, 11), "L"),
        ]
        prev_u = None
        u_rolls = []
        for tick, cp, cc, d in uturn:
            for k in range(1, 7):
                a = k / 6.0
                lx = cp[0] + (cc[0] - cp[0]) * a
                ly = cp[1] + (cc[1] - cp[1]) * a
                p = mm_u.update(
                    _make_frame(tick=tick, alpha=a, bikes={0: BikeState(0, cp, cc, d, True)}),
                    dt,
                )[0]
                self.assertLessEqual(math.hypot(p.x - lx, p.y - ly), 0.6)
                self.assertLessEqual(abs(p.roll_deg), 42.0)
                self.assertGreaterEqual(p.roll_deg, -0.25)
                if prev_u is not None:
                    self.assertLessEqual(abs(_angle_diff(p.heading_deg, prev_u.heading_deg)), 15.0)
                    self.assertLessEqual(abs(p.roll_deg - prev_u.roll_deg), 12.0)
                u_rolls.append(p.roll_deg)
                prev_u = p
        self.assertGreaterEqual(max(u_rolls), 35.0)
        self.assertLess(abs(prev_u.roll_deg), 2.0)
        self.assertLess(abs(_angle_diff(prev_u.heading_deg, float(DIR_HEADING["L"]))), 2.0)

        # 3) U-turn comprimido em rajada de 2 ticks via EVENT_MOVE (R -> D -> L no mesmo frame)
        mm_burst = MotionModel(100)
        mm_burst.reset(
            _make_frame(
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
            )
        )
        for k in range(1, 7):
            mm_burst.update(
                _make_frame(tick=1, alpha=k / 6.0, bikes={0: BikeState(0, (10, 10), (11, 10), "R", True)}),
                dt,
            )
        evs = [
            GfxEvent(kind=EVENT_MOVE, tick=2, pid=0, cell=(11, 11)),
            GfxEvent(kind=EVENT_MOVE, tick=3, pid=0, cell=(10, 11)),
        ]
        p_b = mm_burst.update(
            _make_frame(
                tick=3,
                alpha=1.0 / 6.0,
                bikes={0: BikeState(0, (11, 11), (10, 11), "L", True)},
                events=evs,
            ),
            dt,
        )[0]
        self.assertGreater(p_b.roll_deg, 0.0)

    def test_curvas_boost_2x_e_super_speed_3x(self):
        """Valida curvas de 90° em boost (2 células/tick) e super speed (3 células/tick)."""
        dt = 1.0 / 60.0
        for mult, min_peak_roll, max_dh_frame in ((2, 35.0, 25.0), (3, 33.0, 35.0)):
            with self.subTest(speed_mult=mult):
                mm = MotionModel(100)
                mm.reset(
                    _make_frame(
                        tick=0,
                        alpha=0.0,
                        phase=PHASE_WAITING,
                        bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
                    )
                )
                for k in range(1, 7):
                    mm.update(
                        _make_frame(
                            tick=1,
                            alpha=k / 6.0,
                            bikes={0: BikeState(0, (10, 10), (10 + mult, 10), "R", True)},
                        ),
                        dt,
                    )

                cx, cy = 10 + mult, 10
                poses = []
                prev_p = None
                for t_off in range(6):
                    tick = 2 + t_off
                    px, py = cx, cy
                    cx, cy = px, py + mult
                    for k in range(1, 7):
                        a = k / 6.0
                        lx, ly = float(px), float(py) + mult * a
                        p = mm.update(
                            _make_frame(
                                tick=tick,
                                alpha=a,
                                bikes={0: BikeState(0, (px, py), (cx, cy), "D", True)},
                            ),
                            dt,
                        )[0]
                        self.assertFalse(p.discontinuous)
                        dev = math.hypot(p.x - lx, p.y - ly)
                        self.assertLessEqual(dev, 0.6)
                        if prev_p is not None:
                            dh = abs(_angle_diff(p.heading_deg, prev_p.heading_deg))
                            self.assertLessEqual(dh, max_dh_frame)
                            self.assertGreater(p.y, prev_p.y - 1e-6)
                        poses.append(p)
                        prev_p = p

                # Não completa 90° em 1 único frame: multi-frame suave
                self.assertGreater(abs(_angle_diff(poses[0].heading_deg, 180.0)), 40.0)
                peak_roll = max(abs(q.roll_deg) for q in poses)
                self.assertGreaterEqual(peak_roll, min_peak_roll)
                self.assertLessEqual(peak_roll, 42.0)
                self.assertGreaterEqual(min(q.roll_deg for q in poses), -0.25)
                self.assertLess(abs(poses[-1].roll_deg), 1.0)
                self.assertLess(abs(_angle_diff(poses[-1].heading_deg, 180.0)), 1.0)

    def test_portais_wraps_e_multiplos_jogadores(self):
        """Valida 4 motos simultâneas: curva, boost, portal e wrap sem interferência."""
        dt = 1.0 / 60.0
        mm_solo_curva = MotionModel(100)
        mm_multi = MotionModel(100)

        init_bikes = {
            0: BikeState(0, (10, 10), (10, 10), "R", True),
            1: BikeState(1, (5, 15), (5, 15), "R", True),
            2: BikeState(2, (5, 5), (5, 5), "R", True),
            3: BikeState(3, (38, 10), (38, 10), "R", True),
        }
        mm_solo_curva.reset(_make_frame(tick=0, alpha=0.0, phase=PHASE_WAITING, bikes={0: init_bikes[0]}))
        mm_multi.reset(_make_frame(tick=0, alpha=0.0, phase=PHASE_WAITING, bikes=init_bikes))

        # Tick 1: todas avançam normalmente
        t1_bikes = {
            0: BikeState(0, (10, 10), (11, 10), "R", True),
            1: BikeState(1, (5, 15), (7, 15), "R", True),
            2: BikeState(2, (5, 5), (6, 5), "R", True),
            3: BikeState(3, (38, 10), (39, 10), "R", True),
        }
        for k in range(1, 7):
            a = k / 6.0
            mm_solo_curva.update(_make_frame(tick=1, alpha=a, bikes={0: t1_bikes[0]}), dt)
            mm_multi.update(_make_frame(tick=1, alpha=a, bikes=t1_bikes), dt)

        # Tick 2: moto 0 faz curva R->D, moto 1 faz curva boost 2x, moto 2 usa portal, moto 3 faz wrap
        t2_bikes = {
            0: BikeState(0, (11, 10), (11, 11), "D", True),
            1: BikeState(1, (7, 15), (7, 17), "D", True),
            2: BikeState(2, (6, 5), (34, 3), "U", True),
            3: BikeState(3, (39, 10), (0, 10), "R", True),
        }
        for k in range(1, 7):
            a = k / 6.0
            p_solo = mm_solo_curva.update(_make_frame(tick=2, alpha=a, bikes={0: t2_bikes[0]}), dt)[0]
            f_multi = _make_frame(tick=2, alpha=a, bikes=t2_bikes)
            f_multi.portals_used = [(2, 6.0, 5.0, 34.0, 3.0)]
            f_multi.wraps_used = [(3, 39, 10, 0, 10)]
            poses = mm_multi.update(f_multi, dt)

            # Moto 0 e moto 1 não são afetadas pelos teleportes das motos 2 e 3
            self.assertFalse(poses[0].discontinuous)
            self.assertFalse(poses[1].discontinuous)
            self.assertAlmostEqual(poses[0].x, p_solo.x, places=9)
            self.assertAlmostEqual(poses[0].y, p_solo.y, places=9)
            self.assertAlmostEqual(poses[0].heading_deg, p_solo.heading_deg, places=9)
            self.assertAlmostEqual(poses[0].roll_deg, p_solo.roll_deg, places=9)

            # Moto 2 (portal) e Moto 3 (wrap): discontinuous=True no 1º frame e False nos seguintes
            if k == 1:
                self.assertTrue(poses[2].discontinuous)
                self.assertTrue(poses[3].discontinuous)
            else:
                self.assertFalse(poses[2].discontinuous)
                self.assertFalse(poses[3].discontinuous)

            # Sem interpolação através do salto de portal/wrap
            self.assertEqual((poses[2].x, poses[2].y), (34.0, 3.0))
            self.assertEqual(poses[2].heading_deg, float(DIR_HEADING["U"]))
            self.assertEqual(poses[2].roll_deg, 0.0)
            self.assertEqual((poses[3].x, poses[3].y), (0.0, 10.0))
            self.assertEqual(poses[3].heading_deg, float(DIR_HEADING["R"]))
            self.assertEqual(poses[3].roll_deg, 0.0)

        # Wrap curto via wraps_used (mesmo <= 4 células, ex. arena 5x5 de x=4 para x=0)
        mm_wrap_curto = MotionModel(100)
        mm_wrap_curto.reset(
            _make_frame(
                width=5,
                height=5,
                tick=0,
                alpha=0.0,
                phase=PHASE_WAITING,
                bikes={0: BikeState(0, (3, 2), (3, 2), "R", True)},
            )
        )
        for k in range(1, 7):
            mm_wrap_curto.update(
                _make_frame(width=5, height=5, tick=1, alpha=k / 6.0, bikes={0: BikeState(0, (3, 2), (4, 2), "R", True)}),
                dt,
            )
        f_wrap = _make_frame(
            width=5,
            height=5,
            tick=2,
            alpha=1.0 / 6.0,
            bikes={0: BikeState(0, (4, 2), (0, 2), "R", True)},
        )
        f_wrap.wraps_used = [(0, 4, 2, 0, 2)]
        p_wc = mm_wrap_curto.update(f_wrap, dt)[0]
        self.assertTrue(p_wc.discontinuous)
        self.assertEqual((p_wc.x, p_wc.y), (0.0, 2.0))

    def test_colisao_no_meio_da_curva(self):
        """Simula colisão WALL, TRAIL, HEAD e DISC no meio da curva com roll > 20°."""
        dt = 1.0 / 60.0
        for reason in ("WALL", "TRAIL", "HEAD", "DISC"):
            with self.subTest(reason=reason):
                mm = MotionModel(100)
                mm.reset(
                    _make_frame(
                        tick=0,
                        alpha=0.0,
                        phase=PHASE_WAITING,
                        bikes={0: BikeState(0, (10, 10), (10, 10), "R", True)},
                    )
                )
                for k in range(1, 7):
                    mm.update(
                        _make_frame(tick=1, alpha=k / 6.0, bikes={0: BikeState(0, (10, 10), (11, 10), "R", True)}),
                        dt,
                    )
                for k in range(1, 7):
                    pre_p = mm.update(
                        _make_frame(tick=2, alpha=k / 6.0, bikes={0: BikeState(0, (11, 10), (11, 11), "D", True)}),
                        dt,
                    )[0]

                self.assertGreater(abs(pre_p.roll_deg), 20.0)
                ev = [GfxEvent(kind=EVENT_ELIMINATED, tick=3, pid=0, cell=(11, 11), reason=reason)]

                if reason == "DISC":
                    p_disc = mm.update(
                        _make_frame(
                            tick=3,
                            alpha=1.0 / 6.0,
                            bikes={0: BikeState(0, (11, 11), (11, 11), "D", False, "DISC")},
                            events=ev,
                        ),
                        dt,
                    )[0]
                    self.assertFalse(p_disc.alive)
                    self.assertAlmostEqual(p_disc.x, pre_p.x, places=7)
                    self.assertAlmostEqual(p_disc.y, pre_p.y, places=7)
                    self.assertAlmostEqual(p_disc.heading_deg, pre_p.heading_deg, places=7)
                    self.assertEqual(p_disc.roll_deg, 0.0)
                    self.assertEqual(p_disc.speed, 0.0)
                    self.assertEqual(mm.pop_impacts(), [(0, (pre_p.x, pre_p.y), "DISC")])
                    self.assertEqual(mm.pop_impacts(), [])
                    continue

                prev_p = pre_p
                impacts = []
                for k in range(1, 7):
                    a = k / 6.0
                    p = mm.update(
                        _make_frame(
                            tick=3,
                            alpha=a,
                            bikes={0: BikeState(0, (11, 11), (11, 11), "D", False, reason)},
                            events=(ev if k == 1 else []),
                        ),
                        dt,
                    )[0]
                    # Zero salto espacial ou angular no frame de eliminação e na aproximação
                    self.assertLessEqual(math.hypot(p.x - prev_p.x, p.y - prev_p.y), 0.35)
                    self.assertLessEqual(abs(_angle_diff(p.heading_deg, prev_p.heading_deg)), 15.0)
                    # Roll amortece em direção a zero sem aumentar nem inverter sinal
                    self.assertGreaterEqual(p.roll_deg, 0.0)
                    self.assertLessEqual(abs(p.roll_deg), abs(prev_p.roll_deg) + 1e-6)
                    if a < 0.5 - 1e-6:
                        self.assertTrue(p.alive)
                        self.assertEqual(mm.pop_impacts(), [])
                    else:
                        self.assertFalse(p.alive)
                        self.assertAlmostEqual(p.x, 11.0, places=6)
                        self.assertAlmostEqual(p.y, 11.5, places=6)
                        self.assertEqual(p.roll_deg, 0.0)
                        self.assertEqual(p.speed, 0.0)
                    impacts.extend(mm.pop_impacts())
                    prev_p = p

                self.assertEqual(impacts, [(0, (11.0, 11.5), reason)])
                self.assertEqual(mm.pop_impacts(), [])


if __name__ == "__main__":
    unittest.main()
