from __future__ import annotations

from urllib.parse import urlencode

from .auth import valid_access
from .http import request_json

ESI_ROOT = "https://esi.evetech.net"
COMPATIBILITY_DATE = "2026-08-30"


def fetch_assets(character: str | int | None = None) -> tuple[list[dict[str, object]], dict[str, object]]:
    tokens = valid_access(character)
    character_id = int(tokens["character_id"])
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "X-Compatibility-Date": COMPATIBILITY_DATE,
    }
    assets: list[dict[str, object]] = []
    page = 1
    total_pages = 1
    while page <= total_pages:
        query = urlencode({"datasource": "tranquility", "page": page})
        url = f"{ESI_ROOT}/characters/{character_id}/assets/?{query}"
        batch, response_headers = request_json(url, headers=headers)
        assets.extend(batch)
        total_pages = int(response_headers.get("X-Pages", "1"))
        page += 1
    metadata = {
        "character_id": character_id,
        "character_name": tokens.get("character_name"),
        "item_count": len(assets),
        "pages": total_pages,
        "compatibility_date": COMPATIBILITY_DATE,
        "datasource": "tranquility",
    }
    return assets, metadata
