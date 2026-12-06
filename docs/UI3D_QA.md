# Roteiro de QA e Benchmark — Interface 3D do DualNode (`peer/gfx/`)

Este documento define a matriz de testes manuais, os cenários de falha, o procedimento de validação visual offscreen e os comandos de benchmark da interface gráfica 3D do DualNode.

---

## 1. Testes automatizados (CPU / sem GPU + offscreen)

```bash
# Todos os testes da interface 3D (lógica pura + ciclo de vida + offscreen)
.venv/bin/python3 -m unittest discover -s tests/gfx -v

# Suíte completa do projeto (inclui rede, eleição, anti-cheat, protocolo e UI)
.venv/bin/python3 -m unittest discover -s tests -v
```

---

## 2. Benchmark sintético e capturas offscreen

O utilitário `peer.gfx.bench` executa uma partida sintética acelerada (4 motos, curvas, rajadas de registros para exercitar o *catch-up* da `Timeline`, eliminações e tela final) e coleta FPS médio, p95 do tempo de frame (ms) e memória RSS ao longo da execução.

```bash
# Roda os 3 presets (low, medium, high) na arena padrão 40x20 (1280x720, offscreen)
.venv/bin/python3 -m peer.gfx.bench

# Arena grande 80x40
.venv/bin/python3 -m peer.gfx.bench --quality medium --width 80 --height 40 --frames 180

# Gera as 4 capturas oficiais de QA em docs/img/
.venv/bin/python3 -m peer.gfx.bench --frames 300 --capture-qa docs/img

# Valida proporções 4:3 e ultrawide (21:9) com painel F3 ligado
.venv/bin/python3 -m peer.gfx.bench --quality medium --win-size 1024 768 --show-debug --capture-qa /tmp/qa_4x3
.venv/bin/python3 -m peer.gfx.bench --quality medium --win-size 1680 720 --show-debug --capture-qa /tmp/qa_21x9
```

### Referência medida (GPU integrada Intel Iris Xe, `p3headlessgl`, `1280x720`)

| Arena | Preset | Backend | FPS médio | p95 (ms) | Memória inicial → final (delta runtime) |
| :--- | :--- | :--- | ---: | ---: | :--- |
| `40x20` | `low` | `p3headlessgl` | 126.7 | 14.13 ms | 139.1 MB → 147.0 MB (+7.95 MB) |
| `40x20` | `medium` | `p3headlessgl` | 103.5 | 18.90 ms | 139.9 MB → 159.8 MB (+19.83 MB) |
| `40x20` | `high` | `p3headlessgl` | 79.4 | 26.46 ms | 140.6 MB → 161.0 MB (+20.41 MB) |
| `80x40` | `medium` | `p3headlessgl` | 141.5 | 12.21 ms | 139.9 MB → 158.1 MB (+18.20 MB) |

### Capturas de referência em `docs/img/`

1. [qa_01_arena_vazia.png](img/qa_01_arena_vazia.png) — Arena vazia na contagem regressiva (`3`, `2`, `1`), placar inicial e enquadramento `OVERVIEW`.
2. [qa_02_meio_partida.png](img/qa_02_meio_partida.png) — Meio de partida com 4 motos vivas, rastros contínuos com curvas suaves e contador de ciclo.
3. [qa_03_explosao.png](img/qa_03_explosao.png) — Impacto de eliminação com explosão, flash na arena, shake limitado, atualização imediata do placar (`ELIM`) e feed de eventos.
4. [qa_04_tela_final.png](img/qa_04_tela_final.png) — Tela final (`VOCÊ VENCEU!` / `X venceu!` / `EMPATE!`) com indicação de confirmação e instrução de saída por qualquer tecla.

---

## 3. Matriz de testes manuais

Execute os cenários abaixo com o lobby (`python3 -m lobby.server` ou equivalente) e 3 a 4 processos de jogadores (`python3 main.py --name <nome> --udp-port <porta> --ui 3d --quality <preset>`), além da demo local (`python3 main.py --demo --ui 3d --quality <preset>`).

### 3.1 Preset de qualidade × Tamanho de arena × Jogadores × Câmera

| ID | Qualidade | Arena (`width×height`) | Jogadores | Modo de Câmera | Critério de Aceite |
| :--- | :--- | :--- | :--- | :--- | :--- |
| M01 | `low` | `40×20` | 3 (demo/rede) | `CINEMATIC` → `OVERVIEW` | ≥ 60 FPS; voo de entrada termina suavemente em `OVERVIEW`; sem sobreposição do HUD. |
| M02 | `medium` | `40×20` | 4 | `OVERVIEW` | Bloom ativo, rastros e curvas suaves, placar com 4 cartões distintos por cor neon e destaque em `(você)`. |
| M03 | `high` | `40×20` | 4 | `CHASE` (tecla `C`) | Câmera atrás da própria moto com look-ahead; `A`/`D` e setas Esq/Dir giram 90° relativos; `S`/Baixo não envia inversão de 180°. |
| M04 | `medium` | `80×40` | 4 | `OVERVIEW` ↔ `CHASE` | Arena inteira visível no `OVERVIEW` com folga do HUD; sem queda severa de FPS ao alternar modos. |
| M05 | `low` | `20×20` (ou menor) | 3 | `OVERVIEW` | Spawns escalados corretamente; câmera enquadra arena quadrada verticalmente dentro da área útil. |
| M06 | `medium` | `40×20` | 4 | `SPECTATE` (`TAB`) | Ao morrer antes do fim, alterna para `SPECTATE`; `TAB` cicla entre motos vivas; no fim faz close no vencedor. |

### 3.2 Proporções de janela e painel de depuração (`F3`)

- **16:9 (`1280×720`)**: verificar margens da arena, cartões superiores e barra inferior.
- **4:3 (`1024×768`)**: redimensionar a janela em execução; confirmar que `CameraRig` afasta a câmera para manter toda a arena fora das faixas do HUD (`Z >= 0.68` e `Z <= -0.82`).
- **Ultrawide (`1680×720` ou `2560×1080`)**: confirmar que a arena não corta verticalmente e os cartões permanecem legíveis sem esticar texto.
- **Painel `F3`**: pressionar `F3` liga/desliga FPS e frame time no canto superior direito sem cobrir a arena; manter pressionada uma tecla de movimento não gera flood de eventos nem repetições indesejadas.

---

## 4. Cenários de falha e resiliência

| Cenário | Como reproduzir | Comportamento esperado |
| :--- | :--- | :--- |
| **F1 — Host cai / Migração** | Durante uma partida com 4 peers, encerrar o processo do Host (`Ctrl+C` ou `SIGKILL`). | Barra de status exibe `Host caiu! Elegendo novo host...`; após eleição, `load_state` dispara `RESET` com `tick > 0`; rastros existentes são reconstruídos (`rebuild_from_cells`) e a partida continua na mesma janela 3D sem congelar a thread de rede. |
| **F2 — Janela fechada pelo usuário (`X`)** | Clicar no botão fechar da janela 3D ou pressionar `Q`/`Esc` durante a partida. | `poll_input()` devolve `"QUIT"` uma vez; o peer envia saída limpa, encerra o processo filho sem deixar processo zumbi (`ps aux`) e libera o terminal. |
| **F3 — Perda de pacotes / Rajada** | Simular jitter/perda via `simnet` (ou pausar brevemente o processo/rede). | O jogo não bloqueia `draw(view)`; ao chegar rajada de registros, `Timeline` enfileira e acelera suavemente o consumo quando o atraso passa de 2 ciclos; se a fila do pipe encher, `BridgeParent` descarta registros obsoletos e ressincroniza via `RESET` completo. |
| **F4 — Ausência de GPU / Display** | Rodar sem `DISPLAY`/`WAYLAND_DISPLAY` (ex.: sessão SSH pura) ou com `--ui terminal`. | `GraphicalUI` emite aviso no `stderr` e ativa fallback automático para `TerminalUI` sem derrubar o peer. |
| **F5 — Fim de partida e `wait_key()`** | Jogar até `WIN` ou `DRAW` e manter setas pressionadas no instante da morte. | Tela final exibe `confirming` (`Confirmando resultado...`), depois `Pressione qualquer tecla para continuar`; teclas antigas acumuladas são descartadas; `F3`/`C`/`TAB` não fecham a tela final acidentalmente; `Space`/`Enter` encerra normalmente. |
