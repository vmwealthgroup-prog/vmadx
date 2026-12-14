from fastapi.testclient import TestClient

import app as app_module

TOKEN = app_module.API_TOKEN


def test_risk_settings_validate_apply_and_persist(monkeypatch):
    trader = app_module.trader
    original_risk = dict(trader.risk_settings)
    original_limits = (trader.settings["max_daily_loss"], trader.settings["lots"], trader.settings["max_lots"])
    saves = []
    monkeypatch.setattr(trader, "_persist", lambda: saves.append(dict(trader.risk_settings)))
    try:
        result = trader.update_risk_settings({
            "daily_loss_limit": "4500",
            "lots_per_set": "3",
            "max_active_sets": "2",
            "allow_reentry": "false",
        })
        assert result["daily_loss_limit"] == 4500.0
        assert result["lots_per_set"] == 3
        assert result["max_active_sets"] == 2
        assert result["allow_reentry"] is False
        assert trader.settings["max_daily_loss"] == 4500.0
        assert trader.settings["lots"] == 3
        assert trader.settings["max_lots"] == 3
        assert saves
    finally:
        trader.risk_settings = original_risk
        trader.settings["max_daily_loss"], trader.settings["lots"], trader.settings["max_lots"] = original_limits


def test_risk_settings_reject_unsafe_values(monkeypatch):
    trader = app_module.trader
    monkeypatch.setattr(trader, "_persist", lambda: None)
    before = dict(trader.risk_settings)
    for payload in (
        {"daily_loss_limit": 0},
        {"daily_loss_limit": "nan"},
        {"lots_per_set": 0},
        {"max_active_sets": 5},
        {"unknown_control": 1},
    ):
        try:
            trader.update_risk_settings(payload)
        except ValueError:
            pass
        else:
            raise AssertionError(f"unsafe payload accepted: {payload}")
    assert trader.risk_settings == before


def test_risk_settings_api_requires_csrf_token_and_returns_saved_values(monkeypatch):
    trader = app_module.trader
    original = dict(trader.risk_settings)
    monkeypatch.setattr(trader, "_persist", lambda: None)
    client = TestClient(app_module.app, base_url="http://127.0.0.1:8000")
    try:
        assert client.get("/api/risk-settings").status_code == 200
        denied = client.post("/api/risk-settings", json={"daily_loss_limit": 3500})
        assert denied.status_code == 403
        response = client.post(
            "/api/risk-settings",
            json={"daily_loss_limit": 3500},
            headers={"X-VMADX-Token": TOKEN},
        )
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["settings"]["daily_loss_limit"] == 3500.0
    finally:
        trader.risk_settings = original
        trader.settings["max_daily_loss"] = original["daily_loss_limit"]
        trader.settings["lots"] = original["lots_per_set"]
        trader.settings["max_lots"] = original["lots_per_set"]
