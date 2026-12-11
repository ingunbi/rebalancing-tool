"""원화 IRP·ISA 비교 전용 계산. 주문 객체·주문 ID를 생성하지 않습니다."""
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import re
from .config import ConfigError
from .domestic import settlement_cash


def number(value, label, maximum=Decimal('1000000000000')):
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > maximum:
            raise ValueError
        return result
    except (ValueError, InvalidOperation):
        raise ConfigError(f'{label}: 0 이상 {maximum} 이하의 숫자를 입력하세요.') from None


def validate(data):
    rows = data.get('targets')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        raise ConfigError('목표 종목을 1~30개 입력하세요.')
    targets, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError('목표 종목 형식이 올바르지 않습니다.')
        code = row.get('symbol')
        if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code) or code in seen:
            raise ConfigError('종목코드는 중복 없는 숫자 6자리로 입력하세요.')
        seen.add(code)
        targets.append({'symbol': code, 'name': str(row.get('name') or code)[:80],
                        'weight': number(row.get('weight'), '목표 비중', Decimal(100))})
    if sum(t['weight'] for t in targets) > 100:
        raise ConfigError('목표 비중 합계는 100% 이하여야 합니다.')
    mode = data.get('cash_mode', 'deposit')
    if mode not in ('deposit', 'amount', 'percent', 'simulation'):
        raise ConfigError('현금 사용 방식을 확인하세요.')
    cash = (number(data.get('cash', 0), '사용 비율', Decimal(100)) if mode == 'percent'
            else number(data.get('cash', 0), '사용할 현금'))
    fee = number(data.get('fee_pct', '0.02'), '예상 비용률', Decimal(1)) / 100
    return targets, mode, cash, fee


def buy_limit_from(data):
    value = data.get('buy_limit')
    if value is None:
        return None
    limit = number(value, '총매수 한도')
    if limit != limit.to_integral_value():
        raise ConfigError('총매수 한도는 1원 단위로 입력하세요.')
    return limit


def no_sell_from(data):
    value = data.get('no_sell', False)
    if not isinstance(value, bool):
        raise ConfigError('매도 없이 매수만 설정을 확인하세요.')
    return value


def plan_options_from(data):
    band_pp = number(data.get('band_pp', 0), '허용 비중 오차', Decimal(100))
    min_trade = number(data.get('min_trade', 0), '최소 거래금액')
    if min_trade != min_trade.to_integral_value():
        raise ConfigError('최소 거래금액은 1원 단위로 입력하세요.')
    unmanaged = data.get('unmanaged')
    if unmanaged not in (None, 'ignore', 'sell'):
        raise ConfigError('목표 외 보유 종목 처리 방식을 확인하세요.')
    return {'band_pp': band_pp, 'min_trade': min_trade, 'unmanaged': unmanaged}


def plan_targets(snapshot, targets, unmanaged=None):
    symbols = {target['symbol'] for target in targets}
    outside = [p for p in snapshot['holdings'] if p['symbol'] not in symbols]
    if outside and unmanaged is None:
        raise ConfigError('모든 보유 종목을 포함하세요. 정리할 종목은 목표 비중을 0%로 입력하세요.')
    if unmanaged == 'sell':
        return targets + [{'symbol': p['symbol'], 'name': p.get('name') or p['symbol'], 'weight': Decimal(0)}
                          for p in outside]
    return targets


def fit_buys(rows, requested, budget, fee, total):
    """매수 비용이 예산을 넘으면 미국주식과 같은 기준으로 수량을 고릅니다.

    비례 축소로 예산 안에 들어온 뒤, 목표 금액과의 오차 제곱합을 가장 많이 줄이는 종목부터
    한 주씩 다시 채웁니다. 큰 금액에서도 반복 횟수는 종목 수 정도로 작습니다.
    """
    unit = {r['symbol']: r['price'] * (1+fee) for r in rows}
    cost = sum(requested[s] * unit[s] for s in requested)
    if cost <= budget:
        return dict(requested)
    budget = max(Decimal(0), budget)
    qty = {s: int(requested[s] * budget / cost) for s in requested}
    remaining = budget - sum(qty[s] * unit[s] for s in qty)
    by_symbol = {r['symbol']: r for r in rows}

    def gain(symbol):
        r = by_symbol[symbol]
        gap = total * r['weight'] / 100 - (r['qty'] + qty[symbol]) * r['price']
        return r['price'] * (2*gap - r['price'])

    while True:
        options = [s for s in qty if qty[s] < requested[s] and unit[s] <= remaining]
        if not options:
            return qty
        best = max(options, key=gain)
        qty[best] += 1
        remaining -= unit[best]


def compare(snapshot, targets, mode, cash, fee, quotes, *, preview=False, buying_power=None,
            buy_limit=None, no_sell=False, band_pp=0, min_trade=0, unmanaged=None):
    if not snapshot.get('configured'):
        raise ConfigError('계좌를 먼저 연결하세요.')
    positions = {p['symbol']: p for p in snapshot['holdings']}
    targets = plan_targets(snapshot, targets, unmanaged)
    ignored_symbols = sorted(set(positions) - {t['symbol'] for t in targets})
    zero_limit = buy_limit == 0
    sale_proceeds_only = not no_sell and (zero_limit or (mode in ('amount', 'percent') and cash == 0))
    if sale_proceeds_only and zero_limit:
        buy_limit = None
        cash = Decimal(0)
    settled_cash = settlement_cash(snapshot['totals'])
    if mode != 'simulation':
        if settled_cash is None:
            raise ConfigError('D+2 정산예수금을 확인할 수 없습니다. 가정 금액으로 비교를 선택하세요.')
        settled_cash = number(settled_cash, 'D+2 정산예수금')
        if mode == 'deposit' and not sale_proceeds_only:
            cash = settled_cash
        elif mode == 'percent':
            cash = (settled_cash * cash / 100).to_integral_value(rounding=ROUND_DOWN)
        if cash > settled_cash:
            raise ConfigError('지정 금액이 D+2 정산예수금보다 큽니다. 입금 예정 금액은 가정 금액으로 비교하세요.')
    rows = []
    for t in targets:
        code = t['symbol']
        quote = quotes.get(code, {})
        price = number(quote.get('price'), '현재가')
        if price <= 0:
            raise ConfigError(f'{code} 현재가를 확인할 수 없습니다.')
        qty = number(positions.get(code, {}).get('qty', 0), '보유 수량')
        if qty != int(qty):
            raise ConfigError('정수 수량만 비교할 수 있습니다.')
        rows.append({**t, 'price': price, 'qty': int(qty)})
    total = cash + sum(r['price'] * r['qty'] for r in rows)
    if total <= 0:
        raise ConfigError('계좌가 비어 있습니다. 가정 금액으로 비교를 선택하고 입금 예정 금액을 입력하세요.')
    for r in rows:
        # 미국주식과 같이 가장 가까운 정수 주로 맞춥니다. 내림하면 매도는 늘고 매수는 줄어 매도대금이 남습니다.
        r['target_qty'] = int((total * r['weight'] / 100 / r['price']).to_integral_value(rounding=ROUND_HALF_UP))
        trade_qty = r['target_qty'] - r['qty']
        r['current_pct'] = r['qty']*r['price']/total*100
        if trade_qty and abs(r['current_pct'] - r['weight']) < band_pp:
            trade_qty = 0
            r['note'] = '허용 비중 오차 이내'
        if trade_qty < 0 and no_sell:
            trade_qty = 0
            r['note'] = '매도 없이 매수만'
        if trade_qty and abs(trade_qty) * r['price'] < min_trade:
            trade_qty = 0
            r['note'] = '최소 거래금액 미만'
        r['trade_qty'] = trade_qty
    sells = sum(-r['trade_qty'] * r['price'] for r in rows if r['trade_qty'] < 0)
    budget = cash + sells * (1-fee)
    capacities = buying_power or {}
    actual_cash = min((amount for amount, _ in capacities.values()), default=None)
    live = preview or buy_limit is not None or sale_proceeds_only
    if live:
        # 매도대금(비용 차감)은 매수 예산에 넣고, 한투 주문가능금액은 보유 현금 쪽만 제한합니다.
        if actual_cash is not None:
            available = min(cash, max(Decimal(0), actual_cash - (settled_cash - cash)))
            budget = available + sells * (1-fee)
        if buy_limit is not None:
            budget = min(budget, buy_limit)
    buys = [r for r in rows if r['trade_qty'] > 0]
    requested = {}
    for row in buys:
        qty = row['trade_qty']
        if live and capacities and not sells:
            qty = min(qty, capacities.get(row['symbol'], (0, 0))[1])
        requested[row['symbol']] = qty
    quantities = fit_buys(buys, requested, budget, fee, total)
    for r in buys:
        r['excluded_buy_qty'] = r['trade_qty'] - quantities[r['symbol']]
        r['trade_qty'] = quantities[r['symbol']]
    adjusted = any(r['excluded_buy_qty'] for r in buys)
    buys = sum(r['trade_qty'] * r['price'] for r in rows if r['trade_qty'] > 0)
    fees = (buys+sells)*fee
    after_cash = cash+sells-buys-fees
    after_total = total-fees
    for r in rows:
        r['after_qty'] = r['qty']+r['trade_qty']
        r['after_pct'] = r['after_qty']*r['price']/after_total*100 if after_total else Decimal(0)
        r['amount'] = abs(r['trade_qty'])*r['price']
    def serialize(r):
        return {k: str(v) if isinstance(v, Decimal) else v for k,v in r.items()}
    return {'read_only': True, 'simulation': mode == 'simulation', 'as_of': snapshot['as_of'], 'no_sell': no_sell,
            'ignored_symbols': ignored_symbols,
            'rows': [serialize(r) for r in rows], 'adjusted': adjusted,
            'buy_limit': str(buy_limit) if buy_limit is not None else None,
            'sale_proceeds_only': sale_proceeds_only,
            **({'buy_budget': str(budget), 'buy_budget_live': bool(buying_power)}
               if preview or buy_limit is not None or sale_proceeds_only else {}),
            **serialize({'total': total, 'cash': cash, 'buys': buys, 'sells': sells, 'fees': fees,
                         'cash_after': after_cash, 'cash_target_pct': 100-sum(r['weight'] for r in rows),
                         'cash_current_pct': cash/total*100,
                         'cash_after_pct': after_cash/after_total*100 if after_total else Decimal(0)})}
