# Verificação de Correções: Duplicação de Código e Manipulação do Manifesto

**Data:** 2026-12-13  
**Agente:** agente_04  
**Scope:** Verificação de 4 pontos específicos de correção

---

## 1. peer/ui.py:GameView.apply_record() - Delegação para common/game_logic.aplicar_registro()

### Status: ❌ **NÃO CORRIGIDO** - Duplicação de lógica persiste

### Evidência

**peer/ui.py (linhas 235-280):**
```python
def apply_record(self, rec):
    """rec = um registro de ciclo: {"n", "mv", "el", "end", "portals_used", "boosts_activated"}.
    Deve ser chamado uma vez por ciclo, em ordem (a camada de rede garante).
    """
    self.tick = rec["n"]
    for pid, x, y in rec["mv"]:
        antigo = self.heads.get(pid)
        if antigo is not None:
            d, _ = inferir_direcao_movimento(antigo, (x, y), allow_boost=True)
            if d is not None:
                self.dirs[pid] = d
        self.heads[pid] = (x, y)
        # IMPORTANTE: Portais NÃO deixam rastro na entrada (corte limpo)
        # A célula de saída JÁ está em mv e será adicionada
        # Se houver portals_used, a entrada não está em mv -> não vira rastro
        self.cells[(x, y)] = pid
        trail = self.trails.setdefault(pid, [])
        trail.append((x, y))
        if self.max_trail_length is not None:
            while len(trail) > self.max_trail_length:
                oldest = trail.pop(0)
                if self.cells.get(oldest) == pid:
                    del self.cells[oldest]
    for pid, reason in rec["el"]:
        self.alive[pid] = False
        self.reasons[pid] = reason
        texto = f"ciclo {rec['n']}: {self.name(pid)} {REASON_TEXT.get(reason, reason)}"
        self.events.append(texto)
    self.events = self.events[-4:]
    if rec["end"]:
        self.result = rec["end"]
    # Atualiza boost timers
    for pid in self.boost_timers:
        if self.boost_timers[pid] > 0:
            self.boost_timers[pid] = max(0, self.boost_timers[pid] - 1)
    for pid in self.portal_cooldowns:
        if self.portal_cooldowns[pid] > 0:
            self.portal_cooldowns[pid] = max(0, self.portal_cooldowns[pid] - 1)
    if "boosts_activated" in rec:
        for pid in rec["boosts_activated"]:
            self.boost_timers[pid] = 30
    if "portals_used" in rec:
        for pid, _, _, _, _ in rec["portals_used"]:
            self.portal_cooldowns[pid] = 20
    self._notify("RECORD", rec)
```

**common/game_logic.py (linhas 567-632) - `aplicar_registro()`:**
```python
def aplicar_registro(estado, registro):
    """Devolve um estado NOVO com o registro aplicado. Não altera o original."""
    heads = dict(estado["heads"])
    dirs = dict(estado["dirs"])
    alive = dict(estado["alive"])
    cells = dict(estado["cells"])
    trails = {p: list(t) for p, t in estado.get("trails", {}).items()}
    max_trail = estado.get("max_trail_length")
    if max_trail is None and "max_trail_length" not in estado:
        if estado["width"] == 200 and estado["height"] == 140:
            max_trail = MAX_TRAIL_LENGTH_MAPA2
    boost_timers = dict(estado.get("boost_timers", {}))
    portal_cooldowns = dict(estado.get("portal_cooldowns", {}))

    # Quem se moveu: atualiza posição, rastro e direção
    for p, x, y in registro["mv"]:
        nova_dir, _ = inferir_direcao_movimento(heads[p], (x, y))
        if nova_dir is not None:
            dirs[p] = nova_dir
        heads[p] = (x, y)
        cells[(x, y)] = p
        trail = trails.setdefault(p, [])
        trail.append((x, y))
        if max_trail is not None:
            while len(trail) > max_trail:
                oldest = trail.pop(0)
                if cells.get(oldest) == p:
                    del cells[oldest]

    # Portais usados: NÃO adiciona rastro na entrada do portal (corte limpo)
    if "portals_used" in registro:
        for p, from_x, from_y, to_x, to_y in registro["portals_used"]:
            pass

    # Quem foi eliminado: marca como morto (o rastro permanece)
    for p, motivo in registro["el"]:
        alive[p] = False

    # Atualiza timers
    for p in boost_timers:
        if boost_timers[p] > 0:
            boost_timers[p] = max(0, boost_timers[p] - 1)
    for p in portal_cooldowns:
        if portal_cooldowns[p] > 0:
            portal_cooldowns[p] = max(0, portal_cooldowns[p] - 1)
    if "boosts_activated" in registro:
        for p in registro["boosts_activated"]:
            boost_timers[p] = 30
    if "portals_used" in registro:
        for p, _, _, _, _ in registro["portals_used"]:
            portal_cooldowns[p] = 20

    novo = {"width": estado["width"], "height": estado["height"],
            "heads": heads, "dirs": dirs, "alive": alive, "cells": cells,
            "trails": trails, "max_trail_length": max_trail,
            "obstacles": estado.get("obstacles", set()),
            "boost_pads": estado.get("boost_pads", set()),
            "portals": estado.get("portals", {}),
            "boost_timers": boost_timers,
            "portal_cooldowns": portal_cooldowns}
    return novo
```

### Análise

- **Duplicação confirmada**: `GameView.apply_record()` contém ~45 linhas de lógica idêntica a `aplicar_registro()` 
- **Diferença arquitetural**: `aplicar_registro()` é **pura/imutável** (retorna novo estado), enquanto `apply_record()` **muta** `self` in-place
- **Não há delegação**: O método não chama `aplicar_registro()` nem extrai helper compartilhado
- **Risco**: Divergência futura entre as duas implementações (ex.: correção de bug em uma mas não na outra)

### Correção Necessária

Criar função auxiliar compartilhada (ex.: `apply_record_to_view(view, registro)` em `game_logic.py`) que muta um objeto view-like, ou refatorar `GameView` para manter estado compatível com `aplicar_registro()` e delegar.

---

## 2. common/integrity.py - Manifesto `integrity_manifest.json` Versionado no Git

### Status: ✅ **CORRIGIDO** - Todos os 3 critérios atendidos

| Critério | Status | Evidência |
|----------|--------|-----------|
| Arquivo existe na raiz do repo | ✅ | `/home/theus/estudo/redes/DualNode/integrity_manifest.json` presente |
| `get_expected_manifest()` carrega corretamente | ✅ | Linhas 475-483: carrega JSON, valida `bundle_hash`, falha fechada se inválido |
| Sem fallback silencioso para hashes locais | ✅ | Linha 479-482: `FileNotFoundError` se arquivo não existe - **"fallback local desabilitado"** |

### Código Relevante (integrity.py:475-483)
```python
def get_expected_manifest(manifest_path=None, root_dir=None):
    """Carrega o manifesto oficial; falha fechada se o arquivo não existir."""
    base = Path(root_dir).resolve() if root_dir is not None else project_root()
    caminho = Path(manifest_path) if manifest_path is not None else (base / MANIFEST_FILENAME)
    if not caminho.is_file():
        raise FileNotFoundError(
            f"Manifesto oficial não encontrado em {caminho}; fallback local desabilitado"
        )
    return load_manifest(manifest_path=caminho, root_dir=base)
```

### Conteúdo do Manifesto (integrity_manifest.json)
```json
{
  "algorithm": "sha256",
  "bundle_hash": "802401a8a221489aed970704ce0439b9cddbaf7f167c24b209251fe382528a11",
  "files": { ... 14 arquivos críticos ... },
  "line_ending_normalization": "lf",
  "version": 1
}
```

---

## 3. common/config.py - `anticheat.manifest_path` Default e Validação

### Status: ⚠️ **PARCIAL** - Validação OK, Default NÃO é caminho real

| Critério | Status | Evidência |
|----------|--------|-----------|
| Default é caminho real (não None) | ❌ **NÃO** | DEFAULTS (linha 39): `"manifest_path": None` |
| `validar()` verifica existência do arquivo | ✅ **SIM** | Linhas 171-174: se `mpath is not None` e não `os.path.isfile(mpath)` → `ConfigError` |

### Código Relevante (config.py:34-40, 171-174)
```python
# DEFAULTS
"anticheat": {
    "enabled": True,
    "verify_code": True,
    "verify_runtime": True,
    "strict_lobby": False,
    "manifest_path": None,   # <-- DEFAULT É None
},

# validar()
def validar(cfg):
    ...
    _texto(cfg, "anticheat.manifest_path", pode_nulo=True)
    mpath = ac["manifest_path"]
    if mpath is not None and not os.path.isfile(mpath):
        raise ConfigError(f"'anticheat.manifest_path' aponta para arquivo inexistente: {mpath!r}")
```

### Análise

- O default `None` significa: **"não configurado = não verifica manifesto externo"**
- Isso pode ser intencional (modo desenvolvimento sem manifesto), mas contradiz o requisito "default to a real path"
- Se a intenção for obrigar manifesto em produção, o default deveria ser `"integrity_manifest.json"` (caminho relativo à raiz)

---

## 4. peer/host.py e peer/lobby_client.py - `_check_loaded_modules` Independente de `manifest_path`

### Status: ⚠️ **PARCIAL** - Lógica independente, mas **BUG de config key** em host.py

### peer/host.py (linhas 154-156)
```python
ac = config.get("anticheat") or {}
self._integrity_root = ac.get("root_dir")
self._check_loaded_modules = bool(ac.get("check_loaded", True))  # <-- LÊ "check_loaded"
```

### common/config.py DEFAULTS (linha 37)
```python
"verify_runtime": True,  # <-- CHAVE REAL É "verify_runtime", NÃO "check_loaded"
```

### peer/lobby_client.py (linha 169)
```python
prova = integrity.build_tcp_attestation(
    nonce=nonce,
    player_name=self.name,
    root_dir=self.integrity_root,
    check_loaded=True,  # <-- HARDCODED True
)
```

### Análise

| Componente | Independente de `manifest_path`? | Problema |
|------------|----------------------------------|----------|
| `peer/host.py` | ✅ Sim (lê `check_loaded`, não `manifest_path`) | ❌ **BUG**: chave de config inexistente (`check_loaded` vs `verify_runtime`) |
| `peer/lobby_client.py` | ✅ Sim (hardcoded `True`) | ⚠️ Não respeita config (sempre `True`) |

### Correção Necessária

1. **host.py linha 156**: Trocar `ac.get("check_loaded", True)` → `ac.get("verify_runtime", True)`
2. **lobby_client.py**: Considerar ler `config["anticheat"]["verify_runtime"]` em vez de hardcoded (se houver config passado)

---

## Resumo Geral

| Item | Status | Prioridade |
|------|--------|------------|
| 1. Duplicação `apply_record` vs `aplicar_registro` | ❌ **FALHA** | **ALTA** - Duplicação de lógica crítica de jogo |
| 2. Manifesto versionado e carregamento seguro | ✅ **PASSA** | - |
| 3. `manifest_path` default real + validação | ⚠️ **PARCIAL** (validação OK, default None) | MÉDIA |
| 4. `_check_loaded_modules` independente de `manifest_path` | ⚠️ **PARCIAL** (bug de config key) | **ALTA** - Bug impede verificação de runtime |

---

## Ações Recomendadas

1. **[CRÍTICO]** Refatorar `GameView.apply_record()` para delegar a helper compartilhado em `game_logic.py`
2. **[CRÍTICO]** Corrigir `host.py:156` - trocar `"check_loaded"` por `"verify_runtime"`
3. **[MÉDIO]** Avaliar se `config.py` default de `manifest_path` deve ser `"integrity_manifest.json"`
4. **[MÉDIO]** Tornar `lobby_client.py` respeitar config `verify_runtime` (passar config ao construtor)
