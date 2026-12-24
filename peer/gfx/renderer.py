"""Processo filho de renderização 3D em Panda3D (integração completa).

Executado via `multiprocessing.get_context('spawn')`. Recebe mensagens
`RESET`, `RECORD`, `META` e `CLOSE` pelo Pipe, avança `Timeline` + módulos de
movimento, cena, motos, rastros, efeitos, câmera e HUD a ~60 FPS e devolve
`READY`, `KEY` e `CLOSED`.

Regra estrita: nunca usar `print()` neste módulo; todo diagnóstico vai para
arquivo em `logs/`.
"""

import logging
import os
import time

from peer.gfx.ascii_post import AsciiPostFX, QUALITY_PRESETS, parse_ascii_post_flag
from peer.gfx.bikes import BikeManager
from peer.gfx.bridge import (
    MSG_CLOSE,
    MSG_META,
    MSG_RECORD,
    MSG_RESET,
    drain_pipe,
    make_closed,
    make_key,
    make_ready,
)
from peer.gfx.camera import CameraRig, MOUSE_LOOK_SENSITIVITY_DEG_PER_PX
from peer.gfx.fx import FxManager
from peer.gfx.hud import Hud
from peer.gfx.inputmap import InputFilter, fire_key_base, map_mouse_action
from peer.gfx.motion import MotionModel
from peer.gfx.palette import BG_COLOR, POWERUP_COLORS, WALL_COLOR, player_color
from peer.gfx.scene import ArenaScene
from peer.gfx.state import EVENT_END, PHASE_ENDED, PHASE_PLAYING
from peer.gfx.timeline import Timeline
from peer.gfx.trails import TrailManager

TARGET_FPS = 60.0
FRAME_DT = 1.0 / TARGET_FPS


def _configurar_log_renderizador() -> logging.Logger:
    """Configura log em arquivo `logs/gfx_renderer_<pid>.log` sem usar stdout."""
    os.makedirs("logs", exist_ok=True)
    logger = logging.getLogger("dualnode.gfx.renderer")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except OSError:
            pass
    caminho = os.path.join("logs", f"gfx_renderer_{os.getpid()}.log")
    handler = logging.FileHandler(caminho, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def _env_flag(nome: str) -> bool:
    return os.environ.get(nome, "").strip().lower() in ("1", "true", "yes", "on")


def _ajustar_plano_distante(base, width: int, height: int) -> None:
    """Garante plano distante suficiente para cúpula do céu e skyline sem corte."""
    cam_lens = getattr(base, "camLens", None)
    if cam_lens is None:
        return
    try:
        span = max(int(width), int(height), 1)
        far_min = max(600.0, span * 6.0)
        if hasattr(cam_lens, "getFar") and hasattr(cam_lens, "setFar"):
            cam_lens.setFar(max(float(cam_lens.getFar()), far_min))
    except Exception:
        pass


def _abrir_showbase(offscreen: bool, logger: logging.Logger):
    """Configura PRC e abre `ShowBase` (onscreen ou offscreen)."""
    import builtins
    from panda3d.core import loadPrcFileData

    os.makedirs("logs", exist_ok=True)
    panda_log = os.path.join("logs", f"panda3d_{os.getpid()}.log")
    loadPrcFileData("dualnode-base", "audio-library-name null")
    loadPrcFileData("dualnode-base", "window-title DualNode 3D")
    loadPrcFileData("dualnode-base", "sync-video false")
    loadPrcFileData("dualnode-base", "win-size 1280 720")
    loadPrcFileData("dualnode-base", f"notify-output {panda_log}")
    loadPrcFileData("dualnode-base", "notify-level warning")

    from direct.showbase.ShowBase import ShowBase
    from panda3d.core import unloadPrcFile

    if offscreen:
        loadPrcFileData("dualnode-offscreen", "window-type offscreen")
        page = loadPrcFileData("dualnode-offscreen-disp", "load-display p3headlessgl")

        try:
            base = ShowBase()
            if getattr(base, "win", None) is None:
                raise RuntimeError("ShowBase abriu sem janela em p3headlessgl")
            logger.info("ShowBase aberto em offscreen via p3headlessgl")
            return base
        except Exception as e:
            logger.warning("p3headlessgl falhou (%s); tentando p3tinydisplay", e)
            base_ant = getattr(builtins, "base", None)
            if base_ant is not None:
                try:
                    base_ant.destroy()
                except Exception as exc:
                    logger.debug("Erro ao limpar ShowBase parcial: %s", exc)
            try:
                unloadPrcFile(page)
            except Exception as exc:
                logger.debug("Erro ao descarregar pagina PRC: %s", exc)
            loadPrcFileData("dualnode-offscreen-fallback", "load-display p3tinydisplay")
            base = ShowBase()
            if getattr(base, "win", None) is None:
                raise RuntimeError("ShowBase abriu sem janela em p3tinydisplay")
            logger.info("ShowBase aberto em offscreen via p3tinydisplay")
            return base

    base = ShowBase()
    if getattr(base, "win", None) is None:
        raise RuntimeError("ShowBase onscreen abriu sem janela")
    logger.info("ShowBase aberto em janela onscreen")
    return base


def _salvar_screenshot(base, caminho: str, logger: logging.Logger, frame_count: int) -> None:
    from panda3d.core import Filename

    if getattr(base, "win", None) is None:
        logger.warning("Janela indisponivel para screenshot em %s", caminho)
        return
    parent_dir = os.path.dirname(os.path.abspath(caminho))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    ok = base.win.saveScreenshot(Filename.fromOsSpecific(os.path.abspath(caminho)))
    if ok:
        logger.info("Captura offscreen salva em %s (frame=%d)", caminho, frame_count)
    else:
        logger.warning("Falha ao salvar captura offscreen em %s (frame=%d)", caminho, frame_count)


def _parse_int_opt(
    valor,
    default: int | None,
    nome: str,
    logger: logging.Logger,
    *,
    min_val: int = 0,
) -> int | None:
    """Converte opção/variável de ambiente inteira com fallback seguro em caso de erro."""
    if valor is None or valor == "":
        return default
    if isinstance(valor, (bool, float)):
        logger.warning("Valor nao inteiro para %s (%r); usando %r", nome, valor, default)
        return default
    try:
        parsed = int(valor)
    except (TypeError, ValueError, OverflowError):
        logger.warning("Valor inteiro invalido para %s (%r); usando %r", nome, valor, default)
        return default
    if parsed < min_val:
        logger.warning("Valor negativo/abaixo do minimo para %s (%r); usando %r", nome, valor, default)
        return default
    return parsed


def run_renderer(conn, options: dict | None = None) -> None:
    """Ponto de entrada do processo filho de renderização 3D."""
    opts = dict(options or {})
    logger = _configurar_log_renderizador()
    quality = str(opts.get("quality", "medium")).lower()
    offscreen = bool(opts.get("offscreen")) or _env_flag("DUALNODE_OFFSCREEN")
    screenshot_path = opts.get("screenshot_path") or os.environ.get("DUALNODE_SCREENSHOT")
    screenshot_frames_raw = opts.get("screenshot_frames")
    if screenshot_frames_raw is None or screenshot_frames_raw == "":
        screenshot_frames_raw = os.environ.get("DUALNODE_SCREENSHOT_FRAMES")
    parsed_frames = _parse_int_opt(
        screenshot_frames_raw, 18, "DUALNODE_SCREENSHOT_FRAMES", logger, min_val=1
    )
    screenshot_frames = 18 if parsed_frames is None else parsed_frames
    screenshot_tick_raw = opts.get("screenshot_tick")
    if screenshot_tick_raw is None or screenshot_tick_raw == "":
        screenshot_tick_raw = os.environ.get("DUALNODE_SCREENSHOT_TICK")
    screenshot_tick = _parse_int_opt(
        screenshot_tick_raw, None, "DUALNODE_SCREENSHOT_TICK", logger, min_val=0
    )
    screenshot_phase = opts.get("screenshot_phase") or os.environ.get("DUALNODE_SCREENSHOT_PHASE")
    ascii_post_opt = opts.get("ascii_post")
    ascii_post_enabled = parse_ascii_post_flag(
        ascii_post_opt if ascii_post_opt is not None else os.environ.get("DUALNODE_ASCII_POST"),
        default=True,
    )
    hud_ascii = bool(opts.get("hud_ascii")) or _env_flag("DUALNODE_HUD_ASCII")
    ascii_preset = str(opts.get("ascii_preset") or quality).lower()
    if ascii_preset not in QUALITY_PRESETS:
        ascii_preset = "medium"

    base = None
    closed_sent = False
    scene = None
    bikes = None
    trails = None
    fx = None
    camera = None
    hud = None
    ascii_post = None

    def enviar_seguro(msg: dict) -> bool:
        try:
            conn.send(msg)
            return True
        except (BrokenPipeError, EOFError, OSError, ValueError):
            return False

    try:
        base = _abrir_showbase(offscreen, logger)
    except Exception as exc:
        logger.error("Falha ao inicializar Panda3D/janela: %s", exc)
        enviar_seguro(make_closed(str(exc)))
        try:
            conn.close()
        except OSError:
            pass
        return

    try:
        base.disableMouse()
        base.setBackgroundColor(*BG_COLOR, 1.0)
        _ajustar_plano_distante(base, 200, 140)

        timeline = Timeline()
        motion = MotionModel()
        scene = ArenaScene(base, 200, 140, quality=quality)
        bikes = BikeManager(base, scene, quality=quality)
        trails = TrailManager(base, scene, quality=quality)
        camera = CameraRig(base, scene)
        fx = FxManager(base, scene, quality=quality, on_shake=camera.shake)
        hud = Hud(base, quality=quality)
        ascii_post = AsciiPostFX(
            preset=ascii_preset,
            enabled=ascii_post_enabled,
            hud_ascii=hud_ascii,
        )
        ascii_post.setup(base, base.render, base.cam)
        input_filter = InputFilter()

        running = True
        ultimo_frame = None
        last_my_pid = None
        last_names: dict[int, str] = {}
        parent_pid = os.getppid()
        fire_keys_held: set[str] = set()
        last_fire_sent_t = 0.0
        mouse_look_captured = False
        mouse_look_paused = False
        mouse_abs_fallback = False
        mouse_prev_xy: tuple[int, int] | None = None
        win_has_focus = True

        def set_mouse_capture(want: bool) -> None:
            nonlocal mouse_look_captured, mouse_abs_fallback, mouse_prev_xy
            if offscreen or base.win is None:
                mouse_look_captured = False
                mouse_prev_xy = None
                return
            want_eff = bool(want) and win_has_focus
            if want_eff == mouse_look_captured:
                return
            try:
                from panda3d.core import WindowProperties

                wp = WindowProperties()
                if want_eff:
                    wp.setCursorHidden(True)
                    wp.setMouseMode(WindowProperties.M_relative)
                    base.win.requestProperties(wp)
                    actual = base.win.getProperties()
                    mode_ok = (
                        actual is not None
                        and actual.hasMouseMode()
                        and actual.getMouseMode() == WindowProperties.M_relative
                    )
                    mouse_abs_fallback = not mode_ok
                    if mouse_abs_fallback:
                        cx = max(1, int(base.win.getXSize()) // 2)
                        cy = max(1, int(base.win.getYSize()) // 2)
                        base.win.movePointer(0, cx, cy)
                    mouse_prev_xy = None
                else:
                    wp.setCursorHidden(False)
                    wp.setMouseMode(WindowProperties.M_absolute)
                    base.win.requestProperties(wp)
                    mouse_abs_fallback = False
                    mouse_prev_xy = None
                mouse_look_captured = want_eff
            except Exception as exc:
                logger.debug("Falha ao alternar captura de mouse: %s", exc)
                mouse_look_captured = False
                mouse_prev_xy = None

        def on_close_request(*_args) -> None:
            nonlocal running
            logger.info("Pedido de fechamento da janela recebido")
            running = False

        if base.win is not None and hasattr(base.win, "setCloseRequestEvent"):
            base.win.setCloseRequestEvent("dualnode-win-close")
            base.accept("dualnode-win-close", on_close_request)

        def on_button_down(btn_name: str) -> None:
            nonlocal running, last_fire_sent_t, mouse_look_paused
            btn_norm = str(btn_name or "").strip().lower()
            if btn_norm in ("lalt", "ralt", "alt"):
                if not offscreen and input_filter.accept_event(btn_name):
                    mouse_look_paused = not mouse_look_paused
                    if mouse_look_paused:
                        set_mouse_capture(False)
                return

            m_action = map_mouse_action(btn_name)
            if m_action is not None:
                if m_action == "ZOOM_IN":
                    camera.adjust_zoom(1.0)
                elif m_action == "ZOOM_OUT":
                    camera.adjust_zoom(-1.0)
                elif m_action == "RESET_LOOK":
                    camera.reset_mouse_look()
                elif m_action == "FOCUS_LOOK":
                    mouse_look_paused = False
                return

            if btn_norm in ("f2", "f3", "f4"):
                if not input_filter.accept_event(btn_name):
                    return
                if ascii_post is not None:
                    if btn_norm == "f2":
                        logger.info("AsciiPostFX alternado: enabled=%s", ascii_post.toggle())
                    elif btn_norm == "f3":
                        logger.info("AsciiPostFX preset: %s", ascii_post.cycle_preset())
                    elif btn_norm == "f4":
                        logger.info("AsciiPostFX rampa: %s", ascii_post.cycle_ramp())
                return

            f_base = fire_key_base(btn_name)
            if f_base is not None:
                fire_keys_held.add(f_base)
            my_dir = None
            if (
                ultimo_frame is not None
                and ultimo_frame.phase != PHASE_ENDED
                and ultimo_frame.my_pid in ultimo_frame.bikes
            ):
                bike = ultimo_frame.bikes[ultimo_frame.my_pid]
                if bike.alive:
                    my_dir = bike.dir

            cmd, ui_action = input_filter.process_event(
                btn_name,
                my_dir=my_dir,
                camera_mode=camera.mode,
                view_yaw_offset_deg=(camera.look_yaw_deg if camera.mode == "CHASE" else 0.0),
            )
            if ui_action == "TOGGLE_CAMERA":
                camera.cycle_mode()
                return
            if ui_action == "TOGGLE_FIRST_PERSON":
                camera.toggle_first_person()
                return
            if ui_action == "SPECTATE_NEXT":
                camera.next_spectate_target(ultimo_frame)
                return
            if ui_action == "TOGGLE_DEBUG":
                hud.toggle_debug()
                return
            if ui_action == "TOGGLE_MUTE":
                return

            if cmd is not None:
                if cmd in ("FIRE", "USE_SPEED", "USE_GHOST"):
                    if ultimo_frame is not None and ultimo_frame.phase == PHASE_ENDED:
                        cmd = "ANY"
                    elif cmd == "FIRE":
                        last_fire_sent_t = time.monotonic()
                enviar_seguro(make_key(cmd))
                if cmd == "QUIT":
                    running = False

        def on_button_up(btn_name: str) -> None:
            f_base = fire_key_base(btn_name)
            if f_base is not None:
                fire_keys_held.discard(f_base)
            input_filter.on_button_up(btn_name)

        def on_window_event(win) -> None:
            nonlocal win_has_focus
            if win is None or win != base.win:
                return
            try:
                props = win.getProperties()
                if props is not None:
                    win_has_focus = bool(props.getForeground())
                    if not win_has_focus:
                        input_filter.reset()
                        fire_keys_held.clear()
                        set_mouse_capture(False)
                if ascii_post is not None and hasattr(win, "getXSize") and hasattr(win, "getYSize"):
                    w, h = int(win.getXSize()), int(win.getYSize())
                    if w > 0 and h > 0:
                        ascii_post.resize(w, h)
            except (AttributeError, RuntimeError):
                pass

        if getattr(base, "buttonThrowers", None):
            bt_node = base.buttonThrowers[0].node()
            bt_node.setButtonDownEvent("dualnode-btn-down")
            bt_node.setButtonUpEvent("dualnode-btn-up")
            base.accept("dualnode-btn-down", on_button_down)
            base.accept("dualnode-btn-up", on_button_up)
        base.accept("window-event", on_window_event)

        enviar_seguro(make_ready({"offscreen": offscreen, "quality": quality}))

        prev_t = time.monotonic()
        frame_count = 0
        screenshot_saved = False

        while running:
            if os.name != "nt" and os.getppid() != parent_pid:
                logger.info("Processo pai encerrou; saindo do renderizador")
                break
            if base.win is None or (hasattr(base.win, "isClosed") and base.win.isClosed()):
                logger.info("Janela foi fechada pelo usuario")
                break

            msgs, pipe_fechado = drain_pipe(conn)
            for msg in msgs:
                tipo = msg.get("t")
                if tipo == MSG_CLOSE:
                    running = False
                    break
                if tipo == MSG_RESET:
                    w = int(msg.get("width", 40))
                    h = int(msg.get("height", 20))
                    tick_ms = int(msg.get("tick_ms", 100))
                    reset_tick = int(msg.get("tick", 0))
                    alive_map = msg.get("alive") or {}
                    reasons_map = msg.get("reasons") or {}
                    timeline.reset(
                        w,
                        h,
                        msg.get("players", ()),
                        tick_ms,
                        tick=reset_tick,
                        cells=msg.get("cells"),
                        alive=alive_map,
                        reasons=reasons_map,
                        result=msg.get("result"),
                        countdown_ms=msg.get("countdown_ms"),
                        t_welcome=msg.get("t_welcome"),
                        powerups=msg.get("powerups"),
                        powerup_respawns=msg.get("powerup_respawns"),
                        speed_timers=msg.get("speed_timers"),
                        ghost_timers=msg.get("ghost_timers"),
                        speed_charges=msg.get("speed_charges"),
                        ghost_charges=msg.get("ghost_charges"),
                        ammo=msg.get("ammo"),
                        shoot_cooldowns=msg.get("shoot_cooldowns"),
                        bullets=msg.get("bullets"),
                        boost_timers=msg.get("boost_timers"),
                        portal_cooldowns=msg.get("portal_cooldowns"),
                    )
                    if last_my_pid is not None or last_names:
                        timeline.set_meta(my_pid=last_my_pid, names=last_names)

                    dim_mudou = w > 0 and h > 0 and (w != scene.width or h != scene.height)
                    if dim_mudou:
                        if ascii_post is not None:
                            ascii_post.destroy()
                        scene.destroy()
                        scene = ArenaScene(base, w, h, quality=quality)
                        trails.scene = scene
                        fx.scene = scene
                        camera.set_scene(scene)
                        if ascii_post is not None:
                            ascii_post.setup(base, base.render, base.cam)
                    elif reset_tick == 0:
                        camera.set_scene(scene)

                    _ajustar_plano_distante(base, w, h)
                    fx.reset()
                    trails.destroy()
                    trails = TrailManager(base, scene, quality=quality)
                    if msg.get("cells"):
                        heads = {
                            int(p["pid"]): (int(p["x"]), int(p["y"]))
                            for p in msg.get("players", ())
                            if isinstance(p, dict) and "pid" in p and "x" in p and "y" in p
                        }
                        trails.rebuild_from_cells(msg["cells"], heads=heads)

                    input_filter.reset()
                    fire_keys_held.clear()
                    bikes.destroy()
                    bikes = BikeManager(base, scene, quality=quality)
                    bikes.set_meta(my_pid=last_my_pid, names=last_names)

                    sample_inicial = timeline.sample(time.monotonic())
                    ultimo_frame = sample_inicial
                    motion.reset(sample_inicial)
                    for pid, bike in sample_inicial.bikes.items():
                        bikes.spawn(pid, player_color(pid))
                        if not bike.alive:
                            bikes.kill(pid, bike.reason)
                            trails.on_eliminated(pid)
                    camera.update(0.0, sample_inicial, {})
                    hud.set_camera_mode(camera.mode, distance=camera.chase_distance)
                    hud.update(sample_inicial, 0.0)
                elif tipo == MSG_RECORD:
                    timeline.push_record(msg["rec"])
                elif tipo == MSG_META:
                    if "my_pid" in msg and msg.get("my_pid") is not None:
                        last_my_pid = msg.get("my_pid")
                    if msg.get("names"):
                        last_names = {int(k): str(v) for k, v in msg["names"].items()}
                    timeline.set_meta(
                        my_pid=msg.get("my_pid"),
                        names=msg.get("names"),
                        status=msg.get("status"),
                        result=msg.get("result"),
                        confirming=msg.get("confirming"),
                    )
                    bikes.set_meta(my_pid=msg.get("my_pid"), names=msg.get("names"))

            if not running or pipe_fechado:
                if pipe_fechado:
                    logger.info("Pipe encerrado pelo processo pai")
                break

            now = time.monotonic()
            dt = max(0.0, min(now - prev_t, 0.1))
            prev_t = now

            frame = timeline.sample(now)
            ultimo_frame = frame
            if (
                fire_keys_held
                and frame.phase == PHASE_PLAYING
                and frame.my_pid in frame.bikes
                and frame.bikes[frame.my_pid].alive
            ):
                fire_interval = max(0.04, (frame.tick_ms / 1000.0) * 0.85)
                if (now - last_fire_sent_t) >= fire_interval:
                    enviar_seguro(make_key("FIRE"))
                    last_fire_sent_t = now
            poses = motion.update(frame, dt)

            # Impactos sincronizados com a aproximação física do MotionModel
            for pid, impact_xy, reason in motion.pop_impacts():
                bikes.kill(pid, reason)
                trails.on_eliminated(pid)
                wx, wy = scene.grid_to_world(impact_xy[0], impact_xy[1])
                fx.explode(pid, (wx, wy), player_color(pid), reason)
                scene.flash((wx, wy), player_color(pid), strength=1.0)

            # Impactos de balas e coleta de super poderes
            for owner, hx, hy, _kind in getattr(frame, "bullet_hits", ()):
                wx, wy = scene.grid_to_world(hx, hy)
                col = player_color(int(owner))
                fx.emit_bullet_hit((wx, wy), col)
                scene.flash((wx, wy), col, strength=0.65)

            for _ppid, px, py, kind in getattr(frame, "powerups_picked", ()):
                wx, wy = scene.grid_to_world(px, py)
                col = POWERUP_COLORS.get(kind, (1.0, 1.0, 1.0))
                fx.emit_powerup_pickup((wx, wy), col)
                scene.flash((wx, wy), col, strength=0.75)

            for spid in getattr(frame, "speed_activated", ()):
                pose_s = poses.get(int(spid))
                if pose_s is not None:
                    wx, wy = scene.grid_to_world(pose_s.x, pose_s.y)
                    scene.flash((wx, wy), POWERUP_COLORS["SPEED"], strength=0.85)
            for gpid in getattr(frame, "ghost_activated", ()):
                pose_g = poses.get(int(gpid))
                if pose_g is not None:
                    wx, wy = scene.grid_to_world(pose_g.x, pose_g.y)
                    scene.flash((wx, wy), POWERUP_COLORS["GHOST"], strength=0.85)

            # Celebração de fim de partida
            for ev in frame.events:
                if ev.kind == EVENT_END and ev.result is not None:
                    winner = ev.result.get("winner") if isinstance(ev.result, dict) else None
                    if winner is not None and winner in poses:
                        wp = poses[winner]
                        wx, wy = scene.grid_to_world(wp.x, wp.y)
                        fx.celebrate(winner, (wx, wy), player_color(winner))
                    elif winner is not None and winner in frame.bikes:
                        c = frame.bikes[winner].cell
                        wx, wy = scene.grid_to_world(c[0], c[1])
                        fx.celebrate(winner, (wx, wy), player_color(winner))
                    else:
                        fx.celebrate(None, (0.0, 0.0), WALL_COLOR)

            # Faíscas em curvas, pulso de propulsor e faíscas residuais em carcaças abatidas
            for pid, pose in poses.items():
                wx, wy = scene.grid_to_world(pose.x, pose.y)
                if pose.alive:
                    fx.emit_curve_sparks(
                        pid,
                        (wx, wy),
                        pose.heading_deg,
                        pose.roll_deg,
                        player_color(pid),
                    )
                    fx.emit_thruster_pulse(
                        pid,
                        (wx, wy),
                        pose.heading_deg,
                        pose.speed,
                        player_color(pid),
                    )
                else:
                    bike_st = frame.bikes.get(pid) if frame is not None else None
                    if bike_st is not None and bike_st.reason != "DISC":
                        fx.emit_wreck_sparks(pid, (wx, wy), player_color(pid))

            want_capture = (
                not offscreen
                and not mouse_look_paused
                and win_has_focus
                and frame.phase != PHASE_ENDED
                and camera.mode in ("CHASE", "FIRST_PERSON", "SPECTATE")
            )
            set_mouse_capture(want_capture)
            if mouse_look_captured and base.win is not None:
                try:
                    ptr = base.win.getPointer(0)
                    if ptr is not None and ptr.getInWindow():
                        px, py = int(ptr.getX()), int(ptr.getY())
                        if mouse_abs_fallback:
                            cx = max(1, int(base.win.getXSize()) // 2)
                            cy = max(1, int(base.win.getYSize()) // 2)
                            dx, dy = px - cx, py - cy
                            if dx != 0 or dy != 0:
                                base.win.movePointer(0, cx, cy)
                                if abs(dx) <= 400 and abs(dy) <= 400:
                                    camera.apply_mouse_look(
                                        -dx * MOUSE_LOOK_SENSITIVITY_DEG_PER_PX,
                                        -dy * MOUSE_LOOK_SENSITIVITY_DEG_PER_PX,
                                    )
                        else:
                            if mouse_prev_xy is not None:
                                dx, dy = px - mouse_prev_xy[0], py - mouse_prev_xy[1]
                                if (dx != 0 or dy != 0) and abs(dx) <= 400 and abs(dy) <= 400:
                                    camera.apply_mouse_look(
                                        -dx * MOUSE_LOOK_SENSITIVITY_DEG_PER_PX,
                                        -dy * MOUSE_LOOK_SENSITIVITY_DEG_PER_PX,
                                    )
                            mouse_prev_xy = (px, py)
                except Exception as exc:
                    logger.debug("Leitura de mouse-look falhou: %s", exc)

            fx.update(dt)
            camera.update(dt, frame, poses)
            bikes.apply(poses, frame=frame, dt=dt, camera_mode=camera.mode)
            scene.set_bike_lights(bikes.active_bike_lights(frame))
            scene.update(dt, frame)
            trails.update(poses, frame)
            hud.set_camera_mode(camera.mode, distance=camera.chase_distance)
            hud.update(frame, dt)

            base.taskMgr.step()
            frame_count += 1

            if screenshot_path and not screenshot_saved and frame.width > 0:
                cond_frames = frame_count >= screenshot_frames
                cond_tick = screenshot_tick is None or frame.tick >= screenshot_tick
                cond_phase = (
                    screenshot_phase is None
                    or frame.phase == str(screenshot_phase).strip().upper()
                )
                if cond_frames and cond_tick and cond_phase:
                    _salvar_screenshot(base, screenshot_path, logger, frame_count)
                    screenshot_saved = True

            elapsed = time.monotonic() - now
            restante = FRAME_DT - elapsed
            if restante > 0.001:
                time.sleep(restante)

        closed_sent = enviar_seguro(make_closed("normal"))
    except KeyboardInterrupt:
        logger.info("Renderizador interrompido por KeyboardInterrupt")
        closed_sent = enviar_seguro(make_closed("interrupted"))
    except Exception:
        logger.exception("Erro fatal no loop do renderizador 3D")
        closed_sent = enviar_seguro(make_closed("renderer_error"))
    finally:
        if not offscreen and base is not None and getattr(base, "win", None) is not None:
            try:
                from panda3d.core import WindowProperties

                wp_rel = WindowProperties()
                wp_rel.setCursorHidden(False)
                wp_rel.setMouseMode(WindowProperties.M_absolute)
                base.win.requestProperties(wp_rel)
            except Exception:
                pass
        for obj in (ascii_post, hud, fx, trails, bikes, camera, scene):
            if obj is not None:
                try:
                    obj.destroy()
                except Exception:
                    pass
        if not closed_sent:
            enviar_seguro(make_closed("shutdown"))
        if base is not None:
            try:
                base.destroy()
            except Exception:
                pass
        try:
            conn.close()
        except OSError:
            pass
