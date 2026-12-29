"""G Band outage handling, on synthetic data only.  python3 pipeline/tests/test_gband_sync.py"""
import concurrent.futures as cf, datetime as dt, json, os, random, stat, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import gband_status as G

F = '%Y-%m-%d %H:%M'
NOW = dt.datetime(2026, 12, 28, 12, 0)


def night(key, start='01:30', mins=480, n=96, q=100, **kw):
    """A cloud night of `mins` minutes that belongs to `key`."""
    s = dt.datetime.fromisoformat(f'{key} {start}')
    if start >= '18:00':
        s -= dt.timedelta(days=1)
    return dict(dict(start=s.strftime(F), end=(s + dt.timedelta(minutes=mins)).strftime(F), asleep=mins, line='1' * mins, step=60,
                     sci=True, hrv=55.0, hrv_n=n, hrv_q=q, rhr=54, resp=15.0), **kw)


def apple(a, b, stage='AsleepUnspecified', src='G Band'):
    return ['SleepAnalysis', src, a + ':00', b + ':00', 'HKCategoryValueSleepAnalysis' + stage]


def compute(rows, gband):
    base = [['HeartRate', 'G Band', f'2026-12-{d:02d} {h:02d}:00:00', f'2026-12-{d:02d} {h:02d}:00:00', '60'] for d in range(10, 29) for h in range(24)]
    with tempfile.TemporaryDirectory() as w:
        json.dump({'rows': base + rows, 'workouts': []}, open(f'{w}/raw.json', 'w'))
        json.dump(gband, open(f'{w}/gband.json', 'w'))
        r = subprocess.run([sys.executable, '-I', '-W', 'ignore', f'{ROOT}/scripts/compute.py', f'{w}/raw.json', f'{w}/dash.json'], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return json.load(open(f'{w}/dash.json'))['days']


class Backup(unittest.TestCase):
    def test_missing_night_comes_from_apple(self):
        d = compute([apple('2026-12-25 01:30', '2026-12-25 09:20')], {'2026-12-26': night('2026-12-26')})
        s = d['2026-12-25']['sl']
        self.assertEqual((s['asleep'], s['est'], s['src']), (470, True, 'gband'))
        self.assertEqual(d['2026-12-25']['conf']['stages'], 'estimate')
        self.assertIsNone(d['2026-12-25']['hrv'])
        self.assertIsNone(d['2026-12-25']['rec'])
        self.assertEqual(d['2026-12-26']['sl']['asleep'], 480)
        self.assertNotIn('est', d['2026-12-26']['sl'])

    def test_no_recovery_without_hrv_even_with_baselines(self):
        gb = {f'2026-12-{k:02d}': night(f'2026-12-{k:02d}') for k in range(11, 25)}
        rows = [apple('2026-12-25 01:30', '2026-12-25 09:20')] + [['RespiratoryRate', 'Apple Watch', f'2026-12-{k} 03:00:00', f'2026-12-{k} 03:00:00', '15'] for k in range(11, 26)]
        d = compute(rows, gb)
        self.assertIsNotNone(d['2026-12-24']['rec'])
        self.assertIsNone(d['2026-12-25']['rec'])

    def test_both_sources_cloud_only(self):
        gb = {'2026-12-26': night('2026-12-26')}
        rows = [apple('2026-12-26 00:30', '2026-12-26 04:00'), apple('2026-12-26 04:05', '2026-12-26 10:30')]
        self.assertEqual(compute(rows, gb)['2026-12-26']['sl'], compute([], gb)['2026-12-26']['sl'])

    def test_split_night_starting_before_18h(self):
        gb = {'2026-12-26': night('2026-12-26', '18:30', 600)}
        rows = [apple('2026-12-25 17:30', '2026-12-25 18:20'), apple('2026-12-25 18:35', '2026-12-26 04:30')]
        d = compute(rows, gb)
        self.assertEqual(d['2026-12-26']['sl'], compute([], gb)['2026-12-26']['sl'])
        self.assertNotIn('sl', d['2026-12-25'])

    def test_watch_night_not_replaced(self):
        w = [apple('2026-12-25 01:00', '2026-12-25 08:00', 'AsleepCore', 'Apple Watch')]
        d = compute(w + [apple('2026-12-25 01:30', '2026-12-25 09:20')], {'2026-12-26': night('2026-12-26')})
        self.assertEqual(d['2026-12-25']['sl']['src'], 'watch')


class Size(unittest.TestCase):
    def test_series_stay_small_enough_for_the_phone(self):
        t = [(dt.datetime(2026, 9, 1) + dt.timedelta(minutes=i)).strftime('%Y-%m-%d %H:%M:00') for i in range(118 * 1440)]
        rows = [r for x in t for r in (['HeartRate', 'G Band', x, x, '60'], ['OxygenSaturation', 'G Band', x, x, '0.97'])]
        with tempfile.TemporaryDirectory() as w:
            json.dump({'rows': rows, 'workouts': []}, open(f'{w}/raw.json', 'w'))
            subprocess.run([sys.executable, '-I', '-W', 'ignore', f'{ROOT}/scripts/compute.py', f'{w}/raw.json', f'{w}/dash.json'], check=True, capture_output=True)
            g = json.load(open(f'{w}/dash.json'))['gband']
        self.assertEqual(len(g['hr']), 7 * 1440)
        last = [x for x in g['spo2'] if x[0] >= '2026-12-14']
        self.assertEqual(len(last), 14 * 1440)          # full detail for 14 days
        self.assertLess(len(g['spo2']), 14 * 1440 + 105 * 288)   # worst case, worn day and night: about 50,000


class Window(unittest.TestCase):
    full = {(NOW.date() - dt.timedelta(days=i)).isoformat(): night((NOW.date() - dt.timedelta(days=i)).isoformat()) for i in range(12)}

    def without(self, *keys):
        return {k: v for k, v in self.full.items() if k not in keys}

    def test_window(self):
        self.assertEqual(G.window(self.full, NOW), 3)
        self.assertEqual(G.window(self.without('2026-12-27'), NOW), 3)
        self.assertEqual(G.window(self.without('2026-12-23'), NOW), 6)
        self.assertEqual(G.window(self.without('2026-12-19'), NOW), 10)
        self.assertEqual(G.window(self.without('2026-12-18'), NOW), 3)   # given up
        self.assertEqual(G.window(dict(self.full, **{'2026-12-25': night('2026-12-25', n=22)}), NOW), 4)   # partial upload

    def test_low_quality_night_is_complete(self):
        self.assertTrue(G.complete(night('2026-12-25', n=48, q=50)))

    def test_plan_pace(self):
        gap, seen = self.without('2026-12-25'), ['2026-12-26']
        at = lambda h: {'seen': seen, 'long_at': (NOW - dt.timedelta(hours=h)).isoformat()}
        self.assertEqual(G.plan({}, gap, seen, NOW), 4)
        self.assertEqual(G.plan(at(1), gap, seen, NOW), 0)
        self.assertEqual(G.plan(at(6), gap, seen, NOW), 4)
        self.assertEqual(G.plan(at(1), gap, seen + ['2026-12-27'], NOW), 4)
        self.assertEqual(G.plan(at(9), self.full, seen, NOW), 0)
        self.assertEqual(G.plan(None, gap, seen, NOW), 0)

    def test_alert(self):
        old = {'2026-12-26': night('2026-12-26')}
        s = G.update({}, old, ['2026-12-26'], 0, False, NOW)
        self.assertEqual(s['status'], 'late')
        self.assertIn('depuis le 26/12', G.alert(s, NOW)[1])
        self.assertIn('expirée', G.alert(G.update(s, old, [], 3, False, NOW), NOW)[0])
        one = G.update(s, old, [], 2, False, NOW)
        self.assertIn('retard', G.alert(one, NOW)[0])   # one failed read is not an outage of the server
        self.assertIn('injoignable', G.alert(G.update(one, old, [], 2, False, NOW), NOW)[0])
        self.assertIsNone(G.alert(G.update({}, self.full, [], 0, False, NOW), NOW))
        self.assertIsNone(G.alert({}, NOW))
        worn_by_day = dict(old, **{'2026-12-28': {'steps': 900}})
        self.assertIsNone(G.alert(G.update({}, worn_by_day, ['2026-12-28'], 0, False, NOW), NOW))

    def test_history_unreadable_keeps_last_night(self):
        s = G.update({}, self.full, [], 0, False, NOW)
        self.assertEqual(G.update(s, {}, [], 0, False, NOW)['last_night'], s['last_night'])


CURL = r'''#!PYTHON
import json, os, sys, urllib.parse as u, datetime as dt
S = os.environ['FAKE']; a = sys.argv[1:]; url = next(x for x in a if x.startswith('http'))
q = {k: v[0] for k, v in u.parse_qs(u.urlparse(url).query).items()}
open(S + '/calls', 'a').write(json.dumps({k: v for k, v in q.items() if k != 'key'}) + '\n')
if 'vpgband' in url:
    n = int(q['day'])
    if n > 3 and os.environ.get('LONGFAIL'):
        print('\n000', end=''); sys.exit(28)
    cloud = json.load(open(S + '/cloud')); first = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=n - 1)).isoformat()
    print(json.dumps({'code': 10000, 'data': [d for d in cloud if d['date'] >= first]}) + '\n200', end=''); sys.exit()
if 'store' in q:
    d = a[a.index('--data-binary') + 1]; d = open(d[1:]).read() if d.startswith('@') else d
    open(S + '/s_' + q['store'], 'w').write(d); print(json.dumps({'ok': True, 'stored': q['store'], 'bytes': len(d)}))
elif q.get('action') == 'list': print('{"files":[]}')
elif os.path.exists(S + '/s_' + q.get('name', '')): sys.stdout.write(open(S + '/s_' + q['name']).read())
else: print('{"ok":false,"error":"missing"}')
'''


def cloud_day(key):
    """One day of the server's format, with a full night 01:00-09:00."""
    rnd, s = random.Random(key), dt.datetime.fromisoformat(key).replace(hour=1, tzinfo=dt.timezone.utc).timestamp()
    bl = [dict(time=m, ppgs=[55], resRates=[15], oxygens=[96], sleepActivitys=[0] * 5, hrvs=[100 + rnd.randint(-4, 4) for _ in range(60)]) for m in range(60, 540, 5)]
    return dict(date=key, timezone=0, origDatas=bl, sport=dict(step=5000, dis=3),
                sleeps=[dict(sleepTime=int(s), wakeTime=int(s) + 28800, sleepDuration=480, deepDuration=0, lightDuration=480, sleepLine='1' * (470 - int(key[-2:])) + '2' * (10 + int(key[-2:])),  # two identical nights would be merged as a duplicate
                              onePointDuration=60, accurateType=1)])


class EndToEnd(unittest.TestCase):
    """run.sh against a fake receiver and a fake G Band server (a `curl` placed first in PATH)."""

    def run_sh(self, w, **env):
        open(f'{w}/calls', 'w').close()
        e = dict(os.environ, PATH=f'{w}/bin:' + os.environ['PATH'], RUNNER_TEMP=w, FAKE=w, RECEIVER_URL='http://receiver.test/x', RECEIVER_KEY='k', TG_TOKEN='t', TG_CHAT='c', NOTIFY_CHANNEL='push', **env)
        r = subprocess.run(['bash', f'{ROOT}/run.sh'], env=e, capture_output=True, text=True, timeout=100)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-1500:])
        calls = [json.loads(l) for l in open(f'{w}/calls')]
        return r.stdout, [c['day'] for c in calls if 'day' in c], json.load(open(f'{w}/s_gband_nightly'))

    def scenario(self, fail):
        import base64, gzip
        day = lambda i: (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=i)).isoformat()
        with tempfile.TemporaryDirectory() as w:
            os.mkdir(f'{w}/bin')
            open(f'{w}/bin/curl', 'w').write(CURL.replace('PYTHON', sys.executable))
            os.chmod(f'{w}/bin/curl', stat.S_IRWXU)
            put = lambda n, o: open(f'{w}/{n}', 'w').write(o if isinstance(o, str) else json.dumps(o))
            stored = {day(i): night(day(i)) for i in range(1, 12) if i != 5}
            rows = [['HeartRate', 'G Band', f'{day(i)} 00:00:00', f'{day(i)} 00:00:00', '60'] for i in range(12)]
            put('s_template', 'x\n/*DATA*/\n'); put('s_gband_auth', {'Authorization': 'x'}); put('s_gband_nightly', stored)
            put('s_gband_series', {day(1): {'hr': [], 'cal': [], 'dist': []}})
            put('s_state', base64.b64encode(gzip.compress(json.dumps({'rows': rows, 'workouts': []}).encode())).decode())
            put('cloud', [cloud_day(day(i)) for i in (1, 5)])
            env = {'LONGFAIL': '1'} if fail else {}
            out, days, nights = self.run_sh(w, **env)
            self.assertEqual(days, ['3', '6'], out)
            self.assertEqual(day(5) in nights, not fail)
            self.assertTrue(set(stored) <= set(nights))
            self.assertIn('dash stored', out)
            if not fail:
                self.assertEqual(json.load(open(f'{w}/s_dash'))['days'][day(5)]['sl']['asleep'], 480)
                self.assertNotIn(day(5), json.load(open(f'{w}/s_bak_gband_nightly')))
            self.assertEqual(self.run_sh(w, **env)[1], ['3'])   # not again before 6 h

    def test_one_alert_a_day(self):
        with tempfile.TemporaryDirectory() as w:
            os.mkdir(f'{w}/bin')
            open(f'{w}/bin/curl', 'w').write(CURL.replace('PYTHON', sys.executable))
            os.chmod(f'{w}/bin/curl', stat.S_IRWXU)
            open(f'{w}/receiver.txt', 'w').write('http://receiver.test/x\nk\n')
            days = {f'2026-12-{d}': {} for d in range(20, 28)}   # today is missing from the dashboard, as in the outage
            json.dump(dict(days=days, order=list(days), today='2026-12-27', built='2026-12-28 12:00', sync={}), open(f'{w}/dash.json', 'w'))
            late = G.update({}, {'2026-12-26': night('2026-12-26')}, ['2026-12-26'], 0, False, NOW)
            fine = G.update({}, Window.full, ['2026-12-28'], 0, False, NOW)

            def coach(status, at):
                json.dump(status, open(f'{w}/gband_status.json', 'w'))
                e = dict(os.environ, PATH=f'{w}/bin:' + os.environ['PATH'], FAKE=w)
                r = subprocess.run([sys.executable, f'{ROOT}/coach.py', 'dash.json', '--dry', '--now', at], cwd=w, env=e, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                return r.stdout.count('G Band : données en retard')
            got = [coach(late, t) for t in ('2026-12-28T12:30', '2026-12-28T13:00', '2026-12-28T20:00', '2026-12-29T10:00')]
            self.assertEqual(got, [1, 0, 0, 1])
            os.remove(f'{w}/push_state_dry.json')
            self.assertEqual(coach(fine, '2026-12-28T12:30'), 0)

    def test_late_day_recovered_and_failure_harmless(self):
        with cf.ThreadPoolExecutor(2) as ex:
            for f in [ex.submit(self.scenario, x) for x in (False, True)]:
                f.result()


if __name__ == '__main__':
    unittest.main()
