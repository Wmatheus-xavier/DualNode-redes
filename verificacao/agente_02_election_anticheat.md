# Verificação: Election HMAC e Refatoração AntiCheat

**Data:** 2026-12-13  
**Agente:** agente_02  
**Escopo:** Verificação de 4 pontos críticos da refatoração

---

## 1. peer/election.py - Assinatura HMAC nas mensagens de eleição

### Status: ❌ **NÃO IMPLEMENTADO**

### Análise

O arquivo `peer/election.py` contém a função `validar_msg_eleicao()` (linhas 44-71) que valida mensagens `ELECTION`, `ELECTION_OK` e `NEW_HOST`. A validação atual verifica:

- Tipo está em `TIPOS_ELEICAO`
- `match_id` coincide (`msg.get("m")`)
- `pid` do remetente coincide com o endereço de origem
- `epoch >= 1` e `tick >= 0` são inteiros
- `alive` é booleano para `ELECTION` e `ELECTION_OK`

**Ausente:** Qualquer verificação de HMAC/assinatura criptográfica.

### Protocolo (common/protocol.py linhas 21-23)

```python
"ELECTION": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool},
"ELECTION_OK": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool},
"NEW_HOST": {"m": str, "pid": int, "epoch": int, "tick": int},
```

Não há campos `hmac`, `sig` ou `nonce` nas mensagens de eleição.

### Construtoras (protocol.py linhas 184-193)

```python
def election(match_id, pid, epoch, tick_n, alive=True):
    return _base("ELECTION", m=match_id, pid=pid, epoch=epoch, tick=tick_n, alive=bool(alive))

def election_ok(match_id, pid, epoch, tick_n, alive=True):
    return _base("ELECTION_OK", m=match_id, pid=pid, epoch=epoch, tick=tick_n, alive=bool(alive))

def new_host(match_id, pid, epoch, tick_n):
    return _base("NEW_HOST", m=match_id, pid=pid, epoch=epoch, tick=tick_n)
```

Não incluem HMAC.

### Uso no Host (peer/host.py linhas 312-339)

```python
def _tratar_eleicao(self, pid, msg):
    if not validar_msg_eleicao(msg, self.match_start.get("match_id"), pid):
        return
    # ... lógica de eleição sem verificação de HMAC

def _tratar_new_host(self, pid, msg):
    if not validar_msg_eleicao(msg, self.match_start.get("match_id"), pid):
        return
    # ... lógica sem HMAC
```

### Uso no Client (peer/client.py linhas 439-445, 1058-1066)

```python
# Recebe mensagens de eleição de outros peers
if origem != self.host_addr:
    dono = self.addr_para_pid.get(origem)
    if dono is not None and dono != self.meu_pid:
        msg_el = proto.decode(dados)
        if msg_el is not None and validar_msg_eleicao(msg_el, self.match_id, dono):
            self._fila_eleicao.append((dono, msg_el))
```

### Risco de Segurança

**CRÍTICO**: Um atacante na rede pode:
1. Injetar mensagens `ELECTION` falsas para forçar eleição antecipada
2. Enviar `NEW_HOST` falsificado assumindo o controle da partida
3. Manipular `epoch` e `tick` para causar split-brain

### Recomendação

Adicionar assinatura HMAC às mensagens de eleição usando chave derivada do `match_id` + segredo compartilhado (ex: hash do manifesto de integridade). Exemplo:

```python
# Em protocol.py - adicionar campo hmac nas REQUIRED_UDP
"ELECTION": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool, "hmac": str},
"ELECTION_OK": {"m": str, "pid": int, "epoch": int, "tick": int, "alive": bool, "hmac": str},
"NEW_HOST": {"m": str, "pid": int, "epoch": int, "tick": int, "hmac": str},

# Em election.py - validar_msg_eleicao() verificar HMAC
def validar_msg_eleicao(msg, match_id, remetente_pid, chave_hmac):
    # ... validações existentes ...
    hmac_recebido = msg.get("hmac")
    if not hmac_recebido:
        return False
    # Calcular HMAC esperado sobre campos canônicos
    dados = f"{match_id}|{msg['t']}|{msg['pid']}|{msg['epoch']}|{msg['tick']}|{msg.get('alive', '')}"
    hmac_esperado = hmac.new(chave_hmac, dados.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(hmac_recebido, hmac_esperado)
```

---

## 2. common/anticheat.py:RuntimeAntiCheat.verify_record() - Refatoração para chamar game_logic.step()

### Status: ✅ **IMPLEMENTADO CORRETAMENTE**

### Análise

A função `verify_record()` (linhas 560-609) delega a validação da transição do motor para `_validar_transicao_motor()` (linhas 514-558).

#### _validar_transicao_motor() (linhas 514-558)

```python
def _validar_transicao_motor(self, n, rec, mv_map, mv_dirs, el_map, desconectados):
    """Confirma existência de combinação legal de inputs em game_logic.step() que reproduz rec."""
    el_nao_disc = sorted(pid for pid, m in el_map.items() if m != "DISC")
    
    opcoes_el = [
        [d for d in DELTA if d != OPOSTO[self.dirs[pid]]]
        for pid in el_nao_disc
    ]
    ultimo_sim = None
    for escolha in itertools.product(*opcoes_el):
        direcoes = dict(mv_dirs)
        for pid, d in zip(el_nao_disc, escolha):
            direcoes[pid] = d
        sim = game_logic.step(self._estado, direcoes, desconectados, n)  # ← CHAMA step()
        ultimo_sim = sim
        if _registros_equivalentes(sim, rec, mv_map, el_map):
            return None
    # ... verificação de portals_used e boosts_activated ...
    return AuditResult(False, "REGISTRO_DIVERGENTE", ...)
```

### Padrão Implementado (Conforme Especificação)

1. ✅ **Cria estado espelho** - `self._estado` mantido sincronizado via `_sync_refs()` e `aplicar_registro()`
2. ✅ **Chama `game_logic.step(mirror_state, inferred_directions, disconnected, n)`** - Linha 533
3. ✅ **Compara registro retornado com registro recebido** - Via `_registros_equivalentes()` (linha 535)
4. ✅ **Flagra trapaça apenas em divergência real** - Retorna `REGISTRO_DIVERGENTE` apenas se nenhuma combinação de inputs reproduz o registro

### _registros_equivalentes() (linhas 62-75)

```python
def _registros_equivalentes(sim, rec, mv_map, el_map):
    if {p: (x, y) for p, x, y in sim["mv"]} != mv_map:
        return False
    if {p: m for p, m in sim["el"]} != el_map:
        return False
    if sim["end"] != rec["end"]:
        return False
    sim_portals = sorted(tuple(x) for x in sim.get("portals_used", ()))
    rec_portals = sorted(tuple(x) for x in rec.get("portals_used", ()))
    if sim_portals != rec_portals:
        return False
    if sorted(sim.get("boosts_activated", ())) != sorted(rec.get("boosts_activated", ())):
        return False
    return True
```

Compara: movimentos (`mv`), eliminações (`el`), fim de partida (`end`), portais usados (`portals_used`), boosts ativados (`boosts_activated`).

### Conclusão

A refatoração está **completa e correta**. O auditor não reimplementa a lógica do jogo - ele usa `game_logic.step()` como fonte da verdade determinística.

---

## 3. common/game_logic.py - Pureza da função step()

### Status: ✅ **PURO E ADEQUADO PARA AUDITOR**

### Análise

A função `step()` (linhas 493-564) tem a seguinte assinatura e contrato:

```python
def step(estado, direcoes, desconectados, n):
    """Calcula um ciclo do jogo e devolve o registro {n, mv, el, end, portals_used, boosts_activated}.

    É uma função pura: lê `estado`, mas NÃO altera nada dele. Quem quiser o
    estado novo usa `aplicar_registro` (próximo passo).
    """
```

### Verificação de Pureza

| Aspecto | Verificação | Resultado |
|---------|-------------|-----------|
| Mutação de `estado` | Não modifica `estado` diretamente; cria dicionários locais (`eliminados`, `alvos`, `intermediarios`, `teleportados`, `por_alvo`, `mv`, `el`, `registro`) | ✅ |
| Efeitos colaterais | Nenhum I/O, nenhuma variável global modificada | ✅ |
| Determinismo | Mesma entrada → mesma saída (usa apenas `estado`, `direcoes`, `desconectados`, `n`) | ✅ |
| Uso de `estado` | Apenas leitura: `estado["alive"]`, `estado["dirs"]`, `estado["heads"]`, `estado["cells"]`, `estado["boost_timers"]`, `estado["portal_cooldowns"]`, `estado.get("obstacles")`, `estado.get("boost_pads")`, `estado.get("portals")`, `estado.get("max_trail_length")`, `estado["width"]`, `estado["height"]` | ✅ |

### Funções Auxiliares Chamadas (Todas Puras)

- `_calcular_alvos_ciclo()` - linha 517 - pura
- `_avaliar_colisoes_estaticas()` - linha 520 - pura
- `_processar_portais_e_boosts()` - linha 525 - pura
- `celulas_cauda_liberadas()` - linha 522 - pura
- `avaliar_celula_estatica()` - linha 543 - pura
- `inferir_direcao_movimento()` - não chamada diretamente em `step()`

### Estado Interno

A função cria estruturas locais novas a cada chamada:
- `eliminados = {}`
- `alvos, intermediarios = _calcular_alvos_ciclo(...)`
- `caudas_livres = _avaliar_colisoes_estaticas(...)`
- `teleportados, portals_used, boosts_activated = _processar_portais_e_boosts(...)`
- `por_alvo = {}`
- `mv = []`, `el = []`, `registro = {}`

### Conclusão

`step()` é **função pura** e **adequada para uso pelo auditor**. O design "step + aplicar_registro" separa corretamente computação (pura) de mutação de estado.

---

## 4. peer/host.py e peer/client.py - Uso do Auditor Refatorado

### peer/host.py - Host (Árbitro)

#### Status: ⚠️ **NÃO USA RuntimeAntiCheat (CORRETO - É A AUTORIDADE)**

O Host é a autoridade que **gera** os registros. Não precisa auditar a si mesmo. O código em `peer/host.py`:

- Importa `step` e `aplicar_registro` de `common.game_logic` (linha 10)
- Usa `step()` em `_executar_ciclo()` (linha 592):
  ```python
  registro = step(self.jogo, desejadas, self.a_eliminar, n)
  self.jogo = aplicar_registro(self.jogo, registro)
  ```
- **Não importa** `RuntimeAntiCheat` nem instancia auditor
- A validação de integridade de código (Camada 1) é feita via `integrity.build_udp_attestation()` no `_enviar_welcome()` (linhas 370-383)

**Avaliação:** Correto. O Host não deve auditar a si mesmo; os Clients auditam o Host.

---

### peer/client.py - Client (Auditor)

#### Status: ✅ **USA CORRETAMENTE O AUDITOR REFAATORADO**

#### Inicialização do Auditor (linhas 590-604, 619-622)

```python
def _verificar_welcome_anticheat(self, msg):
    # ...
    if self.verify_runtime:
        auditor = RuntimeAntiCheat(self.config, sorted(self.players))
        ares = auditor.verify_welcome(msg["state"])
        if not ares.ok:
            # ... retorna erro HOST_CHEATING
        self.auditor = auditor
    return None

def _guardar_welcome(self, msg):
    # ...
    if self.verify_runtime and self.auditor is None:
        auditor = RuntimeAntiCheat(self.config, sorted(self.players))
        if auditor.verify_welcome(self.state).ok:
            self.auditor = auditor
```

#### Auditoria de Cada TICK (linhas 649-655)

```python
def aplicar_tick(self, msg):
    # ...
    for rec in recs:
        # ...
        if self.verify_runtime and self.auditor is not None:
            ares = self.auditor.verify_record(rec)  # ← USA verify_record() REFAATORADO
            if not ares.ok:
                log.error("ANTI-CHEAT (TICK %d): [%s] %s", n, ares.code, ares.reason)
                self.cheat_reason = ares.reason
                self.cheat_details = ares.to_dict()
                break
        # ... aplica registro no GameView e estado local
```

#### Fluxo Completo de Auditoria

1. **WELCOME**: `verify_welcome()` valida estado inicial contra `game_logic.reconstruir_estado_welcome()` e `posicoes_iniciais()`
2. **Cada TICK**: `verify_record()` valida cada registro chamando `game_logic.step()` internamente (refatorado)
3. **Detecção**: Qualquer divergência gera `HOST_CHEATING` com código específico (`REGISTRO_DIVERGENTE`, `ELIMINACAO_FALSA_*`, `PORTAL_INVALIDO`, etc.)

### Conclusão

O **Client usa corretamente o auditor refatorado** para ambas as camadas:
- Camada 1: Integridade de código (via `integrity.verify_attestation()` no handshake)
- Camada 2: Auditoria de regras em tempo de execução (via `RuntimeAntiCheat.verify_welcome()` + `verify_record()`)

---

## Resumo Geral

| Item | Status | Notas |
|------|--------|-------|
| 1. Election HMAC | ❌ **FALHA CRÍTICA** | Mensagens de eleição sem assinatura; vulneráveis a spoofing/injection |
| 2. Anticheat verify_record refatorado | ✅ **PASSA** | Chama `game_logic.step()` corretamente; compara registros; flagra só divergência real |
| 3. game_logic.step() puro | ✅ **PASSA** | Função pura, determinística, sem efeitos colaterais; adequada para auditor |
| 4. Host/Client usam auditor | ⚠️/✅ | Host: não usa (correto - é autoridade); Client: usa corretamente nas duas camadas |

---

## Ações Requeridas (Prioridade)

### 🔴 CRÍTICO - Implementar HMAC nas mensagens de eleição

1. Adicionar campo `hmac` em `REQUIRED_UDP` para `ELECTION`, `ELECTION_OK`, `NEW_HOST` (`common/protocol.py`)
2. Modificar construtoras `election()`, `election_ok()`, `new_host()` para calcular e incluir HMAC
3. Modificar `validar_msg_eleicao()` para receber chave HMAC e verificar assinatura
4. Derivar chave HMAC do `match_id` + segredo compartilhado (ex: bundle_hash do manifesto)
5. Atualizar Host (`_tratar_eleicao`, `_tratar_new_host`, `_enviar_new_host`) e Client (`eleger_host`, `_verificar_fila_eleicao`) para passar/verificar HMAC

### 🟡 MÉDIO - Testes de regressão para eleição com HMAC

- Testar eleição normal com HMAC válido
- Testar rejeição de mensagem com HMAC inválido
- Testar rejeição de mensagem sem HMAC
- Testar compatibilidade (se houver versão sem HMAC)

---

**Assinatura do Verificador:** agente_02  
**Data:** 2026-12-13
