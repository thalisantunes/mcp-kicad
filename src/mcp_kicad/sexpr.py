"""Leitor estrito de s-expression (netlist e `.kicad_pcb`), sem lib.

Um nó é uma lista `[nome, *filhos]`; átomos são textos.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import UnexpectedCliOutput

# A última alternativa só casa uma aspa sem fechamento.
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[()]|[^\s()"]+|"', re.DOTALL)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}


def _unescape(match: re.Match[str]) -> str:
    return _ESCAPES.get(match[1], match[1])


def unslash(name: str) -> str:
    """O KiCad grava como `{slash}` a "/" escrita num nome (rótulo, referência)."""
    return name.replace("{slash}", "/")


def parse(text: str) -> list[Any]:
    """Lê uma s-expression única em listas de strings aninhadas."""
    root: list[Any] = []
    node, parents = root, []
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token == "(":
            parents.append(node)
            node = []
            parents[-1].append(node)
        elif token == ")":
            if not parents:
                raise UnexpectedCliOutput("s-expression: ')' sem '(' correspondente")
            node = parents.pop()
        elif token[0] != '"':
            node.append(token)
        elif len(token) == 1:
            raise UnexpectedCliOutput("s-expression: aspas sem fechamento")
        else:
            value = token[1:-1]
            node.append(_ESCAPE.sub(_unescape, value) if "\\" in value else value)
    if parents or len(root) != 1 or not isinstance(root[0], list):
        raise UnexpectedCliOutput("s-expression incompleta ou vazia")
    return root[0]
