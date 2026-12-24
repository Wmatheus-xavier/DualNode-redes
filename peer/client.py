"""peer/client.py - jogador comum (peer != host).

Como o main.py usa esta classe (main.py, funcao jogar):
    resultado = Client(cfg, match_start, meu_pid).run()
    - meu_pid e o slot do jogador (lobby.slot).
    - run() devolve um dict {"result": ..., "winner": ...}:
        "WIN" / "DRAW"   a partida terminou (winner = pid do vencedor ou None)
        "HOST_LOST"      o host parou de mandar TICK
        "ABORT"          o host abortou, ou nao respondeu ao HELLO (ha "reason")
        "QUIT"           o jogador saiu com Q

Construido em partes, cada uma com teste proprio (tests/test_client_parteN.py):
  1) preparacao: ler o MATCH_START e abrir o socket UDP unico;
  2) enviar e receber mensagens, com filtro e validacao dos datagramas;
  3) handshake: HELLO com reenvio ate chegar o WELCOME;
  4) estado inicial e tela: GameView, TerminalUI e espera pelo inicio;
  5) INPUT a cada ciclo: iseq crescente (a partir de 1), direcao e ack;
  6) aplicar o TICK em ordem (registro n = ultimo + 1) e redesenhar;
  7) fim confiavel (INPUT com o ack final) e o run() que junta tudo.
"""

import ipaddress
import logging
import socket
import time

from common import integrity
from common import protocol as proto

from common.anticheat import RuntimeAntiCheat
from peer.election import (
    aplicar_registro_seguro,
    escolher_vencedor,
    estado_do_welcome,
    validar_msg_eleicao,
)

log = logging.getLogger("client")

JANELA = 8                                   # max. de registros por TICK (README, secao 10)
DIRECOES = ("U", "D", "L", "R")
MOTIVOS = ("WALL", "TRAIL", "HEAD", "DISC", "BULLET")  # motivos de eliminacao validos
POWERUP_TIPOS = ("BULLET", "SPEED", "GHOST")
TIPOS_DO_HOST = ("WELCOME", "TICK", "ABORT")  # unicos tipos que um peer aceita
PASSO_ESPERA = 0.05                          # s entre leituras de teclado/rede nas esperas
TOLERANCIA_ATRASO = 5                        # ciclos de atraso a partir dos quais o relogio e reajustado
FIM_DURACAO_S = 2.0                          # quanto tempo seguir mandando o ack final depois do fim
MAX_PACOTES_POR_VOLTA = 64                   # limite de datagramas drenados por iteracao (anti-flood)
FLOOD_WARNING_THRESHOLD = 50                 # descartes do mesmo IP na janela do FloodTracker => WARNING


class ErroPreparacao(Exception):
    """MATCH_START invalido ou impossivel de usar neste peer."""


# ===================================================================
# PARTE 1: preparacao e socket
# ===================================================================

def _ip_numerico(valor):
    """True se for um IPv4 numerico utilizavel (nao 'localhost', nem 0.0.0.0)."""
    try:
        ip = ipaddress.IPv4Address(valor)
    except (ipaddress.AddressValueError, ValueError):
        return False
    return not ip.is_unspecified


def ler_match_start(match_start, meu_slot):
    """Extrai do MATCH_START o que o cliente precisa.

    match_start: dict da mensagem MATCH_START (README, secao 9).
    meu_slot: slot (pid) deste jogador, atribuido pelo lobby.

    Devolve um dict com: match_id, meu_pid, host_pid, host_addr (ip, porta),
    meu_addr (ip, porta), players (slot -> {name, addr}) e config
    ({width, height, tick_ms}). Levanta ErroPreparacao se algo estiver errado.
    """
    try:
        match_id = match_start["match_id"]
        host_pid = match_start["host_slot"]
        config = match_start["config"]
        lista = match_start["players"]
    except (KeyError, TypeError):
        raise ErroPreparacao("MATCH_START sem campos obrigatorios")

    if not isinstance(config, dict):
        raise ErroPreparacao("MATCH_START com config invalido")
    for campo in ("width", "height", "tick_ms"):
        valor = config.get(campo)
        if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
            raise ErroPreparacao("MATCH_START com config.%s invalido: %r" % (campo, valor))

    if not isinstance(lista, list) or not lista:
        raise ErroPreparacao("MATCH_START sem lista de jogadores")

    players = {}
    for jogador in lista:
        try:
            slot, nome, ip, porta = (jogador["slot"], jogador["name"],
                                     jogador["host"], jogador["port"])
        except (KeyError, TypeError):
            raise ErroPreparacao("jogador mal formado no MATCH_START")
        if not isinstance(slot, int) or isinstance(slot, bool):
            raise ErroPreparacao("slot invalido: %r" % (slot,))
        if not _ip_numerico(ip):
            raise ErroPreparacao(
                "IP nao numerico para o slot %s: %r (o lobby deve enviar IPs numericos)"
                % (slot, ip)
            )
        if not isinstance(porta, int) or isinstance(porta, bool) or not 1024 <= porta <= 65535:
            raise ErroPreparacao("porta invalida para o slot %s: %r" % (slot, porta))
        if slot in players:
            raise ErroPreparacao("slot repetido: %s" % slot)
        players[slot] = {"name": nome, "addr": (ip, porta)}

    if host_pid not in players:
        raise ErroPreparacao("host_slot %r nao esta na lista de jogadores" % (host_pid,))
    if meu_slot not in players:
        raise ErroPreparacao("meu slot %r nao esta no MATCH_START" % (meu_slot,))
    if meu_slot == host_pid:
        raise ErroPreparacao("este processo e o host; deveria usar peer/host.py")

    return {
        "match_id": match_id,
        "meu_pid": meu_slot,
        "host_pid": host_pid,
        "host_addr": players[host_pid]["addr"],
        "meu_addr": players[meu_slot]["addr"],
        "players": players,
        "config": config,
    }


def abrir_socket(bind_host, porta):
    """Cria o UNICO socket UDP do peer, com bind na porta registrada no lobby.

    Todo envio (HELLO, INPUT) deve sair deste mesmo socket: o host valida a
    origem pelo endereco (IP e porta) informado no MATCH_START.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((bind_host, porta))
    except OSError as e:
        sock.close()
        raise ErroPreparacao("nao foi possivel abrir a porta UDP %s: %s" % (porta, e))
    return sock


# ===================================================================
# PARTE 2: validacao do conteudo das mensagens do host
# (o decode() do protocol.py so confere os campos de nivel superior;
#  o que vem DENTRO de state e recs e conferido aqui, antes de chegar
#  a tela, para um datagrama mal formado nao derrubar o cliente)
# ===================================================================

def _inteiro(v):
    """int de verdade (bool nao vale)."""
    return isinstance(v, int) and not isinstance(v, bool)


def validar_state(state, meu_pid):
    """Confere o campo 'state' do WELCOME (README, secao 10).

    Exige: width/height inteiros positivos; players = lista de
    {pid, x, y, dir} com pids unicos, dentro da arena, dir em U/D/L/R; e o
    meu pid precisa estar na lista.
    """
    if not isinstance(state, dict):
        return False
    w, h = state.get("width"), state.get("height")
    if not (_inteiro(w) and _inteiro(h) and w > 0 and h > 0):
        return False
    lista = state.get("players")
    if not isinstance(lista, list) or not lista:
        return False
    pids = set()
    for jogador in lista:
        if not isinstance(jogador, dict):
            return False
        pid, x, y = jogador.get("pid"), jogador.get("x"), jogador.get("y")
        if not (_inteiro(pid) and _inteiro(x) and _inteiro(y)):
            return False
        if not (0 <= x < w and 0 <= y < h):
            return False
        if jogador.get("dir") not in DIRECOES:
            return False
        if pid in pids:
            return False
        pids.add(pid)
    return meu_pid in pids


def validar_registro(rec):
    """Confere um registro de ciclo {n, mv, el, end} (README, secao 10)."""
    if not isinstance(rec, dict):
        return False
    n = rec.get("n")
    if not (_inteiro(n) and n >= 1):
        return False

    mv = rec.get("mv")
    if not isinstance(mv, list):
        return False
    for item in mv:
        if not (isinstance(item, (list, tuple)) and len(item) == 3
                and all(_inteiro(v) for v in item)):
            return False

    el = rec.get("el")
    if not isinstance(el, list):
        return False
    for item in el:
        if not (isinstance(item, (list, tuple)) and len(item) == 2
                and _inteiro(item[0]) and item[1] in MOTIVOS):
            return False

    if "end" not in rec:
        return False
    fim = rec["end"]
    if fim is not None:
        if not isinstance(fim, dict):
            return False
        resultado = fim.get("result")
        if resultado == "DRAW":
            pass
        elif resultado == "WIN":
            if not _inteiro(fim.get("winner")):
                return False
        else:
            return False
    if "powerups_picked" in rec:
        pu = rec["powerups_picked"]
        if not isinstance(pu, list):
            return False
        for item in pu:
            if not (isinstance(item, (list, tuple)) and len(item) == 4
                    and all(_inteiro(v) for v in item[:3]) and item[3] in POWERUP_TIPOS):
                return False
    if "speed_activated" in rec:
        sa = rec["speed_activated"]
        if not isinstance(sa, list) or not all(_inteiro(v) for v in sa):
            return False
    if "ghost_activated" in rec:
        ga = rec["ghost_activated"]
        if not isinstance(ga, list) or not all(_inteiro(v) for v in ga):
            return False
    if "bullets_fired" in rec:
        bf = rec["bullets_fired"]
        if not isinstance(bf, list) or not all(_inteiro(v) for v in bf):
            return False
    if "bullets" in rec:
        bl = rec["bullets"]
        if not isinstance(bl, list):
            return False
        for item in bl:
            if not (isinstance(item, (list, tuple)) and len(item) == 5
                    and _inteiro(item[0]) and _inteiro(item[1]) and _inteiro(item[2])
                    and item[3] in DIRECOES and _inteiro(item[4])):
                return False
    if "bullet_hits" in rec:
        bh = rec["bullet_hits"]
        if not isinstance(bh, list):
            return False
        for item in bh:
            if not (isinstance(item, (list, tuple)) and len(item) == 4
                    and all(_inteiro(v) for v in item[:3]) and item[3] in ("WALL", "BIKE")):
                return False
    if "wraps_used" in rec:
        wu = rec["wraps_used"]
        if not isinstance(wu, list):
            return False
        for item in wu:
            if not (isinstance(item, (list, tuple)) and len(item) == 5
                    and all(_inteiro(v) for v in item)):
                return False
    return True


def validar_recs(recs):
    """Confere a lista 'recs' de um TICK: ate JANELA registros validos e
    com 'n' estritamente consecutivos. Lista vazia vale (sinal de vida)."""
    if not isinstance(recs, list) or len(recs) > JANELA:
        return False
    anterior = None
    for rec in recs:
        if not validar_registro(rec):
            return False
        if anterior is not None and rec["n"] != anterior + 1:
            return False
        anterior = rec["n"]
    return True


# ===================================================================
# PARTE 5: ritmo do INPUT
# ===================================================================

def proximo_instante(proximo, agora, tick_s):
    """Quando enviar o proximo INPUT.

    Soma o tick ao instante que estava PREVISTO (nao ao de agora), para que
    pequenos atrasos nao se acumulem. Se o atraso passar de TOLERANCIA_ATRASO
    ciclos, desiste de recuperar e recomeca a contar de agora (nao ha rajada
    de INPUTs). Mesma regra do host (peer/host.py, _proximo_instante).
    """
    proximo += tick_s
    if agora - proximo > TOLERANCIA_ATRASO * tick_s:
        proximo = agora + tick_s
    return proximo


# ===================================================================
# PARTE 4: tela
# ===================================================================

def _criar_tela():
    """Cria a interface do jogo (3D com fallback automatico para TerminalUI)."""
    from peer.gfx import criar_ui
    return criar_ui()


# ===================================================================
# Classe Client
# ===================================================================

class Client:
    """Jogador comum. Assinatura esperada pelo main.py:

        Client(cfg, match_start, meu_pid).run()

    ui: opcional. Se vier None, as proximas partes abrirao a propria
    TerminalUI (e farao o wait_key no fim). Se vier uma TerminalUI do main,
    o main e quem faz o wait_key.
    """

    def __init__(self, cfg, match_start, meu_pid, ui=None, on_become_host=None):
        self.cfg = cfg
        self.match_start = match_start
        self.ui = ui
        self.on_become_host = on_become_host
        # Levanta ErroPreparacao se o MATCH_START nao servir para este peer.
        info = ler_match_start(match_start, meu_pid)
        self.match_id = info["match_id"]
        self.meu_pid = info["meu_pid"]
        self.host_pid = info["host_pid"]
        self.host_addr = info["host_addr"]
        self.meu_addr = info["meu_addr"]
        self.players = info["players"]
        self.addr_para_pid = {j["addr"]: pid for pid, j in self.players.items()}
        self.config = info["config"]
        self.sock = None
        self.descartados = {}   # motivo -> quantidade (so para diagnostico/testes)
        # Anti-flood: descartes por IP numa janela de tempo (memoria limitada)
        self._flood = proto.FloodTracker(FLOOD_WARNING_THRESHOLD)
        # preenchidos pelo handshake (Parte 3)
        self.welcome = None            # mensagem WELCOME completa
        self.state = None              # campo 'state' do WELCOME
        self.countdown_ms = None
        self.t_welcome = None          # time.monotonic() do momento do WELCOME
        self.tick_ms = self.config.get("tick_ms", 100) if isinstance(self.config, dict) else 100
        self.dir_desejada = None       # direcao inicial da minha moto
        self.tentativas_hello = 0
        # Parte 4
        self.view = None               # GameView (copia local do estado, so p/ desenhar)
        self._tela_propria = None      # TerminalUI aberta por este Client (se o main nao passou ui)
        # Parte 5
        self.iseq = 0                  # numero do ultimo INPUT enviado (o 1o sera 1; o host rejeita iseq <= 0)
        self.fseq = 0                  # contador monotono de disparos de bala pedidos
        self.sseq = 0                  # contador monotono de ativacoes de super velocidade
        self.gseq = 0                  # contador monotono de ativacoes de modo fantasma
        self.ack = 0                   # ultimo ciclo (n) aplicado; a Parte 6 atualiza. 0 = nenhum
        self._prox_input = None        # instante previsto do proximo INPUT (time.monotonic)
        # Parte 6
        self._ultimo_tick = None       # time.monotonic() do ultimo TICK valido (qualquer um)
        # Parte 7
        self.fim_duracao_s = FIM_DURACAO_S
        # Eleicao / migracao de host
        self.jogo = None               # copia do GameState (common/game_logic.py) para migracao
        self.historico = []            # registros de ciclo aplicados em ordem (1..ack)
        self.host_epoch = 0            # epoca/termo do host atual
        self.hosts_mortos = set()      # slots de hosts anteriores que cairam
        self._fila_eleicao = []        # mensagens de eleicao recebidas durante o jogo
        self.virou_host = False        # True se este peer foi eleito novo host
        self._host_migrado = None      # instancia Host criada apos migracao (se houver)
        # Anti-cheat (Camada 1: integridade de codigo; Camada 2: auditoria de regras)
        # A verificacao do codigo LOCAL e obrigatoria no main.py (nao da para desligar
        # por config/CLI). Aqui, no handshake, continua configuravel: forcar True nao
        # protege contra quem controla o proprio cliente e quebra os hosts de teste.
        ac = cfg.get("anticheat") if isinstance(cfg, dict) else None
        if isinstance(ac, dict):
            ativo = bool(ac.get("enabled", True))
            self.verify_code = ativo and bool(ac.get("verify_code", True))
            self.verify_runtime = ativo and bool(ac.get("verify_runtime", True))
            self._manifest_path = ac.get("manifest_path")
            self._expected_manifest = ac.get("expected_manifest")
        else:
            self.verify_code = False
            self.verify_runtime = False
            self._manifest_path = None
            self._expected_manifest = None
        self._hello_nonce = None
        self.auditor = None
        self.cheat_reason = None
        self.cheat_details = None

    # ---------- Parte 1: socket ----------

    def abrir(self):
        """Abre o socket UDP unico (bind na porta registrada no lobby)."""
        bind_host = (self.cfg.get("peer") or {}).get("bind_host") or "0.0.0.0"
        self.sock = abrir_socket(bind_host, self.meu_addr[1])
        return self.sock

    def fechar(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    # ---------- Parte 2: enviar e receber ----------

    def enviar_para(self, addr, msg):
        """Codifica e envia msg para um endereco UDP especifico pelo socket unico."""
        if self.sock is None:
            log.warning("enviar() sem socket aberto")
            return False
        dados = proto.encode(msg)
        if len(dados) > proto.MAX_UDP_SIZE:
            log.warning("mensagem %s maior que %d bytes; nao enviada",
                        msg.get("t"), proto.MAX_UDP_SIZE)
            return False
        try:
            self.sock.sendto(dados, addr)
        except OSError as e:
            log.warning("falha ao enviar %s: %s", msg.get("t"), e)
            return False
        return True

    def enviar(self, msg):
        """Codifica e envia msg ao host, pelo socket unico.

        Devolve True se enviou. Nunca levanta excecao de rede: um envio que
        falha e so registrado em log e o jogo continua (o proximo INPUT
        compensa, ja que o INPUT e estado).
        """
        return self.enviar_para(self.host_addr, msg)

    def receber(self, timeout):
        """Espera ate 'timeout' segundos por UMA mensagem valida do host.

        Datagramas ruins sao descartados em silencio (so vao para o log de
        depuracao) e a espera continua com o tempo que sobrou. Devolve o dict
        da mensagem (WELCOME, TICK ou ABORT) ou None se o tempo acabou.
        Com timeout=0, esvazia o que ja chegou e devolve a primeira valida.
        """
        if self.sock is None:
            return None
        fim = time.monotonic() + timeout
        lidos = 0
        while lidos < MAX_PACOTES_POR_VOLTA:
            restante = max(fim - time.monotonic(), 0.0)
            self.sock.settimeout(restante)
            try:
                dados, origem = self.sock.recvfrom(4096)
            except (socket.timeout, BlockingIOError):
                return None
            except ConnectionResetError:
                # Windows: ICMP "porta inalcancavel" de um envio anterior.
                # Nao e um datagrama; so ignora e continua esperando.
                lidos += 1
                if timeout > 0 and time.monotonic() >= fim:
                    return None
                continue
            except OSError as e:
                log.warning("erro ao receber: %s", e)
                return None
            lidos += 1
            msg = self._filtrar(dados, origem)
            if msg is not None:
                return msg
            if timeout > 0 and time.monotonic() >= fim:
                return None
        return None

    def _descartar(self, motivo, detalhe="", origem=None):
        primeiro = motivo not in self.descartados
        self.descartados[motivo] = self.descartados.get(motivo, 0) + 1
        if origem is not None:
            ip = origem[0] if isinstance(origem, tuple) else str(origem)
            n, flood = self._flood.registrar(ip)
            if flood:
                log.warning("FLOOD de %s: %d descartes na janela (último motivo: %s)", ip, n, motivo)
                return
        # DEBUG some em produção: o 1º descarte de cada motivo sobe para WARNING
        if primeiro:
            log.warning("primeiro descarte por '%s' %s", motivo, detalhe)
        else:
            log.debug("datagrama descartado (%s) %s", motivo, detalhe)

    def _filtrar(self, dados, origem):
        """Aplica as checagens do README (secao 12) do lado do peer.
        Devolve a mensagem valida ou None (descartada)."""
        # 1) origem: so o host pode mandar WELCOME/TICK/ABORT.
        # Mensagens de eleicao validas vindas de outros peers conhecidos da
        # mesma partida sao enfileiradas para tratamento pelo laco principal.
        if origem != self.host_addr:
            dono = self.addr_para_pid.get(origem)
            if dono is not None and dono != self.meu_pid:
                msg_el = proto.decode(dados)
                if msg_el is not None and validar_msg_eleicao(msg_el, self.match_id, dono):
                    self._fila_eleicao.append((dono, msg_el))
                    return None
            self._descartar("origem", "de %s:%s" % origem, origem)
            return None
        # 2) tamanho e decodificacao (protocol.decode nunca levanta excecao)
        msg = proto.decode(dados)
        if msg is None:
            self._descartar("invalido", "", origem)
            return None
        # 3) tipo: um peer so recebe WELCOME, TICK e ABORT
        tipo = msg["t"]
        if tipo not in TIPOS_DO_HOST:
            self._descartar("tipo", tipo, origem)
            return None
        # 4) partida
        if msg["m"] != self.match_id:
            self._descartar("partida", msg["m"], origem)
            return None
        # 5) conteudo interno
        if tipo == "WELCOME" and not validar_state(msg["state"], self.meu_pid):
            self._descartar("welcome", "", origem)
            return None
        if tipo == "TICK" and not validar_recs(msg["recs"]):
            self._descartar("tick", "", origem)
            return None
        
        return msg

    # ---------- Parte 3: handshake ----------

    def prazos(self):
        """(intervalo_do_reenvio, prazo_total) do HELLO, em segundos.
        Le timeouts.hello_retry_ms e timeouts.hello_deadline_ms da config
        (padroes do README: 500 ms e 10000 ms)."""
        t = self.cfg.get("timeouts") or {}
        retry = t.get("hello_retry_ms", 500) / 1000.0
        deadline = t.get("hello_deadline_ms", 10000) / 1000.0
        return max(retry, 0.001), max(deadline, 0.001)

    def handshake(self):
        """Envia HELLO a cada hello_retry_ms ate chegar o WELCOME.

        O host responde WELCOME a todo HELLO (inclusive repetido), entao o
        reenvio resolve tanto um HELLO perdido quanto um WELCOME perdido.

        Devolve um dict:
          {"ok": True,  "welcome": <mensagem>}                  deu certo
          {"ok": False, "motivo": "DEADLINE"}                   10 s sem WELCOME
          {"ok": False, "motivo": "ABORT", "reason": <texto>}   host mandou ABORT
        No sucesso, preenche self.welcome, self.state, self.countdown_ms,
        self.t_welcome, self.tick_ms e self.dir_desejada.

        Dentro desta espera, TICK (que o host pode mandar antes de um WELCOME
        perdido) e WELCOME invalido sao ignorados: o proximo HELLO pede outro
        WELCOME.
        """
        if self.sock is None:
            self.abrir()
        retry, deadline = self.prazos()
        inicio = time.monotonic()
        fim = inicio + deadline
        proximo_envio = inicio
        self.tentativas_hello = 0
        self._hello_nonce = integrity.generate_nonce()
        while True:
            agora = time.monotonic()
            if agora >= fim:
                log.warning("sem WELCOME apos %d HELLO em %.1f s",
                            self.tentativas_hello, deadline)
                return {"ok": False, "motivo": "DEADLINE"}
            if agora >= proximo_envio:
                self.enviar(proto.hello(self.match_id, self.meu_pid, nonce=self._hello_nonce))
                self.tentativas_hello += 1
                proximo_envio = agora + retry
            espera = max(min(proximo_envio, fim) - time.monotonic(), 0.0)
            msg = self.receber(espera)
            if msg is None:
                continue
            if msg["t"] == "WELCOME":
                falha = self._verificar_welcome_anticheat(msg)
                if falha is not None:
                    return falha
                self._guardar_welcome(msg)
                log.info("WELCOME recebido apos %d HELLO", self.tentativas_hello)
                return {"ok": True, "welcome": msg}
            if msg["t"] == "ABORT":
                log.warning("ABORT do host no handshake: %s", msg["reason"])
                return {"ok": False, "motivo": "ABORT", "reason": msg["reason"]}
            # TICK antes do WELCOME: ignorar (nao ha estado para aplicar)

    def _obter_manifesto_esperado(self):
        if self._expected_manifest is None:
            self._expected_manifest = integrity.get_expected_manifest(
                manifest_path=self._manifest_path
            )
        return self._expected_manifest

    def _verificar_welcome_anticheat(self, msg):
        """Executa Camada 1 (prova de integridade) e Camada 2 (estado inicial) no WELCOME."""
        prova = msg.get("integrity")
        if prova is not None:
            try:
                manifest = self._obter_manifesto_esperado()
            except (OSError, ValueError) as e:
                motivo = f"Manifesto de integridade ausente ou inválido: {e}"
                log.error("ANTI-CHEAT (manifesto): %s", motivo)
                self.cheat_reason = motivo
                self.cheat_details = {
                    "ok": False,
                    "code": "MANIFEST_INVALID",
                    "reason": motivo,
                }
                return {
                    "ok": False,
                    "motivo": "HOST_CHEATING",
                    "reason": motivo,
                    "details": self.cheat_details,
                }
            res = integrity.verify_attestation(
                prova,
                expected_nonce=self._hello_nonce or "",
                expected_manifest=manifest,
                context=integrity.udp_context(self.match_id, self.host_pid),
            )
            if not res.ok:
                log.error("ANTI-CHEAT (integridade do host): [%s] %s (modificados=%s, ausentes=%s)",
                          res.code, res.reason, res.modified_files, res.missing_files)
                self.cheat_reason = res.reason
                self.cheat_details = res.to_dict()
                return {
                    "ok": False,
                    "motivo": "HOST_CHEATING",
                    "reason": res.reason,
                    "details": res.to_dict(),
                }
        elif self.verify_code:
            # Falha fechada: sem prova de integridade o host e recusado, independente de
            # verify_runtime (que so liga/desliga a auditoria de regras da Camada 2).
            motivo = "Host nao enviou prova de integridade do codigo no WELCOME"
            log.error("ANTI-CHEAT (integridade do host): %s", motivo)
            self.cheat_reason = motivo
            self.cheat_details = {"ok": False, "code": "INTEGRITY_MISSING", "reason": motivo}
            return {
                "ok": False,
                "motivo": "HOST_CHEATING",
                "reason": motivo,
                "details": self.cheat_details,
            }

        if self.verify_runtime:
            auditor = RuntimeAntiCheat(self.config, sorted(self.players))
            ares = auditor.verify_welcome(msg["state"])
            if not ares.ok:
                log.error("ANTI-CHEAT (WELCOME): [%s] %s", ares.code, ares.reason)
                self.cheat_reason = ares.reason
                self.cheat_details = ares.to_dict()
                return {
                    "ok": False,
                    "motivo": "HOST_CHEATING",
                    "reason": ares.reason,
                    "details": ares.to_dict(),
                }
            self.auditor = auditor
        return None

    def _guardar_welcome(self, msg):
        self.welcome = msg
        self.state = msg["state"]
        self.jogo = estado_do_welcome(self.state)
        self.historico = []
        self.countdown_ms = msg["countdown_ms"]
        self.t_welcome = time.monotonic()
        tick = self.state.get("tick_ms")
        if isinstance(tick, int) and not isinstance(tick, bool) and tick > 0:
            self.tick_ms = tick
        for jogador in self.state["players"]:
            if jogador["pid"] == self.meu_pid:
                self.dir_desejada = jogador["dir"]
        if self.verify_runtime and self.auditor is None:
            auditor = RuntimeAntiCheat(self.config, sorted(self.players))
            if auditor.verify_welcome(self.state).ok:
                self.auditor = auditor

    # ---------- Parte 6: aplicar o TICK em ordem ----------

    def aplicar_tick(self, msg):
        """Aplica na tela os registros novos de um TICK, SEMPRE em ordem.

        Regra (README, secao 11): so vale o registro n = ack + 1.
          - n <= ack  : ja aplicado (o host reenvia a janela inteira); pula;
          - n == ack+1: aplica no GameView e sobe o ack;
          - n >  ack+1: falta um registro no meio; nao aplica nada daqui em
            diante. O proximo INPUT leva o ack atual e o host reenvia o que falta.
        Depois do registro com 'end', nada mais e aplicado.
        Devolve quantos registros foram aplicados.
        """
        if self.view is None:
            self.montar_view()
        if self.view.result is not None:
            return 0
        recs = msg["recs"]
        aplicados = 0
        for rec in recs:
            n = rec["n"]
            if n <= self.ack:
                continue
            if n != self.ack + 1:
                break
            if self.verify_runtime and self.auditor is not None:
                ares = self.auditor.verify_record(rec)
                if not ares.ok:
                    log.error("ANTI-CHEAT (TICK %d): [%s] %s", n, ares.code, ares.reason)
                    self.cheat_reason = ares.reason
                    self.cheat_details = ares.to_dict()
                    break
            w, h = self.view.width, self.view.height
            if w > 0 and h > 0 and any(not (0 <= x < w and 0 <= y < h) for _, x, y in rec["mv"]):
                self._descartar("tick_fora_da_arena", "(n=%d)" % n)
                break
            self.view.apply_record(rec)
            if self.jogo is not None:
                self.jogo = aplicar_registro_seguro(self.jogo, rec)
            self.historico.append(rec)
            self.ack = n
            aplicados += 1
            if self.view.result is not None:
                break
        if recs and aplicados == 0 and self.cheat_reason is None:
            if recs[-1]["n"] <= self.ack:
                self._descartar("tick_repetido")
            else:
                self._descartar("tick_com_buraco", "(ack=%d, recebi n=%d..%d)"
                                % (self.ack, recs[0]["n"], recs[-1]["n"]))
        return aplicados

    def _processar(self, msg):
        """Trata UMA mensagem valida do host durante a partida.
        Devolve um dict de saida (ABORT / HOST_CHEATING) ou None para continuar."""
        if msg["t"] == "ABORT":
            log.warning("ABORT do host: %s", msg["reason"])
            return {"ok": False, "motivo": "ABORT", "reason": msg["reason"]}
        if msg["t"] == "TICK":
            self._ultimo_tick = time.monotonic()     # qualquer TICK e sinal de vida
            self.aplicar_tick(msg)
            if self.cheat_reason is not None:
                return {
                    "ok": False,
                    "motivo": "HOST_CHEATING",
                    "reason": self.cheat_reason,
                    "details": self.cheat_details,
                }
        # WELCOME repetido (resposta a um HELLO reenviado): ignorar
        return None

    def _atualizar_status(self):
        """Texto da ultima linha da tela durante a partida."""
        if self.view.alive.get(self.meu_pid, True):
            self.view.status = ""
        else:
            self.view.status = "Voce foi eliminado. Assistindo ate o fim...  (Q: sair)"

    def rodar_partida(self, tick_inicial=None):
        """Laco principal da partida (estado PLAYING / SPECTATING).

        A cada volta: desenha, le o teclado, envia o INPUT se for a hora e
        aplica os TICKs que chegaram (todos os que ja estao na fila, para
        recuperar rapido depois de uma pausa).

        tick_inicial: o TICK devolvido por aguardar_inicio(), ainda nao
        aplicado. Quem foi eliminado continua no laco (assistindo): segue
        aplicando TICK e mandando INPUT ate o fim.

        Devolve:
          {"ok": True,  "fim": {"result": "WIN"/"DRAW", ["winner": pid]}}
          {"ok": False, "motivo": "ABORT", "reason": <texto>}
          {"ok": False, "motivo": "QUIT"}        (jogador apertou Q)
          {"ok": False, "motivo": "HOST_LOST"}   (sem TICK por host_timeout_ms)
        """
        if self.ui is None:
            raise RuntimeError("rodar_partida() exige a tela aberta (abrir_tela())")
        view = self.view or self.montar_view()
        limite = self.host_timeout_s()
        self._ultimo_tick = time.monotonic()
        if tick_inicial is not None:
            self.aplicar_tick(tick_inicial)
            if self.cheat_reason is not None:
                return {
                    "ok": False,
                    "motivo": "HOST_CHEATING",
                    "reason": self.cheat_reason,
                    "details": self.cheat_details,
                }
        while True:
            self._atualizar_status()
            self.ui.draw(view)
            if view.result is not None:
                return {"ok": True, "fim": view.result}
            if self.ler_teclado() == "QUIT":
                return {"ok": False, "motivo": "QUIT"}
            self.enviar_input_se_for_hora()
            espera = PASSO_ESPERA
            if self._prox_input is not None:
                espera = max(min(PASSO_ESPERA, self._prox_input - time.monotonic()), 0.0)
            msg = self.receber(espera)
            drenados = 0
            while msg is not None and drenados < MAX_PACOTES_POR_VOLTA:
                drenados += 1
                saida = self._processar(msg)
                if saida is not None:
                    return saida
                msg = self.receber(0)
            eleicao_evento = self._verificar_fila_eleicao(self._ultimo_tick)
            if eleicao_evento is not None:
                saida = self._aplicar_resultado_eleicao(eleicao_evento)
                if saida is not None:
                    return saida
                continue
            if time.monotonic() - self._ultimo_tick > limite:
                log.warning("sem TICK do host por %.1f s durante a partida", limite)
                eleicao_res = self.eleger_host()
                saida = self._aplicar_resultado_eleicao(eleicao_res)
                if saida is not None:
                    return saida

    # ---------- Parte 5: INPUT a cada ciclo ----------

    def ler_teclado(self, permitir_disparo=True):
        """Le o teclado sem bloquear (ui.poll_input) e guarda a direcao/disparo pedido.

        Devolve "QUIT" se o jogador apertou Q, senao None. Uma direcao so
        troca dir_desejada; quem a envia e enviar_input(). Direcao oposta a que a moto
        segue tambem e guardada: o host a ignora (README, secao 8).
        """
        pode_atirar = permitir_disparo and (
            self.view is None or self.view.alive.get(self.meu_pid, True)
        )
        tecla = self.ui.poll_input()
        if tecla == "QUIT":
            return "QUIT"
        if tecla == "FIRE":
            if pode_atirar:
                self.fseq += 1
        elif tecla == "USE_SPEED":
            if pode_atirar:
                self.sseq += 1
        elif tecla == "USE_GHOST":
            if pode_atirar:
                self.gseq += 1
        elif tecla in DIRECOES:
            self.dir_desejada = tecla
        consume_fire = getattr(self.ui, "consume_fire", None)
        if callable(consume_fire) and consume_fire() and pode_atirar:
            self.fseq += 1
        consume_speed = getattr(self.ui, "consume_speed", None)
        if callable(consume_speed) and consume_speed() and pode_atirar:
            self.sseq += 1
        consume_ghost = getattr(self.ui, "consume_ghost", None)
        if callable(consume_ghost) and consume_ghost() and pode_atirar:
            self.gseq += 1
        return None

    def enviar_input(self):
        """Envia UM INPUT com a direcao desejada, disparo e o ack atual.

        O INPUT e estado ("a direcao desejada e X"), por isso e enviado todo
        ciclo mesmo sem tecla nova: a perda de um e compensada pelo seguinte.
        O iseq cresce a cada envio (o host descarta iseq repetido ou antigo).
        Devolve True se enviou; False se ainda nao ha direcao desejada ou o
        envio falhou.
        """
        if self.dir_desejada is None:
            log.debug("INPUT nao enviado: ainda sem direcao desejada")
            return False
        self.iseq += 1
        return self.enviar(proto.input_msg(
            self.match_id,
            self.meu_pid,
            self.iseq,
            self.dir_desejada,
            self.ack,
            fseq=self.fseq if self.fseq > 0 else None,
            sseq=self.sseq if self.sseq > 0 else None,
            gseq=self.gseq if self.gseq > 0 else None,
        ))

    def enviar_input_se_for_hora(self, agora=None):
        """Chame a cada volta do laco: envia um INPUT a cada tick_ms.

        O primeiro sai na hora; os seguintes a cada tick_ms, sem acumular
        atraso (ver proximo_instante). 'agora' existe para testar com um
        relogio falso. Devolve True se um INPUT foi enviado nesta chamada.
        """
        agora = time.monotonic() if agora is None else agora
        if self._prox_input is None:
            self._prox_input = agora
        if agora < self._prox_input:
            return False
        enviado = self.enviar_input()
        self._prox_input = proximo_instante(self._prox_input, agora, self.tick_ms / 1000.0)
        return enviado

    # ---------- Parte 4: estado inicial e tela ----------

    def host_timeout_s(self):
        """Tempo sem TICK do host que o torna 'perdido' (timeouts.host_timeout_ms,
        padrao 3000 ms)."""
        t = self.cfg.get("timeouts") or {}
        return max(t.get("host_timeout_ms", 3000) / 1000.0, 0.001)

    def election_timeout_s(self):
        """Prazo de cada rodada de eleicao em segundos (timeouts.election_timeout_ms)."""
        t = self.cfg.get("timeouts") or {}
        if "election_timeout_ms" in t:
            return max(t["election_timeout_ms"] / 1000.0, 0.05)
        return min(1.5, max(0.15, self.host_timeout_s() * 0.6))

    def _estou_vivo(self):
        if self.jogo is not None:
            return bool(self.jogo["alive"].get(self.meu_pid, True))
        if self.view is not None:
            return bool(self.view.alive.get(self.meu_pid, True))
        return True

    def _receber_bruto(self, timeout):
        """Espera ate 'timeout' segundos por um datagrama bruto (dados, origem)."""
        if self.sock is None:
            return None
        self.sock.settimeout(max(timeout, 0.0))
        try:
            return self.sock.recvfrom(4096)
        except (socket.timeout, BlockingIOError):
            return None
        except ConnectionResetError:
            return None
        except OSError as e:
            log.warning("erro ao receber durante eleicao: %s", e)
            return None

    def _adotar_novo_host(self, novo_host_pid, novo_epoch):
        """Atualiza o host alvo apos eleicao/migracao bem-sucedida."""
        if self.host_pid != novo_host_pid:
            self.hosts_mortos.add(self.host_pid)
        self.host_pid = novo_host_pid
        self.host_addr = self.players[novo_host_pid]["addr"]
        self.host_epoch = novo_epoch
        self._ultimo_tick = time.monotonic()
        self._prox_input = None
        self._fila_eleicao.clear()
        self.fseq = 0
        self.sseq = 0
        self.gseq = 0
        log.info("peer %s migrou para novo host pid=%s (epoch=%d, addr=%s)",
                 self.meu_pid, novo_host_pid, novo_epoch, self.host_addr)

    def _verificar_fila_eleicao(self, ultimo_tick):
        """Processa mensagens de eleicao recebidas enquanto aguardava o host."""
        if not self._fila_eleicao:
            return None
        itens = list(self._fila_eleicao)
        self._fila_eleicao.clear()
        validos = [(dono, m) for dono, m in itens if m["epoch"] > self.host_epoch]
        if not validos:
            return None
        silencio = time.monotonic() - ultimo_tick
        if silencio < self.host_timeout_s() * 0.4:
            # Host atual acabou de mandar TICK; ignora alarme falso de outro peer
            return None
        # Se ja existe um NEW_HOST atualizado e com epoca maior, adota diretamente
        novos = [
            (dono, m) for dono, m in validos
            if m["t"] == "NEW_HOST" and m["tick"] >= self.ack
        ]
        if novos:
            dono, escolhido = max(novos, key=lambda item: (item[1]["epoch"], item[1]["tick"]))
            return {
                "ok": True,
                "acao": "NOVO_HOST",
                "host_pid": dono,
                "epoch": escolhido["epoch"],
                "tick": escolhido["tick"],
            }
        max_epoch = max(m["epoch"] for _, m in validos)
        # Se alguem anunciou NEW_HOST com estado atrasado (< self.ack), sobrescreve com epoch+1
        if any(m["t"] == "NEW_HOST" and m["tick"] < self.ack for _, m in validos):
            max_epoch += 1
            validos = []
        return self.eleger_host(epoch_inicial=max_epoch, mensagens_iniciais=validos)

    def _aplicar_resultado_eleicao(self, res, aguardando_inicio=False):
        """Aplica o resultado de eleger_host() no laco atual.

        Devolve None se o laco deve continuar (novo host adotado ou host antigo
        respondeu), ou o dict de retorno do laco (ASSUMIR_HOST, ABORT, QUIT,
        HOST_LOST ou {"ok": True, "tick": ...} durante aguardar_inicio).
        """
        if not res.get("ok"):
            return res
        acao = res.get("acao")
        if acao == "CONTINUAR_HOST":
            self._ultimo_tick = time.monotonic()
            tick_msg = res.get("tick")
            if tick_msg is not None:
                if aguardando_inicio:
                    if tick_msg["recs"]:
                        return {"ok": True, "tick": tick_msg}
                else:
                    self.aplicar_tick(tick_msg)
                    if self.cheat_reason is not None:
                        return {
                            "ok": False,
                            "motivo": "HOST_CHEATING",
                            "reason": self.cheat_reason,
                            "details": self.cheat_details,
                        }
            return None
        if acao == "NOVO_HOST":
            self._adotar_novo_host(res["host_pid"], res["epoch"])
            self.enviar_input_se_for_hora()
            tick_msg = res.get("tick_msg")
            if tick_msg is not None:
                if aguardando_inicio:
                    if tick_msg["recs"]:
                        return {"ok": True, "tick": tick_msg}
                else:
                    self.aplicar_tick(tick_msg)
                    if self.cheat_reason is not None:
                        return {
                            "ok": False,
                            "motivo": "HOST_CHEATING",
                            "reason": self.cheat_reason,
                            "details": self.cheat_details,
                        }
            return None
        if acao == "ASSUMIR_HOST":
            return {"ok": False, "motivo": "ASSUMIR_HOST", "eleicao": res}
        return {"ok": False, "motivo": "HOST_LOST"}

    def eleger_host(self, epoch_inicial=None, mensagens_iniciais=None):
        """Executa eleicao P2P deterministica de novo host sobre UDP.

        Protocolo por epoca (Bully/descoberta entre pares sobreviventes):
          1. Difunde ELECTION(pid, epoch, tick, alive) para todos os outros
             peers nao marcados como mortos e responde ELECTION_OK a quem pedir.
          2. Exige ao menos 1 outro peer responsivo (quorum minimo = 2) para
             evitar split-brain caso este peer tenha se desconectado da rede.
          3. Escolhe o vencedor deterministico por chave_prioridade(tick, alive, pid):
             maior tick > vivo > menor slot.
          4. Se este peer vencer, difunde NEW_HOST e devolve acao='ASSUMIR_HOST'.
             Caso contrario, aguarda NEW_HOST (ou TICK) do vencedor; se o vencedor
             tambem cair, faz failover em cascata na proxima epoca.
        """
        excluidos = set(self.hosts_mortos) | {self.host_pid}
        epoch = max(self.host_epoch + 1, epoch_inicial or (self.host_epoch + 1))
        timeout_s = self.election_timeout_s()
        retry_s = min(0.15, max(0.03, timeout_s / 4.0))
        settle_s = min(0.08, retry_s)
        pendentes = list(mensagens_iniciais or ())

        if self.view is not None and self.ui is not None:
            self.view.status = "Host caiu! Elegendo novo host..."
            self.ui.draw(self.view)

        for _ in range(max(len(self.players), 1)):
            outros_peers = sorted(
                pid for pid in self.players
                if pid != self.meu_pid and pid not in excluidos
            )
            if not outros_peers:
                log.warning("eleicao sem outros peers disponiveis -> HOST_LOST")
                return {"ok": False, "motivo": "HOST_LOST"}

            meu_vivo = self._estou_vivo()
            candidatos = {self.meu_pid: {"tick": self.ack, "alive": meu_vivo}}
            agora = time.monotonic()
            fim_descoberta = agora + timeout_s
            prox_envio = agora
            todos_vistos_em = None
            nova_rodada_epoch = None

            log.info("iniciando eleicao (pid=%s, epoch=%d, tick=%d, vivo=%s, alvos=%s)",
                     self.meu_pid, epoch, self.ack, meu_vivo, outros_peers)

            def tratar_msg_eleicao(dono, msg):
                nonlocal epoch, candidatos, todos_vistos_em, prox_envio, nova_rodada_epoch
                tipo = msg["t"]
                if tipo == "NEW_HOST":
                    if msg["pid"] == self.meu_pid:
                        return None
                    if msg["epoch"] >= epoch:
                        if msg["tick"] >= self.ack:
                            return {
                                "ok": True,
                                "acao": "NOVO_HOST",
                                "host_pid": dono,
                                "epoch": msg["epoch"],
                                "tick": msg["tick"],
                            }
                        # Novo host com estado atrasado: sobrescreve com epoch+1
                        log.warning("rejeitando NEW_HOST atrasado de pid=%s (tick=%d < meu ack=%d)",
                                    dono, msg["tick"], self.ack)
                        nova_rodada_epoch = msg["epoch"] + 1
                    return None

                if tipo in ("ELECTION", "ELECTION_OK"):
                    if msg["epoch"] > epoch:
                        epoch = msg["epoch"]
                        candidatos = {self.meu_pid: {"tick": self.ack, "alive": meu_vivo}}
                        todos_vistos_em = None
                        prox_envio = 0.0
                    if msg["epoch"] == epoch:
                        candidatos[dono] = {"tick": msg["tick"], "alive": msg["alive"]}
                        if tipo == "ELECTION":
                            self.enviar_para(
                                self.players[dono]["addr"],
                                proto.election_ok(self.match_id, self.meu_pid, epoch, self.ack, meu_vivo),
                            )
                        if todos_vistos_em is None and all(p in candidatos for p in outros_peers):
                            todos_vistos_em = time.monotonic() + settle_s
                return None

            # Processa mensagens que ja chegaram antes de entrarmos na eleicao
            iniciais, pendentes = pendentes, []
            for dono, msg in iniciais:
                if dono in excluidos or dono == self.meu_pid:
                    continue
                res = tratar_msg_eleicao(dono, msg)
                if res is not None:
                    return res

            # Fase 1: descoberta de candidatos vivos
            while True:
                if nova_rodada_epoch is not None:
                    break
                if self.ui is not None and self.ler_teclado(permitir_disparo=False) == "QUIT":
                    return {"ok": False, "motivo": "QUIT"}
                agora = time.monotonic()
                limite_atual = min(fim_descoberta, todos_vistos_em) if todos_vistos_em is not None else fim_descoberta
                if agora >= limite_atual:
                    break
                if agora >= prox_envio:
                    aviso = proto.election(self.match_id, self.meu_pid, epoch, self.ack, meu_vivo)
                    for p in outros_peers:
                        self.enviar_para(self.players[p]["addr"], aviso)
                    prox_envio = agora + retry_s
                espera = max(min(prox_envio, limite_atual, agora + PASSO_ESPERA) - time.monotonic(), 0.0)
                pacote = self._receber_bruto(espera)
                while pacote is not None:
                    dados, origem = pacote
                    msg = proto.decode(dados)
                    if msg is not None and msg.get("m") == self.match_id:
                        if origem == self.host_addr:
                            if msg["t"] == "TICK" and validar_recs(msg["recs"]):
                                return {"ok": True, "acao": "CONTINUAR_HOST", "tick": msg}
                            if msg["t"] == "ABORT":
                                return {"ok": False, "motivo": "ABORT", "reason": msg["reason"]}
                        else:
                            dono = self.addr_para_pid.get(origem)
                            if dono is not None and dono != self.meu_pid and validar_msg_eleicao(msg, self.match_id, dono):
                                res = tratar_msg_eleicao(dono, msg)
                                if res is not None:
                                    return res
                    if nova_rodada_epoch is not None:
                        break
                    pacote = self._receber_bruto(0)

            if nova_rodada_epoch is not None:
                epoch = nova_rodada_epoch
                continue

            # Quorum minimo: precisa de ao menos 1 outro peer responsivo
            if len(candidatos) < 2:
                log.warning("eleicao (epoch=%d) sem resposta de outros peers -> HOST_LOST", epoch)
                return {"ok": False, "motivo": "HOST_LOST"}

            vencedor = escolher_vencedor(candidatos)
            log.info("eleicao (epoch=%d) candidatos=%s -> vencedor=%s", epoch, candidatos, vencedor)

            if vencedor == self.meu_pid:
                anuncio = proto.new_host(self.match_id, self.meu_pid, epoch, self.ack)
                for p in outros_peers:
                    self.enviar_para(self.players[p]["addr"], anuncio)
                peers_ack = {
                    p: info["tick"] for p, info in candidatos.items() if p != self.meu_pid
                }
                return {
                    "ok": True,
                    "acao": "ASSUMIR_HOST",
                    "host_pid": self.meu_pid,
                    "epoch": epoch,
                    "dead_hosts": set(excluidos),
                    "peers_ack": peers_ack,
                }

            # Fase 2: outro peer venceu; aguarda NEW_HOST (ou TICK direto do vencedor)
            vencedor_addr = self.players[vencedor]["addr"]
            fim_espera = time.monotonic() + timeout_s
            prox_lembrete = time.monotonic() + retry_s
            reiniciar_epoch = None
            while time.monotonic() < fim_espera:
                if self.ui is not None and self.ler_teclado(permitir_disparo=False) == "QUIT":
                    return {"ok": False, "motivo": "QUIT"}
                agora = time.monotonic()
                if agora >= prox_lembrete:
                    self.enviar_para(
                        vencedor_addr,
                        proto.election_ok(self.match_id, self.meu_pid, epoch, self.ack, meu_vivo),
                    )
                    prox_lembrete = agora + retry_s
                espera = max(min(fim_espera, prox_lembrete, agora + PASSO_ESPERA) - time.monotonic(), 0.0)
                pacote = self._receber_bruto(espera)
                while pacote is not None:
                    dados, origem = pacote
                    msg = proto.decode(dados)
                    if msg is not None and msg.get("m") == self.match_id:
                        if origem == self.host_addr:
                            if msg["t"] == "TICK" and validar_recs(msg["recs"]):
                                return {"ok": True, "acao": "CONTINUAR_HOST", "tick": msg}
                            if msg["t"] == "ABORT":
                                return {"ok": False, "motivo": "ABORT", "reason": msg["reason"]}
                        else:
                            dono = self.addr_para_pid.get(origem)
                            if dono is not None and dono != self.meu_pid:
                                if validar_msg_eleicao(msg, self.match_id, dono):
                                    if msg["t"] == "NEW_HOST" and msg["epoch"] >= epoch:
                                        if msg["tick"] >= self.ack:
                                            return {
                                                "ok": True,
                                                "acao": "NOVO_HOST",
                                                "host_pid": dono,
                                                "epoch": msg["epoch"],
                                                "tick": msg["tick"],
                                            }
                                        reiniciar_epoch = msg["epoch"] + 1
                                        break
                                    if msg["t"] == "ELECTION":
                                        if msg["epoch"] > epoch:
                                            pendentes.append((dono, msg))
                                            reiniciar_epoch = msg["epoch"]
                                            break
                                        if msg["epoch"] == epoch:
                                            self.enviar_para(
                                                self.players[dono]["addr"],
                                                proto.election_ok(self.match_id, self.meu_pid, epoch, self.ack, meu_vivo),
                                            )
                                elif (origem == vencedor_addr and msg["t"] == "TICK"
                                      and validar_recs(msg["recs"])):
                                    # NEW_HOST pode ter se perdido; TICK do vencedor confirma posse
                                    return {
                                        "ok": True,
                                        "acao": "NOVO_HOST",
                                        "host_pid": vencedor,
                                        "epoch": epoch,
                                        "tick": self.ack,
                                        "tick_msg": msg,
                                    }
                    pacote = self._receber_bruto(0)
                if reiniciar_epoch is not None:
                    break

            if reiniciar_epoch is not None:
                epoch = reiniciar_epoch
                continue

            # Vencedor tambem nao respondeu: failover em cascata excluindo-o
            log.warning("vencedor pid=%s nao anunciou NEW_HOST (epoch=%d); tentando proximo candidato",
                        vencedor, epoch)
            excluidos.add(vencedor)
            epoch += 1

        return {"ok": False, "motivo": "HOST_LOST"}

    def _assumir_como_host(self, eleicao):
        """Transiciona este Client para Host reaproveitando socket, tela e estado."""
        from peer.host import Host

        novo_epoch = eleicao["epoch"]
        self.host_pid = self.meu_pid
        self.host_addr = self.meu_addr
        self.host_epoch = novo_epoch
        self.hosts_mortos.update(eleicao.get("dead_hosts") or ())
        self.virou_host = True

        if self.on_become_host is not None:
            try:
                self.on_become_host(self.meu_pid, novo_epoch)
            except Exception as e:
                log.warning("callback on_become_host falhou: %s", e)

        if self.jogo is None and self.state is not None:
            self.jogo = estado_do_welcome(self.state)
            for rec in self.historico:
                self.jogo = aplicar_registro_seguro(self.jogo, rec)

        # Entrega a posse do socket UDP ao novo Host (sem fechar/reabrir a porta)
        sock = self.sock
        self.sock = None

        novo_host = Host.from_migration(
            self.cfg,
            self.match_start,
            host_slot=self.meu_pid,
            host_epoch=novo_epoch,
            initial_state=self.jogo,
            initial_historico=self.historico,
            dead_hosts=self.hosts_mortos,
            peers_ack=eleicao.get("peers_ack"),
            sock=sock,
            ui=self.ui,
            view=self.view,
            dir_inicial=self.dir_desejada,
        )
        self._host_migrado = novo_host
        log.info("peer %s assumindo como Host (epoch=%d, tick=%d)",
                 self.meu_pid, novo_epoch, len(self.historico))
        resultado = novo_host.run()
        self.ack = len(novo_host.historico)
        self.historico = list(novo_host.historico)
        self.jogo = novo_host.jogo
        return resultado

    def montar_view(self):
        """Cria o GameView a partir do WELCOME (exige o handshake feito)."""
        if self.state is None:
            raise RuntimeError("montar_view() exige o handshake feito (sem WELCOME)")
        from peer.ui import GameView
        nomes = {pid: jogador["name"] for pid, jogador in self.players.items()}
        self.view = GameView(self.meu_pid, nomes)
        self.view.countdown_ms = self.countdown_ms
        self.view.t_welcome = self.t_welcome
        self.view.load_welcome(self.state)
        return self.view

    def abrir_tela(self):
        """Devolve a ui a usar. Se o main passou uma, usa essa (e o main cuida
        de fecha-la e do wait_key). Se nao, abre a propria TerminalUI, que
        deve ser fechada com fechar_tela()."""
        if self.ui is None:
            tela = _criar_tela()
            self.ui = tela.__enter__()
            self._tela_propria = tela
        return self.ui

    def fechar_tela(self):
        """Fecha so a tela que este Client abriu (nunca a que veio do main)."""
        if self._tela_propria is not None:
            tela, self._tela_propria = self._tela_propria, None
            self.ui = None
            tela.__exit__(None, None, None)

    def aguardar_inicio(self):
        """Mostra a arena e espera a partida comecar (READY -> PLAYING).

        A partida comeca no primeiro TICK que traz registros. Antes disso o
        host manda TICK vazio (sinal de vida) enquanto espera os outros
        jogadores e durante a contagem; nao da para distinguir uma coisa da
        outra, entao a tela mostra apenas uma mensagem de espera.

        Durante a espera, as teclas de direcao ja atualizam dir_desejada e o
        INPUT ja e enviado a cada tick_ms (sinal de vida, README secao 10).
        O primeiro TICK com registros NAO e aplicado aqui: vai no retorno,
        para a Parte 6 aplicar em ordem.

        Devolve:
          {"ok": True,  "tick": <mensagem TICK com recs>}
          {"ok": False, "motivo": "ABORT", "reason": <texto>}
          {"ok": False, "motivo": "QUIT"}          (jogador apertou Q)
          {"ok": False, "motivo": "HOST_LOST"}     (sem TICK por host_timeout_ms)
        """
        if self.ui is None:
            raise RuntimeError("aguardar_inicio() exige a tela aberta (abrir_tela())")
        view = self.view or self.montar_view()
        view.status = "Conectado! Aguardando o inicio da partida...  (Q: sair)"
        limite = self.host_timeout_s()
        ultimo_tick = self.t_welcome if self.t_welcome is not None else time.monotonic()
        while True:
            self.ui.draw(view)
            if self.ler_teclado(permitir_disparo=False) == "QUIT":
                return {"ok": False, "motivo": "QUIT"}
            self.enviar_input_se_for_hora()      # sinal de vida desde o WELCOME (Parte 5)
            espera = PASSO_ESPERA
            if self._prox_input is not None:
                espera = max(min(PASSO_ESPERA, self._prox_input - time.monotonic()), 0.0)
            msg = self.receber(espera)
            agora = time.monotonic()
            if msg is not None:
                if msg["t"] == "ABORT":
                    return {"ok": False, "motivo": "ABORT", "reason": msg["reason"]}
                if msg["t"] == "TICK":
                    ultimo_tick = agora
                    if msg["recs"]:
                        return {"ok": True, "tick": msg}
                # WELCOME repetido (resposta a um HELLO reenviado): ignorar
            eleicao_evento = self._verificar_fila_eleicao(ultimo_tick)
            if eleicao_evento is not None:
                saida = self._aplicar_resultado_eleicao(eleicao_evento, aguardando_inicio=True)
                if saida is not None:
                    return saida
                ultimo_tick = self._ultimo_tick or time.monotonic()
                continue
            if agora - ultimo_tick > limite:
                log.warning("sem TICK do host por %.1f s antes do inicio", limite)
                eleicao_res = self.eleger_host()
                saida = self._aplicar_resultado_eleicao(eleicao_res, aguardando_inicio=True)
                if saida is not None:
                    return saida
                ultimo_tick = self._ultimo_tick or time.monotonic()

    # ---------- Parte 7: fim confiavel e run() ----------

    def confirmar_fim(self, duracao_s=None):
        """Depois de ver o fim, segue mandando INPUT com o ack FINAL por
        duracao_s (padrao fim_duracao_s, ~2 s; README, secao 11).

        Por que: o host so encerra (estado ENDING) quando todos os peers
        confirmam o ultimo ciclo, e nao existe resposta do host a esse ack. Um
        unico INPUT pode se perder; varios, um por ciclo, garantem que chega.
        Durante a espera, o que o host reenviar (TICK, WELCOME) e ignorado e a
        tela continua desenhada com o resultado.
        """
        duracao = self.fim_duracao_s if duracao_s is None else duracao_s
        limite = time.monotonic() + duracao
        self._prox_input = None                  # o primeiro INPUT sai na hora
        if self.view is not None:
            self.view.confirming = True
        try:
            while time.monotonic() < limite:
                if self.ui is not None and self.view is not None:
                    self.ui.draw(self.view)
                self.enviar_input_se_for_hora()
                espera = PASSO_ESPERA
                if self._prox_input is not None:
                    espera = max(min(PASSO_ESPERA, self._prox_input - time.monotonic()), 0.0)
                espera = min(espera, max(limite - time.monotonic(), 0.0))
                drenados = 0
                while drenados < MAX_PACOTES_POR_VOLTA and self.receber(espera) is not None:
                    drenados += 1
                    espera = 0.0                 # esvazia a fila e descarta
        finally:
            if self.view is not None:
                self.view.confirming = False
                if self.ui is not None:
                    self.ui.draw(self.view)

    def _resultado(self, r):
        """Converte o retorno de aguardar_inicio/rodar_partida/handshake no
        dict que o main.py espera: {"result": ..., "winner": ...}."""
        if r.get("ok"):
            fim = r["fim"]
            return {"result": fim["result"], "winner": fim.get("winner")}
        motivo = r.get("motivo")
        if motivo == "HOST_LOST":
            return {"result": "HOST_LOST", "winner": None}
        if motivo == "QUIT":
            return {"result": "QUIT", "winner": None}
        if motivo == "HOST_CHEATING":
            return {
                "result": "HOST_CHEATING",
                "winner": None,
                "reason": r.get("reason") or "trapaca ou adulteracao detectada no host",
            }
        if motivo == "DEADLINE":
            razao = "o host nao respondeu ao HELLO"
        else:
            razao = r.get("reason") or "partida abortada"
        return {"result": "ABORT", "winner": None, "reason": razao}

    def _mostrar_final(self, r):
        """Deixa na ultima linha da tela o motivo do fim (se nao foi uma vitoria/empate)."""
        if self.ui is None or self.view is None or r.get("ok"):
            return
        motivo = r.get("motivo")
        if motivo == "HOST_LOST":
            self.view.status = "O host parou de responder. Partida encerrada.  (pressione qualquer tecla)"
        elif motivo == "HOST_CHEATING":
            self.view.status = "ANTI-CHEAT: host adulterado (%s).  (pressione qualquer tecla)" % r.get("reason")
        elif motivo == "ABORT":
            self.view.status = "Partida encerrada pelo host (%s).  (pressione qualquer tecla)" % r.get("reason")
        else:
            return
        self.ui.draw(self.view)

    def run(self):
        """Joga a partida inteira como peer e devolve {"result", "winner"}.

        Ordem: abrir socket -> handshake -> tela -> esperar inicio -> jogar ->
        confirmar o fim. Sempre fecha o socket e (so se foi este Client que a
        abriu) a tela, mesmo com erro ou Ctrl+C: o terminal volta ao normal.
        Se a ui veio do main, o main cuida do wait_key; se o Client abriu a
        propria tela, ele espera uma tecla no fim (menos quando o jogador saiu com Q).
        """
        try:
            self.abrir()
        except ErroPreparacao as e:
            log.error("nao foi possivel preparar o peer: %s", e)
            return {"result": "ABORT", "winner": None, "reason": str(e)}
        try:
            hs = self.handshake()
            if not hs["ok"]:
                return self._resultado(hs)
            self.abrir_tela()
            self.montar_view()
            r = self.aguardar_inicio()
            if r["ok"]:
                r = self.rodar_partida(tick_inicial=r["tick"])
            if r.get("motivo") == "ASSUMIR_HOST":
                resultado = self._assumir_como_host(r["eleicao"])
                if self._tela_propria is not None:
                    self.ui.wait_key()
                log.info("partida terminou para o peer %s (como host migrado): %s",
                         self.meu_pid, resultado)
                return resultado
            if r["ok"]:
                self.confirmar_fim()
            self._mostrar_final(r)
            if self._tela_propria is not None and r.get("motivo") != "QUIT":
                self.ui.wait_key()
            resultado = self._resultado(r)
            log.info("partida terminou para o peer %s: %s", self.meu_pid, resultado)
            return resultado
        except KeyboardInterrupt:
            log.warning("peer interrompido (Ctrl+C)")
            return {"result": "ABORT", "winner": None, "reason": "interrompido (Ctrl+C)"}
        finally:
            self.fechar_tela()
            self.fechar()
