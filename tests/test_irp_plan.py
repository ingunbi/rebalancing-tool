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


def test_cash_target_and_large_budget_finish_with_nonnegative_cash():
    r=plan({'targets':[{'symbol':'111111','weight':70}], 'cash_mode':'simulation','cash':10**12,'fee_pct':1},prices={'111111':{'price':1}})
    assert Decimal(r['cash_after'])>=0 and Decimal(r['cash_target_pct'])==30
    assert r['rows'][0]['trade_qty']==700000000000


@pytest.mark.parametrize('limit,available,expected', [('25000','40000',2), ('40000','19000',1)])
def test_irp_current_plan_uses_live_limits_and_excludes_projected_sale_proceeds(limit, available, expected):
    data = {'targets': [{'symbol':'111111','weight':0}, {'symbol':'222222','weight':50},
                        {'symbol':'333333','weight':25}, {'symbol':'444444','weight':25}]}
    targets,mode,cash,fee = irp_plan.validate(data)
    result = irp_plan.compare(snapshot(10,'100000'), targets, mode, cash, fee,
                              {r['symbol']:{'price':'10000'} for r in targets},
                              buy_limit=Decimal(limit), current_only=True,
                              buying_power={'222222':(Decimal(available),1), '333333':(Decimal(available),3)})
    sales, first, second, unavailable = result['rows']
    assert sales['trade_qty'] == -10
    assert first['buy_now_qty'] <= 1 and first['buy_now_qty'] + second['buy_now_qty'] == expected
    assert unavailable['buy_now_qty'] is None and unavailable['trade_qty'] == 0
    assert Decimal(result['buy_budget']) == min(Decimal(limit), Decimal(available))
    assert Decimal(result['after_sale']['buy_cost']) <= Decimal(limit)
    assert result['read_only'] and 'plan_id' not in result


def test_irp_zero_limit_uses_sale_proceeds_and_preserves_cash():
    targets, mode, cash, fee = irp_plan.validate({
        'targets': [{'symbol': '111111', 'weight': 0}, {'symbol': '222222', 'weight': 100}],
    })
    quotes = {r['symbol']: {'price': '10000'} for r in targets}
    result = irp_plan.compare(snapshot(10, '200000'), targets, mode, cash, fee, quotes,
                              buy_limit=Decimal(0), current_only=True,
                              buying_power={'222222': (Decimal(200000), 20)})
    sell, buy = result['rows']
    assert result['sale_proceeds_only'] and result['buy_limit'] is None
    assert Decimal(result['cash']) == Decimal(result['buy_budget']) == 0
    assert sell['trade_qty'] == -10 and buy['buy_now_qty'] == 0
    assert buy['buy_after_sale_qty'] == 9
    assert Decimal(result['after_sale']['buy_budget']) == Decimal('99980')


def test_irp_post_sale_preview_skips_unaffordable_buy_but_fills_next_symbol():
    data = {'targets': [{'symbol': '111111', 'weight': 0}, {'symbol': '222222', 'weight': 60},
                        {'symbol': '333333', 'weight': 40}]}
    targets, mode, cash, fee = irp_plan.validate(data)
    quotes = {'111111': {'price': '10000'}, '222222': {'price': '20000'}, '333333': {'price': '5000'}}
    result = irp_plan.compare(snapshot(10, '728'), targets, mode, cash, fee, quotes,
                              buy_limit=Decimal(12000), current_only=True,
                              buying_power={symbol: (Decimal(728), 0) for symbol in ('222222', '333333')})
    _, larger_gap, smaller_gap = result['rows']
    assert larger_gap['buy_now_qty'] == smaller_gap['buy_now_qty'] == 0
    assert larger_gap['buy_after_sale_qty'] == 0 and 'after_sale_buy_rank' not in larger_gap
    assert smaller_gap['buy_after_sale_qty'] == 2 and smaller_gap['after_sale_buy_rank'] == 1
    assert Decimal(result['after_sale']['buy_cost']) == Decimal('10002')
    assert Decimal(result['after_sale']['buy_budget']) == Decimal('12000')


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


def test_demo_targets_and_separate_isa_comparison_route(tmp_path):
    from pathlib import Path
    raw = (Path(web.__file__).parent / 'static/isa-targets.js').read_text()
    defaults = json.loads(raw.removeprefix('window.ISA_TARGETS = ').rstrip(';\n'))
    targets = defaults['targets']
    assert [(t['symbol'], t['weight']) for t in targets] == [
        ('069500','45'),('305080','25'),('379800','30')]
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
    assert len(body['rows']) == len(targets) and Decimal(body['cash_after']) >= 0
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
