"""Gerador central de texturas e shaders ASCII puros (7-bit printable ASCII 0x20..0x7E).

Este módulo é puro no topo (não importa `panda3d` nem `direct` ao ser importado)
para manter compatibilidade com testes headless sem GPU e com o cliente terminal.
"""

from __future__ import annotations

import math

from peer.gfx.palette import FLOOR_COLOR, GRID_COLOR, WALL_COLOR

# ---------------------------------------------------------------------------
# Fonte bitmap 8x8 monocromática (apenas ASCII imprimível 0x20..0x7E)
# Bit 7 (0x80) = pixel mais à esquerda, Bit 0 (0x01) = pixel mais à direita.
# ---------------------------------------------------------------------------

ASCII_FONT_8X8: dict[str, tuple[int, ...]] = {
    " ": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x00),
    ",": (0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x30),
    ":": (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0x00),
    ";": (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x30, 0x00),
    "-": (0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0x00),
    "~": (0x00, 0x00, 0x32, 0x4C, 0x00, 0x00, 0x00, 0x00),
    "=": (0x00, 0x00, 0x7E, 0x00, 0x7E, 0x00, 0x00, 0x00),
    "+": (0x00, 0x18, 0x18, 0x7E, 0x18, 0x18, 0x00, 0x00),
    "*": (0x00, 0x42, 0x24, 0x7E, 0x24, 0x42, 0x00, 0x00),
    "x": (0x00, 0x00, 0x42, 0x24, 0x18, 0x24, 0x42, 0x00),
    "o": (0x00, 0x00, 0x3C, 0x42, 0x42, 0x42, 0x3C, 0x00),
    "#": (0x24, 0x24, 0x7E, 0x24, 0x7E, 0x24, 0x24, 0x00),
    "%": (0x62, 0x64, 0x08, 0x10, 0x26, 0x46, 0x00, 0x00),
    "&": (0x38, 0x44, 0x38, 0x74, 0x4C, 0x44, 0x3A, 0x00),
    "@": (0x3C, 0x42, 0x5E, 0x56, 0x5E, 0x40, 0x3C, 0x00),
    "|": (0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00),
    "/": (0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x00),
    "\\": (0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x00),
    "X": (0x42, 0x42, 0x24, 0x18, 0x24, 0x42, 0x42, 0x00),
    "[": (0x3C, 0x30, 0x30, 0x30, 0x30, 0x30, 0x3C, 0x00),
    "]": (0x3C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C, 0x3C, 0x00),
    "<": (0x08, 0x10, 0x20, 0x40, 0x20, 0x10, 0x08, 0x00),
    ">": (0x20, 0x10, 0x08, 0x04, 0x08, 0x10, 0x20, 0x00),
    "^": (0x18, 0x3C, 0x66, 0x42, 0x00, 0x00, 0x00, 0x00),
    "v": (0x00, 0x00, 0x42, 0x66, 0x3C, 0x18, 0x00, 0x00),
    "O": (0x3C, 0x42, 0x42, 0x42, 0x42, 0x42, 0x3C, 0x00),
    "0": (0x3C, 0x46, 0x4A, 0x52, 0x62, 0x42, 0x3C, 0x00),
    "!": (0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0x00),
    "I": (0x3C, 0x18, 0x18, 0x18, 0x18, 0x18, 0x3C, 0x00),
    "Z": (0x7E, 0x04, 0x08, 0x10, 0x20, 0x40, 0x7E, 0x00),
    "S": (0x3C, 0x42, 0x40, 0x3C, 0x02, 0x42, 0x3C, 0x00),
    "$": (0x18, 0x3E, 0x58, 0x3C, 0x1A, 0x7C, 0x18, 0x00),
    "8": (0x3C, 0x42, 0x42, 0x3C, 0x42, 0x42, 0x3C, 0x00),
    "W": (0x42, 0x42, 0x42, 0x5A, 0x66, 0x42, 0x42, 0x00),
    "M": (0x42, 0x66, 0x5A, 0x42, 0x42, 0x42, 0x42, 0x00),
    "H": (0x42, 0x42, 0x42, 0x7E, 0x42, 0x42, 0x42, 0x00),
    "A": (0x18, 0x24, 0x42, 0x7E, 0x42, 0x42, 0x42, 0x00),
    "V": (0x42, 0x42, 0x42, 0x42, 0x24, 0x24, 0x18, 0x00),
    "1": (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0x00),
    "{": (0x0E, 0x18, 0x18, 0x30, 0x18, 0x18, 0x0E, 0x00),
    "}": (0x70, 0x18, 0x18, 0x0C, 0x18, 0x18, 0x70, 0x00),
    "_": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x7E, 0x00),
    "2": (0x3C, 0x42, 0x02, 0x1C, 0x20, 0x40, 0x7E, 0x00),
    "3": (0x3C, 0x42, 0x02, 0x1C, 0x02, 0x42, 0x3C, 0x00),
    "4": (0x08, 0x18, 0x28, 0x48, 0x7E, 0x08, 0x08, 0x00),
    "5": (0x7E, 0x40, 0x7C, 0x02, 0x02, 0x42, 0x3C, 0x00),
    "6": (0x3C, 0x40, 0x7C, 0x42, 0x42, 0x42, 0x3C, 0x00),
    "7": (0x7E, 0x02, 0x04, 0x08, 0x10, 0x20, 0x20, 0x00),
    "9": (0x3C, 0x42, 0x42, 0x3E, 0x02, 0x42, 0x3C, 0x00),
    "?": (0x3C, 0x42, 0x04, 0x18, 0x18, 0x00, 0x18, 0x00),
    "(": (0x0C, 0x18, 0x30, 0x30, 0x30, 0x18, 0x0C, 0x00),
    ")": (0x30, 0x18, 0x0C, 0x0C, 0x0C, 0x18, 0x30, 0x00),
    '"': (0x24, 0x24, 0x24, 0x00, 0x00, 0x00, 0x00, 0x00),
    "'": (0x18, 0x18, 0x18, 0x00, 0x00, 0x00, 0x00, 0x00),
    "`": (0x30, 0x18, 0x0C, 0x00, 0x00, 0x00, 0x00, 0x00),
    "B": (0x7C, 0x42, 0x42, 0x7C, 0x42, 0x42, 0x7C, 0x00),
    "C": (0x3C, 0x42, 0x40, 0x40, 0x40, 0x42, 0x3C, 0x00),
    "D": (0x78, 0x44, 0x42, 0x42, 0x42, 0x44, 0x78, 0x00),
    "E": (0x7E, 0x40, 0x40, 0x7C, 0x40, 0x40, 0x7E, 0x00),
    "F": (0x7E, 0x40, 0x40, 0x7C, 0x40, 0x40, 0x40, 0x00),
    "G": (0x3C, 0x42, 0x40, 0x4E, 0x42, 0x42, 0x3C, 0x00),
    "J": (0x1E, 0x04, 0x04, 0x04, 0x44, 0x44, 0x38, 0x00),
    "K": (0x42, 0x44, 0x48, 0x70, 0x48, 0x44, 0x42, 0x00),
    "L": (0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x7E, 0x00),
    "N": (0x42, 0x62, 0x52, 0x4A, 0x46, 0x42, 0x42, 0x00),
    "P": (0x7C, 0x42, 0x42, 0x7C, 0x40, 0x40, 0x40, 0x00),
    "Q": (0x3C, 0x42, 0x42, 0x42, 0x4A, 0x44, 0x3A, 0x00),
    "R": (0x7C, 0x42, 0x42, 0x7C, 0x48, 0x44, 0x42, 0x00),
    "T": (0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00),
    "U": (0x42, 0x42, 0x42, 0x42, 0x42, 0x42, 0x3C, 0x00),
    "Y": (0x42, 0x42, 0x24, 0x18, 0x18, 0x18, 0x18, 0x00),
}

# 64 glifos no atlas 16x4 (128x64 px, potência de 2)
ATLAS_CHARS: tuple[str, ...] = (
    # Row 0 (0..15): rampa de luminância (mais escuro -> mais brilhante)
    " ", ".", ",", ":", "-", ";", "~", "=", "+", "*", "x", "o", "#", "%", "&", "@",
    # Row 1 (16..31): estrutural / arquitetural / direcional
    "|", "-", "+", "=", "#", "/", "\\", "X", "[", "]", "<", ">", "^", "v", "O", "0",
    # Row 2 (32..47): energia / raio / digital / glitch
    "!", "I", "Z", "S", "$", "&", "8", "W", "M", "H", "A", "V", "1", "{", "}", "_",
    # Row 3 (48..63): dígitos e acentos
    "2", "3", "4", "5", "6", "7", "9", "?", "(", ")", '"', "'", "`", ",", ";", "@",
)

_RAMP_CHARS: tuple[str, ...] = ATLAS_CHARS[:16]

# Cache CPU dos pixels do atlas (128x64, valores 0 ou 1)
_ATLAS_BITMAP_CACHE: list[tuple[int, int]] | None = None


def validate_ascii_table() -> bool:
    """Valida que todos os glifos usam apenas ASCII imprimível 7-bit (32..126)."""
    if len(ATLAS_CHARS) != 64:
        return False
    for ch in ATLAS_CHARS:
        if len(ch) != 1 or not (32 <= ord(ch) <= 126):
            return False
        if ch not in ASCII_FONT_8X8:
            return False
    for ch, rows in ASCII_FONT_8X8.items():
        if len(ch) != 1 or not (32 <= ord(ch) <= 126):
            return False
        if len(rows) != 8:
            return False
        for row_val in rows:
            if not isinstance(row_val, int) or not (0 <= row_val <= 255):
                return False
    return True


def _get_atlas_set_pixels() -> list[tuple[int, int]]:
    """Devolve lista cacheada de coordenadas `(px, py)` acesas no atlas 128x64."""
    global _ATLAS_BITMAP_CACHE
    if _ATLAS_BITMAP_CACHE is not None:
        return _ATLAS_BITMAP_CACHE
    pts: list[tuple[int, int]] = []
    for idx, ch in enumerate(ATLAS_CHARS):
        col = idx % 16
        row = idx // 16
        bitmap = ASCII_FONT_8X8[ch]
        bx = col * 8
        by = row * 8
        for gy in range(8):
            bits = bitmap[gy]
            for gx in range(8):
                if (bits >> (7 - gx)) & 1:
                    pts.append((bx + gx, by + gy))
    _ATLAS_BITMAP_CACHE = pts
    return pts


# ---------------------------------------------------------------------------
# Helper GLSL 1.20 compartilhado
# ---------------------------------------------------------------------------

GLSL_ASCII_HELPER = """
uniform sampler2D u_ascii_atlas;

float ascii_glyph(float glyph_idx, vec2 cell_uv) {
    float idx = floor(clamp(glyph_idx, 0.0, 63.0) + 0.001);
    float col = mod(idx, 16.0);
    float row = floor(idx / 16.0);
    vec2 guv = vec2(
        (col + clamp(cell_uv.x, 0.03, 0.97)) / 16.0,
        (7.0 - row + clamp(cell_uv.y, 0.03, 0.97)) / 8.0
    );
    return texture2D(u_ascii_atlas, guv).r;
}

float ascii_ramp(float lum, vec2 cell_uv) {
    float idx = floor(clamp(lum, 0.0, 0.999) * 15.99);
    return ascii_glyph(idx, cell_uv);
}

vec2 triplanar_ascii_uv(vec3 pos, vec3 nrm, float scale) {
    vec3 an = abs(nrm);
    if (an.z >= an.x && an.z >= an.y) {
        return pos.xy * scale;
    } else if (an.x >= an.y) {
        return pos.yz * scale;
    } else {
        return pos.xz * scale;
    }
}
"""


# ---------------------------------------------------------------------------
# Builders Panda3D (importação lazy)
# ---------------------------------------------------------------------------


def build_ascii_atlas_pnm():
    """Constrói `PNMImage` 128x64 RGBA do atlas de 64 glifos ASCII 8x8."""
    from panda3d.core import PNMImage

    img = PNMImage(128, 64, 4)
    img.fill(0.0, 0.0, 0.0)
    img.alphaFill(0.0)
    for px, py in _get_atlas_set_pixels():
        img.setXelA(px, py, 1.0, 1.0, 1.0, 1.0)
    return img


def make_ascii_atlas_texture():
    """Cria nova `Texture` 128x64 do atlas ASCII com filtragem nearest e clamp."""
    from panda3d.core import SamplerState, Texture

    img = build_ascii_atlas_pnm()
    tex = Texture("dualnode_ascii_atlas")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_clamp)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def stamp_glyph_pnm(
    img,
    cell_x: int,
    cell_y: int,
    char: str,
    fg_rgba: tuple[float, float, float, float],
    bg_rgba: tuple[float, float, float, float],
    cell_size: int = 8,
) -> None:
    """Estampa um glifo ASCII 8x8 em coordenadas de célula `(cell_x, cell_y)` num `PNMImage`."""
    bitmap = ASCII_FONT_8X8.get(char, ASCII_FONT_8X8[" "])
    w, h = img.getXSize(), img.getYSize()
    x0 = cell_x * cell_size
    y0 = cell_y * cell_size
    fr, fg, fb, fa = fg_rgba
    br, bg, bb, ba = bg_rgba
    for py in range(cell_size):
        iy = y0 + py
        if iy < 0 or iy >= h:
            continue
        gy = min(7, (py * 8) // cell_size)
        bits = bitmap[gy]
        for px in range(cell_size):
            ix = x0 + px
            if ix < 0 or ix >= w:
                continue
            gx = min(7, (px * 8) // cell_size)
            if (bits >> (7 - gx)) & 1:
                img.setXelA(ix, iy, fr, fg, fb, fa)
            else:
                img.setXelA(ix, iy, br, bg, bb, ba)


def stamp_glyph_bgra(
    buf: bytearray,
    tex_w: int,
    tex_h: int,
    cell_x: int,
    cell_y: int,
    char: str,
    fg_rgba_u8: tuple[int, int, int, int],
    bg_rgba_u8: tuple[int, int, int, int] | None = None,
) -> None:
    """Estampa um glifo ASCII 8x8 em buffer BGRA bottom-up (Panda3D `FRgba`)."""
    bitmap = ASCII_FONT_8X8.get(char, ASCII_FONT_8X8[" "])
    fr, fg, fb, fa = fg_rgba_u8
    x0 = cell_x * 8
    y0 = cell_y * 8
    for gy in range(8):
        py = y0 + gy
        if py < 0 or py >= tex_h:
            continue
        row = tex_h - 1 - py
        bits = bitmap[gy]
        for gx in range(8):
            px = x0 + gx
            if px < 0 or px >= tex_w:
                continue
            idx = (row * tex_w + px) * 4
            if (bits >> (7 - gx)) & 1:
                buf[idx] = fb
                buf[idx + 1] = fg
                buf[idx + 2] = fr
                buf[idx + 3] = fa
            elif bg_rgba_u8 is not None:
                br, bg, bb, ba = bg_rgba_u8
                buf[idx] = bb
                buf[idx + 1] = bg
                buf[idx + 2] = br
                buf[idx + 3] = ba


def _luminance_to_ramp_char(val: float) -> str:
    idx = max(0, min(15, int(val * 15.99)))
    return _RAMP_CHARS[idx]


def build_ascii_grid_texture(
    size: int = 128,
    floor_color: tuple[float, float, float] = FLOOR_COLOR,
    grid_color: tuple[float, float, float] = GRID_COLOR,
    wall_color: tuple[float, float, float] = WALL_COLOR,
):
    """Textura tileable da grade do piso construída inteiramente com glifos ASCII 8x8."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    fr, fg, fb = floor_color
    gr, gg, gb = grid_color
    wr, wg, wb = wall_color
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    bg = (fr, fg, fb, 1.0)
    border_fg = (
        min(1.0, gr * 1.4 + wr * 0.20),
        min(1.0, gg * 1.4 + wg * 0.20),
        min(1.0, gb * 1.4 + wb * 0.20),
        1.0,
    )
    halo_fg = (
        min(1.0, fr + gr * 0.45),
        min(1.0, fg + gg * 0.45),
        min(1.0, fb + gb * 0.45),
        1.0,
    )
    subtle_fg = (
        min(1.0, fr + gr * 0.20),
        min(1.0, fg + gg * 0.20),
        min(1.0, fb + gb * 0.20),
        1.0,
    )

    for cy in range(rows):
        for cx in range(cols):
            on_x = cx == 0 or cx == cols - 1
            on_y = cy == 0 or cy == rows - 1
            if on_x and on_y:
                stamp_glyph_pnm(img, cx, cy, "+", border_fg, bg)
            elif on_y:
                stamp_glyph_pnm(img, cx, cy, "-", border_fg, bg)
            elif on_x:
                stamp_glyph_pnm(img, cx, cy, "|", border_fg, bg)
            elif cx == 1 or cx == cols - 2 or cy == 1 or cy == rows - 2:
                stamp_glyph_pnm(img, cx, cy, ":", halo_fg, bg)
            elif (cx + cy) % 2 == 0:
                stamp_glyph_pnm(img, cx, cy, ".", subtle_fg, bg)
            else:
                stamp_glyph_pnm(img, cx, cy, " ", bg, bg)

    tex = Texture("arena_grid_proc")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_repeat)
    tex.setWrapV(SamplerState.WM_repeat)
    tex.setMinfilter(SamplerState.FT_linear_mipmap_linear)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_flash_texture(size: int = 96):
    """Anel luminoso radial em ASCII para pulsos de `flash()` no modo fallback/`low`."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    half_c = (cols - 1) * 0.5
    half_r = (rows - 1) * 0.5
    bg = (0.0, 0.0, 0.0, 0.0)

    for cy in range(rows):
        ny = (cy - half_r) / max(1.0, half_r)
        for cx in range(cols):
            nx = (cx - half_c) / max(1.0, half_c)
            r = math.hypot(nx, ny)
            if r >= 1.0:
                stamp_glyph_pnm(img, cx, cy, " ", bg, bg)
            else:
                ring = math.exp(-((r - 0.74) / 0.16) ** 2)
                core = math.exp(-(r * 2.2) ** 2) * 0.45
                val = min(1.0, ring + core)
                ch = _luminance_to_ramp_char(val)
                stamp_glyph_pnm(img, cx, cy, ch, (1.0, 1.0, 1.0, val), bg)

    tex = Texture("arena_flash_ring")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_clamp)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_underglow_texture(size: int = 64):
    """Textura procedural de brilho difuso elíptico sob a moto em ASCII."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    half_c = (cols - 1) * 0.5
    half_r = (rows - 1) * 0.5
    bg = (0.0, 0.0, 0.0, 0.0)

    for cy in range(rows):
        ny = (cy - half_r) / max(1.0, half_r)
        for cx in range(cols):
            nx = (cx - half_c) / max(1.0, half_c)
            r2 = nx * nx + ny * ny
            if r2 >= 1.0:
                stamp_glyph_pnm(img, cx, cy, " ", bg, bg)
            else:
                a = math.exp(-4.2 * r2) * ((1.0 - r2) ** 1.6)
                ch = _luminance_to_ramp_char(a)
                stamp_glyph_pnm(img, cx, cy, ch, (a, a, a, a), bg)

    tex = Texture("dualnode_bike_underglow")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_clamp)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_headlight_cone_texture(size: int = 64):
    """Textura procedural de facho de luz cônico projetado à frente no chão em ASCII."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    bg = (0.0, 0.0, 0.0, 0.0)

    for cy in range(rows):
        v = cy / float(max(1, rows - 1))
        half_span = 0.09 + 0.35 * v
        long_fade = ((1.0 - v) ** 1.8) * min(1.0, v * 10.0)
        for cx in range(cols):
            u = abs(cx / float(max(1, cols - 1)) - 0.5)
            if u >= half_span or long_fade <= 0.01:
                stamp_glyph_pnm(img, cx, cy, " ", bg, bg)
            else:
                lat = math.cos((u / half_span) * 0.5 * math.pi) ** 2.2
                a = lat * long_fade
                if a > 0.55:
                    ch = "^"
                elif a > 0.30:
                    ch = "|"
                else:
                    ch = _luminance_to_ramp_char(a)
                stamp_glyph_pnm(img, cx, cy, ch, (a, a, a, a), bg)

    tex = Texture("dualnode_bike_headlight_cone")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_clamp)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_player_aura_texture(size: int = 64):
    """Aura luminosa no piso para destacar o jogador local em símbolos ASCII."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    half_c = (cols - 1) * 0.5
    half_r = (rows - 1) * 0.5
    bg = (0.0, 0.0, 0.0, 0.0)

    for cy in range(rows):
        ny = (cy - half_r) / max(1.0, half_r)
        for cx in range(cols):
            nx = (cx - half_c) / max(1.0, half_c)
            r = math.hypot(nx, ny)
            if r >= 1.0:
                stamp_glyph_pnm(img, cx, cy, " ", bg, bg)
            else:
                base_glow = math.exp(-3.6 * r * r) * ((1.0 - r) ** 1.7)
                fwd_accent = 0.0
                if ny > 0.18:
                    ang_fall = math.exp(-((nx / max(0.16, 0.52 - 0.34 * ny)) ** 2) * 3.4)
                    fwd_accent = ang_fall * math.exp(-((ny - 0.54) / 0.22) ** 2) * 0.34
                a = min(1.0, base_glow * 0.44 + fwd_accent)
                ch = "^" if fwd_accent > 0.14 else _luminance_to_ramp_char(a * 1.4)
                stamp_glyph_pnm(img, cx, cy, ch, (a, a, a, a), bg)

    tex = Texture("dualnode_bike_player_aura")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_clamp)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_trail_texture(size: int = 64):
    """Textura ASCII da cortina de luz para fallback/`low`."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    row_chars = ("=", "-", "~", "@", "#", "~", "-", "=")

    for cy in range(rows):
        ch = row_chars[cy % len(row_chars)]
        is_rail = cy in (0, rows - 1)
        is_core = cy in (rows // 2 - 1, rows // 2)
        fg_lum = 1.0 if (is_rail or is_core) else 0.72
        bg_lum = 0.25 if (is_rail or is_core) else 0.12
        for cx in range(cols):
            stamp_glyph_pnm(
                img,
                cx,
                cy,
                ch,
                (fg_lum, fg_lum, fg_lum, 1.0),
                (bg_lum, bg_lum, bg_lum, 0.75),
            )

    tex = Texture("dualnode_ascii_trail")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_repeat)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_fx_ring_texture(size: int = 64):
    """Textura ASCII tileable para anéis de choque expansivos no chão."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    row_chars = (":", "*", "#", "@", "@", "#", "*", ":")

    for cy in range(rows):
        ch = row_chars[cy % len(row_chars)]
        v_norm = abs((cy / float(max(1, rows - 1))) - 0.5) * 2.0
        alpha = max(0.25, 1.0 - v_norm * 0.7)
        for cx in range(cols):
            stamp_glyph_pnm(
                img,
                cx,
                cy,
                ch,
                (1.0, 1.0, 1.0, alpha),
                (0.15, 0.15, 0.15, alpha * 0.25),
            )

    tex = Texture("dualnode_ascii_fx_ring")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_repeat)
    tex.setWrapV(SamplerState.WM_clamp)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex


def build_ascii_fx_beam_texture(size: int = 64):
    """Textura ASCII tileable para a coluna vertical de vitória."""
    from panda3d.core import PNMImage, SamplerState, Texture

    img = PNMImage(size, size, 4)
    cols = max(2, size // 8)
    rows = max(2, size // 8)
    col_chars = ("|", "!", "^", "#", "@", "#", "^", "!")

    for cy in range(rows):
        for cx in range(cols):
            ch = col_chars[cx % len(col_chars)]
            stamp_glyph_pnm(
                img,
                cx,
                cy,
                ch,
                (1.0, 1.0, 1.0, 1.0),
                (0.22, 0.22, 0.22, 0.35),
            )

    tex = Texture("dualnode_ascii_fx_beam")
    tex.load(img)
    tex.setWrapU(SamplerState.WM_repeat)
    tex.setWrapV(SamplerState.WM_repeat)
    tex.setMinfilter(SamplerState.FT_nearest)
    tex.setMagfilter(SamplerState.FT_nearest)
    return tex
