from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
import json
import pytest
from kis_rebalancer.kr_orders import OrderService, OrderBroker, KST
from kis_rebalancer.config import Credentials, ConfigError
from kis_rebalancer.kis_client import KISError, KISClient
from kis_rebalancer import web

NOW=datetime(2026,12,1,10,tzinfo=KST)
DRAFT={'targets':[{'symbol':'411060','name':'금ETF','weight':'100'}],'cash_mode':'deposit','cash':'0','fee_pct':'0.02'}

class Provider:
    def __init__(self):
        self.clients = {
            kind: SimpleNamespace(creds=Credentials('real', 'key', 'secret', account, product))
            for kind, account, product in [('isa', '12345678', '01'), ('pension', '12345678', '22'),
                                           ('domestic', '87654321', '01')]
        }
        self.balance={'configured':True,'holdings':[],'totals':{'deposit':'100000'},'as_of':NOW.isoformat()}
    def execution_client(self,kind):return self.clients[kind]
    def snapshot(self,kind):return deepcopy(self.balance)
    def account_quotes(self,kind,symbols):return {s:{'price':'10000'} for s in symbols}

class Broker:
    def __init__(self):self.calls=[];self.error=None;self.precheck=None
    def market(self):
        self.calls.append('market')
        if self.precheck=='market':raise ConfigError('closed')
    def pending(self):
        self.calls.append('pending')
        if self.precheck=='pending':raise ConfigError('pending')
    def capacity(self,row):
        self.calls.append('capacity')
        if self.precheck=='capacity':raise ConfigError('capacity')
    def buy_capacity(self,row):
        amount = self.capacity({**row, 'side': 'buy', 'qty': 0})
        return (Decimal('1000000') if amount is None else amount), 1000
    def submit(self,row):
        self.calls.append('submit')
        if self.error:raise self.error
        return '1234'

@pytest.fixture
def rig(tmp_path):
    provider=Provider();broker=Broker();clock=[NOW]
    service=OrderService(provider,tmp_path/'orders',lambda:clock[0],lambda _:broker)
    return service,provider,broker,clock

def execute(s,kind='isa',**kw):
    plan=s.prepare(kind,DRAFT)
    return s.execute(kind,{'plan_id':plan['id'],'symbol':'411060','confirm':{'isa':'ISA 주문','pension':'연금저축 주문','domestic':'국내주식 주문'}[kind],**kw})

@pytest.mark.parametrize('kind',['isa','pension','domestic'])
def test_one_ticket_one_order_with_durable_record_and_correct_account(rig,kind):
    s,p,b,_=rig
    result=execute(s,kind)
    assert result['state']=='accepted' and result['qty']==9 and result['order_no']=='1234'
    assert 'identity' not in result and 'secret' not in json.dumps(result)
    assert result['account'] == p.clients[kind].creds.masked_account
    assert b.calls[-4:]==['market','pending','capacity','submit']
    # A repeat or another row from the consumed plan returns the same receipt.
    again=s.execute(kind,{'plan_id':result['plan_id'],'symbol':'DIFFERENT'})
    assert again==result and b.calls.count('submit')==1
    restarted=OrderService(p,s.directory,broker_factory=lambda _:b)
    assert restarted.execute(kind,{'plan_id':result['plan_id']})==result
    assert next(s.directory.glob('*.json')).stat().st_mode & 0o777==0o600

@pytest.mark.parametrize('kind',['irp','us'])
def test_unsupported_accounts_cannot_prepare_or_execute(rig,kind):
    s,*_=rig
    with pytest.raises(ConfigError):s.prepare(kind,DRAFT)
    with pytest.raises(ConfigError):s.execute(kind,{})

@pytest.mark.parametrize('change',[{'cash_mode':'simulation'}, {'targets':[]}])
def test_simulated_or_invalid_comparison_cannot_order(rig,change):
    s,p,b,_=rig
    with pytest.raises(ConfigError):s.prepare('isa',{**DRAFT,**change})
    assert 'submit' not in b.calls

def test_rejects_wrong_confirmation_changed_account_and_expired_ticket(rig):
    s,p,b,clock=rig;plan=s.prepare('isa',DRAFT)
    data={'plan_id':plan['id'],'symbol':'411060','confirm':'ISA 주문'}
    with pytest.raises(ConfigError):s.execute('isa',{**data,'confirm':'연금저축 주문'})
    clock[0]+=timedelta(seconds=181)
    with pytest.raises(ConfigError):s.execute('isa',data)
    clock[0]=NOW
    p.clients['isa']=SimpleNamespace(creds=Credentials('real','key','secret','87654321','01'))
    with pytest.raises(ConfigError):s.execute('isa',data)
    assert 'submit' not in b.calls

@pytest.mark.parametrize('change',[{'totals':{'deposit':'99999'}},{'holdings':[{'symbol':'411060','qty':'1'}]}])
def test_snapshot_change_requires_a_new_review(rig,change):
    s,p,b,_=rig;plan=s.prepare('isa',DRAFT);p.balance.update(change)
    with pytest.raises(ConfigError):s.execute('isa',{'plan_id':plan['id'],'symbol':'411060','confirm':'ISA 주문'})
    assert 'submit' not in b.calls

@pytest.mark.parametrize('check',['market','pending','capacity'])
def test_live_preconditions_prevent_post(rig,check):
    s,p,b,_=rig;plan=s.prepare('isa',DRAFT);b.precheck=check
    with pytest.raises(ConfigError):s.execute('isa',{'plan_id':plan['id'],'symbol':'411060','confirm':'ISA 주문'})
    assert 'submit' not in b.calls

@pytest.mark.parametrize('error',[TimeoutError(),ValueError('no order number'),KISError('500','server'),KISError('EGW00201','limit')])
def test_uncertain_post_blocks_retry_even_after_restart(rig,error):
    s,p,b,_=rig;b.error=error;r=execute(s)
    assert r['state']=='unknown' and b.calls.count('submit')==1
    restarted=OrderService(p,s.directory,lambda:NOW,lambda _:b)
    with pytest.raises(ConfigError,match='불확실'):restarted.prepare('isa',DRAFT)
    with pytest.raises(ConfigError):restarted.acknowledge('isa',{'id':r['id'],'confirm':'yes'})
    restarted.acknowledge('isa',{'id':r['id'],'confirm':'한투 확인 완료'})
    assert restarted.records('isa')['records'][0]['state']=='externally_checked'
    b.error=None;restarted.prepare('isa',DRAFT)
    assert b.calls.count('submit')==1

def test_rejection_is_not_a_fill_or_unknown(rig):
    s,p,b,_=rig;b.error=KISError('APBK0918','private account text')
    r=execute(s);assert r['state']=='rejected'
    assert 'private account' not in r['message']
    assert s.prepare('isa',DRAFT)['id']!=r['plan_id']

def test_write_failure_prevents_order(rig,monkeypatch):
    s,p,b,_=rig
    def fail(_):raise OSError('disk full')
    monkeypatch.setattr(s,'save',fail)
    with pytest.raises(OSError):execute(s)
    assert 'submit' not in b.calls

def test_post_always_finds_pending_record_on_disk(rig):
    s,p,b,_=rig
    def submit(row):
        assert s.load()[0]['state']=='submitting'
        return '1'
    b.submit=submit
    assert execute(s)['state']=='accepted'

def test_previous_plan_invalidated_when_reprepare_fails(rig):
    s,p,b,_=rig;plan=s.prepare('isa',DRAFT)
    with pytest.raises(ConfigError):s.prepare('isa',{**DRAFT,'cash_mode':'simulation'})
    with pytest.raises(ConfigError):s.execute('isa',{'plan_id':plan['id'],'symbol':'411060','confirm':'ISA 주문'})

@pytest.mark.parametrize('kind', ['domestic', 'isa', 'pension'])
def test_preparing_buy_only_replaces_sell_plan_and_uses_cash_only(rig, kind):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '111111', 'qty': '10'}]
    draft = {**DRAFT, 'targets': [*DRAFT['targets'], {'symbol': '111111', 'weight': '0'}]}

    baseline = service.prepare(kind, draft)
    assert not baseline['no_sell']
    assert [row['side'] for row in baseline['rows']] == ['sell', 'buy']

    # Fresh prices and account data are used again at confirmation.
    provider.balance['holdings'][0]['qty'] = '12'
    plan = service.prepare(kind, {**draft, 'no_sell': True})
    assert plan['no_sell'] and not plan['sale_proceeds_only']
    assert Decimal(plan['buy_budget']) == Decimal('100000')
    assert [(row['symbol'], row['side'], row['qty']) for row in plan['rows']] == [('411060', 'buy', 9)]
    assert plan['id'] != baseline['id'] and service.plans[kind]['id'] == plan['id']

    with pytest.raises(ConfigError, match='주문할 수량이 없습니다'):
        service.prepare(kind, {**draft, 'no_sell': True, 'buy_limit': 0})
    assert kind not in service.plans and 'submit' not in broker.calls


def test_prepare_keeps_percentage_reserve_and_filters_omitted_holdings_with_min_trade(rig):
    service, provider, broker, _ = rig
    provider.balance['totals']['cash_d2'] = '100001'
    provider.balance['holdings'] = [{'symbol': '111111', 'qty': '1'}]
    draft = {**DRAFT, 'cash_mode': 'percent', 'cash': '50', 'fee_pct': 0,
             'unmanaged': 'sell', 'min_trade': 15000}
    plan = service.prepare('domestic', draft)
    assert Decimal(plan['cash']) == 50000 and Decimal(plan['reserve']) == 50001
    assert Decimal(plan['buy_budget']) == 50000
    assert [(row['symbol'], row['side'], row['qty']) for row in plan['rows']] == [('411060', 'buy', 5)]
    assert 'submit' not in broker.calls


class Client:
    creds=Credentials('real','key','secret','12345678','01')
    def __init__(self,outputs):self.outputs=iter(outputs);self.calls=[]
    def request(self,method,path,tr,**kwargs):
        self.calls.append((method,path,tr,kwargs));return next(self.outputs)

ROW={'symbol':'411060','side':'buy','qty':2,'limit_price':'10000'}

def test_cash_order_has_exact_reviewed_limit_and_no_retry():
    c=Client([({'output':{'ODNO':'123'}},{})]);b=OrderBroker(c)
    assert b.submit(ROW)=='123'
    method,path,tr,opts=c.calls[0]
    assert method=='POST' and tr=='TTTC0012U' and opts['retry'] is False
    assert opts['body']['ORD_QTY']=='2' and opts['body']['ORD_UNPR']=='10000'
    assert opts['body']['ORD_DVSN']=='00' and opts['body']['EXCG_ID_DVSN_CD']=='KRX'

@pytest.mark.parametrize('output',[{'nrcvb_buy_amt':'19999','nrcvb_buy_qty':'3'},{'nrcvb_buy_amt':'100000','nrcvb_buy_qty':'1'},{}])
def test_no_margin_capacity_cannot_be_substituted_with_max_credit(output):
    c=Client([({'output':{**output,'max_buy_qty':'100','max_buy_amt':'999999'}},{})])
    with pytest.raises(ConfigError):OrderBroker(c).capacity(ROW)
    assert c.calls[0][3]['params']['ORD_DVSN']=='01'

def test_sell_uses_actual_sellable_quantity():
    c=Client([({'output':{'pdno':'411060','ord_psbl_qty':'1'}},{})])
    with pytest.raises(ConfigError):OrderBroker(c).capacity({**ROW,'side':'sell'})

def test_unfinished_order_blocks_and_incomplete_pages_fail_closed():
    for pages in [[({'output1':[{'rmn_qty':'1'}]}, {})],[({'output1':[]},{'tr_cont':'F'})]]:
        with pytest.raises(ConfigError):OrderBroker(Client(pages),lambda:NOW).pending()

def test_market_requires_open_day_and_time():
    c=Client([({'output':[{'bass_dt':'20261201','opnd_yn':'N'}]}, {})])
    with pytest.raises(ConfigError):OrderBroker(c,lambda:NOW).market()
    with pytest.raises(ConfigError):OrderBroker(Client([]),lambda:NOW.replace(hour=16)).market()

def test_real_http_post_never_retries(tmp_path):
    class Response:
        status_code=200;headers={};text='rate limited'
        def json(self):return {'rt_cd':'1','msg_cd':'EGW00201','msg1':'rate limited'}
    class Session:
        calls=0
        def request(self,*args,**kwargs):self.calls+=1;return Response()
    session=Session();c=KISClient(Client.creds,token_dir=tmp_path,session=session)
    c._token='test';c._token_expires=datetime(2099,1,1);c._min_interval=0
    with pytest.raises(KISError):OrderBroker(c).submit(ROW)
    assert session.calls==1

def test_order_routes_auth_and_kind_gate(tmp_path):
    p=Provider();b=Broker();app=web.WebApp(targets_path=tmp_path/'x.yaml',broker_factory=lambda _:None,account_provider=p,token='test')
    app.kr_orders=OrderService(p,tmp_path/'orders',lambda:NOW,lambda _:b)
    headers={'X-Rebalancer-Token':'test'}
    assert app.handle('POST','/api/domestic/orders/prepare',{},json.dumps(DRAFT).encode()).status==403
    assert app.handle('POST','/api/irp/orders/execute',headers,b'{}').status==404
    response=app.handle('POST','/api/domestic/orders/prepare',headers,json.dumps(DRAFT).encode())
    assert response.status==200
    assert 'submit' not in b.calls

    plan = json.loads(response.body)
    body = {'plan_id': plan['id'], 'symbol': '411060', 'confirm': '국내주식 주문'}
    wrong_account = app.handle('POST', '/api/isa/orders/execute', headers, json.dumps(body).encode())
    assert wrong_account.status == 400
    assert 'submit' not in b.calls
    placed = app.handle('POST', '/api/domestic/orders/execute', headers, json.dumps(body).encode())
    assert placed.status == 200
    assert json.loads(placed.body)['account'] == '87****21-01'
    assert b.calls.count('submit') == 1


def test_kr_orders_appear_in_shared_history_as_krw(rig,tmp_path):
    s,p,b,_=rig;execute(s)
    app=web.WebApp(targets_path=tmp_path/'targets.yaml',broker_factory=lambda _:None,token='test',log_dir=tmp_path/'logs')
    app.kr_orders=s
    response=app.handle('GET','/api/trade-history',{'X-Rebalancer-Token':'test'})
    entry=json.loads(response.body)['entries'][0]
    assert entry['kind']=='isa' and entry['currency']=='KRW' and entry['status']=='accepted'
    assert 'identity' not in entry


@pytest.mark.parametrize('kind', ['domestic', 'isa', 'pension'])
def test_batch_places_all_symbols_sell_first_and_never_replays(rig, kind):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    plan = service.prepare(kind, {**DRAFT, 'targets': DRAFT['targets'] + [
        {'symbol': '005930', 'weight': '0'}, {'symbol': '000660', 'weight': '0'}]})
    submitted = []
    broker.capacity = lambda row: Decimal('200000')
    broker.submit = lambda row: submitted.append(row['symbol']) or str(len(submitted))
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': {'domestic': '국내주식', 'isa': 'ISA', 'pension': '연금저축'}[kind] + ' 전체 주문'}
    result = service.execute(kind, body)
    assert submitted == ['005930'] and result['unsubmitted'] == ['411060']
    broker.sales_filled = lambda *args: True
    service.process_deferred()
    result = service.execute(kind, body)
    assert submitted == ['005930', '411060']
    assert result['unsubmitted'] == []
    assert [r['state'] for r in result['records']] == ['accepted', 'accepted']
    restarted = OrderService(provider, service.directory, broker_factory=lambda _: broker)
    assert restarted.execute(kind, body) == result
    assert len(submitted) == 2


def test_batch_buy_previews_excluded_shares_and_finishes_after_one_affordable_batch(rig):
    service, provider, broker, _ = rig
    broker.buy_capacity = lambda row: (Decimal('60000'), 1000)
    plan = service.prepare('isa', {**DRAFT, 'targets': [
        {'symbol': '411060', 'weight': '50'}, {'symbol': '005930', 'weight': '50'}]})
    assert plan['buy_budget_live'] and Decimal(plan['buy_budget']) == 60000
    assert sum(r['qty'] for r in plan['rows']) == 5
    assert sum(r['qty'] for r in plan['excluded_buys']) == 5
    broker.buy_capacity = lambda row: (Decimal('40000'), 1000)
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': 'ISA 전체 주문'}
    result = service.execute('isa', body)
    assert sum(r['qty'] for r in result['records']) == 3
    assert sum(r['qty'] for r in result['excluded_buys']) == 7
    submitted = broker.calls.count('submit')
    broker.buy_capacity = lambda row: (Decimal('100000'), 1000)
    restarted = OrderService(provider, service.directory, broker_factory=lambda _: broker)
    restarted.process_deferred()
    assert restarted.records('isa')['deferred'][0]['state'] == 'partial'
    assert restarted.execute('isa', body) == result and broker.calls.count('submit') == submitted


def test_empty_affordable_batch_is_recorded_and_cannot_reopen(rig):
    service, _, broker, _ = rig
    plan = service.prepare('isa', DRAFT)
    broker.buy_capacity = lambda row: (Decimal('100000'), 0)
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': 'ISA 전체 주문'}
    result = service.execute('isa', body)
    assert result['records'] == [] and result['excluded_buys'][0]['qty'] == 10
    assert service.records('isa')['execution']['deferred']['state'] == 'partial'
    broker.buy_capacity = lambda row: (Decimal('100000'), 1000)
    service.process_deferred()
    assert service.execute('isa', body) == result and 'submit' not in broker.calls


def test_domestic_cash_and_filled_sale_proceeds_cannot_increase_the_buy_cap(rig):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    plan = service.prepare('pension', {**DRAFT, 'buy_limit': '40000',
                                      'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]})
    assert plan['buy_limit'] == plan['buy_budget'] == '40000'
    assert next(row['qty'] for row in plan['rows'] if row['side'] == 'buy') == 3
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': '연금저축 전체 주문'}
    assert service.execute('pension', body)['unsubmitted'] == ['411060']
    broker.sales_filled = lambda *args: True
    broker.buy_capacity = lambda row: (Decimal('200000'), 100)
    service.process_deferred()
    result = service.execute('pension', body)
    assert sum(r['qty'] for r in result['records'] if r['side'] == 'buy') == 3


@pytest.mark.parametrize('kind, label', [('domestic', '국내주식'), ('isa', 'ISA'), ('pension', '연금저축')])
def test_zero_limit_waits_for_sale_proceeds_and_preserves_prior_buying_power(rig, kind, label):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '10'}]
    available = Decimal(150000)
    broker.buy_capacity = lambda row: (available, 1000)
    plan = service.prepare(kind, {**DRAFT, 'buy_limit': '0',
                                  'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]})
    assert plan['sale_proceeds_only'] and Decimal(plan['buy_budget']) == 99980
    assert [(row['side'], row['qty']) for row in plan['rows']] == [('sell', 10), ('buy', 9)]
    with pytest.raises(ConfigError, match='전체 리밸런싱 주문'):
        service.execute(kind, {'plan_id': plan['id'], 'symbol': '411060', 'confirm': label + ' 주문'})
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': label + ' 전체 주문'}
    service.execute(kind, body)
    broker.sales_filled = lambda *args: True
    service.process_deferred()
    assert service.records(kind)['deferred'][0]['state'] == 'waiting'
    assert broker.calls.count('submit') == 1
    available += Decimal(30000)
    service.process_deferred()
    result = service.execute(kind, body)
    assert [(row['side'], row['qty']) for row in result['records']] == [('sell', 10), ('buy', 2)]
    service.process_deferred()
    assert service.records(kind)['deferred'][0]['state'] == 'partial'
    assert broker.calls.count('submit') == 2


@pytest.mark.parametrize('failure', ['cash', 'timeout'])
def test_batch_reports_remainder_without_replaying_partial_submission(rig, failure):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    plan = service.prepare('isa', {**DRAFT, 'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]})
    broker.capacity = lambda row: Decimal('0')
    if failure == 'timeout':
        broker.error = TimeoutError()
    body = {'plan_id': plan['id'], 'batch': True, 'confirm': 'ISA 전체 주문'}
    result = service.execute('isa', body)
    assert result['unsubmitted'] == ['411060']
    assert result['records'][0]['state'] == ('accepted' if failure == 'cash' else 'unknown')
    assert service.execute('isa', body)['unsubmitted'] == ['411060']
    assert broker.calls.count('submit') == 1


@pytest.mark.parametrize('kind', ['domestic', 'isa', 'pension'])
def test_deferred_buy_survives_restart_and_finishes_after_affordable_buy(rig, kind):
    service, provider, broker, clock = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    draft = {**DRAFT, 'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]}
    plan = service.prepare(kind, draft)
    broker.capacity = lambda row: Decimal('0')
    body = {'plan_id': plan['id'], 'batch': True,
            'confirm': {'domestic': '국내주식 전체 주문', 'isa': 'ISA 전체 주문', 'pension': '연금저축 전체 주문'}[kind]}
    assert '자동 매수 대기' in service.execute(kind, body)['message']
    service = OrderService(provider, service.directory, lambda: clock[0], lambda _: broker)
    with pytest.raises(ConfigError, match='자동 매수 대기'):
        service.prepare(kind, draft)
    view = service.records(kind)['execution']
    assert view['deferred']['state'] == 'waiting' and not view['deferred'].get('sales_filled')
    assert view['unsubmitted'] == ['411060']
    fully_filled = False
    def sales_filled(account, sales, day):
        assert account == kind and day == NOW.date()
        assert sales == [{'symbol': '005930', 'qty': 2, 'order_no': '1234'}]
        return fully_filled
    broker.sales_filled = sales_filled
    service.process_deferred()
    assert broker.calls.count('submit') == 1
    submitted = []
    broker.buy_capacity = lambda row: (Decimal('40000'), 2)
    broker.submit = lambda row: submitted.append(row) or '1235'
    fully_filled = True
    service.process_deferred()
    broker.buy_capacity = lambda row: (Decimal('200000'), 1000)
    service.process_deferred()
    assert submitted == [{**next(row for row in plan['rows'] if row['side'] == 'buy'), 'qty': 2}]
    execution = service.records(kind)['execution']
    assert execution['deferred']['sales_filled'] and execution['deferred']['state'] == 'partial'
    assert execution['excluded_buys'][0]['qty'] == 10
    assert service.execute(kind, body)['excluded_buys'] == execution['excluded_buys']


@pytest.mark.parametrize('stop', ['cancel', 'market_close', 'uncertain'])
def test_deferred_buy_never_resumes_after_stop(rig, stop):
    service, provider, broker, clock = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    plan = service.prepare('isa', {**DRAFT, 'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]})
    broker.capacity = lambda row: Decimal('0')
    service.execute('isa', {'plan_id': plan['id'], 'batch': True, 'confirm': 'ISA 전체 주문'})
    broker.sales_filled = lambda *args: True
    broker.capacity = lambda row: Decimal('200000')
    expected = 1
    if stop == 'cancel':
        service.cancel_deferred('isa', {'id': plan['id']})
    elif stop == 'market_close':
        clock[0] = NOW.replace(hour=15, minute=20)
    else:
        broker.error = TimeoutError()
        expected = 2
    service.process_deferred()
    service.process_deferred()
    assert broker.calls.count('submit') == expected
    assert service.records('isa')['deferred'][0]['state'] == {
        'cancel': 'cancelled', 'market_close': 'expired', 'uncertain': 'stopped'}[stop]


def test_sale_fill_requires_matching_order_and_full_quantity(monkeypatch):
    from kis_rebalancer import fills
    entry = {'date': NOW.date().isoformat(), 'symbol': '005930', 'order_no': '0001234', 'side': 'sell', 'filled_qty': '1'}
    monkeypatch.setattr(fills, 'fetch', lambda *args, **kwargs: ([entry], '', ''))
    broker = OrderBroker(Client([]))
    sales = [{'symbol': '005930', 'qty': 2, 'order_no': '1234'}]
    assert not broker.sales_filled('isa', sales, NOW.date())
    entry.update(filled_qty='2', order_no='5678')
    assert not broker.sales_filled('isa', sales, NOW.date())
    entry.update(order_no='0001234')
    assert broker.sales_filled('isa', sales, NOW.date())


def test_open_orders_route_lists_partial_fills_without_ordering(rig, tmp_path):
    service, provider, _, clock = rig
    pending = {'ord_dt': '20261201', 'odno': '1234', 'pdno': '005930', 'sll_buy_dvsn_cd': '01',
               'ord_qty': '5', 'tot_ccld_qty': '3', 'rmn_qty': '2', 'ord_unpr': '55000', 'ord_tmd': '100100'}
    client = Client([({'output1': [pending, {**pending, 'rmn_qty': '0'},
                                  {**pending, 'odno': '1235', 'cncl_yn': 'Y'},
                                  {**pending, 'odno': '1236', 'rjct_qty': '2'}]}, {})])
    provider.clients['isa'] = client
    service.broker_factory = lambda client: OrderBroker(client, lambda: clock[0])
    app = web.WebApp(targets_path=tmp_path/'targets.yaml', broker_factory=lambda _: None, token='test')
    app.kr_orders = service
    path = '/api/isa/orders/open'
    assert app.handle('GET', path, {}).status == 403
    response = app.handle('GET', path, {'X-Rebalancer-Token': 'test'})
    assert response.status == 200
    assert json.loads(response.body)['orders'] == [{'order_no': '1234', 'symbol': '005930', 'side': 'sell',
        'qty': '5', 'filled_qty': '3', 'remaining_qty': '2', 'price': '55000',
        'date': '2026-12-01', 'time': '100100', 'name': '005930'}]
    assert [call[0] for call in client.calls] == ['GET']


def test_best_price_mode_sells_at_bid_and_buys_at_ask_quoted_after_the_sale(rig):
    service, provider, broker, _ = rig
    provider.balance['holdings'] = [{'symbol': '005930', 'qty': '2'}]
    draft = {**DRAFT, 'price_mode': 'best', 'targets': DRAFT['targets'] + [{'symbol': '005930', 'weight': '0'}]}
    asks = {'411060': '10050'}
    broker.best_quote = lambda symbol: {'bid': '9950', 'ask': asks.get(symbol, '10010')}
    plan = service.prepare('isa', draft)
    assert plan['price_mode'] == 'best'
    assert [(r['side'], r['limit_price']) for r in plan['rows']] == [('sell', '9950'), ('buy', '10050')]
    submitted = []
    broker.capacity = lambda row: Decimal('200000')
    broker.submit = lambda row: submitted.append((row['side'], row['limit_price'])) or str(len(submitted))
    service.execute('isa', {'plan_id': plan['id'], 'batch': True, 'confirm': 'ISA 전체 주문'})
    assert submitted == [('sell', '9950')]
    asks['411060'] = '10100'  # the ask moved while the sale was filling
    broker.sales_filled = lambda *args: True
    service.process_deferred()
    assert submitted[1] == ('buy', '10100')


def test_unknown_price_mode_and_missing_quote_stop_before_ordering(rig):
    service, provider, broker, _ = rig
    with pytest.raises(ConfigError, match='가격 방식'):
        service.prepare('isa', {**DRAFT, 'price_mode': 'market'})
    broker.best_quote = lambda symbol: {'bid': '0', 'ask': None}
    with pytest.raises(ConfigError, match='상대 1호가'):
        service.prepare('isa', {**DRAFT, 'price_mode': 'best'})
    assert 'submit' not in broker.calls and not service.plans


def test_execution_records_show_todays_fills_including_amended_sales(tmp_path):
    today = datetime.now(KST).date().isoformat()
    app = web.WebApp(targets_path=tmp_path / 'absent.yaml', broker_factory=lambda _: None, token='t',
                     account_provider=Provider(), allowed_hosts={'localhost'})
    entries = [
        {'date': today, 'side': 'sell', 'symbol': '305080', 'order_no': '0011', 'filled_qty': '1'},
        {'date': today, 'side': 'sell', 'symbol': '305080', 'order_no': '0099', 'filled_qty': '3'},
        {'date': today, 'side': 'buy', 'symbol': '379800', 'order_no': '0022', 'filled_qty': '15'},
        {'date': '2000-01-01', 'side': 'buy', 'symbol': '069500', 'order_no': '0033', 'filled_qty': '7'},
    ]
    app.execution_history = lambda kind: {'status': 'ok', 'entries': entries}
    at = f'{today}T10:00:00+09:00'
    result = {'execution': {
        'records': [{'side': 'sell', 'symbol': '305080', 'qty': 4, 'order_no': '0011', 'at': at},
                    {'side': 'buy', 'symbol': '379800', 'qty': 40, 'order_no': '0022', 'at': at},
                    {'side': 'buy', 'symbol': '069500', 'qty': 7, 'order_no': '0033', 'at': at}],
        'deferred': {'sales': [{'symbol': '305080', 'qty': 4, 'order_no': '0011', 'amended_order_nos': ['0099']}]}}}
    execution = app._with_execution_fills('domestic', result)['execution']
    assert [r['filled_qty'] for r in execution['records']] == [4, 15, 0]
    assert execution['fills_status'] == 'ok'
    app.execution_history = lambda kind: {'status': 'error', 'entries': entries}
    result['execution'].pop('fills_status')
    for record in result['execution']['records']:
        record.pop('filled_qty')
    execution = app._with_execution_fills('domestic', result)['execution']
    assert execution['fills_status'] == 'unavailable' and 'filled_qty' not in execution['records'][0]


def test_older_execution_does_not_query_fills(tmp_path):
    app = web.WebApp(targets_path=tmp_path / 'absent.yaml', broker_factory=lambda _: None, token='t',
                     account_provider=Provider(), allowed_hosts={'localhost'})
    app.execution_history = lambda kind: pytest.fail('should not query fills')
    result = {'execution': {'records': [{'side': 'buy', 'symbol': 'X', 'qty': 1, 'order_no': '1', 'at': '2000-01-01T10:00:00+09:00'}]}}
    assert app._with_execution_fills('domestic', result) == result
