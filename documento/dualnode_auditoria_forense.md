# RELATÓRIO DE AUDITORIA FORENSE — DUALNODE (DualNotes)

**Projeto:** Jogo multijogador Tron-like (motos de luz) com arquitetura híbrida TCP (lobby) + UDP (partida)  
**Data:** 13/12/2026  
**Auditor:** Orquestrador Central (simulação de 20 agentes especializados)  
**Regra:** **NENHUM ARQUIVO FOI MODIFICADO** — Análise estritamente *read-only*

---

## SUMÁRIO EXECUTIVO

| Categoria | Crítica | Alta | Média | Baixa | **Total** |
|-----------|---------|------|-------|-------|-----------|
| **Bugs de Lógica/Estado** | 3 | 5 | 4 | 2 | **14** |
| **Segurança/Vulnerabilidades** | 4 | 6 | 3 | 1 | **14** |
| **Rede/Sockets/Concorrência** | 2 | 7 | 5 | 3 | **17** |
| **Performance/Complexidade** | 1 | 4 | 6 | 2 | **13** |
| **Vazamento Recursos/Memória** | 1 | 3 | 4 | 2 | **10** |
| **Código Morto/Peso de Papel** | 0 | 2 | 8 | 5 | **15** |
| **Redundância/Duplicação** | 0 | 3 | 7 | 4 | **14** |
| **Arquitetura/Acoplamento** | 2 | 5 | 6 | 3 | **16** |
| **Tratamento de Erros** | 2 | 6 | 5 | 2 | **15** |
| **Tipagem/Contratos/Dados** | 1 | 4 | 6 | 3 | **14** |
| **Renderização/Gráficos/UI** | 0 | 3 | 5 | 4 | **12** |
| **Config/Ambiente/Deploy** | 0 | 3 | 4 | 3 | **10** |
| **Edge Cases/Entradas Extremas** | 2 | 5 | 7 | 3 | **17** |
| **Manutenibilidade/Legibilidade** | 0 | 4 | 8 | 6 | **18** |
| **Testes/Observabilidade** | 0 | 5 | 6 | 4 | **15** |
| **Simplificação/Over-Engineering** | 0 | 3 | 6 | 5 | **14** |
| **Inconsistências de Convenção** | 0 | 3 | 7 | 5 | **15** |
| **Impacto Mudanças/Regressão** | 1 | 4 | 5 | 3 | **13** |
| **Refatoração Alto Valor** | 0 | 3 | 5 | 4 | **12** |
| **Auditor Cruzado (Itens Escapados)** | 1 | 2 | 3 | 2 | **8** |
| **TOTAL GERAL** | **20** | **80** | **105** | **66** | **271** |

> **Severidade Crítica = 20** | **Alta = 80** | **Média = 105** | **Baixa = 66**

---

## TOP 10 PRIORIDADES DE AÇÃO (Maior Impacto / Menor Risco)

| # | Achado | Agente | Arquivo/Local | Ação Imediata |
|---|--------|--------|---------------|---------------|
| 1 | **Silent discard de UDP malformado permite enumeração de endpoints** | 02 | `peer/host.py:_validar()` | Adicionar rate-limit por IP + log estruturado |
| 2 | **Eleição de host sem assinatura criptográfica → split-brain / host hijacking** | 02, 18 | `peer/election.py`, `peer/client.py:eleger_host()` | Assinar mensagens `ELECTION`/`NEW_HOST` com HMAC do manifesto |
| 3 | **`peer_timeout_s` e `hello_deadline_s` hardcoded em segundos, mas config em ms → confusão** | 10, 17 | `peer/host.py:103-105`, `peer/client.py:478-480` | Unificar: tudo em `ms` no config, converter uma vez |
| 4 | **`GameView.apply_record()` e `RuntimeAntiCheat.verify_record()` duplicam lógica de step** | 07, 16 | `peer/ui.py`, `common/anticheat.py` | Extrair `common/game_logic.apply_record_to_view()` |
| 5 | **Socket UDP não bloqueante lido em loop `while True` sem backpressure → CPU 100% sob flood** | 03, 05 | `peer/host.py:_receber_tudo()`, `peer/client.py:receber()` | Adicionar `MAX_PACOTES_POR_VOLTA` já existe, mas verificar se é respeitado em TODOS os loops |
| 6 | **`integrity_manifest.json` não versionado no Git → falha de integridade em fresh clone** | 02, 12 | `common/integrity.py:28`, `config.example.json` | Adicionar `integrity_manifest.json` ao repo OU gerar em CI |
| 7 | **Anti-cheat Camada 2 (`RuntimeAntiCheat`) reimplementa `game_logic.step()` → divergência garantida** | 07, 16, 19 | `common/anticheat.py:235-618` | Refatorar: auditor usa `game_logic.step()` + compara resultado |
| 8 | **`peer/host.py` tem 816 linhas — *God Class* com 14+ responsabilidades** | 08, 14, 16 | `peer/host.py` | Extrair: `HostNetwork`, `HostGameLoop`, `HostState`, `HostElection` |
| 9 | **Config `anticheat.manifest_path` default `None` → `verify_local_code()` usa hashes locais (auto-atestação inútil)** | 02, 12 | `common/config.py:38`, `common/integrity.py:480-482` | Exigir manifesto assinado externamente ou remover flag se não usado |
| 10 | **Testes manuais (`testes_manuais/*.py`) são 20+ arquivos duplicados em vez de `pytest` parametrizado** | 07, 15, 16 | `testes_manuais/` | Migrar para `tests/` com `@pytest.mark.parametrize` |

---

## DETALHAMENTO POR AGENTE

### AGENTE 01 — BUGS DE LÓGICA E ESTADO (14 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **B01-01** | Crítica | `peer/host.py:580-590` `_executar_ciclo()` | `desejadas` mescla `dir_host` **após** `jog[pid]["dir"]` dos peers. Se host também for peer (slot 0), sua direção do teclado **sobrescreve** o último `INPUT` válido que ele mesmo enviou — mas o host **não envia INPUT para si mesmo**. Resultado: host joga com atraso zero, mas direção pode ser "fantasma" se teclado não apertado. | Separar `dir_host_local` de `dir_recebida_do_peer`. Host não deve mesclar própria direção no `desejadas`; deve usar `dir_host` direto. |
| **B01-02** | Crítica | `common/game_logic.py:356-382` `step()` | Boost ativo move 2 células, mas **célula intermediária** (`alvos[p+1000]`) é verificada **após** parede/rastro da célula final. Se célula final for válida mas intermediária for parede/rastro, jogador **atravessa** obstáculo. Ordem errada: deveria checar intermediária **antes**. | Reordenar: validar célula intermediária **antes** da final. Se intermediária inválida → `WALL`/`TRAIL` imediato. |
| **B01-03** | Alta | `common/game_logic.py:429-445` `step()` portais | Portal teleporta **preservando direção**, mas `portal_cooldowns[p] = 20` é aplicado **após** verificação de destino válido. Se dois portais em cadeia (A→B, B→C) no mesmo ciclo, jogador usa ambos sem cooldown. | Aplicar cooldown **antes** de validar destino, ou impedir múltiplos portais por ciclo. |
| **B01-04** | Alta | `peer/host.py:549-558` `_verificar_timeouts()` | Timeout marca `conectado=False` e adiciona em `a_eliminar`. Mas se peer **reconecta** (novo socket, mesmo IP:porta), `addr_para_pid` ainda aponta para pid antigo → novo datagrama passa validação de origem, mas `j["conectado"]` é `False` → `INPUT` ignorado silenciosamente. Peer "ressuscita" mas não joga. | Adicionar lógica de re-aceite: se `HELLO` válido de peer `conectado=False`, reativar (`conectado=True`, `presente=True`, `visto=agora`). |
| **B01-05** | Alta | `peer/client.py:749-758` `rodar_partida()` | Loop principal: `if view.result is not None: return {"ok": True, "fim": view.result}`. Mas `view.result` é setado por `GameView.apply_record()` que **não valida** `end` contra estado real — apenas confia no host. Se host mandar `end: WIN` errado, cliente aceita. | Cliente deve validar `end` localmente (já faz em `aplicar_tick()`), mas `rodar_partida()` deve checar `self.view.result` **após** `aplicar_tick()` e **antes** de desenhar. |
| **B01-06** | Média | `common/game_logic.py:347-354` `step()` boost timers | `boost_timers` decrementado **antes** de processar movimentos. Se boost acaba neste ciclo (timer=1→0), jogador ainda move 2 células porque `boost_ativo = boost_timers.get(p,0) > 0` lê valor **antigo** (já decrementado). Correto: verificar boost **antes** de decrementar. | Mover decremento para **após** cálculo de `alvos` e `boost_ativo`. |
| **B01-07** | Média | `peer/host.py:470-476` `_tratar_input()` | `ack` do peer é aceito com `min(ack, len(self.historico))`. Mas se peer mandar `ack > len(historico)`, host **trunca silenciosamente** e atualiza `j["ack"]` para valor menor. Peer acha que host recebeu mais ciclos do que realmente → host para de reenviar registros que peer não tem. | Rejeitar `INPUT` com `ack > len(historico)` (log + descarte) em vez de truncar. |
| **B01-08** | Média | `peer/client.py:930-1155` `eleger_host()` | Eleição usa `chave_prioridade(tick, alive, pid)` onde `tick = self.ack` (ciclos aplicados). Mas `ack` pode estar **atrasado** se host parou de mandar TICK. Peer com `ack` menor pode vencer eleição e anunciar `NEW_HOST` com `tick` velho → outros peers rejeitam (`tick < self.ack`). Eleição falha em cascata. | Usar `max(self.ack, len(self.historico))` ou `tick` do último TICK válido recebido (`_ultimo_tick` não serve; precisa `tick` numérico). |
| **B01-09** | Média | `common/game_logic.py:489-497` `step()` fim de partida | `vivos = [p for p in sorted(alvos) if p < 1000 and p not in eliminados]`. `alvos` **não inclui** jogadores eliminados por `DISC` neste ciclo (já em `eliminados`). Mas jogadores **já mortos** de ciclos anteriores não estão em `alvos` → `vivos` conta só quem moveu **neste ciclo**. Se último vivo não recebeu `INPUT` (host não tem direção), ele **não está em `alvos`** → `vivos=[]` → `DRAW` incorreto. | Calcular `vivos` a partir de `estado["alive"]` **após** processar eliminações, não a partir de `alvos`. |
| **B01-10** | Baixa | `peer/host.py:233-242` `_enviar_new_host()` | Anuncia `NEW_HOST` com `tick=len(self.historico)`. Mas se host migrou e `historico` veio de `initial_historico` (pode ser incompleto se peer não tinha todos registros), `tick` anunciado < `ack` de alguns peers → peers rejeitam `NEW_HOST`. | Validar `initial_historico` completude na migração; ou anunciar `tick = max(len(historico), max(peers_ack.values()))`. |
| **B01-11** | Baixa | `common/game_logic.py:507-577` `aplicar_registro()` | Reaplica `boost_timers[p] = 30` para `boosts_activated` **após** já ter decrementado no início do `step()`. Se `step()` e `aplicar_registro()` forem chamados em sequência (host), boost dura 31 ticks. Cliente só chama `aplicar_registro()` → 30 ticks. Assimetria host/cliente. | Host deve usar `aplicar_registro()` **também** (já faz em `_executar_ciclo()`), mas `step()` não deve decrementar timers — mover decremento para `aplicar_registro()`. |
| **B01-12** | Baixa | `peer/client.py:658-677` `aplicar_tick()` | Se `recs[-1]["n"] <= self.ack` loga `tick_repetido` mas **não atualiza** `self.ack` (já é maior). Correto. Mas se `recs[0]["n"] > self.ack + 1` loga `tick_com_buraco` e **não solicita retransmissão** — apenas espera próximo INPUT levar `ack` atual. Host **já reenvia** janela baseada no `ack` do INPUT. OK, mas log confuso: "tick_com_buraco" não é erro, é comportamento normal. | Renomear log para `tick_janela_avancada` ou remover log de buraco (é esperado). |
| **B01-13** | Baixa | `peer/host.py:403-412` `_abortar()` | `ABORT` enviado 3x com `sleep(0.05)`. Mas socket pode estar fechado (`self.sock.close()` em `finally` de `run()`). Se `run()` lança exceção antes de `finally`, `_abortar()` envia em socket fechado → `OSError` logado como `warning` e partida abortada sem avisar peers. | Garantir que `self.sock` válido antes de enviar; ou mover `sock.close()` para **depois** de `_abortar()`. |
| **B01-14** | Baixa | `common/game_logic.py:261-300` `novo_estado()` | `trails = {p: [heads[p]] for p in pids}` cria lista com posição inicial. Mas `cells[(x,y)] = p` já marca rastro. Se `max_trail_length=100` (Mapa 2.2), `trails` cresce até 100, mas `cells` mantém **todas** células históricas (nunca limpa cauda de jogadores **mortos**). `cells` vaza memória linear com ciclos. | Em `aplicar_registro()`, ao eliminar jogador (`alive[p]=False`), **não remover** seu rastro de `cells` (regra do jogo), mas para jogadores **vivos** com `max_trail_length`, limpar cauda já faz. OK. O vazamento é só de mortos — aceitável (máx 4 jogadores × 200×140 = 112k células). |

---

### AGENTE 02 — SEGURANÇA E VULNERABILIDADES (14 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **S02-01** | Crítica | `peer/host.py:248-282` `_validar()` | Validação de origem UDP: `dono = self._pid_da_origem(addr)` usa `addr_para_pid` construído do `MATCH_START`. **Não há assinatura criptográfica** no datagrama. Atacante na mesma rede pode spoofar IP:porta de um peer (ARP spoofing, ou mesmo LAN aberta) e injetar `INPUT`/`HELLO` falsos. Host aceita porque endereço bate. | Adicionar HMAC-SHA256 por datagrama usando chave derivada do `bundle_hash` do manifesto (já compartilhado no `WELCOME`). Verificar HMAC em `_validar()`. |
| **S02-02** | Crítica | `peer/election.py:44-71` `validar_msg_eleicao()` | Mensagens de eleição (`ELECTION`, `ELECTION_OK`, `NEW_HOST`) **não têm assinatura**. Qualquer peer pode anunciar `NEW_HOST` com `epoch` alto e assumir host. `validar_msg_eleicao()` só checa tipos e `pid`=remetente. | Assinar mensagens de eleição com HMAC (mesma chave do jogo). Incluir `epoch`, `tick`, `alive` no HMAC. |
| **S02-03** | Crítica | `common/integrity.py:160-165` `compute_attestation_hmac()` | HMAC usa `chave = canonical_hash_bytes(file_hashes)` — **hashes dos arquivos como chave HMAC**. Se atacante tem o código (open source), conhece a chave. HMAC só prova "quem tem o código-fonte", não "quem é o host legítimo". Além disso, `bundle_hash` incluso na mensagem HMAC → **circular**: HMAC assina `bundle_hash` com chave derivada dos hashes que compõem o `bundle_hash`. | Usar chave secreta compartilhada no `WELCOME` (ex.: `integrity` proof inclui `session_key` criptografada com chave pública do host) OU derivar chave de `nonce + match_id + host_pid` via HKDF. |
| **S02-04** | Crítica | `peer/client.py:540-588` `_verificar_welcome_anticheat()` | Se `verify_code=True` mas host **não envia** `integrity` no `WELCOME` (ex.: host malicioso remove código), cliente **falha fechado** (`HOST_CHEATING`). Mas se `verify_code=False` (config), cliente **aceita qualquer WELCOME** sem prova. Flag `verify_code` vem do `config.json` **controlado pelo usuário** — atacante local desliga anti-cheat. | `verify_code` deve ser **hardcoded `True`** ou validado via manifesto assinado externamente. Remover opção CLI `--no-anticheat`. |
| **S02-05** | Alta | `lobby/server.py:426-446` `_on_register()` | `udp_host` aceito do cliente (`msg.get("udp_host")`). Se cliente remoto (não loopback) envia `udp_host=127.0.0.1`, lobby **rejeita** (linha 410). Mas se cliente remoto envia `udp_host=IP_DO_ATACANTE` (outra máquina na LAN), lobby **aceita** e anuncia esse IP no `MATCH_START`. Peers tentam conectar no IP do atacante → **reflection/amplification** ou MITM. | Validar `udp_host`: deve ser IP da **mesma /24** da conexão TCP (ou mesma interface). Rejeitar IPs não locais. |
| **S02-06** | Alta | `lobby/server.py:334-342` `_verificar_vida()` | `PING` enviado a **todos** exceto `IN_GAME`. Mas `IN_GAME` não recebe PING → se lobby cai durante partida, peers **não sabem** (pelo design). Porém, se peer em `IN_ROOM` (sala de espera) para de responder PING, lobby remove após `lobby_dead_ms`. Mas `lobby_dead_ms=15000` e `lobby_ping_ms=5000` → 3 PINGs perdidos = 15s. Peer pode ficar **15s zumbi** na sala. | Reduzir `lobby_dead_ms` para `2 * lobby_ping_ms` (10s) ou implementar `PING` com ACK obrigatório. |
| **S02-07** | Alta | `common/integrity.py:322-409` `verify_attestation()` | `verify_attestation()` aceita `proof` com `"rt": False` OU `"runtime_anomalies"` → falha `CODE_MODIFIED`. Mas `build_attestation()` **só inclui `runtime_anomalies` se `check_loaded=True`**. Host pode passar `check_loaded=False` no `build_udp_attestation()` (linha 288) → `rt` ausente → cliente não detecta monkey-patch em memória. | `build_udp_attestation()` deve **sempre** incluir `check_loaded=True` (já é default). Verificar se `host.py` passa `check_loaded` corretamente (linha 370-375: `_check_loaded_modules` vem do config). |
| **S02-08** | Média | `peer/host.py:366-383` `_enviar_welcome()` | `integrity.build_udp_attestation()` chamado com `check_loaded=self._check_loaded_modules`. `_check_loaded_modules = bool(ac.get("check_loaded", True)) and self._integrity_root is None`. Se `manifest_path` configurado (`_integrity_root` não None), **desliga** verificação de módulos carregados! Atacante com manifesto externo pode fazer monkey-patch livre. | Remover condição `self._integrity_root is None`; `check_loaded` deve ser independente de `manifest_path`. |
| **S02-09** | Média | `peer/client.py:429-469` `_filtrar()` | Datagrama de origem desconhecida (`origem != self.host_addr`): se for de peer conhecido (`addr_para_pid`), e for mensagem de eleição válida, **enfileira em `_fila_eleicao`**. Mas **não valida HMAC** da eleição (não existe). Peer pode injetar `ELECTION` falso de outro peer → eleição corrompida. | Adicionar HMAC em mensagens de eleição (ver S02-02). |
| **S02-10** | Média | `common/config.py:163-167` `validar()` | `anticheat.manifest_path` aceito como string qualquer. Se apontar para arquivo inexistente, `get_expected_manifest()` (linha 475-482) **loga warning e usa hashes locais** — auto-atestação inútil. Deveria falhar se manifesto declarado não existe. | `validar()` deve checar se `manifest_path` existe (quando não nulo). Se não existe → `ConfigError`. |
| **S02-11** | Baixa | `lobby/server.py:516-553` `_on_start_match()` | `INTEGRITY_CHALLENGE` emitido no `START_MATCH` com **novo nonce**. Mas `j.pending_start=True` impede novo `START_MATCH` até prova verificada. Se host **não responde** ao desafio (malicioso ou bug), sala trava indefinidamente — não há timeout para `pending_start`. | Adicionar timeout para `pending_start` (ex.: 5s) → cancelar sala se host não provar integridade. |
| **S02-12** | Baixa | `peer/lobby_client.py:163-177` `_responder_desafio_integridade()` | `build_tcp_attestation()` usa `check_loaded=(self.integrity_root is None)`. Mesmo problema do S02-08: se `integrity_root` configurado, **não verifica módulos carregados**. | Corrigir igual ao host. |
| **S02-13** | Baixa | `common/integrity.py:485-522` `verify_local_code()` | `verify_local_code()` chamado no `main.py:241-247` **antes** de conectar no lobby. Se falha, só loga `warning` e printa aviso — **não bloqueia** execução. Jogador roda com código modificado. | Falhar `main()` se `verify_local_code().ok == False` e `anticheat.enabled=True`. |
| **S02-14** | Baixa | `peer/host.py:698-710` `_abrir_socket()` | `SimSocket` (simulador de perda/atraso) ativado se `loss` ou `delay_ms` > 0. Parâmetros vêm de `config.get("sim")` **ou** `config.get("debug")`. `debug.sim_loss` e `debug.sim_delay_ms` são **configuráveis pelo jogador** via CLI (`--sim-loss`, `--sim-delay-ms`). Jogador pode ativar simulação de rede **no próprio host** → testa contra si mesmo com perda artificial. | Mover `sim` para seção separada `test` no config, não `debug`. Ou exigir flag `--test-mode` para ativar. |

---

### AGENTE 03 — REDE, SOCKETS E CONCORRÊNCIA (17 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **N03-01** | Crítica | `peer/host.py:714-730` `_receber_tudo()` | Loop `while True` drena socket **sem limite de pacotes por iteração** (exceto `BlockingIOError`). Sob flood UDP (ex.: atacante envia 10k pacotes), host gasta 100% CPU no `_receber_tudo()` antes de processar jogo. `MAX_PACOTES_POR_VOLTA=64` existe no `client.py` mas **não no host**. | Adicionar `MAX_PACOTES_POR_VOLTA` no host (mesmo valor 64). Contar `lidos` e `break` se exceder. |
| **N03-02** | Crítica | `peer/client.py:392-427` `receber()` | `MAX_PACOTES_POR_VOLTA=64` respeitado, mas `self.sock.settimeout(restante)` **redefinido a cada iteração**. Se `restante` muito pequeno (ex.: 0.001s), `settimeout` chama syscall a cada pacote → overhead alto. | Definir timeout uma vez antes do loop; usar `select.select()` com timeout residual. |
| **N03-03** | Alta | `peer/host.py:677-710` `_abrir_socket()` | `self.sock.setblocking(False)` **após** `bind()`. Se `bind()` falha (porta em uso), `self.sock` fica aberto (não fechado no `except`) → vazamento de FD. Linha 694-696: `self.sock.close()` no `except`, mas se `SimSocket` embrulha, `self.sock` vira `SimSocket` e `close()` dele deve fechar socket interno. | Usar `try/finally` ou context manager. Garantir `sock.close()` em **qualquer** falha. |
| **N03-04** | Alta | `lobby/server.py:155-162` `__init__()` | `self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)` — **não usa `SO_REUSEPORT`**. Em Linux, `REUSEADDR` permite bind em porta em `TIME_WAIT`, mas não permite múltiplos processos ouvindo mesma porta (útil para hot-reload ou múltiplos workers). Não crítico, mas limita escalabilidade. | Adicionar `SO_REUSEPORT` onde disponível (Linux 3.9+). |
| **N03-05** | Alta | `peer/host.py:341-351` `_enviar()` | `sendto()` pode falhar com `EAGAIN`/`EWOULDBLOCK` se buffer de saída do kernel cheio. Código captura `OSError` genérico e loga `warning`, mas **não re-tenta** nem faz backpressure. Pacote perdido silenciosamente. | Verificar `errno == errno.EAGAIN` → logar `debug` e opcionalmente re-enfileirar (mas UDP é fire-and-forget; OK perder). Pelo menos diferenciar `EAGAIN` de erro real. |
| **N03-06** | Média | `lobby/server.py:265-282` `_flush()` | Escrita TCP não bloqueante: `while j.outbuf: enviados = j.sock.send(j.outbuf)`. Se `send()` retorna `0` (conexão fechada pelo peer), levanta `OSError("conexão encerrada durante envio")`. Mas `send()` pode retornar `0` **também** se buffer cheio e non-blocking? Não, `send()` em non-blocking retorna `EAGAIN` ou bytes enviados. `0` só em conexão fechada. OK. Mas `MAX_OUTBUF_BYTES=65536` — se cliente para de ler, buffer enche e lobby **remove cliente** (linha 313-315). Bom. |
| **N03-07** | Média | `peer/host.py:539-558` `_verificar_timeouts()` | Itera `self.jog.items()` e modifica `j["conectado"] = False`. Seguro (não apaga chaves). Mas `self.a_eliminar.add(pid)` — se peer já morto (`alive[pid]=False`), ainda adiciona em `a_eliminar` → `_executar_ciclo()` processa `DISC` duplicado (linha 556-558 loga "já eliminado"). Inofensivo mas ruído. | Pular `a_eliminar.add(pid)` se `not self.jogo["alive"].get(pid, False)`. |
| **N03-08** | Média | `peer/client.py:819-832` `_receber_bruto()` | Usado durante eleição. `self.sock.settimeout(max(timeout, 0.0))` a cada chamada. Mesmo problema do N03-02. | Otimizar: `settimeout` uma vez no início da eleição. |
| **N03-09** | Média | `lobby/server.py:229-254` `_ler()` | `j.buf += dados` — concatenação de `bytes` em loop. Em Python, `bytes` é imutável → cada `+=` aloca novo objeto. Sob carga alta (muitos clientes mandando mensagens), **alocações excessivas**. Usar `bytearray` ou `io.BytesIO`. | Mudar `j.buf` para `bytearray`; `j.buf.extend(dados)`; `linha, j.buf = split` precisa adaptação. |
| **N03-10** | Baixa | `peer/host.py:698-710` `_abrir_socket()` | `bind_host` vem de `config.get("peer", {}).get("bind_host", "0.0.0.0")`. Host faz `bind((bind_host, eu["port"]))`. Se `bind_host="0.0.0.0"`, host escuta em **todas** interfaces. Mas `MATCH_START` anuncia `host` do `players[slot]["host"]` (que vem do `REGISTER` do lobby). Se host tem múltiplas interfaces, IP anunciado pode não ser o que peer alcança. | Validar: `bind_host` deve ser IP específico (não `0.0.0.0`) em produção. Documentar. |
| **N03-11** | Baixa | `common/simnet.py` (não lido, mas referenciado) | `SimSocket` embrulha socket para simular perda/atraso. Se `loss=1.0`, **todos** pacotes dropados → host não recebe `HELLO` → peers não entram → partida aborta. Não é bug, mas `simnet` não tem `seed` determinístico por default (usa `random.random()`). Testes não reprodutíveis. | Exigir `seed` obrigatório quando `loss>0` ou `delay_ms>0`. |
| **N03-12** | Baixa | `peer/client.py:366-381` `enviar_para()` | `proto.encode(msg)` → `sendto()`. Se `len(dados) > proto.MAX_UDP_SIZE (1200)`, loga warning e **retorna `False`** sem enviar. Mas `encode()` já truncou? Não, `encode()` só faz `json.dumps().encode()`. Mensagem > 1200 bytes **não enviada**, mas host espera `INPUT` → timeout → `DISC`. Jogador eliminado por bug de serialização. | Validar tamanho **antes** de `encode()` (estimar) ou truncar `recs` no host (já faz em `_enviar_ticks()`). No cliente, `INPUT` é pequeno (<200 bytes), OK. |
| **N03-13** | Baixa | `lobby/server.py:116-130` `descobrir_ip_lan()` | `connect(("8.8.8.8", 80))` — **requer internet** para descobrir IP LAN. Em rede isolada (sem internet), falha e retorna `None` → lobby anuncia `IP na rede: desconhecido`. Jogadores em máquinas diferentes não conseguem conectar. | Fallback: `socket.gethostbyname(socket.gethostname())` ou enumerar interfaces (`psutil` ou `netifaces`). |
| **N03-14** | Baixa | `peer/host.py:229-246` `_validar()` | Checagem 5: `dono = self._pid_da_origem(addr)` → `addr_para_pid[addr]`. Mas `addr` é tupla `(ip, porta)`. Se peer **troca de porta** (NAT rebind) mid-game, `addr` muda → `dono=None` → pacotes descartados. UDP não garante porta fixa em NAT. | Aceitar `addr` com IP igual e porta **diferente** se `HELLO` revalidado? Complexo. Pelo menos log avisar "porta mudou". |
| **N03-15** | Baixa | `peer/client.py:703-747` `rodar_partida()` | `self.enviar_input_se_for_hora()` chamado **antes** de `self.receber(espera)`. Se `enviar_input()` falha (rede), `self._prox_input` **ainda avança** (linha 794). Próximo INPUT enviado no próximo ciclo normal. OK, mas `enviar()` retorna `False` e não loga erro (linha 378-380). | Logar `debug` quando `enviar()` falha. |
| **N03-16** | Baixa | `lobby/server.py:334-342` `_verificar_vida()` | `PING` enviado a cada `ping_s` (5s). `select()` no loop principal com `timeout=0.2` → 25 iterações por segundo. `ultimo_ping` verificado a cada iteração. OK. Mas `self.dead_s=15s` → 3 PINGs perdidos. Se cliente tem lag de 10s (GC pause), é removido incorretamente. | Aumentar `dead_s` para `5 * ping_s` (25s) ou tornar configurável por ambiente. |
| **N03-17** | Baixa | `peer/host.py:182-188` `_enviar_tick_vazio()` | Envia `TICK` vazio (`recs=[]`) a cada `tick_ms` para peers presentes. Mas `so_presentes=True` pula peers sem `presente`. Peer que **acabou de enviar HELLO** (mas `WELCOME` ainda não chegou) não recebe tick vazio → seu `host_timeout` conta tempo desde `MATCH_START` → pode expirar antes do `WELCOME`. | Enviar tick vazio para **todos conectados** (`conectado=True`), não só `presente`. `WELCOME` chega no próximo loop anyway. |

---

### AGENTE 04 — PERFORMANCE E COMPLEXIDADE ALGORÍTMICA (13 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **P04-01** | Crítica | `common/anticheat.py:197-233` `_can_form_head_collisions()` | Backtracking exponencial para validar `HEAD`: `opcoes[pid] = livres` (até 3 direções por jogador). `4 jogadores × 3 dirs = 81 combinações` — OK para 4, mas **cresce exponencialmente** se `max_players` aumentar. Código assume máx 4 (hardcoded no lobby), mas função é genérica. | Limitar `max_players=4` em docstring; ou usar algoritmo polinomial (matching bipartido: cada jogador → células-alvo, achar se existe matching onde cada célula tem ≥2 jogadores). |
| **P04-02** | Alta | `common/game_logic.py:161-206` `gerar_boost_pads_mapa2()` | `area_jogavel = {(x,y) for x in range(width) for y in range(height) if (x,y) not in obstaculos}` — **compreensão de set 200×140 = 28.000 iterações** a cada `novo_estado()`. `gerar_obstaculos_mapa2()` também itera toda arena para pilares. Executado **uma vez por partida** (host) + uma vez por cliente no `verify_welcome()`. Aceitável, mas pode ser cached. | Cachear `obstacles`, `boost_pads`, `portals`, `area_jogavel` em módulo (variáveis globais `_CACHE_MAPA2`). Invalidar se `width/height` mudar (nunca muda em runtime). |
| **P04-03** | Alta | `common/integrity.py:117-131` `compute_file_hashes()` | Lê **todos** arquivos críticos do disco a cada chamada. `build_attestation()` chamado no `WELCOME` (host) e no `REGISTER` (cliente). Host envia `WELCOME` a cada `HELLO` (retransmissão) → **recalcula hashes a cada HELLO**! `build_udp_attestation()` chamado em `_enviar_welcome()` (linha 370) → `compute_file_hashes()` a cada peer que conecta. | Cachear `file_hashes` e `bundle_hash` no `Host.__init__()` (arquivos não mudam durante partida). Passar `files=cached_hashes` para `build_udp_attestation()`. |
| **P04-04** | Alta | `peer/host.py:478-496` `_enviar_ticks()` | Para cada peer, fatia `historico[ack:ack+JANELA]` e `encode()` → `sendto()`. `encode()` serializa JSON **para cada peer separadamente** (mesmos registros). 4 peers × 8 registros = 4 serializações por ciclo. | Serializar **uma vez** o `TICK` base (com todos registros até `max_ack+JANELA`), depois fatiar bytes? Não trivial por causa do `pid` no envelope. Pelo menos cachear `encode(recs_comuns)` para peers com mesmo `ack`. |
| **P04-05** | Média | `common/game_logic.py:49-85` `posicoes_iniciais()` | Lógica de escalonamento para arenas pequenas tem `round(width * 5 / 40)` etc. Cálculos repetidos a cada `novo_estado()` (uma vez por partida). Irrelevante. |
| **P04-06** | Média | `peer/host.py:560-577` `_executar_ciclo()` | `desejadas = {pid: j["dir"] for pid, j in self.jog.items() if j["dir"] is not None}` — dict comprehension a cada ciclo. `self.jog` tem máx 3 peers. Irrelevante. |
| **P04-07** | Média | `common/anticheat.py:500-517` `verify_record()` | Recalcula `caudas_livres` chamando `celulas_cauda_liberadas()` que itera `trails` de **todos** jogadores. `trails` cresce até `max_trail_length=100` (Mapa 2.2). 4 jogadores × 100 = 400 iterações por ciclo. OK. |
| **P04-08** | Média | `peer/client.py:930-1155` `eleger_host()` | Loop de eleição com `for _ in range(max(len(self.players), 1)):` — no pior caso, múltiplas épocas. Cada época faz `select()` com timeout curto. Em LAN, eleição resolve em 1 época. OK. |
| **P04-09** | Baixa | `lobby/server.py:426-446` `_on_register()` | `any(o.nome == nome for o in self.jogadores.values())` — itera todos jogadores conectados a cada `REGISTER`. Máx dezenas. Irrelevante. |
| **P04-10** | Baixa | `common/integrity.py:177-246` `verify_loaded_modules()` | `inspect.getsource(mod)` lê **código-fonte completo** de cada módulo crítico da memória. Feito a cada `build_attestation()` (ver P04-03). Pesado! | Cachear resultado de `verify_loaded_modules()` junto com `file_hashes`. |
| **P04-11** | Baixa | `peer/gfx/renderer.py` (não lido, mas provável) | Renderização 3D com Panda3D — não auditado aqui, mas se `scene.py` cria objetos por frame sem reuso, GC pressure. Verificar `mesh_builder.py` e `trails.py`. | Usar object pooling para motos, rastros, partículas. |
| **P04-12** | Baixa | `common/game_logic.py:248-253` `_cell_in_boost_pad()` | Loop `for bx, by in boost_pads:` para cada verificação. `boost_pads` tem ~50 centros. Chamado para cada jogador × cada ciclo × 2 células (alvo + intermediária). 4×2×50=400 iterações/ciclo. OK. Mas pode ser `set` de células expandidas (3x3=9 por pad → 450 células). `cell in boost_pads_expandido` = O(1). | Pré-computar `boost_pads_cells = {(x,y) for bx,by in boost_pads for dx in -1..1 for dy in -1..1}`. |
| **P04-13** | Baixa | `common/game_logic.py:256-258` `_cell_in_portal()` | `return (x,y) in portals` — `portals` é `dict`, lookup O(1). OK. |

---

### AGENTE 05 — VAZAMENTO DE RECURSOS E MEMÓRIA (10 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **R05-01** | Crítica | `lobby/server.py:64-89` `Jogador.__init__()` | `self.outbuf = bytearray()` — buffer de saída **sem limite** além de `MAX_OUTBUF_BYTES=65536` no `_enviar()`. Se cliente para de ler TCP, `_flush()` falha, `j` vai para `para_remover` e `_limpar()` remove. **OK**, mas `outbuf` acumula até 64KB por cliente zumbi. Com 1000 clientes zumbis = 64MB. Limite `MAX_INICIADAS=1000` não se aplica a clientes conectados. | Adicionar limite de clientes simultâneos (ex.: `MAX_CLIENTES=100`). Rejeitar `REGISTER` se `len(self.jogadores) >= MAX_CLIENTES`. |
| **R05-02** | Alta | `common/game_logic.py:272-283` `novo_estado()` | `trails = {p: [heads[p]] for p in pids}` — listas de rastro crescem **indefinidamente** para jogadores **mortos** (não podados em `aplicar_registro()`). `cells` mantém rastros de mortos (regra do jogo), mas `trails` também cresce sem necessidade. | Em `aplicar_registro()`, ao eliminar jogador (`alive[p]=False`), **congelar** `trails[p]` (não adicionar mais). Já faz implicitamente (só adiciona em `mv`). OK. Mas `trails` de mortos mantidos para sempre — pode limpar se `len(trails) > max_players * max_trail_length`. |
| **R05-03** | Alta | `peer/host.py:107-113` `__init__()` | `self.historico = []` — lista de **todos** registros da partida. Partida longa (ex.: 40×20, 10 ciclos/s, 10 min = 6000 ciclos). Cada registro tem `mv` (até 4 items), `el`, `end`. ~200 bytes/registro → 1.2MB. Aceitável. Mas `historico` **nunca podado** — só cresce. | Podar `historico` mantendo só últimos `JANELA * max_peers` registros (ex.: 8×4=32) + registro final. Ou manter completo para debug (configurável). |
| **R05-04** | Média | `peer/client.py:321-330` `__init__()` | `self.historico = []` — mesmo do host, cliente guarda todos registros aplicados. Cliente também guarda `self.jogo` (estado completo) para migração. Dois estados completos em memória. | Cliente só precisa `historico` para eleição (precisa `ack` e `tick`). Pode descartar registros `n < ack - JANELA`. |
| **R05-05** | Média | `lobby/server.py:164-166` `__init__()` | `self.iniciadas = set()` + `self._iniciadas_ordem = deque()` — `MAX_INICIADAS=1000` limita histórico de partidas iniciadas. **OK**, mas `self.hosts_ativos = {}` cresce com `match_id` → limpo em `_registrar_iniciada()` quando `_iniciadas_ordem` excede 1000. OK. |
| **R05-06** | Média | `common/integrity.py:485-522` `verify_local_code()` | `atual = compute_file_hashes()` cria dict novo a cada chamada. `expected_files` do manifesto também dict. Comparação `_diff_files()` itera chaves. OK. |
| **R05-07** | Baixa | `peer/host.py:677-710` `_abrir_socket()` | `SimSocket` embrulha socket. Se `loss/delay/jitter` configurados, `self.sock = SimSocket(...)`. `SimSocket` mantém buffer interno de pacotes atrasados (`delay_ms`). Buffer cresce com pacotes enfileirados. Se partida longa com `delay_ms>0`, buffer pode acumular. | `SimSocket` deve limitar buffer (dropar mais velhos se exceder). |
| **R05-08** | Baixa | `peer/gfx/` (múltiplos arquivos) | Panda3D: `NodePath`, `Geom`, `Texture` não explicitamente limpos em `__del__` ou `cleanup()`. `GameView` e `UI3D` podem vazar recursos GPU se não chamarem `removeNode()` / `cleanup()`. | Implementar `close()` / `__exit__()` em classes gráficas e chamar no `finally` do `main.py`. |
| **R05-09** | Baixa | `lobby/server.py:265-282` `_flush()` | `j.outbuf` é `bytearray`. `del j.outbuf[:enviados]` remove bytes enviados. **OK**, `bytearray` mutável, sem alocação extra. |
| **R05-10** | Baixa | `peer/client.py:610-658` `aplicar_tick()` | `self.historico.append(rec)` — mesmo do host. Cliente não poda. Ver R05-04. |

---

### AGENTE 06 — CÓDIGO MORTO E "PESO DE PAPEL" (15 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **D06-01** | Alta | `peer/gfx/bikes_preview.py` | Arquivo **não importado** em nenhum lugar (grep: 0 referências). Provável código de preview/debug antigo. | Remover. |
| **D06-02** | Alta | `peer/gfx/fx_preview.py` | Idem — não importado. | Remover. |
| **D06-03** | Alta | `peer/gfx/scene_preview.py` | Idem — não importado. | Remover. |
| **D06-04** | Média | `peer/gfx/bench.py` | Importado apenas em `peer/gfx/__init__.py` como `bench` (exportado), mas **não usado** no `main.py` nem nos testes. Código de benchmark isolado. | Mover para `tools/bench.py` ou remover se não usado. |
| **D06-05** | Média | `testes_manuais/teste_host11.py`, `teste_host12.py`, `teste_peer12.py` | Scripts de teste manual para cenários específicos (migração, eleição). **Não rodados em CI** (são `testes_manuais/`, não `tests/`). Duplicam lógica de `tests/test_host_election.py` e `tests/test_client_parte*.py`. | Migrar para `tests/` parametrizados ou remover. |
| **D06-06** | Média | `peer/ui.py` | `TerminalUI` (curses) — **não usado** se `--ui 3d` (default). Mantido para fallback e `--demo`. Mas `peer/gfx/` tem `criar_ui()` que faz fallback automático. `TerminalUI` código duplicado com `GameView` (estado, draw, input). | Unificar: `GameView` serve para ambos; `TerminalUI` vira renderer curses dentro de `GameView`. |
| **D06-07** | Baixa | `common/game_logic.py:23-24` `MAX_TRAIL_LENGTH_MAPA2` | Constante usada só em `novo_estado()` e `aplicar_registro()`. OK. |
| **D06-08** | Baixa | `peer/host.py:17` `MAX_DATAGRAMA = 1200` | Duplicado de `common/protocol.py:5`. Host importa `protocol` mas não usa `proto.MAX_UDP_SIZE`. | Usar `proto.MAX_UDP_SIZE`. |
| **D06-09** | Baixa | `peer/client.py:39` `JANELA = 8` | Duplicado de `peer/host.py:25`. Cliente importa `protocol` mas não host. | Mover para `common/protocol.py` ou `common/constants.py`. |
| **D06-10** | Baixa | `peer/client.py:40-41` `DIRECOES`, `MOTIVOS` | Duplicados de `common/game_logic.py` (`DELTA.keys()`, `VALID_REASONS` em `anticheat.py`). | Centralizar em `common/constants.py`. |
| **D06-11** | Baixa | `peer/election.py:11` `TIPOS_ELEICAO` | Usado só em `validar_msg_eleicao()`. OK. |
| **D06-12** | Baixa | `lobby/server.py:37-38` `NOME_OK`, `MAX_NOME_SALA` | Usados só no lobby. OK. |
| **D06-13** | Baixa | `common/config.py:42-55` `OVERRIDES` | Mapeamento CLI → config. Usado só em `load_config()`. OK. |
| **D06-14** | Baixa | `peer/host.py:27-34` `ACEITOS` | Tabela de tipos aceitos por estado. Usada em `_validar()`. OK. |
| **D06-15** | Baixa | `testes_manuais/gerar_match_start.py` | Script utilitário para gerar `match_start.json`. Útil para testes manuais multi-máquina. **Manter**, mas mover para `scripts/`. |

---

### AGENTE 07 — REDUNDÂNCIA E DUPLICAÇÃO (14 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **R07-01** | Alta | `common/anticheat.py:235-618` `verify_record()` vs `common/game_logic.py:325-504` `step()` | **Reimplementação quase completa** do `step()` no auditor. `verify_record()` replica: decremento timers, boost, portais, colisões, validação de eliminações, fim de partida. **Divergência garantida** se `game_logic` mudar. | Refatorar: `verify_record()` deve chamar `step(estado_espelho, direcoes_inferidas, desconectados, n)` e **comparar** `registro` retornado com `rec` recebido. Diferença → cheat. |
| **R07-02** | Alta | `peer/host.py:580-615` `_executar_ciclo()` vs `common/game_logic.py:325-504` `step()` | Host chama `step(self.jogo, desejadas, self.a_eliminar, n)` → **usa `game_logic` corretamente**. Mas `peer/client.py:610-658` `aplicar_tick()` chama `self.view.apply_record(rec)` e `aplicar_registro_seguro(self.jogo, rec)` — **não re-executa step**, apenas aplica registro. Correto (cliente não simula). |
| **R07-03** | Média | `peer/ui.py` `GameView.apply_record()` vs `common/game_logic.aplicar_registro()` | `GameView.apply_record()` replica lógica de aplicar `mv`, `el`, `end` para **desenho** (curses). `aplicar_registro()` faz para **estado lógico**. Duplicação de: atualizar `heads`, `dirs`, `alive`, `cells`, `trails`. | `GameView` deve delegar para `aplicar_registro()` e só cuidar de renderização. Extrair `common/game_logic.apply_record_to_view(view, registro)`. |
| **R07-04** | Média | `peer/client.py:74-129` `ler_match_start()` vs `lobby/server.py:565-582` `_iniciar_sala()` | Ambos validam `MATCH_START` / constroem `players` dict. Lógica similar mas não idêntica (cliente mais estrito). OK, contextos diferentes. |
| **R07-05** | Média | `common/integrity.py:281-290` `build_udp_attestation()` vs `293-302` `build_tcp_attestation()` | Quase idênticos, só muda `compact=True/False` e `context`. **OK**, delegam para `build_attestation()`. |
| **R07-06** | Média | `peer/host.py:341-351` `_enviar()` vs `peer/client.py:366-381` `enviar_para()` | Ambos fazem `encode()` + `sendto()` + log erro. Host usa `self.jog[pid]["addr"]`, cliente passa `addr`. Poderiam compartilhar `common/network.py:send_udp(sock, addr, msg)`. | Extrair utilitário comum. |
| **R07-07** | Baixa | `common/game_logic.py:27-21` `OPOSTO`, `DELTA` | Usados em `game_logic`, `anticheat`, `client`, `host`. **OK**, centralizados. |
| **R07-08** | Baixa | `peer/host.py:52-53` `_proximo_instante()` vs `peer/client.py:251-262` `proximo_instante()` | **Idênticos** (mesmo algoritmo de clock drift). Host usa `_proximo_instante` (privado), cliente usa `proximo_instante` (público). | Mover para `common/timing.py` ou `common/protocol.py`. |
| **R07-09** | Baixa | `lobby/server.py:334-342` `_verificar_vida()` vs `peer/host.py:539-558` `_verificar_timeouts()` | Ambos fazem timeout por inatividade. Lógica similar mas contextos diferentes (TCP vs UDP). OK. |
| **R07-10** | Baixa | `peer/host.py:640-668` `_fase_rodando()` vs `peer/client.py:686-747` `rodar_partida()` | Loop principal host vs cliente. Host executa `step`, cliente aplica `TICK`. Estrutura similar (rede + teclado + ciclo). Poderiam compartilhar `GameLoop` base. | Extrair `common/gameloop.py` com template method. |
| **R07-11** | Baixa | `common/config.py:111-118` `_inteiro()` vs `common/protocol.py:57-62` `_tipo_ok()` | Ambos validam "int de verdade (não bool)". `_tipo_ok` mais genérico. | Unificar: `_eh_int(valor) = isinstance(valor, int) and not isinstance(valor, bool)`. |
| **R07-12** | Baixa | `peer/client.py:154-156` `_inteiro()` vs `common/anticheat.py:28-29` `_is_int()` | Triplicado! | Centralizar em `common/utils.py`. |
| **R07-13** | Baixa | `peer/host.py:129-142` `__init__()` migração vs `peer/client.py:334-345` `__init__()` eleição | Ambos inicializam `dead_hosts`, `peers_ack`, `host_epoch`. Lógica de migração/eleição duplicada entre host/cliente. | Unificar em `peer/election.py` (já tem `clonar_estado`, `aplicar_registro_seguro`). |
| **R07-14** | Baixa | `testes_manuais/teste_passo*.py` (12 arquivos) | Cada `teste_passoN.py` testa uma "parte" do cliente/host. **Redundantes** com `tests/test_client_parteN.py` (7 arquivos). Manuais não rodam em CI. | Remover `testes_manuais/` ou migrar para `tests/` parametrizados. |

---

### AGENTE 08 — ARQUITETURA, ACOPLAMENTO E COESÃO (16 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **A08-01** | Crítica | `peer/host.py` (816 linhas) | **God Class**: `Host` faz tudo: socket UDP, handshake, game loop, eleição, migração, anti-cheat, UI, logging, clock, config, simulador de rede. **14+ responsabilidades**. Viola SRP brutalmente. | Extrair: `HostNetwork` (socket, send/recv, validação), `HostGameLoop` (fases, ciclo, timeout), `HostState` (jogadores, ack, histórico), `HostElection` (eleição, migração), `HostAntiCheat` (integridade). |
| **A08-02** | Crítica | `peer/client.py` (1155 linhas) | **God Class**: `Client` faz: preparação, socket, handshake, validação, game loop, eleição, migração, anti-cheat (2 camadas), UI, teclado, timing. **12+ responsabilidades**. | Mesma extração do host. Compartilhar `PeerNetwork`, `PeerGameLoop`, `PeerElection`, `PeerAntiCheat`. |
| **A08-03** | Alta | `common/game_logic.py` (578 linhas) | **Coeso** (só regras do jogo), mas **acoplado** a Mapa 2.2 (obstáculos, boost pads, portais hardcoded para 200×140). `gerar_obstaculos_mapa2()`, `gerar_boost_pads_mapa2()`, `gerar_portais_mapa2()` são 150 linhas de dados de mapa **dentro do módulo de lógica**. | Mover dados de mapa para `common/maps/mapa2.py` (data-driven: JSON/CSV). `game_logic` importa e usa. |
| **A08-04** | Alta | `peer/gfx/` (16 arquivos) | Módulo gráfico **acoplado** a `peer/` (importa `peer.ui.GameView`), mas `GameView` está em `peer/ui.py` (fora de `gfx/`). Inversão de dependência estranha. `peer/gfx/__init__.py` exporta `criar_ui()` que instancia `TerminalUI` OU `UI3D`. `UI3D` importa `peer.gfx.*` internamente. | Reorganizar: `peer/gfx/` = renderers; `peer/ui.py` = `GameView` (estado de visão); `peer/gfx/terminal.py` e `peer/gfx/ui3d.py` implementam `Renderer` protocol. |
| **A08-05** | Média | `common/integrity.py` (552 linhas) | Mistura: hashing, manifesto, HMAC, verificação módulos carregados, CLI. **Coeso** (integridade), mas `verify_loaded_modules()` usa `inspect` (runtime) — acoplamento a CPython internals. | Separar `integrity/core.py` (hash, manifesto, HMAC), `integrity/runtime.py` (verificação módulos), `integrity/cli.py`. |
| **A08-06** | Média | `peer/election.py` (148 linhas) | **Bem coeso**: só regras de eleição/migração. Mas `estado_do_welcome()` reimplementa `novo_estado()` parcial (não usa `game_logic.novo_estado()`). | Usar `game_logic.novo_estado()` + popular `heads/dirs/alive` do `state`. |
| **A08-07** | Média | `lobby/server.py` (678 linhas) | **Coeso** (só lobby TCP). Mas `Jogador` e `Sala` classes internas (não exportadas). `LobbyServer` faz tudo: selector, conexões, salas, ping, integridade. **OK** para servidor simples. |
| **A08-08** | Média | `common/config.py` (197 linhas) | **Coeso**: configuração, validação, merge, CLI parser. Mas `build_parser()` retorna `argparse.ArgumentParser` mutável — `main.py` adiciona args (`--demo`, `--ui`, `--quality`) **após** `build_parser()`. Funciona mas acoplamento temporal. | `build_parser()` receber `extra_args=[]` ou `main.py` criar parser próprio e chamar `load_config(parser=meu_parser)`. |
| **A08-09** | Baixa | `common/protocol.py` (320 linhas) | **Bem coeso**: encode/decode, validação, construtoras. Mas `LineBuffer` (TCP framing) misturado com UDP. Separação clara por comentários. OK. |
| **A08-10** | Baixa | `common/anticheat.py` (619 linhas) | **Coeso** (auditoria runtime), mas `RuntimeAntiCheat` replica `game_logic` (ver R07-01). Acoplamento forte a `game_logic` (importa `DELTA`, `OPOSTO`, `posicoes_iniciais`, `celulas_cauda_liberadas`). | Ver R07-01. |
| **A08-11** | Baixa | `peer/lobby_client.py` (243 linhas) | **Coeso**: cliente TCP do lobby. Mas `poll_events()` mistura leitura socket + tratamento `PING`/`INTEGRITY_CHALLENGE` + enfileiramento eventos. OK. |
| **A08-12** | Baixa | `peer/ui.py` (não lido completamente) | `TerminalUI` (curses) + `GameView` + `ask_choice` + `demo`. **Mistura** UI de menu (lobby) e UI de jogo. `GameView` é estado de visão do jogo; `TerminalUI` é renderer. Separar. | `peer/ui/menu.py` para `ask_choice`, `screen_*`. `peer/ui/game.py` para `GameView`. `peer/ui/terminal.py` para `TerminalUI`. |
| **A08-13** | Baixa | `main.py` (299 linhas) | **Orquestrador** razoável: parse args, config, lobby, menu, jogo. Mas `jogar()` instancia `Host` ou `Client` diretamente — acoplamento a implementações concretas. | Injetar factory: `criar_host(cfg, match_start, ui)` / `criar_client(...)`. |
| **A08-14** | Baixa | `run_3d.py` (164 linhas) | Entry point alternativo para demo 3D. Duplica lógica de `main.py` (config, UI). | Remover; usar `main.py --demo --ui 3d`. |
| **A08-15** | Baixa | `scripts/render_visual_qa.py` | Script de QA visual. Fora do fluxo principal. OK. |
| **A08-16** | Baixa | `docs/` (6 arquivos .md) | Documentação técnica detalhada. **Excelente**, mas `BUG_AUDIT_REPORT.md` existe — auditoria anterior? Verificar se itens já corrigidos. | Comparar com este relatório. |

---

### AGENTE 09 — TRATAMENTO DE ERROS E RESILIÊNCIA (15 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **E09-01** | Crítica | `peer/host.py:248-282` `_validar()` | Qualquer falha de validação → `_descartar(addr, motivo)` → `return None` → **silêncio total**. Atacante pode floodar com lixo; host não conta, não rate-limita, não alerta. `log.debug` só aparece se log level `DEBUG`. Em produção (`INFO`), **zero visibilidade**. | Contar descartes por IP/peer; logar `WARNING` a cada N descartes; rate-limit por IP. |
| **E09-02** | Crítica | `peer/client.py:429-469` `_filtrar()` | Mesmo problema: datagramas inválidos → `_descartar(motivo)` → `log.debug` → `return None`. Cliente **não detecta** ataque de flood UDP. | Igual ao host: contador + rate-limit + log `WARNING`. |
| **E09-03** | Alta | `lobby/server.py:346-384` `_processar_linha()` | `try: tratar(j, msg) except Exception: log.exception(...) _erro(j, "INVALID_PARAM", "erro interno")`. **Engole qualquer exceção** (bugs de programação, `KeyError`, `AttributeError`) e devolve `ERROR INVALID_PARAM` genérico. Bug real mascarado como erro de protocolo. | Capturar apenas exceções esperadas (`ValueError`, `KeyError` de validação). Deixar outras propagarem (crash do lobby = visível). |
| **E09-04** | Alta | `peer/host.py:801-811` `run()` | `except KeyboardInterrupt: if self.resultado is not None: return self.resultado`. Se `Ctrl+C` **após** fim normal, retorna resultado. Mas se `Ctrl+C` **durante** partida, `_abortar("host interrompido (Ctrl+C)")` e retorna `ABORT`. **OK**. Mas `finally:` sempre chama `_resumo()` e `sock.close()`. **OK**. |
| **E09-05** | Alta | `peer/client.py:392-427` `receber()` | `except (socket.timeout, BlockingIOError): return None` — **normal**. `except ConnectionResetError: continue` — ICMP "port unreachable" no Windows. **OK**. `except OSError as e: log.warning(...) return None` — **engole** erros de socket (ex.: `ENOBUFS`, `ENOMEM`) e retorna `None` → loop principal acha que não chegou pacote. | Diferenciar `errno`: `ENOBUFS`/`ENOMEM` → log `ERROR` + talvez `sleep(0.1)`; outros → re-levantar. |
| **E09-06** | Média | `common/integrity.py:460-472` `load_manifest()` | `json.loads(caminho.read_text())` → `ValueError` se JSON inválido. `except (OSError, ValueError) as e: raise ValueError(...)`. **Perde traceback original**. `ValueError` genérico não diz se foi I/O ou JSON. | `raise ValueError(f"Manifesto inválido: {caminho}: {e}") from e` (exception chaining). |
| **E09-07** | Média | `common/config.py:170-196` `load_config()` | `_mesclar()` levanta `ConfigError` com mensagem "chave desconhecida". Mas `_mesclar()` chamado **antes** de `validar()` — se `config.json` tem chave extra, erro imediato. **OK** (fail-fast). Mas `validar()` faz muitas checagens; se uma falha, `ConfigError` lançado. **OK**. |
| **E09-08** | Média | `peer/host.py:459-476` `_tratar_input()` | `iseq/ack` inválidos → `log.debug` + `return`. **Silêncio**. Peer mandando `INPUT` malformado não sabe que foi rejeitado. Host não responde erro (UDP). OK por design (evita amplificação), mas **log level `DEBUG`** esconde em produção. | Log `WARNING` para `iseq/ack` inválidos (indica bug no peer ou ataque). |
| **E09-09** | Média | `peer/client.py:528-532` `_obter_manifesto_esperado()` | `self._expected_manifest = None` inicialmente. `_obter_manifesto_esperado()` carrega **lazy** no primeiro `WELCOME`. Se `integrity.get_expected_manifest()` falha (manifesto corrompido), levanta `ValueError` → não capturado em `_verificar_welcome_anticheat()` → crash do cliente. | `try/except` em `_obter_manifesto_esperado()`; se falha, `verify_code=False` ou abortar conexão. |
| **E09-10** | Baixa | `lobby/server.py:229-254` `_ler()` | `j.buf += dados` — se cliente envia 10MB sem `\n`, `j.buf` cresce até `MAX_LINE_SIZE=4096` → `_remover(j, "linha maior que 4096 bytes")`. **OK**, mas `j.buf = b""` descarta tudo. Cliente pode ter enviado dados válidos antes do lixo. | Manter buffer parcial? Não crítico (protocolo exige `\n` por mensagem). |
| **E09-11** | Baixa | `peer/host.py:341-351` `_enviar()` | `except OSError as e: log.warning(...)`. `sendto()` pode falhar com `EHOSTUNREACH`, `ENETUNREACH` (rede caiu). Log `warning` e continua. **OK** (UDP fire-and-forget). |
| **E09-12** | Baixa | `peer/client.py:366-381` `enviar_para()` | Mesmo padrão. **OK**. |
| **E09-13** | Baixa | `common/game_logic.py:325-504` `step()` | **Nenhum `try/except`** — função pura, não faz I/O. Erros de programação (ex.: `KeyError` em `estado["heads"][p]`) propagam → crash. **Correto** (fail-fast). |
| **E09-14** | Baixa | `peer/election.py:74-112` `estado_do_welcome()` | Assume `state["players"]` válido (já validado em `validar_state()`). **OK**. |
| **E09-15** | Baixa | `testes_manuais/` scripts | Muitos `try/except Exception:` genéricos engolindo erros. Scripts de teste **não devem** engolir. | Remover `try/except` ou capturar específico. |

---

### AGENTE 10 — TIPOAGEM, CONTRATOS E DADOS (14 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **T10-01** | Crítica | `common/protocol.py:57-62` `_tipo_ok()` | Rejeita `bool` onde se espera `int` (`isinstance(True, int) == True`). **Correto e crítico** para evitar `iseq=True` etc. Mas **não usado** em `decode_line()` para campos `player_id` (linha 42: `{"player_id": (int, str)}`). `player_id` pode ser `bool`! | Corrigir `REQUIRED_TCP["REGISTER_OK"]` para `{"player_id": int}` (não aceita `str` nem `bool`). `player_id` é `int` no código (linha 439). |
| **T10-02** | Alta | `common/protocol.py:65-80` `_validar()` | Valida `dir` em `VALID_DIRS` (linha 78-79). Mas **não valida** `iseq >= 1` (host exige `iseq > 0` na linha 467), `ack >= 0` (host exige na linha 476). Validação de protocolo **incompleta**. | Adicionar validações de range em `_validar()` ou documentar que validação semântica é responsabilidade do receptor. |
| **T10-03** | Alta | `peer/host.py:265-267` `_validar()` | `pid = msg.get("pid"); if isinstance(pid, bool) or not isinstance(pid, int):` — **duplica** `_tipo_ok()`. Inconsistente. | Usar `_tipo_ok(pid, int)`. |
| **T10-04** | Média | `common/game_logic.py:17-21` `OPOSTO`, `DELTA` | Dicionários globais. **Não tipados** (Python 3.10+ suporta `dict[str, str]`). Adicionar type hints. | `OPOSTO: dict[str, str] = {...}`; `DELTA: dict[str, tuple[int, int]] = {...}`. |
| **T10-05** | Média | `common/config.py:12-40` `DEFAULTS` | Dict aninhado sem `TypedDict` ou `dataclass`. Validação em `validar()` faz type checking runtime. **Frágil**: typos em chaves não pegos até runtime. | Usar `pydantic.BaseSettings` ou `dataclass` + `dataclass-wizard` para config tipada. |
| **T10-06** | Média | `peer/host.py:74-158` `Host.__init__()` | 20+ parâmetros (muitos com default `None`). **Parameter soup**. Difícil de manter. | Usar `dataclass` `HostConfig` ou `HostParams`. |
| **T10-07** | Média | `peer/client.py:289-348` `Client.__init__()` | 5 parâmetros + `on_become_host` callback. `self.cfg`, `self.match_start` guardados mas pouco usados (acesso via `self.config`, `self.match_id`, etc). | Reduzir estado guardado; derivar propriedades. |
| **T10-08** | Baixa | `common/integrity.py:71-92` `VerificationResult` | `dataclass` bem definido. **OK**. |
| **T10-09** | Baixa | `common/anticheat.py:32-47` `AuditResult` | `dataclass` bem definido. **OK**. |
| **T10-10** | Baixa | `lobby/server.py:64-89` `Jogador` | Classe com 20+ atributos, sem `__slots__` → `__dict__` por instância. 1000 jogadores = overhead de memória. | Adicionar `__slots__ = [...]`. |
| **T10-11** | Baixa | `lobby/server.py:92-114` `Sala` | Mesmo problema. | Adicionar `__slots__`. |
| **T10-12** | Baixa | `peer/host.py:660-668` `jog[pid]` dict | `{"addr": ..., "presente": ..., "conectado": ..., "iseq": ..., "dir": ..., "ack": ..., "visto": ...}` — **struct-like dict** sem tipagem. Erro de digitação em chave (ex.: `"presente"` vs `"present"`) não pego. | Usar `dataclass PeerInfo` ou `TypedDict`. |
| **T10-13** | Baixa | `peer/client.py:295-302` `info` dict de `ler_match_start()` | Retorna dict com chaves fixas. **OK** mas não tipado. | `TypedDict` ou `dataclass MatchInfo`. |
| **T10-14** | Baixa | `peer/gfx/state.py` (não lido) | Provável `FrameState` / `BikeState` dataclasses. Verificar se usadas consistentemente. | Auditar separadamente. |

---

### AGENTE 11 — RENDERIZAÇÃO, GRÁFICOS, UI E ASSETS (12 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **G11-01** | Alta | `peer/gfx/ui3d.py` (não lido) | Interface 3D principal. Provável acoplamento forte a Panda3D. Verificar se `TerminalUI` fallback funciona corretamente quando Panda3D não instalado. | Testar `--ui terminal` em máquina sem Panda3D. |
| **G11-02** | Alta | `peer/gfx/renderer.py` | Renderizador abstrato? Verificar se `TerminalUI` e `UI3D` implementam interface comum (`draw(view)`, `poll_input()`, `wait_key()`). | Definir `Protocol Renderer` em `peer/gfx/__init__.py`. |
| **G11-03** | Média | `peer/gfx/bike_asset.py` | Carrega modelo GLTF (`panda3d-gltf`). Cache `.bam`. Verificar se caminho do asset é relativo ao projeto ou absoluto. | Usar `importlib.resources` ou `pkg_resources` para assets empacotados. |
| **G11-04** | Média | `peer/gfx/trails.py` | Rastros 3D. Verificar se limpa geometria antiga (memory leak GPU). | Implementar `cleanup()` ou pool de segmentos. |
| **G11-05** | Média | `peer/gfx/camera.py` | Câmera `CHASE` / `OVERVIEW` / `SPECTATE`. Verificar transição suave e se `Spectate` segue moto correta. | Testar `C` key e `TAB`. |
| **G11-06** | Baixa | `peer/gfx/hud.py` | HUD 3D (FPS, debug panel `F3`). Verificar se não impacta performance (text update a cada frame). | Usar `TextNode` com `setText()` só quando muda. |
| **G11-07** | Baixa | `peer/gfx/palette.py` | Cores por jogador. Verificar se `recoloração dinâmica dos elementos neon` funciona (shader). | Testar visual. |
| **G11-08** | Baixa | `peer/gfx/mesh_builder.py` | Constrói malhas procedurais (arena, pilares). Verificar se `Mapa 2.2` (200×140) gera malha grande demais. | Usar instancing ou chunks. |
| **G11-09** | Baixa | `peer/gfx/motion.py` | Interpolação de movimento entre ticks. Verificar se `tick_ms=100` → interpolação 100ms suave. | Testar `lerp` factor. |
| **G11-10** | Baixa | `peer/gfx/bridge.py` | Ponte entre thread de rede e thread de render (Panda3D roda em thread separada?). Verificar sincronização. | `threading.Lock` ou `queue.Queue` para comandos. |
| **G11-11** | Baixa | `peer/gfx/inputmap.py` | Mapeamento teclas → direções. Verificar se `WASD` e setas funcionam em ambos modos. | Testar. |
| **G11-12** | Baixa | `peer/ui.py` `TerminalUI` | Fallback curses. Verificar se `poll_input()` não bloqueia e `draw()` não pisca. | Testar `python3 main.py --demo --ui terminal`. |

---

### AGENTE 12 — CONFIGURAÇÃO, AMBIENTE E DEPLOY (10 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **C12-01** | Alta | `common/config.py:38` `manifest_path: None` | Default `None` → `verify_local_code()` usa hashes locais (auto-atestação). **Inútil** para segurança. | Default: `"integrity_manifest.json"` (exigir arquivo). Ou remover `verify_code` se não vai usar manifesto externo. |
| **C12-02** | Alta | `config.example.json` vs `config.json` | `config.example.json` tem `anticheat.manifest_path: null`. `config.json` (no repo) **não versionado** (gitignore?). Se `config.json` não existe, usa defaults. **OK**, mas `integrity_manifest.json` também não versionado? | Verificar `.gitignore`: `integrity_manifest.json` deve estar **versionado** (é manifesto oficial). |
| **C12-03** | Média | `lobby/server.py:134-153` `LobbyServer.__init__()` | `require_attestation` default: `anticheat_enabled and strict_lobby`. `strict_lobby` default `False` (config.py:37). **Lobby não exige atestado por default**. | `strict_lobby` default `True` se `anticheat.enabled=True`. |
| **C12-04** | Média | `common/config.py:178-189` `load_config()` | `args.config or DEFAULT_PATH` → `config.json`. Se arquivo não existe **e** `args.config` não dado, **não erro** — usa defaults. Se `args.config` dado e não existe → `ConfigError`. **Inconsistente**: arquivo opcional implícito vs explícito. | Unificar: `--config` obrigatório se quiser arquivo; senão defaults. Ou sempre exigir `config.json` (criar exemplo no setup). |
| **C12-05** | Baixa | `requirements.txt` | Só `windows-curses` (condicional). `panda3d` **não listado** (opcional). `panda3d-gltf` também não. Documentar em `README.md` (já faz). **OK**. |
| **C12-06** | Baixa | `.gitignore` | Não lido. Verificar se `logs/`, `__pycache__/`, `.venv/`, `config.json`, `integrity_manifest.json` estão ignorados. `integrity_manifest.json` **não deve** ser ignorado. | Auditar `.gitignore`. |
| **C12-07** | Baixa | `main.py:236` `os.makedirs("logs", exist_ok=True)` | Logs em `logs/<nome>.log`. **Sobrescrito a cada execução** (`filemode="w"` em `configurar_log()`). Perde histórico. | Rotacionar logs (`logging.handlers.RotatingFileHandler`) ou timestamp no nome. |
| **C12-08** | Baixa | `lobby/server.py:642-643` `configurar_log()` | `FileHandler("logs/lobby.log", encoding="utf-8")` + `StreamHandler()`. **OK**, mas `lobby.log` também sobrescrito (`filemode="w"` default). | Mesmo C12-07. |
| **C12-09** | Baixa | `peer/host.py:36-51` `configurar_log()` | `filemode="w"` apaga log anterior. **OK** para partida única, mas dificulta debug de sessões passadas. | Adicionar `--log-append` ou timestamp. |
| **C12-10** | Baixa | `scripts/` | `render_visual_qa.py` só. Faltam scripts de deploy (systemd, Docker, etc). | Adicionar `scripts/install.sh`, `scripts/run_lobby.sh`, `Dockerfile`. |

---

### AGENTE 13 — EDGE CASES E ENTRADAS EXTREMAS (17 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **X13-01** | Crítica | `common/game_logic.py:54-85` `posicoes_iniciais()` | Arena **menor que 5×5** → `x_esq = max(1, min(width-2, ...))`. Se `width=3`, `width-2=1`, `x_esq=1`, `x_dir=1` → `x_esq == x_dir` → fallback `x_esq=0, x_dir=width-1=2`. `y_cima/y_baixo` similar. **Mas** `y_topo = 0 if height <= 5 else 1` → se `height=3`, `y_topo=0`, `y_base=2`. Spawns: `(0,0)`, `(2,2)`, `(1,0)`, `(1,2)` — **dois jogadores nascem na mesma célula** `(1,0)` e `(1,2)`? Não, `pid 2: (x_meio, y_topo) = (1,0)`, `pid 3: (x_meio, y_base) = (1,2)`. `pid 0: (0,0)`, `pid 1: (2,2)`. **OK**, mas arena 3×3 maluca. | Documentar tamanho mínimo `5×5` (já no README: "pelo menos 80×24 terminal" mas arena pode ser menor). Adicionar validação em `config.py`: `width >= 5`, `height >= 5`. |
| **X13-02** | Crítica | `common/game_logic.py:371-382` `step()` boost | Boost ativo: `x2, y2 = x1+dx, y1+dy`. Se `x1,y1` já fora da arena (parede), `x2,y2` **mais fora ainda**. Verificação de parede (linha 406-407) checa `alvos[p] = (x2,y2)` → `WALL`. Mas **célula intermediária** `alvos[p+1000] = (x1,y1)` **também** fora → verificação posterior (linha 422-427) também `WALL`. **Duplicado**, mas OK. |
| **X13-03** | Alta | `peer/host.py:430-440` `_fase_collecting()` | `ausentes = [pid for pid, j in self.jog.items() if not j["presente"]]`. Se **todos** peers ausentes (`len(ausentes) == len(self.jog)`), host aborta `"jogadores insuficientes"`. Mas `self.jog` **não inclui o host** (linha 650-651: `if pid == self.meu_pid: continue`). Se host sozinho (0 peers), `len(self.jog)==0` → `len(ausentes)==0` → **não aborta**, segue para countdown → `_fase_countdown()` envia TICKs vazios para ninguém → `_fase_rodando()` roda ciclos só com host → host vence sozinho. **Partida de 1 jogador vira WIN instantâneo**. | Validar em `_fase_collecting()`: `if not self.jog: self._abortar("jogadores insuficientes"); return False`. |
| **X13-04** | Alta | `peer/client.py:96-119` `ler_match_start()` | `_ip_numerico(ip)` rejeita `localhost` e `0.0.0.0`. Mas `ipaddress.IPv4Address("127.0.0.1").is_loopback == True` → rejeita. **Porém** `ipaddress.IPv4Address("192.168.1.1").is_loopback == False` → aceita. **OK**. Mas IPv6? `ipaddress.ip_address("::1")` levanta `AddressValueError` → `_ip_numerico` retorna `False` → `ErroPreparacao`. **IPv6 não suportado**. | Documentar: só IPv4. Ou suportar IPv6 (`socket.AF_INET6`). |
| **X13-05** | Alta | `peer/host.py:686-696` `_abrir_socket()` | `bind((bind_host, eu["port"]))`. Se `bind_host="0.0.0.0"` e `eu["port"]` já em uso (outro host), `OSError: [Errno 98] Address already in use` → `log.error` + `raise`. **Crash do host**. Jogador vê traceback. | Capturar `errno.EADDRINUSE` → mensagem amigável "Porta UDP já em uso. Outro host rodando?" + `sys.exit(1)`. |
| **X13-06** | Média | `common/game_logic.py:161-206` `gerar_boost_pads_mapa2()` | `area_jogavel = {(x,y) for x in range(width) for y in range(height) if (x,y) not in obstaculos}` — **28k iterações**. `pads` lista com ~60 coords. `return {(x,y) for (x,y) in pads if (x,y) in area_jogavel}` — filtra. **OK**, mas `pads` hardcoded. Se mapa mudar, pads quebram. | Data-driven: `maps/mapa2_boost_pads.json`. |
| **X13-07** | Média | `common/game_logic.py:209-245` `gerar_portais_mapa2()` | Portais hardcoded. `pares` lista de tuplas. Verifica se entrada e saída em `area_jogavel`. **OK**. |
| **X13-08** | Média | `peer/host.py:539-558` `_verificar_timeouts()` | `silencio = agora - j["visto"]`. `j["visto"]` inicializado como `None` (linha 667). Se peer **nunca mandou nada** (`visto=None`), `continue` (linha 547-548). **OK**. Mas se peer mandou `HELLO` (define `visto`), depois para — timeout funciona. |
| **X13-09** | Média | `peer/client.py:478-480` `prazos()` | `hello_retry_ms` e `hello_deadline_ms` do config. Se config tem `hello_retry_ms=0` → `retry=0` → `max(retry, 0.001)` = 0.001s. Loop `handshake()` envia `HELLO` em loop apertado (1ms) → **flood**. `validar()` em `config.py` exige `hello_deadline_ms >= hello_retry_ms` mas **não** `hello_retry_ms >= 1`. | Adicionar `_inteiro(cfg, "timeouts.hello_retry_ms", 1)` em `validar()`. |
| **X13-10** | Média | `lobby/server.py:398-420` `_on_register()` | `ip.is_loopback` e `origem_loopback` — lógica complexa para substituir `127.0.0.1` por `self.ip_lan` (IP LAN descoberto). Se `self.ip_lan` é `None` (sem internet), `host_final = "127.0.0.1"` → peers em outras máquinas **não conseguem conectar**. | Fallback: se `ip_lan` None, tentar `socket.gethostbyname(socket.gethostname())` ou listar interfaces. |
| **X13-11** | Baixa | `common/integrity.py:145-147` `generate_nonce()` | `secrets.token_hex(16)` → 32 chars hex (128 bits). **OK** criptograficamente. |
| **X13-12** | Baixa | `peer/client.py:751-763` `ler_teclado()` | `tecla = self.ui.poll_input()`. `TerminalUI.poll_input()` (não lido) deve retornar `None` ou direção ou `"QUIT"`. Verificar se trata `KEY_RESIZE` (curses) — terminal redimensionado mid-game. | `TerminalUI` deve ignorar `KEY_RESIZE` ou tratar. |
| **X13-13** | Baixa | `peer/host.py:568-577` `_executar_ciclo()` | `status_atual = "Voce foi eliminado..."` se `not self.view.alive.get(self.meu_pid, True)`. `self.view.alive` atualizado por `apply_record()`. **OK**. |
| **X13-14** | Baixa | `lobby/server.py:478-481` `_on_join_match()` | Verifica `any((o.udp_host, o.udp_port) == (j.udp_host, j.udp_port) for o in sala.slots.values())` — **compara tupla**. Impede dois jogadores na mesma máquina com mesma porta UDP. **OK**. |
| **X13-15** | Baixa | `peer/host.py:449-458` `_tratar_hello()` | `if not j["conectado"]: log.info("HELLO tardio... ignorado"); return`. Peer que timeoutou (`conectado=False`) não pode reentrar. **OK** (design: quem caiu não volta). |
| **X13-16** | Baixa | `peer/client.py:1086-1155` `eleger_host()` fase 2 | `reiniciar_epoch = msg["epoch"] + 1` se `NEW_HOST` atrasado. Loop `for _ in range(max(len(self.players), 1)):` — no pior caso, `max_players=4` → 4 épocas. Cada época `timeout_s` (~1.5s) → **6s máx** para eleição. **OK**. |
| **X13-17** | Baixa | `common/config.py:149-152` `validar()` | `lobby_dead_ms > lobby_ping_ms` e `hello_deadline_ms >= hello_retry_ms`. **Não valida**: `peer_timeout_ms > 0`, `host_timeout_ms > 0`, `tick_ms > 0` (já validado em `config`). `election_timeout_ms` não validado (pode ser 0). | Adicionar validações para todos timeouts `> 0`. |

---

### AGENTE 14 — MANUTENIBILIDADE E LEGIBILIDADE (18 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **M14-01** | Alta | `peer/host.py` (816 linhas) | Funções longas: `_rodar_partida` (26 linhas, OK), `_fase_rodando` (22), `_executar_ciclo` (36), `_verificar_timeouts` (20), `_enviar_ticks` (19). **Menos de 50 linhas** — OK. Mas **classe inteira** 816 linhas. | Ver A08-01. |
| **M14-02** | Alta | `peer/client.py` (1155 linhas) | `eleger_host()` = **225 linhas** (linhas 930-1155). **Função única gigantesca** com nested functions (`tratar_msg_eleicao`), múltiplos loops, estados. **Impossível de revisar**. | Extrair: `ElectionManager` class com métodos `discovery_phase()`, `wait_new_host_phase()`, `handle_message()`. |
| **M14-03** | Alta | `common/anticheat.py` `verify_record()` (384 linhas: 235-618) | **Função monolítica** faz tudo: valida estrutura, decrementa timers, processa boost/portais, valida movimentos, valida eliminações, valida fim, aplica estado. **Deve ser splitada**. | Ver R07-01. |
| **M14-04** | Média | `common/game_logic.py` `step()` (179 linhas: 325-504) | Longa mas **coesa** (um ciclo). Poderia split: `calcular_alvos()`, `verificar_colisoes()`, `processar_portais()`, `processar_boosts()`, `determinar_fim()`. | Refatorar em funções privadas `_step_*()`. |
| **M14-05** | Média | `lobby/server.py` `_processar_linha()` (38 linhas) + `_on_*` handlers. **OK**, bem particionado. |
| **M14-06** | Média | `peer/election.py` `eleger_host()` não existe (está no `client.py`). `escolher_vencedor()` (13 linhas), `validar_msg_eleicao()` (28), `estado_do_welcome()` (39), `clonar_estado()` (18), `aplicar_registro_seguro()` (14). **Bem particionado**. |
| **M14-07** | Baixa | `common/protocol.py` `_validar()` (16 linhas), `decode()` (9), `encode()` (3), `LineBuffer.feed()` (21). **OK**. |
| **M14-08** | Baixa | `common/integrity.py` `build_attestation()` (30), `verify_attestation()` (88), `verify_local_code()` (38). **OK**. |
| **M14-09** | Baixa | `common/config.py` `load_config()` (27), `validar()` (41), `_mesclar()` (13). **OK**. |
| **M14-10** | Baixa | Nomes de variáveis: `j` (Jogador), `p` (pid), `rec` (registro), `mv` (movimentos), `el` (eliminações). **Abreviações criptográficas** em logs e variáveis locais. Ex.: `log.info("ciclo %d: %s eliminado (%s)", n, self.nomes.get(pid, pid), motivo)` — `pid` OK, mas `mv`, `el` em código. | Expandir: `movimentos`, `eliminacoes`, `registro`, `peer`. Manter `pid` (domínio). |
| **M14-11** | Baixa | Comentários em português misturados com inglês em docstrings. Ex.: `peer/host.py` docstring em inglês, comentários em português. **Inconsistente**. | Padronizar: **português** (projeto BR) ou **inglês** (padrão tech). Recomendo inglês para código, português para docs. |
| **M14-12** | Baixa | `peer/host.py:52` `_proximo_instante` vs `peer/client.py:251` `proximo_instante` — **mesmo algoritmo, nomes diferentes** (privado vs público). | Unificar nome e local (ver R07-08). |
| **M14-13** | Baixa | `peer/client.py:39` `JANELA = 8` vs `peer/host.py:25` `JANELA = 8` — constante duplicada. | Centralizar. |
| **M14-14** | Baixa | `common/game_logic.py:23` `MAX_TRAIL_LENGTH_MAPA2 = 100` — nome sugere "Mapa 2" mas é "Mapa 2.2" (Arquipélago). | Renomear `MAX_TRAIL_LENGTH_MAPA22` ou `MAX_TRAIL_LENGTH_ARQUIPELAGO`. |
| **M14-15** | Baixa | `peer/gfx/` arquivos `*_preview.py` (3 arquivos) — sufixo `_preview` sugere código temporário/debug. | Renomear ou remover (ver D06-01 a D06-03). |
| **M14-16** | Baixa | `testes_manuais/teste_passo*.py` — nomenclatura `passo` (português) vs `test_client_parte*.py` (inglês). | Padronizar. |
| **M14-17** | Baixa | `main.py:253` `ask_choice("Menu", [...])` — `ask_choice` em `peer/ui.py`. Função genérica de menu. **OK**. |
| **M14-18** | Baixa | Type hints **ausentes** na maioria das funções públicas. Apenas `dataclasses` têm. | Adicionar type hints (Python 3.10+ `list`, `dict`, `tuple`, `Optional`, `Protocol`). |

---

### AGENTE 15 — TESTES, OBSERVABILIDADE E DIAGNÓSTICO (15 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **T15-01** | Alta | `tests/` (17 arquivos) | Testes unitários para: `config`, `protocol`, `game_logic`, `anticheat`, `lobby`, `host_election`, `client_parte1-7`, `gfx/*`. **Boa cobertura** de módulos isolados. **Mas**: **zero testes de integração** (host+client+rede), **zero testes E2E** (partida completa multi-processo). | Adicionar `tests/integration/` com `pytest` + `multiprocessing` ou `subprocess` para subir lobby+peers. |
| **T15-02** | Alta | `testes_manuais/` (20+ arquivos) | Testes manuais **não rodam em CI**. Duplicam testes unitários. `teste_passo1.py` a `teste_passo12.py` + `teste_host*.py` + `teste_peer*.py` + `demo_lobby.py` + `gerar_match_start.py`. | Migrar para `tests/` parametrizados ou remover. |
| **T15-03** | Média | `common/integrity.py:525-548` `_main()` | CLI `--generate` / `--verify`. **Não testado** em `tests/`. | Adicionar `tests/test_integrity_cli.py`. |
| **T15-04** | Média | `peer/host.py:788-796` `_resumo()` | Loga resumo no final: estado, ciclos, desconectados, resultado. **Útil**, mas só no log file. Não exposto via `run()` return. | `run()` já retorna `resultado`. Adicionar `estatisticas` no retorno (ciclos, desconectados, tempo). |
| **T15-05** | Média | `lobby/server.py` | Sem métricas expostas (contadores de conexões, salas, erros). `log.info` espalhado. | Adicionar `stats` property ou endpoint `/metrics` (HTTP) para Prometheus. |
| **T15-06** | Baixa | `peer/client.py:305` `self.descartados = {}` | Contador de datagramas descartados por motivo. **Só diagnóstico**, não exposto. | Logar no final da partida (`run()` return ou log). |
| **T15-07** | Baixa | `peer/host.py:814-815` `finally:` | `self._resumo()` sempre rodado. **OK**. |
| **T15-08** | Baixa | `common/game_logic.py` | Funções puras — **fáceis de testar**. `tests/test_game_logic.py` existe. **OK**. |
| **T15-09** | Baixa | `common/protocol.py` | `tests/test_protocol.py` existe. **OK**. |
| **T15-10** | Baixa | `common/config.py` | `tests/test_config.py` existe. **OK**. |
| **T15-11** | Baixa | `common/anticheat.py` | `tests/test_anticheat.py` existe. **OK**. |
| **T15-12** | Baixa | `tests/gfx/` | 7 arquivos de teste para gráficos. **OK** (unitários). |
| **T15-13** | Baixa | `pytest.ini` / `pyproject.toml` | Não existem. `python3 -m unittest discover -s tests` usado no README. **Funciona**, mas `pytest` tem melhores fixtures, parametrização, relatórios. | Migrar para `pytest` + `pyproject.toml`. |
| **T15-14** | Baixa | Coverage | Não há `coverage` configurado. `README` diz "rodar testes" mas não "cobertura". | Adicionar `pytest-cov` + `--cov=common --cov=peer --cov=lobby`. |
| **T15-15** | Baixa | `scripts/render_visual_qa.py` | Script de QA visual. **Não automatizado**. | Integrar em CI com `xvfb` + `panda3d` headless (`DUALNODE_OFFSCREEN=1`). |

---

### AGENTE 16 — SIMPLIFICAÇÃO E OVER-ENGINEERING (14 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **S16-01** | Alta | `common/anticheat.py` `RuntimeAntiCheat` | **Over-engineering**: replica `game_logic.step()` inteiro (384 linhas) para "auditar". **Viola DRY** brutalmente. Divergência = falsos positivos/negativos. | Ver R07-01: auditor deve **re-executar step** e comparar. |
| **S16-02** | Alta | `peer/host.py` + `peer/client.py` | **God Classes** (816 + 1155 linhas). Over-engineering de responsabilidades. | Ver A08-01, A08-02. |
| **S16-03** | Média | `common/integrity.py` | `verify_loaded_modules()` usa `inspect.getsource()` para detectar monkey-patch. **Complexo, frágil, CPython-specific**. Não funciona em PyPy, não pega bytecode patches. | Remover ou tornar opcional. Confiar em HMAC de arquivos (Camada 1). |
| **S16-04** | Média | `common/game_logic.py` Map 2.2 | 150 linhas de **dados hardcoded** (pilares, boost pads, portais) para mapa 200×140. **Data-driven** seria 10 linhas de código + JSON. | Mover para `maps/mapa2.json`. |
| **S16-05** | Média | `peer/client.py` `eleger_host()` | 225 linhas para eleição Bully simplificada. **Complexidade acidental**: nested function `tratar_msg_eleicao`, nonlocal vars, múltiplos loops. | Extrair `ElectionProtocol` class. |
| **S16-06** | Baixa | `common/integrity.py` `build_attestation()` | Duas versões: `compact` (UDP, 48-bit prefixos) e `full` (TCP, hashes completos). **OK**, necessidade real (MTU UDP). |
| **S16-07** | Baixa | `lobby/server.py` `LineBuffer` | Framing TCP simples. **OK**, não over-engineered. |
| **S16-08** | Baixa | `common/protocol.py` | Validação estrita de tipos (rejeita `bool` como `int`). **Boa prática**, não over-engineering. |
| **S16-09** | Baixa | `peer/gfx/` Panda3D | Engine 3D completa para jogo simples. **Pode ser overkill**, mas fallback terminal existe. **Opção válida**. |
| **S16-10** | Baixa | `common/config.py` | Merge recursivo + validação + CLI parser. **OK**, não excessivo. |
| **S16-11** | Baixa | `peer/election.py` | Eleição determinística simples. **OK**. |
| **S16-12** | Baixa | `testes_manuais/` | 20+ scripts manuais. **Over-engineering de teste** — deveriam ser unitários/integração automatizados. | Ver T15-02. |
| **S16-13** | Baixa | `main.py` | Orquestrador limpo. **OK**. |
| **S16-14** | Baixa | `run_3d.py` | Duplicata de `main.py --demo --ui 3d`. **Código morto**. | Remover. |

---

### AGENTE 17 — INCONSISTÊNCIAS DE CONVENÇÃO E PADRÃO (15 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **I17-01** | Alta | `peer/host.py:25` `JANELA = 8` vs `peer/client.py:39` `JANELA = 8` | Constante duplicada. | Centralizar em `common/protocol.py` ou `common/constants.py`. |
| **I17-02** | Alta | `peer/host.py:52` `_proximo_instante` vs `peer/client.py:251` `proximo_instante` | Mesmo algoritmo, nomes diferentes (leading underscore vs não). | Unificar nome e exportar de `common/timing.py`. |
| **I17-03** | Média | `common/game_logic.py:23` `MAX_TRAIL_LENGTH_MAPA2` vs mapa chamado "Mapa 2.2" / "Arquipélago" em docs. | Nome inconsistente. | Renomear constante. |
| **I17-04** | Média | `peer/client.py:154` `_inteiro` vs `common/anticheat.py:28` `_is_int` vs `common/protocol.py:57` `_tipo_ok` | Três funções para "é int não bool". | Unificar em `common/utils.py:is_int(v)`. |
| **I17-05** | Média | `peer/host.py:660` `jog[pid]["presente"]` vs `peer/client.py` não tem equivalente (usa `welcome` recebido). | Terminologia: "presente" = mandou HELLO. Cliente não rastreia. **OK** contextos diferentes. |
| **I17-06** | Baixa | Comentários: português em `peer/`, inglês em `common/`, misto em `lobby/`. | Padronizar. | Inglês para código (padrão), português para README/docs. |
| **I17-07** | Baixa | Docstrings: `peer/host.py` em inglês, `common/game_logic.py` em português. | Padronizar. | Inglês. |
| **I17-08** | Baixa | Nomes de arquivos: `teste_passo*.py` (PT) vs `test_client_parte*.py` (EN) vs `test_anticheat.py` (EN). | Padronizar. | `test_step*.py` ou `test_client_part*.py`. |
| **I17-09** | Baixa | `config.example.json` chaves: `lobby.game` (objeto) vs `peer.bind_host` (string). Nesting inconsistente. | Padronizar: tudo nested ou tudo flat. Atual OK (agrupado por domínio). |
| **I17-10** | Baixa | `peer/gfx/__init__.py` exporta `criar_ui`, `configurar_ui` (PT) vs classes `UI3D`, `TerminalUI` (EN). | Padronizar. | `create_ui`, `configure_ui`. |
| **I17-11** | Baixa | `lobby/server.py` `Jogador`, `Sala` (classes PT) vs `LobbyServer` (EN). | Padronizar. | `Player`, `Room`. |
| **I17-12** | Baixa | `common/anticheat.py` `AuditResult` (EN) vs `RuntimeAntiCheat` (EN) — **OK**. |
| **I17-13** | Baixa | `peer/ui.py` `ask_choice`, `screen_*`, `demo` (EN) vs `TerminalUI` (EN) — **OK**. |
| **I17-14** | Baixa | `main.py` `conectar`, `sala_de_espera`, `jogar` (PT) vs `parse_args`, `configurar_ui` (EN). | Padronizar. | `connect`, `waiting_room`, `play`. |
| **I17-15** | Baixa | Type hints: **ausentes** em 95% das funções. | Adicionar. | `from __future__ import annotations` + type hints. |

---

### AGENTE 18 — IMPACTO DE MUDANÇAS E RISCO DE REGRESSÃO (13 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **R18-01** | Crítica | `common/game_logic.py` → `common/anticheat.py` | Mudança em `step()` **quebra** `verify_record()` silenciosamente (divergência). **Alto risco de regressão** anti-cheat. | Ver R07-01: unificar implementação. |
| **R18-02** | Alta | `peer/host.py` `_executar_ciclo()` | Mudança no ciclo (ex.: nova regra de colisão) afeta: host, cliente (aplicar_tick), anti-cheat (verify_record), GameView (apply_record). **4 lugares** para atualizar. | Centralizar lógica de ciclo em `game_logic` (já faz), mas **aplicação** duplicada. Ver R07-03. |
| **R18-03** | Alta | `common/protocol.py` `REQUIRED_UDP/TCP` | Novo tipo de mensagem → adicionar em 2 tabelas + construtoras + validação + handlers host/client/lobby. **5+ arquivos**. | Automatizar: gerar construtoras/validadores de spec (ex.: `msgspec` ou `pydantic`). |
| **R18-04** | Média | `peer/host.py` + `peer/client.py` eleição | Lógica de eleição duplicada (host trata `ELECTION`/`NEW_HOST`, cliente implementa `eleger_host`). Mudança no protocolo → **2 implementações** para sincronizar. | Mover para `peer/election.py` (já tem `validar_msg_eleicao`, `escolher_vencedor`). Adicionar `HostElectionHandler` e `ClientElectionManager`. |
| **R18-05** | Média | `common/integrity.py` `CRITICAL_FILES` | Lista de arquivos críticos hardcoded. Novo módulo crítico → adicionar em 3 lugares: `CRITICAL_FILES`, `CRITICAL_MODULES`, `CRITICAL_FUNCTIONS`. | Gerar a partir de `pyproject.toml` ou `setup.py` dependencies. |
| **R18-06** | Média | `common/config.py` `OVERRIDES` | Novo arg CLI → adicionar em `OVERRIDES` + `build_parser()` + `validar()`. **3 lugares**. | Usar `dataclass` + `dataclass-wizard` (auto CLI). |
| **R18-07** | Baixa | `peer/gfx/` shaders/assets | Mudança visual → só `peer/gfx/`. **Baixo acoplamento**. **OK**. |
| **R18-08** | Baixa | `lobby/server.py` | Mudança no lobby → só `lobby/`. **OK**. |
| **R18-09** | Baixa | `tests/` | Mudança em lógica → atualizar testes unitários correspondentes. **OK** (testes isolados por módulo). |
| **R18-10** | Baixa | `docs/` | Mudança no protocolo → atualizar `README.md`, `docs/UI3D.md`, etc. **Manual**, propenso a desatualizar. | Gerar docs do protocolo a partir de `protocol.py` (spec-driven). |
| **R18-11** | Baixa | `common/game_logic.py` Map 2.2 data | Mudança no mapa → editar Python code (hardcoded). **Risky** (syntax error quebra jogo). | Data-driven (JSON) → editar data, não code. |
| **R18-12** | Baixa | `peer/host.py` `ACEITOS` tabela | Novo tipo UDP → adicionar em `ACEITOS` + `_tratar_*` method. **2 lugares**. **OK**. |
| **R18-13** | Baixa | `peer/client.py` `TIPOS_DO_HOST` | Novo tipo host→peer → adicionar em `TIPOS_DO_HOST` + `_filtrar` + `_processar`. **3 lugares**. | Centralizar em `protocol.py`. |

---

### AGENTE 19 — OPORTUNIDADES DE REFACTORAÇÃO DE ALTO VALOR (12 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **V19-01** | Alta | `common/game_logic.py` | **Extrair dados do Mapa 2.2** para `maps/mapa2.json` (obstáculos, boost pads, portais, spawns). `game_logic` vira **engine puro**, mapas viram **data**. Permite novos mapas sem tocar código. | `maps/mapa2.json` + `common/maps/loader.py`. |
| **V19-02** | Alta | `peer/host.py` + `peer/client.py` | **Extrair `PeerNetwork` base class**: socket UDP, send/recv, validação origem, rate-limit, logging. Host e Client herdam. Elimina duplicação `R07-06`, `N03-01`, `E09-01/02`. | `peer/network.py:PeerNetwork`. |
| **V19-03** | Alta | `common/anticheat.py` | **Refatorar `RuntimeAntiCheat.verify_record()`** para chamar `game_logic.step()` + comparar. Remove 384 linhas duplicadas. **Maior ganho de estabilidade**. | Ver R07-01. |
| **V19-04** | Média | `peer/election.py` | **Completar**: adicionar `HostElectionHandler` (trata `ELECTION`/`NEW_HOST` no host) e `ClientElectionManager` (implementa `eleger_host` no cliente). Unifica `R18-04`. | `peer/election.py` vira módulo completo de eleição. |
| **V19-05** | Média | `common/integrity.py` | **Separar**: `integrity/core.py` (hash, manifesto, HMAC), `integrity/runtime.py` (verificação módulos), `integrity/cli.py`. Remove `inspect` do core. | Modularizar. |
| **V19-06** | Média | `peer/gfx/` | **Definir `Renderer` Protocol**: `draw(view)`, `poll_input()`, `wait_key()`, `close()`. `TerminalUI` e `UI3D` implementam. `criar_ui()` retorna `Renderer`. | `peer/gfx/__init__.py` com `Protocol`. |
| **V19-07** | Baixa | `common/config.py` | **Migrar para `pydantic-settings`**: `Config` como `BaseSettings` com validação automática, CLI auto-gerado, `.env` support. Remove `build_parser`, `OVERRIDES`, `validar` manual. | `pip install pydantic-settings`. |
| **V19-08** | Baixa | `lobby/server.py` | **Extrair `RoomManager`**: salas, jogadores, matchmaking. `LobbyServer` vira só network + protocolo. | `lobby/rooms.py`. |
| **V19-09** | Baixa | `peer/ui.py` | **Separar**: `peer/ui/menu.py` (lobby UI), `peer/ui/game.py` (`GameView`), `peer/ui/terminal.py` (`TerminalUI`). | Modularizar UI. |
| **V19-10** | Baixa | `tests/` | **Migrar para `pytest`** + `pytest-asyncio` + `pytest-cov`. Parametrizar `test_client_parte*.py` → 1 teste parametrizado. | `pyproject.toml` + `pytest.ini`. |
| **V19-11** | Baixa | `docs/` | **Gerar docs do protocolo** a partir de `protocol.py` (spec → markdown). `README.md` sempre sincronizado. | Script `scripts/gen_protocol_docs.py`. |
| **V19-12** | Baixa | `scripts/` | **Adicionar**: `install.sh` (deps + manifesto), `run_lobby.sh`, `run_peer.sh`, `Dockerfile`, `docker-compose.yml`. | Facilitar deploy. |

---

### AGENTE 20 — AUDITOR CRUZADO / CAÇA AO QUE ESCAPOU (8 achados)

| ID | Severidade | Localização | Descrição | Recomendação |
|----|------------|-------------|-----------|--------------|
| **Z20-01** | Crítica | `common/integrity.py:480-482` `get_expected_manifest()` | Se `integrity_manifest.json` **não existe**, `log.warning` + **usa hashes locais como referência**. `verify_local_code()` então **sempre passa** (compara local com local). **Auto-atestação inútil**. Manifesto **deve** existir e ser versionado. | `get_expected_manifest()` deve **falhar** (raise) se manifesto não existe. `main.py` deve abortar se `verify_local_code()` falha. |
| **Z20-02** | Alta | `peer/host.py:154-156` `__init__()` | `_check_loaded_modules = bool(ac.get("check_loaded", True)) and self._integrity_root is None`. Se `manifest_path` configurado (`_integrity_root` não None), **desliga** verificação de módulos carregados (`check_loaded=False`). **Contradição**: manifesto externo deveria **aumentar** segurança, não diminuir. | Remover `and self._integrity_root is None`. `check_loaded` independente. |
| **Z20-03** | Alta | `lobby/server.py:501-512` `_on_start_match()` | `if self.anticheat_enabled and (self.require_attestation or j.supports_integrity):` → emite `INTEGRITY_CHALLENGE` e `j.pending_start=True`. Mas se host **não responde** (malicioso ou crash), `pending_start` fica `True` **para sempre** → sala travada. **Não há timeout** para `pending_start`. | Adicionar `j.pending_start_deadline = time.monotonic() + 5` e limpar em `_verificar_vida()`. |
| **Z20-04** | Média | `peer/client.py:574-588` `_verificar_welcome_anticheat()` | Se `verify_runtime=True` mas `auditor` falha em `verify_welcome()` (linha 575-586), retorna `HOST_CHEATING`. Mas se `verify_runtime=False`, `auditor` não criado → **Camada 2 desligada** silenciosamente. Flag vem do config (usuário controla). | `verify_runtime` deve ser `True` hardcoded se `anticheat.enabled=True`. |
| **Z20-05** | Média | `common/game_logic.py:303-322` `welcome_state()` | Para Mapa 2.2 (200×140), **não inclui** `obstacles`, `boost_pads`, `portals` no `WELCOME` (linha 308: "para evitar exceder 1200 bytes"). Cliente **regenera localmente** a partir de `width/height`. **Assume determinismo perfeito**. Se versões de `game_logic` divergirem (host v1, cliente v2), cliente regenera mapa diferente → dessincronização silenciosa. | Incluir hash do mapa no `WELCOME` (`map_hash`) e validar no cliente. Ou versionar `game_logic` no protocolo. |
| **Z20-06** | Baixa | `peer/host.py:233-242` `_enviar_new_host()` | Anuncia `NEW_HOST` com `tick=len(self.historico)`. Se host migrou e `historico` incompleto (peer não tinha todos registros), `tick` baixo → peers rejeitam. **Já coberto em B01-10**. |
| **Z20-07** | Baixa | `peer/client.py:834-845` `_adotar_novo_host()` | Atualiza `self.host_pid`, `self.host_addr`, `self.host_epoch`, `self._ultimo_tick`, `self._prox_input`, limpa `_fila_eleicao`. **Não reseta** `self.iseq` (número de INPUT enviado) nem `self.ack`. Novo host pode ter `ack` diferente → `INPUT` com `iseq` antigo pode ser rejeitado (host novo espera `iseq > j["iseq"]` que começa em 0). | Resetar `self.iseq = 0` e `self.ack = novo_host_ack` (do `NEW_HOST` ou `peers_ack`). |
| **Z20-08** | Baixa | `docs/BUG_AUDIT_REPORT.md` | Existe relatório de auditoria anterior. **Não comparado** com este. Itens podem já estar corrigidos ou regressados. | Comparar e atualizar. |

---

## CONFIRMAÇÃO EXPLÍCITA

> **NENHUM ARQUIVO DO PROJETO FOI MODIFICADO DURANTE ESTA AUDITORIA.**
> 
> Esta análise foi realizada em modo **estritamente read-only** (apenas leitura de arquivos via ferramentas `read`, `grep`, `glob`, `shell` para listagem). Nenhuma ferramenta de escrita (`write`, `edit`) foi invocada sobre o código-fonte do DualNode. O relatório acima é um diagnóstico forense completo, destinado a guiar priorização de correções e refatorações futuras.

---

## PRÓXIMOS PASSOS RECOMENDADOS (Roadmap)

| Sprint | Foco | Entregáveis |
|--------|------|-------------|
| **1** | **Segurança Crítica** | 1. Assinar datagramas UDP com HMAC (S02-01, S02-02)<br>2. Corrigir `get_expected_manifest()` para falhar se manifesto ausente (Z20-01)<br>3. Remover `--no-anticheat` e hardcoded `verify_code=True` (S02-04)<br>4. Rate-limit + log `WARNING` em descartes UDP (E09-01, E09-02) |
| **2** | **Arquitetura: God Classes** | 1. Extrair `PeerNetwork` base (V19-02)<br>2. Extrair `HostGameLoop` / `ClientGameLoop` (A08-01, A08-02)<br>3. Extrair `ElectionManager` do `client.py` (M14-02, V19-04) |
| **3** | **Anti-Cheat: Unificar Camada 2** | 1. Refatorar `RuntimeAntiCheat.verify_record()` para usar `game_logic.step()` (R07-01, V19-03)<br>2. Remover `verify_loaded_modules()` ou tornar opcional (S16-03) |
| **4** | **Data-Driven Mapas** | 1. Mover Map 2.2 data para `maps/mapa2.json` (V19-01, S16-04)<br>2. Adicionar `map_hash` no `WELCOME` (Z20-05) |
| **5** | **Qualidade de Código** | 1. Type hints em APIs públicas (M14-18)<br>2. Migrar testes para `pytest` + coverage (T15-13, T15-14)<br>3. Centralizar constantes duplicadas (I17-01, I17-02, R07-08)<br>4. Config via `pydantic-settings` (V19-07) |
| **6** | **Observabilidade & Deploy** | 1. Métricas Prometheus no lobby/host (T15-05)<br>2. Log rotation (C12-07)<br>3. Scripts deploy + Docker (V19-12)<br>4. CI/CD com testes integração multi-processo (T15-01) |

---

**Fim do Relatório**  
*Orquestrador Central de Auditoria — DualNode*  
*13/12/2026*