from __future__ import annotations

from typing import Any

import requests


NTFY_BASE_URL = "https://ntfy.sh"


def send_push(
    topic: str,
    message: str,
    title: str | None = None,
    session: Any = requests,
    base_url: str = NTFY_BASE_URL,
) -> bool:
    """Send a phone push via ntfy. Returns False (never raises) on failure —
    a lost push is a missed trade, not a crashed poller."""
    if not topic:
        return False
    headers = {"Title": title} if title else None
    try:
        response = session.post(
            f"{base_url}/{topic}",
            data=message.encode("utf-8"),
            headers=headers,
            timeout=10,
        )
        response.raise_for_status()
        return True
    except requests.RequestException:
        return False
