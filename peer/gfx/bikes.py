"""Gerenciador visual das motos de luz 3D no Panda3D (Agente 3).

Constrói modelos low-poly procedurais estilo Tron (sem assets externos):
- Chassi alongado e esculpido com capota translúcida;
- Duas rodas com aros e raios emissivos que giram conforme `Pose.speed`;
- Faixas emissivas laterais/dorsais, emissor traseiro alinhado a `-TAIL_OFFSET`
  e farol pulsante com cone luminoso no chão;
- Brilho difuso no chão sob a moto (`underglow`), anel/seta de destaque para
  `my_pid` e etiqueta flutuante com o nome do jogador (`billboard`);
- Estado de moto abatida (faixas apagadas e carcaça escurecida) e animação
  de desaparecimento em glitch para desconexão (`DISC`).
"""

from dataclasses import dataclass
import logging
import math
import time

from panda3d.core import (
    BitMask32,
    ColorBlendAttrib,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    Material,
    NodePath,
    PNMImage,
    SamplerState,
    TextNode,
    Texture,
    TransparencyAttrib,
)

from peer.gfx.palette import QUALITY_LEVELS, REFL_CAM_BIT, TAIL_OFFSET, player_color
from peer.gfx.state import FrameState, Pose

_log = logging.getLogger("dualnode.gfx.bikes")

_WHEEL_REAR_Y = -0.22
_WHEEL_REAR_R = 0.14
_WHEEL_REAR_HW = 0.062

_WHEEL_FRONT_Y = 0.25
_WHEEL_FRONT_R = 0.135
_WHEEL_FRONT_HW = 0.048

_DISC_GLITCH_DURATION = 0.55
_UNSET = object()

_WHEEL_SEGS_BY_QUALITY = {
    "low": 10,
    "medium": 14,
    "high": 20,
}


class _MeshBuilder:
    """Auxiliar leve para montar geometria procedural V3n3 com normais de face."""

    def __init__(self, nome: str) -> None:
        self.nome = nome
        self._verts: list[tuple[float, float, float]] = []
        self._norms: list[tuple[float, float, float]] = []
        self._tris: list[tuple[int, int, int]] = []

    def add_tri(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
    ) -> None:
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        comp = math.sqrt(nx * nx + ny * ny + nz * nz)
        if comp < 1e-8:
            return
        n = (nx / comp, ny / comp, nz / comp)
        base = len(self._verts)
        self._verts.extend((p0, p1, p2))
        self._norms.extend((n, n, n))
        self._tris.append((base, base + 1, base + 2))

    def add_quad(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
        p3: tuple[float, float, float],
    ) -> None:
        self.add_tri(p0, p1, p2)
        self.add_tri(p0, p2, p3)

    def add_box(
        self,
        x0: float,
        x1: float,
        y0: float,
        y1: float,
        z0: float,
        z1: float,
    ) -> None:
        # 6 faces com orientação anti-horária vista de fora
        self.add_quad((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))  # topo
        self.add_quad((x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0))  # fundo
        self.add_quad((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1))  # tras (-Y)
        self.add_quad((x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1))  # frente (+Y)
        self.add_quad((x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1))  # esq (-X)
        self.add_quad((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1))  # dir (+X)

    def build(self) -> NodePath:
        vdata = GeomVertexData(self.nome, GeomVertexFormat.getV3n3(), Geom.UHStatic)
        vdata.setNumRows(len(self._verts))
        vw = GeomVertexWriter(vdata, "vertex")
        nw = GeomVertexWriter(vdata, "normal")
        for vx, vy, vz in self._verts:
            vw.addData3(vx, vy, vz)
        for nx, ny, nz in self._norms:
            nw.addData3(nx, ny, nz)
        tris = GeomTriangles(Geom.UHStatic)
        for i0, i1, i2 in self._tris:
            tris.addVertices(i0, i1, i2)
        geom = Geom(vdata)
        geom.addPrimitive(tris)
        node = GeomNode(self.nome)
        node.addGeom(geom)
        return NodePath(node)


def _tex_underglow() -> Texture:
    """Textura procedural de brilho difuso elíptico sob a moto."""
    size = 64
    img = PNMImage(size, size, 4)
    half = (size - 1) * 0.5
    for py in range(size):
        ny = (py - half) / half
        for px in range(size):
            nx = (px - half) / half
            r2 = nx * nx + ny * ny
            if r2 >= 1.0:
                a = 0.0
            else:
                a = math.exp(-4.0 * r2) * ((1.0 - r2) ** 1.5)
            img.setXelA(px, py, a, a, a, a)
    tex = Texture("dualnode_bike_underglow")
    tex.load(img)
    tex.setWrapU(SamplerState.WMClamp)
    tex.setWrapV(SamplerState.WMClamp)
    return tex


def _tex_headlight_cone() -> Texture:
    """Textura procedural de facho de luz cônico projetado à frente no chão."""
    size = 64
    img = PNMImage(size, size, 4)
    for py in range(size):
        # py=0 é a base perto da moto; py=size-1 é a ponta distante (+Y)
        v = py / float(size - 1)
        half_span = 0.10 + 0.36 * v
        long_fade = ((1.0 - v) ** 1.8) * min(1.0, v * 10.0)
        for px in range(size):
            u = abs(px / float(size - 1) - 0.5)
            if u >= half_span:
                a = 0.0
            else:
                lat = math.cos((u / half_span) * 0.5 * math.pi) ** 2.2
                a = lat * long_fade
            img.setXelA(px, py, a, a, a, a)
    tex = Texture("dualnode_bike_headlight_cone")
    tex.load(img)
    tex.setWrapU(SamplerState.WMClamp)
    tex.setWrapV(SamplerState.WMClamp)
    return tex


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


def _build_wheel(nome: str, radius: float, half_w: float, segs: int) -> tuple[NodePath, NodePath]:
    """Constrói roda (pneu escuro + aro/raios emissivos) centrada na origem."""
    tire = _MeshBuilder(f"{nome}_tire")
    rim = _MeshBuilder(f"{nome}_rim")

    r_out = radius
    r_bevel = radius * 0.87
    r_in = radius * 0.56
    r_rim_out = r_in + 0.017
    r_rim_in = r_in - 0.008
    hw_tread = half_w * 0.62
    hw_side = half_w
    hw_rim = half_w * 1.02

    for i in range(segs):
        a0 = (2.0 * math.pi * i) / segs
        a1 = (2.0 * math.pi * ((i + 1) % segs)) / segs
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)

        # Banda de rodagem e chanfros no plano YZ (eixo de rotação é X)
        t_l0 = (-hw_tread, r_out * s0, r_out * c0)
        t_r0 = (hw_tread, r_out * s0, r_out * c0)
        t_l1 = (-hw_tread, r_out * s1, r_out * c1)
        t_r1 = (hw_tread, r_out * s1, r_out * c1)

        b_l0 = (-hw_side, r_bevel * s0, r_bevel * c0)
        b_r0 = (hw_side, r_bevel * s0, r_bevel * c0)
        b_l1 = (-hw_side, r_bevel * s1, r_bevel * c1)
        b_r1 = (hw_side, r_bevel * s1, r_bevel * c1)

        i_l0 = (-hw_side, r_in * s0, r_in * c0)
        i_r0 = (hw_side, r_in * s0, r_in * c0)
        i_l1 = (-hw_side, r_in * s1, r_in * c1)
        i_r1 = (hw_side, r_in * s1, r_in * c1)

        # Superfície externa do pneu
        tire.add_quad(t_r0, t_r1, t_l1, t_l0)
        # Chanfros laterais
        tire.add_quad(b_r0, b_r1, t_r1, t_r0)
        tire.add_quad(t_l0, t_l1, b_l1, b_l0)
        # Paredes laterais do pneu (visíveis dos lados +X e -X)
        tire.add_quad(i_r0, i_r1, b_r1, b_r0)
        tire.add_quad(b_l0, b_l1, i_l1, i_l0)
        # Aro interno voltado ao eixo
        tire.add_quad(i_l0, i_l1, i_r1, i_r0)

        # Anéis emissivos nas duas faces laterais
        ro_l0 = (-hw_rim, r_rim_out * s0, r_rim_out * c0)
        ro_l1 = (-hw_rim, r_rim_out * s1, r_rim_out * c1)
        ri_l0 = (-hw_rim, r_rim_in * s0, r_rim_in * c0)
        ri_l1 = (-hw_rim, r_rim_in * s1, r_rim_in * c1)
        rim.add_quad(ro_l0, ro_l1, ri_l1, ri_l0)

        ro_r0 = (hw_rim, r_rim_out * s0, r_rim_out * c0)
        ro_r1 = (hw_rim, r_rim_out * s1, r_rim_out * c1)
        ri_r0 = (hw_rim, r_rim_in * s0, r_rim_in * c0)
        ri_r1 = (hw_rim, r_rim_in * s1, r_rim_in * c1)
        rim.add_quad(ri_r0, ri_r1, ro_r1, ro_r0)

    # 4 raios curtos para tornar a rotação da roda bem visível
    r_hub = r_in * 0.45
    spoke_half_ang = 0.14
    for k in range(4):
        ang = k * (math.pi * 0.5)
        a0 = ang - spoke_half_ang
        a1 = ang + spoke_half_ang
        for sign_x in (-1.0, 1.0):
            x = sign_x * hw_rim
            p0 = (x, r_hub * math.sin(a0), r_hub * math.cos(a0))
            p1 = (x, r_rim_in * math.sin(a0), r_rim_in * math.cos(a0))
            p2 = (x, r_rim_in * math.sin(a1), r_rim_in * math.cos(a1))
            p3 = (x, r_hub * math.sin(a1), r_hub * math.cos(a1))
            if sign_x > 0:
                rim.add_quad(p3, p2, p1, p0)
            else:
                rim.add_quad(p0, p1, p2, p3)

    root = NodePath(nome)
    tire_np = tire.build()
    tire_np.setColor(0.07, 0.08, 0.11, 1.0)
    tire_mat = Material()
    tire_mat.setAmbient((0.06, 0.07, 0.09, 1.0))
    tire_mat.setDiffuse((0.09, 0.10, 0.13, 1.0))
    tire_mat.setSpecular((0.18, 0.20, 0.25, 1.0))
    tire_mat.setShininess(18.0)
    tire_np.setMaterial(tire_mat, 1)
    tire_np.reparentTo(root)
    rim_np = rim.build()
    rim_np.reparentTo(root)
    return root, rim_np


def _build_chassis(nome: str, quality: str) -> NodePath:
    """Constrói a carenagem principal estilo Tron apontando para +Y."""
    mb = _MeshBuilder(nome)

    # Estações ao longo de Y (frente -> trás): (y, hw_low, z_low, hw_mid, z_mid, hw_top, z_top)
    stations = [
        (0.40, 0.036, 0.095, 0.052, 0.145, 0.028, 0.175),   # bico frontal
        (0.30, 0.072, 0.175, 0.096, 0.245, 0.056, 0.285),   # arco sobre roda dianteira
        (0.16, 0.088, 0.095, 0.128, 0.225, 0.068, 0.320),   # carenagem frontal
        (0.01, 0.082, 0.075, 0.138, 0.210, 0.062, 0.325),   # bojo central
        (-0.13, 0.070, 0.075, 0.114, 0.195, 0.048, 0.255),  # cintura / assento
        (-0.24, 0.082, 0.165, 0.118, 0.235, 0.062, 0.280),  # arco sobre roda traseira
        (-0.35, 0.052, 0.115, 0.082, 0.195, 0.042, 0.245),  # emissor traseiro / rabeta
    ]

    def ring_pts(st):
        y, hwl, zl, hwm, zm, hwt, zt = st
        # 6 pontos em sentido anti-horário visto de frente (+Y -> -Y)
        return [
            (-hwt, y, zt),   # 0: topo esq
            (hwt, y, zt),    # 1: topo dir
            (hwm, y, zm),    # 2: flanco dir
            (hwl, y, zl),    # 3: base dir
            (-hwl, y, zl),   # 4: base esq
            (-hwm, y, zm),   # 5: flanco esq
        ]

    rings = [ring_pts(st) for st in stations]
    for r0, r1 in zip(rings, rings[1:]):
        for i in range(6):
            j = (i + 1) % 6
            # r0 está à frente (+Y), r1 atrás (-Y): ordem CCW olhando de fora
            mb.add_quad(r0[i], r1[i], r1[j], r0[j])

    # Tampa dianteira (+Y) e traseira (-Y)
    f = rings[0]
    mb.add_quad(f[0], f[1], f[2], f[3])
    mb.add_quad(f[0], f[3], f[4], f[5])
    b = rings[-1]
    mb.add_quad(b[0], b[5], b[4], b[3])
    mb.add_quad(b[0], b[3], b[2], b[1])

    # Pods laterais (dutos aerodinâmicos entre as rodas)
    for sx in (-1.0, 1.0):
        x_in = 0.085 * sx
        x_out = 0.152 * sx
        x0, x1 = min(x_in, x_out), max(x_in, x_out)
        mb.add_box(x0, x1, -0.16, 0.16, 0.055, 0.165)

    # Aletas traseiras extras no modo high
    if quality == "high":
        for sx in (-1.0, 1.0):
            x_in = 0.075 * sx
            x_out = 0.140 * sx
            x0, x1 = min(x_in, x_out), max(x_in, x_out)
            mb.add_box(x0, x1, -0.35, -0.22, 0.19, 0.25)

    return mb.build()


def _build_canopy(nome: str) -> NodePath:
    """Constrói capota/para-brisa translúcido sobre o arco central."""
    mb = _MeshBuilder(nome)
    # Estações da capota acima da espinha dorsal
    stations = [
        (0.24, 0.036, 0.285, 0.018, 0.305),
        (0.11, 0.068, 0.318, 0.038, 0.375),
        (-0.03, 0.062, 0.312, 0.035, 0.370),
        (-0.15, 0.044, 0.252, 0.022, 0.295),
    ]
    rings = []
    for y, hwb, zb, hwt, zt in stations:
        rings.append([
            (-hwt, y, zt),
            (hwt, y, zt),
            (hwb, y, zb),
            (-hwb, y, zb),
        ])
    for r0, r1 in zip(rings, rings[1:]):
        for i in range(4):
            j = (i + 1) % 4
            mb.add_quad(r0[i], r1[i], r1[j], r0[j])
    f = rings[0]
    mb.add_quad(f[0], f[1], f[2], f[3])
    b = rings[-1]
    mb.add_quad(b[0], b[3], b[2], b[1])
    return mb.build()


def _build_neon_strips(nome: str) -> NodePath:
    """Constrói faixas emissivas laterais, dorsal e bocal emissor traseiro."""
    mb = _MeshBuilder(nome)

    # Faixas laterais contínuas acompanhando a silhueta dos flancos
    flank_pts = [
        (0.39, 0.056, 0.145),
        (0.28, 0.104, 0.245),
        (0.14, 0.136, 0.225),
        (0.00, 0.146, 0.205),
        (-0.14, 0.122, 0.195),
        (-0.25, 0.126, 0.235),
        (-0.35, 0.088, 0.205),
    ]
    esp = 0.014
    for sx in (-1.0, 1.0):
        for (y0, x0, z0), (y1, x1, z1) in zip(flank_pts, flank_pts[1:]):
            xa = sx * (x0 - 0.005)
            xb = sx * (x0 + 0.010)
            xc = sx * (x1 + 0.010)
            xd = sx * (x1 - 0.005)
            if sx > 0:
                mb.add_quad((xb, y0, z0 - esp), (xb, y0, z0 + esp), (xc, y1, z1 + esp), (xc, y1, z1 - esp))
                mb.add_quad((xa, y0, z0 + esp), (xd, y1, z1 + esp), (xc, y1, z1 + esp), (xb, y0, z0 + esp))
                mb.add_quad((xb, y0, z0 - esp), (xc, y1, z1 - esp), (xd, y1, z1 - esp), (xa, y0, z0 - esp))
            else:
                mb.add_quad((xb, y0, z0 + esp), (xb, y0, z0 - esp), (xc, y1, z1 - esp), (xc, y1, z1 + esp))
                mb.add_quad((xb, y0, z0 + esp), (xc, y1, z1 + esp), (xd, y1, z1 + esp), (xa, y0, z0 + esp))
                mb.add_quad((xa, y0, z0 - esp), (xd, y1, z1 - esp), (xc, y1, z1 - esp), (xb, y0, z0 - esp))

    # Faixa emissiva dorsal traseira e bocal emissor em -TAIL_OFFSET
    mb.add_box(-0.014, 0.014, -0.355, -0.15, 0.245, 0.275)
    # Bocal traseiro exatamente em y = -TAIL_OFFSET (-0.35)
    mb.add_box(-0.048, 0.048, -TAIL_OFFSET - 0.016, -TAIL_OFFSET + 0.012, 0.115, 0.215)
    # Frisos inferiores nos pods laterais
    for sx in (-1.0, 1.0):
        x0, x1 = (0.145, 0.160) if sx > 0 else (-0.160, -0.145)
        mb.add_box(x0, x1, -0.15, 0.15, 0.085, 0.112)

    return mb.build()


def _build_headlight_bar(nome: str) -> NodePath:
    """Barra emissiva frontal do farol no bico da moto."""
    mb = _MeshBuilder(nome)
    mb.add_box(-0.042, 0.042, 0.394, 0.414, 0.120, 0.162)
    return mb.build()


def _tex_player_aura() -> Texture:
    """Textura procedural de aura luminosa suave no piso para destacar o jogador local (sem anel chapado)."""
    size = 64
    img = PNMImage(size, size, 4)
    half = (size - 1) * 0.5
    for py in range(size):
        ny = (py - half) / half
        for px in range(size):
            nx = (px - half) / half
            r = math.hypot(nx, ny)
            if r >= 1.0:
                a = 0.0
            else:
                # Brilho radial macio + suave acento direcional para +Y (frente da moto)
                base_glow = math.exp(-3.4 * r * r) * ((1.0 - r) ** 1.6)
                fwd_accent = 0.0
                if ny > 0.15:
                    ang_fall = math.exp(-((nx / max(0.18, 0.55 - 0.35 * ny)) ** 2) * 3.2)
                    fwd_accent = ang_fall * math.exp(-((ny - 0.52) / 0.24) ** 2) * 0.42
                a = min(1.0, base_glow * 0.55 + fwd_accent)
            img.setXelA(px, py, a, a, a, a)
    tex = Texture("dualnode_bike_player_aura")
    tex.load(img)
    tex.setWrapU(SamplerState.WMClamp)
    tex.setWrapV(SamplerState.WMClamp)
    return tex


def _build_highlight_ring(nome: str, quality: str, tex: Texture | None = None) -> NodePath:
    """Projeção luminosa integrada no piso para destacar `my_pid` (sem anel chapado)."""
    aura_tex = tex if tex is not None else _tex_player_aura()
    return _build_textured_quad(nome, -0.58, 0.58, -0.56, 0.72, aura_tex)


def _make_chassis_material(alive: bool) -> Material:
    mat = Material()
    if alive:
        mat.setAmbient((0.12, 0.16, 0.24, 1.0))
        mat.setDiffuse((0.14, 0.18, 0.26, 1.0))
        mat.setSpecular((0.60, 0.72, 0.90, 1.0))
        mat.setShininess(64.0)
    else:
        mat.setAmbient((0.08, 0.08, 0.09, 1.0))
        mat.setDiffuse((0.10, 0.10, 0.12, 1.0))
        mat.setSpecular((0.08, 0.08, 0.10, 1.0))
        mat.setShininess(8.0)
    return mat


def _make_emissive_material(color: tuple[float, float, float], intensity: float = 1.15) -> Material:
    mat = Material()
    r, g, b = color
    mat.setAmbient((r, g, b, 1.0))
    mat.setDiffuse((r, g, b, 1.0))
    mat.setEmission((r * intensity, g * intensity, b * intensity, 1.0))
    return mat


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
    name_np: NodePath | None = None
    label_text: str = ""
    wheel_pitch_deg: float = 0.0
    alive: bool = True
    dead_reason: str | None = None
    glitch_t: float = 0.0


class BikeManager:
    """Cria, orienta, inclina e destrói as motos 3D no grafo de cena."""

    def __init__(self, base, scene, quality: str = "medium") -> None:
        self.base = base
        self.scene = scene
        q = str(quality or "medium").strip().lower()
        self.quality = q if q in QUALITY_LEVELS else "medium"

        self.root = base.render.attachNewNode("dualnode_bikes_root")
        self._bikes: dict[int, _BikeVisual] = {}
        self._my_pid: int | None = None
        self._names: dict[int, str] = {}
        self._anim_t: float = 0.0
        self._last_apply_mono: float | None = None

        # Texturas compartilhadas geradas uma única vez
        self._refl_mask = getattr(scene, "refl_mask", BitMask32.bit(REFL_CAM_BIT))
        self._tex_glow = _tex_underglow()
        self._tex_aura = _tex_player_aura()
        self._tex_cone = _tex_headlight_cone() if self.quality != "low" else None
        self._mat_chassis_alive = _make_chassis_material(True)
        self._mat_chassis_dead = _make_chassis_material(False)
        self._mat_emissive_dead = Material()
        self._mat_emissive_dead.setEmission((0.0, 0.0, 0.0, 1.0))

    def set_meta(
        self,
        my_pid=_UNSET,
        names=_UNSET,
    ) -> None:
        """Atualiza `my_pid` (anel de destaque) e nomes exibidos no billboard."""
        if my_pid is not _UNSET:
            self._my_pid = my_pid
        if names is not _UNSET:
            self._names = {int(k): str(v) for k, v in (names or {}).items()}
        self._sync_meta_visuals()

    def spawn(self, pid: int, color: tuple[float, float, float]) -> None:
        """Cria ou reaproveita a malha procedural da moto para o jogador `pid`."""
        rgb = (float(color[0]), float(color[1]), float(color[2]))
        if pid in self._bikes:
            self._remover_bike(pid)

        segs = _WHEEL_SEGS_BY_QUALITY[self.quality]
        root = self.root.attachNewNode(f"bike_{pid}")
        ground_fx = root.attachNewNode("ground_fx")
        ground_fx.hide(self._refl_mask)
        body_pivot = root.attachNewNode("body_pivot")
        name_anchor = root.attachNewNode("name_anchor")
        name_anchor.setPos(0.0, 0.0, 0.62)
        name_anchor.hide(self._refl_mask)

        chassis = _build_chassis(f"bike_{pid}_chassis", self.quality)
        chassis.reparentTo(body_pivot)
        chassis.setMaterial(self._mat_chassis_alive, 1)
        chassis.setColorScale(0.95, 0.98, 1.0, 1.0)

        canopy = _build_canopy(f"bike_{pid}_canopy")
        canopy.reparentTo(body_pivot)
        canopy.setTransparency(TransparencyAttrib.MAlpha)
        canopy.setDepthWrite(False)
        canopy.setBin("transparent", 20)
        canopy.setColor(
            0.14 + 0.42 * rgb[0],
            0.20 + 0.42 * rgb[1],
            0.30 + 0.42 * rgb[2],
            0.52,
        )

        strips = _build_neon_strips(f"bike_{pid}_strips")
        strips.reparentTo(body_pivot)
        strips.setLightOff()
        strips.setMaterial(_make_emissive_material(rgb, 1.25), 1)
        strips.setColor(rgb[0], rgb[1], rgb[2], 1.0)

        headlight = _build_headlight_bar(f"bike_{pid}_headlight")
        headlight.reparentTo(body_pivot)
        headlight.setLightOff()
        hl_col = (
            min(1.0, 0.55 + 0.45 * rgb[0]),
            min(1.0, 0.55 + 0.45 * rgb[1]),
            min(1.0, 0.55 + 0.45 * rgb[2]),
        )
        headlight.setMaterial(_make_emissive_material(hl_col, 1.35), 1)
        headlight.setColor(hl_col[0], hl_col[1], hl_col[2], 1.0)

        rear_wheel, rear_rim = _build_wheel(
            f"bike_{pid}_rear_wheel", _WHEEL_REAR_R, _WHEEL_REAR_HW, segs
        )
        rear_wheel.reparentTo(body_pivot)
        rear_wheel.setPos(0.0, _WHEEL_REAR_Y, _WHEEL_REAR_R)
        rear_rim.setLightOff()
        rear_rim.setMaterial(_make_emissive_material(rgb, 1.2), 1)
        rear_rim.setColor(rgb[0], rgb[1], rgb[2], 1.0)

        front_wheel, front_rim = _build_wheel(
            f"bike_{pid}_front_wheel", _WHEEL_FRONT_R, _WHEEL_FRONT_HW, segs
        )
        front_wheel.reparentTo(body_pivot)
        front_wheel.setPos(0.0, _WHEEL_FRONT_Y, _WHEEL_FRONT_R)
        front_rim.setLightOff()
        front_rim.setMaterial(_make_emissive_material(rgb, 1.2), 1)
        front_rim.setColor(rgb[0], rgb[1], rgb[2], 1.0)

        underglow = _build_textured_quad(
            f"bike_{pid}_underglow", -0.42, 0.42, -0.52, 0.52, self._tex_glow
        )
        underglow.reparentTo(ground_fx)
        underglow.setPos(0.0, 0.0, 0.011)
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
        underglow.setColorScale(rgb[0], rgb[1], rgb[2], 0.68 if self.quality != "high" else 0.78)

        headlight_cone = None
        if self._tex_cone is not None:
            headlight_cone = _build_textured_quad(
                f"bike_{pid}_hl_cone", -0.36, 0.36, 0.36, 1.18, self._tex_cone
            )
            headlight_cone.reparentTo(ground_fx)
            headlight_cone.setPos(0.0, 0.0, 0.014)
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
            0.48,
        )
        highlight.hide()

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
        )
        self._bikes[pid] = vis
        self._atualizar_etiqueta(vis)
        self._atualizar_destaque(vis)

    def apply(
        self,
        poses: dict[int, Pose],
        frame: FrameState | None = None,
        dt: float = 0.0,
    ) -> None:
        """Atualiza posição, heading, roll, rotação de rodas, pulso e glitch das motos."""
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
                self._names = {int(k): str(v) for k, v in frame.names.items()}
            if meta_mudou:
                self._sync_meta_visuals()

        for pid, pose in poses.items():
            vis = self._bikes.get(pid)
            if vis is None:
                self.spawn(pid, player_color(pid))
                vis = self._bikes[pid]

            wx, wy = self.scene.grid_to_world(pose.x, pose.y)
            vis.root.setPos(wx, wy, 0.0)
            vis.root.setH(pose.heading_deg)
            vis.body_pivot.setR(pose.roll_deg)

            if not pose.alive and vis.alive:
                reason = None
                if frame is not None and pid in frame.bikes:
                    reason = frame.bikes[pid].reason
                self.kill(pid, reason)

            if vis.alive:
                # Gira rodas proporcional à velocidade (P < 0 rola para +Y)
                if pose.speed > 1e-4 and eff_dt > 0.0:
                    d_rad = (pose.speed * eff_dt) / _WHEEL_REAR_R
                    vis.wheel_pitch_deg = (vis.wheel_pitch_deg - math.degrees(d_rad)) % 360.0
                    vis.rear_wheel.setP(vis.wheel_pitch_deg)
                    vis.front_wheel.setP(vis.wheel_pitch_deg * (_WHEEL_REAR_R / _WHEEL_FRONT_R))

                # Pulso sutil do farol e do cone frontal
                pulso = 0.84 + 0.16 * math.sin(self._anim_t * 6.0 + pid * 1.3)
                r, g, b = vis.color
                hl_r = min(1.0, (0.55 + 0.45 * r) * pulso)
                hl_g = min(1.0, (0.55 + 0.45 * g) * pulso)
                hl_b = min(1.0, (0.55 + 0.45 * b) * pulso)
                vis.headlight.setColorScale(hl_r, hl_g, hl_b, 1.0)
                if vis.headlight_cone is not None:
                    vis.headlight_cone.setColorScale(hl_r, hl_g, hl_b, 0.24 * pulso)

                # Pulso discreto no anel de destaque do jogador local
                if pid == self._my_pid:
                    escala_anel = 1.0 + 0.04 * math.sin(self._anim_t * 4.2)
                    vis.highlight.setScale(escala_anel)
                    if self.quality == "high":
                        vis.highlight.setH(math.sin(self._anim_t * 1.5) * 4.0)
            elif vis.dead_reason == "DISC":
                self._animar_glitch_disc(vis, eff_dt)

    def kill(self, pid: int, reason: str | None = None) -> None:
        """Aplica estado visual de eliminação para a moto `pid`."""
        vis = self._bikes.get(pid)
        if vis is None:
            return
        if not vis.alive and vis.dead_reason == reason:
            return

        vis.alive = False
        vis.dead_reason = reason

        if reason == "DISC":
            vis.glitch_t = 0.0
            vis.highlight.hide()
            if vis.headlight_cone is not None:
                vis.headlight_cone.hide()
            return

        # Colisão (WALL, TRAIL, HEAD ou genérica): apaga emissivos e escurece a carcaça
        vis.chassis.setMaterial(self._mat_chassis_dead, 1)
        vis.chassis.setColorScale(0.26, 0.26, 0.29, 1.0)
        vis.canopy.setColor(0.08, 0.08, 0.10, 0.25)

        for em in (vis.strips, vis.front_rim, vis.rear_rim):
            em.setMaterial(self._mat_emissive_dead, 1)
            em.setColor(0.07, 0.07, 0.09, 1.0)
            em.setColorScale(1.0, 1.0, 1.0, 1.0)

        vis.headlight.hide()
        if vis.headlight_cone is not None:
            vis.headlight_cone.hide()
        vis.underglow.hide()
        vis.highlight.hide()
        if vis.name_np is not None:
            vis.name_np.setColorScale(0.55, 0.55, 0.60, 0.55)

    def _animar_glitch_disc(self, vis: _BikeVisual, dt: float) -> None:
        vis.glitch_t += dt
        if vis.glitch_t >= _DISC_GLITCH_DURATION:
            vis.root.hide()
            return

        p = vis.glitch_t / _DISC_GLITCH_DURATION
        passo = int(vis.glitch_t * 34.0)
        # Alterna frames visíveis/ocultos e jitter digital rápido antes de sumir
        if passo % 5 in (1, 3) and p > 0.25:
            vis.body_pivot.hide()
        else:
            vis.body_pivot.show()

        jitter_x = (((passo * 73) % 11) - 5) * 0.015 * (1.0 - p)
        jitter_y = (((passo * 37) % 9) - 4) * 0.012 * (1.0 - p)
        escala = max(0.05, 1.0 - 0.85 * (p ** 1.4))
        vis.body_pivot.setPos(jitter_x, jitter_y, 0.0)
        vis.body_pivot.setScale(escala, escala, escala * (1.0 + 0.35 * math.sin(passo)))

        alpha = max(0.05, 1.0 - p)
        if passo % 2 == 0:
            vis.strips.setColorScale(0.8, 1.0, 1.0, alpha)
        else:
            r, g, b = vis.color
            vis.strips.setColorScale(r, g, b, alpha)
        vis.underglow.setColorScale(0.6, 0.9, 1.0, 0.45 * alpha)
        if vis.name_np is not None:
            vis.name_np.setColorScale(1.0, 1.0, 1.0, alpha)

    def _sync_meta_visuals(self) -> None:
        for vis in self._bikes.values():
            self._atualizar_etiqueta(vis)
            self._atualizar_destaque(vis)

    def _atualizar_destaque(self, vis: _BikeVisual) -> None:
        if vis.alive and self._my_pid is not None and vis.pid == self._my_pid:
            vis.highlight.show()
        else:
            vis.highlight.hide()

    def _atualizar_etiqueta(self, vis: _BikeVisual) -> None:
        nome = self._names.get(vis.pid, f"P{vis.pid}")
        if vis.name_np is not None and vis.label_text == nome:
            return
        if vis.name_np is not None:
            vis.name_np.removeNode()
            vis.name_np = None

        tn = TextNode(f"bike_{vis.pid}_label")
        tn.setText(nome)
        tn.setAlign(TextNode.ACenter)
        r, g, b = vis.color
        tn.setTextColor(
            min(1.0, r * 0.65 + 0.35),
            min(1.0, g * 0.65 + 0.35),
            min(1.0, b * 0.65 + 0.35),
            1.0,
        )
        tn.setCardColor(0.02, 0.04, 0.09, 0.68)
        tn.setCardAsMargin(0.28, 0.28, 0.14, 0.10)
        tn.setCardDecal(True)
        np = vis.name_anchor.attachNewNode(tn.generate())
        np.setScale(0.18)
        np.setBillboardPointEye()
        np.setTransparency(TransparencyAttrib.MAlpha)
        np.setDepthWrite(False)
        np.setBin("transparent", 30)
        np.setLightOff()
        if not vis.alive:
            np.setColorScale(0.55, 0.55, 0.60, 0.55)
        vis.name_np = np
        vis.label_text = nome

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
        """Remove todas as motos criadas da cena."""
        for pid in list(self._bikes.keys()):
            self._remover_bike(pid)
        if not self.root.isEmpty():
            self.root.removeNode()
