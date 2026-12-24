"""Protected Evidence Reader process entrypoint (C-COMPARE, C04A): the THIN composition of the canonical service.

It wires exactly two existing parts and adds no behaviour of its own:

* the canonical ASGI service ``reader_service.create_reader_app`` (subject-bound, authenticated, verdict-only IPC with
  the uniform failure), and
* the bounded provider ``protected_reader_deadline.BoundedReferenceProvider`` (hard deadline, cancellation, bounded
  cleanup, acquisition ledger, concurrency cap).

Decisions fixed here, none of them configurable:

* The provider is ALWAYS built with ``receipt_version=True`` (the evidence-version pair of
  DEC-P3-CCOMPARE-READER-G3-02). There is no parameter, key or environment switch that selects the single-version form,
  and the service is never built with ``allow_single_version_for_tests``: a single-version verdict cannot become an
  eligible answer through this module.
* Everything else is TRUSTED INPUT handed in by the caller as :class:`TrustedReaderInputs`: the reader database
  connection factory (a callable/port, never a literal here), the numeric budget (``reader_config`` keys, no default,
  all PENDING_PARAMS), the dedicated >=256-bit secret and the other tokens it must differ from. This module reads no
  environment, no file, no network; it holds no DSN, no host, no login name, no password and no secret.
* Fail closed. ``build_reader_app`` never raises on bad input: a missing or invalid input gives an app that is NOT READY
  and answers every request with the existing uniform ``503 {"refusal":"CAPABILITY_UNAVAILABLE"}``. ``start_reader_app``
  and ``main`` are the process-start path: they refuse (``ReaderStartRefused``, a closed code) instead of serving.
  Unknown extra configuration keys are refused by ``reader_config.parse_budget`` (``UNKNOWN_VALUE``).

Out of scope here (TV5 owns it under the existing gates): the runtime composition that loads the trusted inputs, secret
provisioning, the reader database login/pool, the private IPC network, TLS, the server process and the Manager client
wiring. This module starts no server, opens no socket and creates no credential, grant or migration.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import NoReturn

from gpu_marketplace.disputes.reader_config import ConfigRefusal, ReaderConfig, parse_reader_config
from gpu_marketplace.disputes.reader_service import ReaderService, create_reader_app
from gpu_marketplace.repositories.protected_reader import ReaderConnectionFactory
from gpu_marketplace.repositories.protected_reader_deadline import BoundedReferenceProvider


class StartRefusal(StrEnum):
    TRUSTED_INPUT_MISSING = "TRUSTED_INPUT_MISSING"
    TRUSTED_INPUT_INVALID = "TRUSTED_INPUT_INVALID"
    CONNECTION_FACTORY_INVALID = "CONNECTION_FACTORY_INVALID"
    CONFIG_REFUSED = "CONFIG_REFUSED"


class ReaderStartRefused(Exception):
    """The reader process does not start. Carries a closed code and the config refusal code, never a value."""

    def __init__(self, code: StartRefusal, config: ConfigRefusal | None = None) -> None:
        super().__init__(code.value)
        self.code = code
        self.config = config

    def __reduce__(self) -> NoReturn:
        raise TypeError("ReaderStartRefused is not serialized")


@dataclass(frozen=True, slots=True)
class TrustedReaderInputs:
    """What the trusted composition supplies. No field has a default; nothing is shown by ``repr``."""

    connect: ReaderConnectionFactory = field(repr=False)
    budget_values: object = field(repr=False)
    secret: object = field(repr=False)
    other_secrets: Sequence[object] = field(repr=False)

    def __repr__(self) -> str:
        return "TrustedReaderInputs()"

    def __reduce__(self) -> NoReturn:
        raise TypeError("TrustedReaderInputs holds a connection capability and a secret and cannot be serialized")


TrustedInputLoader = Callable[[], TrustedReaderInputs]


def _prepare(inputs: object) -> tuple[ReaderConfig | None, StartRefusal | None, ConfigRefusal | None]:
    if inputs is None:
        return None, StartRefusal.TRUSTED_INPUT_MISSING, None
    if type(inputs) is not TrustedReaderInputs:
        return None, StartRefusal.TRUSTED_INPUT_INVALID, None
    if not callable(inputs.connect):
        return None, StartRefusal.CONNECTION_FACTORY_INVALID, None
    others = inputs.other_secrets
    if type(others) not in (tuple, list):
        return None, StartRefusal.TRUSTED_INPUT_INVALID, None
    config = parse_reader_config(inputs.budget_values, secret=inputs.secret, other_secrets=tuple(others))
    if type(config) is ConfigRefusal:
        return None, StartRefusal.CONFIG_REFUSED, config
    return config, None, None


def build_reader_app(inputs: object) -> ReaderService:
    """The reader ASGI app. Never raises on bad input: it is then not ready and answers the uniform failure.

    The provider is built with ``receipt_version=True`` only; it is constructed after the configuration is valid, so a
    refused configuration builds no provider and touches no connection factory.
    """
    config, _, config_refusal = _prepare(inputs)
    if config is None:
        return create_reader_app(None, config_refusal or ConfigRefusal.MISSING_VALUE)
    provider = BoundedReferenceProvider(inputs.connect, config.budget, receipt_version=True)  # type: ignore[union-attr]
    return create_reader_app(provider, config)


def start_reader_app(load_trusted: TrustedInputLoader | None) -> ReaderService:
    """Process-start path: the app, or ``ReaderStartRefused``. A missing loader, a failing loader or any invalid trusted
    input refuses to start; there is no default configuration to fall back to."""
    if not callable(load_trusted):
        raise ReaderStartRefused(StartRefusal.TRUSTED_INPUT_MISSING)
    try:
        inputs = load_trusted()
    except Exception:  # noqa: BLE001 - what the loader raised can carry a path or a value: keep nothing of it
        raise ReaderStartRefused(StartRefusal.TRUSTED_INPUT_MISSING) from None
    config, refusal, config_refusal = _prepare(inputs)
    if config is None:
        raise ReaderStartRefused(refusal or StartRefusal.TRUSTED_INPUT_INVALID, config_refusal)
    return build_reader_app(inputs)


def main(load_trusted: TrustedInputLoader | None = None) -> ReaderService:
    """ASGI factory for the serving process (TV5 composition supplies ``load_trusted``). Without trusted input it
    refuses to start. It serves nothing itself."""
    return start_reader_app(load_trusted)


__all__ = [
    "ReaderStartRefused",
    "StartRefusal",
    "TrustedInputLoader",
    "TrustedReaderInputs",
    "build_reader_app",
    "main",
    "start_reader_app",
]
