"""Gerenciador procedural dos rastros de luz contínuos (Agente 4).

Separa a lógica pura de construção da malha (`RibbonBuilder` e reconstrução
topológica `reconstruct_cell_chains`) do código Panda3D (`TrailManager`),
permitindo testes unitários completos sem GPU nem contexto OpenGL.
"""

from __future__ import annotations

import logging
import math
import time

from common.game_logic import MAX_TRAIL_LENGTH_MAPA2
from peer.gfx.ascii_textures import (
    GLSL_ASCII_HELPER,
    build_ascii_trail_texture,
    make_ascii_atlas_texture,
)
from peer.gfx.palette import (
    CELL_SIZE,
    DIR_DELTA,
    OPPOSITE_DIR,
    TAIL_OFFSET,
    player_color,
)
from peer.gfx.scene import grid_to_world as scene_grid_to_world
from peer.gfx.state import FrameState, Pose

log = logging.getLogger("dualnode.gfx.trails")

# Parâmetros geométricos padrão da cortina de luz
VERTS_PER_POINT = 5
INDICES_PER_SEGMENT = 18  # 3 quads (faixa no chão + cortina inf + cortina sup) * 2 tris * 3
DEFAULT_MAX_POINTS = 2048

TRAIL_HEIGHT = 0.37
TRAIL_MID_HEIGHT = 0.17
TRAIL_Z_BASE = 0.004
TRAIL_BASE_HALF_WIDTH = 0.19

_COLLINEAR_ANGLE_RAD = math.radians(1.5)
_COLLINEAR_PERP_EPS = 0.008
_MIN_POINT_DIST = 0.015

_TRAIL_VERT_SHADER = """#version 120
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

_TRAIL_FRAG_SHADER = """#version 120
uniform float u_time;
uniform float u_intensity;
uniform float u_flicker;
uniform float u_head_u;
uniform vec3 u_trail_color;
varying vec4 v_color;
varying vec2 v_uv;
""" + GLSL_ASCII_HELPER + """
void main() {
    float h = clamp(v_uv.y, 0.0, 1.0);
    // Separa faixa de ancoragem no piso (v_uv.y == 0 e alpha == 0.72) da cortina vertical
    float is_floor = step(v_uv.y, 0.001) * step(v_color.a, 0.85);
    float flicker_mod = mix(1.0, 0.62 + 0.38 * sin(u_time * 44.0 + v_uv.x * 4.2), u_flicker);
    vec3 base_col = u_trail_color;

    // Funil aerodinamico na saida do emissor traseiro (emerge suavemente sem degrau reto)
    float lead_s = 1.0;
    float lead_alpha = 1.0;
    if (u_head_u > 0.05) {
        float dist_tip = max(0.0, u_head_u - v_uv.x);
        lead_s = smoothstep(0.0, 1.0, clamp(dist_tip / 0.32, 0.0, 1.0));
        lead_alpha = smoothstep(0.0, 0.06, dist_tip);
    }

    if (is_floor > 0.5) {
        float lat = clamp((v_color.a - 0.70) / 0.14, 0.0, 1.0);
        float edge_fall = clamp(1.0 - abs(lat * 2.0 - 1.0), 0.0, 1.0);
        float fall = edge_fall * edge_fall;
        vec2 f_grid = vec2(v_uv.x * 4.5, lat * 2.0);
        vec2 f_cuv = fract(f_grid);
        float fg_idx = edge_fall > 0.5 ? 19.0 : 17.0; // '=' / '-'
        float f_mask = ascii_glyph(fg_idx, f_cuv);
        float f_alpha = clamp(0.48 * fall * lead_alpha * lead_s * u_intensity * flicker_mod * mix(0.28, 1.0, f_mask), 0.0, 0.64);
        vec3 f_rgb = mix(base_col, vec3(1.0, 1.0, 1.0), 0.30 * edge_fall) * (1.22 * u_intensity * flicker_mod * mix(0.28, 1.25, f_mask));
        gl_FragColor = vec4(f_rgb * f_alpha, f_alpha);
        return;
    }

    float h_min = mix(0.06, 0.0, lead_s);
    float h_max = mix(0.62, 1.0, lead_s);
    if (u_head_u > 0.05 && (h < h_min || h > h_max)) {
        discard;
    }
    float hn = clamp((h - h_min) / max(0.001, h_max - h_min), 0.0, 1.0);

    float flow = 0.90 + 0.10 * sin(v_uv.x * 2.6 - u_time * 5.0);
    float h_ribs = 0.93 + 0.07 * sin(hn * 30.0 + u_time * 2.4);
    float v_grid = 0.96 + 0.04 * sin(v_uv.x * 14.0);
    float mid_dip = 0.38 + 0.08 * pow(abs(hn - 0.50) * 2.0, 1.8);

    float top_edge = smoothstep(0.925, 0.992, hn);
    float top_halo = exp(-(1.0 - hn) * 20.0);
    float bot_edge = exp(-hn * 26.0);
    float bot_halo = exp(-hn * 11.0);

    float alpha = clamp((mid_dip + top_edge * 0.44 + bot_edge * 0.38) * lead_alpha * u_intensity * flicker_mod, 0.0, 0.88);

    float core_band = exp(-pow((hn - 0.42) / 0.12, 2.0));
    float floor_streak = exp(-pow((hn - 0.07) / 0.09, 2.0));
    float speed_streaks = 0.90 + 0.16 * sin(v_uv.x * 16.0 - u_time * 24.0 + hn * 6.0);

    vec3 body_col = base_col * (1.08 * flow * h_ribs * v_grid * speed_streaks);
    vec3 hot_core = mix(base_col, vec3(1.0, 1.0, 1.0), 0.32) * ((0.98 * core_band + 0.42 * floor_streak) * speed_streaks);
    vec3 rail_col = mix(base_col * 1.38, vec3(1.0, 1.0, 1.0), 0.20);

    vec3 out_rgb = body_col * alpha
        + hot_core * lead_alpha * (0.65 + 0.35 * lead_s) * u_intensity * flicker_mod
        + rail_col * lead_alpha * (top_edge * 0.54 + top_halo * 0.14 + bot_edge * 0.46 + bot_halo * 0.12)
        * u_intensity * flicker_mod;

    // Padrao ASCII na cortina de luz: bordas '=', nucleo '@'/'#'/'>', aura '~'/'-'/':'
    vec2 t_grid = vec2(v_uv.x * 4.5, hn * 4.0);
    vec2 t_cid = floor(t_grid);
    vec2 t_cuv = fract(t_grid);
    float glyph_idx = 6.0; // '~'
    if (hn > 0.84 || hn < 0.16) {
        glyph_idx = mod(t_cid.x, 4.0) < 0.5 ? 20.0 : 19.0; // '#' / '='
    } else if (core_band > 0.35) {
        float phase_c = floor(mod(t_cid.x - u_time * 10.0, 4.0));
        glyph_idx = phase_c < 1.0 ? 15.0 : (phase_c < 2.0 ? 20.0 : (phase_c < 3.0 ? 27.0 : 13.0)); // '@' / '#' / '>' / '%'
    } else {
        glyph_idx = mod(t_cid.x + t_cid.y, 2.0) < 0.5 ? 6.0 : 4.0; // '~' / '-'
    }
    float g_mask = ascii_glyph(glyph_idx, t_cuv);
    out_rgb *= mix(0.24, 1.28, g_mask);
    alpha *= mix(0.32, 1.0, g_mask);

    gl_FragColor = vec4(out_rgb, alpha);
}
"""


def emission_point_grid(pose: Pose, tail_offset: float = TAIL_OFFSET) -> tuple[float, float]:
    """Calcula o ponto de emissão do rastro em coordenadas de grade (float).

    Pela convenção do projeto (`DIR_HEADING`), `heading_deg` é o ângulo H do
    Panda3D em graus anti-horários visto de cima, com `0°` apontando para `U`
    `(0, -1)` na grade. Logo o vetor à frente na grade é `(-sin(H), -cos(H))`.
    O ponto de emissão fica `tail_offset` células atrás do centro da moto.
    Quando `tail_offset == TAIL_OFFSET` e `pose.tail_x`/`pose.tail_y` estão
    preenchidos, usa diretamente essas coordenadas.
    """
    if tail_offset == TAIL_OFFSET:
        tail_x = getattr(pose, "tail_x", None)
        tail_y = getattr(pose, "tail_y", None)
        if tail_x is not None and tail_y is not None:
            return (float(tail_x), float(tail_y))
    rad = math.radians(pose.heading_deg)
    fwd_gx = -math.sin(rad)
    fwd_gy = -math.cos(rad)
    return (pose.x - fwd_gx * tail_offset, pose.y - fwd_gy * tail_offset)


def _neighbors4(cell: tuple[int, int]) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Devolve vizinhos 4-conectados como `((nx, ny), (dx, dy))` em ordem estável."""
    cx, cy = cell
    return [
        ((cx + dx, cy + dy), (dx, dy))
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0))
    ]


def reconstruct_cell_chains(
    cells_for_pid: set[tuple[int, int]] | list[tuple[int, int]],
    head: tuple[int, int] | None = None,
    head_dir: str | None = None,
) -> list[list[tuple[int, int]]]:
    """Reconstrói cadeias ordenadas de células a partir de um conjunto não ordenado.

    Limitação inerente e documentada: `GameView.cells` armazena apenas
    `{(x, y): pid}` sem ordem temporal ou timestamps. Quando um jogador percorre
    trechos paralelos adjacentes (distância de 1 célula entre passagens), o grafo
    4-conectado passa a ter nós de grau 3 ou 4 e ciclos artificiais, tornando a
    ordem original ambígua.

    Heurística adotada (priorizando correção visual sem falsas ligações):
    1. Se `head` for informado e pertencer ao conjunto, parte de `head` (dando
       preferência ao passo oposto a `head_dir`, se conhecido) caminhando de volta
       até uma ponta e inverte a cadeia ao final para manter ordem `início -> cabeça`.
    2. Sem `head`, parte da célula de menor grau 4-conectado (extremidade grau 1),
       desempatando por coordenada `(x, y)`.
    3. A cada passo, prefere vizinhos não-visitados na mesma direção do passo
       anterior (seguir em linha reta evita zigue-zagues entre trechos paralelos);
       em empate, escolhe o vizinho de menor grau restante (evita ilhas órfãs).
    4. Se uma escolha ambígua deixar células isoladas fora da cadeia principal,
       inicia novas cadeias separadas para as células restantes, garantindo 100%
       de cobertura sem jamais ligar células não adjacentes por cima de espaços
       vazios.
    """
    restantes = {(int(x), int(y)) for (x, y) in cells_for_pid}
    if not restantes:
        return []

    def grau_restante(c: tuple[int, int]) -> int:
        return sum(1 for nb, _ in _neighbors4(c) if nb in restantes)

    def caminhar_de(inicio: tuple[int, int], dir_inicial: tuple[int, int] | None) -> list[tuple[int, int]]:
        cadeia = [inicio]
        restantes.remove(inicio)
        atual = inicio
        ult_dir = dir_inicial

        while True:
            cands = [(nb, d) for nb, d in _neighbors4(atual) if nb in restantes]
            if not cands:
                break

            def chave_escolha(item: tuple[tuple[int, int], tuple[int, int]]):
                nb, d = item
                if ult_dir is not None:
                    # 1 = reto, 0 = curva 90°, -1 = oposto
                    alin = ult_dir[0] * d[0] + ult_dir[1] * d[1]
                else:
                    alin = 0
                # Maior alinhamento primeiro; depois menor grau restante (>0 preferível a beco isolado se houver mais nós, mas grau 1 primeiro fecha ramos)
                return (-alin, grau_restante(nb), nb[0], nb[1])

            prox, step_dir = min(cands, key=chave_escolha)
            cadeia.append(prox)
            restantes.remove(prox)
            atual = prox
            ult_dir = step_dir

        return cadeia

    chains: list[list[tuple[int, int]]] = []

    if head is not None and head in restantes:
        dir_reversa = None
        if head_dir in OPPOSITE_DIR:
            dir_reversa = DIR_DELTA[OPPOSITE_DIR[head_dir]]
        cadeia_head = caminhar_de(head, dir_reversa)
        cadeia_head.reverse()  # agora termina exatamente em `head`
        chains.append(cadeia_head)

    while restantes:
        inicio = min(restantes, key=lambda c: (grau_restante(c), c[0], c[1]))
        chains.append(caminhar_de(inicio, None))

    # Se havia head, mantém a cadeia principal (com head) por último para que
    # a extremidade ativa da fita termine justamente na cabeça da moto.
    if head is not None and len(chains) > 1:
        chains = chains[1:] + [chains[0]]

    return chains


class RibbonBuilder:
    """Construtor geométrico puro de fitas/cortinas de luz incrementais.

    Não importa Panda3D. Gera vértices `V3c4t2` (`x, y, z, r, g, b, a, u, v`)
    e índices de triângulos com:
    - fusão automática de segmentos praticamente colineares (extensão O(1));
    - bissetriz suavizada em curvas e dobras com clamp de esquadria;
    - faixa brilhante no chão + cortina vertical de 3 níveis com degradê até alpha 0;
    - suporte a múltiplas polilinhas independentes (`start_polyline`) sem ligação falsa;
    - rastreamento estrito do intervalo sujo (`dirty_range`) para escrita incremental na GPU.
    """

    def __init__(
        self,
        color: tuple[float, float, float] = (0.0, 0.9, 1.0),
        *,
        max_points: int = DEFAULT_MAX_POINTS,
        height: float = TRAIL_HEIGHT,
        mid_height: float = TRAIL_MID_HEIGHT,
        z_base: float = TRAIL_Z_BASE,
        base_half_width: float = TRAIL_BASE_HALF_WIDTH,
        collinear_angle_deg: float = 1.5,
        collinear_perp_eps: float = _COLLINEAR_PERP_EPS,
        min_point_dist: float = _MIN_POINT_DIST,
    ) -> None:
        self.color = (float(color[0]), float(color[1]), float(color[2]))
        self.max_points = max(int(max_points), 16)
        self.height = float(height)
        self.mid_height = max(0.01, min(float(mid_height), self.height * 0.9))
        self.z_base = float(z_base)
        self.base_half_width = float(base_half_width)
        self.collinear_angle_rad = math.radians(max(0.0, float(collinear_angle_deg)))
        self.collinear_perp_eps = max(0.0, float(collinear_perp_eps))
        self.min_point_dist = max(1e-5, float(min_point_dist))

        self._points: list[tuple[float, float]] = []
        self._polylines: list[int] = [0]
        self._cum_dist: list[float] = []
        self._verts: list[tuple[float, float, float, float, float, float, float, float, float]] = []
        self._indices: list[int] = []
        self._last_dir_xy: tuple[float, float] | None = None

        self._dirty_pt_start = 0
        self._dirty_pt_end = 0
        self._dirty_idx_start = 0
        self._dirty_idx_reset = False

    @property
    def point_count(self) -> int:
        """Quantidade total de pontos atualmente no buffer da fita."""
        return len(self._points)

    @property
    def vertex_count(self) -> int:
        """Quantidade total de vértices gerados (`point_count * VERTS_PER_POINT`)."""
        return len(self._verts)

    @property
    def triangle_count(self) -> int:
        """Quantidade total de triângulos gerados."""
        return len(self._indices) // 3

    @property
    def points(self) -> list[tuple[float, float]]:
        """Lista dos pontos da fita (somente leitura lógica)."""
        return list(self._points)

    @property
    def vertices(self) -> list[tuple[float, float, float, float, float, float, float, float, float]]:
        """Lista dos vértices `(x, y, z, r, g, b, a, u, v)` gerados."""
        return self._verts

    @property
    def indices(self) -> list[int]:
        """Lista plana dos índices de triângulos."""
        return self._indices

    @property
    def tip_u(self) -> float:
        """Comprimento acumulado `u` da ponta ativa quando há uma única polilinha contínua."""
        if not self._cum_dist or len(self._polylines) != 1:
            return -1.0
        return float(self._cum_dist[-1])

    def reset(self, color: tuple[float, float, float] | None = None) -> None:
        """Limpa toda a geometria mantendo parâmetros de configuração."""
        if color is not None:
            self.color = (float(color[0]), float(color[1]), float(color[2]))
        self._points.clear()
        self._polylines = [0]
        self._cum_dist.clear()
        self._verts.clear()
        self._indices.clear()
        self._last_dir_xy = None
        self._dirty_pt_start = 0
        self._dirty_pt_end = 0
        self._dirty_idx_start = 0
        self._dirty_idx_reset = True

    def set_color(self, color: tuple[float, float, float]) -> None:
        """Atualiza a cor RGB base e reescreve as cores dos vértices existentes."""
        self.color = (float(color[0]), float(color[1]), float(color[2]))
        if not self._points:
            return
        for idx in range(len(self._points)):
            self._update_point_vertices(idx)
        self._mark_dirty_points(0, len(self._points))

    def start_polyline(self) -> None:
        """Inicia uma nova polilinha separada no mesmo buffer (sem ligar à anterior)."""
        self._last_dir_xy = None
        if len(self._points) > self._polylines[-1]:
            self._polylines.append(len(self._points))

    @property
    def last_point(self) -> tuple[float, float] | None:
        """Último ponto da polilinha atual, ou None se estiver vazia."""
        if len(self._points) > self._polylines[-1]:
            return self._points[-1]
        return None

    def push_polyline(self, pts: list[tuple[float, float]]) -> None:
        """Adiciona uma sequência completa de pontos como polilinha isolada."""
        if not pts:
            return
        self.start_polyline()
        for wx, wy in pts:
            self.push_point(wx, wy)

    def last_polyline_endpoints(
        self,
    ) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """Retorna `(inicio, fim)` da última polilinha, ou None se tiver < 2 pontos."""
        start = self._polylines[-1]
        if len(self._points) - start < 2:
            return None
        return (self._points[start], self._points[-1])

    def reverse_current_polyline(self) -> None:
        """Inverte a ordem da última polilinha (usado ao descobrir a cabeça após rebuild)."""
        start = self._polylines[-1]
        end = len(self._points)
        if end - start <= 1:
            return
        sub = list(reversed(self._points[start:end]))
        self._points[start:end] = sub
        # Recalcula distância acumulada e vértices apenas desta polilinha
        acc = 0.0
        self._cum_dist[start] = 0.0
        for i in range(start + 1, end):
            acc += math.hypot(
                self._points[i][0] - self._points[i - 1][0],
                self._points[i][1] - self._points[i - 1][1],
            )
            self._cum_dist[i] = acc
        for i in range(start, end):
            self._update_point_vertices(i)
        self._last_dir_xy = None
        self._mark_dirty_points(start, end)

    def snap_tip_to_tail(self, wx: float, wy: float) -> None:
        """Ajusta a ponta final após rebuild para coincidir com a traseira da moto."""
        start = self._polylines[-1]
        end = len(self._points)
        if end - start < 2:
            return
        wx, wy = float(wx), float(wy)
        ax, ay = self._points[-2]
        bx, by = self._points[-1]
        abx, aby = bx - ax, by - ay
        ab_len = math.hypot(abx, aby)
        if ab_len < 1e-6:
            return
        # Só ajusta se o ponto da traseira estiver próximo à ponta ao longo do segmento
        proj = ((wx - ax) * abx + (wy - ay) * aby) / ab_len
        if 0.05 < proj <= ab_len + 0.5:
            self._points[-1] = (wx, wy)
            self._cum_dist[-1] = self._cum_dist[-2] + math.hypot(wx - ax, wy - ay)
            self._update_point_vertices(end - 2)
            self._update_point_vertices(end - 1)
            self._mark_dirty_points(end - 2, end)

    def push_point(self, wx: float, wy: float) -> bool:
        """Adiciona ou funde `(wx, wy)` na polilinha atual de forma incremental.

        Retorna `True` se a malha foi alterada e precisa ser sincronizada.
        """
        wx = float(wx)
        wy = float(wy)
        poly_start = self._polylines[-1]
        local_len = len(self._points) - poly_start

        if local_len == 0:
            self._points.append((wx, wy))
            self._cum_dist.append(0.0)
            self._verts.extend([(0.0,) * 9] * VERTS_PER_POINT)
            self._update_point_vertices(len(self._points) - 1)
            self._mark_dirty_points(len(self._points) - 1, len(self._points))
            return True

        bx, by = self._points[-1]
        dx_bq = wx - bx
        dy_bq = wy - by
        len_bq = math.hypot(dx_bq, dy_bq)
        if len_bq < self.min_point_dist:
            return False

        if local_len == 1:
            idx_a = len(self._points) - 1
            self._points.append((wx, wy))
            self._cum_dist.append(self._cum_dist[-1] + len_bq)
            self._verts.extend([(0.0,) * 9] * VERTS_PER_POINT)
            self._update_point_vertices(idx_a)
            self._update_point_vertices(idx_a + 1)
            self._append_segment_indices(idx_a, idx_a + 1)
            self._mark_dirty_points(idx_a, idx_a + 2)
            return True

        # local_len >= 2: testa colinearidade para fundir segmentos retos
        ax, ay = self._points[-2]
        dx_ab = bx - ax
        dy_ab = by - ay
        len_ab = math.hypot(dx_ab, dy_ab)
        dx_aq = wx - ax
        dy_aq = wy - ay
        len_aq = math.hypot(dx_aq, dy_aq)

        if len_ab > 1e-6 and len_aq > 1e-6:
            ux = dx_ab / len_ab
            uy = dy_ab / len_ab
            dot_bq = dx_bq * ux + dy_bq * uy
            perp_q = abs(dx_aq * uy - dy_aq * ux)
            cos_ang = max(-1.0, min(1.0, dot_bq / len_bq))

            if (
                dot_bq > 0.0
                and perp_q <= self.collinear_perp_eps
                and cos_ang >= math.cos(self.collinear_angle_rad)
            ):
                # Funde em-place no último ponto sem criar novos vértices/triângulos
                idx_b = len(self._points) - 1
                self._points[idx_b] = (wx, wy)
                self._cum_dist[idx_b] = self._cum_dist[idx_b - 1] + len_aq
                self._update_point_vertices(idx_b - 1)
                self._update_point_vertices(idx_b)
                self._mark_dirty_points(idx_b - 1, idx_b + 1)
                return True

        # Curva ou mudança de direção: trava o penúltimo e acrescenta um novo ponto
        idx_b = len(self._points) - 1
        idx_c = idx_b + 1
        self._points.append((wx, wy))
        self._cum_dist.append(self._cum_dist[idx_b] + len_bq)
        self._verts.extend([(0.0,) * 9] * VERTS_PER_POINT)
        self._update_point_vertices(idx_b)
        self._update_point_vertices(idx_c)
        self._append_segment_indices(idx_b, idx_c)
        self._mark_dirty_points(idx_b, idx_c + 1)
        return True

    def push_arc_point(
        self,
        wx: float,
        wy: float,
        dir_xy: tuple[float, float] | None = None,
    ) -> bool:
        """Adiciona `(wx, wy)` com subdivisão Hermite cúbica C1 opcional em curvas amplas."""
        wx = float(wx)
        wy = float(wy)

        cur_dir: tuple[float, float] | None = None
        if dir_xy is not None:
            dx_d = float(dir_xy[0])
            dy_d = float(dir_xy[1])
            mag_d = math.hypot(dx_d, dy_d)
            if mag_d > 1e-8:
                cur_dir = (dx_d / mag_d, dy_d / mag_d)

        prev_pt = self.last_point
        prev_dir = self._last_dir_xy
        if prev_pt is not None and prev_dir is not None and cur_dir is not None:
            ax, ay = prev_pt
            dist = math.hypot(wx - ax, wy - ay)
            if dist > 0.12:
                dot = max(-1.0, min(1.0, prev_dir[0] * cur_dir[0] + prev_dir[1] * cur_dir[1]))
                ang_rad = math.acos(dot)
                if ang_rad > math.radians(8.0):
                    tangent_len = min(
                        dist * 0.55,
                        dist / max(1.0, 2.0 * math.cos(ang_rad * 0.25)),
                    )
                    m0x = prev_dir[0] * tangent_len
                    m0y = prev_dir[1] * tangent_len
                    m1x = cur_dir[0] * tangent_len
                    m1y = cur_dir[1] * tangent_len
                    n_sub = min(5, max(2, int(math.ceil(math.degrees(ang_rad) / 7.5))))
                    changed = False
                    for k in range(1, n_sub + 1):
                        if k == n_sub:
                            px, py = wx, wy
                        else:
                            t = k / float(n_sub)
                            t2 = t * t
                            t3 = t2 * t
                            h00 = 2.0 * t3 - 3.0 * t2 + 1.0
                            h10 = t3 - 2.0 * t2 + t
                            h01 = -2.0 * t3 + 3.0 * t2
                            h11 = t3 - t2
                            px = h00 * ax + h10 * m0x + h01 * wx + h11 * m1x
                            py = h00 * ay + h10 * m0y + h01 * wy + h11 * m1y
                        if self.push_point(px, py):
                            changed = True
                    if changed:
                        self._last_dir_xy = cur_dir
                    return changed

        changed = self.push_point(wx, wy)
        if changed:
            self._last_dir_xy = cur_dir
        return changed

    def trim_to_length(self, max_length: float) -> bool:
        """Encurta a cauda (pontos mais antigos) para manter comprimento total <= `max_length`."""
        if max_length <= 0.0 or len(self._points) < 2:
            return False

        # Calcula comprimento de cada polilinha
        poly_spans: list[tuple[int, int, float]] = []
        total_length = 0.0
        for p_i, start in enumerate(self._polylines):
            end = self._polylines[p_i + 1] if p_i + 1 < len(self._polylines) else len(self._points)
            if end - start >= 2:
                plen = self._cum_dist[end - 1] - self._cum_dist[start]
            else:
                plen = 0.0
            poly_spans.append((start, end, plen))
            total_length += plen

        if total_length <= max_length + 1e-6:
            return False

        excess = total_length - max_length
        new_polylines_pts: list[list[tuple[float, float]]] = []
        new_polylines_u0: list[float] = []

        for start, end, plen in poly_spans:
            if excess > 0.0:
                if plen <= excess:
                    excess -= plen
                    continue
                # O corte cai dentro desta polilinha
                base_u = self._cum_dist[start]
                target_u = base_u + excess
                excess = 0.0

                kept_pts: list[tuple[float, float]] = []
                u0 = target_u
                for i in range(start, end - 1):
                    u_a = self._cum_dist[i]
                    u_b = self._cum_dist[i + 1]
                    if u_b >= target_u - 1e-9:
                        seg_len = u_b - u_a
                        if seg_len > 1e-9:
                            t = max(0.0, min(1.0, (target_u - u_a) / seg_len))
                        else:
                            t = 0.0
                        ax, ay = self._points[i]
                        bx, by = self._points[i + 1]
                        interp_pt = (ax + (bx - ax) * t, ay + (by - ay) * t)
                        kept_pts.append(interp_pt)
                        kept_pts.extend(self._points[i + 1 : end])
                        break
                if len(kept_pts) >= 2:
                    new_polylines_pts.append(kept_pts)
                    new_polylines_u0.append(u0)
            else:
                if end - start >= 1:
                    new_polylines_pts.append(list(self._points[start:end]))
                    new_polylines_u0.append(self._cum_dist[start])

        # Reconstrói buffers preservando continuidade de `u`
        self._points.clear()
        self._polylines = []
        self._cum_dist.clear()
        self._verts.clear()
        self._indices.clear()

        if not new_polylines_pts:
            self._polylines = [0]
            self._last_dir_xy = None
        else:
            for pts, u0 in zip(new_polylines_pts, new_polylines_u0):
                p_start = len(self._points)
                self._polylines.append(p_start)
                acc = u0
                for j, (wx, wy) in enumerate(pts):
                    if j > 0:
                        px, py = pts[j - 1]
                        acc += math.hypot(wx - px, wy - py)
                    self._points.append((wx, wy))
                    self._cum_dist.append(acc)
                    self._verts.extend([(0.0,) * 9] * VERTS_PER_POINT)

            for idx in range(len(self._points)):
                self._update_point_vertices(idx)

            for p_i, start in enumerate(self._polylines):
                end = self._polylines[p_i + 1] if p_i + 1 < len(self._polylines) else len(self._points)
                for idx in range(start, end - 1):
                    self._append_segment_indices(idx, idx + 1)

        self._dirty_pt_start = 0
        self._dirty_pt_end = len(self._points)
        self._dirty_idx_start = 0
        self._dirty_idx_reset = True
        return True

    def trim_to_world_point(self, tx: float, ty: float, max_search_dist: float = 14.0) -> bool:
        """Corta a cauda exatamente até o ponto mais próximo de `(tx, ty)` (sincronia 1:1 com a lógica)."""
        if len(self._points) < 2:
            return False
        total_length = 0.0
        for p_i, start in enumerate(self._polylines):
            end = self._polylines[p_i + 1] if p_i + 1 < len(self._polylines) else len(self._points)
            if end - start >= 2:
                total_length += self._cum_dist[end - 1] - self._cum_dist[start]

        best_cut = 0.0
        best_dist2 = 1e9
        traversed = 0.0
        for p_i, start in enumerate(self._polylines):
            end = self._polylines[p_i + 1] if p_i + 1 < len(self._polylines) else len(self._points)
            if end - start < 2:
                continue
            for i in range(start, end - 1):
                ax, ay = self._points[i]
                bx, by = self._points[i + 1]
                dx, dy = bx - ax, by - ay
                seg_len = math.hypot(dx, dy)
                if seg_len < 1e-8:
                    continue
                t = max(0.0, min(1.0, ((tx - ax) * dx + (ty - ay) * dy) / (seg_len * seg_len)))
                px, py = ax + t * dx, ay + t * dy
                d2 = (tx - px) * (tx - px) + (ty - py) * (ty - py)
                if d2 < best_dist2:
                    best_dist2 = d2
                    best_cut = traversed + t * seg_len
                traversed += seg_len
                if traversed >= max_search_dist:
                    break
            if traversed >= max_search_dist:
                break

        if best_dist2 < 1.44 and best_cut > 0.05 and total_length > best_cut + 0.1:
            return self.trim_to_length(total_length - best_cut)
        return False

    def dirty_range(self) -> tuple[int, int, int, bool]:
        """Retorna `(pt_start, pt_end, idx_start, idx_reset)` pendente de upload."""
        return (
            self._dirty_pt_start,
            self._dirty_pt_end,
            self._dirty_idx_start,
            self._dirty_idx_reset,
        )

    def clear_dirty(self) -> None:
        """Marca todas as mudanças pendentes como já sincronizadas com a GPU."""
        self._dirty_pt_start = len(self._points)
        self._dirty_pt_end = len(self._points)
        self._dirty_idx_start = len(self._indices)
        self._dirty_idx_reset = False

    def _mark_dirty_points(self, start: int, end: int) -> None:
        if self._dirty_pt_start >= self._dirty_pt_end:
            self._dirty_pt_start = start
            self._dirty_pt_end = end
        else:
            self._dirty_pt_start = min(self._dirty_pt_start, start)
            self._dirty_pt_end = max(self._dirty_pt_end, end)

    def _polyline_bounds_for_point(self, idx: int) -> tuple[int, int]:
        """Retorna `(inicio, fim_exclusivo)` da polilinha que contém o ponto `idx`."""
        poly_idx = 0
        for p_i in range(len(self._polylines)):
            if self._polylines[p_i] <= idx:
                poly_idx = p_i
            else:
                break
        start = self._polylines[poly_idx]
        end = self._polylines[poly_idx + 1] if poly_idx + 1 < len(self._polylines) else len(self._points)
        return start, end

    def _compute_normal(self, idx: int) -> tuple[float, float, float]:
        """Calcula `(nx, ny, miter_scale)` suave no plano XY para o ponto `idx`."""
        start, end = self._polyline_bounds_for_point(idx)
        if end - start <= 1:
            return (0.0, 1.0, 1.0)

        def unit_dir(i0: int, i1: int) -> tuple[float, float] | None:
            dx = self._points[i1][0] - self._points[i0][0]
            dy = self._points[i1][1] - self._points[i0][1]
            mag = math.hypot(dx, dy)
            if mag < 1e-8:
                return None
            return (dx / mag, dy / mag)

        if idx == start:
            d = unit_dir(idx, idx + 1) or (1.0, 0.0)
            return (-d[1], d[0], 1.0)
        if idx == end - 1:
            d = unit_dir(idx - 1, idx) or (1.0, 0.0)
            return (-d[1], d[0], 1.0)

        d0 = unit_dir(idx - 1, idx)
        d1 = unit_dir(idx, idx + 1)
        if d0 is None and d1 is None:
            return (0.0, 1.0, 1.0)
        if d0 is None:
            return (-d1[1], d1[0], 1.0)
        if d1 is None:
            return (-d0[1], d0[0], 1.0)

        tx = d0[0] + d1[0]
        ty = d0[1] + d1[1]
        t_mag = math.hypot(tx, ty)
        if t_mag < 1e-5:
            return (-d1[1], d1[0], 1.0)
        tx /= t_mag
        ty /= t_mag
        nx, ny = -ty, tx
        n1x, n1y = -d1[1], d1[0]
        proj = max(nx * n1x + ny * n1y, 0.45)
        miter = min(1.0 / proj, 1.6)
        return (nx, ny, miter)

    def _update_point_vertices(self, idx: int) -> None:
        wx, wy = self._points[idx]
        u = self._cum_dist[idx]
        nx, ny, miter = self._compute_normal(idx)
        hw = self.base_half_width * miter

        r, g, b = self.color
        core_r = min(1.0, r * 0.50 + 0.50)
        core_g = min(1.0, g * 0.50 + 0.50)
        core_b = min(1.0, b * 0.50 + 0.50)

        z0 = self.z_base
        z1 = self.z_base + self.mid_height
        z2 = self.z_base + self.height
        mid_v = self.mid_height / self.height

        base = idx * VERTS_PER_POINT
        self._verts[base + 0] = (wx - nx * hw, wy - ny * hw, z0, r, g, b, 0.70, u, 0.0)
        self._verts[base + 1] = (wx + nx * hw, wy + ny * hw, z0, r, g, b, 0.84, u, 0.0)
        self._verts[base + 2] = (wx, wy, z0, core_r, core_g, core_b, 1.0, u, 0.0)
        self._verts[base + 3] = (wx, wy, z1, r, g, b, 0.52, u, mid_v)
        self._verts[base + 4] = (wx, wy, z2, core_r, core_g, core_b, 0.90, u, 1.0)

    def _append_segment_indices(self, pt_a: int, pt_b: int) -> None:
        a = pt_a * VERTS_PER_POINT
        b = pt_b * VERTS_PER_POINT
        # 1) Faixa de núcleo no chão (0..1)
        # 2) Cortina vertical inferior (2..3)
        # 3) Cortina vertical superior (3..4)
        self._indices.extend((
            a + 0, b + 0, b + 1,
            a + 0, b + 1, a + 1,
            a + 2, b + 2, b + 3,
            a + 2, b + 3, a + 3,
            a + 3, b + 3, b + 4,
            a + 3, b + 4, a + 4,
        ))


class _PlayerTrail:
    """Estado gráfico Panda3D pré-alocado para o rastro de um jogador."""

    def __init__(
        self,
        pid: int,
        color: tuple[float, float, float],
        root_np,
        shader,
        quality: str,
        ascii_atlas=None,
        fallback_tex=None,
    ) -> None:
        from panda3d.core import (
            Geom,
            GeomNode,
            GeomTriangles,
            GeomVertexData,
            GeomVertexFormat,
            NodePath,
            OmniBoundingVolume,
        )

        self.pid = pid
        self.color = color
        self.builder = RibbonBuilder(color=color, max_points=DEFAULT_MAX_POINTS)
        self.eliminated = False
        self.elim_elapsed = 0.0
        self.intensity = 1.0
        self.pending_single_cell: tuple[int, int] | None = None
        self.rebuilt_unoriented = False
        self.last_cut_tick: int = -1

        self._capacity_points = DEFAULT_MAX_POINTS
        self._vdata = GeomVertexData(
            f"trail_vdata_{pid}",
            GeomVertexFormat.getV3c4t2(),
            Geom.UHDynamic,
        )
        self._vdata.setNumRows(self._capacity_points * VERTS_PER_POINT)

        self._tris = GeomTriangles(Geom.UHDynamic)
        self._tris.setIndexType(Geom.NTUint32)
        self._geom = Geom(self._vdata)
        self._geom.addPrimitive(self._tris)

        gnode = GeomNode(f"trail_geom_{pid}")
        gnode.addGeom(self._geom)
        gnode.setBounds(OmniBoundingVolume())
        gnode.setFinal(True)

        self.np: NodePath = root_np.attachNewNode(gnode)
        self._has_shader = shader is not None and quality != "low"
        if self._has_shader:
            self.np.setShader(shader)
            self.np.setShaderInput("u_time", 0.0)
            self.np.setShaderInput("u_intensity", 1.0)
            self.np.setShaderInput("u_flicker", 0.0)
            self.np.setShaderInput("u_head_u", -1.0)
            self.np.setShaderInput("u_trail_color", color)
            if ascii_atlas is not None:
                self.np.setShaderInput("u_ascii_atlas", ascii_atlas)
        elif fallback_tex is not None:
            self.np.setTexture(fallback_tex)

    def reset(self, color: tuple[float, float, float]) -> None:
        self.color = color
        self.eliminated = False
        self.elim_elapsed = 0.0
        self.intensity = 1.0
        self.pending_single_cell = None
        self.rebuilt_unoriented = False
        self.last_cut_tick = -1
        self.builder.reset(color=color)
        self._tris.clearVertices()
        self.builder.clear_dirty()
        if self._has_shader:
            self.np.setShaderInput("u_intensity", 1.0)
            self.np.setShaderInput("u_flicker", 0.0)
            self.np.setShaderInput("u_head_u", -1.0)
            self.np.setShaderInput("u_trail_color", color)
        else:
            self.np.clearColorScale()

    def sync_gpu(self) -> None:
        """Envia para a GPU apenas os vértices e índices modificados."""
        from panda3d.core import GeomVertexWriter

        pt_start, pt_end, idx_start, idx_reset = self.builder.dirty_range()
        if pt_start >= pt_end and not idx_reset and idx_start >= len(self.builder.indices):
            return

        req_points = self.builder.point_count
        if req_points > self._capacity_points:
            while self._capacity_points < req_points:
                self._capacity_points *= 2
            self._vdata.setNumRows(self._capacity_points * VERTS_PER_POINT)
            pt_start = 0
            pt_end = req_points

        if pt_start < pt_end:
            verts = self.builder.vertices
            v_start = pt_start * VERTS_PER_POINT
            v_end = pt_end * VERTS_PER_POINT
            vw = GeomVertexWriter(self._vdata, "vertex")
            cw = GeomVertexWriter(self._vdata, "color")
            tw = GeomVertexWriter(self._vdata, "texcoord")
            vw.setRow(v_start)
            cw.setRow(v_start)
            tw.setRow(v_start)
            for i in range(v_start, v_end):
                x, y, z, r, g, b, a, u, v = verts[i]
                vw.setData3(x, y, z)
                cw.setData4(r, g, b, a)
                tw.setData2(u, v)

        indices = self.builder.indices
        if idx_reset:
            self._tris.clearVertices()
            idx_start = 0

        if idx_start < len(indices):
            for k in range(idx_start, len(indices), 3):
                self._tris.addVertices(indices[k], indices[k + 1], indices[k + 2])

        self.builder.clear_dirty()

    def update_visual_state(self, dt: float, elapsed_time: float) -> None:
        if self.eliminated:
            self.elim_elapsed += dt
            if self.elim_elapsed < 0.65:
                t = self.elim_elapsed / 0.65
                flicker = 1.0 - t
                base_i = 1.0 - 0.50 * t
                pulse = 0.14 * math.sin(self.elim_elapsed * 48.0) * (1.0 - t)
                self.intensity = max(0.32, base_i + pulse)
            else:
                flicker = 0.0
                self.intensity = 0.50
        else:
            flicker = 0.0
            self.intensity = 1.0

        if self._has_shader:
            self.np.setShaderInput("u_time", elapsed_time)
            self.np.setShaderInput("u_intensity", self.intensity)
            self.np.setShaderInput("u_flicker", flicker)
            self.np.setShaderInput("u_head_u", self.builder.tip_u if not self.eliminated else -1.0)
        else:
            if self.eliminated:
                c = self.intensity
                self.np.setColorScale(c, c, c, max(0.55, c))
            else:
                self.np.clearColorScale()

    def destroy(self) -> None:
        self.np.removeNode()


class TrailManager:
    """Constrói e atualiza as cortinas de luz procedurais atrás de cada moto."""

    def __init__(self, base, scene, quality: str = "medium") -> None:
        self.base = base
        self.scene = scene
        q = str(quality or "medium").lower()
        self.quality = q if q in ("low", "medium", "high") else "medium"
        self._width = int(getattr(scene, "width", 40) or 40)
        self._height = int(getattr(scene, "height", 20) or 20)
        self._tracks: dict[int, _PlayerTrail] = {}
        self._shader = None
        self._ascii_atlas = None
        self._fallback_tex = None
        self._root = None
        self._elapsed = 0.0
        self._last_update_t: float | None = None
        self._destroyed = False

        if base is not None and getattr(base, "render", None) is not None:
            self._init_panda(base)

    def _init_panda(self, base) -> None:
        from panda3d.core import ColorBlendAttrib, Shader, TransparencyAttrib

        self._root = base.render.attachNewNode("trails_root")
        self._root.setLightOff()
        self._root.setTwoSided(True)
        self._root.setDepthWrite(False)
        self._root.setBin("transparent", 10)

        if self.quality != "low":
            try:
                gsg = base.win.getGsg() if getattr(base, "win", None) is not None else None
                if gsg is None or gsg.getSupportsGlsl():
                    self._shader = Shader.make(
                        Shader.SL_GLSL,
                        vertex=_TRAIL_VERT_SHADER,
                        fragment=_TRAIL_FRAG_SHADER,
                    )
            except Exception as exc:
                log.warning("Shader de rastro indisponível; usando cor por vértice: %s", exc)
                self._shader = None

        if self._shader is not None:
            self._ascii_atlas = make_ascii_atlas_texture()
            # Alpha pre-multiplicado: corpo verdadeiramente semitransparente (48-58%) + bordas neon
            self._root.setAttrib(
                ColorBlendAttrib.make(
                    ColorBlendAttrib.MAdd,
                    ColorBlendAttrib.OOne,
                    ColorBlendAttrib.OOneMinusIncomingAlpha,
                )
            )
        else:
            self._fallback_tex = build_ascii_trail_texture(64)
            self._root.setTransparency(TransparencyAttrib.MAlpha)

    def _grid_to_world(self, gx: float, gy: float) -> tuple[float, float]:
        if (
            self.scene is not None
            and getattr(self.scene, "width", self._width) == self._width
            and getattr(self.scene, "height", self._height) == self._height
        ):
            return self.scene.grid_to_world(gx, gy)
        return scene_grid_to_world(gx, gy, self._width, self._height, CELL_SIZE)

    def _ensure_track(self, pid: int) -> _PlayerTrail | None:
        if self._root is None or self._destroyed:
            return None
        track = self._tracks.get(pid)
        if track is None:
            track = _PlayerTrail(
                pid=pid,
                color=player_color(pid),
                root_np=self._root,
                shader=self._shader,
                quality=self.quality,
                ascii_atlas=self._ascii_atlas,
                fallback_tex=self._fallback_tex,
            )
            self._tracks[pid] = track
        return track

    def reset(self, width: int, height: int) -> None:
        """Limpa os rastros existentes para uma nova arena `width x height`."""
        self._width = int(width) if width > 0 else self._width
        self._height = int(height) if height > 0 else self._height
        self._elapsed = 0.0
        self._last_update_t = None
        for pid, track in self._tracks.items():
            track.reset(player_color(pid))

    def rebuild_from_cells(
        self,
        cells: dict[tuple[int, int], int],
        heads: dict[int, tuple[int, int]] | None = None,
    ) -> None:
        """Reconstrói os rastros a partir de `cells` (ex.: migração de host)."""
        if self._root is None or self._destroyed or not cells:
            return

        by_pid: dict[int, set[tuple[int, int]]] = {}
        for cell, pid in cells.items():
            by_pid.setdefault(int(pid), set()).add((int(cell[0]), int(cell[1])))

        for pid, pid_cells in by_pid.items():
            track = self._ensure_track(pid)
            if track is None:
                continue
            track.reset(player_color(pid))

            head = heads.get(pid) if heads else None
            chains = reconstruct_cell_chains(pid_cells, head=head)
            if not chains:
                continue

            # Caso típico de RESET inicial: apenas 1 célula de spawn por jogador.
            # Adia emissão para a primeira Pose válida para ancorar exatamente atrás da moto.
            if len(chains) == 1 and len(chains[0]) == 1:
                track.pending_single_cell = chains[0][0]
                continue

            for c_idx, chain in enumerate(chains):
                world_pts = [self._grid_to_world(cx, cy) for cx, cy in chain]
                # Na ponta final da cadeia principal (se contiver a cabeça conhecida),
                # recua TAIL_OFFSET para emendar exatamente na traseira da moto.
                is_last_chain = c_idx == len(chains) - 1
                if head is not None and is_last_chain and len(chain) >= 2:
                    hx, hy = chain[-1]
                    px, py = chain[-2]
                    dx, dy = hx - px, hy - py
                    mag = math.hypot(dx, dy)
                    if mag > 1e-6:
                        tail_gx = hx - (dx / mag) * TAIL_OFFSET
                        tail_gy = hy - (dy / mag) * TAIL_OFFSET
                        world_pts[-1] = self._grid_to_world(tail_gx, tail_gy)
                track.builder.push_polyline(world_pts)

            track.rebuilt_unoriented = head is None
            track.sync_gpu()

    def on_eliminated(self, pid: int) -> None:
        """Cintila e reduz o rastro da moto eliminada para ~50% de intensidade."""
        track = self._tracks.get(int(pid))
        if track is None:
            return
        if not track.eliminated:
            track.eliminated = True
            track.elim_elapsed = 0.0

    def update(self, poses: dict[int, Pose], frame: FrameState) -> None:
        """Atualiza as pontas contínuas dos rastros seguindo `poses` (com `TAIL_OFFSET`)."""
        if self._root is None or self._destroyed:
            return

        now = time.monotonic()
        if self._last_update_t is None:
            dt = 1.0 / 60.0
        else:
            dt = max(0.0, min(now - self._last_update_t, 0.1))
        self._last_update_t = now
        self._elapsed += dt

        if frame is not None and frame.width > 0 and frame.height > 0:
            self._width = int(frame.width)
            self._height = int(frame.height)

        bikes = frame.bikes if frame is not None else {}

        # Mapa 2.0: conjunto de pids que usaram portal neste frame
        portal_pids = set()
        if frame is not None:
            for p_data in getattr(frame, "portals_used", ()):
                portal_pids.add(int(p_data[0]))
            for w_data in getattr(frame, "wraps_used", ()):
                portal_pids.add(int(w_data[0]))

        max_trail_world = (
            max(1.0, (MAX_TRAIL_LENGTH_MAPA2 - 0.5 - TAIL_OFFSET)) * CELL_SIZE
            if (self._width == 200 and self._height == 140)
            else None
        )

        for pid, pose in poses.items():
            track = self._ensure_track(pid)
            if track is None:
                continue

            bike = bikes.get(pid)
            if bike is not None and not bike.alive and not track.eliminated:
                track.eliminated = True
                track.elim_elapsed = 0.0

            # Se reconstruiu sem heads na migração, orienta a última cadeia na direção da cabeça real
            if track.rebuilt_unoriented:
                endpoints = track.builder.last_polyline_endpoints()
                if endpoints is not None:
                    track.rebuilt_unoriented = False
                    tail_gx, tail_gy = emission_point_grid(pose, TAIL_OFFSET)
                    twx, twy = self._grid_to_world(tail_gx, tail_gy)
                    p_start, p_end = endpoints
                    d_start = math.hypot(p_start[0] - twx, p_start[1] - twy)
                    d_end = math.hypot(p_end[0] - twx, p_end[1] - twy)
                    if d_start < d_end:
                        track.builder.reverse_current_polyline()
                    track.builder.snap_tip_to_tail(twx, twy)
                    track.sync_gpu()

            # Mapa 2.0: corte limpo em portais/wraps ou descontinuidades de Pose (reset/teleporte)
            is_discontinuous = bool(getattr(pose, "discontinuous", False))
            already_cut_tick = frame is not None and track.last_cut_tick == frame.tick
            if pid in portal_pids and not already_cut_tick:
                track.builder.start_polyline()
                track.pending_single_cell = None
                if frame is not None:
                    track.last_cut_tick = frame.tick
                already_cut_tick = True
            elif (
                is_discontinuous
                and track.builder.last_point is not None
                and not already_cut_tick
            ):
                track.builder.start_polyline()
                track.pending_single_cell = None
                if frame is not None:
                    track.last_cut_tick = frame.tick

            if pose.alive:
                tail_gx, tail_gy = emission_point_grid(pose, TAIL_OFFSET)
                twx, twy = self._grid_to_world(tail_gx, tail_gy)
                rad = math.radians(pose.heading_deg)
                fwd_gx = -math.sin(rad)
                fwd_gy = -math.cos(rad)
                world_fwd = (fwd_gx, math.cos(rad))

                prev_pt = track.builder.last_point
                if prev_pt is not None and math.hypot(twx - prev_pt[0], twy - prev_pt[1]) > 5.0 * CELL_SIZE:
                    track.builder.start_polyline()

                # Se é o primeiro frame após célula inicial única, ancora atrás da traseira
                # da moto para cobrir a célula de spawn sem dobra para trás.
                if track.builder.point_count == 0:
                    anchor_cell = track.pending_single_cell or (
                        bike.prev_cell if bike is not None else (pose.x, pose.y)
                    )
                    track.pending_single_cell = None
                    if pid in portal_pids or (
                        is_discontinuous
                        and math.hypot(float(anchor_cell[0]) - pose.x, float(anchor_cell[1]) - pose.y) > 1.5
                    ):
                        anchor_cell = (pose.x, pose.y)
                    anc_dist = max(0.48, TAIL_OFFSET + 0.04)
                    anc_gx = float(anchor_cell[0]) - fwd_gx * anc_dist
                    anc_gy = float(anchor_cell[1]) - fwd_gy * anc_dist
                    if (tail_gx - anc_gx) * fwd_gx + (tail_gy - anc_gy) * fwd_gy > 0.02:
                        awx, awy = self._grid_to_world(anc_gx, anc_gy)
                        track.builder.push_arc_point(awx, awy, dir_xy=world_fwd)

                pushed = track.builder.push_arc_point(twx, twy, dir_xy=world_fwd)
                trimmed = False
                tail_map = getattr(frame, "trail_tails", None) if frame is not None else None
                if tail_map and pid in tail_map:
                    tc = tail_map[pid]
                    tail_wx, tail_wy = self._grid_to_world(tc[0], tc[1])
                    trimmed = track.builder.trim_to_world_point(tail_wx, tail_wy)
                if not trimmed and max_trail_world is not None:
                    trimmed = track.builder.trim_to_length(max_trail_world)
                if pushed or trimmed:
                    track.sync_gpu()
            elif track.pending_single_cell is not None and track.builder.point_count == 0:
                # Moto morreu antes mesmo de andar da célula inicial: desenha pequeno marcador
                cx, cy = track.pending_single_cell
                track.pending_single_cell = None
                p0 = self._grid_to_world(cx - 0.28, cy)
                p1 = self._grid_to_world(cx + 0.28, cy)
                track.builder.push_point(*p0)
                track.builder.push_point(*p1)
                track.sync_gpu()

        for track in self._tracks.values():
            track.update_visual_state(dt, self._elapsed)

    def destroy(self) -> None:
        """Remove toda a geometria de rastros da cena."""
        if self._destroyed:
            return
        self._destroyed = True
        for track in self._tracks.values():
            track.destroy()
        self._tracks.clear()
        self._ascii_atlas = None
        self._fallback_tex = None
        if self._root is not None:
            self._root.removeNode()
            self._root = None
