"""Test-injected Simulator-local composition for the Phase 2E Stage A gate.

This module deliberately requires an injected signer and HTTPX MockTransport.
It is not used by the normal application entry point and is not a production
activation mechanism.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import math
from threading import BoundedSemaphore, Event, Lock, RLock, current_thread
import time
from typing import Callable, Protocol
from uuid import UUID, uuid4

import httpx
import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI
from pydantic import SecretStr

from gpu_marketplace_simulator.app import create_app
from gpu_marketplace_simulator.admission_executor import BoundedAdmissionExecutor
from gpu_marketplace_simulator.active_result_signing import sign_active_result
from gpu_marketplace_simulator.active_signer import ActiveSignerProvider
from gpu_marketplace_simulator.attempt_cache import Admission, Receipt
from gpu_marketplace_simulator.attempt_cache_adapter import (
    ProducerLifecycle,
    ProducerRegistrationPort,
)
from gpu_marketplace_simulator.callback_client import (
    CallbackAccepted,
    CallbackDeliveryHandle,
    CallbackDeliveryOutcome,
    CallbackDeadlineExceeded,
    CallbackRetryPolicy,
    FrozenCallbackReceipt,
    SimulatorCallbackClient,
)
from gpu_marketplace_simulator.config import Settings
from gpu_marketplace_simulator.deterministic import SimulationInput, simulate
from gpu_marketplace_simulator.dispatch import AttemptAdmissionOutcome, DispatchRequest
from gpu_marketplace_simulator.signed_v1 import (
    SignedResultV1Payload,
    SignerProvider,
    envelope_from_json,
    sign_payload,
)


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _ExecutionRegistration:
    attempt_id: str
    future: Future[object]
    lifecycle: ProducerLifecycle
    receipt_retained: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    wake_worker: Event = field(default_factory=Event)
    execution_allowed: Event = field(default_factory=Event)
    callback_wait_wake: Event = field(default_factory=Event)
    callback_capacity_permit: _CallbackCapacityPermit | None = None
    accepted: bool = False
    capacity_released: bool = False


@dataclass(slots=True, eq=False)
class _CallbackTaskOwner:
    """Cross-thread producer owner linked to a loop-owned callback handle."""

    receipt: FrozenCallbackReceipt
    hard_deadline_at: datetime
    completion: Future[CallbackAccepted | Exception] = field(default_factory=Future)
    cancel_requested: Event = field(default_factory=Event)
    handle: CallbackDeliveryHandle | None = None
    hard_deadline_monotonic: float = 0.0


@dataclass(slots=True)
class _RetainedReplayOwner:
    raw_envelope: bytes
    deadline: datetime
    task: asyncio.Task[CallbackAccepted]
    capacity_permit: _CallbackCapacityPermit | None


@dataclass(slots=True)
class _CallbackCapacityPermit:
    """One cross-thread-safe, exactly-once release of shared callback capacity."""

    semaphore: BoundedSemaphore
    _lock: Lock = field(default_factory=Lock)
    _released: bool = False

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self.semaphore.release()


def _canonical_service_token(value: str) -> bool:
    import base64
    import binascii
    import re

    if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is None:
        return False
    try:
        decoded = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return False
    return len(decoded) == 32 and base64.urlsafe_b64encode(decoded).rstrip(b"=").decode() == value


class _RuntimeCompositionCore(ProducerRegistrationPort):
    """Shared producer and callback ownership machinery."""

    __test__ = False

    def __init__(
        self,
        *,
        dispatch_token: str,
        callback_token: str,
        signer: SignerProvider | None,
        test_public_key: bytes | None,
        key_id: UUID | None,
        callback_transport: httpx.AsyncBaseTransport | None,
        callback_policy: CallbackRetryPolicy,
        clock: Callable[[], datetime] | None = None,
        result_id_factory: Callable[[], UUID] = uuid4,
        before_produce: Callable[[DispatchRequest], None] | None = None,
        before_callback_schedule: Callable[[DispatchRequest], None] | None = None,
        bind_execution_future: Callable[[ProducerLifecycle, Future[object]], None] | None = None,
        on_worker_waiting_gate: Callable[[DispatchRequest], None] | None = None,
        on_bind_failure: Callable[[Future[object], bool], None] | None = None,
        cache_clock: Callable[[], float] | None = None,
        cache_max_entries: int = 64,
        cache_ttl_seconds: float = 30.0,
        producer_concurrency_limit: int = 8,
        admission_workers: int = 4,
        admission_max_outstanding: int = 16,
        worker_count: int = 2,
        max_in_flight: int = 8,
        shutdown_timeout_seconds: float = 2.0,
        active_signer_provider: ActiveSignerProvider | None = None,
        callback_url: str = "http://backend.test/internal/v1/results/callback",
    ) -> None:
        if not _canonical_service_token(dispatch_token):
            raise ValueError("test dispatch token must use canonical 32-byte base64url")
        if not _canonical_service_token(callback_token):
            raise ValueError("test callback token must use canonical 32-byte base64url")
        if dispatch_token == callback_token:
            raise ValueError("dispatch and callback credentials must be distinct")
        if active_signer_provider is None:
            if signer is None or type(test_public_key) is not bytes or len(test_public_key) != 32:
                raise ValueError("an injected signer and 32-byte public key are required")
            if type(key_id) is not UUID or key_id.version != 4:
                raise ValueError("injected key_id must be UUIDv4")
        if type(worker_count) is not int or worker_count < 1:
            raise ValueError("worker_count must be a positive integer")
        if type(max_in_flight) is not int or max_in_flight < worker_count:
            raise ValueError("max_in_flight must be at least worker_count")
        if (
            type(shutdown_timeout_seconds) not in (int, float)
            or not math.isfinite(shutdown_timeout_seconds)
            or shutdown_timeout_seconds <= 0
        ):
            raise ValueError("shutdown_timeout_seconds must be finite and positive")

        self._dispatch_token = dispatch_token
        self._callback_token = callback_token
        self._application_settings: Settings | None = None
        self._signer_proof_executor = None
        self._signer = signer
        self._active_signer_provider = active_signer_provider
        self._public_key = Ed25519PublicKey.from_public_bytes(test_public_key) if test_public_key is not None else None
        self._key_id = key_id
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._new_result_id = result_id_factory
        self._before_produce = before_produce
        self._before_callback_schedule = before_callback_schedule
        self._bind_execution_future = bind_execution_future or (
            lambda lifecycle, future: lifecycle.bind_execution_future(future)
        )
        self._on_worker_waiting_gate = on_worker_waiting_gate
        self._on_bind_failure = on_bind_failure
        self._cache_clock = cache_clock
        self._cache_max_entries = cache_max_entries
        self._cache_ttl_seconds = cache_ttl_seconds
        self._producer_concurrency_limit = producer_concurrency_limit
        self._admission_workers = admission_workers
        self._admission_max_outstanding = admission_max_outstanding
        self._worker_count = worker_count
        self._shutdown_timeout = float(shutdown_timeout_seconds)
        self._callback_policy = callback_policy
        self._callback_client = SimulatorCallbackClient(
            callback_url=callback_url,
            callback_token=SecretStr(callback_token),
            policy=callback_policy,
            transport=callback_transport,
            clock=self._clock,
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._shutdown_started = asyncio.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=worker_count, thread_name_prefix="stage-a-producer"
        )
        self._capacity = BoundedSemaphore(max_in_flight)
        self._callback_capacity = BoundedSemaphore(max_in_flight)
        self._guard = RLock()
        # Every submitted Future owns one capacity permit until its done
        # callback observes actual termination. This set is bounded by
        # max_in_flight and also covers same-ID registrations overlapping TTL.
        self._active_futures: set[Future[object]] = set()
        self._active_registrations: dict[Future[object], _ExecutionRegistration] = {}
        self._futures: dict[str, Future[object]] = {}
        self._attempt_done: dict[str, Event] = {}
        self._lifecycles: dict[str, ProducerLifecycle] = {}
        self._admissions: dict[str, Admission] = {}
        self._registration_count = 0
        self._callback_results: dict[str, CallbackAccepted | Exception] = {}
        self._callback_waiters: set[Event] = set()
        # Original owners hold callback permits reserved before producer work.
        # Values are observed/cancelled only on the callback client's loop.
        self._callback_owners: set[_CallbackTaskOwner] = set()
        self._retained_replays: dict[str, _RetainedReplayOwner] = {}
        self._closed = False
        self._shutdown_drained: bool | None = None
        self._shutdown_cleanup_complete: bool | None = None
        self._shutdown_deadline: float | None = None
        self._shutdown_timed_out = False
        self._shutdown_deadline_handle: asyncio.TimerHandle | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._callback_close_task: asyncio.Task[None] | None = None
        self._callback_closing = False
        self._executor_shutdown = False

    async def startup(self) -> None:
        self._loop = asyncio.get_running_loop()

    async def shutdown(self) -> None:
        self._begin_shutdown()
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(
                self._shutdown_once(), name="stage-a-runtime-shutdown"
            )
        await asyncio.shield(self._shutdown_task)

    async def _shutdown_once(self) -> None:
        self._install_shutdown_deadline()
        with self._guard:
            pending = tuple(self._active_futures)
            deadline = self._shutdown_deadline
        remaining = max(0.0, (deadline or time.monotonic()) - time.monotonic())
        if pending and remaining > 0:
            _, not_done = await asyncio.to_thread(wait, pending, timeout=remaining)
        else:
            not_done = set(pending)

        with self._guard:
            deadline_elapsed = (
                self._shutdown_timed_out
                or deadline is None
                or time.monotonic() >= deadline
            )
        if deadline_elapsed:
            self._shutdown_timed_out = True
            self._wake_callback_waiters()
            self._cancel_queued_producers()
        if self._callback_close_task is None:
            self._start_callback_close()

        if not self._executor_shutdown:
            self._executor_shutdown = True
            self._executor.shutdown(wait=False, cancel_futures=False)

        remaining = max(0.0, (deadline or time.monotonic()) - time.monotonic())
        close_task = self._callback_close_task
        close_finished = False
        if close_task is not None and not close_task.done() and remaining > 0:
            done, _ = await asyncio.wait({close_task}, timeout=remaining)
            close_finished = close_task in done
        elif close_task is not None:
            close_finished = close_task.done()

        cleanup_ok = False
        if close_task is not None and close_finished and not close_task.cancelled():
            try:
                close_task.result()
            except BaseException:
                cleanup_ok = False
            else:
                cleanup_ok = True
        replay_tasks = {
            entry.task for entry in self._retained_replays.values() if not entry.task.done()
        }
        if replay_tasks:
            remaining = max(0.0, (deadline or time.monotonic()) - time.monotonic())
            _, replay_pending = await asyncio.wait(replay_tasks, timeout=remaining)
            if replay_pending:
                cleanup_ok = False
        self._shutdown_cleanup_complete = cleanup_ok
        self._shutdown_drained = not not_done and not deadline_elapsed and cleanup_ok
        if not self._shutdown_drained:
            logger.warning(
                "stage_a_shutdown_incomplete",
                extra={
                    "pending_producers": len(not_done),
                    "callback_cleanup_complete": cleanup_ok,
                },
            )

    def _begin_shutdown(self) -> float:
        with self._guard:
            first_request = self._shutdown_deadline is None
            if self._shutdown_deadline is None:
                self._shutdown_deadline = time.monotonic() + self._shutdown_timeout
            deadline = self._shutdown_deadline
            self._closed = True
            waiters = tuple(self._callback_waiters)
        for waiter in waiters:
            waiter.set()
        if first_request:
            logger.info(
                "stage_a_shutdown_started",
                extra={
                    "monotonic_ns": time.monotonic_ns(),
                    "thread_name": current_thread().name,
                    "shutdown_timeout_seconds": self._shutdown_timeout,
                },
            )
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                if asyncio.get_running_loop() is loop:
                    self._install_shutdown_deadline()
                else:
                    loop.call_soon_threadsafe(self._install_shutdown_deadline)
            except RuntimeError:
                loop.call_soon_threadsafe(self._install_shutdown_deadline)
        return deadline

    def _install_shutdown_deadline(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        self._shutdown_started.set()
        if self._shutdown_deadline_handle is not None:
            return
        with self._guard:
            deadline = self._shutdown_deadline
        if deadline is None:
            return
        delay = max(0.0, deadline - time.monotonic())
        self._shutdown_deadline_handle = loop.call_later(delay, self._shutdown_deadline_reached)

    def _shutdown_deadline_reached(self) -> None:
        self._shutdown_timed_out = True
        logger.warning(
            "stage_a_shutdown_deadline_reached",
            extra={
                "monotonic_ns": time.monotonic_ns(),
                "thread_name": current_thread().name,
            },
        )
        self._wake_callback_waiters()
        self._mark_callback_owners_uncertain_on_shutdown()
        self._cancel_queued_producers()
        self._start_callback_close()

    def _mark_callback_owners_uncertain_on_shutdown(self) -> None:
        """Fence callback outcomes at shutdown expiry; aclose owns cancellation."""
        with self._guard:
            owners = tuple(self._callback_owners)
        for owner in owners:
            owner.cancel_requested.set()
        # The single callback-client aclose owner performs the one actual
        # cancellation pass below; cancelling here as well could deliver a
        # second cancellation into a transport that is draining cooperatively.

    def _cancel_queued_producers(self) -> None:
        with self._guard:
            pending = tuple(
                future
                for future, registration in self._active_registrations.items()
                if registration.accepted
            )
        # Future.cancel() succeeds only before worker execution starts. Its
        # done callback remains the sole owner of capacity release and Option A
        # failure evidence; running work stays owned until actual termination.
        for future in pending:
            future.cancel()

    def _wake_callback_waiters(self) -> None:
        with self._guard:
            waiters = tuple(self._callback_waiters)
        for waiter in waiters:
            waiter.set()

    def _start_callback_close(self) -> None:
        if self._callback_close_task is not None:
            return
        self._callback_closing = True
        current = asyncio.current_task()
        logger.info(
            "stage_a_callback_close_started",
            extra={
                "monotonic_ns": time.monotonic_ns(),
                "thread_name": current_thread().name,
                "asyncio_task_name": current.get_name() if current is not None else None,
            },
        )
        if self._shutdown_deadline_handle is not None:
            self._shutdown_deadline_handle.cancel()
            self._shutdown_deadline_handle = None
        loop = self._loop
        if loop is None or loop.is_closed():
            self._shutdown_cleanup_complete = False
            return
        self._callback_close_task = loop.create_task(
            self._callback_client.aclose(), name="stage-a-callback-client-close"
        )

    async def wait_for_shutdown_start(self) -> None:
        await self._shutdown_started.wait()

    def register(
        self,
        dispatch: DispatchRequest,
        _admission: Admission,
        lifecycle: ProducerLifecycle,
    ) -> bool:
        logger.info("stage_a_registration_enter", extra={"thread_name": current_thread().name})
        if self._loop is None or self._loop.is_closed():
            return False

        wake_worker = Event()
        execution_allowed = Event()
        callback_wait_wake = Event()
        receipt_retained = Event()
        with self._guard:
            # Linearize submit-and-track with _begin_shutdown: every accepted
            # producer is either in the shutdown snapshot or is rejected.
            if self._closed or not self._capacity.acquire(blocking=False):
                return False
            if not self._callback_capacity.acquire(blocking=False):
                self._capacity.release()
                return False
            callback_capacity_permit = _CallbackCapacityPermit(self._callback_capacity)
            try:
                future = self._executor.submit(
                    self._execute, dispatch, _admission, lifecycle,
                    wake_worker, execution_allowed, callback_wait_wake,
                    receipt_retained,
                )
            except BaseException as error:
                callback_capacity_permit.release()
                self._capacity.release()
                if isinstance(error, RuntimeError):
                    return False
                raise
            registration = _ExecutionRegistration(
                attempt_id=dispatch.attempt_id,
                future=future,
                lifecycle=lifecycle,
                receipt_retained=receipt_retained,
                wake_worker=wake_worker,
                execution_allowed=execution_allowed,
                callback_wait_wake=callback_wait_wake,
                callback_capacity_permit=callback_capacity_permit,
            )
            self._active_futures.add(future)
            self._active_registrations[future] = registration
        future.add_done_callback(
            lambda completed, current=registration: self._producer_done(current, completed)
        )

        try:
            self._bind_execution_future(lifecycle, future)
        except Exception:
            cancelled = future.cancel()
            try:
                if self._on_bind_failure is not None:
                    self._on_bind_failure(future, cancelled)
            finally:
                # Wake a worker that had already transitioned to RUNNING, but
                # keep execution permission closed. A failed cancel is not
                # evidence of termination; the Future callback owns release.
                wake_worker.set()
            raise

        attempt_id = dispatch.attempt_id
        logger.info("stage_a_registration_bound", extra={"thread_name": current_thread().name})
        with self._guard:
            if self._closed:
                accepted = False
            else:
                accepted = True
                registration.accepted = True
                self._futures[attempt_id] = future
                self._attempt_done[attempt_id] = registration.done
                self._lifecycles[attempt_id] = lifecycle
                self._admissions[attempt_id] = _admission
                self._registration_count += 1
                execution_allowed.set()
                wake_worker.set()
        if not accepted:
            # Shutdown won the admission race after submit/bind. Keep execution
            # fenced, then let the real Future callback own any permit release.
            future.cancel()
            wake_worker.set()
            return False
        logger.info("stage_a_registration_return", extra={"thread_name": current_thread().name})
        return True

    def _execute(
        self,
        dispatch: DispatchRequest,
        admission: Admission,
        lifecycle: ProducerLifecycle,
        wake_worker: Event,
        execution_allowed: Event,
        callback_wait_wake: Event,
        receipt_retained: Event,
    ) -> object:
        if self._on_worker_waiting_gate is not None:
            self._on_worker_waiting_gate(dispatch)
        wake_worker.wait()
        if not execution_allowed.is_set():
            return None
        if self._before_produce is not None:
            self._before_produce(dispatch)

        simulation_input = SimulationInput(
            job_id=UUID(dispatch.job_id),
            listing_id=UUID(dispatch.listing_id),
            worker_id=UUID(dispatch.worker_id),
            requested_gpu_count=dispatch.gpu_count,
            duration_seconds=dispatch.duration_seconds,
            workload_profile=dispatch.simulation_input.workload_profile,
        )
        simulated = simulate(simulation_input)
        result_id = self._new_result_id()
        finished_at = self._clock().astimezone(timezone.utc).isoformat(timespec="microseconds")
        finished_at = finished_at.replace("+00:00", "Z")
        output = simulated.output
        def make_payload(key_id: UUID) -> SignedResultV1Payload:
            return SignedResultV1Payload(
                schema_version="1",
                result_id=str(result_id),
                job_id=dispatch.job_id,
                attempt_id=dispatch.attempt_id,
                worker_id=dispatch.worker_id,
                listing_id=dispatch.listing_id,
                outcome=output["outcome"],
                failure_reason=output["failure_reason"],
                result_digest=simulated.result_digest,
                finished_at=finished_at,
                key_id=str(key_id),
            )
        if self._active_signer_provider is None:
            assert self._key_id is not None and self._signer is not None and self._public_key is not None
            signed = sign_payload(make_payload(self._key_id), self._signer)
            self._public_key.verify(signed.signature_bytes, signed.signing_message)
        else:
            signed = sign_active_result(
                self._active_signer_provider,
                worker_id=UUID(dispatch.worker_id),
                make_payload=make_payload,
            )

        # This is the one and only outer-envelope serialization. Validation and
        # every callback retry retain these exact immutable bytes.
        raw_envelope = rfc8785.dumps(signed.envelope().model_dump(mode="json"))
        parsed = envelope_from_json(raw_envelope)
        if parsed.envelope.payload != signed.payload:
            raise ValueError("canonical envelope payload differs from the signed payload")
        receipt = Receipt(result_id=result_id, raw_envelope=raw_envelope)
        completion = lifecycle.complete(receipt)
        if (
            not isinstance(completion, AttemptAdmissionOutcome)
            or completion.attempt_id != dispatch.attempt_id
            or completion.state != "FINISHED"
            or completion.producer_registered is not True
            or completion.receipt != receipt
        ):
            # Never publish callback bytes unless this Attempt's cache owner
            # confirms the exact receipt was retained as FINISHED.
            logger.error("stage_a_receipt_completion_not_retained")
            return None
        receipt_retained.set()

        if self._before_callback_schedule is not None:
            self._before_callback_schedule(dispatch)

        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("Stage A event loop closed before callback delivery")
        receipt = FrozenCallbackReceipt(result_id=str(result_id), raw_envelope=raw_envelope)
        hard_deadline_at = datetime.fromisoformat(
            dispatch.hard_deadline_at.replace("Z", "+00:00")
        )
        owner = _CallbackTaskOwner(
            receipt=receipt,
            hard_deadline_at=hard_deadline_at,
            hard_deadline_monotonic=time.monotonic() + max(
                0.0,
                (hard_deadline_at - self._clock().astimezone(timezone.utc)).total_seconds(),
            )
        )
        with self._guard:
            self._callback_owners.add(owner)
        callback_future = asyncio.run_coroutine_threadsafe(
            self._deliver_callback_owned(
                receipt,
                hard_deadline_at=hard_deadline_at,
                owner=owner,
            ),
            loop,
        )
        owner.completion.add_done_callback(lambda _: callback_wait_wake.set())
        with self._guard:
            self._callback_waiters.add(callback_wait_wake)
            shutting_down = self._closed
        if shutting_down:
            callback_wait_wake.set()
        try:
            callback_result = self._await_callback_result(
                owner, callback_wait_wake, hard_deadline_at
            )
        finally:
            with self._guard:
                self._callback_waiters.discard(callback_wait_wake)
                self._callback_owners.discard(owner)
        with self._guard:
            self._callback_results[str(result_id)] = callback_result
        return result_id

    async def _deliver_callback_owned(
        self,
        receipt: FrozenCallbackReceipt,
        *,
        hard_deadline_at: datetime,
        owner: _CallbackTaskOwner,
    ) -> CallbackAccepted:
        if self._callback_closing:
            error = RuntimeError("callback delivery owner is closing")
            self._publish_callback_outcome(owner, error)
            raise error

        try:
            handle = await self._callback_client._register_delivery(
                receipt, hard_deadline_at=hard_deadline_at
            )
        except BaseException as error:
            if isinstance(error, asyncio.CancelledError):
                outcome: CallbackDeliveryOutcome = CallbackDeadlineExceeded(
                    attempts=0,
                    last_failure="cancelled_before_registration",
                    delivery_uncertain=False,
                )
            elif isinstance(error, Exception):
                outcome = error
            else:
                outcome = RuntimeError("Callback registration terminated unexpectedly.")
            self._publish_callback_outcome(owner, outcome)
            raise

        # Registration returns the actual owner only after the callback client's
        # atomic create-or-join section. Link and observe it synchronously on
        # this loop before any further await; a prior worker cancellation request
        # is fenced by the shared handle's idempotent cancellation state.
        owner.handle = handle
        handle.observe(lambda outcome: self._publish_callback_outcome(owner, outcome))
        if owner.cancel_requested.is_set():
            handle.request_cancel()
        return await self._callback_client._await_delivery(handle)

    def _publish_callback_outcome(
        self,
        owner: _CallbackTaskOwner,
        outcome: CallbackDeliveryOutcome,
    ) -> None:
        """Publish exactly one normalized outcome after true delivery termination."""
        if owner.completion.done():
            return
        if isinstance(outcome, CallbackAccepted):
            with self._guard:
                shutdown_deadline = self._shutdown_deadline
            now = time.monotonic()
            hard_expired = now >= owner.hard_deadline_monotonic
            shutdown_expired = shutdown_deadline is not None and now >= shutdown_deadline
            if owner.cancel_requested.is_set() or hard_expired or shutdown_expired:
                outcome = CallbackDeadlineExceeded(
                    attempts=outcome.attempts,
                    last_failure="deadline",
                    delivery_uncertain=True,
                )
        if not owner.completion.done():
            owner.completion.set_result(outcome)

    def _await_callback_result(
        self,
        owner: _CallbackTaskOwner,
        wake: Event,
        hard_deadline_at: datetime,
    ) -> CallbackAccepted | Exception:
        hard_deadline = time.monotonic() + max(
            0.0, (hard_deadline_at - self._clock().astimezone(timezone.utc)).total_seconds()
        )
        while True:
            if owner.completion.done():
                return owner.completion.result(timeout=0)

            wake.clear()
            # Recheck after clearing so a completion signal cannot be lost.
            if owner.completion.done():
                continue
            with self._guard:
                shutdown_deadline = self._shutdown_deadline
            now = time.monotonic()
            deadline = min(
                hard_deadline,
                shutdown_deadline if shutdown_deadline is not None else hard_deadline,
            )
            remaining = deadline - now
            if remaining <= 0:
                owner.cancel_requested.set()
                shutdown_expired = shutdown_deadline is not None and now >= shutdown_deadline
                if not shutdown_expired:
                    loop = self._loop
                    if loop is not None and not loop.is_closed():
                        loop.call_soon_threadsafe(self._cancel_callback_task_on_loop, owner)
                # Keep this producer Future (and its admission permit) alive
                # until the actual loop-owned task supplies terminal evidence.
                return owner.completion.result()
            wake.wait(remaining)

    @staticmethod
    def _cancel_callback_task_on_loop(owner: _CallbackTaskOwner) -> None:
        handle = owner.handle
        if handle is not None:
            handle.request_cancel()

    def _producer_done(
        self,
        registration: _ExecutionRegistration,
        future: Future[object],
    ) -> None:
        cancelled = future.cancelled()
        failure: BaseException | None = None
        if not cancelled:
            try:
                failure = future.exception()
            except BaseException as error:
                failure = error
        successful_without_receipt = (
            registration.accepted
            and not cancelled
            and failure is None
            and not registration.receipt_retained.is_set()
        )
        if successful_without_receipt:
            try:
                registration.lifecycle.fail_after_start()
            except Exception:
                # A successful Future without receipt is an invariant breach;
                # the adapter logs it, and this runtime keeps the owner fenced.
                logger.debug("stage_a_failure_evidence_not_applicable")

        if successful_without_receipt:
            logger.error("stage_a_producer_succeeded_without_retained_receipt")
            # Option A remains fail-closed: retain the bounded capacity permit
            # and producer identity. Do not evict, retry, or fabricate a receipt.
            # No callback owner exists in this branch, so return only its
            # callback reservation while retaining producer admission capacity.
            permit = registration.callback_capacity_permit
            if permit is not None:
                permit.release()
            with self._guard:
                registration.done.set()
            return

        with self._guard:
            if registration.future is future and not registration.capacity_released:
                registration.capacity_released = True
                self._active_futures.discard(future)
                self._active_registrations.pop(future, None)
                self._capacity.release()
            if self._futures.get(registration.attempt_id) is future:
                self._futures.pop(registration.attempt_id, None)
        permit = registration.callback_capacity_permit
        if permit is not None:
            permit.release()
        if registration.accepted and (cancelled or failure is not None):
            try:
                registration.lifecycle.fail_after_start()
            except Exception:
                # Receipt completion may already have succeeded before callback
                # reporting. The original cache state remains authoritative.
                logger.debug("stage_a_failure_evidence_not_applicable")
        with self._guard:
            # Signal only this registration's event, after lifecycle failure
            # evidence is recorded. A same-ID replacement owns a different
            # Event, so stale callbacks cannot wake it.
            registration.done.set()

    def create_app(self) -> FastAPI:
        settings = self._application_settings or Settings(
            manager_dispatch_token=SecretStr(self._dispatch_token),
            callback_token=SecretStr(self._callback_token),
            callback_url="http://backend.test/internal/v1/results/callback",
            dispatch_max_body_bytes=16_384,
            attempt_cache_max_entries=self._cache_max_entries,
            attempt_cache_ttl_seconds=self._cache_ttl_seconds,
            producer_concurrency_limit=self._producer_concurrency_limit,
            admission_executor_workers=self._admission_workers,
            admission_max_outstanding=self._admission_max_outstanding,
            shutdown_drain_timeout_seconds=self._shutdown_timeout,
        )
        app = create_app(
            settings,
            producer_registrar=self,
            runtime_lifecycle=self,
            retained_replay=self._register_retained_replay,
            attempt_cache_clock=self._cache_clock,
            signer_proof_provider=self._active_signer_provider if self._signer_proof_executor else None,
            signer_proof_executor=self._signer_proof_executor,
        )
        admission_executor = app.state.admission_executor
        if admission_executor is not None:
            original_shutdown = admission_executor.shutdown

            async def shutdown_with_shared_deadline(cleanup, *, timeout_seconds):
                deadline = self._begin_shutdown()
                remaining = max(0.0, min(timeout_seconds, deadline - time.monotonic()))
                return await original_shutdown(cleanup, timeout_seconds=remaining)

            admission_executor.shutdown = shutdown_with_shared_deadline
        return app

    def _register_retained_replay(self, dispatch: DispatchRequest, receipt: Receipt) -> bool:
        """On an authenticated retained duplicate, register one bounded replay owner."""
        loop = asyncio.get_running_loop()
        if loop is not self._loop or self._closed or self._callback_closing or not isinstance(receipt, Receipt):
            return False
        deadline = datetime.fromisoformat(dispatch.hard_deadline_at.replace('Z', '+00:00'))
        if self._clock() >= deadline:
            return False
        key = str(receipt.result_id)
        current = self._retained_replays.get(key)
        if current is not None and current.task.done():
            self._retained_replays.pop(key, None)
            current = None
        if current is not None:
            return current.raw_envelope == receipt.raw_envelope and current.deadline == deadline

        # A replay may join an original callback only after its loop-owned
        # delivery task exists. A pre-delivery reservation still blocks this
        # replay, but is not borrowed: its producer Future remains the permit
        # owner until the original callback task reaches terminal evidence.
        owns_capacity = True
        with self._guard:
            original_owners = tuple(
                owner for owner in self._callback_owners
                if owner.receipt.result_id == key
            )
        for owner in original_owners:
            if (
                owner.receipt.raw_envelope != receipt.raw_envelope
                or owner.hard_deadline_at != deadline
            ):
                return False
            if owner.handle is not None and not owner.handle.done():
                owns_capacity = False
                break

        delivery = self._callback_client._in_flight.get(key)
        if delivery is not None and not delivery.task.done():
            if delivery.raw_envelope != receipt.raw_envelope or delivery.deadline != deadline:
                return False
            owns_capacity = False

        frozen = FrozenCallbackReceipt(result_id=key, raw_envelope=receipt.raw_envelope)
        permit: _CallbackCapacityPermit | None = None
        if owns_capacity:
            if not self._callback_capacity.acquire(blocking=False):
                return False
            permit = _CallbackCapacityPermit(self._callback_capacity)

        try:
            task = loop.create_task(
                self._deliver_retained_replay_owned(frozen, deadline, permit)
            )
        except BaseException:
            if permit is not None:
                permit.release()
            raise
        owner = _RetainedReplayOwner(receipt.raw_envelope, deadline, task, permit)
        self._retained_replays[key] = owner

        def finished(done: asyncio.Task) -> None:
            current_owner = self._retained_replays.get(key)
            if current_owner is not None and current_owner.task is done:
                self._retained_replays.pop(key, None)
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning('stage_a_retained_callback_replay_failed')

        task.add_done_callback(finished)
        return True

    async def _deliver_retained_replay_owned(
        self,
        receipt: FrozenCallbackReceipt,
        deadline: datetime,
        permit: _CallbackCapacityPermit | None,
    ) -> CallbackAccepted:
        """Observe actual callback-task termination before releasing its slot."""
        permit_observed = False
        try:
            handle = await self._callback_client._register_delivery(
                receipt, hard_deadline_at=deadline, replay_completed=True
            )
            if permit is not None:
                handle.observe(lambda _outcome, current=permit: current.release())
                permit_observed = True
            return await self._callback_client._await_delivery(handle)
        finally:
            if permit is not None and not permit_observed:
                permit.release()

    @property
    def callback_results(self) -> dict[str, CallbackAccepted | Exception]:
        with self._guard:
            return dict(self._callback_results)

    @property
    def execution_futures(self) -> dict[str, Future[object]]:
        with self._guard:
            return dict(self._futures)

    def wait_for_attempt(self, attempt_id: str, timeout: float = 5.0) -> bool:
        with self._guard:
            event = self._attempt_done.setdefault(attempt_id, Event())
        return event.wait(timeout)

    def lifecycle_for(self, attempt_id: str) -> ProducerLifecycle:
        with self._guard:
            return self._lifecycles[attempt_id]

    def admission_for(self, attempt_id: str) -> Admission:
        with self._guard:
            return self._admissions[attempt_id]

    @property
    def registration_count(self) -> int:
        with self._guard:
            return self._registration_count

    @property
    def shutdown_drained(self) -> bool | None:
        return self._shutdown_drained

    @property
    def shutdown_cleanup_complete(self) -> bool | None:
        task = self._callback_close_task
        if task is None:
            return self._shutdown_cleanup_complete
        if not task.done() or task.cancelled():
            return False
        try:
            task.result()
        except BaseException:
            return False
        return True

    @property
    def callback_close_started(self) -> bool:
        return self._callback_closing

    @property
    def shutdown_timed_out(self) -> bool:
        return self._shutdown_timed_out

    @property
    def active_execution_count(self) -> int:
        with self._guard:
            return len(self._active_futures)

    @property
    def available_execution_capacity(self) -> int:
        # Test-only diagnostic for deterministic lifecycle assertions.
        return self._capacity._value

    @property
    def available_callback_capacity(self) -> int:
        # Includes original callback reservations before signing begins and
        # retained replay owners until the real transport task is terminal.
        return self._callback_capacity._value


class TestOnlyRuntimeComposition(_RuntimeCompositionCore):
    """Compose Stage A behind synthetic credentials and a mock callback."""

    __test__ = False

    def __init__(self, **kwargs: object) -> None:
        if type(kwargs.get("callback_transport")) is not httpx.MockTransport:
            raise ValueError("Stage A callback transport must be an injected HTTPX MockTransport")
        if "callback_url" in kwargs:
            raise ValueError("Stage A callback URL is fixed")
        super().__init__(**kwargs)


class RuntimeComposition(_RuntimeCompositionCore):
    """Explicitly configured runtime with one active signer provider."""

    def __init__(self, *, settings: Settings, provider: ActiveSignerProvider,
                 callback_policy: CallbackRetryPolicy, worker_count: int,
                 max_in_flight: int, proof_workers: int, proof_max_outstanding: int) -> None:
        required = (settings.manager_dispatch_token, settings.callback_token, settings.callback_url,
                    settings.dispatch_max_body_bytes, settings.attempt_cache_max_entries,
                    settings.attempt_cache_ttl_seconds, settings.producer_concurrency_limit,
                    settings.admission_executor_workers, settings.admission_max_outstanding,
                    settings.shutdown_drain_timeout_seconds)
        if any(value is None for value in required) or not callable(getattr(provider, "acquire_active", None)):
            raise ValueError("runtime requires explicit settings and an active signer provider")
        if settings.admission_max_outstanding < settings.admission_executor_workers:
            raise ValueError("admission capacity must cover workers")
        if settings.shutdown_drain_timeout_seconds <= 0:
            raise ValueError("runtime shutdown timeout must be positive")
        if (type(proof_workers) is not int or proof_workers < 1
                or type(proof_max_outstanding) is not int or proof_max_outstanding < proof_workers):
            raise ValueError("invalid signer proof executor capacity")
        super().__init__(
            dispatch_token=settings.manager_dispatch_token.get_secret_value(),
            callback_token=settings.callback_token.get_secret_value(),
            signer=None, test_public_key=None, key_id=None, callback_transport=None,
            callback_policy=callback_policy, active_signer_provider=provider,
            callback_url=settings.callback_url, cache_max_entries=settings.attempt_cache_max_entries,
            cache_ttl_seconds=settings.attempt_cache_ttl_seconds,
            producer_concurrency_limit=settings.producer_concurrency_limit,
            admission_workers=settings.admission_executor_workers,
            admission_max_outstanding=settings.admission_max_outstanding,
            worker_count=worker_count, max_in_flight=max_in_flight,
            shutdown_timeout_seconds=settings.shutdown_drain_timeout_seconds,
        )
        self._application_settings = settings
        self._signer_proof_executor = BoundedAdmissionExecutor(
            workers=proof_workers, max_outstanding=proof_max_outstanding
        )
