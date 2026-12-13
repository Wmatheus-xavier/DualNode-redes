"""Testes para CLI de integridade e falha fechada na validação de manifesto."""

import copy
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from common import game_logic
from common import integrity
from common.config import DEFAULTS
import main as dualnode_main
from peer.client import Client
from peer.host import Host
from peer.lobby_client import LobbyClient


def _copiar_criticos(dst_dir):
    raiz = integrity.project_root()
    dst = Path(dst_dir)
    for rel in integrity.CRITICAL_FILES:
        alvo = dst / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(raiz / rel, alvo)
    return dst


class TestIntegrityHardeningAndCLI(unittest.TestCase):
    def test_get_expected_manifest_falha_fechado_quando_ausente(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                integrity.get_expected_manifest(root_dir=tmp)

    def test_cli_generate_e_verify_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = _copiar_criticos(tmp)
            manifest_path = dst / integrity.MANIFEST_FILENAME

            out = io.StringIO()
            with redirect_stdout(out):
                rc_gen = integrity._main(["--generate", "--root", str(dst), "--manifest", str(manifest_path)])
            self.assertEqual(rc_gen, 0)
            self.assertTrue(manifest_path.is_file())

            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                rc_ok = integrity._main(["--verify", "--root", str(dst), "--manifest", str(manifest_path)])
            self.assertEqual(rc_ok, 0)
            self.assertIn("OK:", out_ok.getvalue())

            # Arquivo modificado -> código 1
            alvo = dst / "common/game_logic.py"
            alvo.write_text(alvo.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")
            err_fail = io.StringIO()
            with redirect_stderr(err_fail):
                rc_fail = integrity._main(["--verify", "--root", str(dst), "--manifest", str(manifest_path)])
            self.assertEqual(rc_fail, 1)
            self.assertIn("CODE_MODIFIED", err_fail.getvalue())

            # Manifesto ausente ou corrompido -> código 2
            manifest_path.write_text("{corrupt", encoding="utf-8")
            err_missing = io.StringIO()
            with redirect_stderr(err_missing):
                rc_err = integrity._main(["--verify", "--root", str(dst), "--manifest", str(manifest_path)])
            self.assertEqual(rc_err, 2)
            manifest_path.unlink()
            with redirect_stderr(io.StringIO()):
                rc_absent = integrity._main(["--verify", "--root", str(dst), "--manifest", str(manifest_path)])
            self.assertEqual(rc_absent, 2)

    def test_client_manifesto_ausente_ou_corrompido_falha_fechado(self):
        with tempfile.TemporaryDirectory() as tmp:
            ausente = str(Path(tmp) / "nao_existe.json")
            cfg = copy.deepcopy(DEFAULTS)
            cfg["peer"]["bind_host"] = "127.0.0.1"
            cfg["anticheat"]["manifest_path"] = ausente
            ms = {
                "v": 1,
                "t": "MATCH_START",
                "match_id": "m_manifest",
                "host_slot": 0,
                "config": {"width": 200, "height": 140, "tick_ms": 100},
                "players": [
                    {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": 6001},
                    {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": 6002},
                    {"slot": 2, "name": "Carol", "host": "127.0.0.1", "port": 6003},
                ],
            }
            cli = Client(cfg, ms, 1)
            cli._hello_nonce = "abc"
            res = cli._verificar_welcome_anticheat({
                "v": 1,
                "t": "WELCOME",
                "match_id": "m_manifest",
                "state": game_logic.welcome_state(game_logic.novo_estado(200, 140, [0, 1, 2]), 100),
                "countdown_ms": 3000,
                "integrity": {"v": 1, "nonce": "abc", "bundle_hash": "x", "hmac": "y", "fp": {}},
            })
            self.assertFalse(res["ok"])
            self.assertEqual(res["motivo"], "HOST_CHEATING")
            self.assertEqual(res["details"]["code"], "MANIFEST_INVALID")

    def test_host_e_lobby_client_mantem_check_loaded_ativo(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["peer"]["bind_host"] = "127.0.0.1"
        cfg["anticheat"]["root_dir"] = "/tmp"
        ms = {
            "v": 1,
            "t": "MATCH_START",
            "match_id": "m_loaded",
            "host_slot": 0,
            "config": {"width": 200, "height": 140, "tick_ms": 100},
            "players": [
                {"slot": 0, "name": "Alice", "host": "127.0.0.1", "port": 0},
                {"slot": 1, "name": "Bob", "host": "127.0.0.1", "port": 6002},
                {"slot": 2, "name": "Carol", "host": "127.0.0.1", "port": 6003},
            ],
        }
        host = Host(cfg, ms)
        self.assertTrue(host._check_loaded_modules)

        lc = LobbyClient("127.0.0.1", 5000, "Alice", 6001, integrity_root="/tmp")
        with patch.object(integrity, "build_tcp_attestation", return_value={
            "nonce": "n", "bundle_hash": "b", "hmac": "h", "files": {},
        }) as spy_build, patch.object(lc, "_enviar"):
            lc._responder_desafio_integridade("n")
        self.assertTrue(spy_build.call_args.kwargs["check_loaded"])

    def test_main_encerra_quando_integridade_falha_ou_manifesto_invalido(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["anticheat"]["enabled"] = True
        cfg["anticheat"]["verify_code"] = True
        args = type("Args", (), {"ui": "terminal", "quality": None, "demo": False})()

        falha = integrity.VerificationResult(ok=False, code="CODE_MODIFIED", reason="adulterado")
        with patch.object(dualnode_main, "parse_args", return_value=(cfg, args)), \
             patch.object(dualnode_main, "configurar_ui"), \
             patch.object(dualnode_main, "configurar_log"), \
             patch.object(integrity, "verify_local_code", return_value=falha), \
             redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                dualnode_main.main()
        self.assertEqual(cm.exception.code, 1)

        with patch.object(dualnode_main, "parse_args", return_value=(cfg, args)), \
             patch.object(dualnode_main, "configurar_ui"), \
             patch.object(dualnode_main, "configurar_log"), \
             patch.object(integrity, "verify_local_code", side_effect=FileNotFoundError("ausente")), \
             redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm2:
                dualnode_main.main()
        self.assertEqual(cm2.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
