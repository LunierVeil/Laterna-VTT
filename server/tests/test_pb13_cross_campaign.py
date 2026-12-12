"""Reuse accepted isolated campaign worlds for new derivative boundaries."""
import pytest
from app import main,previews
from .test_campaign_isolation import worlds,game_headers


@pytest.mark.parametrize('representation',['original','thumbnail','preview'])
def test_original_and_derivatives_never_cross_campaign(worlds,monkeypatch,tmp_path,representation):
    client,tokens,_=worlds
    monkeypatch.setattr(previews,'UPLOAD_DIR',main.UPLOAD_DIR)
    monkeypatch.setattr(previews,'PREVIEW_DIR',tmp_path/'private-derivatives')
    own='a'*32+'.png';foreign='b'*32+'.png'
    route=lambda name:'/uploads/'+name if representation=='original' else f'/api/media/{name}/{representation}'
    headers=game_headers(client,tokens['a'])
    assert client.get(route(own),headers=headers).status_code==200
    result=client.get(route(foreign),headers=headers)
    assert result.status_code==404
    assert result.headers['cache-control']=='private, no-store'
    assert 'Cookie' in result.headers['vary']
    assert client.get(route(own)).status_code in (401,404)
