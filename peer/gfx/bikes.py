"""Gerenciador visual cinematográfico das motos de luz 3D no Panda3D.

Constrói lightcycles procedurais de alta fidelidade (sem assets externos):
- Normais suaves com crease-angle splitting (`SmoothMeshBuilder`) e perfis
  Catmull-Rom densos com winding validado para fora (`flip=True`);
- Silhueta longa (`1.12m`), baixa (`0.355m`), esguia e agressiva (`L/H > 3.1`);
- Duas rodas HUBLESS (centro 100% vazado à frente de `-TAIL_OFFSET`) com pneu
  fosco de borracha-carbono detalhado (banda de rodagem procedural + sulcos
  laterais sem estouro branco), aro interno luminoso contínuo e garfos/balança
  esculpidos abraçando o rolamento externo;
- Carenagem metálica especular calibrada (shader Blinn-Phong clearcoat + Fresnel
  rim + linhas de painel nítidas + dano chamuscado/fissuras incandescentes quando
  abatida + holograma scanline translúcido no `DISC`);
- Propulsor traseiro ancorado na boca do emissor, iluminação integrada no piso
  (sem anéis chapados) e etiquetas nítidas ocultas do reflexo (`REFL_CAM_BIT`).
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import time

from panda3d.core import (
    BitMask32,
    CardMaker,
    ColorBlendAttrib,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexReader,
    GeomVertexWriter,
    Material,
    NodePath,
    PNMImage,
    SamplerState,
    Shader,
    TextNode,
    Texture,
    TransparencyAttrib,
)

from peer.gfx.ascii_textures import (
    GLSL_ASCII_HELPER,
    build_ascii_headlight_cone_texture,
    build_ascii_player_aura_texture,
    build_ascii_underglow_texture,
    make_ascii_atlas_texture,
)
from peer.gfx.bike_asset import load_moto_template
from peer.gfx.mesh_builder import (
    SmoothMeshBuilder,
    catmull_rom_chain,
    make_emissive_material,
    make_metallic_material,
)
from peer.gfx.palette import MAIN_CAM_BIT, QUALITY_LEVELS, REFL_CAM_BIT, player_color
from peer.gfx.pilot import (
    PilotVisual,
    build_pilot,
    kill_pilot,
    update_pilot_glitch,
    update_pilot_pose,
)
from peer.gfx.state import FrameState, Pose

_log = logging.getLogger("dualnode.gfx.bikes")

# Proporções cinematográficas longas e baixas (1.12m x 0.355m, L/H = 3.15)
# Roda traseira posicionada estritamente à frente de -TAIL_OFFSET (-0.35)
_WHEEL_REAR_Y = -0.175
_WHEEL_REAR_R = 0.168
_WHEEL_REAR_HW = 0.088
_WHEEL_REAR_IN = 0.114

_WHEEL_FRONT_Y = 0.515
_WHEEL_FRONT_R = 0.160
_WHEEL_FRONT_HW = 0.072
_WHEEL_FRONT_IN = 0.108

_DISC_GLITCH_DURATION = 0.55
_UNSET = object()
_REAL_CONTACT_HALF_WIDTH = 0.095
_PROC_CONTACT_HALF_WIDTH = 0.068
_DEFAULT_ENVELOPE_XZ: tuple[tuple[float, float], ...] = (
    (-0.11, 0.0),
    (0.0, 0.0),
    (0.11, 0.0),
    (-0.165, 0.02),
    (0.165, 0.02),
)


def compute_lower_envelope_xz(
    points_xz: list[tuple[float, float]],
) -> tuple[tuple[float, float], ...]:
    """Extrai o casco convexo inferior no plano XZ para cálculo exato de contato no solo."""
    by_x: dict[float, float] = {}
    for x, z in points_xz:
        fx = float(x)
        fz = float(z)
        prev = by_x.get(fx)
        if prev is None or fz < prev:
            by_x[fx] = fz
    if not by_x:
        return _DEFAULT_ENVELOPE_XZ

    hull: list[tuple[float, float]] = []
    for p in sorted(by_x.items()):
        while len(hull) >= 2:
            o = hull[-2]
            a = hull[-1]
            if (a[0] - o[0]) * (p[1] - o[1]) - (a[1] - o[1]) * (p[0] - o[0]) <= 0.0:
                hull.pop()
            else:
                break
        hull.append(p)
    return tuple(hull)


def compute_lean_pivot_transform(
    roll_deg: float,
    envelope_xz: tuple[tuple[float, float], ...],
    contact_half_width: float,
    clearance_eps: float = 0.002,
) -> tuple[float, float]:
    """Calcula `(offset_x, offset_z)` de `body_pivot` para girar sem atravessar `z=0`."""
    pts = envelope_xz if envelope_xz else _DEFAULT_ENVELOPE_XZ
    r_deg = float(roll_deg)
    rad = math.radians(r_deg)
    sr = math.sin(rad)
    cr = math.cos(rad)
    min_z = min(-x * sr + z * cr for (x, z) in pts)
    eps = float(clearance_eps) * min(1.0, abs(r_deg) / 5.0)
    offset_z = max(0.0, -min_z) + eps
    offset_x = (
        math.copysign(float(contact_half_width) * (1.0 - math.cos(abs(rad))), r_deg)
        if abs(r_deg) > 1e-6
        else 0.0
    )
    return (offset_x, offset_z)


def _extract_node_xz_points(root_np: NodePath, relative_to: NodePath) -> list[tuple[float, float]]:
    """Extrai vértices `(x, z)` dos `GeomNode` sob `root_np` no espaço local de `relative_to`."""
    if root_np is None or root_np.isEmpty():
        return []
    geom_nodes: list[NodePath] = []
    if isinstance(root_np.node(), GeomNode):
        geom_nodes.append(root_np)
    geom_nodes.extend(root_np.findAllMatches("**/+GeomNode"))

    points_xz: list[tuple[float, float]] = []
    for gn_np in geom_nodes:
        mat = gn_np.getMat(relative_to)
        gn = gn_np.node()
        for i in range(gn.getNumGeoms()):
            geom = gn.getGeom(i)
            reader = GeomVertexReader(geom.getVertexData(), "vertex")
            while not reader.isAtEnd():
                pt = mat.xformPoint(reader.getData3())
                points_xz.append((float(pt.x), float(pt.z)))
    return points_xz

_WHEEL_SEGS_BY_QUALITY = {
    "low": 20,
    "medium": 32,
    "high": 48,
}

# ---------------------------------------------------------------------------
# Shaders GLSL: metálico clearcoat + pneu borracha-carbono + dano + holograma
# ---------------------------------------------------------------------------

_BIKE_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat3 p3d_NormalMatrix;
uniform mat4 p3d_ModelViewMatrix;
uniform float u_glitch;
uniform float u_time;

attribute vec4 p3d_Vertex;
attribute vec3 p3d_Normal;

varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;

void main() {
    vec4 vpos = p3d_Vertex;
    if (u_glitch > 0.001) {
        float band = floor(vpos.z * 26.0 + u_time * 14.0);
        float jitter = sin(band * 12.9898 + u_time * 38.0) * 0.022 * u_glitch;
        vpos.x += jitter;
    }
    vec4 mv_pos = p3d_ModelViewMatrix * vpos;
    gl_Position = p3d_ModelViewProjectionMatrix * vpos;
    v_view_pos = mv_pos.xyz;
    v_view_n = normalize(p3d_NormalMatrix * p3d_Normal);
    v_local_pos = p3d_Vertex.xyz;
    v_local_n = normalize(p3d_Normal);
}
"""

_BIKE_FRAG = """#version 120
uniform vec3 u_base_col;
uniform vec3 u_accent_col;
uniform float u_damage;
uniform float u_glitch;
uniform float u_time;
uniform float u_shininess;
uniform float u_is_tire;
uniform float u_no_embers;
uniform float u_wheel_phase;

varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;
""" + GLSL_ASCII_HELPER + """
void main() {
    vec3 N = normalize(v_view_n);
    vec3 V = normalize(-v_view_pos);

    vec3 L_key = normalize(vec3(0.42, 0.35, 0.84));
    vec3 L_rim = normalize(vec3(-0.72, 0.24, 0.56));
    vec3 L_floor = normalize(vec3(0.0, -0.10, -0.99));

    float ndl_key = max(dot(N, L_key), 0.0);
    float ndl_rim = max(dot(N, L_rim), 0.0);
    float ndl_floor = max(dot(N, L_floor), 0.0);

    vec3 H_key = normalize(L_key + V);
    vec3 H_rim = normalize(L_rim + V);
    float fresnel = pow(1.0 - max(dot(N, V), 0.0), mix(3.0, 2.2, u_is_tire));

    vec3 col;
    float tread_cut = 0.0;
    float seam = 0.0;
    float crack = 0.0;
    vec2 tire_uv = vec2(0.0);

    if (u_is_tire > 0.5) {
        vec2 w_yz = v_local_pos.yz;
        if (v_local_pos.y > 0.15) {
            w_yz = v_local_pos.yz - vec2(0.45, 0.22);
        } else if (v_local_pos.y < -0.15) {
            w_yz = v_local_pos.yz - vec2(-0.46, 0.22);
        }
        float r = length(w_yz);
        float ang = atan(w_yz.x, w_yz.y) + u_wheel_phase;
        tire_uv = vec2(ang * 4.5, v_local_pos.x * 26.0);
        float tread_zone = smoothstep(0.130, 0.150, r);
        float chevron = sin(ang * 24.0 + abs(v_local_pos.x) * 72.0);
        float center_groove = 1.0 - smoothstep(0.0, 0.008, abs(v_local_pos.x));
        tread_cut = max(smoothstep(0.42, 0.78, chevron) * 0.52, center_groove * 0.45) * tread_zone;

        float side_zone = (1.0 - tread_zone) * smoothstep(0.105, 0.120, r);
        float side_ring = 1.0 - smoothstep(0.0, 0.0035, abs(fract(r * 52.0) - 0.5));
        float side_tick = smoothstep(0.70, 0.92, cos(ang * 8.0)) * side_zone;
        float rubber_mod = 1.0 - tread_cut - side_ring * 0.16 * side_zone + side_tick * 0.28;

        vec3 albedo = u_base_col * clamp(rubber_mod, 0.45, 1.18);
        float spec_key = pow(max(dot(N, H_key), 0.0), 14.0) * 0.14;
        float spec_rim = pow(max(dot(N, H_rim), 0.0), 10.0) * 0.08;

        vec3 amb = albedo * 0.72;
        vec3 diff = albedo * (ndl_key * 0.92 + ndl_rim * 0.36)
                  + vec3(0.02, 0.08, 0.20) * ndl_floor * 0.18;
        vec3 spec_col = vec3(0.55, 0.65, 0.78) * spec_key + u_accent_col * spec_rim * 0.45;
        vec3 rim_glow = mix(vec3(0.16, 0.32, 0.52), u_accent_col, 0.30) * fresnel * 0.16;
        col = amb + diff + spec_col + rim_glow;
    } else {
        float spec_pow = mix(u_shininess, 20.0, u_damage);
        float spec_key = pow(max(dot(N, H_key), 0.0), spec_pow) * mix(0.62, 0.24, u_damage);
        float spec_rim = pow(max(dot(N, H_rim), 0.0), spec_pow * 0.55) * mix(0.38, 0.16, u_damage);

        float d_seam_y = abs(fract(v_local_pos.y * 3.8 + 0.5) - 0.5);
        float d_seam_x = abs(abs(v_local_pos.x) - 0.052);
        seam = max(
            1.0 - smoothstep(0.0, 0.016, d_seam_y),
            (1.0 - smoothstep(0.0, 0.004, d_seam_x)) * 0.65
        );
        float panel_mod = 1.0 - 0.34 * seam;

        float scorch_n = 0.5 + 0.5 * sin(v_local_pos.y * 15.0 + sin(v_local_pos.z * 22.0) * 2.4)
                               * cos(v_local_pos.x * 20.0 + v_local_pos.y * 9.0);
        float scorch = smoothstep(0.28, 0.72, scorch_n) * u_damage;
        float crack_wave = abs(sin(v_local_pos.y * 10.5 + v_local_pos.z * 14.0 + v_local_pos.x * 8.0));
        crack = (1.0 - smoothstep(0.0, 0.135, crack_wave))
              * smoothstep(0.32, 0.72, scorch_n) * u_damage;
        float ember_pulse = 0.72 + 0.28 * sin(u_time * 8.0 + v_local_pos.y * 12.0);

        vec3 albedo = mix(u_base_col, vec3(0.095, 0.104, 0.128), u_damage) * panel_mod;
        albedo = mix(albedo, vec3(0.022, 0.024, 0.030), scorch * 0.78);

        vec3 amb = albedo * mix(0.60, 0.76, u_damage);
        vec3 diff = albedo * (ndl_key * 1.12 + ndl_rim * 0.46)
                  + vec3(0.04, 0.16, 0.40) * ndl_floor * mix(0.45, 0.32, u_damage);

        vec3 spec_col = mix(vec3(0.76, 0.86, 1.0), u_accent_col, 0.22) * spec_key
                      + mix(vec3(0.32, 0.68, 1.0), u_accent_col, 0.38) * spec_rim;

        vec3 rim_tint = mix(mix(vec3(0.26, 0.64, 1.0), u_accent_col, 0.42), vec3(0.46, 0.52, 0.64), u_damage);
        vec3 rim_glow = rim_tint * fresnel * mix(0.62, 0.58, u_damage);
        vec3 ember_glow = vec3(1.0, 0.42, 0.06) * crack * ember_pulse * 2.35 * (1.0 - u_no_embers);

        col = amb + diff + spec_col + rim_glow + ember_glow;
    }

    float out_alpha = 1.0;

    if (u_glitch > 0.001) {
        float scan_band = 0.5 + 0.5 * sin(v_local_pos.z * 78.0 - u_time * 26.0);
        float scan_sharp = smoothstep(0.18, 0.70, scan_band);
        vec3 holo_tint = mix(u_accent_col, vec3(0.45, 0.98, 1.0), 0.48);
        vec3 holo_col = holo_tint * (0.58 + 2.55 * fresnel) * (0.62 + 0.68 * scan_sharp);
        col = mix(col * 0.20, holo_col, clamp(u_glitch * 1.15, 0.0, 1.0));
        out_alpha = clamp((0.50 + 0.52 * fresnel + 0.20 * scan_sharp) * (1.0 - u_glitch * 0.18), 0.36, 0.95);
        float slice_cut = sin(v_local_pos.z * 58.0 + u_time * 22.0) * sin(v_local_pos.y * 16.0 - u_time * 9.0);
        if (slice_cut < -0.82) {
            discard;
        }
    }

    vec2 uv_a = u_is_tire > 0.5 ? tire_uv : triplanar_ascii_uv(v_local_pos, v_local_n, 24.0);
    vec2 cid = floor(uv_a);
    vec2 cuv = fract(uv_a);
    float g_mask = 1.0;
    if (u_glitch > 0.001) {
        float h = fract(sin(dot(cid + vec2(floor(u_time * 16.0)), vec2(12.9898, 78.233))) * 43758.5453);
        float g_idx = h < 0.35 ? 31.0 : (h < 0.70 ? 44.0 : 32.0); // '0', '1', '!'
        g_mask = ascii_glyph(g_idx, cuv);
    } else if (u_is_tire > 0.5) {
        float g_idx = tread_cut > 0.22 ? (mod(cid.x, 2.0) < 0.5 ? 26.0 : 27.0) : 19.0; // '<', '>', '='
        g_mask = ascii_glyph(g_idx, cuv);
    } else if (u_damage > 0.5 && crack > 0.25) {
        g_mask = ascii_glyph(23.0, cuv); // 'X'
    } else if (seam > 0.35) {
        g_mask = ascii_glyph(17.0, cuv); // '-'
    } else {
        float lum = max(col.r, max(col.g, col.b));
        g_mask = ascii_ramp(clamp(lum * 1.65 + 0.10, 0.10, 0.99), cuv);
    }
    col *= mix(0.24, 1.32, g_mask);

    gl_FragColor = vec4(col, out_alpha);
}
"""

_GLITCH_EMISSIVE_FRAG = """#version 120
uniform vec3 u_accent_col;
uniform vec4 u_tint_scale;
uniform float u_glitch;
uniform float u_time;

varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;
""" + GLSL_ASCII_HELPER + """
void main() {
    float scan = smoothstep(0.20, 0.74, 0.5 + 0.5 * sin(v_local_pos.z * 78.0 - u_time * 26.0));
    float slice_cut = sin(v_local_pos.z * 58.0 + u_time * 22.0) * sin(v_local_pos.y * 16.0 - u_time * 9.0);
    if (u_glitch > 0.001 && slice_cut < -0.80) {
        discard;
    }
    vec2 uv_a = triplanar_ascii_uv(v_local_pos, v_local_n, 24.0);
    vec2 cid = floor(uv_a);
    vec2 cuv = fract(uv_a);
    float h = fract(sin(dot(cid + vec2(floor(u_time * 18.0)), vec2(12.9898, 78.233))) * 43758.5453);
    float g_idx = h < 0.33 ? 31.0 : (h < 0.66 ? 44.0 : 20.0); // '0', '1', '#'
    float g_mask = ascii_glyph(g_idx, cuv);

    vec3 col = mix(u_accent_col, vec3(0.55, 0.98, 1.0), 0.48) * u_tint_scale.rgb * (0.72 + 0.72 * scan);
    col *= mix(0.28, 1.30, g_mask);
    float alpha = clamp((0.48 + 0.48 * scan) * u_tint_scale.a * (1.0 - u_glitch * 0.18), 0.32, 0.95);
    gl_FragColor = vec4(col, alpha);
}
"""

_REAL_NEON_VERT = """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat3 p3d_NormalMatrix;
uniform mat4 p3d_ModelViewMatrix;

attribute vec4 p3d_Vertex;
attribute vec3 p3d_Normal;

varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;

void main() {
    vec4 mv_pos = p3d_ModelViewMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_view_pos = mv_pos.xyz;
    v_view_n = normalize(p3d_NormalMatrix * p3d_Normal);
    v_local_pos = p3d_Vertex.xyz;
    v_local_n = normalize(p3d_Normal);
}
"""

_REAL_NEON_FRAG = """#version 120
uniform vec3 u_neon_color;
uniform float u_intensity;
uniform float u_time;
uniform float u_damage;
uniform float u_wheel_phase;

varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;
""" + GLSL_ASCII_HELPER + """
void main() {
    vec3 V = normalize(-v_view_pos);
    vec3 N = normalize(v_view_n);
    if (!gl_FrontFacing) N = -N;
    float fres = pow(1.0 - clamp(abs(dot(N, V)), 0.0, 1.0), 1.6);
    float pulse = 0.95 + 0.05 * sin(u_time * 4.5 + v_local_pos.y * 3.0);
    float wheel_mod = 1.0;
    vec2 uv_a = triplanar_ascii_uv(v_local_pos, v_local_n, 26.0);
    float is_wheel = 0.0;
    if (abs(v_local_pos.y) > 0.20 && v_local_pos.z < 0.48) {
        is_wheel = 1.0;
        vec2 w_center = v_local_pos.y > 0.0 ? vec2(0.45, 0.22) : vec2(-0.46, 0.22);
        vec2 rel = v_local_pos.yz - w_center;
        float w_ang = atan(rel.x, rel.y) + u_wheel_phase;
        float spokes = 0.55 + 0.45 * smoothstep(-0.25, 0.55, sin(w_ang * 6.0));
        float arc_pulse = smoothstep(0.76, 0.98, cos(w_ang * 3.0)) * 0.48;
        wheel_mod = spokes + arc_pulse;
        uv_a = vec2(w_ang * 5.0, length(rel) * 32.0);
    }
    vec2 cid = floor(uv_a);
    vec2 cuv = fract(uv_a);
    float g_idx = is_wheel > 0.5 ? (mod(cid.x, 2.0) < 0.5 ? 30.0 : 31.0) : (mod(cid.x + cid.y, 3.0) < 1.0 ? 15.0 : 20.0); // 'O'/'0' or '@'/'#'
    float g_mask = ascii_glyph(g_idx, cuv);

    vec3 hot_core = mix(u_neon_color, vec3(1.0, 1.0, 1.0), 0.10 + 0.14 * fres);
    vec3 col = hot_core * (u_intensity * pulse * wheel_mod * (1.0 - 0.88 * u_damage));
    col *= mix(0.28, 1.30, g_mask);
    if (u_damage > 0.5) {
        col = vec3(0.06, 0.07, 0.09);
    }
    gl_FragColor = vec4(col, 1.0);
}
"""


def _tex_underglow() -> Texture:
    """Textura procedural de brilho difuso elíptico sob a moto em símbolos ASCII."""
    return build_ascii_underglow_texture(64)


def _tex_headlight_cone() -> Texture:
    """Textura procedural de facho de luz cônico projetado à frente no chão em ASCII."""
    return build_ascii_headlight_cone_texture(64)


def _tex_player_aura() -> Texture:
    """Aura luminosa suave no piso para destacar o jogador local em ASCII."""
    return build_ascii_player_aura_texture(64)


def _build_textured_quad(nome: str, x0: float, x1: float, y0: float, y1: float, tex: Texture) -> NodePath:
    """Cria quad plano no plano XY (Z=0) com coordenadas UV (0..1)."""
    vdata = GeomVertexData(nome, GeomVertexFormat.getV3t2(), Geom.UHStatic)
    vdata.setNumRows(4)
    vw = GeomVertexWriter(vdata, "vertex")
    tw = GeomVertexWriter(vdata, "texcoord")
    vw.addData3(x0, y0, 0.0)
    tw.addData2(0.0, 0.0)
    vw.addData3(x1, y0, 0.0)
    tw.addData2(1.0, 0.0)
    vw.addData3(x1, y1, 0.0)
    tw.addData2(1.0, 1.0)
    vw.addData3(x0, y1, 0.0)
    tw.addData2(0.0, 1.0)

    tris = GeomTriangles(Geom.UHStatic)
    tris.addVertices(0, 1, 2)
    tris.addVertices(0, 2, 3)
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(nome)
    node.addGeom(geom)
    np = NodePath(node)
    np.setTexture(tex)
    return np


def _build_hubless_wheel(
    nome: str,
    radius: float,
    half_w: float,
    r_inner: float,
    segs: int,
) -> tuple[NodePath, NodePath]:
    """Constrói roda HUBLESS 100% vazada com pneu fosco detalhado e aro neon chanfrado."""
    tire = SmoothMeshBuilder(f"{nome}_tire", crease_deg=48.0)
    rim = SmoothMeshBuilder(f"{nome}_rim", crease_deg=58.0)

    r_out = radius
    r_sh1 = radius * 0.980
    r_sh2 = radius * 0.915
    r_flange = r_inner + 0.014
    r_bore = r_inner

    hw_crown = half_w * 0.58
    hw_sh = half_w * 0.88
    hw_side = half_w
    hw_recess = half_w * 0.86

    # Perfil fechado com normais externas validadas (`flip=True`)
    tire_profile = [
        (-hw_crown, r_out),
        (hw_crown, r_out),
        (hw_sh, r_sh1),
        (hw_side, r_sh2),
        (hw_side, r_flange),
        (hw_recess, r_bore + 0.006),
        (hw_recess, r_bore),
        (-hw_recess, r_bore),
        (-hw_recess, r_bore + 0.006),
        (-hw_side, r_flange),
        (-hw_side, r_sh2),
        (-hw_sh, r_sh1),
    ]
    tire.add_lathe_x(tire_profile, segs=segs, closed_ang=True, closed_profile=True, flip=True)

    # Anel luminoso contínuo fino e chanfrado nas duas bordas internas do aro hubless
    r_rim_in = r_bore - 0.0015
    r_rim_out = r_flange - 0.0025
    hw_out = hw_side + 0.0012
    hw_in = hw_recess - 0.005

    ring_right = [
        (hw_in, r_rim_out),
        (hw_out, r_rim_out),
        (hw_out, r_rim_in + 0.002),
        (hw_in, r_rim_in),
    ]
    rim.add_lathe_x(ring_right, segs=segs, closed_ang=True, closed_profile=True, flip=True)

    ring_left = [
        (-hw_out, r_rim_out),
        (-hw_in, r_rim_out),
        (-hw_in, r_rim_in),
        (-hw_out, r_rim_in + 0.002),
    ]
    rim.add_lathe_x(ring_left, segs=segs, closed_ang=True, closed_profile=True, flip=True)

    root = NodePath(nome)
    tire_np = tire.build()
    tire_mat = make_metallic_material(
        ambient=(0.03, 0.035, 0.045),
        diffuse=(0.045, 0.052, 0.068),
        specular=(0.12, 0.14, 0.18),
        shininess=14.0,
    )
    tire_np.setMaterial(tire_mat, 1)
    tire_np.reparentTo(root)

    rim_np = rim.build()
    rim_np.reparentTo(root)
    return root, rim_np


# Estações de controle da carenagem monocoque superior (interpoladas por Catmull-Rom)
# (y, hw_low, z_low, hw_mid, z_mid, hw_up, z_up, hw_top, z_top)
_UPPER_CONTROL_STATIONS = [
    (0.708, 0.028, 0.214, 0.044, 0.232, 0.036, 0.250, 0.018, 0.258),  # bico chanfrado c/ alojamento farol
    (0.660, 0.052, 0.264, 0.070, 0.285, 0.056, 0.304, 0.026, 0.314),  # sobrancelha do farol
    (0.590, 0.072, 0.312, 0.088, 0.330, 0.070, 0.346, 0.036, 0.354),  # arco dianteiro frente
    (0.515, 0.080, 0.328, 0.094, 0.342, 0.076, 0.356, 0.038, 0.362),  # coroa roda dianteira
    (0.420, 0.084, 0.312, 0.102, 0.334, 0.082, 0.352, 0.042, 0.360),  # ombro / para-brisa
    (0.310, 0.080, 0.246, 0.104, 0.294, 0.084, 0.338, 0.044, 0.354),  # tanque aerodinâmico
    (0.200, 0.068, 0.178, 0.092, 0.236, 0.074, 0.282, 0.040, 0.298),  # queda tanque -> assento
    (0.085, 0.058, 0.160, 0.076, 0.198, 0.058, 0.226, 0.034, 0.234),  # cavidade do piloto
    (-0.015, 0.064, 0.185, 0.084, 0.225, 0.066, 0.258, 0.036, 0.268), # apoio lombar
    (-0.095, 0.086, 0.295, 0.102, 0.324, 0.084, 0.346, 0.042, 0.356), # subida arco traseiro
    (-0.175, 0.094, 0.340, 0.108, 0.354, 0.088, 0.366, 0.042, 0.372), # coroa roda traseira
    (-0.265, 0.088, 0.312, 0.100, 0.334, 0.080, 0.350, 0.036, 0.356), # queda arco traseiro
    (-0.340, 0.054, 0.225, 0.070, 0.264, 0.056, 0.294, 0.026, 0.304), # transição rabeta/emissor
    (-0.398, 0.028, 0.115, 0.042, 0.185, 0.034, 0.245, 0.016, 0.262), # carenagem do emissor traseiro
]


def _build_sculpted_chassis(nome: str, quality: str) -> NodePath:
    """Constrói carenagem monocoque fluida + garfos/balança em colar externo + entradas recuadas."""
    mb = SmoothMeshBuilder(nome, crease_deg=48.0)
    subdiv = 3 if quality == "high" else (2 if quality == "medium" else 1)

    # 1) Carenagem monocoque superior contínua (Catmull-Rom denso)
    dense_upper = catmull_rom_chain(_UPPER_CONTROL_STATIONS, subdivs=subdiv)

    def _ring10(st):
        y, hwl, zl, hwm, zm, hwu, zu, hwt, zt = st
        return [
            (-hwt, y, zt),
            (hwt, y, zt),
            (hwu, y, zu),
            (hwm, y, zm),
            (hwl, y, zl),
            (hwl * 0.45, y, zl - 0.012),
            (-hwl * 0.45, y, zl - 0.012),
            (-hwl, y, zl),
            (-hwm, y, zm),
            (-hwu, y, zu),
        ]

    mb.add_loft([_ring10(st) for st in dense_upper], closed_u=True, cap_start=True, cap_end=True)

    # 2) Quilha/núcleo motor aerodinâmico com frente inclinada fluida (sem degrau vertical abrupto)
    belly_ctrl = [
        (0.375, 0.018, 0.175, 0.036, 0.215, 0.048, 0.255, 0.038, 0.285),
        (0.320, 0.032, 0.102, 0.062, 0.155, 0.076, 0.215, 0.056, 0.265),
        (0.245, 0.048, 0.072, 0.086, 0.128, 0.096, 0.192, 0.068, 0.245),
        (0.155, 0.050, 0.068, 0.090, 0.122, 0.094, 0.180, 0.062, 0.220),
        (0.060, 0.042, 0.076, 0.076, 0.126, 0.082, 0.175, 0.054, 0.212),
        (-0.015, 0.022, 0.115, 0.046, 0.152, 0.056, 0.188, 0.040, 0.215),
    ]
    dense_belly = catmull_rom_chain(belly_ctrl, subdivs=subdiv)
    mb.add_loft([_ring10(st) for st in dense_belly], closed_u=True, cap_start=True, cap_end=True)

    # 3) Para-lamas espessos integrados aos arcos das rodas (sem degrau fino sobre o bico)
    fender_segs = 28 if quality == "high" else (20 if quality == "medium" else 14)
    for wy, wr, whw, a0, a1 in (
        (_WHEEL_FRONT_Y, _WHEEL_FRONT_R, _WHEEL_FRONT_HW, -0.28 * math.pi, 0.26 * math.pi),
        (_WHEEL_REAR_Y, _WHEEL_REAR_R, _WHEEL_REAR_HW, -0.40 * math.pi, 0.30 * math.pi),
    ):
        r_in_f = wr + 0.008
        r_out_f = wr + 0.023
        fw = whw + 0.010
        fw_top = whw * 0.70
        prof = [
            (-fw_top, r_out_f),
            (fw_top, r_out_f),
            (fw, r_in_f + 0.006),
            (fw, r_in_f),
            (-fw, r_in_f),
            (-fw, r_in_f + 0.006),
        ]
        mb.add_lathe_x(
            prof,
            center_y=wy,
            center_z=wr,
            segs=fender_segs,
            start_ang=a0,
            end_ang=a1,
            closed_ang=False,
            closed_profile=True,
            cap_ends=True,
            flip=True,
        )

    # 4) Garfos dianteiros e balança traseira esculpidos em colar externo de rolamento
    # (ZERO hastes soltas ou pinos horizontais cravados no pneu!)
    collar_segs = 14 if quality != "low" else 10
    for sx in (-1.0, 1.0):
        # 4a) Colar de rolamento dianteiro abraçando o arco traseiro do aro (r = r_in+0.012 .. r_in+0.032)
        fx_in = sx * (_WHEEL_FRONT_HW + 0.003)
        fx_out = sx * (_WHEEL_FRONT_HW + 0.017)
        x_a, x_b = (fx_in, fx_out) if sx > 0 else (fx_out, fx_in)
        f_collar_prof = [
            (x_a, _WHEEL_FRONT_IN + 0.034),
            (x_b, _WHEEL_FRONT_IN + 0.030),
            (x_b, _WHEEL_FRONT_IN + 0.012),
            (x_a, _WHEEL_FRONT_IN + 0.012),
        ]
        mb.add_lathe_x(
            f_collar_prof,
            center_y=_WHEEL_FRONT_Y,
            center_z=_WHEEL_FRONT_R,
            segs=collar_segs,
            start_ang=-0.62 * math.pi,
            end_ang=-0.26 * math.pi,
            closed_ang=False,
            closed_profile=True,
            cap_ends=True,
            flip=True,
        )
        # Braço aerodinâmico plano ligando o colar dianteiro ao ombro da carenagem (winding validado!)
        f_arm_rings = [
            [(sx * 0.068, 0.335, 0.296), (sx * 0.090, 0.335, 0.290), (sx * 0.088, 0.330, 0.244), (sx * 0.066, 0.330, 0.248)],
            [(sx * 0.072, 0.366, 0.248), (sx * 0.089, 0.366, 0.244), (sx * 0.088, 0.356, 0.198), (sx * 0.072, 0.356, 0.202)],
            [(sx * 0.074, 0.390, 0.206), (sx * 0.088, 0.390, 0.202), (sx * 0.088, 0.382, 0.160), (sx * 0.074, 0.382, 0.164)],
        ]
        mb.add_loft(f_arm_rings, closed_u=True, cap_start=True, cap_end=True, flip=(sx > 0))

        # 4b) Colar de rolamento traseiro abraçando o arco dianteiro do aro traseiro
        rx_in = sx * (_WHEEL_REAR_HW + 0.003)
        rx_out = sx * (_WHEEL_REAR_HW + 0.016)
        rx_a, rx_b = (rx_in, rx_out) if sx > 0 else (rx_out, rx_in)
        r_collar_prof = [
            (rx_a, _WHEEL_REAR_IN + 0.034),
            (rx_b, _WHEEL_REAR_IN + 0.030),
            (rx_b, _WHEEL_REAR_IN + 0.012),
            (rx_a, _WHEEL_REAR_IN + 0.012),
        ]
        mb.add_lathe_x(
            r_collar_prof,
            center_y=_WHEEL_REAR_Y,
            center_z=_WHEEL_REAR_R,
            segs=collar_segs,
            start_ang=0.28 * math.pi,
            end_ang=0.64 * math.pi,
            closed_ang=False,
            closed_profile=True,
            cap_ends=True,
            flip=True,
        )
        # Balança traseira aerodinâmica esculpida ligando o núcleo motor ao colar traseiro (winding validado!)
        r_arm_rings = [
            [(sx * 0.058, 0.068, 0.176), (sx * 0.086, 0.068, 0.172), (sx * 0.084, 0.065, 0.120), (sx * 0.056, 0.065, 0.124)],
            [(sx * 0.076, 0.005, 0.192), (sx * 0.097, 0.005, 0.188), (sx * 0.095, 0.002, 0.138), (sx * 0.076, 0.002, 0.142)],
            [(sx * 0.090, -0.046, 0.208), (sx * 0.104, -0.046, 0.204), (sx * 0.104, -0.042, 0.154), (sx * 0.090, -0.042, 0.158)],
        ]
        mb.add_loft(r_arm_rings, closed_u=True, cap_start=True, cap_end=True, flip=(sx < 0))

        # 4c) Entrada de ar aerodinâmica integrada rente ao ombro do tanque (winding validado!)
        scoop_rings = [
            [(sx * 0.078, 0.340, 0.270), (sx * 0.096, 0.336, 0.264), (sx * 0.092, 0.332, 0.232), (sx * 0.074, 0.336, 0.238)],
            [(sx * 0.082, 0.275, 0.264), (sx * 0.108, 0.270, 0.256), (sx * 0.104, 0.266, 0.214), (sx * 0.078, 0.270, 0.220)],
            [(sx * 0.076, 0.195, 0.232), (sx * 0.096, 0.192, 0.224), (sx * 0.092, 0.188, 0.192), (sx * 0.072, 0.192, 0.198)],
            [(sx * 0.064, 0.135, 0.200), (sx * 0.074, 0.135, 0.195), (sx * 0.072, 0.135, 0.180), (sx * 0.062, 0.135, 0.185)],
        ]
        mb.add_loft(scoop_rings, closed_u=True, cap_start=True, cap_end=True, flip=(sx < 0))

        # 4d) Guidão esportivo clip-on com abraçadeira e punho detalhado (âncora das mãos do piloto)
        bar_segs = 10 if quality != "low" else 7
        mb.add_capsule((sx * 0.058, 0.352, 0.342), (sx * 0.088, 0.330, 0.330), 0.011, 0.010, segs=bar_segs)
        mb.add_capsule((sx * 0.086, 0.332, 0.330), (sx * 0.130, 0.296, 0.312), 0.0115, 0.0105, segs=bar_segs)
        # Suporte triangular discreto + pedaleira recuada visível sob o arco da bota (y=+0.036, z=0.118)
        mb.add_capsule((sx * 0.074, 0.048, 0.132), (sx * 0.095, 0.038, 0.118), 0.009, 0.008, segs=bar_segs)
        mb.add_capsule((sx * 0.092, 0.038, 0.118), (sx * 0.128, 0.035, 0.118), 0.0075, 0.0070, segs=bar_segs)

    # 5) Alojamento angular integrado do emissor traseiro atrás da roda traseira (y = -0.345 .. -0.415)
    emitter_ctrl = [
        (-0.342, 0.036, 0.088, 0.052, 0.168, 0.044, 0.258, 0.022, 0.288),
        (-0.382, 0.028, 0.085, 0.044, 0.162, 0.036, 0.242, 0.018, 0.266),
        (-0.412, 0.016, 0.098, 0.026, 0.158, 0.022, 0.218, 0.010, 0.232),
    ]
    mb.add_loft([_ring10(st) for st in emitter_ctrl], closed_u=True, cap_start=True, cap_end=True)

    return mb.build()


def _build_canopy(nome: str, quality: str) -> NodePath:
    """Bolha de para-brisa aerodinâmica curva e contínua integrada ao bico/tanque."""
    mb = SmoothMeshBuilder(nome, crease_deg=70.0)
    subdiv = 3 if quality == "high" else 2
    ctrl = [
        (0.545, 0.026, 0.348, 0.012, 0.354),
        (0.460, 0.048, 0.356, 0.026, 0.376),
        (0.365, 0.054, 0.352, 0.030, 0.388),
        (0.280, 0.048, 0.336, 0.026, 0.376),
        (0.220, 0.038, 0.302, 0.018, 0.334),
    ]
    dense = catmull_rom_chain(ctrl, subdivs=subdiv)
    rings = []
    for y, hwb, zb, hwt, zt in dense:
        hwm = 0.5 * (hwb + hwt) * 1.10
        zm = zb + (zt - zb) * 0.62
        rings.append([
            (-hwt, y, zt),
            (hwt, y, zt),
            (hwm, y, zm),
            (hwb, y, zb),
            (-hwb, y, zb),
            (-hwm, y, zm),
        ])
    mb.add_loft(rings, closed_u=True, cap_start=True, cap_end=True)
    return mb.build()


def _build_neon_strips(nome: str, quality: str) -> NodePath:
    """Tubos neon contínuos Catmull-Rom decalados fora da carenagem (zero Z-fighting!)."""
    mb = SmoothMeshBuilder(nome, crease_deg=60.0)
    t_segs = 10 if quality == "high" else (8 if quality == "medium" else 6)
    subdiv = 3 if quality == "high" else 2

    # 1) Linha neon lateral principal contínua até a moldura do farol e até o emissor traseiro
    dense_upper = catmull_rom_chain(_UPPER_CONTROL_STATIONS, subdivs=subdiv)
    n_flank = len(dense_upper)
    for sx in (-1.0, 1.0):
        flank_pts = [
            (sx * (st[3] + 0.0075), st[0], st[4] + 0.004)
            for st in dense_upper
        ]
        # Afila suavemente nas duas pontas para encaixe limpo na moldura do farol e na rabeta
        radii = [
            0.0022 if i == 0 else (0.0038 if i == 1 else (0.0032 if i == n_flank - 1 else 0.0064))
            for i in range(n_flank)
        ]
        mb.add_tube(flank_pts, radii, segs=t_segs, scale_x=0.72, scale_z=1.18)

        # 2) Filete neon inferior da quilha (curvo, acompanhando o contorno do motor)
        belly_pts = catmull_rom_chain(
            [
                (sx * 0.064, 0.305, 0.122),
                (sx * 0.094, 0.230, 0.112),
                (sx * 0.096, 0.145, 0.110),
                (sx * 0.080, 0.055, 0.118),
            ],
            subdivs=2,
        )
        b_rad = [0.0032 if (i == 0 or i == len(belly_pts) - 1) else 0.0054 for i in range(len(belly_pts))]
        mb.add_tube(belly_pts, b_rad, segs=t_segs)

    # 3) Espinha dorsal traseira afilada nas extremidades (sem ponta rombuda no meio do banco)
    spine_slice = dense_upper[int(len(dense_upper) * 0.64) :]
    spine_pts = [(0.0, st[0], st[8] + 0.0065) for st in spine_slice]
    if len(spine_pts) >= 3:
        s_rad = [
            0.0020 if i == 0 else (0.0030 if i == len(spine_pts) - 1 else 0.0058)
            for i in range(len(spine_pts))
        ]
        mb.add_tube(spine_pts, s_rad, segs=t_segs)

    # 4) Emissor traseiro vertical integrado atrás da roda traseira (y = -0.405)
    mb.add_tube(
        [
            (0.0, -0.402, 0.102),
            (0.0, -0.412, 0.165),
            (0.0, -0.405, 0.228),
        ],
        [0.009, 0.013, 0.009],
        segs=t_segs,
        scale_x=1.25,
        scale_z=0.75,
    )

    return mb.build()


def _build_headlight_bar(nome: str) -> NodePath:
    """Fenda projetora LED horizontal afiada embutida sob a sobrancelha do bico."""
    mb = SmoothMeshBuilder(nome, crease_deg=60.0)
    # Lâmina fina horizontal em arco seguindo exatamente o chanfro do bico (zero coração/blob)
    pts = catmull_rom_chain(
        [
            (-0.044, 0.682, 0.236),
            (-0.022, 0.706, 0.232),
            (0.0, 0.713, 0.230),
            (0.022, 0.706, 0.232),
            (0.044, 0.682, 0.236),
        ],
        subdivs=2,
    )
    radii = [0.0030 if (i == 0 or i == len(pts) - 1) else 0.0062 for i in range(len(pts))]
    mb.add_tube(pts, radii, segs=8, scale_x=1.15, scale_z=0.68)
    return mb.build()


def _build_thruster_plume(nome: str) -> NodePath:
    """Jato de plasma traseiro em dupla camada (núcleo incandescente + aura) ancorado em y=0."""
    root = NodePath(nome)
    # Camada interna (núcleo branco-ciano de alta energia claramente visível no bocal)
    mb_core = SmoothMeshBuilder(f"{nome}_core", crease_deg=70.0)
    mb_core.add_tube(
        [
            (0.0, 0.0, 0.0),
            (0.0, -0.036, 0.0),
            (0.0, -0.088, -0.001),
        ],
        [0.015, 0.009, 0.0014],
        segs=10,
        cap_ends=False,
    )
    core_np = mb_core.build()
    core_np.reparentTo(root)
    core_np.setColorScale(1.0, 1.0, 1.0, 0.96)

    # Camada externa (pluma suave mais longa na cor da moto)
    mb_aura = SmoothMeshBuilder(f"{nome}_aura", crease_deg=70.0)
    mb_aura.add_tube(
        [
            (0.0, 0.0, 0.0),
            (0.0, -0.064, -0.001),
            (0.0, -0.155, -0.003),
        ],
        [0.027, 0.016, 0.0018],
        segs=10,
        cap_ends=False,
    )
    aura_np = mb_aura.build()
    aura_np.reparentTo(root)
    aura_np.setColorScale(0.92, 0.96, 1.0, 0.58)
    return root


def _build_highlight_ring(nome: str, quality: str, tex: Texture | None = None) -> NodePath:
    """Projeção luminosa integrada no piso para destacar `my_pid` (sem anel chapado)."""
    aura_tex = tex if tex is not None else _tex_player_aura()
    return _build_textured_quad(nome, -0.62, 0.62, -0.52, 0.86, aura_tex)


def _make_chassis_material(alive: bool) -> Material:
    if alive:
        return make_metallic_material(
            ambient=(0.10, 0.13, 0.19),
            diffuse=(0.14, 0.18, 0.26),
            specular=(0.82, 0.90, 1.00),
            shininess=112.0,
        )
    return make_metallic_material(
        ambient=(0.10, 0.11, 0.14),
        diffuse=(0.14, 0.15, 0.18),
        specular=(0.28, 0.32, 0.38),
        shininess=22.0,
    )


def _make_emissive_material(color: tuple[float, float, float], intensity: float = 1.25) -> Material:
    return make_emissive_material(color, intensity=intensity)


@dataclass
class _BikeVisual:
    pid: int
    color: tuple[float, float, float]
    root: NodePath
    ground_fx: NodePath
    body_pivot: NodePath
    chassis: NodePath
    canopy: NodePath
    strips: NodePath
    headlight: NodePath
    headlight_cone: NodePath | None
    underglow: NodePath
    highlight: NodePath
    front_wheel: NodePath
    rear_wheel: NodePath
    front_rim: NodePath
    rear_rim: NodePath
    name_anchor: NodePath
    front_tire: NodePath | None = None
    rear_tire: NodePath | None = None
    thruster: NodePath | None = None
    pilot: PilotVisual | None = None
    name_np: NodePath | None = None
    label_text: str = ""
    wheel_pitch_deg: float = 0.0
    alive: bool = True
    dead_reason: str | None = None
    glitch_t: float = 0.0
    ghost_visual_active: bool = False
    is_real_asset: bool = False
    real_chassis_nodes: tuple[NodePath, ...] = ()
    real_neon_nodes: tuple[NodePath, ...] = ()
    envelope_xz: tuple[tuple[float, float], ...] = _DEFAULT_ENVELOPE_XZ
    contact_half_width: float = _PROC_CONTACT_HALF_WIDTH


class BikeManager:
    """Cria, orienta, inclina e destrói as motos 3D cinematográficas no grafo de cena."""

    def __init__(self, base, scene, quality: str = "medium", *, use_real_asset: bool = True) -> None:
        self.base = base
        self.scene = scene
        q = str(quality or "medium").strip().lower()
        self.quality = q if q in QUALITY_LEVELS else "medium"
        self._destroyed = False

        self.root = base.render.attachNewNode("dualnode_bikes_root")
        self._bikes: dict[int, _BikeVisual] = {}
        self._my_pid: int | None = None
        self._names: dict[int, str] = {}
        self._anim_t: float = 0.0
        self._last_apply_mono: float | None = None
        self._last_camera_mode: str = "OVERVIEW"

        self._refl_mask = getattr(scene, "refl_mask", BitMask32.bit(REFL_CAM_BIT))
        self._ascii_atlas = make_ascii_atlas_texture()
        self._tex_glow = _tex_underglow()
        self._tex_aura = _tex_player_aura()
        self._tex_cone = _tex_headlight_cone() if self.quality != "low" else None
        self._mat_chassis_alive = _make_chassis_material(True)
        self._mat_chassis_dead = _make_chassis_material(False)
        self._mat_emissive_dead = Material()
        self._mat_emissive_dead.setEmission((0.0, 0.0, 0.0, 1.0))

        self._real_template = (
            load_moto_template(getattr(base, "loader", None))
            if use_real_asset
            else None
        )
        self._real_envelope_xz: tuple[tuple[float, float], ...] | None = None
        self._proc_envelope_xz: tuple[tuple[float, float], ...] | None = None
        if self._real_template is not None:
            hero_lod = self._real_template.find("**/hero_lod")
            env_src = hero_lod if not hero_lod.isEmpty() else self._real_template
            self._real_envelope_xz = compute_lower_envelope_xz(
                _extract_node_xz_points(env_src, self._real_template)
            )

        self._bike_shader = None
        self._glitch_emissive_shader = None
        self._real_neon_shader = None
        if self.quality != "low" and getattr(scene, "_use_glsl", False):
            try:
                self._bike_shader = Shader.make(Shader.SL_GLSL, _BIKE_VERT, _BIKE_FRAG)
                self._glitch_emissive_shader = Shader.make(
                    Shader.SL_GLSL, _BIKE_VERT, _GLITCH_EMISSIVE_FRAG
                )
                self._real_neon_shader = Shader.make(
                    Shader.SL_GLSL, _REAL_NEON_VERT, _REAL_NEON_FRAG
                )
            except Exception as exc:
                _log.warning("Shader metálico de moto indisponível; usando material fixo: %s", exc)
                self._bike_shader = None
                self._glitch_emissive_shader = None
                self._real_neon_shader = None

    def set_meta(
        self,
        my_pid=_UNSET,
        names=_UNSET,
    ) -> None:
        """Atualiza `my_pid` (aura no piso) e nomes exibidos nas etiquetas."""
        if my_pid is not _UNSET:
            self._my_pid = my_pid
        if names is not _UNSET:
            clean_names: dict[int, str] = {}
            for k, v in (names or {}).items():
                try:
                    clean_names[int(k)] = str(v)
                except (TypeError, ValueError):
                    continue
            self._names = clean_names
        self._sync_meta_visuals()

    def _apply_metallic_shader(
        self,
        np: NodePath,
        *,
        base_col: tuple[float, float, float],
        accent_col: tuple[float, float, float],
        shininess: float = 112.0,
        is_tire: bool = False,
    ) -> None:
        if self._bike_shader is None:
            return
        np.setShader(self._bike_shader)
        np.setShaderInput("u_base_col", base_col)
        np.setShaderInput("u_accent_col", accent_col)
        np.setShaderInput("u_damage", 0.0)
        np.setShaderInput("u_glitch", 0.0)
        np.setShaderInput("u_time", 0.0)
        np.setShaderInput("u_shininess", float(shininess))
        np.setShaderInput("u_is_tire", 1.0 if is_tire else 0.0)
        np.setShaderInput("u_no_embers", 0.0)
        np.setShaderInput("u_wheel_phase", 0.0)
        np.setShaderInput("u_ascii_atlas", self._ascii_atlas)

    def spawn(self, pid: int, color: tuple[float, float, float]) -> None:
        """Cria ou reaproveita a malha procedural da lightcycle para o jogador `pid`."""
        if self._destroyed:
            return
        rgb = (float(color[0]), float(color[1]), float(color[2]))
        if pid in self._bikes:
            self._remover_bike(pid)

        segs = _WHEEL_SEGS_BY_QUALITY[self.quality]
        root = self.root.attachNewNode(f"bike_{pid}")
        ground_fx = root.attachNewNode("ground_fx")
        ground_fx.hide(self._refl_mask)
        body_pivot = root.attachNewNode("body_pivot")
        name_anchor = root.attachNewNode("name_anchor")
        name_anchor.setPos(0.0, 0.16, 0.60)
        name_anchor.hide(self._refl_mask)

        if self._real_template is not None:
            model_inst = body_pivot.attachNewNode(f"bike_{pid}_real_asset")
            self._real_template.copyTo(model_inst)

            glossy_nodes = list(model_inst.findAllMatches("**/body_glossy"))
            matte_nodes = list(model_inst.findAllMatches("**/body_matte"))
            fer_nodes = list(model_inst.findAllMatches("**/metal_fer"))
            neon_nodes = list(model_inst.findAllMatches("**/neon_emissive"))

            real_chassis_nodes = tuple(glossy_nodes + matte_nodes + fer_nodes)
            real_neon_nodes = tuple(neon_nodes)

            for gn in glossy_nodes:
                gn.setMaterial(self._mat_chassis_alive, 1)
                self._apply_metallic_shader(
                    gn,
                    base_col=(0.014, 0.016, 0.022),
                    accent_col=(rgb[0] * 0.28, rgb[1] * 0.28, rgb[2] * 0.28),
                    shininess=148.0,
                    is_tire=False,
                )
            for mn in matte_nodes:
                mn.setMaterial(self._mat_chassis_alive, 1)
                self._apply_metallic_shader(
                    mn,
                    base_col=(0.008, 0.009, 0.012),
                    accent_col=(0.04, 0.06, 0.08),
                    shininess=18.0,
                    is_tire=True,
                )
            for fn in fer_nodes:
                fn.setMaterial(self._mat_chassis_alive, 1)
                self._apply_metallic_shader(
                    fn,
                    base_col=(0.14, 0.16, 0.20),
                    accent_col=(0.22, 0.28, 0.34),
                    shininess=88.0,
                    is_tire=False,
                )

            neon_mat = _make_emissive_material(rgb, 1.48)
            for nn in neon_nodes:
                nn.setLightOff()
                nn.setMaterial(neon_mat, 1)
                nn.setColor(rgb[0], rgb[1], rgb[2], 1.0)
                if self._real_neon_shader is not None:
                    nn.setShader(self._real_neon_shader)
                    nn.setShaderInput("u_neon_color", rgb)
                    nn.setShaderInput("u_intensity", 1.28)
                    nn.setShaderInput("u_time", 0.0)
                    nn.setShaderInput("u_damage", 0.0)
                    nn.setShaderInput("u_wheel_phase", 0.0)
                    nn.setShaderInput("u_ascii_atlas", self._ascii_atlas)

            chassis = glossy_nodes[0] if glossy_nodes else model_inst
            canopy = body_pivot.attachNewNode(f"bike_{pid}_canopy_dummy")
            canopy.hide()
            strips = neon_nodes[0] if neon_nodes else model_inst
            rear_rim = strips
            front_rim = strips
            front_wheel = body_pivot.attachNewNode(f"bike_{pid}_front_wheel_dummy")
            rear_wheel = body_pivot.attachNewNode(f"bike_{pid}_rear_wheel_dummy")
            front_tire = NodePath()
            rear_tire = NodePath()
            headlight = _build_headlight_bar(f"bike_{pid}_headlight")
            headlight.reparentTo(body_pivot)
            headlight.setPos(0.0, 0.005, 0.025)
            headlight.setLightOff()
            hl_col = (
                min(1.0, 0.65 + 0.35 * rgb[0]),
                min(1.0, 0.68 + 0.32 * rgb[1]),
                min(1.0, 0.72 + 0.28 * rgb[2]),
            )
            headlight.setMaterial(_make_emissive_material(hl_col, 1.45), 1)
            headlight.setColor(hl_col[0], hl_col[1], hl_col[2], 1.0)
            thruster = _build_thruster_plume(f"bike_{pid}_thruster")
            thruster.reparentTo(body_pivot)
            thruster.setPos(0.0, -0.735, 0.22)
            thruster.setLightOff()
            thruster.setDepthWrite(False)
            thruster.setTwoSided(True)
            thruster.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.MAdd,
                    ColorBlendAttrib.OIncomingAlpha,
                    ColorBlendAttrib.OOne,
                )
            )
            thruster.setBin("transparent", 16)
            thruster.setColor(
                min(1.0, rgb[0] * 0.62 + 0.38),
                min(1.0, rgb[1] * 0.62 + 0.38),
                min(1.0, rgb[2] * 0.62 + 0.38),
                0.84,
            )
            is_real_asset = True
            envelope_xz = (
                self._real_envelope_xz
                if self._real_envelope_xz is not None
                else _DEFAULT_ENVELOPE_XZ
            )
            contact_half_width = _REAL_CONTACT_HALF_WIDTH
        else:
            real_chassis_nodes = ()
            real_neon_nodes = ()
            is_real_asset = False
            chassis = _build_sculpted_chassis(f"bike_{pid}_chassis", self.quality)
            chassis.reparentTo(body_pivot)
            chassis.setMaterial(self._mat_chassis_alive, 1)
            chassis.setColorScale(0.95, 0.98, 1.0, 1.0)
            self._apply_metallic_shader(
                chassis,
                base_col=(0.075, 0.096, 0.145),
                accent_col=rgb,
                shininess=115.0,
                is_tire=False,
            )

            canopy = _build_canopy(f"bike_{pid}_canopy", self.quality)
            canopy.reparentTo(body_pivot)
            canopy.setTransparency(TransparencyAttrib.MAlpha)
            canopy.setDepthWrite(False)
            canopy.setBin("transparent", 20)
            canopy.setColor(
                0.06 + 0.24 * rgb[0],
                0.10 + 0.24 * rgb[1],
                0.16 + 0.30 * rgb[2],
                0.42,
            )

            strips = _build_neon_strips(f"bike_{pid}_strips", self.quality)
            strips.reparentTo(body_pivot)
            strips.setLightOff()
            strips.setMaterial(_make_emissive_material(rgb, 1.32), 1)
            strips.setColor(rgb[0], rgb[1], rgb[2], 1.0)

            headlight = _build_headlight_bar(f"bike_{pid}_headlight")
            headlight.reparentTo(body_pivot)
            headlight.setLightOff()
            hl_col = (
                min(1.0, 0.65 + 0.35 * rgb[0]),
                min(1.0, 0.68 + 0.32 * rgb[1]),
                min(1.0, 0.72 + 0.28 * rgb[2]),
            )
            headlight.setMaterial(_make_emissive_material(hl_col, 1.45), 1)
            headlight.setColor(hl_col[0], hl_col[1], hl_col[2], 1.0)

            thruster = _build_thruster_plume(f"bike_{pid}_thruster")
            thruster.reparentTo(body_pivot)
            thruster.setPos(0.0, -0.402, 0.165)
            thruster.setLightOff()
            thruster.setDepthWrite(False)
            thruster.setTwoSided(True)
            thruster.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.MAdd,
                    ColorBlendAttrib.OIncomingAlpha,
                    ColorBlendAttrib.OOne,
                )
            )
            thruster.setBin("transparent", 16)
            thruster.setColor(
                min(1.0, rgb[0] * 0.62 + 0.38),
                min(1.0, rgb[1] * 0.62 + 0.38),
                min(1.0, rgb[2] * 0.62 + 0.38),
                0.84,
            )

            rear_wheel, rear_rim = _build_hubless_wheel(
                f"bike_{pid}_rear_wheel", _WHEEL_REAR_R, _WHEEL_REAR_HW, _WHEEL_REAR_IN, segs
            )
            rear_wheel.reparentTo(body_pivot)
            rear_wheel.setPos(0.0, _WHEEL_REAR_Y, _WHEEL_REAR_R)
            rear_tire = rear_wheel.find(f"**/bike_{pid}_rear_wheel_tire")
            if not rear_tire.isEmpty():
                self._apply_metallic_shader(
                    rear_tire,
                    base_col=(0.036, 0.042, 0.056),
                    accent_col=rgb,
                    shininess=14.0,
                    is_tire=True,
                )
            rear_rim.setLightOff()
            rear_rim.setMaterial(_make_emissive_material(rgb, 1.28), 1)
            rear_rim.setColor(rgb[0], rgb[1], rgb[2], 1.0)

            front_wheel, front_rim = _build_hubless_wheel(
                f"bike_{pid}_front_wheel", _WHEEL_FRONT_R, _WHEEL_FRONT_HW, _WHEEL_FRONT_IN, segs
            )
            front_wheel.reparentTo(body_pivot)
            front_wheel.setPos(0.0, _WHEEL_FRONT_Y, _WHEEL_FRONT_R)
            front_tire = front_wheel.find(f"**/bike_{pid}_front_wheel_tire")
            if not front_tire.isEmpty():
                self._apply_metallic_shader(
                    front_tire,
                    base_col=(0.036, 0.042, 0.056),
                    accent_col=rgb,
                    shininess=14.0,
                    is_tire=True,
                )
            front_rim.setLightOff()
            front_rim.setMaterial(_make_emissive_material(rgb, 1.28), 1)
            front_rim.setColor(rgb[0], rgb[1], rgb[2], 1.0)
            if self._proc_envelope_xz is None:
                proc_pts = (
                    _extract_node_xz_points(chassis, body_pivot)
                    + _extract_node_xz_points(rear_wheel, body_pivot)
                    + _extract_node_xz_points(front_wheel, body_pivot)
                )
                self._proc_envelope_xz = compute_lower_envelope_xz(proc_pts)
            envelope_xz = self._proc_envelope_xz
            contact_half_width = _PROC_CONTACT_HALF_WIDTH

        underglow = _build_textured_quad(
            f"bike_{pid}_underglow", -0.44, 0.44, -0.46, 0.78, self._tex_glow
        )
        underglow.reparentTo(ground_fx)
        underglow.setPos(0.0, 0.0, 0.006)
        underglow.setLightOff()
        underglow.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.MAdd,
                ColorBlendAttrib.OIncomingAlpha,
                ColorBlendAttrib.OOne,
            )
        )
        underglow.setDepthWrite(False)
        underglow.setBin("transparent", 5)
        underglow.setColorScale(rgb[0], rgb[1], rgb[2], 0.40 if self.quality != "high" else 0.46)

        headlight_cone = None
        if self._tex_cone is not None:
            headlight_cone = _build_textured_quad(
                f"bike_{pid}_hl_cone", -0.34, 0.34, 0.68, 1.56, self._tex_cone
            )
            headlight_cone.reparentTo(ground_fx)
            headlight_cone.setPos(0.0, 0.0, 0.010)
            headlight_cone.setLightOff()
            headlight_cone.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.MAdd,
                    ColorBlendAttrib.OIncomingAlpha,
                    ColorBlendAttrib.OOne,
                )
            )
            headlight_cone.setDepthWrite(False)
            headlight_cone.setBin("transparent", 6)
            headlight_cone.setColorScale(hl_col[0], hl_col[1], hl_col[2], 0.24)

        highlight = _build_highlight_ring(f"bike_{pid}_highlight", self.quality, self._tex_aura)
        highlight.reparentTo(ground_fx)
        highlight.setPos(0.0, 0.0, 0.008)
        highlight.setLightOff()
        highlight.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.MAdd,
                ColorBlendAttrib.OIncomingAlpha,
                ColorBlendAttrib.OOne,
            )
        )
        highlight.setDepthWrite(False)
        highlight.setBin("transparent", 7)
        highlight.setColorScale(
            min(1.0, rgb[0] * 0.75 + 0.25),
            min(1.0, rgb[1] * 0.75 + 0.25),
            min(1.0, rgb[2] * 0.75 + 0.25),
            0.34,
        )
        highlight.hide()

        pilot = build_pilot(
            pid,
            body_pivot,
            rgb,
            self.quality,
            bike_shader=self._bike_shader,
            real_cockpit=is_real_asset,
            ascii_atlas=self._ascii_atlas,
        )

        vis = _BikeVisual(
            pid=pid,
            color=rgb,
            root=root,
            ground_fx=ground_fx,
            body_pivot=body_pivot,
            chassis=chassis,
            canopy=canopy,
            strips=strips,
            headlight=headlight,
            headlight_cone=headlight_cone,
            underglow=underglow,
            highlight=highlight,
            front_wheel=front_wheel,
            rear_wheel=rear_wheel,
            front_rim=front_rim,
            rear_rim=rear_rim,
            name_anchor=name_anchor,
            front_tire=front_tire if not front_tire.isEmpty() else None,
            rear_tire=rear_tire if not rear_tire.isEmpty() else None,
            thruster=thruster,
            pilot=pilot,
            is_real_asset=is_real_asset,
            real_chassis_nodes=real_chassis_nodes,
            real_neon_nodes=real_neon_nodes,
            envelope_xz=envelope_xz,
            contact_half_width=contact_half_width,
        )
        self._bikes[pid] = vis
        self._atualizar_etiqueta(vis)
        self._atualizar_destaque(vis)

    def apply(
        self,
        poses: dict[int, Pose],
        frame: FrameState | None = None,
        dt: float = 0.0,
        camera_mode: str = "OVERVIEW",
    ) -> None:
        """Atualiza posição, heading, roll, rotação das rodas, pulso, propulsor e glitch."""
        if self._destroyed:
            return
        cam_norm = str(camera_mode or "OVERVIEW").strip().upper()
        cam_changed = cam_norm != self._last_camera_mode
        self._last_camera_mode = cam_norm
        now_mono = time.monotonic()
        if dt > 0.0:
            eff_dt = min(float(dt), 0.15)
        elif self._last_apply_mono is not None:
            eff_dt = max(0.0, min(now_mono - self._last_apply_mono, 0.1))
        else:
            eff_dt = 0.0
        self._last_apply_mono = now_mono
        self._anim_t += eff_dt

        if frame is not None:
            meta_mudou = (
                (frame.my_pid is not None and frame.my_pid != self._my_pid)
                or (bool(frame.names) and frame.names != self._names)
            )
            if frame.my_pid is not None:
                self._my_pid = frame.my_pid
            if frame.names:
                clean_names: dict[int, str] = {}
                for k, v in frame.names.items():
                    try:
                        clean_names[int(k)] = str(v)
                    except (TypeError, ValueError):
                        continue
                self._names = clean_names
            if meta_mudou or cam_changed:
                self._sync_meta_visuals()
        elif cam_changed:
            self._sync_meta_visuals()

        for pid, pose in poses.items():
            vis = self._bikes.get(pid)
            if vis is None:
                self.spawn(pid, player_color(pid))
                vis = self._bikes[pid]
                self._sync_label_visibility(vis)
                self._sync_pilot_visibility(vis)

            wx, wy = self.scene.grid_to_world(pose.x, pose.y)
            vis.root.setPos(wx, wy, 0.0)
            vis.root.setH(pose.heading_deg)
            if vis.alive:
                ox, oz = compute_lean_pivot_transform(
                    pose.roll_deg, vis.envelope_xz, vis.contact_half_width
                )
                vis.body_pivot.setPos(ox, 0.0, oz)
                vis.body_pivot.setR(pose.roll_deg)
                vis.body_pivot.setP(0.0)

            if not pose.alive and vis.alive:
                reason = None
                if frame is not None and pid in frame.bikes:
                    reason = frame.bikes[pid].reason
                self.kill(pid, reason)

            if self._bike_shader is not None:
                if vis.is_real_asset:
                    for cn in vis.real_chassis_nodes:
                        cn.setShaderInput("u_time", self._anim_t)
                    if self._real_neon_shader is not None:
                        for nn in vis.real_neon_nodes:
                            nn.setShaderInput("u_time", self._anim_t)
                else:
                    vis.chassis.setShaderInput("u_time", self._anim_t)

            if vis.alive:
                update_pilot_pose(
                    vis.pilot,
                    pose.roll_deg,
                    self._anim_t,
                    has_shader=(self._bike_shader is not None),
                    turn_rate_deg_s=getattr(pose, "turn_rate_deg_s", 0.0),
                    speed=pose.speed,
                )
                if pose.speed > 1e-4 and eff_dt > 0.0:
                    d_rad = (pose.speed * eff_dt) / _WHEEL_REAR_R
                    vis.wheel_pitch_deg = (vis.wheel_pitch_deg - math.degrees(d_rad)) % 360.0
                    vis.rear_wheel.setP(vis.wheel_pitch_deg)
                    vis.front_wheel.setP(vis.wheel_pitch_deg * (_WHEEL_REAR_R / _WHEEL_FRONT_R))

                if self._bike_shader is not None:
                    wheel_phase_rad = math.radians(vis.wheel_pitch_deg)
                    if vis.is_real_asset:
                        for cn in vis.real_chassis_nodes:
                            cn.setShaderInput("u_wheel_phase", wheel_phase_rad)
                        if self._real_neon_shader is not None:
                            for nn in vis.real_neon_nodes:
                                nn.setShaderInput("u_wheel_phase", wheel_phase_rad)
                    else:
                        vis.chassis.setShaderInput("u_wheel_phase", wheel_phase_rad)
                        if not vis.front_tire.isEmpty():
                            vis.front_tire.setShaderInput("u_wheel_phase", wheel_phase_rad)
                        if not vis.rear_tire.isEmpty():
                            vis.rear_tire.setShaderInput("u_wheel_phase", wheel_phase_rad)

                pulso = 0.86 + 0.14 * math.sin(self._anim_t * 6.5 + pid * 1.3)
                r, g, b = vis.color
                hl_r = min(1.0, (0.60 + 0.40 * r) * pulso)
                hl_g = min(1.0, (0.64 + 0.36 * g) * pulso)
                hl_b = min(1.0, (0.68 + 0.32 * b) * pulso)
                vis.headlight.setColorScale(hl_r, hl_g, hl_b, 1.0)
                if vis.headlight_cone is not None:
                    vis.headlight_cone.setColorScale(hl_r, hl_g, hl_b, 0.24 * pulso)

                ghost_on = bool(frame is not None and getattr(frame, "ghost_timers", {}).get(pid, 0) > 0)
                speed_on = bool(frame is not None and getattr(frame, "speed_timers", {}).get(pid, 0) > 0)

                if ghost_on:
                    pulse_a = 0.44 + 0.14 * math.sin(self._anim_t * 14.0 + pid)
                    self._set_ghost_visual(vis, True, pulse_a)
                elif vis.ghost_visual_active:
                    self._set_ghost_visual(vis, False)

                if vis.thruster is not None:
                    if speed_on:
                        vis.thruster.show()
                        t_pulse = 0.88 + 0.24 * math.sin(self._anim_t * 36.0 + pid * 2.1)
                        sy = 1.85 * t_pulse
                        vis.thruster.setScale(1.15, sy, 1.15)
                        vis.thruster.setColorScale(1.0, 0.94, 0.65, 0.88)
                    elif pose.speed > 0.25:
                        vis.thruster.show()
                        t_pulse = 0.84 + 0.24 * math.sin(self._anim_t * 28.0 + pid * 2.1)
                        sy = min(1.45, 0.72 + 0.042 * pose.speed) * t_pulse
                        vis.thruster.setScale(1.0, sy, 1.0)
                        vis.thruster.setColorScale(1.0, 1.0, 1.0, 0.50 + 0.22 * t_pulse)
                    else:
                        vis.thruster.hide()

                if pid == self._my_pid:
                    escala_aura = 1.0 + 0.04 * math.sin(self._anim_t * 3.8)
                    vis.highlight.setScale(escala_aura)
            elif vis.dead_reason == "DISC":
                self._animar_glitch_disc(vis, eff_dt)

    def _set_ghost_visual(self, vis: _BikeVisual, active: bool, pulse_a: float = 1.0) -> None:
        """Aplica ou limpa transparência e glitch do modo Sem Colisão."""
        if active:
            vis.ghost_visual_active = True
            vis.body_pivot.setTransparency(TransparencyAttrib.M_alpha)
            vis.body_pivot.setAlphaScale(pulse_a)
            glitch_val = 0.28
        else:
            vis.ghost_visual_active = False
            vis.body_pivot.setAlphaScale(1.0)
            vis.body_pivot.clearTransparency()
            glitch_val = 0.0

        if self._bike_shader is not None:
            if vis.is_real_asset:
                for cn in vis.real_chassis_nodes:
                    cn.setShaderInput("u_glitch", glitch_val)
            else:
                vis.chassis.setShaderInput("u_glitch", glitch_val)
                for tire in (vis.front_tire, vis.rear_tire):
                    if tire is not None and not tire.isEmpty():
                        tire.setShaderInput("u_glitch", glitch_val)

    def kill(self, pid: int, reason: str | None = None) -> None:
        """Aplica estado visual de eliminação (destroço tombado chamuscado ou holograma DISC)."""
        vis = self._bikes.get(pid)
        if vis is None:
            return
        if not vis.alive and vis.dead_reason == reason:
            return

        if vis.ghost_visual_active:
            self._set_ghost_visual(vis, False)

        vis.alive = False
        vis.dead_reason = reason
        self._sync_pilot_visibility(vis)

        if reason == "DISC":
            vis.glitch_t = 0.0
            vis.highlight.hide()
            if vis.headlight_cone is not None:
                vis.headlight_cone.hide()
            if vis.thruster is not None:
                vis.thruster.hide()
            # Ativa holograma translúcido ordenado (armadura mantém depthWrite para silhueta nítida!)
            chassis_set = (
                vis.real_chassis_nodes
                if vis.is_real_asset
                else (vis.chassis, vis.front_wheel, vis.rear_wheel)
            )
            emissive_set = (
                tuple(vis.real_neon_nodes) + (vis.headlight,)
                if vis.is_real_asset
                else (vis.strips, vis.front_rim, vis.rear_rim, vis.headlight)
            )
            for np in chassis_set:
                np.setTransparency(TransparencyAttrib.MAlpha)
                np.setDepthWrite(True)
                np.setBin("transparent", 18)
            for em in emissive_set:
                em.setTransparency(TransparencyAttrib.MAlpha)
                em.setDepthWrite(False)
                em.setBin("transparent", 20)
            if self._glitch_emissive_shader is not None:
                for em in emissive_set:
                    em.setShader(self._glitch_emissive_shader)
                    em.setShaderInput("u_accent_col", vis.color)
                    em.setShaderInput("u_tint_scale", (1.0, 1.0, 1.0, 0.85))
                    em.setShaderInput("u_glitch", 0.52)
                    em.setShaderInput("u_time", self._anim_t)
                    em.setShaderInput("u_ascii_atlas", self._ascii_atlas)
            kill_pilot(
                vis.pilot,
                self._mat_chassis_dead,
                self._mat_emissive_dead,
                reason="DISC",
                has_shader=(self._bike_shader is not None),
                glitch_emissive_shader=self._glitch_emissive_shader,
                color=vis.color,
                anim_t=self._anim_t,
                ascii_atlas=self._ascii_atlas,
            )
            return

        # Colisão (WALL, TRAIL, HEAD): destroço tombado chamuscado com fissuras incandescentes
        if vis.is_real_asset:
            for cn in vis.real_chassis_nodes:
                cn.setMaterial(self._mat_chassis_dead, 1)
                cn.setColorScale(0.58, 0.60, 0.66, 1.0)
                if self._bike_shader is not None:
                    cn.setShaderInput("u_damage", 1.0)
            for nn in vis.real_neon_nodes:
                nn.setMaterial(self._mat_emissive_dead, 1)
                nn.setColor(0.15, 0.16, 0.20, 1.0)
                if self._real_neon_shader is not None:
                    nn.setShaderInput("u_damage", 1.0)
        else:
            vis.chassis.setMaterial(self._mat_chassis_dead, 1)
            vis.chassis.setColorScale(0.58, 0.60, 0.66, 1.0)
            if self._bike_shader is not None:
                vis.chassis.setShaderInput("u_damage", 1.0)
                for tire in (vis.front_tire, vis.rear_tire):
                    if tire is not None and not tire.isEmpty():
                        tire.setShaderInput("u_damage", 1.0)
            vis.canopy.setColor(0.10, 0.12, 0.16, 0.28)
            for em in (vis.strips, vis.front_rim, vis.rear_rim):
                em.setMaterial(self._mat_emissive_dead, 1)
                em.setColor(0.15, 0.16, 0.20, 1.0)
                em.setColorScale(1.0, 1.0, 1.0, 1.0)

        # Postura inequívoca de destroço tombado sobre o piso (sem atravessar z=0)
        tilt = 58.0 if (pid % 2 == 0) else -58.0
        vis.body_pivot.setX(0.0)
        vis.body_pivot.setR(tilt)
        vis.body_pivot.setP(-7.0)
        vis.body_pivot.setZ(0.095)

        kill_pilot(
            vis.pilot,
            self._mat_chassis_dead,
            self._mat_emissive_dead,
            reason=reason,
            has_shader=(self._bike_shader is not None),
            color=vis.color,
            anim_t=self._anim_t,
        )

        vis.headlight.hide()
        if vis.headlight_cone is not None:
            vis.headlight_cone.hide()
        if vis.thruster is not None:
            vis.thruster.hide()
        vis.underglow.hide()
        vis.highlight.hide()
        if vis.name_np is not None:
            vis.name_np.setColorScale(0.82, 0.85, 0.92, 0.84)

    def _animar_glitch_disc(self, vis: _BikeVisual, dt: float) -> None:
        vis.glitch_t += dt
        if vis.glitch_t >= _DISC_GLITCH_DURATION:
            vis.root.hide()
            return

        p = vis.glitch_t / _DISC_GLITCH_DURATION
        passo = int(vis.glitch_t * 28.0)
        vis.body_pivot.show()

        # Mantém silhueta holográfica nítida e reconhecível (sem encolher cedo demais!)
        jitter_x = (((passo * 73) % 11) - 5) * 0.011 * (1.0 - p * 0.3)
        jitter_y = (((passo * 37) % 9) - 4) * 0.007 * (1.0 - p * 0.3)
        escala = max(0.70, 1.0 - 0.24 * (p ** 1.8))
        vis.body_pivot.setPos(jitter_x, jitter_y, 0.018 * math.sin(passo * 1.3))
        vis.body_pivot.setScale(escala * (1.0 + 0.10 * math.sin(passo)), escala, escala)

        glitch_val = min(1.0, 0.50 + 0.50 * p)
        if self._bike_shader is not None:
            if vis.is_real_asset:
                for cn in vis.real_chassis_nodes:
                    cn.setShaderInput("u_glitch", glitch_val)
                    cn.setShaderInput("u_time", self._anim_t)
            else:
                vis.chassis.setShaderInput("u_glitch", glitch_val)
                vis.chassis.setShaderInput("u_time", self._anim_t)
                for tire in (vis.front_tire, vis.rear_tire):
                    if tire is not None and not tire.isEmpty():
                        tire.setShaderInput("u_glitch", glitch_val)
                        tire.setShaderInput("u_time", self._anim_t)
        alpha = max(0.32, 0.86 * (1.0 - p * 0.55))
        r, g, b = vis.color
        tint = (0.55, 0.98, 1.0, alpha) if (passo % 2 == 0) else (r * 0.6 + 0.4, g * 0.6 + 0.4, b * 0.6 + 0.4, alpha * 0.88)
        emissive_set = (
            tuple(vis.real_neon_nodes) + (vis.headlight,)
            if vis.is_real_asset
            else (vis.strips, vis.front_rim, vis.rear_rim, vis.headlight)
        )
        if self._glitch_emissive_shader is not None:
            for em in emissive_set:
                em.setShaderInput("u_glitch", glitch_val)
                em.setShaderInput("u_time", self._anim_t)
                em.setShaderInput("u_tint_scale", tint)

        for em in emissive_set:
            em.setColorScale(*tint)
        update_pilot_glitch(
            vis.pilot,
            glitch_val,
            alpha,
            self._anim_t,
            vis.color,
            passo,
            has_shader=(self._bike_shader is not None),
            has_glitch_emissive=(self._glitch_emissive_shader is not None),
        )
        vis.underglow.setColorScale(0.45, 0.92, 1.0, 0.32 * alpha)
        if vis.name_np is not None:
            vis.name_np.setColorScale(0.92, 1.0, 1.0, max(0.90, alpha))

    def _sync_label_visibility(self, vis: _BikeVisual) -> None:
        if vis.name_np is None or vis.name_np.isEmpty():
            return
        is_me = self._my_pid is not None and vis.pid == self._my_pid
        if self._last_camera_mode in ("CHASE", "FIRST_PERSON") and is_me:
            vis.name_np.hide()
        else:
            vis.name_np.show()

    def _sync_pilot_visibility(self, vis: _BikeVisual) -> None:
        if vis.pilot is None or vis.pilot.root is None or vis.pilot.root.isEmpty():
            return
        is_me = self._my_pid is not None and vis.pid == self._my_pid
        if self._last_camera_mode == "FIRST_PERSON" and is_me and vis.alive:
            vis.pilot.root.hide(BitMask32.bit(MAIN_CAM_BIT))
        else:
            vis.pilot.root.show(BitMask32.bit(MAIN_CAM_BIT))

    def _sync_meta_visuals(self) -> None:
        for vis in self._bikes.values():
            self._atualizar_etiqueta(vis)
            self._atualizar_destaque(vis)
            self._sync_label_visibility(vis)
            self._sync_pilot_visibility(vis)

    def _atualizar_destaque(self, vis: _BikeVisual) -> None:
        if vis.alive and self._my_pid is not None and vis.pid == self._my_pid:
            vis.highlight.show()
        else:
            vis.highlight.hide()

    def _atualizar_etiqueta(self, vis: _BikeVisual) -> None:
        nome = self._names.get(vis.pid, f"P{vis.pid}")
        is_me = self._my_pid is not None and vis.pid == self._my_pid
        display_txt = f"{nome} *" if is_me else nome
        if (
            vis.name_np is not None
            and vis.label_text == nome
            and getattr(vis, "_label_is_me", None) == is_me
        ):
            return
        if vis.name_np is not None:
            vis.name_np.removeNode()
            vis.name_np = None

        tn = TextNode(f"bike_{vis.pid}_label")
        font = tn.getFont()
        if font is not None and hasattr(font, "makeCopy") and hasattr(font, "setPixelsPerUnit"):
            if not hasattr(self, "_label_font"):
                fcopy = font.makeCopy()
                fcopy.clear()
                fcopy.setPixelsPerUnit(72)
                self._label_font = fcopy
            tn.setFont(self._label_font)
        tn.setText(display_txt)
        tn.setAlign(TextNode.ACenter)
        r, g, b = vis.color
        tn.setTextColor(
            min(1.0, r * 0.32 + 0.68),
            min(1.0, g * 0.32 + 0.68),
            min(1.0, b * 0.32 + 0.68),
            0.98,
        )
        tn.setShadow(0.06, 0.06)
        tn.setShadowColor(0.0, 0.0, 0.0, 0.98)

        grp = vis.name_anchor.attachNewNode(f"bike_{vis.pid}_label_grp")
        grp.setScale(0.126 if is_me else 0.118)
        grp.setBillboardPointEye()
        grp.setLightOff()

        # Fundo obsidian discreto (alpha <= 0.35) centralizado no corpo dos glifos + filete neon rente à base
        left = tn.getLeft() - 0.28
        right = tn.getRight() + 0.28
        bottom = -0.14
        top = max(tn.getTop() + 0.22, 0.86)
        if right > left and top > bottom:
            cm_bg = CardMaker(f"bike_{vis.pid}_lbl_bg")
            cm_bg.setFrame(left, right, bottom, top)
            bg_np = grp.attachNewNode(cm_bg.generate())
            bg_np.setY(0.012)
            bg_np.setTransparency(TransparencyAttrib.MAlpha)
            bg_np.setColor(0.005, 0.012, 0.032, 0.32)
            bg_np.setDepthWrite(False)
            bg_np.setBin("transparent", 29)

            cm_bar = CardMaker(f"bike_{vis.pid}_lbl_bar")
            cm_bar.setFrame(left, right, bottom - 0.055, bottom)
            bar_np = grp.attachNewNode(cm_bar.generate())
            bar_np.setY(0.006)
            bar_np.setTransparency(TransparencyAttrib.MAlpha)
            bar_np.setColor(r, g, b, 0.92 if vis.alive else 0.62)
            bar_np.setDepthWrite(False)
            bar_np.setBin("transparent", 29)

        txt_np = grp.attachNewNode(tn.generate())
        txt_np.setTransparency(TransparencyAttrib.MAlpha)
        txt_np.setDepthWrite(False)
        txt_np.setBin("transparent", 30)
        if not vis.alive:
            grp.setColorScale(0.86, 0.89, 0.95, 0.90)
        vis.name_np = grp
        vis.label_text = nome
        vis._label_is_me = is_me

    def _remover_bike(self, pid: int) -> None:
        vis = self._bikes.pop(pid, None)
        if vis is not None:
            vis.root.removeNode()

    def active_bike_lights(
        self,
        frame: FrameState | None = None,
    ) -> list[tuple[float, float, float, float, float, float, float]]:
        """Retorna luzes de piso integradas para cada moto viva `(wx, wy, rad, r, g, b, is_local)`."""
        lights: list[tuple[float, float, float, float, float, float, float]] = []
        my_pid = frame.my_pid if frame is not None and frame.my_pid is not None else self._my_pid
        for pid, vis in sorted(self._bikes.items()):
            if not vis.alive or vis.root.isEmpty() or vis.root.isHidden():
                continue
            p = vis.root.getPos()
            r, g, b = vis.color
            is_local = 1.0 if (my_pid is not None and pid == my_pid) else 0.0
            rad = 1.25 if is_local > 0.5 else 0.95
            lights.append((float(p.x), float(p.y), rad, r, g, b, is_local))
        return lights

    def destroy(self) -> None:
        """Remove todas as motos criadas da cena sem vazamentos."""
        if self._destroyed:
            return
        self._destroyed = True
        for pid in list(self._bikes.keys()):
            self._remover_bike(pid)
        if self.root is not None and not self.root.isEmpty():
            self.root.removeNode()
        self._bike_shader = None
        self._glitch_emissive_shader = None
        self._real_neon_shader = None
        self._ascii_atlas = None
        self._tex_glow = None
        self._tex_aura = None
        self._tex_cone = None
        self.base = None
        self.scene = None


__all__ = [
    "BikeManager",
    "compute_lower_envelope_xz",
    "compute_lean_pivot_transform",
]
