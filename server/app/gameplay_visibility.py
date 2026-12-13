"""Bounded exact LOS policy; immutable DB capture, no transport or authorization.

The recipient boundary must validate session/scope and stamp before publication.
Unsupported/missing observers yield own-only, never a positive visibility lease.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import threading
from types import SimpleNamespace

from sqlalchemy import select

from . import fog
from .line_of_sight import SightState
from .models import Character, Scene, Token, Wall, LightSourceRecord
from .scene_sight import prepare_scene_geometry

MAX_TOKENS = 32
MAX_WALLS = 200
MAX_BYTES = 1_000_000
CPU_SECONDS = .5
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='laterna-los')
_capacity = threading.BoundedSemaphore(1)


class Witnessed(dict):
    """Internal provenance, NOT a DTO field; json serializes dictionary keys only."""
    def __init__(self, data, stamp, *, access_stamp=None):
        super().__init__(data)
        self.los_stamp = stamp
        self.access_stamp = access_stamp

    def __deepcopy__(self, memo):
        from copy import deepcopy
        copied = Witnessed(
            {deepcopy(k, memo): deepcopy(v, memo) for k, v in self.items()},
            deepcopy(self.los_stamp, memo),
            access_stamp=deepcopy(self.access_stamp, memo),
        )
        for attr in ("visual_stamp", "preview_source", "preview_epoch", "preview_stream"):
            if hasattr(self, attr):
                setattr(copied, attr, deepcopy(getattr(self, attr), memo))
        return copied


@dataclass(frozen=True, slots=True)
class Target:
    id: str
    x: float
    y: float
    layer: str
    owner_id: str | None
    character_id: str | None
    system: str | None
    character_owner: str | None
    vision_json: str | None = None


@dataclass(frozen=True, slots=True)
class Obstacle:
    scene_id: str
    x1: float
    y1: float
    x2: float
    y2: float
    kind: str
    door_state: str | None
    blocks_sight: bool


@dataclass(frozen=True, slots=True)
class Capture:
    id: str
    campaign_id: str
    width: int
    height: int
    seq: int
    fog_json: str
    tokens: tuple[Target, ...]
    walls: tuple[Obstacle, ...]
    stamp: str
    over_budget: bool
    lighting_json: str | None = None
    sources: tuple = ()


@dataclass(frozen=True, slots=True)
class Visibility:
    ids: frozenset[str]
    status: str
    destination: bool = False
    visuals: dict | None = None


async def capture_scene(db, scene_id: str, actor_id: str) -> Capture | None:
    """Caller owns a physical read transaction; no live ORM values cross threads."""
    scene = (await db.execute(select(Scene.__table__).where(Scene.id == scene_id))).mappings().first()
    if scene is None:
        return None
    tokens = (await db.execute(select(Token.__table__).where(Token.scene_id == scene_id)
              .order_by((Token.owner_id == actor_id).desc(), Token.id).limit(MAX_TOKENS + 1))).mappings().all()
    walls = (await db.execute(select(Wall.__table__).where(Wall.scene_id == scene_id)
             .order_by(Wall.id).limit(MAX_WALLS + 1))).mappings().all()
    chars = (await db.execute(select(Character.__table__).where(Character.id.in_(
        [t['character_id'] for t in tokens if t['character_id']])).order_by(Character.id))).mappings().all()
    from . import config
    sources = (await db.execute(select(LightSourceRecord.__table__).where(LightSourceRecord.scene_id == scene_id).order_by(LightSourceRecord.id).limit(16))).mappings().all()
    raw = json.dumps([dict(scene), [dict(t) for t in tokens], [dict(w) for w in walls],
                      [dict(c) for c in chars], [dict(s) for s in sources], config.EXPERIMENTAL_VISIBILITY], sort_keys=True, default=str).encode()
    characters = {c['id']: c for c in chars if c['campaign_id'] == scene['campaign_id']}
    return Capture(scene_id, scene['campaign_id'], scene['width'], scene['height'], scene['seq'],
        scene['fog_json'] or '[]', tuple(Target(t['id'], t['x'], t['y'], t['layer'], t['owner_id'],
        t['character_id'], characters.get(t['character_id'], {}).get('system'),
        characters.get(t['character_id'], {}).get('owner_id'), t['vision_json']) for t in tokens),
        tuple(Obstacle(w['scene_id'], w['x1'], w['y1'], w['x2'], w['y2'], w['kind'],
                       w['door_state'], w['blocks_sight']) for w in walls),
        hashlib.sha256(raw).hexdigest(), len(raw) > MAX_BYTES or len(tokens) > MAX_TOKENS or len(walls) > MAX_WALLS or len(sources) > 15, scene['lighting_json'], tuple(dict(s) for s in sources))


def own_only(frame: Capture, actor, status: str) -> Visibility:
    return Visibility(frozenset(t.id for t in frame.tokens if t.owner_id == actor.id and t.layer != 'gm'), status)


def calculate(frame: Capture, actor, destination=None) -> Visibility:
    own = own_only(frame, actor, 'unavailable')
    if frame.over_budget:
        return own_only(frame, actor, 'budget')
    if frame.lighting_json is not None:
        return calculate_lighting(frame,actor,destination)
    observers = [t for t in frame.tokens if t.owner_id == actor.id and t.layer != 'gm'
                 and t.system == 'dnd5e' and t.character_owner == actor.id]
    if len(observers) != 1:
        return own_only(frame, actor, 'observer_unavailable')
    try:
        geometry = prepare_scene_geometry(SimpleNamespace(id=frame.id, width=frame.width, height=frame.height), frame.walls)
        observer = (observers[0].x, observers[0].y)
        if geometry.point_sight(observer, observer).state is not SightState.CLEAR:
            return own_only(frame, actor, 'observer_on_obstacle')
        regions = json.loads(frame.fog_json)
        allowed = set(own.ids)
        for token in frame.tokens:
            if token.id in allowed or token.layer == 'gm' or fog.contains_point(regions, token.x, token.y):
                continue
            if geometry.point_sight(observer, (token.x, token.y)).state is SightState.CLEAR:
                allowed.add(token.id)
        visible_destination = False
        if destination:
            token_id, x, y = destination
            visible_destination = token_id in own.ids or (token_id in allowed and
                not fog.contains_point(regions, x, y) and geometry.point_sight(observer, (x, y)).state is SightState.CLEAR)
        return Visibility(frozenset(allowed), 'complete', visible_destination)
    except Exception:
        # Invalid/unsupported geometry is unavailable. Never skip a bad wall.
        return own


async def calculate_bounded(frame: Capture, actor, destination=None) -> Visibility:
    if not _capacity.acquire(blocking=False):
        return own_only(frame, actor, 'busy')

    def work():
        try:
            return calculate(frame, actor, destination)
        finally:
            _capacity.release()

    try:
        future = _executor.submit(work)
    except BaseException:
        _capacity.release()
        raise
    try:
        async with asyncio.timeout(CPU_SECONDS):
            return await asyncio.shield(asyncio.wrap_future(future))
    except TimeoutError:
        return own_only(frame, actor, 'timeout')


def calculate_lighting(frame,actor,destination=None):
    from math import hypot,isfinite
    from . import config
    from .lighting import LightSource,LightingField,Ambient,Brightness
    own=own_only(frame,actor,'unavailable')
    if not config.EXPERIMENTAL_VISIBILITY:return own
    try:
        settings=json.loads(frame.lighting_json)
        geometry=prepare_scene_geometry(SimpleNamespace(id=frame.id,width=frame.width,height=frame.height),frame.walls)
        regions=json.loads(frame.fog_json)
        observers=[]
        for t in frame.tokens:
            if t.owner_id!=actor.id or t.layer=='gm' or t.system!='dnd5e' or t.character_owner!=actor.id or not t.vision_json:continue
            vision=json.loads(t.vision_json)
            if vision.get('enabled') is not True:continue
            limit=vision.get('range')
            if limit is not None and (isinstance(limit,bool) or not isinstance(limit,(int,float)) or not isfinite(limit) or limit<=0):return own
            if not fog.contains_point(regions,t.x,t.y) and geometry.point_sight((t.x,t.y),(t.x,t.y)).state is SightState.CLEAR:observers.append((t,limit))
        if not observers and not actor.is_gm:return own
        def prelight(x,y):
            return not fog.contains_point(regions,x,y) and any((limit is None or hypot(t.x-x,t.y-y)<=limit) and geometry.point_sight((t.x,t.y),(x,y)).state is SightState.CLEAR for t,limit in observers)
        sources=[]
        tokens={t.id:t for t in frame.tokens}
        # Structural integrity precedes recipient exclusion: corruption is not
        # an empty light field, especially with ambient full. The capture is
        # scene-scoped, so a foreign FK-valid token is missing here too.
        for row in frame.sources:
            if row['anchor_kind']=='token' and row['token_id'] not in tokens:
                raise ValueError('invalid authoritative light anchor')
            if row['anchor_kind'] not in ('token','scene'):
                raise ValueError('invalid authoritative anchor kind')
        for row in frame.sources:
            if (not actor.is_gm and row['visibility']!='public') or not row['enabled']:continue
            if row['anchor_kind']=='token':
                anchor=tokens.get(row['token_id'])
                if anchor is None or not actor.is_gm and (anchor.layer=='gm' or not prelight(anchor.x,anchor.y)):continue
                x,y=anchor.x,anchor.y
            else:
                x,y=row['x'],row['y']
                if not actor.is_gm and not prelight(x,y):continue
            if not 0<row['dim_radius']<=hypot(frame.width,frame.height):raise ValueError('source radius outside scene bound')
            sources.append(LightSource(geometry,(x,y),row['dim_radius'],bright_radius=row['bright_radius']))
        field=LightingField(geometry,sources,ambient=Ambient(settings['ambient']))
        def visible(x,y):
            return prelight(x,y) and field.point_brightness((x,y)) in (Brightness.BRIGHT,Brightness.DIM)
        allowed=own.ids | frozenset(t.id for t in frame.tokens if t.layer!='gm' and visible(t.x,t.y))
        end=False
        if destination:
            tid,x,y=destination;end=tid in own.ids or tid in allowed and visible(x,y)
        visuals={'settings':{'ambient':settings['ambient'],'sources':[{'x':v.position[0],'y':v.position[1],'radius':v.radius,'bright_radius':v.bright_radius} for v in sources]},'observer_id':None,'observers':[{'x':t.x,'y':t.y,'range':limit} for t,limit in observers]}
        return Visibility(allowed,'complete',end,visuals)
    except Exception:return own
