from pathlib import Path

from git.exc import GitCommandError
from prefect import get_run_logger, task

from qdash.common.infrastructure.config_github import (
    config_github_credentials_available,
    config_repo_display_url,
    configured_branch,
    pull_config_tree,
    redact_credentials,
)


def _default_target_dir() -> Path:
    """The default backend's configuration repository checkout."""
    from qdash.workflow.backends.adapters import backend_synced_config_layout
    from qdash.workflow.backends.registry import backend_class

    layout = backend_synced_config_layout(backend_class())
    if layout is None:
        raise RuntimeError("The default backend does not sync configuration with GitHub")
    return layout.config_base


@task(task_run_name="Pull GitHub")
def pull_github(target_dir: str | Path | None = None, branch: str | None = None) -> str:
    """Update configuration files from the remote repository.

    Args:
    ----
        target_dir: The directory where configuration files will be updated.
                   Defaults to the default backend's configuration repository checkout.
        branch: Branch to pull. Defaults to ``github.branch`` in ``workflow.yaml``.

    Returns:
    -------
        str: Short SHA of the pulled commit.

    Raises:
    ------
        RuntimeError: If required environment variables are missing, the default
                     backend syncs no configuration, or there are issues with
                     cloning/updating the repository.

    """
    target = Path(target_dir) if target_dir is not None else _default_target_dir()
    logger = get_run_logger()
    if not config_github_credentials_available():
        raise RuntimeError(
            "Missing required environment variables: GITHUB_USER, GITHUB_TOKEN, CONFIG_REPO_URL"
        )

    try:
        source_branch = branch or configured_branch()
        logger.info("Cloning branch %s to a temporary directory", source_branch)
        commit = pull_config_tree(target, source_branch)
    except GitCommandError as e:
        # Drop the raw GitCommandError: its message can carry the credentialed URL.
        raise RuntimeError(
            f"Git operation failed for {config_repo_display_url()}: "
            f"{redact_credentials(str(e.stderr))}"
        ) from None
    except Exception as e:
        raise RuntimeError(f"Failed to update config: {redact_credentials(str(e))}") from e

    logger.info("Updated to commit: %s - %s", commit.sha[:8], commit.message)
    logger.info("Config files updated successfully in: %s", target)
    return commit.sha[:8]
