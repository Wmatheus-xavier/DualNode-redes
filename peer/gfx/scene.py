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

from common.game_logic import (
    MAX_ACTIVE_BULLETS,
    gerar_powerups_arena,
    posicoes_iniciais,
    powerup_pickup_radius,
)
from peer.gfx.ascii_textures import (
    GLSL_ASCII_HELPER,
    build_ascii_flash_texture,
    build_ascii_grid_texture,
    make_ascii_atlas_texture,
)
from peer.gfx.palette import (
    BG_COLOR,
    CELL_SIZE,
    DIR_HEADING,
    FLOOR_COLOR,
    GRID_COLOR,
    MAIN_CAM_BIT,
    POWERUP_COLORS,
    QUALITY_LEVELS,
    REFL_CAM_BIT,
    WALL_COLOR,
    player_color,
)
from peer.gfx.state import FrameState

log = logging.getLogger("dualnode.gfx.scene")

# Contenção baixa rente ao piso (sem muros bloqueando a megaestrutura)
WALL_HEIGHT = 0.042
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
        bloom_intensity=0.68,
        bloom_threshold=0.72,
        use_reflection=True,
        refl_size=512,
        refl_strength=0.74,
        star_counts=(0, 0, 0, 0),
    ),
    "high": _QualityConfig(
        use_glsl=True,
        use_bloom=True,
        bloom_intensity=0.86,
        bloom_threshold=0.68,
        use_reflection=True,
        refl_size=1024,
        refl_strength=0.88,
        star_counts=(0, 0, 0, 0),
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
""" + GLSL_ASCII_HELPER + """
void main() {
    // Pontos estelares em glifos ASCII nitidos ('*', '+', '.')
    vec2 d = v_uv;
    float r2 = dot(d, d);
    if (r2 > 1.0) discard;
    float core = exp(-r2 * 11.5);
    float cross_glint = u_glint * (exp(-abs(d.x) * 18.0) * exp(-abs(d.y) * 4.5)
                                 + exp(-abs(d.y) * 18.0) * exp(-abs(d.x) * 4.5)) * 0.25;
    float phase = v_color.a * 6.2831853;
    float tw = 1.0 - u_twinkle + u_twinkle * (0.5 + 0.5 * sin(u_time * 1.9 + phase));
    float lum = max(v_color.r, max(v_color.g, v_color.b));
    float g_idx = lum > 0.75 ? 9.0 : (lum > 0.48 ? 8.0 : 1.0);
    float mask = ascii_glyph(g_idx, d * 0.5 + 0.5);
    float energy = clamp((core + cross_glint * 0.5 + mask * 0.85) * tw, 0.0, 1.0);
    if (mask < 0.1 && core < 0.35) discard;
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
""" + GLSL_ASCII_HELPER + """
void main() {
    vec2 half_wh = u_arena_dims.xy;
    vec2 cell_coord = (v_world_xy + half_wh) / u_cell_size;
    vec2 fw = max(fwidth(cell_coord), vec2(0.0005));

    // Grade ASCII 4x4 caracteres por celula 1.0m da arena
    vec2 char_coord = cell_coord * 4.0;
    vec2 char_id = floor(char_coord);
    vec2 char_uv = fract(char_coord);
    vec2 q_cell = (char_id + 0.5) * 0.25;
    vec2 q_world = q_cell * u_cell_size - half_wh;

    vec2 mod_min = mod(char_id, 4.0);
    vec2 mod_maj = mod(char_id, 20.0);
    float on_min_x = step(mod_min.x, 0.5);
    float on_min_y = step(mod_min.y, 0.5);
    float on_maj_x = step(mod_maj.x, 0.5);
    float on_maj_y = step(mod_maj.y, 0.5);

    float minor_core = max(on_min_x, on_min_y);
    float major_core = max(on_maj_x, on_maj_y);

    float cam_dist = length(vec3(q_world - u_cam_pos.xy, u_cam_pos.z));
    float view_z = clamp(u_cam_pos.z / max(cam_dist, 0.01), 0.0, 1.0);
    float grazing_damp = mix(0.45, 1.0, smoothstep(0.04, 0.24, view_z));
    float moire_fade = (1.0 / (1.0 + cam_dist * 0.008)) * grazing_damp;
    float r_center = length(q_world);
    float pulse = 0.95 + 0.05 * sin(u_time * 1.45 - r_center * 0.16);

    vec2 cell_sub = abs(fract(q_cell) - 0.5);
    float tile_micro = 1.0 - 0.15 * smoothstep(0.32, 0.49, max(cell_sub.x, cell_sub.y));
    vec3 base_col = u_floor_color * tile_micro;

    vec2 edge_d = abs(abs(q_world) - half_wh);
    float on_perimeter = step(abs(q_world.x), half_wh.x + 0.18) * step(abs(q_world.y), half_wh.y + 0.18);
    float min_edge = min(edge_d.x, edge_d.y);
    float edge_razor = exp(-min_edge * 28.0) * on_perimeter;
    vec3 border_col = mix(u_grid_color, u_wall_color, 0.65) * (edge_razor * 0.26);

    float refl_occ = 0.0;
    float refl_lum_fx = 0.0;
    if (u_has_refl > 0.5) {
        vec2 ndc = v_refl_clip.xy / max(0.0001, v_refl_clip.w);
        vec2 uv_norm = clamp(ndc * 0.5 + 0.5, 0.001, 0.999);
        vec2 ruv = uv_norm * u_refl_scale;
        vec2 max_uv = max(u_refl_scale - u_refl_texel * 0.5, vec2(0.001));
        vec2 off = u_refl_texel * (0.85 + min(cam_dist * 0.022, 1.25));
        vec4 refl4 = texture2D(u_refl_tex, clamp(ruv, vec2(0.0), max_uv)) * 0.48;
        refl4 += texture2D(u_refl_tex, clamp(ruv + vec2(0.0, off.y * 1.3), vec2(0.0), max_uv)) * 0.26;
        refl4 += texture2D(u_refl_tex, clamp(ruv - vec2(0.0, off.y * 1.3), vec2(0.0), max_uv)) * 0.26;

        vec3 view_dir = normalize(u_cam_pos - vec3(q_world, 0.0));
        float fresnel = 0.30 + 0.46 * pow(1.0 - clamp(view_dir.z, 0.0, 1.0), 2.0);
        float refl_mix = clamp(fresnel * u_refl_strength * 0.84, 0.0, 0.74);
        refl_occ = clamp(refl4.a * refl_mix, 0.0, 0.68);
        float refl_lum = max(refl4.r, max(refl4.g, refl4.b));
        refl_lum_fx = refl_lum * refl_mix;
        float neon_boost = smoothstep(0.28, 0.90, refl_lum) * refl_mix * 0.48;
        base_col = mix(base_col, refl4.rgb * 0.88, refl_mix) + refl4.rgb * neon_boost;
    }

    vec3 bike_floor = vec3(0.0);
    vec3 bike_grid = vec3(0.0);
    for (int i = 0; i < 4; i++) {
        if (u_bike_pos[i].w > 0.5) {
            float d = length(q_world - u_bike_pos[i].xy);
            float rad = max(u_bike_pos[i].z, 0.5);
            float soft = exp(-(d * d) / (rad * rad * 0.55));
            float wide = exp(-d / (rad * 1.20));
            vec3 bcol = u_bike_col[i].rgb;
            float local_boost = mix(1.0, 1.35, u_bike_col[i].a);
            bike_floor += bcol * (soft * 0.28 + wide * 0.08) * local_boost;
            bike_grid += bcol * (soft * 0.56 + wide * 0.20) * local_boost;
        }
    }

    vec3 flash_floor = vec3(0.0);
    vec3 flash_grid = vec3(0.0);
    for (int i = 0; i < 8; i++) {
        if (u_flash_col[i].a > 0.5) {
            float age = clamp(u_flash_pos[i].z, 0.0, 1.0);
            float strength = u_flash_pos[i].w;
            float decay = (1.0 - age) * (1.0 - age) * strength;
            float d = length(q_world - u_flash_pos[i].xy);
            float ring_r = 0.35 + age * 5.2;
            float sigma = 0.42 + age * 0.58;
            float ring = exp(-pow((d - ring_r) / sigma, 2.0));
            float core = exp(-d * 0.62) * (1.0 - age * 0.65);
            vec3 fcol = u_flash_col[i].rgb;
            flash_floor += fcol * (core * 0.45 + ring * 0.72) * decay;
            flash_grid += fcol * (ring * 1.25 + core * 0.90) * decay;
        }
    }

    vec3 subtle_minor = u_grid_color * 0.62;
    vec3 subtle_major = mix(u_grid_color, u_wall_color, 0.26) * 0.70;
    vec3 lines_col = subtle_minor * (minor_core * 0.42)
                   + subtle_major * (major_core * 0.68);
    lines_col *= moire_fade * pulse * (1.0 - refl_occ * 0.48);
    lines_col += (flash_grid + bike_grid) * (minor_core * 0.26 + major_core * 0.34);

    vec3 cell_color = base_col + border_col + bike_floor + flash_floor + lines_col;
    float fx_lum = max(max(bike_floor.r, max(bike_floor.g, bike_floor.b)),
                       max(flash_floor.r, max(flash_floor.g, flash_floor.b)));
    float total_lum = max(refl_lum_fx, fx_lum);

    float glyph_idx = 1.0;
    if (on_maj_x > 0.5 && on_maj_y > 0.5) {
        glyph_idx = 20.0; // '#'
    } else if (on_min_x > 0.5 && on_min_y > 0.5) {
        glyph_idx = 18.0; // '+'
    } else if (on_maj_y > 0.5) {
        glyph_idx = 19.0; // '='
    } else if (on_min_y > 0.5) {
        glyph_idx = 17.0; // '-'
    } else if (on_maj_x > 0.5 || on_min_x > 0.5) {
        glyph_idx = 16.0; // '|'
    } else if (total_lum > 0.04) {
        float r_idx = floor(clamp(total_lum * 1.45 + 0.12, 0.12, 0.999) * 15.99);
        glyph_idx = r_idx;
    } else {
        glyph_idx = mod(char_id.x + char_id.y, 2.0) < 0.5 ? 1.0 : 3.0; // '.' / ':'
    }

    float g_mask = ascii_glyph(glyph_idx, char_uv);
    float dist_fade = smoothstep(28.0, 62.0, cam_dist);
    vec3 ascii_col = mix(cell_color * 0.22, cell_color * 1.28, g_mask);
    vec3 color = mix(ascii_col, cell_color * 0.72, dist_fade * 0.65);

    float fog_f = 1.0 - exp(-pow(cam_dist * 0.0155, 1.35));
    color = mix(color, vec3(0.072, 0.148, 0.198), clamp(fog_f, 0.0, 0.90));
    gl_FragColor = vec4(color, 1.0);
}
"""

_CEILING_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
attribute vec4 p3d_Vertex;
varying vec3 v_world_pos;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_world_pos = wp.xyz;
}
"""

_CEILING_FRAG = """#version 120
uniform vec3 u_cam_pos;
uniform vec3 u_fog_color;
varying vec3 v_world_pos;
""" + GLSL_ASCII_HELPER + """
void main() {
    // Teto industrial coffered em glifos ASCII
    vec2 char_coord = v_world_pos.xy * 1.45;
    vec2 char_id = floor(char_coord);
    vec2 char_uv = fract(char_coord);
    vec2 q_xy = (char_id + 0.5) / 1.45;

    vec2 cell = q_xy / 9.0;
    vec2 idx = floor(cell);
    vec2 f = fract(cell);
    float edge_dist = min(min(f.x, 1.0 - f.x), min(f.y, 1.0 - f.y));
    float edge_beam = smoothstep(0.055, 0.015, edge_dist);
    float hash = fract(sin(dot(idx, vec2(127.1, 311.7))) * 43758.5453);

    vec3 metal = vec3(0.038, 0.034, 0.032);
    vec3 col = metal;
    float glyph_idx = 1.0; // '.'

    if (hash > 0.68 && abs(f.x - 0.5) < 0.34 && abs(f.y - 0.5) < 0.34) {
        float inner = smoothstep(0.35, 0.24, max(abs(f.x - 0.5), abs(f.y - 0.5)));
        col = mix(vec3(0.05, 0.32, 0.46), vec3(0.68, 0.97, 1.00), inner);
        glyph_idx = inner > 0.5 ? 15.0 : 13.0; // '@' / '%'
    } else if (hash > 0.24) {
        col += vec3(0.06, 0.26, 0.35) * 0.78;
        glyph_idx = 11.0; // 'o'
    } else {
        glyph_idx = mod(char_id.x + char_id.y, 2.0) < 0.5 ? 1.0 : 4.0; // '.' / '-'
    }

    float trim = smoothstep(0.075, 0.052, edge_dist) * (1.0 - edge_beam);
    col = mix(col, vec3(0.024, 0.042, 0.060), edge_beam * 0.85);
    col += vec3(0.0, 0.76, 0.98) * trim * 0.82;
    if (edge_beam > 0.4) {
        glyph_idx = 20.0; // '#'
    } else if (trim > 0.3) {
        glyph_idx = 19.0; // '='
    }

    float g_mask = ascii_glyph(glyph_idx, char_uv);
    float d = length(v_world_pos - u_cam_pos);
    float dist_fade = smoothstep(32.0, 72.0, d);
    vec3 ascii_col = mix(col * 0.22, col * 1.28, g_mask);
    col = mix(ascii_col, col * 0.75, dist_fade * 0.65);

    float fog_f = 1.0 - exp(-pow(d * 0.0165, 1.35));
    col = mix(col, u_fog_color, clamp(fog_f, 0.0, 0.92));
    gl_FragColor = vec4(col, 1.0);
}
"""

_MEGA_ASCII_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
attribute vec4 p3d_Vertex;
attribute vec3 p3d_Normal;
attribute vec4 p3d_Color;
varying vec3 v_world_pos;
varying vec3 v_world_n;
varying vec4 v_color;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_world_pos = wp.xyz;
    v_world_n = normalize((p3d_ModelMatrix * vec4(p3d_Normal, 0.0)).xyz);
    v_color = p3d_Color;
}
"""

_MEGA_ASCII_FRAG = """#version 120
uniform vec3 u_cam_pos;
uniform vec3 u_fog_color;
uniform float u_is_neon;
varying vec3 v_world_pos;
varying vec3 v_world_n;
varying vec4 v_color;
""" + GLSL_ASCII_HELPER + """
void main() {
    vec2 uv_t = triplanar_ascii_uv(v_world_pos, v_world_n, 2.8);
    vec2 cid = floor(uv_t);
    vec2 cuv = fract(uv_t);

    float is_amber = step(0.70, v_color.r) * step(0.45, v_color.g) * step(v_color.b, 0.35);
    float is_bright_cyan = step(0.55, v_color.g) * step(0.65, v_color.b) * step(v_color.r, 0.40);
    float is_emissive = max(u_is_neon, max(is_amber, is_bright_cyan));

    vec3 base_col = v_color.rgb;
    float glyph_idx = 3.0; // ':'
    if (is_amber > 0.5) {
        glyph_idx = mod(cid.x + cid.y, 2.0) < 0.5 ? 21.0 : 22.0; // '/' / '\'
    } else if (is_emissive > 0.5) {
        float m = mod(cid.x, 4.0);
        glyph_idx = m < 0.5 ? 20.0 : (m < 2.5 ? 19.0 : 15.0); // '#' / '=' / '@'
    } else {
        vec3 N = normalize(v_world_n);
        vec3 L = normalize(vec3(0.42, 0.35, 0.84));
        float ndl = max(dot(N, L), 0.0);
        base_col = base_col * (0.58 + 0.58 * ndl);
        vec2 pm = mod(cid, 4.0);
        if (pm.x < 0.5 && pm.y < 0.5) {
            glyph_idx = 18.0; // '+'
        } else if (pm.y < 0.5) {
            glyph_idx = 17.0; // '-'
        } else if (pm.x < 0.5) {
            glyph_idx = 16.0; // '|'
        } else {
            glyph_idx = ndl > 0.55 ? 20.0 : (ndl > 0.25 ? 3.0 : 1.0);
        }
    }

    float g_mask = ascii_glyph(glyph_idx, cuv);
    float d = length(v_world_pos - u_cam_pos);
    float dist_fade = smoothstep(32.0, 72.0, d);
    vec3 ascii_col = mix(base_col * 0.22, base_col * 1.28, g_mask);
    vec3 col = mix(ascii_col, base_col * 0.78, dist_fade * 0.65);

    float fog_f = 1.0 - exp(-pow(d * 0.0155, 1.35));
    col = mix(col, u_fog_color, clamp(fog_f, 0.0, 0.90));
    gl_FragColor = vec4(col, v_color.a);
}
"""

_LIGHTNING_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelMatrix;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
attribute vec2 p3d_MultiTexCoord0;
varying vec4 v_color;
varying vec2 v_uv;
varying vec3 v_world_pos;

void main() {
    vec4 wp = p3d_ModelMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_color = p3d_Color;
    v_uv = p3d_MultiTexCoord0;
    v_world_pos = wp.xyz;
}
"""

_LIGHTNING_FRAG = """#version 120
uniform float u_time;
uniform vec3 u_cam_pos;
uniform vec3 u_fog_color;
varying vec4 v_color;
varying vec2 v_uv;
varying vec3 v_world_pos;
""" + GLSL_ASCII_HELPER + """
void main() {
    vec2 grid_uv = vec2(v_uv.x * 4.0, v_uv.y * 18.0);
    vec2 cid = floor(grid_uv);
    vec2 cuv = fract(grid_uv);
    float t_step = floor(u_time * 12.0 + cid.y * 0.7 + cid.x * 1.3);
    float rnd = fract(sin(dot(cid + vec2(t_step), vec2(12.9898, 78.233))) * 43758.5453);

    float core = exp(-abs(v_uv.x - 0.5) * 9.5);
    float aura = exp(-abs(v_uv.x - 0.5) * 3.0);
    float pulse = 0.78 + 0.22 * sin(u_time * 18.0 + v_uv.y * 12.0);

    float glyph_idx = 16.0; // '|'
    if (core > 0.38) {
        glyph_idx = rnd < 0.35 ? 34.0 : (rnd < 0.70 ? 32.0 : 15.0); // 'Z', '!', '@'
    } else {
        glyph_idx = rnd < 0.33 ? 21.0 : (rnd < 0.66 ? 22.0 : 9.0); // '/', '\', '*'
    }
    float g_mask = ascii_glyph(glyph_idx, cuv);

    vec3 col = mix(vec3(1.0, 0.58, 0.08), vec3(1.0, 0.96, 0.80), core) * (core * 1.55 + aura * 0.65) * pulse;
    col *= mix(0.25, 1.35, g_mask);
    float alpha = clamp((core * 0.96 + aura * 0.45) * pulse * mix(0.22, 1.0, g_mask), 0.0, 1.0);
    float d = length(v_world_pos - u_cam_pos);
    float fog_f = 1.0 - exp(-pow(d * 0.0145, 1.40));
    col = mix(col, u_fog_color * alpha, clamp(fog_f * 0.72, 0.0, 0.85));
    gl_FragColor = vec4(col, alpha);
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
""" + GLSL_ASCII_HELPER + """
void main() {
    // v_uv.y = 0 na borda externa do piso, 1 na borda interna
    vec2 grid_uv = vec2(v_uv.x * u_edge_len * 3.0, v_uv.y * 2.0);
    vec2 cuv = fract(grid_uv);
    float edge_dist = v_uv.y;
    float razor = exp(-edge_dist * 16.0);
    float feather = exp(-edge_dist * 4.5) * 0.45;
    float pulse = 0.85 + 0.15 * sin(v_uv.x * u_edge_len * 0.85 - u_time * 2.6);
    float energy = (razor * 1.25 + feather) * pulse;
    float glyph_idx = edge_dist < 0.45 ? 19.0 : (edge_dist < 0.75 ? 17.0 : 3.0); // '=' / '-' / ':'
    float g_mask = ascii_glyph(glyph_idx, cuv);
    vec3 col = mix(u_wall_color, vec3(0.55, 0.95, 1.0), razor * 0.78) * energy * mix(0.25, 1.25, g_mask);
    gl_FragColor = vec4(col, clamp(energy * mix(0.25, 1.0, g_mask), 0.0, 1.0));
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


def _criar_piso_celulas(nome: str, cells, width: int, height: int, cell_size: float = CELL_SIZE):
    """Piso plano em z=0 cobrindo SOMENTE as células de `cells` (runs horizontais por linha)."""
    from panda3d.core import (
        Geom,
        GeomNode,
        GeomTriangles,
        GeomVertexData,
        GeomVertexFormat,
        GeomVertexWriter,
        NodePath,
    )

    half_w = width * cell_size * 0.5
    half_h = height * cell_size * 0.5
    rows: dict[int, list[int]] = {}
    for gx, gy in cells:
        rows.setdefault(gy, []).append(gx)
    runs = []
    for gy in sorted(rows):
        xs = sorted(rows[gy])
        x0 = prev = xs[0]
        for gx in xs[1:]:
            if gx != prev + 1:
                runs.append((x0, prev, gy))
                x0 = gx
            prev = gx
        runs.append((x0, prev, gy))

    vdata = GeomVertexData(nome, GeomVertexFormat.getV3n3t2(), Geom.UHStatic)
    vdata.setNumRows(4 * len(runs))
    vw = GeomVertexWriter(vdata, "vertex")
    nw = GeomVertexWriter(vdata, "normal")
    tw = GeomVertexWriter(vdata, "texcoord")
    tris = GeomTriangles(Geom.UHStatic)
    tris.setIndexType(Geom.NTUint32)
    idx = 0
    for x0, x1, gy in runs:
        wx0, wy = grid_to_world(x0, gy, width, height, cell_size)
        wx1, _ = grid_to_world(x1, gy, width, height, cell_size)
        min_x, max_x = wx0 - 0.5 * cell_size, wx1 + 0.5 * cell_size
        min_y, max_y = wy - 0.5 * cell_size, wy + 0.5 * cell_size
        for vx, vy in ((min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)):
            vw.addData3(vx, vy, 0.0)
            nw.addData3(0.0, 0.0, 1.0)
            tw.addData2((vx + half_w) / (2 * half_w), (vy + half_h) / (2 * half_h))
        tris.addVertices(idx, idx + 1, idx + 2)
        tris.addVertices(idx, idx + 2, idx + 3)
        idx += 4
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    gnode = GeomNode(nome)
    gnode.addGeom(geom)
    return NodePath(gnode)


def _criar_textura_grade_procedural(size: int = 128):
    """Gera textura tileable ASCII com grade azul elétrica para fallback/`low`."""
    return build_ascii_grid_texture(size, FLOOR_COLOR, GRID_COLOR, WALL_COLOR)


def _criar_textura_flash_procedural(size: int = 96):
    """Gera anel luminoso radial em ASCII para pulsos de `flash()` no modo fallback/`low`."""
    return build_ascii_flash_texture(size)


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
        self._mega_root = None
        self._mega_metal_np = None
        self._mega_neon_np = None
        self._ceiling_np = None
        self._lightning_np = None
        self._skyline_np = None
        self._flash_slots: list[dict | None] = [None] * MAX_FLASHES
        self._bike_lights: list[tuple[float, float, float, float, float, float, float]] = []
        self._fallback_flash_nodes: list = []

        self._glsl_ok = self._detectar_glsl()
        self._use_glsl = bool(self._cfg.use_glsl and self._glsl_ok)
        self._ascii_atlas = make_ascii_atlas_texture()

        self._setup_background()
        self._setup_lights()
        self._setup_reflection()
        self._build_backdrop()
        self._build_floor()
        self._build_perimeter_edge()
        self._setup_bloom()
        self._setup_fallback_flashes()
        self._register_sync_task()

        # Mapa 2.0 features (obstacles, boost pads, portals)
        self._mapa2_obstacles_np = None
        self._mapa2_lightning_np = None
        self._mapa2_abyss_rim_np = None
        self._mapa2_boost_pads_np = None
        self._mapa2_portals_np = None
        if self.width == 200 and self.height == 140:
            self._build_mapa2_features()

        # Super poderes (totens flutuantes) e pool de balas
        self._powerup_root = None
        self._powerup_nodes: dict[tuple[int, int], tuple] = {}
        self._bullet_root = None
        self._bullet_pool: list = []
        self._build_powerups_and_bullets()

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
        from panda3d.core import Fog

        if hasattr(self.base, "setBackgroundColor"):
            self.base.setBackgroundColor(BG_COLOR[0], BG_COLOR[1], BG_COLOR[2], 1.0)
        render = getattr(self.base, "render", None)
        if render is not None:
            try:
                fog = Fog("arena_depth_fog")
                fog.setColor(BG_COLOR[0], BG_COLOR[1], BG_COLOR[2])
                fog.setExpDensity(0.0155)
                render.setFog(fog)
                self._has_fog = True
            except Exception as exc:
                log.debug("Aviso ao configurar fog atmosferico: %s", exc)
                self._has_fog = False

    def _setup_lights(self) -> None:
        from panda3d.core import AmbientLight, DirectionalLight

        # Iluminação cinematográfica TRON aprimorada (alto contraste e brilho nas carenagens)
        amb = AmbientLight("arena_ambient")
        amb.setColor((0.18, 0.24, 0.34, 1.0))
        amb_np = self.root.attachNewNode(amb)
        self.base.render.setLight(amb_np)
        self._lights.append(amb_np)

        d_main = DirectionalLight("arena_key_light")
        d_main.setColor((1.00, 1.00, 1.00, 1.0))
        d_main_np = self.root.attachNewNode(d_main)
        d_main_np.setHpr(38.0, -48.0, 0.0)
        self.base.render.setLight(d_main_np)
        self._lights.append(d_main_np)

        d_rim = DirectionalLight("arena_rim_light")
        d_rim.setColor((0.26, 0.78, 1.00, 1.0))
        d_rim_np = self.root.attachNewNode(d_rim)
        d_rim_np.setHpr(-142.0, -28.0, 0.0)
        self.base.render.setLight(d_rim_np)
        self._lights.append(d_rim_np)

        d_fill = DirectionalLight("arena_under_bounce")
        d_fill.setColor((0.14, 0.44, 0.88, 1.0))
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
        self._build_megastructure()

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
                lnp.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            self._star_layers.append(lnp)

        self._stars_np = stars_root

    def _build_megastructure(self) -> None:
        """Constrói megaestrutura sci-fi fechada: pilares monumentais, raios Tesla, teto e hangar."""
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            NodePath,
            Shader,
        )

        mega_root = self.root.attachNewNode("arena_megastructure")
        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5
        ceil_z = 8.6
        outer_x = max(half_w + 24.0, 44.0)
        outer_y = max(half_h + 24.0, 34.0)

        # Acumuladores geométricos para achatar tudo em pouquíssimos draw calls (flattenStrong)
        metal_v = GeomVertexData("mega_metal", GeomVertexFormat.getV3n3c4(), Geom.UHStatic)
        metal_vw = GeomVertexWriter(metal_v, "vertex")
        metal_nw = GeomVertexWriter(metal_v, "normal")
        metal_cw = GeomVertexWriter(metal_v, "color")
        metal_tris = GeomTriangles(Geom.UHStatic)
        metal_tris.setIndexType(Geom.NTUint32)
        m_idx = 0

        neon_v = GeomVertexData("mega_neon", GeomVertexFormat.getV3n3c4(), Geom.UHStatic)
        neon_vw = GeomVertexWriter(neon_v, "vertex")
        neon_nw = GeomVertexWriter(neon_v, "normal")
        neon_cw = GeomVertexWriter(neon_v, "color")
        neon_tris = GeomTriangles(Geom.UHStatic)
        neon_tris.setIndexType(Geom.NTUint32)
        n_idx = 0

        def add_metal_quad(p0, p1, p2, p3, col):
            nonlocal m_idx
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / mag, ny / mag, nz / mag
            for pt in (p0, p1, p2, p3):
                metal_vw.addData3(*pt)
                metal_nw.addData3(nx, ny, nz)
                metal_cw.addData4(*col)
            metal_tris.addVertices(m_idx, m_idx + 1, m_idx + 2)
            metal_tris.addVertices(m_idx, m_idx + 2, m_idx + 3)
            m_idx += 4

        def add_neon_quad(p0, p1, p2, p3, col):
            nonlocal n_idx
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / mag, ny / mag, nz / mag
            for pt in (p0, p1, p2, p3):
                neon_vw.addData3(*pt)
                neon_nw.addData3(nx, ny, nz)
                neon_cw.addData4(*col)
            neon_tris.addVertices(n_idx, n_idx + 1, n_idx + 2)
            neon_tris.addVertices(n_idx, n_idx + 2, n_idx + 3)
            n_idx += 4

        def add_oct_frustum(cx, cy, z0, z1, r0, r1, col, segs=8, neon=False):
            for k in range(segs):
                a0 = (math.tau * k) / segs + math.pi / segs
                a1 = (math.tau * (k + 1)) / segs + math.pi / segs
                c0, s0 = math.cos(a0), math.sin(a0)
                c1, s1 = math.cos(a1), math.sin(a1)
                p0 = (cx + c0 * r0, cy + s0 * r0, z0)
                p1 = (cx + c1 * r0, cy + s1 * r0, z0)
                p2 = (cx + c1 * r1, cy + s1 * r1, z1)
                p3 = (cx + c0 * r1, cy + s0 * r1, z1)
                if neon:
                    add_neon_quad(p0, p1, p2, p3, col)
                else:
                    add_metal_quad(p0, p1, p2, p3, col)

        def add_pylon(cx, cy, scale=1.0, tesla=False):
            dark_steel = (0.14, 0.21, 0.28, 1.0)
            mid_steel = (0.20, 0.29, 0.37, 1.0)
            cyan_bright = (0.04, 0.92, 1.00, 1.0)
            amber_hazard = (1.00, 0.74, 0.08, 1.0)
            rb = 1.75 * scale
            rs = 1.05 * scale
            rc = 2.45 * scale

            if tesla:
                # Coluna Tesla: pedestal inferior + eletrodo superior suspenso (raio no meio!)
                add_oct_frustum(cx, cy, -0.02, 0.45, rb * 1.15, rb * 0.95, dark_steel)
                add_oct_frustum(cx, cy, 0.06, 0.28, rb * 1.18, rb * 1.18, amber_hazard, neon=True)
                add_oct_frustum(cx, cy, 0.45, 1.15, rb * 0.95, rs * 0.95, mid_steel)
                add_oct_frustum(cx, cy, 1.06, 1.24, rs * 1.10, rs * 1.10, cyan_bright, neon=True)
                # Brilho dourado nos eletrodos
                add_oct_frustum(cx, cy, 1.24, 1.30, rs * 0.52, rs * 0.42, (1.0, 0.85, 0.35, 1.0), neon=True)
                # Eletrodo superior pendurado do teto
                add_oct_frustum(cx, cy, 5.70, 5.76, rs * 0.42, rs * 0.52, (1.0, 0.85, 0.35, 1.0), neon=True)
                add_oct_frustum(cx, cy, 5.75, 6.25, rs * 0.78, rs * 1.05, mid_steel)
                add_oct_frustum(cx, cy, 5.84, 6.02, rs * 0.98, rs * 0.98, cyan_bright, neon=True)
                add_oct_frustum(cx, cy, 6.25, ceil_z + 0.1, rs * 1.25, rc * 1.08, dark_steel)
                add_oct_frustum(cx, cy, 7.00, 7.30, rc * 0.92, rc * 0.92, cyan_bright, neon=True)
                return

            # Pilar monumental completo com base âmbar, colares ciano e capitel com coroa luminosa
            add_oct_frustum(cx, cy, -0.02, 0.42, rb * 1.12, rb * 0.96, dark_steel)
            for k in range(8):
                if k % 2 == 0:
                    a0 = (math.tau * k) / 8 + math.pi / 8
                    a1 = (math.tau * (k + 1)) / 8 + math.pi / 8
                    r_a = rb * 1.14
                    add_neon_quad(
                        (cx + math.cos(a0) * r_a, cy + math.sin(a0) * r_a, 0.06),
                        (cx + math.cos(a1) * r_a, cy + math.sin(a1) * r_a, 0.06),
                        (cx + math.cos(a1) * r_a, cy + math.sin(a1) * r_a, 0.30),
                        (cx + math.cos(a0) * r_a, cy + math.sin(a0) * r_a, 0.30),
                        amber_hazard,
                    )
            add_oct_frustum(cx, cy, 0.42, 0.72, rb * 0.96, rs * 1.05, mid_steel)
            add_oct_frustum(cx, cy, 0.68, 0.90, rs * 1.16, rs * 1.16, cyan_bright, neon=True)
            add_oct_frustum(cx, cy, 0.90, 3.30, rs, rs * 0.94, dark_steel)
            add_oct_frustum(cx, cy, 3.30, 3.88, rs * 1.18, rs * 1.38, mid_steel)
            add_oct_frustum(cx, cy, 3.50, 3.74, rs * 1.32, rs * 1.32, cyan_bright, neon=True)
            add_oct_frustum(cx, cy, 3.88, 6.00, rs * 0.96, rs * 1.05, dark_steel)
            add_oct_frustum(cx, cy, 6.00, 6.95, rs * 1.05, rc, mid_steel)
            add_oct_frustum(cx, cy, 6.60, 6.95, rc * 1.02, rc * 1.02, cyan_bright, neon=True)
            add_oct_frustum(cx, cy, 6.95, ceil_z + 0.1, rc, rc * 0.92, dark_steel)
            add_oct_frustum(cx, cy, ceil_z - 0.32, ceil_z - 0.14, rc * 1.12, rc * 1.12, cyan_bright, neon=True)

        # Distribui 2 anéis de pilares fora da pista jogável (6 colunas Tesla em linhas de visada)
        ring1_x = half_w + 8.5
        ring1_y = half_h + 7.5
        pillar_coords = [
            # Anel interno (próximo aos limites da arena, visível direto da chase-cam)
            (-ring1_x, -ring1_y, 0.95, False),
            (0.0, -ring1_y - 2.0, 0.95, True),
            (ring1_x, -ring1_y, 0.95, False),
            (ring1_x, 0.0, 1.05, True),
            (ring1_x, ring1_y, 1.00, False),
            (0.0, ring1_y + 2.0, 1.00, True),
            (-ring1_x, ring1_y, 0.95, False),
            (-ring1_x, 0.0, 1.05, True),
            (ring1_x * 0.52, -ring1_y - 1.0, 0.92, False),
            (-ring1_x * 0.52, -ring1_y - 1.0, 0.92, False),
            (ring1_x * 0.52, ring1_y + 1.0, 0.95, False),
            (-ring1_x * 0.52, ring1_y + 1.0, 0.95, False),
            # Anel externo profundo para paralaxe monumental
            (half_w + 20.0, -9.0, 1.25, False),
            (half_w + 20.0, 9.0, 1.25, True),
            (-half_w - 20.0, -9.0, 1.25, True),
            (-half_w - 20.0, 9.0, 1.25, False),
            (13.0, half_h + 18.0, 1.20, False),
            (-13.0, half_h + 18.0, 1.20, False),
            (13.0, -half_h - 18.0, 1.20, False),
            (-13.0, -half_h - 18.0, 1.20, False),
        ]

        tesla_centers: list[tuple[float, float]] = []
        for cx, cy, sc, _is_tesla in pillar_coords:
            add_pylon(cx, cy, scale=sc, tesla=True)
            tesla_centers.append((cx, cy))

        # Anteparas inclinadas do hangar + contrafortes inclinados com filetes neon diagonais e louvers
        wall_dark = (0.065, 0.11, 0.15, 1.0)
        buttress_col = (0.12, 0.19, 0.25, 1.0)
        wall_cyan = (0.04, 0.85, 1.00, 1.0)
        bulkheads = [
            ((-outer_x, -outer_y, -0.1), (outer_x, -outer_y, -0.1), (outer_x, -outer_y + 3.5, ceil_z), (-outer_x, -outer_y + 3.5, ceil_z)),
            ((outer_x, outer_y, -0.1), (-outer_x, outer_y, -0.1), (-outer_x, outer_y - 3.5, ceil_z), (outer_x, outer_y - 3.5, ceil_z)),
            ((outer_x, -outer_y, -0.1), (outer_x, outer_y, -0.1), (outer_x - 3.5, outer_y, ceil_z), (outer_x - 3.5, -outer_y, ceil_z)),
            ((-outer_x, outer_y, -0.1), (-outer_x, -outer_y, -0.1), (-outer_x + 3.5, -outer_y, ceil_z), (-outer_x + 3.5, outer_y, ceil_z)),
        ]
        for p0, p1, p2, p3 in bulkheads:
            add_metal_quad(p0, p1, p2, p3, wall_dark)
            # Contrafortes inclinados 3D ao longo de cada parede externa com filete neon fino
            for s_t in (0.14, 0.32, 0.50, 0.68, 0.86):
                b0 = tuple(p0[k] + (p1[k] - p0[k]) * (s_t - 0.022) for k in range(3))
                b1 = tuple(p0[k] + (p1[k] - p0[k]) * (s_t + 0.022) for k in range(3))
                t1 = tuple(p3[k] + (p2[k] - p3[k]) * (s_t + 0.022) for k in range(3))
                t0 = tuple(p3[k] + (p2[k] - p3[k]) * (s_t - 0.022) for k in range(3))
                fb0 = (b0[0] * 0.962, b0[1] * 0.962, b0[2])
                fb1 = (b1[0] * 0.962, b1[1] * 0.962, b1[2])
                ft1 = (t1[0] * 0.972, t1[1] * 0.972, t1[2])
                ft0 = (t0[0] * 0.972, t0[1] * 0.972, t0[2])
                add_metal_quad(fb0, fb1, ft1, ft0, buttress_col)
                # Abas laterais 3D do contraforte
                add_metal_quad(b0, fb0, ft0, t0, wall_dark)
                add_metal_quad(fb1, b1, t1, ft1, wall_dark)
                # Filete neon diagonal fino (~0.18m) na face frontal do contraforte
                nb0 = tuple(p0[k] + (p1[k] - p0[k]) * (s_t - 0.002) for k in range(3))
                nb1 = tuple(p0[k] + (p1[k] - p0[k]) * (s_t + 0.002) for k in range(3))
                nt1 = tuple(p3[k] + (p2[k] - p3[k]) * (s_t + 0.002) for k in range(3))
                nt0 = tuple(p3[k] + (p2[k] - p3[k]) * (s_t - 0.002) for k in range(3))
                add_neon_quad(
                    (nb0[0] * 0.960, nb0[1] * 0.960, nb0[2] + 0.25),
                    (nb1[0] * 0.960, nb1[1] * 0.960, nb1[2] + 0.25),
                    (nt1[0] * 0.970, nt1[1] * 0.970, nt1[2] - 0.25),
                    (nt0[0] * 0.970, nt0[1] * 0.970, nt0[2] - 0.25),
                    wall_cyan,
                )
            for t_z in (0.14, 0.22, 0.54):
                a0 = tuple(p0[k] + (p3[k] - p0[k]) * t_z for k in range(3))
                a1 = tuple(p1[k] + (p2[k] - p1[k]) * t_z for k in range(3))
                a2 = tuple(p1[k] + (p2[k] - p1[k]) * (t_z + 0.024) for k in range(3))
                a3 = tuple(p0[k] + (p3[k] - p0[k]) * (t_z + 0.024) for k in range(3))
                add_neon_quad(
                    (a0[0] * 0.994, a0[1] * 0.994, a0[2]),
                    (a1[0] * 0.994, a1[1] * 0.994, a1[2]),
                    (a2[0] * 0.994, a2[1] * 0.994, a2[2]),
                    (a3[0] * 0.994, a3[1] * 0.994, a3[2]),
                    wall_cyan,
                )

        # Vigas estruturais cruzadas (X e Y) no teto
        beam_col = (0.09, 0.14, 0.19, 1.0)
        for bx in range(-int(outer_x), int(outer_x) + 1, 18):
            add_metal_quad((bx - 0.55, -outer_y, ceil_z - 0.45), (bx + 0.55, -outer_y, ceil_z - 0.45), (bx + 0.55, outer_y, ceil_z - 0.45), (bx - 0.55, outer_y, ceil_z - 0.45), beam_col)
            add_neon_quad((bx - 0.08, -outer_y, ceil_z - 0.48), (bx + 0.08, -outer_y, ceil_z - 0.48), (bx + 0.08, outer_y, ceil_z - 0.48), (bx - 0.08, outer_y, ceil_z - 0.48), (0.04, 0.80, 1.00, 1.0))
        for by in range(-int(outer_y), int(outer_y) + 1, 18):
            add_metal_quad((-outer_x, by - 0.55, ceil_z - 0.45), (outer_x, by - 0.55, ceil_z - 0.45), (outer_x, by + 0.55, ceil_z - 0.45), (-outer_x, by + 0.55, ceil_z - 0.45), beam_col)
            add_neon_quad((-outer_x, by - 0.08, ceil_z - 0.48), (outer_x, by - 0.08, ceil_z - 0.48), (outer_x, by + 0.08, ceil_z - 0.48), (-outer_x, by + 0.08, ceil_z - 0.48), (0.04, 0.80, 1.00, 1.0))

        # Finaliza malhas metálica e neon com flattenStrong
        g_metal = Geom(metal_v)
        g_metal.addPrimitive(metal_tris)
        gn_metal = GeomNode("mega_metal_node")
        gn_metal.addGeom(g_metal)
        metal_np = mega_root.attachNewNode(gn_metal)
        metal_np.setTwoSided(True)
        metal_np.flattenStrong()

        g_neon = Geom(neon_v)
        g_neon.addPrimitive(neon_tris)
        gn_neon = GeomNode("mega_neon_node")
        gn_neon.addGeom(g_neon)
        neon_np = mega_root.attachNewNode(gn_neon)
        neon_np.setLightOff()
        neon_np.setTwoSided(True)
        neon_np.flattenStrong()

        if self._use_glsl:
            sh_mega = Shader.make(Shader.SL_GLSL, _MEGA_ASCII_VERT, _MEGA_ASCII_FRAG)
            if sh_mega is not None:
                metal_np.setShader(sh_mega)
                metal_np.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                metal_np.setShaderInput("u_fog_color", BG_COLOR)
                metal_np.setShaderInput("u_is_neon", 0.0)
                metal_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)
                neon_np.setShader(sh_mega)
                neon_np.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                neon_np.setShaderInput("u_fog_color", BG_COLOR)
                neon_np.setShaderInput("u_is_neon", 1.0)
                neon_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)
        self._mega_metal_np = metal_np
        self._mega_neon_np = neon_np

        # Teto coffered com painéis skylight ciano + grades perfuradas
        ceil_np = _criar_quad_xy("mega_ceiling", -outer_x, outer_x, -outer_y, outer_y, z=ceil_z)
        ceil_np.reparentTo(mega_root)
        ceil_np.setTwoSided(True)
        ceil_np.setLightOff()
        if self._use_glsl:
            sh_ceil = Shader.make(Shader.SL_GLSL, _CEILING_VERT, _CEILING_FRAG)
            if sh_ceil is not None:
                ceil_np.setShader(sh_ceil)
                ceil_np.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                ceil_np.setShaderInput("u_fog_color", BG_COLOR)
                ceil_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)
        else:
            ceil_np.setColor(0.04, 0.08, 0.12, 1.0)
        self._ceiling_np = ceil_np

        # Raios elétricos dourados verticais nas colunas Tesla (cross-planes visíveis de qualquer ângulo)
        if tesla_centers:
            lv = GeomVertexData("mega_lightning", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
            lvw = GeomVertexWriter(lv, "vertex")
            lcw = GeomVertexWriter(lv, "color")
            ltw = GeomVertexWriter(lv, "texcoord")
            ltris = GeomTriangles(Geom.UHStatic)
            l_idx = 0
            rng_l = random.Random(7701)
            segs_z = 22
            z_bot, z_top = 1.24, 5.74
            for tx, ty in tesla_centers:
                for plane_ang in (0.0, math.pi * 0.5):
                    px_u, py_u = math.cos(plane_ang), math.sin(plane_ang)
                    pts_c = []
                    for sz in range(segs_z + 1):
                        t = sz / float(segs_z)
                        z = z_bot + (z_top - z_bot) * t
                        amp = 0.34 * math.sin(t * math.pi)
                        jitter = rng_l.uniform(-amp, amp) if 0 < sz < segs_z else 0.0
                        pts_c.append((tx + px_u * jitter, ty + py_u * jitter, z, t))
                    w_bolt = 0.62
                    for sz in range(segs_z):
                        x0, y0, z0, t0 = pts_c[sz]
                        x1, y1, z1, t1 = pts_c[sz + 1]
                        quad = (
                            ((x0 - px_u * w_bolt, y0 - py_u * w_bolt, z0), (0.0, t0)),
                            ((x0 + px_u * w_bolt, y0 + py_u * w_bolt, z0), (1.0, t0)),
                            ((x1 + px_u * w_bolt, y1 + py_u * w_bolt, z1), (1.0, t1)),
                            ((x1 - px_u * w_bolt, y1 - py_u * w_bolt, z1), (0.0, t1)),
                        )
                        for pt, uv in quad:
                            lvw.addData3(*pt)
                            lcw.addData4(1.0, 0.78, 0.20, 0.92)
                            ltw.addData2(*uv)
                        ltris.addVertices(l_idx, l_idx + 1, l_idx + 2)
                        ltris.addVertices(l_idx, l_idx + 2, l_idx + 3)
                        l_idx += 4

            lg = Geom(lv)
            lg.addPrimitive(ltris)
            lgn = GeomNode("mega_lightning_node")
            lgn.addGeom(lg)
            lnp = mega_root.attachNewNode(lgn)
            lnp.setLightOff()
            lnp.setTwoSided(True)
            lnp.setDepthWrite(False)
            lnp.setBin("transparent", 14)
            lnp.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.M_add,
                    ColorBlendAttrib.O_incoming_alpha,
                    ColorBlendAttrib.O_one,
                )
            )
            if self._use_glsl:
                sh_lt = Shader.make(Shader.SL_GLSL, _LIGHTNING_VERT, _LIGHTNING_FRAG)
                if sh_lt is not None:
                    lnp.setShader(sh_lt)
                    lnp.setShaderInput("u_time", 0.0)
                    lnp.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                    lnp.setShaderInput("u_fog_color", BG_COLOR)
                    lnp.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            self._lightning_np = lnp

        self._mega_root = mega_root

    def _build_floor(self) -> None:
        from panda3d.core import LVecBase4f, Mat4, PTA_LVecBase4f, Shader

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5

        # Piso espelhado único contínuo em toda a extensão da arena
        floor_np = _criar_quad_xy("arena_floor", -half_w, half_w, -half_h, half_h, z=0.0)
        floor_np.reparentTo(self.root)
        floor_np.setLightOff()
        floor_np.hide(self.refl_mask)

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
                floor_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)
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
                enp.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            else:
                enp.setColor(WALL_COLOR[0], WALL_COLOR[1], WALL_COLOR[2], 0.32)

            self._wall_nodes.append(enp)

    def _setup_fallback_flashes(self) -> None:
        if self._use_glsl:
            return
        from panda3d.core import CardMaker, ColorBlendAttrib, TransparencyAttrib

        tex = _criar_textura_flash_procedural(128)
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

    def _build_mapa2_features(self) -> None:
        """Constrói os elementos visuais do Mapa 2.2: pilares internos 1:1 com colisão, boost pads, portais.
        
        Os pilares são renderizados EXATAMENTE nas posições dos obstáculos internos de game_logic.py
        (obstáculos que estão DENTRO da área jogável = ilhas + pontes).
        Alinhamento 1:1: passar do lado não morre; bater no pilar morre.
        """
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            NodePath,
            Shader,
            TransparencyAttrib,
        )

        # Usa os mesmos geradores determinísticos da lógica do jogo
        from common.game_logic import (
            gerar_obstaculos_mapa2,
            gerar_boost_pads_mapa2,
            gerar_portais_mapa2,
        )

        obstacles = gerar_obstaculos_mapa2(self.width, self.height)
        boost_pads = gerar_boost_pads_mapa2(self.width, self.height)
        portals = gerar_portais_mapa2(self.width, self.height)

        # Pilares internos 1:1 com a colisão
        pilares_internos = obstacles

        half_w = self.width * CELL_SIZE * 0.5
        half_h = self.height * CELL_SIZE * 0.5

        # --- OBSTÁCULOS: Pilares monumentais 3D nas posições EXATAS da colisão ---
        obs_root = self.root.attachNewNode("mapa2_obstacles")
        obs_v = GeomVertexData("mapa2_obs", GeomVertexFormat.getV3n3c4(), Geom.UHStatic)
        obs_vw = GeomVertexWriter(obs_v, "vertex")
        obs_nw = GeomVertexWriter(obs_v, "normal")
        obs_cw = GeomVertexWriter(obs_v, "color")
        obs_tris = GeomTriangles(Geom.UHStatic)
        obs_tris.setIndexType(Geom.NTUint32)
        o_idx = 0

        def add_obs_quad(p0, p1, p2, p3, col):
            nonlocal o_idx
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / mag, ny / mag, nz / mag
            for pt in (p0, p1, p2, p3):
                obs_vw.addData3(*pt)
                obs_nw.addData3(nx, ny, nz)
                obs_cw.addData4(*col)
            obs_tris.addVertices(o_idx, o_idx + 1, o_idx + 2)
            obs_tris.addVertices(o_idx, o_idx + 2, o_idx + 3)
            o_idx += 4

        def add_oct_pillar(cx, cy, z0, z1, r, col):
            segs = 8
            for k in range(segs):
                a0 = (math.tau * k) / segs + math.pi / segs
                a1 = (math.tau * (k + 1)) / segs + math.pi / segs
                c0, s0 = math.cos(a0), math.sin(a0)
                c1, s1 = math.cos(a1), math.sin(a1)
                p0 = (cx + c0 * r, cy + s0 * r, z0)
                p1 = (cx + c1 * r, cy + s1 * r, z0)
                p2 = (cx + c1 * r, cy + s1 * r, z1)
                p3 = (cx + c0 * r, cy + s0 * r, z1)
                add_obs_quad(p0, p1, p2, p3, col)

        # Cor dos pilares: Colunas Tesla TRON (aço escuro + âmbar + ciano brilhante)
        dark_steel = (0.14, 0.21, 0.28, 1.0)
        mid_steel = (0.20, 0.29, 0.37, 1.0)
        amber_accent = (1.00, 0.74, 0.08, 1.0)
        cyan_glow = (0.04, 0.92, 1.00, 1.0)
        gold_electrode = (1.0, 0.85, 0.35, 1.0)

        def add_oct_frustum(cx, cy, z0, z1, r0, r1, col, segs=8):
            for k in range(segs):
                a0 = (math.tau * k) / segs + math.pi / segs
                a1 = (math.tau * (k + 1)) / segs + math.pi / segs
                c0, s0 = math.cos(a0), math.sin(a0)
                c1, s1 = math.cos(a1), math.sin(a1)
                add_obs_quad(
                    (cx + c0 * r0, cy + s0 * r0, z0),
                    (cx + c1 * r0, cy + s1 * r0, z0),
                    (cx + c1 * r1, cy + s1 * r1, z1),
                    (cx + c0 * r1, cy + s0 * r1, z1),
                    col,
                )

        # Agrupa células de pilares em componentes conexos (1:1 com a colisão)
        visited_obs = set()
        mapa2_tesla_centers: list[tuple[float, float]] = []
        ceil_z = 8.4
        for start_cell in sorted(pilares_internos):
            if start_cell in visited_obs:
                continue
            comp = []
            stack = [start_cell]
            visited_obs.add(start_cell)
            while stack:
                gx, gy = stack.pop()
                comp.append((gx, gy))
                for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nb = (gx + ddx, gy + ddy)
                    if nb in pilares_internos and nb not in visited_obs:
                        visited_obs.add(nb)
                        stack.append(nb)

            min_gx = min(c[0] for c in comp)
            max_gx = max(c[0] for c in comp)
            min_gy = min(c[1] for c in comp)
            max_gy = max(c[1] for c in comp)
            cx, cy = self.grid_to_world((min_gx + max_gx) * 0.5, (min_gy + max_gy) * 0.5)
            r_eff = max(0.5 * (max_gx - min_gx + 1), 0.5 * (max_gy - min_gy + 1)) * CELL_SIZE
            rb = max(1.15, r_eff * 0.92)
            rs = max(0.75, rb * 0.62)
            rc = max(1.50, rb * 1.28)

            # Coluna Tesla completa (idêntica às colunas Tesla da megaestrutura)
            add_oct_frustum(cx, cy, -0.02, 0.45, rb * 1.15, rb * 0.95, dark_steel)
            add_oct_frustum(cx, cy, 0.06, 0.28, rb * 1.18, rb * 1.18, amber_accent)
            add_oct_frustum(cx, cy, 0.45, 1.15, rb * 0.95, rs * 0.95, mid_steel)
            add_oct_frustum(cx, cy, 1.06, 1.24, rs * 1.10, rs * 1.10, cyan_glow)
            add_oct_frustum(cx, cy, 1.24, 1.30, rs * 0.52, rs * 0.42, gold_electrode)
            # Eletrodo superior pendurado do teto
            add_oct_frustum(cx, cy, 5.70, 5.76, rs * 0.42, rs * 0.52, gold_electrode)
            add_oct_frustum(cx, cy, 5.75, 6.25, rs * 0.78, rs * 1.05, mid_steel)
            add_oct_frustum(cx, cy, 5.84, 6.02, rs * 0.98, rs * 0.98, cyan_glow)
            add_oct_frustum(cx, cy, 6.25, ceil_z + 0.1, rs * 1.25, rc * 1.08, dark_steel)
            add_oct_frustum(cx, cy, 7.00, 7.30, rc * 0.92, rc * 0.92, cyan_glow)
            mapa2_tesla_centers.append((cx, cy))

        g_obs = Geom(obs_v)
        g_obs.addPrimitive(obs_tris)
        gn_obs = GeomNode("mapa2_obs_node")
        gn_obs.addGeom(g_obs)
        self._mapa2_obstacles_np = obs_root.attachNewNode(gn_obs)
        self._mapa2_obstacles_np.setTwoSided(True)
        self._mapa2_obstacles_np.flattenStrong()
        if self._use_glsl:
            sh_obs = Shader.make(Shader.SL_GLSL, _MEGA_ASCII_VERT, _MEGA_ASCII_FRAG)
            if sh_obs is not None:
                self._mapa2_obstacles_np.setShader(sh_obs)
                self._mapa2_obstacles_np.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                self._mapa2_obstacles_np.setShaderInput("u_fog_color", BG_COLOR)
                self._mapa2_obstacles_np.setShaderInput("u_is_neon", 0.0)
                self._mapa2_obstacles_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)

        # Raios elétricos dourados nos pilares internos Tesla
        if mapa2_tesla_centers:
            lv = GeomVertexData("mapa2_lightning", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
            lvw = GeomVertexWriter(lv, "vertex")
            lcw = GeomVertexWriter(lv, "color")
            ltw = GeomVertexWriter(lv, "texcoord")
            ltris = GeomTriangles(Geom.UHStatic)
            l_idx = 0
            rng_l = random.Random(8801)
            segs_z = 18
            z_bot, z_top = 1.24, 5.74
            for tx, ty in mapa2_tesla_centers:
                for plane_ang in (0.0, math.pi * 0.5):
                    px_u, py_u = math.cos(plane_ang), math.sin(plane_ang)
                    pts_c = []
                    for sz in range(segs_z + 1):
                        t = sz / float(segs_z)
                        z = z_bot + (z_top - z_bot) * t
                        amp = 0.30 * math.sin(t * math.pi)
                        jitter = rng_l.uniform(-amp, amp) if 0 < sz < segs_z else 0.0
                        pts_c.append((tx + px_u * jitter, ty + py_u * jitter, z, t))
                    w_bolt = 0.56
                    for sz in range(segs_z):
                        x0, y0, z0, t0 = pts_c[sz]
                        x1, y1, z1, t1 = pts_c[sz + 1]
                        quad = (
                            ((x0 - px_u * w_bolt, y0 - py_u * w_bolt, z0), (0.0, t0)),
                            ((x0 + px_u * w_bolt, y0 + py_u * w_bolt, z0), (1.0, t0)),
                            ((x1 + px_u * w_bolt, y1 + py_u * w_bolt, z1), (1.0, t1)),
                            ((x1 - px_u * w_bolt, y1 - py_u * w_bolt, z1), (0.0, t1)),
                        )
                        for pt, uv in quad:
                            lvw.addData3(*pt)
                            lcw.addData4(1.0, 0.78, 0.20, 0.92)
                            ltw.addData2(*uv)
                        ltris.addVertices(l_idx, l_idx + 1, l_idx + 2)
                        ltris.addVertices(l_idx, l_idx + 2, l_idx + 3)
                        l_idx += 4

            lg = Geom(lv)
            lg.addPrimitive(ltris)
            lgn = GeomNode("mapa2_lightning_node")
            lgn.addGeom(lg)
            lnp = obs_root.attachNewNode(lgn)
            lnp.setLightOff()
            lnp.setTwoSided(True)
            lnp.setDepthWrite(False)
            lnp.setBin("transparent", 14)
            lnp.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.M_add,
                    ColorBlendAttrib.O_incoming_alpha,
                    ColorBlendAttrib.O_one,
                )
            )
            if self._use_glsl:
                sh_lt = Shader.make(Shader.SL_GLSL, _LIGHTNING_VERT, _LIGHTNING_FRAG)
                if sh_lt is not None:
                    lnp.setShader(sh_lt)
                    lnp.setShaderInput("u_time", 0.0)
                    lnp.setShaderInput("u_cam_pos", (0.0, -10.0, 2.0))
                    lnp.setShaderInput("u_fog_color", BG_COLOR)
                    lnp.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            self._mapa2_lightning_np = lnp

        # --- BOOST PADS: Áreas 3x3 brilhantes no piso com shader emissivo ---
        boost_root = self.root.attachNewNode("mapa2_boost_pads")
        boost_pads_np_list = []

        # Shader para boost pads (emissivo pulsante)
        boost_vert = """#version 120
        uniform mat4 p3d_ModelViewProjectionMatrix;
        uniform mat4 p3d_ModelMatrix;
        attribute vec4 p3d_Vertex;
        attribute vec4 p3d_Color;
        attribute vec2 p3d_MultiTexCoord0;
        varying vec4 v_color;
        varying vec2 v_uv;
        varying vec2 v_world_xy;
        void main() {
            vec4 wp = p3d_ModelMatrix * p3d_Vertex;
            gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
            v_color = p3d_Color;
            v_uv = p3d_MultiTexCoord0;
            v_world_xy = wp.xy;
        }
        """

        boost_frag = """#version 120
        uniform float u_time;
        uniform vec3 u_boost_color;
        varying vec4 v_color;
        varying vec2 v_uv;
        varying vec2 v_world_xy;
        """ + GLSL_ASCII_HELPER + """
        void main() {
            vec2 grid_uv = v_uv * 6.0;
            vec2 cid = floor(grid_uv);
            vec2 cuv = fract(grid_uv);
            float pulse = 0.6 + 0.4 * sin(u_time * 6.0 + v_world_xy.x * 0.5 + v_world_xy.y * 0.5);
            float dist = length((v_uv - 0.5) * 3.0);
            float falloff = smoothstep(1.8, 0.2, dist);
            float anim = floor(mod(cid.y - u_time * 6.0, 4.0));
            float glyph_idx = anim < 1.0 ? 28.0 : (anim < 2.0 ? 27.0 : (anim < 3.0 ? 20.0 : 9.0)); // '^', '>', '#', '*'
            float g_mask = ascii_glyph(glyph_idx, cuv);
            vec3 col = u_boost_color * pulse * falloff * mix(0.25, 1.35, g_mask);
            float alpha = 0.48 * pulse * falloff * mix(0.30, 1.0, g_mask);
            gl_FragColor = vec4(col, alpha);
        }
        """

        boost_shader = None
        if self._use_glsl:
            boost_shader = Shader.make(Shader.SL_GLSL, boost_vert, boost_frag)

        for bx, by in boost_pads:
            wx, wy = self.grid_to_world(bx, by)
            pad_np = boost_root.attachNewNode(f"boost_pad_{bx}_{by}")
            # Cria quad 3x3 células centrado no pad
            cell_size = CELL_SIZE
            half_extent = 1.5 * cell_size
            vdata = GeomVertexData(f"boost_{bx}_{by}", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
            vdata.setNumRows(4)
            vw = GeomVertexWriter(vdata, "vertex")
            cw = GeomVertexWriter(vdata, "color")
            tw = GeomVertexWriter(vdata, "texcoord")
            # Cor base do boost (ciano brilhante)
            boost_color = (0.0, 0.95, 1.0, 1.0)
            corners = [
                ((wx - half_extent, wy - half_extent, 0.006), (0.0, 0.0)),
                ((wx + half_extent, wy - half_extent, 0.006), (1.0, 0.0)),
                ((wx + half_extent, wy + half_extent, 0.006), (1.0, 1.0)),
                ((wx - half_extent, wy + half_extent, 0.006), (0.0, 1.0)),
            ]
            for pt, uv in corners:
                vw.addData3(*pt)
                cw.addData4(*boost_color)
                tw.addData2(*uv)
            tris = GeomTriangles(Geom.UHStatic)
            tris.addVertices(0, 1, 2)
            tris.addVertices(0, 2, 3)
            geom = Geom(vdata)
            geom.addPrimitive(tris)
            gnode = GeomNode(f"boost_geom_{bx}_{by}")
            gnode.addGeom(geom)
            pad_geom_np = pad_np.attachNewNode(gnode)
            pad_geom_np.setTransparency(TransparencyAttrib.M_alpha)
            pad_geom_np.setDepthWrite(False)
            pad_geom_np.setBin("transparent", 8)
            pad_geom_np.setLightOff()
            pad_geom_np.hide(self.refl_mask)
            if boost_shader is not None:
                pad_geom_np.setShader(boost_shader)
                pad_geom_np.setShaderInput("u_boost_color", (0.0, 0.95, 1.0))
                pad_geom_np.setShaderInput("u_time", 0.0)
                pad_geom_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            boost_pads_np_list.append(pad_np)

        self._mapa2_boost_pads_np = boost_root
        self._mapa2_boost_shader = boost_shader

        # --- PORTAIS: Pares de gates neon com VFX ---
        portal_root = self.root.attachNewNode("mapa2_portals")

        portal_vert = """#version 120
        uniform mat4 p3d_ModelViewProjectionMatrix;
        uniform mat4 p3d_ModelMatrix;
        attribute vec4 p3d_Vertex;
        attribute vec4 p3d_Color;
        attribute vec2 p3d_MultiTexCoord0;
        varying vec4 v_color;
        varying vec2 v_uv;
        varying vec3 v_world_pos;
        void main() {
            vec4 wp = p3d_ModelMatrix * p3d_Vertex;
            gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
            v_color = p3d_Color;
            v_uv = p3d_MultiTexCoord0;
            v_world_pos = wp.xyz;
        }
        """

        portal_frag = """#version 120
        uniform float u_time;
        uniform vec3 u_portal_color_a;
        uniform vec3 u_portal_color_b;
        uniform float u_portal_phase;  // 0.0 ou 1.0 para distinguir pares
        varying vec4 v_color;
        varying vec2 v_uv;
        varying vec3 v_world_pos;
        """ + GLSL_ASCII_HELPER + """
        void main() {
            vec2 grid_uv = vec2(v_uv.x * 12.0, v_uv.y * 16.0);
            vec2 cid = floor(grid_uv);
            vec2 cuv = fract(grid_uv);
            float h = v_uv.y;
            float ring = exp(-pow((h - 0.5) / 0.15, 2.0));
            float swirl = sin(v_uv.x * 12.0 - u_time * 8.0 + h * 20.0) * 0.15;
            float pulse = 0.7 + 0.3 * sin(u_time * 4.0 + u_portal_phase * 3.14);
            float cyc = floor(mod(cid.x + cid.y - u_time * 8.0, 5.0));
            float glyph_idx = cyc < 1.0 ? 15.0 : (cyc < 2.0 ? 30.0 : (cyc < 3.0 ? 31.0 : (cyc < 4.0 ? 35.0 : 9.0))); // '@','O','0','S','*'
            float g_mask = ascii_glyph(glyph_idx, cuv);
            vec3 base = mix(u_portal_color_a, u_portal_color_b, h);
            vec3 col = base * (ring * 2.0 + swirl + 0.5) * pulse * mix(0.24, 1.32, g_mask);
            float alpha = clamp((ring * 1.5 + 0.3) * pulse * mix(0.25, 1.0, g_mask), 0.0, 0.85);
            gl_FragColor = vec4(col, alpha);
        }
        """

        portal_shader = None
        if self._use_glsl:
            portal_shader = Shader.make(Shader.SL_GLSL, portal_vert, portal_frag)

        # Processa portais em pares (evita duplicatas)
        processed = set()
        pair_idx = 0
        for (px, py), (tx, ty) in sorted(portals.items()):
            if (px, py) in processed or (tx, ty) in processed:
                continue
            processed.add((px, py))
            processed.add((tx, ty))

            p1_wx, p1_wy = self.grid_to_world(px, py)
            p2_wx, p2_wy = self.grid_to_world(tx, ty)

            # Cores do par (cada par tem identidade visual única)
            pair_colors = [
                ((0.0, 0.9, 1.0), (1.0, 0.3, 0.8)),   # Ciano-Magenta
                ((0.2, 1.0, 0.1), (1.0, 0.7, 0.0)),   # Verde-Amarelo
                ((1.0, 0.2, 0.6), (0.0, 0.8, 1.0)),   # Rosa-Ciano
                ((1.0, 0.5, 0.0), (0.5, 0.0, 1.0)),   # Laranja-Roxo
            ]
            col_a, col_b = pair_colors[pair_idx % len(pair_colors)]
            pair_idx += 1

            for (gx, gy, wx, wy, col_main, col_accent, phase) in [
                (px, py, p1_wx, p1_wy, col_a, col_b, 0.0),
                (tx, ty, p2_wx, p2_wy, col_b, col_a, 1.0),
            ]:
                portal_np = portal_root.attachNewNode(f"portal_{gx}_{gy}")
                # Anel vertical (gate) - 2 planos cruzados para visibilidade 360°
                ring_h = 3.0
                ring_w = 1.8 * CELL_SIZE
                ring_z = 0.0

                for plane_ang in (0.0, math.pi * 0.5):
                    px_u, py_u = math.cos(plane_ang), math.sin(plane_ang)
                    vdata = GeomVertexData(f"portal_ring_{gx}_{gy}_{plane_ang}", GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
                    vdata.setNumRows(4)
                    vw = GeomVertexWriter(vdata, "vertex")
                    cw = GeomVertexWriter(vdata, "color")
                    tw = GeomVertexWriter(vdata, "texcoord")
                    # Quad vertical centrado no portal
                    corners = [
                        (wx - px_u * ring_w, wy - py_u * ring_w, ring_z),
                        (wx + px_u * ring_w, wy + py_u * ring_w, ring_z),
                        (wx + px_u * ring_w, wy + py_u * ring_w, ring_z + ring_h),
                        (wx - px_u * ring_w, wy - py_u * ring_w, ring_z + ring_h),
                    ]
                    for i, (vx, vy, vz) in enumerate(corners):
                        vw.addData3(vx, vy, vz)
                        cw.addData4(*col_main, 1.0)
                        tw.addData2(i % 2, i // 2)
                    tris = GeomTriangles(Geom.UHStatic)
                    tris.addVertices(0, 1, 2)
                    tris.addVertices(0, 2, 3)
                    geom = Geom(vdata)
                    geom.addPrimitive(tris)
                    gnode = GeomNode(f"portal_ring_geom")
                    gnode.addGeom(geom)
                    ring_geom_np = portal_np.attachNewNode(gnode)
                    ring_geom_np.setTransparency(TransparencyAttrib.M_alpha)
                    ring_geom_np.setDepthWrite(False)
                    ring_geom_np.setBin("transparent", 12)
                    ring_geom_np.setLightOff()
                    ring_geom_np.setTwoSided(True)
                    ring_geom_np.hide(self.refl_mask)
                    if portal_shader is not None:
                        ring_geom_np.setShader(portal_shader)
                        ring_geom_np.setShaderInput("u_portal_color_a", col_main)
                        ring_geom_np.setShaderInput("u_portal_color_b", col_accent)
                        ring_geom_np.setShaderInput("u_portal_phase", phase)
                        ring_geom_np.setShaderInput("u_time", 0.0)
                        ring_geom_np.setShaderInput("u_ascii_atlas", self._ascii_atlas)

                # Partículas orbitais ao redor do portal (fallback sem shader)
                if not self._use_glsl:
                    from panda3d.core import ColorBlendAttrib
                    part_v = GeomVertexData(f"portal_parts_{gx}_{gy}", GeomVertexFormat.getV3c4(), Geom.UHStatic)
                    part_vw = GeomVertexWriter(part_v, "vertex")
                    part_cw = GeomVertexWriter(part_v, "color")
                    part_tris = GeomTriangles(Geom.UHStatic)
                    p_idx = 0
                    for i in range(12):
                        ang = (math.tau * i) / 12
                        r = ring_w * 1.1
                        x = wx + math.cos(ang) * r
                        y = wy + math.sin(ang) * r
                        z = ring_h * 0.5
                        # Quadrado pequeno
                        s = 0.25
                        part_vw.addData3(x - s, y - s, z)
                        part_vw.addData3(x + s, y - s, z)
                        part_vw.addData3(x + s, y + s, z)
                        part_vw.addData3(x - s, y + s, z)
                        for _ in range(4):
                            part_cw.addData4(*col_main, 0.7)
                        part_tris.addVertices(p_idx, p_idx + 1, p_idx + 2)
                        part_tris.addVertices(p_idx, p_idx + 2, p_idx + 3)
                        p_idx += 4
                    part_geom = Geom(part_v)
                    part_geom.addPrimitive(part_tris)
                    part_gn = GeomNode(f"portal_parts")
                    part_gn.addGeom(part_geom)
                    part_np = portal_np.attachNewNode(part_gn)
                    part_np.setTransparency(TransparencyAttrib.M_alpha)
                    part_np.setDepthWrite(False)
                    part_np.setBin("transparent", 12)
                    part_np.setLightOff()
                    part_np.setAttrib(ColorBlendAttrib.make(
                        ColorBlendAttrib.M_add, ColorBlendAttrib.O_incoming_alpha, ColorBlendAttrib.O_one
                    ))
                    part_np.hide(self.refl_mask)

        self._mapa2_portals_np = portal_root
        self._mapa2_portal_shader = portal_shader

    def _build_powerups_and_bullets(self) -> None:
        """Constroi totens 3D dos super poderes e pool pré-alocado de balas."""
        from panda3d.core import (
            ColorBlendAttrib,
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            TransparencyAttrib,
        )

        def _make_octahedron(nome: str, rad: float, hz: float) -> Geom:
            vd = GeomVertexData(nome, GeomVertexFormat.getV3c4(), Geom.UHStatic)
            vw = GeomVertexWriter(vd, "vertex")
            cw = GeomVertexWriter(vd, "color")
            verts = [
                (0.0, 0.0, hz),
                (rad, 0.0, 0.0),
                (0.0, rad, 0.0),
                (-rad, 0.0, 0.0),
                (0.0, -rad, 0.0),
                (0.0, 0.0, -hz),
            ]
            for idx, v in enumerate(verts):
                vw.addData3(*v)
                cw.addData4(1.0, 1.0, 1.0, 0.92 if idx in (0, 5) else 0.78)
            tris = GeomTriangles(Geom.UHStatic)
            for a, b, c in (
                (0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 1),
                (5, 2, 1), (5, 3, 2), (5, 4, 3), (5, 1, 4),
            ):
                tris.addVertices(a, b, c)
            geom = Geom(vd)
            geom.addPrimitive(tris)
            return geom

        def _make_halo_quad(nome: str, half_ext: float) -> Geom:
            vd = GeomVertexData(nome, GeomVertexFormat.getV3c4(), Geom.UHStatic)
            vw = GeomVertexWriter(vd, "vertex")
            cw = GeomVertexWriter(vd, "color")
            for vx, vy in (
                (-half_ext, -half_ext),
                (half_ext, -half_ext),
                (half_ext, half_ext),
                (-half_ext, half_ext),
            ):
                vw.addData3(vx, vy, 0.015)
                cw.addData4(1.0, 1.0, 1.0, 0.30)
            tris = GeomTriangles(Geom.UHStatic)
            tris.addVertices(0, 1, 2)
            tris.addVertices(0, 2, 3)
            geom = Geom(vd)
            geom.addPrimitive(tris)
            return geom

        def _make_bolt_geom(nome: str) -> Geom:
            vd = GeomVertexData(nome, GeomVertexFormat.getV3c4(), Geom.UHStatic)
            vw = GeomVertexWriter(vd, "vertex")
            cw = GeomVertexWriter(vd, "color")
            verts = [
                (0.0, 0.36, 0.0),
                (-0.085, 0.04, 0.0),
                (0.0, 0.04, 0.085),
                (0.085, 0.04, 0.0),
                (0.0, 0.04, -0.085),
                (0.0, -0.36, 0.0),
            ]
            for idx, v in enumerate(verts):
                vw.addData3(*v)
                cw.addData4(1.0, 1.0, 1.0, 0.98 if idx == 0 else 0.72)
            tris = GeomTriangles(Geom.UHStatic)
            for a, b, c in (
                (0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 1),
                (5, 2, 1), (5, 3, 2), (5, 4, 3), (5, 1, 4),
            ):
                tris.addVertices(a, b, c)
            geom = Geom(vd)
            geom.addPrimitive(tris)
            return geom

        p_map = gerar_powerups_arena(self.width, self.height)
        self._powerup_root = self.root.attachNewNode("arena_powerups")
        self._powerup_root.setLightOff()
        self._powerup_root.setTwoSided(True)
        self._powerup_root.setTransparency(TransparencyAttrib.M_alpha)
        self._powerup_root.setDepthWrite(False)
        self._powerup_root.setBin("transparent", 13)
        self._powerup_root.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.M_add,
                ColorBlendAttrib.O_incoming_alpha,
                ColorBlendAttrib.O_one,
            )
        )

        p_radius = powerup_pickup_radius(self.width, self.height)
        halo_ext = (1.40 if p_radius > 0 else 0.52) * CELL_SIZE
        octa_geom = _make_octahedron("powerup_octa_geom", 0.30 * CELL_SIZE, 0.42)
        halo_geom = _make_halo_quad("powerup_halo_geom", halo_ext)

        for idx, ((gx, gy), kind) in enumerate(sorted(p_map.items())):
            wx, wy = self.grid_to_world(gx, gy)
            t_root = self._powerup_root.attachNewNode(f"totem_{gx}_{gy}")
            t_root.setPos(wx, wy, 0.0)
            cr, cg, cb = POWERUP_COLORS.get(kind, (1.0, 1.0, 1.0))
            t_root.setColorScale(cr, cg, cb, 0.96)

            halo_gn = GeomNode(f"totem_halo_{gx}_{gy}")
            halo_gn.addGeom(halo_geom)
            halo_np = t_root.attachNewNode(halo_gn)
            halo_np.hide(self.refl_mask)

            gem_gn = GeomNode(f"totem_gem_{gx}_{gy}")
            gem_gn.addGeom(octa_geom)
            gem_np = t_root.attachNewNode(gem_gn)
            gem_np.setPos(0.0, 0.0, 0.44)
            self._powerup_nodes[(gx, gy)] = (t_root, gem_np, idx * 0.9)

        self._bullet_root = self.root.attachNewNode("arena_bullets")
        self._bullet_root.setLightOff()
        self._bullet_root.setTwoSided(True)
        self._bullet_root.setTransparency(TransparencyAttrib.M_alpha)
        self._bullet_root.setDepthWrite(False)
        self._bullet_root.setBin("transparent", 14)
        self._bullet_root.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.M_add,
                ColorBlendAttrib.O_incoming_alpha,
                ColorBlendAttrib.O_one,
            )
        )
        bolt_geom = _make_bolt_geom("plasma_bolt_geom")
        for b_idx in range(MAX_ACTIVE_BULLETS):
            b_gn = GeomNode(f"plasma_bolt_{b_idx}")
            b_gn.addGeom(bolt_geom)
            b_np = self._bullet_root.attachNewNode(b_gn)
            b_np.hide()
            self._bullet_pool.append(b_np)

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
        if self._use_glsl and self._ceiling_np is not None and not self._ceiling_np.isEmpty():
            self._ceiling_np.setShaderInput("u_cam_pos", cam_pos)
        if self._use_glsl and self._mega_metal_np is not None and not self._mega_metal_np.isEmpty():
            self._mega_metal_np.setShaderInput("u_cam_pos", cam_pos)
        if self._use_glsl and self._mega_neon_np is not None and not self._mega_neon_np.isEmpty():
            self._mega_neon_np.setShaderInput("u_cam_pos", cam_pos)
        if self._use_glsl and self._mapa2_obstacles_np is not None and not self._mapa2_obstacles_np.isEmpty():
            self._mapa2_obstacles_np.setShaderInput("u_cam_pos", cam_pos)
        if self._use_glsl and self._lightning_np is not None and not self._lightning_np.isEmpty():
            self._lightning_np.setShaderInput("u_cam_pos", cam_pos)
        if self._use_glsl and self._mapa2_lightning_np is not None and not self._mapa2_lightning_np.isEmpty():
            self._mapa2_lightning_np.setShaderInput("u_cam_pos", cam_pos)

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
            if self._lightning_np is not None and not self._lightning_np.isEmpty():
                self._lightning_np.setShaderInput("u_time", self._elapsed)
            if self._mapa2_lightning_np is not None and not self._mapa2_lightning_np.isEmpty():
                self._mapa2_lightning_np.setShaderInput("u_time", self._elapsed)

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

            # Mapa 2.0: Atualiza shaders de boost pads e portais
            if self._use_glsl:
                if (self._mapa2_boost_pads_np is not None and
                    not self._mapa2_boost_pads_np.isEmpty() and
                    self._mapa2_boost_shader is not None):
                    # Atualiza u_time para todos os boost pads
                    for child in self._mapa2_boost_pads_np.getChildren():
                        if not child.isEmpty():
                            child.setShaderInput("u_time", self._elapsed)

                if (self._mapa2_portals_np is not None and
                    not self._mapa2_portals_np.isEmpty() and
                    self._mapa2_portal_shader is not None):
                    # Atualiza u_time para todos os portais
                    for child in self._mapa2_portals_np.getChildren():
                        if not child.isEmpty():
                            for subchild in child.getChildren():
                                if not subchild.isEmpty():
                                    subchild.setShaderInput("u_time", self._elapsed)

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

        # Atualiza totens de super poderes e pool de balas
        if self._powerup_nodes:
            p_map = getattr(frame, "powerups", None) if frame is not None else None
            bob_base = 0.44 + 0.07 * math.sin(self._elapsed * 3.4)
            rot_base = (self._elapsed * 72.0) % 360.0
            for pos, (node, gem, phase_off) in self._powerup_nodes.items():
                if node.isEmpty() or gem.isEmpty():
                    continue
                if p_map is not None:
                    if pos not in p_map:
                        if not node.isHidden():
                            node.hide()
                        continue
                    if node.isHidden():
                        node.show()
                    kind = p_map[pos]
                    cr, cg, cb = POWERUP_COLORS.get(kind, (1.0, 1.0, 1.0))
                    node.setColorScale(cr, cg, cb, 0.96)
                gem.setZ(bob_base + 0.05 * math.sin(self._elapsed * 3.4 + phase_off))
                gem.setH((rot_base + phase_off * 40.0) % 360.0)

        if self._bullet_pool:
            active_bullets = getattr(frame, "bullets", ()) if frame is not None else ()
            for idx, bnode in enumerate(self._bullet_pool):
                if bnode.isEmpty():
                    continue
                if idx < len(active_bullets):
                    owner, gx, gy, bdir, _ttl = active_bullets[idx]
                    wx, wy = self.grid_to_world(gx, gy)
                    bnode.setPos(wx, wy, 0.30)
                    bnode.setH(float(DIR_HEADING.get(bdir, 270.0)))
                    pr, pg, pb = player_color(int(owner))
                    bnode.setColorScale(
                        min(1.0, 0.55 + 0.45 * pr),
                        min(1.0, 0.45 + 0.55 * pg),
                        min(1.0, 0.25 + 0.75 * pb),
                        1.0,
                    )
                    if bnode.isHidden():
                        bnode.show()
                elif not bnode.isHidden():
                    bnode.hide()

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

        for np in (self._floor_np, self._ceiling_np, self._mega_metal_np, self._mega_neon_np, self._lightning_np, *self._wall_nodes, *self._star_layers):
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
        self._ascii_atlas = None

        # Mapa 2.0 cleanup
        for attr in ('_mapa2_obstacles_np', '_mapa2_lightning_np', '_mapa2_abyss_rim_np', '_mapa2_boost_pads_np', '_mapa2_portals_np', '_powerup_root', '_bullet_root'):
            np = getattr(self, attr, None)
            if np is not None and not np.isEmpty():
                try:
                    np.removeNode()
                except Exception as exc:
                    log.debug("Erro ao remover %s: %s", attr, exc)
            setattr(self, attr, None)
        self._powerup_nodes.clear()
        self._bullet_pool.clear()
        self._mapa2_boost_shader = None
        self._mapa2_portal_shader = None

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
        self._mega_root = None
        self._mega_metal_np = None
        self._mega_neon_np = None
        self._ceiling_np = None
        self._lightning_np = None
        self._skyline_np = None
