"""Synthetic PB00 30/200/15 CPU comparison; no database or network access."""
import asyncio
import json
from dataclasses import replace
from math import ceil
from pathlib import Path
import os
import sys
import tempfile
from time import perf_counter


def main():
    with tempfile.TemporaryDirectory(prefix='laterna-pb14-perf-') as home:
        os.environ['DATABASE_URL']='sqlite+aiosqlite:///:memory:'
        os.environ['UPLOAD_DIR']=str(Path(home)/'uploads')
        os.environ['GM_KEY_FILE']=str(Path(home)/'key')
        os.environ['LANTERNA_EXPERIMENTAL_VISIBILITY']='1'
        os.environ.pop('LANTERNA_DATA_HOME',None)
        os.environ.pop('LANTERNA_PORTABLE',None)
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
        from los_baseline import scenes
        from app import gameplay_visibility as los
        from app.roles import Actor
        data=scenes()['complex']
        actor=Actor('player','synthetic')
        tokens=tuple(los.Target(str(i),t['x'],t['y'],t['layer'],t['owner'],'pc' if i==0 else None,'dnd5e' if i==0 else None,'player' if i==0 else None,'{"enabled":true,"range":null}' if i==0 else None) for i,t in enumerate(data['tokens']))
        walls=tuple(los.Obstacle('s',w['x1'],w['y1'],w['x2'],w['y2'],w['kind'],w['door_state'],w['blocks_sight']) for w in data['walls'])
        sources=tuple(dict(anchor_kind='scene',x=105+i*126,y=105,bright_radius=300,dim_radius=700,enabled=True,visibility='public') for i in range(15))
        old=los.Capture('s','c',data['width'],data['height'],0,'[]',tokens,walls,'stamp',False)
        new=replace(old,lighting_json='{"ambient":"none"}',sources=sources)
        report={}
        async def measure():
          for name,frame in [('legacy',old),('persisted',new)]:
            los.calculate(frame,actor)
            samples=[]
            for _ in range(8):
                start=perf_counter();value=los.calculate(frame,actor);samples.append((perf_counter()-start)*1000)
            bound_start=perf_counter();bounded=await los.calculate_bounded(frame,actor);bound_ms=(perf_counter()-bound_start)*1000
            ordered=sorted(samples)
            report[name]={'samples_ms':samples,'median_ms':ordered[ceil(len(ordered)*.5)-1],'p95_ms':ordered[ceil(len(ordered)*.95)-1],'visible':len(value.ids),'bounded_status':bounded.status,'bounded_elapsed_ms':bound_ms}
        asyncio.run(measure())
        report['method']='Same synthetic 30 tokens/200 walls/15 explicit lights; one warmup, 8 sequential CPU samples; direct calculation plus existing bounded wrapper in one runtime event loop; no production SLA or baseline renderer claim.'
        print(json.dumps(report))


if __name__=='__main__':main()
