import pandas as pd

from broker.kotak_scrip_master import resolve_nearest_nse_future


def row(token, expiry, **overrides):
    result = {
        "pExchSeg": "nse_fo",
        "pSymbolName": "NIFTY",
        "pInstType": "FUTIDX",
        "pOptionType": "XX",
        "iPermittedToTrade": "1",
        "pSymbol": str(token),
        "pTrdSymbol": f"NIFTY{token}FUT",
        "lExpiryDate": expiry,
    }
    result.update(overrides)
    return result


def test_selects_nearest_active_nifty_future():
    frame = pd.DataFrame([
        row("10003", "2027-01-28"),
        row("10002", "2026-12-31"),
        row("10001", "2026-12-10"),
    ])

    result = resolve_nearest_nse_future(
        frame, "Nifty 50", today=pd.Timestamp("2026-12-09").date()
    )

    assert result["pSymbol"] == "10001"
    assert result["pExchSeg"] == "nse_fo"


def test_expired_nifty_future_is_excluded():
    frame = pd.DataFrame([
        row("10001", "2026-12-08"),
        row("10002", "2026-12-31"),
    ])

    result = resolve_nearest_nse_future(
        frame, "NIFTY", today=pd.Timestamp("2026-12-09").date()
    )

    assert result["pSymbol"] == "10002"


def test_options_are_excluded_but_permission_zero_future_is_candidate():
    frame = pd.DataFrame([
        row("10001", "2026-12-10", pInstType="OPTIDX", pOptionType="CE"),
        row("10002", "2026-12-11", iPermittedToTrade="0"),
    ])

    result = resolve_nearest_nse_future(
        frame, "NIFTY", today=pd.Timestamp("2026-12-09").date()
    )

    assert result is not None
    assert result["pSymbol"] == "10002"


def test_contract_without_known_permission_flag_is_excluded():
    frame = pd.DataFrame([
        row("10001", "2026-12-10", iPermittedToTrade=""),
    ])

    result = resolve_nearest_nse_future(
        frame, "NIFTY", today=pd.Timestamp("2026-12-09").date()
    )

    assert result is None


def test_rejected_contract_is_excluded():
    frame = pd.DataFrame([
        row("10001", "2026-12-10"),
        row("10002", "2026-12-31"),
    ])

    result = resolve_nearest_nse_future(
        frame,
        "NIFTY",
        today=pd.Timestamp("2026-12-09").date(),
        rejected_symbols={"nse_fo|10001"},
    )

    assert result["pSymbol"] == "10002"
