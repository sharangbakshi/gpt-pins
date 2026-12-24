"""Offline checks. Use a temporary database and synthetic records only."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'skills/gpt-pins/assets/marketplace/plugins'/'pinned-messages'))
import server as s


class PinsTests(unittest.TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        env = patch.dict(os.environ, CODEX_HOME=sandbox.name)
        env.start()
        self.addCleanup(env.stop)
        self.scope = 'test'
        self.tid = '12345678-1234-1234-1234-123456789012'

    def test_account_isolation(self):
        def account(user, workspace):
            return lambda *_: {'userId': user, 'workspaceRouting': {'chatgptAccountId': workspace}}
        a = s.account_scope(account('user','workspace'))
        self.assertNotEqual(a,s.account_scope(account('user','other')))
        self.assertNotEqual(a,s.account_scope(account('other','workspace')))
        with self.assertRaises(s.Unavailable):
            s.account_scope(lambda *_: {'requiresOpenaiAuth':True})
        self.assertEqual(s.library(self.scope,{})['count'],0)
        self.assertFalse((Path(os.environ['CODEX_HOME'])/'pinned-messages').exists())

    def test_only_text_and_no_client_supplied_body(self):
        for kind in ['commandExecution','reasoning','fileChange','mcpToolCall','developerMessage']:
            self.assertIsNone(s.message({'item':{'type':kind}}))
        self.assertIsNone(s.message({'item':{'type':'agentMessage','phase':'commentary','text':'progress'}}))
        with self.assertRaises(ValueError):
            s.validate('pins_save',dict(thread=self.tid,turn='t',id='m',revision='r',text='arbitrary'))
        with self.assertRaises(ValueError):
            s.validate('pins_remove',dict(thread=self.tid,turn='t',id='m',pinned=True))
        for tool in s.dispatch('tools/list',{})['tools']:
            self.assertEqual(tool['_meta']['ui']['visibility'],['app'])

    def test_selection_requires_review_and_preserves_source(self):
        chats = [{'id': self.tid, 'name': 'First'},
                 {'id': self.tid[:-1]+'3', 'name': 'Second'}]
        text = 'x' * 2600 + ' A distinctive phrase in both replies.'
        def rpc(_, method, params):
            if method == 'thread/search':
                self.assertTrue(params['currentAccountOnly'])
                return {'data': [{'thread': c} for c in chats]}
            if method == 'thread/searchOccurrences':
                return {'data': [{'turnId': 't', 'itemId': 'm'}] * 2}
            if method == 'thread/items/read':
                return {'data': [{'turnId': 't', 'item': {'type': 'agentMessage',
                                'id': 'm', 'text': text, 'phase': 'final_answer'}}]}
            self.fail(method)
        result = s.selection_matches(rpc, self.scope, {'selection':'distinctive phrase'})
        self.assertEqual([m['thread'] for m in result['messages']],[c['id'] for c in chats])
        self.assertTrue(all('distinctive phrase' in m['excerpt'] for m in result['messages']))
        self.assertEqual(s.library(self.scope,{})['count'],0)
        with self.assertRaises(s.Unavailable):
            s.selection_matches(rpc,self.scope,{'selection':'ok'})
        with self.assertRaises(ValueError):
            s.validate('pins_match',{'selection':'a distinctive phrase','thread':'not-a-chat'})
        self.assertEqual(s.selection_matches(rpc,self.scope,{'selection':'unrelated phrase'})['messages'],[])

    def test_search_page_scope_and_stale_removal(self):
        with s.storage(self.scope,create=True) as db:
            for i in range(29):
                db.execute('INSERT INTO pins VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (self.tid,'t',str(i),'Example','Sample','p','You','x'*3100+' Zürich',50-i,i,'v'))
        first=s.library(self.scope,{'query':'ZÜRICH','projectId':'p'})
        self.assertEqual(first['total'],29)
        self.assertEqual(first['next'],24)
        second=s.library(self.scope,{'offset':first['next']})
        self.assertEqual(len({r['id'] for r in first['messages']+second['messages']}),29)
        self.assertEqual(s.library(self.scope,{'sort':'message'})['messages'][0]['id'],'0')
        self.assertEqual(s.library('other',{})['total'],0)
        self.assertEqual(s.library(self.scope,{'projectId':'other'})['total'],0)
        args=dict(thread=self.tid,turn='t',id='11',pinned=10)
        with self.assertRaises(s.Unavailable):
            s.change(None,self.scope,args,False)
        self.assertEqual(s.library(self.scope,{})['count'],29)
        s.change(None,self.scope,dict(args,pinned=11),False)
        self.assertEqual(s.library(self.scope,{})['count'],28)


    def test_sync_only_changes_on_write(self):
        first = s.version(self.scope)
        with s.storage(self.scope, create=True) as db:
            db.execute('INSERT INTO pins VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (self.tid,'t','a','Sample','','','You','body',1,2,'r'))
        inserted = s.version(self.scope)
        self.assertNotEqual(first, inserted)
        self.assertNotEqual(inserted['store'], s.version('other')['store'])
        self.assertEqual(s.library(self.scope,{})['count'], 1)
        self.assertEqual(s.pin_states(self.scope,self.tid)['pins'],
                         [dict(thread=self.tid,turn='t',id='a',pinned=2)])
        self.assertEqual(s.pin_states(self.scope,self.tid[:-1]+'3')['pins'], [])
        self.assertEqual(inserted, s.version(self.scope))
        with patch.object(s,'_watched_scope',self.scope), patch.object(s,'reader') as reader:
            result = s.tool_result('pins_version',{})['_meta']['pins']
            reader.assert_not_called()
            self.assertEqual(result['version'], inserted['version'])
        s.change(None,self.scope,dict(thread=self.tid, turn='t', id='a', pinned=2),False)
        self.assertNotEqual(inserted, s.version(self.scope))
        self.assertEqual(s.pin_states(self.scope,None)['pins'], [])

    def test_exact_source_across_turn_page_boundary(self):
        args = dict(thread=self.tid, turn='middle', id='answer', revision='old')
        def item(turn):
            return {'turnId':turn,'item':{'id':'answer','type':'agentMessage','text':'Repeated reply'}}
        def rpc(_,method,params):
            if method == 'thread/list':
                self.assertTrue(params['currentAccountOnly'])
                return {'data':[{'id':self.tid}] if params['archived'] else []}
            if method == 'thread/items/read':
                return {'data':[item('middle')]}
            if method == 'thread/turns/list':
                if params.get('cursor'):
                    return {'data':[{'id':'older'}]}
                return {'data':[{'id':'newer'},{'id':'middle'}], 'nextCursor':'continue'}
            if method == 'thread/items/list':
                return {'data':[item(params['turnId'])]}
            self.fail(method)
        result = s.context(rpc,self.scope,args)
        self.assertTrue(result['changed'])
        self.assertEqual([r['turn'] for r in result['messages']], ['older','middle','newer'])
        self.assertEqual(result['focus'],1)
        args['revision'] = result['messages'][1]['revision']
        self.assertFalse(s.context(rpc,self.scope,args)['changed'])
        for changed in [dict(turn='missing'), dict(id='missing')]:
            with self.assertRaisesRegex(s.Unavailable,'source'):
                s.perform(rpc,self.scope,'pins_browse',dict(args,page='context',**changed),{})
        with self.assertRaises(ValueError):
            s.validate('pins_browse',dict(page='context',thread=self.tid))


if __name__=='__main__':
    unittest.main()
