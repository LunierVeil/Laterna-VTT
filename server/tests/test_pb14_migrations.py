import json
import sqlite3
from contextlib import closing
import pytest
from sqlalchemy import create_engine
from app.schema_migrations import initialize_empty_database,upgrade_beta_staging
from app.schema_catalog import ACCESS_POLICY_REVISION,CURRENT_REVISION,SchemaState,inspect_schema,schema_revision
from .test_pb12_migrations import _seed_campaign


def seed(c):
    _seed_campaign(c)
    c.exec_driver_sql("INSERT INTO instance_state VALUES (1,'c1',0)")
    c.exec_driver_sql("INSERT INTO tokens (id,scene_id,name,x,y,size,color,layer,vision_range,emits_light) VALUES ('t1','s1','PC',100,100,1,'#ffffff','tokens',123,456)")


def test_0004_upgrade_preserves_legacy_without_activation_and_sql_constraints(tmp_path):
    root=tmp_path/'.laterna-upgrade-staging-test'/'copy';root.mkdir(parents=True)
    (root/'.laterna-upgrade-in-progress').write_text('isolated fixture')
    path=root/'lanterna.db';engine=create_engine(f'sqlite:///{path}')
    with engine.connect() as c:initialize_empty_database(c,revision=ACCESS_POLICY_REVISION,seed=seed)
    with engine.connect() as c:upgrade_beta_staging(c)
    engine.dispose()
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        assert schema_revision(db)==CURRENT_REVISION and inspect_schema(db) is SchemaState.CURRENT
        assert db.execute('SELECT vision_range,emits_light,vision_json FROM tokens').fetchall()==[(123,456,None)]
        assert db.execute('SELECT lighting_json FROM scenes').fetchall()==[(None,)]
        assert db.execute('SELECT * FROM light_sources').fetchall()==[]
        sql="INSERT INTO light_sources VALUES ('light','s1',?,?,?, ?,?,?,?,?)"
        for args in [('scene',None,100,100,-1,50,1,'public'),('scene',None,100,100,51,50,1,'public'),('scene',None,100,100,0,float('inf'),1,'public'),('scene',None,100,100,0,50,2,'public'),('token',None,None,None,0,50,1,'public')]:
            with pytest.raises(sqlite3.IntegrityError):db.execute(sql,args)
        db.execute(sql,('token','t1',None,None,0,50,1,'public'));db.commit()
        db.execute("DELETE FROM tokens WHERE id='t1'");db.commit()
        assert db.execute('SELECT * FROM light_sources').fetchall()==[]
        db.execute(sql,('scene',None,100,100,0,50,1,'gm'));db.commit()
        # Delete the campaign's active pointer first; then actual scene FK cascade.
        db.execute("UPDATE campaigns SET active_scene_id=NULL");db.execute("DELETE FROM scenes WHERE id='s1'");db.commit()
        assert db.execute('SELECT * FROM light_sources').fetchall()==[]


def test_current_backup_restore_preserves_sources_and_vision(tmp_path):
    from app.models import LightSourceRecord
    from app.db import Base
    from app.data_home import resolve_storage
    from app.instance_backup import create_backup,verify_backup
    from app.instance_restore import restore_backup
    home=tmp_path/'home';home.mkdir();(home/'uploads').mkdir();(home/'gm_key.txt').write_text('synthetic-key')
    engine=create_engine(f'sqlite:///{home / "lanterna.db"}')
    def populate(c):
        seed(c)
        c.exec_driver_sql("UPDATE scenes SET lighting_json=?",(json.dumps({'ambient':'none'}),))
        c.exec_driver_sql("UPDATE tokens SET vision_json=?",(json.dumps({'enabled':True,'range':250}),))
        c.exec_driver_sql("INSERT INTO light_sources VALUES ('light','s1','token','t1',NULL,NULL,30,200,1,'public')")
    with engine.connect() as c:initialize_empty_database(c,seed=populate)
    engine.dispose()
    schema={t.name:set(t.columns.keys()) for t in Base.metadata.sorted_tables}
    paths=resolve_storage({'LANTERNA_DATA_HOME':str(home)},server_dir=tmp_path,cwd=tmp_path)
    create_backup(paths,tmp_path/'backup',schema,external_key=False)
    verify_backup(tmp_path/'backup',schema);restore_backup(tmp_path/'backup',tmp_path/'restored',schema)
    with closing(sqlite3.connect(tmp_path/'restored'/'lanterna.db')) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute('SELECT * FROM light_sources').fetchall()==[('light','s1','token','t1',None,None,30,200,1,'public')]
        assert json.loads(db.execute('SELECT vision_json FROM tokens').fetchone()[0])=={'enabled':True,'range':250}
