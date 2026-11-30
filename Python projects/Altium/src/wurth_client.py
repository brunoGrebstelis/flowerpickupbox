"""Wurth Elektronik API configuration boundary.

Wurth supplies customer-specific endpoint and response documentation only after
approval. This module intentionally reports configuration state without guessing
an endpoint. The eventual HTTP adapter can be added here without changing BOM
parsing, comparison, or report generation.
"""

from __future__ import annotations

from typing import Any


def configuration_status(credentials: dict[str, Any]) -> str:
    wurth = credentials.get("wurth")
    if not isinstance(wurth, dict):
        return "Wurth API not configured: add approved credentials to API/keys.json."
    secret_present = any(
        str(wurth.get(field, "")).strip()
        for field in ("api_key", "client_id", "client_secret")
    )
    if not secret_present:
        return "Wurth API not configured: approval and credentials are still required."
    if not str(wurth.get("base_url", "")).strip():
        return "Wurth credentials are present, but the approved base URL is missing."
    return (
        "Wurth credentials and base URL are present; endpoint response mapping "
        "must be completed from the approved API documentation."
    )
