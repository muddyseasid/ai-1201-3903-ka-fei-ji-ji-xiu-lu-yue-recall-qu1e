import json
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import Request as Call, urlopen

from brewrescue.http_api import Server
from tests.fixture import Base, DATA, DEGRADED, QUERY, REGISTRY

REVISED = json.loads((DATA/'revised_demand.json').read_text())
REVISED_QUERY = json.loads((DATA/'revised_request.json').read_text())


class TestEntryPoint(Base):
    def test_cli_demo_applies_correction_with_quarantine(self):
        output = subprocess.check_output([sys.executable,'-m','brewrescue','demo','--degraded'], text=True)
        result = json.loads(output)
        self.assertEqual(result['previous']['version'], 1)
        self.assertEqual(result['decision']['version'], 2)
        self.assertGreater(len(result['update']['rejected']), 0)
        self.assertNotIn('private', [item['key'] for item in result['decision']['items']])
        self.assertTrue(result['previous']['items'])

    def test_cli_demo_reissues_listing_for_revised_demand(self):
        output = subprocess.check_output([sys.executable,'-m','brewrescue','demo'], text=True)
        result = json.loads(output)
        revised = result['revised']
        self.assertGreater(revised['publication']['version'], 1)
        self.assertNotIn('first', [item['key'] for item in revised['decision']['items']])
        self.assertTrue(all(item['demand'] == 'exact' for item in revised['decision']['items']))
        self.assertTrue(revised['decision']['waitlist'])
        self.assertIn('substitute', [entry['kind'] for entry in revised['decision']['waitlist']])

    def test_http_same_state_then_reopen(self):
        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                def request(path, payload=None):
                    body = json.dumps(payload).encode() if payload is not None else None
                    req = Call(base+path, data=body, headers={'Content-Type':'application/json'})
                    with urlopen(req, timeout=3) as res:
                        self.assertEqual(res.status, 200)
                        return json.load(res)

                self.assertIn('/recall-repair', request('/routes')['POST'])
                self.assertEqual(request('/healthz')['epoch'], 0)
                one = request('/releases', REGISTRY)
                first = request('/recall-repair', QUERY)
                self.assertEqual((one['version'], first['version']), (1,1))
                self.assertTrue(first['items'])
                self.assertEqual(request('/recall-repair', QUERY), first)
                two = request('/releases', DEGRADED)
                self.assertEqual(len(two['rejected']), 1)
                with self.assertRaises(HTTPError) as error:
                    request('/releases', DEGRADED)
                self.assertEqual(error.exception.code, 409)
                error.exception.close()
                self.assertEqual(request('/activity')['generation']['version'], 2)
            finally:
                server.shutdown()
                runner.join(timeout=3)
        self.assertEqual(self.restart().status()['version'], 2)

    def test_waitlist_redeems_then_refused_after_demand_revision(self):
        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                def request(path, payload):
                    req = Call(base+path, data=json.dumps(payload).encode(),
                               headers={'Content-Type':'application/json'})
                    with urlopen(req, timeout=3) as res:
                        return json.load(res)

                request('/releases', REGISTRY)
                request('/releases', REVISED)
                decision = request('/recall-repair', REVISED_QUERY)
                self.assertTrue(decision['waitlist'])
                entry = next(item for item in decision['waitlist'] if item['kind'] == 'substitute')
                lifted = request('/waitlist/redeem', {'token': entry['token']})
                self.assertEqual((lifted['key'], lifted['demand'], lifted['kind']),
                                 (entry['key'], 'svc-3903', 'substitute'))
                # A new demand revision invalidates the whole former waitlist.
                revision = {'expected_epoch': 2, 'policy': json.loads(json.dumps(REVISED['policy']))}
                revision['policy']['demand']['revision'] = 3
                request('/releases', revision)
                with self.assertRaises(HTTPError) as error:
                    request('/waitlist/redeem', {'token': entry['token']})
                self.assertEqual(error.exception.code, 409)
                error.exception.close()
            finally:
                server.shutdown()
                runner.join(timeout=3)
