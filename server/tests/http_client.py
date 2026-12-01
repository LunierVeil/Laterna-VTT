"""Client-side PB-10 protocol adapter; no test environment or server bypass."""

from fastapi.testclient import TestClient as RawTestClient
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class ContextClient(RawTestClient):
    def request(self, method, url, **kwargs):
        path = urlsplit(str(url)).path
        headers = dict(kwargs.pop("headers", {}) or {})
        if path.startswith(("/api/", "/uploads/")) and path not in {"/api/bootstrap", "/api/health", "/openapi.json"}:
            bootstrap_headers = {k: v for k, v in headers.items() if k.lower() == "cookie"}
            boot = super().request("GET", "/api/bootstrap", headers=bootstrap_headers)
            defaults = {"Origin": str(self.base_url).rstrip("/"), "X-Laterna-Request": "1"}
            if boot.status_code == 200:
                data = boot.json()
                defaults.update({"X-Laterna-Campaign-Id": data["campaign_id"],
                                 "X-Laterna-Campaign-Generation": str(data["generation"])})
                if data.get("csrf"):
                    defaults["X-Laterna-CSRF"] = data["csrf"]
            # Explicit case-insensitive caller overrides remain observable.
            lowered = {k.lower(): v for k, v in defaults.items()}
            lowered.update({k.lower(): v for k, v in headers.items()})
            headers = lowered
        return super().request(method, url, headers=headers, **kwargs)

    def websocket_connect(self, url, subprotocols=None, **kwargs):
        boot = super().request("GET", "/api/bootstrap", headers=kwargs.get("headers"))
        if boot.status_code == 200:
            data = boot.json()
            parsed = urlsplit(url)
            query = dict(parse_qsl(parsed.query))
            query.setdefault("campaign_id", data["campaign_id"])
            query.setdefault("generation", str(data["generation"]))
            url = urlunsplit(parsed._replace(query=urlencode(query)))
        return super().websocket_connect(url, subprotocols=subprotocols, **kwargs)
