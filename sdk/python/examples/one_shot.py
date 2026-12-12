"""The smallest thing that produces a shot: start a worker, submit one job, wait, stop.

    python examples/one_shot.py --exe haishen.exe --models ./models \
        --nvfp4 ./models/dit-nvfp4.safetensors \
        --dit ./models/dit-base.safetensors \
        --prompt "a lighthouse in a storm" --frames 73 --width 672 --height 384
"""

from __future__ import annotations

import argparse
import json

from haishen import Client


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--nvfp4")
    parser.add_argument("--dit")
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--queue-dir")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--width", type=int, default=672)
    parser.add_argument("--height", type=int, default=384)
    parser.add_argument("--frames", type=int, default=73)
    parser.add_argument("--timeout", type=float, default=1800.0)
    arguments = parser.parse_args()

    client = Client(
        exe=arguments.exe,
        models=arguments.models,
        device=arguments.device,
        nvfp4=arguments.nvfp4,
        dit=arguments.dit,
        queue_dir=arguments.queue_dir,
    )
    # What the engine can do, read before anything is submitted.
    capabilities = client.capabilities()
    print(json.dumps({
        "version": capabilities["version"],
        "capabilities": capabilities["capabilities"],
        "device": capabilities["device"]["name"],
        "planned_cuda_limit_bytes": capabilities["planned_cuda_limit_bytes"],
    }, ensure_ascii=False))

    client.start_worker()
    try:
        job = client.submit(
            prompt=arguments.prompt,
            seed=arguments.seed,
            width=arguments.width,
            height=arguments.height,
            frames=arguments.frames,
        )
        while not job.is_finished():
            print(job.status(), job.progress())
            import time

            time.sleep(5.0)
        result = job.wait(raise_on_error=False)
        print(json.dumps({
            "job": result.job_id,
            "status": result.status,
            "error": result.error,
            "media": str(result.media) if result.media else None,
            "spec": result.spec,
            "timings": result.timings,
        }, ensure_ascii=False, indent=2))
    finally:
        client.stop_worker()


if __name__ == "__main__":
    main()
