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
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,10,5,tzinfo=IST),True,True)
    assert entered == ["A_CE","B_CE"]


def test_four_set_reentry_controls_are_enforced():
    import datetime as dt
    from engine.trader import IST, Trader
    bot=Trader()
    bot.spot=25000
    bot._spot_fresh=lambda *a,**k:True
    bot.market_open=lambda t:True
    candle="2026-12-14 10:00"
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

def test_four_set_positions_and_reentry_state_survive_restart():
    from engine.trader import Trader
    bot=Trader()
    bot.strategy_positions["A_CE"]={
        "key":"A_CE","mode":"PAPER","qty":325,"buy_leg":{"symbol":"BUY","open_qty":325},
        "sell_leg":{"symbol":"SELL","open_qty":325},"net_pts":5.0,"pnl":1625.0
    }
    bot.strategy_state["A_CE"]["last_entry_candle"]="2026-12-14 10:00"
    bot.strategy_state["A_CE"]["traded_today"]=True
    bot.settings["underlying"]="BANKNIFTY"
    bot.settings["timeframe"]="15m"
    bot._persist()
    restored=Trader()
    assert restored.strategy_positions["A_CE"]["restored"] is True
    assert restored.strategy_state["A_CE"]["traded_today"] is True
    assert restored.strategy_state["A_CE"]["last_entry_candle"]=="2026-12-14 10:00"
    assert restored.running is False
    assert restored.settings["underlying"]=="NIFTY"
    assert restored.settings["timeframe"]=="5m"


def test_four_set_daily_loss_uses_realised_plus_open_spread_pnl():
    import datetime as dt
    from engine.trader import IST, Trader
    bot=Trader()
    bot.paper_day_pnl=-2500
    bot.strategy_positions["A_CE"]={"key":"A_CE","adx_type":"A","qty":1,"net_pts":-10,
        "pnl":-600,"quote_stale":False,"buy_leg":{"open_qty":1},"sell_leg":{"open_qty":1}}
    closed=[]
    def close(key,reason,candle=None):
        closed.append((key,reason))
        bot.strategy_positions.pop(key,None)
        return True
    bot._exit_strategy_set=close
    bot.four_set_eval={"sets":{},"candle_time":"2026-12-14 11:00"}
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,11,0,tzinfo=IST),False,True)
    assert closed==[("A_CE","Combined daily loss limit")]
    assert bot.halted_reason=="Combined daily loss limit reached"


def test_four_set_net_points_stop_and_target_exit_independently():
    import datetime as dt
    from engine.trader import IST, Trader
    for net,expected in [(-20,"NET_PTS stop (-20)"),(60,"NET_PTS target (+60)")]:
        bot=Trader()
        bot.strategy_positions["B_PE"]={"key":"B_PE","adx_type":"B","qty":1,"net_pts":net,
            "pnl":net,"lock_pts":0,"quote_stale":False,"buy_leg":{"open_qty":1},"sell_leg":{"open_qty":1}}
        calls=[]
        bot._exit_strategy_set=lambda key,reason,candle=None:calls.append(reason) or bot.strategy_positions.pop(key,None) is None
        bot.four_set_eval={"sets":{},"candle_time":"2026-12-14 11:00"}
        bot._tick_four_sets_locked(dt.datetime(2026,12,14,11,0,tzinfo=IST),False,True)
        assert calls==[expected]


def test_four_set_settings_cannot_switch_underlying_or_timeframe():
    from engine.trader import Trader
    bot=Trader()
    with pytest.raises(ValueError,match="fixed to NIFTY"):
        bot.update_settings({"underlying":"BANKNIFTY"})
    with pytest.raises(ValueError,match="5-minute"):
        bot.update_settings({"timeframe":"15m"})


def test_restored_prior_day_spread_is_forced_closed_before_new_entries():
    import datetime as dt
    from engine.trader import IST, Trader
    bot=Trader()
    bot.strategy_positions["A_PE"]={"key":"A_PE","restored":True,"entry_time":"2026-12-11T14:00:00+05:30",
        "net_pts":3,"pnl":195,"quote_stale":False,"buy_leg":{"open_qty":65},"sell_leg":{"open_qty":65}}
    closed=[]
    def close(key,reason,candle=None):
        closed.append((key,reason))
        bot.strategy_positions.pop(key,None)
        return True
    bot._exit_strategy_set=close
    bot.four_set_eval={"sets":{},"candle_time":"2026-12-14 10:00"}
    bot._tick_four_sets_locked(dt.datetime(2026,12,14,10,5,tzinfo=IST),False,False)
    assert closed==[("A_PE","Prior-day restored spread - forced close")]
    assert not bot.strategy_positions
