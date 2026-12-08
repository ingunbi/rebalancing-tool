"""원화 IRP·ISA 비교 전용 계산. 주문 객체·주문 ID를 생성하지 않습니다."""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import re
from .config import ConfigError
from .domestic import settlement_cash
from .rebalance import affordable_buys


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
    if mode not in ('deposit', 'amount', 'simulation'):
        raise ConfigError('현금 사용 방식을 확인하세요.')
    cash = number(data.get('cash', 0), '사용할 현금')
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


def _sequential_buys(requests, budget, fee):
    remaining = budget
    quantities = {}
    for symbol, (requested, price) in requests.items():
        unit_cost = price * (1+fee)
        quantities[symbol] = min(requested, int(remaining // unit_cost))
        remaining -= quantities[symbol] * unit_cost
    return quantities, budget - remaining


def compare(snapshot, targets, mode, cash, fee, quotes, *, preview=False, buying_power=None,
            buy_limit=None, current_only=False):
    if not snapshot.get('configured'):
        raise ConfigError('계좌를 먼저 연결하세요.')
    positions = {p['symbol']: p for p in snapshot['holdings']}
    symbols = {t['symbol'] for t in targets}
    if set(positions) - symbols:
        raise ConfigError('모든 보유 종목을 포함하세요. 정리할 종목은 목표 비중을 0%로 입력하세요.')
    zero_limit = buy_limit == 0
    sale_proceeds_only = zero_limit or (mode == 'amount' and cash == 0)
    if zero_limit:
        buy_limit = None
        cash = Decimal(0)
    settled_cash = settlement_cash(snapshot['totals'])
    if mode != 'simulation':
        if settled_cash is None:
            raise ConfigError('D+2 정산예수금을 확인할 수 없습니다. 가정 금액으로 비교를 선택하세요.')
        settled_cash = number(settled_cash, 'D+2 정산예수금')
        if mode == 'deposit' and not sale_proceeds_only:
            cash = settled_cash
        if cash > settled_cash:
            raise ConfigError('지정 금액이 D+2 정산예수금보다 큽니다. 입금 예정 금액은 가정 금액으로 비교하세요.')
    rows = []
    for t in targets:
        code = t['symbol']
        price = number(quotes[code]['price'], '현재가')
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
        r['target_qty'] = int((total * r['weight'] / 100 / r['price']).to_integral_value(rounding=ROUND_FLOOR))
        r['trade_qty'] = r['target_qty'] - r['qty']
    sells = sum(-r['trade_qty'] * r['price'] for r in rows if r['trade_qty'] < 0)
    budget = cash + sells * (1-fee)
    cost = sum(r['trade_qty'] * r['price'] * (1+fee) for r in rows if r['trade_qty'] > 0)
    adjusted = cost > budget
    capacities = buying_power or {}
    actual_cash = min((amount for amount, _ in capacities.values()), default=None)
    after_sale = {}
    if preview or buy_limit is not None or current_only or sale_proceeds_only:
        buys = [r for r in rows if r['trade_qty'] > 0]
        if current_only:
            buys.sort(key=lambda r: r['weight'] * total / 100 - r['qty'] * r['price'], reverse=True)
        if actual_cash is not None:
            available = min(cash, max(Decimal(0), actual_cash - (settled_cash - cash)))
            budget = available if current_only else available + sells * (1-fee)
        elif current_only:
            budget = Decimal(0)
        if buy_limit is not None:
            budget = min(budget, buy_limit)
        if current_only and sells and buys:
            proceeds = sells * (1-fee)
            projected_budget = budget + proceeds
            if buy_limit is not None:
                projected_budget = min(projected_budget, buy_limit)
            projected, buy_cost = _sequential_buys(
                {r['symbol']: (r['trade_qty'], r['price']) for r in buys}, projected_budget, fee)
            sequence = 0
            for row in buys:
                row['buy_after_sale_qty'] = projected[row['symbol']]
                if row['buy_after_sale_qty']:
                    sequence += 1
                    row['after_sale_buy_rank'] = sequence
            after_sale = {
                'net_sells': str(proceeds), 'buy_budget': str(projected_budget),
                'buy_cost': str(buy_cost),
            }
        requests = {}
        for row in buys:
            symbol, qty = row['symbol'], row['trade_qty']
            if current_only or (capacities and not sells):
                qty = min(qty, capacities.get(symbol, (0, 0))[1])
            requests[symbol] = qty, row['price']
        quantities = _sequential_buys(requests, budget, fee)[0] if current_only else affordable_buys(requests, budget, fee)
        buy_rank = 0
        for r in buys:
            r['excluded_buy_qty'] = r['trade_qty'] - quantities[r['symbol']]
            r['trade_qty'] = quantities[r['symbol']]
            if current_only:
                r['buy_now_qty'] = r['trade_qty'] if r['symbol'] in capacities else None
                if r['buy_now_qty']:
                    buy_rank += 1
                    r['buy_now_rank'] = buy_rank
        adjusted = any(r['excluded_buy_qty'] for r in buys)
    elif adjusted:
        # 비례 축소 후 잔여 예산 배분. 큰 금액에서도 주당 반복하지 않습니다.
        buys = [r for r in rows if r['trade_qty'] > 0]
        for r in buys:
            r['trade_qty'] = int((r['trade_qty'] * budget / cost).to_integral_value(rounding=ROUND_FLOOR))
        remaining = budget - sum(r['trade_qty'] * r['price'] * (1+fee) for r in buys)
        for r in sorted(buys, key=lambda r: r['weight']*total/100-(r['qty']+r['trade_qty'])*r['price'], reverse=True):
            unit = r['price']*(1+fee)
            if remaining >= unit and r['qty']+r['trade_qty'] < r['target_qty']:
                r['trade_qty'] += 1
                remaining -= unit
    buys = sum(r['trade_qty'] * r['price'] for r in rows if r['trade_qty'] > 0)
    fees = (buys+sells)*fee
    after_cash = cash+sells-buys-fees
    after_total = total-fees
    for r in rows:
        if current_only:
            r.setdefault('buy_now_qty', 0)
        r['current_pct'] = r['qty']*r['price']/total*100
        r['after_qty'] = r['qty']+r['trade_qty']
        r['after_pct'] = r['after_qty']*r['price']/after_total*100 if after_total else Decimal(0)
        r['amount'] = abs(r['trade_qty'])*r['price']
    def serialize(r):
        return {k: str(v) if isinstance(v, Decimal) else v for k,v in r.items()}
    return {'read_only': True, 'simulation': mode == 'simulation', 'as_of': snapshot['as_of'],
            'rows': [serialize(r) for r in rows], 'adjusted': adjusted,
            'buy_limit': str(buy_limit) if buy_limit is not None else None,
            'sale_proceeds_only': sale_proceeds_only,
            **({'after_sale': after_sale} if after_sale else {}),
            **({'buy_budget': str(budget), 'buy_budget_live': bool(buying_power)}
               if preview or buy_limit is not None or current_only or sale_proceeds_only else {}),
            **({'buy_budget_current_only': True, 'orderable_cash': str(actual_cash) if actual_cash is not None else None}
               if current_only else {}),
            **serialize({'total': total, 'cash': cash, 'buys': buys, 'sells': sells, 'fees': fees,
                         'cash_after': after_cash, 'cash_target_pct': 100-sum(r['weight'] for r in rows),
                         'cash_current_pct': cash/total*100,
                         'cash_after_pct': after_cash/after_total*100 if after_total else Decimal(0)})}
