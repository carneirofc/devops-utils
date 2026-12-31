"""Sanitize Kubernetes manifests by masking Secret values."""

import os.path
from collections import deque
from collections.abc import Iterator
from typing import Any

from devops_utils.core.io import eprint, input_confirm

# Mask placeholder written into sanitized output, not a real credential.
SECRET_MASK = "***secret_hidden**"  # nosec B105
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


def load_file(filename: str, debug: bool = False) -> str:
    """Read a file and return its contents.

    ``encoding`` is pinned rather than left to the locale: manifests are UTF-8,
    and the platform default is the ANSI code page on Windows.
    """
    with open(filename, encoding="utf-8") as f:
        return f.read()


def sanitize(data: str, debug: bool = False) -> list[Any]:
    """Mask every Secret value in a manifest, however deep the Secret sits.

    The copy of the manifest that ``kubectl apply`` keeps in an annotation holds
    the same values, so it is masked too.
    """
    import yaml

    documents = list(yaml.safe_load_all(data))
    _mask_secrets(documents, debug)
    return documents


def _mask_secrets(root: Any, debug: bool) -> None:
    for mapping, kind in list(_mappings(root)):
        if kind == "Secret":
            _mask_secret(mapping, debug)


def _mappings(root: Any) -> Iterator[tuple[dict[Any, Any], Any]]:
    """Yield every mapping under ``root`` with its kind.

    A node is visited once per default kind, so aliases may be shared or cyclic,
    and an object is still seen as a Secret when only one of its parents is a
    ``SecretList``.
    """
    pending = deque([(root, "")])
    visited: set[tuple[int, str]] = set()
    while pending:
        node, default_kind = pending.popleft()
        if not isinstance(node, (dict, list, tuple)):
            continue
        if (id(node), default_kind) in visited:
            continue
        visited.add((id(node), default_kind))
        if isinstance(node, dict):
            kind = node.get("kind") or default_kind
            yield node, kind
            for key, child in node.items():
                is_secret_item = kind == "SecretList" and key == "items"
                pending.append((child, "Secret" if is_secret_item else ""))
        else:
            pending.extend((child, default_kind) for child in node)


def _mask_secret(secret: dict[Any, Any], debug: bool) -> None:
    metadata = _mapping_or_empty(secret.get("metadata"))
    annotations = _mapping_or_empty(metadata.get("annotations"))
    if LAST_APPLIED in annotations:
        annotations[LAST_APPLIED] = SECRET_MASK
    for section in ("data", "stringData"):
        values = secret.get(section)
        if not values:
            continue
        if isinstance(values, dict):
            masked_keys = list(values)
            values.update(dict.fromkeys(values, SECRET_MASK))
        else:
            masked_keys = [section]
            secret[section] = SECRET_MASK
        if debug:
            for key in masked_keys:
                eprint(f"Ocultando key '{key}' do secret '{metadata.get('name', '')}'")


def _mapping_or_empty(value: Any) -> dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def dump_yaml(data, filename: str, force: bool, debug: bool) -> None:
    """Serialize ``data`` to ``filename`` (``-`` for stdout)."""
    import yaml

    if not filename or not filename.strip():
        raise ValueError(f"filename '{filename}' is invalid")

    if debug:
        eprint(f"Salvando yaml em '{filename}'")

    if filename == "-":
        print(yaml.dump_all(data, default_flow_style=False))
        return

    if os.path.exists(filename) and not force:
        confirm = input_confirm(f"File '{filename}' already exists, confirm overwrite?")
        if not confirm:
            raise RuntimeError(f"Operation aborted, file '{filename}' already exists")

    with open(filename, "w+", encoding="utf-8") as stream:
        yaml.dump_all(data, stream=stream, default_flow_style=False)
