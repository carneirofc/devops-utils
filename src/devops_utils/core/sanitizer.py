"""Sanitize Kubernetes manifests by masking Secret values."""

import json
import os.path
from collections import deque
from collections.abc import Iterator
from typing import Any

from devops_utils.core.io import eprint, input_confirm

# Mask placeholder written into sanitized output, not a real credential.
SECRET_MASK = "***secret_hidden**"  # nosec B105
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
SAFE_ANNOTATIONS = frozenset(
    {
        "kubernetes.io/service-account.name",
        "kubernetes.io/service-account.uid",
        "meta.helm.sh/release-name",
        "meta.helm.sh/release-namespace",
        "helm.sh/hook",
        "helm.sh/hook-weight",
        "helm.sh/hook-delete-policy",
        "helm.sh/resource-policy",
        "argocd.argoproj.io/sync-wave",
        "argocd.argoproj.io/sync-options",
        "argocd.argoproj.io/compare-options",
        "argocd.argoproj.io/hook",
        "argocd.argoproj.io/hook-delete-policy",
        "argocd.argoproj.io/tracking-id",
        "cert-manager.io/certificate-name",
        "cert-manager.io/common-name",
        "cert-manager.io/alt-names",
        "cert-manager.io/ip-sans",
        "cert-manager.io/issuer-name",
        "cert-manager.io/issuer-kind",
        "cert-manager.io/issuer-group",
    }
)


def load_file(filename: str, debug: bool = False) -> str:
    """Read a file and return its contents.

    ``encoding`` is pinned rather than left to the locale: manifests are UTF-8,
    and the platform default is the ANSI code page on Windows.
    """
    with open(filename, encoding="utf-8") as f:
        return f.read()


def sanitize(data: str, debug: bool = False) -> list[Any]:
    """Mask every Secret value in a manifest, however deep the Secret sits.

    Tools keep copies of a Secret in its annotations, so those are masked too,
    except the scalar values of ``SAFE_ANNOTATIONS``. On any other object only the
    copy kept by ``kubectl apply`` is masked, when it contains a Secret.
    """
    import yaml

    documents = list(yaml.safe_load_all(data))
    _mask_secrets(documents, debug)
    return documents


def _mask_secrets(root: Any, debug: bool) -> bool:
    """Mask every Secret under ``root`` and tell whether there was a value to mask."""
    masked = False
    for mapping, kind in list(_mappings(root)):
        if kind == "Secret" and _mask_secret(mapping, debug):
            masked = True
        annotations = _mapping_or_empty(mapping.get("annotations"))
        if _holds_secret(annotations.get(LAST_APPLIED)):
            annotations[LAST_APPLIED] = SECRET_MASK
            masked = True
    return masked


def _holds_secret(copy: Any) -> bool:
    """Tell whether a last-applied copy has Secret values.

    A copy that cannot be parsed counts as one when it mentions a Secret.
    """
    if not isinstance(copy, str):
        return False
    try:
        content = json.loads(copy)
    except (ValueError, RecursionError):
        return "Secret" in copy
    return _mask_secrets(content, debug=False)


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


def _mask_secret(secret: dict[Any, Any], debug: bool) -> bool:
    metadata = _mapping_or_empty(secret.get("metadata"))
    masked_keys = [
        *_mask_section(metadata, "annotations", SAFE_ANNOTATIONS),
        *_mask_section(secret, "data"),
        *_mask_section(secret, "stringData"),
    ]
    if debug:
        for key in masked_keys:
            eprint(f"Ocultando key '{key}' do secret '{metadata.get('name', '')}'")
    return bool(masked_keys)


def _mask_section(
    parent: dict[Any, Any], section: str, safe_keys: frozenset[str] = frozenset()
) -> list[Any]:
    """Mask the values of a section and return the keys that were masked.

    A section that is not a mapping is masked as a whole.
    """
    values = parent.get(section)
    if not values:
        return []
    if not isinstance(values, dict):
        parent[section] = SECRET_MASK
        return [section]
    masked_keys = [
        key
        for key, value in values.items()
        if key not in safe_keys or isinstance(value, (dict, list, tuple, set))
    ]
    values.update(dict.fromkeys(masked_keys, SECRET_MASK))
    return masked_keys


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
