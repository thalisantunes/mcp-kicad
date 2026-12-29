"""Leitor estrito de s-expression, usado pela netlist e pelo `.kicad_pcb`."""

from __future__ import annotations

import pytest

from mcp_kicad import sexpr
from mcp_kicad.errors import UnexpectedCliOutput


def test_parse_handles_quotes_and_escapes() -> None:
    tree = sexpr.parse(r'(a "x (y) \"z\" \\" b (c ""))')

    assert tree == ["a", 'x (y) "z" \\', "b", ["c", ""]]


@pytest.mark.parametrize("text", ["", "a", "(a (b)", "a)", '(a "b)', "(a) (b)"])
def test_parse_rejects_broken_text(text) -> None:
    with pytest.raises(UnexpectedCliOutput):
        sexpr.parse(text)
