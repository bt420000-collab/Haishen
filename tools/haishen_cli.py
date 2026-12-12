"""Caller-side CLI reference for the standalone Haishen executable."""

import argparse
import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path

from haishen import Client, HaishenError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--device", type=int, default=0)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    run = commands.add_parser("run")
    run.add_argument("request", type=Path)
    run.add_argument("--timeout", type=float, default=1800)
    run.add_argument("--cancel-after", type=float)
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--verify-determinism", action="store_true")
    args = parser.parse_args()

    if not args.exe.is_file() or not args.models.is_dir():
        parser.error("Provide an existing executable and model directory.")
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        parser.error("Missing on PATH: " + ", ".join(missing))

    try:
        with tempfile.TemporaryDirectory(prefix="haishen-public-") as queue:
            client = Client(
                exe=args.exe.resolve(), models=args.models.resolve(),
                device=args.device, queue_dir=queue,
            )
            if args.command == "check":
                print(json.dumps({
                    "version": client.version(),
                    "device_holder": client.device_holder(),
                    "environment": client.capabilities(),
                }, indent=2))
                return 0
            return run_jobs(parser, args, client)
    except (HaishenError, OSError, ValueError, TimeoutError) as error:
        parser.exit(1, f"{error}\n")


def run_jobs(parser, args, client):
    request = json.loads(args.request.read_text(encoding="utf-8"))
    if not isinstance(request, dict):
        parser.error("The request must be a JSON object.")
    if args.repeat < 1 or args.timeout <= 0:
        parser.error("Repeat and timeout must be positive.")
    if args.verify_determinism and args.repeat < 2:
        parser.error("Determinism checks need at least two runs.")
    if args.cancel_after is not None and (args.cancel_after < 0 or args.repeat != 1):
        parser.error("Cancellation requires a nonnegative delay and one run.")

    output = Path(request.pop("out", "shot.mp4"))
    request.pop("job_id", None)
    outputs = [output] if args.repeat == 1 else [
        output.with_name(f"{output.stem}-{index}{output.suffix}")
        for index in range(1, args.repeat + 1)
    ]
    digests = []
    with client:
        for target in outputs:
            start = time.monotonic()
            job = client.submit(**request, out=target.resolve())
            if args.cancel_after is not None:
                time.sleep(args.cancel_after)
                if not job.is_finished():
                    job.cancel()
            print(job.status(), job.progress(), flush=True)
            result = job.wait(timeout=args.timeout, raise_on_error=False)
            print(json.dumps({
                "status": result.status, "error": str(result.error or ""),
                "media": str(result.media) if result.media else None,
                "seconds": round(time.monotonic() - start, 3),
                "timings": result.timings,
            }, default=str))
            if not result.ok:
                return 0 if args.cancel_after is not None and result.status == "cancelled" else 1
            if args.verify_determinism:
                digest = hashlib.sha256()
                with result.media.open("rb") as media:
                    for chunk in iter(lambda: media.read(1024 * 1024), b""):
                        digest.update(chunk)
                digests.append(digest.hexdigest())
    if digests:
        print(json.dumps({"sha256": digests, "equal": len(set(digests)) == 1}))
        return int(len(set(digests)) != 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
