import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from git import Repo
from git.exc import GitCommandError
from prefect import get_run_logger, task


def _default_target_dir() -> Path:
    """The default backend's configuration repository checkout."""
    from qdash.workflow.backends.registry import backend_class

    layout = backend_class().synced_config_layout()
    if layout is None:
        raise RuntimeError("The default backend does not sync configuration with GitHub")
    return layout.config_base


@task(task_run_name="Pull GitHub")
def pull_github(target_dir: str | Path | None = None) -> str:
    """Update configuration files from the remote repository.

    Args:
    ----
        target_dir: The directory where configuration files will be updated.
                   Defaults to the default backend's configuration repository checkout.

    Raises:
    ------
        RuntimeError: If required environment variables are missing, the default
                     backend syncs no configuration, or there are issues with
                     cloning/updating the repository.

    """
    target_dir = Path(target_dir) if target_dir is not None else _default_target_dir()
    temp_dir = None
    logger = get_run_logger()
    repo_url = os.getenv("CONFIG_REPO_URL", "")

    github_user = os.getenv("GITHUB_USER", "")
    github_token = os.getenv("GITHUB_TOKEN", "")
    if not all([github_user, github_token]):
        raise RuntimeError("Missing required environment variables: GITHUB_USER, GITHUB_TOKEN")

    try:
        # Parse and reconstruct URL with authentication
        parsed = urlparse(repo_url)
        auth_netloc = f"{github_user}:{github_token}@{parsed.netloc}"
        auth_url = urlunparse((parsed.scheme, auth_netloc, parsed.path, "", "", ""))

        # Create temporary directory and clone repository (shallow clone for efficiency)
        temp_dir = tempfile.mkdtemp()
        logger.info("Cloning repository to temporary directory")
        repo = Repo.clone_from(auth_url, temp_dir, depth=1)

        # Get latest changes
        logger.info("Fetching latest changes")
        repo.remotes.origin.fetch()
        repo.git.reset("--hard", "origin/main")

        # Create target directory if it doesn't exist
        target_dir.mkdir(parents=True, exist_ok=True)

        # Copy files
        config_source = Path(temp_dir)
        for item in config_source.glob("*"):
            if item.name == ".git":
                continue

            destination = target_dir / item.name
            if item.is_file():
                shutil.copy2(item, destination)
            else:
                shutil.copytree(item, destination, dirs_exist_ok=True)

        # Log success with commit information
        current = repo.head.commit
        message = (
            current.message if isinstance(current.message, str) else current.message.decode("utf-8")
        )
        logger.info("Updated to commit: %s - %s", current.hexsha[:8], message.strip())
        logger.info("Config files updated successfully in: %s", target_dir)

    except GitCommandError as e:
        # Mask credentials in error message
        error_msg = str(e.stderr)
        parsed_err = urlparse(repo_url)
        masked_url = urlunparse(
            (parsed_err.scheme, str(parsed_err.netloc).split("@")[-1], parsed_err.path, "", "", "")
        )
        # Drop the raw GitCommandError: its message can carry the credentialed URL.
        raise RuntimeError(f"Git operation failed for {masked_url}: {error_msg}") from None

    except Exception as e:
        raise RuntimeError(f"Failed to update config: {e!s}") from e

    finally:
        if temp_dir and Path(temp_dir).exists():
            shutil.rmtree(temp_dir)

    return str(current.hexsha[:8])
