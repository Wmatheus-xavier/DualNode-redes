"""Verificação criptográfica de integridade de código (Camada 1 do Anti-Cheat).

Calcula hashes SHA-256 determinísticos dos arquivos críticos do DualNode
(normalizando quebras de linha para LF e ignorando __pycache__), mantém um
manifesto oficial (`integrity_manifest.json`) e implementa atestação por
desafio-resposta (Nonce + HMAC-SHA256) usada tanto no Lobby (TCP) quanto no
handshake direto Peer <-> Host (UDP).

Uso via CLI (a partir da raiz do projeto):
    python3 -m common.integrity --generate
    python3 -m common.integrity --verify
"""

import argparse
from dataclasses import dataclass, field
import hashlib
import hmac
import inspect
import json
import logging
from pathlib import Path
import secrets
import sys

log = logging.getLogger("integrity")

MANIFEST_VERSION = 1
MANIFEST_FILENAME = "integrity_manifest.json"
PREFIX_LEN = 12  # 48 bits por arquivo para diagnóstico compacto em UDP

# Arquivos críticos cobertos pela verificação de integridade (caminhos POSIX ordenados)
CRITICAL_FILES = (
    "common/anticheat.py",
    "common/config.py",
    "common/game_logic.py",
    "common/integrity.py",
    "common/protocol.py",
    "main.py",
    "peer/client.py",
    "peer/election.py",
    "peer/host.py",
    "peer/lobby_client.py",
)

# Módulos Python correspondentes (para inspecionar módulos já carregados em memória)
CRITICAL_MODULES = {
    "common.anticheat": "common/anticheat.py",
    "common.config": "common/config.py",
    "common.game_logic": "common/game_logic.py",
    "common.integrity": "common/integrity.py",
    "common.protocol": "common/protocol.py",
    "peer.client": "peer/client.py",
    "peer.election": "peer/election.py",
    "peer.host": "peer/host.py",
    "peer.lobby_client": "peer/lobby_client.py",
}

# Funções/métodos críticos verificados contra monkey-patching em tempo de execução
CRITICAL_FUNCTIONS = (
    ("common.game_logic", "novo_estado"),
    ("common.game_logic", "welcome_state"),
    ("common.game_logic", "step"),
    ("common.game_logic", "aplicar_registro"),
    ("peer.host", "Host._executar_ciclo"),
    ("peer.host", "Host._tratar_hello"),
    ("peer.host", "Host._enviar_welcome"),
    ("peer.host", "Host._validar"),
)


@dataclass
class VerificationResult:
    ok: bool
    code: str
    reason: str
    modified_files: list = field(default_factory=list)
    missing_files: list = field(default_factory=list)
    module_anomalies: list = field(default_factory=list)
    expected_bundle_hash: str = ""
    received_bundle_hash: str = ""

    def to_dict(self):
        return {
            "ok": self.ok,
            "code": self.code,
            "reason": self.reason,
            "modified_files": list(self.modified_files),
            "missing_files": list(self.missing_files),
            "module_anomalies": list(self.module_anomalies),
            "expected_bundle_hash": self.expected_bundle_hash,
            "received_bundle_hash": self.received_bundle_hash,
        }


def project_root():
    """Retorna o diretório raiz do projeto DualNode."""
    return Path(__file__).resolve().parent.parent


def normalize_source(raw):
    """Normaliza finais de linha (CRLF / CR -> LF) para hash determinístico entre OS."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def hash_bytes(raw):
    """SHA-256 hex (minúsculo) de bytes de código-fonte normalizados."""
    return hashlib.sha256(normalize_source(raw)).hexdigest()


def hash_file(path):
    """Lê um arquivo do disco e devolve seu SHA-256 normalizado."""
    return hash_bytes(Path(path).read_bytes())


def compute_file_hashes(root_dir=None, files=None):
    """Calcula {caminho_relativo: sha256} para todos os arquivos críticos."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    alvo = sorted(files if files is not None else CRITICAL_FILES)
    hashes = {}
    for rel in alvo:
        rel_posix = Path(rel).as_posix()
        if "__pycache__" in Path(rel_posix).parts:
            continue
        caminho = base / rel_posix
        if caminho.is_file():
            hashes[rel_posix] = hash_file(caminho)
        else:
            hashes[rel_posix] = "MISSING"
    return hashes


def canonical_hash_bytes(file_hashes):
    """Serialização canônica determinística 'caminho:hash\\n' ordenada por caminho."""
    linhas = [f"{path}:{file_hashes[path]}\n" for path in sorted(file_hashes)]
    return "".join(linhas).encode("utf-8")


def compute_bundle_hash(file_hashes):
    """SHA-256 agregado sobre todos os pares ordenados caminho:hash."""
    return hashlib.sha256(canonical_hash_bytes(file_hashes)).hexdigest()


def generate_nonce(nbytes=16):
    """Gera um nonce criptograficamente aleatório em hexadecimal."""
    return secrets.token_hex(nbytes)


def udp_context(match_id, host_pid):
    """Contexto de domínio para HMAC-SHA256 no handshake UDP."""
    return f"dualnode-udp-v1:{match_id}:{host_pid}"


def tcp_context(player_name):
    """Contexto de domínio para HMAC-SHA256 no desafio do Lobby TCP."""
    return f"dualnode-tcp-v1:{player_name}"


def compute_attestation_hmac(file_hashes, nonce, context, bundle_hash=None):
    """Calcula HMAC-SHA256 provando conhecimento dos hashes completos + nonce + contexto."""
    chave = canonical_hash_bytes(file_hashes)
    bh = bundle_hash if bundle_hash is not None else compute_bundle_hash(file_hashes)
    mensagem = f"{context}|{nonce}|{bh}".encode("utf-8")
    return hmac.new(chave, mensagem, hashlib.sha256).hexdigest()


def _resolve_attr(obj, dotted_name):
    atual = obj
    for parte in dotted_name.split("."):
        atual = getattr(atual, parte, None)
        if atual is None:
            return None
    return atual


def verify_loaded_modules(root_dir=None, expected_hashes=None):
    """Verifica se módulos críticos já importados correspondem aos arquivos em disco
    e se funções críticas não foram sobrescritas (monkey-patched) em memória.

    Retorna uma lista de anomalias encontradas (vazia se tudo íntegro).
    """
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    # Só faz sentido comparar sys.modules quando inspecionando a própria raiz real
    if base != project_root():
        return []

    anomalias = []
    for mod_name, rel_path in CRITICAL_MODULES.items():
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        esperado_path = (base / rel_path).resolve()
        try:
            src_file = inspect.getsourcefile(mod)
        except TypeError:
            src_file = None
        if not src_file:
            anomalias.append(f"{mod_name}: origem do módulo indisponível")
            continue
        if Path(src_file).resolve() != esperado_path:
            anomalias.append(f"{mod_name}: carregado de caminho inesperado ({src_file})")
            continue
        try:
            src_text = inspect.getsource(mod)
        except (OSError, TypeError):
            anomalias.append(f"{mod_name}: não foi possível ler código-fonte carregado")
            continue
        # linecache acrescenta '\n' ao final se o arquivo original não terminar com '\n'
        mem_norm = normalize_source(src_text.encode("utf-8"))
        mem_candidates = {hash_bytes(mem_norm)}
        if mem_norm.endswith(b"\n"):
            mem_candidates.add(hash_bytes(mem_norm[:-1]))
        if expected_hashes and rel_path in expected_hashes:
            esperado_h = expected_hashes[rel_path]
            if not any(hmac.compare_digest(c, esperado_h) for c in mem_candidates):
                anomalias.append(f"{mod_name}: código em memória diverge do esperado")
        elif esperado_path.is_file():
            disk_hash = hash_file(esperado_path)
            if not any(hmac.compare_digest(c, disk_hash) for c in mem_candidates):
                anomalias.append(f"{mod_name}: código em memória diverge do disco")

    for mod_name, attr_path in CRITICAL_FUNCTIONS:
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        rel_path = CRITICAL_MODULES[mod_name]
        esperado_path = (base / rel_path).resolve()
        fn = _resolve_attr(mod, attr_path)
        if fn is None:
            anomalias.append(f"{mod_name}.{attr_path}: função ausente")
            continue
        code = getattr(fn, "__code__", None)
        if code is None:
            anomalias.append(f"{mod_name}.{attr_path}: objeto sem bytecode Python")
            continue
        try:
            fn_path = Path(code.co_filename).resolve()
        except OSError:
            fn_path = None
        if fn_path != esperado_path:
            anomalias.append(
                f"{mod_name}.{attr_path}: sobrescrita em memória ({code.co_filename})"
            )

    return anomalias


def build_attestation(nonce, context, root_dir=None, files=None,
                      compact=False, check_loaded=True):
    """Constrói uma prova criptográfica de integridade (Challenge-Response)."""
    file_hashes = compute_file_hashes(root_dir=root_dir, files=files)
    bundle_hash = compute_bundle_hash(file_hashes)
    anomalias = verify_loaded_modules(root_dir=root_dir, expected_hashes=file_hashes) if check_loaded else []
    proof_hmac = compute_attestation_hmac(file_hashes, nonce, context, bundle_hash)

    if compact:
        prova = {
            "v": MANIFEST_VERSION,
            "nonce": nonce,
            "bundle_hash": bundle_hash,
            "hmac": proof_hmac,
            "fp": {k: v[:PREFIX_LEN] for k, v in file_hashes.items()},
        }
        if anomalias:
            prova["rt"] = False
        return prova

    prova = {
        "v": MANIFEST_VERSION,
        "nonce": nonce,
        "bundle_hash": bundle_hash,
        "hmac": proof_hmac,
        "files": file_hashes,
    }
    if anomalias:
        prova["runtime_anomalies"] = anomalias[:5]
    return prova


def build_udp_attestation(nonce, match_id, host_pid, root_dir=None, files=None, check_loaded=True):
    """Atestação compacta para caber em datagrama UDP (WELCOME <= 1200 bytes)."""
    return build_attestation(
        nonce=nonce,
        context=udp_context(match_id, host_pid),
        root_dir=root_dir,
        files=files,
        compact=True,
        check_loaded=check_loaded,
    )


def build_tcp_attestation(nonce, player_name, root_dir=None, files=None, check_loaded=True):
    """Atestação completa (com SHA-256 integral de cada arquivo) para o Lobby TCP."""
    return build_attestation(
        nonce=nonce,
        context=tcp_context(player_name),
        root_dir=root_dir,
        files=files,
        compact=False,
        check_loaded=check_loaded,
    )


def _diff_files(received_files, expected_files, prefix_only=False):
    modified = []
    missing = []
    if not isinstance(received_files, dict):
        return modified, missing
    for path in sorted(expected_files):
        exp = expected_files[path]
        rec = received_files.get(path)
        if rec is None or rec == "MISSING" or (prefix_only and rec == "MISSING"[:PREFIX_LEN]):
            missing.append(path)
        else:
            alvo = exp[:PREFIX_LEN] if prefix_only else exp
            if not isinstance(rec, str) or not hmac.compare_digest(rec, alvo):
                modified.append(path)
    return modified, missing


def verify_attestation(proof, expected_nonce, expected_manifest, context):
    """Valida uma prova de integridade recebida contra o manifesto oficial."""
    expected_files = expected_manifest["files"]
    expected_bundle = compute_bundle_hash(expected_files)

    if not isinstance(proof, dict):
        return VerificationResult(
            ok=False,
            code="INVALID_PROOF",
            reason="Prova de integridade ausente ou mal formada",
            expected_bundle_hash=expected_bundle,
        )

    nonce = proof.get("nonce")
    bundle_hash = proof.get("bundle_hash")
    proof_hmac = proof.get("hmac")
    if not all(isinstance(x, str) and x for x in (nonce, bundle_hash, proof_hmac)):
        return VerificationResult(
            ok=False,
            code="INVALID_PROOF",
            reason="Campos obrigatórios da prova de integridade ausentes ou inválidos",
            expected_bundle_hash=expected_bundle,
        )

    if proof.get("rt") is False or proof.get("runtime_anomalies"):
        anomalias = proof.get("runtime_anomalies") or ["módulo em memória adulterado"]
        return VerificationResult(
            ok=False,
            code="CODE_MODIFIED",
            reason="Adulteração em memória detectada: " + "; ".join(str(a) for a in anomalias),
            module_anomalies=list(anomalias),
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=bundle_hash,
        )

    if not isinstance(expected_nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
        return VerificationResult(
            ok=False,
            code="INVALID_NONCE",
            reason="Nonce da prova de integridade não corresponde ao desafio enviado",
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=bundle_hash,
        )

    if isinstance(proof.get("files"), dict):
        modified, missing = _diff_files(proof["files"], expected_files, prefix_only=False)
    elif isinstance(proof.get("fp"), dict):
        modified, missing = _diff_files(proof["fp"], expected_files, prefix_only=True)
    else:
        modified, missing = [], []

    bundle_ok = hmac.compare_digest(bundle_hash, expected_bundle)
    expected_hmac = compute_attestation_hmac(expected_files, expected_nonce, context, expected_bundle)
    hmac_ok = hmac.compare_digest(proof_hmac, expected_hmac)

    if not bundle_ok or modified or missing:
        detalhes = []
        if modified:
            detalhes.append("modificados: " + ", ".join(modified))
        if missing:
            detalhes.append("ausentes: " + ", ".join(missing))
        sufixo = f" ({'; '.join(detalhes)})" if detalhes else ""
        return VerificationResult(
            ok=False,
            code="CODE_MODIFIED",
            reason=f"Código-fonte divergente da versão oficial{sufixo}",
            modified_files=modified,
            missing_files=missing,
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=bundle_hash,
        )

    if not hmac_ok:
        return VerificationResult(
            ok=False,
            code="INVALID_PROOF",
            reason="Assinatura HMAC de integridade inválida (possível falsificação do hash)",
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=bundle_hash,
        )

    return VerificationResult(
        ok=True,
        code="OK",
        reason="Integridade do código verificada com sucesso",
        expected_bundle_hash=expected_bundle,
        received_bundle_hash=bundle_hash,
    )


def verify_bundle_hash(received_hash, expected_manifest):
    """Verifica rapidamente um bundle_hash declarado (ex.: no REGISTER)."""
    expected_bundle = compute_bundle_hash(expected_manifest["files"])
    if not isinstance(received_hash, str) or not received_hash:
        return VerificationResult(
            ok=False,
            code="INVALID_PROOF",
            reason="Hash de integridade ausente ou inválido",
            expected_bundle_hash=expected_bundle,
        )
    if not hmac.compare_digest(received_hash, expected_bundle):
        return VerificationResult(
            ok=False,
            code="CODE_MODIFIED",
            reason="Hash de código divergente da versão oficial",
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=received_hash,
        )
    return VerificationResult(
        ok=True,
        code="OK",
        reason="Hash do pacote compatível",
        expected_bundle_hash=expected_bundle,
        received_bundle_hash=received_hash,
    )


def build_manifest_dict(root_dir=None, files=None):
    """Monta o dicionário canônico do manifesto sem gravar em disco."""
    file_hashes = compute_file_hashes(root_dir=root_dir, files=files)
    return {
        "version": MANIFEST_VERSION,
        "algorithm": "sha256",
        "line_ending_normalization": "lf",
        "files": file_hashes,
        "bundle_hash": compute_bundle_hash(file_hashes),
    }


def generate_manifest(root_dir=None, output_path=None, files=None):
    """Gera e grava o arquivo integrity_manifest.json."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    destino = Path(output_path) if output_path is not None else (base / MANIFEST_FILENAME)
    manifest = build_manifest_dict(root_dir=base, files=files)
    destino.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def load_manifest(manifest_path=None, root_dir=None):
    """Carrega e valida o manifesto oficial em disco."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    caminho = Path(manifest_path) if manifest_path is not None else (base / MANIFEST_FILENAME)
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    if not isinstance(dados, dict) or not isinstance(dados.get("files"), dict):
        raise ValueError(f"Manifesto inválido: {caminho}")
    calculado = compute_bundle_hash(dados["files"])
    if dados.get("bundle_hash") != calculado:
        raise ValueError(
            f"Manifesto corrompido ({caminho}): bundle_hash não bate com os arquivos"
        )
    return dados


def get_expected_manifest(manifest_path=None, root_dir=None):
    """Carrega o manifesto oficial; se não existir, calcula a partir da cópia local."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    caminho = Path(manifest_path) if manifest_path is not None else (base / MANIFEST_FILENAME)
    if caminho.is_file():
        return load_manifest(manifest_path=caminho, root_dir=base)
    log.warning("Manifesto %s não encontrado; usando hashes locais como referência", caminho)
    return build_manifest_dict(root_dir=base)


def verify_local_code(expected_manifest=None, manifest_path=None, root_dir=None, check_loaded=True):
    """Verifica se os arquivos locais (e módulos carregados) batem com o manifesto oficial."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    manifest = expected_manifest if expected_manifest is not None else load_manifest(
        manifest_path=manifest_path, root_dir=base
    )
    expected_files = manifest["files"]
    expected_bundle = compute_bundle_hash(expected_files)
    atual = compute_file_hashes(root_dir=base, files=sorted(expected_files))
    atual_bundle = compute_bundle_hash(atual)
    modified, missing = _diff_files(atual, expected_files, prefix_only=False)
    anomalias = verify_loaded_modules(root_dir=base, expected_hashes=expected_files) if check_loaded else []

    if modified or missing or anomalias or not hmac.compare_digest(atual_bundle, expected_bundle):
        partes = []
        if modified:
            partes.append("modificados: " + ", ".join(modified))
        if missing:
            partes.append("ausentes: " + ", ".join(missing))
        if anomalias:
            partes.append("memória: " + "; ".join(anomalias))
        return VerificationResult(
            ok=False,
            code="CODE_MODIFIED",
            reason="Falha na integridade local (" + "; ".join(partes) + ")",
            modified_files=modified,
            missing_files=missing,
            module_anomalies=anomalias,
            expected_bundle_hash=expected_bundle,
            received_bundle_hash=atual_bundle,
        )
    return VerificationResult(
        ok=True,
        code="OK",
        reason="Código local íntegro",
        expected_bundle_hash=expected_bundle,
        received_bundle_hash=atual_bundle,
    )


def _main(argv=None):
    ap = argparse.ArgumentParser(description="Ferramenta de integridade de código do DualNode")
    grupo = ap.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--generate", action="store_true", help="gera/atualiza integrity_manifest.json")
    grupo.add_argument("--verify", action="store_true", help="verifica arquivos locais contra o manifesto")
    ap.add_argument("--manifest", default=None, help="caminho alternativo para o manifesto")
    ap.add_argument("--root", default=None, help="diretório raiz do projeto")
    args = ap.parse_args(argv)

    if args.generate:
        m = generate_manifest(root_dir=args.root, output_path=args.manifest)
        print(f"Manifesto gerado com {len(m['files'])} arquivos. bundle_hash={m['bundle_hash']}")
        return 0

    try:
        res = verify_local_code(manifest_path=args.manifest, root_dir=args.root, check_loaded=False)
    except (OSError, ValueError) as e:
        print(f"ERRO ao carregar manifesto: {e}", file=sys.stderr)
        return 2
    if res.ok:
        print(f"OK: {res.reason} (bundle_hash={res.received_bundle_hash})")
        return 0
    print(f"FALHA [{res.code}]: {res.reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
