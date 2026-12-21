"""Authenticated, versioned browser preferences; separate from executable plans."""
import json
import os
from pathlib import Path
import re
import tempfile
from .config import ConfigError
from . import irp_plan
from .kr_orders import PRICE_MODES

MENU = 'balance.navigation-order.v1'
KINDS = ['home', 'us', 'domestic', 'pension', 'irp', 'isa']
MENU_PROFILE = re.compile(r'account:[0-9a-f]{32}')
MAX_MENU_ITEMS = 1500  # Keep the list within the web server's 64 KiB request limit.
ACCOUNT_NAME = re.compile(r'balance\.account-name\.v1\.(us|domestic|isa|pension|irp)')
ACCOUNT_NAME_CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]')
DRAFT = re.compile(r'balance\.(domestic|pension|irp|isa)\.draft\.v1\.(?:(real|mock)\.[0-9*\-]{1,40}|demo\.데모 계좌)')


class Conflict(ConfigError):
    pass


def validate(key, value):
    if key == MENU:
        if (not isinstance(value, list) or not len(KINDS) <= len(value) <= MAX_MENU_ITEMS
                or not all(isinstance(item, str) and (item in KINDS or MENU_PROFILE.fullmatch(item)) for item in value)
                or len(set(value)) != len(value) or not set(KINDS).issubset(value)):
            raise ConfigError('메뉴 순서에는 모든 메뉴를 한 번씩 포함하세요.')
        return value
    if isinstance(key, str) and ACCOUNT_NAME.fullmatch(key):
        if not isinstance(value, str) or ACCOUNT_NAME_CONTROL.search(value):
            raise ConfigError('계좌 이름은 한 줄의 텍스트로 입력하세요.')
        name = value.strip()
        if len(name) > 32:
            raise ConfigError('계좌 이름은 32자 이내로 입력하세요.')
        return name
    if not isinstance(key, str) or not DRAFT.fullmatch(key):
        raise ConfigError('지원하지 않는 설정 항목입니다.')
    if not isinstance(value, dict):
        raise ConfigError('비중 설정 형식을 확인하세요.')
    targets, mode, cash, fee = irp_plan.validate(value)
    buy_limit = irp_plan.buy_limit_from(value)
    options = irp_plan.plan_options_from(value)
    price_mode = value.get('price_mode')
    if 'price_mode' in value and price_mode not in PRICE_MODES:
        raise ConfigError('주문 가격 방식을 확인하세요.')
    return {'targets':[{**t,'weight':str(t['weight'])} for t in targets],
            'cash_mode':mode,'cash':str(cash),'fee_pct':str(fee*100),
            **({'buy_limit': str(buy_limit)} if buy_limit is not None else {}),
            **{key: str(options[key]) for key in ('band_pp', 'min_trade') if key in value},
            **({'unmanaged': options['unmanaged']} if 'unmanaged' in value else {}),
            **({'price_mode': price_mode} if price_mode is not None else {})}


def path_for(targets_path):
    return Path(str(targets_path) + '.shared.web.json')


def load(targets_path):
    path = path_for(targets_path)
    try:
        if path.stat().st_size > 1024*1024:
            raise ValueError()
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or len(data)>100:
            raise ValueError()
        for key, entry in data.items():
            validate(key,entry['value'])
            if type(entry['version']) is not int or entry['version'] < 1:
                raise ValueError()
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, ConfigError) as exc:
        raise ConfigError('서버 설정을 읽지 못했습니다. 저장 파일을 확인하세요.') from exc


def save(targets_path, key, value, version):
    value = validate(key,value)
    if type(version) is not int or version < 0:
        raise ConfigError('설정 버전을 확인하세요.')
    data=load(targets_path)
    current=data.get(key,{'version':0})
    if version != current['version']:
        raise Conflict('다른 기기에서 설정이 바뀌었습니다. 저장한 설정을 다시 불러온 뒤 수정하세요.')
    if key not in data and len(data)>=100:
        raise ConfigError('저장 가능한 설정 수를 초과했습니다.')
    data[key]={'value':value,'version':version+1}
    path=path_for(targets_path)
    fd, temp=tempfile.mkstemp(prefix='.shared-settings-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            json.dump(data,stream,ensure_ascii=False,allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return data[key]
