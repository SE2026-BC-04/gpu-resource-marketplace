"""Fixture authority for the B-ADMIT native tests. The capability itself is migration ``0026_b_admit_admission``.

``gpu_marketplace.common.admission_capability`` holds the exact SQL the migration installs. This module only holds what
the *deployment* (the manifest pin) and the *G4 activation revision* (cutover marker, abort gate) would replace, as test
devices run by the disposable owner connection. None of it is a production write path.
"""

from __future__ import annotations

from gpu_marketplace.common.admission_capability import ABORT_SIGNATURE, ADMIT_SIGNATURE, OWNER  # noqa: F401


def pin_body(chain: int, contract: bytes, deployment: bytes, bound_topic: bytes) -> str:
    """The deployment's replacement of the inert pin body: the validated manifest's JobEscrow stream and topic."""
    return (
        "CREATE OR REPLACE FUNCTION public.fn_job_escrow_pin() RETURNS TABLE (p_chain bigint, p_contract bytea,"
        " p_deployment bytea, p_bound_topic bytea) LANGUAGE sql STABLE SECURITY INVOKER"
        " SET search_path = pg_catalog, pg_temp AS $pin$ SELECT "
        f"{chain}::bigint, '\\x{contract.hex()}'::bytea, '\\x{deployment.hex()}'::bytea, "
        f"'\\x{bound_topic.hex()}'::bytea $pin$"
    )


def registry_pin_body(chain: int, contract: bytes, deployment: bytes) -> str:
    """The deployment's replacement of the inert registry pin body: the validated manifest's GPURegistry stream."""
    return (
        "CREATE OR REPLACE FUNCTION public.fn_registry_pin() RETURNS TABLE (p_chain bigint, p_contract bytea,"
        " p_deployment bytea) LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $registry$ "
        f"SELECT {chain}::bigint, '\\x{contract.hex()}'::bytea, '\\x{deployment.hex()}'::bytea $registry$"
    )


def freshness_bound_body(interval: str | None) -> str:
    """The owner-controlled approved freshness bound (a test device: no production value exists, ``PENDING_PARAMS``)."""
    literal = "NULL::interval" if interval is None else f"interval '{interval}'"
    return (
        "CREATE OR REPLACE FUNCTION public.fn_registry_freshness_bound() RETURNS interval LANGUAGE sql STABLE"
        " SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $bound$ SELECT " + literal + " $bound$"
    )


def marker_body(value: int | None) -> str:
    """The G4 activation replaces the cutover marker body."""
    literal = "NULL::bigint" if value is None else f"{value}::bigint"
    return (
        "CREATE OR REPLACE FUNCTION public.fn_funded_cutover_seq() RETURNS bigint LANGUAGE sql STABLE"
        " SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $cutover$ SELECT " + literal + " $cutover$"
    )


def gate_body(enabled: bool) -> str:
    """The integration of the abort contract (Q18, Q20) replaces the abort gate body."""
    return (
        "CREATE OR REPLACE FUNCTION public.fn_intent_abort_authorized() RETURNS boolean LANGUAGE sql STABLE"
        " SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $gate$ SELECT "
        + ("true" if enabled else "false")
        + " $gate$"
    )
