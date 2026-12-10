"""Minimal RFC 6902 JSON Patch (add / replace / remove), enough for AG-UI STATE_DELTA."""

from __future__ import annotations

import copy
from typing import Any


def _tokens(path: str) -> list[str]:
    if path == "":
        return []
    if not path.startswith("/"):
        raise ValueError(f"invalid JSON pointer {path!r}")
    return [t.replace("~1", "/").replace("~0", "~") for t in path[1:].split("/")]


def apply_patch(document: Any, operations: list[dict[str, Any]]) -> Any:
    doc = copy.deepcopy(document)
    for op in operations:
        tokens = _tokens(op["path"])
        if not tokens:
            if op["op"] in ("add", "replace"):
                doc = copy.deepcopy(op["value"])
                continue
            raise ValueError("cannot remove the document root")
        parent = doc
        for token in tokens[:-1]:
            parent = parent[int(token)] if isinstance(parent, list) else parent[token]
        last = tokens[-1]
        if isinstance(parent, list):
            if op["op"] == "add":
                index = len(parent) if last == "-" else int(last)
                parent.insert(index, copy.deepcopy(op["value"]))
            elif op["op"] == "replace":
                parent[int(last)] = copy.deepcopy(op["value"])
            elif op["op"] == "remove":
                del parent[int(last)]
            else:
                raise ValueError(f"unsupported op {op['op']!r}")
        else:
            if op["op"] == "add":
                parent[last] = copy.deepcopy(op["value"])
            elif op["op"] == "replace":
                if last not in parent:
                    raise KeyError(f"replace on missing path {op['path']!r}")
                parent[last] = copy.deepcopy(op["value"])
            elif op["op"] == "remove":
                del parent[last]
            else:
                raise ValueError(f"unsupported op {op['op']!r}")
    return doc
