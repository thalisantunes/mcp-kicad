"""Conferência de ligações do esquemático contra um CSV `ref,pin,net`."""

from __future__ import annotations

import csv
import re
import tempfile
from pathlib import Path
from typing import Any

from . import kicad_cli
from .errors import InvalidInput, InvalidPath, UnexpectedCliOutput

_TOKEN = re.compile(r'\s+|\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+|"', re.DOTALL)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}
_HEADER = ["ref", "pin", "net"]
_UNCONNECTED = "unconnected-("
_LIMIT = 50


def parse_sexpr(text: str) -> list[Any]:
    """Lê uma s-expression única em listas de strings aninhadas."""
    stack: list[list[Any]] = [[]]
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token.isspace():
            continue
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) == 1:
                raise UnexpectedCliOutput("netlist: ')' sem '(' correspondente")
            node = stack.pop()
            stack[-1].append(node)
        elif token == '"':
            raise UnexpectedCliOutput("netlist: aspas sem fechamento")
        elif token.startswith('"'):
            stack[-1].append(
                re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[1]), token[1:-1], flags=re.DOTALL)
            )
        else:
            stack[-1].append(token)
    if len(stack) != 1 or len(stack[0]) != 1 or not isinstance(stack[0][0], list):
        raise UnexpectedCliOutput("netlist: s-expression incompleta ou vazia")
    return stack[0][0]


def _children(node: list[Any], tag: str) -> list[list[Any]]:
    return [c for c in node if isinstance(c, list) and c and c[0] == tag]


def _value(node: list[Any], tag: str) -> str:
    found = _children(node, tag)
    if not found or len(found[0]) < 2 or not isinstance(found[0][1], str):
        raise UnexpectedCliOutput(f"netlist: campo '{tag}' ausente em '{node[0]}'")
    return found[0][1]


def _read_netlist(text: str) -> tuple[dict[str, set[str]], dict[tuple[str, str], str]]:
    """Devolve (ref → pinos do símbolo) e ((ref, pino) → rede)."""
    root = parse_sexpr(text)
    if not root or root[0] != "export" or not _children(root, "nets"):
        raise UnexpectedCliOutput("netlist: formato inesperado (sem 'export'/'nets')")

    pins: dict[str, set[str]] = {}
    for block in _children(root, "components"):
        for comp in _children(block, "comp"):
            numbers = pins.setdefault(_value(comp, "ref"), set())
            for units in _children(comp, "units"):
                for unit in _children(units, "unit"):
                    for group in _children(unit, "pins"):
                        numbers.update(_value(p, "num") for p in _children(group, "pin"))

    nets: dict[tuple[str, str], str] = {}
    for net in _children(_children(root, "nets")[0], "net"):
        name = _value(net, "name")
        for node in _children(net, "node"):
            nets[_value(node, "ref"), _value(node, "pin")] = name
    return pins, nets


def _read_expected(path: str | Path) -> dict[tuple[str, str], str]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise InvalidPath(f"arquivo não encontrado: {source}")
    expected: dict[tuple[str, str], str] = {}
    try:
        with source.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header is None:
                raise InvalidInput(f"CSV vazio (linha 1): {source}")
            if [c.strip() for c in header] != _HEADER:
                raise InvalidInput(f"linha 1: cabeçalho deve ser ref,pin,net: {source}")
            for row in reader:
                if not any(c.strip() for c in row):
                    continue
                cells = [c.strip() for c in row]
                if len(cells) != 3 or not cells[0] or not cells[1]:
                    raise InvalidInput(
                        f"linha {reader.line_num}: esperado ref,pin,net com ref e pin "
                        f"preenchidos, recebido {row}"
                    )
                ref, pin, net = cells
                if expected.setdefault((ref, pin), net) != net:
                    raise InvalidInput(
                        f"linha {reader.line_num}: {ref}.{pin} repetido com rede diferente "
                        f"({expected[ref, pin]!r} e {net!r})"
                    )
    except (UnicodeDecodeError, csv.Error) as exc:
        raise InvalidInput(f"CSV ilegível ({source}): {exc}") from exc
    if not expected:
        raise InvalidInput(f"CSV vazio, sem nenhuma ligação: {source}")
    return expected


def check_connections(sch_path: str | Path, expected_csv: str | Path) -> dict[str, Any]:
    """Compara a netlist do esquemático com o CSV `ref,pin,net`.

    Nome de rede: o esperado casa com a rede de nome idêntico. Se não existe rede com
    esse nome e ele não tem "/", casa com o nome sem o caminho hierárquico
    ("/sensor/SDA" casa com "SDA"), desde que só uma rede termine assim; havendo mais
    de uma, o pino sai em `wrong` com `ambiguous`. Rede vazia = pino sem ligação.

    `ok` é False se houver `missing` ou `wrong`; `extra` (pino ligado, de peça citada
    no CSV, que o CSV não lista) sozinho não reprova. Listas limitadas a 50 itens,
    com os totais em `totals`.
    """
    expected = _read_expected(expected_csv)
    with tempfile.TemporaryDirectory(prefix="mcp-kicad-net-") as tmp:
        out = Path(tmp) / "netlist.net"
        kicad_cli.sch_export_netlist(sch_path, out)
        if not out.is_file():
            raise UnexpectedCliOutput(f"kicad-cli não gerou a netlist de {sch_path}")
        pins, nets = _read_netlist(out.read_text(encoding="utf-8"))

    connected = {k: v for k, v in nets.items() if not v.startswith(_UNCONNECTED)}
    names = set(connected.values())

    missing: list[dict[str, str]] = []
    wrong: list[dict[str, Any]] = []
    targets: list[str | None] = []  # rede resolvida de cada item de `wrong`
    for (ref, pin), net in expected.items():
        item: dict[str, Any] = {"ref": ref, "pin": pin, "expected": net}
        found = connected.get((ref, pin))
        exists = (ref, pin) in nets or (ref in pins and (not pins[ref] or pin in pins[ref]))
        if not exists or (net and found is None):
            missing.append(item)
            continue
        if not net:
            if found is not None:
                wrong.append({**item, "found": found})
                targets.append(None)
            continue
        candidates = [net] if net in names else []
        if not candidates and "/" not in net:
            candidates = sorted(n for n in names if n.rsplit("/", 1)[-1] == net)
        if candidates == [found]:
            continue
        item["found"] = found
        if len(candidates) > 1:
            item["ambiguous"] = candidates
        wrong.append(item)
        targets.append(candidates[0] if len(candidates) == 1 else None)

    for i, first in enumerate(wrong):
        for j, second in enumerate(wrong):
            if i != j and first["found"] == targets[j] and second["found"] == targets[i]:
                first["swapped_with"] = f"{second['ref']}.{second['pin']}"
                break

    cited = {ref for ref, _ in expected}
    extra = [
        {"ref": ref, "pin": pin, "net": net}
        for (ref, pin), net in sorted(connected.items())
        if ref in cited and (ref, pin) not in expected
    ]
    lists = {"missing": missing, "wrong": wrong, "extra": extra}
    return {
        "ok": not missing and not wrong,
        "checked": len(expected),
        **{key: items[:_LIMIT] for key, items in lists.items()},
        "totals": {key: len(items) for key, items in lists.items()},
    }
