"""Lightweight webhook notification helper for post-run summaries."""

from __future__ import annotations

import requests

from sp_assistant.core.config import NotificationSettings


def send_notification(settings: NotificationSettings, title: str, body: str, success: bool = True) -> bool:
    if not settings.enabled or not settings.webhook_url.strip():
        return False
    if success and not settings.notify_on_success:
        return False
    if not success and not settings.notify_on_failure:
        return False

    payload = {
        "msgtype": "markdown",
        "markdown": {"content": f"### {title}\n{body}"},
        "title": title,
        "content": body,
    }
    try:
        resp = requests.post(settings.webhook_url.strip(), json=payload, timeout=8)
        return 200 <= resp.status_code < 300
    except Exception:
        return False
