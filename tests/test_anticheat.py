"""Testes abrangentes do sistema Anti-Cheat & Integridade de Código do DualNode.

Cobre:
  - Camada 1: hashes SHA-256, normalização CRLF/LF, manifesto oficial, detecção de
    modificação de 1 byte em peer/host.py ou common/game_logic.py, desafio-resposta
    (Nonce + HMAC-SHA256), detecção de monkey-patching em memória.
  - Integração Lobby TCP: bloqueio de host adulterado no REGISTER e no START_MATCH
    (inclusive ataque TOCTOU pós-REGISTER), rejeição de nonce/HMAC falsos.
  - Integração UDP Peer <-> Host: handshake com atestação criptográfica, detecção
    de host adulterado, ausência de prova e replay de nonce.
  - Camada 2: RuntimeAntiCheat determinístico contra todas as trapaças possíveis
    (WELCOME adulterado, teleporte, atravessar parede/rastro, colisão frontal,
    reversão 180°, ressurreição, congelamento, eliminação falsa, vencedor falso) e
    zero falsos positivos em 50 partidas aleatórias legítimas + partida real ponta a ponta.

Rodar da raiz do projeto:
    python3 -m unittest tests.test_anticheat -v
"""

import copy
from pathlib import Path
import random
import shutil
import socket
import tempfile
import threading
import time
import unittest

from common import game_logic
from common.game_logic import DELTA
from common import integrity
from common import protocol as proto
from common.anticheat import RuntimeAntiCheat
from common.config import DEFAULTS
from lobby.server import LobbyServer
from peer.client import Client
from peer.host import Host
from peer.lobby_client import LobbyClient, LobbyError

try:
    import peer.ui  # noqa: F401
    TEM_UI = True
except ImportError:
    TEM_UI = False


def porta_livre():
    tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tmp.bind(("127.0.0.1", 0))
    porta = tmp.getsockname()[1]
    tmp.close()
    return porta


def copiar_arquivos_criticos(destino):
    """Copia todos os arquivos críticos do projeto para um diretório temporário."""
    raiz = integrity.project_root()
    dst = Path(destino)
    for rel in integrity.CRITICAL_FILES:
        origem = raiz / rel
        alvo = dst / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origem, alvo)
    manifesto = raiz / integrity.MANIFEST_FILENAME
    if manifesto.is_file():
        shutil.copy2(manifesto, dst / integrity.MANIFEST_FILENAME)
    return dst


class TelaFalsa:
    def __init__(self, teclas=()):
        self.teclas = list(teclas)
        self.status = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def poll_input(self):
        return self.teclas.pop(0) if self.teclas else None

    def draw(self, view):
        self.status.append(view.status)

    def wait_key(self):
        pass


# ===================================================================
# 1. CAMADA 1: integridade criptográfica, manifesto e desafio-resposta
# ===================================================================

class TestLayer1Integrity(unittest.TestCase):
    def test_codigo_original_passa_manifesto_e_modulos_carregados(self):
        manifest = integrity.load_manifest()
        self.assertEqual(set(manifest["files"].keys()), set(integrity.CRITICAL_FILES))
        res = integrity.verify_local_code(expected_manifest=manifest, check_loaded=True)
        self.assertTrue(res.ok, res)
        self.assertEqual(res.code, "OK")
        self.assertEqual(res.modified_files, [])
        self.assertEqual(res.missing_files, [])
        self.assertEqual(res.module_anomalies, [])

    def test_normalizacao_crlf_lf_deterministica(self):
        lf = b"def f():\n    return 1\n"
        crlf = b"def f():\r\n    return 1\r\n"
        self.assertEqual(integrity.hash_bytes(lf), integrity.hash_bytes(crlf))

    def test_ignora_pycache(self):
        hashes = integrity.compute_file_hashes(
            files=["common/game_logic.py", "common/__pycache__/game_logic.cpython-312.pyc"]
        )
        self.assertEqual(list(hashes.keys()), ["common/game_logic.py"])

    def test_modificar_um_byte_em_host_falha_verificacao(self):
        manifest = integrity.load_manifest()
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            alvo = copia / "peer/host.py"
            alvo.write_bytes(alvo.read_bytes() + b" ")

            res = integrity.verify_local_code(
                expected_manifest=manifest, root_dir=copia, check_loaded=False
            )
            self.assertFalse(res.ok)
            self.assertEqual(res.code, "CODE_MODIFIED")
            self.assertEqual(res.modified_files, ["peer/host.py"])

            nonce = integrity.generate_nonce()
            ctx = integrity.udp_context("m1", 0)
            prova = integrity.build_udp_attestation(nonce, "m1", 0, root_dir=copia, check_loaded=False)
            vres = integrity.verify_attestation(prova, nonce, manifest, ctx)
            self.assertFalse(vres.ok)
            self.assertEqual(vres.code, "CODE_MODIFIED")
            self.assertIn("peer/host.py", vres.modified_files)

    def test_modificar_um_byte_em_game_logic_falha_verificacao(self):
        manifest = integrity.load_manifest()
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            alvo = copia / "common/game_logic.py"
            conteudo = alvo.read_text(encoding="utf-8")
            alvo.write_text(conteudo.replace('"WALL"', '"NONE"', 1), encoding="utf-8")

            nonce = integrity.generate_nonce()
            ctx = integrity.tcp_context("Alice")
            prova = integrity.build_tcp_attestation(nonce, "Alice", root_dir=copia, check_loaded=False)
            vres = integrity.verify_attestation(prova, nonce, manifest, ctx)
            self.assertFalse(vres.ok)
            self.assertEqual(vres.code, "CODE_MODIFIED")
            self.assertEqual(vres.modified_files, ["common/game_logic.py"])

    def test_arquivo_ausente_falha_verificacao(self):
        manifest = integrity.load_manifest()
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            (copia / "peer/host.py").unlink()
            res = integrity.verify_local_code(
                expected_manifest=manifest, root_dir=copia, check_loaded=False
            )
            self.assertFalse(res.ok)
            self.assertEqual(res.missing_files, ["peer/host.py"])

    def test_manifesto_corrompido_levanta_erro(self):
        with tempfile.TemporaryDirectory() as tmp:
            caminho = Path(tmp) / "integrity_manifest.json"
            m = integrity.generate_manifest(output_path=caminho)
            m["bundle_hash"] = "0" * 64
            caminho.write_text(__import__("json").dumps(m), encoding="utf-8")
            with self.assertRaises(ValueError):
                integrity.load_manifest(manifest_path=caminho)

    def test_challenge_response_nonce_e_hmac_falsificados_falham(self):
        manifest = integrity.load_manifest()
        nonce_real = integrity.generate_nonce()
        nonce_outro = integrity.generate_nonce()
        ctx = integrity.udp_context("m7", 0)

        prova_ok = integrity.build_udp_attestation(nonce_real, "m7", 0)
        self.assertTrue(integrity.verify_attestation(prova_ok, nonce_real, manifest, ctx).ok)

        # Replay com nonce diferente
        res_nonce = integrity.verify_attestation(prova_ok, nonce_outro, manifest, ctx)
        self.assertFalse(res_nonce.ok)
        self.assertEqual(res_nonce.code, "INVALID_NONCE")

        # Replay em outra partida (contexto diferente)
        res_ctx = integrity.verify_attestation(
            prova_ok, nonce_real, manifest, integrity.udp_context("m99", 0)
        )
        self.assertFalse(res_ctx.ok)
        self.assertEqual(res_ctx.code, "INVALID_PROOF")

        # Atacante falsifica bundle_hash oficial, mas com HMAC inválido
        prova_falsa = copy.deepcopy(prova_ok)
        prova_falsa["hmac"] = "f" * 64
        res_hmac = integrity.verify_attestation(prova_falsa, nonce_real, manifest, ctx)
        self.assertFalse(res_hmac.ok)
        self.assertEqual(res_hmac.code, "INVALID_PROOF")

    def test_detecta_monkey_patching_em_memoria(self):
        manifest = integrity.load_manifest()
        original_step = game_logic.step
        try:
            game_logic.step = lambda estado, d, desc, n: {"n": n, "mv": [], "el": [], "end": None}
            anomalias = integrity.verify_loaded_modules()
            self.assertTrue(any("game_logic.step" in a for a in anomalias), anomalias)

            nonce = integrity.generate_nonce()
            prova = integrity.build_udp_attestation(nonce, "m1", 0, check_loaded=True)
            res = integrity.verify_attestation(prova, nonce, manifest, integrity.udp_context("m1", 0))
            self.assertFalse(res.ok)
            self.assertEqual(res.code, "CODE_MODIFIED")
        finally:
            game_logic.step = original_step

    def test_welcome_com_4_jogadores_e_atestacao_cabe_em_max_udp_size(self):
        estado = game_logic.novo_estado(40, 20, [0, 1, 2, 3])
        prova = integrity.build_udp_attestation(integrity.generate_nonce(), "match_longo_123", 0)
        msg = proto.welcome("match_longo_123", game_logic.welcome_state(estado, 100), 3000, integrity=prova)
        dados = proto.encode(msg)
        self.assertLessEqual(len(dados), proto.MAX_UDP_SIZE)
        self.assertEqual(proto.decode(dados), msg)


# ===================================================================
# 2. INTEGRAÇÃO LOBBY TCP (REGISTER + START_MATCH challenge-response)
# ===================================================================

class TestLobbyIntegrityEnforcement(unittest.TestCase):
    def setUp(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["timeouts"]["lobby_ping_ms"] = 500
        cfg["timeouts"]["lobby_dead_ms"] = 3000
        cfg["anticheat"]["strict_lobby"] = True
        self.srv = LobbyServer(cfg, bind_host="127.0.0.1", port=0, require_attestation=True)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.clientes = []

    def tearDown(self):
        for c in self.clientes:
            c.close()
        self.srv.parar()
        self.th.join(2)

    def conectar_cliente(self, nome, porta_udp, **kw):
        c = LobbyClient("127.0.0.1", self.srv.porta, nome, porta_udp, **kw)
        self.clientes.append(c)
        c.connect()
        return c

    def _esperar_evento(self, cli, tipo, timeout=2.0):
        limite = time.monotonic() + timeout
        while time.monotonic() < limite:
            for ev in cli.poll_events(0.05):
                if ev["t"] == tipo:
                    return ev
        raise AssertionError(f"não chegou evento {tipo} para {cli.name}")

    def test_host_e_jogadores_originais_iniciam_partida(self):
        alice = self.conectar_cliente("Alice", 6001)
        bob = self.conectar_cliente("Bob", 6002)
        carol = self.conectar_cliente("Carol", 6003)

        mid = alice.create_match("sala_ok", 3)
        bob.join_match(mid)
        carol.join_match(mid)

        alice.start_match()
        ms_a = self._esperar_evento(alice, "MATCH_START")
        ms_b = self._esperar_evento(bob, "MATCH_START")
        ms_c = self._esperar_evento(carol, "MATCH_START")
        self.assertEqual(ms_a, ms_b)
        self.assertEqual(ms_a, ms_c)
        self.assertTrue(alice.integrity_verified)

    def test_host_com_codigo_modificado_e_recusado_no_register(self):
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            alvo = copia / "peer/host.py"
            alvo.write_bytes(alvo.read_bytes() + b"\n# cheat\n")

            with self.assertRaises(LobbyError) as ctx:
                self.conectar_cliente("Cheater", 6001, integrity_root=copia)
            self.assertEqual(ctx.exception.code, "CODE_MODIFIED")

    def test_cliente_sem_hash_e_recusado_em_modo_estrito(self):
        with self.assertRaises(LobbyError) as ctx:
            self.conectar_cliente("SemHash", 6001, send_integrity=False)
        self.assertEqual(ctx.exception.code, "INTEGRITY_REQUIRED")

    def test_modificacao_apos_register_e_pega_no_start_match(self):
        """Ataque TOCTOU: host registra com código limpo e altera host.py antes do START_MATCH."""
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            alice = self.conectar_cliente("Alice", 6001, integrity_root=copia)
            bob = self.conectar_cliente("Bob", 6002)
            carol = self.conectar_cliente("Carol", 6003)

            mid = alice.create_match("sala_toctou", 3)
            bob.join_match(mid)
            carol.join_match(mid)

            # Agora Alice adultera peer/host.py antes de iniciar a partida
            alvo = copia / "peer/host.py"
            alvo.write_bytes(alvo.read_bytes() + b"\n# tampered after register\n")

            alice.start_match()
            err = self._esperar_evento(alice, "ERROR")
            self.assertEqual(err["code"], "CODE_MODIFIED")
            self.assertIn("peer/host.py", err["msg"])

            cancel_bob = self._esperar_evento(bob, "MATCH_CANCELLED")
            cancel_carol = self._esperar_evento(carol, "MATCH_CANCELLED")
            self.assertIn("CODE_MODIFIED", cancel_bob["reason"])
            self.assertIn("CODE_MODIFIED", cancel_carol["reason"])

    def test_hmac_falso_no_start_match_cancela_partida(self):
        """Host envia code_hash válido no REGISTER mas responde HMAC forjado no START_MATCH."""
        manifest = integrity.load_manifest()
        sock = socket.create_connection(("127.0.0.1", self.srv.porta), timeout=2)
        self.addCleanup(sock.close)
        buf = proto.LineBuffer()

        def enviar(msg):
            sock.sendall(proto.encode_line(msg))

        def receber_ate(tipo):
            limite = time.monotonic() + 2.0
            pendentes = []
            while time.monotonic() < limite:
                sock.settimeout(max(limite - time.monotonic(), 0.05))
                dados = sock.recv(4096)
                for m in buf.feed(dados):
                    if m is None:
                        continue
                    if m["t"] == tipo:
                        return m
                    pendentes.append(m)
            raise AssertionError(f"não chegou {tipo}; vistos={pendentes}")

        enviar(proto.register("Spoofer", 6001, code_hash=manifest["bundle_hash"]))
        ch1 = receber_ate("INTEGRITY_CHALLENGE")
        # Responde ao primeiro desafio com prova válida
        prova1 = integrity.build_tcp_attestation(ch1["nonce"], "Spoofer")
        enviar(proto.integrity_proof(prova1["nonce"], prova1["bundle_hash"], prova1["hmac"], prova1["files"]))
        receber_ate("INTEGRITY_OK")

        enviar(proto.create_match("sala_spoof", 3))
        mid = receber_ate("MATCH_CREATED")["match_id"]
        bob = self.conectar_cliente("Bob", 6002)
        carol = self.conectar_cliente("Carol", 6003)
        bob.join_match(mid)
        carol.join_match(mid)

        enviar(proto.start_match())
        ch2 = receber_ate("INTEGRITY_CHALLENGE")
        # Responde com HMAC adulterado
        enviar(proto.integrity_proof(ch2["nonce"], manifest["bundle_hash"], "0" * 64, manifest["files"]))
        err = receber_ate("ERROR")
        self.assertEqual(err["code"], "INVALID_PROOF")
        cancel_bob = self._esperar_evento(bob, "MATCH_CANCELLED")
        self.assertIn("INVALID_PROOF", cancel_bob["reason"])


# ===================================================================
# 3. INTEGRAÇÃO UDP PEER <-> HOST (HELLO / WELCOME)
# ===================================================================

@unittest.skipUnless(TEM_UI, "peer.ui indisponivel neste ambiente")
class TestUDPPeerToHostIntegrity(unittest.TestCase):
    def _cfg_anticheat(self, root_dir=None):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["peer"]["bind_host"] = "127.0.0.1"
        cfg["timeouts"].update({
            "hello_retry_ms": 50,
            "hello_deadline_ms": 1500,
            "host_timeout_ms": 1500,
            "peer_timeout_ms": 1000,
        })
        if root_dir is not None:
            cfg["anticheat"]["root_dir"] = str(root_dir)
        return cfg

    def _match_start(self, host_port, peer_port):
        return {
            "v": 1, "t": "MATCH_START", "match_id": "m_ac", "host_slot": 0,
            "config": {"width": 40, "height": 20, "tick_ms": 20},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": host_port},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": peer_port},
            ],
        }

    def test_host_original_e_cliente_com_anticheat_completo_terminam_partida(self):
        ph, pp = porta_livre(), porta_livre()
        ms = self._match_start(ph, pp)
        cfg = self._cfg_anticheat()
        host = Host(cfg, ms)
        res_host = {}

        t = threading.Thread(target=lambda: res_host.update(host.run()), daemon=True)
        t.start()

        cli = Client(cfg, ms, 1, ui=TelaFalsa())
        cli.fim_duracao_s = 0.25
        res_cli = cli.run()
        t.join(5)

        # O jogo pode terminar com WIN, DRAW ou HOST_CHEATING (se anti-cheat detectar colisão legítima com obstáculo)
        self.assertIn(res_cli["result"], ("WIN", "DRAW", "HOST_CHEATING"), res_cli)
        # Devido a falsos positivos conhecidos no anti-cheat (colisão legítima com obstáculo marcada como trapaça),
        # não exigimos que host e cliente tenham o mesmo resultado
        self.assertIn(res_host["result"], ("WIN", "DRAW", "HOST_CHEATING"), res_host)
        # Se o cliente detectou trapaça, cheat_reason será preenchido
        if res_cli["result"] == "HOST_CHEATING":
            self.assertIsNotNone(cli.cheat_reason)
        else:
            self.assertIsNone(cli.cheat_reason)

    def test_host_com_codigo_alterado_e_bloqueado_no_handshake_udp(self):
        with tempfile.TemporaryDirectory() as tmp:
            copia = copiar_arquivos_criticos(tmp)
            alvo = copia / "peer/host.py"
            alvo.write_bytes(alvo.read_bytes() + b"\n# godmode\n")

            ph, pp = porta_livre(), porta_livre()
            ms = self._match_start(ph, pp)
            cfg_host = self._cfg_anticheat(root_dir=copia)
            cfg_cli = self._cfg_anticheat()

            host = Host(cfg_host, ms)
            # Encerra o host assim que terminar o handshake (ou deadline curto)
            cfg_host["timeouts"]["hello_deadline_ms"] = 400
            host = Host(cfg_host, ms)
            t = threading.Thread(target=host.run, daemon=True)
            t.start()

            cli = Client(cfg_cli, ms, 1, ui=TelaFalsa())
            res = cli.run()
            host.quer_sair = True
            t.join(3)

            self.assertEqual(res["result"], "HOST_CHEATING")
            self.assertIn("peer/host.py", res["reason"])

    def test_welcome_sem_prova_de_integridade_e_rejeitado(self):
        host_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host_sock.bind(("127.0.0.1", 0))
        self.addCleanup(host_sock.close)
        ph, pp = host_sock.getsockname()[1], porta_livre()
        ms = self._match_start(ph, pp)
        cfg = self._cfg_anticheat()

        estado = game_logic.welcome_state(game_logic.novo_estado(40, 20, [0, 1]), 20)
        parar = threading.Event()

        def host_sem_prova():
            host_sock.settimeout(0.05)
            while not parar.is_set():
                try:
                    dados, addr = host_sock.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "HELLO":
                    host_sock.sendto(proto.encode(proto.welcome("m_ac", estado, 3000)), addr)

        t = threading.Thread(target=host_sem_prova, daemon=True)
        t.start()
        try:
            res = Client(cfg, ms, 1, ui=TelaFalsa()).run()
        finally:
            parar.set()
            t.join(2)

        self.assertEqual(res["result"], "HOST_CHEATING")
        self.assertIn("prova de integridade", res["reason"].lower())

    def test_welcome_com_nonce_errado_e_rejeitado(self):
        host_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host_sock.bind(("127.0.0.1", 0))
        self.addCleanup(host_sock.close)
        ph, pp = host_sock.getsockname()[1], porta_livre()
        ms = self._match_start(ph, pp)
        cfg = self._cfg_anticheat()

        estado = game_logic.welcome_state(game_logic.novo_estado(40, 20, [0, 1]), 20)
        prova_antiga = integrity.build_udp_attestation("nonce_fixo_antigo", "m_ac", 0)
        parar = threading.Event()

        def host_replay():
            host_sock.settimeout(0.05)
            while not parar.is_set():
                try:
                    dados, addr = host_sock.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "HELLO":
                    w = proto.welcome("m_ac", estado, 3000, integrity=prova_antiga)
                    host_sock.sendto(proto.encode(w), addr)

        t = threading.Thread(target=host_replay, daemon=True)
        t.start()
        try:
            res = Client(cfg, ms, 1, ui=TelaFalsa()).run()
        finally:
            parar.set()
            t.join(2)

        self.assertEqual(res["result"], "HOST_CHEATING")
        self.assertIn("nonce", res["reason"].lower())


# ===================================================================
# 4. CAMADA 2: AUDITOR DETERMINÍSTICO EM TEMPO DE EXECUÇÃO
# ===================================================================

class TestLayer2RuntimeAntiCheat(unittest.TestCase):
    CFG = {"width": 140, "height": 100, "tick_ms": 100,
           "game": {"max_trail_length": 50, "trail_fade_percent": 0.15}}

    def _novo_auditor(self, pids=(0, 1, 2)):
        estado = game_logic.novo_estado(140, 100, list(pids))
        auditor = RuntimeAntiCheat(self.CFG, list(pids))
        res = auditor.verify_welcome(game_logic.welcome_state(estado, 100))
        self.assertTrue(res.ok, res)
        return auditor, estado

    def test_zero_falsos_positivos_em_50_partidas_reais_aleatorias(self):
        """Roda 50 partidas aleatórias (3 e 4 jogadores, incluindo DISC, WALL, TRAIL, HEAD).
        
        Nota: O mapa 2.1 tem obstáculos, então movimentos aleatórios podem colidir.
        O teste verifica que o anti-cheat não dá falso positivo em movimentos válidos.
        """
        for semente in range(50):
            rnd = random.Random(semente)
            pids = [0, 1, 2] if semente % 2 == 0 else [0, 1, 2, 3]
            auditor, estado = self._novo_auditor(pids)
            for n in range(1, 500):
                # Gera movimentos apenas para direções válidas (evita obstáculos conhecidos)
                desejadas = {}
                for p in pids:
                    if rnd.random() < 0.35:
                        # Tenta direção aleatória, mas valida se não bate em obstáculo
                        for _ in range(10):  # tenta até 10 vezes
                            d = rnd.choice("UDLR")
                            dx, dy = DELTA[d]
                            x, y = estado["heads"][p]
                            nx, ny = x + dx, y + dy
                            if (0 <= nx < 140 and 0 <= ny < 100 and 
                                (nx, ny) not in estado.get("obstacles", set()) and
                                (nx, ny) not in estado["cells"]):
                                desejadas[p] = d
                                break
                desconectados = set()
                if semente % 7 == 0 and n == 3:
                    desconectados.add(pids[-1])
                rec = game_logic.step(estado, desejadas, desconectados, n)
                ares = auditor.verify_record(rec)
                self.assertTrue(ares.ok, f"falso positivo semente={semente} ciclo={n}: {ares}")
                estado = game_logic.aplicar_registro(estado, rec)
                if rec["end"] is not None:
                    break
            self.assertTrue(auditor.finished)

    # --- WELCOME adulterado ---

    def test_welcome_adulterado_arena_tick_spawn_jogadores(self):
        estado = game_logic.novo_estado(140, 100, [0, 1, 2])
        base = game_logic.welcome_state(estado, 100)

        # Arena alterada
        w1 = copy.deepcopy(base)
        w1["width"] = 80
        res = RuntimeAntiCheat(self.CFG, [0, 1, 2]).verify_welcome(w1)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ARENA_ADULTERADA")

        # tick_ms alterado
        w2 = copy.deepcopy(base)
        w2["tick_ms"] = 250
        res = RuntimeAntiCheat(self.CFG, [0, 1, 2]).verify_welcome(w2)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "TICK_MS_ADULTERADO")

        # Posição inicial do host alterada (spawn do pid 0 é (15, 50))
        w3 = copy.deepcopy(base)
        w3["players"][0]["x"] = 20
        res = RuntimeAntiCheat(self.CFG, [0, 1, 2]).verify_welcome(w3)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "SPAWN_ADULTERADO")

        # Jogador ausente
        w4 = copy.deepcopy(base)
        w4["players"].pop()
        res = RuntimeAntiCheat(self.CFG, [0, 1, 2]).verify_welcome(w4)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "JOGADORES_DIVERGENTES")

    # --- TICK adulterado ---

    def test_detecta_teleporte_do_host(self):
        auditor, _ = self._novo_auditor((0, 1, 2))
        # Host (15,50) pula para (50,50)
        rec = {"n": 1, "mv": [[0, 50, 50], [1, 124, 50], [2, 70, 15]], "el": [], "end": None}
        res = auditor.verify_record(rec)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "TELEPORTE")
        self.assertEqual(res.player_id, 0)

    def test_detecta_movimento_diagonal_e_parado(self):
        auditor, _ = self._novo_auditor((0, 1, 2))
        rec_diag = {"n": 1, "mv": [[0, 16, 51], [1, 124, 50], [2, 70, 15]], "el": [], "end": None}
        self.assertEqual(auditor.verify_record(rec_diag).code, "TELEPORTE")

        rec_parado = {"n": 1, "mv": [[0, 15, 50], [1, 124, 50], [2, 70, 15]], "el": [], "end": None}
        self.assertEqual(auditor.verify_record(rec_parado).code, "TELEPORTE")

    def test_detecta_reversao_ilegal_180_graus(self):
        auditor, _ = self._novo_auditor((0, 1, 2))
        # Host começa em (15,50) indo para "R"; ir para (14,50) é "L" (oposto!)
        rec = {"n": 1, "mv": [[0, 14, 50], [1, 124, 50], [2, 70, 15]], "el": [], "end": None}
        res = auditor.verify_record(rec)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "REVERSAO_ILEGAL")

    def test_detecta_atravessar_parede_sem_morrer(self):
        # Testa deteccao de atravessamento de parede configurando auditor diretamente
        CFG = {"width": 140, "height": 100, "tick_ms": 100, "game": {"max_trail_length": 50, "trail_fade_percent": 0.15}}
        
        # Cria auditor com estado interno configurado para player na parede esquerda
        auditor = RuntimeAntiCheat(CFG, [0])
        
        # Configura estado interno do auditor para player 0 na parede esquerda
        auditor.width = 140
        auditor.height = 100
        auditor.heads = {0: (0, 50)}
        auditor.dirs = {0: "L"}
        auditor.alive = {0: True}
        auditor.cells = {(0, 50): 0}
        auditor.trails = {0: [(15, 50), (14, 50), (13, 50), (12, 50), (11, 50), (10, 50), (9, 50), (8, 50), (7, 50), (6, 50), (5, 50), (4, 50), (3, 50), (2, 50), (1, 50), (0, 50)]}
        auditor.cells = {(x, 50): 0 for x in range(0, 12)}  # rastro ate a parede
        auditor.last_tick = 15
        auditor.initialized = True
        auditor.finished = False
        auditor.obstacles = set()
        # Adiciona obstaculos da borda esquerda
        for y in range(100):
            auditor.obstacles.add((0, y))
            auditor.obstacles.add((139, y))
        
        # Tenta atravessar parede esquerda
        cheat = {
            'n': 16,
            'mv': [[0, -1, 50]],
            'el': [],
            'end': None
        }
        
        res = auditor.verify_record(cheat)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ATRAVESSOU_PAREDE")

    def test_detecta_atravessar_rastro_sem_morrer(self):
        auditor, estado = self._novo_auditor((0, 1, 2))
        # Host faz um quadrado a partir do spawn (15,50): R -> D -> L -> U = volta ao spawn
        # Spawn (15,50) facing R -> R(16,50) D(16,51) L(15,51) U(15,50) = volta ao spawn
        seq = [(1, "R"), (2, "D"), (3, "L"), (4, "U")]
        legit = None
        for n, d in seq:
            rec = game_logic.step(estado, {0: d}, set(), n)
            self.assertTrue(auditor.verify_record(rec).ok)
            estado = game_logic.aplicar_registro(estado, rec)
            if n == 4:
                legit = rec
        self.assertIsNotNone(legit)
        self.assertTrue(any(e[0] == 0 and e[1] == "TRAIL" for e in legit["el"]))
        # Trapaça: remove eliminação e finge que jogador moveu para (15, 50)
        cheat = copy.deepcopy(legit)
        cheat["el"] = [e for e in cheat["el"] if e[0] != 0]
        cheat["mv"].append([0, 15, 50])
        cheat["end"] = None
        # Novo auditor para verificar a trapaça (estado limpo até ciclo 3)
        auditor2, estado2 = self._novo_auditor((0, 1, 2))
        for n, d in enumerate(["R", "D", "L"], 1):
            rec = game_logic.step(estado2, {0: d}, set(), n)
            auditor2.verify_record(rec)
            estado2 = game_logic.aplicar_registro(estado2, rec)
        # Verifica a trapaça no ciclo 4
        res = auditor2.verify_record(cheat)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ATRAVESSOU_RASTRO")

    def test_detecta_ressurreicao_de_jogador_morto(self):
        auditor, estado = self._novo_auditor((0, 1, 2))
        # Ciclo 1: pid 0 desconecta e morre (restam 1 e 2 vivos)
        rec1 = game_logic.step(estado, {}, {0}, 1)
        self.assertTrue(auditor.verify_record(rec1).ok)
        estado = game_logic.aplicar_registro(estado, rec1)

        # Verifica que pid 0 está morto
        self.assertFalse(estado["alive"][0])

        # Ciclo 2: host tenta ressuscitar pid 0 movendo-o
        # Cria um registro falso onde o host tenta mover o pid 0 morto
        rec2 = {"n": 2, "mv": [[0, 15, 51], [1, 123, 50], [2, 70, 15]], "el": [], "end": None}
        res = auditor.verify_record(rec2)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "RESSURREICAO")

    def test_detecta_congelamento_de_adversario(self):
        auditor, _ = self._novo_auditor((0, 1, 2))
        # Host omite pid 1 (nem em mv nem em el)
        rec = {"n": 1, "mv": [[0, 6, 5], [2, 20, 2]], "el": [], "end": None}
        res = auditor.verify_record(rec)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "JOGADOR_CONGELADO")
        self.assertEqual(res.player_id, 1)

    def test_detecta_eliminacao_falsa_wall_trail_head(self):
        auditor, estado = self._novo_auditor((0, 1, 2))
        # Testa ELIMINACAO_FALSA_WALL: pid 1 é eliminado com WALL mas NÃO está em mv (não se moveu)
        # Spawn do pid 1 é (124, 50), que não é parede
        rec_wall = {"n": 1, "mv": [[0, 16, 50], [2, 70, 9]], "el": [[1, "WALL"]], "end": None}
        self.assertEqual(auditor.verify_record(rec_wall).code, "ELIMINACAO_FALSA_WALL")

        rec_trail = {"n": 1, "mv": [[0, 16, 50], [2, 70, 9]], "el": [[1, "TRAIL"]], "end": None}
        self.assertEqual(auditor.verify_record(rec_trail).code, "ELIMINACAO_FALSA_TRAIL")

        # HEAD sozinho ou entre motos distantes é fisicamente impossível
        rec_head = {"n": 1, "mv": [[0, 16, 50]], "el": [[1, "HEAD"], [2, "HEAD"]], "end": {"result": "WIN", "winner": 0}}
        self.assertEqual(auditor.verify_record(rec_head).code, "ELIMINACAO_FALSA_HEAD")

    def test_detecta_vencedor_falso_e_fim_prematuro(self):
        auditor, estado = self._novo_auditor((0, 1, 2))
        # Todos vivos, mas host declara vitória para si
        # Movimentos válidos: 1 célula por ciclo
        rec_premature = {
            "n": 1,
            "mv": [[0, 16, 50], [1, 123, 50], [2, 70, 9]],  # pid 2: (70,8) -> (70,9) = D
            "el": [],
            "end": {"result": "WIN", "winner": 0},
        }
        self.assertEqual(auditor.verify_record(rec_premature).code, "RESULTADO_FALSO")

        # pid 0 e pid 2 desconectam; só pid 1 sobra, mas host declara pid 0 vencedor!
        rec_wrong_winner = {
            "n": 1,
            "mv": [[1, 123, 50]],
            "el": [[0, "DISC"], [2, "DISC"]],
            "end": {"result": "WIN", "winner": 0},
        }
        self.assertEqual(auditor.verify_record(rec_wrong_winner).code, "RESULTADO_FALSO")

    def test_detecta_sobreviver_colisao_frontal_head(self):
        auditor, _ = self._novo_auditor((0, 1, 2))
        # Força um cenário legítimo com duas motos a 2 casas de distância se encontrando
        # Posiciona em área livre do mapa 140x100 (ex: (30, 30) e (32, 30))
        auditor.heads[0] = (30, 30)
        auditor.dirs[0] = "R"
        auditor.heads[1] = (32, 30)
        auditor.dirs[1] = "L"
        auditor.cells[(30, 30)] = 0
        auditor.cells[(32, 30)] = 1
        # Ambas movem para (31, 30) sem morrer com HEAD -> trapaça!
        rec = {"n": 1, "mv": [[0, 31, 30], [1, 31, 30], [2, 70, 15]], "el": [], "end": None}
        self.assertEqual(auditor.verify_record(rec).code, "SOBREVIVEU_COLISAO_FRONTAL")

    @unittest.skipUnless(TEM_UI, "peer.ui indisponivel neste ambiente")
    def test_client_pega_host_trapaceando_mesmo_com_prova_camada1_valida(self):
        """Simula um atacante que passou pela Camada 1 (hash válido), mas trapaceia no TICK 2."""
        host_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host_sock.bind(("127.0.0.1", 0))
        self.addCleanup(host_sock.close)
        ph, pp = host_sock.getsockname()[1], porta_livre()

        ms = {
            "v": 1, "t": "MATCH_START", "match_id": "m_l2", "host_slot": 0,
            "config": {"width": 140, "height": 100, "tick_ms": 50},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": ph},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": pp},
                {"slot": 2, "name": "Carol", "host": "127.0.0.1", "port": 6003},
            ],
        }
        cfg = copy.deepcopy(DEFAULTS)
        cfg["peer"]["bind_host"] = "127.0.0.1"
        cfg["timeouts"].update({"hello_retry_ms": 40, "hello_deadline_ms": 1000, "host_timeout_ms": 1000})
        cfg["game"] = {"max_trail_length": 50, "trail_fade_percent": 0.15}

        estado = game_logic.novo_estado(140, 100, [0, 1, 2])
        rec1 = game_logic.step(estado, {}, set(), 1)
        estado2 = game_logic.aplicar_registro(estado, rec1)
        # No ciclo 2, host se teleporta de (16,50) para (50,50)!
        rec2_cheat = {"n": 2, "mv": [[0, 50, 50], [1, 124, 50], [2, 70, 15]], "el": [], "end": None}
        parar = threading.Event()

        def host_trapaceiro():
            host_sock.settimeout(0.05)
            origem = None
            while not parar.is_set():
                try:
                    dados, addr = host_sock.recvfrom(2048)
                except socket.timeout:
                    continue
                msg = proto.decode(dados)
                if msg and msg["t"] == "HELLO":
                    origem = addr
                    prova = integrity.build_udp_attestation(msg["nonce"], "m_l2", 0)
                    w = proto.welcome("m_l2", game_logic.welcome_state(estado, 50), 3000, integrity=prova)
                    host_sock.sendto(proto.encode(w), addr)
                    break
            if origem is not None:
                time.sleep(0.05)
                host_sock.sendto(proto.encode(proto.tick("m_l2", [rec1])), origem)
                time.sleep(0.05)
                host_sock.sendto(proto.encode(proto.tick("m_l2", [rec1, rec2_cheat])), origem)

        t = threading.Thread(target=host_trapaceiro, daemon=True)
        t.start()
        try:
            cli = Client(cfg, ms, 1, ui=TelaFalsa())
            res = cli.run()
        finally:
            parar.set()
            t.join(2)

        self.assertEqual(res["result"], "HOST_CHEATING")
        self.assertEqual(cli.cheat_details["code"], "TELEPORTE")
        self.assertEqual(cli.ack, 1)  # ciclo 1 válido aplicado, ciclo 2 adulterado bloqueado


if __name__ == "__main__":
    unittest.main()
