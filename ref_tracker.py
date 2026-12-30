#!/usr/bin/env python3
"""
RefScore tracker (method: Tom Haberstroh / Tom The Finder)

  python ref_tracker.py            update this season and rebuild ref_tracker.html
  python ref_tracker.py --season 2022   add a past season (2022 = 2022-23)
  python ref_tracker.py --check    compare 2022-23 with the numbers in Tom's article

  python ref_tracker.py --setup-auto    update by itself every day (Windows)
  python ref_tracker.py --stop-auto     turn that off

Referees and their roles come only from the NBA's own feed, the one behind
official.nba.com/referee-assignments, because it lists each crew in the order
crew chief, referee, umpire. ESPN is used only for upcoming matchups.

Needs Python 3.8+ and nothing else. The first run downloads one page per day
of the season (a few minutes). Later runs only fetch new and recent days.

How the scores work
  Role points : crew chief 5, referee 3, umpire 1
  Ref score   : average role points over the ref's regular-season games
  Game score  : average ref score of the three officials
  Team score  : average game score over the team's games
  Early season: until a ref has worked 10 games this season, the tracker uses
  last season's ref score (marked * on the page). Refs with no score from last
  season use this season's average from game one. Finished seasons always use
  the plain formula.
  During a season everything is season-to-date, including tonight's
  assignments, so older games shift slightly until the season ends.
"""
import argparse, json, os, ssl, subprocess, sys, time, urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "ref_data"
PAGE = HERE / "ref_tracker.html"
FEED = "https://official.nba.com/wp-json/api/v1/get-game-officials?&date={}"
SCHEDULE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
TEAMS = set("ATL BKN BOS CHA CHI CLE DAL DEN DET GSW HOU IND LAC LAL MEM MIA MIL MIN "
            "NOP NYK OKC ORL PHI PHX POR SAC SAS TOR UTA WAS".split())
ESPN_NAMES = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
NAME_FIXES = {"Pat OConnell": "Pat O'Connell", "ShaRae Mitchell": "Sha'Rae Mitchell",
              "Cheryl Flores": "Che Flores"}      # spellings the NBA feed gets wrong or has since changed
POINTS = (5, 3, 1)          # crew chief, referee, umpire
MIN_GAMES = 10              # below this, use last season's ref score
REFETCH_DAYS = 3            # re-download recent days to catch late ref changes


TASK = "RefScore Tracker"
AUTO_TIMES = ("9:20am", "10:20am", "12:20pm", "5:20pm")   # computer's local time
LOG = DATA / "auto_log.txt"


def save(path, text):
    """Write to a temporary file, then swap it in, so a page or data file is
    never left half-written. Retries because OneDrive can lock a file briefly."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for n in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if n == 5:
                tmp.unlink()
                raise
            time.sleep(1)


def today_et():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:       # Windows without tzdata
        return date.today()


def built_at():
    fmt = "%b %d, %Y at %I:%M %p"
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York")).strftime(fmt) + " ET"
    except Exception:
        return datetime.now().strftime(fmt)


def get_json(url, tries=3):
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; RefScoreTracker/1.0)",
        "Accept": "application/json"})
    for n in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                return json.load(r)
        except Exception as e:
            err = e
            time.sleep(2 * (n + 1))
    raise RuntimeError(err)


def parse_day(feed, day):
    """Regular-season NBA games from one day's feed."""
    out = []
    for r in feed["nba"]["Table"]["rows"]:
        if not r["game_id"].startswith("002"):      # 002 = regular season
            continue
        refs = [[r[f"official{i}_code"], r[f"official{i}"]] for i in (1, 2, 3)]
        if all(code is None for code, _ in refs):
            continue
        if any(code is None for code, _ in refs):
            print(f"  note: the NBA lists only part of the crew for {day} {r['game_code'][9:]}")
        out.append({"id": r["game_id"], "date": day, "away": r["away_team_abbr"],
                    "home": r["home_team_abbr"], "refs": refs})
    return out


def gap_days(days):
    """Days that may hold games missing from the saved data. Regular-season
    game numbers run in order, so a missing number points at its neighbours."""
    where = {int(g["id"][5:]): d for d in sorted(days) for g in days[d]}
    out, nums = set(), sorted(where)
    for a, b in zip(nums, nums[1:]):
        if b - a > 1:
            d, e = sorted((date.fromisoformat(where[a]), date.fromisoformat(where[b])))
            if (e - d).days <= 4:
                out |= {(d + timedelta(n)).isoformat() for n in range((e - d).days + 1)}
    return out


def update(season):
    """Download missing days. Returns ({day: games}, [days that failed])."""
    DATA.mkdir(exist_ok=True)
    path = DATA / f"{season}.json"
    days = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    today = today_et()
    ran = DATA / f"{season}.last-run"
    if ran.exists():
        last = date.fromisoformat(ran.read_text(encoding="utf-8").strip())
    elif path.exists():
        last = date.fromtimestamp(path.stat().st_mtime)
    else:
        last = today
    fresh = min(last, today) - timedelta(days=REFETCH_DAYS)    # recheck everything since then
    d, end = date(season, 10, 1), min(date(season + 1, 5, 31), today)
    todo = []
    while d <= end:
        if d.isoformat() not in days or d >= fresh:
            todo.append(d.isoformat())
        d += timedelta(days=1)
    marker = DATA / f"{season}.gaps-checked"
    gaps = set() if marker.exists() else gap_days(days)
    todo = sorted(set(todo) | gaps)
    failed = []
    print(f"{label(season)}: {len(todo)} day(s) to download")
    for n, day in enumerate(todo, 1):
        try:
            days[day] = parse_day(get_json(FEED.format(day)), day)
        except Exception as e:
            failed.append(day)
            print(f"  {day} failed: {e}")
            if len(failed) >= 5 and len(failed) == n:
                print("  Nothing is loading, stopping. Is official.nba.com reachable?")
                failed += todo[n:]
                break
        if n % 20 == 0:
            print(f"  {n}/{len(todo)}")
            save(path, json.dumps(days))
        time.sleep(0.4)
    save(path, json.dumps(days))
    if not failed:
        marker.write_text("", encoding="utf-8")
        ran.write_text(today.isoformat(), encoding="utf-8")
    return days, failed


def score(days, prior=None):
    """prior = {ref code: last season's score}, for the season in progress."""
    games = {}
    for day in sorted(days):                # a rescheduled game keeps its last date
        for g in days[day]:
            games[g["id"]] = g
    games = sorted(games.values(), key=lambda g: (g["date"], g["id"]))

    roles, names = defaultdict(lambda: [0, 0, 0]), {}
    for g in games:
        for i, (code, name) in enumerate(g["refs"]):
            if code is not None:
                roles[code][i] += 1
                names[code] = NAME_FIXES.get(name, name)
    rs = {c: sum(n * p for n, p in zip(r, POINTS)) / sum(r) for c, r in roles.items()}
    old = {c for c in rs if prior and c in prior and sum(roles[c]) < MIN_GAMES}
    for c in old:
        rs[c] = prior[c]

    team = defaultdict(list)
    for g in games:
        if any(c is None for c, _ in g["refs"]):
            g["score"] = None       # no game score without all three refs
            continue
        g["score"] = sum(rs[c] for c, _ in g["refs"]) / 3
        team[g["away"]].append(g["score"])
        team[g["home"]].append(g["score"])
    return {
        "games": [[g["date"], g["away"], g["home"], None if g["score"] is None else round(g["score"], 4),
                   [c for c, _ in g["refs"]]] for g in games],
        "refs": {str(c): [names[c], round(rs[c], 4), *roles[c], int(c in old)] for c in roles},
        "teams": {t: [round(sum(v) / len(v), 4), len(v)] for t, v in team.items()},
    }


def parse_schedule(feed):
    """Regular-season matchups [away, home] from one day of ESPN's scoreboard."""
    out = []
    for e in feed["events"]:
        if e["season"]["type"] != 2 or e["status"]["type"]["name"] in ("STATUS_POSTPONED", "STATUS_CANCELED"):
            continue
        t = {c["homeAway"]: c["team"]["abbreviation"] for c in e["competitions"][0]["competitors"]}
        m = [ESPN_NAMES.get(t[k], t[k]) for k in ("away", "home")]
        if all(x in TEAMS for x in m):
            out.append(m)
        elif e["competitions"][0]["type"]["abbreviation"] == "STD" and "TBD" not in m:
            print(f"  note: unknown team name in schedule: {m}")
    return out


def upcoming():
    """Future matchups as [day, away, home]. The tracker still works without them.
    Each day is saved; the next 7 days refresh every run, later days weekly."""
    path, today = DATA / "schedule.cache", today_et()
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    try:
        first = get_json(SCHEDULE.format(today.strftime("%Y%m%d")), tries=2)
        cal = sorted({d[:10] for d in first["leagues"][0]["calendar"]} | {today.isoformat()})
        want = [d for d in cal if d >= today.isoformat()]
        saved = {d: v for d, v in saved.items() if d in want}
        todo = [d for d in want if d not in saved
                or (date.fromisoformat(d) - today).days <= 7
                or (today - date.fromisoformat(saved[d]["got"])).days >= 7]
        print(f"Schedule: {len(todo)} day(s) to download")
        misses = 0
        for n, d in enumerate(todo, 1):
            try:
                feed = first if d == today.isoformat() else get_json(SCHEDULE.format(d.replace("-", "")), tries=2)
                saved[d] = {"got": today.isoformat(), "games": parse_schedule(feed)}
            except Exception as e:
                misses += 1
                print(f"  schedule for {d} failed: {e}")
                if misses >= 5:
                    print("  Stopping the schedule here; the next run will retry.")
                    break
            if n % 20 == 0:
                print(f"  {n}/{len(todo)}")
            time.sleep(0.3)
        save(path, json.dumps(saved))
    except Exception as e:
        print(f"  Schedule unavailable ({e}); using what was saved before.")
    return [[d, *m] for d in sorted(saved) if d >= today.isoformat() for m in saved[d]["games"]]


def label(s):
    return f"{s}-{(s + 1) % 100:02d}"


def check():
    days, failed = update(2022)
    refs = {r[0]: r for r in score(days)["refs"].values()}
    want = {"Brian Forte": (3.34, 11, 53, 0), "Zach Zarba": (5.0, 65, 0, 0)}
    ok = not failed
    for name, w in want.items():
        r = refs.get(name)
        got = (round(r[1], 2), *r[2:5]) if r else None
        ok &= got == w
        print(f"{name}: article {w}, tracker {got} -> {'MATCH' if got == w else 'DIFFERENT'}")
    seen = defaultdict(list)
    for day in sorted(days):
        for g in days[day]:
            seen[g["id"]].append(g)
    print(f"Games found: {len(seen)} (a full season is 1230)")
    short = [g for v in seen.values() for g in v[-1:] if any(c is None for c, _ in g["refs"])]
    print(f"Games with part of the crew missing: {len(short)}")
    for g in short:
        print(f"  {g['date']} {g['away']} @ {g['home']}: " + ", ".join(n or "(blank)" for _, n in g["refs"]))
    moved = [v for v in seen.values() if len(v) > 1]
    print(f"Games listed on more than one date (only the last is counted): {len(moved)}")
    for v in moved:
        for g in v:
            print(f"  {g['date']} {g['away']} @ {g['home']}: " + ", ".join(n or "(blank)" for _, n in g["refs"]))
    if failed:
        print(f"{len(failed)} day(s) failed to download. Run the check again.")
    print("All good." if ok else "Not an exact match yet; send Claude everything above.")
    return ok


def build():
    cur = today_et().year - (today_et().month < 10)
    seasons = {}
    for p in sorted(DATA.glob("*.json"), reverse=True):
        s = int(p.stem)
        prior, prev = None, DATA / f"{s - 1}.json"
        if s == cur and today_et() < date(s + 1, 6, 1) and prev.exists():
            last = score(json.loads(prev.read_text(encoding="utf-8")))["refs"]
            prior = {int(c): r[1] for c, r in last.items()}
        seasons[label(s)] = score(json.loads(p.read_text(encoding="utf-8")), prior)
        seasons[label(s)]["next"] = upcoming() if s == cur else []
    blob = json.dumps({"day": today_et().isoformat(), "built": built_at(),
                       "seasons": seasons}, separators=(",", ":")).replace("<", "\\u003c")
    save(PAGE, HTML.replace("__DATA__", blob))
    print(f"Wrote {PAGE}")


HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>RefScore Tracker</title>
<meta name="description" content="Which NBA games and teams get the league's top referees, scored every night.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@75..125,400..800&display=swap" rel="stylesheet">
<style>
:root{color-scheme:light;--page:#dfe3e7;--sheet:#fff;--ink:#000;--mut:#4d565f;--rule:#c5cbd1;--soft:#eef0f2;--up:#1c5fc4;--down:#c4530f;--m1:#20262c;--m2:#77818b;--m3:#c0c7ce}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#20262c;--sheet:#2b333b;--ink:#fff;--mut:#b4bec8;--rule:#4a555f;--soft:#363f48;--up:#5290e6;--down:#dc722f;--m1:#f2f4f6;--m2:#98a3ae;--m3:#5b6772}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:400 17px/1.5 Archivo,"Segoe UI",system-ui,sans-serif}
.in{max-width:1040px;margin:0 auto;padding:0 20px}
header{background:#fff;color:#000;position:relative;overflow:hidden;border-bottom:6px solid #000}
header:after{content:"";position:absolute;top:0;bottom:0;right:0;width:36%;background:repeating-linear-gradient(90deg,#000 0 22px,#fff 22px 44px)}
header .in{padding-top:30px;padding-bottom:28px;position:relative;z-index:1}
h1{margin:0;font-size:clamp(38px,7vw,68px);line-height:.95;font-weight:800;font-stretch:78%;letter-spacing:-.01em}
header p{margin:12px 0 0;max-width:30em;width:60%;font-size:18px;line-height:1.4}
nav{background:#000;color:#fff}
nav .in{display:flex;flex-wrap:wrap;align-items:center;gap:0 4px}
nav button{font:inherit;font-weight:600;color:#fff;background:none;border:0;border-bottom:4px solid transparent;padding:13px 14px 9px;cursor:pointer}
nav button[aria-pressed=true]{border-color:#fff}nav button:hover{background:#2c2c2c}
nav label{margin-left:auto;display:flex;align-items:center;gap:8px;font-size:15px}
nav select{font:inherit;color:#fff;background:#000;border:1px solid #888;padding:5px 8px}
:focus-visible{outline:3px solid var(--up);outline-offset:2px}nav :focus-visible{outline-color:#fff;outline-offset:-4px}
main.in{padding-top:32px;padding-bottom:40px}
h2{font-size:32px;line-height:1.1;font-weight:750;font-stretch:85%;margin:0}
.lead{margin:8px 0 22px;max-width:40em;color:var(--mut)}.lead b{color:var(--ink);font-weight:650}
.stale{margin:0 0 20px;padding:12px 16px;background:var(--sheet);border-left:5px solid var(--down);font-weight:600}.days{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 24px}
.days button,.days input,.find{font:inherit;font-size:16px;color:var(--ink);background:var(--sheet);border:1px solid var(--mut);padding:8px 14px;min-height:44px}
.days button{cursor:pointer;font-weight:600}.days button:hover{background:var(--ink);color:var(--sheet)}
.games{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,430px),1fr));gap:20px}
.game{background:var(--sheet);border-top:5px solid var(--ink);padding:18px 20px 14px;min-width:0}
.game:only-child{max-width:560px}
.top{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}
h3{margin:0;font-size:23px;line-height:1.15;font-weight:700;font-stretch:88%}h3 span{font-weight:400;color:var(--mut)}
.big{font-size:46px;line-height:.85;font-weight:800;font-stretch:80%;font-variant-numeric:tabular-nums}
.note{margin:6px 0 14px;color:var(--mut);font-size:15px}
.crew{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(80px,1fr) 44px;column-gap:14px}
.who{padding:7px 0;line-height:1.25;font-weight:600}.who small{display:block;font-weight:400;font-size:14px;color:var(--mut)}
.trk{position:relative;background:linear-gradient(var(--rule),var(--rule)) 0 50%/100% 1px no-repeat}
.trk i{position:absolute;top:0;bottom:0;width:2px;margin-left:-1px;background:var(--ink)}
.trk b{position:absolute;top:50%;width:14px;height:14px;margin:-7px;border-radius:50%;border:2px solid var(--sheet);box-sizing:content-box;margin:-9px}
.num{text-align:right;align-self:center;font-weight:650;font-variant-numeric:tabular-nums}
.ax{position:relative;height:22px;font-size:13px;color:var(--mut)}.ax span{position:absolute;transform:translateX(-50%)}
.up{background:var(--up)}.down{background:var(--down)}
.tbd{white-space:nowrap;font-size:20px;font-weight:650;color:var(--mut)}
.pair{display:grid;grid-template-columns:1fr auto;gap:4px 16px;border-top:1px solid var(--rule);padding:10px 0 4px}
.sheet{background:var(--sheet);border-top:5px solid var(--ink);padding:4px 20px 10px}
.row,.head{display:grid;align-items:center;column-gap:16px;width:100%}
.teams .row,.teams .head{grid-template-columns:38px minmax(130px,1.1fr) minmax(90px,1.6fr) 52px 60px}
.refs .row,.refs .head{grid-template-columns:38px minmax(130px,1.1fr) minmax(90px,1.6fr) 60px 60px}
.head{padding:12px 0 8px;font-size:14px;color:var(--mut);border-bottom:1px solid var(--ink)}
.row{padding:9px 0;border-bottom:1px solid var(--rule);font-variant-numeric:tabular-nums}
.r{text-align:right}.mid{text-align:center}.nm{font-weight:650;line-height:1.25}.sc{font-weight:700;text-align:right}
button.row{font:inherit;color:inherit;background:none;border-width:0 0 1px;border-style:solid;border-color:var(--rule);text-align:left;cursor:pointer;font-variant-numeric:tabular-nums}
button.row:hover{background:var(--soft)}button.row[aria-expanded=true]{border-bottom-color:transparent;background:var(--soft)}
.div{position:relative;height:18px}.div:before{content:"";position:absolute;left:50%;top:-10px;bottom:-10px;width:1px;background:var(--mut)}
.div i{position:absolute;top:1px;bottom:1px}.div .up{left:50%;border-radius:0 4px 4px 0}.div .down{right:50%;border-radius:4px 0 0 4px}
.more{background:var(--soft);border-bottom:1px solid var(--rule);padding:4px 20px 16px 54px}
.more dl{margin:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px 28px}.more dt{font-size:14px;color:var(--mut)}.more dd{margin:0;line-height:1.35;font-weight:600}
.mix{display:flex;gap:2px;height:16px}.mix i{height:100%}.k1{background:var(--m1)}.k2{background:var(--m2)}.k3{background:var(--m3)}
.key{display:flex;flex-wrap:wrap;gap:6px 20px;margin:0 0 14px;font-size:15px}.key i{display:inline-block;width:14px;height:14px;margin-right:7px;vertical-align:-2px}
.find{width:min(100%,320px);margin:0 0 16px;display:block}
.how{max-width:44em}.how h3{margin:26px 0 6px}.how p{margin:0 0 10px}
.pts{display:grid;grid-template-columns:auto 1fr;gap:6px 18px;margin:12px 0;padding:14px 20px;background:var(--sheet);align-items:baseline}.pts b{font-size:32px;font-weight:800;font-stretch:80%;line-height:1}
footer.in{padding-top:4px;padding-bottom:40px;font-size:15px;color:var(--mut)}footer p{margin:0 0 4px}
@media(max-width:620px){.in{padding:0 16px}header:after{width:22%;background:repeating-linear-gradient(90deg,#000 0 14px,#fff 14px 28px)}header p{width:76%;font-size:16px}
nav .in{gap:0}nav button{font-size:15px;padding:12px 7px 8px}nav label{padding:5px 0}nav label span{display:none}nav select{padding:5px 2px}.game,.sheet{padding-left:14px;padding-right:14px}.days{display:grid;grid-template-columns:1fr 1fr}.days input{grid-column:1/-1;order:-1;width:100%}.days button:nth-of-type(3){grid-column:1/-1}main.in{padding-top:24px}
.teams .row,.teams .head{grid-template-columns:32px minmax(0,1.2fr) minmax(60px,1fr) 44px;column-gap:10px}.teams .gp{display:none}
.refs .row,.refs .head{grid-template-columns:32px minmax(0,1.2fr) minmax(60px,1fr) 50px;column-gap:10px}.refs .gp{display:none}.more{padding-left:14px;padding-right:14px}}
</style></head><body>
<header><div class="in"><h1>RefScore Tracker</h1><p>The NBA doesn’t spread its best referees evenly. See who’s working tonight, and which teams get the top crews.</p></div></header>
<nav aria-label="Sections"><div class="in" id="nav"></div></nav>
<main class="in" id="out"></main>
<footer class="in" id="foot"></footer>
<script>
const D=__DATA__,$=i=>document.getElementById(i),KEYS=Object.keys(D.seasons),ROLE=["Crew chief","Referee","Umpire"];
const T={ATL:"Atlanta Hawks",BKN:"Brooklyn Nets",BOS:"Boston Celtics",CHA:"Charlotte Hornets",CHI:"Chicago Bulls",CLE:"Cleveland Cavaliers",DAL:"Dallas Mavericks",DEN:"Denver Nuggets",DET:"Detroit Pistons",GSW:"Golden State Warriors",HOU:"Houston Rockets",IND:"Indiana Pacers",LAC:"LA Clippers",LAL:"Los Angeles Lakers",MEM:"Memphis Grizzlies",MIA:"Miami Heat",MIL:"Milwaukee Bucks",MIN:"Minnesota Timberwolves",NOP:"New Orleans Pelicans",NYK:"New York Knicks",OKC:"Oklahoma City Thunder",ORL:"Orlando Magic",PHI:"Philadelphia 76ers",PHX:"Phoenix Suns",POR:"Portland Trail Blazers",SAC:"Sacramento Kings",SAS:"San Antonio Spurs",TOR:"Toronto Raptors",UTA:"Utah Jazz",WAS:"Washington Wizards"};
const full=t=>T[t]||t,nick=t=>t==="POR"?"Trail Blazers":full(t).split(" ").pop();
function h(tag,cls,...kids){const e=document.createElement(tag);if(cls)e.className=cls;kids.flat().forEach(k=>{if(k!=null)e.append(k)});return e}
const f=x=>x.toFixed(2),r2=x=>Math.round(x*100)/100,pct=x=>(x-1)/4*100,side=x=>r2(x)>=3?"up":"down";
const today=new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
const dt=(d,o)=>new Date(d+"T12:00:00Z").toLocaleDateString("en-US",{timeZone:"UTC",...o});
const long=d=>dt(d,{weekday:"long",month:"long",day:"numeric",year:"numeric"}),short=d=>dt(d,{month:"short",day:"numeric"});
const plural=(n,w)=>n+" "+w+(n===1?"":"s");
let S=KEYS[0],tab="Games",day=today,open=null,q="";
const cur=()=>D.seasons[S],live=()=>S===KEYS[0];
function lastDay(){const g=cur().games;const l=g.length?g[g.length-1][0]:today;return live()&&today<=(cur().next.slice(-1)[0]||[l])[0]?today:l}
function readHash(){const [t,d]=decodeURIComponent(location.hash.slice(1)).split("/");const m=["Games","Teams","Refs","How it works"].find(x=>x.toLowerCase()===(t||"").replace(/-/g," "));if(m)tab=m;
 if(/^\d{4}-\d\d-\d\d$/.test(d||"")){day=d;const y=+d.slice(0,4)-(+d.slice(5,7)<10?1:0),k=KEYS.find(x=>x.startsWith(y+"-"));if(k)S=k}}
function go(){const s="#"+tab.toLowerCase().replace(/ /g,"-")+(tab==="Games"&&day!==today?"/"+day:"");try{history.replaceState(null,"",s)}catch(e){}draw()}
function setDay(d){day=d;const y=+d.slice(0,4)-(+d.slice(5,7)<10?1:0),k=KEYS.find(x=>x.startsWith(y+"-"));if(k)S=k;go()}
function shift(n){const d=new Date(day+"T12:00:00Z");d.setUTCDate(d.getUTCDate()+n);setDay(d.toISOString().slice(0,10))}
function btn(x,fn,label){const b=h("button",null,x);b.type="button";b.onclick=fn;if(label)b.setAttribute("aria-label",label);return b}
function ranks(list,val){let prev=null,rank=0;const v=list.map(x=>f(val(x)));return v.map((x,i)=>{if(x!==prev){rank=i+1;prev=x}const tie=v[i-1]===x||v[i+1]===x;return(tie?"T":"")+rank})}

function crew(g){const s=cur(),w=h("div","crew");
 g[4].forEach((c,k)=>{const x=s.refs[c],t=h("div","trk");
  if(g[3]!=null){const l=h("i");l.style.left=pct(g[3])+"%";t.append(l)}
  if(x){const b=h("b",side(x[1]));b.style.left=pct(x[1])+"%";t.append(b)}
  w.append(h("div","who",x?x[0]+(x[5]?"*":""):"Not listed by the NBA",h("small",null,ROLE[k]+(x?", "+plural(x[2]+x[3]+x[4],"game"):""))),t,h("div","num",x?f(x[1]):""))});
 const a=h("div","ax");[1,3,5].forEach(n=>{const e=h("span",null,""+n);e.style.left=pct(n)+"%";a.append(e)});w.append(h("div"),a,h("div"));return w}
function gameCard(g,all){let note="No game score, because the NBA’s list is missing a referee.";
 if(g[3]!=null){const below=all.filter(x=>r2(x)<r2(g[3])).length,p=Math.round(below/all.length*100);
  note=all.length<20?"Season average is 3.00.":p>=50?"Higher than "+p+"% of games this season":"Lower than "+Math.round(all.filter(x=>r2(x)>r2(g[3])).length/all.length*100)+"% of games this season"}
 return h("article","game",h("div","top",h("h3",null,full(g[1])+" ",h("span",null,"at")," "+full(g[2])),h("div",g[3]==null?"tbd":"big",g[3]==null?"Incomplete":f(g[3]))),h("p","note",note),crew(g))}
function nextCard(g){const s=cur(),line=t=>[h("span",null,full(t)),h("b",null,s.teams[t]?f(s.teams[t][0]):"No games yet")];
 return h("article","game",h("div","top",h("h3",null,full(g[1])+" ",h("span",null,"at")," "+full(g[2])),h("div","tbd","Refs TBD")),h("p","note","Average RefScore so far this season"),h("div","pair",line(g[1]),line(g[2])))}
function games(o){const s=cur(),all=s.games.map(g=>g[3]).filter(x=>x!=null);
 const gs=s.games.filter(g=>g[0]===day).sort((a,b)=>(b[3]||0)-(a[3]||0)),have=new Set(gs.map(g=>g[1]+g[2])),nx=s.next.filter(g=>g[0]===day&&!have.has(g[1]+g[2]));
 const lead=h("p","lead"),best=gs[0];
 if(day===today&&D.day<today)o.append(h("p","stale","This page hasn’t updated yet today, so tonight’s referees may be missing."));
 if(best&&best[3]!=null)lead.append(plural(gs.length,"game")+". ",...(gs.length>1?["Top crew: ",h("b",null,nick(best[1])+" at "+nick(best[2])+", "+f(best[3])),". "]:[]),"Each dot is a referee’s season score from 1 to 5: blue is 3.00 or higher, orange is lower. The vertical line is the crew’s average.");
 else if(nx.length)lead.append(plural(nx.length,"game")+". The NBA names referees around 9 a.m. ET on game day, so scores appear then.");
 else lead.append(day>=today?"No games are listed for this date yet.":"No regular-season games on this date. Try another day.");
 const i=h("input");i.type="date";i.value=day;i.setAttribute("aria-label","Pick a date");i.onchange=()=>{if(i.value)setDay(i.value)};
 const n=day===today?"Tonight’s crews":long(day);
 o.append(h("h2",null,n),lead,h("div","days",btn("Previous day",()=>shift(-1)),i,btn("Next day",()=>shift(1)),day===today?null:btn("Tonight",()=>{S=KEYS[0];day=today;go()})),h("div","games",gs.map(g=>gameCard(g,all)),nx.map(nextCard)))}

function teamMore(t){const s=cur(),g=s.games.filter(x=>x[1]===t||x[2]===t),sc=g.filter(x=>x[3]!=null).sort((a,b)=>b[3]-a[3]),cnt={};
 g.forEach(x=>x[4].forEach(c=>{if(c!=null)cnt[c]=(cnt[c]||0)+1}));
 const opp=x=>(x[1]===t?"at ":"vs. ")+nick(x[1]===t?x[2]:x[1]),d=h("dl"),add=(k,v)=>d.append(h("div",null,h("dt",null,k),h("dd",null,v)));
 if(sc.length){add("Highest-scoring crew",f(sc[0][3])+", "+opp(sc[0])+", "+short(sc[0][0]));const l=sc[sc.length-1];add("Lowest-scoring crew",f(l[3])+", "+opp(l)+", "+short(l[0]))}
 const max=Math.max(...Object.values(cnt)),top=Object.keys(cnt).filter(c=>cnt[c]===max);
 add("Seen most often",top.slice(0,2).map(c=>s.refs[c][0]).join(", ")+(top.length>2?" and "+(top.length-2)+" more":"")+" ("+plural(max,"game")+(top.length>1?" each":"")+")");
 const ch=g.filter(x=>x[4].some(c=>c!=null&&r2(s.refs[c][1])>=4.5)).length;add("Games with an elite ref (4.50 or higher)",ch+" of "+g.length);
 const nx=s.next.find(x=>x[0]>today&&(x[1]===t||x[2]===t));if(nx)add("Next game",opp(nx)+", "+short(nx[0]));
 return h("div","more",d)}
function teams(o){const s=cur(),r=Object.entries(s.teams).sort((a,b)=>b[1][0]-a[1][0]),rk=ranks(r,x=>x[1][0]);
 const m=Math.ceil(Math.max(.05,...r.map(x=>Math.abs(x[1][0]-3)))*20)/20,sh=h("div","sheet teams",h("div","head",h("span",null,"Rank"),h("span",null,"Team"),h("span","mid","Below or above 3.00"),h("span","r","Score"),h("span","r gp","Games")));
 r.forEach(([t,v],i)=>{const d=h("span","div"),b=h("i",v[0]>=3?"up":"down");b.style.width=Math.abs(v[0]-3)/m*50+"%";d.append(b);
  const row=btn("",()=>{open=open===t?null:t;draw();document.querySelector('[data-t="'+t+'"]').focus()});row.className="row";row.dataset.t=t;row.setAttribute("aria-expanded",open===t);
  row.append(h("span",null,rk[i]),h("span","nm",full(t)),d,h("span","sc",f(v[0])),h("span","r gp",""+v[1]));sh.append(row);if(open===t)sh.append(teamMore(t))});
 o.append(h("h2",null,"Who gets the best referees, "+S),h("p","lead","Average crew score across each team’s games. An average crew is 3.00. Blue is above average and orange is below. The bars are zoomed in to show small gaps, so check the score too. Select a team for details."),sh)}

function refs(o){const s=cur(),r=Object.values(s.refs).sort((a,b)=>b[1]-a[1]||(b[2]+b[3]+b[4])-(a[2]+a[3]+a[4])),rk=ranks(r,x=>x[1]),sh=h("div","sheet refs");
 const fill=()=>{sh.replaceChildren(h("div","head",h("span",null,"Rank"),h("span",null,"Official"),h("span",null,"Share of games in each role"),h("span","r","Score"),h("span","r gp","Games")));let n=0;
  r.forEach((x,i)=>{if(!x[0].toLowerCase().includes(q.toLowerCase()))return;n++;const tot=x[2]+x[3]+x[4],m=h("span","mix");
   m.title=ROLE.map((k,j)=>k+": "+x[2+j]).join(", ");m.setAttribute("role","img");m.setAttribute("aria-label",m.title);
   [0,1,2].forEach(j=>{if(x[2+j]){const b=h("i","k"+(j+1));b.style.width=x[2+j]/tot*100+"%";m.append(b)}});
   sh.append(h("div","row",h("span",null,rk[i]),h("span","nm",x[0]),m,h("span","sc",f(x[1])+(x[5]?"*":"")),h("span","r gp",""+tot)))});
  if(!n)sh.append(h("p","lead","No referee matches that name. Check the spelling or try a last name."))};
 const i=h("input","find");i.type="search";i.placeholder="Find a referee";i.setAttribute("aria-label","Find a referee");i.value=q;i.oninput=()=>{q=i.value;fill()};fill();
 o.append(h("h2",null,"Every referee, "+S),h("p","lead","A 5.00 has been crew chief in every game. A 1.00 has been umpire in every game."),i,h("div","key",ROLE.map((k,j)=>h("span",null,h("i","k"+(j+1)),k))),sh)}

function how(o){o.append(h("div","how",h("h2",null,"How RefScore works"),
 h("p","lead","RefScore was created by Tom Haberstroh. It uses the jobs the NBA gives its own referees, not anyone’s opinion of their calls."),
 h("h3",null,"Every game has three jobs"),h("p",null,"The NBA assigns one referee to each role. Each role is worth points."),
 h("div","pts",h("b",null,"5"),h("span",null,"Crew chief, who leads the crew"),h("b",null,"3"),h("span",null,"Referee, the second in command"),h("b",null,"1"),h("span",null,"Umpire, the third official")),
 h("h3",null,"A referee’s score"),h("p",null,"Add up a referee’s points and divide by games worked. In 2022-23, Brian Forte was crew chief 11 times and referee 53 times. That is 214 points in 64 games, or 3.34."),
 h("h3",null,"A game’s score"),h("p",null,"Average the scores of the three referees working it. An average crew is 3.00."),
 h("h3",null,"A team’s score"),h("p",null,"Average the game scores for every game the team has played."),
 h("h3",null,"Good to know"),h("p",null,"Only regular-season games count. Scores update all season, so a past game’s score can shift as its referees work more games."),
 h("p",null,"A * means the referee has worked fewer than 10 games this season, so last season’s score is used."),
 h("p",null,"A high score means the NBA gives those referees bigger roles. It doesn’t mean a team gets better or worse calls.")))}

function draw(){const nav=$("nav"),o=$("out");nav.replaceChildren();o.replaceChildren();
 ["Games","Teams","Refs","How it works"].forEach(t=>{const b=btn(t,()=>{tab=t;go()});b.setAttribute("aria-pressed",t===tab);nav.append(b)});
 const sel=h("select");sel.setAttribute("aria-label","Season");KEYS.forEach(k=>{const p=h("option",null,k);p.value=k;p.selected=k===S;sel.append(p)});
 sel.onchange=()=>{S=sel.value;open=null;day=lastDay();go()};nav.append(h("label",null,h("span",null,"Season"),sel));
 ({Games:games,Teams:teams,Refs:refs,"How it works":how})[tab](o);
 const star=tab!=="How it works"&&Object.values(cur().refs).some(x=>x[5]);
 $("foot").replaceChildren(...[star?h("p",null,"* Fewer than 10 games this season, so last season’s score is used."):null,h("p",null,"RefScore by Tom Haberstroh. Referee assignments from NBA.com. Upcoming schedule from ESPN."),h("p",null,"Last updated "+D.built+".")].filter(Boolean))}
day=lastDay();readHash();draw();
</script></body></html>"""


def ps(script):
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True)


def task_script(python):
    q = lambda x: "'" + str(x).replace("'", "''") + "'"
    times = ", ".join(f"(New-ScheduledTaskTrigger -Daily -At {q(t)})" for t in AUTO_TIMES)
    args = f'"{Path(__file__).resolve()}" --auto'
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$a = New-ScheduledTaskAction -Execute {q(python)} -Argument {q(args)} -WorkingDirectory {q(HERE)}\n"
        f"$t = @({times})\n"
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)\n"
        f"Register-ScheduledTask -TaskName {q(TASK)} -Action $a -Trigger $t -Settings $s "
        "-Description 'Updates the RefScore tracker page' -Force | Out-Null\n"
        f"Start-ScheduledTask -TaskName {q(TASK)}\n")


def pythons():
    """Ways to start Python without a window, best first (Microsoft Store Python
    can only be started through its shortcuts in WindowsApps)."""
    here, apps = Path(sys.executable), Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps"
    seen = []
    for c in (here.with_name("pythonw.exe"), apps / "pythonw.exe", here, apps / "python.exe"):
        if c in seen:
            continue
        seen.append(c)
        try:
            if subprocess.run([str(c), "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"],
                              capture_output=True, timeout=30).returncode == 0:
                yield c
        except (OSError, subprocess.TimeoutExpired):
            pass


def setup_auto():
    if os.name != "nt":
        print("Automatic updates can only be set up on Windows.")
        return 1
    print("Setting up automatic updates and testing them. This can take a minute or two...")
    DATA.mkdir(exist_ok=True)
    problem = "no usable Python was found"
    for py in pythons():
        LOG.unlink(missing_ok=True)
        r = ps(task_script(py))
        if r.returncode:
            problem = (r.stderr or r.stdout).strip()
            continue
        for _ in range(240):            # the task writes FINISHED in its log when done
            time.sleep(1)
            text = LOG.read_text(encoding="utf-8", errors="replace") if LOG.exists() else ""
            if "FINISHED OK" in text:
                print(f"\nAUTOMATIC UPDATES ARE ON. The test run worked.\nIt will update every day at {', '.join(AUTO_TIMES)}.")
                print("If the computer is off or asleep then, it catches up when you're back on.")
                print("Keep this folder where it is. If you move it, set this up again.")
                return 0
            if "FINISHED WITH" in text:
                print("\nThe schedule works, but the test update had a problem:\n" + text[-1500:])
                return 1
            if not text and _ > 45:
                break
        problem = f"Windows did not start the update with {py}"
    ps(f"Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false")
    print(f"\nCOULD NOT TURN ON AUTOMATIC UPDATES: {problem}\nNothing was left running. Send Claude this message.")
    return 1


def stop_auto():
    r = ps(f"Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false")
    print("Automatic updates are off." if r.returncode == 0 else "Automatic updates were not on.")
    return 0


def auto_run():
    """What the schedule runs: a normal update, with messages saved to a log."""
    DATA.mkdir(exist_ok=True)
    with open(LOG, "w", encoding="utf-8", buffering=1) as log:
        sys.stdout = sys.stderr = log
        print(f"Started {datetime.now():%b %d, %Y %I:%M %p}")
        try:
            code = run()
        except Exception:
            import traceback
            traceback.print_exc()
            code = 1
        print("FINISHED OK" if code == 0 else "FINISHED WITH PROBLEMS")
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    return code


def main():
    ap = argparse.ArgumentParser(description="RefScore tracker")
    ap.add_argument("--season", type=int, help="start year, e.g. 2022 for 2022-23")
    ap.add_argument("--check", action="store_true", help="verify against Tom's article")
    ap.add_argument("--setup-auto", action="store_true", help="update every day by itself (Windows)")
    ap.add_argument("--stop-auto", action="store_true", help="turn automatic updates off")
    ap.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.check:
        return 0 if check() else 1
    if a.setup_auto:
        return setup_auto()
    if a.stop_auto:
        return stop_auto()
    if a.auto:
        return auto_run()
    return run(a.season)


def run(season=None):
    t = today_et()
    cur = t.year - (t.month < 10)
    failed = []
    if not season and not (DATA / f"{cur - 1}.json").exists():
        _, failed = update(cur - 1)     # last season, for the early-season rule
    days, f = update(season or cur)
    failed += f
    earlier = not failed and (DATA / f"{cur - 1}.json").exists()    # preseason: keep last season up
    if not any(days.values()) and not earlier:
        print("No games downloaded, so the page was not rebuilt.")
        return 1
    build()
    if failed:
        print(f"WARNING: {len(failed)} day(s) missing, scores are incomplete. Run again to retry.")
    return 1 if failed else 0


if __name__ == "__main__":
    by_hand = len(sys.argv) == 1 and sys.stdin is not None and sys.stdin.isatty()
    try:
        code = main()
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1
    if by_hand:             # double-clicked: show the page and keep the window open
        if PAGE.exists():
            import webbrowser
            webbrowser.open(PAGE.as_uri())
        try:
            while True:
                word = input("\nDone. Type one of these and press Enter, or just press Enter to close:"
                             "\n  auto    update by itself every day"
                             "\n  stop    turn automatic updates off"
                             "\n  check   test against Tom's article\n> ").strip().lower()
                if not word:
                    break
                {"auto": setup_auto, "stop": stop_auto, "check": check}.get(
                    word, lambda: print("I don't know that one."))()
        except EOFError:
            pass
    sys.exit(code)
