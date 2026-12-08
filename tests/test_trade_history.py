import json
from kis_rebalancer import trade_history, web
from kis_rebalancer.config import Credentials
from kis_rebalancer.models import OpenOrder, Side
from decimal import Decimal


def test_order_attempts_are_not_fills_or_comparisons(tmp_path):
    log={'started_at':'2026-11-27T02:55:00','env':'real','state':'done','results':[
        {'symbol':'IAU','side':'buy','qty':2,'limit_price':'100','ok':True,'order_no':'1'},
        {'symbol':'IEF','side':'sell','qty':1,'limit_price':'90','ok':False,'message':'[APBK1664] holiday'}],
        'pending_order':{'symbol':'IEF','side':'sell','qty':1,'status':'unknown'},
        'plan':{'rows':[{'symbol':'ASHR','trade_qty':3}]}}
    (tmp_path/'rebalance-one.json').write_text(json.dumps(log))
    result=trade_history.read(tmp_path)
    assert len(result['entries'])==2
    assert {r['symbol']:r['status'] for r in result['entries']}=={'IAU':'accepted','IEF':'rejected'}
    assert all(r['at'].endswith('+09:00') for r in result['entries'])
    assert all('filled' not in r for r in result['entries'])


def test_interrupted_attempt_survives_reload_and_bad_file(tmp_path):
    (tmp_path/'rebalance-bad.json').write_text('{')
    (tmp_path/'rebalance-pending.json').write_text(json.dumps({'started_at':'2026-12-01T02:00:00+09:00',
       'attempt_times':['2026-12-01T02:01:00+09:00'], 'pending_order':{'symbol':'IAU','side':'sell','qty':3,'status':'submitting'}}))
    result=trade_history.read(tmp_path)
    assert result['skipped']==1
    assert result['entries'][0]['status']=='unknown'
    assert result['entries'][0]['time_basis']=='order'
    app=web.WebApp(targets_path=tmp_path/'targets.yaml',log_dir=tmp_path,broker_factory=lambda _:None,token='test',allowed_hosts={'localhost'})
    response=app.handle('GET','/api/trade-history',{'Host':'localhost','X-Rebalancer-Token':'test'})
    assert response.status==200
    assert json.loads(response.body)['entries']==result['entries']


def test_trade_results_join_broker_fills_and_open_orders_without_showing_attempt_only_rows(tmp_path):
    credentials = Credentials('real','key','secret','12345678','01')
    journal = {'interface':'web','kind':'us','env':'real','account':credentials.masked_account,
               'started_at':'2026-12-08T01:00:00+09:00','results':[
                   {'symbol':'IAU','side':'buy','qty':5,'limit_price':'100','ok':True,'order_no':'0001'},
                   {'symbol':'IEF','side':'buy','qty':4,'limit_price':'100','ok':True,'order_no':'2'},
                   {'symbol':'ASHR','side':'buy','qty':4,'limit_price':'100','ok':False}]}
    (tmp_path/'rebalance-one.json').write_text(json.dumps(journal))
    class Client:
        creds = credentials
        calls = 0
        def request(self, method, path, tr_id, **kwargs):
            assert method == 'GET' and path.endswith('inquire-ccnl')
            self.calls += 1
            return {'output': [{'ord_dt':'20261207','odno':'1','pdno':'IAU','sll_buy_dvsn_cd':'02',
                               'ft_ord_qty':'5','ft_ccld_qty':'2','ft_ccld_unpr3':'99'}]}, {}
    class Broker:
        client = Client()
        def open_orders(self):
            return [OpenOrder('0001','IAU',Side.BUY,5,2,3,Decimal('100'),'AMEX','2026-12-07','110000'),
                    OpenOrder('2','IEF',Side.BUY,4,0,4,Decimal('100'),'NASD','2026-12-08','110000')]
    broker = Broker()
    app = web.WebApp(targets_path=tmp_path/'targets.yaml',log_dir=tmp_path,broker_factory=lambda _:broker,token='test')
    headers = {'X-Rebalancer-Token':'test'}
    data = json.loads(app.handle('GET','/api/fills/us',headers).body)
    assert len(data['entries']) == 1 and data['open_status'] == 'ok'
    rows = {r['symbol']:r for r in data['orders']}
    assert set(rows) == {'IAU','IEF'}
    assert rows['IAU']['result'] == 'partial_open' and rows['IAU']['remaining_qty'] == '3'
    assert rows['IAU']['channel'] == '사이트 주문' and rows['IAU']['fill_price'] == '99'
    assert rows['IEF']['result'] == 'open' and rows['IEF']['channel'] == '한투'  # Same number, different day.
    app.handle('GET','/api/fills/us',headers)
    assert broker.client.calls == 1
    assert app.handle('GET','/api/fills/us/refresh',{}).status == 403
    app.handle('GET','/api/fills/us/refresh',headers)
    assert broker.client.calls == 2
