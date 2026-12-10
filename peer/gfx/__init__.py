"""Pacote da interface gráfica 3D do DualNode (`peer/gfx/`).

Expõe `criar_ui()` e `configurar_ui()` com fallback automático para
`TerminalUI` quando o Panda3D não estiver instalado ou quando a janela 3D
não puder ser aberta.
"""

import importlib.util
import logging
import os
import sys

from peer.gfx.palette import QUALITY_LEVELS, UI_MODES
from peer.ui import TerminalUI

log = logging.getLogger("dualnode.gfx")

_SENTINEL = object()
_DEFAULT_UI_MODE: str | None = None
_DEFAULT_QUALITY: str | None = None


def panda3d_disponivel() -> bool:
    """Retorna True se o Panda3D puder ser localizado no ambiente Python atual."""
    try:
        if sys.modules.get("panda3d", _SENTINEL) is None:
            return False
        if sys.modules.get("panda3d.core", _SENTINEL) is None:
            return False
        return importlib.util.find_spec("panda3d.core") is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def configurar_ui(ui_mode: str | None = None, quality: str | None = None) -> None:
    """Define preferências padrão de processo (ex.: vindas de `--ui` e `--quality`)."""
    global _DEFAULT_UI_MODE, _DEFAULT_QUALITY
    if ui_mode is not None:
        _DEFAULT_UI_MODE = str(ui_mode).strip().lower()
    if quality is not None:
        _DEFAULT_QUALITY = str(quality).strip().lower()


def resetar_config_ui() -> None:
    """Restaura as preferências padrão configuradas em memória (útil para testes)."""
    global _DEFAULT_UI_MODE, _DEFAULT_QUALITY
    _DEFAULT_UI_MODE = None
    _DEFAULT_QUALITY = None


def resolver_modo_ui(modo: str | None = None) -> str:
    """Resolve o modo efetivo ('3d' ou 'terminal') respeitando argumento > CLI > env."""
    bruto = modo
    if bruto is None:
        bruto = _DEFAULT_UI_MODE
    if bruto is None:
        bruto = os.environ.get("DUALNODE_UI")
    if bruto is None or not str(bruto).strip():
        return "3d"
    norm = str(bruto).strip().lower()
    if norm not in UI_MODES:
        log.warning("Modo de UI desconhecido '%s'; usando '3d'", norm)
        return "3d"
    return norm


def resolver_qualidade(quality: str | None = None) -> str:
    """Resolve a qualidade ('low', 'medium' ou 'high') respeitando arg > CLI > env."""
    bruto = quality
    if bruto is None:
        bruto = _DEFAULT_QUALITY
    if bruto is None:
        bruto = os.environ.get("DUALNODE_QUALITY")
    if bruto is None or not str(bruto).strip():
        return "medium"
    norm = str(bruto).strip().lower()
    if norm not in QUALITY_LEVELS:
        log.warning("Qualidade grafica desconhecida '%s'; usando 'medium'", norm)
        return "medium"
    return norm


def criar_ui(
    modo: str | None = None,
    quality: str | None = None,
    offscreen: bool | None = None,
    fallback: bool = True,
):
    """Fábrica principal da UI da partida (`GraphicalUI` ou `TerminalUI`)."""
    modo_efetivo = resolver_modo_ui(modo)
    qualidade_efetiva = resolver_qualidade(quality)

    if modo_efetivo == "terminal":
        return TerminalUI()

    if not panda3d_disponivel():
        if not fallback:
            raise RuntimeError("Panda3D nao esta instalado")
        aviso = "[AVISO UI 3D] Panda3D nao esta instalado; usando TerminalUI."
        log.warning("Panda3D indisponivel; voltando para TerminalUI")
        print(aviso, file=sys.stderr)
        return TerminalUI()

    from peer.gfx.ui3d import GraphicalUI

    return GraphicalUI(
        quality=qualidade_efetiva,
        offscreen=offscreen,
        fallback=fallback,
    )


__all__ = [
    "configurar_ui",
    "criar_ui",
    "panda3d_disponivel",
    "resetar_config_ui",
    "resolver_modo_ui",
    "resolver_qualidade",
]
