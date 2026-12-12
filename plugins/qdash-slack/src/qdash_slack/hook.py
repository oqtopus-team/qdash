"""The hook QDash calls with each event the Slack plugin subscribes to.

QDash runs hooks synchronously in the thread that emits the event, such as the worker thread
running a calibration task, so the hook only formats the message there and queues it for one
daemon thread, which posts the messages in emission order. Each Slack request is bounded by
``timeout_seconds``. A post that fails transiently (HTTP 429 or 5xx, or a network error) is
retried up to :data:`MAX_DELIVERY_RETRIES` times with exponential backoff, honoring Slack's
``Retry-After``; closing the hook cuts a backoff short and gives up on that message. At most
:data:`MAX_PENDING_MESSAGES` messages wait at a time; further ones are dropped with a warning
while Slack is slow or unreachable, except that an ``agent.intervention`` alert, which asks a
person to act, replaces the oldest other message instead. Because the sender is a daemon
thread, messages still queued when the process exits are lost rather than delaying the exit;
call :meth:`SlackEventHook.close` to post them first.

A failed post is logged without the exception text unless it is a
:class:`SlackDeliveryError`, whose message never contains the webhook URL or the bot token.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from typing import TYPE_CHECKING, Any, Final

from qdash_slack.config import SlackPluginConfig, parse_webhook_url
from qdash_slack.formatter import format_event_payload

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import PluginEvent

__all__ = [
    "MAX_DELIVERY_RETRIES",
    "MAX_PENDING_MESSAGES",
    "SENDER_THREAD_NAME",
    "SlackDeliveryError",
    "SlackEventHook",
    "post_to_bot",
    "post_to_webhook",
]

logger = logging.getLogger(__name__)

MAX_PENDING_MESSAGES: Final = 100
"""Messages that may wait for the sender thread before new ones are dropped."""

SENDER_THREAD_NAME: Final = "qdash-slack-sender"

MAX_DELIVERY_RETRIES: Final = 2
"""Retries of a message after a transient delivery failure."""

RETRY_BASE_DELAY_SECONDS: Final = 1.0
"""Backoff before the first retry; it doubles for each later one."""

MAX_RETRY_DELAY_SECONDS: Final = 30.0
"""Longest generated backoff; a longer ``Retry-After`` from Slack is honored as given."""

PRIORITY_EVENT: Final = "agent.intervention"
"""The event that takes the place of an older message when the queue is full."""

Sender = Callable[[dict[str, Any]], None]
"""Posts one formatted message."""

_Message = tuple[str, dict[str, Any]]


class SlackDeliveryError(RuntimeError):
    """Slack did not accept a message.

    ``retryable`` marks a transient failure (rate limiting, a server error, or a network
    error) worth posting again, and ``retry_after`` the seconds Slack asked to wait.
    """

    def __init__(
        self, message: str, *, retryable: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


def _is_transient_status(status: int) -> bool:
    return status == 429 or 500 <= status < 600


def _parse_retry_after(
    value: object, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> float | None:
    """Seconds from a ``Retry-After`` header value, or ``None`` when it is not valid.

    The value is either a number of seconds or an RFC 7231 HTTP-date; a date in the past
    means no wait. The result is not capped: Slack's requested wait is honored, and closing
    the hook still cuts it short.
    """
    if value is None:
        return None
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        seconds = _seconds_until_http_date(text, now())
        if seconds is None:
            return None
    else:
        if not 0 <= seconds < float("inf"):
            return None
    return seconds


def _header(headers: Mapping[str, Any], name: str) -> object:
    """Return header ``name`` from ``headers``, matching the name case-insensitively."""
    wanted = name.lower()
    return next((value for key, value in headers.items() if key.lower() == wanted), None)


def _seconds_until_http_date(text: str, now: datetime) -> float | None:
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


def post_to_webhook(url: str, payload: dict[str, Any], *, timeout: float) -> None:
    """POST ``payload`` as JSON to the incoming webhook ``url`` over HTTPS.

    ``http.client.HTTPSConnection`` is used directly, so no other scheme can be reached even
    if the URL check upstream were bypassed.

    Raises:
        SlackDeliveryError: The URL is malformed, the request failed, or Slack answered with
            a non-2xx status.
    """
    try:
        target = parse_webhook_url(url)
    except ValueError as error:
        raise SlackDeliveryError(str(error)) from None
    body = json.dumps(payload).encode("utf-8")
    connection = HTTPSConnection(target.host, target.port, timeout=timeout)
    try:
        connection.request(
            "POST",
            target.path,
            body=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        response = connection.getresponse()
        status = response.status
        retry_after = _parse_retry_after(response.getheader("Retry-After"))
        response.read()
    except (OSError, HTTPException) as error:
        # Name the error type only: the exception text can carry the request target.
        msg = f"Slack webhook request failed: {type(error).__name__}"
        raise SlackDeliveryError(msg, retryable=True) from None
    finally:
        connection.close()
    if not 200 <= status < 300:
        msg = f"Slack webhook answered HTTP {status}"
        raise SlackDeliveryError(
            msg, retryable=_is_transient_status(status), retry_after=retry_after
        )


def post_to_bot(token: str, channel: str, payload: dict[str, Any], *, timeout: float) -> None:
    """Post ``payload`` to ``channel`` with ``chat.postMessage`` of ``slack_sdk``.

    Raises:
        SlackDeliveryError: ``slack_sdk`` is not installed or the API call failed.
    """
    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError
    except ImportError:
        msg = "Posting with a bot token needs slack-sdk: install qdash-slack[bot]"
        raise SlackDeliveryError(msg) from None
    client = WebClient(token=token, timeout=max(1, round(timeout)))
    try:
        client.chat_postMessage(channel=channel, text=payload["text"], blocks=payload["blocks"])
    except SlackApiError as error:
        msg = f"Slack chat.postMessage failed: {error.response.get('error', 'unknown error')}"
        status = error.response.status_code
        raise SlackDeliveryError(
            msg,
            retryable=_is_transient_status(status),
            retry_after=_parse_retry_after(_header(error.response.headers, "Retry-After")),
        ) from None
    except OSError as error:
        msg = f"Slack chat.postMessage request failed: {type(error).__name__}"
        raise SlackDeliveryError(msg, retryable=True) from None


class SlackEventHook:
    """Posts each configured event to Slack.

    QDash builds the hook with the ``config`` that
    :meth:`SlackPluginConfig.from_plugin_config` reads from ``plugins.yaml`` and the
    environment, and the hook posts from a daemon thread started with the first message.
    Without a ``config`` it reads :meth:`SlackPluginConfig.from_env`. Tests pass a ``sender``
    to post elsewhere and ``background=False`` to post in the calling thread, where a failed
    post raises. QDash calls :meth:`close` when the process shuts down.
    """

    def __init__(
        self,
        config: SlackPluginConfig | None = None,
        *,
        sender: Sender | None = None,
        background: bool = True,
        max_retries: int = MAX_DELIVERY_RETRIES,
        retry_base_delay: float = RETRY_BASE_DELAY_SECONDS,
    ) -> None:
        """Keep ``config`` (by default from the environment) and the ``sender``.

        ``max_retries`` and ``retry_base_delay`` bound the retries of a transient failure in
        the background sender.

        Raises:
            ValueError: The environment holds a malformed setting.
        """
        self.config = SlackPluginConfig.from_env() if config is None else config
        self._sender = sender
        self._background = background
        # One condition guards the queue, the closed flag, and the count of messages being
        # posted; the sender thread and flush() and close() wait on it.
        self._cond = threading.Condition()
        self._queue: deque[_Message] = deque()
        self._in_flight = 0
        self._worker: threading.Thread | None = None
        self._closed = False
        self._max_retries = max_retries
        self._retry_base_delay = retry_base_delay

    def on_event(self, event: PluginEvent) -> None:
        """Post ``event`` if the plugin is configured and ``event`` is enabled.

        After :meth:`close`, events are ignored.

        Raises:
            SlackDeliveryError: Slack did not accept the message; only with
                ``background=False``.
        """
        event_type = type(event).event_type
        if not self.config.posts(event_type):
            return
        payload = format_event_payload(
            event, include_error_details=self.config.include_error_details
        )
        if not self._background:
            with self._cond:
                if self._closed:
                    return
            self._send(event_type, payload)
            return
        with self._cond:
            if self._closed:
                return
            if len(self._queue) >= MAX_PENDING_MESSAGES and not self._make_room(event_type):
                logger.warning(
                    "Dropping the Slack message for %s: %d messages are already waiting",
                    event_type,
                    MAX_PENDING_MESSAGES,
                )
                return
            self._queue.append((event_type, payload))
            self._cond.notify()
            if self._worker is None:
                worker = threading.Thread(target=self._run, name=SENDER_THREAD_NAME, daemon=True)
                # Kept only once started, so a failed start() leaves no unstarted thread
                # for close() to join, and no message that flush() would wait on forever;
                # the next event tries again.
                try:
                    worker.start()
                except BaseException:
                    self._queue.pop()
                    raise
                self._worker = worker

    def _make_room(self, event_type: str) -> bool:
        """Evict the oldest message that is not an intervention alert for one that is.

        Called with the condition held and the queue full. Returns whether there is room.
        """
        if event_type != PRIORITY_EVENT:
            return False
        for index, (queued_type, _payload) in enumerate(self._queue):
            if queued_type != PRIORITY_EVENT:
                del self._queue[index]
                logger.warning(
                    "Dropping the queued Slack message for %s to make room for %s",
                    queued_type,
                    event_type,
                )
                return True
        return False

    def flush(self, timeout: float | None = None) -> bool:
        """Wait until every queued message is posted or has failed.

        Returns:
            Whether the queue emptied within ``timeout`` seconds.
        """
        with self._cond:
            return self._cond.wait_for(self._idle, timeout)

    def close(self, timeout: float | None = None) -> bool:
        """Post the queued messages, then stop the sender thread; later events are ignored.

        Closing only sets a flag under the condition, so it never waits for room in the queue:
        any number of calls, from any threads and with any timeouts, return within their own
        ``timeout``, and the sender stops once it has posted every queued message.

        Returns:
            Whether the sender thread stopped within ``timeout`` seconds. A thread that did
            not stop is a daemon, so it never keeps the process alive.
        """
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            worker = self._worker
        if worker is None:
            return True
        worker.join(timeout)
        if worker.is_alive():
            with self._cond:
                unsent = len(self._queue) + self._in_flight
            logger.warning(
                "Slack plugin closed with %d message(s) not yet posted after waiting %s seconds",
                unsent,
                timeout,
            )
            return False
        return True

    def _idle(self) -> bool:
        return not self._queue and self._in_flight == 0

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait()
                if not self._queue:
                    return
                event_type, payload = self._queue.popleft()
                self._in_flight += 1
            try:
                self._post_logged(event_type, payload)
            finally:
                with self._cond:
                    self._in_flight -= 1
                    self._cond.notify_all()

    def _post_logged(self, event_type: str, payload: dict[str, Any]) -> None:
        try:
            self._send_with_retries(event_type, payload)
        except SlackDeliveryError as error:
            logger.warning("Slack plugin could not post %s: %s", event_type, error)
        except Exception as error:
            # Another error's text may quote the webhook URL or token; log its type only.
            logger.warning("Slack plugin could not post %s: %s", event_type, type(error).__name__)

    def _send_with_retries(self, event_type: str, payload: dict[str, Any]) -> None:
        """Post, retrying a transient failure with backoff until closing interrupts it.

        Raises:
            SlackDeliveryError: The last attempt failed, the failure is permanent, or the
                hook was closed during a backoff.
        """
        attempt = 0
        while True:
            try:
                self._send(event_type, payload)
            except SlackDeliveryError as error:
                if not error.retryable or attempt >= self._max_retries:
                    raise
                delay = min(self._retry_base_delay * 2**attempt, MAX_RETRY_DELAY_SECONDS)
                if error.retry_after is not None:
                    delay = max(delay, error.retry_after)
                attempt += 1
                logger.info(
                    "Slack plugin retries %s in %.1f seconds (%d/%d): %s",
                    event_type,
                    delay,
                    attempt,
                    self._max_retries,
                    error,
                )
                if self._wait_before_retry(delay):
                    raise
                continue
            return

    def _wait_before_retry(self, delay: float) -> bool:
        """Wait ``delay`` seconds unless the hook is closed first; return whether it was."""
        with self._cond:
            return self._cond.wait_for(lambda: self._closed, delay)

    def _send(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._sender is not None:
            self._sender(payload)
            return
        config = self.config
        if config.webhook_url:
            post_to_webhook(config.webhook_url, payload, timeout=config.timeout_seconds)
        else:
            post_to_bot(
                config.bot_token,
                config.channel_for(event_type),
                payload,
                timeout=config.timeout_seconds,
            )
