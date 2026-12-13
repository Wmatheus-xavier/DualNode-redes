# Verificação: Config Unit Unification & God Class Extraction

**Data:** 2026-12-13  
**Agente:** 03  
**Projeto:** DualNode

---

## 1. common/config.py — Unificação de Unidades (Timeouts)

### ✅ STATUS: CONFORME

Todos os timeouts no `DEFAULTS` estão **consistentemente em milissegundos** (`_ms`):

```python
"timeouts": {
    "peer_timeout_ms": 3000,
    "host_timeout_ms": 3000,
    "hello_retry_ms": 500,
    "hello_deadline_ms": 10000,
    "election_timeout_ms": 1500,
    "lobby_ping_ms": 5000,
    "lobby_dead_ms": 15000,
}
```

### Conversão (ms → s) — Ocorre **UMA vez** no carregamento/uso:

| Local | Conversão |
|-------|-----------|
| `Host.__init__` (linha 103-105) | `t.get("hello_deadline_ms", 10000) / 1000` → `self.hello_deadline_s` |
| `Host.__init__` (linha 105) | `t.get("peer_timeout_ms", 3000) / 1000` → `self.peer_timeout_s` |
| `Client.prazos()` (linha 478-479) | `/ 1000.0` → retorna `(retry, deadline)` em segundos |
| `Client.host_timeout_s()` (linha 819) | `/ 1000.0` → retorna segundos |
| `Client.election_timeout_s()` (linha 825) | `/ 1000.0` → retorna segundos |

**Nenhuma conversão espalhada** — centralizada nos getters das classes que consomem a config.

---

## 2. peer/host.py — Extração de God Class (816 linhas)

### ❌ STATUS: **NÃO FEITO**

O arquivo **continua monolítico** (816 linhas). **Nenhum dos módulos propostos existe:**

| Módulo Proposto | Existe? | Responsabilidade Esperada |
|-----------------|---------|---------------------------|
| `peer/host_network.py` | ❌ | Socket, send/recv, validação de datagrama |
| `peer/host_gameloop.py` | ❌ | Fases (collecting, countdown, running, ending), ciclo, timeouts |
| `peer/host_state.py` | ❌ | Jogadores, ACK, histórico, estado do jogo |
| `peer/host_election.py` | ❌ | Eleição, migração, NEW_HOST, anti split-brain |
| `peer/host_anticheat.py` | ❌ | Integridade, attestation, auditoria runtime |

### Estrutura Atual (tudo em `host.py`):

```
Host (816 linhas)
├── Rede
│   ├── _abrir_socket()         # linha 677-712
│   ├── _receber_tudo()         # linha 714-730
│   ├── _enviar()               # linha 341-351
│   ├── _validar()              # linha 248-282
│   └── _pid_da_origem()        # linha 672-675
├── Game Loop / Fases
│   ├── _fase_collecting()      # linha 403-442
│   ├── _fase_countdown()       # linha 190-241
│   ├── _fase_rodando()         # linha 617-638
│   ├── _executar_ciclo()       # linha 580-615
│   ├── _fase_ending()          # linha 498-537
│   └── _fase_migracao()        # linha 740-759
├── Estado
│   ├── _montar_jogadores()     # linha 640-670
│   ├── _verificar_timeouts()   # linha 539-558
│   ├── _enviar_ticks()         # linha 478-496
│   └── _enviar_tick_vazio()    # linha 182-188
├── Eleição / Migração
│   ├── _tratar_eleicao()       # linha 312-329
│   ├── _tratar_new_host()      # linha 331-339
│   ├── _enviar_new_host()      # linha 299-310
│   └── from_migration()        # linha 161-180
├── Anti-Cheat
│   ├── _verificar_welcome_anticheat()  # (em client.py, não host)
│   └── integrity.build_udp_attestation() # linha 370-376
└── UI / Util
    ├── _desenhar()             # linha 560-566
    ├── _ler_teclado()          # linha 568-578
    └── _abortar()              # linha 385-401
```

---

## 3. peer/client.py — Extração Similar

### ❌ STATUS: **NÃO FEITO**

O arquivo tem **1156+ linhas** (saída truncada em 1156) e continua monolítico.

**Módulos esperados (não existem):**
- `peer/client_network.py` — socket, envio/recebimento, filtro
- `peer/client_handshake.py` — HELLO/WELCOME, retry, deadline
- `peer/client_gameloop.py` — rodar_partida, INPUT rhythm, TICK apply
- `peer/client_election.py` — eleger_host, _verificar_fila_eleicao, _aplicar_resultado_eleicao
- `peer/client_state.py` — GameView, ack, histórico, jogo local
- `peer/client_anticheat.py` — verify_welcome, auditor, runtime checks

---

## 4. testes_manuais/ — Migração para tests/

### ❌ STATUS: **NÃO FEITO**

A pasta `testes_manuais/` **continua existindo** com **20 arquivos** de testes manuais:

```
testes_manuais/
├── teste_passo1.py   a teste_passo12.py    (12 arquivos)
├── teste_peer.py     a teste_peer12.py     (6 arquivos)
├── teste_host7.py    a teste_host12.py     (6 arquivos)
├── teste_game_logic.py
├── demo_lobby.py
└── gerar_match_start.py
```

**Nenhum foi migrado para `tests/` com `@pytest.mark.parametrize`.**

### Testes Automatizados Existentes (`tests/`):
- `test_config.py` — 9 testes (unittest)
- `test_host_election.py` — 15+ testes de integração (unittest, **não parametrizados**)
- `test_client_parte1.py` a `test_client_parte7.py` — testes por "parte" (unittest)
- `test_protocol.py`, `test_anticheat.py`, `test_game_logic.py`, `test_lobby.py`, `test_bugfixes.py`, `test_integrity_cli.py`

**Observação:** Os testes em `tests/` usam `unittest.TestCase`, não `pytest` + `parametrize`.

---

## Resumo Geral

| Item | Status | Notas |
|------|--------|-------|
| Timeouts em ms no config | ✅ **OK** | Conversão centralizada |
| `host.py` splitado | ❌ **NÃO** | 816 linhas, 5 módulos propostos não existem |
| `client.py` splitado | ❌ **NÃO** | 1156+ linhas, 6 módulos propostos não existem |
| `testes_manuais/` migrados | ❌ **NÃO** | 20 arquivos manuais permanecem |

---

## Recomendações

1. **Extrair `host.py`** em 5 módulos coesos (network, gameloop, state, election, anticheat) — reduziria para ~150-200 linhas cada.
2. **Extrair `client.py`** em 6 módulos — similar.
3. **Migrar testes manuais** para `tests/` usando `pytest.mark.parametrize` para cenários de eleição/migração (ex: `host_slot`, `crash_tick`, `peer_atrasado`).
4. **Padronizar testes** em `pytest` (atualmente misto `unittest`/`pytest`).

---

**Conclusão:** Apenas a **unificação de unidades de tempoouts** foi realizada. A **extração de God Classes** e a **migração de testes manuais** permanecem pendentes.
