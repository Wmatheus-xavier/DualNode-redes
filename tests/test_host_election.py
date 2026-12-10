"""Testes unitarios e de integracao de Eleicao e Migracao de Host (DualNode).

Rodar da raiz do projeto:
    python3 -m unittest tests.test_host_election -v
"""

import copy
import socket
import threading
import time
import unittest

from common import protocol as proto
from common.config import DEFAULTS
from common.game_logic import aplicar_registro, novo_estado, step, welcome_state
from lobby.server import LobbyServer
from peer.client import Client
from peer.election import (
    chave_prioridade,
    escolher_vencedor,
    estado_do_welcome,
    validar_msg_eleicao,
)
from peer.host import Host
from peer.lobby_client import LobbyClient


def porta_livre():
    tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tmp.bind(("127.0.0.1", 0))
    porta = tmp.getsockname()[1]
    tmp.close()
    return porta


class TelaFalsa:
    """Tela minima em memoria para rodar Host/Client sem curses."""

    def __init__(self, teclas=()):
        self.teclas = list(teclas)
        self.status = []

    def poll_input(self):
        return self.teclas.pop(0) if self.teclas else None

    def draw(self, view):
        self.status.append(view.status)

    def wait_key(self):
        pass


def montar_match_start(portas, host_slot=0, match_id="m_el", tick_ms=25):
    nomes = {0: "Alice", 1: "Bob", 2: "Carol", 3: "Dan"}
    players = [
        {"slot": slot, "name": nomes[slot], "host": "127.0.0.1", "port": porta}
        for slot, porta in sorted(portas.items())
    ]
    return {
        "v": 1,
        "t": "MATCH_START",
        "match_id": match_id,
        "host_slot": host_slot,
        "config": {"width": 40, "height": 20, "tick_ms": tick_ms},
        "players": players,
    }


def cfg_rapida(host_timeout_ms=350, election_timeout_ms=250, peer_timeout_ms=600):
    return {
        "peer": {"bind_host": "127.0.0.1"},
        "timeouts": {
            "hello_retry_ms": 40,
            "hello_deadline_ms": 3000,
            "host_timeout_ms": host_timeout_ms,
            "election_timeout_ms": election_timeout_ms,
            "peer_timeout_ms": peer_timeout_ms,
        },
    }


# ---------------------------------------------------------------------------
# 1. Protocolo e validacao de mensagens de eleicao
# ---------------------------------------------------------------------------

class TestProtocoloEleicao(unittest.TestCase):
    def test_roundtrip_mensagens_udp_eleicao(self):
        msgs = [
            proto.election("m1", 1, 1, 10, True),
            proto.election_ok("m1", 2, 1, 12, False),
            proto.new_host("m1", 2, 1, 12),
        ]
        for msg in msgs:
            self.assertEqual(proto.decode(proto.encode(msg)), msg)

    def test_roundtrip_host_migrated_tcp(self):
        msg = proto.host_migrated("m1", 1, 2)
        self.assertEqual(proto.decode_line(proto.encode_line(msg).strip()), msg)

    def test_rejeita_campos_invalidos_e_bool_como_int(self):
        # alive precisa ser bool (nao int)
        ruim_alive = {"v": 1, "t": "ELECTION", "m": "m1", "pid": 1, "epoch": 1, "tick": 5, "alive": 1}
        self.assertIsNone(proto.decode(proto.encode(ruim_alive)))
        # epoch/tick/pid nao aceitam bool
        ruim_epoch = {"v": 1, "t": "NEW_HOST", "m": "m1", "pid": 1, "epoch": True, "tick": 5}
        self.assertIsNone(proto.decode(proto.encode(ruim_epoch)))
        # campo faltando
        faltando = {"v": 1, "t": "ELECTION_OK", "m": "m1", "pid": 1, "epoch": 1, "tick": 5}
        self.assertIsNone(proto.decode(proto.encode(faltando)))

    def test_validar_msg_eleicao_rejeita_spoof_e_valores_negativos(self):
        ok = proto.election("m1", 2, 1, 0, True)
        self.assertTrue(validar_msg_eleicao(ok, "m1", 2))
        self.assertFalse(validar_msg_eleicao(ok, "m1", 1))       # spoof de pid
        self.assertFalse(validar_msg_eleicao(ok, "m2", 2))       # outra partida
        self.assertFalse(validar_msg_eleicao(proto.election("m1", 2, 0, 5, True), "m1", 2))   # epoch 0
        self.assertFalse(validar_msg_eleicao(proto.election("m1", 2, 1, -1, True), "m1", 2))  # tick < 0


# ---------------------------------------------------------------------------
# 2. Selecao deterministica de candidato
# ---------------------------------------------------------------------------

class TestSelecaoDeterministica(unittest.TestCase):
    def test_menor_slot_vence_em_empate_de_tick_e_vida(self):
        cands = {
            1: {"tick": 10, "alive": True},
            2: {"tick": 10, "alive": True},
            3: {"tick": 10, "alive": True},
        }
        self.assertEqual(escolher_vencedor(cands), 1)

    def test_maior_tick_vence_sobre_slot_menor(self):
        cands = {
            1: {"tick": 8, "alive": True},
            2: {"tick": 10, "alive": True},
        }
        self.assertEqual(escolher_vencedor(cands), 2)

    def test_vivo_vence_sobre_espectador_no_mesmo_tick(self):
        cands = {
            1: {"tick": 10, "alive": False},
            2: {"tick": 10, "alive": True},
        }
        self.assertEqual(escolher_vencedor(cands), 2)

    def test_maior_tick_do_espectador_ainda_vence_para_evitar_rollback(self):
        cands = {
            1: {"tick": 12, "alive": False},
            2: {"tick": 10, "alive": True},
        }
        self.assertEqual(escolher_vencedor(cands), 1)

    def test_cascata_quando_slot_1_ausente(self):
        cands = {
            2: {"tick": 5, "alive": True},
            3: {"tick": 5, "alive": True},
        }
        self.assertEqual(escolher_vencedor(cands), 2)

    def test_ordem_total_sem_empates(self):
        self.assertGreater(chave_prioridade(10, True, 1), chave_prioridade(10, True, 2))
        self.assertIsNone(escolher_vencedor({}))

    def test_estado_do_welcome_identico_ao_novo_estado(self):
        orig = novo_estado(40, 20, [0, 1, 2])
        rec = estado_do_welcome(welcome_state(orig, 100))
        # Compara apenas os campos originais (welcome_state não inclui Mapa 2.0 fields para arenas < 200x140)
        for k in orig:
            if k in rec:
                self.assertEqual(rec[k], orig[k], f"Campo {k} difere: {rec[k]} != {orig[k]}")
            else:
                # Campos novos do Mapa 2.0 (obstacles, boost_pads, portals, boost_timers, portal_cooldowns)
                # não estão presentes em arenas 40x20
                pass


# ---------------------------------------------------------------------------
# 3. Host sem hardcode de slot 0 e Host.from_migration
# ---------------------------------------------------------------------------

class TestHostSemSlotZeroEMigracao(unittest.TestCase):
    def test_host_em_slot_nao_zero_funciona_ponta_a_ponta(self):
        """Host configurado no slot 2 abre a porta do slot 2 e joga com slots 0 e 1."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=2, tick_ms=20)
        cfg = cfg_rapida()

        host = Host(cfg, ms)
        self.assertEqual(host.meu_pid, 2)
        self.assertEqual(sorted(host.jog.keys()), [0, 1])

        res_host = {}
        erros = []

        def rodar_host():
            try:
                res_host.update(host.run())
            except Exception as e:
                erros.append(e)

        th = threading.Thread(target=rodar_host, daemon=True)
        th.start()

        res_clis = {}

        def rodar_cli(slot):
            try:
                c = Client(cfg, ms, slot, ui=TelaFalsa())
                c.fim_duracao_s = 0.25
                res_clis[slot] = c.run()
            except Exception as e:
                erros.append(e)

        t0 = threading.Thread(target=rodar_cli, args=(0,), daemon=True)
        t1 = threading.Thread(target=rodar_cli, args=(1,), daemon=True)
        t0.start()
        t1.start()
        t0.join(12)
        t1.join(12)
        th.join(12)

        self.assertEqual(erros, [])
        self.assertIn(res_host.get("result"), ("WIN", "DRAW"))
        self.assertEqual(res_clis[0], res_host)
        self.assertEqual(res_clis[1], res_host)

    def test_host_from_migration_retoma_tick_e_elimina_host_morto(self):
        """Host.from_migration retoma do tick 5, elimina slot 0 (DISC) no tick 6
        e reenvia ticks 4..6 para um peer atrasado (ack=3)."""
        estado = novo_estado(40, 20, [0, 1, 2])
        historico = []
        for n in range(1, 6):
            r = step(estado, {}, set(), n)
            estado = aplicar_registro(estado, r)
            historico.append(r)

        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=20)
        cfg = cfg_rapida()

        # Peer 2 atrasado: so aplicou ate o tick 3
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli2.fim_duracao_s = 0.25
        cli2.abrir()
        cli2._guardar_welcome(proto.welcome(ms["match_id"], welcome_state(novo_estado(40, 20, [0, 1, 2]), 20), 3000))
        cli2.montar_view()
        for r in historico[:3]:
            cli2.aplicar_tick(proto.tick(ms["match_id"], [r]))
        self.assertEqual(cli2.ack, 3)

        # Novo host (slot 1) retoma no tick 5
        host1 = Host.from_migration(
            cfg,
            ms,
            host_slot=1,
            host_epoch=1,
            initial_state=estado,
            initial_historico=historico,
            dead_hosts={0},
            peers_ack={2: 3},
        )
        res_host = {}
        erros = []

        def rodar_host():
            try:
                res_host.update(host1.run())
            except Exception as e:
                erros.append(e)

        th = threading.Thread(target=rodar_host, daemon=True)
        th.start()

        # Peer 2 adota host 1 e roda ate o fim
        cli2._adotar_novo_host(1, 1)
        try:
            r2 = cli2.rodar_partida()
            if r2["ok"]:
                cli2.confirmar_fim(0.25)
        finally:
            cli2.fechar()
        th.join(10)

        self.assertEqual(erros, [])
        self.assertTrue(r2["ok"], r2)
        # Tick 6 deve ter eliminado slot 0 com DISC
        self.assertIn([0, "DISC"], host1.historico[5]["el"])
        self.assertEqual(cli2.ack, len(host1.historico))
        self.assertEqual(cli2.view.cells, host1.view.cells)
        self.assertEqual(cli2.view.heads, host1.view.heads)
        self.assertEqual(cli2.view.alive, host1.view.alive)
        self.assertEqual(r2["fim"]["result"], res_host["result"])
        self.assertEqual(r2["fim"].get("winner"), res_host.get("winner"))

    def test_host_ativo_responde_election_e_cede_para_new_host_superior(self):
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=1, tick_ms=50)
        host = Host(cfg_rapida(), ms, host_slot=1, host_epoch=1)
        host.estado = "RUNNING"
        host.historico = [{"n": 1, "mv": [], "el": [], "end": None}]
        enviados = []
        host._enviar = lambda pid, msg: enviados.append((pid, msg))

        # ELECTION com epoch <= 1 recebe NEW_HOST reafirmando autoridade
        host._tratar_datagrama(
            proto.encode(proto.election(ms["match_id"], 2, 1, 1, True)),
            ("127.0.0.1", portas[2]),
        )
        self.assertEqual(len(enviados), 1)
        self.assertEqual(enviados[0][0], 2)
        self.assertEqual(enviados[0][1]["t"], "NEW_HOST")
        self.assertEqual(enviados[0][1]["epoch"], 1)
        self.assertFalse(host.rebaixado)

        # NEW_HOST de epoca maior com tick >= nosso rebaixa este host (anti split-brain)
        host._tratar_datagrama(
            proto.encode(proto.new_host(ms["match_id"], 2, 2, 2)),
            ("127.0.0.1", portas[2]),
        )
        self.assertTrue(host.rebaixado)
        self.assertEqual(host.novo_host_externo["pid"], 2)


# ---------------------------------------------------------------------------
# 4. Integracao fim-a-fim: queda do host -> eleicao -> continuidade
# ---------------------------------------------------------------------------

class HostCrashSimulado:
    """Roda um servidor de partida real que 'cai' abruptamente (sem ABORT) apos N ticks."""

    def __init__(self, ms, crash_apos_ticks=5, atrasar_slot=None, pular_apos_tick=None):
        self.ms = ms
        self.crash_apos_ticks = crash_apos_ticks
        self.atrasar_slot = atrasar_slot
        self.pular_apos_tick = pular_apos_tick
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        eu = next(p for p in ms["players"] if p["slot"] == ms["host_slot"])
        self.sock.bind(("127.0.0.1", eu["port"]))
        self.sock.settimeout(0.02)
        self.tick_ms = ms["config"]["tick_ms"]
        self.estado = novo_estado(ms["config"]["width"], ms["config"]["height"],
                                  [p["slot"] for p in ms["players"]])
        self.historico = []
        self.peers = {
            p["slot"]: ("127.0.0.1", p["port"])
            for p in ms["players"] if p["slot"] != ms["host_slot"]
        }
        self.presentes = set()
        self.crashou = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def join(self, timeout=5):
        self.thread.join(timeout)

    def _enviar(self, pid, msg):
        self.sock.sendto(proto.encode(msg), self.peers[pid])

    def _run(self):
        mid = self.ms["match_id"]
        w_state = welcome_state(self.estado, self.tick_ms)
        try:
            # 1) Handshake: espera todos os peers mandarem HELLO
            limite = time.monotonic() + 4.0
            while len(self.presentes) < len(self.peers) and time.monotonic() < limite:
                try:
                    dados, origem = self.sock.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "HELLO" and msg["m"] == mid:
                    pid = msg["pid"]
                    if pid in self.peers:
                        self.presentes.add(pid)
                        self._enviar(pid, proto.welcome(mid, w_state, 100))

            # 2) Executa crash_apos_ticks ciclos reais e para abruptamente (sem ABORT!)
            for n in range(1, self.crash_apos_ticks + 1):
                time.sleep(self.tick_ms / 1000.0)
                # Drena INPUTs chegados
                while True:
                    try:
                        self.sock.recvfrom(2048)
                    except socket.timeout:
                        break
                rec = step(self.estado, {}, set(), n)
                self.estado = aplicar_registro(self.estado, rec)
                self.historico.append(rec)
                for pid in self.peers:
                    if (self.atrasar_slot == pid and self.pular_apos_tick is not None
                            and n > self.pular_apos_tick):
                        # Simula perda dos ultimos ticks antes da queda para este peer
                        continue
                    self._enviar(pid, proto.tick(mid, self.historico[max(0, n - 8):n]))
                if rec["end"] is not None:
                    break
        finally:
            # Simula queda abrupta: fecha socket sem mandar ABORT
            self.sock.close()
            self.crashou.set()


class TestEleicaoIntegracao(unittest.TestCase):
    def test_queda_no_meio_da_partida_elege_slot_1_e_termina_normalmente(self):
        """Host 0 cai no tick 6 -> slots 1 e 2 elegem slot 1 -> partida continua
        do tick 6 sem rollback e termina com estado identico em ambos."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=300, election_timeout_ms=250, peer_timeout_ms=800)

        host0 = HostCrashSimulado(ms, crash_apos_ticks=6)
        host0.start()

        callbacks = []
        cli1 = Client(cfg, ms, 1, ui=TelaFalsa(),
                      on_become_host=lambda pid, ep: callbacks.append((pid, ep)))
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli1.fim_duracao_s = 0.25
        cli2.fim_duracao_s = 0.25

        res = {}
        erros = []

        def rodar(slot, cli):
            try:
                res[slot] = cli.run()
            except Exception as e:
                erros.append((slot, e))

        t1 = threading.Thread(target=rodar, args=(1, cli1), daemon=True)
        t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
        t1.start()
        t2.start()
        host0.join(5)
        t1.join(12)
        t2.join(12)

        self.assertEqual(erros, [])
        self.assertTrue(host0.crashou.is_set())
        self.assertTrue(cli1.virou_host)
        self.assertFalse(cli2.virou_host)
        self.assertEqual(callbacks, [(1, 1)])
        self.assertEqual(cli2.host_pid, 1)
        self.assertEqual(cli2.host_epoch, 1)

        # Partida completou normalmente (nao deu HOST_LOST nem ABORT)
        self.assertIn(res[1]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[1], res[2])

        # Continuidade: tick 7 eliminou o host 0 caido com DISC e o estado final e identico
        self.assertGreater(len(cli1.historico), 6)
        self.assertIn([0, "DISC"], cli1.historico[6]["el"])
        self.assertEqual(cli1.ack, cli2.ack)
        self.assertEqual(cli1.view.cells, cli2.view.cells)
        self.assertEqual(cli1.view.heads, cli2.view.heads)
        self.assertEqual(cli1.view.alive, cli2.view.alive)

    def test_queda_antes_do_primeiro_tick_elege_e_completa(self):
        """Host 0 manda WELCOME e cai antes do tick 1 -> peers elegem slot 1 e jogam."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=300, election_timeout_ms=250, peer_timeout_ms=800)

        host0 = HostCrashSimulado(ms, crash_apos_ticks=0)
        host0.start()

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli1.fim_duracao_s = 0.25
        cli2.fim_duracao_s = 0.25

        res = {}
        erros = []

        def rodar(slot, cli):
            try:
                res[slot] = cli.run()
            except Exception as e:
                erros.append((slot, e))

        t1 = threading.Thread(target=rodar, args=(1, cli1), daemon=True)
        t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
        t1.start()
        t2.start()
        host0.join(5)
        t1.join(12)
        t2.join(12)

        self.assertEqual(erros, [])
        self.assertTrue(cli1.virou_host)
        self.assertFalse(cli2.virou_host)
        self.assertIn(res[1]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[1], res[2])
        self.assertIn([0, "DISC"], cli1.historico[0]["el"])
        self.assertEqual(cli1.view.cells, cli2.view.cells)

    def test_peer_mais_atualizado_vence_peer_atrasado_de_slot_menor(self):
        """Slot 1 parou no tick 3 (perdeu ticks 4..6); slot 2 tem tick 6.
        Na eleicao, slot 2 DEVE vencer (maior tick) e sincronizar slot 1."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=300, election_timeout_ms=250, peer_timeout_ms=800)

        host0 = HostCrashSimulado(ms, crash_apos_ticks=6, atrasar_slot=1, pular_apos_tick=3)
        host0.start()

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli1.fim_duracao_s = 0.25
        cli2.fim_duracao_s = 0.25

        res = {}
        erros = []

        def rodar(slot, cli):
            try:
                res[slot] = cli.run()
            except Exception as e:
                erros.append((slot, e))

        t1 = threading.Thread(target=rodar, args=(1, cli1), daemon=True)
        t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
        t1.start()
        t2.start()
        host0.join(5)
        t1.join(12)
        t2.join(12)

        self.assertEqual(erros, [])
        # Slot 2 tinha tick 6 > slot 1 (tick 3), logo slot 2 virou host!
        self.assertTrue(cli2.virou_host)
        self.assertFalse(cli1.virou_host)
        self.assertEqual(cli1.host_pid, 2)
        self.assertIn(res[2]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[1], res[2])
        # Slot 1 recebeu os ticks 4..6 perdidos + o resto da partida e ficou igual ao slot 2
        self.assertEqual(cli1.ack, cli2.ack)
        self.assertEqual(cli1.view.cells, cli2.view.cells)
        self.assertEqual(cli1.view.heads, cli2.view.heads)

    def test_failover_em_cascata_quando_candidato_eleito_tambem_cai(self):
        """4 jogadores (0,1,2,3). Host 0 cai. Na rodada 1, slot 1 responde
        ELECTION_OK mas morre sem anunciar NEW_HOST. Slots 2 e 3 excluem slot 1,
        sobem para epoch=2, elegem slot 2 e terminam a partida."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre(), 3: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=250, election_timeout_ms=220, peer_timeout_ms=800)

        # Estado apos 4 ticks ja aplicados nos clientes 2 e 3
        estado_ini = novo_estado(40, 20, [0, 1, 2, 3])
        w_msg = proto.welcome(ms["match_id"], welcome_state(estado_ini, 25), 100)
        estado = copy.deepcopy(estado_ini)
        hist = []
        for n in range(1, 5):
            r = step(estado, {}, set(), n)
            estado = aplicar_registro(estado, r)
            hist.append(r)

        # Slot 1 falso: responde ELECTION_OK na epoch 1 e depois fica mudo (morre)
        sock1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock1.bind(("127.0.0.1", portas[1]))
        sock1.settimeout(0.02)
        parar1 = threading.Event()

        def slot1_morre_apos_ok():
            ok_enviados = set()
            while not parar1.is_set():
                try:
                    dados, origem = sock1.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "ELECTION" and msg["epoch"] == 1:
                    if origem not in ok_enviados:
                        ok_enviados.add(origem)
                        sock1.sendto(
                            proto.encode(proto.election_ok(ms["match_id"], 1, 1, 4, True)),
                            origem,
                        )
            sock1.close()

        t_fake1 = threading.Thread(target=slot1_morre_apos_ok, daemon=True)
        t_fake1.start()

        # Prepara cli2 e cli3 diretamente no tick 4 (como se o host 0 acabasse de cair)
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli3 = Client(cfg, ms, 3, ui=TelaFalsa())
        cli2.fim_duracao_s = 0.25
        cli3.fim_duracao_s = 0.25
        for c in (cli2, cli3):
            c.abrir()
            c._guardar_welcome(w_msg)
            c.montar_view()
            for r in hist:
                c.aplicar_tick(proto.tick(ms["match_id"], [r]))

        res = {}
        erros = []

        def rodar_a_partir_de_rodar_partida(slot, c):
            try:
                r = c.rodar_partida()
                if r.get("motivo") == "ASSUMIR_HOST":
                    res[slot] = c._assumir_como_host(r["eleicao"])
                else:
                    if r["ok"]:
                        c.confirmar_fim(0.25)
                    res[slot] = c._resultado(r)
            except Exception as e:
                erros.append((slot, e))
            finally:
                c.fechar()

        t2 = threading.Thread(target=rodar_a_partir_de_rodar_partida, args=(2, cli2), daemon=True)
        t3 = threading.Thread(target=rodar_a_partir_de_rodar_partida, args=(3, cli3), daemon=True)
        t2.start()
        t3.start()
        t2.join(12)
        t3.join(12)
        parar1.set()
        t_fake1.join(2)

        self.assertEqual(erros, [])
        self.assertTrue(cli2.virou_host)
        self.assertFalse(cli3.virou_host)
        self.assertEqual(cli2.host_epoch, 2)     # epoch 1 falhou no slot 1 -> cascata para epoch 2!
        self.assertEqual(cli3.host_pid, 2)
        self.assertEqual(cli3.host_epoch, 2)
        self.assertIn(res[2]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[2], res[3])
        self.assertEqual(cli2.view.cells, cli3.view.cells)

    def test_override_de_new_host_atrasado_split_brain(self):
        """Se um peer atrasado (slot 1, tick 3) anunciar NEW_HOST(epoch=1, tick=3)
        para um peer mais atualizado (slot 2, tick 6), slot 2 recusa o rollback,
        sobe para epoch=2 e assume a lideranca."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=300, election_timeout_ms=220)

        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli2.abrir()
        cli2._guardar_welcome(proto.welcome(ms["match_id"], welcome_state(novo_estado(40, 20, [0, 1, 2]), 25), 100))
        cli2.montar_view()
        cli2.ack = 6

        sock1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock1.bind(("127.0.0.1", portas[1]))
        sock1.settimeout(0.02)
        parar = threading.Event()
        eleicoes_recebidas = []

        def peer1_atrasado():
            # Anuncia NEW_HOST atrasado (tick 3 < 6) na epoch 1
            sock1.sendto(
                proto.encode(proto.new_host(ms["match_id"], 1, 1, 3)),
                ("127.0.0.1", portas[2]),
            )
            while not parar.is_set():
                try:
                    dados, origem = sock1.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "ELECTION" and msg["epoch"] >= 2:
                    eleicoes_recebidas.append(msg)
                    sock1.sendto(
                        proto.encode(proto.election_ok(ms["match_id"], 1, msg["epoch"], 3, True)),
                        origem,
                    )
            sock1.close()

        t1 = threading.Thread(target=peer1_atrasado, daemon=True)
        t1.start()
        try:
            res = cli2.eleger_host()
        finally:
            parar.set()
            t1.join(2)
            cli2.fechar()

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["acao"], "ASSUMIR_HOST")
        self.assertEqual(res["host_pid"], 2)
        self.assertGreaterEqual(res["epoch"], 2)
        self.assertTrue(eleicoes_recebidas)

    def test_sem_quorum_quando_so_um_peer_alcancavel_devolve_host_lost(self):
        """Se nenhum outro peer responder a eleicao, retorna HOST_LOST em vez de split-brain."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=200, election_timeout_ms=150)

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli1.abrir()
        cli1._guardar_welcome(proto.welcome(ms["match_id"], welcome_state(novo_estado(40, 20, [0, 1, 2]), 25), 100))
        cli1.montar_view()
        try:
            res = cli1.eleger_host()
        finally:
            cli1.fechar()

        self.assertEqual(res, {"ok": False, "motivo": "HOST_LOST"})

    def test_dupla_queda_sequencial_host_0_depois_host_1(self):
        """4 jogadores (0,1,2,3): host 0 cai -> slot 1 assume (epoch=1) e cai 4 ticks depois
        -> slots 2 e 3 elegem slot 2 (epoch=2) e terminam a partida."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre(), 3: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=250, election_timeout_ms=220, peer_timeout_ms=800)

        # Estado no tick 3, como se o host 0 tivesse acabado de cair
        estado_ini = novo_estado(40, 20, [0, 1, 2, 3])
        w_msg = proto.welcome(ms["match_id"], welcome_state(estado_ini, 25), 100)
        estado = copy.deepcopy(estado_ini)
        hist = []
        for n in range(1, 4):
            r = step(estado, {}, set(), n)
            estado = aplicar_registro(estado, r)
            hist.append(r)

        # Slot 1 assume como host na epoch 1, roda 3 ticks e 'cai' abruptamente
        sock1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock1.bind(("127.0.0.1", portas[1]))
        sock1.settimeout(0.02)

        def slot1_assume_e_cai():
            try:
                # Espera eleicao de slot 2 ou 3 e vence na epoch 1 (menor slot)
                limite = time.monotonic() + 3.0
                vistos = set()
                while len(vistos) < 2 and time.monotonic() < limite:
                    try:
                        dados, origem = sock1.recvfrom(2048)
                    except socket.timeout:
                        continue
                    msg = proto.decode(dados)
                    if msg and msg["t"] == "ELECTION" and msg["epoch"] == 1:
                        vistos.add(msg["pid"])
                        sock1.sendto(
                            proto.encode(proto.election_ok(ms["match_id"], 1, 1, 3, True)),
                            origem,
                        )
                # Anuncia NEW_HOST(epoch=1, tick=3) e roda 3 ticks (4, 5, 6)
                for p in (2, 3):
                    sock1.sendto(
                        proto.encode(proto.new_host(ms["match_id"], 1, 1, 3)),
                        ("127.0.0.1", portas[p]),
                    )
                est_local = copy.deepcopy(estado)
                hist_local = list(hist)
                for n in range(4, 7):
                    time.sleep(0.025)
                    desc = {0} if n == 4 else set()
                    rec = step(est_local, {}, desc, n)
                    est_local = aplicar_registro(est_local, rec)
                    hist_local.append(rec)
                    for p in (2, 3):
                        sock1.sendto(
                            proto.encode(proto.tick(ms["match_id"], hist_local[-8:])),
                            ("127.0.0.1", portas[p]),
                        )
            finally:
                # Cai abruptamente sem ABORT
                sock1.close()

        t1 = threading.Thread(target=slot1_assume_e_cai, daemon=True)
        t1.start()

        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli3 = Client(cfg, ms, 3, ui=TelaFalsa())
        cli2.fim_duracao_s = 0.25
        cli3.fim_duracao_s = 0.25
        for c in (cli2, cli3):
            c.abrir()
            c._guardar_welcome(w_msg)
            c.montar_view()
            for r in hist:
                c.aplicar_tick(proto.tick(ms["match_id"], [r]))

        res = {}
        erros = []

        def rodar(slot, c):
            try:
                r = c.rodar_partida()
                if r.get("motivo") == "ASSUMIR_HOST":
                    res[slot] = c._assumir_como_host(r["eleicao"])
                else:
                    if r["ok"]:
                        c.confirmar_fim(0.25)
                    res[slot] = c._resultado(r)
            except Exception as e:
                erros.append((slot, e))
            finally:
                c.fechar()

        t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
        t3 = threading.Thread(target=rodar, args=(3, cli3), daemon=True)
        t2.start()
        t3.start()
        t1.join(5)
        t2.join(12)
        t3.join(12)

        self.assertEqual(erros, [])
        self.assertTrue(cli2.virou_host)
        self.assertFalse(cli3.virou_host)
        self.assertEqual(cli2.host_epoch, 2)
        self.assertEqual(cli3.host_pid, 2)
        self.assertEqual(cli3.host_epoch, 2)
        self.assertIn([0, "DISC"], cli2.historico[3]["el"])   # tick 4 eliminou host 0
        self.assertIn([1, "DISC"], cli2.historico[6]["el"])   # tick 7 eliminou host 1
        self.assertIn(res[2]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[2], res[3])
        self.assertEqual(cli2.view.cells, cli3.view.cells)

    def test_vivo_e_espectador_elegem_vivo_e_encerram_com_vitoria(self):
        """Slot 1 ja eliminado (espectador), slot 2 vivo. Host 0 cai.
        Eleicao prefere slot 2 (vivo), que elimina slot 0 com DISC e vence na hora;
        espectador slot 1 confirma e recebe o mesmo WIN(winner=2)."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=250, election_timeout_ms=220, peer_timeout_ms=800)

        estado_ini = novo_estado(40, 20, [0, 1, 2])
        w_msg = proto.welcome(ms["match_id"], welcome_state(estado_ini, 25), 100)
        # Tick 1: slot 1 morre (DISC sintetico), 0 e 2 continuam vivos
        r1 = step(estado_ini, {}, {1}, 1)

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli1.fim_duracao_s = 0.25
        cli2.fim_duracao_s = 0.25
        for c in (cli1, cli2):
            c.abrir()
            c._guardar_welcome(w_msg)
            c.montar_view()
            c.aplicar_tick(proto.tick(ms["match_id"], [r1]))

        self.assertFalse(cli1.jogo["alive"][1])
        self.assertTrue(cli2.jogo["alive"][2])

        res = {}
        erros = []

        def rodar(slot, c):
            try:
                r = c.rodar_partida()
                if r.get("motivo") == "ASSUMIR_HOST":
                    res[slot] = c._assumir_como_host(r["eleicao"])
                else:
                    if r["ok"]:
                        c.confirmar_fim(0.25)
                    res[slot] = c._resultado(r)
            except Exception as e:
                erros.append((slot, e))
            finally:
                c.fechar()

        t1 = threading.Thread(target=rodar, args=(1, cli1), daemon=True)
        t2 = threading.Thread(target=rodar, args=(2, cli2), daemon=True)
        t1.start()
        t2.start()
        t1.join(10)
        t2.join(10)

        self.assertEqual(erros, [])
        self.assertTrue(cli2.virou_host)
        self.assertFalse(cli1.virou_host)
        self.assertEqual(res[2], {"result": "WIN", "winner": 2})
        self.assertEqual(res[1], {"result": "WIN", "winner": 2})

    def test_host_antigo_voltando_durante_eleicao_cancela_migracao(self):
        """Se o host original mandar um TICK valido durante a descoberta,
        o peer cancela a eleicao e continua com o host atual."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=250, election_timeout_ms=300)

        sock0 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock0.bind(("127.0.0.1", portas[0]))

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli1.abrir()
        cli1._guardar_welcome(proto.welcome(ms["match_id"], welcome_state(novo_estado(40, 20, [0, 1, 2]), 25), 25))
        cli1.montar_view()

        def host0_volta():
            time.sleep(0.05)
            sock0.sendto(proto.encode(proto.tick(ms["match_id"], [])), ("127.0.0.1", portas[1]))

        t = threading.Thread(target=host0_volta, daemon=True)
        t.start()
        try:
            res = cli1.eleger_host()
        finally:
            t.join(2)
            cli1.fechar()
            sock0.close()

        self.assertTrue(res["ok"])
        self.assertEqual(res["acao"], "CONTINUAR_HOST")


# ---------------------------------------------------------------------------
# 5. Lobby aceita HOST_MIGRATED e MATCH_END do novo host
# ---------------------------------------------------------------------------

class TestLobbyMigracao(unittest.TestCase):
    def setUp(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["timeouts"]["lobby_ping_ms"] = 200
        cfg["timeouts"]["lobby_dead_ms"] = 2000
        self.srv = LobbyServer(cfg, bind_host="127.0.0.1", port=0)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.clis = []

    def tearDown(self):
        for c in self.clis:
            c.close()
        self.srv.parar()
        self.th.join(2)

    def _conectar(self, nome, udp_port):
        c = LobbyClient("127.0.0.1", self.srv.porta, nome, udp_port, dead_ms=2000)
        c.connect()
        self.clis.append(c)
        return c

    def test_lobby_registra_host_migrated_e_aceita_match_end_do_novo_host(self):
        a = self._conectar("Alice", porta_livre())
        b = self._conectar("Bob", porta_livre())
        c = self._conectar("Carol", porta_livre())

        mid = a.create_match("arena", 3)
        b.join_match(mid)
        c.join_match(mid)
        a.start_match()

        for cli in (a, b, c):
            eventos = []
            limite = time.monotonic() + 2.0
            while not any(e["t"] == "MATCH_START" for e in eventos) and time.monotonic() < limite:
                eventos.extend(cli.poll_events(0.1))
            self.assertTrue(any(e["t"] == "MATCH_START" for e in eventos))

        # Host original (Alice) cai do lobby
        a.close()
        self.clis.remove(a)

        # Bob (slot 1) assume como novo host e avisa o lobby
        b.host_migrated(mid, 1, 1)
        time.sleep(0.1)
        self.assertEqual(self.srv.hosts_ativos.get(mid), {"host_slot": 1, "epoch": 1})

        # Bob envia MATCH_END ao fim da partida e volta ao menu normalmente
        b.match_end(2)
        time.sleep(0.1)
        self.assertNotIn(mid, self.srv.hosts_ativos)
        self.assertEqual(b.list_matches(), [])
        # Carol tambem consegue voltar ao menu e criar nova sala
        nova = c.create_match("revanche", 3)
        self.assertTrue(nova)


class TestMigracaoComAntiCheat(unittest.TestCase):
    def test_migracao_com_anticheat_camada1_e_camada2_ativos(self):
        """Com anti-cheat ativo (integridade no WELCOME + auditoria deterministica em
        cada TICK), host 0 cai no meio da partida -> slot 1 assume -> slot 2 audita
        os ticks do novo host sem falsos positivos e ambos chegam ao mesmo resultado."""
        portas = {0: porta_livre(), 1: porta_livre(), 2: porta_livre()}
        ms = montar_match_start(portas, host_slot=0, tick_ms=25)
        cfg = cfg_rapida(host_timeout_ms=250, election_timeout_ms=220, peer_timeout_ms=800)
        cfg["anticheat"] = {
            "enabled": True,
            "verify_code": True,
            "verify_runtime": True,
            "strict_lobby": False,
            "manifest_path": None,
        }

        host0 = Host(cfg, ms)
        host0._abrir_socket()
        original_exec = host0._executar_ciclo

        def exec_e_cai():
            fim = original_exec()
            if len(host0.historico) >= 3:
                raise RuntimeError("host0 caiu simulado")
            return fim

        host0._executar_ciclo = exec_e_cai

        def rodar_host0():
            import peer.host as host_mod
            try:
                old_cd = host_mod.COUNTDOWN_MS
                host_mod.COUNTDOWN_MS = 50
                try:
                    if host0._fase_collecting():
                        prox = host0._fase_countdown()
                        if prox is not None:
                            host0.a_eliminar = set(host0.desconectados_iniciais)
                            host0._fase_rodando(prox)
                finally:
                    host_mod.COUNTDOWN_MS = old_cd
            except RuntimeError:
                pass
            finally:
                if host0.sock is not None:
                    host0.sock.close()

        cli1 = Client(cfg, ms, 1, ui=TelaFalsa())
        cli2 = Client(cfg, ms, 2, ui=TelaFalsa())
        cli1.fim_duracao_s = 0.25
        cli2.fim_duracao_s = 0.25

        res = {}
        erros = []

        def rodar_cli(slot, c):
            try:
                res[slot] = c.run()
            except Exception as e:
                erros.append((slot, e))

        th = threading.Thread(target=rodar_host0, daemon=True)
        t1 = threading.Thread(target=rodar_cli, args=(1, cli1), daemon=True)
        t2 = threading.Thread(target=rodar_cli, args=(2, cli2), daemon=True)
        th.start()
        t1.start()
        t2.start()
        th.join(5)
        t1.join(12)
        t2.join(12)

        self.assertEqual(erros, [])
        self.assertIsNone(cli1.cheat_reason)
        self.assertIsNone(cli2.cheat_reason)
        self.assertIsNotNone(cli2.auditor)
        self.assertTrue(cli1.virou_host)
        self.assertFalse(cli2.virou_host)
        self.assertEqual(cli2.host_pid, 1)
        self.assertIn(res[1]["result"], ("WIN", "DRAW"))
        self.assertEqual(res[1], res[2])
        self.assertEqual(cli1.view.cells, cli2.view.cells)


if __name__ == "__main__":
    unittest.main()
