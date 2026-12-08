from datetime import date
import json
import pytest
from kis_rebalancer.config import Credentials
from kis_rebalancer import fills, history, web

C = Credentials('real', 'test-key', 'test-secret', '12345678', '01')


def raw(**changes):
    return {'ord_dt': '20261130', 'odno': '001', 'pdno': 'IAU', 'sll_buy_dvsn_cd': '02',
            'ft_ord_qty': '9', 'ft_ccld_qty': '2', 'ft_ccld_unpr3': '83.50',
            'ft_ccld_amt3': '167', 'mdia_dvsn_name': 'MTS', **changes}


class Client:
    creds = C
    def __init__(self, pages):
        self.pages, self.calls = iter(pages), []
    def request(self, method, path, tr_id, **kwargs):
        assert method == 'GET'
        assert 'inquire' in path
        self.calls.append((path, tr_id, kwargs))
        return next(self.pages)


def test_partial_execution_uses_actual_quantity_and_price_and_channel():
    e = fills.normalize(raw(), 'us', C)
    assert e['filled_qty'] == '2' and e['fill_price'] == '83.50'
    assert e['channel'] == 'MTS'
    assert C.account_no not in json.dumps(e)
    assert fills.normalize(raw(ft_ccld_qty='0'), 'us', C) is None
    with pytest.raises(ValueError, match='quantity'):
        fills.normalize(raw(ft_ccld_qty='NaN'), 'us', C)


def test_pagination_and_deduplication():
    c = Client([({'output': [raw()], 'ctx_area_fk200': 'a', 'ctx_area_nk200': 'b'}, {'tr_cont':'F'}),
                ({'output': [raw(), raw(odno='002')]}, {})])
    rows, start, end = fills.fetch(c, 'us', date(2026,12,1))
    assert len(rows) == 2
    assert c.calls[1][2]['tr_cont'] == 'N'
    assert c.calls[1][2]['params']['CTX_AREA_NK200'] == 'b'
    assert start == '2026-09-03' and end == '2026-12-01'


def test_incomplete_pagination_never_replaces_saved_records(tmp_path):
    store = fills.FillStore(tmp_path)
    store.path('us', C).write_text(json.dumps({'entries': [dict(id='old', date='2026-01-01')], 'as_of':'old'}))
    c = Client([({'output':[raw()]}, {'tr_cont':'F'})])
    with pytest.raises(ValueError, match='pagination'):
        store.sync(c, 'us')
    assert store.load('us', C)['as_of'] == 'old'


def test_store_replaces_cumulative_fills_not_appending_duplicates(tmp_path):
    store = fills.FillStore(tmp_path)
    for quantity in ['2', '3']:
        store.sync(Client([({'output':[raw(ft_ccld_qty=quantity)]}, {})]), 'us')
    result = store.load('us', C)
    assert len(result['entries']) == 1 and result['entries'][0]['filled_qty'] == '3'
    assert store.path('us', C).stat().st_mode & 0o777 == 0o600
    other = Credentials('real','key','secret','87654321','01')
    assert store.load('us', other)['entries'] == []


def test_domestic_contract_and_no_fabricated_execution_price():
    row = {'ord_dt':'20261201','odno':'2','pdno':'005930','sll_buy_dvsn_cd':'01',
           'tot_ccld_qty':'4','avg_prvs':'60000','tot_ccld_amt':'240000'}
    c=Client([({'output1':[row]}, {})])
    entries,_,_=fills.fetch(c,'isa',date(2026,12,1))
    assert entries[0]['currency']=='KRW' and entries[0]['side']=='sell'
    assert c.calls[0][1]=='TTTC0081R'
    assert c.calls[0][2]['params']['EXCG_ID_DVSN_CD']=='ALL'
    row.pop('avg_prvs');row.pop('tot_ccld_amt');row['ord_unpr']='70000'
    e=fills.normalize(row,'isa',C)
    assert e['fill_price'] is None


def test_irp_uses_dedicated_read_only_endpoint_and_today_scope():
    row={'odno':'2','pdno':'411060','sll_buy_dvsn_cd':'02','tot_ccld_qty':'4','ord_unpr':'10000'}
    c=Client([({'output':[row]}, {})])
    rows,start,end=fills.fetch(c,'irp',date(2026,12,1))
    assert start==end=='2026-12-01'
    assert c.calls[0][1]=='TTTC2201R'
    assert rows[0]['fill_price'] is None and rows[0]['time_basis'].startswith('당일 조회')


def test_irp_repeated_page_keeps_confirmed_fills_and_earlier_archive(tmp_path):
    class IRPClient(Client):
        creds = Credentials('real', 'test-key', 'test-secret', '12345678', '29')
    store = fills.FillStore(tmp_path)
    archive_day = '2026-12-01'
    archived = fills.normalize({'ord_dt':'20261201', 'odno':'old', 'pdno':'411060', 'sll_buy_dvsn_cd':'02',
                               'tot_ccld_qty':'3'}, 'irp', IRPClient.creds)
    store.path('irp', IRPClient.creds).write_text(json.dumps({'entries':[archived], 'as_of':archive_day}))
    row = {'odno':'new', 'pdno':'379800', 'sll_buy_dvsn_cd':'02', 'ord_qty':'4',
           'tot_ccld_qty':'2', 'ord_unpr':'20000', 'pchs_avg_pric':'21000'}
    batch = {'output':[row], 'ctx_area_fk100':'cursor ', 'ctx_area_nk100':'00 '}
    repeated = {'msg_cd':'KIOK0490', 'output':[], 'ctx_area_fk100':'cursor', 'ctx_area_nk100':'00'}
    first = IRPClient([(batch, {'tr_cont':'F'}), (repeated, {'tr_cont':'M'})])
    partial = store.sync(first, 'irp')
    assert partial['status']=='partial' and len(first.calls)==2
    assert {r['order_no'] for r in partial['entries']} == {'old','new'}
    actual = next(r for r in partial['entries'] if r['order_no']=='new')
    assert actual['filled_qty']=='2' and actual['order_qty']=='4' and actual['fill_price'] is None

    empty = IRPClient([(repeated, {'tr_cont':'F'}), (repeated, {'tr_cont':'M'})])
    again = store.sync(empty,'irp')
    assert again['status']=='partial' and again['entries']==partial['entries']
    assert store.sync(IRPClient([({'output':[]}, {})]),'irp')['entries']==partial['entries']


def test_irp_repeated_empty_live_reply_is_not_a_successful_empty_history(tmp_path):
    repeated = {'msg_cd':'KIOK0490', 'output':[], 'ctx_area_fk100':'cursor', 'ctx_area_nk100':'00'}
    client = Client([(repeated, {'tr_cont':'F'}), (repeated, {'tr_cont':'M'})])
    result = fills.FillStore(tmp_path).sync(client, 'irp')
    assert result['status']=='partial' and result['entries']==[]
    assert '확인된 체결은 없습니다' in result['message']


def test_account_returns_do_not_treat_deposits_as_profits():
    def a(cash,cost,pnl):return dict(currency='USD',purchase_value=cost,pnl=pnl,total_value=str(int(cash)+int(cost)+int(pnl)))
    records=[{'date':'2026-11-29','accounts':{'us':a('0','100','10')}},
             {'date':'2026-11-30','accounts':{'us':a('1000','100','10'),'isa':dict(currency='KRW',purchase_value='0',pnl='0')}}]
    result=history.account_returns(records)
    assert [p['return_pct'] for p in result[0]['series']]==['10.0','10.0']
    assert next(x for x in result if x['kind']=='isa')['series'][0]['return_pct'] is None


def test_latest_point_updates_today_without_changing_archived_records():
    records=[{'date':'2026-12-01','accounts':{'us':{'purchase_value':'100','pnl':'10'}}}]
    latest={'as_of':'2026-12-01T02:00:00+09:00','accounts':[{'kind':'us','status':'ok','currency':'USD','totals':{'purchase_value':'100','pnl':'20','total_value':'120'}}]}
    result=history.account_returns(records,latest)
    assert result[0]['series'][0]['return_pct']=='20.0'
    assert records[0]['accounts']['us']['pnl']=='10'


def test_fills_route_requires_token_and_caches_queries(tmp_path):
    app=web.WebApp(targets_path=tmp_path/'targets.yaml',broker_factory=lambda _:None,allowed_hosts={'localhost'},token='secret')
    assert app.handle('GET','/api/fills/us',{'Host':'localhost'}).status==403
    response=app.handle('GET','/api/fills/us',{'Host':'localhost','X-Rebalancer-Token':'secret'})
    assert response.status==200 and json.loads(response.body)['status']=='unavailable'
    assert app._fill_cache['us'][1]['entries']==[]
