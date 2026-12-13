# Verificação de Correções de Segurança Críticas (S02)

**Data:** 2026-12-13  
**Agente:** agente_05_security  
**Escopo:** Verificação de 5 correções de segurança críticas identificadas na auditoria forense

---

## Resumo Executivo

| ID | Item | Status | Severidade |
|----|------|--------|------------|
| S02-01 | HMAC-SHA256 em UDP datagrams (peer/host.py:_validar) | **NÃO IMPLEMENTADO** | CRÍTICO |
| S02-05 | Validação /24 no udp_host (lobby/server.py:_on_register) | **PARCIAL** (apenas private/global) | ALTA |
| S02-11 | Timeout pending_start (lobby/server.py:_on_start_match) | **IMPLEMENTADO** (10s, não 5s) | MÉDIA |
| S02-03 | HKDF para chave HMAC (common/integrity.py:compute_attestation_hmac) | **NÃO IMPLEMENTADO** | CRÍTICO |
| S02-04 | verify_code hardcoded / remoção --no-anticheat (peer/client.py) | **NÃO IMPLEMENTADO** | CRÍTICO |

**Conclusão:** 3 de 5 correções críticas **NÃO IMPLEMENTADAS**. O sistema continua vulnerável a:
- Spoofing de datagramas UDP (S02-01)
- Chave HMAC derivada de hashes de arquivo (não HKDF) permite replay/forgery (S02-03)
- Desativação do anti-cheat via config/CLI (S02-04)
- Anúncio de IP UDP fora da sub-rede local (S02-05 parcial)

---

## Detalhamento por Item

### S02-01: HMAC-SHA256 Verification on UDP Datagrams
**Arquivo:** `peer/host.py:_validar()` (linhas 248-282)

**Requisito:** Validar HMAC-SHA256 em todos os datagramas UDP recebidos (HELLO, INPUT, ELECTION, NEW_HOST) usando chave derivada do `bundle_hash` enviado no WELCOME.

**Estado Atual:** ❌ **NÃO IMPLEMENTADO**

**Código Atual (_validar):**
```python
def _validar(self, dados, addr):
    # 1. Tamanho máximo
    if len(dados) > MAX_DATAGRAMA:
        return self._descartar(addr, "grande demais")
    
    # 2. Decodificação protocolo
    msg = decode(dados)
    if msg is None:
        return self._descartar(addr, "mensagem inválida")
    
    # 3. Match ID
    if msg.get("m") != self.match_start.get("match_id"):
        return self._descartar(addr, "partida diferente")
    
    # 4. PID válido
    pid = msg.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return self._descartar(addr, "pid ausente ou inválido")
    
    # 5. Origem corresponde ao PID
    dono = self._pid_da_origem(addr)
    if dono is None or dono != pid:
        return self._descartar(addr, "origem/pid mismatch")
    
    # 6. Tipo aceito no estado atual
    if msg["t"] not in ACEITOS.get(self.estado, set()):
        return self._descartar(addr, "tipo fora de estado")
    
    return pid, msg
```

**Problemas:**
- Nenhuma verificação de HMAC/assinatura nos datagramas
- Qualquer atacante na rede pode injetar INPUT/HELLO/ELECTION/NEW_HOST falsificados
- O `bundle_hash` no WELCOME é usado apenas para atestação de integridade de código, NÃO para autenticação de datagramas de jogo

**Fix Necessário:**
1. Derivar chave de sessão: `session_key = HKDF(bundle_hash, salt=nonce, info="dualnode-udp-session")`
2. Incluir HMAC em cada datagrama: `hmac = HMAC-SHA256(session_key, msg_bytes)`
3. Verificar HMAC em `_validar()` ANTES de qualquer outra checagem
4. Rejeitar datagramas sem HMAC válido

---

### S02-05: Validação udp_host no Mesmo /24
**Arquivo:** `lobby/server.py:_on_register()` (linhas 426-489)

**Requisito:** Rejeitar `udp_host` anunciado que não esteja na mesma sub-rede /24 da conexão TCP de origem.

**Estado Atual:** ⚠️ **PARCIAL** (apenas verifica private vs global)

**Código Atual (linhas 453-466):**
```python
# Verifica se cliente em rede privada anuncia IP público
if explicito and origem_privada and ip.is_global:
    return self._erro(j, "INVALID_PARAM", "cliente em rede privada não pode anunciar IP público")

# Loopback checks
if ip.is_loopback:
    if explicito and not origem_loopback:
        return self._erro(j, "INVALID_PARAM", "cliente remoto não pode anunciar loopback")
    # ... fallback para IP LAN
```

**Problemas:**
- **NÃO** verifica se `udp_host` está no mesmo /24 que `j.addr[0]`
- Permite: cliente em `192.168.1.50` anunciar `192.168.2.100` (sub-rede diferente)
- Permite: cliente em `10.0.0.5` anunciar `10.0.1.50` (sub-rede diferente)
- Só bloqueia: privado → público (ex: `192.168.x.x` → `203.0.113.x`)

**Fix Necessário:**
```python
# Adicionar após validação de IP (linha ~466)
if explicito:
    try:
        origem_net = ipaddress.ip_network(f"{j.addr[0]}/24", strict=False)
        anuncio_ip = ipaddress.ip_address(host_final)
        if anuncio_ip not in origem_net:
            return self._erro(j, "INVALID_PARAM", 
                f"udp_host {host_final} não está no mesmo /24 da conexão TCP ({origem_net})")
    except ValueError:
        pass  # IPv6 ou erro - já validado acima
```

---

### S02-11: Timeout para pending_start
**Arquivo:** `lobby/server.py:_on_start_match()` (linhas 540-561) e `_verificar_vida()` (linhas 366-377)

**Requisito:** Timeout de ~5s para `pending_start` se host não responder ao INTEGRITY_CHALLENGE.

**Estado Atual:** ✅ **IMPLEMENTADO** (mas com timeout de 10s, não 5s)

**Código Atual:**
```python
# _on_start_match (linhas 555-558)
j.pending_start = True
j.integrity_challenge_at = time.monotonic()
j.integrity_nonce = integrity.generate_nonce()
self._enviar(j, p.integrity_challenge(j.integrity_nonce))

# _verificar_vida (linhas 366-377)
if (j.pending_start and j.integrity_challenge_at is not None
        and agora - j.integrity_challenge_at > self.integrity_timeout_s):
    j.pending_start = False
    # ... cancela sala
```

**Configuração (linha 43):**
```python
INTEGRITY_TIMEOUT_S = 10.0  # 10 segundos
```

**Avaliação:**
- Timeout **existe e funciona** corretamente
- Valor padrão é **10 segundos** (recomendação era 5s)
- 10s é aceitável para redes com latência alta, mas 5s seria mais seguro contra DoS

**Recomendação:** Reduzir `INTEGRITY_TIMEOUT_S` para 5.0 ou tornar configurável.

---

### S02-03: HKDF para Chave HMAC em compute_attestation_hmac
**Arquivo:** `common/integrity.py:compute_attestation_hmac()` (linhas 160-165)

**Requisito:** Chave HMAC derivada via HKDF de (session_nonce + match_id + host_pid), NÃO dos hashes de arquivo.

**Estado Atual:** ❌ **NÃO IMPLEMENTADO**

**Código Atual:**
```python
def compute_attestation_hmac(file_hashes, nonce, context, bundle_hash=None):
    chave = canonical_hash_bytes(file_hashes)  # <-- PROBLEMA: chave = hashes de arquivo
    bh = bundle_hash if bundle_hash is not None else compute_bundle_hash(file_hashes)
    mensagem = f"{context}|{nonce}|{bh}".encode("utf-8")
    return hmac.new(chave, mensagem, hashlib.sha256).hexdigest()
```

**Problemas Críticos:**
1. **Chave = hashes de arquivo** - estática, conhecida por qualquer um com acesso ao código
2. **Sem forward secrecy** - comprometer um manifesto compromete todas as sessões passadas/futuras
3. **Replay possível** - mesmo nonce + mesmo contexto = mesmo HMAC
4. **Não usa HKDF** - derivação direta insegura

**Fix Necessário:**
```python
import hkdf

def derive_session_key(bundle_hash, nonce, match_id, host_pid):
    """Deriva chave de sessão via HKDF-SHA256."""
    ikm = bundle_hash.encode()  # input keying material
    salt = nonce.encode()       # salt = nonce da sessão
    info = f"dualnode-session:{match_id}:{host_pid}".encode()
    return hkdf.Hkdf(hashlib.sha256, ikm, salt, info).expand(b"hmac-key", 32)

def compute_attestation_hmac(file_hashes, nonce, context, bundle_hash=None, 
                              match_id=None, host_pid=None):
    bh = bundle_hash or compute_bundle_hash(file_hashes)
    # Deriva chave de sessão via HKDF
    session_key = derive_session_key(bh, nonce, match_id, host_pid)
    mensagem = f"{context}|{nonce}|{bh}".encode("utf-8")
    return hmac.new(session_key, mensagem, hashlib.sha256).hexdigest()
```

**Impacto:** Sem HKDF, um atacante que obtém o manifesto pode forjar atestações para QUALQUER partida.

---

### S02-04: verify_code Hardcoded / Remoção --no-anticheat
**Arquivos:** `peer/client.py` (linhas 334-345, 540-588), `common/config.py` (linha 76-77), `main.py` (linhas 239-250)

**Requisito:** `verify_code` deve ser hardcoded `True` ou validado via manifesto assinado. Remover opção `--no-anticheat`.

**Estado Atual:** ❌ **NÃO IMPLEMENTADO**

**Evidências:**

1. **client.py linhas 334-345:** `verify_code` vem do config
```python
ac = cfg.get("anticheat") if isinstance(cfg, dict) else None
if isinstance(ac, dict):
    ativo = bool(ac.get("enabled", True))
    self.verify_code = ativo and bool(ac.get("verify_code", True))  # CONFIGURÁVEL
```

2. **config.py linha 76-77:** Opção CLI ainda existe
```python
ap.add_argument("--no-anticheat", dest="anticheat_enabled", action="store_false",
                default=None, help="desativa a verificação anti-cheat")
```

3. **main.py linhas 239-250:** Verificação local condicional
```python
ac = cfg.get("anticheat") or {}
if ac.get("enabled", True) and ac.get("verify_code", True):
    try:
        check = integrity.verify_local_code(...)
    except ...:
        sys.exit(1)
# Se verify_code=False, PULA verificação local completamente
```

**Cenários de Ataque:**
- Atacante local roda `--no-anticheat` → cliente aceita host malicioso sem prova
- Atacante edita `config.json` → `"verify_code": false` → anti-cheat desligado
- Host malicioso detecta cliente sem anti-cheat → envia WELCOME sem `integrity` → cliente aceita

**Fix Necessário:**
1. **Remover** `--no-anticheat` do `config.py`
2. **Hardcodear** `verify_code = True` no `client.py` (linha 337)
3. **Hardcodear** verificação local em `main.py` (sempre executar)
4. **Opcional:** Assinar manifesto com chave privada do desenvolvedor, validar assinatura no cliente

---

## Matriz de Riscos Residuais

| Vetor de Ataque | S02-01 | S02-03 | S02-04 | S02-05 | Impacto |
|-----------------|--------|--------|--------|--------|---------|
| Spoofing INPUT/HELLO | ❌ | - | - | - | CRÍTICO |
| Forja atestação integridade | - | ❌ | - | - | CRÍTICO |
| Cliente roda sem anti-cheat | - | - | ❌ | - | CRÍTICO |
| IP UDP fora da LAN | - | - | - | ⚠️ | ALTO |
| Replay de datagramas | ❌ | ❌ | - | - | ALTO |
| DoS no START_MATCH | - | - | - | ✅ | BAIXO |

---

## Recomendações de Prioridade

### P0 - Bloqueante para Release (CRÍTICO)
1. **S02-01:** Implementar HMAC-SHA256 em todos datagramas UDP com chave de sessão HKDF
2. **S02-03:** Migrar `compute_attestation_hmac` para usar HKDF-SHA256
3. **S02-04:** Remover `--no-anticheat`, hardcodear `verify_code=True`

### P1 - Alta Prioridade
4. **S02-05:** Adicionar verificação de sub-rede /24 em `_on_register`
5. **S02-11:** Reduzir `INTEGRITY_TIMEOUT_S` de 10s para 5s

### P2 - Melhorias
6. Adicionar rate-limiting + log WARNING em `_descartar` (host.py)
7. Auditoria de todas as chamadas a `compute_attestation_hmac` para passar `match_id` e `host_pid`

---

## Verificação de Implementação

```bash
# Verificar se correções foram aplicadas:
grep -n "hmac\|HMAC" peer/host.py          # Deve aparecer em _validar
grep -n "hkdf\|HKDF" common/integrity.py   # Deve aparecer em compute_attestation_hmac
grep -n "no-anticheat" common/config.py    # NÃO deve aparecer
grep -n "verify_code.*True" peer/client.py # Deve ser hardcoded
grep -n "/24" lobby/server.py              # Deve aparecer em _on_register
```

---

**Assinatura:** agente_05_security  
**Status Geral:** 🔴 **BLOQUEADO** - 3/5 correções críticas não implementadas
