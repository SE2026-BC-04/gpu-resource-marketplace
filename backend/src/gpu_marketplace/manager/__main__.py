import asyncio
import logging
import os
from datetime import timedelta
import signal

from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.database import create_engine, database_is_ready
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.manager.composition import (
    AdmissionManagerLifecycle,
    AdmissionManagerComposition,
    ManagerRuntimeComposition,
    build_engine_bound_manager,
)
from gpu_marketplace.manager.service import run_manager

logger = logging.getLogger(__name__)


async def run(
    *,
    composition: ManagerRuntimeComposition | AdmissionManagerComposition | None = None,
    engine=None,
) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    if engine is None:
        engine = create_engine(settings.database_url)
    primary_error: BaseException | None = None
    try:
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if signum is not None:
                try:
                    loop.add_signal_handler(signum, stop_event.set)
                except (NotImplementedError, RuntimeError):
                    # Windows' event loop may not support SIGTERM handlers.
                    if signum == signal.SIGINT:
                        signal.signal(
                            signum,
                            lambda *_: loop.call_soon_threadsafe(stop_event.set),
                        )
        await run_manager(
            settings=settings,
            database_probe=(
                None if isinstance(composition, AdmissionManagerComposition)
                else (lambda: database_is_ready(engine))
            ),
            stop_event=stop_event,
            composition=composition,
        )
    except BaseException as error:
        primary_error = error
        raise
    finally:
        # An executor becoming idle does not prove that its DB Session closed.
        # Only the canonical admission lifecycle, backed by operation-bound
        # cleanup reports and all independent barriers, can authorize disposal.
        # The merged reporter only attests cleanup when a real UoW publishes its
        # operation-bound report; missing evidence and arbitrary truthy callables
        # leave the Engine owned.
        lifecycle = composition.resource_lifecycle if composition is not None else None
        if composition is None:
            safe_to_dispose = True  # no injected owner and no probe was started
        elif type(lifecycle) is AdmissionManagerLifecycle:
            check = getattr(lifecycle, "engine_disposal_is_safe", None)
            try:
                safe_to_dispose = callable(check) and check() is True
            except Exception:
                safe_to_dispose = False
        else:
            # An arbitrary injected callable or legacy test lifecycle cannot
            # attest DB ownership resolution by returning a truthy value.
            safe_to_dispose = False
        if safe_to_dispose:
            engines = []
            for owned_engine in (
                engine,
                getattr(composition, "probe_engine", None),
                getattr(composition, "purge_engine", None),
                getattr(composition, "indexer_engine", None),
            ):
                if owned_engine is not None and all(owned_engine is not item for item in engines):
                    engines.append(owned_engine)
            disposal_failure = None
            for owned_engine in engines:
                try:
                    owned_engine.dispose()
                except BaseException as disposal_error:
                    if disposal_failure is None:
                        disposal_failure = disposal_error
            if disposal_failure is not None:
                if primary_error is None:
                    raise disposal_failure
                primary_error.add_note(
                    "Engine disposal also failed "
                    f"({type(disposal_failure).__name__}); the primary Manager error is preserved."
                )
        else:
            logger.error("manager_engine_disposal_blocked_unresolved_ownership")


async def run_engine_bound(*, runtime_engine, composition_inputs):
    """Start from explicit resources; caller retains them if assembly fails.

    Ownership transfers to ``run`` only once the composition is constructed.
    No environment profile or production parameter is selected here.
    """
    composition = build_engine_bound_manager(
        runtime_engine=runtime_engine, **composition_inputs
    )
    await run(composition=composition, engine=runtime_engine)


class ManagerRuntimeOutcomeObserver:
    """Concrete redacted completion observation, without a business ledger.

    Scheduler, Finalization and D-19 retain their own canonical reconciliation
    paths. Normal Outbox unknown settlement recovers through its persisted
    lease, as specified by OutboxDelivery, never through a write retry here.
    """

    def __init__(self, admission):
        self.admission = admission

    def receive(self, completion):
        from gpu_marketplace.manager.resource_admission import ManagerResourceCompletion
        if type(completion) is not ManagerResourceCompletion:
            raise TypeError("invalid Manager operation completion")
        outcome = completion.outcome
        if outcome.error is not None and hasattr(outcome.error, "outbox_outcome"):
            # The UoW report can be CLEAN while business consumption failed.
            # Retain the exact completion in admission's existing bounded
            # unresolved map; observation/logging is not completed delivery.
            from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
            raise ManagerResourceOutcomeDeliveryError(unresolved_completions=(completion,))
        logger.info("manager_operation_observed", extra={
            "operation_id": completion.operation.operation_id,
            "lane": completion.operation.lane.value,
            "outcome_type": type(outcome.error if outcome.error is not None else outcome.value).__name__,
        })

    def consume_settlement(self, outcome):
        from gpu_marketplace.repositories.outbox_delivery import (
            FencedUpdated, StaleClaimNoop, SettlementRolledBack, CommitOutcomeUnknown,
        )
        if type(outcome) not in {FencedUpdated, StaleClaimNoop, SettlementRolledBack, CommitOutcomeUnknown}:
            raise TypeError("unrecognized normal Outbox settlement outcome")
        event = ("manager_outbox_unknown_settlement_lease_recovery"
                 if type(outcome) is CommitOutcomeUnknown else "manager_outbox_settlement_observed")
        logger.info(event, extra={"outcome_type": type(outcome).__name__})

    async def drain(self):
        from gpu_marketplace.manager.resource_admission import (
            ManagerResourceOutcomeDeliveryError, ManagerResourceOwnershipError,
        )
        await self.admission.wait_for_workers_idle()
        snapshot = self.admission.snapshot()
        if not snapshot.outcome_delivery_complete:
            raise ManagerResourceOutcomeDeliveryError(
                snapshot.unresolved_operations,
                unresolved_completions=self.admission.unresolved_outcome_completions(),
            )
        if not snapshot.db_ownership_complete:
            raise ManagerResourceOwnershipError(snapshot.unresolved_db_ownership)


def assemble_runtime_composition(resources, *, local_demo_realtime_rental: bool = False):
    """Project explicit disposable inputs onto the existing real builders."""
    from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
    profile = resources.profile
    observer = ManagerRuntimeOutcomeObserver(resources.admission)
    scheduler = dict(profile.scheduler)
    if local_demo_realtime_rental:
        scheduler['local_demo_realtime_rental'] = True
    # Only a typed whole-UoW dependency failure is retryable here. Allocation
    # unknown COMMIT has its separate identity-bound reconciliation owner.
    scheduler['is_transient_failure'] = lambda error: type(error) is DependencyUnavailable
    outbox = dict(profile.outbox)
    outbox['lease'] = timedelta(seconds=outbox.pop('lease_seconds'))
    outbox.update(config=resources.config, consume=observer.consume_settlement)
    repair = profile.repair
    outbox['repair_inputs'] = {
        'lease': timedelta(seconds=repair['lease_seconds']),
        'repair_budget': repair['repair_budget'], 'max_jobs': repair['max_jobs'],
        'max_repairs_per_cycle': repair['max_repairs'], 'max_pending': repair['max_pending'],
        'repair_backoff': timedelta(seconds=repair['backoff_seconds']),
    }
    return build_engine_bound_manager(
        runtime_engine=resources.runtime_engine, probe_engine=resources.probe_engine,
        admission=resources.admission, migration_script=resources.migration_script,
        probe_budgets=resources.probe_budgets, outcome_owner_drain=observer.drain,
        on_outcome=observer.receive,
        candidate_observation_seconds=profile.observation['candidate_seconds'],
        deadline_observation_seconds=profile.observation['deadline_seconds'],
        phase3_runner_factories=None,
        phase3_drain_budget_seconds=None,
        phase3_drain_deadline_waiter=None,
        lock_timeout_ms=profile.database['lock_timeout_ms'],
        statement_timeout_ms=profile.database['statement_timeout_ms'],
        purge_engine=resources.purge_engine,
        purge_lock_timeout_ms=profile.purge_database['lock_timeout_ms'],
        purge_statement_timeout_ms=profile.purge_database['statement_timeout_ms'],
        purge_scan_bound=profile.retention_purge['scan_bound'],
        purge_max_per_cycle=profile.retention_purge['max_per_cycle'],
        signer_inputs=profile.signer, scheduler_inputs=scheduler,
        outbox_inputs=outbox, finalization_inputs=profile.finalization,
    )


async def main():
    """Default module entrypoint; only an explicit disposable profile can mount.

    Missing configuration preserves the existing fail-closed dependency gate.
    Production parameter approval is independent and is not inferred here.
    """
    from gpu_marketplace.manager.runtime_profile import (
        ManagerRuntimeProfileError, load_runtime_profile, build_runtime_resources,
    )
    path = os.environ.get('GPU_MARKETPLACE_MANAGER_RUNTIME_PROFILE')
    if path is None:
        await run()
        return
    if os.environ.get('GPU_MARKETPLACE_MANAGER_DISPOSABLE_TEST_PROFILE') != '1':
        raise ManagerRuntimeProfileError('disposable_authorization')
    profile = load_runtime_profile(path)
    settings = Settings()
    token = os.environ.get('GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN')
    resources = await build_runtime_resources(
        profile,
        database_url=settings.database_url,
        purge_database_url=os.environ.get('GPU_MARKETPLACE_PURGE_DATABASE_URL'),
        dispatch_token=token,
    )
    try:
        composition = assemble_runtime_composition(
            resources,
            local_demo_realtime_rental=os.environ.get('GPU_MARKETPLACE_MANAGER_LOCAL_DEMO_REALTIME_RENTAL') == '1',
        )
    except BaseException as primary:
        try:
            await resources.close_unstarted()
        except BaseException as cleanup_error:
            primary.add_note(f'Unstarted Manager assembly cleanup failed ({type(cleanup_error).__name__}).')
        raise
    await run(composition=composition, engine=resources.runtime_engine)


if __name__ == "__main__":
    asyncio.run(main())
