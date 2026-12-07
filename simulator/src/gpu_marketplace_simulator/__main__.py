import os

import uvicorn

from gpu_marketplace_simulator.app import create_app
from gpu_marketplace_simulator.config import Settings
from gpu_marketplace_simulator.runtime_profile import build_runtime, load_runtime_profile


def _runtime_application():
    profile_path = os.environ.get("SIMULATOR_RUNTIME_PROFILE")
    authorized = os.environ.get("SIMULATOR_DISPOSABLE_TEST_PROFILE")
    if profile_path is None and authorized in (None, "0"):
        settings = Settings()
        return create_app(settings), settings.host, settings.port
    if profile_path is None or authorized != "1":
        raise RuntimeError("Simulator runtime TEST_PROFILE is incomplete or unauthorized")
    profile = load_runtime_profile(profile_path)
    runtime = build_runtime(profile)
    return runtime.create_app(), profile.host, profile.port


if __name__ == "__main__":
    application, host, port = _runtime_application()
    uvicorn.run(
        application,
        host=host,
        port=port,
        log_config=None,
        access_log=False,
    )
