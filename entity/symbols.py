"""A kind's symbol: a LOGO blok in BSX, kept on the kind with its parsed tree and hash.

The tree is a list of roots in the wire spelling (as rekuest serves `Blok.componentTree`), so a
client draws it with the logo renderer it already has and caches the drawing under `hash`.
"""

import hashlib
import json
from typing import Any

from arkitekt_spec.blok.bsx import parse_bsx
from arkitekt_spec.blok.declared import blok_header
from arkitekt_spec.declare.blok.validate import validate_bsx

from entity import models


def parse(source: str) -> tuple[list[dict[str, Any]], str]:
    """The tree and hash of a symbol's source; refuses a source that is no logo.

    Held to the language only (palette, size limits): catalog findings warn, never refuse.
    """
    tree = parse_bsx(source)
    if blok_header(tree).context != "LOGO":
        raise ValueError('A symbol is a logo: its <Blok> says context="logo"')
    validate_bsx(source)
    roots = [tree.model_dump(mode="json", exclude_none=True)]
    canonical = json.dumps(
        {"component_tree": roots, "context": "LOGO"},
        sort_keys=True,
        separators=(",", ":"),
    )
    return roots, "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def set_symbol(kind: models.EntityKind, source: str | None) -> None:
    """Draw `kind` with `source`; None takes its symbol away."""
    tree, digest = parse(source) if source else (None, None)
    kind.symbol, kind.symbol_tree, kind.symbol_hash = source or None, tree, digest
    kind.save(update_fields=["symbol", "symbol_tree", "symbol_hash"])


def set_protocol_symbol(protocol: models.Protocol, source: str | None) -> None:
    """Draw `protocol` with `source`; None takes it away. Written past its history: a look is no version."""
    tree, digest = parse(source) if source else (None, None)
    values = dict(symbol=source or None, symbol_tree=tree, symbol_hash=digest)
    models.Protocol.objects.filter(pk=protocol.pk).update(**values)
    for name, value in values.items():
        setattr(protocol, name, value)
