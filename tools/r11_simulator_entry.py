"""R11-only Simulator entrypoint with an authenticated execution barrier.

A thread-local trace pauses at the call event of the real deterministic
``simulate`` function, before its first computation statement, and reports the
original Job identity to the private fault proxy. The Compose test overlay
mounts this entrypoint; the application entrypoint never uses it.
"""

from __future__ import annotations

import json
import os
import sys
from urllib.request import Request, urlopen

import uvicorn

from gpu_marketplace_simulator import runtime_composition
from gpu_marketplace_simulator.__main__ import _runtime_application


_PROXY_CONTROL = "http://r11-proxy:8081/__r11/control/v1/execution/enter"
_CONTROL_TOKEN = os.environ["R11_PROXY_CONTROL_TOKEN"]
_production_simulate = runtime_composition.simulate


def _notify_simulation_entry(job_id):
    body = json.dumps({"job_id": str(job_id)}, separators=(",", ":")).encode("utf-8")
    request = Request(
        _PROXY_CONTROL,
        data=body,
        headers={
            "Authorization": f"Bearer {_CONTROL_TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=95) as response:
            control = json.loads(response.read(1024))
    except Exception:
        raise RuntimeError("R11 execution barrier unavailable") from None
    if type(control) is not dict or type(control.get("held")) is not bool:
        raise RuntimeError("R11 execution barrier returned an invalid response")


def _r11_simulation_trace(frame, event, _arg):
    if frame.f_code is _production_simulate.__code__ and event == "call":
        _notify_simulation_entry(frame.f_locals["data"].job_id)
        return _r11_simulation_trace
    return None


def _r11_observed_simulate(data):
    previous_trace = sys.gettrace()
    sys.settrace(_r11_simulation_trace)
    try:
        # The trace callback blocks on the first call event inside the actual
        # deterministic function, before its first computation statement.
        return _production_simulate(data)
    finally:
        sys.settrace(previous_trace)


runtime_composition.simulate = _r11_observed_simulate

if __name__ == "__main__":
    application, host, port = _runtime_application()
    uvicorn.run(
        application,
        host=host,
        port=port,
        log_config=None,
        access_log=False,
    )
