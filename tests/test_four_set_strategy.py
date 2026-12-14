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
