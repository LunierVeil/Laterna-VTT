"""Characterization of the PB-09 public surface on master 1ca9489."""

import hashlib
import json

from fastapi import routing

from app import handlers, main

PB10_PATHS = {"/api/bootstrap", "/api/instance/session", "/api/instance/login",
              "/api/instance/logout", "/api/instance/revoke", "/api/campaigns",
              "/api/campaigns/{campaign_id}/select"}
PB20_PATHS = {"/api/bestiary"}
PB12_PATHS = {"/api/characters/{character_id}"}
PB13_PATHS = {"/api/media/{name}/{variant}"}
PB18_PATHS = {
    "/api/scenes/uvtt/preview",
    "/api/scenes/uvtt/preview/{preview_id}/image",
    "/api/scenes/uvtt/confirm",
    "/api/scenes/uvtt/preview/{preview_id}",
}
ADDITIVE_PATHS = PB10_PATHS | PB20_PATHS | PB12_PATHS | PB13_PATHS | PB18_PATHS


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def test_openapi_contract_unchanged():
    schema = json.loads(json.dumps(main.app.openapi()))
    assert ADDITIVE_PATHS <= schema["paths"].keys()
    for path in ADDITIVE_PATHS:
        del schema["paths"][path]
    # PB-12B1 adds optional safe search query parameter `q` to GET /api/characters.
    chars_get = schema["paths"]["/api/characters"]["get"]
    params = chars_get.pop("parameters", [])
    assert [p["name"] for p in params] == ["q"]
    chars_get["responses"].pop("422", None)
    for name in ("NewCampaign", "OwnerLogin", "UvttConfirmRequest"):
        del schema["components"]["schemas"][name]
    assert fingerprint(schema) == "0a303c226656fe439608b12d6a6d65fee9a1e624c0f039a664b21fbc366948cf"


def test_rest_and_websocket_route_registry_unchanged():
    routes = [(route.path, sorted(getattr(route, "methods", []) or []), route.name)
              for route in getattr(routing, "iter_route_contexts", iter)(main.app.routes)
              if (route.path or "").startswith(("/api/", "/ws/")) and route.path not in ADDITIVE_PATHS]
    assert fingerprint(routes) == "ce8651c425ec94b5f34478ec59d5950a2f2596ed0452a7847fe1b600ed8ad122"


def test_command_registry_unchanged():
    commands = {name: {key: handler.__name__ for key, handler in getattr(handlers, name).items()}
                for name in ("HANDLERS", "CAMPAIGN_HANDLERS", "EPHEMERAL")}
    assert commands["HANDLERS"].pop("scene.lighting") == "scene_lighting"
    assert commands["HANDLERS"].pop("token.state") == "token_state"
    assert commands["CAMPAIGN_HANDLERS"].pop("character.from_srd") == "character_from_srd"
    assert commands["CAMPAIGN_HANDLERS"].pop("acl.set") == "acl_set"
    assert commands["CAMPAIGN_HANDLERS"].pop("grant.create") == "grant_create"
    assert commands["CAMPAIGN_HANDLERS"].pop("grant.revoke") == "grant_revoke"
    assert commands["CAMPAIGN_HANDLERS"].pop("permission.set") == "set_permission"
    assert commands["CAMPAIGN_HANDLERS"].pop("character.transfer_ownership") == "character_transfer_ownership"
    assert fingerprint(commands) == "b17c77e872c9b0752f1260032c1be30a2cfbbf034cd639af992927b88eb7ed6c"


def test_pb13_additive_derivative_contract():
    path = "/api/media/{name}/{variant}"
    schema = main.app.openapi()["paths"][path]
    assert set(schema) == {"get"}
    assert [(p["name"], p["in"], p["required"], p["schema"]["type"])
            for p in schema["get"]["parameters"]] == [
                ("name", "path", True, "string"), ("variant", "path", True, "string")]
    routes = [(sorted(route.methods), route.name) for route in main.app.routes
              if getattr(route, "path", None) == path]
    assert routes == [(["GET"], "media_derivative")]


def test_pb18_additive_uvtt_contract():
    schema = main.app.openapi()
    assert PB18_PATHS <= schema["paths"].keys()
    assert set(schema["paths"]["/api/scenes/uvtt/preview"]) == {"post"}
    assert set(schema["paths"]["/api/scenes/uvtt/preview/{preview_id}/image"]) == {"get"}
    assert set(schema["paths"]["/api/scenes/uvtt/confirm"]) == {"post"}
    assert set(schema["paths"]["/api/scenes/uvtt/preview/{preview_id}"]) == {"delete"}
    confirm_schema = schema["components"]["schemas"]["UvttConfirmRequest"]
    assert set(confirm_schema["properties"]) == {"preview_id", "name", "folder_id"}
    assert confirm_schema["required"] == ["preview_id"]
