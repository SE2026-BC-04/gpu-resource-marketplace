"""Neutral, immutable cleanup attestations for a single managed UoW.

The trusted UoW boundary publishes this report before port translation.  It
contains no Session, driver, diagnostic text, or business outcome.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class CleanupDisposition(str, Enum):
    CLEAN = "clean"
    INVALIDATED = "invalidated"
    UNRESOLVED = "unresolved"
    NO_OWNERSHIP_ACQUIRED = "no_ownership_acquired"


class CleanupEvidence(str, Enum):
    SESSION_CLOSED = "session_closed"
    CHECKOUT_ENDED = "checkout_ended"
    PHYSICAL_DISCARD = "physical_discard"
    NO_ACQUISITION = "no_acquisition"


@dataclass(frozen=True, slots=True)
class UowCleanupReport:
    disposition: CleanupDisposition
    evidence: frozenset[CleanupEvidence]

    def __post_init__(self) -> None:
        if not isinstance(self.disposition, CleanupDisposition):
            raise TypeError("invalid cleanup disposition")
        if not isinstance(self.evidence, frozenset) or any(
            not isinstance(item, CleanupEvidence) for item in self.evidence
        ):
            raise TypeError("cleanup evidence must be a frozenset of CleanupEvidence")
        required = {
            CleanupDisposition.CLEAN: frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
            CleanupDisposition.INVALIDATED: frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED, CleanupEvidence.PHYSICAL_DISCARD}),
            CleanupDisposition.NO_OWNERSHIP_ACQUIRED: frozenset({CleanupEvidence.NO_ACQUISITION}),
            CleanupDisposition.UNRESOLVED: frozenset(),
        }
        if not required[self.disposition].issubset(self.evidence):
            raise ValueError("insufficient cleanup evidence")
        if self.disposition is CleanupDisposition.UNRESOLVED:
            if CleanupEvidence.NO_ACQUISITION in self.evidence:
                raise ValueError("contradictory cleanup evidence")
        elif self.evidence != required[self.disposition]:
            raise ValueError("contradictory cleanup evidence")


class UowCleanupReportSink(Protocol):
    """Owner-bound report capability passed only to the trusted UoW."""

    def __call__(self, report: UowCleanupReport, /) -> None: ...
