"""Characterization of the PB-09 public surface on master 1ca9489."""

import hashlib
import json

from fastapi import routing

from app import handlers, main


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def test_openapi_contract_unchanged():
    assert fingerprint(main.app.openapi()) == "0a303c226656fe439608b12d6a6d65fee9a1e624c0f039a664b21fbc366948cf"


def test_rest_and_websocket_route_registry_unchanged():
    routes = [(route.path, sorted(getattr(route, "methods", []) or []), route.name)
              for route in getattr(routing, "iter_route_contexts", iter)(main.app.routes)
              if (route.path or "").startswith(("/api/", "/ws/"))]
    assert fingerprint(routes) == "ce8651c425ec94b5f34478ec59d5950a2f2596ed0452a7847fe1b600ed8ad122"


def test_command_registry_unchanged():
    commands = {name: {key: handler.__name__ for key, handler in getattr(handlers, name).items()}
                for name in ("HANDLERS", "CAMPAIGN_HANDLERS", "EPHEMERAL")}
    assert fingerprint(commands) == "b17c77e872c9b0752f1260032c1be30a2cfbbf034cd639af992927b88eb7ed6c"
