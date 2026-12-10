"""Construtor procedural de malhas 3D com normais suaves e crease-angle splitting.

Módulo puro no topo (não importa Panda3D até `build()` ou helpers de material),
fornecendo primitivas geométricas suaves para motos lightcycle e pilotos:
- `add_loft`: superfícies esculpidas a partir de seções transversais
- `add_lathe_x`: revolução em torno do eixo X (rodas hubless, pneus, aros, para-lamas)
- `add_tube`: tubos contínuos ao longo de splines 3D com transporte paralelo (sem torção)
- `add_capsule`: cápsulas cônicas arredondadas (membros articulados, garfos, hastes)
- `add_ellipsoid`: elipsoides/gotas suaves (capacete, ombreiras, joelheiras)
"""

from __future__ import annotations

import math


def _v_sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_add(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_scale(a: tuple[float, float, float], s: float) -> tuple[float, float, float]:
    return (a[0] * s, a[1] * s, a[2] * s)


def _v_dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_norm(a: tuple[float, float, float]) -> tuple[float, float, float]:
    mag = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    if mag < 1e-9:
        return (0.0, 0.0, 1.0)
    return (a[0] / mag, a[1] / mag, a[2] / mag)


def _quantize_pos(p: tuple[float, float, float]) -> tuple[int, int, int]:
    return (int(round(p[0] * 10000.0)), int(round(p[1] * 10000.0)), int(round(p[2] * 10000.0)))


def catmull_rom_chain(
    points: list[tuple[float, ...]],
    subdivs: int = 3,
) -> list[tuple[float, ...]]:
    """Interpola suavemente uma sequência de tuplas N-dimensionais via Catmull-Rom."""
    n = len(points)
    if n < 2 or subdivs <= 1:
        return list(points)
    dims = len(points[0])
    out: list[tuple[float, ...]] = []
    for i in range(n - 1):
        p0 = points[max(0, i - 1)]
        p1 = points[i]
        p2 = points[i + 1]
        p3 = points[min(n - 1, i + 2)]
        for s in range(subdivs):
            t = s / float(subdivs)
            t2 = t * t
            t3 = t2 * t
            coords = []
            for d in range(dims):
                v = 0.5 * (
                    (2.0 * p1[d])
                    + (-p0[d] + p2[d]) * t
                    + (2.0 * p0[d] - 5.0 * p1[d] + 4.0 * p2[d] - p3[d]) * t2
                    + (-p0[d] + 3.0 * p1[d] - 3.0 * p2[d] + p3[d]) * t3
                )
                coords.append(v)
            out.append(tuple(coords))
    out.append(points[-1])
    return out


class SmoothMeshBuilder:
    """Acumula triângulos e gera `NodePath` V3n3 com normais suaves por ângulo de vinco."""

    def __init__(self, nome: str, crease_deg: float = 52.0) -> None:
        self.nome = nome
        self._crease_cos = math.cos(math.radians(max(0.0, min(180.0, float(crease_deg)))))
        self._tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = []

    @property
    def triangle_count(self) -> int:
        return len(self._tris)

    def add_tri(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
    ) -> None:
        u = _v_sub(p1, p0)
        v = _v_sub(p2, p0)
        c = _v_cross(u, v)
        if c[0] * c[0] + c[1] * c[1] + c[2] * c[2] < 1e-14:
            return
        self._tris.append((p0, p1, p2))

    def add_quad(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
        p3: tuple[float, float, float],
    ) -> None:
        self.add_tri(p0, p1, p2)
        self.add_tri(p0, p2, p3)

    def add_loft(
        self,
        rings: list[list[tuple[float, float, float]]],
        *,
        closed_u: bool = True,
        cap_start: bool = False,
        cap_end: bool = False,
        flip: bool = False,
    ) -> None:
        """Liga anéis ordenados de pontos formando uma superfície contínua."""
        if len(rings) < 2:
            return
        n_pts = len(rings[0])
        if n_pts < 2:
            return

        u_count = n_pts if closed_u else (n_pts - 1)
        for r0, r1 in zip(rings, rings[1:]):
            for i in range(u_count):
                j = (i + 1) % n_pts
                if flip:
                    self.add_quad(r0[i], r0[j], r1[j], r1[i])
                else:
                    self.add_quad(r0[i], r1[i], r1[j], r0[j])

        if cap_start and n_pts >= 3:
            r = rings[0]
            cx = sum(p[0] for p in r) / n_pts
            cy = sum(p[1] for p in r) / n_pts
            cz = sum(p[2] for p in r) / n_pts
            center = (cx, cy, cz)
            for i in range(n_pts):
                j = (i + 1) % n_pts
                if flip:
                    self.add_tri(center, r[j], r[i])
                else:
                    self.add_tri(center, r[i], r[j])

        if cap_end and n_pts >= 3:
            r = rings[-1]
            cx = sum(p[0] for p in r) / n_pts
            cy = sum(p[1] for p in r) / n_pts
            cz = sum(p[2] for p in r) / n_pts
            center = (cx, cy, cz)
            for i in range(n_pts):
                j = (i + 1) % n_pts
                if flip:
                    self.add_tri(center, r[i], r[j])
                else:
                    self.add_tri(center, r[j], r[i])

    def add_lathe_x(
        self,
        profile_xr: list[tuple[float, float]],
        *,
        center_y: float = 0.0,
        center_z: float = 0.0,
        segs: int = 24,
        start_ang: float = 0.0,
        end_ang: float = math.tau,
        closed_ang: bool = True,
        closed_profile: bool = True,
        cap_ends: bool = False,
        flip: bool = True,
    ) -> None:
        """Revoluciona perfil 2D `(x, radius)` em torno do eixo X centrado em `(0, center_y, center_z)`.

        Com `flip=True` (padrão), perfis que percorrem a banda externa de `-x -> +x`
        geram normais apontando estritamente para fora em todas as faces.
        """
        if len(profile_xr) < 2 or segs < 3:
            return
        steps = segs if closed_ang else (segs + 1)
        rings: list[list[tuple[float, float, float]]] = []
        for s in range(steps):
            t = s / float(segs)
            ang = start_ang + (end_ang - start_ang) * t
            ca, sa = math.cos(ang), math.sin(ang)
            ring = [
                (px, center_y + pr * sa, center_z + pr * ca)
                for px, pr in profile_xr
            ]
            rings.append(ring)
        if closed_ang:
            rings.append(rings[0])
        self.add_loft(
            rings,
            closed_u=closed_profile,
            cap_start=(cap_ends and not closed_ang),
            cap_end=(cap_ends and not closed_ang),
            flip=flip,
        )

    def add_tube(
        self,
        points: list[tuple[float, float, float]],
        radii: float | list[float],
        *,
        segs: int = 8,
        scale_x: float = 1.0,
        scale_z: float = 1.0,
        cap_ends: bool = True,
    ) -> None:
        """Varre seção elíptica/circular ao longo de uma polilinha 3D sem torção."""
        n = len(points)
        if n < 2 or segs < 3:
            return
        if isinstance(radii, (int, float)):
            r_list = [float(radii)] * n
        else:
            r_list = [float(r) for r in radii]
            if len(r_list) < n:
                r_list.extend([r_list[-1]] * (n - len(r_list)))

        tangents: list[tuple[float, float, float]] = []
        for i in range(n):
            if i == 0:
                t = _v_norm(_v_sub(points[1], points[0]))
            elif i == n - 1:
                t = _v_norm(_v_sub(points[-1], points[-2]))
            else:
                t = _v_norm(_v_add(_v_norm(_v_sub(points[i], points[i - 1])), _v_norm(_v_sub(points[i + 1], points[i]))))
            tangents.append(t)

        # Quadro inicial de Bishop (transporte paralelo)
        t0 = tangents[0]
        ref = (0.0, 0.0, 1.0) if abs(t0[2]) < 0.9 else (1.0, 0.0, 0.0)
        b_vec = _v_norm(_v_cross(t0, ref))
        n_vec = _v_norm(_v_cross(b_vec, t0))

        rings: list[list[tuple[float, float, float]]] = []
        for i in range(n):
            ti = tangents[i]
            if i > 0:
                # Projeta normal anterior perpendicular à nova tangente
                dot_nt = _v_dot(n_vec, ti)
                proj = _v_sub(n_vec, _v_scale(ti, dot_nt))
                if _v_dot(proj, proj) > 1e-8:
                    n_vec = _v_norm(proj)
                    b_vec = _v_norm(_v_cross(ti, n_vec))
            pt = points[i]
            rad = r_list[i]
            ring: list[tuple[float, float, float]] = []
            for k in range(segs):
                ang = (math.tau * k) / segs
                ca, sa = math.cos(ang), math.sin(ang)
                off = _v_add(_v_scale(b_vec, ca * rad * scale_x), _v_scale(n_vec, sa * rad * scale_z))
                ring.append(_v_add(pt, off))
            rings.append(ring)

        self.add_loft(rings, closed_u=True, cap_start=cap_ends, cap_end=cap_ends, flip=False)

    def add_capsule(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        r0: float,
        r1: float | None = None,
        *,
        segs: int = 12,
        cap_rings: int = 3,
    ) -> None:
        """Cápsula cônica suave arredondada entre `p0` e `p1` (ideal para membros e garfos)."""
        r_start = float(r0)
        r_end = float(r0 if r1 is None else r1)
        axis = _v_sub(p1, p0)
        length = math.sqrt(_v_dot(axis, axis))
        if length < 1e-6:
            self.add_ellipsoid(p0, (r_start, r_start, r_start), segs_u=segs, segs_v=max(4, cap_rings * 2))
            return
        t_vec = _v_scale(axis, 1.0 / length)
        ref = (0.0, 0.0, 1.0) if abs(t_vec[2]) < 0.9 else (1.0, 0.0, 0.0)
        u_vec = _v_norm(_v_cross(t_vec, ref))
        v_vec = _v_norm(_v_cross(t_vec, u_vec))

        stations: list[tuple[tuple[float, float, float], float]] = []
        # Hemisfério inicial em p0
        for k in range(cap_rings, 0, -1):
            phi = (math.pi * 0.5) * (k / float(cap_rings))
            off_along = -math.sin(phi) * r_start
            rad = max(0.001, math.cos(phi) * r_start)
            stations.append((_v_add(p0, _v_scale(t_vec, off_along)), rad))
        # Corpo cilíndrico/cônico com estação intermediária para sombreamento suave
        stations.append((p0, r_start))
        stations.append((_v_scale(_v_add(p0, p1), 0.5), 0.5 * (r_start + r_end)))
        stations.append((p1, r_end))
        # Hemisfério final em p1
        for k in range(1, cap_rings + 1):
            phi = (math.pi * 0.5) * (k / float(cap_rings))
            off_along = math.sin(phi) * r_end
            rad = max(0.001, math.cos(phi) * r_end)
            stations.append((_v_add(p1, _v_scale(t_vec, off_along)), rad))

        rings: list[list[tuple[float, float, float]]] = []
        for center, rad in stations:
            ring = []
            for s in range(segs):
                ang = (math.tau * s) / segs
                ca, sa = math.cos(ang), math.sin(ang)
                off = _v_add(_v_scale(u_vec, ca * rad), _v_scale(v_vec, sa * rad))
                ring.append(_v_add(center, off))
            rings.append(ring)

        self.add_loft(rings, closed_u=True, cap_start=True, cap_end=True, flip=True)

    def add_ellipsoid(
        self,
        center: tuple[float, float, float],
        radii: tuple[float, float, float],
        *,
        segs_u: int = 16,
        segs_v: int = 10,
        pitch_deg: float = 0.0,
        taper_back: float = 0.0,
    ) -> None:
        """Elipsoide suave opcionalmente inclinado e afilado atrás (capacete aerodinâmico)."""
        cx, cy, cz = center
        rx, ry, rz = radii
        prad = math.radians(pitch_deg)
        cp, sp = math.cos(prad), math.sin(prad)

        rings: list[list[tuple[float, float, float]]] = []
        for iv in range(1, segs_v):
            phi = -math.pi * 0.5 + math.pi * (iv / float(segs_v))
            cphi, sphi = math.cos(phi), math.sin(phi)
            ring: list[tuple[float, float, float]] = []
            for iu in range(segs_u):
                theta = (math.tau * iu) / segs_u
                lx = math.cos(theta) * cphi * rx
                ly = math.sin(theta) * cphi * ry
                lz = sphi * rz
                # Afilamento aerodinâmico na metade traseira (ly < 0)
                if taper_back != 0.0 and ly < 0.0:
                    back_f = min(1.0, -ly / max(ry, 1e-5))
                    ly *= (1.0 + taper_back * back_f)
                    lx *= max(0.35, 1.0 - 0.32 * taper_back * back_f)
                # Pitch em torno do eixo X
                ry_p = ly * cp - lz * sp
                rz_p = ly * sp + lz * cp
                ring.append((cx + lx, cy + ry_p, cz + rz_p))
            rings.append(ring)

        self.add_loft(rings, closed_u=True, cap_start=True, cap_end=True, flip=False)

    def build(self):
        """Compila a malha acumulada em um `NodePath` Panda3D com normais suaves por crease angle."""
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            GeomVertexWriter,
            NodePath,
        )

        # 1) Calcula normais ponderadas por área de cada face e agrupa por vértice soldado
        face_normals: list[tuple[float, float, float]] = []
        face_unit: list[tuple[float, float, float]] = []
        pos_groups: dict[tuple[int, int, int], list[tuple[tuple[float, float, float], tuple[float, float, float]]]] = {}

        for p0, p1, p2 in self._tris:
            fn = _v_cross(_v_sub(p1, p0), _v_sub(p2, p0))
            fu = _v_norm(fn)
            face_normals.append(fn)
            face_unit.append(fu)
            for p in (p0, p1, p2):
                pos_groups.setdefault(_quantize_pos(p), []).append((fn, fu))

        # 2) Emite vértices indexados com normal suavizada dentro do limite `crease_deg`
        verts_out: list[tuple[float, float, float]] = []
        norms_out: list[tuple[float, float, float]] = []
        vert_map: dict[tuple[int, int, int, int, int, int], int] = {}
        indices_out: list[int] = []

        crease_cos = self._crease_cos
        for t_idx, (p0, p1, p2) in enumerate(self._tris):
            fu = face_unit[t_idx]
            for p in (p0, p1, p2):
                qk = _quantize_pos(p)
                sx, sy, sz = 0.0, 0.0, 0.0
                for other_fn, other_fu in pos_groups[qk]:
                    if _v_dot(fu, other_fu) >= crease_cos:
                        sx += other_fn[0]
                        sy += other_fn[1]
                        sz += other_fn[2]
                sn = _v_norm((sx, sy, sz))
                vkey = (
                    qk[0],
                    qk[1],
                    qk[2],
                    int(round(sn[0] * 1000.0)),
                    int(round(sn[1] * 1000.0)),
                    int(round(sn[2] * 1000.0)),
                )
                vidx = vert_map.get(vkey)
                if vidx is None:
                    vidx = len(verts_out)
                    vert_map[vkey] = vidx
                    verts_out.append(p)
                    norms_out.append(sn)
                indices_out.append(vidx)

        vdata = GeomVertexData(self.nome, GeomVertexFormat.getV3n3(), Geom.UHStatic)
        vdata.setNumRows(len(verts_out))
        vw = GeomVertexWriter(vdata, "vertex")
        nw = GeomVertexWriter(vdata, "normal")
        for vx, vy, vz in verts_out:
            vw.addData3(vx, vy, vz)
        for nx, ny, nz in norms_out:
            nw.addData3(nx, ny, nz)

        tris = GeomTriangles(Geom.UHStatic)
        if len(verts_out) > 65535:
            tris.setIndexType(Geom.NTUint32)
        for k in range(0, len(indices_out), 3):
            tris.addVertices(indices_out[k], indices_out[k + 1], indices_out[k + 2])

        geom = Geom(vdata)
        geom.addPrimitive(tris)
        node = GeomNode(self.nome)
        node.addGeom(geom)
        return NodePath(node)


def make_metallic_material(
    *,
    ambient: tuple[float, float, float],
    diffuse: tuple[float, float, float],
    specular: tuple[float, float, float],
    shininess: float,
    emission: tuple[float, float, float] = (0.0, 0.0, 0.0),
):
    """Cria `Material` metálico/especular Panda3D."""
    from panda3d.core import Material

    mat = Material()
    mat.setAmbient((*ambient, 1.0))
    mat.setDiffuse((*diffuse, 1.0))
    mat.setSpecular((*specular, 1.0))
    mat.setShininess(float(shininess))
    if any(c > 0.0 for c in emission):
        mat.setEmission((*emission, 1.0))
    return mat


def make_emissive_material(color: tuple[float, float, float], intensity: float = 1.25):
    """Cria `Material` emissivo neon Panda3D."""
    from panda3d.core import Material

    mat = Material()
    r, g, b = float(color[0]), float(color[1]), float(color[2])
    mat.setAmbient((r, g, b, 1.0))
    mat.setDiffuse((r, g, b, 1.0))
    mat.setEmission((r * intensity, g * intensity, b * intensity, 1.0))
    return mat
