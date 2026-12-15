# DualNode

Jogo multijogador de **motos de luz em tempo real (estilo Tron)** com arquitetura híbrida: um **servidor de lobby (TCP)** para descoberta de jogadores e **comunicação direta entre os pares (UDP)** durante a partida.

Trabalho prático de Redes de Computadores: projeto e implementação de um protocolo de camada de aplicação.

- **Jogo:** Opção 1, Motos de Luz (Tron)
- **Linguagem:** Python 3.10+ (somente a API de sockets da biblioteca padrão para a rede). Os comandos deste README usam `python3`; em algumas distribuições o comando equivalente é `python`
- **Transporte:** TCP (jogador ↔ lobby) e UDP (jogador ↔ jogador)
- **Jogadores por partida:** 3 a 4, cada um em um processo separado
- **Mapas:** Mapa 1 (40×20, simples) e Mapa 2 (200×140, com obstáculos, boost pads e portais)

---

## Sumário

1. [Visão geral](#1-visão-geral)
2. [Arquitetura](#2-arquitetura)
3. [Estrutura do projeto](#3-estrutura-do-projeto)
4. [Requisitos e instalação](#4-requisitos-e-instalação)
5. [Configuração](#5-configuração)
6. [Como executar](#6-como-executar)
7. [Como jogar](#7-como-jogar)
   - [Interface 3D](#interface-3d)
8. [Regras e simulação do jogo](#8-regras-e-simulação-do-jogo)
9. [Protocolo de aplicação: Lobby (TCP)](#9-protocolo-de-aplicação-lobby-tcp)
10. [Protocolo de aplicação: Partida (UDP)](#10-protocolo-de-aplicação-partida-udp)
11. [Eleição de Host e Anti-Cheat](#11-eleição-de-host-e-anti-cheat)
12. [Máquinas de estados](#12-máquinas-de-estados)
13. [Mensagens inválidas, inesperadas ou ausentes](#13-mensagens-inválidas-inesperadas-ou-ausentes)
14. [Escolha do protocolo de transporte](#14-escolha-do-protocolo-de-transporte)
15. [Consistência de estado](#15-consistência-de-estado)
16. [Tolerância a falhas](#16-tolerância-a-falhas)
17. [Cenários de teste](#17-cenários-de-teste)
18. [Decisões de projeto e limitações](#18-decisões-de-projeto-e-limitações)
19. [Equipe](#19-equipe)

---

## 1. Visão geral

Cada jogador controla uma moto que anda uma célula por ciclo e deixa um rastro permanente. A única ação possível é mudar de direção (sem inverter o sentido). Perde quem bater em rastro, parede ou outra moto. Vence o último vivo; se os últimos vivos caírem no mesmo ciclo, é empate.

O sistema tem dois tipos de processo:

| Componente | Função |
|------------|--------|
| **Lobby** | Registra jogadores, cria/lista partidas e entrega a cada participante os endereços dos demais. **Não participa da partida.** |
| **Jogador (peer)** | Conecta ao lobby, cria ou entra em uma partida e, ao iniciá-la, troca mensagens UDP diretamente com os outros jogadores. |

Dentro de uma partida, o jogador que a criou atua como **host (árbitro)**: ele é o único que decide o resultado de cada ciclo. Os demais enviam suas direções e aplicam, em ordem, os resultados que o host publica (ver [seção 15](#15-consistência-de-estado)).

**Anti-cheat:** O sistema implementa verificação de integridade de código (HMAC sobre manifesto de arquivos) e eleição automática de novo host caso o host original caia. A verificação local é obrigatória na inicialização; o lobby pode desafiar os peers a provar integridade via desafio-resposta criptográfico.

## 2. Arquitetura

```
                    ┌────────────────┐
        TCP         │     LOBBY      │         TCP
   ┌────────────────┤ (só descoberta)├────────────────┐
   │                └───────┬────────┘                │
   │                        │ TCP                     │
┌──▼───────┐         ┌──────▼───┐              ┌──────▼───┐
│ Peer 0   │◄──UDP──►│ Peer 1   │              │ Peer 2   │   (+ Peer 3 opcional)
│ (HOST)   │◄────────┴──────────┴──── UDP ─────►│          │
└──────────┘      INPUT ──► host    TICK ──► todos
```

Fluxo de uma partida:

```mermaid
sequenceDiagram
    participant A as Peer 0 (host)
    participant L as Lobby
    participant B as Peer 1
    participant C as Peer 2
    A->>L: REGISTER, CREATE_MATCH (TCP)
    B->>L: REGISTER, JOIN_MATCH (TCP)
    C->>L: REGISTER, JOIN_MATCH (TCP)
    A->>L: START_MATCH
    Note over L: envia MATCH_START a todos os membros
    B->>A: HELLO (UDP)
    C->>A: HELLO (UDP)
    A->>B: WELCOME (estado inicial)
    A->>C: WELCOME (estado inicial)
    loop a cada ciclo (tick_ms)
        B->>A: INPUT (direção + ack)
        C->>A: INPUT (direção + ack)
        A->>B: TICK (resultado dos ciclos)
        A->>C: TICK (resultado dos ciclos)
    end
    Note over L: lobby pode cair aqui sem afetar a partida
```

Depois do `MATCH_START`, **nenhuma mensagem de jogo passa pelo lobby**. Como o processo do jogador cuida da partida em um único laço e não atende o TCP durante ela, o lobby **não envia `PING` a quem está em partida** (estado `IN_GAME`). A conexão continua aberta: no fim, o host tenta enviar `MATCH_END` ao lobby (melhor esforço) e os demais voltam ao menu com o primeiro pedido (seção 12). Se o lobby cair antes ou durante a partida, a partida em andamento não é afetada.

## 3. Estrutura do projeto

Estrutura do projeto:

```
DualNode/
├── main.py                # ponto de entrada do jogador
├── lobby/
│   ├── __init__.py
│   └── server.py          # servidor de lobby (TCP)
├── peer/
│   ├── __init__.py
│   ├── lobby_client.py    # conversa com o lobby (TCP)
│   ├── lobby_ui.py        # telas do lobby em ASCII
│   ├── host.py            # papel de host/árbitro (UDP)
│   ├── client.py          # papel de jogador comum (UDP)
│   └── ui.py              # tela do jogo (curses)
├── common/
│   ├── __init__.py
│   ├── protocol.py        # codificação/validação das mensagens
│   ├── game_logic.py      # regras do jogo (ciclo determinístico)
│   ├── config.py          # leitura de configuração
│   └── simnet.py          # simulador de perda/atraso (só para testes)
├── tests/                 # testes automáticos (unittest)
├── testes_manuais/        # scripts de teste e de cenários (seção 17)
├── docs/
├── logs/                  # gerado em execução
├── config.example.json
├── requirements.txt
└── README.md
```

## 4. Requisitos e instalação

- Python 3.10 ou superior.
- Rede: processos em máquinas diferentes da mesma rede local. Liberar no firewall a porta TCP do lobby e as portas UDP dos jogadores.
- Bibliotecas: apenas a biblioteca padrão (`socket`, `json`, `logging`, `curses`, entre outras). Em Windows, a interface de terminal usa `pip install windows-curses`.
- Terminal: pelo menos **80 × 24** para a tela do jogo (se for menor, a tela avisa o tamanho necessário).
- Firewall: liberar a porta TCP do lobby e as portas UDP dos jogadores **em todas as máquinas** (o host envia para a porta de cada peer), por exemplo `sudo ufw allow 6001:6003/udp`. Redes que isolam os clientes entre si (comum em Wi-Fi de campus) impedem o jogo; use um roteador próprio ou o hotspot de um celular.

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # contém apenas windows-curses (só é instalado no Windows)
```

## 5. Configuração

Endereços e portas **não ficam no código**: vêm de um arquivo `config.json` na raiz do projeto e podem ser sobrescritos pela linha de comando. A prioridade é **linha de comando > `config.json` > valores padrão**; se não existir `config.json`, valem os padrões. Uma chave desconhecida ou um valor inválido é rejeitado com uma mensagem clara (isso pega erro de digitação).

`config.example.json` (já com os valores padrão):

```json
{
  "lobby": {
    "host": "127.0.0.1",
    "port": 5000,
    "game": { "width": 200, "height": 140, "tick_ms": 100 }
  },
  "peer": {
    "name": null,
    "bind_host": "0.0.0.0",
    "advertise_host": null,
    "udp_port": 6001
  },
  "timeouts": {
    "peer_timeout_ms": 3000,
    "host_timeout_ms": 3000,
    "hello_retry_ms": 500,
    "hello_deadline_ms": 10000,
    "election_timeout_ms": 1500,
    "lobby_ping_ms": 5000,
    "lobby_dead_ms": 15000
  },
  "debug": { "sim_loss": 0.0, "sim_delay_ms": 0, "log_level": "INFO" },
  "anticheat": {
    "enabled": true,
    "verify_code": true,
    "verify_runtime": true,
    "strict_lobby": false,
    "manifest_path": null
  }
}
```

| Chave | Opção da linha de comando | Descrição | Padrão |
|-------|---------------------------|-----------|--------|
| `lobby.host` | `--lobby-host` (ou `--host`) | Onde os jogadores encontram o lobby. No próprio lobby, define a interface em que ele escuta (sem a opção, escuta em todas) | `127.0.0.1` |
| `lobby.port` | `--lobby-port` (ou `--port`) | Porta TCP do lobby | `5000` |
| `lobby.game.*` | (só no `config.json`) | Largura, altura e `tick_ms` da arena. **Definidos pelo lobby** e entregues a todos no `MATCH_START`, para que todos usem valores idênticos | `200`, `140`, `100` |
| `peer.name` | `--name` | Nome do jogador: 1 a 16 caracteres `[A-Za-z0-9_-]`, único no lobby | `Jogador` |
| `peer.bind_host` | `--bind-host` | Interface em que o jogador escuta o UDP | `0.0.0.0` |
| `peer.advertise_host` | `--advertise-host` | IP que o jogador informa aos outros. Se vazio, o lobby usa o IP de origem da conexão TCP | vazio |
| `peer.udp_port` | `--udp-port` | Porta UDP do jogador (1024 a 65535). **Cada jogador precisa de uma porta diferente** quando estão na mesma máquina | `6001` |
| `timeouts.*` | (só no `config.json`) | Prazos de detecção de falha (ver [seção 16](#16-tolerância-a-falhas)) | tabela acima |
| `timeouts.election_timeout_ms` | (só no `config.json`) | Tempo máximo para eleição de novo host após queda do host original | `1500` |
| `debug.sim_loss` | `--sim-loss` | Só para testes: perda de datagramas simulada (0 a 1), nos dois sentidos, no host | `0` |
| `debug.sim_delay_ms` | `--sim-delay-ms` | Só para testes: atraso simulado em cada sentido, no host | `0` |
| `debug.log_level` | `--log-level` | Nível de log (`DEBUG`, `INFO`, ...) | `INFO` |
| `anticheat.enabled` | (só no `config.json`) | Ativa/desativa o sistema de anti-cheat (verificação local sempre obrigatória) | `true` |
| `anticheat.verify_code` | (só no `config.json`) | Verifica integridade do código via manifesto HMAC | `true` |
| `anticheat.verify_runtime` | (só no `config.json`) | Verifica integridade em tempo de execução | `true` |
| `anticheat.strict_lobby` | (só no `config.json`) | Exige prova de integridade no lobby (desafio-resposta) | `false` |
| `anticheat.manifest_path` | `--manifest` | Caminho do arquivo `integrity_manifest.json` | `null` |

O host lê da configuração exatamente estas chaves: `peer.bind_host`, `timeouts.hello_deadline_ms`, `timeouts.peer_timeout_ms`, `timeouts.election_timeout_ms` e, opcionalmente, `debug.sim_loss` e `debug.sim_delay_ms`. O campo `config` da mensagem `MATCH_START` (largura, altura e `tick_ms`) é outra coisa: descreve a arena.

## 6. Como executar

Todos os comandos são executados **a partir da raiz do projeto** (a pasta que contém `main.py`, `lobby/`, `peer/` e `common/`).

### Principais comandos

| Para quê | Comando |
|----------|---------|
| Subir o lobby | `python3 -m lobby.server` |
| Entrar como jogador | `python3 main.py --name Alice --udp-port 6001 --lobby-host IP_DO_LOBBY` |
| Ver a tela do jogo sem rede (demo local) | `python3 main.py --demo` |
| Ver todas as opções | `python3 main.py --help` |
| Rodar os testes automáticos | `python3 -m unittest discover -s tests` |
| Rodar os testes do host e os cenários sem lobby | ver [seção 17](#17-cenários-de-teste) |

Nos comandos, `python3` é o nome usual em Linux; em algumas instalações o equivalente é `python`.

### Início rápido: uma máquina, quatro terminais

Os padrões já servem para jogar na mesma máquina (lobby em `127.0.0.1:5000`, arena 200×140). Só é preciso uma porta UDP **diferente** para cada jogador e um nome diferente:

```bash
# terminal 1: o lobby
python3 -m lobby.server

# terminais 2, 3 e 4: um jogador em cada
python3 main.py --name Alice --udp-port 6001
python3 main.py --name Bob   --udp-port 6002
python3 main.py --name Carol --udp-port 6003
```

Para quatro jogadores, repita com `--name Dave --udp-port 6004`.

### Passo a passo pelo lobby

1. **Suba o lobby** (ele fica rodando e registra tudo em `logs/lobby.log`):
   ```bash
   python3 -m lobby.server
   # ou, escolhendo a porta: python3 -m lobby.server --lobby-port 5000
   ```
2. **Entre como jogador** em cada terminal. Aparece o menu:
   ```
   == Menu ==
     1) Criar partida
     2) Listar partidas / entrar
     3) Testar interface (demo local)
     4) Sair
   ```
3. **O primeiro jogador cria a partida** (opção `1`): informa o nome da sala e o máximo de jogadores (3 ou 4). Ele vira o **host** e cai na sala de espera.
4. **Os demais entram** (opção `2`): a lista mostra as partidas abertas; digite o número da partida. O host vê na sala quem entrou.
5. **Com pelo menos 3 jogadores, o host aperta ENTER** para iniciar. Todos recebem o `MATCH_START`, aparece "PARTIDA INICIANDO!" e começa a contagem regressiva ("Começa em 3 s").
6. **Jogue.** As teclas estão na [seção 7](#7-como-jogar).
7. **No fim**, aperte uma tecla para ver o resultado. Depois de "FIM DA PARTIDA", ENTER volta ao menu, de onde dá para criar ou entrar em outra partida, ou sair (opção `4`).

Na sala de espera, `q` + ENTER sai da sala (se quem sai é o criador, a sala é cancelada para todos).

### Em máquinas diferentes

1. **Descubra o IP da máquina do lobby**: `ip -br a` (ou `hostname -I`). Use o IP da rede local, algo como `192.168.0.10`.
2. **Libere o firewall em todas as máquinas**: TCP `5000` no lobby e UDP `6001` a `6004` nos jogadores (por exemplo, `sudo ufw allow 5000/tcp` e `sudo ufw allow 6001:6004/udp`). O host manda os datagramas para a porta de cada jogador, então **cada jogador** também precisa liberar a sua.
3. **Suba o lobby** na máquina escolhida: `python3 -m lobby.server`.
4. **Em cada máquina de jogador**, aponte para o lobby:
   ```bash
   python3 main.py --name Alice --udp-port 6001 --lobby-host 192.168.0.10
   ```
5. Se a máquina tem mais de um IP (Wi-Fi e cabo, VPN, Docker), informe o IP certo com `--advertise-host 192.168.0.21`. Os endereços entregues no `MATCH_START` precisam ser **IPs numéricos alcançáveis** pelos outros jogadores.

Algumas redes (Wi-Fi de campus, redes públicas) isolam os clientes entre si e impedem o jogo; nesse caso use um roteador próprio ou o hotspot de um celular.

### Usando um `config.json`

Em vez de repetir as opções, copie `config.example.json` para `config.json` e ajuste (`peer.name`, `peer.udp_port`, `lobby.host`). Para usar outro arquivo: `python3 main.py --config meu_config.json`. A linha de comando continua valendo por cima do arquivo.

### Testes automáticos e logs

```bash
python3 -m unittest discover -s tests -v      # protocolo, configuração e demais testes da pasta tests/
```

Cada processo grava o seu log em `logs/`: `logs/<nome do jogador>.log` (o do host traz os ciclos, eliminações e o resumo da partida) e `logs/lobby.log`. O arquivo é **sobrescrito a cada execução**: copie-o depois de cada cenário que for para o relatório (por exemplo, `cp logs/Alice.log logs/cenario_04.log`).

### Problemas comuns

| O que aparece | Causa e solução |
|---------------|-----------------|
| `ModuleNotFoundError: No module named 'common'` (ou `peer`) | O comando foi executado fora da raiz do projeto. Entre na pasta que contém `main.py` |
| `python: comando não encontrado` | Use `python3` |
| `Terminal pequeno: precisa de 78x23` | Aumente a janela do terminal (a tela do jogo precisa de pelo menos 80 × 24) |
| `LOBBY INDISPONIVEL` | O lobby não está rodando, o IP/porta estão errados ou o firewall bloqueia o TCP |
| `NAME_TAKEN: o nome ... já está em uso` | Outro jogador já usa esse `--name`. Escolha outro |
| `outro jogador da sala já usa IP:porta; use outra --udp-port` | Dois jogadores na mesma máquina com a mesma porta UDP. Use `--udp-port` diferente em cada um |
| `Erro de configuracao: chave desconhecida ...` | Erro de digitação no `config.json`. A mensagem diz qual chave |
| A partida termina logo com "Partida encerrada." e o log do jogador diz `o host nao respondeu ao HELLO` | Os datagramas UDP não chegam ao host: firewall do host ou do jogador, IP errado ou rede que isola os clientes |

## 7. Como jogar

| Tecla | Ação |
|-------|------|
| `W` / `↑` | Cima |
| `S` / `↓` | Baixo |
| `A` / `←` | Esquerda |
| `D` / `→` | Direita |
| `Q` | Sair da partida (se quem sai é o host, a partida termina para todos) |

A moto de cada jogador aparece com um símbolo/cor próprio (`0`–`3`); rastros permanecem na tela mesmo após a eliminação. Jogadores eliminados continuam assistindo até o fim da partida.

## Interface 3D

O DualNode conta com uma interface gráfica 3D opcional construída sobre **Panda3D** (cenário monumental, piso espelhado, rastros incandescentes, piloto articulado e shaders GLSL), utilizando o modelo 3D real da moto carregado via `panda3d-gltf` com cache `.bam` e recoloração dinâmica exclusiva dos elementos neon por jogador, rodando em processo separado para nunca bloquear a thread de rede.

### Instalação opcional

```bash
pip install panda3d
```

Se o `panda3d` não estiver instalado (ou se a janela gráfica não puder ser aberta, como em sessão SSH sem servidor gráfico), o jogo faz **fallback automático para a `TerminalUI` (`curses`)** com um aviso e continua jogável normalmente. Jogadores em 3D e em terminal convivem na mesma partida sem nenhuma alteração de rede.

### Seleção de interface e qualidade

| Opção / Variável | Valores | Padrão | Descrição |
|------------------|---------|--------|-----------|
| `--ui` / `DUALNODE_UI` | `3d`, `terminal` | `3d` (se disponível) | Escolhe a interface da partida e da `--demo` |
| `--quality` / `DUALNODE_QUALITY` | `low`, `medium`, `high` | `medium` | Preset gráfico (shaders, bloom, partículas e reflexo planar no `high`) |
| `DUALNODE_OFFSCREEN=1` | `1` / `0` | `0` | Renderiza em buffer offscreen (`p3headlessgl` / `p3tinydisplay`), útil em CI e validação headless |

Exemplos:

```bash
python3 main.py --demo --ui 3d                 # abre a demo local em 3D
python3 main.py --name Alice --ui 3d --quality high
python3 main.py --name Bob --ui terminal       # força o modo terminal clássico
```

### Controles na janela 3D

| Tecla | Ação |
|-------|------|
| `W` / `A` / `S` / `D` ou Setas | Virar a moto (em `CHASE`, `A`/`D` ou `←`/`→` giram relativo à moto) |
| `C` | Alternar câmera (`CHASE` ↔ `OVERVIEW`, ou `SPECTATE` após eliminação) |
| `TAB` | Trocar moto observada no modo `SPECTATE` |
| `F3` | Mostrar/ocultar painel de depuração (FPS, frame time em ms, modo e fase) |
| `Q` / `Esc` (ou fechar a janela) | Sair da partida |

Mais detalhes de arquitetura, benchmark e execução headless em [`docs/UI3D.md`](docs/UI3D.md).

### Créditos e Licença de Assets 3D

- **Modelo da Moto**: **TRON MOTO SDC ( FREE ) by SDC PERFORMANCE™ (Creative Commons Attribution)** — licenciado sob [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/). Os materiais originais de carroceria (preto glossy/fosco e aço) são preservados, com recoloração dinâmica apenas das faixas e aros emissivos por jogador.

## 8. Regras e simulação do jogo

**Arena:** grade de `width × height` (padrão 200 × 140 para o Mapa 2, 40 × 20 para o Mapa 1 legado). Coordenadas `(x, y)` com `x` crescendo para a direita e `y` crescendo para baixo. Direções: `U` (y−1), `D` (y+1), `L` (x−1), `R` (x+1).

**Mapas disponíveis:**
- **Mapa 1 (legado):** 40×20, arena vazia, rastro ilimitado
- **Mapa 2 (padrão):** 200×140, com obstáculos, boost pads, portais e limite de rastro (`MAX_TRAIL_LENGTH_MAPA2`)

**Ciclo:** a cada `tick_ms` (padrão 100 ms, 10 ciclos/s), todas as motos vivas avançam exatamente uma célula.

**Posições iniciais no Mapa 2 (padrão)** (o `pid` é o *slot* atribuído pelo lobby, 0 a 3; o host é sempre o `pid` 0):

| pid | Posição inicial | Direção |
|-----|-----------------|---------|
| 0 | (5, 5) | R |
| 1 | (194, 134) | L |
| 2 | (100, 1) | D |
| 3 | (100, 138) | U |

A célula inicial de cada moto já conta como rastro.

**Elementos do Mapa 2:**
- **Obstáculos:** células intransponíveis geradas proceduralmente (colisão = `WALL`)
- **Boost pads:** ao passar, a moto ganha velocidade extra por alguns ciclos (move 2 células/ciclo)
- **Portais:** pares de células ligadas; ao entrar em um, a moto sai no outro mantendo a direção
- **Limite de rastro:** rastro máximo de `MAX_TRAIL_LENGTH_MAPA2` células; células mais antigas desaparecem

**Algoritmo do ciclo (normativo, executado só pelo host).** Todas as decisões usam o estado do *início* do ciclo, portanto não dependem da ordem dos jogadores:

1. **Direções.** Para cada moto viva, toma-se a última direção desejada recebida (`INPUT` válido mais recente). Se for o sentido oposto ao movimento atual, é ignorada e a moto mantém a direção. Caso contrário, passa a ser a direção atual. Se não houver `INPUT`, mantém a direção.
2. **Alvo.** Cada moto viva calcula `alvo = posição + direção`.
3. **Eliminações** (avaliadas nesta ordem para cada moto; vale a primeira que ocorrer):
   - `WALL`: o alvo está fora da arena.
   - `TRAIL`: o alvo está ocupado por qualquer rastro (de motos vivas ou eliminadas, e inclui a célula atual de cada moto, o que também elimina trocas de posição frente a frente).
   - `HEAD`: duas ou mais motos têm o mesmo alvo; **todas** são eliminadas.
   - `DISC`: desconexão detectada (ver seção 16), aplicada antes de calcular o movimento do ciclo.
4. **Movimento.** As motos que sobreviveram entram no alvo e a célula passa a ser rastro. Motos eliminadas **não avançam**; seus rastros anteriores permanecem.
5. **Fim.** Se restarem 1 moto viva, ela vence (`WIN`). Se restarem 0 (as últimas foram eliminadas no mesmo ciclo), é `DRAW`.

O resultado do ciclo é publicado como um **registro de ciclo** (campo `recs` da mensagem `TICK`, seção 10).

## 9. Protocolo de aplicação: Lobby (TCP)

**Enquadramento:** cada mensagem é um objeto JSON em UTF-8 terminado por `\n` (uma mensagem por linha). Tamanho máximo de linha: 4096 bytes (excedeu → conexão encerrada). Todo objeto tem `"v": 1` (versão) e `"t"` (tipo).

### Jogador → Lobby

| Tipo | Campos | Significado |
|------|--------|-------------|
| `REGISTER` | `name` (1–16 chars `[A-Za-z0-9_-]`), `udp_port` (1024–65535), `udp_host` (opcional) | Registra o jogador. Se `udp_host` faltar, o lobby usa o IP de origem da conexão TCP. |
| `CREATE_MATCH` | `name` (nome da sala), `max_players` (3 ou 4) | Cria partida; o criador é o host (slot 0). |
| `LIST_MATCHES` | (nenhum) | Pede as partidas abertas. |
| `JOIN_MATCH` | `match_id` | Entra em uma partida aberta. |
| `LEAVE_MATCH` | (nenhum) | Sai da partida em que está (antes de iniciar). |
| `START_MATCH` | (nenhum) | Só o criador. Exige ≥ 3 jogadores. |
| `MATCH_END` | `winner` (pid ou `null` em empate) | Host informa o fim da partida. Opcional e melhor esforço: só se a conexão com o lobby ainda estiver aberta. |
| `HOST_MIGRATED` | `match_id`, `host_slot`, `epoch` | Novo host informa ao lobby que assumiu a partida (após eleição). |
| `INTEGRITY_PROOF` | `nonce`, `bundle_hash`, `hmac`, `files` | Resposta ao desafio de integridade do lobby (HMAC do manifesto de arquivos). |
| `PING` / `PONG` | (nenhum) | Verificação de vida, nos dois sentidos. |

### Lobby → Jogador

| Tipo | Campos | Significado |
|------|--------|-------------|
| `REGISTER_OK` | `player_id` | Registro aceito. |
| `MATCH_CREATED` | `match_id`, `slot` | Partida criada. |
| `MATCH_LIST` | `matches`: lista de `{match_id, name, host_name, players, max_players}` | Partidas abertas. |
| `JOIN_OK` | `match_id`, `slot`, `players`: lista de `{slot, name}` | Entrada confirmada. |
| `PLAYER_JOINED` / `PLAYER_LEFT` | `slot`, `name` | Mudança na sala em que o jogador está. |
| `MATCH_CANCELLED` | `reason` | Partida cancelada (ex.: criador saiu antes do início). |
| `MATCH_START` | `match_id`, `host_slot` (=0), `config` `{width, height, tick_ms}`, `players`: lista de `{slot, name, host, port}` | Início. Contém tudo o necessário para a fase UDP. |
| `INTEGRITY_CHALLENGE` | `nonce` | Desafio de integridade: o jogador deve responder com `INTEGRITY_PROOF`. |
| `INTEGRITY_OK` | (nenhum) | Verificação de integridade aprovada. |
| `ERROR` | `code`, `msg` | Falha ao processar a requisição. |

**Códigos de `ERROR`:** `BAD_FORMAT`, `UNKNOWN_TYPE`, `BAD_STATE`, `INVALID_PARAM`, `NAME_TAKEN`, `MATCH_NOT_FOUND`, `MATCH_FULL`, `MATCH_STARTED`, `NOT_CREATOR`, `NOT_ENOUGH_PLAYERS`.

Exemplo de `MATCH_START`:

```json
{"v":1,"t":"MATCH_START","match_id":"m7","host_slot":0,
 "config":{"width":40,"height":20,"tick_ms":100},
 "players":[{"slot":0,"name":"Alice","host":"192.168.0.21","port":6001},
            {"slot":1,"name":"Bob","host":"192.168.0.22","port":6002},
            {"slot":2,"name":"Carol","host":"192.168.0.23","port":6003}]}
```

## 10. Protocolo de aplicação: Partida (UDP)

**Formato:** um objeto JSON UTF-8 por datagrama, no máximo **1200 bytes** (evita fragmentação IP). Campos comuns: `v` (versão, 1), `t` (tipo), `m` (`match_id`), `pid` (slot do remetente). Todo datagrama é validado antes de ser processado (seção 13).

### Mensagens

| Tipo | Sentido | Campos | Significado |
|------|---------|--------|-------------|
| `HELLO` | peer → host | `pid` | "Estou pronto." Reenviado a cada `hello_retry_ms` até chegar `WELCOME`. |
| `WELCOME` | host → peer | `pid` (do host), `state`: `{width, height, tick_ms, players:[{pid,x,y,dir}]}`, `countdown_ms` | Estado inicial. Idempotente: respondido a cada `HELLO` recebido. |
| `INPUT` | peer → host | `pid`, `iseq` (inteiro crescente, a partir de 1), `dir` (`U`/`D`/`L`/`R`), `ack` (último ciclo aplicado, 0 se nenhum) | Direção desejada, **enviada em todo ciclo**, mesmo sem mudança. Serve como comando, confirmação e sinal de vida. |
| `TICK` | host → peer | `recs`: lista de registros de ciclo (consecutivos, no máximo 8) | Resultados dos ciclos. Enviado a cada `tick_ms` **desde o `WELCOME`** até o fim: na espera dos demais jogadores e na contagem vai com `recs` vazio (sinal de vida). Durante o jogo, cada peer recebe a janela que corresponde ao seu `ack`. |
| `ABORT` | host → peers | `reason` (`host saiu`, `host interrompido (Ctrl+C)` ou `jogadores insuficientes`) | Host encerra a partida de forma controlada. Enviado 3 vezes, com 50 ms entre elas, apenas a peers conectados. É melhor esforço: os peers também detectam por timeout. |
| `ELECTION` | peer → peer | `pid`, `epoch`, `tick`, `alive` | Candidata-se a novo host; inclui último ciclo conhecido e se está vivo. |
| `ELECTION_OK` | peer → peer | `pid`, `epoch`, `tick`, `alive` | Aceita candidatura do remetente (mesmo formato de `ELECTION`). |
| `NEW_HOST` | peer → peer | `pid`, `epoch`, `tick` | Anuncia o novo host eleito; todos atualizam seu estado e passam a enviar `INPUT` para ele. |

**Registro de ciclo** (elemento de `recs`):

```json
{"n": 42,
 "mv": [[0,17,5],[1,22,14]],
 "el": [[2,"TRAIL"],[3,"HEAD"]],
 "end": null}
```

| Campo | Significado |
|-------|-------------|
| `n` | Número do ciclo (começa em 1, estritamente consecutivo). |
| `mv` | Novas posições `[pid, x, y]` das motos que se moveram neste ciclo. |
| `el` | Eliminações `[pid, motivo]`; motivo ∈ `WALL`, `TRAIL`, `HEAD`, `DISC`. |
| `end` | `null`, ou `{"result":"WIN","winner":pid}`, ou `{"result":"DRAW"}`. |

### Confiabilidade sobre UDP (garantias implementadas na aplicação)

O UDP não garante entrega, ordem nem ausência de duplicatas. O protocolo resolve isso sem retransmissão por temporizador:

1. **Ordem e duplicatas:** cada registro tem um `n` consecutivo. O peer aplica **apenas** o registro `n = último_aplicado + 1`; registros com `n` menor ou igual são descartados (duplicata) e com `n` maior são ignorados até o anterior chegar.
2. **Recuperação de perdas (confirmação cumulativa + redundância):** todo `INPUT` carrega `ack`. A cada ciclo, o host envia a cada peer os registros de `ack + 1` até `min(ciclo_atual, ack + 8)`. Assim, se um `TICK` se perde, o seguinte já repete os registros que faltam, e um peer atrasado se atualiza até 8 ciclos por datagrama.
3. **Entrada idempotente:** o `INPUT` é estado ("a direção desejada é X"), não evento. A perda de um `INPUT` é compensada pelo seguinte; o host usa o de maior `iseq` (reordenados/antigos são descartados).
4. **Handshake:** `HELLO` é reenviado até chegar `WELCOME`; o host responde `WELCOME` a **todo** `HELLO` válido, inclusive repetido (o `WELCOME` anterior pode ter se perdido).
5. **Sinal de vida:** o peer manda `INPUT` a todo ciclo e o host manda `TICK` a todo `tick_ms`, **desde o `WELCOME`**: enquanto o host espera os outros jogadores e durante a contagem, o `TICK` vai vazio. Sem isso, um peer que se apresenta cedo esgotaria o `host_timeout` esperando um peer lento.
6. **Fim confiável:** após o registro com `end`, o host entra em `ENDING` e continua enviando-o, só a quem ainda não confirmou, até todos os peers conectados confirmarem (`ack` ≥ `n` final) ou até `peer_timeout_ms`. Os peers continuam enviando `INPUT` com o `ack` final por cerca de 2 s depois do fim. Peers que morreram no jogo, mas ainda estão conectados, também confirmam.
7. **Encerramento:** o `ABORT` é enviado em 3 rajadas espaçadas; como é melhor esforço, quem não o receber detecta a falta de `TICK` pelo próprio timeout.

### Parâmetros do protocolo

| Parâmetro | Valor padrão | Onde |
|-----------|--------------|------|
| `tick_ms` | 100 ms (10 ciclos/s) | `lobby.game`, entregue no `MATCH_START` |
| Contagem regressiva | 3000 ms (30 `TICK` vazios) | constante `COUNTDOWN_MS` |
| `hello_retry_ms` | 500 ms | cliente |
| `hello_deadline_ms` | 10000 ms | `timeouts` |
| `peer_timeout_ms` | 3000 ms (30 `INPUT` seguidos perdidos) | `timeouts` |
| `host_timeout_ms` | 3000 ms | `timeouts` (cliente) |
| `election_timeout_ms` | 1500 ms | `timeouts` |
| Janela de registros por `TICK` | 8 | constante `JANELA` |
| Tamanho máximo do datagrama | 1200 bytes | constante `MAX_DATAGRAMA` |
| Reajuste do relógio do ciclo | atraso maior que 5 ciclos | constante `TOLERANCIA_ATRASO` |

## 11. Eleição de Host e Anti-Cheat

### 11.1 Eleição de Host (Migração)

Se o host original cai (processo morto, rede, `Q` ou `Ctrl+C`), os peers restantes iniciam uma **eleição determinística** para escolher um novo host. O processo:

1. **Detecção**: peers param de receber `TICK` por `host_timeout_ms` (padrão 3 s).
2. **Candidatura**: cada peer vivo envia `ELECTION` (broadcast UDP) com seu `pid`, `epoch` (incrementado a cada eleição), `tick` (último ciclo aplicado) e `alive` (bool).
3. **Votação**: peers recebem `ELECTION` de outros, validam (origem, `match_id`, `epoch`, tipos) e respondem com `ELECTION_OK` se aceitam a prioridade do candidato.
4. **Prioridade determinística** (maior tupla vence):
   - Maior `tick` conhecido (continuidade de histórico)
   - Vivo (`alive=True`) antes de espectador (`alive=False`)
   - Menor `pid` como desempate
5. **Anúncio**: o vencedor envia `NEW_HOST` com seu `pid`, `epoch` e `tick`. Todos atualizam o endereço do host e passam a enviar `INPUT` para ele.
6. **Reconstrução de estado**: o novo host reconstrói o estado do jogo a partir do último `TICK` conhecido (até 8 ciclos de histórico) e continua a simulação.

O `epoch` evita eleições concorrentes: apenas a eleição com maior `epoch` é considerada válida. Se houver empate de `epoch`, a prioridade acima decide.

### 11.2 Anti-Cheat (Integridade de Código)

O sistema implementa verificação de integridade em duas camadas:

#### Verificação Local (Obrigatória, na inicialização)
- Ao iniciar, `main.py` calcula HMAC-SHA256 de todos os arquivos `.py` do projeto (exceto `__pycache__`, `logs/`, `tmp/`, `.git/`, `.venv/`) usando uma chave derivada do próprio código-fonte.
- Compara com `integrity_manifest.json` (gerado na build/entrega). Se divergir, o processo aborta com código 1.
- Não pode ser desativado (`anticheat.enabled` não afeta esta verificação).

#### Verificação Remota (Opcional, via Lobby)
- Configurada por `anticheat.strict_lobby = true`.
- Lobby envia `INTEGRITY_CHALLENGE` com `nonce` aleatório.
- Jogador responde com `INTEGRITY_PROOF` contendo:
  - `nonce` (eco)
  - `bundle_hash` (hash do manifesto)
  - `hmac` (HMAC-SHA256 do `nonce + bundle_hash` com chave secreta derivada do manifesto)
  - `files` (lista de arquivos e hashes individuais)
- Lobby verifica o HMAC e compara com manifesto conhecido. Se falhar, desconecta o jogador.

**Chaves HMAC**: A chave secreta é derivada do manifesto de integridade (arquivos + hashes), não do código-fonte bruto. Isso impede que um atacante com acesso ao repositório forge a prova sem conhecer o manifesto oficial de entrega.

### 11.3 Códigos de `ERROR` Adicionais

Além dos códigos da seção 9:
- `INTEGRITY_FAILED`: prova de integridade inválida ou arquivo modificado
- `ELECTION_CONFLICT`: eleição com `epoch` inválido ou conflitante

## 12. Máquinas de estados

### Sessão com o lobby (lado do lobby, por conexão TCP)

```mermaid
stateDiagram-v2
    [*] --> CONNECTED: accept()
    CONNECTED --> REGISTERED: REGISTER ok
    REGISTERED --> IN_ROOM: CREATE_MATCH / JOIN_MATCH ok
    IN_ROOM --> REGISTERED: LEAVE_MATCH / MATCH_CANCELLED
    IN_ROOM --> IN_GAME: MATCH_START
    CONNECTED --> [*]: timeout / fechamento
    REGISTERED --> [*]: desconexão
    IN_ROOM --> [*]: desconexão (remove da sala)
    IN_GAME --> REGISTERED: MATCH_END
    IN_GAME --> [*]: desconexão
```

| Estado | Mensagens aceitas | Qualquer outra |
|--------|-------------------|----------------|
| `CONNECTED` | `REGISTER`, `PONG` | `ERROR BAD_STATE` |
| `REGISTERED` | `LIST_MATCHES`, `CREATE_MATCH`, `JOIN_MATCH`, `PONG` | `ERROR BAD_STATE` |
| `IN_ROOM` | `LEAVE_MATCH`, `START_MATCH` (criador), `LIST_MATCHES`, `PONG` | `ERROR BAD_STATE` |
| `IN_GAME` | `MATCH_END` (host, opcional), `HOST_MIGRATED`, `INTEGRITY_PROOF` | ignorada. O lobby **não** envia `PING` a quem está em partida; um pedido de menu (`LIST_MATCHES`, `CREATE_MATCH` ou `JOIN_MATCH`) devolve o jogador ao menu |

### Jogador comum (peer ≠ host) durante a partida

```mermaid
stateDiagram-v2
    [*] --> JOINING: recebeu MATCH_START
    JOINING --> READY: WELCOME
    JOINING --> ABORTED: hello_deadline / ABORT
    READY --> PLAYING: primeiro TICK com recs
    PLAYING --> SPECTATING: própria moto eliminada
    PLAYING --> FINISHED: registro com end
    SPECTATING --> FINISHED: registro com end
    READY --> ABORTED: sem TICK por host_timeout / ABORT
    PLAYING --> ABORTED: sem TICK por host_timeout / ABORT
    SPECTATING --> ABORTED: sem TICK por host_timeout / ABORT
    FINISHED --> [*]
    ABORTED --> [*]
```

### Host durante a partida

```mermaid
stateDiagram-v2
    [*] --> COLLECTING: recebeu MATCH_START
    COLLECTING --> COUNTDOWN: todos HELLO ou hello_deadline
    COUNTDOWN --> RUNNING: countdown_ms esgotado
    RUNNING --> ENDING: ciclo com end
    ENDING --> FINISHED: todos confirmaram ou peer_timeout
    COLLECTING --> ABORTED: nenhum peer se apresentou / saída do host
    COUNTDOWN --> ABORTED: saída do host
    RUNNING --> ABORTED: saída do host
    FINISHED --> [*]
    ABORTED --> [*]
```

- `COLLECTING`: responde `HELLO` com `WELCOME` e, a cada `tick_ms`, manda `TICK` vazio aos peers que já se apresentaram. Sai quando todos se apresentaram ou o `hello_deadline_ms` acaba. Quem não enviou `HELLO` é tratado como desconectado e eliminado (`DISC`) no ciclo 1; se **nenhum** peer se apresentou, a partida é abortada (`jogadores insuficientes`).
- `COUNTDOWN`: envia 30 `TICK` vazios (sinal de vida), um por `tick_ms`, durante `countdown_ms`. A contagem ainda aceita `HELLO` repetido.
- `RUNNING`: a cada `tick_ms`, verifica os timeouts de peers, aplica o algoritmo da seção 8, grava o registro no histórico e envia a cada peer a janela de registros que corresponde ao seu `ack`.
- `ENDING`: reenvia o registro final apenas a quem ainda não confirmou, até todos confirmarem ou o `peer_timeout_ms` acabar. A tecla `Q` aqui só interrompe a espera: o resultado real da partida é preservado.
- `ABORTED`: o host saiu antes do fim da partida (`Q` ou `Ctrl+C`) ou nenhum peer apareceu. Envia `ABORT` e encerra.

## 13. Mensagens inválidas, inesperadas ou ausentes

### UDP (partida)

Todo datagrama recebido pelo host passa por estas checagens, nesta ordem (das mais baratas às mais caras). Se alguma falhar, ele é **descartado em silêncio** e o motivo vai para o log de depuração.

| # | Checagem | Descarta quando |
|---|----------|-----------------|
| 1 | Tamanho | Maior que 1200 bytes |
| 2 | Decodificação | Não é UTF-8, não é JSON, não é um objeto, `v` diferente de 1 ou campo obrigatório ausente |
| 3 | Partida | `m` é de outra partida |
| 4 | Identificador | `pid` não é um número inteiro |
| 5 | Origem | O endereço (IP e porta) não pertence a nenhum peer da partida |
| 6 | Coerência | O `pid` informado não é o do endereço de origem (um peer se passando por outro) |
| 7 | Estado | O tipo de mensagem não é aceito no estado atual (por exemplo, `HELLO` durante o jogo) |

Dentro de um `INPUT` que passou pelas checagens, o host ainda exige: `iseq` e `ack` inteiros (booleanos não valem) e `ack` não negativo; `dir` em `U`, `D`, `L` ou `R`; e `iseq` maior que o último aceito (repetido ou atrasado é descartado). O `ack` aceito nunca passa do tamanho do histórico e nunca retrocede.

| Situação | Tratamento |
|----------|------------|
| Direção oposta ao movimento atual | Ignorada pelo host; a moto mantém a direção. |
| `INPUT` de peer já eliminado no jogo | Só atualiza o `ack` e a vida do peer; a direção não tem efeito. |
| `INPUT` ou `HELLO` de peer já dado como desconectado (`DISC`) | Ignorado: quem caiu não volta à partida. |
| `HELLO` repetido | Reenviar `WELCOME` (idempotente). |
| `TICK`, `WELCOME` ou `ABORT` de endereço que não é o do host (no peer) | Descartar. |
| `TICK` com `n` repetido ou do futuro (no peer) | Repetido: descartar. Futuro: ignorar até receber o anterior. |
| **Ausência** de `INPUT` válido por `peer_timeout_ms` | Host elimina a moto com `DISC`. |
| **Ausência** de `HELLO` até `hello_deadline_ms` | `DISC` no ciclo 1; se ninguém se apresentar, `ABORT`. |
| **Ausência** de `TICK` por `host_timeout_ms` | Peer encerra a partida (`HOST_LOST`). |
| **Ausência** da confirmação do fim até `peer_timeout_ms` | Host desiste de esperar e devolve o resultado. |

Nunca se responde com erro a UDP inválido: isso evitaria amplificação e *loops* entre implementações.

### TCP (lobby)

| Situação | Tratamento |
|----------|------------|
| Linha que não é JSON válido | `ERROR BAD_FORMAT`; após 3 consecutivas, fecha a conexão. |
| `t` desconhecido | `ERROR UNKNOWN_TYPE`. |
| Mensagem válida no estado errado | `ERROR BAD_STATE`, sem alterar o estado. |
| Parâmetro fora da faixa (ex.: `max_players = 7`) | `ERROR INVALID_PARAM`. |
| Linha maior que 4096 bytes | Fecha a conexão. |
| Cliente sem responder `PING` por `lobby_dead_ms` | Lobby fecha e remove o jogador (se estava em sala, notifica com `PLAYER_LEFT`). |
| Lobby sem resposta a uma requisição (jogador) | Jogador reexibe o menu e permite tentar de novo; após `lobby_dead_ms` sem nenhum dado, considera o lobby indisponível. |

## 14. Escolha do protocolo de transporte

**Lobby: TCP.** O tráfego é esporádico (registro, listar, entrar), exige entrega e ordem (não faz sentido perder um `JOIN_MATCH` ou receber `MATCH_START` antes do `PLAYER_JOINED`) e o fechamento da conexão é um indicador natural de que o jogador saiu. O custo extra do TCP é irrelevante nessa frequência.

**Partida: UDP.** O jogo é de tempo real e gera um fluxo contínuo de mensagens pequenas (10 ciclos/s). Em um jogo assim, o dado mais novo importa mais que o antigo:

- No TCP, a perda de um segmento bloqueia a entrega de tudo o que chegou depois (*head-of-line blocking*) até a retransmissão, o que congelaria a partida de todos justamente por um dado que já está obsoleto.
- Aqui o protocolo já é naturalmente tolerante a perdas: o `INPUT` é estado e o `TICK` repete registros pendentes. Portanto, o UDP basta, e a confiabilidade necessária (ordem, duplicatas, recuperação) é implementada na aplicação de forma simples (seção 10), sem pagar o bloqueio do TCP.
- Menos conexões: com 4 jogadores em malha de TCP seriam 6 conexões a estabelecer e monitorar; com UDP basta um socket por processo.

**Custo/limitação assumida:** a lógica de confiabilidade fica no código do grupo. Sem *congestion control*, o que é aceitável nessa escala (4 jogadores, pacotes < 1200 bytes, poucas dezenas de datagramas/s).

## 15. Consistência de estado

**Requisito:** todos os jogadores devem chegar ao mesmo resultado (quais motos colidiram, em que ciclo e quem venceu).

**Decisão:** o **host é a única autoridade do estado**. Só ele executa o algoritmo da seção 8. Os outros jogadores não simulam colisões: apenas enviam suas direções e aplicam, **na ordem dos ciclos**, os registros publicados. Como todos aplicam a mesma sequência de registros (garantida por `n` consecutivo e pela recuperação de perdas), não há como divergirem.

**Por que não simulação distribuída (lockstep) em que cada par calcula o estado?**

| | Host autoritativo (escolhido) | Lockstep (todos simulam) |
|---|---|---|
| Consistência | Garantida por construção | Exige que todos recebam todas as entradas de cada ciclo |
| Atraso | O jogo anda no ritmo do host; atraso de um peer não trava os demais | O ciclo só avança quando a entrada do mais lento chega (ou exige regra de timeout que todos precisam aplicar igual) |
| Desconexão | O host decide e publica um único `DISC` | Todos precisam **concordar** sobre em qual ciclo o jogador saiu |
| Complexidade | Baixa | Alta |
| Ponto único de falha | Sim (o host) | Não |

O ponto único de falha é aceito pelo enunciado, desde que a falha do host encerre a partida de forma controlada (seção 16). A principal desvantagem é a **latência**: a direção de um peer leva até meio RTT para chegar ao host e o resultado leva outro meio RTT para voltar. Em LAN isso é inferior a 1 ciclo (100 ms). O host joga com atraso zero, uma vantagem conhecida e documentada.

## 16. Tolerância a falhas

| Falha | Detecção | Comportamento |
|-------|----------|---------------|
| **Lobby cai antes do início** | Jogador: erro de TCP ou sem `PING` por `lobby_dead_ms` | Jogador informa que o lobby está indisponível; partidas ainda não iniciadas não prosseguem. Com o lobby de volta, a primeira ação no menu pode avisar "LOBBY INDISPONIVEL" (a conexão antiga estava morta); ela é fechada e a ação seguinte reconecta e registra o jogador de novo. |
| **Lobby cai durante a partida** | Não afeta a partida | O jogo não usa o TCP do lobby depois do `MATCH_START`. |
| **Peer cai durante a partida** (processo morto, rede) | Host: sem `INPUT` válido por `peer_timeout_ms` (3 s) | Host elimina a moto com `DISC` no próximo ciclo, **uma vez só**; o rastro permanece e a partida continua. Depois disso, deixa de enviar `TICK` a ele e ignora seus datagramas. Se sobrar só o host, ele vence. |
| **Peer não se apresenta** | Host: sem `HELLO` por `hello_deadline_ms` | `DISC` no ciclo 1. Se **nenhum** peer se apresentar, `ABORT` com o motivo `jogadores insuficientes`. |
| **Peer entra devagar** | Os demais já se apresentaram | O host manda `TICK` vazio a quem já entrou, para que não desista durante a espera. |
| **Peer eliminado no jogo e depois some** | Host: sem `INPUT` | Nenhum `DISC` falso: só se elimina quem ainda está vivo. |
| **Último `TICK` perdido** | Host: `ack` do peer menor que o último ciclo | O host reenvia o registro final até confirmar (`ENDING`). |
| **Host sai voluntariamente** (`Q` ou `Ctrl+C`) antes do fim | Ação do usuário | `ABORT` (3 vezes) aos peers conectados, em qualquer fase. Depois do fim da partida, só para de esperar e o resultado real é preservado. |
| **Host cai sem avisar** (processo morto, rede) | Peers: sem `TICK` por `host_timeout_ms` (3 s) | Peers iniciam **eleição de novo host** (seção 11.1). Se eleição suceder, partida continua com novo host; se falhar (ex.: só 1 peer vivo), encerra com `HOST_LOST`. |
| **`ABORT` perdido** | Peers: sem `TICK` por `host_timeout_ms` | O mesmo caminho da queda do host: o `ABORT` só acelera o aviso. |
| **Perda de pacotes UDP** | `ack` atrasado no host | Recuperação automática pela janela de registros dos `TICK`. |
| **Peer lento** (mas vivo) | `ack` atrasando | Recebe até 8 ciclos por datagrama para se atualizar. Se parar de enviar `INPUT` por 3 s, é tratado como desconectado. |
| **Integridade de código violada** | Verificação local (inicialização) ou desafio do lobby | Processo aborta imediatamente (local) ou lobby desconecta jogador (remoto). Partida continua sem o jogador trapaceiro. |

Nenhum jogador fica travado indefinidamente: todo estado de espera tem um prazo (`hello_deadline_ms`, `peer_timeout_ms`, `host_timeout_ms`, `election_timeout_ms`).

## 17. Cenários de teste

Registrar logs/capturas de cada cenário no relatório técnico. O critério de aprovação é sempre o mesmo: **todos os processos terminam com o mesmo resultado e as mesmas eliminações, nos mesmos ciclos.**

| # | Cenário | Como reproduzir | Resultado esperado |
|---|---------|-----------------|--------------------|
| 1 | **Partida completa** (3 e 4 jogadores) | Lobby + 3 ou 4 jogadores; criar, entrar, iniciar e jogar até o fim | Todos exibem o mesmo ciclo de cada eliminação e o mesmo vencedor |
| 2 | **Colisão frontal / mesmo ciclo** | Dois jogadores direcionados à mesma célula | Ambos `HEAD` no mesmo `n`; todos concordam |
| 3 | **Empate** | Últimos vivos eliminados no mesmo ciclo | `end: DRAW` em todos |
| 4 | **Desconexão de peer** | `kill -9` em um jogador no meio da partida | Após ~3 s o host publica `DISC`; os demais continuam |
| 5 | **Falha do lobby** | Encerrar o lobby com a partida em andamento | A partida segue até o fim sem interrupção |
| 6 | **Falha do host com eleição** | `kill -9` no host (jogador 0) com ≥2 peers vivos | Em ~3 s os peers elegem novo host; partida continua e termina normalmente |
| 7 | **Saída voluntária do host** | `Q` na contagem, `Q` no jogo e `Ctrl+C` no jogo | Os peers recebem o `ABORT` na hora, com o motivo |
| 8 | **Perda de pacotes e atraso** | `sim` no host: 20% de perda, depois 20% com 80 ms de atraso | Jogo segue e todos terminam com o mesmo resultado |
| 9 | **Último `TICK` perdido** | Um peer descarta os `TICK` que carregam o fim | O host insiste e o peer recebe o resultado (ou o host desiste depois do prazo) |
| 10 | **Peer lento na entrada** | Abrir um dos peers só depois de ~8 s | Os que já entraram esperam sem desistir; o atrasado entra no prazo ou vira `DISC` |
| 11 | **Mensagens inválidas** | Enviar datagramas/linhas malformados (ex.: `echo '{"x":1}' \| nc -u host 6001`; `nc host 5000`) | UDP descartado; TCP responde `ERROR`; nada trava |
| 12 | **Máquinas diferentes** | Lobby e jogadores em máquinas distintas da mesma rede | Mesmo comportamento do cenário 1 |
| 13 | **Cancelamento na sala** | Criador sai antes de iniciar | `MATCH_CANCELLED` para os demais |
| 14 | **Eleição de host** | Host cai (`kill -9`) com 3 peers vivos; um peer tem `tick` maior | Peer com maior `tick` vence; `NEW_HOST` broadcast; partida continua |
| 15 | **Anti-cheat local** | Modificar um arquivo `.py` do projeto antes de rodar | Processo aborta na inicialização com erro de integridade |
| 16 | **Anti-cheat remoto (strict_lobby)** | `anticheat.strict_lobby=true`, jogador envia `INTEGRITY_PROOF` inválido | Lobby desconecta jogador com `INTEGRITY_FAILED` |
| 17 | **Mapa 2 (obstáculos, boost, portais)** | Partida com arena 200×140 (padrão) | Obstáculos causam `WALL`, boost pads dão velocidade extra, portais teletransportam |

### Testes do módulo do host (sem o lobby)

A pasta `testes_manuais/` traz scripts que exercitam o host e o cliente sem depender do lobby, com um arquivo `match_start.json` no mesmo formato da mensagem `MATCH_START`. Rodar sempre a partir da raiz, com `python3 -m`, **sem** a extensão `.py`:

```bash
# testes unitários (sem rede): cada um termina com "ok"
for n in 2 3 7 8 9 10 11 12; do python3 -m testes_manuais.teste_passo$n | tail -1; done

# partida entre máquinas, sem o lobby (o host é o primeiro IP)
python3 -m testes_manuais.gerar_match_start IP_HOST IP_PEER1 IP_PEER2
python3 -m testes_manuais.teste_peer12 match_start.json --pid 1      # em cada máquina de peer (--pid 2, ...)
python3 -m testes_manuais.teste_host12 match_start.json              # na máquina do host (--sem-tela, --sim-loss, --sim-delay-ms)
```

Quando um peer não conecta, o que olhar:

| O que aparece | Causa provável |
|---------------|----------------|
| O peer imprime `sem WELCOME` e o log do host tem `origem desconhecida` | Os datagramas chegam de um IP diferente do `match_start` (VPN, Docker, duas interfaces). Use o IP que o log mostra |
| `sem WELCOME` e o log do host não mostra nada | Os pacotes não chegam: firewall, IP do host errado ou rede que isola os clientes. Testar com `nc -u -l 6001` no host e `nc -u IP 6001` no peer |
| O peer recebe o `WELCOME` e depois `host sumiu` | O firewall **do peer** bloqueia o UDP de volta |

## 18. Decisões de projeto e limitações

**Decisões**

- Host autoritativo, determinístico e com algoritmo de ciclo independente da ordem dos jogadores (seção 8).
- `INPUT` como estado, `TICK` com janela de registros e `ack` cumulativo, em vez de retransmissão por temporizador (seção 10).
- Relógio do ciclo monotônico, agendando cada ciclo a partir do anterior, para que um atraso pontual não se acumule.
- Fim confiável (`ENDING`) e sinal de vida desde o `WELCOME`, para que nem o último `TICK` perdido nem um peer lento deixem alguém sem o resultado ou desistindo.
- Saída controlada do host (`ABORT` em rajada de 3, espaçada), com o timeout do cliente como garantia.
- **Eleição de host determinística** (seção 11.1): prioridade por `tick` conhecido > vivo > menor `pid`, com `epoch` para evitar conflitos.
- **Anti-cheat em duas camadas** (seção 11.2): verificação local obrigatória (HMAC do manifesto) + desafio-resposta opcional via lobby.
- **Mapa 2 padrão** (200×140): obstáculos, boost pads, portais e limite de rastro para gameplay mais rico.
- JSON como formato de mensagem: legível para depuração e permitido pelo enunciado. Em contrapartida, ocupa mais bytes que um formato binário; ainda assim, os datagramas ficam bem abaixo de 1200 bytes.
- Configuração do jogo (arena, velocidade) centralizada no lobby e entregue em `MATCH_START`, para que todos os participantes usem valores idênticos.
- HMAC para autenticação UDP preparado em `protocol.py` (funções `compute_udp_hmac`, `verify_udp_hmac`, `add_hmac_to_msg`), pendente de distribuição de `session_key` via `MATCH_START`.

**Limitações conhecidas**

- **Eleição de host**: se o host cair e houver apenas 1 peer vivo, a partida termina (não há com quem eleger). Com ≥2 peers, a eleição prossegue.
- O host tem latência zero em relação aos demais (vantagem conhecida).
- **Janela contra atraso da rede.** O `ack` que o host conhece está sempre uma ida e volta atrasado, e a janela cobre 8 ciclos (800 ms). Com atraso de ida e volta menor que isso, tudo funciona. Medimos com atraso simulado: 1,2 s de ida e volta deixa os peers atrasados, mas eles terminam com o resultado certo; com 2 s, eles não alcançam o host antes de ele encerrar. Em rede local o atraso é de poucos milissegundos. A saída seria aumentar a janela (cabem cerca de 14 registros em 1200 bytes) ou compactar o formato.
- **O fim não tem garantia absoluta.** O host nunca tem certeza de que um peer soube o resultado: se todos os reenvios se perderem, ele desiste depois do prazo (é o problema dos dois generais). Com 30% de perda, perder 8 `TICK` seguidos é cerca de 0,007%.
- Anti-cheat remoto depende de `anticheat.strict_lobby=true` e manifesto oficial; sem isso, só a verificação local atua.
- Sem controle de congestionamento UDP, o que é aceitável nesta escala (4 jogadores, pacotes < 1200 bytes, poucas dezenas de datagramas/s).
- Se um peer trocar de direção duas vezes dentro do mesmo ciclo, só a última direção válida é considerada.
- O processo do jogador trata a partida em um único laço e não atende o TCP do lobby durante ela.
- Sem suporte a NAT/Internet; o alvo é uma rede local.
- HMAC UDP não ativado por falta de distribuição segura de `session_key` (exigiria TLS no lobby ou troca de chaves Diffie-Hellman).

**Principais dificuldades encontradas**

- *Host:* a deriva do relógio ao dormir um intervalo fixo por ciclo; o último datagrama perdido, que deixava um peer sem o resultado; um peer lento que desistia durante a espera dos demais (só apareceu ao testar com IPs diferentes); a validação de origem, que exige que cada peer envie do mesmo socket em que escuta; e o conflito entre `print` e a tela do terminal, resolvido com log em arquivo.
- *Eleição:* convergência determinística entre peers com estados ligeiramente diferentes (rede, timing); reconstrução de estado a partir de histórico parcial (`TICK` com janela de 8).
- *Anti-cheat:* geração de manifesto reproduzível; deriva de hashes entre ambientes; HMAC sem chave secreta compartilhada de forma segura.
- *Mapa 2:* geração procedural determinística de obstáculos/boosts/portais sincronizada entre todos os peers via seed do `MATCH_START`.

## 19. Equipe

| Nome | Matrícula | Responsabilidades |
|------|-----------|-------------------|
| Washington Matheus Almeida Xavier | 252024622 | **Host da partida** (`peer/host.py`): handshake, ciclo fixo, `TICK` com janela de `ack`, detecção de queda de jogadores, fim confiável e saída controlada. **Interfaces de terminal**: tela do jogo (`peer/ui.py`) e telas do lobby (`peer/lobby_ui.py`). Simulador de perda e atraso de rede (`common/simnet.py`) e scripts de teste do host (`testes_manuais/`) |
| Luiz Eduardo Nandes Duarte | 252009134 | **Protocolo e fluxo do jogador**: codificação e validação das mensagens UDP e TCP (`common/protocol.py`), configuração (`common/config.py`), cliente do lobby (`peer/lobby_client.py`) e ponto de entrada com os menus e o fluxo do jogador (`main.py`). Testes de protocolo e de configuração |
| Pablo Rafael Nunes Oliveira | 221003986 | **Cliente da partida** (`peer/client.py`): jogador comum com handshake e reenvio do `HELLO`, `INPUT` a cada ciclo, aplicação dos `TICK` em ordem, detecção de queda do host e reação ao `ABORT`, confirmação do fim da partida |
| Sara da Silva Menezes | 202038281 | **Regras do jogo** (`common/game_logic.py`): ciclo determinístico, colisões (parede, rastro e mesma célula), eliminação por desconexão, vitória e empate |
| Vitor Ivan Gonçalves de Oliveira | 231036309 | **Servidor de lobby** (`lobby/server.py`, TCP): registro de jogadores, salas, entrega do `MATCH_START`, verificação de vida (`PING`) e tratamento de erros do protocolo |

Universidade de Brasília, disciplina de Redes de Computadores. Professor Roberto Vitor Rodrigues Filho. Grupo B7.

---

*Projeto acadêmico de Redes de Computadores. Entrega final em 23/11/2026; apresentações a partir de 24/11/2026.*
