"""API-Football erişim testi: plan, güncel sezon erişimi ve ligimiz için veri türleri.

Elle çalıştırılır (api-football-test.yml). Hiçbir dosyayı değiştirmez; sadece özet yazar.
Yaklaşık 8 istek harcar (ücretsiz plan: günde 100).
"""
import os
import sys

import requests

KEY = os.environ.get("API_FOOTBALL_KEY", "").strip()
BASE = "https://v3.football.api-sports.io"

# API-Football lig kimlikleri
LEAGUES = {"Süper Lig": 203, "Premier Lig": 39}


def get(path: str, **params) -> dict:
    resp = requests.get(f"{BASE}/{path}", headers={"x-apisports-key": KEY}, params=params, timeout=30)
    body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    left = resp.headers.get("x-ratelimit-requests-remaining")
    errors = body.get("errors")
    print(f"- {path} {params}: HTTP {resp.status_code}, sonuç={body.get('results')}, "
          f"günlük kalan={left}, hata={errors or 'yok'}")
    return body


def main() -> int:
    if not KEY:
        print("API_FOOTBALL_KEY yok")
        return 1

    status = get("status").get("response") or {}
    if isinstance(status, dict):
        sub = status.get("subscription") or {}
        req = status.get("requests") or {}
        print(f"  plan={sub.get('plan')}, aktif={sub.get('active')}, bitiş={sub.get('end')}, "
              f"bugün={req.get('current')}/{req.get('limit_day')}")

    for name, lid in LEAGUES.items():
        print(f"\n== {name} ({lid})")
        league = get("leagues", id=lid, current="true").get("response") or []
        season = None
        if league:
            cur = (league[0].get("seasons") or [{}])[0]
            season = cur.get("year")
            cov = (cur.get("coverage") or {})
            print(f"  güncel sezon={season} ({cur.get('start')} → {cur.get('end')}), "
                  f"puan durumu={cov.get('standings')}, sakatlık={cov.get('injuries')}, "
                  f"istatistik={(cov.get('fixtures') or {}).get('statistics_fixtures')}")
        if not season:
            continue

        fixtures = get("fixtures", league=lid, season=season).get("response") or []
        done = [f for f in fixtures if (f.get("fixture") or {}).get("status", {}).get("short") in ("FT", "AET", "PEN")]
        print(f"  sezon maçı={len(fixtures)}, biten={len(done)}")
        if done:
            f = done[-1]
            print(f"  örnek: {f['teams']['home']['name']} {f['goals']['home']}-{f['goals']['away']} "
                  f"{f['teams']['away']['name']} ({f['fixture']['date'][:10]})")

        table = get("standings", league=lid, season=season).get("response") or []
        if table:
            rows = table[0]["league"]["standings"][0]
            print(f"  puan durumu: {len(rows)} takım, lider {rows[0]['team']['name']} {rows[0]['points']} puan, "
                  f"form={rows[0].get('form')}")

        if name == "Süper Lig":
            injuries = get("injuries", league=lid, season=season).get("response") or []
            print(f"  sakat/cezalı kaydı={len(injuries)}")
            if injuries:
                i = injuries[-1]
                print(f"  örnek: {i['team']['name']} – {i['player']['type']} ({i['player']['reason']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
