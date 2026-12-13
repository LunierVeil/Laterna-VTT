import pytest
from app.lighting import LightSource, LightingField, Ambient
from app.line_of_sight import PreparedGeometry


def test_model_b_closed_boundaries_priority_and_binary_compatibility():
    from app import lighting
    assert hasattr(lighting, "Brightness"), "Model B classification missing"
    Brightness=lighting.Brightness
    g=PreparedGeometry([],width=100,height=100)
    source=LightSource(g,(10,10),20,bright_radius=5)
    field=LightingField(g,[source],ambient=Ambient.NONE)
    assert field.point_brightness((15,10)) is Brightness.BRIGHT
    assert field.point_brightness((15.001,10)) is Brightness.DIM
    assert field.point_brightness((30,10)) is Brightness.DIM
    assert field.point_brightness((30.001,10)) is Brightness.DARKNESS
    other=LightSource(g,(20,10),20,bright_radius=5)
    assert LightingField(g,[source,other],ambient=Ambient.NONE).point_brightness((20,10)) is Brightness.BRIGHT
    assert field.point_light((30,10)).state.value=='lit'
    assert LightingField(g,[source],ambient=Ambient.FULL).point_brightness((90,90)) is Brightness.BRIGHT


@pytest.mark.parametrize('bright',[-1,21,float('nan'),True])
def test_invalid_bright_radius_rejected(bright):
    from app import lighting
    assert hasattr(lighting, "Brightness"), "Model B classification missing"
    Brightness=lighting.Brightness
    g=PreparedGeometry([],width=100,height=100)
    with pytest.raises(ValueError):LightSource(g,(10,10),20,bright_radius=bright)


def test_pre_light_anchor_eligibility_personal_union_and_secrecy(monkeypatch):
    import json
    from dataclasses import replace
    from app import config,gameplay_visibility as los
    from app.roles import Actor
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    vision=json.dumps({'enabled':True,'range':100})
    a=los.Target('a',10,10,'tokens','alice','pc-a','dnd5e','alice',vision)
    b=los.Target('b',200,10,'tokens','alice','pc-b','dnd5e','alice',vision)
    target=los.Target('npc',220,10,'tokens',None,'monster','mob',None)
    source=dict(anchor_kind='token',token_id='npc',x=None,y=None,bright_radius=10,dim_radius=50,enabled=True,visibility='public')
    frame=los.Capture('s','c',400,400,0,'[]',(a,b,target),(),'stamp',False,'{"ambient":"none"}',(source,))
    result=los.calculate(frame,Actor('alice','Alice'))
    assert 'npc' in result.ids and len(result.visuals['observers'])==2
    assert 'token_id' not in json.dumps(result.visuals)
    assert 'npc' not in los.calculate(replace(frame,tokens=(a,target)),Actor('alice','Alice')).ids
    for token in [replace(target,layer='gm'),replace(target,x=350)]:
        result=los.calculate(replace(frame,tokens=(a,b,token)),Actor('alice','Alice'))
        assert 'npc' not in result.ids and not result.visuals['settings']['sources']
    result=los.calculate(replace(frame,sources=({**source,'visibility':'gm'},)),Actor('alice','Alice'))
    assert 'npc' not in result.ids and not result.visuals['settings']['sources']
    assert los.calculate(frame,Actor('other','Other')).ids==frozenset()
    bob=los.Target('bob',390,10,'tokens','bob','pc-bob','dnd5e','bob',vision)
    both=replace(frame,tokens=(a,b,bob,target))
    assert 'npc' in los.calculate(both,Actor('alice','Alice')).ids
    assert 'npc' not in los.calculate(both,Actor('bob','Bob')).ids
    bob=replace(bob,x=210)
    independent=replace(frame,tokens=(a,bob,target))
    assert 'npc' in los.calculate(independent,Actor('bob','Bob')).ids
    assert 'npc' not in los.calculate(independent,Actor('alice','Alice')).ids
    assert target.layer=='tokens', 'discovery never changes canonical hiding'



def test_opted_in_invalid_geometry_and_budget_never_broaden(monkeypatch):
    import json
    from dataclasses import replace
    from app import config,gameplay_visibility as los
    from app.roles import Actor
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    pc=los.Target('pc',10,10,'tokens','a','pc','dnd5e','a','{"enabled":true,"range":null}')
    npc=los.Target('npc',20,10,'tokens',None,'npc','mob',None)
    frame=los.Capture('s','c',100,100,0,'[]',(pc,npc),(),'stamp',False,'{"ambient":"full"}',())
    assert 'npc' in los.calculate(frame,Actor('a','A')).ids
    for broken in [replace(frame,over_budget=True),replace(frame,lighting_json='broken'),replace(frame,walls=(los.Obstacle('s',50,0,50,100,'unsupported',None,False),))]:
        assert los.calculate(broken,Actor('a','A')).ids==frozenset({'pc'})
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',False)
    assert los.calculate(frame,Actor('a','A')).ids==frozenset({'pc'})


@pytest.mark.parametrize('private',[False,True])
def test_corrupt_token_reference_cannot_fall_back_to_ambient_full(monkeypatch,private):
    from app import config,gameplay_visibility as los
    from app.roles import Actor
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    pc=los.Target('pc',10,10,'tokens','a','pc','dnd5e','a','{"enabled":true,"range":null}')
    npc=los.Target('npc',20,10,'tokens',None,'npc','mob',None)
    source=dict(anchor_kind='token',token_id='missing-or-foreign',x=None,y=None,bright_radius=1,dim_radius=20,enabled=True,visibility='gm' if private else 'public')
    frame=los.Capture('s','c',100,100,0,'[]',(pc,npc),(),'stamp',False,'{"ambient":"full"}',(source,))
    result=los.calculate(frame,Actor('a','A'))
    assert result.ids==frozenset({'pc'})
    assert result.status=='unavailable' and result.visuals is None
