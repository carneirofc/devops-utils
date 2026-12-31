---
name: sanitize-manifest
description: Masks the values of Kubernetes Secret data/stringData and annotations in YAML manifests via devops-utils sanitize (CLI, MCP, or Python). Use before sharing, pasting into chat, attaching to a work item, or committing Kubernetes YAML that may contain Secrets.
---

# Sanitize Kubernetes manifest

Use this skill when a Kubernetes YAML manifest (or a multi-document stream) must be
shared, logged, or committed without exposing secret material.

## What it does

For every object whose `kind` is `Secret`, at any depth of a document (inside a
`List`, a `Template`, an array), all values under `data` and `stringData` are
replaced with the mask `***secret_hidden**`. Items of a `SecretList` count as
Secrets also without their own `kind`.

Every annotation on a Secret is masked too, even a harmless one, because tools keep
copies of the Secret there. Keys stay visible. Only these keep their value:

- `kubernetes.io/`: `service-account.name`, `service-account.uid`
- `meta.helm.sh/`: `release-name`, `release-namespace`
- `helm.sh/`: `hook`, `hook-weight`, `hook-delete-policy`, `resource-policy`
- `argocd.argoproj.io/`: `sync-wave`, `sync-options`, `compare-options`, `hook`,
  `hook-delete-policy`, `tracking-id`
- `cert-manager.io/`: `certificate-name`, `common-name`, `alt-names`, `ip-sans`,
  `issuer-name`, `issuer-kind`, `issuer-group`

On any other object, only the `last-applied-configuration` annotation is masked, when
it contains a Secret. Everything else passes through unchanged, and document order is
preserved.

## How to invoke

- **CLI:** `devops-utils sanitize <file> -o -` (write masked YAML to stdout) or
  `devops-utils sanitize <file> -o out.yml`.
- **MCP tool:** `sanitize_manifest(manifest: str) -> str` — served by
  `devops-utils-mcp` (requires the `mcp` extra).
- **Python / agent:** `from devops_utils.agent.tools import sanitize_manifest`.

## Input / output

- **Input:** a string containing one or more Kubernetes YAML documents.
- **Output:** the same documents serialized back to YAML, with Secret values masked.

## Worked example

**Input** (`secret.yml`):

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: db-credentials
type: Opaque
stringData:
  username: admin
  password: hunter2
```

**CLI:** `devops-utils sanitize secret.yml -o -`

**Output** (PyYAML re-serializes with sorted keys):

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: db-credentials
stringData:
  password: '***secret_hidden**'
  username: '***secret_hidden**'
type: Opaque
```

The content of a `ConfigMap` or any other non-`Secret` object in the same file
stream is unchanged.

## Notes

- Masking is one-way; the original secret values cannot be recovered from the output.
- The tool does not validate the manifest against the Kubernetes schema.
