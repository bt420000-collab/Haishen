"""Errors a caller can tell apart, so that a fallback is a decision and not a guess."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover - only for type checkers
    from .client import Result


class HaishenError(Exception):
    """The base of everything this package raises."""


class ConfigurationError(HaishenError):
    """The request cannot be expressed in what this engine supports."""


class DeviceBusy(HaishenError):
    """Another live worker owns the card, and nothing here may take it over."""

    def __init__(self, device: int, pid: int, lock_path: str) -> None:
        super().__init__(
            f"device {device} is held by haishen worker {pid} ({lock_path}); "
            "a card belongs to one worker at a time"
        )
        self.device = device
        self.pid = pid
        self.lock_path = lock_path


class WorkerExited(HaishenError):
    """The worker process ended while it was expected to be running."""

    def __init__(self, message: str, returncode: Optional[int] = None, stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class Timeout(HaishenError):
    """A wait ran out of time. The job may still be running."""


class JobError(HaishenError):
    """A job ended without a shot. `result` carries everything the worker recorded."""

    def __init__(self, message: str, result: "Result") -> None:
        super().__init__(message)
        self.result = result


class JobFailed(JobError):
    """The worker tried the job and it failed."""


class JobCancelled(JobError):
    """The job was cancelled, by this caller or by the control file."""


class JobRejected(JobError):
    """The worker refused the job without running it."""
