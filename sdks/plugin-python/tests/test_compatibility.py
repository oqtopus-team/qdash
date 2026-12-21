"""The plugin SDK contract version handshake."""

from __future__ import annotations

import pytest

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BaseBackend,
    PluginCompatibilityError,
)
from qdash.plugin_sdk.compatibility import (
    check_sdk_api_compatibility,
    is_sdk_api_compatible,
    parse_semver,
)


def test_sdk_api_version_is_the_fixed_contract_version() -> None:
    # The contract version is independent of the package version release tags set; raise
    # it only when the plugin contract changes.
    assert PLUGIN_SDK_API_VERSION == "1.2.0"
    assert parse_semver(PLUGIN_SDK_API_VERSION) == (1, 2, 0)


@pytest.mark.parametrize(
    "version",
    [
        "01.0.0",
        "1.00.0",
        "1.0.01",
        "-1.0.0",
        "1.-1.0",
        "1.0",
        "1",
        "1.0.0.0",
        "1..0",
        "1.0.0-rc.1",
        "1.0.0+build",
        " 1.0.0",
        "1.0.0 ",
        "1.0.0\n",
        "v1.0.0",
        "1.a.0",
        "",
    ],
)
def test_parse_semver_rejects_malformed_versions(version: str) -> None:
    with pytest.raises(PluginCompatibilityError, match=r"expected 'MAJOR\.MINOR\.PATCH'"):
        parse_semver(version)


@pytest.mark.parametrize("version", [None, 1, 1.0, (1, 0, 0), b"1.0.0"])
def test_parse_semver_rejects_non_strings(version: object) -> None:
    with pytest.raises(PluginCompatibilityError):
        parse_semver(version)  # ty: ignore[invalid-argument-type]


def test_compatibility_error_is_a_value_error() -> None:
    assert issubclass(PluginCompatibilityError, ValueError)


@pytest.mark.parametrize(
    "required",
    ["1.4.2", "1.4.0", "1.3.9", "1.0.0", "1.0.5"],
)
def test_same_major_at_most_current_is_compatible(required: str) -> None:
    assert is_sdk_api_compatible(required, current="1.4.2")


@pytest.mark.parametrize(
    "required",
    [
        "1.5.0",  # newer minor
        "1.4.3",  # newer patch
        "2.0.0",  # newer major
        "0.4.2",  # older major
    ],
)
def test_newer_or_other_major_is_incompatible(required: str) -> None:
    assert not is_sdk_api_compatible(required, current="1.4.2")


def test_compatibility_defaults_to_this_sdk_version() -> None:
    assert is_sdk_api_compatible(PLUGIN_SDK_API_VERSION)


def test_compatibility_rejects_a_malformed_current_version() -> None:
    with pytest.raises(PluginCompatibilityError):
        is_sdk_api_compatible("1.0.0", current="1.0")


def test_check_accepts_a_plugin_without_a_version() -> None:
    check_sdk_api_compatibility(None, plugin_name="my_lab", current="1.0.0")


def test_check_accepts_a_compatible_version() -> None:
    check_sdk_api_compatibility("1.0.0", plugin_name="my_lab", current="1.2.0")


@pytest.mark.parametrize("required", ["1.3.0", "2.0.0"])
def test_check_names_the_plugin_and_both_versions(required: str) -> None:
    with pytest.raises(PluginCompatibilityError) as info:
        check_sdk_api_compatibility(required, plugin_name="my_lab", current="1.2.0")

    message = str(info.value)
    assert "'my_lab'" in message
    assert required in message
    assert "1.2.0" in message


def test_check_rejects_a_malformed_version() -> None:
    with pytest.raises(PluginCompatibilityError, match=r"expected 'MAJOR\.MINOR\.PATCH'"):
        check_sdk_api_compatibility("1.0", plugin_name="my_lab")


@pytest.mark.parametrize(
    ("required", "current"),
    [
        pytest.param("1.0.0", "1.2.0", id="previous-minor"),
        pytest.param("1.1.5", "1.2.0", id="previous-minor-later-patch"),
        pytest.param("1.0.0", "1.0.3", id="previous-patch"),
        pytest.param("1.2.1", "1.2.4", id="previous-patch-same-minor"),
        pytest.param("1.2.4", "1.2.4", id="identical"),
    ],
)
def test_plugin_built_for_an_older_contract_of_the_same_major_is_accepted(
    required: str, current: str
) -> None:
    assert is_sdk_api_compatible(required, current=current)
    check_sdk_api_compatibility(required, plugin_name="older_lab", current=current)


@pytest.mark.parametrize(
    ("required", "current"),
    [
        pytest.param("1.2.0", "1.1.0", id="newer-minor"),
        pytest.param("1.1.1", "1.1.0", id="newer-patch"),
        pytest.param("2.0.0", "1.0.0", id="newer-major"),
        pytest.param("0.9.0", "1.0.0", id="older-major"),
        pytest.param("1.0.0", "2.0.0", id="older-major-on-new-sdk"),
    ],
)
def test_plugin_needing_a_newer_or_other_major_contract_is_rejected(
    required: str, current: str
) -> None:
    assert not is_sdk_api_compatible(required, current=current)
    with pytest.raises(PluginCompatibilityError, match="install a plugin release built for"):
        check_sdk_api_compatibility(required, plugin_name="mismatched_lab", current=current)


@pytest.mark.parametrize("version", ["1.0", "1.0.0-beta", "latest", "", "1.0.0.0"])
def test_malformed_required_versions_raise_instead_of_answering(version: str) -> None:
    with pytest.raises(PluginCompatibilityError, match=r"expected 'MAJOR\.MINOR\.PATCH'"):
        is_sdk_api_compatible(version, current="1.0.0")


@pytest.mark.parametrize("version", ["1.0", "1.0.0-beta", "v1.0.0"])
def test_manifest_rejects_a_malformed_contract_version(version: str) -> None:
    with pytest.raises(PluginCompatibilityError):
        BackendManifest(name="malformed_lab", sdk_api_version=version)


def test_manifest_without_a_contract_version_is_accepted() -> None:
    # Manifests written before the handshake existed declare no version and keep loading.
    manifest = BackendManifest(name="legacy_lab")

    assert manifest.sdk_api_version is None
    check_sdk_api_compatibility(manifest.sdk_api_version, plugin_name="legacy_lab")


def test_backend_without_a_contract_version_is_accepted() -> None:
    assert BaseBackend.sdk_api_version is None
    check_sdk_api_compatibility(BaseBackend.sdk_api_version, plugin_name="legacy_lab")
