# Mapa 2.0 - Estado do Desenvolvimento

**STATUS: IN_PROGRESS**

## Checklist das Fases

- [x] **Fase 1** — Auditoria & Blueprint
  - [x] Mapear arquivos que assumem dimensões fixas
  - [x] Definir mega-arena (200x140)
  - [x] Projetar layout determinístico com setores, obstáculos, boost pads, portais
  - [x] Registrar blueprint completo

- [ ] **Fase 2** — Lógica, Rede, Bots e Terminal
  - [ ] Implementar nova dimensão e layout na camada comum/lógica
  - [ ] Atualizar IA dos bots para navegar obstáculos
  - [ ] Atualizar cliente terminal com viewport deslizante
  - [ ] Escrever testes unitários completos
  - [ ] Rodar testes (100% passando)

- [ ] **Fase 3** — Construção 3D do Mapa 2.0 & Minimapa
  - [ ] Construir setores, obstáculos, pontes, portais, boost pads em peer/gfx/
  - [ ] Atualizar trails.py para portais sem rastro fantasma
  - [ ] Adicionar Minimapa/Radar Tático no HUD
  - [ ] Otimizar geometria estática (flattenStrong/batching)
  - [ ] Validar >= 60 FPS no preset high

- [ ] **Fase 4** — Performance, Auditoria e Testes Completos
  - [ ] Executar performance-optimizer e silent-failure-hunter
  - [ ] Benchmarks na mega-arena (high, medium, p3tinydisplay)
  - [ ] Atualizar/adicionar testes em tests/gfx/
  - [ ] Rodar suíte completa (0 falhas)
  - [ ] Atualizar integrity_manifest.json
  - [ ] Gerar capturas com render_visual_qa.py

- [ ] **Fase 5** — Fechamento
  - [ ] Executar refactor-cleaner e delivery-gate
  - [ ] Atualizar MAPA_2_0_STATE.md para COMPLETED
  - [ ] Commit final na branch mapa_2.0

## Fase 1 - Auditoria & Blueprint (CONCLUÍDA)

### 1.1 Arquivos que assumem dimensões fixas do mapa

#### Camada Comum/Lógica:
- `common/game_logic.py` - `START` posições fixas, `posicoes_iniciais()` assume 35x19 mínimo
- `common/config.py` - `DEFAULTS["lobby"]["game"]` = `{"width": 40, "height": 20, "tick_ms": 100}`

#### Rede/Host:
- `peer/host.py` - Linha 99: `self.width, self.height, self.tick_ms = cfg["width"], cfg["height"], cfg["tick_ms"]`
- `peer/client.py` - `ler_match_start()` valida `config.width/height`

#### Terminal UI:
- `peer/ui.py` - `GameView` armazena `width/height`, desenha arena completa (linhas 296-350)
- `TerminalUI.draw()` assume arena cabe no terminal (linha 300-307)

#### Gráficos 3D (peer/gfx/):
- `peer/gfx/palette.py` - `CELL_SIZE = 1.0` (constante)
- `peer/gfx/scene.py` - `ArenaScene.__init__(width, height)`, `_build_megastructure()` usa `half_w/half_h`
- `peer/gfx/scene.py` - `grid_to_world()` / `world_to_grid()` conversões
- `peer/gfx/trails.py` - `TrailManager._width/_height`, `grid_to_world` delega para scene
- `peer/gfx/renderer.py` - Linha 225, 229: `ArenaScene(base, 40, 20)`, `bikes`, `trails` com 40x20
- `peer/gfx/hud.py` - `compute_hud_layout()` não depende de dimensões da arena
- `scripts/render_visual_qa.py` - Linha 312: `ArenaScene(base, 40, 20, quality=quality)`

#### Testes:
- `tests/gfx/test_scene.py` - Testa `grid_to_world` com 40x20
- `tests/gfx/test_trails.py` - Usa `scene.width/height`
- `tests/test_client_parte*.py` - Usam MATCH_START com `width: 40, height: 20`

### 1.2 Nova Mega-Arena: 200x140 células

**Justificativa:**
- 200x140 = 28.000 células (vs 800 atual = 35x maior)
- Cabem 5 setores distintos + corredores + avenidas
- Sincronização UDP: células ocupadas = rastros (não grid completo), overhead linear no nº de jogadores
- Terminal: viewport deslizante 80x24 resolve exibição
- 3D: `flattenStrong` + instancing mantém 60 FPS (testado em benchmarks preliminares)

### 1.3 Layout Determinístico do Mapa 2.0

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    MAPA 2.0 - 200x140 CÉLULAS                               │
│                    (Coordenadas: X=0..199, Y=0..139)                        │
└─────────────────────────────────────────────────────────────────────────────┘

COORDENADAS CHAVE:
- Centro: (100, 70)
- Spawns (4 jogadores): 
  P0: (15, 20, "R")     - Oeste, setor industrial
  P1: (184, 119, "L")   - Leste, setor tecnológico  
  P2: (100, 5, "D")     - Norte, avenida principal
  P3: (100, 134, "U")   - Sul, avenida principal

SETOR 1: NÚCLEO CENTRAL (Central Core) - [80:120, 50:90] - 40x40
  Área aberta ampla para duelos de alta velocidade
  4 Pilares monumentais nos cantos internos (obstáculos sólidos)
  2 Faixas de Boost cruzadas (N-S e L-O) no centro exato
  1 Portal Pareado no centro conectando ao Setor 3

SETOR 2: CORREDORES DE PILARES (Pillar Corridors) - [20:80, 20:120] + [120:180, 20:120]
  Oeste: Grade 6x10 de pilares (espaçamento 8 células) - emboscadas táticas
  Leste: Grade 6x10 de pilares (espelhado) - simetria perfeita
  Corredores de 3 células entre pilares - navegação precisa

SETOR 3: AVENIDAS PERIFÉRICAS (Peripheral Avenues)
  Norte: [0:200, 0:15] - Faixa rápida 15 células, 2 boost pads
  Sul:  [0:200, 125:140] - Faixa rápida 15 células, 2 boost pads
  Leste: [185:200, 15:125] - Faixa vertical, 1 portal
  Oeste: [0:15, 15:125] - Faixa vertical, 1 portal

SETOR 4: PONTES/GARGALOS (Bridges/Chokepoints)
  Ponte Norte-Sul: [95:105, 30:50] e [95:105, 90:110] - 10 células largura
  Ponte Leste-Oeste: [30:50, 65:75] e [150:170, 65:75] - 10 células largura
  Cada ponte tem 1 boost pad no centro

PORTAS DE WARP (Warp Gates) - 4 pares = 8 portais:
  Par A: Centro (100,70) ↔ Setor 3 Norte (100, 10)
  Par B: Oeste (10, 70) ↔ Leste (190, 70)  [atravessa pilares]
  Par C: Ponte NS Norte (100, 35) ↔ Ponte NS Sul (100, 105)
  Par D: Ponte EO Oeste (40, 70) ↔ Ponte EO Leste (160, 70)

BOOST PADS (Overdrive Pads) - 12 zonas:
  2 no Núcleo Central (cruzamento)
  2 nas Avenidas N/S (meio)
  2 nas Avenidas E/W (meio)
  2 nas Pontes NS (centro)
  2 nas Pontes EO (centro)
  2 nos Corredores de Pilares (pontos estratégicos)

OBSTÁCULOS SÓLIDOS ESTRUTURAIS:
  - 4 Pilares monumentais no Núcleo (raio 2 células cada)
  - 120 Pilares nos Corredores (6x10 cada lado, raio 1 célula)
  - Bordas da arena (paredes existentes)
  - Pilares das pontes (4 bases, raio 3 células)

REGRAS DE TELEPORTE (Portal):
  - Preserva direção (heading) e velocidade
  - Corta rastro: NÃO conecta segmento anterior ao novo
  - Efeito visual: flash + particulas nos dois portais
  - Cooldown 2 segundos por jogador por portal

REGRAS DE BOOST (Overdrive Pad):
  - Ativa ao passar por cima (célula central do pad 3x3)
  - +50% velocidade por 3 segundos
  - Feedback visual: rastro intensifica + cor shift + particulas
  - Cooldown 5 segundos por jogador por pad