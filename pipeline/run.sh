#!/usr/bin/env bash
# Loop Life refresh, GitHub Actions version.
# Wraps the unchanged pipeline scripts (pipeline/scripts/*.py, dayplan.js):
#   receiver template + inbox -> refresh.py -> dash.json -> receiver "dash" -> Telegram cards.
# Needs env: RECEIVER_URL RECEIVER_KEY TG_TOKEN TG_CHAT (GitHub Actions secrets).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
RUN0="$(date +%s)"
W="${RUNNER_TEMP:-/tmp}/looplife"
rm -rf "$W" && mkdir -p "$W/scripts"
cp "$HERE"/scripts/*.py "$HERE"/scripts/*.js "$W/scripts/"
cd "$W"
umask 077
printf '%s\n%s\n' "$RECEIVER_URL" "$RECEIVER_KEY" > receiver.txt
printf '%s\n%s\n' "$TG_TOKEN" "$TG_CHAT" > tg.txt

rx() { curl -sSL --max-time 120 "$RECEIVER_URL?key=$RECEIVER_KEY&$1"; }
post() {   # retry until the receiver confirms "stored" (it sometimes answers a POST like a GET)
  local r=""; for i in 1 2 3 4 5; do r="$(curl -sSL --max-time 300 -H 'Content-Type: text/plain' --data-binary "@$2" "$RECEIVER_URL?key=$RECEIVER_KEY&store=$1")"; echo "$r" | grep -q '"stored"' && break; sleep $((i*5)); done; echo "$r"; }

# 1. page template (kept on the receiver; refreshed whenever the dashboard design changes)
for i in 1 2 3 4 5; do rx 'action=state&name=template' > template.html || true; grep -q '/\*DATA\*/' template.html && break; sleep 15; done
[ "$(grep -c '/\*DATA\*/' template.html)" = 1 ] || { echo "template missing on receiver"; exit 1; }

# 2. previous dashboard (for Telegram "what changed" detection)
rx 'action=state&name=dash' > prev_dash.json || true
python3 - <<'PY'
import json
t = open('template.html').read()
try:
    d = open('prev_dash.json').read(); json.loads(d)
    if '"ok":false' in d.replace(' ', '')[:40]: raise ValueError
except Exception:
    d = None
open('prev.html', 'w').write(t.replace('/*DATA*/', d) if d else '')
PY

# 2b. G Band nightly HRV / respiratory rate, read-only from the G-Band cloud with the app's own session.
#     The session headers live on the receiver ("gband_auth"), never in this public repo. Nights accumulate in "gband_nightly".
#     A failed read must never become an empty history that then overwrites the stored nights: retry, and if the
#     receiver still does not answer, use the fetched nights for this run only and do not post them back.
gb_ok=0; gs_ok=0
for i in 1 2 3 4; do
  rx 'action=state&name=gband_nightly' > gband.json || true
  python3 -c "import json;d=json.load(open('gband.json'));assert isinstance(d,dict) and 'ok' not in d and len(d)>=5" 2>/dev/null && { gb_ok=1; break; }
  sleep 10
done
[ $gb_ok = 1 ] || { echo "G Band history unreadable: not posting nights this run"; echo '{}' > gband.json; }
for i in 1 2 3; do
  rx 'action=state&name=gband_series' > gband_series.json || true
  python3 -c "import json;d=json.load(open('gband_series.json'));assert isinstance(d,dict) and 'ok' not in d and len(d)>=1" 2>/dev/null && { gs_ok=1; break; }
  sleep 10
done
[ $gs_ok = 1 ] || echo '{}' > gband_series.json
if rx 'action=state&name=gband_auth' > gband_auth.json && python3 -c "import json;assert 'Authorization' in json.load(open('gband_auth.json'))" 2>/dev/null; then
  rx 'action=state&name=gband_backfill' > gband_backfill.json || true
  set +e; GBAND_DAYS=gband_days.json python3 -I -W ignore scripts/gband_nightly.py gband_auth.json gband.json 3 gband_series.json; rc=$?; set -e
  # Late days: when a night of the last 10 days is missing, read further back, at most every 6 h (or when a new day
  # shows up). It works on copies, after the normal read, so a failure or a timeout loses nothing.
  long=0
  if [ $rc = 0 ] && [ $gb_ok = 1 ] && [ $gs_ok = 1 ]; then
    left=$(( 420 - ($(date +%s) - RUN0) )); [ "$left" -gt 300 ] && left=300
    n="$(python3 "$HERE/gband_status.py" plan gband_backfill.json gband.json gband_days.json || echo 0)"
    if [ "${n:-0}" -gt 3 ] && [ "$left" -ge 60 ]; then
      long=1; echo "G Band long read: $n days (max ${left}s)"
      cp gband.json gband_before.json; cp gband_series.json gband_series_before.json
      cp gband.json gband_long.json; cp gband_series.json gband_series_long.json
      set +e; GBAND_TIMEOUT="$left" python3 -I -W ignore scripts/gband_nightly.py gband_auth.json gband_long.json "$n" gband_series_long.json; lrc=$?; set -e
      if [ $lrc = 0 ] && python3 -c "import json;[json.load(open(f)) for f in ('gband_long.json','gband_series_long.json')]"; then
        # back up the stored history before a wider write; without a confirmed backup, use the result for this run only
        if post bak_gband_nightly gband_before.json | grep -q '"stored"' && post bak_gband_series gband_series_before.json | grep -q '"stored"'; then :
        else echo "G Band backup not stored: long read used for this run only"; gb_ok=0; gs_ok=0; long=0; fi
        mv gband_long.json gband.json; mv gband_series_long.json gband_series.json
      else echo "G Band long read failed ($lrc): keeping the normal read"; fi
    fi
  fi
  if [ $rc = 0 ]; then
    [ $gb_ok = 1 ] && { post gband_nightly gband.json | grep -q '"stored"' || echo "G Band nights NOT stored"; }
    [ $gs_ok = 1 ] && { post gband_series gband_series.json | grep -q '"stored"' || echo "G Band series NOT stored"; }
  fi
  # what the cloud holds (ok / no recent data / unreachable / token refused): read by coach.py and syncpush.py
  if python3 "$HERE/gband_status.py" update gband_backfill.json gband.json gband_days.json "$rc" "$long" gband_status.json; then
    post gband_backfill gband_status.json | grep -q '"stored"' || echo "G Band status NOT stored"
  fi
fi
rm -f gband_auth.json

# 3. refresh (unchanged script)
out="$(python3 -I scripts/refresh.py "$W" 2>&1 || { sleep 30; python3 -I scripts/refresh.py "$W" 2>&1; })"
echo "$out" | tail -12
n="$(echo "$out" | sed -n 's/^inbox files: \([0-9]*\).*/\1/p' | head -1)"
echo "$out" | grep -q '^OK rows added' || { echo "refresh failed"; exit 1; }
python3 "$HERE/planfix.py" dash.json || echo "plan step failed"

# 4. publish the new dashboard data to the receiver (the iPhone app reads "dash")
#    Also re-publish when the receiver's copy lags behind the data we hold (a previous run's POST was lost in a
#    receiver outage after the inbox had already been consumed): compare the "sync" stamps of both copies.
need=0
if [ "${n:-0}" != 0 ] || [ ! -s prev.html ]; then need=1; else
  need="$(python3 - <<'PY'
import json
try:
    a = json.load(open('prev_dash.json')).get('sync') or {}
    b = json.load(open('dash.json')).get('sync') or {}
    keys = ('hr_any', 'watch_hr', 'steps', 'sleep', 'workout', 'gband')
    A, B = json.load(open('prev_dash.json')), json.load(open('dash.json'))
    recent = lambda D: {d: {k: v for k, v in D['days'].get(d, {}).items() if k != 'hr5'} for d in D['order'][-10:]}
    # also re-publish when the scores changed without new phone data (G Band cloud nights, code fixes)
    print(1 if any(str(a.get(k) or '') < str(b.get(k) or '') for k in keys) or recent(A) != recent(B) else 0)
except Exception:
    print(1)
PY
)"
fi
if [ "$need" = 1 ]; then
  r="$(post dash dash.json)"; echo "dash stored: ${r:0:200}"
  echo "$r" | grep -q '"stored"' || { echo "dash NOT stored on the receiver (it will be re-published next run)"; DASH_FAIL=1; }
fi

# 4b. Small summary for the iPhone home-screen widget (Scriptable): today's dials only, a few hundred bytes
python3 - <<'PY' && post widget widget.json >/dev/null || true
import json
D = json.load(open('dash.json')); t = D.get('today'); x = D['days'].get(t, {})
y = D['days'].get(D['order'][-2], {}) if len(D['order']) > 1 else {}
sl = x.get('sl') or {}
json.dump(dict(built=D.get('built'), day=t, rec=x.get('rec'), sleep=x.get('sleep'), strain=x.get('strain'),
               hrv=x.get('hrv'), rhr=x.get('rhr'), steps=x.get('steps'), asleep=sl.get('asleep'),
               strain_y=y.get('strain')), open('widget.json', 'w'))
PY

# 5. Notifications (iPhone push once subscribed, else Telegram)
python3 "$HERE/notify.py" --ensure-vapid || true
python3 - <<'PY'
import json, subprocess, os, datetime as dt
U, K = open('receiver.txt').read().split()
def blob(name):
    try:
        r = subprocess.run(['curl', '-sSL', '--max-time', '60', f'{U}?key={K}&action=state&name={name}'], capture_output=True, text=True).stdout
        j = json.loads(r); return j.get('docs', {}) if isinstance(j, dict) else {}
    except Exception:
        return {}
today = dt.datetime.now(dt.timezone.utc).date().isoformat()
json.dump({'rec': blob('db_recai').get(today) or {}, 'prof': blob('db_settings').get('profile') or {}}, open('plan.json', 'w'))
PY
if [ "${n:-0}" = 0 ]; then
  [ -s prev.html ] && python3 "$HERE/notify.py" tg_notify.py prev.html - tg.txt --empty || true
elif [ -s prev.html ]; then
  python3 "$HERE/notify.py" tg_notify.py prev.html dash.json tg.txt plan.json || echo "telegram step failed"
fi
python3 "$HERE/syncpush.py" prev_dash.json dash.json "$RUN0" || echo "sync push failed"
python3 "$HERE/coach.py" dash.json || echo "coach step failed"
# Backups of everything entered by hand (meals, weight, daily log, settings, plans, labs, reports…):
#  - bak_db_<name>: refreshed each run, but only if the live copy did not suddenly shrink (a receiver glitch can never
#    overwrite a good backup);
#  - bak_db_<name>_<weekday>: one dated copy per weekday, written during the 03:00 UTC hour → 7 days of history;
#  - bak_state_<weekday>: the raw Health history, same daily rotation, only if it decodes and is not smaller.
# Backups run in the first 20 minutes of each hour only: a manual sync should not wait for them.
WD="$(date -u +%a)"; HR="$(date -u +%H)"; MIN="$(date -u +%-M)"
BK=""; [ "$MIN" -lt 20 ] && BK="meals body daily settings weekplan bike muscles labs reports insights lifts gbhrv"
for c in $BK; do
  rx "action=state&name=db_$c" > live.json || continue
  rx "action=state&name=bak_db_$c" > bak.json || true
  if python3 - "$c" <<'PY'
import json, sys
def n(f):
    try:
        j = json.load(open(f)); return len(j['docs']) if isinstance(j.get('docs'), dict) else None
    except Exception:
        return None
live, bak = n('live.json'), n('bak.json')
ok = live is not None and (bak is None or live >= bak * 0.8 or bak < 5)
print('backup', sys.argv[1], 'live', live, 'bak', bak, 'update' if ok else 'KEEP OLD BACKUP (live copy shrank)')
sys.exit(0 if ok else 1)
PY
  then
    post "bak_db_$c" live.json >/dev/null || true
    [ "$HR" = "03" ] && post "bak_db_${c}_$WD" live.json >/dev/null || true
  fi
done
if [ "$HR" = "03" ] && [ "$MIN" -lt 20 ]; then
  rx "action=state&name=state" > state_live.txt || true
  rx "action=state&name=bak_state_$WD" > state_bak.txt || true
  python3 - <<'PY' && post "bak_state_$WD" state_live.txt >/dev/null || true
import base64, gzip, json, os, sys
def rows(f):
    try:
        s = json.loads(gzip.decompress(base64.b64decode(open(f).read().strip()))); return len(json.dumps(s))
    except Exception:
        return None
live, bak = rows('state_live.txt'), rows('state_bak.txt')
ok = live is not None and (bak is None or live >= bak * 0.9)
print('state backup', live, bak, 'update' if ok else 'skip')
sys.exit(0 if ok else 1)
PY
fi
python3 -c "import json;D=json.load(open('dash.json'));t=D.get('today');x=D['days'].get(t,{});print('today',t,'rec',x.get('rec'),'sleep',x.get('sleep'),'strain',x.get('strain'))" || true
rm -f receiver.txt tg.txt gband_auth.json
[ "${DASH_FAIL:-0}" = 0 ] || exit 1   # make a lost publish visible in the Actions list
