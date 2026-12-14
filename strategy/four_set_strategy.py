"""Four independent, non-repainting NIFTY ADX/DI strategy definitions."""
from __future__ import annotations
import math
import pandas as pd
from strategy.adx_strategy import compute_indicators

STRATEGY_SPECS = {
    "A_CE": {"name":"Type A CE","adx_type":"A","option_type":"CE","di_filter":"PLUS","buy_offset":1000,"sell_offset":200},
    "B_CE": {"name":"Type B CE","adx_type":"B","option_type":"CE","di_filter":"MINUS","buy_offset":1000,"sell_offset":200},
    "A_PE": {"name":"Type A PE","adx_type":"A","option_type":"PE","di_filter":"MINUS","buy_offset":-1000,"sell_offset":-200},
    "B_PE": {"name":"Type B PE","adx_type":"B","option_type":"PE","di_filter":"PLUS","buy_offset":-1000,"sell_offset":-200},
}

def _finite(values):
    return all(value is not None and math.isfinite(float(value)) for value in values)

def adx_entry_pattern(kind, values):
    if len(values)<3 or not _finite(values[:3]): return False
    current, previous, previous2=map(float,values[:3])
    if kind=="A": return current>40 and current<previous and previous>previous2
    if kind=="B": return 20<=current<=30 and current>previous and previous<previous2
    raise ValueError(f"Unknown ADX pattern type: {kind}")

def adx_exit_pattern(kind, values):
    if len(values)<4 or not _finite(values[:4]): return False
    current, previous, previous2, previous3=map(float,values[:4])
    if kind=="A": return current>previous>previous2 and previous2<previous3
    if kind=="B": return current<previous<previous2 and previous2>previous3
    raise ValueError(f"Unknown ADX pattern type: {kind}")

def evaluate_four_sets(candles, *, di_length=14, adx_length=14, atr_length=14):
    if candles is None or candles.empty: raise ValueError("Completed NIFTY candle data is empty")
    indicators=compute_indicators(candles,di_length=di_length,adx_length=adx_length,atr_length=atr_length)
    if len(indicators)<4: raise ValueError("At least four completed candles are required")
    last=indicators.iloc[-1]
    adx_values=indicators["ADX"].tail(4).iloc[::-1].tolist()
    pdi=float(last["PLUS_DI"]) if pd.notna(last["PLUS_DI"]) else None
    mdi=float(last["MINUS_DI"]) if pd.notna(last["MINUS_DI"]) else None
    adx=float(last["ADX"]) if pd.notna(last["ADX"]) else None
    close=float(last["close"]); candle_time=str(indicators.index[-1])
    results={}
    for key,spec in STRATEGY_SPECS.items():
        di_ok=(pdi is not None and mdi is not None and (pdi>mdi if spec["di_filter"]=="PLUS" else mdi>pdi))
        entry_adx_ok=adx_entry_pattern(spec["adx_type"],adx_values)
        exit_now=adx_exit_pattern(spec["adx_type"],adx_values)
        entry=bool(entry_adx_ok and di_ok)
        reason=(f"ADX Type {spec['adx_type']} pattern and DI filter confirmed" if entry else
                "Waiting for valid ADX values" if not _finite(adx_values[:3]) else
                f"ADX Type {spec['adx_type']} entry pattern not met" if not entry_adx_ok else
                f"DI filter not met: {spec['di_filter']} must exceed the other DI")
        results[key]={"key":key,"name":spec["name"],"adx_type":spec["adx_type"],"option_type":spec["option_type"],
          "entry_signal":entry,"exit_signal":bool(exit_now),"reason":reason,"candle_time":candle_time,
          "spot_close":close,"adx":adx,"adx_values":[None if pd.isna(v) else round(float(v),4) for v in adx_values],
          "plus_di":pdi,"minus_di":mdi}
    return {"candle_time":candle_time,"spot_close":close,"adx_values":[None if pd.isna(v) else round(float(v),4) for v in adx_values],
            "plus_di":pdi,"minus_di":mdi,"sets":results}

def update_profit_lock(position, net_pts):
    peak=max(float(position.get("peak_net_pts",float("-inf"))),float(net_pts))
    position["peak_net_pts"]=peak
    lock=0.0 if peak<20 else float(math.floor((peak+1e-9)/10.0)*10.0-10.0)
    position["lock_pts"]=max(float(position.get("lock_pts",0.0)),lock)
    return position["lock_pts"]

def net_points(buy_entry,buy_ltp,sell_entry,sell_ltp):
    return (float(sell_entry)-float(sell_ltp))-(float(buy_entry)-float(buy_ltp))
