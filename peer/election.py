"""peer/election.py - Regras puras de eleicao e migracao de host do DualNode.

Mantem a logica deterministica de selecao de candidato, validacao de mensagens
de eleicao e reconstrucao do estado de jogo (common/game_logic.py) fora do
codigo de socket, facilitando testes unitarios e garantindo que todos os peers
converjam para exatamente o mesmo novo host.
"""

from common.game_logic import aplicar_registro, reconstruir_estado_welcome

TIPOS_ELEICAO = ("ELECTION", "ELECTION_OK", "NEW_HOST")


def _inteiro(valor):
    return isinstance(valor, int) and not isinstance(valor, bool)


def chave_prioridade(tick, alive, pid):
    """Chave comparavel de prioridade na eleicao (maior tupla vence).

    Ordem deterministica:
      1. Maior `tick` conhecido (garante continuidade sem rollback de historico);
      2. Jogador vivo (`alive=True`) antes de espectador (`alive=False`);
      3. Menor `pid` (slot) como desempate deterministico.
    """
    return (int(tick), 1 if alive else 0, -int(pid))


def escolher_vencedor(candidatos):
    """Escolhe o novo host deterministico a partir de {pid: {"tick", "alive"}}.

    Devolve o pid vencedor ou None se candidatos estiver vazio.
    """
    if not candidatos:
        return None
    return max(
        candidatos.keys(),
        key=lambda pid: chave_prioridade(
            candidatos[pid]["tick"], candidatos[pid]["alive"], pid
        ),
    )


def validar_msg_eleicao(msg, match_id, remetente_pid):
    """Confere integridade de uma mensagem ELECTION / ELECTION_OK / NEW_HOST.

    Exige que:
      - o tipo esteja em TIPOS_ELEICAO;
      - a partida ('m') coincida com match_id;
      - o campo 'pid' coincida com o dono do endereco de origem (anti-spoofing);
      - 'epoch' seja inteiro >= 1 e 'tick' seja inteiro >= 0;
      - 'alive' seja bool em ELECTION e ELECTION_OK.
    """
    if not isinstance(msg, dict):
        return False
    tipo = msg.get("t")
    if tipo not in TIPOS_ELEICAO:
        return False
    if msg.get("m") != match_id:
        return False
    if msg.get("pid") != remetente_pid:
        return False
    epoch = msg.get("epoch")
    tick = msg.get("tick")
    if not (_inteiro(epoch) and epoch >= 1):
        return False
    if not (_inteiro(tick) and tick >= 0):
        return False
    if tipo in ("ELECTION", "ELECTION_OK") and not isinstance(msg.get("alive"), bool):
        return False
    return True


def estado_do_welcome(state):
    """Reconstroi o estado de jogo (common/game_logic.py) a partir do WELCOME."""
    return reconstruir_estado_welcome(state)


def clonar_estado(estado):
    """Copia rasa dos dicionarios internos de um estado do game_logic."""
    return {
        "width": estado["width"],
        "height": estado["height"],
        "heads": dict(estado["heads"]),
        "dirs": dict(estado["dirs"]),
        "alive": dict(estado["alive"]),
        "cells": dict(estado["cells"]),
        "trails": {p: list(t) for p, t in estado.get("trails", {}).items()},
        "max_trail_length": estado.get("max_trail_length"),
        "obstacles": set(estado.get("obstacles", set())),
        "boost_pads": set(estado.get("boost_pads", set())),
        "portals": dict(estado.get("portals", {})),
        "boost_timers": dict(estado.get("boost_timers", {})),
        "portal_cooldowns": dict(estado.get("portal_cooldowns", {})),
        "powerups": dict(estado.get("powerups", {})),
        "powerup_respawns": dict(estado.get("powerup_respawns", {})),
        "speed_timers": dict(estado.get("speed_timers", {})),
        "ghost_timers": dict(estado.get("ghost_timers", {})),
        "speed_charges": dict(estado.get("speed_charges", {})),
        "ghost_charges": dict(estado.get("ghost_charges", {})),
        "ammo": dict(estado.get("ammo", {})),
        "shoot_cooldowns": dict(estado.get("shoot_cooldowns", {})),
        "bullets": [dict(b) if isinstance(b, dict) else list(b) for b in estado.get("bullets", ())],
    }


def aplicar_registro_seguro(estado, registro):
    """Aplica um registro de ciclo ao estado, tolerando registros sinteticos de testes."""
    if estado is None:
        return None
    # Em partidas reais todo pid em mv existe em heads; se um teste sintetico
    # passar um pid ausente, evitamos KeyError sem alterar a logica normal.
    if all(p in estado["heads"] for p, _, _ in registro.get("mv", ())):
        return aplicar_registro(estado, registro)
    novo = clonar_estado(estado)
    for p, x, y in registro.get("mv", ()):
        novo["heads"][p] = (x, y)
        novo["cells"][(x, y)] = p
    for p, _ in registro.get("el", ()):
        novo["alive"][p] = False
    return novo
