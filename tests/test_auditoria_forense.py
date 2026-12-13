"""Regressao dos achados verificados da auditoria forense e da revisao do commit p0.

Reais (corrigidos): N03-01 (limite por volta), E09-01/02 (flood visivel, por IP, com
janela e memoria limitada).  Falsos positivos do relatorio: fixados como regressao.
Revisao do p0: fail-closed do handshake, check_loaded sempre ativo, /24 opt-in.
"""
import copy
import socket
import time
import unittest

from common import integrity
from common.config import DEFAULTS
from common.game_logic import novo_estado, step
from common.protocol import FloodTracker
from lobby.server import MAX_CLIENTES, LobbyServer
from peer import host as host_mod
from peer.host import Host


def _porta_livre():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _novo_host(**anticheat):
    p0, p1 = _porta_livre(), _porta_livre()
    ms = {"v": 1, "t": "MATCH_START", "match_id": "maud", "host_slot": 0,
          "config": {"width": 40, "height": 20, "tick_ms": 100},
          "players": [{"slot": 0, "name": "A", "host": "127.0.0.1", "port": p0},
                      {"slot": 1, "name": "B", "host": "127.0.0.1", "port": p1}]}
    cfg = copy.deepcopy(DEFAULTS)
    cfg["peer"]["bind_host"] = "127.0.0.1"
    cfg["anticheat"].update(anticheat)
    return Host(cfg, ms), p0


class _Relogio:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TestFloodTracker(unittest.TestCase):
    def test_alerta_uma_vez_por_janela(self):
        rel = _Relogio()
        ft = FloodTracker(threshold=50, window_s=10, clock=rel)
        alertas = sum(ft.registrar("1.1.1.1")[1] for _ in range(10_000))
        self.assertEqual(alertas, 1)

    def test_contagem_zera_na_janela_seguinte(self):
        rel = _Relogio()
        ft = FloodTracker(threshold=50, window_s=10, clock=rel)
        for _ in range(49):
            self.assertFalse(ft.registrar("a")[1])
        rel.t = 11.0                      # janela nova: erros esparsos nao viram flood
        for _ in range(49):
            self.assertFalse(ft.registrar("a")[1])
        self.assertTrue(ft.registrar("a")[1])      # 50o da janela atual

    def test_memoria_limitada_com_ips_forjados(self):
        ft = FloodTracker(max_ips=1000)
        for i in range(50_000):
            ft.registrar("10.%d.%d.%d" % (i >> 16 & 255, i >> 8 & 255, i & 255))
        self.assertLessEqual(len(ft), 1000)


class TestHostAntiFlood(unittest.TestCase):
    def setUp(self):
        self.host, self.porta = _novo_host()
        self.host._abrir_socket()
        self.atacante = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def tearDown(self):
        self.atacante.close()
        self.host.sock.close()

    def test_n03_01_receber_tudo_limita_pacotes_por_volta(self):
        total = host_mod.MAX_PACOTES_POR_VOLTA * 3
        for _ in range(total):
            self.atacante.sendto(b"lixo", ("127.0.0.1", self.porta))
        time.sleep(0.2)
        primeira = self.host._receber_tudo()
        self.assertLessEqual(len(primeira), host_mod.MAX_PACOTES_POR_VOLTA)
        lidos = len(primeira) + sum(len(self.host._receber_tudo()) for _ in range(10))
        self.assertEqual(lidos, total)             # nada se perde

    def test_e09_01_flood_de_um_ip_gera_um_unico_alerta(self):
        with self.assertLogs("host", level="WARNING") as cap:
            for _ in range(5000):
                self.host._tratar_datagrama(b"\xff nao e json", ("203.0.113.7", 9))
        floods = [r for r in cap.records if "FLOOD" in r.getMessage()]
        self.assertEqual(len(floods), 1)
        self.assertLessEqual(len(cap.records), 3)   # 1o motivo + 1 FLOOD (sem spam)

    def test_e09_01_ips_forjados_nao_enchem_a_memoria(self):
        for i in range(20_000):
            self.host._descartar(("198.51.%d.%d" % (i >> 8 & 255, i & 255), 1), "origem desconhecida")
        self.assertLessEqual(len(self.host._flood), self.host._flood.max_ips)
        self.assertEqual(self.host.descartados["origem desconhecida"], 20_000)

    def test_aviso_de_limite_atingido_tem_rate_limit(self):
        for _ in range(host_mod.MAX_PACOTES_POR_VOLTA * 2):
            self.atacante.sendto(b"x", ("127.0.0.1", self.porta))
        time.sleep(0.2)
        with self.assertLogs("host", level="WARNING") as cap:
            for _ in range(2):
                self.host._receber_tudo()
        self.assertEqual(sum("limite de" in r.getMessage() for r in cap.records), 1)


class TestRevisaoDoCommitP0(unittest.TestCase):
    def test_check_loaded_continua_ativo_mesmo_com_verify_runtime_false(self):
        host, _ = _novo_host(verify_runtime=False)
        self.assertTrue(host._check_loaded_modules)

    def test_client_recusa_host_sem_prova_mesmo_com_verify_runtime_false(self):
        """Reproduz tests.test_anticheat (WELCOME sem prova) trocando so verify_runtime."""
        import tests.test_anticheat as T
        nome = "test_welcome_sem_prova_de_integridade_e_rejeitado"
        cls = next(c for c in vars(T).values()
                   if isinstance(c, type) and hasattr(c, nome))
        orig = cls._cfg_anticheat

        def cfg(self, *a, **k):
            c = orig(self, *a, **k)
            c["anticheat"]["verify_runtime"] = False
            return c

        cls._cfg_anticheat = cfg
        try:
            r = unittest.TextTestRunner(stream=open("/dev/null", "w"), verbosity=0) \
                .run(unittest.TestSuite([cls(nome)]))
        finally:
            cls._cfg_anticheat = orig
        self.assertTrue(r.wasSuccessful(), "host sem prova foi ACEITO (fail-open)")

    def test_subrede_24_e_opt_in(self):
        import inspect
        sig = inspect.signature(LobbyServer.__init__)
        self.assertFalse(sig.parameters["exigir_mesma_subrede"].default)


class TestFalsosPositivosDoRelatorio(unittest.TestCase):
    def test_b01_02_boost_com_intermediaria_bloqueada_elimina(self):
        est = novo_estado(40, 20, [0, 1])
        x, y = est["heads"][0]
        est["boost_timers"][0] = 5
        est["obstacles"] = {(x + 1, y)}
        self.assertEqual(dict(step(est, {}, set(), 1)["el"]).get(0), "WALL")

    def test_b01_02_boost_com_intermediaria_em_rastro_elimina(self):
        est = novo_estado(40, 20, [0, 1])
        x, y = est["heads"][0]
        est["boost_timers"][0] = 5
        est["cells"][(x + 1, y)] = 1
        self.assertEqual(dict(step(est, {}, set(), 1)["el"]).get(0), "TRAIL")

    def test_b01_01_host_nao_entra_em_jog(self):
        host, _ = _novo_host()
        self.assertNotIn(host.meu_pid, host.jog)

    def test_z20_01_manifesto_ausente_falha_fechado(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                integrity.get_expected_manifest(root_dir=tmp)

    def test_z20_01_manifesto_confere_com_o_codigo(self):
        """Falha se alguem editar arquivo critico sem `python3 -m common.integrity --generate`."""
        res = integrity.verify_local_code(check_loaded=False)
        self.assertTrue(res.ok, res.reason)

    def test_r05_01_lobby_tem_limite_de_clientes(self):
        self.assertTrue(0 < MAX_CLIENTES <= 1000)


if __name__ == "__main__":
    unittest.main()