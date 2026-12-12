"""SMTP submission seam; caller owns durable claims, endpoint authority and recovery.

``accept(key, payload)`` deliberately matches SyntheticTransport's call shape.
It does NOT provide that fake's process-local deduplication. A repeated Message-ID
does not prevent duplicate delivery. Never call this from the old catch-all/retry
dispatcher: SmtpDeliveryUnknown must become a durable, non-retryable review state.

No environment, credential store, database, listener or logging is accessed here.
The caller supplies configuration and a recipient resolver which must recheck the
existing eligible account, frozen account version, verified mailbox and policy
under its maintenance/serialized-operation fence. This module grants no access.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
import hashlib
import re
import smtplib
import ssl
from typing import Callable
from urllib.parse import urlsplit


class SmtpDeliveryFailure(Exception):
    """Only a fixed code may be persisted; raw SMTP replies can contain PII."""

    outcome = "rejected"

    def __init__(self, code: str):
        self.code = code
        self.cleanup_failure_code = None
        super().__init__(code)


class SmtpDeliveryRetry(SmtpDeliveryFailure):
    """Submission is known not to have been accepted; backoff is permitted."""

    outcome = "retry"


class SmtpDeliveryRejected(SmtpDeliveryFailure):
    """Known nonacceptance requiring configuration/endpoint/policy review."""

    outcome = "rejected"


class SmtpDeliveryUnknown(SmtpDeliveryFailure):
    """DATA may have been accepted; automatic and ordinary manual retry forbidden."""

    outcome = "unknown"


_MAILBOX = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
_KEY = re.compile(r"[0-9a-f]{64}\Z")


def _mailbox(value):
    # One ASCII addr-spec, never a display name, mailbox list or SMTP command.
    if (type(value) is not str or len(value) > 254 or not _MAILBOX.fullmatch(value)
            or ".." in value or value.startswith(".") or ".@" in value):
        raise SmtpDeliveryRejected("invalid_mailbox")
    return value


@dataclass(frozen=True)
class SmtpTlsConfig:
    host: str
    port: int
    sender: str
    private_inbox_url: str
    tls_mode: str = "implicit"
    timeout_seconds: float = 15.0
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if (type(self.host) is not str or len(self.host) > 253 or not _HOST.fullmatch(self.host)
                or ".." in self.host or type(self.port) is not int or not 1 <= self.port <= 65535
                or self.tls_mode not in ("implicit", "starttls")
                or type(self.timeout_seconds) not in (int, float)
                or not 0 < self.timeout_seconds <= 60):
            raise SmtpDeliveryRejected("invalid_smtp_configuration")
        _mailbox(self.sender)
        if (self.username is None) != (self.password is None):
            raise SmtpDeliveryRejected("incomplete_smtp_authentication")
        if self.username is not None and (type(self.username) is not str or not self.username
                or type(self.password) is not str or not self.password):
            raise SmtpDeliveryRejected("invalid_smtp_authentication")
        if (type(self.private_inbox_url) is not str or len(self.private_inbox_url) > 2048
                or any(ord(char) < 33 or ord(char) > 126 for char in self.private_inbox_url)):
            raise SmtpDeliveryRejected("invalid_private_inbox_url")
        try:
            link = urlsplit(self.private_inbox_url)
            valid = (link.scheme == "https" and link.hostname and _HOST.fullmatch(link.hostname)
                     and ".." not in link.hostname and not link.username and not link.password
                     and not link.query and not link.fragment and link.port in (None, 443))
        except ValueError:
            valid = False
        if not valid:
            raise SmtpDeliveryRejected("invalid_private_inbox_url")


def _connect(config, context):
    # smtplib debuglevel stays at its default 0. EHLO uses a fixed local name,
    # avoiding smtplib's implicit getfqdn() probe of the operator's hostname.
    kwargs = {"host": config.host, "port": config.port,
              "local_hostname": "service-weave.invalid", "timeout": config.timeout_seconds}
    if config.tls_mode == "implicit":
        return smtplib.SMTP_SSL(context=context, **kwargs)
    return smtplib.SMTP(**kwargs)


def _negative_reply(code, stage):
    if type(code) is int and 400 <= code <= 499:
        raise SmtpDeliveryRetry("smtp_" + stage + "_temporary")
    if type(code) is int and 500 <= code <= 599:
        raise SmtpDeliveryRejected("smtp_" + stage + "_rejected")
    # A malformed/unexpected final reply cannot establish nonacceptance.
    if stage == "data":
        raise SmtpDeliveryUnknown("smtp_data_result_unknown")
    raise SmtpDeliveryRejected("smtp_" + stage + "_unexpected_reply")


class SmtpTlsTransport:
    """One envelope/recipient per attempt, explicit TLS, no retry inside adapter.

    ``recipient_for`` is a required trusted seam, not an email parsed from payload.
    ``before_data`` must durably mark the exact live attempt as send-intended after
    final actor/endpoint/policy/lease revalidation, before any DATA can be sent.
    Injectable client/context factories are for owned synthetic tests; production
    construction uses the defaults. Client factories must honor the TLS contract.
    """

    def __init__(self, config: SmtpTlsConfig, *, recipient_for: Callable[[str, str], str],
                 before_data: Callable[[str, str], None], client_factory=None, context_factory=None):
        if type(config) is not SmtpTlsConfig or not callable(recipient_for) or not callable(before_data):
            raise SmtpDeliveryRejected("invalid_transport_configuration")
        self.config = config
        self._recipient_for = recipient_for
        self._before_data = before_data
        self._client_factory = _connect if client_factory is None else client_factory
        self._context_factory = ssl.create_default_context if context_factory is None else context_factory

    def _compose(self, message, payload):
        # The existing notification path never includes notice or roster data.
        message["Subject"] = "Service Weave notification"
        message.set_content("There is a new notification in your private Service Weave inbox.\n\n"
                            "Sign in to view it:\n" + self.config.private_inbox_url + "\n")

    def accept(self, key, payload):
        if type(key) is not str or not _KEY.fullmatch(key) or type(payload) is not str:
            raise SmtpDeliveryRejected("invalid_delivery_identity")
        if not payload or len(payload) > 65536:
            raise SmtpDeliveryRejected("invalid_delivery_payload")
        try:
            raw_payload = payload.encode("utf-8")
        except UnicodeError:
            raise SmtpDeliveryRejected("invalid_delivery_payload") from None
        if not raw_payload or len(raw_payload) > 65536:
            raise SmtpDeliveryRejected("invalid_delivery_payload")
        try:
            recipient = _mailbox(self._recipient_for(key, payload))
        except SmtpDeliveryFailure:
            raise
        except Exception:
            raise SmtpDeliveryRetry("recipient_resolution_unavailable") from None
        content = hashlib.sha256(raw_payload).hexdigest()
        identity = hashlib.sha256((key + ":" + content).encode("ascii")).hexdigest()
        message_id = "<" + identity + "@service-weave.invalid>"
        message = EmailMessage(policy=SMTP)
        message["From"], message["To"] = self.config.sender, recipient
        message["Message-ID"] = message_id
        message["Date"] = format_datetime(datetime.now(timezone.utc))
        self._compose(message, payload)
        wire = message.as_bytes()
        client, data_started, receipt, failure = None, False, None, None
        try:
            try:
                context = self._context_factory()
                if context.check_hostname is not True or context.verify_mode != ssl.CERT_REQUIRED:
                    raise SmtpDeliveryRejected("tls_verification_required")
                client = self._client_factory(self.config, context)
                code, _ = client.ehlo()
                if code != 250:
                    _negative_reply(code, "ehlo")
                if self.config.tls_mode == "starttls":
                    if not client.has_extn("starttls"):
                        raise SmtpDeliveryRejected("starttls_required")
                    code, _ = client.starttls(context=context)
                    if code != 220:
                        _negative_reply(code, "starttls")
                    code, _ = client.ehlo()
                    if code != 250:
                        _negative_reply(code, "ehlo")
                if self.config.username is not None:
                    code, _ = client.login(self.config.username, self.config.password)
                    if code != 235:
                        _negative_reply(code, "authentication")
                code, _ = client.mail(self.config.sender)
                if code != 250:
                    _negative_reply(code, "mail")
                code, _ = client.rcpt(recipient)
                if code not in (250, 251):
                    _negative_reply(code, "recipient")
                self._before_data(key, payload)
                data_started = True
                code, _ = client.data(wire)
                if code != 250:
                    _negative_reply(code, "data")
                # SMTP acceptance, not recipient delivery, inbox read or consent.
                receipt = {"adapter": "smtp-tls", "acceptanceId": message_id,
                           "messageId": message_id, "payloadDigest": content,
                           "accepted": True, "delivered": False, "exactlyOnce": False}
                return receipt
            except SmtpDeliveryFailure:
                raise
            except smtplib.SMTPDataError as error:
                # smtplib.data raises SMTPDataError only when the initial DATA
                # response is not 354, before transmitting the message body.
                try:
                    _negative_reply(error.smtp_code, "data_command")
                except SmtpDeliveryFailure as safe:
                    raise safe from None
            except smtplib.SMTPResponseException as error:
                if data_started:
                    raise SmtpDeliveryUnknown("smtp_data_result_unknown") from None
                try:
                    _negative_reply(error.smtp_code, "submission")
                except SmtpDeliveryFailure as safe:
                    raise safe from None
            except ssl.SSLCertVerificationError:
                if data_started:
                    raise SmtpDeliveryUnknown("smtp_data_result_unknown") from None
                raise SmtpDeliveryRejected("tls_certificate_rejected") from None
            except (OSError, smtplib.SMTPException):
                if data_started:
                    raise SmtpDeliveryUnknown("smtp_data_result_unknown") from None
                raise SmtpDeliveryRetry("smtp_submission_unavailable") from None
            except Exception:
                # Unexpected failures after entering DATA cannot prove that the
                # provider did not accept; never turn them into a safe retry.
                if data_started:
                    raise SmtpDeliveryUnknown("smtp_data_result_unknown") from None
                raise SmtpDeliveryRejected("smtp_transport_configuration_error") from None
        except SmtpDeliveryFailure as error:
            failure = error
            raise
        finally:
            if client is not None:
                try:
                    # Do not send QUIT: its failure must not erase acceptance,
                    # and closing avoids another network roundtrip per claim.
                    client.close()
                except Exception:
                    # Preserve the primary transport outcome while making
                    # resource cleanup failure observable to durable settlement.
                    if receipt is not None:
                        receipt["cleanupFailureCode"] = "smtp_socket_close_failed"
                    elif failure is not None:
                        failure.cleanup_failure_code = "smtp_socket_close_failed"
