"""Local API credential storage. The real file is excluded from Git."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


DEFAULT_CREDENTIALS: dict[str, Any] = {
    "mouser_search_api_key": "",
    "wurth": {
        "api_key": "",
        "client_id": "",
        "client_secret": "",
        "base_url": "",
        "token_url": "",
    },
}


def ensure_credentials_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    path.write_text(json.dumps(DEFAULT_CREDENTIALS, indent=2), encoding="utf-8")


def load_credentials(path: Path) -> dict[str, Any]:
    ensure_credentials_file(path)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return json.loads(json.dumps(DEFAULT_CREDENTIALS))
    if not isinstance(document, dict):
        return json.loads(json.dumps(DEFAULT_CREDENTIALS))
    return document


def save_mouser_key(path: Path, api_key: str) -> None:
    document = load_credentials(path)
    document["mouser_search_api_key"] = api_key.strip()
    _save(path, document)


def _save(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(document, indent=2), encoding="utf-8")
    temporary.replace(path)
