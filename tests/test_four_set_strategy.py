import pytest
from strategy.four_set_strategy import STRATEGY_SPECS, adx_entry_pattern, adx_exit_pattern, net_points, update_profit_lock

@pytest.mark.parametrize("values,expected", [([45,48,46],True),([40,48,46],False),([49,48,46],False),([45,48,49],False)])
def test_type_a_entry(values,expected): assert adx_entry_pattern("A",values) is expected

@pytest.mark.parametrize("values,expected", [([25,23,24],True),([20,23,24],False),([30,23,24],True),([31,23,24],False)])
def test_type_b_entry(values,expected): assert adx_entry_pattern("B",values) is expected

def test_exit_patterns():
    assert adx_exit_pattern("A",[43,42,40,41])
    assert not adx_exit_pattern("A",[43,42,40,39])
    assert adx_exit_pattern("B",[22,24,26,25])
    assert not adx_exit_pattern("B",[22,24,26,27])

def test_four_set_mapping():
    assert list(STRATEGY_SPECS)==["A_CE","B_CE","A_PE","B_PE"]
    assert [STRATEGY_SPECS[k]["di_filter"] for k in STRATEGY_SPECS]==["PLUS","MINUS","MINUS","PLUS"]
    assert STRATEGY_SPECS["A_CE"]["buy_offset"]==1000
    assert STRATEGY_SPECS["A_PE"]["buy_offset"]==-1000

def test_lock_ratchets():
    p={}
    assert update_profit_lock(p,19.9)==0
    assert update_profit_lock(p,20)==10
    assert update_profit_lock(p,29.9)==10
    assert update_profit_lock(p,30)==20
    assert update_profit_lock(p,41)==30
    assert update_profit_lock(p,25)==30

def test_net_points_formula():
    assert net_points(100,90,70,80)==pytest.approx(-20)
    assert net_points(100,130,70,40)==pytest.approx(60)


def test_four_set_manager_opens_two_paper_legs_with_correct_strikes_and_expiries():
    import datetime as dt
    from types import SimpleNamespace
    from engine.trader import Trader

    bot = Trader()
    class FakeOptions:
        logged_in = True
        def find_option(self, underlying, strike, opt_type, expiry="", min_days=0):
            expiry_date = dt.date(2026, 12, 17) if min_days <= 3 else dt.date(2026, 12, 24)
            return {"trading_symbol": f"NIFTY{expiry_date:%d%b%y}{strike}{opt_type}",
                    "token": str(strike), "lot_size": 65, "expiry_date": expiry_date.isoformat()}
        def ltp(self, token):
            return 100.0 if str(token) == "26000" else 50.0
    bot.kotak = FakeOptions()
    bot.spot = 25000.0
    signal = {"name":"Type A CE","option_type":"CE","adx_type":"A","candle_time":"2026-12-14 10:00"}
    assert bot._enter_strategy_set("A_CE", signal)
    p = bot.strategy_positions["A_CE"]
    assert p["buy_leg"]["strike"] == 26000
    assert p["sell_leg"]["strike"] == 25200
    assert p["buy_leg"]["expiry"] < p["sell_leg"]["expiry"]
    assert p["qty"] == 5 * 65
    assert p["buy_leg"]["open_qty"] == p["sell_leg"]["open_qty"] == 325
    assert bot._exit_strategy_set("A_CE", "test exit", signal["candle_time"])
    assert "A_CE" not in bot.strategy_positions


def test_four_set_risk_cap_limits_simultaneous_sets():
    import datetime as dt
    from engine.trader import IST, Trader
    bot = Trader()
    bot.risk_settings["max_active_sets"] = 2
    bot.spot = 25000
    bot.spot_obs_ts = 9999999999
    bot._spot_fresh = lambda *a, **k: True
    bot.market_open = lambda t: True
    bot.four_set_eval = {"candle_time":"2026-12-14 10:00", "sets":{
        k: {"entry_signal":True,"candle_time":"2026-12-14 10:00"} for k in ("A_CE","B_CE","A_PE","B_PE")
    }}
    entered=[]
    def enter(key, signal):
        entered.append(key)
        bot.strategy_positions[key]={"pnl":0}
        return True
    bot._enter_strategy_set=enter
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,10,0,tzinfo=IST),True,True)
    assert entered == ["A_CE","B_CE"]


def test_four_set_reentry_controls_are_enforced():
    import datetime as dt
    from engine.trader import IST, Trader
    bot=Trader()
    bot.spot=25000
    bot._spot_fresh=lambda *a,**k:True
    bot.market_open=lambda t:True
    candle="2026-12-14 10:05"
    bot.four_set_eval={"candle_time":candle,"sets":{"A_CE":{"entry_signal":True,"candle_time":candle}}}
    bot.risk_settings["allow_reentry"]=False
    bot.strategy_state["A_CE"]["traded_today"]=True
    calls=[]
    bot._enter_strategy_set=lambda *a:calls.append(a)
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,10,5,tzinfo=IST),True,True)
    assert calls==[]
    bot.risk_settings["allow_reentry"]=True
    bot.strategy_state["A_CE"]["traded_today"]=False
    bot.risk_settings["block_same_candle_reentry"]=True
    bot.strategy_state["A_CE"]["last_exit_candle"]=candle
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,10,5,tzinfo=IST),True,True)
    assert calls==[]
