import json
from decimal import Decimal
import pytest
from kis_rebalancer import irp_plan, web
from kis_rebalancer.config import ConfigError
from kis_rebalancer.domestic import AccountProvider


def snapshot(qty=0, deposit='0'):
    return {'configured':True,'as_of':'2026-11-30T16:30:00+09:00','totals':{'deposit':deposit},
            'holdings':[] if not qty else [{'symbol':'111111','qty':str(qty)}]}


def plan(data, snap=None, prices=None):
    args=irp_plan.validate(data)
    return irp_plan.compare(snap or snapshot(),*args,prices or {t['symbol']:{'price':'10000'} for t in args[0]})


def test_empty_account_can_compare_future_deposit_without_order_identity():
    r=plan({'targets':[{'symbol':'111111','weight':70},{'symbol':'222222','weight':30}],
            'cash_mode':'simulation','cash':1000000,'fee_pct':0})
    assert [x['trade_qty'] for x in r['rows']]==[70,30]
    assert r['simulation'] and r['read_only'] and 'plan_id' not in r
    assert Decimal(r['cash_after'])==0


def test_sell_proceeds_fund_buys_and_fee_budget_is_respected():
    r=plan({'targets':[{'symbol':'111111','weight':0},{'symbol':'222222','weight':100}],
            'fee_pct':'0.02'}, snapshot(100))
    assert r['rows'][0]['trade_qty']==-100
    assert r['rows'][1]['trade_qty']==99
    assert Decimal(r['cash_after'])>=0
    assert sum(Decimal(x['after_pct']) for x in r['rows'])+Decimal(r['cash_after_pct'])==100


def test_nearest_share_rounding_spends_sale_proceeds_like_us_account():
    # 내림이면 6주를 팔고 5주만 사서 1만 원이 남습니다. 미국주식처럼 반올림하면 매도대금을 모두 씁니다.
    r=plan({'targets':[{'symbol':'111111','weight':'49.9'},{'symbol':'222222','weight':'50.1'}],
            'fee_pct':0}, snapshot(10))
    assert [x['trade_qty'] for x in r['rows']]==[-5,5]
    assert Decimal(r['cash_after'])==0


def test_short_budget_buys_the_most_underweight_share_first():
    args=irp_plan.validate({'targets':[{'symbol':'111111','weight':60},{'symbol':'222222','weight':40}],
                            'cash_mode':'simulation','cash':100000,'fee_pct':0})
    r=irp_plan.compare(snapshot(),*args,{'111111':{'price':'10000'},'222222':{'price':'10000'}},
                       buy_limit=Decimal(15000))
    assert [x['trade_qty'] for x in r['rows']]==[1,0]
    assert [x['excluded_buy_qty'] for x in r['rows']]==[5,4]
    assert r['adjusted']


@pytest.mark.parametrize('weight',[101,-1,'NaN','Infinity',True,None])
def test_rejects_invalid_weights(weight):
    with pytest.raises(ConfigError):
        plan({'targets':[{'symbol':'111111','weight':weight}]})


def test_all_holdings_must_be_explicit_and_cash_not_overstated():
    with pytest.raises(ConfigError,match='모든 보유 종목'):
        plan({'targets':[{'symbol':'222222','weight':100}]},snapshot(1))
    with pytest.raises(ConfigError,match='정산예수금보다'):
        plan({'targets':[{'symbol':'111111','weight':100}],'cash_mode':'amount','cash':100},snapshot(1))
    with pytest.raises(ConfigError,match='비어'):
        plan({'targets':[{'symbol':'111111','weight':100}]})


def test_unknown_deposit_is_not_zero_and_missing_price_fails():
    with pytest.raises(ConfigError,match='예수금'):
        plan({'targets':[{'symbol':'111111','weight':100}]},snapshot(1,None))
    with pytest.raises(ConfigError,match='현재가'):
        plan({'targets':[{'symbol':'111111','weight':100}]},snapshot(1),{'111111':{'price':0}})


def test_targets_use_cash_after_pending_settlements_instead_of_raw_deposit():
    snap = snapshot(10, '57000000')
    snap['totals']['cash_d2'] = '22000000'
    targets, mode, cash, fee = irp_plan.validate({
        'targets': [{'symbol': '111111', 'weight': '100'}], 'fee_pct': '0',
    })
    result = irp_plan.compare(snap, targets, mode, cash, fee, {'111111': {'price': '3500000'}},
                              preview=True, buying_power={'111111': (Decimal('21000000'), 6)})
    assert Decimal(result['total']) == Decimal('57000000')
    assert Decimal(result['cash']) == Decimal('22000000')
    assert Decimal(result['buy_budget']) == Decimal('21000000')
    snap['totals']['cash_d2'] = '0'
    assert Decimal(plan({'targets': [{'symbol': '111111', 'weight': '100'}]}, snap)['cash']) == 0
    snap['totals']['cash_d2'] = None
    with pytest.raises(ConfigError, match=r'D\+2 정산예수금'):
        plan({'targets': [{'symbol': '111111', 'weight': '100'}]}, snap)


def test_percentage_cash_uses_whole_won_d2_and_reserves_the_rest():
    snap = snapshot(1, '999999')
    snap['totals']['cash_d2'] = '100001'
    args = irp_plan.validate({'targets': [{'symbol': '111111', 'weight': 0},
                                         {'symbol': '222222', 'weight': 100}],
                              'cash_mode': 'percent', 'cash': '50', 'fee_pct': 0})
    result = irp_plan.compare(snap, *args, {'111111': {'price': '10000'}, '222222': {'price': '10000'}},
                              preview=True, no_sell=True, buying_power={'222222': (Decimal('90001'), 5)})
    assert Decimal(result['cash']) == 50000
    assert Decimal(result['buy_budget']) == 40000
    assert [row['trade_qty'] for row in result['rows']] == [0, 4]
    with pytest.raises(ConfigError, match='사용 비율'):
        irp_plan.validate({'targets': [{'symbol': '111111', 'weight': 0}], 'cash_mode': 'percent', 'cash': 101})


def test_band_and_minimum_trade_skip_small_weight_changes_and_transactions():
    data = {'targets': [{'symbol': '111111', 'weight': 30}, {'symbol': '222222', 'weight': 50}],
            'band_pp': 5, 'min_trade': 160000}
    result = irp_plan.compare(snapshot(10, '200000'), *irp_plan.validate(data),
                              {'111111': {'price': '10000'}, '222222': {'price': '10000'}},
                              **irp_plan.plan_options_from(data))
    assert [row['trade_qty'] for row in result['rows']] == [0, 0]
    assert [row['note'] for row in result['rows']] == ['허용 비중 오차 이내', '최소 거래금액 미만']
    assert Decimal(result['cash_after']) == 200000


@pytest.mark.parametrize(('mode', 'total', 'quantities'), [
    ('ignore', 100000, [('222222', 10)]),
    ('sell', 200000, [('222222', 20), ('111111', -10)]),
])
def test_omitted_holdings_follow_explicit_policy_without_mutating_targets(mode, total, quantities):
    data = {'targets': [{'symbol': '222222', 'weight': 100}], 'unmanaged': mode, 'fee_pct': 0}
    snap = snapshot(10, '100000')
    args = irp_plan.validate(data)
    targets = irp_plan.plan_targets(snap, args[0], mode)
    quotes = {t['symbol']: {'price': '10000'} for t in targets}
    result = irp_plan.compare(snap, *args, quotes, **irp_plan.plan_options_from(data))
    assert Decimal(result['total']) == total
    assert [(row['symbol'], row['trade_qty']) for row in result['rows']] == quantities
    assert result['ignored_symbols'] == (['111111'] if mode == 'ignore' else [])
    assert [target['symbol'] for target in args[0]] == ['222222']


@pytest.mark.parametrize('data', [{'band_pp': 101}, {'min_trade': '0.5'}, {'unmanaged': 'other'}])
def test_invalid_plan_options_are_rejected(data):
    with pytest.raises(ConfigError):
        irp_plan.plan_options_from(data)


def test_cash_target_and_large_budget_finish_with_nonnegative_cash():
    r=plan({'targets':[{'symbol':'111111','weight':70}], 'cash_mode':'simulation','cash':10**12,'fee_pct':1},prices={'111111':{'price':1}})
    assert Decimal(r['cash_after'])>=0 and Decimal(r['cash_target_pct'])==30
    assert r['rows'][0]['trade_qty']==700000000000


def test_irp_buy_limit_caps_cash_plus_sale_proceeds():
    data = {'targets': [{'symbol':'111111','weight':0}, {'symbol':'222222','weight':50},
                        {'symbol':'333333','weight':25}, {'symbol':'444444','weight':25}]}
    targets,mode,cash,fee = irp_plan.validate(data)
    result = irp_plan.compare(snapshot(10,'100000'), targets, mode, cash, fee,
                              {r['symbol']:{'price':'10000'} for r in targets}, preview=True,
                              buy_limit=Decimal('25000'),
                              buying_power={'222222':(Decimal('40000'),1), '333333':(Decimal('40000'),3)})
    sale, *buys = result['rows']
    assert sale['trade_qty'] == -10
    assert sum(row['trade_qty'] for row in buys) == 2
    assert Decimal(result['buy_budget']) == Decimal('25000')
    assert result['adjusted'] and result['read_only'] and 'plan_id' not in result


def test_irp_zero_limit_buys_with_sale_proceeds_like_us_account():
    targets, mode, cash, fee = irp_plan.validate({
        'targets': [{'symbol': '111111', 'weight': 0}, {'symbol': '222222', 'weight': 100}],
    })
    quotes = {r['symbol']: {'price': '10000'} for r in targets}
    # 지금 주문가능현금이 0이어도 매도대금으로 매수 수량을 계획합니다.
    result = irp_plan.compare(snapshot(10, '200000'), targets, mode, cash, fee, quotes, preview=True,
                              buy_limit=Decimal(0), buying_power={'222222': (Decimal(0), 0)})
    sell, buy = result['rows']
    assert result['sale_proceeds_only'] and result['buy_limit'] is None
    assert Decimal(result['cash']) == 0
    assert sell['trade_qty'] == -10 and buy['trade_qty'] == 9
    assert Decimal(result['buy_budget']) == Decimal('99980')
    assert Decimal(result['buys']) <= Decimal(result['sells'])
    assert 'after_sale' not in result and 'buy_now_qty' not in buy


@pytest.mark.parametrize(('deposit', 'limit', 'cash_available', 'expected_qty', 'expected_budget'), [
    ('50000', None, '25000', 2, '25000'),
    ('50000', Decimal('10000'), '50000', 0, '10000'),
    ('50000', Decimal(0), '50000', 0, '0'),
    ('0', None, '0', 0, '0'),
])
def test_buy_only_keeps_holdings_and_respects_cash_fees_and_limits(
    deposit, limit, cash_available, expected_qty, expected_budget
):
    targets, mode, cash, fee = irp_plan.validate({
        'targets': [{'symbol': '111111', 'weight': 0}, {'symbol': '222222', 'weight': 100}],
    })
    quotes = {r['symbol']: {'price': '10000'} for r in targets}
    result = irp_plan.compare(snapshot(10, deposit), targets, mode, cash, fee, quotes, preview=True,
                              buy_limit=limit, no_sell=True, buying_power={'222222': (Decimal(cash_available), 5)})

    kept, buy = result['rows']
    assert result['no_sell'] and not result['sale_proceeds_only']
    assert kept['target_qty'] == 0 and kept['trade_qty'] == 0 and kept['after_qty'] == 10
    assert buy['trade_qty'] == expected_qty and Decimal(result['sells']) == 0
    assert Decimal(result['buy_budget']) == Decimal(expected_budget)
    assert Decimal(result['buys']) + Decimal(result['fees']) <= Decimal(result['buy_budget'])
    assert Decimal(result['cash_after']) >= 0


@pytest.mark.parametrize('no_sell', [False, True])
def test_irp_route_can_exclude_sales_and_never_creates_orders(tmp_path, no_sell):
    class Provider(AccountProvider):
        def snapshot(self, kind):
            assert kind == 'irp'
            return {**snapshot(10, '0'), 'env': 'real'}
        def account_quotes(self, kind, symbols):
            return {s: {'price': '10000'} for s in symbols}
        def irp_buying_power(self, prices, fee):
            return {s: (Decimal(0), 0) for s in prices}
    def forbidden(_): raise AssertionError('Trading broker must not be used')
    app = web.WebApp(targets_path=tmp_path/'absent.yaml', broker_factory=forbidden,
                     account_provider=Provider(), token='test', allowed_hosts={'localhost'})
    data = {'targets': [{'symbol':'111111','weight':0}, {'symbol':'222222','weight':100}], 'buy_limit': 0}
    if no_sell:
        data['no_sell'] = True
    headers = {'Host':'localhost','X-Rebalancer-Token':'test'}
    r = app.handle('POST', '/api/irp/compare', headers, json.dumps(data).encode())
    assert r.status == 200, r.body
    result = json.loads(r.body)
    assert result['no_sell'] is no_sell and result['read_only']
    assert [row['trade_qty'] for row in result['rows']] == ([0, 0] if no_sell else [-10, 9])
    assert app.handle('POST', '/api/irp/orders/prepare', headers, json.dumps(data).encode()).status == 404
    assert app.latest is None and app.executions == {}


@pytest.mark.parametrize('bad_value', [None, 'false', 1])
def test_no_sell_requires_json_boolean(bad_value):
    with pytest.raises(ConfigError, match='매도 없이 매수만'):
        irp_plan.no_sell_from({'no_sell': bad_value})


def test_compare_route_never_creates_executable_plan(tmp_path):
    def forbidden(_): raise AssertionError('Trading broker must not be used')
    app=web.WebApp(targets_path=tmp_path/'absent.yaml',broker_factory=forbidden,
                   account_provider=AccountProvider(demo=True),token='test',allowed_hosts={'localhost'})
    data={'targets':[{'symbol':'305080','weight':50},{'symbol':'379800','weight':50}]}
    headers={'Host':'localhost','X-Rebalancer-Token':'test'}
    response=app.handle('POST','/api/irp/compare',headers,json.dumps(data).encode())
    assert response.status==200, response.body
    assert json.loads(response.body)['read_only']
    assert app.latest is None and app.executions=={}
    assert app.handle('POST','/api/irp/execute',headers,b'{}').status==404
    assert app.handle('POST','/api/irp/compare',{'Host':'localhost'},b'{}').status==403


def test_isa_sheet_defaults_and_separate_comparison_route(tmp_path):
    from pathlib import Path
    raw = (Path(web.__file__).parent / 'static/isa-targets.js').read_text()
    defaults = json.loads(raw.removeprefix('window.ISA_TARGETS = ').rstrip(';\n'))
    targets = defaults['targets']
    assert [(t['symbol'], t['weight']) for t in targets] == [('069500','45'),('305080','25'),('379800','30')]
    assert sum(Decimal(t['weight']) for t in targets) == 100

    class Provider(AccountProvider):
        def snapshot(self, kind):
            assert kind == 'isa'
            return snapshot(deposit='1000000')

        def account_quotes(self, kind, symbols):
            assert kind == 'isa'
            return {s: {'price': '10000'} for s in symbols}

    def forbidden(_): raise AssertionError('Trading broker must not be used')
    app = web.WebApp(targets_path=tmp_path/'absent.yaml', broker_factory=forbidden,
                     account_provider=Provider(), token='test', allowed_hosts={'localhost'})
    headers = {'Host':'localhost','X-Rebalancer-Token':'test'}
    result = app.handle('POST','/api/isa/compare',headers,
                        json.dumps({'targets':targets}).encode())
    assert result.status == 200, result.body
    body = json.loads(result.body)
    assert body['read_only'] and not body['simulation']
    assert len(body['rows']) == 3 and Decimal(body['cash_after']) >= 0
    assert app.latest is None and app.executions == {}
    assert app.handle('POST','/api/isa/execute',headers,b'{}').status == 404
    assert app.handle('POST','/api/isa/compare',{'Host':'localhost'},b'{}').status == 403


@pytest.mark.parametrize('kind',['domestic','pension','irp','isa'])
def test_each_account_compares_only_its_own_balance_and_quotes(tmp_path, kind):
    calls = []
    class Provider(AccountProvider):
        def snapshot(self, requested):
            calls.append(('balance', requested))
            return snapshot(deposit='1000000')
        def account_quotes(self, requested, symbols):
            calls.append(('quotes', requested))
            return {s:{'price':'10000'} for s in symbols}
    def forbidden(_): raise AssertionError('Trading broker must not be used')
    app=web.WebApp(targets_path=tmp_path/'absent.yaml',broker_factory=forbidden,
                   account_provider=Provider(),token='test',allowed_hosts={'localhost'})
    headers={'Host':'localhost','X-Rebalancer-Token':'test'}
    r=app.handle('POST',f'/api/{kind}/compare',headers,
                 json.dumps({'targets':[{'symbol':'411060','weight':'22.5'}]}).encode())
    assert r.status == 200, r.body
    assert calls == [('balance',kind),('quotes',kind)]
    assert app.latest is None and app.executions == {}
    assert app.handle('POST',f'/api/{kind}/execute',headers,b'{}').status == 404
