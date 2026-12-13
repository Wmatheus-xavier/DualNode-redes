# AUDIT_LOG — Verificação Forense e Correções do DualNode

**Branch de trabalho:** `audit-fixes` (criada a partir de `grafico_2.3` @ `d2bc611`)  
**Relatório auditado:** `documento/dualnode_auditoria_forense.md` (498 linhas — lido integralmente da linha 1 até `"Fim do Relatório"`, linha 498)  
**Auditoria anterior comparada:** `docs/BUG_AUDIT_REPORT.md` (37 bugs históricos)  
**Data da verificação (Fase 1):** 2026-12-13

---

## 1. Baseline da Suíte de Testes (Antes de Qualquer Edição)

- **Comando exato descoberto e utilizado:**
  `timeout 180 python3 -m unittest discover -s tests`
  (Referência documentada em `README.md:198,262`; `pytest.ini`, `pyproject.toml`, `setup.cfg`, `tox.ini` e `Makefile` não existem no repositório.)
- **Resultado do Baseline em `grafico_2.3` (`d2bc611`):**
  - Total executado: **389 testes** em `62.199s`
  - **Passaram:** 351
  - **Falhas (`FAIL`):** 4 (todas em `tests/test_anticheat.py`: `test_zero_falsos_positivos_em_50_partidas_reais_aleatorias`, `test_detecta_atravessar_parede_sem_morrer`, `test_detecta_atravessar_rastro_sem_morrer`, `test_detecta_vencedor_falso_e_fim_prematuro`)
  - **Erros (`ERROR`):** 34 (todos causados por `KeyError: 'game'` em `cfg["lobby"]["game"]` após o commit `6a6b0d38` remover `"game"` de `common/config.py:DEFAULTS["lobby"]` — impactando `tests/test_lobby.py` [17], `tests/test_bugfixes.py` [5], `tests/test_anticheat.py` [5], `tests/gfx/test_integration_3d.py` [5], `tests/test_config.py` [1] e `tests/test_host_election.py` [1])
  - **Ignorados (`SKIP`):** 0

---

## 2. Auditoria Aritmética do Relatório vs. Tabelas Reais e Comparação com `docs/BUG_AUDIT_REPORT.md`

### 2.1 Divergência nos totais do Sumário Executivo
O relatório afirma no cabeçalho e no Sumário Executivo (**linha 34–36**):
> `TOTAL GERAL: 271` (`Crítica = 20 | Alta = 80 | Média = 105 | Baixa = 66`)

Porém, a auditoria direta do próprio documento revelou **inconsistências internas e inflação de severidades**:
1. A soma da coluna `Total` do próprio Sumário Executivo (`14+14+17+13+10+15+14+16+15+14+12+10+17+18+15+14+15+13+12+8`) é **276**, e não 271.
2. As somas verticais da tabela do Sumário Executivo (`20 + 80 + 105 + 66 = 271`) **não correspondem** às linhas individuais das 20 tabelas de agentes:
   - **Total real de achados numerados nas 20 tabelas (`B01-01`..`Z20-08`):** **276 achados** (+ 10 itens na tabela `TOP 10`).
   - **Severidades reais declaradas nas 20 tabelas do relatório:** **19 Crítica | 49 Alta | 67 Média | 141 Baixa** (Total = **276**).
   - Comparação: o Sumário Executivo inflou `Crítica` (19→20; Agente 01 diz 3 mas tabela tem 2), `Alta` (49→80) e `Média` (67→105), e reduziu `Baixa` (141→66).
3. Cinco linhas (`M14-06`, `M14-08`, `M14-10`, `M14-18`, `I17-13`) possuem erro de formatação Markdown (faltando uma coluna `|`).
4. Vários dados citados são imprecisos ou inventados: ex. `peer/client.py` tem **1417 linhas** (relatório diz 1155), `run_3d.py` tem **6 linhas** / 164 bytes (relatório diz "164 linhas"), `D06-04` afirma que `peer/gfx/__init__.py` importa `bench` (não importa), e o Agente 11 admite explicitamente em múltiplos itens `"não lido"`.

### 2.2 Comparação com `docs/BUG_AUDIT_REPORT.md` (`Z20-08`)
Dos **37 bugs** da auditoria anterior (`docs/BUG_AUDIT_REPORT.md`), **36 permanecem corrigidos** no código atual (validados por `tests/test_bugfixes.py`, `common/protocol.py`, `common/simnet.py`, `lobby/server.py`, `peer/client.py`, `peer/host.py`, `peer/ui.py`, `main.py`). **1 item regrediu** parcialmente: no commit `6a6b0d38`, a remoção de `DEFAULTS["lobby"]["game"]` e suas validações em `common/config.py` reintroduziu ausência de validação da arena no config (bug #4) e causou 34 `ERROR` em `LobbyServer`.

---

## 3. Verificação Fase 1 — Todos os Achados Classificados

Legenda de classificação:
- **CONFIRMADO**: o problema descrito existe no código real com a causa descrita.
- **PARCIAL**: existe um problema ou melhoria real no ponto citado, mas o relatório errou a causa, os detalhes ou inflou a severidade.
- **FALSO**: o código já trata, a função/comportamento citado não existe, ou o raciocínio técnico está incorreto.
- **OPINIÃO**: preferência de design, estilo, nomenclatura, stack (`pydantic`, `pytest`, Docker) ou funcionalidade documentada do projeto.
- **NÃO VERIFICÁVEL**: não aplicável neste conjunto (todos os arquivos citados existem no repositório e foram inspecionados).

---

### 3.1 TOP 10 Prioridades de Ação (`TOP-01` a `TOP-10`)

| ID | Classificação | Sev. Relatório → Real | Evidência no Código Real | Duplicatas / Observação | Status Fase 2 |
|----|---------------|----------------------|--------------------------|-------------------------|---------------|
| **TOP-01** | PARCIAL | Alta (impl.) → Baixa | `peer/host.py:243-282` `_descartar()`/`_validar()`. Descarte silencioso *impede* amplificação/enumeração (`README.md:561`), logo o risco de enumeração é falso; porém falta contador/rate-limit e log `WARNING` amostrado sob flood. | Duplica `E09-01`, `E09-02` | Pendente (Commit 2.12) |
| **TOP-02** | PARCIAL | Crítica → Alta | `peer/election.py:44-71`, `peer/client.py:930-1162`. `ELECTION`/`ELECTION_OK`/`NEW_HOST` não têm HMAC. Porém usar HMAC do manifesto (`S02-03`) usaria chave pública; a solução real usa `auth_token` aleatório entregue no `MATCH_START`. | Duplica `S02-02`, `S02-09` | Pendente (Commit 2.6) |
| **TOP-03** | FALSO | Média (impl.) → N/A | `common/config.py:23-31` define tudo em `_ms`; `peer/host.py:103-105` (`hello_deadline_s`, `peer_timeout_s`) e `peer/client.py:478-480,799-810` convertem explicitamente uma única vez para segundos com sufixo `_s`. | Duplica reclamação inexistente de unidades | — |
| **TOP-04** | PARCIAL | Média → Média | `peer/ui.py:233-279` (`GameView.apply_record`) e `common/anticheat.py:235-619` (`RuntimeAntiCheat.verify_record`) duplicam atualização de `heads`/`dirs`/`cells`/`trails`/`boost_timers`. Em `GameView.apply_record`, boost de 2 células em curva não atualiza `dirs[pid]` (`delta_dir` só tem passo 1). | Duplica `R07-03`, `R18-02` | Pendente (Commit 2.9) |
| **TOP-05** | PARCIAL | Crítica → Média | `peer/client.py:46,404,730,1327` já aplica `MAX_PACOTES_POR_VOLTA = 64`; falta limite em `Host._receber_tudo()` (`peer/host.py:714-730`) e nos loops internos de `Client.eleger_host()` (`peer/client.py:1039,1103`). | Duplica `N03-01` | Pendente (Commits 2.12, 2.13) |
| **TOP-06** | FALSO | Alta → N/A | `git ls-files integrity_manifest.json` confirma que `integrity_manifest.json` **já é versionado** no Git desde commits anteriores. | Duplica `C12-02` (parte do manifesto) | — |
| **TOP-07** | CONFIRMADO | Alta → Alta | `common/anticheat.py:235-619` (`verify_record`) reimplementa `game_logic.step()` e já diverge: grava `self.cells[cell] = -1` (linha 603), esquece `self.obstacles` e muta `boost_timers` antes de validar `n`, causando o falso positivo real em `tests/test_anticheat.py` (semente 32, ciclo 60). | Duplica `R07-01`, `M14-03`, `S16-01`, `R18-01`, `V19-03`, `A08-10` | CORRIGIDO (Commit 2.3) |
| **TOP-08** | PARCIAL | Crítica → Baixa | `peer/host.py` tem 816 linhas concentrando socket, loop, estado, eleição e anti-cheat; problema estrutural de manutenibilidade, não bug funcional. | Duplica `A08-01`, `M14-01`, `S16-02` | Pendente (Commits 2.12, 2.13) |
| **TOP-09** | FALSO | Alta → N/A | `common/integrity.py:460-482`: quando `manifest_path=None`, `get_expected_manifest()` resolve para `project_root() / "integrity_manifest.json"` (versionado) e lê via `load_manifest()`. Fallback local só ocorre se o arquivo não existir (`Z20-01`). | Duplica `C12-01` | — |
| **TOP-10** | OPINIÃO | Alta → Baixa | `testes_manuais/` (27 scripts) documentam testes manuais e cenários multi-máquina (`README.md:644-656`); `tests/` já contém 389 testes automatizados (`unittest`). | Duplica `D06-05`, `R07-14`, `T15-02`, `S16-12` | NÃO FEITO |

---

### 3.2 Achados Críticos do Relatório (19 achados: `B01-01` .. `Z20-01`)

| ID | Classificação | Sev. Relatório → Real | Evidência no Código Real | Duplicatas / Observação | Status Fase 2 |
|----|---------------|----------------------|--------------------------|-------------------------|---------------|
| **B01-01** | FALSO | Crítica → N/A | `peer/host.py:588-590,650-651`: `_montar_jogadores()` pula `if pid == self.meu_pid: continue`, logo o host nunca está em `self.jog`. Manter última direção (`self.dir_host`) é regra explícita do jogo (`README.md:355`). | — | — |
| **B01-02** | PARCIAL | Crítica → Baixa | `common/game_logic.py:402-427`: jogador **não** atravessa obstáculo (`alvos[p+1000]` elimina o jogador imediatamente após o loop de `alvos[p]`). Apenas a prioridade de motivo (`TRAIL` vs `WALL`) inverte se *ambas* intermediária e final forem letais com motivos diferentes. | — | CORRIGIDO (Commit 2.2) |
| **S02-01** | PARCIAL | Crítica → Alta | `peer/host.py:248-282` `_validar()`: valida `addr` e `pid`, mas sem MAC no UDP; atacante em LAN que conheça `match_id` e porta pode spoofar IP:porta. Porém chave via `bundle_hash` seria pública; usar `auth_token` aleatório do `MATCH_START`. | Base para `TOP-02`, `S02-02`, `S02-09` | Pendente (Commit 2.6) |
| **S02-02** | PARCIAL | Crítica → Alta | `peer/election.py:44-71` `validar_msg_eleicao()`: valida `m`, `pid`, `epoch`, `tick`, `alive` sem HMAC. Corrigível com `auth_token` por partida no `MATCH_START`. | Duplica `TOP-02`, `S02-09` | Pendente (Commit 2.6) |
| **S02-03** | PARCIAL | Crítica → Baixa | `common/integrity.py:160-165`: em projeto open-source, hashes dos arquivos são públicos, logo HMAC de atestação sem segredo externo prova conformidade ao manifesto e não identidade de rede (limitação documentada em `common/anticheat.py:3-5`, mitigada pela Camada 2 + `auth_token` de partida). | — | Mitigado no Commit 2.6 |
| **S02-04** | FALSO | Crítica → N/A | `peer/client.py:334-345,540-588`, `common/config.py:75`: `verify_code` protege o cliente contra host remoto trapaceiro; permitir `--no-anticheat` localmente não permite trapacear terceiros e é útil em testes/desenvolvimento. | Duplica `Z20-04` | — |
| **N03-01** | PARCIAL | Crítica → Média | `peer/host.py:714-730` `_receber_tudo()`: loop `while True:` lê até `BlockingIOError` sem limite de pacotes por volta (`MAX_PACOTES_POR_VOLTA`), podendo sofrer CPU starvation sob flood UDP. | Parte de `TOP-05` | Pendente (Commit 2.12) |
| **N03-02** | FALSO | Crítica → N/A | `peer/client.py:404-408`: `self.sock.settimeout(restante)` em CPython (`Modules/socketmodule.c`) apenas grava `s->sock_timeout` em memória sem chamada de sistema (`setsockopt`); além disso `MAX_PACOTES_POR_VOLTA = 64` limita o laço. | Duplica `N03-08` | — |
| **P04-01** | PARCIAL | Crítica → Baixa | `common/anticheat.py:197-233` `_can_form_head_collisions()`: máximo de jogadores no protocolo é 4 (`lobby/server.py:456`: `max_players in (3, 4)`), limitando a no máximo `3^4 = 81` combinações. Vale guarda explícita de `max_players <= 4` no auditor. | — | CORRIGIDO (Commit 2.3) |
| **R05-01** | PARCIAL | Crítica → Média | `lobby/server.py:40,67-87,218-227,313-316`: `MAX_OUTBUF_BYTES = 65536` limita cada cliente, porém `_aceitar()` não impõe limite máximo de conexões simultâneas (`MAX_CLIENTES`) na instância `LobbyServer`. | — | CORRIGIDO (Commit 2.5) |
| **A08-01** | PARCIAL | Crítica → Baixa | `peer/host.py` (816 linhas): *God Class* com acoplamento alto de rede, ciclo, eleição e atestação; problema estrutural, não falha funcional. | Duplica `TOP-08`, `M14-01`, `S16-02` | Pendente (Commits 2.12, 2.13) |
| **A08-02** | PARCIAL | Crítica → Baixa | `peer/client.py` (1417 linhas reais, relatório diz 1155): acumula preparação, validação, rede, jogo e eleição; problema estrutural. | Duplica `S16-02`, `M14-02` | Pendente (Commits 2.12, 2.13) |
| **E09-01** | PARCIAL | Crítica → Baixa | `peer/host.py:243-246` `_descartar()`: só chama `log.debug(...)` sem contabilizar nem emitir `WARNING` amostrado/rate-limited sob flood de datagramas inválidos. (Silêncio UDP ao remetente é intencional para evitar amplificação). | Parte de `TOP-01`, similar a `E09-02` | Pendente (Commit 2.12) |
| **E09-02** | PARCIAL | Crítica → Baixa | `peer/client.py:429-431` `_descartar()`: já contabiliza `self.descartados[motivo]`, mas só loga em `DEBUG` sem rate-limit/alerta `WARNING` por IP sob flood. | Parte de `TOP-01`, similar a `E09-01` | Pendente (Commit 2.12) |
| **T10-01** | FALSO | Crítica → N/A | `common/protocol.py:57-62` `_tipo_ok(valor, esperado)`: checa explicitamente `if isinstance(valor, bool) and bool not in tipos: return False`. Logo `_tipo_ok(True, (int, str))` já retorna `False`. | — | — |
| **X13-01** | PARCIAL | Crítica → Alta | `common/game_logic.py:54-85`: `posicoes_iniciais(w, h)` já evita sobreposição mesmo em `3x3` (testado em `5x5` por `test_bug04`); porém o commit `6a6b0d38` removeu `DEFAULTS["lobby"]["game"]` e suas validações (`width >= 5, height >= 5, tick_ms >= 10`) de `common/config.py:13-16,128-131`, causando **34 erros `KeyError: 'game'`** no `LobbyServer`. | Relacionado a `C12-02` | CORRIGIDO (Commit 2.1) |
| **X13-02** | FALSO | Crítica → N/A | O próprio relatório conclui `"Duplicado, mas OK"` — apenas descreve `common/game_logic.py:371-382` sem bug algum. | — | — |
| **R18-01** | CONFIRMADO | Crítica → Alta | `common/game_logic.py` → `common/anticheat.py`: qualquer mudança em `step()` diverge silenciosamente de `verify_record()` (como ocorreu na migração do Mapa 2.0/2.2). | Duplica `TOP-07`, `R07-01` | CORRIGIDO (Commit 2.3) |
| **Z20-01** | PARCIAL | Crítica → Média | `integrity_manifest.json` já existe e está no Git (não gera sempre auto-atestação); porém `common/integrity.py:475-482` `get_expected_manifest()` realmente faz fallback silencioso para `build_manifest_dict()` local se o arquivo do manifesto estiver ausente. | — | CORRIGIDO (Commit 2.4) |

---

### 3.3 Achados Altos do Relatório (49 achados)

| ID | Classificação | Sev. Relatório → Real | Evidência no Código Real | Duplicatas / Observação | Status Fase 2 |
|----|---------------|----------------------|--------------------------|-------------------------|---------------|
| **B01-03** | FALSO | Alta → N/A | `common/game_logic.py:431-443`: itera `for p in list(alvos.keys())` uma única vez; portal não encadeia outro portal no mesmo ciclo. | — | — |
| **B01-04** | FALSO | Alta → N/A | `peer/host.py:357-359,450-451`, `README.md:552,611`: ignorar `HELLO`/`INPUT` após `conectado=False` é regra de projeto ("quem caiu não volta à partida"). | Contradiz `X13-15` do próprio relatório | — |
| **B01-05** | FALSO | Alta → N/A | `peer/client.py:633-651,720-721`: `aplicar_tick()` executa `self.auditor.verify_record(rec)` *antes* de `view.apply_record(rec)` e seta `cheat_reason` abortando com `HOST_CHEATING` antes de `rodar_partida` retornar `view.result`. | — | — |
| **S02-05** | PARCIAL | Alta → Média | `lobby/server.py:393-421`: `--advertise-host` é necessário em LAN multi-interface (`README.md:251`), porém `_on_register()` aceita IPs multicast/broadcast/reservados ou IP WAN público vindo de cliente em LAN privada. Rejeitar IPs inválidos/não-unicast. | — | CORRIGIDO (Commit 2.5) |
| **S02-06** | OPINIÃO | Alta → N/A | `common/config.py:29-30` (`lobby_ping_ms=5000`, `lobby_dead_ms=15000`): limiar já é configurável e o relatório em `N03-16` pede exatamente o oposto (aumentar para 25s). | Contradiz `N03-16` | NÃO FEITO |
| **S02-07** | FALSO | Alta → N/A | `common/integrity.py:281-290`: `build_udp_attestation()` já define `check_loaded=True` por default; e `peer/host.py:370-376` repassa `self._check_loaded_modules` explicitamente (o caso `self._integrity_root is None` está em `S02-08`). | — | — |
| **N03-03** | FALSO | Alta → N/A | `peer/host.py:688-696` fecha `self.sock.close()` no `except OSError:` antes de `SimSocket` ser criado (linha 709), e `SimSocket.close()` (`common/simnet.py:89-97`) usa `try/finally: self.sock.close()`. | — | — |
| **N03-04** | OPINIÃO | Alta → N/A | `lobby/server.py:155-162`: `LobbyServer` guarda salas e jogadores em memória em processo único; usar `SO_REUSEPORT` com múltiplos workers quebraria o estado compartilhado do lobby. | — | NÃO FEITO |
| **N03-05** | PARCIAL | Alta → Baixa | `peer/host.py:348-351` e `peer/client.py:376-380`: `sendto()` em UDP não bloqueante captura `OSError` genérico; diferenciar `BlockingIOError`/`EAGAIN` (`log.debug`) de falhas reais (`log.warning`) melhora diagnóstico sem travar UDP. | — | Pendente (Commit 2.8) |
| **P04-02** | PARCIAL | Alta → Baixa | `common/game_logic.py:161-245`: `gerar_boost_pads_mapa2()` e `gerar_portais_mapa2()` reconstroem `area_jogavel` (28k células) cada uma, 1x por `novo_estado()` (~2 ms). Cachear dados estáticos do Mapa 2.2 elimina o retrabalho. | Relacionado a `A08-03`, `V19-01` | Pendente (Commit 2.11) |
| **P04-03** | CONFIRMADO | Alta → Média | `peer/host.py:366-383`: `_enviar_welcome()` chama `integrity.build_udp_attestation()` a cada `HELLO` recebido (inclusive reenvios de `HELLO`), relendo arquivos do disco e rodando `inspect.getsource()` repetidamente. Cachear por `(nonce, match_id, host_pid)` na instância `Host`. | Duplica `P04-10` | Pendente (Commit 2.8) |
| **P04-04** | PARCIAL | Alta → Baixa | `peer/host.py:478-496` `_enviar_ticks()`: serializa JSON separadamente para cada peer (máx. 3 peers). Reutilizar `recs` / cache por `ack` no ciclo evita serialização repetida quando peers compartilham o mesmo `ack`. | — | Pendente (Commit 2.8) |
| **R05-02** | FALSO | Alta → N/A | `common/game_logic.py:521-540,551-552` e próprio relatório: jogadores mortos não entram em `mv`, portanto `trails[p]` nunca cresce após eliminação (máx. 4 jogadores). | — | — |
| **R05-03** | FALSO | Alta → N/A | `peer/host.py:113,585,489`: `len(self.historico)` é usado como relógio lógico do número de ciclo (`n = len(self.historico) + 1`) e como base completa para peers atrasados e migração de host (`initial_historico`). Podar quebraria todo o protocolo. | — | — |
| **D06-01** | FALSO | Alta → N/A | `peer/gfx/bikes_preview.py` é referenciado e executado em `tests/gfx/test_bikes.py:286` (`python3 -m peer.gfx.bikes_preview`). | — | — |
| **D06-02** | OPINIÃO | Alta → Baixa | `peer/gfx/fx_preview.py` é utilitário CLI documentado (`python3 -m peer.gfx.fx_preview`) para geração de imagens de QA visual (`docs/img/fx_*.png`). | — | NÃO FEITO |
| **D06-03** | FALSO | Alta → N/A | `peer/gfx/scene_preview.py` é importado diretamente em `tests/gfx/test_scene.py:24,80` e executado na linha 348. | — | — |
| **R07-01** | CONFIRMADO | Alta → Alta | `common/anticheat.py:235-619` replica 384 linhas da lógica de `common/game_logic.py:step()`. | Duplica `TOP-07`, `M14-03`, `S16-01`, `R18-01`, `V19-03`, `A08-10` | CORRIGIDO (Commit 2.3) |
| **R07-02** | FALSO | Alta → N/A | O próprio relatório conclui `"usa game_logic corretamente"` e `"Correto (cliente não simula)"`. | — | — |
| **A08-03** | PARCIAL | Alta → Baixa | `common/game_logic.py:42-245` mistura definição estática do Mapa 2.2 (pilares, pads, portais) com motor de regras. Mover dados para `common/maps/mapa2.json` + loader com cache. | Duplica `V19-01`, `S16-04`, `R18-11`, `X13-06` | Pendente (Commit 2.11) |
| **A08-04** | FALSO | Alta → N/A | `peer/ui.py` contém `GameView` sem depender de Panda3D, evitando que `peer/host.py` e `peer/client.py` dependam do pacote gráfico 3D (`peer/gfx/`). Arquitetura intencional (`peer/gfx/__init__.py`). | — | — |
| **E09-03** | FALSO | Alta → N/A | `lobby/server.py:380-384`: deixar uma exceção não tratada derrubar o processo inteiro do `LobbyServer` causaria DoS em todas as salas por um bug isolado. `log.exception` + `ERROR` isolado é resiliente. | — | — |
| **E09-04** | FALSO | Alta → N/A | O próprio relatório conclui duas vezes `"OK"` sobre `Host.run()`. | — | — |
| **E09-05** | PARCIAL | Alta → Baixa | `peer/client.py:418-420`: `receber()` registra `log.warning` e retorna `None` em `OSError`. Diferenciar `ENOBUFS`/`ENOMEM` (`log.error`) melhora observabilidade sem travar o laço UDP com crash. | — | Pendente (Commit 2.8) |
| **T10-02** | PARCIAL | Alta → Baixa | `common/protocol.py:65-80`: `_validar()` checa tipos e `dir in VALID_DIRS`, mas não range de `iseq >= 1` / `ack >= 0` (checado em `Host._tratar_input` na linha 459). Documentar fronteira estrutural vs. semântica sem quebrar testes de receptor. | — | Pendente (Commit 2.10) |
| **T10-03** | CONFIRMADO | Alta → Baixa | `peer/host.py:266`: `isinstance(pid, bool) or not isinstance(pid, int)` duplica helper de `common/protocol.py` (`_tipo_ok`). | Duplica `R07-11`, `R07-12`, `I17-04` | Pendente (Commit 2.10) |
| **G11-01** | FALSO | Alta → N/A | Relatório afirma `"não lido"`; `peer/gfx/__init__.py:93-102` e `peer/gfx/ui3d.py:206-216` já implementam fallback completo e testado em `tests/gfx/test_ui3d.py`. | — | — |
| **G11-02** | PARCIAL | Alta → Baixa | `peer/ui.py:TerminalUI` e `peer/gfx/ui3d.py:GraphicalUI` seguem mesma interface por duck typing (`__enter__`, `__exit__`, `draw`, `poll_input`, `wait_key`). Formalizar `Renderer(Protocol)` em `peer/gfx/__init__.py`. | Duplica `V19-06` | Pendente (Commit 2.13) |
| **C12-01** | FALSO | Alta → N/A | Duplicata exata de `TOP-09` (`common/integrity.py:463` carrega `integrity_manifest.json` padrão quando `manifest_path=None`). | Duplica `TOP-09` | — |
| **C12-02** | PARCIAL | Alta → Alta | `integrity_manifest.json` já está versionado; porém `config.example.json` tem `"lobby.game": {width: 40, height: 20}` (formato legado) e `common/config.py:13-16` perdeu `DEFAULTS["lobby"]["game"]`, quebrando `LobbyServer`. Alinhar ambos para Mapa 2.2 (`200x140`). | Relacionado a `X13-01` | CORRIGIDO (Commit 2.1) |
| **X13-03** | FALSO | Alta → N/A | `peer/host.py:438`: quando `len(self.jog) == 0`, `ausentes = []`, logo `len(ausentes) == len(self.jog)` (`0 == 0`) é `True` e aborta corretamente com `"jogadores insuficientes"`. | — | — |
| **X13-04** | OPINIÃO | Alta → N/A | `peer/client.py:57-63`: uso exclusivo de IPv4 é decisão de escopo do projeto (`README.md:128,177-178,688`). | — | NÃO FEITO |
| **X13-05** | FALSO | Alta → N/A | `main.py:167-170`: `jogar()` envolve `Host.run()` em `try/except OSError` exibindo mensagem amigável via `screen_notice()`, sem mostrar traceback ao jogador. | — | — |
| **M14-01** | PARCIAL | Alta → Baixa | `peer/host.py` (816 linhas): próprias funções têm `< 50` linhas como o relatório reconhece; quebrar responsabilidades em módulos auxiliares. | Duplica `A08-01`, `TOP-08` | Pendente (Commits 2.12, 2.13) |
| **M14-02** | PARCIAL | Alta → Baixa | `peer/client.py:930-1162` `eleger_host()` tem ~233 linhas com `tratar_msg_eleicao` aninhada. Extrair `ClientElectionRunner` para `peer/election.py`. | Duplica `S16-05`, `V19-04` | Pendente (Commit 2.13) |
| **M14-03** | CONFIRMADO | Alta → Alta | `common/anticheat.py:235-619` `verify_record()` (384 linhas). | Duplica `TOP-07`, `R07-01` | CORRIGIDO (Commit 2.3) |
| **T15-01** | FALSO | Alta → N/A | `tests/` possui 24 arquivos `test_*.py` (389 testes), incluindo testes reais de integração multi-thread e multi-processo com sockets TCP/UDP (`test_host_election.py`, `test_anticheat.py`, `test_client_parte7.py`, `tests/gfx/test_integration_3d.py`). | — | — |
| **T15-02** | OPINIÃO | Alta → Baixa | `testes_manuais/` são cenários manuais multi-máquina documentados no `README.md` §16. | Duplica `TOP-10`, `D06-05`, `R07-14` | NÃO FEITO |
| **S16-01** | CONFIRMADO | Alta → Alta | `common/anticheat.py:RuntimeAntiCheat` reimplementa `game_logic.step()`. | Duplica `TOP-07`, `R07-01` | CORRIGIDO (Commit 2.3) |
| **S16-02** | PARCIAL | Alta → Baixa | `peer/host.py` + `peer/client.py` concentram múltiplas responsabilidades. | Duplica `A08-01`, `A08-02` | Pendente (Commits 2.12, 2.13) |
| **I17-01** | CONFIRMADO | Alta → Baixa | `JANELA = 8` duplicada em `peer/host.py:25` e `peer/client.py:39`. | Duplica `D06-09`, `M14-13` | Pendente (Commit 2.10) |
| **I17-02** | CONFIRMADO | Alta → Baixa | `_proximo_instante` (`peer/host.py:52`) e `proximo_instante` (`peer/client.py:251`) têm implementação idêntica. | Duplica `R07-08`, `M14-12` | Pendente (Commit 2.10) |
| **R18-02** | CONFIRMADO | Alta → Média | `GameView.apply_record()` duplica atualização de ciclo. | Duplica `TOP-04`, `R07-03` | Pendente (Commit 2.9) |
| **R18-03** | OPINIÃO | Alta → N/A | Sugere trocar protocolo manual por `pydantic`/`msgspec`, contrariando o requisito explícito do projeto (`README.md:8` — somente biblioteca padrão Python). | — | NÃO FEITO |
| **V19-01** | PARCIAL | Alta → Baixa | Extrair dados do Mapa 2.2 para `common/maps/mapa2.json` + loader com cache. | Duplica `A08-03`, `S16-04`, `R18-11` | Pendente (Commit 2.11) |
| **V19-02** | PARCIAL | Alta → Baixa | Extrair `PeerNetwork` em `peer/network.py` unificando envio UDP, drenagem limitada e rate-limit/contadores de descarte. | Consolida `R07-06`, `N03-01`, `E09-01`, `E09-02` | Pendente (Commit 2.12) |
| **V19-03** | CONFIRMADO | Alta → Alta | Refatorar `RuntimeAntiCheat.verify_record()` para chamar `game_logic.step()`. | Duplica `TOP-07`, `R07-01` | CORRIGIDO (Commit 2.3) |
| **Z20-02** | PARCIAL | Alta → Baixa | `peer/host.py:156`: `_check_loaded_modules = bool(ac.get("check_loaded", True)) and self._integrity_root is None` (usa `root_dir`, não `manifest_path`). `verify_loaded_modules` já checa `base == project_root()`, logo o guarda é redundante. | Duplica `S02-08` | CORRIGIDO (Commit 2.4) |
| **Z20-03** | PARCIAL | Alta → Baixa | `lobby/server.py:509`: `j.pending_start = True` não tem deadline caso o host permaneça respondendo `PONG` sem responder ao `INTEGRITY_CHALLENGE`. | Duplica `S02-11` | Pendente (Commit 2.5) |

---

### 3.4 Achados Médios do Relatório (67 achados)

| ID | Classificação | Sev. Relatório → Real | Evidência no Código Real | Duplicatas / Observação | Status Fase 2 |
|----|---------------|----------------------|--------------------------|-------------------------|---------------|
| **B01-06** | PARCIAL | Média → Média | `common/game_logic.py:347-354,372,435`: o relatório inverte o sinal (diz que boost de 1→0 ainda move 2 células), mas na verdade o decremento *antes* da leitura faz `boost_timers=30` durar apenas **29** ciclos com velocidade 2x e `portal_cooldowns=20` bloquear por **19** ciclos. | — | CORRIGIDO (Commit 2.2) |
| **B01-07** | FALSO | Média → N/A | `peer/host.py:476`: `j["ack"] = max(j["ack"], min(ack, len(self.historico)))` é o comportamento normativo (`README.md:546`), testado em `tests/test_client_parte5.py:266-271`; relatório inverteu quem manda `ack`. | — | — |
| **B01-08** | FALSO | Média → N/A | `peer/client.py:648,876,991`: `self.ack` é sempre igual a `len(self.historico)` (incrementa 1 a 1 em `aplicar_tick`), e `NEW_HOST` atrasado é explicitamente sobrescrito com `epoch + 1`. | — | — |
| **B01-09** | FALSO | Média → N/A | `common/game_logic.py:360-383,492`: todo jogador vivo não-`DISC` entra em `alvos` mantendo `estado["dirs"][p]` se não houver `INPUT` novo. | — | — |
| **S02-08** | PARCIAL | Média → Baixa | `peer/host.py:155-156`: `_integrity_root = ac.get("root_dir")` (não `manifest_path`), e `verify_loaded_modules()` já ignora raízes diferentes de `project_root()`. Remover condição redundante `self._integrity_root is None`. | Duplica `Z20-02` | CORRIGIDO (Commit 2.4) |
| **S02-09** | PARCIAL | Média → Alta | `peer/client.py:439-445`: `_filtrar()` enfileira `ELECTION`/`ELECTION_OK`/`NEW_HOST` de peers sem HMAC. | Duplica `S02-02`, `TOP-02` | Pendente (Commit 2.6) |
| **S02-10** | CONFIRMADO | Média → Média | `common/config.py:167` `validar()`: checa apenas se `anticheat.manifest_path` é texto não vazio, sem validar se o arquivo existe em disco quando definido. | — | CORRIGIDO (Commit 2.1) |
| **N03-06** | FALSO | Média → N/A | O próprio relatório conclui `"Não... 0 só em conexão fechada. OK... Bom"`. | — | — |
| **N03-07** | FALSO | Média → N/A | `peer/host.py:552-558` **já** faz `if self.jogo["alive"].get(pid, False): self.a_eliminar.add(pid)`, exatamente o que o relatório pede para adicionar. | — | — |
| **N03-08** | FALSO | Média → N/A | `peer/client.py:819-832`: `settimeout` em CPython não faz syscall por chamada. | Duplica `N03-02` | — |
| **N03-09** | PARCIAL | Média → Baixa | `lobby/server.py:70,242`: `j.buf` limitado a 4096 bytes, mas `bytearray` evita cópias em `+=`. | — | Pendente (Commit 2.5) |
| **P04-05** | FALSO | Média → N/A | O próprio relatório conclui `"Irrelevante"`. | — | — |
| **P04-06** | FALSO | Média → N/A | O próprio relatório conclui `"Irrelevante"`. | — | — |
| **P04-07** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **P04-08** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R05-04** | FALSO | Média → N/A | `peer/client.py:327,1196`: `self.historico` completo é necessário caso o peer assuma como host (`Host.from_migration(initial_historico=self.historico)`) e precise atender peers atrasados. | Duplica `R05-10` | — |
| **R05-05** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R05-06** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-04** | FALSO | Média → N/A | `peer/gfx/__init__.py` **não** importa `bench` (alucinação do relatório); `peer/gfx/bench.py` é ferramenta CLI documentada em `docs/UI3D.md` e `docs/UI3D_QA.md`. | — | — |
| **D06-05** | OPINIÃO | Média → Baixa | `testes_manuais/teste_host11.py`, `teste_host12.py`, `teste_peer12.py` são scripts de execução manual em máquinas separadas (`README.md:654-655`). | Duplica `TOP-10`, `T15-02` | NÃO FEITO |
| **D06-06** | FALSO | Média → N/A | `peer/ui.py`: `TerminalUI` já é um renderer puro que consome `GameView` sem duplicar estado de jogo, e o fallback em `peer/gfx/__init__.py` funciona automaticamente. | — | — |
| **R07-03** | CONFIRMADO | Média → Média | `peer/ui.py:233-279` (`GameView.apply_record`) replica lógica de `common/game_logic.aplicar_registro()` e ainda erra direção em movimento de 2 células (boost). | Duplica `TOP-04`, `R18-02` | Pendente (Commit 2.9) |
| **R07-04** | FALSO | Média → N/A | O próprio relatório conclui `"OK, contextos diferentes"`. | — | — |
| **R07-05** | FALSO | Média → N/A | O próprio relatório conclui `"OK, delegam para build_attestation()"`. | — | — |
| **R07-06** | CONFIRMADO | Média → Baixa | `peer/host.py:341-351` (`_enviar`) e `peer/client.py:366-381` (`enviar_para`) duplicam codificação + limite `MAX_UDP_SIZE` + `sendto` + log. | Parte de `V19-02` | Pendente (Commit 2.12) |
| **A08-05** | OPINIÃO | Média → Baixa | `common/integrity.py` (552 linhas) é módulo único coeso listado em `CRITICAL_FILES`; dividir em 3 arquivos não traz ganho prático. | Duplica `V19-05` | NÃO FEITO |
| **A08-06** | CONFIRMADO | Média → Baixa | `peer/election.py:74-112` `estado_do_welcome()` reimplementa construção do dicionário de estado de `common/game_logic.py`. | — | Pendente (Commit 2.9) |
| **A08-07** | FALSO | Média → N/A | O próprio relatório conclui `"OK para servidor simples"`. | — | — |
| **A08-08** | FALSO | Média → N/A | `common/config.py:170` `load_config(argv=None, parser=None)` já recebe `parser` externo e `main.py:32` já usa exatamente esse padrão (`load_config(parser=ap)`). | — | — |
| **E09-06** | FALSO | Média → N/A | `common/integrity.py:460-472` `load_manifest()` não possui o bloco `except (OSError, ValueError)` inventado pelo relatório; exceções originais já propagam sem perda de traceback. | — | — |
| **E09-07** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **E09-08** | PARCIAL | Média → Baixa | `peer/host.py:459-464`: `iseq <= j["iseq"]` é reordenação/duplicata UDP normal (`DEBUG`), mas `iseq < 1`, `ack < 0` ou campos não-inteiros indicam protocolo quebrado ou ataque e devem logar `WARNING` (com rate-limit). | — | Pendente (Commit 2.8) |
| **E09-09** | CONFIRMADO | Média → Média | `peer/client.py:533-544`: `_obter_manifesto_esperado()` levanta `OSError`/`ValueError` se o manifesto estiver ausente ou corrompido, sem captura em `_verificar_welcome_anticheat()`. Tratar retornando falha fechada `HOST_CHEATING`. | — | CORRIGIDO (Commit 2.4) |
| **T10-04** | OPINIÃO | Média → Baixa | `common/game_logic.py:17-21`: estilo/type hints opcionais em globais. | Parte de `M14-18` | NÃO FEITO |
| **T10-05** | OPINIÃO | Média → N/A | `common/config.py`: `pydantic`/`dataclass-wizard` exige dependência externa proibida pela especificação (`README.md:8`). | Duplica `V19-07`, `R18-06` | NÃO FEITO |
| **T10-06** | OPINIÃO | Média → Baixa | `peer/host.py:74-78`: parâmetros nomeados da migração são claros e usados diretamente por `Host.from_migration()` e testes. | — | NÃO FEITO |
| **T10-07** | OPINIÃO | Média → Baixa | `peer/client.py:289-303`: estado armazenado em `Client.__init__()` é explícito e necessário (`self.cfg`, `self.match_start` vão para `Host.from_migration`). | — | NÃO FEITO |
| **G11-03** | FALSO | Média → N/A | Relatório não leu `peer/gfx/bike_asset.py:50-59`; `resolve_asset_paths()` já resolve caminhos relativos a `os.path.abspath(__file__)`, independente do cwd. | — | — |
| **G11-04** | FALSO | Média → N/A | Relatório não leu `peer/gfx/trails.py:1144-1154`; `TrailManager.destroy()` e `_PlayerTrail.destroy()` já existem e são testados contra leaks em `tests/gfx/test_trails.py`. | — | — |
| **G11-05** | FALSO | Média → N/A | Relatório não leu `peer/gfx/camera.py:422-456` e `tests/gfx/test_camera.py`; `cycle_mode()` (`C`) e `next_spectate_target()` (`TAB`) já são testados unitariamente. | — | — |
| **C12-03** | FALSO | Média → N/A | `lobby/server.py:665`: `main()` do lobby já passa `require_attestation=exigir_integridade` (`True` por padrão com anti-cheat ativo); `strict_lobby=False` apenas preserva testes legados de `LobbyServer` sem `code_hash`. | — | — |
| **C12-04** | FALSO | Média → N/A | `common/config.py:178-189`: `config.json` implícito opcional vs `--config` explícito obrigatório é o contrato documentado (`README.md:141`) e testado em `tests/test_config.py:17,35`. | — | — |
| **X13-06** | PARCIAL | Média → Baixa | `common/game_logic.py:161-206`: pads e áreas do Mapa 2.2 hardcoded em Python. | Duplica `A08-03`, `V19-01` | Pendente (Commit 2.11) |
| **X13-07** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **X13-08** | FALSO | Média → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **X13-09** | FALSO | Média → N/A | `common/config.py:147-148`: `for chave in cfg["timeouts"]: _inteiro(cfg, "timeouts." + chave, 1)` **já valida** `hello_retry_ms >= 1`. | — | — |
| **X13-10** | PARCIAL | Média → Baixa | `lobby/server.py:116-130,412-418`: em LAN isolada sem rota para `8.8.8.8`, `descobrir_ip_lan()` retorna `None` e mantém `127.0.0.1` no `MATCH_START`. Adicionar fallback local. | Duplica `N03-13` | CORRIGIDO (Commit 2.5) |
| **M14-04** | PARCIAL | Média → Baixa | `common/game_logic.py:325-504`: `step()` (179 linhas) pode ser decomposto em helpers privados legíveis aproveitando a correção de `B01-02`/`B01-06`. | — | CORRIGIDO (Commit 2.2) |
| **M14-05** | FALSO | Média → N/A | O próprio relatório conclui `"OK, bem particionado"`. | — | — |
| **M14-06** | FALSO | Média → N/A | O próprio relatório conclui `"Bem particionado"`. | — | — |
| **T15-03** | CONFIRMADO | Média → Baixa | `common/integrity.py:525-548`: CLI `_main()` (`--generate`/`--verify`) ainda não possui teste unitário em `tests/`. | — | CORRIGIDO (Commit 2.4) |
| **T15-04** | OPINIÃO | Média → N/A | `peer/host.py:788-815`: retornar chaves extras em `Host.run()` quebraria `tests/test_host_election.py:225` (`assertEqual(res_clis[0], res_host)`). | — | NÃO FEITO |
| **T15-05** | OPINIÃO | Média → N/A | `lobby/server.py`: servidor HTTP `/metrics` Prometheus contraria escopo somente-stdlib TCP/UDP (`README.md:8`). | — | NÃO FEITO |
| **S16-03** | OPINIÃO | Média → N/A | `common/integrity.py:177-246`: `verify_loaded_modules()` já é opcional via `check_loaded` e exigido por `tests/test_anticheat.py:203-217`. | — | NÃO FEITO |
| **S16-04** | PARCIAL | Média → Baixa | `common/game_logic.py`: dados do Mapa 2.2 hardcoded em código. | Duplica `A08-03`, `V19-01` | Pendente (Commit 2.11) |
| **S16-05** | PARCIAL | Média → Baixa | `peer/client.py:930-1162`: extrair `eleger_host()` para `peer/election.py`. | Duplica `M14-02`, `V19-04` | Pendente (Commit 2.13) |
| **I17-03** | OPINIÃO | Média → Baixa | `common/game_logic.py:24` `MAX_TRAIL_LENGTH_MAPA2`: já importada por múltiplos arquivos e testes (`peer/gfx/trails.py`, `peer/gfx/timeline.py`, `peer/ui.py`). | Duplica `M14-14` | NÃO FEITO |
| **I17-04** | CONFIRMADO | Média → Baixa | `peer/client.py:154` (`_inteiro`), `common/anticheat.py:28` (`_is_int`), `common/protocol.py:57` (`_tipo_ok`) e `peer/election.py:14` (`_inteiro`) duplicam validação de inteiro não-booleano. | Duplica `R07-11`, `R07-12`, `T10-03` | Pendente (Commit 2.10) |
| **I17-05** | FALSO | Média → N/A | O próprio relatório conclui `"OK contextos diferentes"`. | — | — |
| **R18-04** | PARCIAL | Média → Baixa | Lógica de eleição espalhada entre `peer/host.py`, `peer/client.py` e `peer/election.py`. | Duplica `R07-13`, `V19-04` | Pendente (Commit 2.13) |
| **R18-05** | OPINIÃO | Média → N/A | `common/integrity.py:32-68`: lista explícita `CRITICAL_FILES`/`CRITICAL_MODULES`/`CRITICAL_FUNCTIONS` é medida intencional de segurança (manifesto estático sem depender de `pyproject.toml`). | — | NÃO FEITO |
| **R18-06** | OPINIÃO | Média → N/A | `common/config.py:43`: requer `dataclass-wizard` (dependência externa). | Duplica `T10-05`, `V19-07` | NÃO FEITO |
| **V19-04** | PARCIAL | Média → Baixa | Completar `peer/election.py` com `HostElectionHandler` e `ClientElectionRunner`. | Consolida `M14-02`, `R07-13`, `R18-04`, `S16-05` | Pendente (Commit 2.13) |
| **V19-05** | OPINIÃO | Média → Baixa | Dividir `common/integrity.py` em subpacote altera `CRITICAL_FILES` sem benefício funcional. | Duplica `A08-05` | NÃO FEITO |
| **V19-06** | PARCIAL | Média → Baixa | Definir `Renderer(Protocol)` em `peer/gfx/__init__.py`. | Duplica `G11-02` | Pendente (Commit 2.13) |
| **Z20-04** | FALSO | Média → N/A | `verify_runtime` vem do config local do cliente (`README.md`, testes de 3D desabilitam em arenas 16x12 quando necessário); desabilitar no próprio cliente não permite trapacear terceiros. | Duplica `S02-04` | — |
| **Z20-05** | PARCIAL | Média → Baixa | `common/game_logic.py:303-322`: `welcome_state()` omite obstáculos/pads/portais em `200x140` por causa do limite UDP de 1200 bytes; incluir `map_hash` no `state` do `WELCOME` detecta divergência de versão de mapa no handshake. | — | Pendente (Commit 2.7) |

---

### 3.5 Achados Baixos do Relatório (141 achados)

| ID | Classificação | Sev. Relatório → Real | Evidência no Código Real | Duplicatas / Observação | Status Fase 2 |
|----|---------------|----------------------|--------------------------|-------------------------|---------------|
| **B01-10** | FALSO | Baixa → N/A | `peer/host.py:301-303`: na migração `len(self.historico)` é igual ao `ack` do vencedor (maior `tick` conhecido), e anunciar maior causaria crash/buraco sem os registros reais. | Duplicado em `Z20-06` | — |
| **B01-11** | FALSO | Baixa → N/A | `common/game_logic.py:347-348,518-568`: `step()` é função pura (`boost_timers = dict(...)`) e não muta `estado`; logo `aplicar_registro()` aplica exatamente 1 decremento e 30 ticks exatos após ajuste de `B01-06`. | — | — |
| **B01-12** | FALSO | Baixa → N/A | `peer/client.py:656`: `"tick_com_buraco"` é contrato testado explicitamente por `tests/test_client_parte6.py:160` (`self.assertEqual(self.cli.descartados.get("tick_com_buraco"), 1)`). | — | — |
| **B01-13** | PARCIAL | Baixa → Baixa | `peer/host.py:341-351,801-816`: em `Host.run()`, `finally` fecha o socket após `_abortar()`, mas `_enviar()` não protege `if self.sock is None: return` caso chamado após fechamento/falha prévia. | — | Pendente (Commit 2.8) |
| **B01-14** | FALSO | Baixa → N/A | O próprio relatório conclui `"já faz. OK... aceitável"`. | — | — |
| **S02-11** | PARCIAL | Baixa → Baixa | `lobby/server.py:509`: `j.pending_start = True` fica sem timeout próprio se o criador continuar mandando `PONG` sem responder `INTEGRITY_PROOF`. | Duplica `Z20-03` | CORRIGIDO (Commit 2.5) |
| **S02-12** | PARCIAL | Baixa → Baixa | `peer/lobby_client.py:169`: `check_loaded=(self.integrity_root is None)` é redundante com a guarda interna de `verify_loaded_modules()`. | Duplica `S02-08`, `Z20-02` | CORRIGIDO (Commit 2.4) |
| **S02-13** | CONFIRMADO | Baixa → Baixa | `main.py:240-248`: `verify_local_code()` falhando apenas loga aviso e imprime no console em vez de bloquear execução com `anticheat.enabled` e `verify_code` ativos. | — | CORRIGIDO (Commit 2.4) |
| **S02-14** | FALSO | Baixa → N/A | `peer/host.py:701-707`, `README.md:180-181`, `tests/test_bugfixes.py:200`: `debug.sim_loss`/`--sim-loss` é requisito explícito do trabalho para testes de rede. | — | — |
| **N03-10** | FALSO | Baixa → N/A | `peer/host.py:687` + `common/config.py:20`: `bind_host="0.0.0.0"` + `--advertise-host` já é o mecanismo documentado no `README.md:176-177,251`. | — | — |
| **N03-11** | FALSO | Baixa → N/A | `common/simnet.py:24,29`: relatório admite não ter lido `simnet.py`; `SimSocket` já suporta `seed`, e torná-la obrigatória quebraria CLI `--sim-loss` e `test_bugfixes.py`. | — | — |
| **N03-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"No cliente, INPUT é pequeno (<200 bytes), OK"` e host já trunca `recs`. | — | — |
| **N03-13** | PARCIAL | Baixa → Baixa | `lobby/server.py:116-130`: `descobrir_ip_lan()` não requer internet (UDP `connect` só consulta roteamento do kernel), mas falha em LAN isolada sem rota padrão. Adicionar fallback via `getaddrinfo(gethostname())`. | Duplica `X13-10` | CORRIGIDO (Commit 2.5) |
| **N03-14** | OPINIÃO | Baixa → N/A | `peer/host.py:272-276`: porta UDP fixa do `MATCH_START` é parte da proteção contra spoofing (`README.md:543`). | — | NÃO FEITO |
| **N03-15** | FALSO | Baixa → N/A | `peer/client.py:369,373,379`: `enviar_para()` **já** chama `log.warning(...)` em todas as falhas de envio. | — | — |
| **N03-16** | OPINIÃO | Baixa → N/A | `common/config.py:29-30`: `lobby_ping_ms`/`lobby_dead_ms` já são configuráveis. | Contradiz `S02-06` | NÃO FEITO |
| **N03-17** | FALSO | Baixa → N/A | `peer/client.py:482-531` e `peer/host.py:360`: antes do `WELCOME`, o cliente está em `handshake()` (regido por `hello_deadline_ms`, não `host_timeout_ms`), e ao enviar `HELLO` o host já marca `presente=True`. | — | — |
| **P04-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"Irrelevante"`. | — | — |
| **P04-10** | PARCIAL | Baixa → Baixa | `common/integrity.py:177-246`: `verify_loaded_modules()` roda repetidamente em `HELLO` retransmitidos. Resolvido pelo cache por `nonce` no `Host`. | Duplica `P04-03` | Pendente (Commit 2.8) |
| **P04-11** | FALSO | Baixa → N/A | Relatório não leu `peer/gfx/`; `fx.py:55-150` (`ParticleSlot`/`__slots__`) e `trails.py:745-895` (`_PlayerTrail`/`RibbonBuilder`) já usam pools pré-alocados (testado em `tests/gfx/test_fx.py`). | — | — |
| **P04-12** | PARCIAL | Baixa → Baixa | `common/game_logic.py:248-253`: `_cell_in_boost_pad()` itera ~50 centros; pré-computar conjunto expandido 3x3 no loader do mapa torna lookup `O(1)`. | Relacionado a `V19-01` | Pendente (Commit 2.11) |
| **P04-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"lookup O(1). OK"`. | — | — |
| **R05-07** | PARCIAL | Baixa → Baixa | `common/simnet.py:43-45`: limitar crescimento máximo dos heaps `_entrada`/`_saida` em `SimSocket`. | — | Pendente (Commit 2.8) |
| **R05-08** | FALSO | Baixa → N/A | `peer/gfx/renderer.py:496-508` e `ui3d.py:238-284` já destroem todos os gerenciadores e `ShowBase`, testado sem vazamento (`docs/VISUAL_OVERHAUL_V2_STATE.md:35`). | — | — |
| **R05-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R05-10** | FALSO | Baixa → N/A | Duplica `R05-04` (`Client.historico` é necessário para migração de host). | Duplica `R05-04` | — |
| **D06-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-08** | CONFIRMADO | Baixa → Baixa | `peer/host.py:18` define `MAX_DATAGRAMA = 1200` duplicando `proto.MAX_UDP_SIZE`. | — | Pendente (Commit 2.10) |
| **D06-09** | CONFIRMADO | Baixa → Baixa | `JANELA = 8` duplicada em `peer/host.py:25` e `peer/client.py:39`. | Duplica `M14-13`, `I17-01` | Pendente (Commit 2.10) |
| **D06-10** | CONFIRMADO | Baixa → Baixa | `DIRECOES` (`peer/client.py:40`), `MOTIVOS` (`peer/client.py:41`) e `VALID_REASONS` (`common/anticheat.py:25`) duplicam constantes de protocolo. | — | Pendente (Commit 2.10) |
| **D06-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-14** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **D06-15** | OPINIÃO | Baixa → N/A | `testes_manuais/gerar_match_start.py` já está documentado no `README.md:653`; mover quebraria o comando documentado. | — | NÃO FEITO |
| **R07-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK, centralizados"`. | — | — |
| **R07-08** | CONFIRMADO | Baixa → Baixa | `peer/host.py:52` (`_proximo_instante`) e `peer/client.py:251` (`proximo_instante`) duplicam exatamente a mesma função. | Duplica `M14-12`, `I17-02` | Pendente (Commit 2.10) |
| **R07-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R07-10** | OPINIÃO | Baixa → N/A | Laços de `Host._fase_rodando` (autoridade com `step()`) e `Client.rodar_partida` (cliente + eleição) são mais simples separados que via herança/`Template Method`. | — | NÃO FEITO |
| **R07-11** | CONFIRMADO | Baixa → Baixa | `common/config.py:111` vs `common/protocol.py:57`: validação de inteiro não-booleano replicada. | Duplica `R07-12`, `T10-03`, `I17-04` | Pendente (Commit 2.10) |
| **R07-12** | CONFIRMADO | Baixa → Baixa | `peer/client.py:154`, `common/anticheat.py:28`, `peer/election.py:14` repetem `isinstance(v, int) and not isinstance(v, bool)`. | Duplica `R07-11`, `I17-04` | Pendente (Commit 2.10) |
| **R07-13** | PARCIAL | Baixa → Baixa | Inicialização/controle de migração e eleição divididos entre `Host`, `Client` e `peer/election.py`. | Duplica `V19-04`, `R18-04` | Pendente (Commit 2.13) |
| **R07-14** | OPINIÃO | Baixa → N/A | `testes_manuais/teste_passo*.py` (12 scripts) são exercícios passo a passo documentados no `README.md:650`. | Duplica `TOP-10`, `T15-02` | NÃO FEITO |
| **A08-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"Bem coeso... OK"`. | — | — |
| **A08-10** | CONFIRMADO | Baixa → Alta | `common/anticheat.py` reimplementa `step()` de `game_logic`. | Duplica `R07-01`, `TOP-07` | CORRIGIDO (Commit 2.3) |
| **A08-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"Coeso... OK"`. | — | — |
| **A08-12** | OPINIÃO | Baixa → N/A | `peer/ui.py` (672 linhas) já separa visualmente classes/funções por seções e preserva imports em `main.py` e `tests/`. | Duplica `V19-09` | NÃO FEITO |
| **A08-13** | OPINIÃO | Baixa → N/A | `main.py:162-185`: `jogar()` instanciar `Host`/`Client` diretamente é simples e legível sem precisar de factory abstrata. | — | NÃO FEITO |
| **A08-14** | OPINIÃO | Baixa → N/A | `run_3d.py` tem **6 linhas** / 164 bytes (relatório confundiu bytes com linhas!) e é script local não rastreado pelo git; não tocar. | Duplica `S16-14` | NÃO FEITO |
| **A08-15** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **A08-16** | FALSO | Baixa → N/A | Nota descritiva sobre `docs/` (`BUG_AUDIT_REPORT.md` avaliado em `Z20-08`). | — | — |
| **E09-10** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK... Não crítico"`. | — | — |
| **E09-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **E09-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **E09-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"Correto (fail-fast)"`. | — | — |
| **E09-14** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **E09-15** | OPINIÃO | Baixa → N/A | Scripts de `testes_manuais/` não fazem parte da suíte automatizada nem do runtime. | — | NÃO FEITO |
| **T10-08** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **T10-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **T10-10** | OPINIÃO | Baixa → Baixa | `lobby/server.py:64`: `__slots__` em `Jogador` é micro-otimização desnecessária para dezenas de conexões (limite 128). | — | NÃO FEITO |
| **T10-11** | OPINIÃO | Baixa → Baixa | `lobby/server.py:92`: `__slots__` em `Sala` é micro-otimização sem impacto real. | — | NÃO FEITO |
| **T10-12** | OPINIÃO | Baixa → Baixa | `peer/host.py:660`: `jog[pid]` é dicionário interno com apenas 7 chaves bem documentadas; risco de quebra desnecessária em testes que acessam `host.jog[pid]["ack"]`. | — | NÃO FEITO |
| **T10-13** | OPINIÃO | Baixa → Baixa | `peer/client.py:121`: dict retornado por `ler_match_start()` é contrato direto de `tests/test_client_parte1.py`. | — | NÃO FEITO |
| **T10-14** | FALSO | Baixa → N/A | Relatório afirma `"não lido"`; `peer/gfx/state.py` define e documenta `BikeState`, `GfxEvent`, `Pose` e `FrameState` como `@dataclass` usados em todo `peer/gfx/`. | — | — |
| **G11-06** | FALSO | Baixa → N/A | `peer/gfx/hud.py:889,1022`: já evita reuploads desnecessários (`_last_controls_txt`, `_minimap_last_tick`). | — | — |
| **G11-07** | FALSO | Baixa → N/A | `peer/gfx/bikes.py` e `tests/gfx/test_bikes.py` já testam recoloração dinâmica por jogador. | — | — |
| **G11-08** | FALSO | Baixa → N/A | `peer/gfx/scene.py` e `tests/gfx/test_scene.py` já testam `Mapa 2.2` `200x140` e performance em `docs/VISUAL_OVERHAUL_V2_STATE.md`. | — | — |
| **G11-09** | FALSO | Baixa → N/A | `peer/gfx/motion.py` e `tests/gfx/test_motion.py` validam interpolação suave por ciclo. | — | — |
| **G11-10** | FALSO | Baixa → N/A | `peer/gfx/bridge.py:96-320` usa `multiprocessing.Pipe` + `threading.Condition`/`Lock` em `BridgeParent`, já testado em `tests/gfx/test_ui3d.py`. | — | — |
| **G11-11** | FALSO | Baixa → N/A | `peer/gfx/inputmap.py:16-50` e `tests/gfx/test_inputmap.py` validam `WASD` e setas em `OVERVIEW` e `CHASE`. | — | — |
| **G11-12** | FALSO | Baixa → N/A | `peer/ui.py:354-514` já implementa `poll_input()` com `nodelay(True)` e `erase()`+`refresh()` (sem `clear()` piscando). | — | — |
| **C12-05** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **C12-06** | FALSO | Baixa → N/A | `.gitignore` já ignora `logs/`, `__pycache__/`, `.venv/`, `config.json` e mantém `integrity_manifest.json` versionado. | — | — |
| **C12-07** | OPINIÃO | Baixa → N/A | `README.md:265` documenta intencionalmente `filemode="w"` por execução para relatórios de cenários. | Duplica `C12-08`, `C12-09` | NÃO FEITO |
| **C12-08** | OPINIÃO | Baixa → N/A | `lobby/server.py:650` sobrescrita/append padrão é escolha do projeto. | Duplica `C12-07` | NÃO FEITO |
| **C12-09** | OPINIÃO | Baixa → N/A | `peer/host.py:44`: `filemode="w"` é intencional e testado em `tests/test_bugfixes.py:223`. | Duplica `C12-07` | NÃO FEITO |
| **C12-10** | OPINIÃO | Baixa → N/A | Scripts de deploy/Docker/systemd são preferência de infraestrutura fora do escopo do projeto acadêmico. | Duplica `V19-12` | NÃO FEITO |
| **X13-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK criptograficamente"`. | — | — |
| **X13-12** | FALSO | Baixa → N/A | `peer/ui.py:362-380`: `poll_input()` só reage a `QUIT_KEYS` e `KEYMAP` (ignora `KEY_RESIZE`) e `wait_key()` explícita `if k not in (-1, getattr(curses, "KEY_RESIZE", -2)):`. | — | — |
| **X13-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **X13-14** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **X13-15** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK (design: quem caiu não volta)"` (contradizendo `B01-04`). | — | — |
| **X13-16** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **X13-17** | FALSO | Baixa → N/A | `common/config.py:147-148` **já** valida todos os campos de `cfg["timeouts"]` (inclusive `election_timeout_ms`, `peer_timeout_ms`, `host_timeout_ms`) com mínimo `1`. | — | — |
| **M14-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **M14-08** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **M14-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **M14-10** | OPINIÃO | Baixa → N/A | `mv`, `el`, `rec` são chaves públicas do protocolo JSON (`README.md:423-437`). | — | NÃO FEITO |
| **M14-11** | OPINIÃO | Baixa → N/A | Projeto acadêmico brasileiro com comentários em PT; reescrever comentários viola preservação de documentação. | Duplica `I17-06`, `I17-07` | NÃO FEITO |
| **M14-12** | CONFIRMADO | Baixa → Baixa | `_proximo_instante` vs `proximo_instante` duplicados entre `host.py` e `client.py`. | Duplica `R07-08`, `I17-02` | Pendente (Commit 2.10) |
| **M14-13** | CONFIRMADO | Baixa → Baixa | `JANELA = 8` duplicada entre `host.py` e `client.py`. | Duplica `D06-09`, `I17-01` | Pendente (Commit 2.10) |
| **M14-14** | OPINIÃO | Baixa → N/A | Renomear `MAX_TRAIL_LENGTH_MAPA2` quebraria imports de testes/módulos sem ganho funcional. | Duplica `I17-03` | NÃO FEITO |
| **M14-15** | FALSO | Baixa → N/A | `*_preview.py` são ferramentas reais e testadas (`D06-01`, `D06-03`), não código morto. | Duplica `D06-01..03` | — |
| **M14-16** | OPINIÃO | Baixa → N/A | Nomenclatura de `testes_manuais/` está documentada no `README.md:650`. | Duplica `I17-08` | NÃO FEITO |
| **M14-17** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **M14-18** | OPINIÃO | Baixa → N/A | Anotações de tipo em 100% do legado Python sem `mypy` configurado é apenas preferência estilística. | Duplica `I17-15` | NÃO FEITO |
| **T15-06** | PARCIAL | Baixa → Baixa | `peer/client.py:305`: `self.descartados` é registrado só internamente. Logar resumo em `log.info` ao fim de `Client.run()` quando não vazio dá visibilidade sem alterar o contrato do dict de retorno. | — | Pendente (Commit 2.8) |
| **T15-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **T15-08** | PARCIAL | Baixa → Baixa | Relatório afirma falsamente que `tests/test_game_logic.py` existe (`ls tests/` mostra que só existe `testes_manuais/teste_game_logic.py`). Criar `tests/test_game_logic.py` na suíte automatizada oficial. | — | CORRIGIDO (Commit 2.2) |
| **T15-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"` (`tests/test_protocol.py`). | — | — |
| **T15-10** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"` (`tests/test_config.py`). | — | — |
| **T15-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"` (`tests/test_anticheat.py`). | — | — |
| **T15-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"` (`tests/gfx/`). | — | — |
| **T15-13** | OPINIÃO | Baixa → N/A | Migração de `unittest` (stdlib) para `pytest` adicionaria dependência externa sem benefício sobre a suíte funcional. | Duplica `V19-10` | NÃO FEITO |
| **T15-14** | OPINIÃO | Baixa → N/A | `pytest-cov` é preferência de ferramenta externa. | Duplica `V19-10` | NÃO FEITO |
| **T15-15** | OPINIÃO | Baixa → N/A | `scripts/render_visual_qa.py` é ferramenta manual de QA visual com geração de imagens pesadas em `tmp/`, não teste unitário rápido. | — | NÃO FEITO |
| **S16-06** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK, necessidade real"`. | — | — |
| **S16-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **S16-08** | FALSO | Baixa → N/A | O próprio relatório conclui `"Boa prática"`. | — | — |
| **S16-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"Opção válida"`. | — | — |
| **S16-10** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **S16-11** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **S16-12** | OPINIÃO | Baixa → N/A | Duplicata de `T15-02` (`testes_manuais/`). | Duplica `T15-02` | NÃO FEITO |
| **S16-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **S16-14** | OPINIÃO | Baixa → N/A | `run_3d.py` tem 6 linhas e não é rastreado no Git. | Duplica `A08-14` | NÃO FEITO |
| **I17-06** | OPINIÃO | Baixa → N/A | Idioma dos comentários em PT/EN. | Duplica `M14-11` | NÃO FEITO |
| **I17-07** | OPINIÃO | Baixa → N/A | Idioma das docstrings. | Duplica `M14-11` | NÃO FEITO |
| **I17-08** | OPINIÃO | Baixa → N/A | Nomes PT/EN em `tests/` vs `testes_manuais/`; renomear arquivos quebraria comandos do `README.md`. | Duplica `M14-16` | NÃO FEITO |
| **I17-09** | OPINIÃO | Baixa → N/A | O próprio relatório conclui `"Atual OK"`. | — | NÃO FEITO |
| **I17-10** | OPINIÃO | Baixa → N/A | `criar_ui`/`configurar_ui` são API pública testada em `tests/gfx/test_ui3d.py`. | — | NÃO FEITO |
| **I17-11** | OPINIÃO | Baixa → N/A | Renomear `Jogador`/`Sala` em `lobby/server.py` é estética pura. | — | NÃO FEITO |
| **I17-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **I17-13** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **I17-14** | OPINIÃO | Baixa → N/A | Renomear funções internas do `main.py` para inglês é estética pura. | — | NÃO FEITO |
| **I17-15** | OPINIÃO | Baixa → N/A | Type hints abrangentes opcionais. | Duplica `M14-18` | NÃO FEITO |
| **R18-07** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R18-08** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R18-09** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R18-10** | OPINIÃO | Baixa → N/A | Gerador automático de docs (`gen_protocol_docs.py`) seria over-engineering para README acadêmico. | Duplica `V19-11` | NÃO FEITO |
| **R18-11** | PARCIAL | Baixa → Baixa | Dados do Mapa 2.2 em Python vs JSON. | Duplica `A08-03`, `V19-01` | Pendente (Commit 2.11) |
| **R18-12** | FALSO | Baixa → N/A | O próprio relatório conclui `"OK"`. | — | — |
| **R18-13** | CONFIRMADO | Baixa → Baixa | `TIPOS_DO_HOST` em `peer/client.py:42` deveria ficar centralizado em `common/protocol.py` (`HOST_TO_PEER_TYPES`). | — | Pendente (Commit 2.10) |
| **V19-07** | OPINIÃO | Baixa → N/A | `pydantic-settings` adiciona dependência externa pesada contra requisito `stdlib` (`README.md:8`). | Duplica `T10-05`, `R18-06` | NÃO FEITO |
| **V19-08** | OPINIÃO | Baixa → N/A | `lobby/server.py` (678 linhas) já é coeso e simples (`A08-07`). | — | NÃO FEITO |
| **V19-09** | OPINIÃO | Baixa → N/A | Split de `peer/ui.py` quebraria imports de testes existentes sem benefício funcional. | Duplica `A08-12` | NÃO FEITO |
| **V19-10** | OPINIÃO | Baixa → N/A | Migração `unittest` → `pytest` / `pytest-asyncio` (projeto não usa `asyncio`!). | Duplica `T15-13`, `T15-14` | NÃO FEITO |
| **V19-11** | OPINIÃO | Baixa → N/A | Gerador de docs para README. | Duplica `R18-10` | NÃO FEITO |
| **V19-12** | OPINIÃO | Baixa → N/A | Scripts de deploy e Docker/docker-compose. | Duplica `C12-10` | NÃO FEITO |
| **Z20-06** | FALSO | Baixa → N/A | Duplicata explícita de `B01-10`. | Duplica `B01-10` | — |
| **Z20-07** | FALSO | Baixa → N/A | `peer/client.py:834-845`: novo host inicia `j["iseq"] = 0`, logo `self.iseq > 0` do cliente já é aceito normalmente; resetar `self.ack` causaria perda ou reaplicação indevida de ciclos. | — | — |
| **Z20-08** | CONFIRMADO | Baixa → Baixa | `docs/BUG_AUDIT_REPORT.md` não havia sido comparado; comparação concluída na Seção 2.2 (36/37 mantidos, 1 regressão em `common/config.py`). | — | Concluído nesta Fase 1 |

---

### 3.6 Contagem Consolidada da Fase 1

#### Contagem sobre os **276 achados numerados** (`B01-01`..`Z20-08`):
- **CONFIRMADO:** 29
- **PARCIAL:** 54
- **FALSO:** 132
- **OPINIÃO:** 61
- **NÃO VERIFICÁVEL:** 0
- **Total verificado:** **276** (100% dos achados das 20 tabelas de agentes)

#### Contagem sobre os **10 itens do TOP 10** (`TOP-01`..`TOP-10`):
- **CONFIRMADO:** 1 (`TOP-07`)
- **PARCIAL:** 5 (`TOP-01`, `TOP-02`, `TOP-04`, `TOP-05`, `TOP-08`)
- **FALSO:** 3 (`TOP-03`, `TOP-06`, `TOP-09`)
- **OPINIÃO:** 1 (`TOP-10`)
- **Total TOP 10:** **10**

#### Severidade real reavaliada dos 83 achados numerados reais (`CONFIRMADO` + `PARCIAL`):
- **Crítica:** 0 (nenhum dos 19 itens marcados como "Crítica" pelo relatório manteve severidade Crítica após inspeção do código)
- **Alta:** 11 (`S02-01`, `S02-02`, `S02-09`, `X13-01`, `C12-02`, mais 6 entradas sobre o mesmo bug `R07-01`/`R18-01`/`M14-03`/`S16-01`/`V19-03`/`A08-10`)
- **Média:** 10 (`N03-01`, `R05-01`, `Z20-01`, `S02-05`, `P04-03`, `R18-02`, `B01-06`, `S02-10`, `R07-03`, `E09-09`)
- **Baixa:** 62

> **Conclusão honesta da Fase 1:** De **276 achados** nas tabelas, **193 (69,9%) são FALSO ou OPINIÃO** (muitos marcados como `"OK"` ou `"Irrelevante"` pelo próprio relatório só para inflar a contagem, ou baseados em arquivos marcados como `"não lido"` / números de linha inexatos). Dos **83 achados reais (`CONFIRMADO` + `PARCIAL`)**, há forte duplicação entre agentes (concentrada principalmente em assinatura UDP/eleição, `RuntimeAntiCheat`, regressão `lobby.game` no config, `GameView.apply_record()`, extração de módulos de `host.py`/`client.py`/`game_logic.py` e centralização de constantes).

---

## 4. Bugs Novos Encontrados Durante a Verificação (Não Listados no Relatório)

1. **`NEW-01` (Alta) — Regressão `KeyError: 'game'` em `common/config.py` / `LobbyServer.__init__()`:**
   Commit `6a6b0d38` removeu `"game": {"width": 200, "height": 140, "tick_ms": 100}` de `DEFAULTS["lobby"]` e sua validação em `common/config.py:13-16,128-131`, enquanto `lobby/server.py:136` continua executando `self.game = dict(cfg["lobby"]["game"])` e `tests/` dependem disso — quebrando `LobbyServer` com `KeyError` e gerando **34 `ERROR`** na suíte.
2. **`NEW-02` (Média) — `GameView.apply_record()` e `Timeline._activate_record()` perdem direção em curvas com boost [CORRIGIDO]:**
   Em `peer/ui.py:238-245` e `peer/gfx/timeline.py:297-299`, a dedução de direção olha apenas passos unitários `(±1, 0)` / `(0, ±1)`, falhando silenciosamente ao atualizar `dirs[pid]` / `bike.dir` quando uma moto com boost ativo avança 2 células no ciclo (`(±2, 0)` / `(0, ±2)`).
3. **`NEW-03` (Média) — Ponte 3D (`peer/gfx/bridge.py` + `peer/gfx/timeline.py`) descarta `portals_used` e `boosts_activated` [CORRIGIDO]:**
   `bridge.py:make_record()` (linhas 37-47) e `timeline.py:push_record()` (linhas 198-203) copiam apenas `n`, `mv`, `el`, `end`, descartando `portals_used` e `boosts_activated` antes de `Timeline._activate_record()` (linhas 279-285) lê-los — impedindo o corte limpo do rastro 3D em teleporte por portal.
4. **`NEW-04` (Baixa) — 3 bugs nos testes de `tests/test_anticheat.py` após migração para Mapa 2.2 [CORRIGIDO (Commit 2.3)]:**
   Linha 611 (`test_detecta_atravessar_parede_sem_morrer` morre por colisão nos pilares de `pid 1`/`2` antes do ciclo 70), linha 649 (`enumerate(seq[:3], 1)` desempacotando errado tuplas `(n, d)`) e linha 700 (`[1, 155, 70]` invertendo sentido inicial do `pid 1` que olha para `"L"`).

---

## 5. Registro de Execução — Fase 2 (Commits Incrementais)

### Commit 2.1 — `X13-01`, `C12-02`, `S02-10`, `NEW-01` (`common/config.py`, `config.example.json`, `tests/test_config.py`, `integrity_manifest.json`)
- **O que mudou:** Restaurado `"game": {"width": 200, "height": 140, "tick_ms": 100}` em `DEFAULTS["lobby"]` e as validações de faixa (`width >= 5`, `height >= 5`, `tick_ms >= 10`) + verificação de existência de `anticheat.manifest_path` em `common/config.py:validar()`. Atualizado `config.example.json` para os defaults do Mapa 2.2 (`200x140`) e adicionados 3 testes em `tests/test_config.py`.
- **Por quê:** Corrigir a regressão `KeyError: 'game'` que quebrava o `LobbyServer` e 34 testes da suíte, e falhar cedo se `--manifest` apontar para arquivo inexistente.
- **Risco de regressão:** Baixo. Configs `config.json` sem a chave `lobby.game` herdam os defaults automaticamente via `_mesclar()`. Suíte após commit: `392` testes executados (`388` passam, apenas as 4 falhas pré-existentes de `test_anticheat.py`, 0 erros).

### Commit 2.2 — `B01-02`, `B01-06`, `M14-04`, `T15-08` (`common/game_logic.py`, `tests/test_game_logic.py`, `integrity_manifest.json`)
- **O que mudou:** Decomposto `step()` em helpers puros (`_avaliar_celula_estatica`, `_calcular_alvos_ciclo`, `_avaliar_colisoes_estaticas`, `_processar_portais_e_boosts`), reordenada a checagem da célula intermediária do boost antes da final, e lidos `boost_timers`/`portal_cooldowns` do início do ciclo antes do decremento em `aplicar_registro()`. Criada a suíte automatizada `tests/test_game_logic.py` (8 testes).
- **Por quê:** Garantir que obstáculos intermediários prevaleçam sobre obstáculos posteriores no boost e que boost dure exatamente 30 ciclos (e cooldown de portal 20 ciclos).
- **Risco de regressão:** Baixo na lógica oficial; evidenciou a divergência pré-existente em `RuntimeAntiCheat.verify_record()` (que será unificado com `step()` no Commit 2.3). Suíte após commit: `400` testes executados (`396` passam, mesmas 4 falhas em `test_anticheat.py`, 0 erros).

### Commit 2.3 — `TOP-07`, `R07-01`, `P04-01`, `R18-01`, `M14-03`, `S16-01`, `V19-03`, `A08-10`, `NEW-04` (`common/game_logic.py`, `common/anticheat.py`, `tests/test_anticheat.py`, `integrity_manifest.json`)
- **O que mudou:** Adicionadas `inferir_direcao_movimento()`, `reconstruir_estado_welcome()` e `avaliar_celula_estatica()` em `common/game_logic.py`; refatorado `RuntimeAntiCheat` em `common/anticheat.py` para manter `self._estado` via `_sync_refs()`, decompor `verify_record()` em helpers pequenos, validar `portals_used`/`boosts_activated` e transição oficial via `game_logic.step()` + `aplicar_registro()` (removendo `cells[cell] = -1`), e impor `MAX_AUDIT_PLAYERS = 4`. Corrigidos os 3 bugs de teste em `tests/test_anticheat.py` e adicionados testes para `MAX_AUDIT_PLAYERS`, pilares, boost 2x e portais no Mapa 2.2.
- **Por quê:** Eliminar divergências estruturais entre o auditor e as regras oficiais do motor, fechar brechas de falsificação em portais/boosts e evitar explosão combinatória acima de 4 jogadores.
- **Risco de regressão:** Baixo; aliases diretos (`self.heads`, `self.cells`, etc.) continuam apontando para `self._estado` para compatibilidade de leitura/mutação em testes. Suíte completa após commit: `402` testes executados, `OK` (0 falhas, 0 erros).

### Commit 2.4 — `Z20-01`, `Z20-02`, `S02-08`, `E09-09`, `T15-03`, `S02-12`, `S02-13` (`common/integrity.py`, `main.py`, `peer/client.py`, `peer/host.py`, `peer/lobby_client.py`, `tests/test_integrity_cli.py`, `integrity_manifest.json`)
- **O que mudou:** `get_expected_manifest()` passou a falhar fechado (`FileNotFoundError`) sem fallback para hashes locais; `main.py` encerra com código `1` se `verify_local_code()` falhar ou o manifesto estiver ausente/inválido; `Client._verificar_welcome_anticheat()` captura `OSError`/`ValueError` retornando `HOST_CHEATING` (`MANIFEST_INVALID`); removidas condições redundantes `self._integrity_root is None` em `Host` e `LobbyClient`; adicionados 5 testes em `tests/test_integrity_cli.py`.
- **Por quê:** Eliminar bypasses silenciosos por ausência ou corrupção do manifesto oficial e cobrir a CLI de integridade com testes automatizados.
- **Risco de regressão:** Baixo; `integrity_manifest.json` regenerado e verificado. Suíte completa após commit: `407` testes executados, `OK` (0 falhas, 0 erros).

### Commit `NEW-02`, `NEW-03` (`peer/gfx/bridge.py`, `peer/gfx/timeline.py`, `peer/ui.py`, `tests/gfx/test_timeline.py`)
- **O que mudou:** `bridge.make_record()` e `Timeline.push_record()` passaram a preservar `portals_used` e `boosts_activated`; `GameView.apply_record()` e `Timeline._activate_record()` passaram a usar `inferir_direcao_movimento(..., allow_boost=True)`. Adicionados 2 testes em `tests/gfx/test_timeline.py`.
- **Por quê:** Garantir corte limpo do rastro 3D em portais, gatilhos de boost na timeline e atualização correta da direção em curvas com boost 2x.
- **Risco de regressão:** Baixo; `tests/gfx/test_timeline.py` e `tests/gfx/test_ui3d.py` (`28 passed`).

### Commit 2.5 — `R05-01`, `S02-05`, `S02-11`, `Z20-03`, `X13-10`, `N03-13` (`lobby/server.py`, `tests/test_lobby.py`)
- **O que mudou:** Adicionado limite `MAX_CLIENTES = 128` em `LobbyServer._aceitar()`; rejeição de `udp_host` multicast/broadcast/link-local/reservado ou IP público anunciado por cliente em rede privada/loopback; timeout dedicado (`INTEGRITY_TIMEOUT_S = 10.0`) para `pending_start` em `_verificar_vida()`; fallback via `socket.getaddrinfo(socket.gethostname(), ...)` em `descobrir_ip_lan()`. Adicionados 4 testes em `tests/test_lobby.py`.
- **Por quê:** Prevenir exaustão de file descriptors no lobby, spoofing de `udp_host` inválido/WAN, travamento de sala por `pending_start` sem resposta e falha de descoberta de IP em LAN isolada.
- **Risco de regressão:** Baixo; `tests/test_lobby.py` (`21 passed`).
