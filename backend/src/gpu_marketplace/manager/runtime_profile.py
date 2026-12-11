"""Explicit disposable Manager assembly inputs, with no production defaults.

This Manager-local projection does not change the shared parameter manifest.
Credentials are supplied separately, and validation never connects to a DB or
starts a runner. The entrypoint must independently authorize disposable use.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url

from gpu_marketplace.common.rollout_readiness import ProbeBudgets, create_probe_engine
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.config import ManagerPhase2Config, validate_manager_phase2_config
from gpu_marketplace.manager.resource_admission import (
    PHASE2_MANAGER_RESOURCE_LANES, ManagerResourceAdmission,
    ManagerResourceBudget, ManagerResourceLane, ManagerResourceVector,
)


class ManagerRuntimeProfileError(ValueError):
    """Value-free failure; profile contents and credentials are never rendered."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"Invalid explicit Manager TEST_PROFILE at {path}")


_SECTIONS = {
    'database': {'pool_size': 'positive_int', 'max_overflow': 'nonnegative_int',
        'pool_timeout_seconds': 'positive_number', 'connect_timeout_seconds': 'positive_int',
        'lock_timeout_ms': 'positive_int', 'statement_timeout_ms': 'positive_int'},
    'purge_database': {'pool_size': 'positive_int', 'max_overflow': 'nonnegative_int',
        'pool_timeout_seconds': 'positive_number', 'connect_timeout_seconds': 'positive_int',
        'lock_timeout_ms': 'positive_int', 'statement_timeout_ms': 'positive_int'},
    'retention_purge': {'scan_bound': 'positive_int', 'max_per_cycle': 'positive_int'},
    'readiness': {name: 'positive_int' for name in ('connect_timeout_seconds', 'pool_timeout_seconds',
        'lock_timeout_ms', 'statement_timeout_ms')},
    'observation': {'candidate_seconds': 'positive_number', 'deadline_seconds': 'positive_number'},
    'signer': {'proof_ttl_seconds': 'positive_number', 'nonce_lifetime_seconds': 'positive_number',
        'http_timeout_seconds': 'positive_number', 'max_response_bytes': 'positive_int',
        'retry_spacing_seconds': 'positive_number'},
    'scheduler': {'max_listings': 'positive_int', 'initial_scan_immediately': 'bool',
        'scan_interval_seconds': 'positive_number'},
    'outbox': {'owner': 'text', 'lease_seconds': 'positive_number', 'scan_limit': 'positive_int',
        'scan_budget_seconds': 'positive_number',
        'base_url': 'origin', 'max_request_bytes': 'positive_int', 'max_response_bytes': 'positive_int'},
    'repair': {'max_jobs': 'positive_int', 'max_repairs': 'positive_int', 'max_pending': 'positive_int',
        'lease_seconds': 'positive_number',
        'repair_budget': 'positive_int', 'backoff_seconds': 'positive_number'},
    'finalization': {name: 'positive_int' for name in ('max_bytes', 'max_depth', 'candidate_scan_bound',
        'due_scan_bound', 'acknowledgement_capacity', 'acknowledgement_max_attempts')},
}
_VECTOR_FIELDS = {'executor_slots', 'database_connections', 'outstanding_operations'}


def _shape(value: object, keys: set[str], path: str) -> Mapping:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ManagerRuntimeProfileError(path)
    return value


def _value(value: object, kind: str, path: str):
    valid = False
    if kind in {'positive_int', 'nonnegative_int'}:
        valid = type(value) is int and value >= (0 if kind == 'nonnegative_int' else 1)
    elif kind == 'positive_number':
        try:
            valid = type(value) in {int, float} and math.isfinite(value) and value > 0
        except OverflowError:
            valid = False
    elif kind == 'bool':
        valid = type(value) is bool
    elif kind in {'text', 'origin'}:
        valid = type(value) is str and bool(value.strip())
        if valid and kind == 'origin':
            try:
                parsed = urlsplit(value)
                valid = (parsed.scheme in {'http', 'https'} and bool(parsed.hostname)
                    and parsed.username is None and parsed.password is None
                    and parsed.path in {'', '/'} and not parsed.query and not parsed.fragment
                    and (parsed.port is None or 1 <= parsed.port <= 65535))
            except ValueError:
                valid = False
    if not valid:
        raise ManagerRuntimeProfileError(path)
    return value


def _section(values: object, schema: Mapping[str, str], path: str):
    source = _shape(values, set(schema), path)
    return MappingProxyType({key: _value(source[key], kind, f'{path}.{key}') for key, kind in schema.items()})


@dataclass(frozen=True, slots=True)
class ManagerRuntimeProfile:
    profile: str
    migration_directory: str
    resource_budget: ManagerResourceBudget
    executors: Mapping
    database: Mapping
    purge_database: Mapping
    retention_purge: Mapping
    readiness: Mapping
    observation: Mapping
    signer: Mapping
    scheduler: Mapping
    outbox: Mapping
    repair: Mapping
    finalization: Mapping


def validate_runtime_profile(values: object) -> ManagerRuntimeProfile:
    source = _shape(values, {'profile', 'migration_directory', 'resource_budget', 'executors', *_SECTIONS}, 'profile')
    if source['profile'] != 'TEST_PROFILE':
        raise ManagerRuntimeProfileError('profile')
    migration_directory = _value(source['migration_directory'], 'text', 'migration_directory')
    sections = {name: _section(source[name], schema, name) for name, schema in _SECTIONS.items()}
    pools = _shape(source['executors'], {'general', 'candidate', 'deadline'}, 'executors')
    executors = MappingProxyType({name: _section(pool,
        {'max_workers': 'positive_int', 'max_pending': 'nonnegative_int'}, f'executors.{name}')
        for name, pool in pools.items()})
    raw_budget = _shape(source['resource_budget'], {'capacity', 'reservations'}, 'resource_budget')
    raw_reservations = _shape(raw_budget['reservations'], {lane.value for lane in PHASE2_MANAGER_RESOURCE_LANES}, 'resource_budget.reservations')
    capacity = ManagerResourceVector(**_section(raw_budget['capacity'], {name: 'positive_int' for name in _VECTOR_FIELDS}, 'resource_budget.capacity'))
    reservations = {lane: ManagerResourceVector(**_section(raw_reservations[lane.value],
        {name: 'positive_int' for name in _VECTOR_FIELDS}, f'resource_budget.reservations.{lane.value}'))
        for lane in PHASE2_MANAGER_RESOURCE_LANES}
    invalid_budget = False
    try:
        budget = ManagerResourceBudget(capacity, reservations)
        ProbeBudgets(**sections['readiness'])
    except (TypeError, ValueError):
        invalid_budget = True
    if invalid_budget:
        raise ManagerRuntimeProfileError('resource_budget')
    physical = sum(pool['max_workers'] + pool['max_pending'] for pool in executors.values())
    if capacity.executor_slots > physical:
        raise ManagerRuntimeProfileError('resource_budget.capacity.executor_slots')
    if capacity.database_connections > (
        sections['database']['pool_size'] + sections['database']['max_overflow']
        + sections['purge_database']['pool_size'] + sections['purge_database']['max_overflow']
    ):
        raise ManagerRuntimeProfileError('resource_budget.capacity.database_connections')
    if sections['retention_purge']['max_per_cycle'] > sections['retention_purge']['scan_bound']:
        raise ManagerRuntimeProfileError('retention_purge.max_per_cycle')
    for group, lanes in (
        ('general', (ManagerResourceLane.SCHEDULER, ManagerResourceLane.OUTBOX)),
        ('candidate', (ManagerResourceLane.FINALIZATION_CANDIDATE,)),
        ('deadline', (ManagerResourceLane.FINALIZATION_DEADLINE,)),
    ):
        pool = executors[group]
        if (any(reservations[lane].executor_slots > pool['max_workers'] for lane in lanes)
            or sum(reservations[lane].executor_slots for lane in lanes) > pool['max_workers'] + pool['max_pending']):
            raise ManagerRuntimeProfileError(f'executors.{group}')
    for section in ('database', 'purge_database', 'readiness'):
        if sections[section]['lock_timeout_ms'] >= sections[section]['statement_timeout_ms']:
            raise ManagerRuntimeProfileError(f'{section}.lock_timeout_ms')
    return ManagerRuntimeProfile('TEST_PROFILE', migration_directory, budget, executors, **sections)


def _unique_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError('duplicate field')
        values[key] = value
    return values


def load_runtime_profile(path: str | Path) -> ManagerRuntimeProfile:
    """Read one bounded JSON file, rejecting duplicates and redacting errors."""
    failed = False
    try:
        with Path(path).open('rb') as source:
            payload = source.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024:
            raise ValueError('profile file too large')
        values = json.loads(payload, object_pairs_hook=_unique_object)
    except (OSError, ValueError, UnicodeError, RecursionError):
        failed = True
    if failed:
        raise ManagerRuntimeProfileError('file')
    return validate_runtime_profile(values)


@dataclass(frozen=True, slots=True)
class ManagerRuntimeResources:
    profile: ManagerRuntimeProfile
    runtime_engine: Engine
    probe_engine: Engine
    purge_engine: Engine
    admission: ManagerResourceAdmission
    migration_script: ScriptDirectory
    probe_budgets: ProbeBudgets
    config: ManagerPhase2Config

    async def close_unstarted(self) -> None:
        """Release assembly resources only before any operation is accepted.

        After assembly, use the existing composition lifecycle: this method
        cannot substitute for worker/DB/outcome/owner/registry proof.
        """
        if self.admission.snapshot().accepted_operations:
            raise RuntimeError('started resources require the Manager ownership lifecycle')
        self.admission.close_admission()
        await self.admission.drain()
        for executor in self.admission.executors:
            await executor.shutdown()
        disposal_failed = False
        for engine in (self.purge_engine, self.probe_engine, self.runtime_engine):
            try:
                engine.dispose()
            except Exception:
                disposal_failed = True
        if disposal_failed:
            raise RuntimeError('Empty assembly Engine disposal failed')


async def build_runtime_resources(
    profile: ManagerRuntimeProfile,
    *,
    database_url: str,
    purge_database_url: str,
    dispatch_token: str,
) -> ManagerRuntimeResources:
    """Construct empty, real resources; never start work or choose parameters."""
    if type(profile) is not ManagerRuntimeProfile:
        raise ManagerRuntimeProfileError('profile')
    invalid = False
    try:
        config = validate_manager_phase2_config({'database_url': database_url, 'dispatch_token': dispatch_token})
        manager_url = make_url(config.database_url.get_secret_value())
        purge_url = make_url(purge_database_url)
        if (
            manager_url.drivername != 'postgresql+psycopg'
            or purge_url.drivername != manager_url.drivername
            or purge_url.username != 'gpm_purge_app'
            or not purge_url.password
            or purge_url.query != manager_url.query
            or (purge_url.host, purge_url.port, purge_url.database)
            != (manager_url.host, manager_url.port, manager_url.database)
            or purge_url.username == manager_url.username
        ):
            raise ValueError('purge database must be the same PostgreSQL target under gpm_purge_app')
        script = ScriptDirectory(profile.migration_directory)
    except Exception:
        invalid = True
    if invalid:
        raise ManagerRuntimeProfileError('assembly_inputs')
    engines = []
    executors = []
    construction_failure = None
    try:
        db = profile.database
        runtime = create_engine(config.database_url.get_secret_value(),
            pool_size=db['pool_size'], max_overflow=db['max_overflow'], pool_timeout=db['pool_timeout_seconds'],
            pool_pre_ping=True, connect_args={'connect_timeout': db['connect_timeout_seconds']})
        engines.append(runtime)
        budgets = ProbeBudgets(**profile.readiness)
        probe = create_probe_engine(config.database_url.get_secret_value(), budgets)
        engines.append(probe)
        purge = profile.purge_database
        purge_engine = create_engine(
            purge_url,
            pool_size=purge['pool_size'],
            max_overflow=purge['max_overflow'],
            pool_timeout=purge['pool_timeout_seconds'],
            pool_pre_ping=True,
            connect_args={'connect_timeout': purge['connect_timeout_seconds']},
        )
        engines.append(purge_engine)
        pools = {}
        for name, limits in profile.executors.items():
            pool = BoundedExecutor(**limits, thread_name_prefix=f'manager-{name}')
            pools[name] = pool
            executors.append(pool)
        admission = ManagerResourceAdmission(profile.resource_budget, lane_executors={
            ManagerResourceLane.SCHEDULER: pools['general'], ManagerResourceLane.OUTBOX: pools['general'],
            ManagerResourceLane.FINALIZATION_CANDIDATE: pools['candidate'],
            ManagerResourceLane.FINALIZATION_DEADLINE: pools['deadline'],
        })
        return ManagerRuntimeResources(
            profile, runtime, probe, purge_engine, admission, script, budgets, config
        )
    except BaseException as failure:
        construction_failure = failure
        cleanup_failures = []
        for executor in executors:
            try:
                await executor.shutdown()
            except BaseException as cleanup_error:
                cleanup_failures.append(type(cleanup_error).__name__)
        for engine in reversed(engines):
            try:
                engine.dispose()
            except BaseException as cleanup_error:
                cleanup_failures.append(type(cleanup_error).__name__)
        if not isinstance(failure, Exception):
            for error_type in cleanup_failures:
                failure.add_note(f'Empty assembly cleanup also failed ({error_type})')
            raise
    if construction_failure is not None:
        raise ManagerRuntimeProfileError('resources')
