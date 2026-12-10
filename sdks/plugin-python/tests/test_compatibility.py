"""The plugin SDK contract version handshake."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

import pytest

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginCompatibilityError,
    check_sdk_api_compatibility,
    compatibility,
    is_sdk_api_compatible,
    parse_semver,
)
from qdash.plugin_sdk.compatibility import (
    installed_sdk_api_version,
    sdk_api_version_from_package_version,
)


def test_sdk_api_version_is_the_release_part_of_the_package_version() -> None:
    parse_semver(PLUGIN_SDK_API_VERSION)
    assert (
        sdk_api_version_from_package_version(version("qdash-plugin-sdk")) == PLUGIN_SDK_API_VERSION
    )


@pytest.mark.parametrize(
    ("package_version", "expected"),
    [
        ("1.11.0", "1.11.0"),
        ("1.11.0.dev3", "1.11.0"),
        ("1.11.0rc1", "1.11.0"),
        ("1.11.0a2", "1.11.0"),
        ("1.11.0.post1.dev1654", "1.11.0"),
        ("1.11.0+g1234abc", "1.11.0"),
        ("v2.0.1", "2.0.1"),
        ("01.02.03", "1.2.3"),
        ("0.0.0", "0.0.0"),
        ("1.11", "0.0.0"),
        ("dev", "0.0.0"),
        ("", "0.0.0"),
        (None, "0.0.0"),
    ],
)
def test_package_version_normalizes_to_major_minor_patch(
    package_version: str | None, expected: str
) -> None:
    assert sdk_api_version_from_package_version(package_version) == expected


def test_sdk_api_version_falls_back_without_package_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(compatibility, "version", missing)

    assert installed_sdk_api_version() == "0.0.0"


def test_installed_sdk_api_version_reads_the_package_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(compatibility, "version", lambda name: "1.11.0.dev3")

    assert installed_sdk_api_version() == "1.11.0"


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
