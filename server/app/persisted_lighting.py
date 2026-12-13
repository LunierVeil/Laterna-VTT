"""PB-14 canonical GM mutations; output is an authoritative scene refresh."""
import json
from math import hypot,isfinite
from sqlalchemy import select
from . import config
from .models import LightSourceRecord,Token
from .handlers import CommandError


def number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(value):
        raise CommandError('нужно конечное число')
    return value


async def mutate(db,scene,actor,payload):
    if not actor.is_gm:raise CommandError('светом управляет только ГМ')
    op=payload.get('op')
    if op=='scene':
        if 'settings' not in payload:raise CommandError('нужно явно указать settings')
        settings=payload['settings']
        if settings is None:scene.lighting_json=None
        else:
            if not config.EXPERIMENTAL_VISIBILITY:raise CommandError('расчёт света недоступен')
            if not isinstance(settings,dict) or settings.get('ambient') not in ('none','full'):
                raise CommandError('окружающий свет: none или full')
            scene.lighting_json=json.dumps({'ambient':settings['ambient']})
    else:
        if not config.EXPERIMENTAL_VISIBILITY or scene.lighting_json is None:
            raise CommandError('сначала включите сохраняемый свет')
        if op=='vision':
            token=await db.get(Token,payload.get('token_id'))
            if token is None or token.scene_id!=scene.id:raise CommandError('токен недоступен')
            enabled=payload.get('enabled');radius=payload.get('range')
            if type(enabled) is not bool or radius is not None and number(radius)<=0:raise CommandError('неверное зрение')
            token.vision_json=json.dumps({'enabled':enabled,'range':radius})
        elif op in ('create','update','delete'):
            rows=(await db.scalars(select(LightSourceRecord).where(LightSourceRecord.scene_id==scene.id))).all()
            row=next((r for r in rows if r.id==payload.get('id')),None)
            if op!='create' and row is None:raise CommandError('источник недоступен')
            if op=='delete':await db.delete(row)
            else:
                if op=='create':
                    if len(rows)>=15:raise CommandError('не более 15 источников')
                    row=LightSourceRecord(scene_id=scene.id)
                data=payload.get('source')
                if not isinstance(data,dict):raise CommandError('неверный источник')
                if op=='update':
                    current={key:getattr(row,key) for key in ('anchor_kind','token_id','x','y','bright_radius','dim_radius','enabled','visibility')}
                    data={**current,**data}
                kind=data.get('anchor_kind');token_id=data.get('token_id')
                if kind=='token':
                    token=await db.get(Token,token_id)
                    if token is None or token.scene_id!=scene.id:raise CommandError('токен недоступен')
                    x=y=None
                elif kind=='scene' and token_id is None:
                    x,y=number(data.get('x')),number(data.get('y'))
                    if not (0<=x<=scene.width and 0<=y<=scene.height):raise CommandError('источник вне сцены')
                else:raise CommandError('неверная привязка')
                bright,dim=number(data.get('bright_radius')),number(data.get('dim_radius'))
                if not 0<=bright<=dim or not 0<dim<=hypot(scene.width,scene.height):raise CommandError('неверные радиусы')
                enabled,visibility=data.get('enabled'),data.get('visibility')
                if type(enabled) is not bool or visibility not in ('public','gm'):raise CommandError('неверная видимость')
                for key,value in dict(anchor_kind=kind,token_id=token_id,x=x,y=y,bright_radius=bright,dim_radius=dim,enabled=enabled,visibility=visibility).items():setattr(row,key,value)
                if op=='create':db.add(row)
        else:raise CommandError('неверная операция света')
    await db.flush()
    return 'scene.updated',{'lighting_changed':True,'width':scene.width,'height':scene.height,'grid_size':scene.grid_size,'name':scene.name,'background_url':scene.background_url}


async def required(db,scene_id):
    from .models import Scene
    scene=await db.get(Scene,scene_id)
    return config.EXPERIMENTAL_VISIBILITY or scene is not None and scene.lighting_json is not None
