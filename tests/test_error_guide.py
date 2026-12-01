"""Error advice graph contracts: provenance, distinct observations, and hypotheses."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'scripts' / 'error_guide.py'
spec = importlib.util.spec_from_file_location('error_guide', SRC)
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)
RULES = Path(__file__).resolve().parents[1] / 'docs' / 'error-guide-rules.json'


class ErrorGuideTests(unittest.TestCase):
    def setUp(self):
        self.rules = json.loads(RULES.read_text(encoding='utf-8'))['rules']
        self.events = [
            {'schema':'errorr-triage-event/v1','exception_type':'ImportError','repository':'example/one','run_id':1,'case_id':'c1'},
            {'schema':'errorr-triage-event/v1','exception_type':'ImportError','repository':'example/one','run_id':1,'case_id':'c2'},
            {'schema':'errorr-triage-event/v1','exception_type':'ImportError','repository':'example/two','run_id':2,'case_id':'c3'},
            {'schema':'errorr-triage-event/v1','exception_type':'ModuleNotFoundError','repository':'example/one','run_id':3,'case_id':'c4'},
            {'schema':'errorr-triage-event/v1','exception_type':'ImportError','repository':'bad/../../repo','run_id':4,'case_id':'c5'},
        ]
        self.indexer = lambda corpus: {'schema':'kg-vectors/1', 'docs':{key: text for key, text in corpus.items()}}

    def test_distinct_runs_and_hypothesis_not_proven(self):
        data = guide.make_graph(self.rules, self.events, {'test':'origin'}, self.indexer)
        self.assertEqual(data['coverage']['ImportError'], {'distinct_runs':2, 'repositories':2})
        self.assertEqual(len([e for e in data['edges'] if e['relation']=='observed_exception' and e['target']=='error:ImportError']),2)
        self.assertTrue(all(e['basis']=='hypothesis' for e in data['edges'] if e['relation']!='observed_exception'))
        self.assertEqual(len({n['id'] for n in data['nodes']}),len(data['nodes']))
        self.assertNotIn('bad/../../repo',json.dumps(data))
        self.assertIn('No module named',data['index']['docs']['error:ModuleNotFoundError'])

    def test_query_returns_advice_and_source_separately(self):
        data = guide.make_graph(self.rules, self.events, {'test':'origin'}, self.indexer)
        results=guide.query(data,'ImportError',lambda index, words, k: [('error:ImportError',0.95)])
        self.assertEqual(len(results[0]['causes']),2)
        self.assertEqual(results[0]['causes'][0]['status'],'hypothesis')
        self.assertEqual(results[0]['historical_examples'][0]['url'],'https://github.com/example/one/actions/runs/1')
        with self.assertRaisesRegex(ValueError,'unknown ErrorType'):
            guide.query(data,'ImportError',lambda *_args, **_kw: [('error:Unknown',0.5)])

    def test_validation_noop_and_source_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            rules=root/'rules.json'; events=root/'events.jsonl'; dest=root/'out.json'
            rules.write_text(json.dumps({'schema':'errorr-guide-rules/1','rules':self.rules}),encoding='utf-8')
            events.write_text('\n'.join(json.dumps(e) for e in self.events),encoding='utf-8')
            a,b,origin=guide.load_sources(rules,events)
            self.assertEqual(len(b),5)
            graph=guide.make_graph(a,b,origin,self.indexer)
            self.assertTrue(guide.write_if_changed(dest,graph))
            self.assertFalse(guide.write_if_changed(dest,graph))
            events.write_text('{"schema":"unsupported"}\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'unsupported event schema'):
                guide.load_sources(rules,events)

    def test_invalid_rules_rejected(self):
        invalid=[dict(x) for x in self.rules]
        invalid.append(dict(invalid[0]))
        with self.assertRaisesRegex(ValueError,'duplicate'):
            guide.make_graph(invalid,[],{},self.indexer)


if __name__=='__main__':
    unittest.main()


class CrossTypeRuns(unittest.TestCase):
    def test_one_run_with_two_errors_does_not_conflict(self):
        rules=json.loads(RULES.read_text(encoding='utf-8'))['rules']
        events=[{'exception_type': kind, 'repository': 'example/one', 'run_id': 42, 'case_id': kind}
                for kind in ('ImportError', 'ModuleNotFoundError')]
        graph=guide.make_graph(rules, events, {}, lambda corpus: {'schema':'kg-vectors/1', 'docs':corpus})
        observed=[edge for edge in graph['edges'] if edge['relation']=='observed_exception']
        self.assertEqual(len(observed),2)
        self.assertEqual(len({edge['source'] for edge in observed}),2)
