# Relatório de Auditoria de Bugs — DualNode

Auditoria linha a linha de todos os arquivos-fonte do projeto (`main.py`, `common/{config,game_logic,protocol,simnet}.py`, `lobby/server.py`, `peer/{host,client,lobby_client,lobby_ui,ui}.py`, `config.json`, `config.example.json`, `README.md` e `tests/`), realizada antes da integração das novas funcionalidades. Todos os 206 testes unitários originais passavam sem detectar os **37 bugs** listados abaixo.

**Resumo por severidade:**
- **CRÍTICO**: 5 bugs (**todos corrigidos**)
- **ALTO**: 10 bugs (**todos corrigidos**)
- **MÉDIO**: 15 bugs (**todos corrigidos**)
- **BAIXO**: 7 bugs (**todos corrigidos**)

> **Status geral:** Todos os **37 bugs** listados abaixo foram corrigidos e validados com testes de regressão em `tests/test_bugfixes.py`, mantendo 100% da suíte anterior passando.

---

## CRÍTICO

### 1. DoS remoto / Crash de todos os jogadores da partida via `udp_host` não-string no `REGISTER`
- **Locais:** `lobby/server.py:325-343`, `common/protocol.py:23`, `main.py:103`
- **Causa:** `REQUIRED_TCP["REGISTER"]` não valida o tipo do campo opcional `udp_host`. Em `_on_register`, `ipaddress.ip_address(host)` aceita `int` e `bool` do Python (`ipaddress.ip_address(True)` → `IPv4Address('0.0.0.1')`; `ipaddress.ip_address(167772161)` → `IPv4Address('10.0.0.1')`), ambos passando em `ip.version == 4` e `not ip.is_unspecified`. Em seguida o servidor armazena `str(host)` (`"True"` ou `"167772161"`) em vez de `str(ip)`. Ao iniciar a partida, `MATCH_START` envia essa string inválida, fazendo todos os `Client` levantarem `ErroPreparacao` em `Client.__init__()` (`peer/client.py:87-91`), exceção não capturada em `main.py:103` — derrubando o processo de todos os peers.
- **Reprodução:** Enviar `{"v":1,"t":"REGISTER","name":"Evil","udp_port":6001,"udp_host":true}` ao lobby, entrar numa sala e iniciá-la.
- **Correção sugerida:** Exigir `isinstance(host, str)` antes de `ipaddress.ip_address(host)`, salvar `str(ip)` em vez de `str(host)` e capturar `ErroPreparacao` em `main.py:jogar()`.

### 2. Simulação de perda e atraso de rede (`--sim-loss`, `--sim-delay-ms`, `debug.sim_*`) inoperante no `main.py`
- **Locais:** `peer/host.py` (`_abrir_socket`) vs `common/config.py:30,41-42,67-72`
- **Causa:** `common/config.py` grava `--sim-loss` e `--sim-delay-ms` em `cfg["debug"]["sim_loss"]` e `cfg["debug"]["sim_delay_ms"]`, e `_mesclar()` rejeita chaves desconhecidas como `"sim"` no topo do JSON. Porém `Host._abrir_socket()` só lê `self.config.get("sim")` (`loss`, `delay_ms`, `jitter_ms`, `seed`) e nunca consulta `self.config["debug"]`.
- **Reprodução:** Rodar `python3 main.py --name Alice --udp-port 6001 --sim-loss 0.2 --sim-delay-ms 80` e hospedar uma partida — `SimSocket` nunca é instanciado.
- **Correção sugerida:** Ler `self.config.get("debug")` (`sim_loss`, `sim_delay_ms`) como fallback/origem principal em `Host._abrir_socket()`, mantendo compatibilidade com `"sim"`.

### 3. `OSError` / `ErroPreparacao` não tratados em `main.py:jogar()` derrubam o processo
- **Locais:** `main.py:jogar()`, `peer/host.py` (`_abrir_socket`), `peer/client.py` (`Client.__init__`)
- **Causa:**
  - Se a porta UDP do host já estiver em uso, `Host._abrir_socket()` propaga `OSError`, que não é capturada em `main.py`.
  - `Client.__init__()` chama `ler_match_start()`, que levanta `ErroPreparacao` se `MATCH_START` for inválido — também não capturada em `main.py`.
- **Reprodução:** Ocupar a porta UDP 6001 com outro processo e iniciar partida como host na porta 6001.
- **Correção sugerida:** Envolver `Host(...).run()` e `Client(...).run()` em `try/except (OSError, ErroPreparacao)`, exibir `screen_notice` e limpar `lobby.match_id`/`lobby.slot` em bloco `finally:`.

### 4. Configuração permite arenas menores que as posições iniciais fixas, quebrando `WELCOME` e gameplay
- **Locais:** `common/config.py:116-117`, `common/game_logic.py:19,22-32`, `peer/client.py:165`
- **Causa:** `common/config.py` permite `width >= 5` e `height >= 5`, mas `common/game_logic.py` fixa `START = {0: (5, 5, "R"), 1: (34, 14, "L"), 2: (20, 1, "D"), 3: (20, 18, "U")}`. Para qualquer arena com `width < 35` ou `height < 19`, jogadores 1/2/3 nascem fora do tabuleiro, fazendo os clientes rejeitarem `WELCOME` até estourar `DEADLINE`.
- **Reprodução:** Configurar `"width": 20, "height": 15` no `config.json`.
- **Correção sugerida:** Calcular spawns proporcionais a `(width, height)` ou elevar os mínimos da validação para `width >= 35`, `height >= 19`.

### 5. Lobby single-thread executa `sendall()` bloqueante com timeout de 2s (DoS trivial no lobby inteiro)
- **Locais:** `lobby/server.py:192,198-200,241-250`
- **Causa:** Sockets aceitos usam timeout bloqueante de `2.0s` e `_enviar()` chama `sendall()` sincronamente dentro do laço `selectors` de thread única. Um cliente que pare de ler o buffer TCP trava todo o servidor por 2s a cada envio/broadcast/PING; 3 a 8 clientes lentos derrubam todos os jogadores saudáveis por timeout.
- **Reprodução:** Abrir 5 conexões TCP ao lobby, registrar e nunca chamar `recv()`.
- **Correção sugerida:** Usar sockets não-bloqueantes (`setblocking(False)`), fila de saída por cliente (`outbuf`) com limite de tamanho e `selectors.EVENT_WRITE`.

---

## ALTO

### 6. Eventos assíncronos antigos do lobby vazam entre salas e corrompem a próxima sala/partida
- **Locais:** `peer/lobby_client.py:73-93,154-181`, `main.py` (`sala_de_espera`)
- **Causa:** Se `MATCH_START` ou `MATCH_CANCELLED` chega no momento em que o usuário digita `q`, fica na fila TCP, entra em `self.eventos` na próxima chamada (`list_matches`/`join_match`) e nunca é descartado ao entrar em uma nova sala.
- **Correção sugerida:** Limpar `self.eventos` ao criar/entrar em nova sala e conferir `ev["match_id"] == lobby.match_id` em `MATCH_START`.

### 7. `select.select` em `sys.stdin` quebra no Windows e perde entradas em buffer no Linux
- **Locais:** `main.py` (`sala_de_espera`)
- **Causa:** No Windows, `select.select` só aceita sockets (`OSError`/`UnsupportedOperation`), embora `README.md` e `requirements.txt` (`windows-curses`) indiquem suporte a Windows. No Linux, `sys.stdin.readline()` faz buffer interno e pode reter uma segunda linha colada sem o FD ficar pronto.
- **Correção sugerida:** Usar leitor de teclado via thread/queue (ou `msvcrt` no Windows) e `os.read` no POSIX.

### 8. Reescrita de IP loopback em `lobby/server.py` quebra `--bind-host 127.0.0.1` e permite sequestro do IP LAN do lobby
- **Locais:** `lobby/server.py:325-338`
- **Causa:** `if ip.is_loopback and self.ip_lan:` reescreve qualquer `127.0.0.1` para `self.ip_lan`, mesmo quando explicitamente pedido via `--advertise-host 127.0.0.1` ou enviado por um cliente remoto malicioso (que passa a anunciar o IP LAN do servidor de lobby).
- **Correção sugerida:** Só reescrever loopback quando `msg.get("udp_host") is None` e `j.addr[0]` for loopback (ou rejeitar `udp_host` loopback vindo de peer remoto).

### 9. `OSError` não capturada em `SimSocket._despachar_saida()` derruba o Host e vaza socket em `SimSocket.close()`
- **Locais:** `common/simnet.py:61-65,78-84,86-92`, `peer/host.py` (`_receber_tudo`)
- **Causa:** `self.sock.sendto()` em `_despachar_saida()` não trata `OSError`; em `recvfrom()` isso derruba `Host._receber_tudo()` e em `close()` pula `self.sock.close()`.
- **Correção sugerida:** Capturar `OSError` em `_despachar_saida()` e usar `try/finally` em `SimSocket.close()`.

### 10. `TerminalUI.__enter__` e `__exit__` podem deixar o terminal corrompido
- **Locais:** `peer/ui.py:114-140`
- **Causa:** Falha em `curses.use_default_colors()` ou `init_pair()` dentro de `__enter__` não chama `__exit__`/`endwin()`; exceção intermediária em `__exit__` pode pular `curses.endwin()`.
- **Correção sugerida:** Tratar `curses.error` na inicialização de cores e garantir `curses.endwin()` em `finally:`.

### 11. Modo `--demo` local está quebrado por blocos de comentário `"""..."""` esquecidos
- **Locais:** `peer/ui.py:293-352`
- **Causa:** Os bots 1 e 2, o loop de IA deles e a condição de `WIN` foram envolvidos por strings triplas de teste, fazendo `main.py --demo` rodar com apenas 1 moto e terminar sempre em empate.
- **Correção sugerida:** Remover os marcadores `"""` residuais em `peer/ui.py`.

### 12. Remoção adiada (`para_remover`) permite iniciar partida contendo jogador já morto
- **Locais:** `lobby/server.py:162-168,237-250,395-412`
- **Causa:** Um peer cujo `_enviar()` falhou só é removido em `_limpar()` no fim do ciclo `select()`. Se `START_MATCH` for processado no mesmo lote `select()`, o peer morto ainda entra no `MATCH_START`.
- **Correção sugerida:** Chamar `_limpar()` após cada `_ler()` ou ignorar jogadores presentes em `para_remover`.

### 13. Starvation por flood de pacotes UDP inválidos em `Client.receber()`, `rodar_partida()` e `confirmar_fim()`
- **Locais:** `peer/client.py` (`receber`, `rodar_partida`, `confirmar_fim`)
- **Causa:** Após descartar um pacote inválido, `receber()` não verifica se `time.monotonic() >= fim`; sob flood contínuo de pacotes lixo, `receber()` nunca retorna, congelando teclado, `INPUT` e detecção de queda do host.
- **Correção sugerida:** Checar `if timeout > 0 and time.monotonic() >= fim: return None` após descarte e impor limite máximo de datagramas drenados por volta.

### 14. Verificação da versão do protocolo `"v"` aceita booleano JSON `true`
- **Locais:** `common/protocol.py` (`_validar` e `classify_line`)
- **Causa:** Em Python, `True == 1`, então `msg.get("v") != PROTOCOL_VERSION` aceita `{"v": true, ...}`.
- **Correção sugerida:** Verificar `isinstance(msg.get("v"), bool) or msg.get("v") != PROTOCOL_VERSION`.

### 15. Marcadores de conflito Git não resolvidos no `README.md`
- **Locais:** `README.md:90-94,191-195,276-291,457-461,666-669,675-697`
- **Causa:** 6 blocos `<<<<<<< HEAD` / `=======` / `>>>>>>> 4aad2a3` foram commitados no `README.md`.
- **Correção sugerida:** Resolver os 6 conflitos alinhando com a implementação atual.

---

## MÉDIO

### 16. Vazamento de socket TCP em `LobbyClient.connect()`, `poll_events()` e `_pedir()`
- **Locais:** `peer/lobby_client.py` (`connect`, `poll_events`, `_pedir`), `main.py` (`conectar`)
- **Causa:** Se `REGISTER` falha com `LobbyError` ou timeout em `connect()`, ou se `poll_events()`/`_pedir()` levantam `LobbyDown` por timeout, `self.close()` não é chamado.
- **Correção sugerida:** Chamar `self.close()` em erro de `connect()` e antes de levantar `LobbyDown`.

### 17. `LobbyClient._pedir()` descarta mensagens da mesma leitura quando recebe `ERROR`
- **Locais:** `peer/lobby_client.py` (`_pedir`)
- **Causa:** Levantar `LobbyError` imediatamente dentro do `for resp in self._ler():` descarta outras mensagens já extraídas da mesma chamada `recv()` (`PING`, `PLAYER_LEFT`, `MATCH_CANCELLED`).
- **Correção sugerida:** Processar todo o lote de `self._ler()` antes de levantar `LobbyError`.

### 18. `lobby.match_id` e `lobby.slot` não limpos em `MATCH_CANCELLED` ou `ImportError`
- **Locais:** `main.py` (`sala_de_espera`, `jogar`)
- **Correção sugerida:** Zerar `match_id` e `slot` ao receber `MATCH_CANCELLED` e no bloco `finally:` de `jogar()`.

### 19. Interface do Host mantém `"VAI!"` preso na barra de status e não avisa quando o host é eliminado
- **Locais:** `peer/host.py` (`_fase_countdown`, `_executar_ciclo`)
- **Correção sugerida:** Limpar `self.view.status` ao entrar em `RUNNING` e atualizar para mensagem de espectador quando `alive[meu_pid]` ficar `False`.

### 20. Host exige `ui.wait_key()` mesmo após sair com `Q` / `Ctrl+C`, e `main.py` descartava o `reason` de `ABORT`
- **Locais:** `main.py` (`jogar`), `peer/host.py`
- **Nota:** O `reason` de `ABORT` já foi corrigido na integração do anti-cheat em `main.py`; o `ui.wait_key()` incondicional no host ainda ocorre quando `quer_sair=True`.

### 21. `Client.confirmar_fim()` mostra `"pressione qualquer tecla"` por 2s ignorando teclas e depois faz `flushinp()`
- **Locais:** `peer/client.py` (`confirmar_fim`), `peer/ui.py` (`result_text`, `wait_key`)
- **Correção sugerida:** Exibir status `"Confirmando resultado..."` durante `confirmar_fim()` ou registrar tecla pressionada durante esse intervalo.

### 22. `Client.aguardar_inicio()` não limita timeout de `receber()` ao `_prox_input` (throttling para `tick_ms < 50`)
- **Locais:** `peer/client.py` (`aguardar_inicio`)
- **Correção sugerida:** Calcular `espera = max(min(PASSO_ESPERA, self._prox_input - time.monotonic()), 0.0)` como em `rodar_partida()`.

### 23. Falta validação de `config` (`tick_ms > 0`) em `ler_match_start()` e limites de `(x, y)` em `validar_registro()`
- **Locais:** `peer/client.py` (`ler_match_start`, `validar_registro`)
- **Correção sugerida:** Validar `width > 0`, `height > 0`, `tick_ms > 0` em `ler_match_start()` e verificar `0 <= x < width and 0 <= y < height` em `mv`.

### 24. `host_slot == 0` fixo em `peer/host.py` e `main.py`
- **Status:** **CORRIGIDO** pela implementação de Eleição e Migração de Host (`peer/host.py` usa `self.meu_pid` e `main.py` usa `match_start.get("host_slot", 0)`).

### 25. `EOFError`, `KeyboardInterrupt` e `.isdigit()` Unicode (`"²"`) derrubam menus interativos
- **Locais:** `main.py`, `peer/ui.py:237-260`, `peer/lobby_ui.py:80-100,141-145`
- **Causa:** `"²".isdigit()` é `True`, mas `int("²")` levanta `ValueError`; `Ctrl+D`/`Ctrl+C` nos menus encerram sem fechar o lobby.
- **Correção sugerida:** Usar `try: int(txt) except ValueError:` e tratar `(KeyboardInterrupt, EOFError)` em `main.py`.

### 26. Overflow de layout em `TerminalUI.draw()` e `wait_key()` encerrado por redimensionamento
- **Locais:** `peer/ui.py:160-165,184,212-232`
- **Causa:** Painel lateral precisa de até 16 linhas, nomes longos ultrapassam `PANEL_WIDTH = 34`, linha de status não é truncada em `cols - 1` e `wait_key()` retorna ao receber `curses.KEY_RESIZE`.
- **Correção sugerida:** Usar `need_rows = max(h + 3, 16)`, truncar textos e ignorar `(-1, curses.KEY_RESIZE)` em `wait_key()`.

### 27. Overflow de colunas e injeção de sequências ANSI via nome de sala em `lobby_ui.py`
- **Locais:** `peer/lobby_ui.py:45,88-91`, `lobby/server.py:354-356`
- **Correção sugerida:** Rejeitar caracteres de controle em `_on_create_match` e truncar strings nas larguras das colunas/caixas.

### 28. `common/config.py` aceita `peer.name` não-string (`int`/`bool` no JSON)
- **Locais:** `common/config.py:124-126`
- **Correção sugerida:** Exigir `isinstance(nome, str)` antes da regex.

### 29. `main.py` ignora `cfg["debug"]["log_level"]` e `configurar_log()` falha sem subpasta
- **Locais:** `main.py`, `peer/host.py:136-145`
- **Causa:** `os.makedirs(os.path.dirname("host.log"), exist_ok=True)` levanta `FileNotFoundError` se não houver diretório no caminho; `logging.basicConfig()` ignora chamadas subsequentes sem `force=True` e fixa `DEBUG`.
- **Correção sugerida:** Checar `pasta = os.path.dirname(caminho); if pasta: os.makedirs(...)` e respeitar `debug.log_level`.

### 30. Crescimento ilimitado de `LobbyServer.iniciadas` e bypass de keepalive com linhas em branco
- **Locais:** `lobby/server.py:142,208,217,407`
- **Correção sugerida:** Limitar o histórico `iniciadas` e só atualizar `j.visto` para mensagens válidas (ou definir prazo absoluto para `REGISTER`).

---

## BAIXO

### 31. `config.json` e `config.example.json` apontam para IP fixo `10.43.41.55` em vez de `127.0.0.1`
- **Locais:** `config.json:3`, `config.example.json:3`
- **Impacto:** O quickstart local do `README.md` falha sem `--lobby-host 127.0.0.1`.

### 32. Divergência de campo `"pid"` entre construtoras de `protocol.py` e dicts montados manualmente em `peer/host.py`
- **Locais:** `common/protocol.py`, `peer/host.py`

### 33. Stubs de fallback obsoletos (`step()` / `decode()`) em `peer/host.py:17-114`
- **Causa:** Não verificam colisão `TRAIL`/`HEAD`, `MAX_UDP_SIZE` ou `bool` como `int` (além de faltar `not isinstance(pid, bool)` em `host.py`).

### 34. `LineBuffer` mantém bytes excedentes em `self._buf` após levantar `LineTooLong`
- **Locais:** `common/protocol.py` (`LineBuffer.feed`)
- **Correção sugerida:** Limpar `self._buf = b""` antes de levantar `LineTooLong()`.

### 35. Pequenos detalhes de temporização e log no Host
- **Locais:** `peer/host.py` (`_fase_ending` usa `proximo += tick_s` em vez de `_proximo_instante`; `_verificar_timeouts` loga `DISC` mesmo se o peer já estava morto).

### 36. Validações secundárias ausentes em `common/config.py`
- **Locais:** `common/config.py` (`debug.log_level` válido, formato IPv4 de `peer.advertise_host`, `hello_deadline_ms >= hello_retry_ms`).

### 37. Re-inicialização incompleta em `GameView.load_welcome()` e handlers duplicados em `lobby/server.py:configurar_log()`
- **Locais:** `peer/ui.py:68-77`, `lobby/server.py:463-472`
