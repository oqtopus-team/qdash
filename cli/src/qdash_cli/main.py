"""Console script entry point of ``qdash`` and ``qdash-cli``."""

from qdash_cli.cli.app import app


def entrypoint() -> None:
    """Run the Typer application."""
    app(prog_name="qdash")


if __name__ == "__main__":
    entrypoint()
