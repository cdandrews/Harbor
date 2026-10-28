import concurrent.futures
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from harbor import collect,DEFAULTS,Store,DNSStatus

class FocusTests(unittest.TestCase):
 def test_router_only_checked_when_all_wan_targets_fail(self):
  for passed,expected in [(True,0),(False,1)]:
   with concurrent.futures.ThreadPoolExecutor() as pool, patch('harbor.probe_tcp',return_value={'ok':passed,'ms':12 if passed else None}), patch('harbor.probe_dns',return_value={'ok':False}), patch('harbor.gateway_address',return_value='192.168.1.1') as route, patch('harbor.probe_gateway',return_value={'ok':True}) as gateway:
    result=collect(DEFAULTS,pool)
    self.assertEqual(gateway.call_count,expected)
    self.assertEqual(route.call_count,expected)
    self.assertEqual(result['state'],'healthy' if passed else 'offline')
    if not passed:self.assertIn('Upstream',result['detail'])
 def test_old_dns_and_router_events_are_hidden_without_losing_outages(self):
  with tempfile.TemporaryDirectory() as temp:
   store=Store(Path(temp)/'history.db',1)
   for ts,state in enumerate(['healthy','dns','local','offline','healthy'],100):
    store.record(ts,{'state':state,'detail':'evidence','latency':None if state=='offline' else 12})
   r=store.report(100,105,now=105)
   self.assertEqual([x['state'] for x in r['incidents']],['offline'])
   self.assertEqual(r['totals']['healthy'],4)
   self.assertEqual(r['totals']['offline'],1)
   self.assertEqual(r['availability'],80)
   with store.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM samples').fetchone()[0],5)
 def test_dns_round_is_reused_and_never_blocks_wan(self):
  with concurrent.futures.ThreadPoolExecutor() as pool,patch('harbor.probe_dns',return_value={'ok':True}) as probe:
   status=DNSStatus(DEFAULTS)
   status.snapshot(pool)
   concurrent.futures.wait(status.jobs)
   self.assertTrue(all(d['ok'] for d in status.snapshot(pool)))
   for _ in range(10):status.snapshot(pool)
   self.assertEqual(probe.call_count,2)
