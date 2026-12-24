"""Host (árbitro) da partida DualNode. Roteiro: docs/roteiro-host.md"""
import logging
import math
import os
import socket
import time

from common import integrity
from common import protocol as proto
from common.game_logic import aplicar_registro, novo_estado, step, welcome_state
from common.protocol import FloodTracker, decode, encode
from peer.election import clonar_estado, validar_msg_eleicao
from peer.ui import GameView

log = logging.getLogger("host")

# Tamanho máximo de um datagrama UDP, tanto pra enviar quanto pra aceitar
MAX_DATAGRAMA = 1200
# Quanto tempo de contagem regressiva antes da partida começar
COUNTDOWN_MS = 3000
# Se o host atrasar mais que isso (em número de ticks), em vez de correr pra
# recuperar ele simplesmente reajusta o relógio
TOLERANCIA_ATRASO = 5
# Quantos registros de ciclo no máximo vão dentro de cada TICK
JANELA = 8
# Limite máximo de datagramas processados por iteração do loop (anti-flood)
MAX_PACOTES_POR_VOLTA = 64
# Descartes do mesmo IP dentro da janela (FloodTracker) para logar WARNING de flood
FLOOD_WARNING_THRESHOLD = 50
# No maximo 1 aviso de "limite de pacotes atingido" a cada tantos segundos
AVISO_LIMITE_INTERVALO_S = 5.0

# Tipos que um PEER pode mandar ao host, por estado do host.
# Qualquer coisa fora dessa tabela é descartada.
ACEITOS = {
    "COLLECTING": {"HELLO", "INPUT"},
    "COUNTDOWN": {"HELLO", "INPUT"},
    "RUNNING": {"INPUT", "ELECTION", "NEW_HOST"},
    "ENDING": {"INPUT", "ELECTION", "NEW_HOST"},
}

def configurar_log(caminho="logs/host.log", nivel="DEBUG"):
    # Cria a pasta do log se houver diretório e ainda não existir
    pasta = os.path.dirname(caminho)
    if pasta:
        os.makedirs(pasta, exist_ok=True)
    valor_nivel = getattr(logging, str(nivel).upper(), None)
    if not isinstance(valor_nivel, int):
        valor_nivel = logging.DEBUG
    # filemode="w" apaga o log da partida anterior a cada execução
    logging.basicConfig(
        filename=caminho,
        filemode="w",
        level=valor_nivel,
        format="%(asctime)s %(levelname)s %(message)s",
        force=True,
    )
def _proximo_instante(proximo, agora, tick_s):
    # Calcula quando deve acontecer o próximo ciclo.
    # Somar o tick ao horário que estava previsto (e não ao horário de agora)
    # evita que pequenos atrasos se acumulem e o jogo fique mais lento.

    proximo += tick_s
    # Mas se o atraso ficou grande demais (travou, PC ocupado...), desiste de
    # recuperar o tempo perdido e recomeça a contar a partir de agora.
    if agora - proximo > TOLERANCIA_ATRASO * tick_s:
        log.warning("atrasado %.0f ms; reajustando o relógio do ciclo",
                    (agora - proximo) * 1000)
        proximo = agora + tick_s
    return proximo


class Host:
    # O Host é o árbitro: só ele decide o que acontece no jogo. Os outros
    # jogadores (peers) mandam suas direções e recebem de volta o resultado de cada ciclo.
    #
    # Estados possíveis: COLLECTING -> COUNTDOWN -> RUNNING -> ENDING -> FINISHED
    # (ou ABORTED se algo der errado)

    def __init__(self, config, match_start, ui=None, *,
                 host_slot=None, host_epoch=0,
                 initial_state=None, initial_historico=None,
                 dead_hosts=None, peers_ack=None,
                 sock=None, view=None, dir_inicial=None):
        self.config = config
        # match_start = dados da partida (id, jogadores, tamanho do mapa...)
        self.match_start = match_start
        # ui pode ser None, aí o host roda sem desenhar nada na tela
        self.ui = ui
        self.sock = sock
        self._host_slot_explicito = host_slot
        self.host_epoch = int(host_epoch)
        self.migrado = initial_state is not None
        self.dead_hosts = set(dead_hosts or ())
        self.meu_pid = None
        # pid -> nome de todo mundo, inclusive do próprio host
        self.nomes = {}
        # pid -> dados de rede de cada peer (sem o host)
        self.jog = {}
        # Endereço (ip, porta) -> pid. Serve pra saber de quem veio um datagrama
        self.addr_para_pid = {}
        self._montar_jogadores()
        self.estado = "RUNNING" if self.migrado else "COLLECTING"
        cfg = match_start["config"]
        self.width, self.height, self.tick_ms = cfg["width"], cfg["height"], cfg["tick_ms"]
        # Tempos limite vêm da config, com valor padrão se não estiverem lá
        t = config.get("timeouts", {})
        # Quanto tempo esperar os peers mandarem HELLO
        self.hello_deadline_s = t.get("hello_deadline_ms", 10000) / 1000
        # Quanto tempo de silêncio até considerar um peer desconectado
        self.peer_timeout_s = t.get("peer_timeout_ms", 3000) / 1000

        # Estado real do jogo (posições, quem está vivo...)
        if self.migrado:
            self.jogo = clonar_estado(initial_state)
            self.historico = list(initial_historico or [])
        else:
            self.jogo = novo_estado(self.width, self.height, sorted(self.nomes))
            self.historico = []
        # Peers que nunca apareceram na fase inicial (ou host anterior que caiu na migração)
        self.desconectados_iniciais = set()
        # Peers que serão eliminados por desconexão no próximo ciclo
        self.a_eliminar = set()
        # Anti-flood: descartes por motivo (diagnostico) e por IP numa janela de tempo
        self.descartados = {}
        self._flood = FloodTracker(FLOOD_WARNING_THRESHOLD)
        self._ultimo_aviso_limite = float("-inf")
        self.resultado = None
        self.motivo_abort = None
        # Se outro host mais novo/atualizado assumir (anti split-brain)
        self.rebaixado = False
        self.novo_host_externo = None
        # Quantos ciclos ainda reanunciar NEW_HOST para peers sem INPUT após migração
        self._anuncios_restantes = 5 if self.migrado else 0
        # Última direção apertada pelo teclado do host e pedidos de disparo/poderes
        self.dir_host = dir_inicial
        self.fire_host = False
        self.speed_host = False
        self.ghost_host = False
        self.quer_sair = False

        if self.migrado:
            agora = time.monotonic()
            acks = peers_ack or {}
            for pid, j in self.jog.items():
                if pid in self.dead_hosts:
                    j["conectado"] = False
                    j["presente"] = False
                    if self.jogo["alive"].get(pid, False):
                        self.desconectados_iniciais.add(pid)
                else:
                    j["presente"] = True
                    j["conectado"] = True
                    j["ack"] = max(0, min(int(acks.get(pid, 0)), len(self.historico)))
                    j["visto"] = agora

        # GameView é o que a interface desenha. O host também mantém a sua.
        if view is not None:
            self.view = view
            self.view.my_pid = self.meu_pid
        else:
            self.view = GameView(self.meu_pid, self.nomes)
            if self.migrado:
                self.view.load_state(self.jogo, tick=len(self.historico))
            else:
                self.view.load_welcome(welcome_state(self.jogo, self.tick_ms))
        ac = config.get("anticheat") or {}
        self._integrity_root = ac.get("root_dir")
        # check_loaded é sempre ativo (decisão do commit 8755ebe); não depende de
        # verify_runtime, que só liga/desliga a auditoria de regras do Client.
        self._check_loaded_modules = bool(ac.get("check_loaded", True))
        
        log.info("Host criado (partida %s, slot=%s, epoch=%d, migrado=%s, tick=%d)",
                 match_start.get("match_id"), self.meu_pid, self.host_epoch,
                 self.migrado, len(self.historico))

    @classmethod
    def from_migration(cls, config, match_start, host_slot, host_epoch,
                       initial_state, initial_historico=None, *,
                       dead_hosts=None, peers_ack=None,
                       sock=None, ui=None, view=None, dir_inicial=None):
        """Cria um Host assumindo uma partida em andamento após eleição."""
        return cls(
            config,
            match_start,
            ui=ui,
            host_slot=host_slot,
            host_epoch=host_epoch,
            initial_state=initial_state,
            initial_historico=initial_historico,
            dead_hosts=dead_hosts,
            peers_ack=peers_ack,
            sock=sock,
            view=view,
            dir_inicial=dir_inicial,
        )

    def _enviar_tick_vazio(self, so_presentes=False):
        # TICK sem registros: serve só pra avisar "estou vivo" e manter a
        # conexão ativa antes do jogo começar. Com so_presentes=True, manda
        # apenas pra quem já mandou HELLO.
        for pid, j in self.jog.items():
            if j["conectado"] and (j["presente"] or not so_presentes):
                self._enviar(pid, proto.tick(self.match_start["match_id"], [], pid=self.meu_pid))

    def _fase_countdown(self):
        # Contagem regressiva: manda TICKs vazios no ritmo normal do jogo.
        # Assim os peers já veem o intervalo certo entre ticks antes de valer.
        # Devolve o instante do próximo ciclo, ou None se o host quis sair.

        tick_s = self.tick_ms / 1000
        # Quantos ticks cabem dentro da contagem
        total = math.ceil(COUNTDOWN_MS / self.tick_ms)
        log.info("COUNTDOWN: %d TICKs vazios, um a cada %d ms", total, self.tick_ms)

        proximo = time.monotonic()
        # intervalos guarda o tempo real entre ticks, só pra registrar no log
        enviados, ultimo, intervalos = 0, None, []
        while enviados < total:

            self._ler_teclado()
            if self.quer_sair:
                return None

            # Continua atendendo a rede durante a contagem (HELLO atrasado, INPUT...)
            for dados, addr in self._receber_tudo():
                self._tratar_datagrama(dados, addr)

            # Ainda não chegou a hora do próximo tick: dorme um pouquinho e volta
            agora = time.monotonic()
            if agora < proximo:
                time.sleep(min(proximo - agora, 0.005))
                continue

            self._enviar_tick_vazio()
            enviados += 1
            restante = math.ceil((total - enviados) * tick_s)
            self._desenhar("Começa em %d s" % restante if restante else "VAI!")

            if ultimo is not None:
                intervalos.append((agora - ultimo) * 1000)
            ultimo = agora
            proximo = _proximo_instante(proximo, agora, tick_s)

        if intervalos:
            log.info("COUNTDOWN concluído: intervalo médio %.1f ms (mín %.1f, máx %.1f)",
                     sum(intervalos) / len(intervalos), min(intervalos), max(intervalos))

        self.estado = "RUNNING"
        self.view.status = ""
        # Zera o "visto por último" de todo mundo, senão o tempo que passou na
        # contagem poderia contar como silêncio e gerar timeout injusto
        agora = time.monotonic()
        self.fire_host = False
        self.speed_host = False
        self.ghost_host = False
        for j in self.jog.values():
            if j["conectado"]:
                j["visto"] = agora
            j["fire_pending"] = False
            j["speed_pending"] = False
            j["ghost_pending"] = False
        return proximo

    def _descartar(self, addr, motivo):
        # Joga fora um datagrama inválido. Conta por motivo e por IP (janela de tempo).
        ip = addr[0] if isinstance(addr, tuple) else str(addr)
        primeiro = motivo not in self.descartados
        self.descartados[motivo] = self.descartados.get(motivo, 0) + 1
        n, flood = self._flood.registrar(ip)
        if flood:
            log.warning("FLOOD de %s: %d descartes na janela (último motivo: %s)", ip, n, motivo)
        elif primeiro:
            # DEBUG some em produção: o 1º descarte de cada motivo sobe para WARNING
            log.warning("primeiro descarte por '%s' (de %s)", motivo, addr)
        else:
            log.debug("descartado de %s: %s", addr, motivo)
        return None

    def _validar(self, dados, addr):
        # Porteiro de toda mensagem que chega. Se passar por todas as checagens,
        # devolve (pid, mensagem). Se falhar em qualquer uma, devolve None.

        # Grande demais: provavelmente lixo ou ataque
        if len(dados) > MAX_DATAGRAMA:
            return self._descartar(addr, "grande demais (%d bytes)" % len(dados))

        # Não é uma mensagem do protocolo
        msg = decode(dados)
        if msg is None:
            return self._descartar(addr, "mensagem inválida")

        # Mensagem de outra partida (por exemplo, sobra de uma partida antiga)
        if msg.get("m") != self.match_start.get("match_id"):
            return self._descartar(addr, "partida diferente")

        pid = msg.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int):
            return self._descartar(addr, "pid ausente ou inválido")

        # O endereço de origem precisa ser de um jogador conhecido, e o pid que
        # a mensagem diz ter tem que bater com o dono desse endereço.
        # Isso impede um peer de se passar por outro.
        dono = self._pid_da_origem(addr)
        if dono is None:
            return self._descartar(addr, "origem desconhecida")
        if dono != pid:
            return self._descartar(addr, "pid %s veio do endereço do pid %s" % (pid, dono))

        # Por fim, o tipo da mensagem tem que fazer sentido no estado atual
        if msg["t"] not in ACEITOS.get(self.estado, set()):
            return self._descartar(addr, "tipo %s fora de estado (%s)" % (msg["t"], self.estado))

        return pid, msg

    def _tratar_datagrama(self, dados, addr):
        # Valida e depois manda pro tratamento certo conforme o tipo
        r = self._validar(dados, addr)
        if r is None:
            return
        pid, msg = r
        if msg["t"] == "HELLO":
            self._tratar_hello(pid, msg, addr)
        elif msg["t"] == "INPUT":
            self._tratar_input(pid, msg)
        elif msg["t"] == "ELECTION":
            self._tratar_eleicao(pid, msg)
        elif msg["t"] == "NEW_HOST":
            self._tratar_new_host(pid, msg)

    def _enviar_new_host(self, pid=None):
        """Anuncia autoridade deste host (após migração ou em resposta a ELECTION)."""
        msg = proto.new_host(
            self.match_start["match_id"], self.meu_pid, self.host_epoch, len(self.historico)
        )
        if pid is not None:
            if pid in self.jog:
                self._enviar(pid, msg)
            return
        for p, j in self.jog.items():
            if j["conectado"]:
                self._enviar(p, msg)

    def _tratar_eleicao(self, pid, msg):
        """Responde a um ELECTION recebido enquanto este host está ativo."""
        if not validar_msg_eleicao(msg, self.match_start.get("match_id"), pid):
            return
        j = self.jog[pid]
        if msg["epoch"] > self.host_epoch and msg["tick"] > len(self.historico):
            log.warning("ELECTION de pid %s com epoch %d e tick %d > nosso tick %d; cedendo host",
                        pid, msg["epoch"], msg["tick"], len(self.historico))
            self.rebaixado = True
            return
        if msg["epoch"] > self.host_epoch:
            self.host_epoch = msg["epoch"]
        if j["conectado"]:
            j["visto"] = time.monotonic()
            j["ack"] = max(j["ack"], min(msg["tick"], len(self.historico)))
        log.info("ELECTION de pid %s (epoch=%d, tick=%d): reafirmando NEW_HOST (epoch=%d, tick=%d)",
                 pid, msg["epoch"], msg["tick"], self.host_epoch, len(self.historico))
        self._enviar_new_host(pid)

    def _tratar_new_host(self, pid, msg):
        """Trata NEW_HOST vindo de outro peer (proteção contra split-brain)."""
        if not validar_msg_eleicao(msg, self.match_start.get("match_id"), pid):
            return
        if msg["epoch"] > self.host_epoch and msg["tick"] >= len(self.historico):
            log.warning("NEW_HOST externo de pid %s (epoch=%d, tick=%d); cedendo host",
                        pid, msg["epoch"], msg["tick"])
            self.novo_host_externo = msg
            self.rebaixado = True

    def _enviar(self, pid, msg):
        dados = encode(msg)
        # Só avisa no log se passar do limite. Quem monta a mensagem é que deve cuidar disso.
        if len(dados) > MAX_DATAGRAMA:
            log.error("mensagem %s para pid %s tem %d bytes (limite %d)",
                      msg.get("t"), pid, len(dados), MAX_DATAGRAMA)
        # UDP pode falhar sem ser grave, então só registra e segue o jogo
        try:
            self.sock.sendto(dados, self.jog[pid]["addr"])
        except OSError as e:
            log.warning("falha ao enviar %s para pid %s: %s", msg.get("t"), pid, e)

    def _tratar_hello(self, pid, msg, addr):
        # HELLO é o peer dizendo "cheguei". Respondemos com WELCOME.
        j = self.jog[pid]
        # Se o peer já foi dado como ausente (passou do prazo), não aceita mais
        if not j["conectado"]:
            log.info("HELLO tardio de pid %s ignorado (já dado como ausente)", pid)
            return
        j["presente"] = True
        j["visto"] = time.monotonic()
        nonce = msg.get("nonce") if isinstance(msg.get("nonce"), str) else ""
        log.info("HELLO de pid %s: respondendo WELCOME", pid)
        self._enviar_welcome(pid, nonce=nonce)

    def _enviar_welcome(self, pid, nonce=""):
        # WELCOME leva o estado inicial do jogo, o tempo da contagem e a prova
        # criptográfica de integridade do código do host (desafio-resposta via nonce).
        # Se o peer mandar HELLO de novo (porque o WELCOME se perdeu), é só reenviar.
        prova = integrity.build_udp_attestation(
            nonce=nonce,
            match_id=self.match_start["match_id"],
            host_pid=self.meu_pid,
            root_dir=self._integrity_root,
            check_loaded=self._check_loaded_modules,
        )
        self._enviar(pid, proto.welcome(
            self.match_start["match_id"],
            welcome_state(self.jogo, self.tick_ms),
            COUNTDOWN_MS,
            integrity=prova,
            pid=self.meu_pid,
        ))

    def _abortar(self, motivo, tentativas=3, intervalo_s=0.05):
        # Encerra a partida avisando todo mundo com ABORT.
        # Manda algumas vezes seguidas porque UDP não garante que a mensagem chega.

        self.estado = "ABORTED"
        self.motivo_abort = motivo
        log.warning("partida abortada: %s", motivo)
        self._desenhar("Partida encerrada (%s). Pressione qualquer tecla." % motivo)
        for i in range(tentativas):
            for pid, j in self.jog.items():
                if j["conectado"]:
                    self._enviar(pid, proto.abort(
                        self.match_start["match_id"], motivo, pid=self.meu_pid
                    ))
            # Não precisa esperar depois da última tentativa
            if i < tentativas - 1:
                time.sleep(intervalo_s)

    def _fase_collecting(self):
        # Primeira fase: espera os peers mandarem HELLO, até um prazo.
        # Devolve True pra seguir pra contagem, False se a partida não vai rolar.

        self._desenhar("Aguardando jogadores...")
        tick_s = self.tick_ms / 1000
        # Enquanto espera, manda TICK vazio de tempos em tempos pra quem já chegou
        proximo_vida = time.monotonic() + tick_s
        limite = time.monotonic() + self.hello_deadline_s
        while time.monotonic() < limite:
            for dados, addr in self._receber_tudo():
                self._tratar_datagrama(dados, addr)
            # Se todo mundo já chegou, não precisa esperar o prazo inteiro
            if all(j["presente"] for j in self.jog.values()):
                log.info("todos os peers se apresentaram")
                break
            agora = time.monotonic()
            if agora >= proximo_vida:
                self._enviar_tick_vazio(so_presentes=True)
                proximo_vida = agora + tick_s
            time.sleep(0.01)
            self._ler_teclado()
            if self.quer_sair:
                return False

        # Quem não apareceu até o prazo sai da partida. Ele vai ser eliminado
        # com motivo DISC logo no primeiro ciclo.
        ausentes = [pid for pid, j in self.jog.items() if not j["presente"]]
        for pid in ausentes:
            self.jog[pid]["conectado"] = False
            self.desconectados_iniciais.add(pid)
        if ausentes:
            log.warning("não se apresentaram (serão eliminados com DISC): %s", ausentes)

        # Sem ninguém pra jogar contra, não faz sentido continuar
        if len(ausentes) == len(self.jog):           # só o host sobrou
            self._abortar("jogadores insuficientes")
            return False
        self.estado = "COUNTDOWN"
        return True


    def _tratar_input(self, pid, msg):
        # INPUT é o peer dizendo qual direção quer seguir.
        # Campos: iseq = número de sequência do input, dir = direção,
        # ack = quantos ciclos do histórico o peer já recebeu.
        j = self.jog[pid]
        if not j["conectado"]:
            return
        if not j["presente"]:
            log.debug("INPUT de pid %s antes do HELLO", pid)
            return

        # Confere se os campos são do tipo certo. O isinstance(v, bool) é porque
        # em Python True/False também contam como int e não queremos isso.
        iseq, d, ack = msg.get("iseq"), msg.get("dir"), msg.get("ack")
        fseq = msg.get("fseq")
        sseq = msg.get("sseq")
        gseq = msg.get("gseq")
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (iseq, ack)) or ack < 0:
            log.debug("INPUT de pid %s com iseq/ack inválido: %s", pid, msg)
            return
        for nome_seq, val_seq in (("fseq", fseq), ("sseq", sseq), ("gseq", gseq)):
            if val_seq is not None and (isinstance(val_seq, bool) or not isinstance(val_seq, int) or val_seq < 0):
                log.debug("INPUT de pid %s com %s inválido: %s", pid, nome_seq, msg)
                return
        if d not in ("U", "D", "L", "R"):
            log.debug("INPUT de pid %s com direção inválida: %r", pid, d)
            return
        # UDP pode entregar fora de ordem ou duplicado. Só vale input mais novo
        # que o último que já aceitamos.
        if iseq <= j["iseq"]:
            log.debug("INPUT de pid %s repetido/atrasado (iseq %s <= %s)", pid, iseq, j["iseq"])
            return

        j["iseq"] = iseq
        j["dir"] = d
        j["visto"] = time.monotonic()
        if fseq is not None and fseq > j["fseq"]:
            j["fseq"] = fseq
            j["fire_pending"] = True
        if sseq is not None and sseq > j["sseq"]:
            j["sseq"] = sseq
            j["speed_pending"] = True
        if gseq is not None and gseq > j["gseq"]:
            j["gseq"] = gseq
            j["ghost_pending"] = True
        # O ack só pode crescer, e nunca passar do que o host realmente já gerou.
        # Isso protege contra um peer mandando ack absurdo.
        j["ack"] = max(j["ack"], min(ack, len(self.historico)))

    def _enviar_ticks(self, so_pendentes=False):
        # Manda a cada peer os ciclos que ele ainda não confirmou (do ack em diante).
        # Como sempre reenvia o que não foi confirmado, perder um pacote não
        # faz o peer ficar sem informação.
        for pid, j in self.jog.items():
            if not j["conectado"]:
                continue
            # Com so_pendentes=True, pula quem já está com tudo em dia
            if so_pendentes and j["ack"] >= len(self.historico):
                    continue
            # No máximo JANELA registros por mensagem
            recs = self.historico[j["ack"]: j["ack"] + JANELA]
            msg = proto.tick(self.match_start["match_id"], recs, pid=self.meu_pid)
            # Se mesmo assim passar do tamanho máximo, vai tirando registros do
            # fim até caber (sempre deixa pelo menos um)
            while len(recs) > 1 and len(encode(msg)) > MAX_DATAGRAMA:
                recs = recs[:-1]
                msg["recs"] = recs
            self._enviar(pid, msg)

    def _fase_ending(self):
        # Depois que o jogo acaba, o host ainda espera os peers confirmarem que
        # receberam o último ciclo. Sem isso, um peer que perdeu o último TICK
        # nunca ficaria sabendo quem ganhou.

        n_final = len(self.historico)
        tick_s = self.tick_ms / 1000
        inicio = time.monotonic()
        # Não espera pra sempre: tem um tempo máximo
        limite = inicio + self.peer_timeout_s
        proximo = inicio + tick_s
        log.info("ENDING: aguardando confirmação do ciclo %d (até %.1f s)", n_final, self.peer_timeout_s)
        while True:
            for dados, addr in self._receber_tudo():
                self._tratar_datagrama(dados, addr)
            # Pendente = peer conectado que ainda não confirmou o ciclo final
            pendentes = [pid for pid, j in self.jog.items()
                         if j["conectado"] and j["ack"] < n_final]
            agora = time.monotonic()
            if not pendentes:
                log.info("ENDING: todos confirmaram o ciclo %d em %.0f ms",
                         n_final, (agora - inicio) * 1000)
                break
            if agora >= limite:
                log.warning("ENDING: sem confirmação de %s após %.1f s (desistindo)",
                            pendentes, agora - inicio)
                break

            self._ler_teclado()
            if self.quer_sair:
                log.warning("ENDING: host saiu antes de todos confirmarem (pendentes: %s)", pendentes)
                break

            # A cada tick, reenvia só pra quem ainda não confirmou
            if agora >= proximo:
                self._enviar_ticks(so_pendentes=True)
                proximo = _proximo_instante(proximo, agora, tick_s)
            else:
                time.sleep(min(proximo - agora, 0.005))
        self.estado = "FINISHED"

    def _verificar_timeouts(self, agora=None):
        # Quem ficou tempo demais sem mandar INPUT é considerado desconectado.
        # Não elimina na hora: marca em a_eliminar, e a eliminação (DISC)
        # acontece dentro do próximo ciclo, igual pra todos.
        # O parâmetro "agora" existe pra poder testar com um horário falso.

        agora = time.monotonic() if agora is None else agora
        for pid, j in self.jog.items():
            if not j["conectado"] or j["visto"] is None:
                continue
            silencio = agora - j["visto"]
            if silencio > self.peer_timeout_s:
                j["conectado"] = False
                if self.jogo["alive"].get(pid, False):
                    self.a_eliminar.add(pid)
                    log.warning("pid %s (%s) sem INPUT há %.1f s: DISC no ciclo %d",
                                pid, self.nomes.get(pid, pid), silencio, len(self.historico) + 1)
                else:
                    log.info("pid %s (%s) sem INPUT há %.1f s (já eliminado)",
                             pid, self.nomes.get(pid, pid), silencio)

    def _desenhar(self, status=None):
        # Redesenha a tela. Se não tem interface (modo sem tela), não faz nada.
        if self.ui is None:
            return
        if status is not None:
            self.view.status = status
        self.ui.draw(self.view)

    def _ler_teclado(self):
        # Lê o teclado do host sem travar o loop.
        # "QUIT" pede pra sair, "FIRE" dispara bala, direção atualiza dir_host.

        if self.ui is None:
            return
        tecla = self.ui.poll_input()
        if tecla == "QUIT":
            self.quer_sair = True
        elif tecla == "FIRE":
            self.fire_host = True
        elif tecla == "USE_SPEED":
            self.speed_host = True
        elif tecla == "USE_GHOST":
            self.ghost_host = True
        elif tecla is not None:
            self.dir_host = tecla
        consume_fire = getattr(self.ui, "consume_fire", None)
        if callable(consume_fire) and consume_fire():
            self.fire_host = True
        consume_speed = getattr(self.ui, "consume_speed", None)
        if callable(consume_speed) and consume_speed():
            self.speed_host = True
        consume_ghost = getattr(self.ui, "consume_ghost", None)
        if callable(consume_ghost) and consume_ghost():
            self.ghost_host = True

    def _executar_ciclo(self):
        # Um ciclo completo do jogo. Devolve o "end" do registro (None se a
        # partida continua, ou o resultado se acabou).

        # Número do ciclo (começa em 1)
        n = len(self.historico) + 1
        self._verificar_timeouts()
        # Junta a última direção de cada peer, mais a do próprio host
        desejadas = {pid: j["dir"] for pid, j in self.jog.items() if j["dir"] is not None}
        if self.dir_host is not None:
            desejadas[self.meu_pid] = self.dir_host
        disparos = set()
        ativar_speed = set()
        ativar_ghost = set()
        for pid, j in self.jog.items():
            if j.get("fire_pending"):
                disparos.add(pid)
                j["fire_pending"] = False
            if j.get("speed_pending"):
                ativar_speed.add(pid)
                j["speed_pending"] = False
            if j.get("ghost_pending"):
                ativar_ghost.add(pid)
                j["ghost_pending"] = False
        if self.fire_host:
            disparos.add(self.meu_pid)
            self.fire_host = False
        if self.speed_host:
            ativar_speed.add(self.meu_pid)
            self.speed_host = False
        if self.ghost_host:
            ativar_ghost.add(self.meu_pid)
            self.ghost_host = False
        # Aqui o jogo realmente anda um passo
        registro = step(
            self.jogo,
            desejadas,
            self.a_eliminar,
            n,
            disparos=disparos,
            ativar_speed=ativar_speed,
            ativar_ghost=ativar_ghost,
        )
        self.jogo = aplicar_registro(self.jogo, registro)
        # Os desconectados já foram tratados neste ciclo, então limpa a lista
        self.a_eliminar = set()
        self.historico.append(registro)
        if self._anuncios_restantes > 0:
            for pid, j in self.jog.items():
                if j["conectado"] and j["iseq"] == 0:
                    self._enviar_new_host(pid)
            self._anuncios_restantes -= 1
        self._enviar_ticks()
        # O host também aplica o registro na própria tela, igual aos peers
        self.view.apply_record(registro)
        if self.view.alive.get(self.meu_pid, True):
            status_atual = ""
        else:
            status_atual = "Voce foi eliminado. Assistindo ate o fim...  (Q: sair)"
        self._desenhar(status_atual)
        for pid, motivo in registro["el"]:
            log.info("ciclo %d: %s eliminado (%s)", n, self.nomes.get(pid, pid), motivo)
        if registro["end"] is not None:
            self.estado = "ENDING"
            log.info("ciclo %d: FIM %s", n, registro["end"])
        return registro["end"]

    def _fase_rodando(self, proximo):
        # Loop principal da partida. A cada volta: atende a rede, lê o teclado
        # e, se já chegou a hora, executa um ciclo.
        # Devolve o resultado do fim da partida, ou None se o host saiu antes.
        tick_s = self.tick_ms / 1000
        while True:
            for dados, addr in self._receber_tudo():
                self._tratar_datagrama(dados, addr)
            if self.rebaixado:
                return None
            self._ler_teclado()
            if self.quer_sair:
                    return None
            # Ainda não é hora do próximo ciclo: dorme um pouco pra não gastar CPU à toa
            agora = time.monotonic()
            if agora < proximo:
                time.sleep(min(proximo - agora, 0.005))
                continue
            fim = self._executar_ciclo()
            if fim is not None:
                return fim
            proximo = _proximo_instante(proximo, agora, tick_s)

    def _montar_jogadores(self):
        # Lê a lista de jogadores da partida e prepara o que o host precisa
        # saber de cada um. O host em si fica de fora de self.jog.
        if self._host_slot_explicito is not None:
            self.meu_pid = self._host_slot_explicito
        else:
            self.meu_pid = self.match_start.get("host_slot", 0)
        for p in self.match_start["players"]:
            pid = p["slot"]
            self.nomes[pid] = p["name"]
            if pid == self.meu_pid:
                continue
            addr = (p["host"], int(p["port"]))
            # Ficha de cada peer:
            #   presente  = já mandou HELLO
            #   conectado = ainda está na partida (vira False ao cair)
            #   iseq      = número do último INPUT aceito
            #   dir       = última direção pedida
            #   ack       = quantos ciclos ele já confirmou ter recebido
            #   visto     = horário da última mensagem dele (pra detectar timeout)
            self.jog[pid] = {
                "addr": addr,
                "presente": False,
                "conectado": True,
                "iseq": 0,
                "dir": None,
                "ack": 0,
                "visto": None,
                "fseq": 0,
                "fire_pending": False,
                "sseq": 0,
                "speed_pending": False,
                "gseq": 0,
                "ghost_pending": False,
            }
            self.addr_para_pid[addr] = pid
        log.info("Jogadores: %s", self.jog)

    def _pid_da_origem(self, addr):
        # Descobre de qual jogador é esse endereço. None se não conhecemos.

        return self.addr_para_pid.get(addr)
    
    def _abrir_socket(self):
        if self.sock is not None:
            # Socket reaproveitado da migração Client -> Host
            if hasattr(self.sock, "setblocking"):
                self.sock.setblocking(False)
            elif hasattr(self.sock, "sock") and hasattr(self.sock.sock, "setblocking"):
                self.sock.sock.setblocking(False)
            return
        # Abre o socket UDP do host na porta registrada para o slot deste host
        eu = next(p for p in self.match_start["players"] if p["slot"] == self.meu_pid)
        bind_host = self.config.get("peer", {}).get("bind_host", "0.0.0.0")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind((bind_host, eu["port"]))
        except OSError as e:
            # Erro mais comum: já tem outro host rodando nessa porta
            log.error("não foi possível abrir %s:%s (%s). Já existe outro host nessa porta?",
                      bind_host, eu["port"], e)
            self.sock.close()
            raise
        # Não bloqueante: recvfrom volta na hora em vez de ficar esperando chegar algo
        self.sock.setblocking(False)
        # Se a config pedir (seja em "sim" nos testes manuais ou em "debug" no
        # config.json / CLI --sim-loss / --sim-delay-ms), embrulha o socket.
        sim = self.config.get("sim") or {}
        debug = self.config.get("debug") or {}
        loss = sim.get("loss", debug.get("sim_loss", 0.0))
        delay_ms = sim.get("delay_ms", debug.get("sim_delay_ms", 0.0))
        jitter_ms = sim.get("jitter_ms", 0.0)
        seed = sim.get("seed")
        if loss or delay_ms or jitter_ms:
            from common.simnet import SimSocket  # só embrulha se houver perda/atraso de verdade
            self.sock = SimSocket(self.sock, loss=loss, delay_ms=delay_ms,
                                  jitter_ms=jitter_ms, seed=seed)
            log.warning("REDE SIMULADA ativa: loss=%s delay_ms=%s jitter_ms=%s",
                        loss, delay_ms, jitter_ms)

    def _receber_tudo(self):
        # Esvazia a fila do socket: lê tudo que chegou até agora e devolve a lista
        # de (dados, endereço). Como o socket não bloqueia, quando não tem mais
        # nada ele levanta BlockingIOError e a gente para.
        # Limita a MAX_PACOTES_POR_VOLTA para evitar CPU 100% sob flood UDP.

        recebidos = []
        # for/else: conta TODA tentativa de leitura (inclusive ConnectionResetError),
        # então o laço sempre termina; o `else` só roda se bateu no limite.
        for _ in range(MAX_PACOTES_POR_VOLTA):
            try:
                dados, addr = self.sock.recvfrom(2048)
            except BlockingIOError:
                break                    # acabou o que tinha
            except ConnectionResetError:
                # No Windows, mandar UDP pra alguém que caiu gera esse erro na
                # leitura seguinte. Não é nada grave, só ignora.
                continue
            recebidos.append((dados, addr))
        else:
            # O que sobrar fica no buffer do SO e é lido na próxima volta.
            agora = time.monotonic()
            if agora - self._ultimo_aviso_limite >= AVISO_LIMITE_INTERVALO_S:
                self._ultimo_aviso_limite = agora
                log.warning("_receber_tudo: limite de %d pacotes por volta atingido (possível flood)",
                            MAX_PACOTES_POR_VOLTA)
        return recebidos

    def _abortado(self):
        # Atalho pra quando a partida termina sem resultado (alguém saiu, falta de jogadores...)
        # Só manda o ABORT se ainda não foi mandado.

        if self.estado != "ABORTED":
            self._abortar("host saiu")
        return {"result": "ABORT", "winner": None}

    def _fase_migracao(self):
        """Anuncia NEW_HOST brevemente aos peers ativos antes de retomar os ciclos."""
        self.estado = "RUNNING"
        self._desenhar("Assumindo como novo host (ciclo %d)..." % len(self.historico))
        log.info("MIGRACAO: assumindo host (slot=%s, epoch=%d, tick=%d, eliminando=%s)",
                 self.meu_pid, self.host_epoch, len(self.historico),
                 sorted(self.desconectados_iniciais))
        for i in range(3):
            self._enviar_new_host()
            for dados, addr in self._receber_tudo():
                self._tratar_datagrama(dados, addr)
            if self.rebaixado:
                return None
            if i < 2:
                time.sleep(0.015)
        agora = time.monotonic()
        for j in self.jog.values():
            if j["conectado"]:
                j["visto"] = agora
        return agora

    def _rodar_partida(self):
        # Roteiro da partida inteira, fase por fase. Qualquer fase pode
        # interromper e cair no _abortado().
        if self.migrado:
            proximo = self._fase_migracao()
            if proximo is None:
                return {"result": "STEPPED_DOWN", "winner": None,
                        "new_host": self.novo_host_externo}
        else:
            if not self._fase_collecting():
                return self._abortado()
            proximo = self._fase_countdown()
            if proximo is None:
                return self._abortado()
        # Quem não apareceu no começo (ou o host anterior que caiu) entra na lista
        # para ser eliminado com DISC logo no próximo ciclo.
        self.a_eliminar = set(self.desconectados_iniciais)
        fim = self._fase_rodando(proximo)
        if fim is None:
            if self.rebaixado:
                return {"result": "STEPPED_DOWN", "winner": None,
                        "new_host": self.novo_host_externo}
            return self._abortado()
        self.resultado = {"result": fim["result"], "winner": fim.get("winner")}
        self._fase_ending()
        return self.resultado

    def _resumo(self):
        # Escreve no log um resumo do que aconteceu, pra facilitar a análise depois
        caidos = sorted(pid for pid, j in self.jog.items() if not j["conectado"])
        log.info("Resumo: estado=%s ciclos=%d desconectados=%s resultado=%s motivo_abort=%s",
                 self.estado, len(self.historico), caidos, self.resultado, self.motivo_abort)
        # Só o socket simulado tem "stats", por isso o getattr com padrão None
        stats = getattr(self.sock, "stats", None)
        if stats:
            log.info("Rede simulada: %s", stats)

    def run(self):
        # Ponto de entrada: abre o socket, roda a partida e devolve o resultado.
        self._abrir_socket()
        try:
            return self._rodar_partida()
        except KeyboardInterrupt:
            # Ctrl+C depois do fim normal: o resultado já existe, então devolve ele
            if self.resultado is not None:
                log.warning("host interrompido (Ctrl+C) depois do fim da partida")
                return self.resultado
            # Ctrl+C no meio do jogo: avisa os peers e encerra como abortada
            if self.estado != "ABORTED":
                self._abortar("host interrompido (Ctrl+C)")
            return {"result": "ABORT", "winner": None}
        finally:
            # Roda sempre, com erro ou sem: registra o resumo e fecha o socket
            self._resumo()
            if self.sock is not None:
                self.sock.close()