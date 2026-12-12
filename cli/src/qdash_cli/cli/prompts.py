"""Questions for a person at a terminal; ``--json``, ``--non-interactive``, and pipes skip them.

The application decides whether to ask; use cases never import this module. Every prompt
writes to the console it is given, standard error in practice, so standard output only
ever carries results.
"""

from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.text import Text

from qdash_cli.domain.enums import Backend, Profile
from qdash_cli.domain.env import parse_port
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import (
    DEFAULT_CLIENT_URL,
    DEFAULT_QDASH_VERSION,
    DEFAULT_UI_PORT,
    InitOptions,
    UpgradePlan,
    validate_env_name,
)
from qdash_cli.infra.runtime import RuntimeContext
from qdash_cli.usecases.init import (
    NAME_RULE,
    default_env_name,
    default_qdash_version,
    first_free_port,
)

_NO_ANSWER = (
    "stdin closed before every question was answered; pass --non-interactive to use defaults"
)


class _ChoicePrompt(Prompt):
    # Plain text: the consoles never parse Rich markup.
    illegal_choice_message = "choose one of the values in brackets"


class _Confirm(Confirm):
    validate_error_message = "answer y or n"


def _problem(console: Console, message: str) -> None:
    console.print(Text(message))


def _ask(console: Console, question: str, default: str, *, show_default: bool = True) -> str:
    try:
        answer = Prompt.ask(
            Text(question), console=console, default=default, show_default=show_default
        )
    except EOFError as err:
        raise CliError(_NO_ANSWER) from err
    return str(answer).strip()


def _choose(console: Console, question: str, default: str, choices: tuple[str, ...]) -> str:
    try:
        answer = _ChoicePrompt.ask(
            Text(question), console=console, default=default, choices=list(choices)
        )
    except EOFError as err:
        raise CliError(_NO_ANSWER) from err
    return str(answer)


def ask_init(options: InitOptions, runtime: RuntimeContext, console: Console) -> InitOptions:
    """Ask for each ``init`` setting, starting from the defaults ``init`` would choose."""
    while True:
        name = _ask(
            console,
            "Compose project name (ENV, unique per host)",
            options.name or default_env_name(options.directory, local=options.local),
        )
        if validate_env_name(name):
            break
        _problem(console, NAME_RULE)
    backend = _choose(
        console, "Backend", str(options.backend or Backend.QUBEX), tuple(str(b) for b in Backend)
    )
    suggested_port = options.port or first_free_port(runtime) or DEFAULT_UI_PORT
    while True:
        port = parse_port(_ask(console, "UI port", str(suggested_port)))
        if port is not None:
            break
        _problem(console, "enter a port between 1 and 65535")
    client_url = _ask(console, "Browser-facing URL", options.client_url or DEFAULT_CLIENT_URL)
    suggested_version = options.qdash_version or default_qdash_version(runtime)
    version = _ask(console, "QDash image tag", suggested_version)
    username = _ask(console, "Administrator username", options.admin_username)
    while True:
        answer = _ask(
            console,
            f"Optional profiles, comma-separated ({'/'.join(Profile)})",
            ",".join(options.profiles),
            show_default=bool(options.profiles),
        )
        chosen = sorted({item.strip() for item in answer.split(",") if item.strip()})
        unknown = [item for item in chosen if item not in tuple(Profile)]
        if not unknown:
            break
        _problem(console, f"unknown profile: {', '.join(unknown)}")
    return options.model_copy(
        update={
            "name": name,
            "backend": Backend(backend),
            # Keep the automatic choice, so init still reports a busy default port.
            "port": None if options.port is None and port == suggested_port else port,
            "client_url": None if client_url == DEFAULT_CLIENT_URL else client_url,
            # Accepting the fallback leaves init to choose it, so init warns that no release
            # was found; a found release or a typed tag is pinned as given.
            "qdash_version": None
            if options.qdash_version is None
            and version == suggested_version == DEFAULT_QDASH_VERSION
            else version,
            "admin_username": username,
            "profiles": tuple(Profile(item) for item in chosen),
        }
    )


def confirm_upgrade(plan: UpgradePlan, console: Console) -> bool:
    """Ask before upgrading to a release found on GitHub rather than named with --to."""
    question = (
        f"Upgrade QDash in {plan.directory} from {plan.previous_version} "
        f"to the latest release {plan.target_version}?"
    )
    try:
        return bool(_Confirm.ask(Text(question), console=console, default=False))
    except EOFError as err:
        raise CliError(_NO_ANSWER) from err
