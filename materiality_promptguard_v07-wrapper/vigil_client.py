"""Tiny client for sending AI-agent decisions to a local Vigil instance."""
from __future__ import annotations

import os
from typing import Any
import requests


class VigilClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None, timeout: float = 10.0):
        self.base_url = (base_url or os.getenv("VIGIL_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.api_key = api_key or os.getenv("VIGIL_API_KEY")
        self.timeout = timeout
        if not self.api_key:
            raise ValueError("Provide api_key or set VIGIL_API_KEY.")
        self.session = requests.Session()
        self.session.headers.update({"X-Vigil-Key": self.api_key, "Content-Type": "application/json"})

    def log_decision(self, decision: dict[str, Any]) -> dict[str, Any]:
        """Send one completed decision to Vigil and return the ingestion response."""
        response = self.session.post(f"{self.base_url}/api/agent/decisions", json=decision, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def log_decisions(self, decisions: list[dict[str, Any]]) -> dict[str, Any]:
        """Send up to 1,000 completed decisions in one request."""
        response = self.session.post(f"{self.base_url}/api/agent/decisions", json={"decisions": decisions}, timeout=self.timeout)
        response.raise_for_status()
        return response.json()
