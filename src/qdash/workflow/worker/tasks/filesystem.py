from pathlib import Path

from prefect import task


@task(name="create directory")
def create_directory_task(calib_dir: str) -> None:
    root = Path(calib_dir)
    root.mkdir(parents=True, exist_ok=True)
    for name in ("task", "fig", "calib"):
        (root / name).mkdir(exist_ok=True)
