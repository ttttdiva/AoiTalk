"""Shared web acquisition primitives (common contract for all web backends)."""
from .models import AcquiredDocument, AcquireOptions, AcquisitionContext, AcquisitionError, FailureReason

__all__ = ["AcquiredDocument", "AcquireOptions", "AcquisitionContext", "AcquisitionError", "FailureReason"]
