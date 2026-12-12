"""A Python interface to the Haishen engine.

The engine is a Rust binary that runs on its own: this package only starts it, hands it jobs and
reads what it wrote. Nothing here depends on ComfyUI, and nothing here decides which backend a
caller should use -- a caller reads `capabilities()` and makes that choice before it submits.

    from haishen import Client

    client = Client(exe="haishen.exe", models=".../H3", device=0,
                     nvfp4=".../dit_nvfp4_formal.safetensors", dit=".../dit_base_formal.safetensors")
    print(client.capabilities())
    client.start_worker()
    job = client.submit(prompt="a lighthouse in a storm", seed=11,
                        width=1344, height=768, frames=192)
    result = job.wait()
    print(result.status, result.media, result.spec)
    client.stop_worker()

A job's result is a file the engine writes beside the media, so a caller that only wants the MP4
never decodes a frame. Reading frames or audio back is an explicit call, and it reads the range it
is asked for.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from . import media as media_io
from .errors import (
    ConfigurationError,
    DeviceBusy,
    HaishenError,
    JobCancelled,
    JobFailed,
    JobRejected,
    Timeout,
    WorkerExited,
)
from .queue import add_to_list, append_line, read_json_lines, write_atomic

TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled", "rejected", "skipped"})

# Which trace events belong to which stage, so that a caller can see where a shot is.
_STAGE_EVENTS = {
    "text": {"tokenizer", "text_encode", "room_for_text"},
    "dit": {"room_for_dit", "pipeline_budget", "dit_step", "latent_saved"},
    "vae": {"room_for_vae", "vae_plan", "video_vae_load", "video_vae_decode", "audio_vae_load", "audio_vae_decode"},
    "encode": {"media_encode", "media_readback"},
}
_EVENT_STAGE = {event: stage for stage, events in _STAGE_EVENTS.items() for event in events}
_STAGE_ORDER = ("text", "dit", "vae", "encode")


def _pid_alive(pid: int) -> bool:
    """Whether a process still runs, which is what a device lock has to be read against."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_INVALID_PARAMETER = 87
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            # A process that exists but cannot be opened still holds the card.
            return kernel32.GetLastError() != ERROR_INVALID_PARAMETER
        try:
            code = ctypes.c_ulong(0)
            read = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(read) and code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class Progress:
    """Where a job is, read from the trace the engine writes while it runs."""

    stage: str
    step: Optional[int] = None
    steps: Optional[int] = None
    elapsed_s: Optional[float] = None
    events: int = 0

    def __str__(self) -> str:  # pragma: no cover - display only
        if self.step and self.steps:
            return f"{self.stage} step {self.step}/{self.steps}"
        return self.stage


@dataclass
class Result:
    """What the engine recorded about one job, and the media it wrote."""

    job_id: str
    status: str
    error: Optional[str]
    media: Optional[Path]
    latent: Optional[Path]
    trace: Optional[Path]
    spec: Dict[str, Any] = field(default_factory=dict)
    timings: Dict[str, Any] = field(default_factory=dict)
    resources: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    record: Dict[str, Any] = field(default_factory=dict)
    _ffmpeg: str = "ffmpeg"
    _ffprobe: str = "ffprobe"

    @property
    def ok(self) -> bool:
        """Whether this is a shot: the engine recorded it as done and the media is really there."""
        return self.status == "done" and self.media is not None

    def probe(self) -> Dict[str, Any]:
        """The streams of the media file, as ffprobe reports them."""
        if not self.media or not self.media.exists():
            raise HaishenError(f"{self.job_id} has no media to probe")
        return media_io.probe(self.media, self._ffprobe)

    def frames(
        self,
        *,
        start: int = 0,
        count: Optional[int] = None,
        step: int = 1,
        scale: Optional[Sequence[int]] = None,
        dtype: str = "uint8",
    ):
        """Frames of the shot, read only when asked for and only for the range asked for."""
        if not self.media or not self.media.exists():
            raise HaishenError(f"{self.job_id} has no media to read")
        return media_io.read_frames(
            self.media, start=start, count=count, step=step, scale=scale, dtype=dtype,
            ffmpeg=self._ffmpeg, ffprobe=self._ffprobe,
        )

    def audio(self, *, sample_rate: Optional[int] = None, channels: int = 2) -> Dict[str, Any]:
        """The audio of the shot as `{"waveform": [channels, samples], "sample_rate": int}`."""
        if not self.media or not self.media.exists():
            raise HaishenError(f"{self.job_id} has no media to read")
        return media_io.read_audio(
            self.media, sample_rate=sample_rate, channels=channels, ffmpeg=self._ffmpeg
        )


class Job:
    """One shot in a worker's queue."""

    def __init__(
        self,
        client: "Client",
        job_id: str,
        out: Path,
        request: Dict[str, Any],
        submitted: float = 0.0,
        log_offset: int = 0,
    ) -> None:
        self._client = client
        self.id = job_id
        self.out = out
        self.request = request
        # What the engine wrote before this job was submitted is not this job's: a record of an
        # earlier run of the same output, and the log lines of the jobs before it, stay where they
        # are and are not read as this one's.
        self._submitted = submitted
        self._log_offset = log_offset

    # -- files the engine writes for this job ---------------------------------------------
    @property
    def result_path(self) -> Path:
        return self.out.with_suffix(".result.json")

    @property
    def trace_paths(self) -> List[Path]:
        """The traces of this output, oldest first; a retry writes a trace of its own."""
        candidates = [self.out.with_suffix(".jsonl")]
        candidates += [self.out.with_suffix(f".{round}.jsonl") for round in range(1, 21)]
        return [path for path in candidates if path.exists()]

    @property
    def trace_path(self) -> Optional[Path]:
        paths = self.trace_paths
        return paths[-1] if paths else None

    def _record(self) -> Optional[Dict[str, Any]]:
        """The record the engine wrote for this job, or None while it has not written one.

        A record that was there before the job was submitted, or that names another job or another
        output, belongs to a run that came before and is not read.
        """
        path = self.result_path
        try:
            if path.stat().st_mtime < self._submitted:
                return None
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, OSError):
            return None
        if not isinstance(record, dict):
            return None
        if record.get("job") not in (None, self.id):
            return None
        out = record.get("out")
        if out is not None and Path(out) != self.out:
            return None
        return record

    def _log_entry(self) -> Optional[Dict[str, Any]]:
        found = None
        for entry in read_json_lines(self._client.log_file, self._log_offset):
            if entry.get("event") == "job" and entry.get("job") == self.id:
                found = entry
        return found

    # -- state ----------------------------------------------------------------------------
    def status(self) -> str:
        """`queued`, `running`, or one of `done`, `failed`, `cancelled`, `rejected`, `skipped`."""
        record = self._record()
        if record is not None:
            return str(record.get("status") or "unknown")
        entry = self._log_entry()
        if entry is not None:
            return str(entry.get("status") or "unknown")
        if self.trace_path is not None:
            return "running"
        return "queued"

    def is_finished(self) -> bool:
        return self.status() in TERMINAL_STATUSES

    def progress(self) -> Progress:
        """Where the job is, from the trace; `queued` while the worker has not started it."""
        trace = self.trace_path
        if trace is None:
            return Progress(stage="queued")
        entries = read_json_lines(trace)
        if not entries:
            return Progress(stage="queued")
        stage = "starting"
        step = None
        steps = None
        elapsed = None
        for entry in entries:
            event = entry.get("event")
            if event in _EVENT_STAGE:
                stage = _EVENT_STAGE[event]
            if event == "dit_step":
                data = entry.get("data") or {}
                step = data.get("step")
                steps = data.get("steps") or steps
            if event == "complete":
                stage = "done"
            if event == "failure":
                stage = "failed"
            if entry.get("elapsed_from_start_ms") is not None:
                elapsed = float(entry["elapsed_from_start_ms"]) / 1000.0
        return Progress(stage=stage, step=step, steps=steps, elapsed_s=elapsed, events=len(entries))

    def result(self) -> Optional[Result]:
        """The engine's record of this job, or None while it has not finished."""
        record = self._record()
        if record is None:
            entry = self._log_entry()
            if entry is None or str(entry.get("status")) not in TERMINAL_STATUSES:
                return None
            record = entry
        return self._client._build_result(self, record)

    def wait(self, timeout: Optional[float] = None, poll: float = 0.5, raise_on_error: bool = True) -> Result:
        """Blocks until the job ends.

        Raises `JobFailed`, `JobCancelled` or `JobRejected` unless `raise_on_error` is false, in
        which case the result is returned with its status. Raises `Timeout` when the wait runs out
        and `WorkerExited` when the worker dies with the job still open.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            record = self._record()
            entry = None if record is not None else self._log_entry()
            if record is not None or (entry is not None and str(entry.get("status")) in TERMINAL_STATUSES):
                break
            if not self._client.worker_running():
                raise WorkerExited(f"the worker is not running and {self.id} has not finished")
            if deadline is not None and time.monotonic() > deadline:
                raise Timeout(f"{self.id} did not finish within {timeout:.0f} s")
            time.sleep(poll)
        result = self.result()
        assert result is not None
        if raise_on_error and result.status != "done":
            message = result.error or f"{self.id} ended as {result.status}"
            if result.status == "cancelled":
                raise JobCancelled(message, result)
            if result.status == "rejected":
                raise JobRejected(message, result)
            raise JobFailed(message, result)
        return result

    def cancel(self) -> None:
        """Asks the worker to stop this job at the next safe point."""
        add_to_list(self._client.control_dir / "cancel", self.id)

    def __repr__(self) -> str:  # pragma: no cover - display only
        return f"<Job {self.id} {self.status()}>"


class Client:
    """One worker on one card, and the jobs it runs.

    The worker owns its card: the engine takes a lock on the device and refuses to start while
    another live worker holds it, and this client refuses to start a second worker on a card that
    is already taken unless it is told to adopt the one that is there.
    """

    def __init__(
        self,
        *,
        exe: str,
        models: str,
        device: int = 0,
        queue_dir: Optional[str | Path] = None,
        nvfp4: Optional[str] = None,
        dit: Optional[str] = None,
        lora: Optional[str] = None,
        text_encoder: Optional[str] = None,
        attention: str = "int8fp8",
        sparse: Optional[str] = "sol",
        policy: str = "balanced",
        budget_gib: Optional[float] = None,
        cache_gib: Optional[float] = None,
        consistent: bool = False,
        timed_gemm: bool = False,
        extra_engine_args: Sequence[str] = (),
        max_failures: int = 20,
        ffmpeg: str = "ffmpeg",
        ffprobe: str = "ffprobe",
        start_timeout_s: float = 600.0,
        lock_dir: Optional[str | Path] = None,
    ) -> None:
        self.exe = str(exe)
        self.models = str(models)
        self.device = int(device)
        self.nvfp4 = nvfp4
        self.dit = dit
        self.lora = lora
        self.text_encoder = text_encoder
        self.attention = attention
        self.sparse = sparse
        self.policy = policy
        self.budget_gib = budget_gib
        self.cache_gib = cache_gib
        self.consistent = consistent
        self.timed_gemm = timed_gemm
        self.extra_engine_args = tuple(extra_engine_args)
        self.max_failures = int(max_failures)
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.start_timeout_s = float(start_timeout_s)
        self.queue_dir = Path(queue_dir) if queue_dir else Path(tempfile.gettempdir()) / f"haishen-queue-{self.device}"
        self.lock_dir = Path(lock_dir) if lock_dir else Path(tempfile.gettempdir())
        self._process: Optional[subprocess.Popen] = None
        self._adopted = False
        self._capabilities: Optional[Dict[str, Any]] = None
        self._version: Optional[str] = None
        self._jobs: Dict[str, Job] = {}

    # -- the files one worker owns --------------------------------------------------------
    @property
    def jobs_file(self) -> Path:
        return self.queue_dir / "queue.jsonl"

    @property
    def log_file(self) -> Path:
        return self.queue_dir / "worker.jsonl"

    @property
    def control_dir(self) -> Path:
        return self.queue_dir / "control"

    @property
    def media_dir(self) -> Path:
        return self.queue_dir / "media"

    @property
    def lock_path(self) -> Path:
        """The lock the engine takes for this card, which says who owns it."""
        return self.lock_dir / f"haishen-device-{self.device}.lock"

    # -- what the engine can do -----------------------------------------------------------
    def version(self) -> str:
        """The engine's version, as `haishen --version` prints it."""
        if self._version is None:
            try:
                raw = subprocess.run(
                    [self.exe, "--version"], capture_output=True, text=True, check=True
                ).stdout.strip()
            except (OSError, subprocess.CalledProcessError) as error:
                raise ConfigurationError(f"cannot run {self.exe}: {error}") from error
            self._version = raw.split()[-1] if raw else "unknown"
        return self._version

    def capabilities(self, refresh: bool = False) -> Dict[str, Any]:
        """What this engine supports and what the card has, straight from the engine.

        The numbers are the card's as this process sees them: the budget is the process's own
        WDDM budget, which does not include what another process on the same card holds.
        """
        if self._capabilities is None or refresh:
            command = [self.exe, "capabilities", "--device", str(self.device), "--policy", self.policy]
            if self.budget_gib is not None:
                command += ["--budget-gib", str(self.budget_gib)]
            if self.cache_gib is not None:
                command += ["--cache-gib", str(self.cache_gib)]
            try:
                raw = subprocess.run(command, capture_output=True, text=True, check=True).stdout
            except (OSError, subprocess.CalledProcessError) as error:
                detail = getattr(error, "stderr", "") or str(error)
                raise ConfigurationError(f"cannot read the engine's capabilities: {detail}") from error
            self._capabilities = json.loads(raw)
        return self._capabilities

    def device_budget(self) -> Dict[str, Any]:
        """The device and the memory the engine plans to use on it."""
        capabilities = self.capabilities()
        return {
            "device": capabilities.get("device", {}),
            "planned_cuda_limit_bytes": capabilities.get("planned_cuda_limit_bytes"),
            "cache_budget_bytes": capabilities.get("cache_budget_bytes"),
            "policy": capabilities.get("policy"),
        }

    # -- the worker -----------------------------------------------------------------------
    def device_holder(self) -> Optional[int]:
        """The process id of the live worker that owns this card, if there is one."""
        try:
            text = self.lock_path.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            return None
        try:
            pid = int(text)
        except ValueError:
            return None
        return pid if _pid_alive(pid) else None

    def worker_running(self) -> bool:
        if self._process is not None:
            return self._process.poll() is None
        return self.device_holder() is not None

    def engine_options(self) -> List[str]:
        """The engine options a worker is started with."""
        options = ["--device", str(self.device), "--attention", self.attention, "--policy", self.policy]
        if self.sparse:
            options += ["--sparse", self.sparse]
        if self.nvfp4:
            options += ["--nvfp4", str(self.nvfp4)]
        if self.dit:
            options += ["--dit", str(self.dit)]
        if self.lora:
            options += ["--lora", str(self.lora)]
        if self.text_encoder:
            options += ["--text-encoder", str(self.text_encoder)]
        if self.budget_gib is not None:
            options += ["--budget-gib", str(self.budget_gib)]
        if self.cache_gib is not None:
            options += ["--cache-gib", str(self.cache_gib)]
        if self.timed_gemm:
            options.append("--timed-gemm")
        elif self.consistent:
            options.append("--consistent")
        return options + list(self.extra_engine_args)

    def start_worker(self, *, adopt: bool = False, timeout_s: Optional[float] = None) -> None:
        """Starts the worker for this card, or refuses because another one owns it.

        With `adopt`, a live worker that already owns the card is used as it is: this client then
        writes to that worker's queue and does not own its process.
        """
        holder = self.device_holder()
        if holder is not None:
            if not adopt:
                raise DeviceBusy(self.device, holder, str(self.lock_path))
            started = self._last_worker_start()
            if started is None:
                raise ConfigurationError(
                    f"a worker holds device {self.device}, but {self.log_file} has no record of one; "
                    "this client's queue is not the queue that worker reads"
                )
            if not self._same_path(started.get("jobs"), self.jobs_file):
                raise ConfigurationError(
                    f"a worker holds device {self.device} and reads {started.get('jobs')}, "
                    f"not {self.jobs_file}"
                )
            self._adopted = True
            return
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        self.control_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_file.touch(exist_ok=True)
        stop = self.control_dir / "stop"
        if stop.exists():
            stop.unlink()
        before = len(read_json_lines(self.log_file))
        command = [
            self.exe, "worker",
            "--models", self.models,
            "--jobs", str(self.jobs_file),
            "--control", str(self.control_dir),
            "--log", str(self.log_file),
            "--watch",
            "--max-failures", str(self.max_failures),
        ] + self.engine_options()
        # The worker's own output goes to files: a pipe nobody reads would stall a long shot.
        self._stdout = open(self.queue_dir / "worker.stdout.log", "ab")
        self._stderr = open(self.queue_dir / "worker.stderr.log", "ab")
        self._process = subprocess.Popen(
            command, cwd=str(self.queue_dir), stdout=self._stdout, stderr=self._stderr
        )
        deadline = time.monotonic() + (timeout_s if timeout_s is not None else self.start_timeout_s)
        while time.monotonic() < deadline:
            entries = read_json_lines(self.log_file)
            if any(entry.get("event") == "worker_start" for entry in entries[before:]):
                self._adopted = False
                return
            if self._process.poll() is not None:
                stderr = self._tail_stderr()
                code = self._process.returncode
                self._process = None
                raise WorkerExited(f"the worker exited while it was starting ({code})", code, stderr)
            time.sleep(0.2)
        raise Timeout(f"the worker did not report that it started within {self.start_timeout_s:.0f} s")

    def _last_worker_start(self) -> Optional[Dict[str, Any]]:
        found = None
        for entry in read_json_lines(self.log_file):
            if entry.get("event") == "worker_start":
                found = entry
        return found

    @staticmethod
    def _same_path(left: Any, right: Path) -> bool:
        if not left:
            return False
        try:
            return Path(str(left)).resolve() == right.resolve()
        except OSError:  # pragma: no cover - a path that cannot be resolved is not the same path
            return False

    def _tail_stderr(self, limit: int = 2000) -> str:
        try:
            return (self.queue_dir / "worker.stderr.log").read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return ""

    def stop_worker(self, reason: str = "STOP", timeout_s: float = 120.0, force: bool = False) -> None:
        """Asks the worker to finish the shot it is on and exit.

        A client that adopted a worker it does not own refuses to stop it unless `force` is set.
        """
        if self._adopted and not force:
            raise ConfigurationError(
                "this client adopted a worker it does not own; stop it where it was started"
            )
        write_atomic(self.control_dir / "stop", reason + "\n")
        process = self._process
        if process is None:
            return
        try:
            process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
        self._process = None
        for handle in (getattr(self, "_stdout", None), getattr(self, "_stderr", None)):
            if handle is not None:
                handle.close()

    def release(self) -> None:
        """Gives the card back: stops the worker this client owns and forgets everything."""
        try:
            self.stop_worker()
        except ConfigurationError:
            pass
        self._capabilities = None
        self._jobs.clear()

    def __enter__(self) -> "Client":
        self.start_worker()
        return self

    def __exit__(self, *exception) -> None:
        self.release()

    # -- jobs -----------------------------------------------------------------------------
    def submit(
        self,
        *,
        prompt: Optional[str] = None,
        prompt_file: Optional[str] = None,
        seed: int = 1,
        width: int = 672,
        height: int = 384,
        frames: int = 73,
        fps: Optional[int] = None,
        out: Optional[str | Path] = None,
        job_id: Optional[str] = None,
        attention: Optional[str] = None,
        sparse: Optional[str] = None,
        tau: Optional[float] = None,
        sparse_start_fraction: Optional[float] = None,
        sparse_min_tokens: Optional[int] = None,
        nvfp4: Optional[str] = None,
        dit: Optional[str] = None,
        lora: Optional[str] = None,
        text_encoder: Optional[str] = None,
        no_lora: Optional[bool] = None,
        first_frame: Optional[str] = None,
        last_frame: Optional[str] = None,
        reference: Optional[str | Sequence[str]] = None,
        reference_video: Optional[str] = None,
        tara_preset: Optional[str] = None,
        reference_image_size: Optional[str] = None,
        latent: Optional[str] = None,
        vae_chunked: Optional[bool] = None,
    ) -> Job:
        """Puts one shot into the queue and returns the job that tracks it.

        `fps` is accepted only so that a caller can be told it is fixed: this engine writes 24
        frames a second. A request that names an output that already exists is refused here rather
        than silently skipped by the worker.
        """
        if (prompt is None) == (prompt_file is None):
            raise ConfigurationError("a job needs exactly one of prompt or prompt_file")
        capabilities = self.capabilities()
        limits = capabilities.get("limits", {})
        engine_fps = int((capabilities.get("output") or {}).get("fps") or 24)
        if fps is not None and int(fps) != engine_fps:
            raise ConfigurationError(f"this engine writes {engine_fps} frames a second, not {fps}")
        if not (limits.get("min_width", 32) <= width <= limits.get("max_width", 1344)):
            raise ConfigurationError(f"width {width} is outside what this engine supports")
        if not (limits.get("min_height", 32) <= height <= limits.get("max_height", 1344)):
            raise ConfigurationError(f"height {height} is outside what this engine supports")
        if not (limits.get("min_frames", 5) <= frames <= limits.get("max_frames", 192)):
            raise ConfigurationError(f"{frames} frames is outside what this engine supports")
        if width * height > limits.get("max_pixels", 1344 * 768):
            raise ConfigurationError(f"{width}x{height} is larger than this engine's canvas")
        references = [reference] if isinstance(reference, str) else list(reference or [])
        if (first_frame or last_frame) and (references or reference_video):
            raise ConfigurationError("a job takes keyframes or references, not both")
        if reference_video and 'ref2va_video' not in capabilities.get('capabilities', []):
            raise ConfigurationError('this engine does not support reference videos')
        effective_nvfp4 = nvfp4 or self.nvfp4
        effective_dit = dit or self.dit
        effective_lora = lora or self.lora
        if reference_image_size not in (None, "match", "max"):
            raise ConfigurationError("reference_image_size must be match or max")
        if reference_image_size is not None and tara_preset is None:
            raise ConfigurationError("reference_image_size needs a TARA preset")
        if tara_preset is not None:
            if tara_preset not in ("pika", "dmd"):
                raise ConfigurationError("tara_preset must be pika or dmd")
            if f"tara_{tara_preset}" not in capabilities.get("capabilities", []):
                raise ConfigurationError(f"this engine does not support TARA {tara_preset}")
            if (not reference_video or not 1 <= len(references) <= 4 or
                    not ((effective_lora and not no_lora) or (effective_dit and effective_nvfp4))):
                raise ConfigurationError("TARA needs a motion video, 1–4 pictures, and explicit TARA weights")
            if tara_preset == "dmd" and not (effective_dit and effective_nvfp4):
                raise ConfigurationError("TARA DMD needs packed DMD weights plus their base")
            if ((attention or self.attention) != "bf16" or sparse or self.sparse or
                    any(value is not None for value in (tau, sparse_start_fraction, sparse_min_tokens))):
                raise ConfigurationError("TARA requires a worker with dense BF16 attention")
        if (references or reference_video) and effective_nvfp4 and not effective_dit:
            raise ConfigurationError(
                "a reference job with nvfp4 needs dit: the packed Ref2VA weight is a separate "
                "asset from the base beside it, which the Ref2VA INT8 checkpoint does not supply"
            )
        if effective_lora and effective_nvfp4:
            raise ConfigurationError("lora cannot be combined with nvfp4")
        job_id = job_id or f"sdk-{uuid.uuid4().hex[:12]}"
        if job_id in self._jobs:
            raise ConfigurationError(f"job id {job_id} was already submitted by this client")
        target = Path(out) if out else self.media_dir / f"{job_id}.mp4"
        if target.suffix.lower() != ".mp4":
            raise ConfigurationError("the output of a job must be an .mp4 file")
        if target.exists():
            raise ConfigurationError(f"{target} already exists; a job never overwrites a shot")
        request: Dict[str, Any] = {
            "id": job_id,
            "seed": int(seed),
            "width": int(width),
            "height": int(height),
            "frames": int(frames),
            "out": str(target),
        }
        if prompt is not None:
            request["prompt"] = prompt
        if prompt_file is not None:
            request["prompt_file"] = str(prompt_file)
        for name, value in (
            ("attention", attention),
            ("sparse", sparse),
            ("tau", tau),
            ("sparse_start_fraction", sparse_start_fraction),
            ("sparse_min_tokens", sparse_min_tokens),
            ("nvfp4", nvfp4),
            ("dit", dit),
            ("lora", lora),
            ("text_encoder", text_encoder),
            ("no_lora", no_lora),
            ("first_frame", first_frame),
            ("last_frame", last_frame),
            ("reference", references or None),
            ("reference_video", str(reference_video) if reference_video else None),
            ("native_temporal", True if tara_preset else None),
            ("tara_preset", tara_preset),
            ("reference_image_size", reference_image_size),
            ("latent", latent),
            ("vae_chunked", vae_chunked),
        ):
            if value is not None:
                request[name] = value
        self.media_dir.mkdir(parents=True, exist_ok=True)
        # Taken before the line goes in, so that anything the worker writes for this job afterwards
        # is newer than the job itself.
        submitted = time.time()
        log_offset = self.log_file.stat().st_size if self.log_file.exists() else 0
        append_line(self.jobs_file, json.dumps(request, ensure_ascii=False))
        job = Job(self, job_id, target, request, submitted=submitted, log_offset=log_offset)
        self._jobs[job_id] = job
        return job

    def submit_many(self, shots: Iterable[Dict[str, Any]]) -> List[Job]:
        """Puts several shots into the queue, in the order they are given."""
        return [self.submit(**shot) for shot in shots]

    def job(self, job_id: str) -> Job:
        """The job this client submitted under `job_id`."""
        try:
            return self._jobs[job_id]
        except KeyError:
            raise ConfigurationError(f"{job_id} was not submitted by this client") from None

    def jobs(self) -> List[Job]:
        """Every job this client submitted, in the order it submitted them."""
        return list(self._jobs.values())

    def pending(self) -> List[Job]:
        """The jobs that have not reached an end yet."""
        return [job for job in self._jobs.values() if not job.is_finished()]

    # -- results --------------------------------------------------------------------------
    def _build_result(self, job: Job, record: Dict[str, Any]) -> Result:
        trace = job.trace_path
        entries = read_json_lines(trace) if trace else []
        spec: Dict[str, Any] = {}
        timings: Dict[str, Any] = {}
        resources: Dict[str, Any] = {}
        metadata: Dict[str, Any] = {}
        dit_steps: List[Dict[str, Any]] = []
        marks: Dict[str, List[float]] = {}
        for entry in entries:
            event = entry.get("event")
            data = entry.get("data") or {}
            at = entry.get("elapsed_from_start_ms")
            if event == "start":
                metadata.update({key: data.get(key) for key in (
                    "device_name", "cuda_ordinal", "requested_frames", "frames", "width", "height",
                    "fps", "seed", "nvfp4", "dit", "lora", "attention_precision", "sparse",
                    "cache_budget_bytes",
                ) if key in data})
            if event == "media_readback":
                spec.update(data.get("media") or {})
            if event == "dit_step":
                dit_steps.append({
                    "step": data.get("step"),
                    "elapsed_ms": data.get("elapsed_ms"),
                    "sparse_applies": data.get("sparse_applies"),
                })
            if event in _EVENT_STAGE and at is not None:
                span = marks.setdefault(_EVENT_STAGE[event], [float(at), float(at)])
                span[0] = min(span[0], float(at))
                span[1] = max(span[1], float(at))
            if at is not None:
                resources["last_event_ms"] = float(at)
                for key in (
                    "cuda_allocated_bytes",
                    "cuda_allocated_high_water_bytes",
                    "wddm_local_budget_bytes",
                    "wddm_local_process_usage_bytes",
                    "logical_checkpoint_read_bytes",
                    "logical_checkpoint_read_time_ns",
                    "async_weight_upload_enqueued_bytes",
                ):
                    if entry.get(key) is not None:
                        resources[key] = entry[key]
        for stage in _STAGE_ORDER:
            if stage in marks:
                timings[stage] = {
                    "start_ms": marks[stage][0],
                    "end_ms": marks[stage][1],
                    "span_ms": marks[stage][1] - marks[stage][0],
                }
        if dit_steps:
            timings["dit_steps"] = dit_steps
        if entries and entries[-1].get("event") == "complete":
            timings["total_ms"] = entries[-1].get("elapsed_from_start_ms")
        for key in ("elapsed_s", "cuda_allocated_bytes", "cuda_allocated_high_water_bytes", "host", "cache"):
            if record.get(key) is not None:
                resources[key] = record[key]
        if not spec:
            spec = {
                "width": record.get("width"),
                "height": record.get("height"),
                "video_frames": record.get("frames"),
            }
        metadata["engine_version"] = self.version()
        metadata["request"] = job.request
        latent = record.get("latent")
        # The media the record names, when the file is really there: a record that says a shot was
        # written and a file that is not there are not a shot.
        candidate = Path(record["out"]) if record.get("out") else job.out
        media = candidate if candidate.is_file() and candidate.stat().st_size > 0 else None
        error = record.get("error") or record.get("reason")
        if media is None and str(record.get("status")) == "done":
            error = error or f"the engine recorded this job as done but wrote no media at {candidate}"
        return Result(
            job_id=str(record.get("job") or job.id),
            status=str(record.get("status") or "unknown"),
            error=error,
            media=media,
            latent=Path(latent) if latent else None,
            trace=trace,
            spec=spec,
            timings=timings,
            resources=resources,
            metadata=metadata,
            record=record,
            _ffmpeg=self.ffmpeg,
            _ffprobe=self.ffprobe,
        )
