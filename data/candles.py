"""Timeframe and closed-candle utilities for market data."""
import pandas as pd

MINUTES = {"1m": 1, "2m": 2, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "1d": 1440}


def closed_only(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Drop the still-forming last candle so signals never repaint."""
    if df.empty or interval == "1d":
        return df
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    if df.index[-1] + pd.Timedelta(minutes=MINUTES.get(interval, 5)) > now:
        return df.iloc[:-1]
    return df
