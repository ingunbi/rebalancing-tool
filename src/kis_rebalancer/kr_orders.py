"""Domestic stock, ISA and pension cash limit orders. Each reviewed ticket can be sent only once.

Official contracts: examples_llm/domestic_stock/{order_cash,inquire_psbl_order,
inquire_psbl_sell,inquire_daily_ccld,chk_holiday} in KIS open-trading-api.
"""
from copy import deepcopy
from datetime import datetime, timedelta, time
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo

import requests

from .config import ConfigError
from .domestic import settlement_cash
from . import fills, irp_plan
from .kis_client import KISError
from .models import ChangeTarget
from .rebalance import affordable_buys

ORDER_ACCOUNTS = {'domestic': ('국내주식', '01'), 'isa': ('ISA', '01'), 'pension': ('연금저축', '22')}
KINDS = tuple(ORDER_ACCOUNTS)
KST = ZoneInfo('Asia/Seoul')
TTL = 180


PRICE_MODES = ('current', 'best')


class InsufficientFunds(ConfigError):
    pass


def best_price(broker, row):
    """바로 체결되는 상대 1호가: 매도는 매수 1호가, 매수는 매도 1호가."""
    quote = broker.best_quote(row['symbol'])
    price = quote.get('bid' if row['side'] == 'sell' else 'ask')
    try:
        value = Decimal(str(price))
        if not value.is_finite() or value <= 0 or value != int(value):
            raise ValueError
    except (ArithmeticError, ValueError):
        raise ConfigError(f"{row.get('name') or row['symbol']} 상대 1호가를 확인하지 못했습니다. 현재가 주문으로 바꾸거나 다시 시도하세요.") from None
    return str(int(value))


def required_number(value):
    return irp_plan.number(value, '주문 조회 응답')


def identity(client):
    return account_identity(client.creds)


def account_identity(c):
    return hashlib.sha256(f'{c.env}:{c.account_no}:{c.product_code}'.encode()).hexdigest()


def fingerprint(snapshot):
    return sorted((p['symbol'], str(Decimal(p['qty']))) for p in snapshot['holdings'])


class OrderBroker:
    def __init__(self, client, now=None):
        self.client = client
        self.now = now or (lambda: datetime.now(KST))

    def acct(self):
        c = self.client.creds
        return {'CANO': c.account_no, 'ACNT_PRDT_CD': c.product_code}

    def market(self):
        now = self.now().astimezone(KST)
        if now.weekday() >= 5 or not time(9) <= now.time().replace(tzinfo=None) < time(15,20):
            raise ConfigError('KRX 정규장 09:00~15:20(한국시간)에 주문할 수 있습니다. 마감 동시호가 시간은 제외합니다.')
        data,_ = self.client.request('GET','/uapi/domestic-stock/v1/quotations/chk-holiday','CTCA0903R',
                                    params={'BASS_DT':now.strftime('%Y%m%d'),'CTX_AREA_FK':'','CTX_AREA_NK':''})
        rows = data.get('output')
        if not isinstance(rows,list) or not any(r.get('bass_dt')==now.strftime('%Y%m%d') and r.get('opnd_yn')=='Y' for r in rows):
            raise ConfigError('오늘의 개장 여부를 확인하지 못했거나 휴장일입니다.')

    def _pending_rows(self):
        today = self.now().astimezone(KST).date()
        params={**self.acct(),'INQR_STRT_DT':(today-timedelta(days=89)).strftime('%Y%m%d'),
                'INQR_END_DT':today.strftime('%Y%m%d'),'SLL_BUY_DVSN_CD':'00','PDNO':'',
                'CCLD_DVSN':'00','INQR_DVSN':'00','INQR_DVSN_1':'','INQR_DVSN_3':'00',
                'ORD_GNO_BRNO':'','ODNO':'','CTX_AREA_FK100':'','CTX_AREA_NK100':'','EXCG_ID_DVSN_CD':'ALL'}
        cursor_seen=set();cont=''
        for _ in range(100):
            data,headers=self.client.request('GET','/uapi/domestic-stock/v1/trading/inquire-daily-ccld',
                'TTTC0081R' if self.client.creds.is_real else 'VTTC0081R',params=dict(params),tr_cont=cont)
            rows=data.get('output1')
            if not isinstance(rows,list):raise ConfigError('미체결 조회 응답이 올바르지 않습니다.')
            for row in rows:
                if required_number(row.get('rmn_qty'))>0:
                    yield row
            if str(headers.get('tr_cont','')).strip() not in ('F','M'):return
            cursor=(data.get('ctx_area_fk100',''),data.get('ctx_area_nk100',''))
            if cursor in cursor_seen or not any(str(x).strip() for x in cursor):break
            cursor_seen.add(cursor);params['CTX_AREA_FK100'],params['CTX_AREA_NK100']=cursor;cont='N'
        raise ConfigError('미체결 주문의 연속조회를 완료하지 못했습니다.')

    def pending(self):
        if next(self._pending_rows(), None) is not None:
            raise ConfigError('이 계좌에 미체결 주문이 있습니다. 한투 앱에서 체결 또는 취소를 확인한 뒤 다시 비교하세요.')

    def open_orders(self):
        orders = {}
        for row in self._pending_rows():
            if str(row.get('cncl_yn') or '').strip().upper() == 'Y':
                continue
            side = {'01': 'sell', '02': 'buy'}.get(row.get('sll_buy_dvsn_cd'))
            symbol = str(row.get('pdno') or '').strip()
            order_no = str(row.get('odno') or '').strip()
            if not side or not symbol or not order_no:
                raise ConfigError('미체결 주문의 종목 또는 주문번호를 확인할 수 없습니다.')
            quantity = required_number(row.get('ord_qty'))
            filled = required_number(row.get('tot_ccld_qty'))
            rejected = fills.number(row.get('rjct_qty')) or 0
            if filled + rejected >= quantity:
                continue
            key = (row.get('ord_dt'), row.get('ord_gno_brno'), order_no, symbol)
            orders[key] = {'order_no': order_no, 'symbol': symbol, 'side': side,
                           'date': fills.order_date(row.get('ord_dt')), 'time': str(row.get('ord_tmd') or '').strip(),
                           'name': str(row.get('prdt_name') or symbol).strip(),
                           'qty': str(quantity), 'filled_qty': str(filled),
                           'remaining_qty': str(required_number(row.get('rmn_qty'))),
                           'price': str(required_number(row.get('ord_unpr')))}
        return list(orders.values())

    def change_target(self, order_no, symbol, date):
        if date != self.now().astimezone(KST).date().isoformat():
            raise ConfigError('오늘의 미체결 주문을 다시 조회해 주세요.')
        rows, _ = self.client.get_all(
            '/uapi/domestic-stock/v1/trading/inquire-psbl-rvsecncl', 'TTTC0084R',
            {**self.acct(), 'INQR_DVSN_1': '0', 'INQR_DVSN_2': '0', 'CTX_AREA_FK100': '', 'CTX_AREA_NK100': ''},
            list_key='output', ctx_fk='CTX_AREA_FK100', ctx_nk='CTX_AREA_NK100',
        )
        matches = [row for row in rows if row.get('odno') == order_no and row.get('pdno') == symbol]
        if len(matches) != 1:
            raise ConfigError('정정·취소할 수 있는 잔량을 찾지 못했습니다. 미체결 목록을 새로고침해 주세요.')
        row = matches[0]
        qty = required_number(row.get('psbl_qty'))
        side = {'01': 'sell', '02': 'buy'}.get(row.get('sll_buy_dvsn_cd'))
        branch = str(row.get('ord_gno_brno') or '').strip()
        exchange = str(row.get('excg_id_dvsn_cd') or '').strip()
        order_type = str(row.get('ord_dvsn_cd') or '').strip()
        if not side or qty <= 0 or qty != int(qty) or not branch or not order_type or exchange not in ('KRX', 'NXT', 'SOR'):
            raise ConfigError('한투에서 정정·취소에 필요한 주문 정보를 확인하지 못했습니다.')
        return ChangeTarget(order_no, symbol, side, int(qty), required_number(row.get('ord_unpr')),
                            date, exchange, branch, order_type)

    def best_quote(self, symbol, exchange=None):
        # 호가는 KRX 기준입니다. 공식 예제 inquire_asking_price_exp_ccn의 output1 필드를 사용합니다.
        data, _ = self.client.request('GET', '/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn',
                                      'FHKST01010200', params={'FID_COND_MRKT_DIV_CODE': 'J', 'FID_INPUT_ISCD': symbol})
        out = data.get('output1') or {}
        return {'bid': out.get('bidp1'), 'bid_qty': out.get('bidp_rsqn1'),
                'ask': out.get('askp1'), 'ask_qty': out.get('askp_rsqn1')}

    def change_order(self, order, price, *, market=False):
        # 정정은 원주문의 단가 또는 주문구분을 바꿉니다. 시장가(01)는 단가 0으로 보냅니다.
        amend = market or price is not None
        data, _ = self.client.request(
            'POST', '/uapi/domestic-stock/v1/trading/order-rvsecncl', 'TTTC0013U',
            body={**self.acct(), 'KRX_FWDG_ORD_ORGNO': order.branch, 'ORGN_ODNO': order.order_no,
                  'ORD_DVSN': '01' if market else order.order_type, 'RVSE_CNCL_DVSN_CD': '01' if amend else '02',
                  'ORD_QTY': str(order.qty), 'ORD_UNPR': str(int(price)) if price is not None and not market else '0',
                  'QTY_ALL_ORD_YN': 'N', 'EXCG_ID_DVSN_CD': order.exchange, 'CNDT_PRIC': ''},
            retry=False,
        )
        receipt = str((data.get('output') or {}).get('ODNO') or '').strip()
        if not receipt:
            raise ValueError('Missing order change receipt')
        return receipt

    def buy_capacity(self, row):
        data, _ = self.client.request('GET', '/uapi/domestic-stock/v1/trading/inquire-psbl-order',
            'TTTC8908R' if self.client.creds.is_real else 'VTTC8908R',
            params={**self.acct(), 'PDNO': row['symbol'], 'ORD_UNPR': row['limit_price'], 'ORD_DVSN': '01',
                    'CMA_EVLU_AMT_ICLD_YN': 'N', 'OVRS_ICLD_YN': 'N'})
        out = data.get('output') or {}
        return required_number(out.get('nrcvb_buy_amt')), int(required_number(out.get('nrcvb_buy_qty')))

    def capacity(self, row):
        qty = row['qty']
        if row['side']=='buy':
            available, orderable = self.buy_capacity(row)
            if orderable < qty or available < Decimal(row['limit_price']) * qty:
                raise InsufficientFunds('미수 없는 주문가능금액 또는 매수가능수량이 부족합니다. 매도 체결 후 다시 비교하세요.')
            return available
        else:
            data,headers=self.client.request('GET','/uapi/domestic-stock/v1/trading/inquire-psbl-sell','TTTC8408R',
                params={**self.acct(),'PDNO':row['symbol']})
            out=data.get('output');rows=out if isinstance(out,list) else [out]
            matches=[r for r in rows if isinstance(r,dict) and r.get('pdno')==row['symbol']]
            if len(matches)!=1 or str(headers.get('tr_cont','')).strip() in ('F','M'):
                raise ConfigError('매도가능수량을 확인하지 못했습니다.')
            if required_number(matches[0].get('ord_psbl_qty'))<qty:
                raise ConfigError('실제 매도가능수량이 계획보다 적습니다. 다시 비교하세요.')

    def sales_filled(self, kind, sales, day):
        entries, _, _ = fills.fetch(self.client, kind, today=day, start=day)
        for sale in sales:
            # 가격 정정된 매도는 원주문과 정정 주문의 체결을 합칩니다.
            numbers = {n.lstrip('0') for n in [sale['order_no'], *sale.get('amended_order_nos', [])]}
            filled = {}
            for entry in entries:
                number = entry['order_no'].lstrip('0')
                if (entry['date'] == day.isoformat() and entry['side'] == 'sell'
                        and entry['symbol'] == sale['symbol'] and number in numbers):
                    if number in filled:
                        return False
                    filled[number] = Decimal(entry['filled_qty'])
            if sum(filled.values(), Decimal(0)) < sale['qty']:
                return False
        return bool(sales)

    def submit(self, row):
        # Never replay a POST, including on throttling or token errors.
        tr=('TTTC0012U' if row['side']=='buy' else 'TTTC0011U')
        if not self.client.creds.is_real:tr='V'+tr[1:]
        data,_=self.client.request('POST','/uapi/domestic-stock/v1/trading/order-cash',tr,
            body={**self.acct(),'PDNO':row['symbol'],'ORD_DVSN':'00','ORD_QTY':str(row['qty']),
                  'ORD_UNPR':row['limit_price'],'EXCG_ID_DVSN_CD':'KRX',
                  'SLL_TYPE':'01' if row['side']=='sell' else '', 'CNDT_PRIC':''},retry=False)
        out=data.get('output') or {}
        no=str(out.get('ODNO') or out.get('odno') or '').strip()
        if not no:raise ValueError('Missing order number')
        return no


class OrderService:
    def __init__(self, provider, directory, now=None, broker_factory=OrderBroker):
        self.provider=provider;self.directory=Path(directory)
        self.now=now or (lambda:datetime.now(KST));self.broker_factory=broker_factory;self.plans={}
        self.demo = getattr(provider, 'demo', False)
        self._demo_records = {}
        self._demo_jobs = {}

    def client(self, kind):
        if kind not in KINDS:
            raise ConfigError('국내주식 일반계좌, ISA, 연금저축에서 주문할 수 있습니다.')
        if self.demo:
            return self.provider.demo_order_broker(kind)
        label, product_code = ORDER_ACCOUNTS[kind]
        client=self.provider.execution_client(kind)
        if client is None:raise ConfigError('데모 계좌에서는 실제 주문을 지원하지 않습니다.')
        if client.creds.product_code != product_code:
            raise ConfigError(f'{label} 주문에는 상품코드 {product_code} 계좌가 필요합니다.')
        return client

    def broker_for(self, client):
        return client if self.demo else self.broker_factory(client)

    def load(self):
        if self.demo:
            return deepcopy(list(self._demo_records.values()))
        rows=[]
        for p in self.directory.glob('*.json'):
            try:
                row=json.loads(p.read_text())
                if not isinstance(row,dict) or 'identity' not in row or 'state' not in row:raise ValueError()
                rows.append(row)
            except (ValueError,OSError):raise ConfigError('주문 기록을 읽지 못해 새 주문을 막았습니다.') from None
        return rows

    def save(self, row, *, queue=False):
        if self.demo:
            store = self._demo_jobs if queue else self._demo_records
            store[row['id']] = deepcopy(row)
            return
        directory = self.directory / 'deferred' if queue else self.directory
        directory.mkdir(parents=True, exist_ok=True)
        path=directory/(row['id']+'.json');tmp=path.with_suffix('.tmp')
        fd=os.open(tmp,os.O_CREAT|os.O_WRONLY|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as f:
            json.dump(row,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)

    def public(self, row):
        return {k:v for k,v in row.items() if k!='identity'}

    def open_orders(self, kind):
        client = self.client(kind)
        return {'orders': self.broker_for(client).open_orders(), 'management_enabled': client.creds.is_real}

    def records(self, kind):
        client = self.client(kind)
        ident = identity(client)
        records = sorted((r for r in self.load() if r['kind'] == kind and r['identity'] == ident),
                         key=lambda r: r['at'], reverse=True)
        if self.demo:
            fills = {row['order_no'] for row in client.executions()}
            records = [{**row, 'filled': row['order_no'] in fills,
                        'filled_qty': row['qty'] if row['order_no'] in fills else 0} for row in records]
        jobs = [job for job in self.queued() if job['kind'] == kind and job['identity'] == ident]
        execution = None
        latest = records[0] if records else None
        job = next((job for job in jobs if (latest and job['id'] == latest['plan_id']) or
                    (job.get('at') and (not latest or job['at'] >= latest['at']))), None)
        if latest or job:
            plan_id = job['id'] if job else latest['plan_id']
            group = [row for row in records if row['plan_id'] == plan_id]
            result = self.job_result(job, group) if job else self.batch_result(group, latest.get('batch_symbols', [latest['symbol']]))
            source = group[0] if group else job
            execution = {**result, 'env': source['env'], 'account': source['account'],
                         'deferred': self.public(job) if job else None}
            if self.demo:
                execution['fills_status'] = 'ok'
        return {'records': [self.public(row) for row in records[:30]],
                'deferred': [self.public(job) for job in jobs[:10]], 'execution': execution}

    def queued(self):
        if self.demo:
            return deepcopy(list(reversed(self._demo_jobs.values())))
        return [json.loads(path.read_text()) for path in sorted(
            (self.directory / 'deferred').glob('*.json'), key=lambda path: path.stat().st_mtime, reverse=True)]

    def blocked(self, client):
        self.blocked_account(identity(client))

    def blocked_account(self, account):
        if any(job['identity'] == account and job['state'] == 'waiting' for job in self.queued()):
            raise ConfigError('자동 매수 대기 중입니다. 대기 상태를 확인하거나 취소한 뒤 새 주문안을 준비하세요.')
        if any(r['identity']==account and r['state'] in ('submitting','unknown') for r in self.load()):
            raise ConfigError('접수 여부가 불확실한 주문이 있습니다. 주문 기록에서 한투 앱 확인을 마쳐야 새 주문이 가능합니다.')

    def compare(self, kind, snapshot, targets, mode, cash, fee, quotes, *, broker=None, buy_limit=None,
                no_sell=False, **plan_options):
        result = irp_plan.compare(snapshot, targets, mode, cash, fee, quotes, preview=True,
                                  buy_limit=buy_limit, no_sell=no_sell, **plan_options)
        buys = [row for row in result['rows'] if row['trade_qty'] > 0 or row.get('excluded_buy_qty')]
        if mode == 'simulation' or not buys or (broker is None and snapshot.get('env') not in ('real', 'mock', 'demo')):
            return result
        try:
            broker = broker or self.broker_for(self.client(kind))
            power = {row['symbol']: broker.buy_capacity({'symbol': row['symbol'],
                                                        'limit_price': str(int(Decimal(row['price'])))}) for row in buys}
        except (ConfigError, KISError, requests.RequestException):
            return result
        return irp_plan.compare(snapshot, targets, mode, cash, fee, quotes, preview=True,
                                buying_power=power, buy_limit=buy_limit, no_sell=no_sell, **plan_options)

    def prepare(self,kind,data):
        self.plans.pop(kind,None)
        price_mode = data.get('price_mode', 'current')
        if price_mode not in PRICE_MODES:
            raise ConfigError('주문 가격 방식을 확인하세요.')
        targets,mode,cash,fee=irp_plan.validate(data)
        buy_limit=irp_plan.buy_limit_from(data)
        no_sell=irp_plan.no_sell_from(data)
        plan_options=irp_plan.plan_options_from(data)
        if mode=='simulation':raise ConfigError('가상 현금 비교에서는 주문할 수 없습니다.')
        client=self.client(kind);self.blocked(client)
        broker=self.broker_for(client);broker.pending()
        snapshot=self.provider.snapshot(kind)
        quote_targets=irp_plan.plan_targets(snapshot, targets, plan_options['unmanaged'])
        quotes=self.provider.account_quotes(kind,[t['symbol'] for t in quote_targets])
        result=self.compare(kind,snapshot,targets,mode,cash,fee,quotes,broker=broker,
                            buy_limit=buy_limit,no_sell=no_sell, **plan_options)
        settled_cash = settlement_cash(snapshot['totals'])
        rows=[]
        for row in result['rows']:
            if not row['trade_qty']:continue
            price=Decimal(row['price'])
            if price!=int(price):raise ConfigError('원화 지정가가 정수가 아닙니다. 다시 조회하세요.')
            rows.append({'symbol':row['symbol'],'name':row['name'],'side':'buy' if row['trade_qty']>0 else 'sell',
                         'qty':abs(row['trade_qty']),'limit_price':str(int(price))})
        rows.sort(key=lambda r: r['side'] != 'sell')
        if not rows:raise ConfigError('현재 비교 결과에 주문할 수량이 없습니다.')
        if price_mode == 'best':
            for row in rows:
                row['limit_price'] = best_price(broker, row)
        plan={'id':secrets.token_hex(16),'kind':kind,'identity':identity(client),
              'account':client.creds.masked_account,'env':client.creds.env,'at':self.now().isoformat(),
              'expires_at':(self.now()+timedelta(seconds=TTL)).isoformat(),'rows':rows,
              'fingerprint':fingerprint(snapshot),'settled_cash':settled_cash,'fee':fee,
              'cash': result['cash'], 'reserve': str(Decimal(settled_cash) - Decimal(result['cash'])),
              'buy_budget': result['buy_budget'], 'buy_budget_live': result['buy_budget_live'],
              'buy_limit': result['buy_limit'], 'price_mode': price_mode,
              'sale_proceeds_only': result['sale_proceeds_only'], 'no_sell': result['no_sell'],
              'excluded_buys': [{'symbol': row['symbol'], 'name': row['name'], 'qty': row['excluded_buy_qty']}
                                for row in result['rows'] if row.get('excluded_buy_qty')]}
        if identity(self.client(kind))!=identity(client):raise ConfigError('계좌 설정이 변경됐습니다. 다시 준비하세요.')
        self.plans[kind]=plan
        return {k:v for k,v in self.public(plan).items() if k not in ('fingerprint','settled_cash','fee')}

    def execute(self,kind,data):
        client=self.client(kind)
        plan_id=data.get('plan_id');symbol=data.get('symbol')
        batch = data.get('batch') is True
        saved = [record for record in self.load() if record['plan_id'] == plan_id
                 and record['identity'] == identity(client) and record['kind'] == kind]
        job = next((job for job in self.queued() if job['id'] == plan_id
                    and job['identity'] == identity(client) and job['kind'] == kind), None)
        if job:
            return self.job_result(job, saved)
        if saved:
            if 'batch_symbols' in saved[0]:
                return self.batch_result(saved, saved[0]['batch_symbols'])
            return self.public(saved[0])
        plan=self.plans.get(kind)
        if not plan or plan['id']!=plan_id or plan['identity']!=identity(client):
            raise ConfigError('주문안이 만료되었거나 계좌가 바뀌었습니다. 다시 준비하세요.')
        if self.now()>=datetime.fromisoformat(plan['expires_at']):raise ConfigError('3분이 지났습니다. 주문안을 다시 준비하세요.')
        action = '전체 주문' if batch else '주문'
        expected = f'{ORDER_ACCOUNTS[kind][0]} {action}'
        if data.get('confirm')!=expected:raise ConfigError(f'확인 문구로 {expected}을 입력하세요.')
        rows = plan['rows'] if batch else [r for r in plan['rows'] if r['symbol'] == symbol]
        if not rows:
            raise ConfigError('주문안에 없는 종목입니다.')
        self.blocked(client);broker=self.broker_for(client);broker.market();broker.pending()
        snapshot=self.provider.snapshot(kind)
        if fingerprint(snapshot)!=plan['fingerprint'] or settlement_cash(snapshot['totals'])!=plan['settled_cash']:
            self.plans.pop(kind,None)
            raise ConfigError('잔고 또는 현금이 바뀌었습니다. 다시 비교하고 주문안을 준비하세요.')
        if batch:
            return self.execute_batch(kind, client, broker, plan)
        row = rows[0]
        if plan['sale_proceeds_only'] and row['side'] == 'buy':
            raise ConfigError('매도대금만 사용할 때는 전체 리밸런싱 주문으로 매도와 매수를 함께 준비하세요.')
        broker.capacity(row)
        if identity(self.client(kind))!=identity(client):raise ConfigError('계좌 설정이 변경돼 주문을 중단했습니다.')
        return self.public(self.submit_row(kind, client, broker, plan_id, row, fee=plan['fee']))

    def execute_batch(self, kind, client, broker, plan):
        rows = plan['rows']
        symbols = [row['symbol'] for row in rows]
        buys = [row for row in rows if row['side'] == 'buy']
        reserve = Decimal(plan['reserve'])
        if plan['sale_proceeds_only'] and buys:
            # 이후 조회와 동일한 기준으로 매도 전 주문가능금액을 기록합니다.
            reserve = max(broker.buy_capacity(row)[0] for row in buys)
        records = []
        for row in (row for row in rows if row['side'] == 'sell'):
            try:
                if identity(self.client(kind)) != identity(client):
                    raise ConfigError('계좌 설정이 변경됐습니다.')
                broker.capacity(row)
            except ConfigError as exc:
                if not records:
                    raise
                return self.batch_result(records, symbols, str(exc))
            except Exception:
                if not records:
                    raise
                return self.batch_result(records, symbols, '한투 주문가능 조회를 완료하지 못했습니다.')
            record = self.submit_row(kind, client, broker, plan['id'], row, batch_symbols=symbols, fee=plan['fee'])
            records.append(record)
            if record['state'] != 'accepted':
                return self.batch_result(records, symbols, record['message'])

        if not buys and not plan['excluded_buys']:
            return self.batch_result(records, symbols)
        now = self.now().astimezone(KST)
        job = {key: plan[key] for key in ('id', 'kind', 'identity', 'env', 'account', 'excluded_buys',
                                         'buy_limit', 'sale_proceeds_only', 'price_mode')}
        job.update(state='waiting', date=now.date().isoformat(), at=now.isoformat(), fee=str(plan['fee']), reserve=str(reserve),
                   sales=[{key: sale[key] for key in ('symbol', 'qty', 'order_no')} for sale in records],
                   rows=buys, symbols=symbols, message='매도 전량 체결 후 주문가능금액을 확인합니다.' if records else '주문가능금액을 확인합니다.')
        self.save(job, queue=True)
        self.plans.pop(kind, None)
        if not records or not buys:
            self.submit_affordable_buys(job, client, broker, records)
        return self.job_result(job, records)

    @staticmethod
    def buy_cost(row, fee):
        return Decimal(row['limit_price']) * row['qty'] * (1 + fee)

    def job_result(self, job, records):
        excluded = {row['symbol']: dict(row) for row in job.get('excluded_buys', [])}
        if 'selected' in job:
            selected = {row['symbol']: row['qty'] for row in job['selected']}
            for row in job['rows']:
                qty = row['qty'] - selected.get(row['symbol'], 0)
                if qty:
                    entry = excluded.setdefault(row['symbol'], {'symbol': row['symbol'], 'name': row['name'], 'qty': 0})
                    entry['qty'] += qty
        return {**self.batch_result(records, job['symbols'], job['message'], waiting=job['state'] == 'waiting'),
                'excluded_buys': list(excluded.values())}

    def batch_result(self, records, symbols, reason='', *, waiting=False):
        by_symbol = {record['symbol']: record for record in records}
        unsubmitted = [symbol for symbol in symbols if symbol not in by_symbol]
        accepted = sum(record['state'] == 'accepted' for record in records)
        rejected = sum(record['state'] == 'rejected' for record in records)
        uncertain = len(records) - accepted - rejected
        remaining_label = '자동 매수 대기' if waiting else '미제출'
        message = f'접수 {accepted}건 · 거절 {rejected}건 · 확인 필요 {uncertain}건 · {remaining_label} {len(unsubmitted)}건'
        if unsubmitted:
            message += f' ({", ".join(unsubmitted)})'
        return {'message': message + (f'. {reason}' if reason else ''), 'unsubmitted': unsubmitted,
                'records': [self.public(by_symbol[symbol]) for symbol in symbols if symbol in by_symbol]}

    def cancel_deferred(self, kind, data):
        client = self.client(kind)
        for job in self.queued():
            if job['id'] == data.get('id') and job['kind'] == kind and job['identity'] == identity(client) and job['state'] == 'waiting':
                self.finish_deferred(job, 'cancelled', '자동 매수 대기를 취소했습니다. 이미 접수된 주문은 유지됩니다.')
                return self.public(job)
        raise ConfigError('취소할 자동 매수 대기가 없습니다.')

    def finish_deferred(self, job, state, message):
        job.update(state=state, message=message)
        self.save(job, queue=True)

    def process_deferred(self, *, excluded_kinds=()):
        """Run under the same server lock as interactive orders."""
        for job in self.queued():
            if job['state'] == 'waiting' and job['kind'] not in excluded_kinds:
                self.resume_deferred(job)

    def resume_deferred(self, job):
        now = self.now().astimezone(KST)
        if not self.demo and (job['date'] != now.date().isoformat() or now.time() >= time(15, 20)):
            self.finish_deferred(job, 'expired', '당일 주문 가능 시간이 끝나 자동 매수 대기를 종료했습니다.')
            return
        if not self.demo and now.time() < time(9):
            return
        kind = job['kind']
        client = self.client(kind)
        if identity(client) != job['identity']:
            self.finish_deferred(job, 'stopped', '계좌 설정이 바뀌어 자동 매수를 종료했습니다.')
            return
        records = [r for r in self.load() if r['identity'] == job['identity'] and r['plan_id'] == job['id']]
        recorded_sales = {(r['symbol'], r['order_no'], r['qty']) for r in records if r['side'] == 'sell'}
        expected_sales = {(r['symbol'], r['order_no'], r['qty']) for r in job['sales']}
        if recorded_sales != expected_sales or any(r['state'] != 'accepted' for r in records):
            self.finish_deferred(job, 'stopped', '주문 거절 또는 접수 확인 문제가 있어 자동 매수를 종료했습니다. 종목별 주문 기록을 확인하세요.')
            return
        if 'reserve' in job:
            broker = self.broker_for(client)
            if job['sales'] and not job.get('sales_filled'):
                if not broker.sales_filled(kind, job['sales'], now.date()):
                    return
                job['sales_filled'] = True
                job['message'] = '매도 전량 체결 확인 · 주문가능금액 확인 중'
                self.save(job, queue=True)
            broker.market()
            self.submit_affordable_buys(job, client, broker, records)
            return
        submitted = {r['symbol'] for r in records}
        remaining = [row for row in job['rows'] if row['symbol'] not in submitted]
        if remaining:
            broker = self.broker_for(client)
            if not broker.sales_filled(kind, job['sales'], now.date()):
                return
            if not job.get('sales_filled'):
                job.update(sales_filled=True, message='매도 전량 체결 확인 · 주문가능금액 확인 중')
                self.save(job, queue=True)
            broker.market()
            fee = Decimal(job['fee'])
            buy_cost = sum(self.buy_cost(row, fee) for row in remaining)
            for row in remaining:
                if self.now().astimezone(KST).time() >= time(15, 20):
                    return
                if identity(self.client(kind)) != job['identity']:
                    self.finish_deferred(job, 'stopped', '계좌 설정이 바뀌어 자동 매수를 종료했습니다.')
                    return
                try:
                    if broker.capacity(row) < buy_cost:
                        return
                except InsufficientFunds:
                    return
                record = self.submit_row(kind, client, broker, job['id'], row, batch_symbols=job['symbols'], fee=fee)
                if record['state'] != 'accepted':
                    self.finish_deferred(job, 'stopped', record['message'])
                    return
                buy_cost -= self.buy_cost(row, fee)
        self.finish_deferred(job, 'submitted', f'자동 매수 {len(job["rows"])}건 접수 완료 · 체결 여부는 거래 이력에서 확인하세요.')

    def submit_affordable_buys(self, job, client, broker, records):
        fee, reserve = Decimal(job['fee']), Decimal(job['reserve'])
        limit = Decimal(job['buy_limit']) if job.get('buy_limit') is not None else None
        if limit is not None:
            limit -= sum(self.buy_cost(r, fee) for r in records if r['side'] == 'buy' and r['state'] == 'accepted')
        try:
            if 'selected' not in job:
                if job.get('price_mode') == 'best':
                    # 매도 체결을 기다린 뒤라 매수 직전의 매도 1호가로 다시 정합니다.
                    for row in job['rows']:
                        row['limit_price'] = best_price(broker, row)
                requests = {}
                balances = []
                for row in job['rows']:
                    amount, orderable = broker.buy_capacity(row)
                    balances.append(amount)
                    requests[row['symbol']] = (min(row['qty'], orderable), Decimal(row['limit_price']))
                budget = max(Decimal(0), min(balances, default=Decimal(0)) - reserve)
                if limit is not None:
                    budget = min(budget, max(Decimal(0), limit))
                if job.get('sale_proceeds_only') and job['sales'] and requests and not budget:
                    message = '매도 전량 체결 확인 · 매도대금이 주문가능금액에 반영되기를 기다립니다.'
                    if job['message'] != message:
                        job['message'] = message
                        self.save(job, queue=True)
                    return
                quantities = affordable_buys(requests, budget, fee)
                # Persist the one-time allocation before any buy can be submitted.
                job['selected'] = [{**row, 'qty': quantities[row['symbol']]} for row in job['rows']]
                self.save(job, queue=True)
            submitted = {r['symbol'] for r in records if r['side'] == 'buy'}
            for row in job['selected']:
                if row['symbol'] in submitted or not row['qty']:
                    continue
                if not self.demo and self.now().astimezone(KST).time() >= time(15, 20):
                    self.finish_deferred(job, 'expired', '당일 주문 가능 시간이 끝나 매수를 종료했습니다.')
                    return
                if identity(self.client(job['kind'])) != job['identity']:
                    self.finish_deferred(job, 'stopped', '계좌 설정이 바뀌어 자동 매수를 종료했습니다.')
                    return
                amount, orderable = broker.buy_capacity(row)
                per_share = Decimal(row['limit_price']) * (1 + fee)
                available = max(Decimal(0), amount - reserve)
                if limit is not None:
                    available = min(available, max(Decimal(0), limit))
                qty = min(row['qty'], orderable, int(available // per_share))
                if qty != row['qty']:
                    row['qty'] = qty
                    self.save(job, queue=True)
                if not qty:
                    continue
                record = self.submit_row(job['kind'], client, broker, job['id'], row, batch_symbols=job['symbols'], fee=fee)
                records.append(record)
                if record['state'] != 'accepted':
                    self.finish_deferred(job, 'stopped', record['message'])
                    return
                if limit is not None:
                    limit -= self.buy_cost(record, fee)
        except (ConfigError, KISError, requests.RequestException):
            message = '한투 주문가능금액 조회 지연 · 다시 확인 중'
            if job['message'] != message:
                job['message'] = message
                self.save(job, queue=True)
            return
        accepted = sum(r['side'] == 'buy' for r in records)
        excluded = self.job_result(job, records)['excluded_buys']
        if excluded:
            self.finish_deferred(job, 'partial', f'매수 {accepted}건 접수 · 주문가능금액에 맞춰 매수 종료')
        else:
            self.finish_deferred(job, 'submitted', f'매수 {accepted}건 접수 완료 · 체결 여부는 거래 이력에서 확인하세요.')

    def submit_row(self, kind, client, broker, plan_id, row, *, batch_symbols=None, fee=None):
        record={'id':secrets.token_hex(16),'plan_id':plan_id,'identity':identity(client),'kind':kind,
                'account':client.creds.masked_account,'env':client.creds.env,'at':self.now().isoformat(),
                **row,'state':'submitting','order_no':'','message':'접수 확인 중'}
        if batch_symbols is not None:
            record['batch_symbols'] = batch_symbols
        # Durably consume the whole plan BEFORE the irreversible request.
        self.save(record);self.plans.pop(kind,None)
        try:
            if self.demo:
                record['order_no'] = broker.submit(row, fee=Decimal(fee))
                record.update(state='accepted', message='모의 주문 접수')
            else:
                record['order_no']=broker.submit(row)
                record.update(state='accepted',message='주문 접수 · 체결은 별도 확인해야 합니다.')
        except KISError as e:
            # Only explicit broker business rejection codes are definitive.
            if e.msg_cd.startswith('APBK'):
                record.update(state='rejected',message='한투 주문 거절 ('+e.msg_cd+'). 한투 앱에서 주문 조건을 확인하세요.')
            else:record.update(state='unknown',message='접수 여부를 확인하지 못했습니다. 한투 앱에서 확인하세요. 자동 재전송하지 않습니다.')
        except Exception as exc:
            if self.demo and isinstance(exc, ConfigError):
                record.update(state='rejected', message=str(exc))
            else:
                record.update(state='unknown',message='접수 여부를 확인하지 못했습니다. 한투 앱에서 확인하세요. 자동 재전송하지 않습니다.')
        self.save(record)
        return record

    def acknowledge(self,kind,data):
        client=self.client(kind)
        if data.get('confirm')!='한투 확인 완료':raise ConfigError('한투 앱에서 확인 후 한투 확인 완료를 입력하세요.')
        for record in self.load():
            if record['id']==data.get('id') and record['kind']==kind and record['identity']==identity(client):
                if record['state'] not in ('unknown','submitting'):raise ConfigError('확인 대기 주문이 아닙니다.')
                record.update(state='externally_checked',message='사용자가 한투 앱에서 확인함 · 체결 여부를 자동 판정한 기록이 아닙니다.',checked_at=self.now().isoformat())
                self.save(record);self.plans.pop(kind,None)
                return self.public(record)
        raise ConfigError('주문 기록을 찾지 못했습니다.')
