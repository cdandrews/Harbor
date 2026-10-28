import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harbor import Store, load_config, monitor

class UpdateTests(unittest.TestCase):
    def test_one_second_config(self):
        self.assertEqual(load_config(None)['interval'], 1)

    def test_interval_change_preserves_history(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'history.db'
            Store(path,15).record(100,dict(state='healthy',detail='ok',latency=1))
            updated=Store(path,1)
            updated.record(102,dict(state='offline',detail='failed',latency=None),new_session=True)
            report=updated.report(100,103,now=103)
            self.assertEqual(report['first_observation'],100)
            self.assertEqual(report['totals']['healthy'],2)
            self.assertEqual(report['totals']['offline'],1)

    def test_slow_rounds_do_not_delay_next_check_or_reorder_history(self):
        started=[]
        recorded=[]
        stop=threading.Event()
        class FakeStore:
            def record(self,ts,sample,new_session=False):
                recorded.append(ts)
                if len(recorded)>=5:
                    stop.set()
            def prune(self,*args):
                pass
        def slow_collect(config,pool):
            index=len(started)
            started.append(time.monotonic())
            time.sleep(.18 if index==0 else .02)
            return {}
        thread=threading.Thread(target=monitor,args=(FakeStore(),{'interval':.05,'raw_days':14},stop,slow_collect))
        thread.start()
        thread.join(3)
        stop.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(len(started),5)
        self.assertLess(started[2]-started[0],.17)
        self.assertEqual(recorded,sorted(recorded))

if __name__=='__main__':
    unittest.main()
