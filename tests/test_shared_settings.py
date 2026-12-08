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
    with pytest.raises(settings.Conflict):
        settings.save(path,settings.MENU,settings.KINDS,0)
    assert settings.load(path)[settings.MENU]['value']==menu
    assert settings.path_for(path).stat().st_mode & 0o777 == 0o600

@pytest.mark.parametrize('key,value',[
    ('password','secret'),
    (settings.MENU,['home']*6),
    (settings.MENU,[{}]*6),
    ('balance.isa.draft.v1.real.12****34-01',{'targets':[{'symbol':'411060','weight':101}]}),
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
