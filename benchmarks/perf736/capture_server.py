"""Explicit disposable API timing runner; never used by the production entrypoint."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from gpu_marketplace.api.perf736_timing import BoundedTimingSink, Perf736TimingMiddleware


def capture(app, *, serve, capacity, start_ms, end_ms, output, source_revision, api_unit):
    if not isinstance(source_revision, str) or not re.fullmatch(r"[0-9a-f]{40}", source_revision):
        raise ValueError("explicit full source revision is required")
    if not isinstance(api_unit, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", api_unit):
        raise ValueError("explicit API unit identity is required")
    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    sink = BoundedTimingSink(capacity)
    # Validate the requested window before starting the server.
    sink.evidence(start_ms, end_ms)
    serve(Perf736TimingMiddleware(app, sink))
    evidence = sink.evidence(start_ms, end_ms)
    evidence.update(source_revision=source_revision, api_unit=api_unit)
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(evidence, stream, separators=(",", ":"))
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--capacity", required=True, type=int)
    parser.add_argument("--start-ms", required=True, type=int)
    parser.add_argument("--end-ms", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--api-unit", required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    import uvicorn
    from gpu_marketplace.api.app import create_app
    from gpu_marketplace.common.config import Settings

    capture(create_app(Settings()),
            serve=lambda app: uvicorn.run(app, host=args.host, port=args.port, log_config=None, access_log=False),
            capacity=args.capacity, start_ms=args.start_ms, end_ms=args.end_ms, output=args.output,
            source_revision=args.source_revision, api_unit=args.api_unit)


if __name__ == "__main__":
    main()
