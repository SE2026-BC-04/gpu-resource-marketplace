"""Inert API payload for deployment-validated listing cap composition.

Authorization evidence is a separate dependency supplied by a trusted authority.
Neither this data class nor offline manifest validation confers authorization.
"""
from dataclasses import dataclass
from gpu_marketplace.common.a_rpc_manifest import ManifestValidationResult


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
