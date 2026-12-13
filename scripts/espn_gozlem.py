#!/usr/bin/env python3
"""ESPN skor gözlemi: ESPN'in (resmi olmayan, ücretsiz) skor servisinden biten maçları çeker ve
The Odds API'den gelen skorlarla karşılaştırır. Sadece gözlem içindir:
- run_daily.py'ye ve tahmin/yayın dosyalarına dokunmaz;
- yalnızca data/raw/espn/ ve data/espn_gozlem.json dosyalarına yazar;
- ESPN cevap vermezse hata vermeden kayıt düşer.
Birkaç gün tutarlı çıkarsa skor kaynağı olarak devreye alınması değerlendirilecek."""
from __future__ import annotations

import difflib
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW_ESPN = DATA / "raw" / "espn"
RAW_SCORES = DATA / "raw" / "scores"
PREDICTIONS = DATA / "predictions"
REPORT = DATA / "espn_gozlem.json"

ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
ESPN_LEAGUES = {
    "soccer_turkey_super_league": "tur.1",
    "soccer_epl": "eng.1",
    "soccer_spain_la_liga": "esp.1",
    "soccer_italy_serie_a": "ita.1",
    "soccer_germany_bundesliga": "ger.1",
    "soccer_france_ligue_one": "fra.1",
    "soccer_uefa_champs_league": "uefa.champions",
    "soccer_uefa_nations_league": "uefa.nations",
    "soccer_uefa_euro_qualification": "uefa.euroq",
    "soccer_fifa_world_cup_qualifiers_europe": "fifa.worldq.uefa",
    "soccer_fifa_world_cup_qualifiers_south_america": "fifa.worldq.conmebol",
    "soccer_england_league1": "eng.3",
    "soccer_england_league2": "eng.4",
    "soccer_spain_segunda_division": "esp.2",
    "soccer_brazil_campeonato": "bra.1",
    "soccer_portugal_primeira_liga": "por.1",
    "soccer_netherlands_eredivisie": "ned.1",
    "soccer_saudi_arabia_pro_league": "ksa.1",
}
DAYS_BACK = 3                     # The Odds API de en fazla 3 gün geriye skor verir
KICKOFF_TOLERANCE = timedelta(minutes=20)
MIN_NAME_SIMILARITY = 0.45

NOW = datetime.now(timezone.utc)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}", flush=True)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fold(name: str) -> str:
    """Takım adını karşılaştırma için sadeleştirir (aksan, kulüp kısaltmaları, noktalama)."""
    s = unicodedata.normalize("NFKD", name.replace("ı", "i").replace("İ", "I")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    drop = {"fc", "sk", "fk", "ac", "as", "sc", "cf", "afc", "ssc", "us", "rc", "club", "de", "calcio", "the"}
    return " ".join(w for w in s.split() if w not in drop)


def similarity(a: str, b: str) -> float:
    fa, fb = fold(a), fold(b)
    if fa and fb and (fa in fb or fb in fa):
        return 1.0
    return difflib.SequenceMatcher(None, fa, fb).ratio()


def fetch_espn(slug: str, day: str) -> list[dict] | None:
    """O günün (ESPN takvimi) biten maçları; servis iki denemede de cevap vermezse None."""
    events = None
    for attempt in range(2):
        try:
            resp = requests.get(ESPN_URL.format(slug=slug), params={"dates": day.replace("-", "")}, timeout=20)
            if resp.status_code == 200:
                events = resp.json().get("events") or []
                break
            log(f"ESPN {slug} {day}: HTTP {resp.status_code} (deneme {attempt + 1})")
        except (requests.RequestException, ValueError) as e:
            log(f"ESPN {slug} {day}: {type(e).__name__} (deneme {attempt + 1})")
    if events is None:
        return None
    games = []
    for ev in events:
        comp = (ev.get("competitions") or [{}])[0]
        status = (ev.get("status") or {}).get("type") or {}
        teams = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if not status.get("completed") or "home" not in teams or "away" not in teams:
            continue
        try:
            games.append({
                "espn_id": ev["id"], "baslama_utc": ev["date"], "durum": status.get("name"),
                "ev_sahibi": teams["home"]["team"]["displayName"], "deplasman": teams["away"]["team"]["displayName"],
                "ev_gol": int(teams["home"]["score"]), "dep_gol": int(teams["away"]["score"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return games


def odds_api_finals() -> dict[str, dict]:
    """The Odds API arşivindeki biten maçlar: mac_id -> skor (run_daily.load_finished_matches ile aynı kural)."""
    finals = {}
    for f in sorted(RAW_SCORES.glob("*/*.json")):
        for ev in (read_json(f, {}) or {}).get("response") or []:
            if not ev.get("completed") or not ev.get("scores"):
                continue
            goals = {s.get("name"): s.get("score") for s in ev["scores"]}
            try:
                finals[ev["id"]] = (int(goals[ev["home_team"]]), int(goals[ev["away_team"]]))
            except (KeyError, TypeError, ValueError):
                continue
    return finals


def match(pred: dict, games: list[dict]) -> tuple[dict | None, float]:
    """Tahmin edilen maçın ESPN karşılığı: başlama saati yakın olanlar arasında isim benzerliği en yüksek."""
    start = parse_time(pred["baslama_utc"])
    best, best_score = None, 0.0
    for g in games:
        if abs(parse_time(g["baslama_utc"]) - start) > KICKOFF_TOLERANCE:
            continue
        score = (similarity(pred["ev_sahibi"], g["ev_sahibi"]) + similarity(pred["deplasman"], g["deplasman"])) / 2
        if score > best_score:
            best, best_score = g, score
    return (best, best_score) if best_score >= MIN_NAME_SIMILARITY else (None, best_score)


def main() -> int:
    days = [(NOW.date() - timedelta(days=i)).isoformat() for i in range(DAYS_BACK, -1, -1)]
    espn: dict[str, list[dict]] = {}
    unreachable = []
    for league, slug in ESPN_LEAGUES.items():
        games = []
        for day in days:
            got = fetch_espn(slug, day)
            if got is None:
                unreachable.append(f"{slug} {day}")
                continue
            games += got
        espn[league] = games
        write_json(RAW_ESPN / NOW.date().isoformat() / f"{league}.json", games)

    finals = odds_api_finals()
    oldest = NOW - timedelta(days=DAYS_BACK)
    rows = []
    for f in sorted(PREDICTIONS.glob("*.json")):
        for p in read_json(f, []) or []:
            start = parse_time(p["baslama_utc"])
            if not (oldest <= start <= NOW - timedelta(hours=2.5)) or p["lig"] not in espn:
                continue
            g, sim = match(p, espn[p["lig"]])
            o = finals.get(p["mac_id"])
            row = {"mac_id": p["mac_id"], "mac": f"{p['ev_sahibi']} - {p['deplasman']}", "baslama_utc": p["baslama_utc"],
                   "odds_api": f"{o[0]}-{o[1]}" if o else None,
                   "espn": f"{g['ev_gol']}-{g['dep_gol']}" if g else None,
                   "espn_mac": f"{g['ev_sahibi']} - {g['deplasman']}" if g else None, "benzerlik": round(sim, 2)}
            row["durum"] = ("uyumlu" if row["odds_api"] == row["espn"] else "UYUSMAZ") if o and g else \
                ("sadece_espn" if g else ("espn_bulamadi" if o else "ikisinde_de_yok"))
            rows.append(row)

    counts = {k: sum(r["durum"] == k for r in rows) for k in
              ("uyumlu", "UYUSMAZ", "sadece_espn", "espn_bulamadi", "ikisinde_de_yok")}
    history = (read_json(REPORT, {}) or {}).get("gecmis", [])
    history = [h for h in history if h.get("tarih") != NOW.date().isoformat()]
    history.append({"tarih": NOW.date().isoformat(), **counts, "erisilemeyen": len(unreachable)})
    write_json(REPORT, {"guncelleme_utc": NOW.isoformat(timespec="seconds"), "ozet": counts,
                        "erisilemeyen": unreachable, "maclar": rows, "gecmis": history[-60:]})

    log(f"ESPN gözlem: {counts}, erişilemeyen {len(unreachable)}")
    for r in rows:
        if r["durum"] != "uyumlu":
            log(f"  {r['durum']}: {r['mac']} | odds_api={r['odds_api']} espn={r['espn']} ({r['espn_mac']}, {r['benzerlik']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
