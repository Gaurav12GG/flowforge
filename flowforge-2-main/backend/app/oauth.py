"""OAuth2 authorization-code flow with PKCE + automatic token refresh. Works for Google and any generic provider.

Flow:  start() -> user consents at the provider -> provider redirects to /api/oauth/callback -> finish() stores
       access + refresh tokens (encrypted, inside the credential) -> ensure_fresh() refreshes before every use.
"""
import base64
import hashlib
import json
import secrets
import time
import urllib.parse

from . import net
from .nodes import NodeError

GOOGLE = {"auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
          "token_url": "https://oauth2.googleapis.com/token",
          "userinfo": "https://openidconnect.googleapis.com/v1/userinfo"}
GOOGLE_SCOPES = {
    "gmail": ["https://www.googleapis.com/auth/gmail.modify"],
    "sheets": ["https://www.googleapis.com/auth/spreadsheets"],
    "calendar": ["https://www.googleapis.com/auth/calendar"],
    "drive": ["https://www.googleapis.com/auth/drive.readonly"],
}
GOOGLE_SCOPES["all"] = [s for v in list(GOOGLE_SCOPES.values()) for s in v]
STATE_TTL = 600


def provider(cred_type, data):
    if cred_type == "google_oauth2":
        scopes = ["openid", "email"] + GOOGLE_SCOPES.get(data.get("scopeSet") or "gmail", []) + (data.get("extraScopes") or "").split()
        return {"auth_url": GOOGLE["auth_url"], "token_url": GOOGLE["token_url"], "scopes": scopes,
                "extra": {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}}
    if cred_type == "oauth2_generic":
        if not data.get("authUrl") or not data.get("tokenUrl"):
            raise NodeError("Set the Authorization URL and Access token URL first")
        return {"auth_url": data["authUrl"], "token_url": data["tokenUrl"], "scopes": (data.get("scope") or "").split(), "extra": {}}
    raise NodeError("This credential type does not use OAuth2")


def _pkce():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def start(repo, user_id, cred_id, redirect_uri):
    """repo needs: get_credential_row(user_id, cid) -> {type,data}; save_state(state,user_id,cid,verifier)."""
    row = repo.get_credential_row(user_id, cred_id)
    if not row:
        raise NodeError("Credential not found")
    data, prov = row["data"], provider(row["type"], row["data"])
    if not data.get("clientId") or not data.get("clientSecret"):
        raise NodeError("Enter the client ID and client secret and save the credential first")
    state, (verifier, challenge) = secrets.token_urlsafe(32), _pkce()
    repo.save_state(state, user_id, cred_id, verifier)
    q = {"response_type": "code", "client_id": data["clientId"], "redirect_uri": redirect_uri, "scope": " ".join(prov["scopes"]),
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256", **prov["extra"]}
    return prov["auth_url"] + ("&" if "?" in prov["auth_url"] else "?") + urllib.parse.urlencode(q)


def _token_request(url, form):
    body = urllib.parse.urlencode(form).encode()
    try:
        status, _, raw = net.request("POST", url, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, body, 30)
    except (net.BlockedError, OSError) as e:
        raise NodeError(f"Could not reach the token endpoint: {e}")
    try:
        js = json.loads(raw.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        js = {"error": raw.decode("utf-8", "replace")[:200]}
    if status >= 400 or "error" in js:
        raise NodeError(f"{js.get('error', 'token error')}: {js.get('error_description', '')}".strip(": "))
    return js


def finish(repo, code, state, redirect_uri):
    """Exchanges the code for tokens and stores them. Returns the credential id."""
    st = repo.pop_state(state)  # one-time use; None when unknown / expired
    if not st or time.time() - st["created"] > STATE_TTL:
        raise NodeError("This login link expired. Start the connection again.")
    row = repo.get_credential_row(st["user_id"], st["credential_id"])
    if not row:
        raise NodeError("Credential not found")
    data, prov = row["data"], provider(row["type"], row["data"])
    js = _token_request(prov["token_url"], {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                                            "client_id": data["clientId"], "client_secret": data["clientSecret"],
                                            "code_verifier": st["verifier"]})
    data["accessToken"] = js["access_token"]
    data["expiresAt"] = time.time() + int(js.get("expires_in", 3600))
    if js.get("refresh_token"):
        data["refreshToken"] = js["refresh_token"]
    if not data.get("refreshToken"):
        raise NodeError("The provider did not return a refresh token. Remove the app's access in your Google account and connect again.")
    data["grantedScope"] = js.get("scope", "")
    if row["type"] == "google_oauth2":
        try:
            _, _, raw = net.request("GET", GOOGLE["userinfo"], {"Authorization": "Bearer " + data["accessToken"]}, None, 15)
            data["connectedEmail"] = json.loads(raw).get("email", "")
        except Exception:
            pass
    repo.save_credential_data(st["user_id"], st["credential_id"], data)
    return st["credential_id"]


def ensure_fresh(cred_type, data, persist):
    """Returns credential data with a valid accessToken, refreshing (and persisting) when it is about to expire."""
    if not data.get("refreshToken"):
        raise NodeError("This credential is not connected yet. Open Credentials and click “Connect”.")
    if data.get("accessToken") and float(data.get("expiresAt") or 0) - 90 > time.time():
        return data
    prov = provider(cred_type, data)
    try:
        js = _token_request(prov["token_url"], {"grant_type": "refresh_token", "refresh_token": data["refreshToken"],
                                                "client_id": data["clientId"], "client_secret": data["clientSecret"]})
    except NodeError as e:
        if "invalid_grant" in str(e):
            raise NodeError("Google access was revoked or expired. Open Credentials and reconnect.")
        raise
    data = {**data, "accessToken": js["access_token"], "expiresAt": time.time() + int(js.get("expires_in", 3600))}
    if js.get("refresh_token"):
        data["refreshToken"] = js["refresh_token"]
    if persist:
        persist(data)
    return data
