"""Minimal S-expression reader for KiCad files (``.kicad_sch``, ``.kicad_pcb``, ``.kicad_sym``).

``parse(text)`` returns nested Python lists; atoms are strings (quotes removed).
Helpers find child nodes by head token.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_TOKEN = re.compile(r'\(|\)|"((?:[^"\\]|\\.)*)"|([^\s()"]+)')

Node = list


def parse(text: str) -> Node:
    stack: list[list] = [[]]
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok == "(":
            stack.append([])
        elif tok == ")":
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(m.group(1).replace('\\"', '"') if m.group(1) is not None else m.group(2))
    root = stack[0]
    return root[0] if len(root) == 1 and isinstance(root[0], list) else root


def head(node) -> str | None:
    return node[0] if isinstance(node, list) and node and isinstance(node[0], str) else None


def children(node: Node, name: str) -> Iterator[Node]:
    for child in node[1:] if isinstance(node, list) else ():
        if head(child) == name:
            yield child


def child(node: Node, name: str) -> Node | None:
    return next(children(node, name), None)


def walk(node: Node, name: str) -> Iterator[Node]:
    """Every descendant whose head is *name* (depth-first)."""
    if not isinstance(node, list):
        return
    for c in node:
        if isinstance(c, list):
            if head(c) == name:
                yield c
            yield from walk(c, name)


def xy(node: Node | None, default: tuple[float, float] = (0.0, 0.0)) -> tuple[float, ...]:
    """Numbers after the head of ``(at x y [rot])`` / ``(xy x y)`` / ``(start x y)``."""
    if node is None:
        return default
    out = []
    for v in node[1:]:
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            break
    return tuple(out) if out else default
