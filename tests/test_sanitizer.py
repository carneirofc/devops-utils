"""Tests for the manifest sanitizer and the CLI wrapper."""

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
        f"{{annotations: {LAST_APPLIED}}}",
        f"{{annotations: [{LAST_APPLIED}]}}",
    ],
)
def test_sanitize_tolerates_metadata_that_is_not_a_mapping(metadata):
    [secret] = sanitize(f"kind: Secret\nmetadata: {metadata}\ndata: {{p: LEAKED}}\n")
    assert secret == {
        "kind": "Secret",
        "metadata": yaml.safe_load(metadata),
        "data": {"p": SECRET_MASK},
    }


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
