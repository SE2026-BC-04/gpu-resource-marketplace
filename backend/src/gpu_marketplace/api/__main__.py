import os

import uvicorn

from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.api.disposable_callback_profile import load_disposable_callback_profile


def _application(settings: Settings):
    profile_path = os.environ.get("GPU_MARKETPLACE_API_CALLBACK_PROFILE")
    authorized = os.environ.get("GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE")
    if profile_path is None and authorized in (None, "0"):
        return create_app(settings)
    if profile_path is None or authorized != "1":
        raise RuntimeError("API callback TEST_PROFILE is incomplete or unauthorized")
    profile = load_disposable_callback_profile(profile_path)
    return create_app(settings, disposable_callback_profile=profile)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    uvicorn.run(
        _application(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
