import os

import uvicorn

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.disposable_wallet_payment import load_disposable_wallet_payment_profile
from gpu_marketplace.api.disposable_wallet_profile import load_disposable_wallet_profile
from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.api.disposable_callback_profile import load_disposable_callback_profile


def _application(settings: Settings):
    profile_path = os.environ.get("GPU_MARKETPLACE_API_CALLBACK_PROFILE")
    authorized = os.environ.get("GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE")
    callback_profile = None
    if profile_path is not None or authorized not in (None, "0"):
        if profile_path is None or authorized != "1":
            raise RuntimeError("API callback TEST_PROFILE is incomplete or unauthorized")
        callback_profile = load_disposable_callback_profile(profile_path)

    wallet_path = os.environ.get("GPU_MARKETPLACE_API_WALLET_PROFILE")
    wallet_authorized = os.environ.get("GPU_MARKETPLACE_API_WALLET_DISPOSABLE_TEST_PROFILE")
    wallet_profile = None
    if wallet_path is not None or wallet_authorized not in (None, "0"):
        if wallet_path is None or wallet_authorized != "1":
            raise RuntimeError("API Wallet TEST_PROFILE is incomplete or unauthorized")
        wallet_profile = load_disposable_wallet_profile(wallet_path)

    payment_path = os.environ.get("GPU_MARKETPLACE_API_WALLET_PAYMENT_PROFILE")
    payment_authorized = os.environ.get("GPU_MARKETPLACE_API_WALLET_PAYMENT_DISPOSABLE_TEST_PROFILE")
    payment_profile = None
    if payment_path is not None or payment_authorized not in (None, "0"):
        if payment_path is None or payment_authorized != "1" or wallet_profile is None:
            raise RuntimeError("API Wallet Payment TEST_PROFILE is incomplete or unauthorized")
        payment_profile = load_disposable_wallet_payment_profile(payment_path)

    local_demo_authorized = os.environ.get("GPU_MARKETPLACE_API_LOCAL_DEMO_TEST_PROFILE", "0")
    if local_demo_authorized not in {"0", "1"}:
        raise RuntimeError("API local demo TEST_PROFILE must be 0 or 1")

    if callback_profile is None and wallet_profile is None and payment_profile is None and local_demo_authorized == "0":
        return create_app(settings)

    return create_app(
        settings,
        disposable_callback_profile=callback_profile,
        disposable_wallet_profile=wallet_profile,
        disposable_wallet_payment_profile=payment_profile,
        local_demo_accounts_enabled=local_demo_authorized == "1",
        local_demo_accounts_state_path=os.environ.get("GPU_MARKETPLACE_LOCAL_ACCOUNT_STATE_PATH"),
        local_demo_accounts_database_url=(
            os.environ.get("GPU_MARKETPLACE_MIGRATION_DATABASE_URL")
            if local_demo_authorized == "1"
            else None
        ),
    )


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
