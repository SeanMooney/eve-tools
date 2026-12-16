from __future__ import annotations

import json
from decimal import Decimal
from email.message import Message
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import __version__
from .errors import EveToolsError

USER_AGENT = f"eve-tools/{__version__} (personal read-only ESI CLI)"


class EveHTTPError(EveToolsError):
    def __init__(self, status: int, headers: Message, detail: str):
        super().__init__(f"HTTP {status} from EVE: {detail}")
        self.status = status
        self.headers = headers


def request_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 30,
    exact_prices: bool = False,
) -> tuple[Any, Message]:
    request_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    request_headers.update(headers or {})
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response, parse_float=Decimal if exact_prices else float), response.headers
    except HTTPError as exc:
        with exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("error", exc.reason)
            except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
                detail = exc.reason
        raise EveHTTPError(exc.code, exc.headers, detail) from exc
    except URLError as exc:
        raise EveToolsError(f"Could not contact EVE: {exc.reason}") from exc
