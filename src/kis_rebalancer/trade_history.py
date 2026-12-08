"""Persisted order attempts; acceptance never implies a completed fill."""
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import re
from pathlib import Path
from .fills import number


def read(log_dir, *, for_matching=False):
    entries, skipped = [], 0
    paths=sorted(Path(log_dir).glob('rebalance-*.json'),reverse=True)
    for path in paths[:200]:
        try:
            if path.stat().st_size > 2*1024*1024: raise ValueError()
            log=json.loads(path.read_text())
            results=log.get('results',[])
            if not isinstance(results,list):raise ValueError()
            pending=log.get('pending_order')
            attempts=list(results)
            if isinstance(pending,dict) and not any(r.get('symbol')==pending.get('symbol') and r.get('side')==pending.get('side') for r in results):
                attempts.append({**pending,'ok':False})
            for i,result in enumerate(attempts):
                symbol=result.get('symbol','')
                if not isinstance(symbol,str) or not re.fullmatch(r'[A-Z0-9.\-]{1,20}',symbol):continue
                if result.get('side') not in ('buy','sell'):continue
                accepted=result.get('ok') is True and bool(result.get('order_no'))
                code=re.search(r'\[(AP[A-Z0-9]+)\]',str(result.get('message','')))
                rejected=result.get('status')=='rejected' or (code and code.group(1)=='APBK1664')
                times=log.get('attempt_times',[])
                when=times[i] if i<len(times) else log.get('started_at')
                if when:
                    parsed=datetime.fromisoformat(when)
                    if parsed.tzinfo is None: parsed=parsed.replace(tzinfo=ZoneInfo('Asia/Seoul'))
                    when=parsed.isoformat()
                entries.append({'id':f'{path.stem}:{i}', 'kind':log.get('kind','us'),
                    'env':log.get('env','unknown'), 'account':log.get('account') or '이전 기록',
                    'at':when,
                    'time_basis':'order' if i<len(times) else 'execution',
                    'symbol':symbol, 'side':result['side'], 'qty':result.get('qty'),
                    'limit_price':result.get('limit_price'), 'currency':'USD',
                    'status':'accepted' if accepted else 'rejected' if rejected else 'unknown',
                    'order_no':result.get('order_no',''), 'code':code.group(1) if code else '',
                    **({'identity':log.get('broker_key'),'interface':log.get('interface')} if for_matching else {})})
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            skipped+=1
    entries.sort(key=lambda e:e.get('at') or '',reverse=True)
    return {'entries':entries[:2000],'skipped':skipped,
            'truncated':len(paths)>200 or len(entries)>2000,
            'note':'이 사이트에서 실행한 주문 기록입니다. 접수는 체결 완료가 아니며, 한투 앱에서 직접 거래한 내역과 비교만 한 결과는 포함하지 않습니다.'}


def order_key(row, day=None):
    order_no = str(row.get('order_no') or '').strip().lstrip('0')
    day = day or row.get('date')
    if order_no and day:
        return day, row['symbol'], row['side'], order_no


def confirmed_orders(entries, open_orders, attempts, *, kind, account, env, identity):
    """Use broker quantities for outcomes and match the site journal only to identify the source."""
    rows = [{**entry, 'remaining_qty': None} for entry in entries if isinstance(entry, dict)
            and entry.get('symbol') and entry.get('side') in ('buy', 'sell') and (number(entry.get('filled_qty')) or 0) > 0]
    by_key = defaultdict(list)
    pending_by_key = defaultdict(list)
    for row in rows:
        by_key[order_key(row)].append(row)
    for order in open_orders:
        pending_by_key[order_key(order)].append(order)

    for key, orders in pending_by_key.items():
        for order in orders:
            ordered, filled, remaining = (number(order.get(k)) for k in ('qty', 'filled_qty', 'remaining_qty'))
            if ordered is None or filled is None or remaining is None or not 0 <= filled < ordered or remaining <= 0:
                continue
            matches = by_key.get(key, [])
            found = matches[0] if key and len(orders) == len(matches) == 1 else None
            if found and number(found.get('order_qty')) not in (None, ordered):
                found = None
            former_fill = number(found['filled_qty']) if found else None
            if former_fill is not None and (former_fill >= ordered or former_fill > filled):
                continue  # Ignore a remaining-quantity response older than the fill response.
            if found is None:
                found = {'date': order.get('date'), 'time': order.get('time'), 'symbol': order['symbol'],
                         'name': order.get('name') or order['symbol'], 'side': order['side'], 'order_no': order['order_no'],
                         'channel': '한투', 'time_basis': '현지 주문시각' if kind == 'us' else '한국 주문시각',
                         'currency': 'USD' if kind == 'us' else 'KRW'}
                rows.append(found)
            if former_fill != filled:
                found.update(fill_price=None, fill_amount=None)
            found.update(order_qty=str(ordered), filled_qty=str(filled), remaining_qty=str(remaining))

    tz = ZoneInfo('America/New_York' if kind == 'us' else 'Asia/Seoul')
    site = defaultdict(list)
    for attempt in attempts:
        if (attempt.get('status', attempt.get('state')) != 'accepted' or attempt.get('env') != env
                or attempt.get('account') != account or (kind == 'us' and attempt.get('interface') != 'web')
                or (attempt.get('identity') and attempt['identity'] != identity) or not attempt.get('at')):
            continue
        try:
            when = datetime.fromisoformat(attempt['at'])
        except (ValueError, TypeError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=ZoneInfo('Asia/Seoul'))
        key = order_key(attempt, when.astimezone(tz).date().isoformat())
        if key:
            site[key].append(attempt)
    for row in rows:
        key = order_key(row)
        ordered = number(row.get('order_qty'))
        matches = site.get(key, [])
        if len(matches) == 1 and len(by_key[key]) <= 1 and len(pending_by_key[key]) <= 1:
            attempt = matches[0]
            qty = number(attempt.get('qty'))
            if qty is not None and (ordered == qty or (ordered is None and attempt.get('identity') == identity)):
                row['channel'] = '사이트 주문'
                if ordered is None:
                    row['order_qty'] = str(qty)
                    ordered = qty
        filled = number(row.get('filled_qty')) or 0
        if row['remaining_qty'] is not None:
            row['result'] = 'partial_open' if filled > 0 else 'open'
        elif ordered is None:
            row['result'] = 'executed'
        else:
            row['result'] = 'filled' if filled >= ordered else 'partial'
    return sorted(rows, key=lambda row: (row.get('date') or '', row.get('time') or ''), reverse=True)
