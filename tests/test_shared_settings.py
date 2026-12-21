import json
import pytest
from kis_rebalancer import shared_settings as settings, web
from kis_rebalancer.config import ConfigError

def test_store_survives_new_app_and_preserves_independent_keys(tmp_path):
    path=tmp_path/'targets.yaml'
    key='balance.isa.draft.v1.real.12****34-01'
    value={'targets':[{'symbol':'411060','weight':'22.5'}],'cash_mode':'simulation','cash':'1000000','buy_limit':'123000'}
    entry=settings.save(path,key,value,0)
    assert entry['version']==1
    menu=list(reversed(settings.KINDS))
    settings.save(path,settings.MENU,menu,0)
    assert settings.load(path)[key]==entry
    assert settings.load(path)[key]['value']['buy_limit']=='123000'
    assert {'price_mode', 'band_pp', 'min_trade', 'unmanaged'}.isdisjoint(settings.load(path)[key]['value'])
    with pytest.raises(settings.Conflict):
        settings.save(path,settings.MENU,settings.KINDS,0)
    assert settings.load(path)[settings.MENU]['value']==menu
    assert settings.path_for(path).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('mode', ['current', 'best'])
def test_shared_settings_round_trip_explicit_price_mode(tmp_path, mode):
    path = tmp_path / 'targets.yaml'
    key = 'balance.domestic.draft.v1.real.12****34-01'
    value = {'targets': [{'symbol': '069500', 'weight': '25'}], 'price_mode': mode}

    entry = settings.save(path, key, value, 0)

    assert settings.load(path)[key] == entry
    assert entry['value']['price_mode'] == mode


@pytest.mark.parametrize('kind,unmanaged', [
    ('domestic', 'ignore'), ('isa', 'sell'), ('pension', None), ('irp', 'ignore'),
])
def test_shared_settings_round_trip_comparison_options(tmp_path, kind, unmanaged):
    path = tmp_path / 'targets.yaml'
    key = f'balance.{kind}.draft.v1.demo.데모 계좌'
    options = {'band_pp': '4.25', 'min_trade': '12345', 'unmanaged': unmanaged}
    value = {'targets': [{'symbol': '111111', 'weight': '50'}], **options}

    entry = settings.save(path, key, value, 0)

    assert settings.load(path)[key] == entry
    assert {key: entry['value'][key] for key in options} == options


@pytest.mark.parametrize('invalid', [
    {'band_pp': '101'}, {'band_pp': 'NaN'}, {'min_trade': '1.25'},
    {'min_trade': '-1'}, {'unmanaged': 'unknown'},
])
def test_invalid_comparison_options_leave_saved_settings_intact(tmp_path, invalid):
    path = tmp_path / 'targets.yaml'
    key = 'balance.isa.draft.v1.demo.데모 계좌'
    value = {'targets': [{'symbol': '111111', 'weight': '50'}], 'band_pp': '4'}
    entry = settings.save(path, key, value, 0)

    with pytest.raises(ConfigError):
        settings.save(path, key, {**value, **invalid}, 1)
    assert settings.load(path)[key] == entry


def test_account_names_are_versioned_independently_of_connection_and_target_data(tmp_path):
    targets = tmp_path / 'targets.yaml'
    credentials = tmp_path / '.env'
    targets.write_text('example targets\n')
    credentials.write_text('example connection\n')
    draft = 'balance.isa.draft.v1.demo.데모 계좌'
    draft_entry = settings.save(targets, draft, {'targets': [{'symbol': '411060', 'weight': 31}]}, 0)
    app = web.WebApp(targets_path=targets, broker_factory=web.demo_factory(), token='test', allowed_hosts={'localhost'})
    headers = {'Host': 'localhost', 'X-Rebalancer-Token': 'test'}
    names = {'us': '달러 투자', 'domestic': '메인 계좌', 'isa': '💼' * 32, 'pension': '연금 투자', 'irp': '퇴직금'}

    for kind, name in names.items():
        key = f'balance.account-name.v1.{kind}'
        body = json.dumps({'key': key, 'value': f' {name} ', 'version': 0}).encode()
        response = app.handle('POST', '/api/settings', headers, body)
        assert response.status == 200
        assert json.loads(response.body)['entry'] == {'value': name, 'version': 1}

    us_key = 'balance.account-name.v1.us'
    assert settings.save(targets, us_key, '  ', 1) == {'value': '', 'version': 2}
    with pytest.raises(settings.Conflict):
        settings.save(targets, us_key, '다른 기기의 이름', 1)
    response = app.handle('GET', '/api/settings', headers)
    entries = json.loads(response.body)['entries']
    assert entries[draft] == draft_entry
    assert entries[us_key] == {'value': '', 'version': 2}
    assert all(entries[f'balance.account-name.v1.{kind}']['value'] == name
               for kind, name in names.items() if kind != 'us')
    assert targets.read_text() == 'example targets\n'
    assert credentials.read_text() == 'example connection\n'


@pytest.mark.parametrize('key,value',[
    ('password','secret'),
    (settings.MENU,['home']*6),
    (settings.MENU,[{}]*6),
    ('balance.isa.draft.v1.real.12****34-01',{'targets':[{'symbol':'411060','weight':101}]}),
    ('balance.isa.draft.v1.real.12****34-01',{'targets':[{'symbol':'411060','weight':25}], 'price_mode':'offset'}),
    ('balance.isa.draft.v1.real.12****34-01',{'targets':[{'symbol':'411060','weight':25}], 'price_mode':None}),
    ('balance.account-name.v1.home', '홈 별명'),
    ('balance.account-name.v1.us', ['미국주식']),
    ('balance.account-name.v1.us', '💼' * 33),
    ('balance.account-name.v1.us', '미국주식\n'),
    ('balance.account-name.v1.us', '미국\x7f주식'),
    ('balance.account-name.v1.us', '미국\u2028주식'),
    ('balance.account-name.v1.us', '\ud800'),
])
def test_invalid_setting_never_creates_file(tmp_path,key,value):
    path=tmp_path/'targets.yaml'
    with pytest.raises(ConfigError):settings.save(path,key,value,0)
    assert not settings.path_for(path).exists()

def test_authenticated_settings_api_and_restart(tmp_path):
    from kis_rebalancer.web_auth import PasswordAuth,hash_password
    path=tmp_path/'targets.yaml'
    app=web.WebApp(targets_path=path,broker_factory=web.demo_factory(),token='test',allowed_hosts={'localhost'})
    headers={'Host':'localhost','X-Rebalancer-Token':'test'}
    payload={'key':settings.MENU,'value':settings.KINDS,'version':0}
    assert app.handle('POST','/api/settings',{'Host':'localhost'},json.dumps(payload).encode()).status==403
    assert app.handle('POST','/api/settings',headers,json.dumps(payload).encode()).status==200
    assert app.handle('POST','/api/settings',headers,json.dumps(payload).encode()).status==409
    second=web.WebApp(targets_path=path,broker_factory=web.demo_factory(),token='test',allowed_hosts={'localhost'})
    result=second.handle('GET','/api/settings',headers)
    assert json.loads(result.body)['entries'][settings.MENU]['value']==settings.KINDS
    secure=web.WebApp(targets_path=path,broker_factory=web.demo_factory(),token='test',allowed_hosts={'localhost'},
                      auth=PasswordAuth(hash_password('test-password-only')))
    assert secure.handle('GET','/api/settings',headers).status==401
    assert secure.handle('POST','/api/settings',headers,json.dumps(payload).encode()).status==401
    assert app.latest is None and app.executions=={}
