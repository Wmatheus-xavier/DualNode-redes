# Interface Gráfica 3D do DualNode (`peer/gfx/`)

Este documento descreve a instalação, arquitetura em dois processos, controles, presets de qualidade, comportamento de fallback, execução offscreen e métricas de desempenho da interface 3D do DualNode.

## 1. Instalação do Panda3D

A interface 3D usa **Panda3D** (validado com `panda3d==1.10.16`), com geometria, texturas e shaders GLSL inteiramente procedurais (zero assets externos).

```bash
# Em ambiente virtual (.venv) — recomendado em Debian/Ubuntu (PEP 668)
python3 -m venv .venv
.venv/bin/python3 -m pip install panda3d

# Ou no ambiente do usuário (em distros com PEP 668 pode exigir --break-system-packages)
pip install --user panda3d
```

## 2. Seleção de interface, qualidade e fallback

- `--ui 3d|terminal` (ou variável `DUALNODE_UI`): seleciona a interface da partida e da demo. O padrão é `3d` quando o Panda3D está instalado.
- `--quality low|medium|high` (ou variável `DUALNODE_QUALITY`): seleciona o preset visual (padrão `medium`).
- **Fallback automático:** se o pacote `panda3d` não estiver disponível ou se `ShowBase()` falhar ao abrir a janela (por exemplo, ambiente sem `DISPLAY`/`WAYLAND_DISPLAY`), `GraphicalUI` fecha o processo auxiliar com segurança, exibe `[AVISO UI 3D]` no `stderr` e delega automaticamente para a `TerminalUI` (`curses`).
- Clientes em `--ui 3d` e em `--ui terminal` são 100% compatíveis na mesma partida e no mesmo lobby.

## 3. Controles na janela 3D

| Tecla | Ação |
|-------|------|
| `W` / `A` / `S` / `D` ou Setas | Virar a moto (`OVERVIEW`: direções absolutas; `CHASE`: giro relativo esquerda/direita e proteção contra reversão 180°) |
| `C` | Alternar câmera (`OVERVIEW` ↔ `CHASE`, ou `SPECTATE` se eliminado) |
| `TAB` | Alternar moto observada no modo `SPECTATE` |
| `F3` | Exibir/ocultar painel de depuração (FPS, ms/frame, modo de câmera e fase) |
| `Q` / `Esc` ou botão fechar (`X`) | Encerrar a partida com segurança |

## 4. Detecção de GPU e execução offscreen

- **GPU detectada no ambiente de desenvolvimento:** `/dev/dri/renderD128` (`Mesa Intel(R) Iris(R) Xe Graphics (TGL GT2)`, OpenGL 4.6 via EGL).
- **Execução desktop normal:** abre janela nativa (`ShowBase` onscreen, 1280×720, alvo 60 FPS).
- **Execução headless / sem servidor gráfico:** defina `DUALNODE_OFFSCREEN=1`. O renderizador configura `window-type offscreen` e `load-display p3headlessgl` (com fallback automático para `p3tinydisplay`).

```bash
# Demo local em janela 3D
python3 main.py --demo --ui 3d

# Demo offscreen com captura em PNG
DUALNODE_OFFSCREEN=1 DUALNODE_SCREENSHOT=docs/img/demo.png python3 main.py --demo --ui 3d

# Suíte completa de testes da interface 3D e integração em rede
.venv/bin/python3 -m unittest discover -s tests/gfx -v
```

## 5. Arquitetura final (`peer/gfx/`)

A interface roda em processo separado criado via `multiprocessing.get_context("spawn")`, preservando o protocolo de rede e evitando qualquer bloqueio na thread do jogo:

- **`peer/ui.py` (`GameView`)**: notifica observadores (`observers`) em `load_welcome` (`RESET`), `load_state` (`RESET` completo na migração de host) e `apply_record` (`RECORD`), guardando `tick_ms`, `countdown_ms`, `t_welcome`, `initial_dirs`, `dirs` e `reasons`.
- **`peer/gfx/__init__.py`**: fábrica `criar_ui()` e resolução de `--ui` / `--quality` / `DUALNODE_UI` / `DUALNODE_QUALITY`.
- **`peer/gfx/bridge.py` (`BridgeParent`)**: fila limitada com thread escritora dedicada (`select` em POSIX) e coalescência de `META`; se o pipe encher, descarta registros intermediários e dispara re-sincronização via `RESET` para que `draw()` nunca bloqueie.
- **`peer/gfx/ui3d.py` (`GraphicalUI`)**: plug-in com a mesma interface da `TerminalUI` (`__enter__`, `__exit__`, `draw`, `poll_input`, `wait_key`). Fecha o filho com `CLOSE` -> `join` -> `terminate` -> `kill`, e se a janela fechar durante o jogo devolve `"QUIT"` uma única vez e torna `draw()` um no-op.
- **`peer/gfx/timeline.py` (`Timeline`, puro)**: fila FIFO com exibição atrasada em 1 ciclo para interpolação sem previsão, catch-up acelerado quando o atraso passa de 2 ciclos e contagem regressiva tanto no Host (`view.status`) quanto no Client (`countdown_ms` + `t_welcome`).
- **`peer/gfx/motion.py` (`MotionModel`, puro)**: calcula `Pose(x, y, heading_deg, roll_deg, speed, alive)` com curvas circulares suaves de raio `TAIL_OFFSET = 0.35`, inclinação em curva e pontos de impacto sincronizados (`pop_impacts()`).
- **`peer/gfx/scene.py` (`ArenaScene`)**: conversão oficial `grid_to_world`, chão procedural com grade e shaders GLSL, paredes translúcidas, pilares de canto, cúpula estrelada, skyline, flashes localizados, bloom GLSL (`FilterManager`) e reflexo planar no preset `high`.
- **`peer/gfx/bikes.py` (`BikeManager`)**: motos de luz procedurais com rodas giratórias, farol pulsante, cone frontal, anel de destaque do jogador local, billboard de nomes e animação de glitch em `DISC`.
- **`peer/gfx/trails.py` (`TrailManager`)**: cortinas de luz contínuas atrás das motos com fusão colinear, reconstrução de cadeias em migração (`rebuild_from_cells`) e esmaecimento pós-eliminação.
- **`peer/gfx/fx.py` (`FxManager`)**: pool pré-alocado de estilhaços, faíscas em curvas, anéis de choque, tremor de câmera e coluna de luz na celebração final.
- **`peer/gfx/camera.py` (`CameraRig`)** e **`peer/gfx/hud.py` (`Hud`)** e **`peer/gfx/inputmap.py` (`InputFilter`, puro)**: enquadramento responsivo em `OVERVIEW` com parallax, modos `CINEMATIC`, `CHASE` e `SPECTATE`, filtro anti-repetição/anti-inversão 180°, placar e overlay final sem invadir a área da arena.
- **`peer/gfx/renderer.py` (`run_renderer`)**: laço principal a 60 FPS no processo filho gravando logs apenas em `logs/gfx_renderer_<pid>.log` e `logs/panda3d_<pid>.log` (sem `print()`).

## 6. Benchmark e calibração de qualidade

Medições obtidas com `.venv/bin/python3 -m peer.gfx.bench --frames 300` em janela `1280x720` via `p3headlessgl` (Intel Iris Xe, 4 motos):

| Arena | Preset | Backend | Frames | FPS médio | p95 (ms) | Memória fim (MB) |
|-------|--------|---------|--------|-----------|----------|------------------|
| `40x20` | `low` | `p3headlessgl` | 300 | **133.0** | 12.56 | 146.9 |
| `40x20` | `medium` | `p3headlessgl` | 300 | **102.8** | 18.92 | 158.9 |
| `40x20` | `high` | `p3headlessgl` | 300 | **74.2** | 27.28 | 160.8 |
| `80x40` | `low` | `p3headlessgl` | 300 | **129.0** | 13.46 | 147.0 |
| `80x40` | `medium` | `p3headlessgl` | 300 | **94.9** | 20.91 | 158.9 |
| `80x40` | `high` | `p3headlessgl` | 300 | **60.6** | 32.04 | 160.9 |

Todos os presets superam a meta de **60 FPS** em `40x20` e mantêm **≥ 60 FPS** mesmo em `80x40` com reflexo planar e bloom ativos.

## 7. Capturas da versão integrada

As capturas abaixo foram geradas ponta a ponta através de `GameView` + `GraphicalUI` + `run_renderer` em `quality="medium"` e inspecionadas visualmente:

- Arena inicial e placas de largada: [01_arena_vazia.png](img/01_arena_vazia.png)
- Meio de partida com curvas suaves, rastros neon e nomes: [02_meio_partida.png](img/02_meio_partida.png)
- Explosão de impacto com flash, partículas e feed no HUD: [03_explosao.png](img/03_explosao.png)
- Tela final de vitória com placar e overlay: [04_tela_final.png](img/04_tela_final.png)
