"""Conferência de ligações do esquemático contra um CSV `ref,pin,net`."""

from __future__ import annotations

import csv
import tempfile
from pathlib import Path
from typing import Any

from . import kicad_cli, sexpr
from .errors import InvalidInput, InvalidPath, UnexpectedCliOutput

_HEADER = ["ref", "pin", "net"]
_UNCONNECTED = "unconnected-("
_LIMIT = 50


def _children(node: list[Any], tag: str) -> list[list[Any]]:
    return [c for c in node if isinstance(c, list) and c and c[0] == tag]


def _value(node: list[Any], tag: str) -> str:
    found = _children(node, tag)
    if not found or len(found[0]) < 2 or not isinstance(found[0][1], str):
        raise UnexpectedCliOutput(f"netlist: campo '{tag}' ausente em '{node[0]}'")
    return found[0][1]


def _short_name(net: str) -> str:
    return net.rsplit("/", 1)[-1].replace("{slash}", "/")


def _read_netlist(text: str) -> tuple[dict[str, set[str]], dict[tuple[str, str], set[str]]]:
    """Devolve (ref → pinos do símbolo) e ((ref, pino) → redes).

    Símbolo com dois pinos de mesmo número pode estar em mais de uma rede.
    """
    root = sexpr.parse(text)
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

    nets: dict[tuple[str, str], set[str]] = {}
    for net in _children(_children(root, "nets")[0], "net"):
        name = _value(net, "name")
        for node in _children(net, "node"):
            nets.setdefault((_value(node, "ref"), _value(node, "pin")), set()).add(name)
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
    esse nome, casa com o nome sem o caminho hierárquico ("/sensor/SDA" casa com "SDA"),
    desde que só uma rede termine assim; havendo mais de uma, o pino sai em `wrong` com
    `ambiguous`. A "/" escrita no próprio rótulo, que o KiCad exporta como `{slash}`,
    vale como "/" nesse nome curto ("/SDA{slash}MOSI" casa com "SDA/MOSI"). Rede vazia =
    pino sem ligação. Pino ligado a mais de uma rede (números repetidos no símbolo) sai
    em `wrong`, com os nomes em `found` separados por ", ".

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

    connected: dict[tuple[str, str], str] = {}
    names: set[str] = set()
    shorted: set[tuple[str, str]] = set()  # pinos em mais de uma rede
    for key, pin_nets in nets.items():
        real = sorted(name for name in pin_nets if not name.startswith(_UNCONNECTED))
        if real:
            connected[key] = ", ".join(real)
            names.update(real)
            if len(real) > 1:
                shorted.add(key)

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
        if not candidates:
            candidates = sorted(n for n in names if _short_name(n) == net)
        if candidates == [found] and (ref, pin) not in shorted:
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
