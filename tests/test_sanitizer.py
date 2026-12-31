"""Tests for the manifest sanitizer and the CLI wrapper."""

import json
import sys

import pytest
import yaml
from click.testing import CliRunner

from devops_utils.cli.main import cli
from devops_utils.core.io import input_confirm
from devops_utils.core.sanitizer import LAST_APPLIED, SECRET_MASK, sanitize

SECRET_MANIFEST = """
apiVersion: v1
kind: Secret
metadata:
  name: my-secret
data:
  password: c2VjcmV0
stringData:
  token: super-secret-token
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: my-config
data:
  color: blue
"""


def test_sanitize_masks_secret_values():
    docs = sanitize(SECRET_MANIFEST)
    secret = docs[0]
    assert secret["data"]["password"] == SECRET_MASK
    assert secret["stringData"]["token"] == SECRET_MASK


def test_sanitize_leaves_non_secret_documents_untouched():
    docs = sanitize(SECRET_MANIFEST)
    config = docs[1]
    assert config["kind"] == "ConfigMap"
    assert config["data"]["color"] == "blue"


def test_sanitize_preserves_document_order_and_count():
    docs = sanitize(SECRET_MANIFEST)
    assert [d["kind"] for d in docs] == ["Secret", "ConfigMap"]


def test_cli_sanitize_to_stdout(tmp_path):
    manifest = tmp_path / "manifest.yml"
    manifest.write_text(SECRET_MANIFEST, encoding="utf-8")

    result = CliRunner().invoke(cli, ["sanitize", str(manifest), "-o", "-"])

    assert result.exit_code == 0, result.output
    assert SECRET_MASK in result.output
    assert "super-secret-token" not in result.output
    assert "blue" in result.output  # non-secret value survives


def _leaks(manifest: str) -> bool:
    return "c3VwZXI=" in yaml.dump_all(sanitize(manifest))


def test_sanitize_masks_secrets_inside_a_list():
    assert not _leaks(
        "kind: List\nitems:\n- kind: Secret\n  data: {password: c3VwZXI=}\n"
    )


def test_sanitize_masks_the_last_applied_copy_kept_by_kubectl():
    assert not _leaks(
        "kind: Secret\n"
        "metadata:\n  annotations:\n"
        "    kubectl.kubernetes.io/last-applied-configuration: "
        '\'{"data":{"password":"c3VwZXI="}}\'\n'
        "data: {password: c3VwZXI=}\n"
    )


def test_sanitize_masks_secret_list_items_without_their_own_kind():
    [secret_list] = sanitize(
        "kind: SecretList\n"
        "items:\n"
        "- metadata:\n"
        "    name: x\n"
        "    annotations:\n"
        "      kubectl.kubernetes.io/last-applied-configuration: LEAKED\n"
        "  data: {p: LEAKED}\n"
        "  stringData: {p: LEAKED}\n"
    )
    assert secret_list["items"] == [
        {
            "metadata": {"name": "x", "annotations": {LAST_APPLIED: SECRET_MASK}},
            "data": {"p": SECRET_MASK},
            "stringData": {"p": SECRET_MASK},
        }
    ]


def test_sanitize_leaves_other_list_items_untouched():
    manifest = (
        "kind: List\n"
        "items:\n"
        "- kind: ConfigMap\n"
        "  data: {color: blue}\n"
        "- data: {color: blue}\n"
        "---\n"
        "kind: ConfigMapList\n"
        "items:\n"
        "- data: {color: blue}\n"
    )
    assert sanitize(manifest) == list(yaml.safe_load_all(manifest))


def test_sanitize_tolerates_empty_documents_and_empty_data():
    assert sanitize("---\n---\nkind: Secret\ndata:\n") == [
        None,
        {"kind": "Secret", "data": None},
    ]


@pytest.mark.parametrize("section", ["data", "stringData"])
@pytest.mark.parametrize("value", ["LEAKED", "[LEAKED]", "[{p: LEAKED}]", "7"])
def test_sanitize_masks_the_whole_value_when_secret_data_is_not_a_mapping(
    section, value, capsys
):
    [secret] = sanitize(f"kind: Secret\n{section}: {value}\n", debug=True)
    assert secret == {"kind": "Secret", section: SECRET_MASK}
    assert "LEAKED" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "metadata",
    [
        "text",
        "[text]",
        "{annotations: }",
        "{annotations: {}}",
        "{annotations: []}",
        "{annotations: ''}",
        "{name: x}",
    ],
)
def test_sanitize_leaves_metadata_without_annotations_untouched(metadata):
    [secret] = sanitize(f"kind: Secret\nmetadata: {metadata}\ndata: {{p: LEAKED}}\n")
    assert secret == {
        "kind": "Secret",
        "metadata": yaml.safe_load(metadata),
        "data": {"p": SECRET_MASK},
    }


SAFE_KEYS = [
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
]


def _secret_annotated(annotations):
    return {"kind": "Secret", "metadata": {"name": "x", "annotations": annotations}}


@pytest.mark.parametrize(
    "key",
    [
        LAST_APPLIED,
        "kapp.k14s.io/original",
        "description",
        "cert-manager.io/uri-sans",
        "helm.sh/hook-unknown",
        "helm.sh/Hook",
        "helm.sh",
        7,
    ],
)
@pytest.mark.parametrize("value", ["LEAKED", ["LEAKED"], {"p": "LEAKED"}, 7])
def test_sanitize_masks_every_unknown_annotation_of_a_secret(key, value):
    manifest = yaml.dump(_secret_annotated({key: value, "helm.sh/hook": "test"}))
    assert sanitize(manifest) == [
        _secret_annotated({key: SECRET_MASK, "helm.sh/hook": "test"})
    ]


@pytest.mark.parametrize("key", SAFE_KEYS)
def test_sanitize_keeps_the_scalar_value_of_a_safe_annotation(key):
    secrets = [_secret_annotated({key: value}) for value in ("text", 5, True, None)]
    assert sanitize(yaml.dump_all(secrets)) == secrets


@pytest.mark.parametrize(
    "value",
    ["{p: LEAKED}", "[LEAKED]", "!!set {LEAKED}", "!!pairs [p: LEAKED]", "{}", "[]"],
)
def test_sanitize_masks_a_safe_annotation_that_is_not_a_scalar(value):
    [secret] = sanitize(
        f"{{kind: Secret, metadata: {{annotations: {{helm.sh/hook: {value}}}}}}}"
    )
    assert secret["metadata"]["annotations"] == {"helm.sh/hook": SECRET_MASK}


@pytest.mark.parametrize("value", ["LEAKED", ["LEAKED"], [{"p": "LEAKED"}], 7])
def test_sanitize_masks_the_whole_annotations_when_they_are_not_a_mapping(value):
    manifest = yaml.dump(_secret_annotated(value))
    assert sanitize(manifest) == [_secret_annotated(SECRET_MASK)]


@pytest.mark.parametrize(
    "manifest",
    [
        "{kind: SecretList, items: [{metadata: {annotations: {tool/copy: LEAKED}}}]}",
        "{kind: SecretList, items: [{metadata: {annotations: LEAKED}}]}",
        "[{object: {kind: Secret, metadata: {annotations: {tool/copy: LEAKED}}}}]",
    ],
)
def test_sanitize_masks_the_annotations_of_secrets_at_any_depth(manifest):
    masked = manifest.replace("LEAKED", f'"{SECRET_MASK}"')
    assert sanitize(manifest) == [yaml.safe_load(masked)]


def test_sanitize_leaves_the_annotations_of_other_objects_untouched():
    annotations = {"kapp.k14s.io/original": "text", "helm.sh/hook": ["test"]}
    documents = [
        {"kind": kind, "metadata": {"annotations": value}}
        for kind in ("ConfigMap", "SecretList")
        for value in (annotations, "text", ["text"])
    ]
    assert sanitize(yaml.dump_all(documents)) == documents


def test_sanitize_reports_masked_annotation_keys_without_their_values(capsys):
    annotations = {"tool/copy": "LEAKED", "helm.sh/hook": "test"}
    sanitize(yaml.dump(_secret_annotated(annotations)), debug=True)
    report = capsys.readouterr().err
    assert "'tool/copy'" in report
    assert "helm.sh/hook" not in report
    assert "LEAKED" not in report


SECRET = "{kind: Secret, data: {p: LEAKED}, stringData: {p: LEAKED}}"
KINDLESS = "{data: {p: LEAKED}, stringData: {p: LEAKED}}"


@pytest.mark.parametrize(
    "manifest",
    [
        f"{{kind: Template, objects: [{SECRET}]}}",
        f"[{SECRET}]",
        f"{{type: ADDED, object: {SECRET}}}",
        f"{{kind: ManifestWork, spec: {{workload: {{manifests: [{SECRET}]}}}}}}",
        f"{{kind: List, items: [[{SECRET}]]}}",
        f"{{kind: List, items: {{first: {SECRET}}}}}",
        f"{{kind: Secret, metadata: {{owner: {SECRET}}}}}",
        f"{{type: ADDED, object: {{kind: SecretList, items: [{KINDLESS}]}}}}",
        f"[{{kind: SecretList, items: [[{KINDLESS}]]}}]",
        f"{{kind: SecretList, items: {KINDLESS}}}",
        f"!!pairs [first: {SECRET}]",
    ],
)
def test_sanitize_masks_secrets_at_any_depth(manifest):
    masked = manifest.replace("LEAKED", f'"{SECRET_MASK}"')
    assert sanitize(manifest) == [yaml.safe_load(masked)]


@pytest.mark.parametrize(
    "manifest",
    [
        "{kind: Role, spec: {ref: {kind: Secret, name: x}}}",
        "[{kind: Secret, name: x}, {kind: ConfigMap, data: {color: blue}}]",
        "{kind: Template, objects: [{data: {color: blue}}]}",
        "{kind: SecretList, items: [{kind: ConfigMap, data: {color: blue}}]}",
        "{kind: SecretList, extra: [{data: {color: blue}}]}",
        "{kind: ConfigMap, items: 5}",
    ],
)
def test_sanitize_leaves_everything_but_secrets_untouched(manifest):
    assert sanitize(manifest) == [yaml.safe_load(manifest)]


@pytest.mark.parametrize(
    "manifest",
    [
        f"plain: &x {KINDLESS}\nlist: {{kind: SecretList, items: [*x]}}\n",
        f"list: {{kind: SecretList, items: [&x {KINDLESS}]}}\nplain: *x\n",
        f"plain: &x [{KINDLESS}]\nlist: {{kind: SecretList, items: *x}}\n",
    ],
)
def test_sanitize_masks_an_object_shared_with_a_secret_list(manifest):
    assert "LEAKED" not in yaml.dump_all(sanitize(manifest))


def test_sanitize_masks_secrets_inside_alias_cycles():
    [document] = sanitize(
        f"a: &x {{b: *x, c: &y [*y, *x, {SECRET}]}}\n"
        "s: &s {kind: Secret, metadata: *s, data: {p: LEAKED}}\n"
        "l: &l {kind: SecretList, items: [*l], data: {color: blue}}\n"
    )
    assert document["a"]["b"] is document["a"]
    assert document["l"]["data"] == {"color": "blue"}
    assert "LEAKED" not in yaml.dump(document)


def test_sanitize_visits_shared_aliases_once():
    levels = "".join(f"l{i}: &l{i} [*l{i - 1}, *l{i - 1}]\n" for i in range(1, 60))
    [document] = sanitize(f"l0: &l0 {SECRET}\n{levels}")
    assert document["l0"]["data"] == {"p": SECRET_MASK}


def test_sanitize_follows_alias_chains_deeper_than_the_recursion_limit():
    depth = sys.getrecursionlimit() * 2
    links = "".join(f"- &l{i} [*l{i - 1}]\n" for i in range(1, depth))
    [document] = sanitize(f"- &l0 {SECRET}\n{links}")
    assert document[0]["data"] == {"p": SECRET_MASK}


def _annotated(kind, copy):
    return {"kind": kind, "metadata": {"annotations": {LAST_APPLIED: copy}}}


SECRET_COPY = {"kind": "Secret", "data": {"p": "LEAKED"}}


@pytest.mark.parametrize(
    "copy",
    [
        json.dumps({"kind": "Template", "objects": [SECRET_COPY]}) + "\n",
        json.dumps({"kind": "List", "items": [SECRET_COPY]}),
        json.dumps({"kind": "SecretList", "items": [{"stringData": {"p": "LEAKED"}}]}),
        json.dumps({"kind": "List", "items": [{"kind": "Secret", "data": "LEAKED"}]}),
        json.dumps([_annotated("Template", json.dumps([SECRET_COPY]))]),
        json.dumps([_annotated("Secret", json.dumps({"data": {"p": "LEAKED"}}))]),
        json.dumps([_secret_annotated({"kapp.k14s.io/original": "LEAKED"})]),
        json.dumps([SECRET_COPY])[:-1],
        "[" * 100_000 + json.dumps(SECRET_COPY),
    ],
    ids=[
        "template",
        "list",
        "secret-list",
        "text-data",
        "copy-in-copy",
        "annotated-secret",
        "secret-with-a-tool-copy",
        "cut-off",
        "too-deep",
    ],
)
def test_sanitize_masks_a_wrapper_copy_that_holds_a_secret(copy):
    wrapper = _annotated("Template", copy)
    masked = _annotated("Template", SECRET_MASK)
    manifest = yaml.dump_all([wrapper, {"object": wrapper}, wrapper["metadata"]])
    assert sanitize(manifest) == [masked, {"object": masked}, masked["metadata"]]


@pytest.mark.parametrize(
    "copy",
    [
        json.dumps({"kind": "ConfigMap", "data": {"color": "blue"}}),
        json.dumps({"kind": "Role", "ref": {"kind": "Secret", "name": "x"}}),
        json.dumps([_annotated("Role", json.dumps({"kind": "Role"}))]),
        json.dumps([_secret_annotated({"helm.sh/hook": "test"})]),
        "not json",
        "[" * 100_000,
        "",
        None,
        5,
    ],
    ids=[
        "config-map",
        "reference",
        "copy-in-copy",
        "safe-annotation",
        "text",
        "too-deep",
        "empty",
        "null",
        "number",
    ],
)
def test_sanitize_leaves_a_wrapper_copy_without_secrets_untouched(copy):
    wrapper = _annotated("Template", copy)
    assert sanitize(yaml.dump(wrapper)) == [wrapper]


def test_cli_sanitize_never_overwrites_its_own_input(tmp_path):
    source = tmp_path / "secret.yml"
    source.write_text("kind: Secret\ndata: {password: c3VwZXI=}\n", encoding="utf-8")
    result = CliRunner().invoke(
        cli, ["sanitize", str(source), "-o", str(source), "--force"]
    )
    assert result.exit_code != 0
    assert "c3VwZXI=" in source.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("y", True), ("Y", True), ("YES", True), (" yes", True), ("N", False)],
)
def test_input_confirm_ignores_case_and_surrounding_spaces(
    monkeypatch, answer, expected
):
    monkeypatch.setattr("builtins.input", lambda _message: answer)
    assert input_confirm("overwrite?") is expected
