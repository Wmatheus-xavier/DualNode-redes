"""Carregador, normalizador e cache dual-LOD do modelo 3D real TRON MOTO SDC.

Este módulo é puro no topo (não importa `panda3d` nem `gltf` ao ser importado)
para manter compatibilidade com testes headless sem GPU e com o cliente terminal.

Estrutura extraída do asset `peer/gfx/assets/tron_moto/tron_moto_sdc__free/scene.gltf`:
- `carosserie` -> `body_glossy` (carenagem preto-piano glossy)
- `2_carosserie` -> `body_matte` (pneus foscos e acabamentos internos)
- `Material.001` -> `neon_emissive` (TODAS as faixas neon, aros e detalhes luminosos)
- `material` -> `metal_fer` (guidão `vitesse.001` e pedaleiras traseiras `moteur.001`)
- O grupo `vitre.001` (capota fechada) é omitido para expor o cockpit aberto
  e encaixar o piloto articulado exatamente como na referência visual.
"""

from __future__ import annotations

import logging
import math
import os
import time

from peer.gfx.palette import MAIN_CAM_BIT, REFL_CAM_BIT

log = logging.getLogger("dualnode.gfx.bike_asset")

DEFAULT_GLTF_REL = os.path.join(
    "peer", "gfx", "assets", "tron_moto", "tron_moto_sdc__free", "scene.gltf"
)
DEFAULT_CACHE_REL = os.path.join(
    "peer", "gfx", "assets", "tron_moto", ".cache", "tron_moto_v2.bam"
)

# Escala normalizada: comprimento total da moto = 1.44m, pneus assentados em z = 0.0
TARGET_LENGTH_M = 1.44
_RAW_LEN = 960.9893
NORM_SCALE = TARGET_LENGTH_M / _RAW_LEN
_RAW_Y_MID = 100.1410  # ponto médio aproximado entre eixos após rotação H=180
_RAW_Z_MIN = -129.6451

# Mapeamento dos 4 materiais originais do glTF -> nomes canônicos de subnós
_MATERIAL_BUCKET = {
    "carosserie": "body_glossy",
    "2_carosserie": "body_matte",
    "Material.001": "neon_emissive",
    "material": "metal_fer",
}
BUCKET_ORDER = ("body_glossy", "body_matte", "metal_fer", "neon_emissive")


def resolve_asset_paths(repo_root: str | None = None) -> tuple[str, str]:
    """Devolve `(gltf_path, cache_bam_path)` absolutos."""
    if repo_root is None:
        repo_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    return (
        os.path.join(repo_root, DEFAULT_GLTF_REL),
        os.path.join(repo_root, DEFAULT_CACHE_REL),
    )


def asset_available(gltf_path: str | None = None) -> bool:
    """Indica se o arquivo `scene.gltf` real existe em disco."""
    path = gltf_path or resolve_asset_paths()[0]
    return os.path.isfile(path)


def _weld_and_merge_bucket(
    geom_items: list[tuple],
    weld_eps_raw: float,
    bucket_name: str,
):
    """Funde geoms do mesmo material aplicando soldagem espacial e normais suaves.

    Transforma o espaço bruto do `panda3d-gltf` para o sistema local do DualNode:
    - `+Y` = frente da moto (bico/guidão)
    - `-Y` = traseira da moto (emissor do rastro)
    - `+Z` = cima, com os pneus assentados em `z = 0.0`
    """
    from panda3d.core import (
        Geom,
        GeomNode,
        GeomTriangles,
        GeomVertexData,
        GeomVertexFormat,
        GeomVertexReader,
        GeomVertexWriter,
    )

    inv_eps = 1.0 / max(1e-4, float(weld_eps_raw))
    cell_map: dict[tuple[int, int, int], int] = {}
    pos_acc: list[list[float]] = []  # [sx, sy, sz, count]
    norm_acc: list[list[float]] = []  # [nx, ny, nz]
    tris_raw: list[tuple[int, int, int]] = []

    for net_mat, geom in geom_items:
        vdata = geom.getVertexData()
        v_reader = GeomVertexReader(vdata, "vertex")
        prim_tris = geom.decompose()
        for p_idx in range(prim_tris.getNumPrimitives()):
            prim = prim_tris.getPrimitive(p_idx)
            # Map local vertex index -> welded vertex index on demand
            local_to_weld: dict[int, int] = {}

            def get_weld_idx(vi: int) -> int:
                w = local_to_weld.get(vi)
                if w is not None:
                    return w
                v_reader.setRow(vi)
                p_local = v_reader.getData3()
                p_raw = net_mat.xformPoint(p_local)
                # Gira 180° em Z para alinhar +Y com a frente (guidão)
                rx, ry, rz = -float(p_raw.x), -float(p_raw.y), float(p_raw.z)
                key = (
                    int(round(rx * inv_eps)),
                    int(round(ry * inv_eps)),
                    int(round(rz * inv_eps)),
                )
                w = cell_map.get(key)
                if w is None:
                    w = len(pos_acc)
                    cell_map[key] = w
                    pos_acc.append([rx, ry, rz, 1.0])
                    norm_acc.append([0.0, 0.0, 0.0])
                else:
                    acc = pos_acc[w]
                    acc[0] += rx
                    acc[1] += ry
                    acc[2] += rz
                    acc[3] += 1.0
                local_to_weld[vi] = w
                return w

            num_tris = prim.getNumFaces()
            for f in range(num_tris):
                i0 = get_weld_idx(prim.getVertex(f * 3))
                i1 = get_weld_idx(prim.getVertex(f * 3 + 1))
                i2 = get_weld_idx(prim.getVertex(f * 3 + 2))
                if i0 != i1 and i1 != i2 and i0 != i2:
                    tris_raw.append((i0, i1, i2))

    # Finaliza posições normalizadas (escala 1.44m, pneus em z=0)
    verts_norm: list[tuple[float, float, float]] = []
    for sx, sy, sz, cnt in pos_acc:
        inv_c = 1.0 / cnt
        rx = sx * inv_c
        ry = sy * inv_c
        rz = sz * inv_c
        px = rx * NORM_SCALE
        py = (ry + _RAW_Y_MID) * NORM_SCALE
        pz = max(0.0, (rz - _RAW_Z_MIN) * NORM_SCALE - 0.002)
        verts_norm.append((px, py, pz))

    # Normais suaves ponderadas por área de triângulo
    for i0, i1, i2 in tris_raw:
        ax, ay, az = verts_norm[i0]
        bx, by, bz = verts_norm[i1]
        cx, cy, cz = verts_norm[i2]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        for idx in (i0, i1, i2):
            na = norm_acc[idx]
            na[0] += nx
            na[1] += ny
            na[2] += nz

    vdata_out = GeomVertexData(
        f"tron_moto_{bucket_name}",
        GeomVertexFormat.getV3n3t2(),
        Geom.UHStatic,
    )
    n_verts = len(verts_norm)
    vdata_out.setNumRows(n_verts)
    vw = GeomVertexWriter(vdata_out, "vertex")
    nw = GeomVertexWriter(vdata_out, "normal")
    tw = GeomVertexWriter(vdata_out, "texcoord")

    for i in range(n_verts):
        px, py, pz = verts_norm[i]
        nx, ny, nz = norm_acc[i]
        mag = math.sqrt(nx * nx + ny * ny + nz * nz)
        if mag > 1e-10:
            nx /= mag
            ny /= mag
            nz /= mag
        else:
            nx, ny, nz = 0.0, 0.0, 1.0
        vw.setData3(px, py, pz)
        nw.setData3(nx, ny, nz)
        tw.setData2(px * 2.0 + 0.5, py * 0.7 + 0.5)

    prim_out = GeomTriangles(Geom.UHStatic)
    if n_verts >= 65535:
        prim_out.setIndexType(Geom.NTUint32)
    for i0, i1, i2 in tris_raw:
        prim_out.addVertices(i0, i1, i2)
    prim_out.closePrimitive()

    geom_out = Geom(vdata_out)
    geom_out.addPrimitive(prim_out)
    gnode = GeomNode(bucket_name)
    gnode.addGeom(geom_out)
    return gnode


def _build_dual_lod_from_gltf(gltf_path: str):
    """Carrega `scene.gltf` com `panda3d-gltf` e constrói o template dual-LOD."""
    import gltf
    from panda3d.core import BitMask32, Filename, MaterialAttrib, NodePath

    t0 = time.monotonic()
    model_root = gltf.load_model(Filename.fromOsSpecific(os.path.abspath(gltf_path)))
    src_np = NodePath(model_root)

    buckets: dict[str, list[tuple]] = {name: [] for name in BUCKET_ORDER}
    for g_np in src_np.findAllMatches("**/+GeomNode"):
        # Omite a capota fechada `vitre.001` para expor assento e guidão do piloto
        if "vitre.001" in g_np.getName():
            continue
        net_mat = g_np.getNetTransform().getMat()
        gnode = g_np.node()
        for i in range(gnode.getNumGeoms()):
            gst = gnode.getGeomState(i)
            ma = gst.getAttrib(MaterialAttrib)
            mat_name = ma.getMaterial().getName() if (ma and ma.getMaterial()) else "carosserie"
            b_name = _MATERIAL_BUCKET.get(mat_name, "body_glossy")
            buckets[b_name].append((net_mat, gnode.getGeom(i)))

    template = NodePath("tron_moto_template")
    main_mask = BitMask32.bit(MAIN_CAM_BIT)
    refl_mask = BitMask32.bit(REFL_CAM_BIT)

    hero_lod = template.attachNewNode("hero_lod")
    hero_lod.hide(refl_mask)

    refl_lod = template.attachNewNode("refl_lod")
    refl_lod.hide(main_mask)

    hero_tris = 0
    refl_tris = 0
    for b_name in BUCKET_ORDER:
        items = buckets[b_name]
        if not items:
            continue
        h_eps = 4.8 if b_name == "neon_emissive" else 6.5
        h_gn = _weld_and_merge_bucket(items, weld_eps_raw=h_eps, bucket_name=b_name)
        hero_lod.attachNewNode(h_gn)
        hero_tris += h_gn.getGeom(0).getPrimitive(0).getNumFaces()

        r_eps = 5.2 if b_name == "neon_emissive" else 14.0
        r_gn = _weld_and_merge_bucket(items, weld_eps_raw=r_eps, bucket_name=b_name)
        refl_lod.attachNewNode(r_gn)
        refl_tris += r_gn.getGeom(0).getPrimitive(0).getNumFaces()

    src_np.removeNode()
    log.info(
        "TRON MOTO SDC carregada em %.2fs (hero=%d tris, refl=%d tris)",
        time.monotonic() - t0,
        hero_tris,
        refl_tris,
    )
    return template


def load_moto_template(
    loader=None,
    *,
    gltf_path: str | None = None,
    cache_path: str | None = None,
    force_rebuild: bool = False,
):
    """Retorna um `NodePath` template da moto real (via cache `.bam` ou `panda3d-gltf`).

    Retorna `None` se o asset não existir ou se falhar o carregamento, permitindo
    fallback seguro para a geometria procedural em testes sem assets.
    """
    from panda3d.core import Filename

    def_gltf, def_cache = resolve_asset_paths()
    g_path = gltf_path or def_gltf
    c_path = cache_path or def_cache

    if not force_rebuild and os.path.isfile(c_path) and loader is not None:
        try:
            cached = loader.loadModel(Filename.fromOsSpecific(os.path.abspath(c_path)))
            if cached is not None and not cached.isEmpty():
                return cached
        except Exception as exc:
            log.warning("Falha ao ler cache .bam da moto (%s); reconstruindo: %s", c_path, exc)

    if not os.path.isfile(g_path):
        log.warning("Asset glTF da moto não encontrado em %s; usando fallback procedural", g_path)
        return None

    try:
        template = _build_dual_lod_from_gltf(g_path)
    except Exception as exc:
        log.warning("Falha ao carregar %s via panda3d-gltf; usando fallback: %s", g_path, exc)
        return None

    try:
        os.makedirs(os.path.dirname(os.path.abspath(c_path)), exist_ok=True)
        template.writeBamFile(Filename.fromOsSpecific(os.path.abspath(c_path)))
    except Exception as exc:
        log.debug("Não foi possível gravar cache .bam (%s): %s", c_path, exc)

    return template
