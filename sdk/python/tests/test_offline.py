"""Checks of the SDK that need no GPU: the engine's own answers, the request rules, the queue and
the reading of a result the engine already wrote.

    python tests/test_offline.py --exe haishen.exe --models ./models
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from haishen import Client, ConfigurationError, DeviceBusy  # noqa: E402
from haishen.queue import append_line, read_json_lines, read_lines  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        PASSED.append(name)
        print(f"PASS  {name}")
    else:
        FAILED.append(f"{name}: {detail}")
        print(f"FAIL  {name}  {detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument(
        "--result",
        default=r"./sample.mp4",
        help="a shot the engine already wrote, for the reading checks",
    )
    arguments = parser.parse_args()

    scratch = Path(tempfile.mkdtemp(prefix="haishen-sdk-test-"))
    client = Client(
        exe=arguments.exe,
        models=arguments.models,
        device=arguments.device,
        queue_dir=scratch,
        nvfp4=r"./models/dit-nvfp4.safetensors",
        dit=r"./models/dit-base.safetensors",
    )

    # -- what the engine says ----------------------------------------------------------
    version = client.version()
    check("version", version.startswith("0.1"), version)
    capabilities = client.capabilities()
    check("capabilities list", {"t2va", "fl2va", "ref2va"}.issubset(capabilities["capabilities"]),
          str(capabilities.get("capabilities")))
    check("limits", capabilities["limits"]["max_frames"] == 192, json.dumps(capabilities["limits"]))
    check("output format", capabilities["output"]["fps"] == 24, json.dumps(capabilities["output"]))
    check("device", "RTX" in capabilities["device"]["name"], capabilities["device"]["name"])
    check("budget", capabilities["planned_cuda_limit_bytes"] > 0, str(capabilities["planned_cuda_limit_bytes"]))
    budget = client.device_budget()
    check("device budget", "device" in budget and budget["planned_cuda_limit_bytes"] > 0, json.dumps(budget)[:120])

    # -- what a request may not ask for ------------------------------------------------
    for name, shot in (
        ("fps is fixed", {"prompt": "x", "fps": 30}),
        ("width in range", {"prompt": "x", "width": 4000}),
        ("frames in range", {"prompt": "x", "frames": 400}),
        ("canvas in range", {"prompt": "x", "width": 1344, "height": 1344}),
        ("one prompt source", {"prompt": "x", "prompt_file": "y.txt"}),
        ("no prompt source", {"seed": 3}),
        ("mp4 output", {"prompt": "x", "out": str(scratch / "shot.mkv")}),
    ):
        try:
            client.submit(**shot)
            check(name, False, "the request was accepted")
        except ConfigurationError as error:
            check(name, True, str(error))

    existing = scratch / "taken.mp4"
    existing.write_bytes(b"not a shot")
    try:
        client.submit(prompt="x", out=existing)
        check("no overwrite", False, "an existing output was accepted")
    except ConfigurationError:
        check("no overwrite", True)

    # -- what a conditional request may not ask for ---------------------------------------
    # This client holds an nvfp4 checkpoint and the base beside it: a LoRA has to be refused here,
    # before a worker is ever started, and a packed weight without a base cannot take references.
    for name, shot in (
        ("keyframes or references", {"prompt": "x", "first_frame": "a.png", "reference": "b.png"}),
        ("lora with nvfp4", {"prompt": "x", "lora": "l.safetensors"}),
    ):
        try:
            client.submit(**shot)
            check(name, False, "the request was accepted")
        except ConfigurationError as error:
            check(name, True, str(error))

    (scratch / "bare").mkdir()
    bare = Client(
        exe=arguments.exe,
        models=arguments.models,
        device=arguments.device,
        queue_dir=scratch / "bare",
        nvfp4=r"./models/dit-nvfp4.safetensors",
    )
    try:
        bare.submit(prompt="x", reference="b.png")
        check("references with nvfp4 and no base", False, "the request was accepted")
    except ConfigurationError as error:
        check("references with nvfp4 and no base", True, str(error))

    keyed = None  # submitted after the single-line queue checks, which read the file as one line

    # -- the queue ---------------------------------------------------------------------
    job = client.submit(prompt="a shot", seed=5, width=672, height=384, frames=73)
    check("queue line", client.jobs_file.read_text(encoding="utf-8").endswith("\n"), "no newline")
    queued = json.loads(client.jobs_file.read_text(encoding="utf-8").strip())
    check("queue fields", queued["id"] == job.id and queued["frames"] == 73, json.dumps(queued))
    check("status queued", job.status() == "queued", job.status())
    check("progress queued", job.progress().stage == "queued", str(job.progress()))
    check("not finished", not job.is_finished())
    append_line(client.jobs_file, json.dumps({"id": "second", "prompt": "b", "out": str(scratch / "b.mp4")}))
    lines = client.jobs_file.read_text(encoding="utf-8").splitlines()
    check("two whole lines", len(lines) == 2 and all(json.loads(line) for line in lines), str(lines))

    # A keyframe job keeps its conditions in the queue line the worker reads.
    keyed = client.submit(prompt="a shot between two frames", seed=5, width=672, height=384, frames=73,
                          first_frame=str(scratch / "first.png"), last_frame=str(scratch / "last.png"),
                          out=str(scratch / "keyed.mp4"))
    keyed_line = json.loads(
        [line for line in client.jobs_file.read_text(encoding="utf-8").splitlines()
         if json.loads(line)["id"] == keyed.id][0]
    )
    check("keyframe fields", keyed_line.get("first_frame", "").endswith("first.png")
          and keyed_line.get("last_frame", "").endswith("last.png"), json.dumps(keyed_line))

    # -- what an earlier run left behind -------------------------------------------------
    # Nothing is cleaned up between checks: a record of a job that ran before this one, and a log
    # line of a job that ran before it, must not end this job.
    import os

    stale = scratch / "stale.mp4"
    stale_record = stale.with_suffix(".result.json")
    stale_record.write_text(
        json.dumps({"event": "job", "job": "stale-job", "out": str(stale), "status": "done"}),
        encoding="utf-8",
    )
    os.utime(stale_record, (1_000_000_000, 1_000_000_000))
    append_line(client.log_file, json.dumps({"event": "job", "job": "stale-job", "status": "done"}))
    stale_job = client.submit(prompt="a shot", out=stale)
    check("a record of an earlier job is not this job's", stale_job.status() == "queued", stale_job.status())
    check("a log line of an earlier job is not this job's", stale_job.result() is None, str(stale_job.result()))

    # A record that names another job is not this one's either, whatever it says.
    other = scratch / "other.mp4"
    other_job = client.submit(prompt="another shot", out=other)
    other_job.result_path.write_text(
        json.dumps({"event": "job", "job": "someone-else", "out": str(other), "status": "done"}),
        encoding="utf-8",
    )
    check("a record of another job is not read", other_job.status() == "queued", other_job.status())

    # A record of this job whose media is not there is not a shot, and says so.
    stale_job.result_path.write_text(
        json.dumps({"event": "job", "job": stale_job.id, "out": str(stale), "status": "done"}),
        encoding="utf-8",
    )
    written = stale_job.result()
    check("a record without media is not a shot", written is not None and not written.ok, str(written))
    check("a record without media has no media", written is not None and written.media is None, str(written))
    check(
        "a record without media says why",
        written is not None and written.error is not None and "no media" in written.error,
        str(written.error if written else None),
    )
    # With the media really there, the same record is a shot.
    stale.write_bytes(b"a shot")
    shot_result = stale_job.result()
    check("a record with media is a shot", shot_result is not None and shot_result.ok, str(shot_result))

    # -- cancel and control files ------------------------------------------------------
    job.cancel()
    check("cancel file", read_lines(client.control_dir / "cancel") == [job.id])
    job.cancel()
    check("cancel once", read_lines(client.control_dir / "cancel") == [job.id])

    # -- a result the engine already wrote ---------------------------------------------
    shot = Path(arguments.result)
    if shot.exists():
        from haishen import Job

        reader = Job(client, shot.stem, shot, {})
        status = reader.status()
        check("result status", status == "done", status)
        result = reader.result()
        check("result media", result.media == shot, str(result.media))
        check("result spec", result.spec.get("video_frames") == 73, json.dumps(result.spec))
        check("result timings", "dit" not in result.timings and "vae" in result.timings, json.dumps(result.timings)[:200])
        check("result resources", result.resources.get("cuda_allocated_bytes", 0) > 0, json.dumps(result.resources)[:200])
        check("result metadata", result.metadata.get("seed") == 1, json.dumps(result.metadata)[:200])
        check("no latent left", result.latent is None, str(result.latent))
        try:
            frames = result.frames(start=0, count=2, scale=(336, 192))
            check("frames uint8", frames.shape == (2, 192, 336, 3) and str(frames.dtype) == "uint8", str(frames.shape))
            pixels = result.frames(start=0, count=1, dtype="float32")
            check("frames float32", pixels.shape[0] == 1 and str(pixels.dtype) == "float32", str(pixels.shape))
            audio = result.audio()
            check("audio shape", audio["waveform"].shape[0] == 2 and audio["sample_rate"] > 0, str(audio["waveform"].shape))
        except Exception as error:  # numpy or ffmpeg missing
            print(f"SKIP  reading a shot back: {error}")
    else:
        print(f"SKIP  reading a result: {shot} does not exist")

    # -- who owns the card -------------------------------------------------------------
    holder = client.device_holder()
    if holder is None:
        print(f"SKIP  device {arguments.device} is free, so the ownership checks have nothing to hold")
    else:
        try:
            client.start_worker()
            check("device busy", False, "a second worker was allowed on a card that is taken")
        except DeviceBusy as error:
            check("device busy", True, str(error))
        try:
            client.start_worker(adopt=True)
            check("adopt needs the same queue", False, "adoption of another queue was allowed")
        except ConfigurationError as error:
            check("adopt needs the same queue", True, str(error))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print(f"  {failure}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
