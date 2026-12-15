import json
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rank


class RankingUsageTests(unittest.TestCase):
    def test_partial_model_ranking_preserves_all_catalogue_entries(self):
        order=rank.validate({'order':[2,2,99,False,0]},4)
        self.assertEqual(order,[2,0])
        self.assertEqual(rank.apply_order(order,[2,3,1,0]),[1,2,0,3])
        with self.assertRaises(ValueError):
            rank.validate({'order':[99,False]},4)

    def test_usage_is_counted_once_and_private(self):
        events = '\n'.join(map(json.dumps,[
            {'type':'item.completed','item':{'text':'private ranking output'}},
            {'type':'turn.completed','usage':{'input_tokens':120,'cached_input_tokens':75,
                                              'output_tokens':20,'reasoning_output_tokens':8}},
        ]))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)/'usage.jsonl'
            cache = Path(tmp)/'cache.json'

            def invoke(args, **opts):
                if args[1]=='login':
                    return subprocess.CompletedProcess(args,0,'Logged in using ChatGPT','')
                self.assertIn('--json',args)
                self.assertIn('--ephemeral',args)
                self.assertEqual(args[args.index('--model')+1],rank.MODEL)
                self.assertIn('model_reasoning_effort="low"',args)
                Path(opts['cwd'],'result.json').write_text('{"order":[1,0]}')
                return subprocess.CompletedProcess(args,0,events,'')

            with patch.object(rank,'USAGE_FILE',ledger), patch.object(rank,'CACHE_FILE',cache), patch.object(rank.subprocess,'run',side_effect=invoke):
                self.assertEqual(rank.refresh({'genre':2},[('Private suggestion description','Drama'),('Example','Comedy')]),[0,1])
            row, = map(json.loads,ledger.read_text().splitlines())
            self.assertEqual(row['outcome'],'completed')
            self.assertEqual(row['usage'],dict(input_tokens=120,cached_input_tokens=75,output_tokens=20,
                                               reasoning_output_tokens=8,total_tokens=140))
            self.assertNotIn('private',ledger.read_text().lower())
            self.assertEqual(stat.S_IMODE(ledger.stat().st_mode),0o600)
            self.assertEqual(row['model'],rank.MODEL)

    def test_equal_catalogue_reuses_order_without_a_model_call(self):
        events = '{"type":"turn.completed","usage":{"input_tokens":120,"output_tokens":20}}'
        with tempfile.TemporaryDirectory() as tmp:
            ledger,cache = [Path(tmp)/name for name in ('usage.jsonl','cache.json')]
            a,b = ('A','Comedy'),('B','Drama')
            def invoke(args, **opts):
                if args[1]=='login':
                    return subprocess.CompletedProcess(args,0,'Logged in using ChatGPT','')
                Path(opts['cwd'],'result.json').write_text('{"order":[1,0]}')
                return subprocess.CompletedProcess(args,0,events,'')
            with patch.object(rank,'USAGE_FILE',ledger), patch.object(rank,'CACHE_FILE',cache), patch.object(rank.subprocess,'run',side_effect=invoke) as run:
                self.assertEqual(rank.refresh(['comedy'],[a,b]),[1,0])
                self.assertEqual(rank.refresh(['comedy'],[b,a]),[0,1])
                self.assertEqual(run.call_count,2)
                self.assertEqual(rank.refresh(['drama'],[b,a]),[0,1])
                self.assertEqual(run.call_count,4)
            rows = list(map(json.loads,ledger.read_text().splitlines()))
            self.assertEqual([row['outcome'] for row in rows],['completed','reused','completed'])
            self.assertEqual([row['usage']['total_tokens'] for row in rows],[140,0,140])

    def test_timeout_without_usage_records_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)/'usage.jsonl'
            login = subprocess.CompletedProcess([],0,'Logged in using ChatGPT','')
            timeout = subprocess.TimeoutExpired(['codex'],100,output=b'{"type":"turn.started"}\n')
            with patch.object(rank,'USAGE_FILE',ledger), patch.object(rank,'CACHE_FILE',Path(tmp)/'cache.json'), patch.object(rank.subprocess,'run',side_effect=[login,timeout]):
                with self.assertRaises(subprocess.TimeoutExpired):
                    rank.refresh({},[('A','Comedy'),('B','Drama')])
            row, = map(json.loads,ledger.read_text().splitlines())
            self.assertEqual(row['outcome'],'timeout')
            self.assertIsNone(row['usage'])


if __name__=='__main__':
    unittest.main()
