"""Set up and operate a QDash installation from prebuilt images."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _distribution_version


def _installed_version() -> str:
    try:
        return _distribution_version("qdash-cli")
    except PackageNotFoundError:
        # Imported from a source tree without installed distribution metadata.
        return "0.0.0"


__version__: str = _installed_version()
