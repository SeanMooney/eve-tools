from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from .config import load_tokens, refresh_tokens, save_tokens
from .errors import EveToolsError
from .http import request_json

AUTHORIZE_URL = "https://login.eveonline.com/v2/oauth/authorize"
TOKEN_URL = "https://login.eveonline.com/v2/oauth/token"
READ_ONLY_SCOPES = ("esi-assets.read_assets.v1", "esi-universe.read_structures.v1")
ASSET_SCOPE = " ".join(READ_ONLY_SCOPES)
TRADING_SCOPE = " ".join((
    "esi-markets.read_character_orders.v1", "esi-markets.read_corporation_orders.v1",
    "esi-wallet.read_character_wallet.v1", "esi-wallet.read_corporation_wallets.v1",
))


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _claims(access_token: str) -> dict[str, Any]:
    """Decode claims used as metadata; ESI remains the authority on token validity."""
    try:
        payload = access_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError, json.JSONDecodeError) as exc:
        raise EveToolsError("EVE returned an invalid access token.") from exc


def _character_metadata(access_token: str) -> tuple[int, str | None]:
    claims = _claims(access_token)
    subject = str(claims.get("sub", ""))
    if not subject.startswith("CHARACTER:EVE:"):
        raise EveToolsError("EVE token did not identify a character.")
    try:
        character_id = int(subject.rsplit(":", 1)[1])
    except ValueError as exc:
        raise EveToolsError("EVE token contained an invalid character ID.") from exc
    return character_id, claims.get("name")


def _exchange(form: dict[str, str]) -> dict[str, Any]:
    body, _ = request_json(
        TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urlencode(form).encode("ascii"),
    )
    return body


class _CallbackHandler(BaseHTTPRequestHandler):
    result: dict[str, str]
    event: threading.Event

    def do_GET(self) -> None:  # noqa: N802 (HTTP handler API)
        params = parse_qs(urlparse(self.path).query)
        self.result.update({key: values[0] for key, values in params.items() if values})
        message = b"EVE authorization received. You can close this tab."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(message)))
        self.end_headers()
        self.wfile.write(message)
        self.event.set()

    def log_message(self, _format: str, *args: object) -> None:
        pass


def login(client_id: str, port: int = 8765, *, open_browser: bool = True, trading: bool = False) -> dict[str, Any]:
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    verifier = _base64url(secrets.token_bytes(32))
    challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}
    event = threading.Event()
    handler = type("CallbackHandler", (_CallbackHandler,), {"result": result, "event": event})
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as exc:
        raise EveToolsError(f"Could not listen on {redirect_uri}: {exc}") from exc
    with server:
        query = urlencode({
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "scope": TRADING_SCOPE if trading else ASSET_SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        url = f"{AUTHORIZE_URL}?{query}"
        print(f"Open this URL to authorize your EVE character:\n\n{url}\n")
        if open_browser:
            webbrowser.open(url)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            if not event.wait(300):
                raise EveToolsError("Timed out waiting for EVE authorization.")
        finally:
            server.shutdown()
            thread.join()
    if result.get("state") != state:
        raise EveToolsError("Authorization state did not match; refusing the callback.")
    if "error" in result:
        raise EveToolsError(f"EVE authorization failed: {result['error']}")
    if "code" not in result:
        raise EveToolsError("Authorization callback did not contain a code.")
    tokens = _exchange({
        "grant_type": "authorization_code",
        "code": result["code"],
        "client_id": client_id,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
    })
    character_id, character_name = _character_metadata(tokens["access_token"])
    tokens.update({
        "client_id": client_id,
        "character_id": character_id,
        "character_name": character_name,
        "expires_at": int(time.time()) + int(tokens.get("expires_in", 0)),
        "scope": TRADING_SCOPE if trading else ASSET_SCOPE,
    })
    save_tokens(tokens)
    return tokens


def valid_access(character: str | int | None = None) -> dict[str, Any]:
    tokens = load_tokens(character)
    expires_before = time.time() + 60
    if int(tokens.get("expires_at", 0)) > expires_before:
        return tokens

    def exchange(current):
        refreshed = _exchange({
            "grant_type": "refresh_token",
            "refresh_token": current["refresh_token"],
            "client_id": current["client_id"],
        })
        current.update(refreshed)
        current["expires_at"] = int(time.time()) + int(refreshed.get("expires_in", 0))

    return refresh_tokens(tokens.get("character_id", character), exchange, expires_before=expires_before)
