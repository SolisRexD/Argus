"""3D-DOM crawler-style queries over the WorldSpec scene graph (zero deps).

select(world, expr) supports path selectors:
    "room[tag=living] > [class=furniture] > [open_vocab~=lamp]"
">" = direct child, whitespace = descendant; attrs: class=, tag=, open_vocab~=, socket=.
Keyword filters compose with AND.
"""
from __future__ import annotations

import re

from .core import Node, WorldSpec

_TOKEN = re.compile(r"\s*(>|(?P<sel>[^\s>]+))\s*")


def _match_simple(node: Node, sel: str) -> bool:
    m = re.fullmatch(r"(?P<tag>[A-Za-z_][\w-]*)?(?P<attrs>(\[[^\]]*\])*)", sel)
    if not m:
        raise ValueError(f"bad selector {sel!r}")
    if m.group("tag") and m.group("tag") not in node.tags:
        return False
    for attr in re.findall(r"\[([^\]]*)\]", m.group("attrs") or ""):
        if "~=" in attr:
            key, val = attr.split("~=", 1)
            vals = node.semantic.open_vocab if node.semantic else []
            if key.strip() == "open_vocab":
                if not any(val.strip() in v for v in vals):
                    return False
            else:
                raise ValueError(f"unsupported ~= key {key}")
        elif "=" in attr:
            key, val = [x.strip() for x in attr.split("=", 1)]
            if key == "class":
                if not node.semantic or node.semantic.cls != val:
                    return False
            elif key == "tag":
                if val not in node.tags:
                    return False
            elif key == "socket":
                if not any(s.name == val for s in node.sockets):
                    return False
            else:
                raise ValueError(f"unsupported attr {key}")
        else:
            raise ValueError(f"bad attr {attr!r}")
    return True


def _parse(expr: str):
    steps = []
    pos = 0
    comb = "desc"
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m:
            raise ValueError(f"bad selector at {expr[pos:]!r}")
        if m.group(0).strip() == ">":
            comb = "child"
        else:
            steps.append((comb, m.group("sel")))
            comb = "desc"
        pos = m.end()
    return steps


def select(world: WorldSpec, expr: str | None = None, *, cls=None, open_vocab=None,
           tag=None, parent=None, ancestor=None, has_socket=None) -> list[Node]:
    nodes = world.nodes
    by_id = {n.id: n for n in nodes}

    def ancestors(n):
        cur = n.parent
        while cur != "root":
            cur_n = by_id[cur]
            yield cur_n
            cur = cur_n.parent

    if expr:
        steps = _parse(expr)
        cur_set = [n for n in nodes if _match_simple(n, steps[0][1])]
        for comb, sel in steps[1:]:
            nxt = []
            for n in nodes:
                if not _match_simple(n, sel):
                    continue
                if comb == "child":
                    if n.parent != "root" and any(p.id == n.parent for p in cur_set):
                        nxt.append(n)
                else:
                    if any(a.id in {c.id for c in cur_set} for a in ancestors(n)):
                        nxt.append(n)
            cur_set = nxt
        nodes = cur_set
    out = []
    for n in nodes:
        if cls is not None and (not n.semantic or n.semantic.cls != cls):
            continue
        if open_vocab is not None and (not n.semantic or not any(open_vocab in v for v in n.semantic.open_vocab)):
            continue
        if tag is not None and tag not in n.tags:
            continue
        if parent is not None and n.parent != parent:
            continue
        if ancestor is not None and ancestor not in {a.id for a in ancestors(n)}:
            continue
        if has_socket is not None and not any(s.name == has_socket for s in n.sockets):
            continue
        out.append(n)
    return out
