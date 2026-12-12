"""Several shots on one warm worker, with the queue, the cancel file and the results read back.

    python examples/queue_and_wait.py --exe haishen.exe --models ./models \
        --nvfp4 ./models/dit-nvfp4.safetensors \
        --dit ./models/dit-base.safetensors
"""

from __future__ import annotations

import argparse
import time

from haishen import Client


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--nvfp4")
    parser.add_argument("--dit")
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--queue-dir")
    arguments = parser.parse_args()

    client = Client(
        exe=arguments.exe,
        models=arguments.models,
        device=arguments.device,
        nvfp4=arguments.nvfp4,
        dit=arguments.dit,
        queue_dir=arguments.queue_dir,
    )

    # A worker that already owns the card is adopted rather than duplicated.
    client.start_worker(adopt=True)
    jobs = client.submit_many([
        {"prompt": "a lighthouse in a storm", "seed": 11, "width": 672, "height": 384, "frames": 73},
        {"prompt": "a kettle on a stove", "seed": 12, "width": 672, "height": 384, "frames": 73},
        {"prompt": "a train crossing a viaduct", "seed": 13, "width": 672, "height": 384, "frames": 73},
    ])

    # The last job is cancelled while the first ones run, which the worker answers at a safe point.
    time.sleep(20.0)
    jobs[-1].cancel()

    for job in jobs:
        try:
            result = job.wait(timeout=1800.0)
        except Exception as error:  # a failed, cancelled or rejected job
            result = getattr(error, "result", None)
            print(f"{job.id}: {type(error).__name__}: {error}")
            continue
        print(f"{job.id}: {result.status} {result.media} in {result.timings.get('total_ms')} ms")
        # Reading pixels back is an explicit choice, and only for the range asked for.
        frames = result.frames(start=0, count=1, scale=(336, 192))
        print(f"  first frame {frames.shape} {frames.dtype}")
        print(f"  spec {result.spec}")

    client.stop_worker()


if __name__ == "__main__":
    main()
