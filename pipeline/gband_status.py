"""State of the G Band cloud: which late days to read again, and whether to warn that nights stopped arriving.

The receiver blob "gband_backfill" holds dates only (no health values):
  long_at     last long read attempt (UTC)          seen       dates the cloud has already returned (last 10 days)
  last_night  last complete night                   last_end   when that night ended (UTC)
  last_date   last calendar day received            status     ok | late | unreachable | token
  tried       consecutive failed reads

  python3 gband_status.py plan   STATE GBAND_JSON DAYS_JSON                 -> prints the days to read (0 = no long read)
  python3 gband_status.py update STATE GBAND_JSON DAYS_JSON RC LONG OUT     -> writes OUT; exit 0 = changed, store it
"""
import datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'scripts'))
from gband_nightly import off_utc

MIN_DAYS, MAX_DAYS = 3, 10   # day=N covers today and the N-1 days before; a night older than 10 days is given up
LONG_EVERY_H = 6
LATE_H = 36


def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def local_date(now):
    return (now + dt.timedelta(minutes=off_utc(now))).date()


def ts(s):
    try:
        return dt.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def complete(n):
    """A night whose 5-min blocks cover at least half of it. A partial upload has the sleep but few blocks. Their number
    is not stored, it follows from hrv_n and hrv_q (hrv_q = % of the blocks usable for HRV)."""
    a, b = ts((n or {}).get('start')), ts((n or {}).get('end'))
    if not a or not b or b <= a or n.get('hrv') is None or not n.get('hrv_q'):
        return False
    return 100 * (n.get('hrv_n') or 0) / n['hrv_q'] >= 0.5 * (b - a).total_seconds() / 300


def window(nights, now):
    """Days to read to reach the oldest missing or partial night of the last 10 days."""
    today = local_date(now)
    for age in range(MAX_DAYS - 1, MIN_DAYS - 1, -1):
        if not complete(nights.get((today - dt.timedelta(days=age)).isoformat())):
            return age + 1
    return MIN_DAYS


def plan(state, nights, received, now):
    if state is None:  # receiver unreadable: the last long read is unknown, wait for the next run
        return 0
    n = window(nights, now)
    if n <= MIN_DAYS:
        return 0
    last = ts(state.get('long_at'))
    new_day = bool(set(received) - set(state.get('seen') or []))
    return n if last is None or new_day or now - last >= dt.timedelta(hours=LONG_EVERY_H) else 0


def update(state, nights, received, rc, long_read, now):
    s = dict(state)
    if long_read:
        s['long_at'] = now.isoformat(timespec='seconds')
    done = [k for k, v in nights.items() if complete(v)]
    if done and max(done) >= (s.get('last_night') or ''):
        s['last_night'] = max(done)
        s['last_end'] = nights[max(done)]['end']
    dates = [k for k in list(nights) + list(received) if k] + [s.get('last_date') or '']
    s['last_date'] = max(dates) or None
    if rc == 0:
        first = (local_date(now) - dt.timedelta(days=MAX_DAYS)).isoformat()
        s['seen'] = sorted(d for d in set(s.get('seen') or []) | set(received) if d >= first)
        s['tried'] = 0
    else:
        s['tried'] = min(3, (s.get('tried') or 0) + 1)
    s['status'] = 'token' if rc == 3 else 'unreachable' if rc else 'late' if is_late(s, now) else 'ok'
    return s


def is_late(s, now):
    """No complete night for 36 h, and no data from today (or yesterday, before noon) either: when the days keep
    arriving the sync works and the band simply was not worn at night."""
    end = ts(s.get('last_end'))
    if not end or now - end <= dt.timedelta(hours=LATE_H):
        return False
    loc = now + dt.timedelta(minutes=off_utc(now))
    fresh = loc.date() - dt.timedelta(days=1 if loc.hour < 12 else 0)
    return (s.get('last_date') or '') < fresh.isoformat()


def alert(s, now=None):
    """(title, body) in French when the nights stopped arriving, else None."""
    now = now or utcnow()
    if not s or not is_late(s, now):
        return None
    d = s['last_date']
    since = f'{d[8:10]}/{d[5:7]}'
    if s.get('status') == 'token':
        return ('G Band : session expirée', f'Loop Life ne peut plus lire tes données G Band depuis le {since}. Il faut enregistrer un nouveau jeton.')
    if s.get('status') == 'unreachable' and (s.get('tried') or 0) >= 2:
        return ('G Band : serveur injoignable', f'Le serveur G Band ne répond pas. Dernières données reçues : {since}. Loop Life réessaie à chaque synchro.')
    return ('G Band : données en retard', f'G Band n’envoie plus ses données depuis le {since}. Ouvre G Band > Profile > Data Services et vérifie la synchro.')


def load(N, local_only=False):
    """This run's status file when there is one (refresh), else the receiver's copy (reminders)."""
    s = read('gband_status.json')
    if s is None and not local_only:
        s = N.rx_get('gband_backfill')
    return s if isinstance(s, dict) else {}


def read(path):
    """The JSON at path; None when unreadable, {} when the receiver says it has no such blob."""
    try:
        j = json.load(open(path))
    except (OSError, ValueError):
        return None
    if isinstance(j, dict) and j.get('ok') is False:
        return {} if j.get('error') == 'missing' else None
    return j


def main():
    cmd, state_f, nights_f, days_f = sys.argv[1:5]
    state, nights, received, now = read(state_f), read(nights_f) or {}, read(days_f) or [], utcnow()
    if state is not None and not isinstance(state, dict):
        state = None
    if cmd == 'plan':
        print(plan(state, nights, received, now))
        return
    rc, long_read, out = int(sys.argv[5]), sys.argv[6] == '1', sys.argv[7]
    s = update(state or {}, nights, received, rc, long_read, now)
    json.dump(s, open(out, 'w'))
    print('G Band cloud', {'ok': 'up to date', 'late': 'reachable, but no recent data', 'unreachable': 'unreachable', 'token': 'session refused: capture a new token'}[s['status']],
          '| last complete night', s.get('last_night'), '| last day', s.get('last_date'))
    # an unreadable state is never overwritten: it would lose the date of the last long read
    sys.exit(0 if state is not None and s != state else 1)


if __name__ == '__main__':
    main()
