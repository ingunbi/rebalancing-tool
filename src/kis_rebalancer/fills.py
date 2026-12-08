"""Read-only broker executions, irrespective of order-entry channel.

Official schemas: koreainvestment/open-trading-api examples_llm/{overseas_stock/
inquire_ccnl,domestic_stock/inquire_daily_ccld}. No order endpoints are used.
"""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo


class IncompleteIRPInquiry(ValueError):
    def __init__(self, entries, start, end):
        super().__init__('Incomplete IRP execution pagination')
        self.entries, self.start, self.end = entries, start, end


def number(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def order_date(value):
    raw = str(value or '').strip()
    if len(raw) != 8 or not raw.isascii() or not raw.isdecimal():
        return None
    try:
        return datetime.strptime(raw, '%Y%m%d').date().isoformat()
    except ValueError:
        return None


def normalize(raw, kind, credentials):
    overseas = kind == 'us'
    qty = number(raw.get('ft_ccld_qty' if overseas else 'tot_ccld_qty'))
    if qty is None:
        raise ValueError('Invalid execution quantity')
    if qty <= 0:
        return None
    symbol = str(raw.get('pdno') or '').strip()
    order = str(raw.get('odno') or '').strip()
    day = order_date(raw.get('ord_dt'))
    side = {'01': 'sell', '02': 'buy'}.get(raw.get('sll_buy_dvsn_cd'))
    if not symbol or not order or not day or not side:
        raise ValueError('Invalid execution identity')
    order_qty = number(raw.get('ft_ord_qty' if overseas else 'ord_qty'))
    price = number(raw.get('ft_ccld_unpr3' if overseas else 'avg_prvs'))
    amount = number(raw.get('ft_ccld_amt3' if overseas else 'tot_ccld_amt'))
    if (price is None or price <= 0) and amount is not None and amount > 0:
        price = amount / qty
    return {
        'id': ':'.join([day, str(raw.get('ord_gno_brno', '')), order, symbol, side]),
        'date': day, 'time': str(raw.get('ord_tmd') or ''),
        'time_basis': '현지 주문시각' if overseas else '한국 주문시각',
        'kind': kind, 'env': credentials.env, 'account': credentials.masked_account,
        'symbol': symbol, 'name': str(raw.get('prdt_name') or symbol).strip(),
        'order_no': order, 'side': side, 'filled_qty': str(qty),
        'order_qty': str(order_qty) if order_qty is not None and order_qty >= qty else None,
        'fill_price': str(price) if price is not None and price > 0 else None,
        'fill_amount': str(amount) if amount is not None else None,
        'currency': str(raw.get('tr_crcy_cd') or 'USD') if overseas else 'KRW',
        'channel': str(raw.get('mdia_dvsn_name') or '한투 전체 매체'),
    }


def fetch(client, kind, today=None, *, start=None):
    today = today or datetime.now(ZoneInfo('Asia/Seoul')).date()
    start = start or today - timedelta(days=89)
    c = client.creds
    params = {'CANO': c.account_no, 'ACNT_PRDT_CD': c.product_code,
              'ORD_GNO_BRNO': '', 'ODNO': '', 'PDNO': ''}
    if kind == 'us':
        params.update(PDNO='%' if c.is_real else '', ORD_STRT_DT=start.strftime('%Y%m%d'),
                      ORD_END_DT=today.strftime('%Y%m%d'), SLL_BUY_DVSN='00',
                      CCLD_NCCS_DVSN='00', OVRS_EXCG_CD='NASD' if c.is_real else '',
                      SORT_SQN='DS', ORD_DT='')
        path, tr, key, size = '/uapi/overseas-stock/v1/trading/inquire-ccnl', 'TTTS3035R' if c.is_real else 'VTTS3035R', 'output', '200'
    elif kind == 'irp':
        if not c.is_real:
            raise ValueError('IRP execution inquiry requires a live account')
        start = today
        params = {'CANO': c.account_no, 'ACNT_PRDT_CD': c.product_code,
                  'USER_DVSN_CD': '%%', 'SLL_BUY_DVSN_CD': '00',
                  'CCLD_NCCS_DVSN': '%%', 'INQR_DVSN_3': '00'}
        path, tr, key, size = '/uapi/domestic-stock/v1/trading/pension/inquire-daily-ccld', 'TTTC2201R', 'output', '100'
    else:
        params.update(INQR_STRT_DT=start.strftime('%Y%m%d'), INQR_END_DT=today.strftime('%Y%m%d'),
                      SLL_BUY_DVSN_CD='00', CCLD_DVSN='00', INQR_DVSN='00',
                      INQR_DVSN_1='', INQR_DVSN_3='00', EXCG_ID_DVSN_CD='ALL')
        path, tr, key, size = '/uapi/domestic-stock/v1/trading/inquire-daily-ccld', 'TTTC0081R' if c.is_real else 'VTTC0081R', 'output1', '100'
    fk, nk = 'CTX_AREA_FK'+size, 'CTX_AREA_NK'+size
    params.update({fk: '', nk: ''})
    entries, seen, cont = {}, set(), ''
    start_date, end_date = start.isoformat(), today.isoformat()
    for _ in range(100):
        data, headers = client.request('GET', path, tr, params=params, tr_cont=cont)
        if key not in data:
            raise ValueError('Missing execution response')
        rows = data.get(key) or []
        if not isinstance(rows, list):
            raise ValueError('Invalid executions response')
        for raw in rows:
            if not isinstance(raw, dict):
                raise ValueError('Invalid execution row')
            if kind == 'irp':
                # The documented response omits the date and price of an individual fill.
                if not str(raw.get('ord_dt') or '').strip():
                    raw = {**raw, 'ord_dt': today.strftime('%Y%m%d')}
            entry = normalize(raw, kind, c)
            if entry and kind == 'irp':
                entry['time_basis'] = '당일 조회 · 주문시각'
                previous = entries.get(entry['id'])
                if previous and number(previous['filled_qty']) > number(entry['filled_qty']):
                    continue

            if entry:
                entries[entry['id']] = entry
        if str(headers.get('tr_cont') or '').strip() not in ('M', 'F'):
            return list(entries.values()), start_date, end_date
        cursor = (data.get(fk.lower(), ''), data.get(nk.lower(), ''))
        cursor_key = tuple(str(value or '').strip() for value in cursor)
        if cursor_key in seen or not any(cursor_key):
            if kind == 'irp':
                raise IncompleteIRPInquiry(list(entries.values()), start_date, end_date)
            raise ValueError('Incomplete execution pagination')
        seen.add(cursor_key)
        params.update({fk: cursor[0], nk: cursor[1]})
        cont = 'N'
    if kind == 'irp':
        raise IncompleteIRPInquiry(list(entries.values()), start_date, end_date)
    raise ValueError('Execution page limit reached')


class FillStore:
    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, kind, credentials):
        identity = f'{credentials.env}:{credentials.account_no}:{credentials.product_code}'
        digest = hashlib.sha256(identity.encode()).hexdigest()[:20]
        return self.directory / f'{kind}-{digest}.json'

    def load(self, kind, credentials):
        try:
            data = json.loads(self.path(kind, credentials).read_text())
        except FileNotFoundError:
            return {'entries': [], 'as_of': None}
        if not isinstance(data.get('entries'), list):
            raise ValueError('Invalid saved executions')
        return data

    def sync(self, client, kind):
        saved = self.load(kind, client.creds)
        status = 'ok'
        try:
            rows, start, end = fetch(client, kind)
        except IncompleteIRPInquiry as exc:
            rows, start, end = exc.entries, exc.start, exc.end
            status = 'partial'
        # The IRP endpoint returns a changing daily view. Keep every confirmed fill it has returned.
        merged = {e['id']: e for e in saved['entries'] if kind == 'irp' or e['date'] < start or e['date'] > end}
        for row in rows:
            older = merged.get(row['id'])
            if kind == 'irp' and older and (number(older.get('filled_qty')) or 0) > number(row['filled_qty']):
                continue
            merged[row['id']] = row
        result = {'entries': sorted(merged.values(), key=lambda e:(e['date'],e['time']), reverse=True),
                  'as_of': datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
                  'start': start, 'end': end, 'status': status}
        if status == 'partial':
            result['message'] = ('한투 IRP 당일 조회가 끝까지 완료되지 않아 확인해 저장한 체결을 표시합니다.' if merged else
                                 '한투 IRP 당일 조회가 끝까지 완료되지 않았습니다. 이번 조회에서 확인된 체결은 없습니다.')
        path = self.path(kind, client.creds)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(result, f, ensure_ascii=False)
        os.replace(tmp, path)
        return result
