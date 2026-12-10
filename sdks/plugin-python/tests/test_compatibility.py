"""The plugin SDK contract version handshake."""

from __future__ import annotations

import pytest

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginCompatibilityError,
    check_sdk_api_compatibility,
    is_sdk_api_compatible,
    parse_semver,
)


def test_sdk_api_version_is_a_strict_semver() -> None:
    assert parse_semver(PLUGIN_SDK_API_VERSION) == (1, 0, 0)


@pytest.mark.parametrize(
    ("version", "parsed"),
    [
        ("0.0.0", (0, 0, 0)),
        ("1.0.0", (1, 0, 0)),
        ("1.2.3", (1, 2, 3)),
        ("10.20.300", (10, 20, 300)),
    ],
)
def test_parse_semver_reads_major_minor_patch(version: str, parsed: tuple[int, int, int]) -> None:
    assert parse_semver(version) == parsed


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
