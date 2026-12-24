# common/protocol.py
import hashlib
import hmac
import json
import time
from collections import OrderedDict

PROTOCOL_VERSION = 1
MAX_UDP_SIZE = 1200
MAX_LINE_SIZE = 4096
VALID_DIRS = ("U", "D", "L", "R")


class FloodTracker:
    """Conta descartes por IP de origem numa janela de tempo, com memoria limitada.

    Contra a versao "contador acumulado": aqui a contagem zera a cada janela, entao
    um peer legitimo que erra de vez em quando nunca vira "flood", e cada IP gera no
    maximo UM alerta por janela (sem inundar o log). Como a origem de um datagrama
    UDP pode ser forjada, o numero de IPs rastreados e limitado (`max_ips`; os mais
    antigos saem primeiro), senao um atacante poderia encher a memoria.
    """

    def __init__(self, threshold=50, window_s=10.0, max_ips=1024, clock=time.monotonic):
        self.threshold = int(threshold)
        self.window_s = float(window_s)
        self.max_ips = max(1, int(max_ips))
        self._clock = clock
        self._ips = OrderedDict()   # ip -> [inicio_da_janela, contagem, ja_alertou]

    def registrar(self, ip):
        """Registra um descarte de `ip`. Devolve (contagem_na_janela, deve_alertar)."""
        agora = self._clock()
        ent = self._ips.get(ip)
        if ent is None or agora - ent[0] >= self.window_s:
            ent = [agora, 0, False]
        ent[1] += 1
        alertar = ent[1] >= self.threshold and not ent[2]
        if alertar:
            ent[2] = True
        self._ips[ip] = ent
        self._ips.move_to_end(ip)
        while len(self._ips) > self.max_ips:
            self._ips.popitem(last=False)
        return ent[1], alertar

    def contagem(self, ip):
        ent = self._ips.get(ip)
        return ent[1] if ent else 0

    def __len__(self):
        return len(self._ips)


# NOTA: as tres funcoes de HMAC abaixo ainda NAO sao usadas pelo host/cliente. Para
# autenticar UDP de verdade falta distribuir uma `session_key` secreta por partida
# (por exemplo dentro do MATCH_START, via lobby/TCP). Uma chave derivada do manifesto
# ou do codigo-fonte nao serve: o atacante tambem a conhece.
def compute_udp_hmac(session_key, msg_dict):
    """Calcula HMAC-SHA256 de uma mensagem UDP para autenticação.
    
    Serializa a mensagem (sem o campo hmac) de forma canônica e calcula HMAC.
    """
    # Cria cópia sem hmac para serialização
    msg_copy = {k: v for k, v in msg_dict.items() if k != "hmac"}
    # Serialização canônica: chaves ordenadas, sem espaços
    dados = json.dumps(msg_copy, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hmac.new(session_key, dados, hashlib.sha256).hexdigest()


def verify_udp_hmac(session_key, msg_dict):
    """Verifica HMAC-SHA256 de uma mensagem UDP.
    
    Retorna True se o HMAC for válido, False caso contrário.
    """
    received_hmac = msg_dict.get("hmac")
    if not isinstance(received_hmac, str) or not received_hmac:
        return False
    expected_hmac = compute_udp_hmac(session_key, msg_dict)
    return hmac.compare_digest(received_hmac, expected_hmac)


def add_hmac_to_msg(session_key, msg_dict):
    """Adiciona campo hmac a uma mensagem (modifica in-place)."""
    msg_dict["hmac"] = compute_udp_hmac(session_key, msg_dict)
    return msg_dict


REQUIRED_UDP = {
    # peer -> host
    "HELLO": {"m": str, "pid": int},
    "INPUT": {"m": str, "pid": int, "iseq": int, "dir": str, "ack": int},

    # host -> peer
    "WELCOME": {"m": str, "state": dict, "countdown_ms": int},
    "TICK": {"m": str, "recs": list},
    "ABORT": {"m": str, "reason": str},

    # eleição e migração de host (peer <-> peer)
    "ELECTION": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool},
    "ELECTION_OK": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool},
    "NEW_HOST": {"m": str, "pid": int, "epoch": int, "tick": int},
}

REQUIRED_TCP = {
    # jogador -> lobby
    "REGISTER": {"name": str, "udp_port": int},        # udp_host é opcional
    "CREATE_MATCH": {"name": str, "max_players": int},
    "LIST_MATCHES": {},
    "JOIN_MATCH": {"match_id": str},
    "LEAVE_MATCH": {},
    "START_MATCH": {},
    "HOST_MIGRATED": {"match_id": str, "host_slot": int, "epoch": int},
    "MATCH_END": {"winner": (int, type(None))},        # pid ou None (empate)
    "INTEGRITY_PROOF": {"nonce": str, "bundle_hash": str,
                        "hmac": str, "files": dict},
    "PING": {},
    "PONG": {},

    # lobby -> jogador
    "REGISTER_OK": {"player_id": (int, str)},          # README não fixa o tipo
    "INTEGRITY_CHALLENGE": {"nonce": str},
    "INTEGRITY_OK": {},
    "MATCH_CREATED": {"match_id": str, "slot": int},
    "MATCH_LIST": {"matches": list},
    "JOIN_OK": {"match_id": str, "slot": int, "players": list},
    "PLAYER_JOINED": {"slot": int, "name": str},
    "PLAYER_LEFT": {"slot": int, "name": str},
    "MATCH_CANCELLED": {"reason": str},
    "MATCH_START": {"match_id": str, "host_slot": int,
                    "config": dict, "players": list},
    "ERROR": {"code": str, "msg": str},
}


def _tipo_ok(valor, esperado):
    """Confere o tipo de um campo. Aceita tupla de tipos e rejeita bool onde se espera int."""
    tipos = esperado if isinstance(esperado, tuple) else (esperado,)
    if isinstance(valor, bool) and bool not in tipos:
        return False
    return isinstance(valor, tipos)


def _validar(msg, tabela):
    """Devolve msg se for válida para a tabela dada, senão None. Nunca lança exceção."""
    if not isinstance(msg, dict):
        return None
    versao = msg.get("v")
    if isinstance(versao, bool) or versao != PROTOCOL_VERSION:
        return None
    tipo = msg.get("t")
    if not isinstance(tipo, str) or tipo not in tabela:
        return None
    for campo, esperado in tabela[tipo].items():
        if campo not in msg or not _tipo_ok(msg[campo], esperado):
            return None
    if "dir" in msg and msg["dir"] not in VALID_DIRS:
        return None
    return msg


# ---------- UDP: um objeto JSON por datagrama ----------

def encode(msg):
    """dict -> bytes (um datagrama UDP)."""
    return json.dumps(msg, separators=(",", ":")).encode("utf-8")


def decode(data):
    """bytes -> dict válido, ou None para qualquer lixo. Nunca lança exceção."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_UDP_SIZE:
        return None
    try:
        msg = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return _validar(msg, REQUIRED_UDP)


# ---------- TCP: um objeto JSON por linha ----------

class LineTooLong(Exception):
    """Linha acumulada passou de MAX_LINE_SIZE sem '\\n'."""


def encode_line(msg):
    """dict -> bytes (JSON + '\\n') para enviar pelo TCP."""
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"


def decode_line(linha):
    """Uma linha (bytes, sem '\\n') -> dict válido do lobby, ou None."""
    try:
        msg = json.loads(linha.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return _validar(msg, REQUIRED_TCP)


class LineBuffer:
    """Acumula bytes do TCP e devolve as linhas completas."""

    def __init__(self):
        self._buf = b""

    def feed(self, data):
        """Recebe bytes; devolve lista de dicts (ou None para linha inválida)."""
        self._buf += data
        resultado = []
        while b"\n" in self._buf:
            linha, self._buf = self._buf.split(b"\n", 1)
            if len(linha) > MAX_LINE_SIZE:
                self._buf = b""
                raise LineTooLong()
            if linha.strip():
                resultado.append(decode_line(linha))
        if len(self._buf) > MAX_LINE_SIZE:
            self._buf = b""
            raise LineTooLong()
        return resultado 
    # ---------- Construtoras UDP (peer <-> host) ----------

def _base(tipo, **campos):
    msg = {"v": PROTOCOL_VERSION, "t": tipo}
    msg.update(campos)
    return msg


def hello(match_id, pid, nonce=None):
    msg = _base("HELLO", m=match_id, pid=pid)
    if nonce is not None:
        msg["nonce"] = nonce
    return msg


def welcome(match_id, state, countdown_ms, integrity=None, pid=None):
    msg = _base("WELCOME", m=match_id, state=state, countdown_ms=countdown_ms)
    if pid is not None:
        msg["pid"] = pid
    if integrity is not None:
        msg["integrity"] = integrity
    return msg


def input_msg(match_id, pid, iseq, direcao, ack, fseq=None, sseq=None, gseq=None):
    msg = _base("INPUT", m=match_id, pid=pid, iseq=iseq, dir=direcao, ack=ack)
    if fseq is not None and not isinstance(fseq, bool) and int(fseq) > 0:
        msg["fseq"] = int(fseq)
    if sseq is not None and not isinstance(sseq, bool) and int(sseq) > 0:
        msg["sseq"] = int(sseq)
    if gseq is not None and not isinstance(gseq, bool) and int(gseq) > 0:
        msg["gseq"] = int(gseq)
    return msg


def tick(match_id, recs, pid=None):
    msg = _base("TICK", m=match_id, recs=recs)
    if pid is not None:
        msg["pid"] = pid
    return msg


def abort(match_id, reason, pid=None):
    msg = _base("ABORT", m=match_id, reason=reason)
    if pid is not None:
        msg["pid"] = pid
    return msg


def election(match_id, pid, epoch, tick_n, alive=True):
    return _base("ELECTION", m=match_id, pid=pid, epoch=epoch, tick=tick_n, alive=bool(alive))


def election_ok(match_id, pid, epoch, tick_n, alive=True):
    return _base("ELECTION_OK", m=match_id, pid=pid, epoch=epoch, tick=tick_n, alive=bool(alive))


def new_host(match_id, pid, epoch, tick_n):
    return _base("NEW_HOST", m=match_id, pid=pid, epoch=epoch, tick=tick_n)


# ---------- Construtoras TCP: jogador -> lobby ----------

def register(name, udp_port, udp_host=None, code_hash=None):
    msg = _base("REGISTER", name=name, udp_port=udp_port)
    if udp_host is not None:
        msg["udp_host"] = udp_host
    if code_hash is not None:
        msg["code_hash"] = code_hash
    return msg


def create_match(name, max_players):
    return _base("CREATE_MATCH", name=name, max_players=max_players)


def list_matches():
    return _base("LIST_MATCHES")


def join_match(match_id):
    return _base("JOIN_MATCH", match_id=match_id)


def leave_match():
    return _base("LEAVE_MATCH")


def start_match():
    return _base("START_MATCH")


def host_migrated(match_id, host_slot, epoch):
    return _base("HOST_MIGRATED", match_id=match_id, host_slot=host_slot, epoch=epoch)


def match_end(winner):
    return _base("MATCH_END", winner=winner)


def ping():
    return _base("PING")


def pong():
    return _base("PONG")


# ---------- Construtoras TCP: lobby -> jogador ----------

def register_ok(player_id):
    return _base("REGISTER_OK", player_id=player_id)


def match_created(match_id, slot):
    return _base("MATCH_CREATED", match_id=match_id, slot=slot)


def match_list(matches):
    return _base("MATCH_LIST", matches=matches)


def join_ok(match_id, slot, players):
    return _base("JOIN_OK", match_id=match_id, slot=slot, players=players)


def player_joined(slot, name):
    return _base("PLAYER_JOINED", slot=slot, name=name)


def player_left(slot, name):
    return _base("PLAYER_LEFT", slot=slot, name=name)


def match_cancelled(reason):
    return _base("MATCH_CANCELLED", reason=reason)


def match_start(match_id, host_slot, config, players):
    return _base("MATCH_START", match_id=match_id, host_slot=host_slot,
                 config=config, players=players)


def error(code, msg):
    return _base("ERROR", code=code, msg=msg)


def integrity_challenge(nonce):
    return _base("INTEGRITY_CHALLENGE", nonce=nonce)


def integrity_proof(nonce, bundle_hash, proof_hmac, files, runtime_anomalies=None):
    msg = _base("INTEGRITY_PROOF", nonce=nonce, bundle_hash=bundle_hash,
                hmac=proof_hmac, files=files)
    if runtime_anomalies:
        msg["runtime_anomalies"] = list(runtime_anomalies)
    return msg


def integrity_ok():
    return _base("INTEGRITY_OK")
# ---------- Diagnóstico de linha TCP (para o lobby escolher o ERROR certo) ----------

def classify_line(linha):
    """Explica por que uma linha TCP foi rejeitada.

    Devolve (msg, None) se válida, ou (None, codigo) com codigo em
    "BAD_FORMAT" (não é JSON/objeto/sem 'v' e 't' corretos),
    "UNKNOWN_TYPE" (tipo que o protocolo não conhece) ou
    "INVALID_PARAM" (tipo conhecido, mas campo faltando ou com tipo errado).
    """
    try:
        msg = json.loads(linha.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "BAD_FORMAT"
    if not isinstance(msg, dict) or isinstance(msg.get("v"), bool) or msg.get("v") != PROTOCOL_VERSION:
        return None, "BAD_FORMAT"
    tipo = msg.get("t")
    if not isinstance(tipo, str):
        return None, "BAD_FORMAT"
    if tipo not in REQUIRED_TCP:
        return None, "UNKNOWN_TYPE"
    valida = _validar(msg, REQUIRED_TCP)
    if valida is None:
        return None, "INVALID_PARAM"
    return valida, None