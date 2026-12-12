"""Haishen: a Python interface to the Haishen engine.

The engine is a standalone Rust binary. This package starts it, hands it jobs and reads what it
wrote; it does not depend on ComfyUI, and it does not choose a backend for a caller.
"""

from .client import Client, Job, Progress, Result
from .errors import (
    ConfigurationError,
    DeviceBusy,
    HaishenError,
    JobCancelled,
    JobError,
    JobFailed,
    JobRejected,
    Timeout,
    WorkerExited,
)
from .media import probe, read_audio, read_frames, video_shape

__version__ = "0.1.8"

__all__ = [
    "Client",
    "Job",
    "Progress",
    "Result",
    "HaishenError",
    "ConfigurationError",
    "DeviceBusy",
    "WorkerExited",
    "Timeout",
    "JobError",
    "JobFailed",
    "JobCancelled",
    "JobRejected",
    "probe",
    "read_frames",
    "read_audio",
    "video_shape",
    "__version__",
]
