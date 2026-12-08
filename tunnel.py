"""Публічний тунель ngrok (Python SDK) і адреса в локальній мережі.

Тунель піднімається всередині процесу сервера, окремий ngrok CLI не потрібен.
Без NGROK_DOMAIN адреса випадкова й змінюється після кожного перезапуску; поточна
показується в журналі та на сторінці /admin.
"""

from __future__ import annotations

import logging
import os
import socket
from typing import Any

log = logging.getLogger(__name__)

_listener: Any = None
_public_url: str | None = None


def start(port: int) -> str | None:
    """Відкриває тунель на 127.0.0.1:port. Повертає публічну адресу або None."""
    global _listener, _public_url
    token = os.getenv("NGROK_AUTHTOKEN", "").strip()
    if not token:
        log.warning("NGROK_AUTHTOKEN не задано: сайт доступний лише локально")
        return None
    try:
        import ngrok
    except ImportError:
        log.error("Бібліотеку ngrok не встановлено: pip install -r requirements.txt")
        return None

    options: dict[str, Any] = {"authtoken": token}
    domain = os.getenv("NGROK_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
    if domain:
        options["domain"] = domain
    try:
        _listener = ngrok.forward(f"127.0.0.1:{port}", **options)
    except Exception as exc:  # noqa: BLE001 — збій тунелю не має зупиняти сервер
        log.error("Не вдалося відкрити тунель ngrok: %s", exc)
        return None
    _public_url = str(_listener.url())
    log.info("Публічна адреса (ngrok): %s", _public_url)
    if not domain:
        log.info("Адреса ngrok випадкова: після перезапуску вона зміниться")
    return _public_url


def stop() -> None:
    """Закриває тунель."""
    global _listener, _public_url
    if _listener is not None:
        try:
            import ngrok

            ngrok.disconnect(_public_url)
        except Exception:  # noqa: BLE001
            pass
    _listener = None
    _public_url = None


def public_url() -> str | None:
    """Поточна адреса ngrok або None."""
    return _public_url


def lan_ip() -> str | None:
    """IP цього комп'ютера в локальній мережі (192.168.x.x тощо).

    UDP-сокет лише обирає маршрут, пакети не надсилаються.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()
    return None if ip.startswith("127.") else ip
