import pytest

from qdash.config import Settings, resolve_api_cors_origins


def test_resolve_api_cors_origins_prefers_explicit_list() -> None:
    settings = Settings.model_construct(
        env="production",
        api_cors_origins=("https://app.example.com", "https://admin.example.com"),
        client_url="",
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )

    assert resolve_api_cors_origins(settings) == [
        "https://app.example.com",
        "https://admin.example.com",
    ]


def test_resolve_api_cors_origins_falls_back_to_client_url() -> None:
    settings = Settings.model_construct(
        env="production",
        client_url="https://app.example.com",
        api_cors_origins=(),
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )

    assert resolve_api_cors_origins(settings) == ["https://app.example.com"]


@pytest.mark.parametrize(
    ("client_url", "ui_port", "expected"),
    [
        ("https://qdash.example.com", 5714, "https://qdash.example.com"),
        ("https://qdash.example.com/", 5714, "https://qdash.example.com"),
        ("http://localhost:5714", 5714, "http://localhost:5714"),
        ("", 5714, "http://localhost:5714"),
        ("", 3000, "http://localhost:3000"),
    ],
)
def test_public_url_uses_client_url_or_local_ui_port(
    client_url: str, ui_port: int, expected: str
) -> None:
    settings = Settings.model_construct(client_url=client_url, ui_port=ui_port)

    assert settings.public_url == expected


def test_resolve_api_cors_origins_uses_localhost_defaults_in_local_env() -> None:
    settings = Settings.model_construct(
        env="local",
        client_url="",
        api_cors_origins=(),
        ui_port=3000,
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )

    assert resolve_api_cors_origins(settings) == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_resolve_api_cors_origins_returns_empty_list_without_configuration() -> None:
    settings = Settings.model_construct(
        env="production",
        client_url="",
        api_cors_origins=(),
        ui_port=5714,
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )

    assert resolve_api_cors_origins(settings) == []


def test_settings_need_no_environment_for_the_compose_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A minimal .env still loads: the core settings default to the compose stack."""
    for name in (
        "ENV",
        "PREFECT_API_URL",
        "POSTGRES_DATA_PATH",
        "MONGO_DATA_PATH",
        "CALIB_DATA_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()

    assert settings.env == "dev"
    assert settings.prefect_api_url == "http://prefect-server:4200/api"
    assert settings.postgres_data_path == "./postgres_data"
    assert settings.mongo_data_path == "./mongo_data/data/db"
    assert settings.calib_data_path == "./calib_data"


@pytest.mark.parametrize(
    ("client_url", "prefect_public_url", "expected"),
    [
        ("https://qdash.example.com", "", "https://qdash.example.com/prefect"),
        ("", "", "http://localhost:5714/prefect"),
        ("https://qdash.example.com", "http://127.0.0.1:4200/", "http://127.0.0.1:4200"),
        ("", "https://prefect.example.com", "https://prefect.example.com"),
    ],
)
def test_prefect_public_url_defaults_to_the_proxied_prefect_path(
    client_url: str, prefect_public_url: str, expected: str
) -> None:
    settings = Settings.model_construct(
        client_url=client_url, ui_port=5714, qdash_prefect_public_url=prefect_public_url
    )

    assert settings.prefect_public_url == expected


def test_prefect_public_url_reads_its_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_PREFECT_PUBLIC_URL", "http://127.0.0.1:14200")

    assert Settings().prefect_public_url == "http://127.0.0.1:14200"
