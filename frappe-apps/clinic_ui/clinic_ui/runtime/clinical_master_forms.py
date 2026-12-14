"""Outcome categories for the dedicated clinical master writes."""


class ClinicalMasterStaleVersion(Exception):
    """The requested practitioner version was proven stale before mutation."""


class ClinicalMasterOperationConflict(Exception):
    """A duplicate clinical master identifier was proven before mutation."""


class ClinicalMasterWriteUncertain(Exception):
    """A dispatched native write could not be proven complete."""
