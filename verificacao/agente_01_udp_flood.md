# Verificação de Correções de Proteção contra UDP Flood

**Branch:** audit-fixes (agora 200agentes)  
**Data:** 2026-12-13  
**Arquivos analisados:** `peer/host.py`, `peer/client.py`

---

## Resumo Executivo

| Componente | Status | Observação |
|------------|--------|------------|
| **Host: `_validar()` / `_descartar()`** | ❌ **FALTANDO** | Sem rate-limiting por IP, sem WARNING logs, sem contadores por IP |
| **Host: `_receber_tudo()`** | ❌ **FALTANDO** | Não respeita `MAX_PACOTES_POR_VOLTA` (64) |
| **Client: `_filtrar()` / `_descartar()`** | ⚠️ **PARCIAL** | Tem contador por motivo (`self.descartados`), mas sem rate-limiting por IP nem WARNING logs |
| **Client: `receber()`** | ✅ **OK** | Respeita `MAX_PACOTES_POR_VOLTA = 64` corretamente |

---

## 1. peer/host.py — Análise Detalhada

### 1.1 `_descartar()` (linhas 243-246)
```python
def _descartar(self, addr, motivo):
    log.debug("descartado de %s: %s", addr, motivo)
    return None
```
**Problemas:**
- Log nível **DEBUG** apenas — em produção com log level INFO/WARNING, descartes ficam invisíveis
- **Nenhum contador** — não incrementa `self.descartados_por_ip` ou similar
- **Nenhum rate-limiting** — não bloqueia/limita IPs que excedem threshold

### 1.2 `_validar()` (linhas 248-282)
Faz validações corretas (tamanho, decode, match_id, pid, origem, tipo por estado), mas:
- Chama `_descartar()` que só loga DEBUG
- **Sem contagem por IP de origem** (`addr`)
- **Sem detecção de flood** (ex: > N pacotes/segundo do mesmo IP)

### 1.3 `_receber_tudo()` (linhas 714-730)
```python
def _receber_tudo(self):
    recebidos = []
    while True:
        try:
            dados, addr = self.sock.recvfrom(2048)
        except BlockingIOError:
            break
        except ConnectionResetError:
            continue
        recebidos.append((dados, addr))
    return recebidos
```
**Problema crítico:**
- **Loop infinito** — drena **TODOS** os pacotes da fila do socket sem limite
- **Não respeita `MAX_PACOTES_POR_VOLTA`** (constante existe em `client.py:46` mas não é usada aqui)
- Um atacante pode encher a fila do socket e travar o loop do host

---

## 2. peer/client.py — Análise Detalhada

### 2.1 `_descartar()` (linhas 429-431)
```python
def _descartar(self, motivo, detalhe=""):
    self.descartados[motivo] = self.descartados.get(motivo, 0) + 1
    log.debug("datagrama descartado (%s) %s", motivo, detalhe)
```
**O que tem:**
- ✅ Contador `self.descartados` por **motivo** (ex: "origem", "invalido", "tipo", "partida", "welcome", "tick")

**O que falta:**
- ❌ Contador **por IP de origem** (`self.descartados_por_ip`)
- ❌ Log **WARNING** quando taxa de descarte excede threshold
- ❌ Rate-limiting / bloqueio temporário de IP abusivo

### 2.2 `_filtrar()` (linhas 433-469)
Validações corretas (origem = host, decode, tipo, match_id, conteúdo), mas:
- Chama `_descartar()` que só loga DEBUG
- **Sem rate-limiting por IP**

### 2.3 `receber()` (linhas 392-427) — ✅ **CORRETO**
```python
def receber(self, timeout):
    ...
    lidos = 0
    while lidos < MAX_PACOTES_POR_VOLTA:  # linha 404: LIMITE 64
        ...
        lidos += 1
        msg = self._filtrar(dados, origem)
        if msg is not None:
            return msg
    return None
```
- Respeita `MAX_PACOTES_POR_VOLTA = 64` (linha 46)
- Limita leitura a 64 pacotes por chamada

### 2.4 Uso de `MAX_PACOTES_POR_VOLTA` nos loops de drenagem — ✅ **CORRETO**
- `rodar_partida()` linha 746: `while msg is not None and drenados < MAX_PACOTES_POR_VOLTA:`
- `confirmar_fim()` linha 1343: `while drenados < MAX_PACOTES_POR_VOLTA and self.receber(espera) is not None:`

---

## 3. Lacunas Identificadas (O que precisa ser implementado)

### Host (`peer/host.py`)
1. **Adicionar contador por IP** em `__init__`:
   ```python
   self.descartados_por_ip = {}  # ip -> count
   self.descartados_por_ip_ts = {}  # ip -> timestamp da última limpeza
   ```

2. **Modificar `_descartar()`** para:
   - Incrementar `self.descartados_por_ip[ip]`
   - Log **WARNING** quando `count > THRESHOLD` (ex: 100 pacotes/segundo)
   - Opcional: auto-ban temporário do IP

3. **Modificar `_receber_tudo()`** para respeitar `MAX_PACOTES_POR_VOLTA`:
   ```python
   MAX_PACOTES_POR_VOLTA = 64  # importar ou definir
   recebidos = []
   while len(recebidos) < MAX_PACOTES_POR_VOLTA:
       ...
   ```

### Client (`peer/client.py`)
1. **Adicionar contador por IP** em `__init__`:
   ```python
   self.descartados_por_ip = {}
   ```

2. **Modificar `_descartar()`** para:
   - Receber `origem` (addr) como parâmetro
   - Incrementar `self.descartados_por_ip[ip]`
   - Log **WARNING** quando threshold excedido

3. **Atualizar chamadas de `_descartar()`** em `_filtrar()` para passar `origem`

---

## 4. Evidências de Código

### Host - `_receber_tudo()` sem limite (linhas 714-730)
```
714:    def _receber_tudo(self):
715:        recebidos = []
716:        while True:
717:            try:
718:                dados, addr = self.sock.recvfrom(2048)
719:            except BlockingIOError:
720:                break
721:            except ConnectionResetError:
722:                continue
723:            recebidos.append((dados, addr))
724:        return recebidos
```

### Client - `receber()` COM limite (linhas 403-405)
```
403:        lidos = 0
404:        while lidos < MAX_PACOTES_POR_VOLTA:
405:            restante = max(fim - time.monotonic(), 0.0)
```

### Client - `_descartar()` só DEBUG, contador por motivo (linhas 429-431)
```
429:    def _descartar(self, motivo, detalhe=""):
430:        self.descartados[motivo] = self.descartados.get(motivo, 0) + 1
431:        log.debug("datagrama descartado (%s) %s", motivo, detalhe)
```

---

## 5. Conclusão e Recomendação

### Status Geral: **BLOQUEADO** para merge
- **Host**: Falhas CRÍTICAS (sem limite em `_receber_tudo`, sem rate-limiting, logs só DEBUG)
- **Client**: Parcial — tem limite em `receber()` mas faltam contadores por IP e WARNING logs

### Próximos Passos Obrigatórios
1. Implementar `MAX_PACOTES_POR_VOLTA` no `host._receber_tudo()`
2. Adicionar `self.descartados_por_ip` em ambos (Host e Client)
3. Elevar log de descarte para **WARNING** quando taxa > threshold (ex: 50 pacotes/s por IP)
4. Adicionar rate-limiting básico (drop silencioso após threshold, ou ban temporário)
5. Testar com flood simulado (ex: `iperf3 -u -b 100M` contra a porta)

### Referência de Threshold Sugerido
- **WARNING log**: > 50 pacotes/segundo do mesmo IP
- **Drop automático**: > 200 pacotes/segundo do mesmo IP
- **Janela de contagem**: 1 segundo (sliding window ou token bucket simples)

---

*Relatório gerado automaticamente pela verificação de agente.*
