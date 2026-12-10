"""Cena 3D da arena DualNode (Agente 2).

Constrói o mundo estilo Tron de forma 100% procedural:
- Conversão oficial de grade para mundo (`grid_to_world` / `world_to_grid`)
- Chão escuro refletivo com grade neon alinhada às células, pulso e 8 flashes
- Placas luminosas nas células de largada (`common.game_logic.posicoes_iniciais`)
- Barreiras de luz translúcidas nas quatro bordas com trilhos e pilares
- Céu em gradiente, campo de estrelas, skyline wireframe e névoa atmosférica
- Pós-processamento de bloom em GLSL via `FilterManager` e fallback procedural
"""

from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass

from common.game_logic import posicoes_iniciais
from peer.gfx.palette import (
    BG_COLOR,
    CELL_SIZE,
    DIR_HEADING,
    FLOOR_COLOR,
    GRID_COLOR,
    QUALITY_LEVELS,
    WALL_COLOR,
    player_color,
)
from peer.gfx.state import FrameState

log = logging.getLogger("dualnode.gfx.scene")

WALL_HEIGHT = 1.2 * CELL_SIZE
MAX_FLASHES = 8
FLASH_DURATION = 0.40


@dataclass(frozen=True)
class _QualityConfig:
    """Parâmetros visuais de cada preset de qualidade da arena."""

    use_glsl: bool
    use_bloom: bool
    bloom_intensity: float
    bloom_threshold: float
    use_reflection: bool
    refl_size: int
    refl_strength: float
    use_fog: bool
    fog_density_factor: float
    star_count: int
    skyline_count: int


_QUALITY_PRESETS: dict[str, _QualityConfig] = {
    "low": _QualityConfig(
        use_glsl=False,
        use_bloom=False,
        bloom_intensity=0.0,
        bloom_threshold=0.8,
        use_reflection=False,
        refl_size=0,
        refl_strength=0.0,
        use_fog=False,
        fog_density_factor=0.0,
        star_count=90,
        skyline_count=24,
    ),
    "medium": _QualityConfig(
        use_glsl=True,
        use_bloom=True,
        bloom_intensity=0.72,
        bloom_threshold=0.56,
        use_reflection=False,
        refl_size=0,
        refl_strength=0.0,
        use_fog=True,
        fog_density_factor=0.85,
        star_count=180,
        skyline_count=44,
    ),
    "high": _QualityConfig(
        use_glsl=True,
        use_bloom=True,
        bloom_intensity=1.08,
        bloom_threshold=0.46,
        use_reflection=True,
        refl_size=512,
        refl_strength=0.58,
        use_fog=True,
        fog_density_factor=1.0,
        star_count=340,
        skyline_count=72,
    ),
}


def normalizar_qualidade(quality: str | None) -> str:
    """Valida e normaliza o preset de qualidade (`low`, `medium`, `high`)."""
    if quality is None:
        return "medium"
    norm = str(quality).strip().lower()
    if norm not in QUALITY_LEVELS:
        log.warning("Qualidade desconhecida '%s'; usando 'medium'", quality)
        return "medium"
    return norm


def grid_to_world(
    gx: float,
    gy: float,
    width: int,
    height: int,
    cell_size: float = CELL_SIZE,
) -> tuple[float, float]:
    """Converte coordenadas de grade (float) para o plano XY do Panda3D (Z para cima)."""
    if cell_size <= 0:
        raise ValueError("cell_size deve ser positivo")
    wx = (float(gx) - (float(width) - 1.0) / 2.0) * cell_size
    wy = ((float(height) - 1.0) / 2.0 - float(gy)) * cell_size
    return (wx, wy)


def world_to_grid(
    wx: float,
    wy: float,
    width: int,
    height: int,
    cell_size: float = CELL_SIZE,
) -> tuple[float, float]:
    """Converte coordenadas do plano XY do Panda3D de volta para grade (float)."""
    if cell_size <= 0:
        raise ValueError("cell_size deve ser positivo")
    gx = float(wx) / cell_size + (float(width) - 1.0) / 2.0
    gy = (float(height) - 1.0) / 2.0 - float(wy) / cell_size
    return (gx, gy)


# ---------------------------------------------------------------------------
# Shaders GLSL procedurais (compatíveis com GLSL 1.20 / OpenGL 2.1+)
# ---------------------------------------------------------------------------

_FLOOR_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
uniform mat4 u_refl_vp;
attribute vec4 p3d_Vertex;
varying vec2 v_world_xy;
varying vec4 v_refl_clip;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_world_xy = wp.xy;
    v_refl_clip = u_refl_vp * wp;
}
"""

_FLOOR_FRAG = """#version 120
uniform vec3 u_floor_color;
uniform vec3 u_grid_color;
uniform vec3 u_wall_color;
uniform vec3 u_bg_color;
uniform vec4 u_arena_dims;      // (half_w, half_h, width, height)
uniform float u_cell_size;
uniform float u_time;
uniform vec3 u_cam_pos;
uniform float u_has_refl;
uniform float u_refl_strength;
uniform sampler2D u_refl_tex;
uniform vec2 u_refl_scale;
uniform vec2 u_refl_texel;
uniform vec4 u_fog_params;      // (onset, opaque, enabled, 0.0)
uniform vec4 u_flash_pos[8];    // (wx, wy, age_norm, strength)
uniform vec4 u_flash_col[8];    // (r, g, b, active)

varying vec2 v_world_xy;
varying vec4 v_refl_clip;

void main() {
    vec2 half_wh = u_arena_dims.xy;
    vec2 cell_coord = (v_world_xy + half_wh) / u_cell_size;
    vec2 fw = max(fwidth(cell_coord), vec2(0.0005));

    // Grade fina por célula e subdivisão maior a cada 5 células
    vec2 f = abs(fract(cell_coord - 0.5) - 0.5);
    vec2 line_core_v = smoothstep(fw * 1.25 + vec2(0.014), vec2(0.0), f);
    vec2 line_halo_v = smoothstep(fw * 2.6 + vec2(0.080), vec2(0.0), f);
    float minor_core = max(line_core_v.x, line_core_v.y);
    float minor_halo = max(line_halo_v.x, line_halo_v.y);

    vec2 f5 = abs(fract(cell_coord * 0.2 - 0.5) - 0.5) * 5.0;
    vec2 maj_v = smoothstep(fw * 1.5 + vec2(0.026), vec2(0.0), f5);
    float major_line = max(maj_v.x, maj_v.y);

    // Leve vinheta e detalhe interno das placas do piso
    vec2 norm_pos = v_world_xy / max(half_wh, vec2(0.5));
    float vignette = 1.0 - 0.28 * dot(norm_pos, norm_pos) * 0.35;
    float cam_dist = length(vec3(v_world_xy - u_cam_pos.xy, u_cam_pos.z));
    float dist_fade = 1.0 / (1.0 + cam_dist * 0.010);

    // Pulso discreto irradiando do centro da arena
    float r_center = length(v_world_xy);
    float pulse = 0.88 + 0.14 * sin(u_time * 1.55 - r_center * 0.17);

    // Base escura polida + leve brilho na borda junto às paredes
    vec3 base_col = u_floor_color * (0.88 + 0.22 * vignette);
    vec2 edge_d = half_wh - abs(v_world_xy);
    float min_edge = min(edge_d.x, edge_d.y);
    float border_glow = exp(-max(min_edge, 0.0) * 2.5) * 0.55;
    base_col += u_wall_color * border_glow * 0.32;

    // Reflexão planar (preset high) com Fresnel
    if (u_has_refl > 0.5) {
        vec2 ndc = v_refl_clip.xy / max(0.0001, v_refl_clip.w);
        vec2 uv_norm = clamp(ndc * 0.5 + 0.5, 0.001, 0.999);
        vec2 ruv = uv_norm * u_refl_scale;
        vec2 max_uv = max(u_refl_scale - u_refl_texel * 0.5, vec2(0.001));
        vec2 off = u_refl_texel * 0.65;
        vec3 refl = texture2D(u_refl_tex, clamp(ruv, vec2(0.0), max_uv)).rgb * 0.48;
        refl += texture2D(u_refl_tex, clamp(ruv + vec2(off.x, 0.0), vec2(0.0), max_uv)).rgb * 0.13;
        refl += texture2D(u_refl_tex, clamp(ruv - vec2(off.x, 0.0), vec2(0.0), max_uv)).rgb * 0.13;
        refl += texture2D(u_refl_tex, clamp(ruv + vec2(0.0, off.y), vec2(0.0), max_uv)).rgb * 0.13;
        refl += texture2D(u_refl_tex, clamp(ruv - vec2(0.0, off.y), vec2(0.0), max_uv)).rgb * 0.13;

        vec3 view_dir = normalize(u_cam_pos - vec3(v_world_xy, 0.0));
        float fresnel = pow(1.0 - clamp(view_dir.z, 0.0, 1.0), 1.9);
        float refl_mix = mix(0.35, 1.0, fresnel) * u_refl_strength * (1.0 - 0.50 * minor_core);
        base_col = mix(base_col, max(base_col, refl), refl_mix);
    }

    // Pulsos de luz localizados (até 8 simultâneos, decaimento ~0,4 s)
    vec3 flash_floor = vec3(0.0);
    vec3 flash_grid = vec3(0.0);
    for (int i = 0; i < 8; i++) {
        if (u_flash_col[i].a > 0.5) {
            float age = clamp(u_flash_pos[i].z, 0.0, 1.0);
            float strength = u_flash_pos[i].w;
            float decay = (1.0 - age) * (1.0 - age) * strength;
            float d = length(v_world_xy - u_flash_pos[i].xy);
            float ring_r = 0.35 + age * 5.2;
            float sigma = 0.42 + age * 0.58;
            float ring = exp(-pow((d - ring_r) / sigma, 2.0));
            float core = exp(-d * 0.62) * (1.0 - age * 0.65);
            vec3 fcol = u_flash_col[i].rgb;
            flash_floor += fcol * (core * 0.52 + ring * 0.85) * decay;
            flash_grid += fcol * (ring * 1.65 + core * 1.15) * decay;
        }
    }

    vec3 grid_tint = u_grid_color * 2.35;
    vec3 major_tint = mix(u_grid_color * 2.8, u_wall_color * 1.45, 0.45);
    vec3 lines_col = grid_tint * (minor_core * 1.15 + minor_halo * 0.24)
                   + major_tint * (major_line * 0.68);
    lines_col *= dist_fade * pulse;
    lines_col += flash_grid * (minor_core * 1.2 + major_line * 0.55 + minor_halo * 0.28);

    vec3 color = base_col + flash_floor + lines_col;

    if (u_fog_params.z > 0.5) {
        float fog_f = clamp(
            (cam_dist - u_fog_params.x) / max(1.0, u_fog_params.y - u_fog_params.x),
            0.0,
            1.0
        );
        color = mix(color, u_bg_color, fog_f * 0.82);
    }

    gl_FragColor = vec4(color, 1.0);
}
"""

_OUTER_FLOOR_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
attribute vec4 p3d_Vertex;
varying vec2 v_world_xy;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_world_xy = wp.xy;
}
"""

_OUTER_FLOOR_FRAG = """#version 120
uniform vec3 u_bg_color;
uniform vec3 u_grid_color;
uniform vec4 u_arena_dims;      // (half_w, half_h, outer_r, cell_size)
uniform float u_time;

varying vec2 v_world_xy;

void main() {
    vec2 half_wh = u_arena_dims.xy;
    float outer_r = max(u_arena_dims.z, 10.0);
    float macro_step = max(u_arena_dims.w * 4.0, 2.0);

    vec2 grid_uv = v_world_xy / macro_step;
    vec2 fw = max(fwidth(grid_uv), vec2(0.001));
    vec2 f = abs(fract(grid_uv - 0.5) - 0.5);
    vec2 line_v = smoothstep(fw * 1.35 + vec2(0.014), vec2(0.0), f);
    float line = max(line_v.x, line_v.y);

    // Fade suave longe da arena para se perder na névoa/horizonte
    vec2 beyond = max(abs(v_world_xy) - half_wh, vec2(0.0));
    float d_arena = length(beyond);
    float radial = 1.0 - smoothstep(4.0, outer_r * 0.86, d_arena);
    float pulse = 0.85 + 0.15 * sin(u_time * 1.1 - d_arena * 0.08);

    vec3 col = mix(u_bg_color * 0.92, u_grid_color * 1.25, line * 0.45 * pulse);
    col = mix(u_bg_color, col, radial);
    gl_FragColor = vec4(col, 1.0);
}
"""

_WALL_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv;
varying vec3 v_world_pos;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = p3d_MultiTexCoord0;
    v_world_pos = wp.xyz;
}
"""

_WALL_FRAG = """#version 120
uniform vec3 u_wall_color;
uniform vec3 u_bg_color;
uniform float u_time;
uniform float u_wall_len;
uniform vec3 u_cam_pos;
uniform vec4 u_fog_params;

varying vec2 v_uv;
varying vec3 v_world_pos;

void main() {
    float u = v_uv.x;
    float v = clamp(v_uv.y, 0.0, 1.0);

    // Brilho forte nas arestas inferior, superior e extremidades laterais
    float bottom_edge = exp(-v * 14.0);
    float top_edge = exp(-(1.0 - v) * 18.0);
    float end_dist = min(u, 1.0 - u) * u_wall_len;
    float corner_glow = exp(-end_dist * 1.4) * 0.45;

    // Linhas horizontais animadas + nervuras verticais alinhadas às células
    float scan = pow(0.5 + 0.5 * sin((v * 8.0 - u_time * 0.85) * 6.2831853), 6.0);
    float sub_scan = pow(0.5 + 0.5 * sin(v * 20.0 * 3.1415926), 8.0) * 0.35;
    float rib_coord = u * u_wall_len * 0.5;
    float rib_f = abs(fract(rib_coord - 0.5) - 0.5);
    float rib = smoothstep(0.055, 0.0, rib_f) * 0.32;

    float energy = bottom_edge * 0.95 + top_edge * 1.15 + scan * 0.42 + sub_scan + rib + corner_glow;
    float body_alpha = 0.14 + clamp(energy * 0.58, 0.0, 0.78);

    vec3 col = mix(u_wall_color * 0.95, vec3(0.55, 0.92, 1.0), clamp(top_edge + bottom_edge * 0.65, 0.0, 0.85));
    col *= (0.75 + energy * 0.72);

    if (u_fog_params.z > 0.5) {
        float cam_dist = length(v_world_pos - u_cam_pos);
        float fog_f = clamp(
            (cam_dist - u_fog_params.x) / max(1.0, u_fog_params.y - u_fog_params.x),
            0.0,
            1.0
        );
        col = mix(col, u_bg_color, fog_f * 0.75);
        body_alpha *= (1.0 - fog_f * 0.5);
    }

    gl_FragColor = vec4(col, clamp(body_alpha, 0.08, 0.92));
}
"""

_BLOOM_VERT_SINGLE = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform vec2 u_uv_scale;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = p3d_MultiTexCoord0 * u_uv_scale;
}
"""

_BLOOM_EXTRACT_FRAG = """#version 120
uniform sampler2D u_src;
uniform float u_threshold;
varying vec2 v_uv;

void main() {
    vec3 c = clamp(texture2D(u_src, v_uv).rgb, 0.0, 1.0);
    float lum = max(max(c.r, c.g), c.b) * 0.65 + dot(c, vec3(0.2126, 0.7152, 0.0722)) * 0.35;
    float w = clamp((lum - u_threshold) / max(0.08, 1.0 - u_threshold), 0.0, 1.0);
    gl_FragColor = vec4(c * (w * w), 1.0);
}
"""

_BLOOM_BLUR_FRAG = """#version 120
uniform sampler2D u_src;
uniform vec2 u_step;
uniform vec2 u_uv_max;
varying vec2 v_uv;

void main() {
    vec3 s = texture2D(u_src, clamp(v_uv, vec2(0.0), u_uv_max)).rgb * 0.227027;
    s += texture2D(u_src, clamp(v_uv + u_step * 1.45, vec2(0.0), u_uv_max)).rgb * 0.316216;
    s += texture2D(u_src, clamp(v_uv - u_step * 1.45, vec2(0.0), u_uv_max)).rgb * 0.316216;
    s += texture2D(u_src, clamp(v_uv + u_step * 3.35, vec2(0.0), u_uv_max)).rgb * 0.070270;
    s += texture2D(u_src, clamp(v_uv - u_step * 3.35, vec2(0.0), u_uv_max)).rgb * 0.070270;
    gl_FragColor = vec4(s, 1.0);
}
"""

_BLOOM_COMBINE_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform vec2 u_uv_c;
uniform vec2 u_uv_b;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv_c;
varying vec2 v_uv_b;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv_c = p3d_MultiTexCoord0 * u_uv_c;
    v_uv_b = p3d_MultiTexCoord0 * u_uv_b;
}
"""

_BLOOM_COMBINE_FRAG = """#version 120
uniform sampler2D u_color;
uniform sampler2D u_bloom;
uniform float u_intensity;
varying vec2 v_uv_c;
varying vec2 v_uv_b;

void main() {
    vec3 c = clamp(texture2D(u_color, v_uv_c).rgb, 0.0, 1.0);
    vec3 b = clamp(texture2D(u_bloom, v_uv_b).rgb * u_intensity, 0.0, 1.0);
    vec3 outc = 1.0 - (1.0 - c) * (1.0 - b);
    gl_FragColor = vec4(outc, 1.0);
}
"""


# ---------------------------------------------------------------------------
# Pós-processamento de Bloom em GLSL (baseado em FilterManager)
# ---------------------------------------------------------------------------


class _GlslBloomPipeline:
    """Pipeline multi-passagem de bloom em GLSL usando `FilterManager`.

    Substitui o `CommonFilters.setBloom` (que depende de `Shader.SL_Cg` e falha
    em backends EGL/headless ou drivers modernos sem perfil Cg), expondo a
    mesma interface `.cleanup()` para limpeza determinística na cena.
    """

    def __init__(self, base, intensity: float, threshold: float) -> None:
        from direct.filter.FilterManager import FilterManager
        from panda3d.core import Shader, Texture

        self._base = base
        self._intensity = float(intensity)
        self._threshold = float(threshold)
        self._fm: FilterManager | None = None
        self._quads: list = []
        self._textures: dict[str, Texture] = {}
        self._active = False

        fm = FilterManager(base.win, base.cam)
        if not getattr(fm, "win", None) or not getattr(fm, "region", None):
            return

        tex_color = Texture("arena_bloom_color")
        tex_b0 = Texture("arena_bloom_extract")
        tex_b1 = Texture("arena_bloom_blurx")
        tex_b2 = Texture("arena_bloom_blury")
        for tex in (tex_color, tex_b0, tex_b1, tex_b2):
            tex.setWrapU(Texture.WM_clamp)
            tex.setWrapV(Texture.WM_clamp)
            tex.setMinfilter(Texture.FT_linear)
            tex.setMagfilter(Texture.FT_linear)

        final_quad = fm.renderSceneInto(colortex=tex_color)
        if final_quad is None:
            fm.ignoreAll()
            fm.cleanup()
            return

        q_extract = fm.renderQuadInto(name="arena-bloom-extract", colortex=tex_b0, div=2, align=4)
        q_blur_x = fm.renderQuadInto(name="arena-bloom-x", colortex=tex_b1, div=4, align=4)
        q_blur_y = fm.renderQuadInto(name="arena-bloom-y", colortex=tex_b2, div=4, align=4)
        if any(q is None for q in (q_extract, q_blur_x, q_blur_y)):
            fm.ignoreAll()
            fm.cleanup()
            return

        sh_ext = Shader.make(Shader.SL_GLSL, _BLOOM_VERT_SINGLE, _BLOOM_EXTRACT_FRAG)
        sh_blur = Shader.make(Shader.SL_GLSL, _BLOOM_VERT_SINGLE, _BLOOM_BLUR_FRAG)
        sh_fin = Shader.make(Shader.SL_GLSL, _BLOOM_COMBINE_VERT, _BLOOM_COMBINE_FRAG)
        if any(s is None for s in (sh_ext, sh_blur, sh_fin)):
            fm.ignoreAll()
            fm.cleanup()
            return

        q_extract.setShader(sh_ext)
        q_extract.setShaderInput("u_src", tex_color)
        q_extract.setShaderInput("u_threshold", self._threshold)

        q_blur_x.setShader(sh_blur)
        q_blur_x.setShaderInput("u_src", tex_b0)

        q_blur_y.setShader(sh_blur)
        q_blur_y.setShaderInput("u_src", tex_b1)

        final_quad.setShader(sh_fin)
        final_quad.setShaderInput("u_color", tex_color)
        final_quad.setShaderInput("u_bloom", tex_b2)
        final_quad.setShaderInput("u_intensity", self._intensity)

        self._fm = fm
        self._quads = [q_extract, q_blur_x, q_blur_y, final_quad]
        self._textures = {
            "color": tex_color,
            "b0": tex_b0,
            "b1": tex_b1,
            "b2": tex_b2,
        }
        self._active = True
        self.sync_uvs()

    @property
    def active(self) -> bool:
        return self._active

    def sync_uvs(self) -> None:
        """Atualiza escalas UV para compensar padding potência-de-2 dos buffers."""
        if not self._active:
            return
        q_ext, q_bx, q_by, q_fin = self._quads
        tc = self._textures["color"]
        tb0 = self._textures["b0"]
        tb1 = self._textures["b1"]
        tb2 = self._textures["b2"]

        sc = tc.getTexScale()
        s0 = tb0.getTexScale()
        s1 = tb1.getTexScale()
        s2 = tb2.getTexScale()

        w0, h0 = max(1, tb0.getXSize()), max(1, tb0.getYSize())
        w1, h1 = max(1, tb1.getXSize()), max(1, tb1.getYSize())

        q_ext.setShaderInput("u_uv_scale", sc)
        q_bx.setShaderInput("u_uv_scale", s0)
        q_bx.setShaderInput("u_step", (1.0 / w0, 0.0))
        q_bx.setShaderInput("u_uv_max", (max(0.0, s0[0] - 0.5 / w0), max(0.0, s0[1] - 0.5 / h0)))

        q_by.setShaderInput("u_uv_scale", s1)
        q_by.setShaderInput("u_step", (0.0, 1.0 / h1))
        q_by.setShaderInput("u_uv_max", (max(0.0, s1[0] - 0.5 / w1), max(0.0, s1[1] - 0.5 / h1)))

        q_fin.setShaderInput("u_uv_c", sc)
        q_fin.setShaderInput("u_uv_b", s2)

    def cleanup(self) -> None:
        """Remove buffers, eventos e restaura a câmera principal da janela."""
        self._active = False
        if self._fm is not None:
            try:
                self._fm.ignoreAll()
            except Exception:
                pass
            try:
                self._fm.cleanup()
            except Exception:
                log.exception("Erro ao limpar FilterManager do bloom")
            self._fm = None
        for q in self._quads:
            try:
                q.removeNode()
            except Exception:
                pass
        self._quads.clear()
        self._textures.clear()


# ---------------------------------------------------------------------------
# Helpers de geometria e texturas procedurais
# ---------------------------------------------------------------------------


def _criar_quad_xy(nome: str, min_x: float, max_x: float, min_y: float, max_y: float, z: float = 0.0):
    """Cria uma malha plana no plano XY em altura `z` com UV [0..1] e normal +Z."""
    from panda3d.core import (
        Geom,
        GeomNode,
        GeomTriangles,
        GeomVertexData,
        GeomVertexFormat,
        GeomVertexWriter,
        NodePath,
    )

    vdata = GeomVertexData(nome, GeomVertexFormat.getV3n3t2(), Geom.UHStatic)
    vdata.setNumRows(4)
    vw = GeomVertexWriter(vdata, "vertex")
    nw = GeomVertexWriter(vdata, "normal")
    tw = GeomVertexWriter(vdata, "texcoord")

    coords = [
        (min_x, min_y, 0.0, 0.0),
        (max_x, min_y, 1.0, 0.0),
        (max_x, max_y, 1.0, 1.0),
        (min_x, max_y, 0.0, 1.0),
    ]
    for vx, vy, u, v in coords:
        vw.addData3(vx, vy, z)
        nw.addData3(0.0, 0.0, 1.0)
        tw.addData2(u, v)

    tris = GeomTriangles(Geom.UHStatic)
    tris.addVertices(0, 1, 2)
    tris.addVertices(0, 2, 3)

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    gnode = GeomNode(nome)
    gnode.addGeom(geom)
    return NodePath(gnode)


def _criar_textura_grade_procedural(size: int = 128):
    """Gera textura tileable de célula com grade neon para o modo fallback/`low`."""
    from panda3d.core import PNMImage, Texture

    img = PNMImage(size, size, 4)
    fr, fg, fb = FLOOR_COLOR
    gr, gg, gb = (c * 2.1 for c in GRID_COLOR)
    wr, wg, wb = WALL_COLOR

    for y in range(size):
        dy = min(y, size - 1 - y)
        for x in range(size):
            dx = min(x, size - 1 - x)
            d = min(dx, dy)
            if d <= 1:
                t = 1.0 if d == 0 else 0.72
                img.setXelA(x, y, min(1.0, gr * t + wr * 0.15), min(1.0, gg * t + wg * 0.15), min(1.0, gb * t + wb * 0.15), 1.0)
            elif d <= 4:
                halo = (5 - d) / 4.0 * 0.25
                img.setXelA(
                    x,
                    y,
                    min(1.0, fr + gr * halo),
                    min(1.0, fg + gg * halo),
                    min(1.0, fb + gb * halo),
                    1.0,
                )
            else:
                # Leve ponto central discreto em cruz
                cx = abs(x - size // 2)
                cy = abs(y - size // 2)
                if (cx <= 1 and cy <= 4) or (cy <= 1 and cx <= 4):
                    img.setXelA(x, y, fr + gr * 0.15, fg + gg * 0.15, fb + gb * 0.15, 1.0)
                else:
                    img.setXelA(x, y, fr, fg, fb, 1.0)

    tex = Texture("arena_grid_proc")
    tex.load(img)
    tex.setWrapU(Texture.WM_repeat)
    tex.setWrapV(Texture.WM_repeat)
    tex.setMinfilter(Texture.FT_linear_mipmap_linear)
    tex.setMagfilter(Texture.FT_linear)
    return tex


def _criar_textura_parede_procedural(w: int = 64, h: int = 128):
    """Gera textura RGBA translúcida com linhas horizontais para barreiras fallback."""
    from panda3d.core import PNMImage, Texture

    img = PNMImage(w, h, 4)
    wr, wg, wb = WALL_COLOR
    for y in range(h):
        v = 1.0 - (y / float(max(1, h - 1)))
        bottom = math.exp(-v * 12.0)
        top = math.exp(-(1.0 - v) * 16.0)
        scan = pow(0.5 + 0.5 * math.sin(v * 14.0 * math.pi), 6.0) * 0.45
        energy = bottom * 0.9 + top * 1.1 + scan
        alpha = min(0.92, 0.14 + energy * 0.58)
        r = min(1.0, wr * (0.75 + energy * 0.7))
        g = min(1.0, wg * (0.75 + energy * 0.7) + top * 0.25)
        b = min(1.0, wb * (0.75 + energy * 0.7) + top * 0.2)
        for x in range(w):
            img.setXelA(x, y, r, g, b, alpha)

    tex = Texture("arena_wall_proc")
    tex.load(img)
    tex.setWrapU(Texture.WM_repeat)
    tex.setWrapV(Texture.WM_clamp)
    tex.setMinfilter(Texture.FT_linear)
    tex.setMagfilter(Texture.FT_linear)
    return tex


def _criar_textura_flash_procedural(size: int = 96):
    """Gera anel luminoso radial branco para pulsos de `flash()` no modo fallback/`low`."""
    from panda3d.core import PNMImage, Texture

    img = PNMImage(size, size, 4)
    half = (size - 1) * 0.5
    for y in range(size):
        ny = (y - half) / half
        for x in range(size):
            nx = (x - half) / half
            r = math.hypot(nx, ny)
            if r >= 1.0:
                img.setXelA(x, y, 0.0, 0.0, 0.0, 0.0)
            else:
                ring = math.exp(-((r - 0.74) / 0.16) ** 2)
                core = math.exp(-(r * 2.2) ** 2) * 0.45
                val = min(1.0, ring + core)
                img.setXelA(x, y, 1.0, 1.0, 1.0, val)

    tex = Texture("arena_flash_ring")
    tex.load(img)
    tex.setWrapU(Texture.WM_clamp)
    tex.setWrapV(Texture.WM_clamp)
    return tex


def _spawns_seguros(width: int, height: int) -> dict[int, tuple[int, int, str]]:
    """Lê `posicoes_iniciais(width, height)` garantindo segurança em tamanhos extremos."""
    if width >= 5 and height >= 5:
        return posicoes_iniciais(width, height)
    return {
        0: (0, 0, "R"),
        1: (max(0, width - 1), max(0, height - 1), "L"),
    }


# ---------------------------------------------------------------------------
# Classe principal ArenaScene
# ---------------------------------------------------------------------------


class ArenaScene:
    """Cenário 3D completo da arena DualNode."""

    def __init__(self, base, width: int, height: int, quality: str = "medium") -> None:
        from panda3d.core import BitMask32, Mat4

        self.base = base
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.quality = normalizar_qualidade(quality)
        self._cfg = _QUALITY_PRESETS[self.quality]
        self._wall_height = WALL_HEIGHT
        self._destroyed = False
        self._elapsed = 0.0

        # Recursos gerenciados para destruição limpa sem vazamentos
        self.root = base.render.attachNewNode(f"arena_scene_{id(self)}")
        self._lights: list = []
        self._has_fog = False
        self._filters: _GlslBloomPipeline | None = None
        self._refl_buf = None
        self._refl_cam = None
        self._refl_tex = None
        self._refl_clip_np = None
        self._refl_mask = BitMask32.bit(1)
        self._sync_task_name = f"arena_scene_sync_{id(self)}"
        self._sync_task = None

        self._floor_np = None
        self._outer_floor_np = None
        self._wall_nodes: list = []
        self._spawn_pads_np = None
        self._stars_np = None
        self._skyline_np = None
        self._flash_slots: list[dict | None] = [None] * MAX_FLASHES
        self._fallback_flash_nodes: list = []

        self._glsl_ok = self._detectar_glsl()
        self._use_glsl = bool(self._cfg.use_glsl and self._glsl_ok)

        self._setup_background_and_fog()
        self._setup_lights()
        self._setup_reflection()
        self._build_backdrop()
        self._build_floor()
        self._build_spawn_pads()
        self._build_walls()
        self._setup_bloom()
        self._setup_fallback_flashes()
        self._register_sync_task()

        # Inicializa uniforms no frame 0 mesmo sem chamada prévia a update()
        self._identity_mat4 = Mat4.identMat()
        self._sync_frame_state(dt=0.0, frame=None)

    def _detectar_glsl(self) -> bool:
        """Verifica se o GSG da janela suporta shaders GLSL."""
        win = getattr(self.base, "win", None)
        if win is None or not hasattr(win, "getGsg"):
            return False
        gsg = win.getGsg()
        if gsg is None:
            return False
        try:
            return bool(gsg.getSupportsGlsl())
        except Exception:
            return False

    def _arena_span(self) -> float:
        return max(self.width, self.height) * CELL_SIZE

    def _fog_bounds(self) -> tuple[float, float]:
        span = self._arena_span()
        if self.quality == "high":
            onset = max(48.0, span * 1.20)
            opaque = max(165.0, span * 4.10)
        else:
            onset = max(58.0, span * 1.45)
            opaque = max(195.0, span * 4.80)
        return (onset, opaque)

    def _setup_background_and_fog(self) -> None:
        from panda3d.core import Fog

        if hasattr(self.base, "setBackgroundColor"):
            self.base.setBackgroundColor(*BG_COLOR, 1.0)

        if self._cfg.use_fog:
            onset, opaque = self._fog_bounds()
            fog = Fog("arena_horizon_fog")
            fog.setColor(*BG_COLOR)
            fog.setLinearRange(onset, opaque)
            self.base.render.setFog(fog)
            self._has_fog = True

    def _setup_lights(self) -> None:
        from panda3d.core import AmbientLight, DirectionalLight

        amb = AmbientLight("arena_ambient")
        amb.setColor((0.18, 0.25, 0.38, 1.0))
        amb_np = self.root.attachNewNode(amb)
        self.base.render.setLight(amb_np)
        self._lights.append(amb_np)

        d_main = DirectionalLight("arena_key_light")
        d_main.setColor((0.44, 0.68, 0.96, 1.0))
        d_main_np = self.root.attachNewNode(d_main)
        d_main_np.setHpr(34.0, -52.0, 0.0)
        self.base.render.setLight(d_main_np)
        self._lights.append(d_main_np)

        d_rim = DirectionalLight("arena_rim_light")
        d_rim.setColor((0.14, 0.22, 0.42, 1.0))
        d_rim_np = self.root.attachNewNode(d_rim)
        d_rim_np.setHpr(-145.0, -34.0, 0.0)
        self.base.render.setLight(d_rim_np)
        self._lights.append(d_rim_np)

    def _setup_reflection(self) -> None:
        if not (self._use_glsl and self._cfg.use_reflection):
            return
        win = getattr(self.base, "win", None)
        if win is None or not hasattr(win, "makeTextureBuffer"):
            return

        from panda3d.core import (
            CullFaceAttrib,
            Plane,
            PlaneNode,
            Point3,
            RenderState,
            Texture,
            Vec3,
        )

        size = self._cfg.refl_size
        buf = win.makeTextureBuffer("arena_floor_refl", size, size)
        if buf is None:
            log.warning("Nao foi possivel criar buffer de reflexao planar")
            return

        buf.setSort(-2000)
        buf.setClearColor((*BG_COLOR, 1.0))
        buf.setClearColorActive(True)
        buf.setClearDepthActive(True)

        refl_tex = buf.getTexture()
        refl_tex.setWrapU(Texture.WM_clamp)
        refl_tex.setWrapV(Texture.WM_clamp)
        refl_tex.setMinfilter(Texture.FT_linear)
        refl_tex.setMagfilter(Texture.FT_linear)

        refl_cam = self.base.makeCamera(buf)
        refl_cam.node().setCameraMask(self._refl_mask)
        refl_cam.reparentTo(self.root)

        clip_plane = Plane(Vec3(0.0, 0.0, 1.0), Point3(0.0, 0.0, 0.001))
        clip_node = PlaneNode("arena_refl_clip", clip_plane)
        clip_np = self.root.attachNewNode(clip_node)

        refl_state = RenderState.make(CullFaceAttrib.makeReverse())
        refl_cam.node().setInitialState(refl_state)
        refl_cam.setClipPlane(clip_np)

        self._refl_buf = buf
        self._refl_cam = refl_cam
        self._refl_tex = refl_tex
        self._refl_clip_np = clip_np

    def _setup_bloom(self) -> None:
        if not (self._use_glsl and self._cfg.use_bloom):
            return
        win = getattr(self.base, "win", None)
        cam = getattr(self.base, "cam", None)
        if win is None or cam is None:
            return
        try:
            bloom = _GlslBloomPipeline(
                self.base,
                intensity=self._cfg.bloom_intensity,
                threshold=self._cfg.bloom_threshold,
            )
            if bloom.active:
                self._filters = bloom
            else:
                bloom.cleanup()
        except Exception:
            log.exception("Falha ao inicializar bloom GLSL; seguindo sem bloom")
            self._filters = None

    def _build_backdrop(self) -> None:
        self._build_sky_dome()
        self._build_stars()
        self._build_skyline()

    def _build_sky_dome(self) -> None:
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        radius = max(360.0, self._arena_span() * 5.2)
        rings = 14
        segs = 28

        vdata = GeomVertexData("arena_sky", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vdata.setNumRows((rings + 1) * (segs + 1))
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")

        def _sky_color(nz: float) -> tuple[float, float, float, float]:
            if nz >= 0.0:
                # Horizonte (brilho ciano-índigo sutil) -> Zênite (vazio profundo)
                t = math.pow(min(1.0, nz), 0.48)
                r = 0.052 * (1.0 - t) + 0.008 * t
                g = 0.150 * (1.0 - t) + 0.014 * t
                b = 0.305 * (1.0 - t) + 0.036 * t
                return (r, g, b, 1.0)
            t = min(1.0, -nz * 2.2)
            r = 0.052 * (1.0 - t) + 0.012 * t
            g = 0.150 * (1.0 - t) + 0.020 * t
            b = 0.305 * (1.0 - t) + 0.048 * t
            return (r, g, b, 1.0)

        for ir in range(rings + 1):
            phi = -0.35 * math.pi + (0.85 * math.pi) * (ir / float(rings))
            z = math.sin(phi) * radius
            cp = math.cos(phi)
            col = _sky_color(math.sin(phi))
            for iseg in range(segs + 1):
                theta = 2.0 * math.pi * (iseg / float(segs))
                x = math.cos(theta) * cp * radius
                y = math.sin(theta) * cp * radius
                vw.addData3(x, y, z)
                cw.addData4(*col)

        tris = GeomTriangles(Geom.UHStatic)
        stride = segs + 1
        for ir in range(rings):
            for iseg in range(segs):
                a = ir * stride + iseg
                b = a + 1
                c = (ir + 1) * stride + iseg
                d = c + 1
                # Normais apontam para dentro do domo
                tris.addVertices(a, c, b)
                tris.addVertices(b, c, d)

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        node = GeomNode("arena_sky_dome")
        node.addGeom(geom)
        sky_np = self.root.attachNewNode(node)
        sky_np.setBin("background", 0)
        sky_np.setDepthWrite(False)
        sky_np.setDepthTest(False)
        sky_np.setLightOff()
        sky_np.setFogOff()
        sky_np.setTwoSided(True)

    def _build_stars(self) -> None:
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomPoints,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            RenderModeAttrib,
        )

        count = self._cfg.star_count
        if count <= 0:
            return
        rng = random.Random(2026)
        radius = max(310.0, self._arena_span() * 4.4)

        vdata = GeomVertexData("arena_stars", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vdata.setNumRows(count)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")

        pts = GeomPoints(Geom.UHStatic)
        for i in range(count):
            theta = rng.uniform(0.0, 2.0 * math.pi)
            # Distribuição concentrada do horizonte até o meio do céu para visibilidade em baixa elevação
            nz = 0.02 + (rng.random() ** 1.45) * 0.90
            xy_r = math.sqrt(max(0.0, 1.0 - nz * nz))
            vw.addData3(
                math.cos(theta) * xy_r * radius,
                math.sin(theta) * xy_r * radius,
                nz * radius,
            )
            br = rng.uniform(0.65, 1.0)
            tint = rng.random()
            if tint < 0.60:
                cw.addData4(0.75 * br, 0.92 * br, 1.0 * br, 1.0)
            elif tint < 0.86:
                cw.addData4(0.35 * br, 0.95 * br, 1.0 * br, 1.0)
            else:
                cw.addData4(0.95 * br, 0.60 * br, 1.0 * br, 1.0)
            pts.addVertex(i)

        geom = Geom(vdata)
        geom.addPrimitive(pts)
        gnode = GeomNode("arena_stars")
        gnode.addGeom(geom)
        stars_np = self.root.attachNewNode(gnode)
        stars_np.setBin("background", 5)
        stars_np.setDepthWrite(False)
        stars_np.setDepthTest(False)
        stars_np.setLightOff()
        stars_np.setFogOff()
        stars_np.hide(self._refl_mask)
        stars_np.setAttrib(RenderModeAttrib.make(RenderModeAttrib.M_point, 2.5))
        self._stars_np = stars_np

    def _build_skyline(self) -> None:
        from panda3d.core import (
            DepthOffsetAttrib,
            Geom,
            GeomLines,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            RenderModeAttrib,
        )

        count = self._cfg.skyline_count
        if count <= 0:
            return
        rng = random.Random(1337)
        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        base_r = max(half_w, half_h) * 1.85 + 26.0
        span_r = max(36.0, self._arena_span() * 1.25)
        fog_onset, fog_opaque = self._fog_bounds()

        v_solid = GeomVertexData("skyline_solid", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vw_s = GeomVertexWriter(v_solid, "vertex")
        cw_s = GeomVertexWriter(v_solid, "color")
        tris = GeomTriangles(Geom.UHStatic)

        v_wire = GeomVertexData("skyline_wire", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vw_w = GeomVertexWriter(v_wire, "vertex")
        cw_w = GeomVertexWriter(v_wire, "color")
        lines = GeomLines(Geom.UHStatic)

        s_idx = 0
        w_idx = 0

        for i in range(count):
            ang = (2.0 * math.pi * i) / float(count) + rng.uniform(-0.04, 0.04)
            dist = base_r + rng.uniform(0.0, span_r)
            cx = math.cos(ang) * dist * (1.12 if abs(math.cos(ang)) > 0.5 else 1.0)
            cy = math.sin(ang) * dist
            bw = rng.uniform(2.8, 7.6)
            bd = rng.uniform(2.8, 7.6)
            bh = rng.uniform(4.5, 21.0) * (1.0 + 0.25 * (dist / max(base_r, 1.0)))
            z0 = -2.0
            z1 = bh

            # Atenuação de horizonte para integrar suavemente mesmo sem fog no modo low
            if self._cfg.use_fog:
                fade = max(0.45, 1.0 - max(0.0, dist - fog_onset * 0.85) / max(30.0, fog_opaque * 1.2))
            else:
                fade = max(0.28, 1.0 - (dist - base_r) / (span_r * 1.35))

            solid_col = (0.014 * fade, 0.026 * fade, 0.062 * fade, 1.0)
            if i % 6 == 0:
                wire_col = (0.95 * fade, 0.28 * fade, 0.92 * fade, 1.0)
            elif i % 3 == 0:
                wire_col = (0.20 * fade, 0.90 * fade, 1.00 * fade, 1.0)
            else:
                wire_col = (0.16 * fade, 0.68 * fade, 0.98 * fade, 1.0)

            hx, hy = bw * 0.5, bd * 0.5
            ca, sa = math.cos(ang), math.sin(ang)

            def _rot(lx: float, ly: float, lz: float) -> tuple[float, float, float]:
                return (cx + lx * ca - ly * sa, cy + lx * sa + ly * ca, lz)

            bot = [_rot(-hx, -hy, z0), _rot(hx, -hy, z0), _rot(hx, hy, z0), _rot(-hx, hy, z0)]
            top = [_rot(-hx, -hy, z1), _rot(hx, -hy, z1), _rot(hx, hy, z1), _rot(-hx, hy, z1)]

            # 4 faces laterais + tampo superior do monólito
            quads = [
                (bot[0], bot[1], top[1], top[0]),
                (bot[1], bot[2], top[2], top[1]),
                (bot[2], bot[3], top[3], top[2]),
                (bot[3], bot[0], top[0], top[3]),
                (top[0], top[1], top[2], top[3]),
            ]
            for q in quads:
                for pt in q:
                    vw_s.addData3(*pt)
                    cw_s.addData4(*solid_col)
                tris.addVertices(s_idx, s_idx + 1, s_idx + 2)
                tris.addVertices(s_idx, s_idx + 2, s_idx + 3)
                s_idx += 4

            # Arestas verticais + aro superior + faixa luminosa intermediária em wireframe
            edges = [
                (bot[0], top[0]),
                (bot[1], top[1]),
                (bot[2], top[2]),
                (bot[3], top[3]),
                (top[0], top[1]),
                (top[1], top[2]),
                (top[2], top[3]),
                (top[3], top[0]),
            ]
            if bh > 12.0:
                zm = z1 * 0.62
                mid = [_rot(-hx, -hy, zm), _rot(hx, -hy, zm), _rot(hx, hy, zm), _rot(-hx, hy, zm)]
                edges.extend([(mid[0], mid[1]), (mid[1], mid[2]), (mid[2], mid[3]), (mid[3], mid[0])])

            for p0, p1 in edges:
                vw_w.addData3(*p0)
                cw_w.addData4(*wire_col)
                vw_w.addData3(*p1)
                cw_w.addData4(*wire_col)
                lines.addVertices(w_idx, w_idx + 1)
                w_idx += 2

        g_solid = Geom(v_solid)
        g_solid.addPrimitive(tris)
        n_solid = GeomNode("arena_skyline_solid")
        n_solid.addGeom(g_solid)

        g_wire = Geom(v_wire)
        g_wire.addPrimitive(lines)
        n_wire = GeomNode("arena_skyline_wire")
        n_wire.addGeom(g_wire)

        skyline_root = self.root.attachNewNode("arena_skyline")
        np_solid = skyline_root.attachNewNode(n_solid)
        np_solid.setLightOff()
        np_wire = skyline_root.attachNewNode(n_wire)
        np_wire.setLightOff()
        np_wire.setAttrib(DepthOffsetAttrib.make(1))
        np_wire.setAttrib(RenderModeAttrib.make(RenderModeAttrib.M_unchanged, 1.5))
        self._skyline_np = skyline_root

    def _build_floor(self) -> None:
        from panda3d.core import LVecBase4f, Mat4, PTA_LVecBase4f, Shader

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        outer_r = max(140.0, self._arena_span() * 3.1)

        # Piso externo (horizonte) e saia do tablado abaixo da arena
        outer_np = _criar_quad_xy("arena_outer_floor", -outer_r, outer_r, -outer_r, outer_r, z=-0.06)
        outer_np.reparentTo(self.root)
        outer_np.setLightOff()
        outer_np.hide(self._refl_mask)

        floor_np = _criar_quad_xy("arena_floor", -half_w, half_w, -half_h, half_h, z=0.0)
        floor_np.reparentTo(self.root)
        floor_np.setLightOff()
        floor_np.hide(self._refl_mask)

        # Base sólida escura imediatamente sob o piso para dar espessura à plataforma
        plinth = _criar_quad_xy("arena_plinth_lip", -half_w - 0.35, half_w + 0.35, -half_h - 0.35, half_h + 0.35, z=-0.03)
        plinth.reparentTo(self.root)
        plinth.setLightOff()
        plinth.setColor(0.015, 0.025, 0.055, 1.0)
        plinth.hide(self._refl_mask)

        floor_shader_ok = False
        if self._use_glsl:
            sh_floor = Shader.make(Shader.SL_GLSL, _FLOOR_VERT, _FLOOR_FRAG)
            sh_outer = Shader.make(Shader.SL_GLSL, _OUTER_FLOOR_VERT, _OUTER_FLOOR_FRAG)
            if sh_floor is not None and sh_outer is not None:
                floor_np.setShader(sh_floor)
                floor_np.setShaderInput("u_floor_color", FLOOR_COLOR)
                floor_np.setShaderInput("u_grid_color", GRID_COLOR)
                floor_np.setShaderInput("u_wall_color", WALL_COLOR)
                floor_np.setShaderInput("u_bg_color", BG_COLOR)
                floor_np.setShaderInput(
                    "u_arena_dims",
                    (half_w, half_h, float(self.width), float(self.height)),
                )
                floor_np.setShaderInput("u_cell_size", float(CELL_SIZE))
                floor_np.setShaderInput("u_time", 0.0)
                floor_np.setShaderInput("u_cam_pos", (0.0, -20.0, 20.0))
                floor_np.setShaderInput("u_refl_vp", Mat4.identMat())
                floor_np.setShaderInput("u_has_refl", 1.0 if self._refl_tex is not None else 0.0)
                floor_np.setShaderInput("u_refl_strength", self._cfg.refl_strength)
                if self._refl_tex is not None:
                    floor_np.setShaderInput("u_refl_tex", self._refl_tex)
                    floor_np.setShaderInput("u_refl_scale", self._refl_tex.getTexScale())
                    floor_np.setShaderInput("u_refl_texel", (1.0 / max(1, self._cfg.refl_size), 1.0 / max(1, self._cfg.refl_size)))
                else:
                    # Cria textura 1x1 dummy segura quando reflexão está desligada
                    from panda3d.core import PNMImage, Texture

                    dummy_img = PNMImage(1, 1, 4)
                    dummy_img.setXelA(0, 0, 0.0, 0.0, 0.0, 1.0)
                    dummy_tex = Texture("arena_no_refl")
                    dummy_tex.load(dummy_img)
                    floor_np.setShaderInput("u_refl_tex", dummy_tex)
                    floor_np.setShaderInput("u_refl_scale", (1.0, 1.0))
                    floor_np.setShaderInput("u_refl_texel", (1.0, 1.0))

                onset, opaque = self._fog_bounds()
                floor_np.setShaderInput(
                    "u_fog_params",
                    (onset, opaque, 1.0 if self._cfg.use_fog else 0.0, 0.0),
                )
                self._flash_pos_arr = PTA_LVecBase4f.emptyArray(MAX_FLASHES)
                self._flash_col_arr = PTA_LVecBase4f.emptyArray(MAX_FLASHES)
                for i in range(MAX_FLASHES):
                    self._flash_pos_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                    self._flash_col_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                floor_np.setShaderInput("u_flash_pos", self._flash_pos_arr)
                floor_np.setShaderInput("u_flash_col", self._flash_col_arr)

                outer_np.setShader(sh_outer)
                outer_np.setShaderInput("u_bg_color", BG_COLOR)
                outer_np.setShaderInput("u_grid_color", GRID_COLOR)
                outer_np.setShaderInput("u_arena_dims", (half_w, half_h, outer_r, float(CELL_SIZE)))
                outer_np.setShaderInput("u_time", 0.0)
                floor_shader_ok = True
            else:
                log.warning("Shader GLSL do chão falhou ao compilar; usando textura procedural")

        if not floor_shader_ok:
            from panda3d.core import TextureStage

            self._use_glsl = False
            tex_grid = _criar_textura_grade_procedural(128)
            ts = TextureStage.getDefault()
            floor_np.setTexture(ts, tex_grid)
            floor_np.setTexScale(ts, float(self.width), float(self.height))
            outer_np.setColor(BG_COLOR[0] * 0.9, BG_COLOR[1] * 0.95, BG_COLOR[2] * 1.1, 1.0)

        self._floor_np = floor_np
        self._outer_floor_np = outer_np

    def _build_spawn_pads(self) -> None:
        """Marca as células de largada com placas luminosas na cor de cada jogador."""
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            TransparencyAttrib,
        )

        spawns = _spawns_seguros(self.width, self.height)
        vdata = GeomVertexData("arena_spawn_pads", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")
        tris = GeomTriangles(Geom.UHStatic)
        idx = 0

        def _add_quad(pts, col):
            nonlocal idx
            for px, py, pz in pts:
                vw.addData3(px, py, pz)
                cw.addData4(*col)
            tris.addVertices(idx, idx + 1, idx + 2)
            tris.addVertices(idx, idx + 2, idx + 3)
            idx += 4

        def _add_tri(p0, p1, p2, col):
            nonlocal idx
            for px, py, pz in (p0, p1, p2):
                vw.addData3(px, py, pz)
                cw.addData4(*col)
            tris.addVertices(idx, idx + 1, idx + 2)
            idx += 3

        for pid, (gx, gy, direcao) in sorted(spawns.items()):
            wx, wy = self.grid_to_world(gx, gy)
            r, g, b = player_color(pid)
            outer_h = 0.43 * CELL_SIZE
            inner_h = 0.35 * CELL_SIZE
            z_base = 0.008
            z_top = 0.012

            # Placa translúcida central na cor do jogador
            _add_quad(
                [
                    (wx - inner_h, wy - inner_h, z_base),
                    (wx + inner_h, wy - inner_h, z_base),
                    (wx + inner_h, wy + inner_h, z_base),
                    (wx - inner_h, wy + inner_h, z_base),
                ],
                (r * 0.7, g * 0.7, b * 0.7, 0.28),
            )

            # Moldura luminosa em volta da célula de largada (4 barras)
            edge_col = (min(1.0, r * 1.1), min(1.0, g * 1.1), min(1.0, b * 1.1), 0.88)
            bars = [
                (-outer_h, -outer_h, outer_h, -inner_h),
                (-outer_h, inner_h, outer_h, outer_h),
                (-outer_h, -inner_h, -inner_h, inner_h),
                (inner_h, -inner_h, outer_h, inner_h),
            ]
            for x0, y0, x1, y1 in bars:
                _add_quad(
                    [(wx + x0, wy + y0, z_top), (wx + x1, wy + y0, z_top), (wx + x1, wy + y1, z_top), (wx + x0, wy + y1, z_top)],
                    edge_col,
                )

            # Seta direcional indicando para onde a moto parte
            ang_deg = DIR_HEADING.get(direcao, 0.0)
            rad = math.radians(ang_deg)
            ca, sa = math.cos(rad), math.sin(rad)

            def _rot(lx: float, ly: float) -> tuple[float, float, float]:
                # Heading 0 aponta para +Y (U), 90 -> -X (L), 180 -> -Y (D), 270 -> +X (R)
                rx = lx * ca - ly * sa
                ry = lx * sa + ly * ca
                return (wx + rx, wy + ry, z_top + 0.002)

            _add_tri(
                _rot(0.0, 0.24 * CELL_SIZE),
                _rot(-0.18 * CELL_SIZE, -0.14 * CELL_SIZE),
                _rot(0.18 * CELL_SIZE, -0.14 * CELL_SIZE),
                (min(1.0, r * 1.2), min(1.0, g * 1.2), min(1.0, b * 1.2), 0.92),
            )

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("arena_spawn_pads")
        gnode.addGeom(geom)
        pads_np = self.root.attachNewNode(gnode)
        pads_np.setTransparency(TransparencyAttrib.M_alpha)
        pads_np.setDepthWrite(False)
        pads_np.setLightOff()
        pads_np.hide(self._refl_mask)
        self._spawn_pads_np = pads_np

    def _build_walls(self) -> None:
        """Cria as 4 barreiras translúcidas, trilhos horizontais e pilares de canto."""
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            LineSegs,
            Shader,
            TextureStage,
            TransparencyAttrib,
        )

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        wh = self._wall_height

        # 4 paredes: (nome, p0, p1, comprimento)
        wall_defs = [
            ("wall_north", (-half_w, half_h), (half_w, half_h), self.width * CELL_SIZE),
            ("wall_south", (half_w, -half_h), (-half_w, -half_h), self.width * CELL_SIZE),
            ("wall_east", (half_w, half_h), (half_w, -half_h), self.height * CELL_SIZE),
            ("wall_west", (-half_w, -half_h), (-half_w, half_h), self.height * CELL_SIZE),
        ]

        sh_wall = None
        proc_wall_tex = None
        if self._use_glsl:
            sh_wall = Shader.make(Shader.SL_GLSL, _WALL_VERT, _WALL_FRAG)
        if sh_wall is None:
            proc_wall_tex = _criar_textura_parede_procedural()

        onset, opaque = self._fog_bounds()
        for nome, (x0, y0), (x1, y1), length in wall_defs:
            vdata = GeomVertexData(nome, GeomVertexFormat.getV3t2(), Geom.UHStatic)
            vdata.setNumRows(4)
            vw = GeomVertexWriter(vdata, "vertex")
            tw = GeomVertexWriter(vdata, "texcoord")
            vw.addData3(x0, y0, 0.0)
            tw.addData2(0.0, 0.0)
            vw.addData3(x1, y1, 0.0)
            tw.addData2(1.0, 0.0)
            vw.addData3(x1, y1, wh)
            tw.addData2(1.0, 1.0)
            vw.addData3(x0, y0, wh)
            tw.addData2(0.0, 1.0)

            tris = GeomTriangles(Geom.UHStatic)
            tris.addVertices(0, 1, 2)
            tris.addVertices(0, 2, 3)

            geom = Geom(vdata)
            geom.addPrimitive(tris)
            gnode = GeomNode(nome)
            gnode.addGeom(geom)

            wnp = self.root.attachNewNode(gnode)
            wnp.setTwoSided(True)
            wnp.setTransparency(TransparencyAttrib.M_alpha)
            wnp.setDepthWrite(False)
            wnp.setBin("transparent", 10)
            wnp.setLightOff()

            if sh_wall is not None:
                wnp.setShader(sh_wall)
                wnp.setShaderInput("u_wall_color", WALL_COLOR)
                wnp.setShaderInput("u_bg_color", BG_COLOR)
                wnp.setShaderInput("u_time", 0.0)
                wnp.setShaderInput("u_wall_len", float(length))
                wnp.setShaderInput("u_cam_pos", (0.0, -20.0, 20.0))
                wnp.setShaderInput(
                    "u_fog_params",
                    (onset, opaque, 1.0 if self._cfg.use_fog else 0.0, 0.0),
                )
            else:
                wnp.setTexture(proc_wall_tex)
                wnp.setTexScale(TextureStage.getDefault(), max(1.0, length / 4.0), 1.0)

            self._wall_nodes.append(wnp)

        # Trilhos luminosos nas arestas superior/inferior e postes nos 4 cantos
        rails = LineSegs("arena_wall_rails")
        rails.setThickness(2.6)
        rails.setColor(
            min(1.0, WALL_COLOR[0] * 1.4 + 0.25),
            min(1.0, WALL_COLOR[1] * 1.3 + 0.25),
            min(1.0, WALL_COLOR[2] * 1.1 + 0.15),
            1.0,
        )
        for z_rail in (0.025, wh):
            rails.moveTo(-half_w, -half_h, z_rail)
            rails.drawTo(half_w, -half_h, z_rail)
            rails.drawTo(half_w, half_h, z_rail)
            rails.drawTo(-half_w, half_h, z_rail)
            rails.drawTo(-half_w, -half_h, z_rail)

        # Trilho intermediário sutil para leitura espacial imediata
        rails_mid = LineSegs("arena_wall_midrail")
        rails_mid.setThickness(1.3)
        rails_mid.setColor(WALL_COLOR[0], WALL_COLOR[1], WALL_COLOR[2], 0.7)
        for z_mid in (wh * 0.45,):
            rails_mid.moveTo(-half_w, -half_h, z_mid)
            rails_mid.drawTo(half_w, -half_h, z_mid)
            rails_mid.drawTo(half_w, half_h, z_mid)
            rails_mid.drawTo(-half_w, half_h, z_mid)
            rails_mid.drawTo(-half_w, -half_h, z_mid)

        rail_np = self.root.attachNewNode(rails.create())
        rail_np.setLightOff()
        mid_np = self.root.attachNewNode(rails_mid.create())
        mid_np.setTransparency(TransparencyAttrib.M_alpha)
        mid_np.setLightOff()

        # Pilares de canto em malha sólida luminosa para destacar os vértices da arena
        self._build_corner_pylons(half_w, half_h, wh * 1.24)

    def _build_corner_pylons(self, half_w: float, half_h: float, pylon_h: float) -> None:
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        vdata = GeomVertexData("arena_pylons", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")
        tris = GeomTriangles(Geom.UHStatic)
        idx = 0

        r_c, g_c, b_c = WALL_COLOR
        col_bot = (r_c * 0.85, g_c * 0.95, min(1.0, b_c * 1.15), 1.0)
        col_top = (min(1.0, r_c * 1.6 + 0.40), min(1.0, g_c * 1.5 + 0.40), 1.0, 1.0)
        pr = 0.22 * CELL_SIZE

        for cx in (-half_w, half_w):
            for cy in (-half_h, half_h):
                bpts = [(cx - pr, cy - pr, 0.0), (cx + pr, cy - pr, 0.0), (cx + pr, cy + pr, 0.0), (cx - pr, cy + pr, 0.0)]
                tpts = [(cx - pr, cy - pr, pylon_h), (cx + pr, cy - pr, pylon_h), (cx + pr, cy + pr, pylon_h), (cx - pr, cy + pr, pylon_h)]
                for fi in range(4):
                    ni = (fi + 1) % 4
                    for pt, col in ((bpts[fi], col_bot), (bpts[ni], col_bot), (tpts[ni], col_top), (tpts[fi], col_top)):
                        vw.addData3(*pt)
                        cw.addData4(*col)
                    tris.addVertices(idx, idx + 1, idx + 2)
                    tris.addVertices(idx, idx + 2, idx + 3)
                    idx += 4
                for pt in tpts:
                    vw.addData3(*pt)
                    cw.addData4(*col_top)
                tris.addVertices(idx, idx + 1, idx + 2)
                tris.addVertices(idx, idx + 2, idx + 3)
                idx += 4

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("arena_corner_pylons")
        gnode.addGeom(geom)
        pnp = self.root.attachNewNode(gnode)
        pnp.setLightOff()

    def _setup_fallback_flashes(self) -> None:
        if self._use_glsl:
            return
        from panda3d.core import CardMaker, ColorBlendAttrib, TransparencyAttrib

        tex = _criar_textura_flash_procedural(96)
        cm = CardMaker("arena_flash_disc")
        cm.setFrame(-1.0, 1.0, -1.0, 1.0)
        for i in range(MAX_FLASHES):
            np = self.root.attachNewNode(cm.generate())
            np.setP(-90.0)
            np.setZ(0.016 + i * 0.0005)
            np.setTexture(tex)
            np.setTransparency(TransparencyAttrib.M_alpha)
            np.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.M_add,
                    ColorBlendAttrib.O_incoming_alpha,
                    ColorBlendAttrib.O_one,
                )
            )
            np.setDepthWrite(False)
            np.setLightOff()
            np.hide()
            self._fallback_flash_nodes.append(np)

    def _register_sync_task(self) -> None:
        task_mgr = getattr(self.base, "taskMgr", None)
        if task_mgr is not None:
            # Sort 48 executa logo após CameraRig e antes do igLoop (sort 50)
            self._sync_task = task_mgr.add(self._on_pre_render, self._sync_task_name, sort=48)

    def _on_pre_render(self, task):
        if self._destroyed:
            return task.done
        self._sync_camera_dependent_state()
        return task.cont

    def _sync_camera_dependent_state(self) -> None:
        """Sincroniza câmera de reflexão, posição da câmera e UVs do bloom no frame."""
        from panda3d.core import Mat4

        cam = getattr(self.base, "cam", None)
        cam_pos = (0.0, -20.0, 20.0)
        if cam is not None and not cam.isEmpty():
            try:
                p = cam.getPos(self.base.render)
                cam_pos = (float(p.x), float(p.y), float(p.z))
            except Exception:
                pass

        if self._use_glsl:
            if self._floor_np is not None and not self._floor_np.isEmpty():
                self._floor_np.setShaderInput("u_cam_pos", cam_pos)
            for wnp in self._wall_nodes:
                if not wnp.isEmpty():
                    wnp.setShaderInput("u_cam_pos", cam_pos)

        if self._refl_cam is not None and cam is not None and not cam.isEmpty():
            try:
                lens = cam.node().getLens()
                self._refl_cam.node().setLens(lens)
                cam_mat = cam.getMat(self.base.render)
                refl_mat = cam_mat * Mat4.scaleMat(1.0, 1.0, -1.0)
                self._refl_cam.setMat(self.base.render, refl_mat)

                view_mat = self.base.render.getTransform(self._refl_cam).getMat()
                proj_mat = self._refl_cam.node().getLens().getProjectionMat()
                vp = view_mat * proj_mat
                if self._floor_np is not None and not self._floor_np.isEmpty():
                    self._floor_np.setShaderInput("u_refl_vp", vp)
                    self._floor_np.setShaderInput("u_refl_scale", self._refl_tex.getTexScale())
            except Exception:
                pass

        if self._filters is not None:
            self._filters.sync_uvs()

    def _sync_frame_state(self, dt: float, frame: FrameState | None) -> None:
        """Avança tempo, estrelas, flashes e atualiza uniforms/fallback."""
        dt_clamped = max(0.0, float(dt))
        self._elapsed += dt_clamped

        # Rotação muito lenta do campo de estrelas
        if self._stars_np is not None and not self._stars_np.isEmpty():
            self._stars_np.setH(self._elapsed * 0.35)

        # Atualiza e expira pulsos de flash (decai em ~0,4 s)
        for i in range(MAX_FLASHES):
            slot = self._flash_slots[i]
            if slot is None:
                continue
            slot["age"] += dt_clamped
            if slot["age"] >= slot["duration"]:
                self._flash_slots[i] = None

        if self._use_glsl:
            from panda3d.core import LVecBase4f

            if self._floor_np is not None and not self._floor_np.isEmpty():
                self._floor_np.setShaderInput("u_time", self._elapsed)
                for i in range(MAX_FLASHES):
                    slot = self._flash_slots[i]
                    if slot is None:
                        self._flash_pos_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                        self._flash_col_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                    else:
                        age_norm = min(1.0, slot["age"] / slot["duration"])
                        self._flash_pos_arr[i] = LVecBase4f(
                            slot["wx"],
                            slot["wy"],
                            age_norm,
                            slot["strength"],
                        )
                        r, g, b = slot["color"]
                        self._flash_col_arr[i] = LVecBase4f(r, g, b, 1.0)
                self._floor_np.setShaderInput("u_flash_pos", self._flash_pos_arr)
                self._floor_np.setShaderInput("u_flash_col", self._flash_col_arr)

            if self._outer_floor_np is not None and not self._outer_floor_np.isEmpty():
                self._outer_floor_np.setShaderInput("u_time", self._elapsed)

            for wnp in self._wall_nodes:
                if not wnp.isEmpty():
                    wnp.setShaderInput("u_time", self._elapsed)
        else:
            for i, node in enumerate(self._fallback_flash_nodes):
                if node.isEmpty():
                    continue
                slot = self._flash_slots[i]
                if slot is None:
                    node.hide()
                else:
                    age_norm = min(1.0, slot["age"] / slot["duration"])
                    decay = (1.0 - age_norm) ** 2 * min(1.5, slot["strength"])
                    radius = 0.7 + age_norm * 4.8
                    r, g, b = slot["color"]
                    node.setPos(slot["wx"], slot["wy"], 0.016 + i * 0.0005)
                    node.setScale(radius)
                    node.setColorScale(r, g, b, max(0.0, min(1.0, decay)))
                    node.show()

        # Discreto pulso de prontidão nas placas de largada durante espera/countdown
        if self._spawn_pads_np is not None and not self._spawn_pads_np.isEmpty():
            alpha_scale = 1.0
            if frame is not None and getattr(frame, "phase", None) in ("WAITING", "COUNTDOWN"):
                alpha_scale = 0.85 + 0.15 * math.sin(self._elapsed * 4.0)
            elif frame is None:
                alpha_scale = 0.92 + 0.08 * math.sin(self._elapsed * 2.5)
            self._spawn_pads_np.setColorScale(1.0, 1.0, 1.0, alpha_scale)

        self._sync_camera_dependent_state()

    # -----------------------------------------------------------------------
    # API pública obrigatória do contrato
    # -----------------------------------------------------------------------

    def grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        """Converte coordenadas de grade para o mundo 3D desta arena."""
        return grid_to_world(gx, gy, self.width, self.height, CELL_SIZE)

    def world_to_grid(self, wx: float, wy: float) -> tuple[float, float]:
        """Converte coordenadas de mundo para a grade desta arena."""
        return world_to_grid(wx, wy, self.width, self.height, CELL_SIZE)

    def update(self, dt: float, frame: FrameState | None = None) -> None:
        """Atualiza animações de ambiente (grade, paredes, flashes, reflexo) no frame."""
        if self._destroyed:
            return
        self._sync_frame_state(dt, frame)

    def flash(
        self,
        world_xy: tuple[float, float],
        color: tuple[float, float, float],
        strength: float = 1.0,
    ) -> None:
        """Dispara pulso luminoso no chão em `world_xy` com decaimento em ~0,4 s."""
        if self._destroyed:
            return
        st = max(0.0, min(float(strength), 2.5))
        if st <= 0.0:
            return
        wx, wy = float(world_xy[0]), float(world_xy[1])
        r = max(0.0, min(1.0, float(color[0])))
        g = max(0.0, min(1.0, float(color[1])))
        b = max(0.0, min(1.0, float(color[2])))

        novo = {
            "wx": wx,
            "wy": wy,
            "color": (r, g, b),
            "age": 0.0,
            "duration": FLASH_DURATION,
            "strength": st,
        }

        # Busca slot livre; se todos os 8 estiverem ocupados, substitui o mais antigo
        for i in range(MAX_FLASHES):
            if self._flash_slots[i] is None:
                self._flash_slots[i] = novo
                return

        oldest_idx = max(
            range(MAX_FLASHES),
            key=lambda idx: self._flash_slots[idx]["age"],  # type: ignore[index]
        )
        self._flash_slots[oldest_idx] = novo

    def bounds(self) -> tuple[float, float, float, float, float]:
        """Devolve `(min_x, max_x, min_y, max_y, wall_height)` em coordenadas de mundo."""
        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        return (-half_w, half_w, -half_h, half_h, self._wall_height)

    def destroy(self) -> None:
        """Remove todos os nós, luzes, névoa, bloom e buffers desta arena sem vazamentos."""
        if self._destroyed:
            return
        self._destroyed = True

        task_mgr = getattr(self.base, "taskMgr", None)
        if task_mgr is not None and self._sync_task is not None:
            try:
                task_mgr.remove(self._sync_task)
            except Exception:
                pass
            self._sync_task = None

        if self._filters is not None:
            try:
                self._filters.cleanup()
            except Exception:
                log.exception("Erro ao limpar pós-processamento da cena")
            self._filters = None

        if self._refl_cam is not None:
            try:
                self._refl_cam.node().setActive(False)
                self._refl_cam.removeNode()
            except Exception:
                pass
            self._refl_cam = None

        if self._refl_buf is not None:
            try:
                self._refl_buf.clearRenderTextures()
            except Exception:
                pass
            ge = getattr(self.base, "graphicsEngine", None)
            if ge is not None:
                try:
                    ge.removeWindow(self._refl_buf)
                except Exception:
                    pass
            self._refl_buf = None
        self._refl_tex = None

        render = getattr(self.base, "render", None)
        if render is not None:
            for light_np in self._lights:
                try:
                    render.clearLight(light_np)
                except Exception:
                    pass
                try:
                    light_np.removeNode()
                except Exception:
                    pass
            if self._has_fog:
                try:
                    render.clearFog()
                except Exception:
                    pass
                self._has_fog = False
        self._lights.clear()

        if self._floor_np is not None and not self._floor_np.isEmpty():
            try:
                self._floor_np.clearShader()
            except Exception:
                pass
        if self._outer_floor_np is not None and not self._outer_floor_np.isEmpty():
            try:
                self._outer_floor_np.clearShader()
            except Exception:
                pass
        for wnp in self._wall_nodes:
            if not wnp.isEmpty():
                try:
                    wnp.clearShader()
                except Exception:
                    pass

        self._wall_nodes.clear()
        self._fallback_flash_nodes.clear()
        self._flash_slots = [None] * MAX_FLASHES

        if self.root is not None and not self.root.isEmpty():
            try:
                self.root.removeNode()
            except Exception:
                pass
        self.root = None
        self._floor_np = None
        self._outer_floor_np = None
        self._spawn_pads_np = None
        self._stars_np = None
        self._skyline_np = None
