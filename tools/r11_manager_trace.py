"""R11-only passive Manager UoW failure correlation entrypoint."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from gpu_marketplace.manager.__main__ import main as manager_main
from gpu_marketplace.manager.resource_admission import ManagerResourceAdmission


_submit_db = ManagerResourceAdmission.submit_db


def _traced_submit_db(self, lane, resources, operation, /, *args, **kwargs):
    def traced(sink, *operation_args, **operation_kwargs):
        try:
            return operation(sink, *operation_args, **operation_kwargs)
        except Exception as error:
            print(
                json.dumps(
                    {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "event": "r11_manager_operation_failed",
                        "instrumentation": "r11_manager_trace_v1",
                        "manager_operation_id": sink._operation_id,
                        "manager_lane": lane.value,
                        "exception_type": type(error).__name__,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                flush=True,
            )
            raise

    traced.__name__ = getattr(operation, "__name__", type(operation).__name__)
    traced.__qualname__ = getattr(operation, "__qualname__", type(operation).__qualname__)
    return _submit_db(self, lane, resources, traced, *args, **kwargs)


def run() -> None:
    ManagerResourceAdmission.submit_db = _traced_submit_db
    asyncio.run(manager_main())


if __name__ == "__main__":
    run()
