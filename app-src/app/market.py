import json
import os
from pathlib import Path
import httpx

BASE = "https://api.warframe.market/v2"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
TOKEN_FILE = DATA_HOME / "warframe-trade-desk" / "wfm_session.json"
USER_AGENT = "WarframeInventoryManager/0.4.0 (local inventory reconciliation tool)"
PUBLIC_HEADERS = {"Accept": "application/json", "Language": "en", "Platform": "pc", "Crossplay": "true", "User-Agent": USER_AGENT}


def _clean_token(value: str) -> str:
    value = value.strip()
    for prefix in ("Bearer ", "JWT "):
        if value.lower().startswith(prefix.lower()):
            value = value[len(prefix):].strip()
    if not value or any(ch.isspace() for ch in value):
        raise ValueError("Paste only the JWT token value, not a full header or cookie string.")
    return value


def save_token(value: str) -> None:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps({"token": value}, indent=2), encoding="utf-8")
    try: TOKEN_FILE.chmod(0o600)
    except OSError: pass


def load_token() -> str:
    env_token = os.environ.get("WFM_API_TOKEN", "").strip()
    if env_token: return _clean_token(env_token)
    try: return _clean_token(json.loads(TOKEN_FILE.read_text(encoding="utf-8"))["token"])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError): return ""


def clear_token() -> None:
    try: TOKEN_FILE.unlink()
    except FileNotFoundError: pass


def auth_headers(token: str, mode: str = "bearer") -> dict:
    headers = dict(PUBLIC_HEADERS)
    if mode == "bearer": headers["Authorization"] = f"Bearer {token}"
    else: headers["Cookie"] = f"JWT={token}"
    return headers


async def _request_with_auth(method: str, path: str, *, json_body=None):
    token = load_token()
    if not token: raise RuntimeError("Connect your Warframe.market session first.")
    async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
        last = None
        for mode in ("bearer", "cookie"):
            response = await client.request(method, f"{BASE}{path}", headers=auth_headers(token, mode), json=json_body)
            if response.status_code not in (401, 403):
                response.raise_for_status()
                body = response.json()
                if body.get("error"): raise RuntimeError(str(body["error"]))
                return body.get("data")
            last = response
    raise RuntimeError(f"Warframe.market rejected the saved session (HTTP {last.status_code}). Reconnect your session.")


async def validate_token(value: str) -> tuple[str, dict]:
    token = _clean_token(value)
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        for mode in ("bearer", "cookie"):
            response = await client.get(f"{BASE}/me", headers=auth_headers(token, mode))
            if response.status_code == 200:
                body = response.json()
                if not body.get("error") and isinstance(body.get("data"), dict): return token, body["data"]
            elif response.status_code not in (401, 403):
                raise RuntimeError(f"Warframe.market returned HTTP {response.status_code}: {response.text[:300]}")
    raise RuntimeError("That token was not accepted by /v2/me. Check that you copied the current JWT cookie value.")


async def fetch_item_catalog() -> list[dict]:
    async with httpx.AsyncClient(timeout=35, headers=PUBLIC_HEADERS) as client:
        response = await client.get(f"{BASE}/items")
        response.raise_for_status(); body = response.json()
    if body.get("error"): raise RuntimeError(str(body["error"]))
    if not isinstance(body.get("data"), list): raise RuntimeError("Unexpected /v2/items response.")
    return body["data"]


async def fetch_my_orders():
    data = await _request_with_auth("GET", "/orders/my")
    if not isinstance(data, list): raise RuntimeError("Unexpected /v2/orders/my response.")
    return data


async def fetch_top_orders(slug: str, item_id: str | None = None, variant: dict | None = None) -> dict:
    # Prefer the stable itemId route. Slugs can change and may be stale in a
    # previously cached catalogue; the API documents both forms.
    paths = [f"/orders/itemId/{item_id}/top", f"/orders/item/{slug}/top"] if item_id else [f"/orders/item/{slug}/top"]
    errors = []
    async with httpx.AsyncClient(timeout=20, headers=PUBLIC_HEADERS) as client:
        for path in paths:
            params = {k: v for k, v in (variant or {}).items() if k in {"rank", "charges", "subtype", "amberStars", "cyanStars"} and v is not None}
            response = await client.get(f"{BASE}{path}", params=params)
            if response.status_code == 404 and path != paths[-1]:
                errors.append(f"{path}: HTTP 404")
                continue
            response.raise_for_status()
            body = response.json()
            if body.get("error"):
                raise RuntimeError(f"{path}: {body['error']}")
            data = body.get("data")
            if not isinstance(data, dict):
                raise RuntimeError(f"{path}: unexpected response (expected data.sell/data.buy)")
            sell, buy = data.get("sell", []), data.get("buy", [])
            if not isinstance(sell, list) or not isinstance(buy, list):
                raise RuntimeError(f"{path}: malformed order book")
            return {"sell": sell, "buy": buy}
    raise RuntimeError("; ".join(errors) or "No usable order-book endpoint")


async def update_order(order_id: str, payload: dict):
    return await _request_with_auth("PATCH", f"/order/{order_id}", json_body=payload)


async def delete_order(order_id: str):
    """Permanently delete one of the authenticated user's market orders."""
    return await _request_with_auth("DELETE", f"/order/{order_id}")


async def create_order(payload: dict):
    return await _request_with_auth("POST", "/order", json_body=payload)
