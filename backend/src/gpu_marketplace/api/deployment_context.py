"""Inert API payload for deployment-validated listing cap composition.

Authorization evidence is a separate dependency supplied by a trusted authority.
Neither this data class nor offline manifest validation confers authorization.
"""
from dataclasses import dataclass
import hashlib
import hmac
import re

import rfc8785

from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import ManifestValidationResult, ReadinessDisposition


@dataclass(frozen=True, slots=True)
class FundedPriceAuthorization:
    deployment_id: str
    manifest_sha256: str
    purpose: str


@dataclass(frozen=True, slots=True)
class ValidatedDeploymentContext:
    validation: ManifestValidationResult
    funded_token_cap_base_units: str
    deployment_id: str
    manifest_sha256: str
    authorization: FundedPriceAuthorization


def validated_funded_cap(context: ValidatedDeploymentContext | None) -> str | None:
    if type(context) is not ValidatedDeploymentContext:
        return None
    if type(context.validation) is not ManifestValidationResult:
        return None
    if type(context.validation.readiness) is not ReadinessDisposition:
        return None
    authorization = context.authorization
    if type(authorization) is not FundedPriceAuthorization:
        return None
    if any(type(value) is not str for value in (
        context.deployment_id, context.manifest_sha256,
        authorization.deployment_id, authorization.manifest_sha256,
    )):
        return None
    if any(re.fullmatch(r"[0-9a-f]{64}", digest) is None for digest in (
        context.manifest_sha256, authorization.manifest_sha256,
    )):
        return None
    manifest = context.validation.manifest
    try:
        cap = manifest["config"]["token"]["supplyCapBaseUnits"]
        deployment_id = manifest["deploymentId"]
        digest = hashlib.sha256(rfc8785.dumps(_thaw(manifest))).hexdigest()
    except (KeyError, TypeError, ValueError):
        return None
    if type(deployment_id) is not str:
        return None
    if (
        context.validation.readiness is ReadinessDisposition.NEVER_READY
        or authorization.purpose != "funded-listing-price-cap"
        or cap != context.funded_token_cap_base_units
        or deployment_id.lower() != context.deployment_id.lower()
        or not hmac.compare_digest(digest, context.manifest_sha256)
        or authorization.deployment_id.lower() != deployment_id.lower()
        or not hmac.compare_digest(digest, authorization.manifest_sha256)
    ):
        return None
    return cap
