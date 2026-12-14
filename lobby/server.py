# lobby/server.py
"""Servidor de lobby do DualNode (TCP).

O lobby só faz descoberta: registra jogadores, mantém as salas e, no
START_MATCH, entrega a todos o MATCH_START com os endereços UDP de cada um.
Depois disso o jogo corre direto entre os peers (UDP) e o lobby pode até cair.

Um único thread: o selectors avisa quais sockets têm dados para ler, e cada
conexão tem o seu próprio buffer de bytes. O TCP é um FLUXO de bytes, não de
mensagens: um recv() pode trazer meia linha, uma linha ou várias. Por isso as
mensagens são separadas pelo "\\n" e o que sobra fica guardado para o próximo recv.

Rodar (da raiz do projeto):
    python3 -m lobby.server --config config.json
    python3 -m lobby.server --host 0.0.0.0 --port 5000

Testar sem cliente pronto:
    nc 127.0.0.1 5000
    {"v":1,"t":"REGISTER","name":"Ana","udp_port":6001}
"""
import collections
import ipaddress
import logging
import os
import re
import selectors
import socket
import sys
import time

from common import integrity
from common import protocol as p
from common.config import ConfigError, build_parser, load_config

log = logging.getLogger("lobby")

NOME_OK = re.compile(r"[A-Za-z0-9_-]{1,16}")
MAX_NOME_SALA = 24
MAX_FORMATO_SEGUIDOS = 3     # BAD_FORMAT seguidos antes de fechar a conexão
MAX_OUTBUF_BYTES = 65536     # limite de fila de saída por cliente (anti-DoS)
MAX_INICIADAS = 1000         # limite do histórico de partidas iniciadas
MAX_CLIENTES = 128           # limite máximo de conexões simultâneas no lobby
INTEGRITY_TIMEOUT_S = 10.0   # tempo máximo para resposta de INTEGRITY_PROOF no START_MATCH

# Estados de cada conexão (README, seção 11)
CONNECTED = "CONNECTED"
REGISTERED = "REGISTERED"
IN_ROOM = "IN_ROOM"
IN_GAME = "IN_GAME"

# Mensagens aceitas em cada estado. Fora disso: ERROR BAD_STATE.
# (PING é respondido em qualquer estado, fora desta tabela.)
ACEITAS = {
    CONNECTED: {"REGISTER", "PONG"},
    REGISTERED: {"LIST_MATCHES", "CREATE_MATCH", "JOIN_MATCH", "INTEGRITY_PROOF", "PONG"},
    IN_ROOM: {"LEAVE_MATCH", "START_MATCH", "LIST_MATCHES", "INTEGRITY_PROOF", "PONG"},
    IN_GAME: {"MATCH_END", "HOST_MIGRATED"},
}

# Só o host manda MATCH_END. Os outros jogadores simplesmente voltam ao menu.
# Então, se alguém em IN_GAME manda um pedido do menu, a partida dele acabou:
# volta para REGISTERED e o pedido é atendido normalmente.
VOLTA_DO_JOGO = {"LIST_MATCHES", "CREATE_MATCH", "JOIN_MATCH"}


class Jogador:
    """Uma conexão TCP com o lobby."""

    def __init__(self, sock, addr):
        self.sock = sock
        self.addr = addr                 # (ip, porta) de origem do TCP
        self.buf = b""                   # bytes recebidos que ainda não formam linha
        self.outbuf = bytearray()        # fila não-bloqueante de saída TCP
        self.estado = CONNECTED
        self.ativo = True
        self.player_id = None
        self.nome = None
        self.udp_host = None
        self.udp_port = None
        self.sala = None                 # match_id
        self.slot = None
        self.formato_ruim = 0            # BAD_FORMAT seguidos
        self.visto = time.monotonic()    # último instante em que chegou qualquer dado
        self.supports_integrity = False
        self.integrity_nonce = None
        self.integrity_verified = False
        self.integrity_failed = False
        self.pending_start = False
        self.integrity_challenge_at = None

    def __str__(self):
        return self.nome or "%s:%d" % self.addr


class Sala:
    def __init__(self, match_id, nome, criador, max_players):
        self.match_id = match_id
        self.nome = nome
        self.criador = criador
        self.max_players = max_players
        self.slots = {}                  # slot -> Jogador

    def slot_livre(self):
        """Menor slot vago (o slot vira o pid na partida)."""
        for s in range(self.max_players):
            if s not in self.slots:
                return s
        return None

    def lista(self):
        return [{"slot": s, "name": j.nome} for s, j in sorted(self.slots.items())]

    def resumo(self):
        return {"match_id": self.match_id, "name": self.nome,
                "host_name": self.criador.nome, "players": len(self.slots),
                "max_players": self.max_players}


def descobrir_ip_lan():
    """IP desta máquina na rede local, ou None.

    connect() em UDP não envia nada: só faz o sistema escolher a interface de
    saída, e getsockname() mostra o IP dela. Em LAN isolada sem rota externa,
    faz fallback para getaddrinfo(gethostname()).
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ip = None
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except OSError:
        ip = None
    finally:
        s.close()
    if ip and not ip.startswith("127.") and ip != "0.0.0.0":
        return ip
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for _, _, _, _, sockaddr in infos:
        cand = sockaddr[0]
        try:
            addr = ipaddress.ip_address(cand)
        except ValueError:
            continue
        if not (addr.is_loopback or addr.is_unspecified or addr.is_link_local):
            return str(addr)
    return None


class LobbyServer:
    def __init__(self, cfg, bind_host="0.0.0.0", port=None,
                 require_attestation=None, expected_manifest=None,
                 max_clientes=MAX_CLIENTES, integrity_timeout_s=INTEGRITY_TIMEOUT_S,
                 exigir_mesma_subrede=False):
        self.game = dict(cfg["lobby"]["game"])          # arena e velocidade vão no MATCH_START
        self.ping_s = cfg["timeouts"]["lobby_ping_ms"] / 1000.0
        self.dead_s = cfg["timeouts"]["lobby_dead_ms"] / 1000.0
        self.max_clientes = max(1, int(max_clientes))
        # S02-05 (opt-in): exige udp_host explicito no mesmo /24 da conexao TCP. Fica
        # desligado por padrao: quebra NAT/VPN (Radmin, Hamachi), lobby remoto e LANs
        # com mais de um /24 ou /16.
        self.exigir_mesma_subrede = bool(exigir_mesma_subrede)
        self.integrity_timeout_s = float(integrity_timeout_s)
        porta = cfg["lobby"]["port"] if port is None else port
        ac = cfg.get("anticheat") or {}
        self.anticheat_enabled = bool(ac.get("enabled", True)) and bool(ac.get("verify_code", True))
        if require_attestation is None:
            self.require_attestation = self.anticheat_enabled and bool(ac.get("strict_lobby", False))
        else:
            self.require_attestation = bool(require_attestation)
        if expected_manifest is not None:
            self.expected_manifest = expected_manifest
        elif self.anticheat_enabled:
            self.expected_manifest = integrity.get_expected_manifest(
                manifest_path=ac.get("manifest_path")
            )
        else:
            self.expected_manifest = None

        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((bind_host, porta))
        self.srv.listen()
        self.srv.setblocking(False)

        self.sel = selectors.DefaultSelector()
        self.sel.register(self.srv, selectors.EVENT_READ, None)

        self.jogadores = {}          # socket -> Jogador
        self.salas = {}              # match_id -> Sala (só salas que ainda não começaram)
        self.iniciadas = set()       # match_id já iniciados (para responder MATCH_STARTED)
        self._iniciadas_ordem = collections.deque()
        self.hosts_ativos = {}       # match_id -> {"host_slot": int, "epoch": int}
        self.para_remover = []       # quem falhou no envio; removido no fim da volta do laço
        self.prox_id = 1
        self.prox_sala = 1
        self.ultimo_ping = time.monotonic()
        self.rodando = False
        self.ip_lan = descobrir_ip_lan()

    @property
    def porta(self):
        return self.srv.getsockname()[1]

    # ---------- laço principal ----------

    def serve_forever(self):
        self.rodando = True
        log.info("lobby escutando em %s:%d (IP na rede: %s)",
                 *self.srv.getsockname(), self.ip_lan or "desconhecido")
        try:
            while self.rodando:
                for chave, mascara in self.sel.select(timeout=0.2):
                    if chave.data is None:
                        self._aceitar()
                    else:
                        j = chave.data
                        if (mascara & selectors.EVENT_READ) and j.ativo:
                            self._ler(j)
                        if (mascara & selectors.EVENT_WRITE) and j.ativo:
                            self._flush(j)
                        self._limpar()
                self._verificar_vida()
                self._limpar()
        finally:
            self.fechar()

    def parar(self):
        self.rodando = False

    def fechar(self):
        for j in list(self.jogadores.values()):
            self._remover(j, "lobby encerrado")
        try:
            self.sel.unregister(self.srv)
        except (KeyError, ValueError):
            pass
        self.srv.close()
        self.sel.close()

    # ---------- conexões ----------

    def _aceitar(self):
        try:
            sock, addr = self.srv.accept()
        except OSError:
            return
        if len(self.jogadores) >= self.max_clientes:
            log.warning("limite de conexões (%d) atingido; recusando %s:%d",
                        self.max_clientes, *addr)
            sock.close()
            return
        sock.setblocking(False)
        j = Jogador(sock, addr)
        self.jogadores[sock] = j
        self.sel.register(sock, selectors.EVENT_READ, j)
        log.info("nova conexão de %s:%d", *addr)

    def _ler(self, j):
        try:
            dados = j.sock.recv(4096)
        except BlockingIOError:
            return
        except OSError as e:
            self._remover(j, "erro de leitura: %s" % e)
            return
        if not dados:                       # b"" = o outro lado fechou (FIN)
            self._remover(j, "fechou a conexão")
            return

        # Enquadramento: junta com o que sobrou e corta em cada "\n".
        j.buf += dados
        while b"\n" in j.buf:
            linha, j.buf = j.buf.split(b"\n", 1)
            if len(linha) > p.MAX_LINE_SIZE:
                self._remover(j, "linha maior que %d bytes" % p.MAX_LINE_SIZE)
                return
            if linha.strip():
                j.visto = time.monotonic()
                self._processar_linha(j, linha)
                if not j.ativo:
                    return
        if len(j.buf) > p.MAX_LINE_SIZE:    # muitos bytes e nenhum "\n"
            self._remover(j, "linha maior que %d bytes" % p.MAX_LINE_SIZE)

    def _atualizar_interesse(self, j):
        if not j.ativo:
            return
        eventos = selectors.EVENT_READ | (selectors.EVENT_WRITE if j.outbuf else 0)
        try:
            self.sel.modify(j.sock, eventos, j)
        except (KeyError, ValueError):
            pass

    def _flush(self, j):
        """Envia o máximo possível da fila de saída sem bloquear o laço."""
        if not j.ativo or not j.outbuf:
            return
        try:
            while j.outbuf:
                enviados = j.sock.send(j.outbuf)
                if enviados <= 0:
                    raise OSError("conexão encerrada durante envio")
                del j.outbuf[:enviados]
        except BlockingIOError:
            pass
        except OSError as e:
            log.warning("falha ao enviar para %s: %s", j, e)
            if j not in self.para_remover:
                self.para_remover.append(j)
            return
        self._atualizar_interesse(j)

    def _remover(self, j, motivo):
        if not j.ativo:
            return
        j.ativo = False
        log.info("removendo %s: %s", j, motivo)
        if j.outbuf:
            # Melhor esforço não-bloqueante para entregar última resposta (ex.: ERROR)
            try:
                j.sock.send(j.outbuf)
            except OSError:
                pass
            j.outbuf.clear()
        if j.estado == IN_ROOM:
            self._sair_da_sala(j)
        try:
            self.sel.unregister(j.sock)
        except (KeyError, ValueError):
            pass
        j.sock.close()
        self.jogadores.pop(j.sock, None)

    def _limpar(self):
        while self.para_remover:
            self._remover(self.para_remover.pop(), "falha ao enviar")

    def _enviar(self, j, msg):
        if not j.ativo or j in self.para_remover:
            return
        dados = p.encode_line(msg)
        if len(j.outbuf) + len(dados) > MAX_OUTBUF_BYTES:
            log.warning("buffer de saída cheio para %s ao enviar %s; removendo", j, msg["t"])
            self.para_remover.append(j)
            return
        j.outbuf.extend(dados)
        self._flush(j)

    def _erro(self, j, code, texto):
        log.info("ERROR %s para %s: %s", code, j, texto)
        self._enviar(j, p.error(code, texto))

    def _verificar_vida(self):
        """PING periódico e remoção de quem ficou mudo.

        Quem está IN_GAME não recebe PING: durante a partida o jogador não lê o
        TCP. A remoção por silêncio vale em IN_ROOM, onde o cliente fica num
        select e responde PONG, e em CONNECTED, porque o cliente de verdade manda
        REGISTER assim que conecta (quem abre a conexão e fica mudo é lixo).
        No menu (REGISTERED) o jogador pode ficar parado digitando, então ali
        quem detecta a saída é o fechamento da conexão.
        """
        agora = time.monotonic()
        for j in list(self.jogadores.values()):
            if j.estado in (CONNECTED, IN_ROOM) and agora - j.visto > self.dead_s:
                self._remover(j, "sem resposta ao PING por %.0f s" % self.dead_s)
                continue
            if (j.pending_start and j.integrity_challenge_at is not None
                    and agora - j.integrity_challenge_at > self.integrity_timeout_s):
                j.pending_start = False
                j.integrity_nonce = None
                j.integrity_challenge_at = None
                self._erro(j, "INTEGRITY_TIMEOUT",
                           "tempo limite excedido para prova de integridade")
                if j.estado == IN_ROOM and j.sala in self.salas:
                    self._cancelar_sala(
                        j.sala,
                        "Host não respondeu ao desafio de integridade a tempo",
                    )
        if agora - self.ultimo_ping >= self.ping_s:
            self.ultimo_ping = agora
            for j in list(self.jogadores.values()):
                if j.estado != IN_GAME:
                    self._enviar(j, p.ping())

    # ---------- mensagens ----------

    def _processar_linha(self, j, linha):
        msg, codigo = p.classify_line(linha)
        if msg is None:
            if codigo == "BAD_FORMAT":
                j.formato_ruim += 1
                self._erro(j, "BAD_FORMAT", "a linha não é um JSON válido do protocolo")
                if j.formato_ruim >= MAX_FORMATO_SEGUIDOS:
                    self._remover(j, "%d linhas inválidas seguidas" % MAX_FORMATO_SEGUIDOS)
            elif codigo == "UNKNOWN_TYPE":
                self._erro(j, "UNKNOWN_TYPE", "tipo de mensagem desconhecido")
            else:
                self._erro(j, "INVALID_PARAM", "campo obrigatório faltando ou com tipo errado")
            return
        j.formato_ruim = 0
        t = msg["t"]

        if t == "PING":
            self._enviar(j, p.pong())
            return

        if j.estado == IN_GAME and t in VOLTA_DO_JOGO:
            log.info("%s voltou da partida %s", j, j.sala)
            self._voltar_ao_menu(j)

        if t not in ACEITAS[j.estado]:
            if j.estado == IN_GAME:
                log.debug("ignorando %s de %s (em partida)", t, j)
            else:
                self._erro(j, "BAD_STATE", "%s não é aceito no estado %s" % (t, j.estado))
            return
        if t == "PONG":
            return

        tratar = getattr(self, "_on_" + t.lower())
        try:
            tratar(j, msg)
        except Exception:                   # bug nosso não pode derrubar o lobby
            log.exception("erro tratando %s de %s", t, j)
            self._erro(j, "INVALID_PARAM", "erro interno ao tratar %s" % t)

    def _on_register(self, j, msg):
        nome, porta = msg["name"], msg["udp_port"]
        if not NOME_OK.fullmatch(nome):
            return self._erro(j, "INVALID_PARAM", "nome deve ter 1 a 16 caracteres [A-Za-z0-9_-]")
        if not 1024 <= porta <= 65535:
            return self._erro(j, "INVALID_PARAM", "udp_port deve estar entre 1024 e 65535")

        host = msg.get("udp_host")
        explicito = host is not None
        if explicito and not isinstance(host, str):
            return self._erro(j, "INVALID_PARAM", "udp_host deve ser um texto IPv4 numérico")
        if host is None:
            host = j.addr[0]                # IP de origem da conexão TCP
        try:
            ip = ipaddress.ip_address(host)
        except (ValueError, TypeError):
            return self._erro(j, "INVALID_PARAM", "udp_host deve ser um IPv4 numérico")
        if (ip.version != 4 or ip.is_unspecified or ip.is_multicast
                or ip.is_reserved or ip.is_link_local or str(ip) == "255.255.255.255"):
            return self._erro(j, "INVALID_PARAM", "udp_host deve ser um IPv4 unicast alcançável")
        try:
            origem_ip = ipaddress.ip_address(j.addr[0])
            origem_loopback = origem_ip.is_loopback
            origem_privada = origem_ip.is_private or origem_ip.is_loopback
        except ValueError:
            origem_loopback = False
            origem_privada = False
        if explicito and origem_privada and ip.is_global:
            return self._erro(j, "INVALID_PARAM", "cliente em rede privada não pode anunciar IP público")
        if ip.is_loopback:
            if explicito and not origem_loopback:
                return self._erro(j, "INVALID_PARAM", "cliente remoto não pode anunciar loopback")
            if not explicito and origem_loopback and self.ip_lan:
                # 127.0.0.1 só funciona na mesma máquina; para os outros jogadores
                # o endereço certo é o IP desta máquina na rede.
                log.info("%s veio de %s; anunciando %s no lugar", nome, ip, self.ip_lan)
                host_final = self.ip_lan
            else:
                host_final = str(ip)
        else:
            host_final = str(ip)

        # S02-05: Validar que udp_host anunciado está no mesmo /24 da conexão TCP
        if explicito and self.exigir_mesma_subrede:
            try:
                origem_net = ipaddress.ip_network(f"{j.addr[0]}/24", strict=False)
                anuncio_ip = ipaddress.ip_address(host_final)
                if anuncio_ip not in origem_net:
                    return self._erro(j, "INVALID_PARAM",
                        f"udp_host {host_final} não está no mesmo /24 da conexão TCP ({origem_net})")
            except ValueError:
                pass  # IPv6 ou erro - já validado acima

        if any(o.nome == nome for o in self.jogadores.values() if o is not j):
            return self._erro(j, "NAME_TAKEN", "o nome %s já está em uso" % nome)

        code_hash = msg.get("code_hash")
        if self.anticheat_enabled:
            if code_hash is not None:
                res = integrity.verify_bundle_hash(code_hash, self.expected_manifest)
                if not res.ok:
                    log.warning("REGISTER recusado para %s: [%s] %s", nome, res.code, res.reason)
                    return self._erro(j, res.code, res.reason)
                j.supports_integrity = True
            elif self.require_attestation:
                log.warning("REGISTER recusado para %s: sem hash de integridade", nome)
                return self._erro(j, "INTEGRITY_REQUIRED",
                                  "verificação de integridade de código é obrigatória")

        j.nome, j.udp_host, j.udp_port = nome, host_final, porta
        j.player_id = self.prox_id
        self.prox_id += 1
        j.estado = REGISTERED
        log.info("REGISTER %s (id %d) UDP %s:%d", nome, j.player_id, j.udp_host, porta)
        self._enviar(j, p.register_ok(j.player_id))
        if self.anticheat_enabled and (self.require_attestation or j.supports_integrity):
            j.integrity_nonce = integrity.generate_nonce()
            self._enviar(j, p.integrity_challenge(j.integrity_nonce))

    def _on_list_matches(self, j, msg):
        self._enviar(j, p.match_list([s.resumo() for s in self.salas.values()]))

    def _on_create_match(self, j, msg):
        nome, maximo = msg["name"].strip(), msg["max_players"]
        if not 1 <= len(nome) <= MAX_NOME_SALA or not nome.isprintable():
            return self._erro(j, "INVALID_PARAM",
                              "nome da sala deve ter 1 a %d caracteres imprimíveis" % MAX_NOME_SALA)
        if maximo not in (3, 4):
            return self._erro(j, "INVALID_PARAM", "max_players deve ser 3 ou 4")

        mid = "m%d" % self.prox_sala
        self.prox_sala += 1
        sala = Sala(mid, nome, j, maximo)
        sala.slots[0] = j                   # o criador é o host: slot 0
        self.salas[mid] = sala
        j.sala, j.slot, j.estado = mid, 0, IN_ROOM
        log.info("CREATE_MATCH %s '%s' por %s (máx %d)", mid, nome, j, maximo)
        self._enviar(j, p.match_created(mid, 0))

    def _on_join_match(self, j, msg):
        mid = msg["match_id"]
        if mid in self.iniciadas:
            return self._erro(j, "MATCH_STARTED", "a partida %s já começou" % mid)
        sala = self.salas.get(mid)
        if sala is None:
            return self._erro(j, "MATCH_NOT_FOUND", "não existe partida %s" % mid)
        slot = sala.slot_livre()
        if slot is None:
            return self._erro(j, "MATCH_FULL", "a partida %s está cheia" % mid)
        if any((o.udp_host, o.udp_port) == (j.udp_host, j.udp_port) for o in sala.slots.values()):
            return self._erro(j, "INVALID_PARAM",
                              "outro jogador da sala já usa %s:%d; use outra --udp-port"
                              % (j.udp_host, j.udp_port))

        sala.slots[slot] = j
        j.sala, j.slot, j.estado = mid, slot, IN_ROOM
        log.info("JOIN_MATCH %s entrou em %s no slot %d", j, mid, slot)
        self._enviar(j, p.join_ok(mid, slot, sala.lista()))
        self._avisar_sala(sala, p.player_joined(slot, j.nome), exceto=j)

    def _on_leave_match(self, j, msg):
        log.info("LEAVE_MATCH %s saiu de %s", j, j.sala)
        self._sair_da_sala(j)
        j.estado = REGISTERED

    def _on_start_match(self, j, msg):
        sala = self.salas[j.sala]
        if j is not sala.criador:
            return self._erro(j, "NOT_CREATOR", "só o criador pode iniciar a partida")
        if len(sala.slots) < 3:
            return self._erro(j, "NOT_ENOUGH_PLAYERS", "são necessários pelo menos 3 jogadores")

        if self.anticheat_enabled and (self.require_attestation or j.supports_integrity):
            if j.integrity_failed:
                motivo = "host falhou na verificação de integridade do código (CODE_MODIFIED)"
                self._erro(j, "CODE_MODIFIED", motivo)
                self._cancelar_sala(sala.match_id, motivo)
                return
            # Emite um desafio novo no momento do START_MATCH para detectar
            # adulteração feita após o REGISTER.
            j.pending_start = True
            j.integrity_challenge_at = time.monotonic()
            j.integrity_nonce = integrity.generate_nonce()
            self._enviar(j, p.integrity_challenge(j.integrity_nonce))
            return

        self._iniciar_sala(sala)

    def _on_integrity_proof(self, j, msg):
        if not self.anticheat_enabled:
            j.integrity_verified = True
            self._enviar(j, p.integrity_ok())
            return
        if not j.integrity_nonce:
            return self._erro(j, "BAD_STATE", "nenhum desafio de integridade pendente")
        nonce = j.integrity_nonce
        j.integrity_nonce = None
        j.integrity_challenge_at = None
        res = integrity.verify_attestation(
            msg,
            expected_nonce=nonce,
            expected_manifest=self.expected_manifest,
            context=integrity.tcp_context(j.nome),
        )
        if not res.ok:
            j.integrity_verified = False
            j.integrity_failed = True
            estava_iniciando = j.pending_start
            j.pending_start = False
            log.warning("INTEGRITY_PROOF falhou para %s: [%s] %s", j, res.code, res.reason)
            self._erro(j, res.code, res.reason)
            if estava_iniciando and j.estado == IN_ROOM and j.sala in self.salas:
                self._cancelar_sala(
                    j.sala,
                    "Host falhou na verificação de integridade (%s): %s" % (res.code, res.reason),
                )
            return

        j.integrity_verified = True
        j.integrity_failed = False
        log.info("INTEGRITY_PROOF verificado para %s", j)
        self._enviar(j, p.integrity_ok())
        if j.pending_start:
            j.pending_start = False
            sala = self.salas.get(j.sala)
            if sala is not None and j is sala.criador and len(sala.slots) >= 3:
                self._iniciar_sala(sala)

    def _registrar_iniciada(self, match_id):
        if match_id in self.iniciadas:
            return
        self.iniciadas.add(match_id)
        self._iniciadas_ordem.append(match_id)
        while len(self._iniciadas_ordem) > MAX_INICIADAS:
            antigo = self._iniciadas_ordem.popleft()
            self.iniciadas.discard(antigo)
            self.hosts_ativos.pop(antigo, None)

    def _iniciar_sala(self, sala):
        ativos = [(s, o) for s, o in sorted(sala.slots.items())
                  if o.ativo and o not in self.para_remover]
        if len(ativos) < 3:
            return self._erro(sala.criador, "NOT_ENOUGH_PLAYERS",
                              "são necessários pelo menos 3 jogadores ativos")
        players = [{"slot": s, "name": o.nome, "host": o.udp_host, "port": o.udp_port}
                   for s, o in ativos]
        inicio = p.match_start(sala.match_id, 0, dict(self.game), players)
        del self.salas[sala.match_id]
        self._registrar_iniciada(sala.match_id)
        self.hosts_ativos[sala.match_id] = {"host_slot": 0, "epoch": 0}
        for _, o in ativos:
            o.pending_start = False
            o.estado = IN_GAME
            self._enviar(o, inicio)
        log.info("MATCH_START %s: %s", sala.match_id,
                 ", ".join("%d=%s@%s:%d" % (q["slot"], q["name"], q["host"], q["port"]) for q in players))

    def _cancelar_sala(self, match_id, motivo):
        sala = self.salas.pop(match_id, None)
        if sala is None:
            return
        log.warning("sala %s cancelada: %s", match_id, motivo)
        for o in list(sala.slots.values()):
            o.pending_start = False
            self._voltar_ao_menu(o)
            self._enviar(o, p.match_cancelled(motivo))

    def _on_host_migrated(self, j, msg):
        mid = msg["match_id"]
        slot = msg["host_slot"]
        epoch = msg["epoch"]
        if mid != j.sala or slot != j.slot or epoch < 1:
            log.debug("HOST_MIGRATED ignorado de %s (sala=%s, slot=%s): %s",
                      j, j.sala, j.slot, msg)
            return
        atual = self.hosts_ativos.get(mid)
        if atual is None or epoch > atual["epoch"]:
            self.hosts_ativos[mid] = {"host_slot": slot, "epoch": epoch}
            log.info("HOST_MIGRATED %s: novo host %s (slot %d, epoch %d)",
                     mid, j, slot, epoch)

    def _on_match_end(self, j, msg):
        log.info("MATCH_END %s informado por %s (slot %s): vencedor %s",
                 j.sala, j, j.slot, msg["winner"])
        self.hosts_ativos.pop(j.sala, None)
        self._voltar_ao_menu(j)

    # ---------- salas ----------

    def _voltar_ao_menu(self, j):
        j.sala, j.slot, j.estado = None, None, REGISTERED

    def _avisar_sala(self, sala, msg, exceto=None):
        for o in list(sala.slots.values()):
            if o is not exceto:
                self._enviar(o, msg)

    def _sair_da_sala(self, j):
        """Tira j da sala. Se j é o criador, a sala é cancelada para todos."""
        sala = self.salas.get(j.sala)
        slot = j.slot
        j.sala, j.slot, j.pending_start, j.integrity_challenge_at = None, None, False, None
        if sala is None:
            return
        sala.slots.pop(slot, None)
        if j is sala.criador:
            del self.salas[sala.match_id]
            log.info("sala %s cancelada: o criador saiu", sala.match_id)
            for o in list(sala.slots.values()):
                self._voltar_ao_menu(o)
                self._enviar(o, p.match_cancelled("o criador saiu da sala"))
        else:
            self._avisar_sala(sala, p.player_left(slot, j.nome))


def configurar_log(nivel="INFO"):
    """Log no terminal e em logs/lobby.log. nivel vem de debug.log_level."""
    os.makedirs("logs", exist_ok=True)
    formato = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    raiz = logging.getLogger()
    valor = getattr(logging, str(nivel).upper(), None)
    raiz.setLevel(valor if isinstance(valor, int) else logging.INFO)
    if not getattr(raiz, "_dualnode_lobby_log", False):
        for h in (logging.FileHandler("logs/lobby.log", encoding="utf-8"), logging.StreamHandler()):
            h.setFormatter(formato)
            raiz.addHandler(h)
        raiz._dualnode_lobby_log = True


def main():
    try:
        cfg, args = load_config(parser=build_parser())
    except ConfigError as e:
        print("Erro de configuração: %s" % e)
        sys.exit(2)
    configurar_log(cfg["debug"]["log_level"])
    # --host define onde o lobby escuta; sem ele, todas as interfaces.
    bind = args.lobby_host or "0.0.0.0"
    exigir_integridade = cfg["anticheat"]["enabled"] and cfg["anticheat"]["verify_code"]
    try:
        servidor = LobbyServer(cfg, bind_host=bind, require_attestation=exigir_integridade)
    except OSError as e:
        log.error("não foi possível abrir %s:%d: %s", bind, cfg["lobby"]["port"], e)
        sys.exit(1)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        log.info("lobby encerrado (Ctrl+C)")


if __name__ == "__main__":
    main()
