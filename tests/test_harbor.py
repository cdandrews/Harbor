import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harbor import Store, classify


def sample(state):
    return dict(state=state, detail='Test evidence', latency=None if state=='offline' else 20)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name)/'test.db', 15)

    def tearDown(self):
        self.temp.cleanup()

    def test_outage_and_recovery(self):
        for t,s in [(100,'healthy'),(115,'offline'),(130,'offline'),(145,'healthy')]:
            self.store.record(t,sample(s))
        r=self.store.report(100,160,now=160)
        self.assertEqual(r['outages'],1)
        self.assertEqual(r['totals']['offline'],30)
        self.assertEqual(r['availability'],50)
        self.assertEqual(r['incidents'][0]['end'],145)

    def test_gap_is_not_downtime_or_uptime(self):
        self.store.record(100,sample('offline'))
        self.store.record(200,sample('healthy'))
        r=self.store.report(100,215,now=215)
        self.assertEqual(r['totals']['offline'],15)
        self.assertEqual(r['totals']['unknown'],85)
        self.assertEqual(r['observed'],30)
        self.assertEqual(r['availability'],50)
        self.assertEqual(r['incidents'][-1]['ended'],'unobserved')

    def test_outage_across_restart_is_not_merged(self):
        self.store.record(100,sample('offline'))
        self.store=Store(Path(self.temp.name)/'test.db',15)
        self.store.record(110,sample('offline'),new_session=True)
        self.assertEqual(self.store.report(100,125,now=125)['outages'],2)

    def test_selected_window_clips_totals_not_incident(self):
        self.store.record(100,sample('offline'))
        self.store.record(115,sample('offline'))
        self.store.record(130,sample('healthy'))
        r=self.store.report(120,140,now=140)
        self.assertEqual(r['totals']['offline'],10)
        self.assertEqual(r['incidents'][0]['duration'],30)
        self.assertEqual(r['incidents'][0]['window_seconds'],10)

    def test_current_outage_and_stale_tail(self):
        self.store.record(100,sample('offline'))
        r=self.store.report(100,110,now=110)
        self.assertIsNone(r['incidents'][0]['end'])
        self.assertEqual(r['totals']['offline'],10)
        r=self.store.report(100,160,now=160)
        self.assertTrue(r['stale'])
        self.assertEqual(r['totals']['offline'],15)
        self.assertEqual(r['totals']['unknown'],45)

    def test_empty_history(self):
        r=self.store.report(100,200,now=200)
        self.assertIsNone(r['availability'])
        self.assertEqual(r['observed'],0)
        self.assertEqual(r['totals']['unknown'],100)

    def test_pruning_preserves_history(self):
        self.store.record(100,sample('offline'))
        self.store.record(115,sample('healthy'))
        self.store.prune(86400*30,14)
        r=self.store.report(100,130,now=130)
        self.assertEqual(r['outages'],1)
        self.assertEqual(r['latency'],[])

    def test_clock_regression_does_not_overwrite(self):
        self.store.record(100,sample('healthy'))
        with self.assertRaises(ValueError):
            self.store.record(80,sample('offline'))
        self.assertEqual(self.store.report(100,115,now=115)['outages'],0)

    def test_partial_and_dns_are_not_full_outages(self):
        gateway={'ok':True}
        self.assertEqual(classify([{'ok':True},{'ok':False}],gateway,[{'ok':True}])[0],'partial')
        self.assertEqual(classify([{'ok':True},{'ok':True}],gateway,[{'ok':False}])[0],'healthy')
        self.assertEqual(classify([{'ok':False},{'ok':False}],gateway,[{'ok':False}])[0],'offline')

if __name__=='__main__':
    unittest.main()
