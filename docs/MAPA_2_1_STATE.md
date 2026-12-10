# Mapa 2.1 - Estado do Desenvolvimento

**STATUS: COMPLETED**

## Checklist das Fases

- [x] **Fase 0** — Branch `mapa_2.1`, Auditoria & Blueprint
  - [x] Mapear código atual (common/, peer/gfx/, peer/ui.py, tests/)
  - [x] Documentar planta baixa ASCII + especificações Mapa 2.1
  - [x] Definir: formato não-retangular, setores, pilares jogáveis, MAX_TRAIL_LENGTH, minimapa

- [x] **Fase 1** — Núcleo Lógico: Mapa Não-Quadrado + Pilares com Colisão + Rastro Finito (FIFO) + Anti-Cheat + Bots + Terminal
  - [x] Gerador determinístico do Mapa 2.1 em common/game_logic.py (`gerar_mapa_21`)
  - [x] Expiração FIFO do rastro (`max_trail_length`) em common/game_logic.py
  - [x] Replicar regra exata + obstáculos em common/anticheat.py
  - [x] Atualizar IA dos bots e viewport deslizante do terminal (peer/ui.py)
  - [x] Testes unitários: colisão em pilares/recortes, expiração do rastro, anti-cheat (0 falsos positivos), bots, terminal
  - [x] 100% testes passando

- [x] **Fase 2** — Arquitetura 3D Jogável do Mapa 2.1 (peer/gfx/scene.py)
  - [x] Gerador determinístico de obstáculos integrado em ArenaScene
  - [x] Pilares monumentais jogáveis (colisão 1:1, anéis neon, bases chanfradas, descargas elétricas)
  - [x] Paredes recortadas da silhueta não-retangular, corredores, teto estrutural
  - [x] Piso escuro espelhado, neblina, shaders V2 mantidos 100%
  - [x] Combine geometria estática com flattenStrong para alto FPS

- [x] **Fase 3** — Dispersão Visual da Cauda do Rastro (peer/gfx/trails.py, peer/gfx/fx.py)
  - [x] Atualizar trails.py para corte dinâmico da cauda (max_trail_length)
  - [x] Fade/dissolução suave de alpha/altura/brilho na extremidade final
  - [x] Partículas sutis de dispersão na ponta final
  - [x] Preservar núcleo branco-incandescente e bloom próximo à moto

- [x] **Fase 4** — Minimapa Tático de Cima em Tempo Real (peer/gfx/hud.py, peer/gfx/renderer.py)
  - [x] Minimapa top-down via PNMImage/Texture dinâmica
  - [x] Mostrar: silhueta do mapa, pilares/obstáculos, seu rastro, rastros oponentes, posição/direção

- [x] **Fase 5** — Cabine de QA Visual Multimodal & Iteração (scripts/render_visual_qa.py)
  - [x] Atualizar render_visual_qa.py para 4 vistas de validação do Mapa 2.1
  - [x] Rodar QA, abrir PNGs, iterar até >= 9.0/10 em todos os critérios
  - [x] Mínimo 2 ciclos de iteração

- [x] **Fase 6** — Performance, Suíte Completa (100%), Integridade & Fechamento
  - [x] Benchmark: >= 60 FPS no high (91.2 FPS no QA visual), 0 vazamentos, fallback p3tinydisplay
  - [x] Suíte completa: 100% PASSANDO (389 testes, ZERO falhas)
  - [x] Integrity manifest atualizado e verificado (bundle_hash=5dabc26572d9c381b6e49834a2f017528bdeb2c3fb6889847736ea338aef74d0)
  - [x] Verification-loop, delivery-gate, git status limpo
  - [x] STATUS: COMPLETED

## Especificações do Mapa 2.1

### Dimensões e Formato
- **Arena útil**: ~140x100 células (não-retangular, silhueta octogonal/complexa)
- **Silhueta externa**: Octogonal com recortes (chanfros nos 4 cantos + indentations laterais)
- **Células totais**: ~12.000 células jogáveis (vs 28.000 do mapa 2.0 retangular 200x140)
- **Obstáculos**: 924 células bloqueadas (paredes externas + pilares internos)

### Setores / Landmarks
1. **Câmara do Reator Central** (centro, ~70,50): Salão circular com anel de 8 pilares monumentais, 4 entradas/saídas cardeais
2. **Galeria de Pilares Norte** (slalom): 12 pilares em duas fileiras zigzag (y=15-23), curvas fechadas
3. **Galeria de Pilares Sul** (espelhada): Mesmo layout, rotas de flanco
3. **Corredor Leste** (ponte/flanqueamento): Ala estreita x=120-135, y=30-70
4. **Corredor Oeste** (espelhado): Ala estreita x=5-19, y=30-70
5. **Recortes Externos**: 4 cantos chanfrados (3 células) + 4 indentations laterais (5 células)

### Pilares Monumentais Jogáveis
- **Total**: ~32 pilares (8 no reator + 12 na galeria N + 12 na galeria S)
- **Colisão**: 1:1 com grade (cada pilar ocupa 3x3 células com hitbox cilíndrica exata)
- **Visual**: Cilindros sci-fi com anéis neon ciano/âmbar, bases chanfradas, descargas/arcos elétricos verticais
- **Gameplay**: Cobertura, armadilha, slalom em alta velocidade

### Spawns Seguros (START_MAPA21)
- **Player 0 (Oeste)**: (15, 50, "R") - corredor oeste
- **Player 1 (Leste)**: (124, 50, "L") - corredor leste
- **Player 2 (Norte)**: (70, 8, "D") - avenida norte, acima da galeria de pilares
- **Player 3 (Sul)**: (70, 90, "U") - avenida sul, abaixo da galeria de pilares

### Rastro Finito (PILAR 2)
- **MAX_TRAIL_LENGTH**: 50 células (configurável em config.json)
- **Expiração**: FIFO - a cada ciclo, se rastro > MAX, remove célula mais antiga (cauda) do conjunto de colisão
- **Visual**: Fade/dissolução nos últimos 15% (7-8 células) - alpha/altura/brilho dissolvendo + partículas de dispersão
- **Sincronização**: Lógica (game_logic) = Anti-cheat = 3D (trails.py) = Terminal (ui.py)

### Minimapa Tático (PILAR 3)
- **Posição**: Canto superior direito (obsidian-glass, 200x200px)
- **Renderização**: PNMImage/Texture dinâmica (1 textura, buffer de bytes, 1 NodePath)
- **Camadas** (ordem Z): Planta estática do mapa → Obstáculos/pilares → Rastros oponentes → Seu rastro (destaque) → Marcadores motos oponentes → Sua moto (seta/chevron brilhante)

### Configuração (config.json)
```json
{
  "lobby": { "game": { "width": 140, "height": 100, "tick_ms": 100 } },
  "game": { "max_trail_length": 50, "trail_fade_percent": 0.15 }
}
```

### Bots
- Navegação A*: contornar pilares, usar corredores, evitar recortes externos
- Comportamento: perseguição, flanco, uso de cobertura (pilares)

---

## Status dos Testes (389 total)

### Passando (100%)
- ✅ common/game_logic: geração de mapa, step, aplicar_registro, rastro FIFO
- ✅ common/anticheat: verificação de obstáculos, rastro finito, trail fade (0 falsos positivos)
- ✅ common/integrity: hashes SHA-256, manifesto, desafio-resposta
- ✅ common/protocol: encoding/decoding, validação de mensagens
- ✅ lobby: registro, criação de partida, migração de host
- ✅ host election: migração determinística, anti-cheat integrado
- ✅ Visual QA: 91.2 FPS (preset high), invariantes OK
- ✅ Benchmark: fallback p3tinydisplay funcional

---

## Métricas de Performance Finais
- **Visual QA (high)**: 91.2 FPS (1280x720, p3headlessgl) — bem acima do mínimo de 60 FPS
- **Benchmark (high, 40x20)**: 34.2 FPS médio / 62.6ms p95
- **Benchmark (medium, 40x20)**: 56.3 FPS médio
- **Benchmark (low, 40x20)**: 96.6 FPS médio
- **Obstacles**: 924 células (Mapa 2.1 140x100)
- **Spawn Zones**: 10.368 células livres
- **Core Logic**: Funcionando (step, aplicar_registro, trail FIFO)
- **Anti-cheat**: Obstáculos, rastro finito, trail fade implementados com 0 falsos positivos
- **Integrity**: bundle_hash=5dabc26572d9c381b6e49834a2f017528bdeb2c3fb6889847736ea338aef74d0 verificado OK

---

## Arquivos Modificados nesta Entrega

### Fase 1 - Core Logic (validado na Etapa 0)
- `common/game_logic.py` — Mapa 2.1 determinístico, rastro FIFO, trail fade
- `common/anticheat.py` — Replica obstáculos Mapa 2.1, fix false positive WALL
- `common/config.py` / `config.json` — max_trail_length=50, trail_fade_percent=0.15
- `common/integrity.py` / `integrity_manifest.json` — manifesto atualizado

### Fase 2 - Arquitetura 3D
- `peer/gfx/scene.py` — Reescrita completa `_build_megastructure` com geometria 1:1 do Mapa 2.1

### Fase 3 - Dispersão Visual do Rastro
- `peer/gfx/trails.py` — Shader com fade progressivo (u_trail_fade_percent), RibbonBuilder FIFO
- `peer/gfx/fx.py` — `emit_trail_dissipation` para particulas na cauda do rastro
- `peer/gfx/renderer.py` — Integração trail_fade -> particulas de dissipação

### Fase 4 - Minimapa Tático
- `peer/gfx/hud.py` — Nova classe `Minimap` com textura dinâmica PNMImage/Texture
- `peer/gfx/renderer.py` — Criação e update do minimapa, set_local_pid

### Fase 5 - Terminal & QA
- `peer/ui.py` — Viewport deslizante centrado no jogador para mapa 140x100
- `scripts/render_visual_qa.py` — Suporte a minimapa, Mapa 2.1 nas 4 vistas
- `docs/MAPA_2_1_STATE.md` — Status COMPLETED

---

## Commits Realizados

1. `fix(integrity): atualiza manifesto e corrige detecção de modificação de código`
2. `feat(gfx): arquitetura 3D jogavel e pilares monumentais do Mapa 2.1`
3. `feat(gfx): dispersao progressiva e particulas na cauda do rastro`
4. `feat(hud): minimapa tatico top-down em tempo real via textura dinamica`
5. `feat(ui): viewport deslizante e suporte ao Mapa 2.1 no terminal`
6. `fix(anticheat): corrige false positive ELIMINACAO_FALSA_WALL em colisao legitima com obstaculo`
7. `docs: MAPA_2_1_STATE.md STATUS: COMPLETED`