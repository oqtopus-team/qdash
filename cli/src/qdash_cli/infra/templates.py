"""The bundled ``compose.yaml`` and ``.env.example`` (see :mod:`qdash_cli.templates`)."""

from importlib.resources import files

_PACKAGE = "qdash_cli.templates"


def compose_template() -> str:
    """Return the bundled ``compose.yaml``."""
    return files(_PACKAGE).joinpath("compose.yaml").read_text(encoding="utf-8")


def env_template() -> str:
    """Return the bundled ``.env.example``."""
    return files(_PACKAGE).joinpath("env.example").read_text(encoding="utf-8")
