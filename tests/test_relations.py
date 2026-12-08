"""Fleet relations, waiting propagation and backward-compatible T3 metadata ingestion."""

import json
import sqlite3
from unittest.mock import patch

from vibeobservatory import ingest_t3, server
from vibeobservatory.db import connect, init_db

START = '2026-01-01T10:00:00Z'
LATER = '2026-01-01T11:00:00Z'


def thread(con, tid, parent=None, relation=None, run='completed', **extra):
    values = dict(thread_id=tid, title='Example ' + tid, created_at=START, updated_at=LATER,
                  parent_thread_id=parent, relation=relation, run_status=run, run_started_at=START, **extra)
    con.execute(f"INSERT INTO t3_threads ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                tuple(values.values()))
    con.commit()


def fleet(path):
    with patch.object(server, 'db', side_effect=lambda: connect(path, readonly=True)):
        return server._fleet(30)


def test_delegate_finishes_and_launched_does_not_wait(tmp_path):
    path = tmp_path / 'store.sqlite'
    con = init_db(path)
    thread(con, 'parent')
    thread(con, 'child', 'parent', 'subagent', 'running')
    assert fleet(path)['projects'] == []
    agents = {a['thread_id']: a for a in fleet(path)['agents']}
    assert (agents['parent']['status'], agents['parent']['waiting_on'], agents['parent']['status_since']) == (
        'waiting', 1, START)
    con.execute("UPDATE t3_threads SET run_status='completed' WHERE thread_id='child'")
    con.commit()
    assert next(a for a in fleet(path)['agents'] if a['thread_id'] == 'parent')['status'] == 'idle'
    con.execute("UPDATE t3_threads SET relation='launched', run_status='running' WHERE thread_id='child'")
    con.commit()
    agents = {a['thread_id']: a for a in fleet(path)['agents']}
    assert agents['parent']['status'] == 'idle'
    assert agents['child']['parent_title'] == 'Example parent'
    con.close()


def test_grandchild_approval_working_closed_parent_and_projects(tmp_path):
    path = tmp_path / 'store.sqlite'
    con = init_db(path)
    con.executemany('INSERT INTO t3_projects VALUES (?,?,?)', [('one', 'Same', 1), ('two', 'Same', 0)])
    thread(con, 'closed', archived=1, project_id='one')
    thread(con, 'parent', 'closed', 'launched', project_id='two')
    thread(con, 'child', 'parent', 'subagent')
    thread(con, 'grandchild', 'child', 'subagent', pending_requests=1, pending_since=LATER)
    agents = {a['thread_id']: a for a in fleet(path)['agents']}
    assert agents['grandchild']['status'] == 'approval'
    assert agents['parent']['status'] == agents['child']['status'] == 'waiting'
    assert agents['parent']['parent_title'] == 'Example closed'
    assert agents['parent']['relation'] == 'launched'
    con.execute("UPDATE t3_threads SET run_status='running' WHERE thread_id='parent'")
    con.commit()
    assert next(a for a in fleet(path)['agents'] if a['thread_id'] == 'parent')['status'] == 'working'
    con.execute("UPDATE t3_threads SET pending_requests=1 WHERE thread_id='parent'")
    con.commit()
    parent = next(a for a in fleet(path)['agents'] if a['thread_id'] == 'parent')
    assert (parent['status'], parent['waiting_on']) == ('approval', 1)
    projects = {p['id']: p for p in fleet(path)['projects']}
    assert projects['one'] == dict(id='one', title='Same', pinned=True, open_threads=0, last_used_at=LATER)
    assert projects['two']['open_threads'] == 1
    con.close()


def test_cycles_duplicates_and_transcript_children():
    rows = [dict(thread_id='a', parent_thread='b', relation='subagent'),
            dict(thread_id='b', parent_thread='a', relation='subagent')]
    statuses = dict(a='idle', b='idle')
    assert server._waiting(rows, {}, {}, statuses)['a'][0] == 0
    assert statuses == dict(a='idle', b='idle')
    statuses['b'] = 'approval'
    rows[1]['pending_since'] = START
    children = {'key': [dict(thread_id='b', session_key='native-b', status='running', launched_at=START)]}
    counts = server._waiting(rows, children, {'a': 'key'}, statuses)
    assert counts['a'] == (1, START)
    assert statuses['a'] == 'waiting'


def test_oldest_direct_child_and_native_start():
    rows = [dict(thread_id='parent'),
            dict(thread_id='newer', parent_thread='parent', relation='subagent', run_started_at=LATER),
            dict(thread_id='older', parent_thread='parent', relation='subagent', sub_started_at=START,
                 run_started_at=LATER)]
    statuses = dict(parent='idle', newer='working', older='working')
    assert server._waiting(rows, {}, {}, statuses)['parent'] == (2, START)
    assert server._lifecycle(None, {}, LATER, 'waiting')['status'] == 'running'
    assert server._thread_status({'sub_status': 'idle'}, LATER) == 'idle'
    rows = [dict(thread_id='a')]
    children = {'key': [dict(thread_id=None, session_key='native-b', status='running', launched_at=START)]}
    statuses = {'a': 'error'}
    assert server._waiting(rows, children, {'a': 'key'}, statuses)['a'] == (1, START)
    assert statuses['a'] == 'waiting'


def test_ingestion_old_and_current_schema(tmp_path):
    src_path = tmp_path / 'source.sqlite'
    src = sqlite3.connect(src_path)
    src.executescript('''
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT, title TEXT, provider_instance_id TEXT, created_at TEXT,
            archived_at TEXT, updated_at TEXT, deleted_at TEXT, payload_json TEXT);
        CREATE TABLE projection_projects (project_id TEXT, title TEXT, workspace_root TEXT);
        CREATE TABLE orchestration_v2_projection_subagents (
            thread_id TEXT, child_thread_id TEXT, status TEXT, origin TEXT, payload_json TEXT);
    ''')
    src.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,?,?)',
                ('old', 'Example', None, START, None, LATER, None, '{}'))
    src.execute('INSERT INTO orchestration_v2_projection_subagents VALUES (?,?,?,?,?)',
                ('old', 'native', 'idle', 'provider_native', '{}'))
    src.commit()

    class Source:
        snap = src_path

        def exists(self):
            return True

        def connect(self):
            c = sqlite3.connect(src_path.as_uri() + '?mode=ro', uri=True)
            c.row_factory = sqlite3.Row
            return c

        def status(self):
            return {}

    con = init_db(tmp_path / 'store.sqlite')
    with patch.object(ingest_t3, 't3_source', return_value=Source()):
        assert ingest_t3.refresh(con)['threads'] == 1
        assert con.execute('SELECT project_id, relation FROM t3_threads').fetchone()[:] == (None, None)
        assert con.execute('SELECT status, started_at FROM t3_subagents').fetchone()[:] == ('idle', None)
        src.executescript('''
            ALTER TABLE orchestration_v2_projection_threads ADD COLUMN project_id TEXT;
            ALTER TABLE projection_projects ADD COLUMN archived_at TEXT;
            ALTER TABLE projection_projects ADD COLUMN deleted_at TEXT;
            ALTER TABLE projection_projects ADD COLUMN pinned_at TEXT;
        ''')
        src.executemany('INSERT INTO projection_projects VALUES (?,?,?,?,?,?)', [
            ('active', 'Example', None, None, None, START),
            ('archived', 'Example', None, START, None, None),
            ('deleted', 'Example', None, None, START, None)])
        for tid, payload in [('delegate', {'lineage': {'parentThreadId': 'old', 'relationshipToParent': 'subagent'}}),
                             ('launched', {'delegatedFrom': {'threadId': 'old'}})]:
            src.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,?,?,?)',
                        (tid, 'Example', None, START, None, LATER, None, json.dumps(payload), 'active'))
        src.commit()
        ingest_t3.refresh(con)
    assert [r[0] for r in con.execute('SELECT project_id FROM t3_projects')] == ['active']
    assert dict(con.execute("SELECT thread_id, relation FROM t3_threads WHERE thread_id!='old'")) == {
        'delegate': 'subagent', 'launched': 'launched'}
    src.close()
    con.close()
