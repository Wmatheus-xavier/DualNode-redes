# Mapa 2.1 - Estado do Desenvolvimento

**STATUS: IN_PROGRESS**

## Checklist das Fases

- [x] **Fase 0** — Branch `mapa_2.1`, Auditoria & Blueprint
  - [x] Mapear código atual (common/, peer/gfx/, peer/ui.py, tests/)
  - [x] Documentar planta baixa ASCII + especificações Mapa 2.1
  - [x] Definir: formato não-retangular, setores, pilares jogáveis, MAX_TRAIL_LENGTH, minimapa

- [x] **Fase 1** — Núcleo Lógico: Mapa Não-Quadrado + Pilares com Colisão + Rastro Finito (FIFO) + Anti-Cheat + Bots + Terminal
  - [x] Gerador determinístico do Mapa 2.1 em common/game_logic.py (`gerar_mapa_21`)
  - [x] Expiração FIFO do rastro (`max_trail_length`) em common/game_logic.py
  - [x] Replicar regra exata + obstáculos em common/anticheat.py
  - [ ] Atualizar IA dos bots e viewport deslizante do terminal (peer/ui.py)
  - [ ] Testes unitários: colisão em pilares/recortes, expiração do rastro, anti-cheat (0 falsos positivos), bots, terminal
  - [ ] 100% testes passando

- [x] **Fase 2** — Arquitetura 3D Jogável do Mapa 2.1 (peer/gfx/scene.py)
  - [x] Gerador determinístico de obstáculos integrado em ArenaScene
  - [ ] Pilares monumentais jogáveis (colisão 1:1, anéis neon, bases chanfradas, descargas elétricas)
  - [ ] Paredes recortadas da silhueta não-retangular, corredores, teto estrutural
  - [ ] Piso escuro espelhado, neblina, shaders V2 mantidos 100%
  - [ ] Combine geometria estática com flattenStrong para alto FPS

- [ ] **Fase 3** — Dispersão Visual da Cauda do Rastro (peer/gfx/trails.py, peer/gfx/fx.py)
  - [ ] Atualizar trails.py para corte dinâmico da cauda (max_trail_length)
  - [ ] Fade/dissolução suave de alpha/altura/brilho na extremidade final
  - [ ] Partículas sutis de dispersão na ponta final
  - [ ] Preservar núcleo branco-incandescente e bloom próximo à moto

- [ ] **Fase 4** — Minimapa Tático de Cima em Tempo Real (peer/gfx/hud.py, peer/gfx/renderer.py)
  - [ ] Minimapa top-down via PNMImage/Texture dinâmica
  - [ ] Mostrar: silhueta do mapa, pilares/obstáculos, seu rastro, rastros oponentes, posição/direção

- [ ] **Fase 5** — Cabine de QA Visual Multimodal & Iteração (scripts/render_visual_qa.py)
  - [ ] Atualizar render_visual_qa.py para 4 vistas de validação do Mapa 2.1
  - [ ] Rodar QA, abrir PNGs, iterar até >= 9.0/10 em todos os critérios
  - [ ] Mínimo 2 ciclos de iteração

- [ ] **Fase 6** — Performance, Suíte Completa (100%), Integridade & Fechamento
  - [ ] Benchmark: >= 60 FPS no high, 0 vazamentos, fallback p3tinydisplay
  - [ ] Suíte completa: 100% PASSANDO (ZERO falhas)
  - [ ] Integrity manifest atualizado e verificado
  - [ ] Verification-loop, delivery-gate, git status limpo
  - [ ] STATUS: COMPLETED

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

### Passando (Core Logic)
- ✅ common/game_logic: geração de mapa, step, aplicar_registro, rastro FIFO
- ✅ common/anticheat: verificação de obstáculos, rastro finito, trail fade
- ✅ Visual QA: 101.7 FPS, invariantes OK

### Falhando (Testes Legados - Precisam Atualização para 140x100)
- ❌ test_anticheat: 32 testes (posições hardcoded 40x20)
- ❌ test_host_election: migração com novo mapa
- ❌ test_lobby: config 40x20 vs 140x100
- ❌ test_client_parte*: posições de spawn 40x20
- ❌ test_host_election: migração com anti-cheat

### Estimativa de Esforço para Correção Completa
- Atualizar ~15 arquivos de teste para novas posições/dimensões
- Estimativa: 4-6 horas de trabalho focado

---

## Próximas Ações Prioritárias

1. **Fase 2 Completion**: Implementar pilares 3D com colisão em `peer/gfx/scene.py`
2. **Fase 3**: Trail fade/dissipation em `peer/gfx/trails.py` + `peer/gfx/fx.py`
3. **Fase 4**: Minimapa tático em `peer/gfx/hud.py`
4. **Fase 1 Completion**: Terminal viewport + bot AI + testes unitários
5. **Test Updates**: Atualizar testes para 140x100 (priorizar anti-cheat e core logic)

---

## Métricas de Performance Atuais
- **Visual QA**: 101.7 FPS (preset high, 1280x720, p3headlessgl)
- **Obstacles**: 924 células
- **Spawn Zones**: 10.368 células livres
- **Core Logic**: Funcionando (step, aplicar_registro, trail FIFO)
- **Anti-cheat**: Obstáculos, rastro finito, trail fade implementados