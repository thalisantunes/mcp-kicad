"""Leitura mínima do `.kicad_pcb` (s-expression) para o que o `kicad-cli` não informa.

Só leitura de arquivo, sem lib. Um nó é uma lista `[nome, *filhos]`; átomos são textos.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from itertools import pairwise

from . import sexpr

Node = list  # [nome, átomo | Node, ...]


def parse(text: str) -> Node:
    """Devolve o nó `kicad_pcb` (lista vazia se o arquivo não for um)."""
    root = sexpr.parse(text)
    return root if root[:1] == ["kicad_pcb"] else []


def children(node: Node, *names: str) -> Iterator[Node]:
    return (c for c in node if isinstance(c, list) and c and c[0] in names)


def child(node: Node, name: str) -> Node:
    """Primeiro filho com esse nome; lista vazia se não houver."""
    return next(children(node, name), [])


def _nums(node: Node) -> list[float]:
    out = []
    for atom in node[1:]:
        try:
            out.append(float(atom))
        except (TypeError, ValueError):
            continue
    return out


def _xy(node: Node, name: str) -> tuple[float, float]:
    values = _nums(child(node, name))
    return (values[0], values[1]) if len(values) > 1 else (0.0, 0.0)


def _angle(node: Node) -> float:
    values = _nums(child(node, "at"))
    return values[2] if len(values) > 2 else 0.0


def _layers(node: Node) -> list[str]:
    return [a for c in children(node, "layer", "layers") for a in c[1:] if isinstance(a, str)]


# --- serigrafia --------------------------------------------------------------


def silk_owners(board: Node) -> dict[str, bool]:
    """uuid de cada item em serigrafia → pertence a um footprint?"""
    owners: dict[str, bool] = {}

    def add(node: Node, in_footprint: bool) -> None:
        uuid = child(node, "uuid")
        if len(uuid) > 1 and any(x.endswith((".SilkS", ".Silkscreen")) for x in _layers(node)):
            owners[uuid[1]] = in_footprint

    for node in board:
        if not isinstance(node, list):
            continue
        if node[:1] == ["footprint"]:
            for item in node:
                if isinstance(item, list):
                    add(item, True)
        else:
            add(node, False)
    return owners


# --- posição de montagem -----------------------------------------------------


def _is_soldered(pad: Node) -> bool:
    """Tem cobre, não é NPTH e, se furado, tem anel (size > drill) e abertura na máscara."""
    layers = _layers(pad)
    if pad[2:3] == ["np_thru_hole"] or not any(x.endswith(".Cu") for x in layers):
        return False
    if pad[2:3] != ["thru_hole"]:
        return True
    size, drill = _nums(child(pad, "size")), _nums(child(pad, "drill"))  # drill oval: (w, h)
    if size and drill and size[0] <= drill[0] and size[-1] <= drill[-1]:
        return False  # pino-guia sem anel
    return any(x.endswith(".Mask") for x in layers)  # coberto pela máscara = via térmica


def _soldered_pads(footprint: Node) -> list[Node]:
    return [pad for pad in children(footprint, "pad") if _is_soldered(pad)]


def has_custom_pad(footprint: Node) -> bool:
    """Há pad soldado `custom`? Nele o `at` é a âncora, não o centro do cobre."""
    return any(pad[3:4] == ["custom"] for pad in _soldered_pads(footprint))


def soldered_centre(footprint: Node) -> tuple[float, float] | None:
    """Centro da caixa (nos eixos do footprint) dos centros dos pads soldados, em coordenadas
    da placa.

    `None` se não houver pad soldado ou se algum for `custom`. O `at` do pad é relativo ao
    footprint e gira com ele (Y para baixo, ângulo anti-horário). Em B.Cu o arquivo já guarda as
    coordenadas locais espelhadas.
    """
    points = [_xy(pad, "at") for pad in _soldered_pads(footprint)]
    if not points or has_custom_pad(footprint):
        return None
    x, y = ((min(axis) + max(axis)) / 2 for axis in zip(*points, strict=True))
    theta = math.radians(_angle(footprint))
    cos, sin = math.cos(theta), math.sin(theta)
    x0, y0 = _xy(footprint, "at")
    return x0 + x * cos + y * sin, y0 - x * sin + y * cos


def placements(
    board: Node,
) -> Iterator[tuple[str, tuple[float, float], tuple[float, float] | None, bool]]:
    """(referência, origem, centro dos pads soldados, tem pad custom) de cada footprint."""
    for footprint in children(board, "footprint"):
        yield (
            _reference(footprint),
            _xy(footprint, "at"),
            soldered_centre(footprint),
            has_custom_pad(footprint),
        )


# --- furos sob pad SMD -------------------------------------------------------


def _reference(footprint: Node) -> str:
    # `property` no KiCad 8+; `fp_text reference` no 6 e 7
    for node in children(footprint, "property", "fp_text"):
        if node[1:2] in (["Reference"], ["reference"]) and len(node) > 2:
            return sexpr.unslash(node[2])
    return "?"


def thermal_holes(board: Node, max_drill: float) -> Iterator[tuple[str, int, tuple[float, float]]]:
    """(referência, nº de furos, posição) por footprint com furo metalizado dentro de pad SMD.

    O `at` do pad é relativo ao footprint, mas o ângulo dele é absoluto. A área do pad SMD é o
    retângulo `size` (círculo quando `circle`): aproximação para oval, roundrect e custom.
    """
    for footprint in children(board, "footprint"):
        fp_angle = _angle(footprint)
        smd, holes = [], []
        for pad in children(footprint, "pad"):
            kind, shape = (pad[2:4] + ["", ""])[:2]
            drill = child(pad, "drill")
            if kind == "thru_hole":
                size = _nums(drill)
                if size and max(size) <= max_drill:
                    holes.append(_xy(pad, "at"))
            elif kind == "smd" and any(x.endswith(".Cu") for x in _layers(pad)):
                smd.append((pad, shape))
        inside = sum(any(_contains(p, s, h, fp_angle) for p, s in smd) for h in holes)
        if inside:
            yield _reference(footprint), inside, _xy(footprint, "at")


def _contains(pad: Node, shape: str, point: tuple[float, float], fp_angle: float) -> bool:
    theta = math.radians(_angle(pad) - fp_angle)
    cos, sin = math.cos(theta), math.sin(theta)
    (x, y), (w, h) = _xy(pad, "at"), _xy(pad, "size")
    ox, oy = _xy(child(pad, "drill"), "offset")  # no SMD, `offset` desloca o cobre
    dx = point[0] - (x + ox * cos + oy * sin)
    dy = point[1] - (y - ox * sin + oy * cos)
    if shape == "circle":
        return math.hypot(dx, dy) <= w / 2
    eps = 1e-6
    return abs(dx * cos - dy * sin) <= w / 2 + eps and abs(dx * sin + dy * cos) <= h / 2 + eps


# --- cobre por camada --------------------------------------------------------


def copper_order(board: Node) -> list[str]:
    """Camadas de cobre na ordem física (F, In1..InN, B); o número no arquivo não a segue."""
    names = [n[1] for n in child(board, "layers")[1:] if isinstance(n, list) and len(n) > 1]

    def position(name: str) -> int:
        inner = re.fullmatch(r"In(\d+)\.Cu", name)
        return int(inner.group(1)) if inner else (0 if name == "F.Cu" else 10_000)

    return sorted((n for n in names if n.endswith(".Cu")), key=position)


def _polygon_area(pts: Node) -> float:
    """Shoelace; arco vira os três pontos dele (aproximação)."""
    points: list[tuple[float, float]] = []
    for node in children(pts, "xy", "arc"):
        if node[0] == "xy":
            points.append((float(node[1]), float(node[2])))
        else:
            points += [_xy(node, "start"), _xy(node, "mid"), _xy(node, "end")]
    return abs(sum(a * d - c * b for (a, b), (c, d) in pairwise(points + points[:1]))) / 2


def _zones(board: Node) -> Iterator[Node]:
    yield from children(board, "zone")
    for footprint in children(board, "footprint"):
        yield from children(footprint, "zone")


def copper_areas(board: Node) -> tuple[dict[str, float], int]:
    """(mm² de cobre por camada: zonas preenchidas + trilhas, nº de zonas sem preenchimento).

    Sobreposições contam duas vezes; pads e vias ficam de fora.
    """
    areas = dict.fromkeys(copper_order(board), 0.0)
    unfilled = 0
    for zone in _zones(board):
        copper = any(x.endswith(".Cu") for x in _layers(zone))
        if child(zone, "keepout") or not copper:
            continue
        filled = list(children(zone, "filled_polygon"))
        unfilled += not filled
        for polygon in filled:
            layer = child(polygon, "layer")[1:2]
            if layer and layer[0] in areas:
                areas[layer[0]] += _polygon_area(child(polygon, "pts"))
    for track in children(board, "segment", "arc"):
        layer = child(track, "layer")[1:2]
        if layer and layer[0] in areas:
            path = [_xy(track, "start"), _xy(track, "end")]
            if track[0] == "arc":
                path.insert(1, _xy(track, "mid"))
            length = sum(math.dist(a, b) for a, b in pairwise(path))
            areas[layer[0]] += length * sum(_nums(child(track, "width"))[:1])
    return areas, unfilled
