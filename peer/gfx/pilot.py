"""Piloto futurista articulado de proporções reais acoplado às lightcycles 3D.

Módulo puro no topo (sem importar Panda3D até `build_pilot()`). Constrói um
piloto em postura aerodinâmica esportiva agressiva (~58° colado ao tanque):
- Tronco-pelve esculpido contínuo em loft 12 pontos (sem juntas de esfera),
  com disco de identidade metálico sólido nas costas + anéis neon;
- Braços (braço superior >= antebraço, cotovelo suave sem dobra) e pernas
  (coxa >= canela, joelhos encaixados no tanque, tornozelo/bota 12-pontos
  arredondada apoiada *sobre* as pedaleiras visíveis) em lofts contínuos;
- Capacete aerodinâmico proporcional com visor esportivo envolvente afilado
  com brilho de vidro blindado (shader Fresnel + moldura escura);
- Traje escuro tático com circuitos finos 100% visíveis (peito/clavícula em V,
  ombro, braço externo, coxa/canela/bota e coluna dividida no disco dorsal).
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from peer.gfx.ascii_textures import GLSL_ASCII_HELPER, make_ascii_atlas_texture
from peer.gfx.mesh_builder import (
    SmoothMeshBuilder,
    catmull_rom_chain,
    make_emissive_material,
    make_metallic_material,
)

_VISOR_VERT = """#version 120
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
    vec4 mv = p3d_ModelViewMatrix * p3d_Vertex;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_view_pos = mv.xyz;
    v_view_n = normalize(p3d_NormalMatrix * p3d_Normal);
    v_local_pos = p3d_Vertex.xyz;
    v_local_n = normalize(p3d_Normal);
}
"""

_VISOR_FRAG = """#version 120
uniform vec3 u_visor_col;
varying vec3 v_view_pos;
varying vec3 v_view_n;
varying vec3 v_local_pos;
varying vec3 v_local_n;
""" + GLSL_ASCII_HELPER + """
void main() {
    vec3 N = normalize(v_view_n);
    vec3 V = normalize(-v_view_pos);
    vec3 L = normalize(vec3(0.42, 0.35, 0.84));
    vec3 H = normalize(L + V);
    float fresnel = pow(1.0 - max(dot(N, V), 0.0), 2.4);
    float spec = pow(max(dot(N, H), 0.0), 96.0) * 0.72;
    vec3 core = u_visor_col * (0.62 + 0.58 * (1.0 - fresnel * 0.4));
    vec3 rim = mix(u_visor_col, vec3(0.90, 0.98, 1.0), 0.65) * fresnel * 0.85;
    vec3 col = core + rim + vec3(spec);

    vec2 uv_t = triplanar_ascii_uv(v_local_pos, v_local_n, 28.0);
    vec2 cuv = fract(uv_t);
    float lum = clamp(max(col.r, max(col.g, col.b)) * 0.65, 0.15, 0.99);
    float g_mask = ascii_ramp(lum, cuv);
    col *= mix(0.28, 1.30, g_mask);
    gl_FragColor = vec4(col, 1.0);
}
"""


@dataclass
class PilotVisual:
    """Referências de nós do piloto articulado para animação e troca de estados."""

    root: object
    torso_pivot: object
    head_pivot: object
    suit_armor: object
    helmet: object
    visor: object
    circuits: tuple
    lower_suit: object
    lower_circuits: object


# Pivôs anatômicos calibrados para postura agressiva ~58° colada ao tanque
_HIP_PIVOT = (0.0, 0.036, 0.242)
_HIP_PIVOT_REAL = (0.0, -0.065, 0.348)
_HEAD_PIVOT_LOCAL = (0.0, 0.286, 0.168)  # mundo: (0.0, 0.322, 0.410)


def _loft_limb_chain(
    mb: SmoothMeshBuilder,
    stations: list[tuple[float, float, float, float, float]],
    *,
    segs: int = 12,
    subdivs: int = 2,
) -> None:
    """Constrói membro anatômico contínuo via loft ao longo de `(x, y, z, rx, rz)` sem juntas de esfera."""
    dense = catmull_rom_chain(stations, subdivs=subdivs)
    n = len(dense)
    if n < 2:
        return

    pts = [(s[0], s[1], s[2]) for s in dense]
    tangents: list[tuple[float, float, float]] = []
    for i in range(n):
        if i == 0:
            dx, dy, dz = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1], pts[1][2] - pts[0][2]
        elif i == n - 1:
            dx, dy, dz = pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1], pts[-1][2] - pts[-2][2]
        else:
            dx = pts[i + 1][0] - pts[i - 1][0]
            dy = pts[i + 1][1] - pts[i - 1][1]
            dz = pts[i + 1][2] - pts[i - 1][2]
        mag = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
        tangents.append((dx / mag, dy / mag, dz / mag))

    t0 = tangents[0]
    ref = (1.0, 0.0, 0.0) if abs(t0[0]) < 0.85 else (0.0, 0.0, 1.0)
    bx = t0[1] * ref[2] - t0[2] * ref[1]
    by = t0[2] * ref[0] - t0[0] * ref[2]
    bz = t0[0] * ref[1] - t0[1] * ref[0]
    bm = math.sqrt(bx * bx + by * by + bz * bz) or 1.0
    bx, by, bz = bx / bm, by / bm, bz / bm
    nx = by * t0[2] - bz * t0[1]
    ny = bz * t0[0] - bx * t0[2]
    nz = bx * t0[1] - by * t0[0]

    rings: list[list[tuple[float, float, float]]] = []
    for i in range(n):
        ti = tangents[i]
        if i > 0:
            dot_nt = nx * ti[0] + ny * ti[1] + nz * ti[2]
            px, py, pz = nx - ti[0] * dot_nt, ny - ti[1] * dot_nt, nz - ti[2] * dot_nt
            pm = math.sqrt(px * px + py * py + pz * pz)
            if pm > 1e-6:
                nx, ny, nz = px / pm, py / pm, pz / pm
                bx = ti[1] * nz - ti[2] * ny
                by = ti[2] * nx - ti[0] * nz
                bz = ti[0] * ny - ti[1] * nx
        cx, cy, cz, ra, rb = dense[i]
        ring: list[tuple[float, float, float]] = []
        for s in range(segs):
            ang = (math.tau * s) / segs
            ca, sa = math.cos(ang), math.sin(ang)
            ring.append((
                cx + bx * ca * ra + nx * sa * rb,
                cy + by * ca * ra + ny * sa * rb,
                cz + bz * ca * ra + nz * sa * rb,
            ))
        rings.append(ring)

    mb.add_loft(rings, closed_u=True, cap_start=True, cap_end=True, flip=False)


def _build_lower_body(
    nome: str,
    quality: str,
    *,
    real_cockpit: bool = False,
) -> tuple[object, object]:
    """Constrói pernas contínuas encaixadas no tanque + bota 12-pontos suave SOBRE a pedaleira."""
    segs = 14 if quality == "high" else (12 if quality == "medium" else 8)
    t_segs = 8 if quality != "low" else 6
    subdiv = 3 if quality == "high" else 2

    suit = SmoothMeshBuilder(f"{nome}_lower_suit", crease_deg=54.0)
    circ = SmoothMeshBuilder(f"{nome}_lower_circuits", crease_deg=60.0)

    for sx in (-1.0, 1.0):
        if real_cockpit:
            # Postura prone autentica TRON: quadril (-0.065, 0.348) -> coxa recuada até joelho (-0.185, 0.270) ->
            # panturrilha afilada até a pedaleira traseira (±0.200, -0.435, 0.184)
            leg_stations = [
                (sx * 0.052, -0.065, 0.348, 0.041, 0.039),
                (sx * 0.118, -0.118, 0.314, 0.039, 0.037),
                (sx * 0.162, -0.182, 0.274, 0.034, 0.033),
                (sx * 0.172, -0.212, 0.256, 0.032, 0.031),
                (sx * 0.182, -0.275, 0.236, 0.031, 0.030),
                (sx * 0.192, -0.350, 0.216, 0.026, 0.025),
                (sx * 0.198, -0.415, 0.198, 0.022, 0.022),
            ]
            _loft_limb_chain(suit, leg_stations, segs=segs, subdivs=subdiv)
            boot_ctrl = [
                (-0.472, 0.182, 0.210, 0.020, 0.021),
                (-0.438, 0.178, 0.216, 0.023, 0.025),
                (-0.398, 0.180, 0.208, 0.022, 0.020),
                (-0.360, 0.184, 0.198, 0.015, 0.013),
            ]
            bx_c = sx * 0.200
            leg_circ_pts = [
                (sx * 0.088, -0.062, 0.354),
                (sx * 0.148, -0.118, 0.318),
                (sx * 0.190, -0.182, 0.276),
                (sx * 0.198, -0.214, 0.258),
                (sx * 0.208, -0.278, 0.238),
                (sx * 0.214, -0.352, 0.218),
                (sx * 0.216, -0.415, 0.199),
                (sx * 0.216, -0.435, 0.196),
            ]
        else:
            # Perna contínua descendo suavemente até o colarinho da bota (zero degrau no tornozelo!)
            leg_stations = [
                (sx * 0.044, 0.032, 0.244, 0.037, 0.035),
                (sx * 0.072, 0.095, 0.242, 0.039, 0.037),
                (sx * 0.098, 0.168, 0.236, 0.033, 0.031),
                (sx * 0.106, 0.220, 0.224, 0.029, 0.030),
                (sx * 0.108, 0.192, 0.192, 0.028, 0.028),
                (sx * 0.110, 0.116, 0.160, 0.026, 0.025),
                (sx * 0.112, 0.044, 0.140, 0.022, 0.022),  # encaixa perfeitamente no cano da bota!
            ]
            _loft_limb_chain(suit, leg_stations, segs=segs, subdivs=subdiv)
            boot_ctrl = [
                (0.024, 0.130, 0.156, 0.017, 0.019),
                (0.044, 0.125, 0.160, 0.022, 0.023),
                (0.078, 0.127, 0.152, 0.021, 0.019),
                (0.110, 0.130, 0.143, 0.014, 0.011),
            ]
            bx_c = sx * 0.112
            leg_circ_pts = [
                (sx * 0.084, 0.036, 0.252),
                (sx * 0.114, 0.098, 0.248),
                (sx * 0.135, 0.168, 0.240),
                (sx * 0.138, 0.218, 0.224),
                (sx * 0.139, 0.184, 0.190),
                (sx * 0.138, 0.116, 0.162),
                (sx * 0.136, 0.052, 0.143),
                (sx * 0.134, 0.094, 0.137),
            ]

        dense_boot = catmull_rom_chain(boot_ctrl, subdivs=subdiv)
        boot_rings = []
        for by, zb, zt, hwb, hwt in dense_boot:
            zm = zb + (zt - zb) * 0.52
            zu = zb + (zt - zb) * 0.82
            zl = zb + (zt - zb) * 0.20
            hwm = max(hwb, hwt) * 1.05
            boot_rings.append([
                (bx_c, by, zt + 0.002),
                (bx_c + hwt * 0.80, by, zt),
                (bx_c + hwm * 0.96, by, zu),
                (bx_c + hwm, by, zm),
                (bx_c + hwb * 0.96, by, zl),
                (bx_c + hwb * 0.78, by, zb),
                (bx_c, by, zb),
                (bx_c - hwb * 0.78, by, zb),
                (bx_c - hwb * 0.96, by, zl),
                (bx_c - hwm, by, zm),
                (bx_c - hwm * 0.96, by, zu),
                (bx_c - hwt * 0.80, by, zt),
            ])
        suit.add_loft(boot_rings, closed_u=True, cap_start=True, cap_end=True, flip=True)

        # Circuito neon 100% externo ao longo de TODA a coxa, joelho, canela e bota (nunca enterrado!)
        leg_circ = catmull_rom_chain(leg_circ_pts, subdivs=2)
        end_r = 0.0010 if real_cockpit else 0.0014
        mid_r = 0.0018 if real_cockpit else 0.0028
        c_rad = [end_r if (i == 0 or i == len(leg_circ) - 1) else mid_r for i in range(len(leg_circ))]
        circ.add_tube(leg_circ, c_rad, segs=t_segs)

    return suit.build(), circ.build()


def _build_upper_body(
    nome: str,
    quality: str,
    *,
    real_cockpit: bool = False,
) -> tuple[object, object]:
    """Constrói tronco 12-pontos em tuck ~58°, disco sólido dorsal, braços suaves e circuitos visíveis.

    Coordenadas locais relativas a `_HIP_PIVOT = (0.0, 0.036, 0.242)`.
    """
    segs = 14 if quality == "high" else (12 if quality == "medium" else 8)
    t_segs = 8 if quality != "low" else 6
    subdiv = 3 if quality == "high" else 2

    suit = SmoothMeshBuilder(f"{nome}_upper_suit", crease_deg=54.0)
    circ = SmoothMeshBuilder(f"{nome}_upper_circuits", crease_deg=60.0)

    # 1) Tronco + pelve contínuos em seção esculpida de 12 pontos
    torso_ctrl = [
        (-0.022, -0.016, 0.028, 0.046, 0.062, 0.048),
        (0.024, -0.010, 0.054, 0.056, 0.070, 0.054),
        (0.086, 0.016, 0.090, 0.054, 0.068, 0.052),
        (0.155, 0.048, 0.128, 0.066, 0.086, 0.068),
        (0.222, 0.082, 0.162, 0.076, 0.100, 0.080),
        (0.266, 0.114, 0.172, 0.052, 0.066, 0.050),
        (0.292, 0.140, 0.176, 0.028, 0.036, 0.026),
    ]
    dense_torso = catmull_rom_chain(torso_ctrl, subdivs=subdiv)
    rings = []
    for ly, zb, zt, hwb, hwm, hwt in dense_torso:
        zm = zb + (zt - zb) * 0.50
        zu = zb + (zt - zb) * 0.80
        zl = zb + (zt - zb) * 0.20
        hwu = hwt * 0.52 + hwm * 0.48
        hwl = hwb * 0.52 + hwm * 0.48
        rings.append([
            (0.0, ly, zt + 0.004),
            (hwt * 0.85, ly, zt),
            (hwu, ly, zu),
            (hwm, ly, zm),
            (hwl, ly, zl),
            (hwb * 0.85, ly, zb),
            (0.0, ly, zb - 0.003),
            (-hwb * 0.85, ly, zb),
            (-hwl, ly, zl),
            (-hwm, ly, zm),
            (-hwu, ly, zu),
            (-hwt * 0.85, ly, zt),
        ])
    suit.add_loft(rings, closed_u=True, cap_start=True, cap_end=True, flip=True)

    # 2) Disco de Identidade metálico sólido chanfrado nas costas + anéis neon
    dc_y, dc_z = 0.155, 0.132
    ny_d, nz_d = -0.45, 0.893
    ty_d, tz_d = nz_d, -ny_d
    disc_segs = 24 if quality != "low" else 14

    d_rings = []
    for r_d, lift in ((0.056, 0.002), (0.054, 0.011), (0.022, 0.013), (0.018, 0.009)):
        ring = []
        for k in range(disc_segs):
            ang = (math.tau * k) / disc_segs
            ca, sa = math.cos(ang), math.sin(ang)
            ring.append((
                ca * r_d,
                dc_y + sa * r_d * ty_d + ny_d * lift,
                dc_z + sa * r_d * tz_d + nz_d * lift,
            ))
        d_rings.append(ring)
    suit.add_loft(d_rings, closed_u=True, cap_start=False, cap_end=True, flip=False)

    for r_ring, tube_r, lift in ((0.050, 0.0036, 0.0125), (0.024, 0.0024, 0.0135)):
        pts_ring = []
        for k in range(disc_segs + 1):
            ang = (math.tau * k) / disc_segs
            ca, sa = math.cos(ang), math.sin(ang)
            pts_ring.append((
                ca * r_ring,
                dc_y + sa * r_ring * ty_d + ny_d * lift,
                dc_z + sa * r_ring * tz_d + nz_d * lift,
            ))
        circ.add_tube(pts_ring, tube_r, segs=t_segs, cap_ends=False)

    # 3) Braços contínuos com proporção real (braço superior ~0.104m >= antebraço ~0.094m) e cotovelo suave!
    for sx in (-1.0, 1.0):
        if real_cockpit:
            # Estende os braços até os punhos do guidão real da TRON MOTO SDC (±0.20, +0.352, 0.403 -> local ±0.176, 0.370, 0.050)
            arm_stations = [
                (sx * 0.092, 0.210, 0.148, 0.033, 0.031),
                (sx * 0.122, 0.214, 0.132, 0.029, 0.028),
                (sx * 0.144, 0.242, 0.092, 0.025, 0.024),
                (sx * 0.156, 0.275, 0.058, 0.023, 0.022),
                (sx * 0.166, 0.320, 0.054, 0.021, 0.020),
                (sx * 0.176, 0.370, 0.050, 0.020, 0.019),
            ]
            _loft_limb_chain(suit, arm_stations, segs=segs, subdivs=subdiv)
            suit.add_capsule(
                (sx * 0.160, 0.378, 0.052),
                (sx * 0.188, 0.362, 0.048),
                0.020,
                0.019,
                segs=segs,
                cap_rings=3,
            )
            arm_circ_pts = [
                (sx * 0.036, 0.256, 0.168),
                (sx * 0.088, 0.234, 0.156),
                (sx * 0.132, 0.216, 0.148),
                (sx * 0.168, 0.242, 0.094),
                (sx * 0.178, 0.275, 0.058),
                (sx * 0.186, 0.320, 0.056),
                (sx * 0.192, 0.366, 0.052),
            ]
        else:
            arm_stations = [
                (sx * 0.088, 0.210, 0.148, 0.032, 0.030),
                (sx * 0.112, 0.204, 0.136, 0.028, 0.027),
                (sx * 0.125, 0.194, 0.096, 0.024, 0.023),
                (sx * 0.130, 0.184, 0.056, 0.022, 0.021),
                (sx * 0.126, 0.228, 0.065, 0.021, 0.020),
                (sx * 0.116, 0.270, 0.075, 0.019, 0.018),
            ]
            _loft_limb_chain(suit, arm_stations, segs=segs, subdivs=subdiv)
            suit.add_capsule(
                (sx * 0.096, 0.288, 0.084),
                (sx * 0.128, 0.262, 0.071),
                0.0185,
                0.0175,
                segs=segs,
                cap_rings=3,
            )
            arm_circ_pts = [
                (sx * 0.036, 0.256, 0.168),
                (sx * 0.082, 0.232, 0.156),
                (sx * 0.122, 0.206, 0.152),
                (sx * 0.151, 0.194, 0.098),
                (sx * 0.154, 0.184, 0.056),
                (sx * 0.149, 0.228, 0.066),
                (sx * 0.136, 0.268, 0.075),
            ]

        chest_to_arm = catmull_rom_chain(arm_circ_pts, subdivs=2)
        ca_rad = [0.0014 if (i == 0 or i == len(chest_to_arm) - 1) else 0.0026 for i in range(len(chest_to_arm))]
        circ.add_tube(chest_to_arm, ca_rad, segs=t_segs)

        # Circuito lateral das costelas/peitoral ligando cintura ao ombro (visível no 3/4!)
        rib_line = catmull_rom_chain(
            [
                (sx * 0.071, 0.082, 0.055),
                (sx * 0.089, 0.155, 0.088),
                (sx * 0.103, 0.215, 0.118),
            ],
            subdivs=2,
        )
        rl_rad = [0.0013 if (i == 0 or i == len(rib_line) - 1) else 0.0023 for i in range(len(rib_line))]
        circ.add_tube(rib_line, rl_rad, segs=t_segs)

        # Circuitos dorsais divididos limpamente na borda inferior e superior do disco de identidade (zero clipping!)
        lower_back = catmull_rom_chain(
            [
                (sx * 0.028, 0.018, 0.054),
                (sx * 0.036, 0.062, 0.082),
                (sx * 0.040, 0.104, 0.108),  # encaixa exatamente na borda inferior do disco!
            ],
            subdivs=2,
        )
        lb_rad = [0.0014 if i == 0 else 0.0024 for i in range(len(lower_back))]
        circ.add_tube(lower_back, lb_rad, segs=t_segs)

        upper_back = catmull_rom_chain(
            [
                (sx * 0.042, 0.204, 0.156),  # sai exatamente da borda superior do disco!
                (sx * 0.048, 0.240, 0.170),
                (sx * 0.038, 0.272, 0.176),
            ],
            subdivs=2,
        )
        ub_rad = [0.0014 if i == len(upper_back) - 1 else 0.0024 for i in range(len(upper_back))]
        circ.add_tube(upper_back, ub_rad, segs=t_segs)

    return suit.build(), circ.build()


def _build_helmet_and_visor(
    nome: str,
    quality: str,
) -> tuple[object, object, object]:
    """Constrói capacete aerodinâmico proporcional + visor envolvente com moldura escura."""
    segs_u = 26 if quality == "high" else (20 if quality == "medium" else 14)
    segs_v = 16 if quality == "high" else (12 if quality == "medium" else 8)
    t_segs = 8 if quality != "low" else 6

    helmet = SmoothMeshBuilder(f"{nome}_helmet", crease_deg=56.0)
    visor = SmoothMeshBuilder(f"{nome}_visor", crease_deg=65.0)
    h_circ = SmoothMeshBuilder(f"{nome}_helmet_circ", crease_deg=60.0)

    helmet.add_capsule((0.0, -0.006, -0.016), (0.0, 0.018, 0.014), 0.024, 0.022, segs=12, cap_rings=2)

    hc = (0.0, 0.036, 0.026)
    rx, ry, rz = 0.048, 0.064, 0.052
    pitch_deg = -16.0
    prad = math.radians(pitch_deg)
    cp, sp = math.cos(prad), math.sin(prad)

    def _helmet_surface_pt(theta: float, phi: float, scale: float = 1.0) -> tuple[float, float, float]:
        cphi, sphi = math.cos(phi), math.sin(phi)
        lx = math.cos(theta) * cphi * rx * scale
        ly = math.sin(theta) * cphi * ry * scale
        lz = sphi * rz * scale
        if ly < 0.0:
            bf = min(1.0, -ly / max(ry * scale, 1e-5))
            ly *= (1.0 + 0.18 * bf)
            lx *= max(0.55, 1.0 - 0.24 * bf)
        if ly > 0.0 and lz < 0.0:
            ff = min(1.0, ly / max(ry * scale, 1e-5))
            df = min(1.0, -lz / max(rz * scale, 1e-5))
            ly += 0.010 * ff * df * scale
            lx *= max(0.68, 1.0 - 0.26 * ff * df)
        ry_p = ly * cp - lz * sp
        rz_p = ly * sp + lz * cp
        return (hc[0] + lx, hc[1] + ry_p, hc[2] + rz_p)

    h_rings = []
    for iv in range(1, segs_v):
        phi = -math.pi * 0.5 + math.pi * (iv / float(segs_v))
        ring = [_helmet_surface_pt((math.tau * iu) / segs_u, phi, 1.0) for iu in range(segs_u)]
        h_rings.append(ring)
    helmet.add_loft(h_rings, closed_u=True, cap_start=True, cap_end=True, flip=True)

    # Moldura escura sutil (brow ridge) em volta da borda superior do visor para profundidade de vidro
    brow_pts = []
    for ic in range(15):
        u_norm = 2.0 * (ic / 14.0) - 1.0
        abs_u = abs(u_norm)
        az_deg = -68.0 * u_norm
        theta = math.pi * 0.5 - math.radians(az_deg)
        brow_deg = 17.5 - 4.0 * (1.0 - abs_u) - 8.0 * (abs_u ** 1.8)
        brow_pts.append(_helmet_surface_pt(theta, math.radians(brow_deg), 1.024))
    helmet.add_tube(brow_pts, 0.0022, segs=6)

    # Visor esportivo envolvente afilado com profundidade especular (shader _VISOR_FRAG)
    v_cols = 18 if quality != "low" else 12
    v_rows = 6
    visor_rings = []
    for ir in range(v_rows):
        v_frac = ir / float(v_rows - 1)
        ring = []
        for ic in range(v_cols):
            u_norm = 2.0 * (ic / float(v_cols - 1)) - 1.0
            abs_u = abs(u_norm)
            az_deg = -66.0 * u_norm
            theta = math.pi * 0.5 - math.radians(az_deg)
            taper = max(0.18, 1.0 - (abs_u ** 1.85) * 0.82)
            brow_center = 16.0 - 4.0 * (1.0 - abs_u)
            cheek_center = -10.0 + 4.0 * (1.0 - abs_u) * 0.4 + 12.0 * (abs_u ** 1.6)
            phi_bot = cheek_center
            phi_top = phi_bot + (brow_center - phi_bot) * taper
            phi_deg = phi_bot + (phi_top - phi_bot) * v_frac
            ring.append(_helmet_surface_pt(theta, math.radians(phi_deg), 1.018))
        visor_rings.append(ring)
    visor.add_loft(visor_rings, closed_u=False, cap_start=False, cap_end=False, flip=True)

    crown_pts = [
        _helmet_surface_pt(math.pi * 0.5, math.radians(22.0 + 115.0 * (k / 12.0)), 1.014)
        for k in range(13)
    ]
    cr_rad = [0.0008 if (i == 0 or i == 12) else 0.0022 for i in range(13)]
    h_circ.add_tube(crown_pts, cr_rad, segs=t_segs)

    for sx in (-1.0, 1.0):
        jaw_pts = []
        for k in range(7):
            t = k / 6.0
            az_deg = sx * (22.0 + 108.0 * t)
            phi_deg = -34.0 + 38.0 * (t ** 1.15)
            jaw_pts.append(_helmet_surface_pt(math.pi * 0.5 - math.radians(az_deg), math.radians(phi_deg), 1.014))
        jr_rad = [0.0008 if (i == 0 or i == 6) else 0.0020 for i in range(7)]
        h_circ.add_tube(jaw_pts, jr_rad, segs=t_segs)

    return helmet.build(), visor.build(), h_circ.build()


def build_pilot(
    pid: int,
    parent,
    color: tuple[float, float, float],
    quality: str,
    *,
    bike_shader=None,
    real_cockpit: bool = False,
    ascii_atlas=None,
) -> PilotVisual:
    """Constrói e acopla o piloto articulado completo sob `parent` (`body_pivot`)."""
    rgb = (float(color[0]), float(color[1]), float(color[2]))
    root = parent.attachNewNode(f"bike_{pid}_pilot")

    lower_suit, lower_circuits = _build_lower_body(
        f"bike_{pid}_pilot", quality, real_cockpit=real_cockpit
    )
    lower_suit.reparentTo(root)
    lower_circuits.reparentTo(root)

    torso_pivot = root.attachNewNode(f"bike_{pid}_pilot_torso")
    torso_pivot.setPos(*(_HIP_PIVOT_REAL if real_cockpit else _HIP_PIVOT))
    if real_cockpit:
        torso_pivot.setScale(1.12, 1.12, 1.10)
    suit_armor, upper_circuits = _build_upper_body(
        f"bike_{pid}_pilot", quality, real_cockpit=real_cockpit
    )
    suit_armor.reparentTo(torso_pivot)
    upper_circuits.reparentTo(torso_pivot)

    head_pivot = torso_pivot.attachNewNode(f"bike_{pid}_pilot_head")
    head_pivot.setPos(*_HEAD_PIVOT_LOCAL)
    helmet, visor, helmet_circuits = _build_helmet_and_visor(f"bike_{pid}_pilot", quality)
    helmet.reparentTo(head_pivot)
    visor.reparentTo(head_pivot)
    helmet_circuits.reparentTo(head_pivot)

    suit_mat = make_metallic_material(
        ambient=(0.055, 0.065, 0.090),
        diffuse=(0.085, 0.098, 0.135),
        specular=(0.36, 0.42, 0.52),
        shininess=42.0,
    )
    helmet_mat = make_metallic_material(
        ambient=(0.075, 0.095, 0.145),
        diffuse=(0.105, 0.132, 0.195),
        specular=(0.90, 0.95, 1.00),
        shininess=128.0,
    )
    visor_col = (
        min(1.0, rgb[0] * 0.78 + 0.22),
        min(1.0, rgb[1] * 0.78 + 0.22),
        min(1.0, rgb[2] * 0.78 + 0.22),
    )
    circ_mat = make_emissive_material(rgb, intensity=1.28)
    visor_mat = make_emissive_material(visor_col, intensity=1.35)

    if bike_shader is not None and ascii_atlas is None:
        ascii_atlas = make_ascii_atlas_texture()

    for s_np in (suit_armor, lower_suit):
        s_np.setMaterial(suit_mat, 1)
        if bike_shader is not None:
            s_np.setShader(bike_shader)
            s_np.setShaderInput("u_base_col", (0.046, 0.056, 0.082))
            s_np.setShaderInput("u_accent_col", rgb)
            s_np.setShaderInput("u_wheel_phase", 0.0)
            s_np.setShaderInput("u_damage", 0.0)
            s_np.setShaderInput("u_glitch", 0.0)
            s_np.setShaderInput("u_time", 0.0)
            s_np.setShaderInput("u_shininess", 42.0)
            s_np.setShaderInput("u_is_tire", 0.0)
            s_np.setShaderInput("u_no_embers", 1.0)
            s_np.setShaderInput("u_ascii_atlas", ascii_atlas)

    helmet.setMaterial(helmet_mat, 1)
    if bike_shader is not None:
        helmet.setShader(bike_shader)
        helmet.setShaderInput("u_base_col", (0.064, 0.082, 0.124))
        helmet.setShaderInput("u_accent_col", rgb)
        helmet.setShaderInput("u_wheel_phase", 0.0)
        helmet.setShaderInput("u_damage", 0.0)
        helmet.setShaderInput("u_glitch", 0.0)
        helmet.setShaderInput("u_time", 0.0)
        helmet.setShaderInput("u_shininess", 128.0)
        helmet.setShaderInput("u_is_tire", 0.0)
        helmet.setShaderInput("u_no_embers", 1.0)
        helmet.setShaderInput("u_ascii_atlas", ascii_atlas)

    visor.setLightOff()
    visor.setMaterial(visor_mat, 1)
    visor.setColor(visor_col[0], visor_col[1], visor_col[2], 1.0)
    if bike_shader is not None:
        from panda3d.core import Shader

        sh_v = Shader.make(Shader.SL_GLSL, _VISOR_VERT, _VISOR_FRAG)
        if sh_v is not None:
            visor.setShader(sh_v)
            visor.setShaderInput("u_visor_col", visor_col)
            visor.setShaderInput("u_ascii_atlas", ascii_atlas)

    for c_np in (upper_circuits, lower_circuits, helmet_circuits):
        c_np.setLightOff()
        c_np.setMaterial(circ_mat, 1)
        c_np.setColor(rgb[0], rgb[1], rgb[2], 1.0)

    return PilotVisual(
        root=root,
        torso_pivot=torso_pivot,
        head_pivot=head_pivot,
        suit_armor=suit_armor,
        helmet=helmet,
        visor=visor,
        circuits=(upper_circuits, helmet_circuits),
        lower_suit=lower_suit,
        lower_circuits=lower_circuits,
    )


def update_pilot_pose(
    pilot: PilotVisual | None,
    roll_deg: float,
    anim_t: float,
    *,
    has_shader: bool,
    turn_rate_deg_s: float = 0.0,
    speed: float = 0.0,
) -> None:
    """Acompanha levemente a curva com o tronco e estabiliza o olhar da cabeça para o ápice."""
    if pilot is None:
        return
    torso_r = max(-4.5, min(4.5, roll_deg * 0.10))
    torso_p = -min(3.5, abs(roll_deg) * 0.085)
    pilot.torso_pivot.setR(torso_r)
    pilot.torso_pivot.setP(torso_p)

    head_r = -max(-24.0, min(24.0, roll_deg * 0.54))
    apex_turn = roll_deg * 0.36 + max(-6.0, min(6.0, turn_rate_deg_s * 0.012))
    head_h = -max(-18.0, min(18.0, apex_turn))
    head_p = min(8.0, abs(roll_deg) * 0.18)
    pilot.head_pivot.setHpr(head_h, head_p, head_r)
    if has_shader:
        for np in (pilot.suit_armor, pilot.lower_suit, pilot.helmet):
            np.setShaderInput("u_time", anim_t)


def kill_pilot(
    pilot: PilotVisual | None,
    mat_dead_armor,
    mat_dead_emissive,
    *,
    reason: str | None = None,
    has_shader: bool = False,
    glitch_emissive_shader=None,
    color: tuple[float, float, float] = (0.0, 0.9, 1.0),
    anim_t: float = 0.0,
    ascii_atlas=None,
) -> None:
    """Sincroniza o piloto com o estado de eliminação (traje apagado/chamuscado ou holograma DISC)."""
    if pilot is None:
        return
    from panda3d.core import TransparencyAttrib

    emissives = (*pilot.circuits, pilot.lower_circuits, pilot.visor)
    armors = (pilot.suit_armor, pilot.lower_suit, pilot.helmet)

    if reason == "DISC":
        for np in armors:
            np.setTransparency(TransparencyAttrib.MAlpha)
            np.setDepthWrite(True)
            np.setBin("transparent", 18)
        for em in emissives:
            em.setTransparency(TransparencyAttrib.MAlpha)
            em.setDepthWrite(False)
            em.setBin("transparent", 20)
        if glitch_emissive_shader is not None:
            if ascii_atlas is None:
                ascii_atlas = make_ascii_atlas_texture()
            for em in emissives:
                em.setShader(glitch_emissive_shader)
                em.setShaderInput("u_accent_col", color)
                em.setShaderInput("u_tint_scale", (1.0, 1.0, 1.0, 0.85))
                em.setShaderInput("u_glitch", 0.52)
                em.setShaderInput("u_time", anim_t)
                em.setShaderInput("u_ascii_atlas", ascii_atlas)
        return

    # Reseta rotações do tronco e da cabeça ao morrer para não congelar em ângulo de curva
    pilot.torso_pivot.setHpr(0.0, 0.0, 0.0)
    pilot.head_pivot.setHpr(0.0, 0.0, 0.0)
    for np in armors:
        np.setMaterial(mat_dead_armor, 1)
        np.setColorScale(0.55, 0.58, 0.64, 1.0)
        if has_shader:
            np.setShaderInput("u_damage", 1.0)
            np.setShaderInput("u_no_embers", 1.0)

    dark_visor_mat = make_metallic_material(
        ambient=(0.03, 0.035, 0.05),
        diffuse=(0.04, 0.045, 0.06),
        specular=(0.55, 0.62, 0.72),
        shininess=96.0,
    )
    pilot.visor.clearShader()
    pilot.visor.clearLight()
    pilot.visor.setMaterial(dark_visor_mat, 1)
    pilot.visor.setColor(0.05, 0.06, 0.08, 1.0)

    for em in (*pilot.circuits, pilot.lower_circuits):
        em.clearLight()
        em.setMaterial(mat_dead_emissive, 1)
        em.setColor(0.05, 0.055, 0.07, 1.0)
        em.setColorScale(1.0, 1.0, 1.0, 1.0)


def update_pilot_glitch(
    pilot: PilotVisual | None,
    glitch_val: float,
    alpha: float,
    anim_t: float,
    color: tuple[float, float, float],
    passo: int,
    *,
    has_shader: bool,
    has_glitch_emissive: bool,
) -> None:
    """Atualiza distorção holográfica `DISC` no piloto em sincronia com a moto."""
    if pilot is None:
        return
    emissives = (*pilot.circuits, pilot.lower_circuits, pilot.visor)
    armors = (pilot.suit_armor, pilot.lower_suit, pilot.helmet)
    r, g, b = color
    tint = (0.55, 0.98, 1.0, alpha) if (passo % 2 == 0) else (r * 0.6 + 0.4, g * 0.6 + 0.4, b * 0.6 + 0.4, alpha * 0.88)
    if has_shader:
        for np in armors:
            np.setShaderInput("u_glitch", glitch_val)
            np.setShaderInput("u_time", anim_t)
    if has_glitch_emissive:
        for em in emissives:
            em.setShaderInput("u_glitch", glitch_val)
            em.setShaderInput("u_time", anim_t)
            em.setShaderInput("u_tint_scale", tint)
    for em in emissives:
        em.setColorScale(*tint)
