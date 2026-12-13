"""Ponto de entrada do jogador DualNode.

Uso: python3 main.py --name Alice --udp-port 6001
     python3 main.py --demo      (abre a interface local, sem rede)
"""
import logging
import os
import select
import sys
import time

from common import integrity
from common.config import ConfigError, build_parser, load_config
from peer.gfx import configurar_ui, criar_ui
from peer.host import Host, configurar_log
from peer.lobby_client import LobbyClient, LobbyDown, LobbyError
from peer.lobby_ui import (choose_match, create_match_form, screen_connecting,
                           screen_notice, screen_room, screen_starting)
from peer.ui import ask_choice, demo

log = logging.getLogger("main")


def parse_args():
    ap = build_parser()
    ap.add_argument("--demo", action="store_true",
                    help="abre a demo da interface, sem rede")
    ap.add_argument("--ui", choices=("3d", "terminal"), default=None,
                    help="interface da partida: 3d (padrao se disponivel) ou terminal")
    ap.add_argument("--quality", choices=("low", "medium", "high"), default=None,
                    help="qualidade grafica da interface 3D (low, medium, high)")
    return load_config(parser=ap)


def conectar(cfg, nome):
    host, porta = cfg["lobby"]["host"], cfg["lobby"]["port"]
    screen_connecting(host, porta)
    ac = cfg.get("anticheat") or {}
    enviar_integridade = bool(ac.get("enabled", True)) and bool(ac.get("verify_code", True))
    lobby = LobbyClient(host, porta, nome, cfg["peer"]["udp_port"],
                        udp_host=cfg["peer"]["advertise_host"],
                        dead_ms=cfg["timeouts"]["lobby_dead_ms"],
                        send_integrity=enviar_integridade)
    lobby.connect()
    return lobby


def _ler_linha_sala(lobby, stdin_buf):
    """Aguarda uma linha do teclado ou evento do socket do lobby (Linux e Windows).

    Devolve (linha_ou_None, novo_stdin_buf). linha == "" indica EOF.
    """
    if b"\n" in stdin_buf:
        bruta, resto = stdin_buf.split(b"\n", 1)
        return bruta.decode("utf-8", errors="replace") + "\n", resto

    if os.name == "nt":
        import msvcrt
        limite = time.monotonic() + 1.0
        while time.monotonic() < limite:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    print()
                    bruta = stdin_buf.decode("utf-8", errors="replace") + "\n"
                    return bruta, b""
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch == "\x04":
                    return "", b""
                if ch == "\b":
                    stdin_buf = stdin_buf[:-1]
                else:
                    print(ch, end="", flush=True)
                    stdin_buf += ch.encode("utf-8", errors="replace")
            if lobby.fileno() >= 0:
                pronto, _, _ = select.select([lobby.fileno()], [], [], 0.05)
                if pronto:
                    return None, stdin_buf
            else:
                time.sleep(0.05)
        return None, stdin_buf

    stdin_fd = sys.stdin.fileno()
    pronto, _, _ = select.select([stdin_fd, lobby.fileno()], [], [], 1.0)
    if stdin_fd in pronto:
        pedaco = os.read(stdin_fd, 4096)
        if not pedaco:
            return "", stdin_buf
        stdin_buf += pedaco
        if b"\n" in stdin_buf:
            bruta, resto = stdin_buf.split(b"\n", 1)
            return bruta.decode("utf-8", errors="replace") + "\n", resto
    return None, stdin_buf


def sala_de_espera(lobby, sala, players, max_players, i_am_host):
    """Teclado + socket do lobby. Devolve MATCH_START ou None."""
    aviso = ""
    desenhar = True
    stdin_buf = b""
    while True:
        if desenhar:
            screen_room(sala, players, max_players, i_am_host, aviso)
            aviso = ""
            desenhar = False

        eventos = lobby.poll_events(0)
        for ev in eventos:
            tipo = ev["t"]
            if tipo == "PLAYER_JOINED":
                players = [p for p in players if p["slot"] != ev["slot"]]
                players.append({"slot": ev["slot"], "name": ev["name"]})
                aviso = f"{ev['name']} entrou na sala."
            elif tipo == "PLAYER_LEFT":
                players = [p for p in players if p["slot"] != ev["slot"]]
                aviso = f"{ev['name']} saiu da sala."
            elif tipo == "MATCH_CANCELLED":
                lobby.match_id = None
                lobby.slot = None
                screen_notice("PARTIDA CANCELADA", ev["reason"])
                return None
            elif tipo == "ERROR":
                aviso = f"{ev['code']}: {ev['msg']}"
            elif tipo == "MATCH_START":
                if lobby.match_id is None or ev.get("match_id") == lobby.match_id:
                    return ev
                log.warning("MATCH_START obsoleto ignorado (esperado=%s, recebido=%s)",
                            lobby.match_id, ev.get("match_id"))
        if eventos:
            desenhar = True
            continue

        linha, stdin_buf = _ler_linha_sala(lobby, stdin_buf)
        if linha is not None:
            texto = linha.strip().lower()
            if linha == "" or texto == "q":
                lobby.leave_match()
                return None
            if texto == "" and i_am_host:
                if len(players) < 3:
                    aviso = "Minimo de 3 jogadores para iniciar."
                else:
                    lobby.start_match()
                    aviso = "Iniciando..."
            desenhar = True


def jogar(lobby, cfg, match_start):
    """Host (host_slot) ou Client (que pode assumir como Host se o atual cair)."""
    meu_pid = lobby.slot
    host_slot = match_start.get("host_slot", 0)
    sou_host = (meu_pid == host_slot)
    players = match_start["players"]
    screen_starting(players)
    time.sleep(1)

    resultado = None
    try:
        if sou_host:
            try:
                with criar_ui() as ui:
                    host = Host(cfg, match_start, ui=ui)
                    resultado = host.run()
                    if not host.quer_sair and resultado.get("reason") != "interrompido (Ctrl+C)":
                        ui.wait_key()
            except OSError as e:
                log.error("erro ao iniciar o host: %s", e)
                resultado = {"result": "ABORT", "winner": None,
                             "reason": f"nao foi possivel iniciar o host: {e}"}
        else:
            try:
                from peer.client import Client, ErroPreparacao
            except ImportError as e:
                screen_notice("MODULO AUSENTE", f"client.py ainda nao esta pronto:\n{e}")
                return
            try:
                cli = Client(
                    cfg,
                    match_start,
                    meu_pid,
                    on_become_host=lambda pid, epoch: lobby.host_migrated(
                        match_start["match_id"], pid, epoch
                    ),
                )
            except ErroPreparacao as e:
                log.error("MATCH_START invalido para este peer: %s", e)
                resultado = {"result": "ABORT", "winner": None, "reason": str(e)}
            else:
                resultado = cli.run()
                if cli.virou_host:
                    sou_host = True

        log.info("partida terminou: %s", resultado)

        nomes = {p["slot"]: p["name"] for p in players}
        tipo = resultado.get("result")
        if tipo == "WIN":
            v = resultado.get("winner")
            texto = "Voce venceu!" if v == meu_pid else f"{nomes.get(v, v)} venceu."
        elif tipo == "DRAW":
            texto = "Empate."
        elif tipo == "HOST_LOST":
            texto = "O host caiu. Partida encerrada."
        elif tipo == "HOST_CHEATING":
            motivo = resultado.get("reason") or "código ou estado adulterado"
            texto = f"ANTI-CHEAT: trapaça ou código modificado no host!\n{motivo}"
        elif tipo == "ABORT" and resultado.get("reason"):
            texto = f"Partida encerrada: {resultado['reason']}"
        else:
            texto = "Partida encerrada."
        titulo = "ANTI-CHEAT" if tipo == "HOST_CHEATING" else "FIM DA PARTIDA"
        screen_notice(titulo, texto)

        if sou_host:
            lobby.match_end(resultado.get("winner"))   # melhor esforco
    finally:
        lobby.match_id = None
        lobby.slot = None


def main():
    try:
        cfg, args = parse_args()
    except ConfigError as e:
        print(f"Erro de configuracao: {e}")
        sys.exit(2)

    configurar_ui(ui_mode=args.ui, quality=args.quality)

    if args.demo:
        demo(ui=criar_ui())
        return

    nome = cfg["peer"]["name"] or "Jogador"
    os.makedirs("logs", exist_ok=True)
    configurar_log("logs/%s.log" % nome, nivel=cfg["debug"]["log_level"])

    ac = cfg.get("anticheat") or {}
    if ac.get("enabled", True) and ac.get("verify_code", True):
        try:
            check = integrity.verify_local_code(manifest_path=ac.get("manifest_path"))
            if not check.ok:
                log.error("Integridade local falhou: %s", check.reason)
                print(f"[ERRO ANTI-CHEAT] {check.reason}", file=sys.stderr)
                sys.exit(1)
        except (OSError, ValueError) as e:
            log.error("Manifesto de integridade indisponível ou inválido: %s", e)
            print(f"[ERRO ANTI-CHEAT] Manifesto de integridade indisponível: {e}", file=sys.stderr)
            sys.exit(1)

    print(f"DualNode - jogador {nome}")
    lobby = None
    try:
        while True:
            op = ask_choice("Menu", [
                "Criar partida",
                "Listar partidas / entrar",
                "Testar interface (demo local)",
                "Sair",
            ])
            if op == 2:
                demo(ui=criar_ui())
                continue
            if op == 3:
                break

            try:
                if lobby is None or lobby.fileno() < 0:
                    lobby = conectar(cfg, nome)

                if op == 0:
                    sala, maximo = create_match_form()
                    lobby.create_match(sala, maximo)
                    inicio = sala_de_espera(lobby, sala, [{"slot": 0, "name": nome}], maximo, True)
                else:
                    abertas = lobby.list_matches()
                    escolhida = choose_match(abertas)
                    if escolhida is None:
                        continue
                    players = lobby.join_match(escolhida)
                    info = next((m for m in abertas if m["match_id"] == escolhida), None)
                    inicio = sala_de_espera(lobby, info["name"] if info else escolhida,
                                            players, info["max_players"] if info else 4, False)
                if inicio:
                    jogar(lobby, cfg, inicio)
            except LobbyError as e:
                screen_notice("O LOBBY RECUSOU", f"{e.code}: {e.msg}")
            except LobbyDown as e:
                log.error("lobby caiu: %s", e)
                if lobby:
                    lobby.close()
                screen_notice("LOBBY INDISPONIVEL", str(e))
    except (KeyboardInterrupt, EOFError):
        print("\nSaindo...")
    finally:
        if lobby:
            lobby.close()


if __name__ == "__main__":
    main()