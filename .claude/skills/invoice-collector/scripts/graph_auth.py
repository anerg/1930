"""Sign in to Microsoft Graph as the user (delegated, read-only mail).

The token cache lives in the macOS Keychain, so only the first run needs a
device-code sign-in; later runs refresh silently.
"""
import json
import os
import sys

import msal
from msal_extensions import KeychainPersistence, PersistedTokenCache

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GRAPH = "https://graph.microsoft.com/v1.0"


sys.path.append(os.path.join(ROOT, "..", "..", "..", "tools"))
import settings  # noqa: E402

STATE = str(settings.COLLECTOR)  # the log of what was fetched and decided, and the inbox


def get_token():
    cfg = settings.load()["outlook"]
    settings.make_folders()
    persistence = KeychainPersistence(
        os.path.join(STATE, "token_cache.signal"),
        cfg["keychain"],
        "msgraph-token-cache",
    )
    app = msal.PublicClientApplication(
        cfg["client_id"],
        authority="https://login.microsoftonline.com/" + cfg["tenant_id"],
        token_cache=PersistedTokenCache(persistence),
    )
    accounts = app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(cfg["scopes"], account=accounts[0])
        if result and "access_token" in result:
            return result["access_token"]

    flow = app.initiate_device_flow(scopes=cfg["scopes"])
    if "user_code" not in flow:
        sys.exit("Could not start sign-in: " + json.dumps(flow, indent=2))
    print("SIGN-IN NEEDED", flush=True)
    print("  URL:  " + flow["verification_uri"], flush=True)
    print("  CODE: " + flow["user_code"], flush=True)
    result = app.acquire_token_by_device_flow(flow)  # blocks until done/expired
    if "access_token" not in result:
        sys.exit("Sign-in failed: %s: %s" % (
            result.get("error"), result.get("error_description")))
    print("SIGNED IN", flush=True)
    return result["access_token"]


if __name__ == "__main__":
    get_token()
    print("Token OK")
