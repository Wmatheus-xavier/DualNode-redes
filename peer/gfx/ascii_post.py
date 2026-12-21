"""Pós-processamento ASCII fotográfico colorido em tela cheia (GLSL + fallback CPU).

Este módulo é puro no topo (não importa `panda3d` nem `direct` ao ser importado)
para permitir testes unitários sem GPU.
"""

from __future__ import annotations

import logging
import math

from peer.gfx.ascii_textures import ASCII_FONT_8X8, ATLAS_CHARS, GLSL_ASCII_HELPER

log = logging.getLogger("dualnode.gfx.ascii_post")

PRESET_ORDER: tuple[str, ...] = ("low", "medium", "high")

QUALITY_PRESETS: dict[str, dict[str, object]] = {
    "low": {
        "cell_w": 8,
        "cell_h": 8,
        "samples": 4,
        "edges": False,
        "dither": 0.0,
        "scanlines": 0.0,
        "grain": 0.0,
    },
    "medium": {
        "cell_w": 6,
        "cell_h": 8,
        "samples": 4,
        "edges": True,
        "dither": 0.0,
        "scanlines": 0.0,
        "grain": 0.0,
    },
    "high": {
        "cell_w": 5,
        "cell_h": 7,
        "samples": 9,
        "edges": True,
        "dither": 0.0,
        "scanlines": 0.0,
        "grain": 0.0,
    },
}

ASCII_RAMPS: dict[str, str] = {
    "detailed": " .'`,-:~;=+*!xoO0H#%$&MW@",
    "classic": " .,:;-~=+*xo#%&@",
    "dense": " .,:;~=+*xoO0IHS#%$8MW&@",
    "minimal": " .:-=+*#%@",
}

RAMP_NAMES: tuple[str, ...] = ("detailed", "classic", "dense", "minimal")

_ATLAS_INDEX_BY_CHAR: dict[str, int] = {ch: idx for idx, ch in enumerate(ATLAS_CHARS)}
_EDGE_INDICES: tuple[int, int, int, int] = (
    _ATLAS_INDEX_BY_CHAR["|"],
    _ATLAS_INDEX_BY_CHAR["-"],
    _ATLAS_INDEX_BY_CHAR["/"],
    _ATLAS_INDEX_BY_CHAR["\\"],
)
_FONT_MASK_CACHE = None

_DEFAULT_PARAMS: dict[str, object] = {
    "edge_threshold": 0.80,
    "saturation": 1.62,
    "brightness": 2.00,
    "bg_dim": 0.10,
    "hud_ascii": False,
    "enabled": True,
}

_PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    "edge_threshold": (0.01, 2.0),
    "saturation": (0.0, 3.0),
    "brightness": (0.1, 3.0),
    "bg_dim": (0.0, 0.5),
    "dither": (0.0, 0.25),
    "grain": (0.0, 0.25),
    "scanlines": (0.0, 0.5),
}


def compute_grid(width: int, height: int, cell_w: int, cell_h: int) -> tuple[int, int]:
    """Calcula `(cols, rows)` de células ASCII para uma resolução e tamanho de célula."""
    for nome, val in (("width", width), ("height", height), ("cell_w", cell_w), ("cell_h", cell_h)):
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValueError(f"{nome} deve ser inteiro positivo, recebido {val!r}")
    return (max(1, width // cell_w), max(1, height // cell_h))


def build_ramp(name: str = "detailed") -> str:
    """Retorna a rampa de caracteres ASCII imprimíveis (0x20..0x7E) pelo nome."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Nome de rampa inválido: {name!r}")
    norm = name.strip().lower()
    if norm not in ASCII_RAMPS:
        raise ValueError(f"Rampa desconhecida: {name!r}")
    return ASCII_RAMPS[norm]


def ramp_to_atlas_indices(ramp: str) -> tuple[int, ...]:
    """Converte uma rampa ASCII em índices válidos do atlas (`0..63`)."""
    if not isinstance(ramp, str) or not ramp:
        raise ValueError("Rampa deve ser uma string não vazia")
    indices: list[int] = []
    for ch in ramp:
        if not (0x20 <= ord(ch) <= 0x7E):
            raise ValueError(f"Caractere fora do ASCII imprimível: {ch!r}")
        if ch not in _ATLAS_INDEX_BY_CHAR:
            raise ValueError(f"Caractere ausente do atlas ASCII: {ch!r}")
        indices.append(_ATLAS_INDEX_BY_CHAR[ch])
    return tuple(indices)


def parse_ascii_post_flag(value: object, default: bool = True) -> bool:
    """Interpreta flag booleana de ambiente/CLI (`0/1`, `on/off`, `true/false`)."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    norm = str(value).strip().lower()
    if not norm:
        return default
    if norm in ("0", "false", "no", "off"):
        return False
    if norm in ("1", "true", "yes", "on"):
        return True
    return default


def _validate_int_param(key: str, val: object, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ValueError(f"{key} deve ser inteiro em [{lo}, {hi}], recebido {val!r}")
    return val


def _validate_float_param(key: str, val: object, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{key} deve ser numérico, recebido {val!r}")
    fval = float(val)
    if not math.isfinite(fval) or not (lo <= fval <= hi):
        raise ValueError(f"{key} fora do intervalo [{lo}, {hi}]: {val!r}")
    return fval


def validate_params(params: dict[str, object]) -> dict[str, object]:
    """Valida e normaliza dicionário de parâmetros do filtro ASCII."""
    validated: dict[str, object] = {}
    for key, val in params.items():
        if key in ("cell_w", "cell_h"):
            validated[key] = _validate_int_param(key, val, 2, 64)
        elif key == "samples":
            if isinstance(val, bool) or not isinstance(val, int) or val not in (1, 4, 9):
                raise ValueError(f"samples deve ser 1, 4 ou 9, recebido {val!r}")
            validated[key] = val
        elif key in ("edges", "hud_ascii", "enabled"):
            if not isinstance(val, bool):
                raise ValueError(f"{key} deve ser bool, recebido {val!r}")
            validated[key] = val
        elif key in _PARAM_BOUNDS:
            lo, hi = _PARAM_BOUNDS[key]
            validated[key] = _validate_float_param(key, val, lo, hi)
        elif key == "preset":
            norm = str(val).strip().lower() if isinstance(val, str) else ""
            if norm not in QUALITY_PRESETS:
                raise ValueError(f"Preset desconhecido: {val!r}")
            validated[key] = norm
        elif key == "ramp":
            build_ramp(val if isinstance(val, str) else "")
            validated[key] = str(val).strip().lower()
        else:
            raise ValueError(f"Parâmetro desconhecido: {key!r}")
    return validated


def _get_font_masks():
    """Retorna tabela `(64, 8, 8)` float32 em `[0, 1]` para renderização CPU."""
    global _FONT_MASK_CACHE
    if _FONT_MASK_CACHE is not None:
        return _FONT_MASK_CACHE
    import numpy as np

    masks = np.zeros((len(ATLAS_CHARS), 8, 8), dtype=np.float32)
    for idx, ch in enumerate(ATLAS_CHARS):
        rows = ASCII_FONT_8X8[ch]
        for gy, bits in enumerate(rows):
            for gx in range(8):
                if (bits >> (7 - gx)) & 1:
                    masks[idx, gy, gx] = 1.0
    _FONT_MASK_CACHE = masks
    return masks


def render_ascii_cpu_frame(
    rgb_u8,
    ramp_indices: tuple[int, ...],
    fg_boost: float = 1.25,
    bg_dim: float = 0.06,
):
    """Renderiza imagem `(rows, cols, 3)` uint8 em quadros RGBA `(rows*8, cols*8, 4)` via numpy."""
    import numpy as np

    rgb = np.asarray(rgb_u8, dtype=np.float32) / 255.0
    if rgb.ndim != 3 or rgb.shape[2] < 3:
        raise ValueError("rgb_u8 deve ter formato (rows, cols, 3)")
    rgb = rgb[:, :, :3]
    rows, cols, _ = rgb.shape
    lum = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]
    max_c = np.max(rgb, axis=2)
    eff_lum = np.clip(0.65 * lum + 0.35 * max_c, 0.0, 1.0)
    lut = np.asarray(ramp_indices, dtype=np.int32)
    slot = np.clip((np.power(eff_lum, 0.78) * (len(lut) - 0.01)).astype(np.int32), 0, len(lut) - 1)
    slot = np.where(eff_lum < 0.015, 0, slot)
    glyph_idx = lut[slot]
    masks = _get_font_masks()[glyph_idx]  # (rows, cols, 8, 8)
    fg = np.clip(rgb * float(fg_boost), 0.0, 1.0)[:, :, None, None, :]
    bg = np.clip(rgb * float(bg_dim), 0.0, 1.0)[:, :, None, None, :]
    m = masks[:, :, :, :, None]
    out_rgb = bg * (1.0 - m) + fg * m
    out_rgb = out_rgb.transpose(0, 2, 1, 3, 4).reshape(rows * 8, cols * 8, 3)
    out_rgba = np.empty((rows * 8, cols * 8, 4), dtype=np.uint8)
    out_rgba[:, :, :3] = np.clip(out_rgb * 255.0, 0.0, 255.0).astype(np.uint8)
    out_rgba[:, :, 3] = 255
    return out_rgba


_ASCII_POST_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = p3d_MultiTexCoord0;
}
"""

_ASCII_POST_FRAG = """#version 120
uniform sampler2D u_scene_tex;
uniform sampler2D u_ramp_lut;
uniform float u_ramp_len;
uniform vec2 u_resolution;
uniform vec2 u_cell_size;
uniform vec2 u_uv_scale;
uniform vec2 u_uv_max;
uniform float u_samples;
uniform float u_edges;
uniform float u_edge_threshold;
uniform float u_saturation;
uniform float u_brightness;
uniform float u_bg_dim;
uniform float u_dither;
uniform float u_grain;
uniform float u_scanlines;
uniform float u_time;
varying vec2 v_uv;
""" + GLSL_ASCII_HELPER + """
float _cell_luma(vec3 c) {
    float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));
    float mc = max(c.r, max(c.g, c.b));
    return mix(lum, mc, 0.35);
}

float _bayer4(vec2 cid) {
    vec2 m = mod(cid, 4.0);
    float b0 = mod(m.x, 2.0) * 2.0 + mod(m.y, 2.0);
    float b1 = floor(m.x * 0.5) * 2.0 + floor(m.y * 0.5);
    float idx = mod(b0 * 4.0 + b1, 16.0);
    return (idx / 15.0) - 0.5;
}

float _ramp_index(float slot) {
    float s = clamp(slot, 0.0, max(u_ramp_len - 1.0, 0.0));
    float u = (floor(s + 0.5) + 0.5) / 64.0;
    return floor(texture2D(u_ramp_lut, vec2(u, 0.5)).r * 255.0 + 0.5);
}

vec3 _sample_scene(vec2 uv) {
    return max(texture2D(u_scene_tex, clamp(uv, vec2(0.0005), u_uv_max)).rgb, vec3(0.0));
}

float _ascii_glyph_sharp(float glyph_idx, vec2 cell_uv, vec2 cell_size) {
    float p_x = floor(cell_uv.x * cell_size.x);
    float p_y = floor((1.0 - cell_uv.y) * cell_size.y);
    float gap_x = (cell_size.x >= 5.0) ? 1.0 : 0.0;
    float gap_y = (cell_size.y >= 6.0) ? 1.0 : 0.0;
    // 1px de respiro limpo a direita e embaixo de cada celula
    if (p_x >= cell_size.x - gap_x || p_y >= cell_size.y - gap_y) {
        return 0.0;
    }

    float idx = floor(clamp(glyph_idx, 0.0, 63.0) + 0.001);
    float col = mod(idx, 16.0);
    float row = floor(idx / 16.0);

    // Mapeamento simetrico do centro do 1o pixel ativo ao ultimo:
    // Em ASCII_FONT_8X8 quase todos os glifos usam exatamente colunas 1..6 e linhas 0..6.
    float span_x = max(1.0, (cell_size.x - gap_x) - 1.0);
    float span_y = max(1.0, (cell_size.y - gap_y) - 1.0);
    float tx = col * 8.0 + clamp(floor(1.0 + (p_x / span_x) * 5.0 + 0.5), 0.0, 7.0);
    float ty = row * 8.0 + clamp(floor((p_y / span_y) * 6.0 + 0.5), 0.0, 7.0);
    float u0 = (tx + 0.5) / 128.0;
    float v0 = (63.5 - ty) / 64.0;
    return step(0.5, texture2D(u_ascii_atlas, vec2(u0, v0)).r);
}

void main() {
    vec2 px = v_uv * u_resolution;
    vec2 cell_id = floor(px / u_cell_size);
    vec2 cell_uv = fract(px / u_cell_size);
    vec2 step_uv = (u_cell_size / u_resolution) * u_uv_scale;
    vec2 base_uv = ((cell_id + 0.5) * u_cell_size / u_resolution) * u_uv_scale;

    vec3 avg_col = vec3(0.0);
    vec3 peak_col = vec3(0.0);
    if (u_samples < 2.0) {
        avg_col = _sample_scene(base_uv);
        peak_col = avg_col;
    } else if (u_samples < 6.0) {
        vec2 o = step_uv * 0.25;
        vec3 s0 = _sample_scene(base_uv + vec2(-o.x, -o.y));
        vec3 s1 = _sample_scene(base_uv + vec2( o.x, -o.y));
        vec3 s2 = _sample_scene(base_uv + vec2(-o.x,  o.y));
        vec3 s3 = _sample_scene(base_uv + vec2( o.x,  o.y));
        avg_col = (s0 + s1 + s2 + s3) * 0.25;
        peak_col = max(max(s0, s1), max(s2, s3));
    } else {
        for (int iy = -1; iy <= 1; iy++) {
            for (int ix = -1; ix <= 1; ix++) {
                vec3 s = _sample_scene(base_uv + vec2(float(ix), float(iy)) * (step_uv * 0.28));
                avg_col += s;
                peak_col = max(peak_col, s);
            }
        }
        avg_col *= (1.0 / 9.0);
    }

    // Realca detalhes finos (neons, motos e rastros) sobre o fundo escuro
    vec3 cell_col = mix(avg_col, peak_col, 0.48);
    float max_c = max(cell_col.r, max(cell_col.g, cell_col.b));
    float lum = _cell_luma(cell_col);

    float glyph_idx = _ramp_index(0.0);
    if (lum >= 0.012) {
        float toned = clamp(pow(lum, 0.68) + _bayer4(cell_id) * u_dither, 0.0, 0.999);
        float slot = floor(toned * u_ramp_len);
        if (max_c > 0.80 && lum > 0.68) {
            slot = max(slot, u_ramp_len - 2.0);
        }
        glyph_idx = _ramp_index(slot);
    }

    float is_edge = 0.0;
    if (u_edges > 0.5 && lum > 0.045 && lum < 0.72) {
        vec2 e = step_uv * 0.90;
        float tl = _cell_luma(_sample_scene(base_uv + vec2(-e.x,  e.y)));
        float tc = _cell_luma(_sample_scene(base_uv + vec2( 0.0,  e.y)));
        float tr = _cell_luma(_sample_scene(base_uv + vec2( e.x,  e.y)));
        float ml = _cell_luma(_sample_scene(base_uv + vec2(-e.x,  0.0)));
        float mr = _cell_luma(_sample_scene(base_uv + vec2( e.x,  0.0)));
        float bl = _cell_luma(_sample_scene(base_uv + vec2(-e.x, -e.y)));
        float bc = _cell_luma(_sample_scene(base_uv + vec2( 0.0, -e.y)));
        float br = _cell_luma(_sample_scene(base_uv + vec2( e.x, -e.y)));
        float gx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl);
        float gy = (tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br);
        float grad = length(vec2(gx, gy));
        if (grad > u_edge_threshold) {
            is_edge = 1.0;
            float ang = abs(atan(gy, gx));
            if (ang < 0.3927 || ang > 2.7489) {
                glyph_idx = 16.0;
            } else if (ang > 1.1781 && ang < 1.9635) {
                glyph_idx = 4.0;
            } else if ((gx * gy) >= 0.0) {
                glyph_idx = 22.0;
            } else {
                glyph_idx = 21.0;
            }
        }
    }

    float g_mask = _ascii_glyph_sharp(glyph_idx, cell_uv, u_cell_size);
    float gray = dot(cell_col, vec3(0.2126, 0.7152, 0.0722));
    vec3 sat_col = clamp(mix(vec3(gray), cell_col, u_saturation), 0.0, 1.0);
    // Compensa a menor cobertura de pixel de glifos finos e destaca arestas
    float edge_boost = mix(1.0, 1.28, is_edge);
    float tone_lift = mix(1.10, 1.0, clamp(lum, 0.0, 1.0));
    vec3 fg_col = clamp(sat_col * u_brightness * edge_boost * tone_lift, 0.0, 1.0);
    vec3 bg_col = sat_col * u_bg_dim;
    vec3 final_col = mix(bg_col, fg_col, g_mask);

    if (u_scanlines > 0.001) {
        float scan = 1.0 - u_scanlines * (0.5 + 0.5 * sin(px.y * 3.14159265));
        final_col *= scan;
    }
    if (u_grain > 0.001 && lum > 0.02) {
        float rnd = fract(sin(dot(cell_id + floor(u_time * 24.0), vec2(12.9898, 78.233))) * 43758.5453);
        final_col += (rnd - 0.5) * u_grain * g_mask;
    }

    gl_FragColor = vec4(clamp(final_col, 0.0, 1.0), 1.0);
}
"""


class AsciiPostFX:
    """Filtro de pós-processamento ASCII em tela cheia com fallback CPU."""

    def __init__(
        self,
        preset: str = "medium",
        ramp: str = "detailed",
        enabled: bool = True,
        hud_ascii: bool = False,
    ) -> None:
        norm_preset = str(preset or "medium").strip().lower()
        if norm_preset not in QUALITY_PRESETS:
            norm_preset = "medium"
        norm_ramp = str(ramp or "detailed").strip().lower()
        if norm_ramp not in ASCII_RAMPS:
            norm_ramp = "detailed"

        self._preset = norm_preset
        self._ramp = norm_ramp
        self._params: dict[str, object] = dict(_DEFAULT_PARAMS)
        self._params.update(QUALITY_PRESETS[norm_preset])
        self._params["enabled"] = bool(enabled)
        self._params["hud_ascii"] = bool(hud_ascii)

        self._base = None
        self._orig_dr = None
        self._source_cam = None
        self._orig_dr_clears: tuple = ()
        self._orig_win_clears: tuple = ()
        self._hud_dr = None
        self._hud_buf_dr = None
        self._buf = None
        self._buf_dr = None
        self._scene_tex = None
        self._atlas_tex = None
        self._ramp_tex = None
        self._quad = None
        self._quad_cam = None
        self._sync_task = None
        self._sync_task_name = f"ascii_post_sync_{id(self)}"
        self._backend = "off"
        self._active = False
        self._win_size = (1280, 720)
        self._elapsed = 0.0
        self._cpu_tex = None
        self._cpu_size = (120, 68)

    @property
    def enabled(self) -> bool:
        return bool(self._params["enabled"])

    @property
    def active(self) -> bool:
        return self._active

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def preset(self) -> str:
        return self._preset

    @property
    def ramp(self) -> str:
        return self._ramp

    def get_params(self) -> dict[str, object]:
        """Retorna cópia dos parâmetros atuais do filtro."""
        out = dict(self._params)
        out["preset"] = self._preset
        out["ramp"] = self._ramp
        return out

    def setup(self, base, render, camera) -> bool:
        """Configura buffer offscreen, quad e shader ASCII na janela Panda3D."""
        if self._active:
            self.destroy()
        self._base = base
        win = getattr(base, "win", None)
        if win is None:
            log.warning("Janela indisponível para AsciiPostFX")
            return False

        self._orig_dr, self._source_cam = self._find_scene_region(win, camera)
        if self._orig_dr is None or self._source_cam is None:
            log.warning("DisplayRegion 3D não encontrada para AsciiPostFX")
            return False

        self._win_size = (max(1, int(win.getXSize())), max(1, int(win.getYSize())))
        self._save_clears(win, self._orig_dr)

        if self._supports_glsl(win) and self._setup_glsl(win):
            self._backend = "glsl"
            self._active = True
            self._register_sync_task()
            self._sync_all_uniforms()
            self._apply_enabled_state()
            return True

        if self._setup_cpu_fallback(win):
            self._backend = "cpu"
            self._active = True
            self._register_sync_task()
            self._apply_enabled_state()
            return True

        self._backend = "off"
        self._active = False
        self._restore_regions()
        return False

    def _find_scene_region(self, win, camera):
        regions = [dr for dr in win.getDisplayRegions() if dr.isActive()]
        for dr in regions:
            if dr.getCamera() == camera:
                return dr, camera
        for dr in regions:
            cam = dr.getCamera()
            if cam is None or cam.isEmpty():
                continue
            if cam.getName() not in ("cam2d", "cam2dp") and dr.getSort() == 0:
                return dr, cam
        return None, None

    def _find_hud_region(self, win):
        cam2d = getattr(self._base, "cam2d", None)
        if cam2d is None or cam2d.isEmpty():
            return None
        for dr in win.getDisplayRegions():
            if dr.getCamera() == cam2d:
                return dr
        return None

    def _supports_glsl(self, win) -> bool:
        gsg = win.getGsg() if hasattr(win, "getGsg") else None
        if gsg is None:
            return False
        try:
            return bool(gsg.getSupportsGlsl())
        except Exception:
            return False

    def _save_clears(self, win, dr) -> None:
        self._orig_win_clears = self._read_clears(win)
        self._orig_dr_clears = self._read_clears(dr)

    def _read_clears(self, target) -> tuple:
        from panda3d.core import GraphicsOutput

        slots = (
            GraphicsOutput.RTPColor,
            GraphicsOutput.RTPDepth,
            GraphicsOutput.RTPStencil,
        )
        return tuple((s, target.getClearActive(s), target.getClearValue(s)) for s in slots)

    def _write_clears(self, target, clears: tuple) -> None:
        for slot, active, val in clears:
            target.setClearActive(slot, active)
            target.setClearValue(slot, val)

    def _create_offscreen_buffer(self, win, width: int, height: int, copy_ram: bool):
        from panda3d.core import (
            FrameBufferProperties,
            GraphicsOutput,
            GraphicsPipe,
            Texture,
            WindowProperties,
        )

        ge = getattr(self._base, "graphicsEngine", None)
        if ge is None or not hasattr(win, "getPipe") or not hasattr(win, "getGsg"):
            return None, None
        fb_props = FrameBufferProperties()
        fb_props.setBackBuffers(0)
        fb_props.setRgbColor(True)
        fb_props.setRgbaBits(8, 8, 8, 8)
        fb_props.setDepthBits(24)
        win_props = WindowProperties.size(max(1, width), max(1, height))
        buf = ge.makeOutput(
            win.getPipe(),
            "ascii_post_buf",
            win.getSort() - 10,
            fb_props,
            win_props,
            GraphicsPipe.BFRefuseWindow | GraphicsPipe.BFResizeable,
            win.getGsg(),
            win,
        )
        if buf is None:
            return None, None
        tex = Texture("ascii_post_scene")
        tex.setWrapU(Texture.WM_clamp)
        tex.setWrapV(Texture.WM_clamp)
        tex.setMinfilter(Texture.FT_linear)
        tex.setMagfilter(Texture.FT_linear)
        mode = GraphicsOutput.RTMCopyRam if copy_ram else GraphicsOutput.RTMBindOrCopy
        buf.addRenderTexture(tex, mode, GraphicsOutput.RTPColor)
        buf.setSort(win.getSort() - 10)
        return buf, tex

    def _setup_glsl(self, win) -> bool:
        from panda3d.core import Shader
        from peer.gfx.ascii_textures import make_ascii_atlas_texture

        buf, tex = self._create_offscreen_buffer(win, self._win_size[0], self._win_size[1], False)
        if buf is None or tex is None:
            return False

        shader = Shader.make(Shader.SL_GLSL, _ASCII_POST_VERT, _ASCII_POST_FRAG)
        if shader is None:
            log.warning("Falha ao compilar shader GLSL do AsciiPostFX")
            self._remove_buffer(buf)
            return False

        self._buf = buf
        self._scene_tex = tex
        self._atlas_tex = make_ascii_atlas_texture()
        self._ramp_tex = self._build_ramp_lut_texture()

        dr = buf.makeDisplayRegion()
        dr.setSort(0)
        dr.setCamera(self._source_cam)
        dr.setActive(True)
        self._write_clears(buf, self._orig_win_clears)
        self._write_clears(dr, self._orig_dr_clears)
        self._buf_dr = dr

        self._build_fullscreen_quad(self._scene_tex, shader)
        return True

    def _setup_cpu_fallback(self, win) -> bool:
        try:
            import numpy as np  # noqa: F401
        except Exception:
            log.warning("GLSL e numpy indisponíveis; AsciiPostFX desativado")
            return False

        cw, ch = self._cpu_size
        buf, tex = self._create_offscreen_buffer(win, cw, ch, True)
        if buf is None or tex is None:
            log.warning("Buffer CPU indisponível no backend atual; AsciiPostFX desativado")
            return False

        from panda3d.core import SamplerState, Texture

        cpu_tex = Texture("ascii_post_cpu")
        cpu_tex.setup2dTexture(cw * 8, ch * 8, Texture.T_unsigned_byte, Texture.F_rgba8)
        cpu_tex.setMinfilter(SamplerState.FT_nearest)
        cpu_tex.setMagfilter(SamplerState.FT_nearest)

        self._buf = buf
        self._scene_tex = tex
        self._cpu_tex = cpu_tex

        dr = buf.makeDisplayRegion()
        dr.setSort(0)
        dr.setCamera(self._source_cam)
        dr.setActive(True)
        self._write_clears(buf, self._orig_win_clears)
        self._write_clears(dr, self._orig_dr_clears)
        self._buf_dr = dr

        self._build_fullscreen_quad(cpu_tex, None)
        return True

    def _build_fullscreen_quad(self, tex, shader) -> None:
        from panda3d.core import Camera, CardMaker, NodePath, OrthographicLens

        cm = CardMaker("ascii_post_quad")
        cm.setFrameFullscreenQuad()
        quad = NodePath(cm.generate())
        quad.setDepthTest(False)
        quad.setDepthWrite(False)
        quad.setTexture(tex)

        cam_node = Camera("ascii_post_cam")
        lens = OrthographicLens()
        lens.setFilmSize(2, 2)
        lens.setFilmOffset(0, 0)
        lens.setNearFar(-1000, 1000)
        cam_node.setLens(lens)
        quad_cam = quad.attachNewNode(cam_node)

        if shader is not None:
            quad.setShader(shader)
            quad.setShaderInput("u_scene_tex", self._scene_tex)
            quad.setShaderInput("u_ascii_atlas", self._atlas_tex)
            quad.setShaderInput("u_ramp_lut", self._ramp_tex)

        self._quad = quad
        self._quad_cam = quad_cam

    def _build_ramp_lut_texture(self):
        from panda3d.core import PNMImage, SamplerState, Texture

        indices = ramp_to_atlas_indices(build_ramp(self._ramp))
        img = PNMImage(64, 1, 4)
        for i in range(64):
            val = indices[min(i, len(indices) - 1)] / 255.0
            img.setXelA(i, 0, val, 0.0, 0.0, 1.0)
        tex = Texture("ascii_post_ramp_lut")
        tex.load(img)
        tex.setWrapU(SamplerState.WM_clamp)
        tex.setWrapV(SamplerState.WM_clamp)
        tex.setMinfilter(SamplerState.FT_nearest)
        tex.setMagfilter(SamplerState.FT_nearest)
        return tex

    def _update_ramp_lut_texture(self) -> None:
        if self._ramp_tex is None:
            return
        from panda3d.core import PNMImage

        indices = ramp_to_atlas_indices(build_ramp(self._ramp))
        img = PNMImage(64, 1, 4)
        for i in range(64):
            val = indices[min(i, len(indices) - 1)] / 255.0
            img.setXelA(i, 0, val, 0.0, 0.0, 1.0)
        self._ramp_tex.load(img)

    def _register_sync_task(self) -> None:
        task_mgr = getattr(self._base, "taskMgr", None)
        if task_mgr is not None:
            self._sync_task = task_mgr.add(self._on_pre_render, self._sync_task_name, sort=49)

    def _on_pre_render(self, task):
        if not self._active or self._base is None:
            return task.done
        win = getattr(self._base, "win", None)
        if win is not None:
            w, h = int(win.getXSize()), int(win.getYSize())
            if w > 0 and h > 0 and (w, h) != self._win_size:
                self.resize(w, h)
        if self._backend == "glsl" and self._quad is not None and self.enabled:
            dt = getattr(getattr(self._base, "clock", None), "getDt", lambda: 0.016)()
            self._elapsed += max(0.0, float(dt))
            self._quad.setShaderInput("u_time", self._elapsed)
            self._sync_uv_uniforms()
        elif self._backend == "cpu" and self.enabled:
            self._step_cpu_frame()
        return task.cont

    def _step_cpu_frame(self) -> None:
        if self._scene_tex is None or self._cpu_tex is None or not self._scene_tex.hasRamImage():
            return
        import numpy as np

        cw, ch = self._cpu_size
        raw = self._scene_tex.getRamImageAs("RGB")
        arr = np.frombuffer(raw, dtype=np.uint8)
        if arr.size < cw * ch * 3:
            return
        rgb = arr[: cw * ch * 3].reshape((ch, cw, 3))
        indices = ramp_to_atlas_indices(build_ramp(self._ramp))
        rgba = render_ascii_cpu_frame(rgb, indices, bg_dim=float(self._params["bg_dim"]))
        self._cpu_tex.setRamImage(rgba.tobytes())

    def _sync_uv_uniforms(self) -> None:
        if self._quad is None or self._scene_tex is None:
            return
        sc = self._scene_tex.getTexScale()
        tw = max(1, int(self._scene_tex.getXSize()))
        th = max(1, int(self._scene_tex.getYSize()))
        uv_max = (max(0.001, float(sc[0]) - 0.5 / tw), max(0.001, float(sc[1]) - 0.5 / th))
        self._quad.setShaderInput("u_uv_scale", (float(sc[0]), float(sc[1])))
        self._quad.setShaderInput("u_uv_max", uv_max)

    def _sync_all_uniforms(self) -> None:
        if self._quad is None or self._backend != "glsl":
            return
        self._quad.setShaderInput("u_resolution", (float(self._win_size[0]), float(self._win_size[1])))
        self._quad.setShaderInput("u_cell_size", (float(self._params["cell_w"]), float(self._params["cell_h"])))
        self._quad.setShaderInput("u_ramp_len", float(len(build_ramp(self._ramp))))
        self._quad.setShaderInput("u_samples", float(self._params["samples"]))
        self._quad.setShaderInput("u_edges", 1.0 if self._params["edges"] else 0.0)
        self._quad.setShaderInput("u_edge_threshold", float(self._params["edge_threshold"]))
        self._quad.setShaderInput("u_saturation", float(self._params["saturation"]))
        self._quad.setShaderInput("u_brightness", float(self._params["brightness"]))
        self._quad.setShaderInput("u_bg_dim", float(self._params["bg_dim"]))
        self._quad.setShaderInput("u_dither", float(self._params["dither"]))
        self._quad.setShaderInput("u_grain", float(self._params["grain"]))
        self._quad.setShaderInput("u_scanlines", float(self._params["scanlines"]))
        self._quad.setShaderInput("u_time", self._elapsed)
        self._sync_uv_uniforms()

    def _apply_enabled_state(self) -> None:
        if not self._active or self._orig_dr is None or self._buf is None:
            return
        if self.enabled:
            self._orig_dr.setCamera(self._quad_cam)
            self._orig_dr.disableClears()
            self._buf.setActive(True)
        else:
            self._orig_dr.setCamera(self._source_cam)
            self._write_clears(self._orig_dr, self._orig_dr_clears)
            self._buf.setActive(False)
        self._apply_hud_routing()

    def _apply_hud_routing(self) -> None:
        win = getattr(self._base, "win", None)
        if win is None or self._buf is None:
            return
        if self._hud_dr is None:
            self._hud_dr = self._find_hud_region(win)
        if self._hud_dr is None:
            return
        want_hud_ascii = bool(self._params["hud_ascii"]) and self.enabled
        if want_hud_ascii:
            self._hud_dr.setActive(False)
            if self._hud_buf_dr is None:
                dr2 = self._buf.makeDisplayRegion()
                dr2.setSort(10)
                dr2.setCamera(self._base.cam2d)
                dr2.setClearDepthActive(True)
                self._hud_buf_dr = dr2
            self._hud_buf_dr.setActive(True)
        else:
            if self._hud_buf_dr is not None:
                self._hud_buf_dr.setActive(False)
            self._hud_dr.setActive(True)

    def set_params(self, **kwargs) -> dict[str, object]:
        """Atualiza parâmetros do filtro validando valores e sincronizando uniforms."""
        validated = validate_params(kwargs)
        if "preset" in validated:
            self._preset = str(validated.pop("preset"))
            self._params.update(QUALITY_PRESETS[self._preset])
        if "ramp" in validated:
            self._ramp = str(validated.pop("ramp"))
            self._update_ramp_lut_texture()
        self._params.update(validated)
        if self._active:
            self._sync_all_uniforms()
            self._apply_enabled_state()
        return self.get_params()

    def toggle(self) -> bool:
        """Alterna o filtro ASCII ligado/desligado e retorna o novo estado."""
        self.set_params(enabled=not self.enabled)
        return self.enabled

    def cycle_preset(self) -> str:
        """Alterna entre os presets `low -> medium -> high` e retorna o novo preset."""
        idx = PRESET_ORDER.index(self._preset) if self._preset in PRESET_ORDER else 0
        next_preset = PRESET_ORDER[(idx + 1) % len(PRESET_ORDER)]
        self.set_params(preset=next_preset)
        return self._preset

    def cycle_ramp(self) -> str:
        """Alterna entre as rampas ASCII disponíveis e retorna o nome da nova rampa."""
        idx = RAMP_NAMES.index(self._ramp) if self._ramp in RAMP_NAMES else 0
        next_ramp = RAMP_NAMES[(idx + 1) % len(RAMP_NAMES)]
        self.set_params(ramp=next_ramp)
        return self._ramp

    def resize(self, width: int, height: int) -> None:
        """Redimensiona o buffer offscreen e atualiza os uniforms de resolução."""
        w, h = max(1, int(width)), max(1, int(height))
        self._win_size = (w, h)
        if not self._active:
            return
        if self._buf is not None and self._backend == "glsl":
            self._buf.setSize(w, h)
        self._sync_all_uniforms()

    def _remove_buffer(self, buf) -> None:
        if buf is None:
            return
        try:
            buf.clearRenderTextures()
            buf.removeAllDisplayRegions()
        except Exception:
            pass
        ge = getattr(self._base, "graphicsEngine", None)
        if ge is not None:
            try:
                ge.removeWindow(buf)
            except Exception:
                pass

    def _restore_regions(self) -> None:
        if self._hud_dr is not None:
            try:
                self._hud_dr.setActive(True)
            except Exception:
                pass
        if self._orig_dr is not None and self._source_cam is not None:
            try:
                self._orig_dr.setCamera(self._source_cam)
                self._write_clears(self._orig_dr, self._orig_dr_clears)
            except Exception:
                pass

    def destroy(self) -> None:
        """Remove buffers, quad, shader e restaura a câmera original sem vazamentos."""
        self._active = False
        self._backend = "off"
        task_mgr = getattr(self._base, "taskMgr", None)
        if task_mgr is not None and self._sync_task is not None:
            try:
                task_mgr.remove(self._sync_task)
            except Exception:
                pass
            self._sync_task = None
        self._restore_regions()
        if self._quad is not None:
            try:
                self._quad.clearShader()
                self._quad.removeNode()
            except Exception:
                pass
        self._remove_buffer(self._buf)
        self._buf = None
        self._buf_dr = None
        self._hud_buf_dr = None
        self._hud_dr = None
        self._orig_dr = None
        self._source_cam = None
        self._scene_tex = None
        self._atlas_tex = None
        self._ramp_tex = None
        self._cpu_tex = None
        self._quad = None
        self._quad_cam = None
        self._base = None
