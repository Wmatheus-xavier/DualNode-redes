"""Cena 3D cinematográfica da arena DualNode (espaço profundo + pista azul elétrica).

Constrói o mundo sci-fi de forma 100% procedural (sem assets externos):
- Conversão oficial de grade para mundo (`grid_to_world` / `world_to_grid`)
- Espaço profundo 100% preto (`#000000`) com campo estelar esférico multi-camadas
- Piso escuro de alto contraste com grade azul elétrica/fluorescente, iluminação
  integrada sob as motos, pulsos de impacto (`flash`) e reflexo planar limpo
  (com `BitMask32` excluindo billboards/HUD e `ClipPlaneAttrib` correto)
- Bordas abissais sem paredes verticais: apenas acabamento luminoso rente ao
  plano do piso e chanfro escuro inferior flutuando no vazio espacial
- Pós-processamento de bloom GLSL multi-escala calibrado preservando preto `#000000`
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
    FLOOR_COLOR,
    GRID_COLOR,
    MAIN_CAM_BIT,
    QUALITY_LEVELS,
    REFL_CAM_BIT,
    WALL_COLOR,
    player_color,
)
from peer.gfx.state import FrameState

log = logging.getLogger("dualnode.gfx.scene")

# Arena sem paredes verticais: borda termina rente ao plano do piso no vazio espacial
WALL_HEIGHT = 0.0
MAX_FLASHES = 8
MAX_BIKE_LIGHTS = 4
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
    star_counts: tuple[int, int, int, int]


_QUALITY_PRESETS: dict[str, _QualityConfig] = {
    "low": _QualityConfig(
        use_glsl=False,
        use_bloom=False,
        bloom_intensity=0.0,
        bloom_threshold=0.80,
        use_reflection=False,
        refl_size=0,
        refl_strength=0.0,
        star_counts=(1200, 600, 220, 45),
    ),
    "medium": _QualityConfig(
        use_glsl=True,
        use_bloom=True,
        bloom_intensity=0.56,
        bloom_threshold=0.68,
        use_reflection=True,
        refl_size=512,
        refl_strength=0.54,
        star_counts=(3200, 1700, 620, 120),
    ),
    "high": _QualityConfig(
        use_glsl=True,
        use_bloom=True,
        bloom_intensity=0.66,
        bloom_threshold=0.62,
        use_reflection=True,
        refl_size=1024,
        refl_strength=0.68,
        star_counts=(6400, 3600, 1300, 240),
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
# Shaders GLSL procedurais (GLSL 1.20 / OpenGL 2.1+)
# ---------------------------------------------------------------------------

_STAR_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
attribute vec2 p3d_MultiTexCoord0;
varying vec4 v_color;
varying vec2 v_uv;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_color = p3d_Color;
    v_uv = p3d_MultiTexCoord0;
}
"""

_STAR_FRAG = """#version 120
uniform float u_time;
uniform float u_twinkle;
uniform float u_glint;
varying vec4 v_color;
varying vec2 v_uv;

void main() {
    // Pontos estelares ultranítidos (1-3 px), sem virar bolhas borradas
    vec2 d = v_uv;
    float r2 = dot(d, d);
    if (r2 > 1.0) discard;
    float core = exp(-r2 * 11.5);
    float cross_glint = u_glint * (exp(-abs(d.x) * 18.0) * exp(-abs(d.y) * 4.5)
                                 + exp(-abs(d.y) * 18.0) * exp(-abs(d.x) * 4.5)) * 0.25;
    float phase = v_color.a * 6.2831853;
    float tw = 1.0 - u_twinkle + u_twinkle * (0.5 + 0.5 * sin(u_time * 1.9 + phase));
    float energy = clamp((core + cross_glint) * tw, 0.0, 1.0);
    // Mantém brilho nítido sem estourar bloom em bolas grandes
    vec3 col = min(v_color.rgb * energy, vec3(0.86));
    gl_FragColor = vec4(col, energy);
}
"""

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
uniform vec4 u_arena_dims;      // (half_w, half_h, width, height)
uniform float u_cell_size;
uniform float u_time;
uniform vec3 u_cam_pos;
uniform float u_has_refl;
uniform float u_refl_strength;
uniform sampler2D u_refl_tex;
uniform vec2 u_refl_scale;
uniform vec2 u_refl_texel;
uniform vec4 u_flash_pos[8];    // (wx, wy, age_norm, strength)
uniform vec4 u_flash_col[8];    // (r, g, b, active)
uniform vec4 u_bike_pos[4];     // (wx, wy, radius, active)
uniform vec4 u_bike_col[4];     // (r, g, b, is_local)

varying vec2 v_world_xy;
varying vec4 v_refl_clip;

void main() {
    vec2 half_wh = u_arena_dims.xy;
    vec2 cell_coord = (v_world_xy + half_wh) / u_cell_size;
    vec2 fw = max(fwidth(cell_coord), vec2(0.0005));

    // Grade fina por célula e linhas principais a cada 5 células (azul elétrico com filtro anti-aliasing de horizonte)
    vec2 aa_minor = clamp(1.0 - smoothstep(0.10, 0.36, fw), 0.0, 1.0);
    vec2 aa_major = clamp(1.0 - smoothstep(0.08, 0.34, fw * 0.2), 0.0, 1.0);

    vec2 f = abs(fract(cell_coord - 0.5) - 0.5);
    vec2 line_core_v = smoothstep(fw * 1.10 + vec2(0.011), vec2(0.0), f) * aa_minor;
    vec2 line_halo_v = smoothstep(fw * 2.4 + vec2(0.068), vec2(0.0), f) * (aa_minor * aa_minor);
    float minor_core = max(line_core_v.x, line_core_v.y);
    float minor_halo = max(line_halo_v.x, line_halo_v.y);

    vec2 f5 = abs(fract(cell_coord * 0.2 - 0.5) - 0.5) * 5.0;
    vec2 maj_core_v = smoothstep(fw * 1.35 + vec2(0.020), vec2(0.0), f5) * aa_major;
    vec2 maj_halo_v = smoothstep(fw * 3.0 + vec2(0.095), vec2(0.0), f5) * (aa_major * aa_major);
    float major_core = max(maj_core_v.x, maj_core_v.y);
    float major_halo = max(maj_halo_v.x, maj_halo_v.y);

    // Base obsidiana escura de altíssimo contraste (sem névoa lavada)
    float cam_dist = length(vec3(v_world_xy - u_cam_pos.xy, u_cam_pos.z));
    float view_z = clamp(u_cam_pos.z / max(cam_dist, 0.01), 0.0, 1.0);
    float grazing_damp = mix(0.45, 1.0, smoothstep(0.04, 0.24, view_z));
    float moire_fade = (1.0 / (1.0 + cam_dist * 0.008)) * grazing_damp;
    float r_center = length(v_world_xy);
    float pulse = 0.90 + 0.10 * sin(u_time * 1.65 - r_center * 0.19);

    vec2 cell_sub = abs(fract(cell_coord) - 0.5);
    float tile_micro = 1.0 - 0.22 * smoothstep(0.32, 0.49, max(cell_sub.x, cell_sub.y));
    vec3 base_col = u_floor_color * tile_micro;

    // Acabamento luminoso rente à borda da pista (leitura clara do limite abissal)
    vec2 edge_d = max(half_wh - abs(v_world_xy), vec2(0.0));
    float min_edge = min(edge_d.x, edge_d.y);
    float edge_razor = exp(-min_edge * 26.0);
    float edge_aura = exp(-min_edge * 4.2);
    vec3 border_col = mix(u_grid_color, u_wall_color, 0.72) * (edge_aura * 0.42)
                    + vec3(0.42, 0.92, 1.0) * (edge_razor * 0.95);

    // Reflexão planar limpa (com Fresnel físico e oclusão de silhueta via alfa do buffer)
    float refl_occ = 0.0;
    if (u_has_refl > 0.5) {
        vec2 ndc = v_refl_clip.xy / max(0.0001, v_refl_clip.w);
        vec2 uv_norm = clamp(ndc * 0.5 + 0.5, 0.001, 0.999);
        vec2 ruv = uv_norm * u_refl_scale;
        vec2 max_uv = max(u_refl_scale - u_refl_texel * 0.5, vec2(0.001));
        vec2 off = u_refl_texel * (0.45 + min(cam_dist * 0.015, 0.85));
        vec4 refl4 = texture2D(u_refl_tex, clamp(ruv, vec2(0.0), max_uv)) * 0.52;
        refl4 += texture2D(u_refl_tex, clamp(ruv + vec2(off.x, 0.0), vec2(0.0), max_uv)) * 0.12;
        refl4 += texture2D(u_refl_tex, clamp(ruv - vec2(off.x, 0.0), vec2(0.0), max_uv)) * 0.12;
        refl4 += texture2D(u_refl_tex, clamp(ruv + vec2(0.0, off.y), vec2(0.0), max_uv)) * 0.12;
        refl4 += texture2D(u_refl_tex, clamp(ruv - vec2(0.0, off.y), vec2(0.0), max_uv)) * 0.12;

        vec3 view_dir = normalize(u_cam_pos - vec3(v_world_xy, 0.0));
        float fresnel = 0.20 + 0.80 * pow(1.0 - clamp(view_dir.z, 0.0, 1.0), 2.1);
        float refl_mix = fresnel * u_refl_strength * (1.0 - 0.45 * minor_core);
        refl_occ = clamp(refl4.a * refl_mix * 1.25, 0.0, 0.82);
        base_col = mix(base_col, refl4.rgb, refl_occ) + refl4.rgb * (refl_mix * 0.42);
    }

    // Iluminação integrada no piso sob cada moto (substitui anéis chapados)
    vec3 bike_floor = vec3(0.0);
    vec3 bike_grid = vec3(0.0);
    for (int i = 0; i < 4; i++) {
        if (u_bike_pos[i].w > 0.5) {
            float d = length(v_world_xy - u_bike_pos[i].xy);
            float rad = max(u_bike_pos[i].z, 0.5);
            float soft = exp(-(d * d) / (rad * rad * 0.55));
            float wide = exp(-d / (rad * 1.15));
            vec3 bcol = u_bike_col[i].rgb;
            float local_boost = mix(1.0, 1.32, u_bike_col[i].a);
            bike_floor += bcol * (soft * 0.14 + wide * 0.04) * local_boost;
            bike_grid += bcol * (soft * 0.85 + wide * 0.30) * local_boost;
        }
    }

    // Pulsos de luz localizados (impactos / colisões)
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
            flash_floor += fcol * (core * 0.45 + ring * 0.72) * decay;
            flash_grid += fcol * (ring * 1.55 + core * 1.10) * decay;
        }
    }

    // Grade azul elétrica quase fluorescente
    vec3 electric_minor = u_grid_color * vec3(1.15, 1.25, 1.45);
    vec3 electric_major = mix(u_grid_color, u_wall_color, 0.68) * 1.65;
    vec3 lines_col = electric_minor * (minor_core * 1.15 + minor_halo * 0.28)
                   + electric_major * (major_core * 0.95 + major_halo * 0.24);
    lines_col *= moire_fade * pulse * (1.0 - refl_occ * 0.75);
    lines_col += (flash_grid + bike_grid) * (minor_core * 1.10 + major_core * 0.55 + minor_halo * 0.24);

    vec3 color = base_col + border_col + bike_floor + flash_floor + lines_col;
    gl_FragColor = vec4(color, 1.0);
}
"""

_PERIMETER_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = p3d_MultiTexCoord0;
}
"""

_PERIMETER_FRAG = """#version 120
uniform vec3 u_wall_color;
uniform float u_time;
uniform float u_edge_len;
varying vec2 v_uv;

void main() {
    // v_uv.y = 0 na borda externa do piso, 1 na borda interna
    float edge_dist = v_uv.y;
    float razor = exp(-edge_dist * 16.0);
    float feather = exp(-edge_dist * 4.5) * 0.45;
    float pulse = 0.85 + 0.15 * sin(v_uv.x * u_edge_len * 0.85 - u_time * 2.6);
    float energy = (razor * 1.25 + feather) * pulse;
    vec3 col = mix(u_wall_color, vec3(0.55, 0.95, 1.0), razor * 0.78) * energy;
    gl_FragColor = vec4(col, clamp(energy, 0.0, 1.0));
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
    vec3 c = max(texture2D(u_src, v_uv).rgb, vec3(0.0));
    float max_c = max(max(c.r, c.g), c.b);
    // Proteção absoluta para espaço #000000: nunca levanta o preto do vácuo
    if (max_c < 0.06) {
        gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0);
        return;
    }
    float lum = max_c * 0.72 + dot(c, vec3(0.2126, 0.7152, 0.0722)) * 0.28;
    float w = clamp((lum - u_threshold) / max(0.10, 1.0 - u_threshold), 0.0, 1.0);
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
uniform vec2 u_uv_b1;
uniform vec2 u_uv_b2;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 v_uv_c;
varying vec2 v_uv_b1;
varying vec2 v_uv_b2;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv_c = p3d_MultiTexCoord0 * u_uv_c;
    v_uv_b1 = p3d_MultiTexCoord0 * u_uv_b1;
    v_uv_b2 = p3d_MultiTexCoord0 * u_uv_b2;
}
"""

_BLOOM_COMBINE_FRAG = """#version 120
uniform sampler2D u_color;
uniform sampler2D u_bloom_tight;
uniform sampler2D u_bloom_wide;
uniform float u_intensity;
varying vec2 v_uv_c;
varying vec2 v_uv_b1;
varying vec2 v_uv_b2;

void main() {
    vec3 c = max(texture2D(u_color, v_uv_c).rgb, vec3(0.0));
    vec3 bt = max(texture2D(u_bloom_tight, v_uv_b1).rgb, vec3(0.0));
    vec3 bw = max(texture2D(u_bloom_wide, v_uv_b2).rgb, vec3(0.0));
    vec3 bloom = (bt * 0.62 + bw * 0.52) * u_intensity;
    // Soft-shoulder cinematográfico mantendo c=(0,0,0) -> (0,0,0) exato
    vec3 raw = c + bloom;
    vec3 over = max(raw - vec3(0.86), vec3(0.0));
    vec3 outc = raw - over * (over / (over + vec3(0.42)));
    gl_FragColor = vec4(clamp(outc, 0.0, 1.0), 1.0);
}
"""


# ---------------------------------------------------------------------------
# Pós-processamento de Bloom em GLSL multi-escala (baseado em FilterManager)
# ---------------------------------------------------------------------------


class _GlslBloomPipeline:
    """Pipeline multi-passagem de bloom GLSL (tight div=4 + wide div=8)."""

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

        tex_names = ("color", "ext", "bx1", "by1", "bx2", "by2")
        texs: dict[str, Texture] = {}
        for name in tex_names:
            t = Texture(f"arena_bloom_{name}")
            t.setWrapU(Texture.WM_clamp)
            t.setWrapV(Texture.WM_clamp)
            t.setMinfilter(Texture.FT_linear)
            t.setMagfilter(Texture.FT_linear)
            texs[name] = t

        final_quad = fm.renderSceneInto(colortex=texs["color"])
        if final_quad is None:
            fm.ignoreAll()
            fm.cleanup()
            return

        q_ext = fm.renderQuadInto(name="arena-bloom-extract", colortex=texs["ext"], div=2, align=4)
        q_bx1 = fm.renderQuadInto(name="arena-bloom-x1", colortex=texs["bx1"], div=4, align=4)
        q_by1 = fm.renderQuadInto(name="arena-bloom-y1", colortex=texs["by1"], div=4, align=4)
        q_bx2 = fm.renderQuadInto(name="arena-bloom-x2", colortex=texs["bx2"], div=8, align=4)
        q_by2 = fm.renderQuadInto(name="arena-bloom-y2", colortex=texs["by2"], div=8, align=4)
        quads = [q_ext, q_bx1, q_by1, q_bx2, q_by2, final_quad]
        if any(q is None for q in quads):
            for q in quads:
                if q is not None:
                    try:
                        q.removeNode()
                    except Exception:
                        pass
            fm.ignoreAll()
            fm.cleanup()
            return

        sh_ext = Shader.make(Shader.SL_GLSL, _BLOOM_VERT_SINGLE, _BLOOM_EXTRACT_FRAG)
        sh_blur = Shader.make(Shader.SL_GLSL, _BLOOM_VERT_SINGLE, _BLOOM_BLUR_FRAG)
        sh_fin = Shader.make(Shader.SL_GLSL, _BLOOM_COMBINE_VERT, _BLOOM_COMBINE_FRAG)
        if any(s is None for s in (sh_ext, sh_blur, sh_fin)):
            log.warning("Falha ao criar shaders do bloom GLSL; desativando bloom")
            for q in quads:
                try:
                    q.removeNode()
                except Exception:
                    pass
            fm.ignoreAll()
            fm.cleanup()
            return

        q_ext.setShader(sh_ext)
        q_ext.setShaderInput("u_src", texs["color"])
        q_ext.setShaderInput("u_threshold", self._threshold)

        q_bx1.setShader(sh_blur)
        q_bx1.setShaderInput("u_src", texs["ext"])
        q_by1.setShader(sh_blur)
        q_by1.setShaderInput("u_src", texs["bx1"])

        q_bx2.setShader(sh_blur)
        q_bx2.setShaderInput("u_src", texs["by1"])
        q_by2.setShader(sh_blur)
        q_by2.setShaderInput("u_src", texs["bx2"])

        final_quad.setShader(sh_fin)
        final_quad.setShaderInput("u_color", texs["color"])
        final_quad.setShaderInput("u_bloom_tight", texs["by1"])
        final_quad.setShaderInput("u_bloom_wide", texs["by2"])
        final_quad.setShaderInput("u_intensity", self._intensity)

        self._fm = fm
        self._quads = quads
        self._textures = texs
        self._active = True
        self.sync_uvs()

    @property
    def active(self) -> bool:
        return self._active

    def sync_uvs(self) -> None:
        """Atualiza escalas UV para compensar padding potência-de-2 dos buffers."""
        if not self._active:
            return
        q_ext, q_bx1, q_by1, q_bx2, q_by2, q_fin = self._quads
        tc = self._textures["color"]
        te = self._textures["ext"]
        tbx1 = self._textures["bx1"]
        tby1 = self._textures["by1"]
        tbx2 = self._textures["bx2"]
        tby2 = self._textures["by2"]

        sc = tc.getTexScale()
        se = te.getTexScale()
        sbx1 = tbx1.getTexScale()
        sby1 = tby1.getTexScale()
        sbx2 = tbx2.getTexScale()
        sby2 = tby2.getTexScale()

        def _uv_max(s, tex):
            w, h = max(1, tex.getXSize()), max(1, tex.getYSize())
            return (max(0.0, s[0] - 0.5 / w), max(0.0, s[1] - 0.5 / h))

        q_ext.setShaderInput("u_uv_scale", sc)

        q_bx1.setShaderInput("u_uv_scale", se)
        q_bx1.setShaderInput("u_step", (1.0 / max(1, te.getXSize()), 0.0))
        q_bx1.setShaderInput("u_uv_max", _uv_max(se, te))

        q_by1.setShaderInput("u_uv_scale", sbx1)
        q_by1.setShaderInput("u_step", (0.0, 1.0 / max(1, tbx1.getYSize())))
        q_by1.setShaderInput("u_uv_max", _uv_max(sbx1, tbx1))

        q_bx2.setShaderInput("u_uv_scale", sby1)
        q_bx2.setShaderInput("u_step", (1.25 / max(1, tby1.getXSize()), 0.0))
        q_bx2.setShaderInput("u_uv_max", _uv_max(sby1, tby1))

        q_by2.setShaderInput("u_uv_scale", sbx2)
        q_by2.setShaderInput("u_step", (0.0, 1.25 / max(1, tbx2.getYSize())))
        q_by2.setShaderInput("u_uv_max", _uv_max(sbx2, tbx2))

        q_fin.setShaderInput("u_uv_c", sc)
        q_fin.setShaderInput("u_uv_b1", sby1)
        q_fin.setShaderInput("u_uv_b2", sby2)

    def cleanup(self) -> None:
        """Remove buffers, eventos e restaura a câmera principal da janela."""
        self._active = False
        if self._fm is not None:
            try:
                self._fm.ignoreAll()
            except Exception as exc:
                log.debug("Aviso ao desregistrar eventos do bloom: %s", exc)
            try:
                self._fm.cleanup()
            except Exception:
                log.exception("Erro ao limpar FilterManager do bloom")
            self._fm = None
        for q in self._quads:
            try:
                q.removeNode()
            except Exception as exc:
                log.debug("Aviso ao remover quad do bloom: %s", exc)
        self._quads.clear()
        self._textures.clear()
        self._base = None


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
    """Gera textura tileable escura com grade azul elétrica para fallback/`low`."""
    from panda3d.core import PNMImage, Texture

    img = PNMImage(size, size, 4)
    fr, fg, fb = FLOOR_COLOR
    gr, gg, gb = GRID_COLOR
    wr, wg, wb = WALL_COLOR

    for y in range(size):
        dy = min(y, size - 1 - y)
        for x in range(size):
            dx = min(x, size - 1 - x)
            d = min(dx, dy)
            if d <= 1:
                t = 1.0 if d == 0 else 0.72
                img.setXelA(
                    x,
                    y,
                    min(1.0, gr * t * 1.4 + wr * 0.20),
                    min(1.0, gg * t * 1.4 + wg * 0.20),
                    min(1.0, gb * t * 1.4 + wb * 0.20),
                    1.0,
                )
            elif d <= 4:
                halo = (5 - d) / 4.0 * 0.28
                img.setXelA(
                    x,
                    y,
                    min(1.0, fr + gr * halo),
                    min(1.0, fg + gg * halo),
                    min(1.0, fb + gb * halo),
                    1.0,
                )
            else:
                img.setXelA(x, y, fr, fg, fb, 1.0)

    tex = Texture("arena_grid_proc")
    tex.load(img)
    tex.setWrapU(Texture.WM_repeat)
    tex.setWrapV(Texture.WM_repeat)
    tex.setMinfilter(Texture.FT_linear_mipmap_linear)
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
    """Cenário 3D espacial cinematográfico da arena DualNode."""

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

        # Máscaras públicas de câmera para isolar billboards/decals do reflexo planar
        self.main_mask = BitMask32.bit(MAIN_CAM_BIT)
        self.refl_mask = BitMask32.bit(REFL_CAM_BIT)
        self._refl_mask = self.refl_mask

        cam = getattr(self.base, "cam", None)
        if cam is not None and not cam.isEmpty():
            cam.node().setCameraMask(self.main_mask)

        self.root = base.render.attachNewNode(f"arena_scene_{id(self)}")
        self._lights: list = []
        self._has_fog = False
        self._filters: _GlslBloomPipeline | None = None
        self._refl_buf = None
        self._refl_cam = None
        self._refl_tex = None
        self._refl_clip_np = None
        self._sync_task_name = f"arena_scene_sync_{id(self)}"
        self._sync_task = None

        self._floor_np = None
        self._outer_floor_np = None
        self._wall_nodes: list = []
        self._spawn_pads_np = None
        self._stars_np = None
        self._star_layers: list = []
        self._skyline_np = None
        self._flash_slots: list[dict | None] = [None] * MAX_FLASHES
        self._bike_lights: list[tuple[float, float, float, float, float, float, float]] = []
        self._fallback_flash_nodes: list = []

        self._glsl_ok = self._detectar_glsl()
        self._use_glsl = bool(self._cfg.use_glsl and self._glsl_ok)

        self._setup_background()
        self._setup_lights()
        self._setup_reflection()
        self._build_backdrop()
        self._build_floor()
        self._build_spawn_pads()
        self._build_perimeter_edge()
        self._setup_bloom()
        self._setup_fallback_flashes()
        self._register_sync_task()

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
        except Exception as exc:
            log.debug("Detecção GLSL falhou: %s", exc)
            return False

    def _arena_span(self) -> float:
        return max(self.width, self.height) * CELL_SIZE

    def _setup_background(self) -> None:
        if hasattr(self.base, "setBackgroundColor"):
            self.base.setBackgroundColor(BG_COLOR[0], BG_COLOR[1], BG_COLOR[2], 1.0)
        # Sem Fog no espaço profundo (mantém preto #000000 nítido)
        render = getattr(self.base, "render", None)
        if render is not None:
            try:
                render.clearFog()
            except Exception as exc:
                log.debug("Aviso ao limpar fog: %s", exc)
        self._has_fog = False

    def _setup_lights(self) -> None:
        from panda3d.core import AmbientLight, DirectionalLight

        # Iluminação de estúdio sci-fi calibrada para realçar carenagens metálicas
        amb = AmbientLight("arena_ambient")
        amb.setColor((0.20, 0.25, 0.36, 1.0))
        amb_np = self.root.attachNewNode(amb)
        self.base.render.setLight(amb_np)
        self._lights.append(amb_np)

        d_main = DirectionalLight("arena_key_light")
        d_main.setColor((0.92, 0.96, 1.00, 1.0))
        d_main_np = self.root.attachNewNode(d_main)
        d_main_np.setHpr(38.0, -48.0, 0.0)
        self.base.render.setLight(d_main_np)
        self._lights.append(d_main_np)

        d_rim = DirectionalLight("arena_rim_light")
        d_rim.setColor((0.30, 0.62, 1.00, 1.0))
        d_rim_np = self.root.attachNewNode(d_rim)
        d_rim_np.setHpr(-142.0, -28.0, 0.0)
        self.base.render.setLight(d_rim_np)
        self._lights.append(d_rim_np)

        d_fill = DirectionalLight("arena_under_bounce")
        d_fill.setColor((0.12, 0.34, 0.72, 1.0))
        d_fill_np = self.root.attachNewNode(d_fill)
        d_fill_np.setHpr(15.0, 40.0, 0.0)
        self.base.render.setLight(d_fill_np)
        self._lights.append(d_fill_np)

    def _setup_reflection(self) -> None:
        if not (self._use_glsl and self._cfg.use_reflection):
            return
        win = getattr(self.base, "win", None)
        if win is None or not hasattr(win, "makeTextureBuffer"):
            return

        from panda3d.core import (
            ClipPlaneAttrib,
            CullFaceAttrib,
            FrameBufferProperties,
            GraphicsOutput,
            GraphicsPipe,
            Plane,
            PlaneNode,
            Point3,
            RenderState,
            Texture,
            Vec3,
            WindowProperties,
        )

        size = self._cfg.refl_size
        buf = None
        refl_cam = None
        try:
            refl_tex = None
            ge = getattr(self.base, "graphicsEngine", None)
            if ge is not None and hasattr(win, "getPipe") and hasattr(win, "getGsg"):
                fb_props = FrameBufferProperties()
                fb_props.setRgbColor(True)
                fb_props.setRgbaBits(8, 8, 8, 8)
                fb_props.setDepthBits(24)
                win_props = WindowProperties.size(size, size)
                buf = ge.makeOutput(
                    win.getPipe(),
                    "arena_floor_refl",
                    -2000,
                    fb_props,
                    win_props,
                    GraphicsPipe.BFRefuseWindow,
                    win.getGsg(),
                    win,
                )
                if buf is not None:
                    refl_tex = Texture("arena_floor_refl_tex")
                    refl_tex.setFormat(Texture.F_rgba8)
                    buf.addRenderTexture(
                        refl_tex,
                        GraphicsOutput.RTMBindOrCopy,
                        GraphicsOutput.RTPColor,
                    )
            if buf is None:
                buf = win.makeTextureBuffer("arena_floor_refl", size, size)
                if buf is None:
                    log.warning("Nao foi possivel criar buffer de reflexao planar")
                    return
                refl_tex = buf.getTexture()

            buf.setSort(-2000)
            buf.setClearColor((0.0, 0.0, 0.0, 0.0))
            buf.setClearColorActive(True)
            buf.setClearDepthActive(True)

            if refl_tex is None:
                raise RuntimeError("Buffer de reflexao sem textura")
            refl_tex.setWrapU(Texture.WM_clamp)
            refl_tex.setWrapV(Texture.WM_clamp)
            refl_tex.setMinfilter(Texture.FT_linear)
            refl_tex.setMagfilter(Texture.FT_linear)

            refl_cam = self.base.makeCamera(buf)
            if refl_cam is None:
                raise RuntimeError("makeCamera retornou None para reflexao")
            refl_cam.node().setCameraMask(self.refl_mask)
            refl_cam.reparentTo(self.root)

            clip_plane = Plane(Vec3(0.0, 0.0, 1.0), Point3(0.0, 0.0, 0.002))
            clip_node = PlaneNode("arena_refl_clip", clip_plane)
            clip_np = self.root.attachNewNode(clip_node)

            # Aplica ClipPlaneAttrib no estado inicial da câmera de reflexão (corrige vazamentos abaixo de z=0)
            clip_attrib = ClipPlaneAttrib.make().addOnPlane(clip_np)
            refl_state = RenderState.make(CullFaceAttrib.makeReverse(), clip_attrib)
            refl_cam.node().setInitialState(refl_state)

            self._refl_buf = buf
            self._refl_cam = refl_cam
            self._refl_tex = refl_tex
            self._refl_clip_np = clip_np
        except Exception as exc:
            log.warning("Reflexao planar indisponivel; seguindo sem reflexo: %s", exc)
            if refl_cam is not None:
                try:
                    refl_cam.node().setActive(False)
                    if hasattr(self.base, "camList") and refl_cam in self.base.camList:
                        self.base.camList.remove(refl_cam)
                    refl_cam.removeNode()
                except Exception:
                    pass
            if buf is not None:
                ge = getattr(self.base, "graphicsEngine", None)
                if ge is not None:
                    try:
                        ge.removeWindow(buf)
                    except Exception:
                        pass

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

    def _build_sky_dome(self) -> None:
        """Cúpula espacial 100% preta `#000000` (sem gradiente azulado ou névoa)."""
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        radius = max(420.0, self._arena_span() * 6.0)
        rings = 10
        segs = 20

        vdata = GeomVertexData("arena_sky", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vdata.setNumRows((rings + 1) * (segs + 1))
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")

        for ir in range(rings + 1):
            phi = -0.5 * math.pi + math.pi * (ir / float(rings))
            z = math.sin(phi) * radius
            cp = math.cos(phi)
            for iseg in range(segs + 1):
                theta = 2.0 * math.pi * (iseg / float(segs))
                vw.addData3(math.cos(theta) * cp * radius, math.sin(theta) * cp * radius, z)
                cw.addData4(0.0, 0.0, 0.0, 1.0)

        tris = GeomTriangles(Geom.UHStatic)
        stride = segs + 1
        for ir in range(rings):
            for iseg in range(segs):
                a = ir * stride + iseg
                b = a + 1
                c = (ir + 1) * stride + iseg
                d = c + 1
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
        sky_np.hide(self.refl_mask)

    def _build_stars(self) -> None:
        """Campo estelar realista em 3 camadas cobrindo a esfera 4π completa via micro-quads."""
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            Shader,
        )

        counts = self._cfg.star_counts
        if sum(counts) <= 0:
            return

        stars_root = self.root.attachNewNode("arena_stars")
        stars_root.hide(self.refl_mask)

        star_shader = None
        if self._use_glsl:
            star_shader = Shader.make(Shader.SL_GLSL, _STAR_VERT, _STAR_FRAG)

        # (nome, count, seed, radius, ang_half_size, lum_min, lum_max, twinkle, glint, bin_prio)
        radius_base = max(360.0, self._arena_span() * 5.0)
        layer_specs = [
            ("stars_layer_dust", counts[0], 202600, radius_base * 1.12, 0.00062, 0.24, 0.56, 0.04, 0.0, 4),
            ("stars_layer_far", counts[1], 202601, radius_base * 1.05, 0.00084, 0.42, 0.74, 0.08, 0.0, 5),
            ("stars_layer_mid", counts[2], 202602, radius_base * 0.96, 0.00112, 0.60, 0.88, 0.14, 0.0, 6),
            ("stars_layer_bright", counts[3], 202603, radius_base * 0.88, 0.00150, 0.82, 0.96, 0.20, 0.32, 7),
        ]

        for name, count, seed, rad, ang_sz, lum_min, lum_max, twinkle, glint, bin_prio in layer_specs:
            if count <= 0:
                continue
            rng = random.Random(seed)
            vdata = GeomVertexData(name, GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
            vdata.setNumRows(count * 4)
            vw = GeomVertexWriter(vdata, "vertex")
            cw = GeomVertexWriter(vdata, "color")
            tw = GeomVertexWriter(vdata, "texcoord")
            tris = GeomTriangles(Geom.UHStatic)
            tris.setIndexType(Geom.NTUint32)

            for i in range(count):
                theta = rng.uniform(0.0, math.tau)
                nz = rng.uniform(-1.0, 1.0)
                xy_r = math.sqrt(max(0.0, 1.0 - nz * nz))
                dx = math.cos(theta) * xy_r
                dy = math.sin(theta) * xy_r
                dz = nz

                # Base ortonormal tangente à esfera (voltada para a câmera na origem)
                if abs(dz) < 0.95:
                    ux, uy, uz = -dy, dx, 0.0
                else:
                    ux, uy, uz = 1.0, 0.0, 0.0
                ulen = math.sqrt(ux * ux + uy * uy + uz * uz)
                ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
                # v = d x u
                vx = dy * uz - dz * uy
                vy = dz * ux - dx * uz
                vz = dx * uy - dy * ux

                cx, cy, cz = dx * rad, dy * rad, dz * rad
                # Pequena variação individual de tamanho para naturalidade astronômica
                s = rad * ang_sz * rng.uniform(0.75, 1.30)

                br = lum_min + (rng.random() ** 1.55) * (lum_max - lum_min)
                tint = rng.random()
                if tint < 0.58:
                    r_c, g_c, b_c = 0.92 * br, 0.96 * br, 1.00 * br
                elif tint < 0.86:
                    r_c, g_c, b_c = 0.58 * br, 0.82 * br, 1.00 * br
                else:
                    r_c, g_c, b_c = 1.00 * br, 0.94 * br, 0.84 * br
                phase_norm = rng.random()

                corners = (
                    (-1.0, -1.0),
                    (1.0, -1.0),
                    (1.0, 1.0),
                    (-1.0, 1.0),
                )
                base_v = i * 4
                for cu, cv in corners:
                    px = cx + (ux * cu + vx * cv) * s
                    py = cy + (uy * cu + vy * cv) * s
                    pz = cz + (uz * cu + vz * cv) * s
                    vw.addData3(px, py, pz)
                    cw.addData4(r_c, g_c, b_c, phase_norm if star_shader is not None else 1.0)
                    tw.addData2(cu, cv)

                tris.addVertices(base_v, base_v + 1, base_v + 2)
                tris.addVertices(base_v, base_v + 2, base_v + 3)

            geom = Geom(vdata)
            geom.addPrimitive(tris)
            gnode = GeomNode(name)
            gnode.addGeom(geom)
            lnp = stars_root.attachNewNode(gnode)
            lnp.setBin("background", bin_prio)
            lnp.setDepthWrite(False)
            lnp.setDepthTest(False)
            lnp.setLightOff()
            lnp.setFogOff()
            lnp.setTwoSided(True)
            lnp.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.M_add,
                    ColorBlendAttrib.O_one,
                    ColorBlendAttrib.O_one,
                )
            )
            if star_shader is not None:
                lnp.setShader(star_shader)
                lnp.setShaderInput("u_time", 0.0)
                lnp.setShaderInput("u_twinkle", float(twinkle))
                lnp.setShaderInput("u_glint", float(glint))
            self._star_layers.append(lnp)

        self._stars_np = stars_root

    def _build_floor(self) -> None:
        from panda3d.core import LVecBase4f, Mat4, PTA_LVecBase4f, Shader

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5

        floor_np = _criar_quad_xy("arena_floor", -half_w, half_w, -half_h, half_h, z=0.0)
        floor_np.reparentTo(self.root)
        floor_np.setLightOff()
        floor_np.hide(self.refl_mask)

        # Chanfro inferior escuro da plataforma (estritamente abaixo de z=0) para dar solidez flutuando no espaço
        self._build_platform_bevel(half_w, half_h)

        floor_shader_ok = False
        if self._use_glsl:
            sh_floor = Shader.make(Shader.SL_GLSL, _FLOOR_VERT, _FLOOR_FRAG)
            if sh_floor is not None:
                floor_np.setShader(sh_floor)
                floor_np.setShaderInput("u_floor_color", FLOOR_COLOR)
                floor_np.setShaderInput("u_grid_color", GRID_COLOR)
                floor_np.setShaderInput("u_wall_color", WALL_COLOR)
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
                    floor_np.setShaderInput(
                        "u_refl_texel",
                        (1.0 / max(1, self._cfg.refl_size), 1.0 / max(1, self._cfg.refl_size)),
                    )
                else:
                    from panda3d.core import PNMImage, Texture

                    dummy_img = PNMImage(1, 1, 4)
                    dummy_img.setXelA(0, 0, 0.0, 0.0, 0.0, 1.0)
                    dummy_tex = Texture("arena_no_refl")
                    dummy_tex.load(dummy_img)
                    floor_np.setShaderInput("u_refl_tex", dummy_tex)
                    floor_np.setShaderInput("u_refl_scale", (1.0, 1.0))
                    floor_np.setShaderInput("u_refl_texel", (1.0, 1.0))

                self._flash_pos_arr = PTA_LVecBase4f.emptyArray(MAX_FLASHES)
                self._flash_col_arr = PTA_LVecBase4f.emptyArray(MAX_FLASHES)
                for i in range(MAX_FLASHES):
                    self._flash_pos_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                    self._flash_col_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                floor_np.setShaderInput("u_flash_pos", self._flash_pos_arr)
                floor_np.setShaderInput("u_flash_col", self._flash_col_arr)

                self._bike_pos_arr = PTA_LVecBase4f.emptyArray(MAX_BIKE_LIGHTS)
                self._bike_col_arr = PTA_LVecBase4f.emptyArray(MAX_BIKE_LIGHTS)
                for i in range(MAX_BIKE_LIGHTS):
                    self._bike_pos_arr[i] = LVecBase4f(0.0, 0.0, 1.0, 0.0)
                    self._bike_col_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                floor_np.setShaderInput("u_bike_pos", self._bike_pos_arr)
                floor_np.setShaderInput("u_bike_col", self._bike_col_arr)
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

        self._floor_np = floor_np

    def _build_platform_bevel(self, half_w: float, half_h: float) -> None:
        """Saia chanfrada escura abaixo do piso (z=0 até z=-0.22), zero protrusão acima."""
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
        )

        z_top = -0.002
        z_bot = -0.22
        inset = 0.20
        top = [
            (-half_w, -half_h, z_top),
            (half_w, -half_h, z_top),
            (half_w, half_h, z_top),
            (-half_w, half_h, z_top),
        ]
        bot = [
            (-half_w + inset, -half_h + inset, z_bot),
            (half_w - inset, -half_h + inset, z_bot),
            (half_w - inset, half_h - inset, z_bot),
            (-half_w + inset, half_h - inset, z_bot),
        ]

        vdata = GeomVertexData("arena_platform_bevel", GeomVertexFormat.getV3c4(), Geom.UHStatic)
        vw = GeomVertexWriter(vdata, "vertex")
        cw = GeomVertexWriter(vdata, "color")
        tris = GeomTriangles(Geom.UHStatic)
        idx = 0

        col_top = (0.014, 0.042, 0.095, 1.0)
        col_bot = (0.002, 0.004, 0.010, 1.0)
        for i in range(4):
            j = (i + 1) % 4
            for pt, col in ((top[i], col_top), (top[j], col_top), (bot[j], col_bot), (bot[i], col_bot)):
                vw.addData3(*pt)
                cw.addData4(*col)
            tris.addVertices(idx, idx + 1, idx + 2)
            tris.addVertices(idx, idx + 2, idx + 3)
            idx += 4

        # Fundo da laje (visível se câmera olhar de baixo)
        for pt in (bot[0], bot[3], bot[2], bot[1]):
            vw.addData3(*pt)
            cw.addData4(*col_bot)
        tris.addVertices(idx, idx + 1, idx + 2)
        tris.addVertices(idx, idx + 2, idx + 3)

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("arena_platform_bevel")
        gnode.addGeom(geom)
        bevel_np = self.root.attachNewNode(gnode)
        bevel_np.setLightOff()
        bevel_np.hide(self.refl_mask)

    def _build_spawn_pads(self) -> None:
        """Marcadores discretos de largada em cantoneiras finas rentes ao piso."""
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

        for pid, (gx, gy, _direcao) in sorted(spawns.items()):
            wx, wy = self.grid_to_world(gx, gy)
            r, g, b = player_color(pid)
            outer_h = 0.42 * CELL_SIZE
            arm = 0.14 * CELL_SIZE
            thick = 0.032 * CELL_SIZE
            z = 0.003
            col = (min(1.0, r * 0.95), min(1.0, g * 0.95), min(1.0, b * 0.95), 0.55)
            # 4 cantoneiras finas por célula de largada (sem bloco/triângulo chapado)
            for sx in (-1.0, 1.0):
                for sy in (-1.0, 1.0):
                    cx, cy = wx + sx * outer_h, wy + sy * outer_h
                    x_a, x_b = sorted((cx, cx - sx * arm))
                    y_t0, y_t1 = sorted((cy, cy - sy * thick))
                    _add_quad([(x_a, y_t0, z), (x_b, y_t0, z), (x_b, y_t1, z), (x_a, y_t1, z)], col)
                    x_t0, x_t1 = sorted((cx, cx - sx * thick))
                    y_a, y_b = sorted((cy, cy - sy * arm))
                    _add_quad([(x_t0, y_a, z), (x_t1, y_a, z), (x_t1, y_b, z), (x_t0, y_b, z)], col)

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        gnode = GeomNode("arena_spawn_pads")
        gnode.addGeom(geom)
        pads_np = self.root.attachNewNode(gnode)
        pads_np.setTransparency(TransparencyAttrib.M_alpha)
        pads_np.setDepthWrite(False)
        pads_np.setBin("transparent", 4)
        pads_np.setLightOff()
        pads_np.hide(self.refl_mask)
        self._spawn_pads_np = pads_np

    def _build_perimeter_edge(self) -> None:
        """Acabamento luminoso rente ao plano do piso (ZERO paredes verticais)."""
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            Shader,
        )

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        strip_w = 0.22 * CELL_SIZE
        z = 0.004

        # 4 faixas planas no nível do piso (v=0 na borda externa, v=1 para dentro da pista)
        edge_defs = [
            (
                "edge_north",
                (-half_w, half_h),
                (half_w, half_h),
                (half_w - strip_w, half_h - strip_w),
                (-half_w + strip_w, half_h - strip_w),
                self.width * CELL_SIZE,
            ),
            (
                "edge_south",
                (half_w, -half_h),
                (-half_w, -half_h),
                (-half_w + strip_w, -half_h + strip_w),
                (half_w - strip_w, -half_h + strip_w),
                self.width * CELL_SIZE,
            ),
            (
                "edge_east",
                (half_w, half_h),
                (half_w, -half_h),
                (half_w - strip_w, -half_h + strip_w),
                (half_w - strip_w, half_h - strip_w),
                self.height * CELL_SIZE,
            ),
            (
                "edge_west",
                (-half_w, -half_h),
                (-half_w, half_h),
                (-half_w + strip_w, half_h - strip_w),
                (-half_w + strip_w, -half_h + strip_w),
                self.height * CELL_SIZE,
            ),
        ]

        sh_edge = None
        if self._use_glsl:
            sh_edge = Shader.make(Shader.SL_GLSL, _PERIMETER_VERT, _PERIMETER_FRAG)

        for nome, p0, p1, p2, p3, length in edge_defs:
            vdata = GeomVertexData(nome, GeomVertexFormat.getV3t2(), Geom.UHStatic)
            vdata.setNumRows(4)
            vw = GeomVertexWriter(vdata, "vertex")
            tw = GeomVertexWriter(vdata, "texcoord")
            for (px, py), (u, v) in ((p0, (0.0, 0.0)), (p1, (1.0, 0.0)), (p2, (1.0, 1.0)), (p3, (0.0, 1.0))):
                vw.addData3(px, py, z)
                tw.addData2(u, v)

            tris = GeomTriangles(Geom.UHStatic)
            tris.addVertices(0, 1, 2)
            tris.addVertices(0, 2, 3)

            geom = Geom(vdata)
            geom.addPrimitive(tris)
            gnode = GeomNode(nome)
            gnode.addGeom(geom)

            enp = self.root.attachNewNode(gnode)
            enp.setTwoSided(True)
            enp.setDepthWrite(False)
            enp.setLightOff()
            enp.setBin("transparent", 5)
            enp.hide(self.refl_mask)
            enp.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.M_add,
                    ColorBlendAttrib.O_incoming_alpha,
                    ColorBlendAttrib.O_one,
                )
            )
            if sh_edge is not None:
                enp.setShader(sh_edge)
                enp.setShaderInput("u_wall_color", WALL_COLOR)
                enp.setShaderInput("u_time", 0.0)
                enp.setShaderInput("u_edge_len", float(length))
            else:
                enp.setColor(WALL_COLOR[0], WALL_COLOR[1], WALL_COLOR[2], 0.72)

            self._wall_nodes.append(enp)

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
            self._sync_task = task_mgr.add(self._on_pre_render, self._sync_task_name, sort=48)

    def _on_pre_render(self, task):
        if self._destroyed:
            return task.done
        self._sync_camera_dependent_state()
        return task.cont

    def _sync_camera_dependent_state(self) -> None:
        """Sincroniza câmera de reflexão, estrelas no infinito, posição da câmera e bloom."""
        from panda3d.core import Plane, Point3, Vec3

        cam = getattr(self.base, "cam", None)
        cam_pos = (0.0, -20.0, 20.0)
        if cam is not None and not cam.isEmpty():
            try:
                p = cam.getPos(self.base.render)
                cam_pos = (float(p.x), float(p.y), float(p.z))
            except Exception as exc:
                log.debug("Erro ao ler posição da câmera: %s", exc)

        # Centraliza campo estelar na câmera para paralaxe infinita no vácuo
        if self._stars_np is not None and not self._stars_np.isEmpty():
            self._stars_np.setPos(cam_pos[0], cam_pos[1], cam_pos[2])

        if self._use_glsl and self._floor_np is not None and not self._floor_np.isEmpty():
            self._floor_np.setShaderInput("u_cam_pos", cam_pos)

        if self._refl_cam is not None and cam is not None and not cam.isEmpty():
            try:
                lens = cam.node().getLens()
                self._refl_cam.node().setLens(lens.makeCopy())
                cam_mat = cam.getMat(self.base.render)
                refl_plane_mat = Plane(Vec3(0.0, 0.0, 1.0), Point3(0.0, 0.0, 0.0)).getReflectionMat()
                self._refl_cam.setMat(self.base.render, cam_mat * refl_plane_mat)

                view_mat = self.base.render.getTransform(self._refl_cam).getMat()
                proj_mat = self._refl_cam.node().getLens().getProjectionMat()
                vp = view_mat * proj_mat
                if self._floor_np is not None and not self._floor_np.isEmpty():
                    self._floor_np.setShaderInput("u_refl_vp", vp)
                    self._floor_np.setShaderInput("u_refl_scale", self._refl_tex.getTexScale())
            except Exception as exc:
                log.debug("Erro ao sincronizar câmera de reflexão: %s", exc)

        if self._filters is not None:
            self._filters.sync_uvs()

    def _sync_frame_state(self, dt: float, frame: FrameState | None) -> None:
        """Avança tempo, estrelas, luzes das motos, flashes e uniforms."""
        dt_clamped = max(0.0, float(dt))
        self._elapsed += dt_clamped

        # Rotação sutilíssima do campo estelar distante
        if self._stars_np is not None and not self._stars_np.isEmpty():
            self._stars_np.setH(self._elapsed * 0.14)
        if self._use_glsl:
            for lnp in self._star_layers:
                if not lnp.isEmpty():
                    lnp.setShaderInput("u_time", self._elapsed)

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

                for i in range(MAX_BIKE_LIGHTS):
                    if i < len(self._bike_lights):
                        wx, wy, rad, r, g, b, is_local = self._bike_lights[i]
                        self._bike_pos_arr[i] = LVecBase4f(wx, wy, rad, 1.0)
                        self._bike_col_arr[i] = LVecBase4f(r, g, b, is_local)
                    else:
                        self._bike_pos_arr[i] = LVecBase4f(0.0, 0.0, 1.0, 0.0)
                        self._bike_col_arr[i] = LVecBase4f(0.0, 0.0, 0.0, 0.0)
                self._floor_np.setShaderInput("u_bike_pos", self._bike_pos_arr)
                self._floor_np.setShaderInput("u_bike_col", self._bike_col_arr)

            for enp in self._wall_nodes:
                if not enp.isEmpty():
                    enp.setShaderInput("u_time", self._elapsed)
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

        # Cantoneiras de largada discretas durante o jogo, mais visíveis no countdown
        if self._spawn_pads_np is not None and not self._spawn_pads_np.isEmpty():
            if frame is not None and getattr(frame, "phase", None) in ("WAITING", "COUNTDOWN"):
                alpha_scale = 0.75 + 0.25 * math.sin(self._elapsed * 4.0)
            else:
                alpha_scale = 0.22
            self._spawn_pads_np.setColorScale(1.0, 1.0, 1.0, alpha_scale)

        self._sync_camera_dependent_state()

    # -----------------------------------------------------------------------
    # API pública do contrato
    # -----------------------------------------------------------------------

    def set_bike_lights(
        self,
        lights: list[tuple[float, float, float, float, float, float, float]],
    ) -> None:
        """Define até 4 luzes integradas no piso sob as motos `(wx, wy, rad, r, g, b, is_local)`."""
        self._bike_lights = list(lights[:MAX_BIKE_LIGHTS])

    def grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        """Converte coordenadas de grade para o mundo 3D desta arena."""
        return grid_to_world(gx, gy, self.width, self.height, CELL_SIZE)

    def world_to_grid(self, wx: float, wy: float) -> tuple[float, float]:
        """Converte coordenadas de mundo para a grade desta arena."""
        return world_to_grid(wx, wy, self.width, self.height, CELL_SIZE)

    def update(self, dt: float, frame: FrameState | None = None) -> None:
        """Atualiza animações de ambiente (grade, borda, estrelas, flashes, reflexo) no frame."""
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
        """Remove todos os nós, luzes, bloom e buffers desta arena sem vazamentos."""
        if self._destroyed:
            return
        self._destroyed = True

        task_mgr = getattr(self.base, "taskMgr", None)
        if task_mgr is not None and self._sync_task is not None:
            try:
                task_mgr.remove(self._sync_task)
            except Exception as exc:
                log.debug("Erro ao remover sync task: %s", exc)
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
                if hasattr(self.base, "camList") and self._refl_cam in self.base.camList:
                    self.base.camList.remove(self._refl_cam)
                self._refl_cam.removeNode()
            except Exception as exc:
                log.debug("Erro ao remover câmera de reflexão: %s", exc)
            self._refl_cam = None

        if self._refl_buf is not None:
            try:
                self._refl_buf.clearRenderTextures()
                self._refl_buf.removeAllDisplayRegions()
            except Exception as exc:
                log.debug("Erro ao limpar texturas de reflexão: %s", exc)
            ge = getattr(self.base, "graphicsEngine", None)
            if ge is not None:
                try:
                    ge.removeWindow(self._refl_buf)
                except Exception as exc:
                    log.debug("Erro ao remover buffer de reflexão: %s", exc)
            self._refl_buf = None
        self._refl_tex = None
        self._refl_clip_np = None

        render = getattr(self.base, "render", None)
        if render is not None:
            for light_np in self._lights:
                try:
                    render.clearLight(light_np)
                except Exception as exc:
                    log.debug("Erro ao limpar luz: %s", exc)
                try:
                    light_np.removeNode()
                except Exception as exc:
                    log.debug("Erro ao remover nó de luz: %s", exc)
            if self._has_fog:
                try:
                    render.clearFog()
                except Exception as exc:
                    log.debug("Erro ao limpar fog: %s", exc)
                self._has_fog = False
        self._lights.clear()

        for np in (self._floor_np, *self._wall_nodes, *self._star_layers):
            if np is not None and not np.isEmpty():
                try:
                    np.clearShader()
                except Exception as exc:
                    log.debug("Erro ao limpar shader: %s", exc)

        self._wall_nodes.clear()
        self._star_layers.clear()
        self._fallback_flash_nodes.clear()
        self._flash_slots = [None] * MAX_FLASHES
        self._bike_lights.clear()

        if self.root is not None and not self.root.isEmpty():
            try:
                self.root.removeNode()
            except Exception as exc:
                log.debug("Erro ao remover root da arena: %s", exc)
        self.root = None
        self._floor_np = None
        self._outer_floor_np = None
        self._spawn_pads_np = None
        self._stars_np = None
        self._skyline_np = None
