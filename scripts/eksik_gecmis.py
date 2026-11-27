"""Arşivdeki geçmiş maçlar için FotMob'dan maç öncesi eksik oyuncuları toplar (ölçüm için, bir kez/aralıklarla).

Çıktı: data/baglam/tarihsel_eksikler.json  {mac_id: {fotmob_id, ev: {...}, dep: {...}}}
Her taraf: eksik sayısı, eksiklerin piyasa değeri toplamı, ilk 11 piyasa değeri, eksiklerin ilk 11'e oranı.
Ağ hatasında maç atlanır; tekrar çalıştırınca eksik kalanlar tamamlanır.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baglam  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ARSIV = ROOT / "data" / "arsiv" / "maclar.jsonl"
OUT = ROOT / "data" / "baglam" / "tarihsel_eksikler.json"
MATCH = "https://www.fotmob.com/api/data/matchDetails"


def side_summary(t: dict) -> dict:
    un = t.get("unavailable") or []
    starters = t.get("starters") or []
    mv_un = sum(u.get("marketValue") or 0 for u in un)
    mv_st = t.get("totalStarterMarketValue") or sum(p.get("marketValue") or 0 for p in starters)
    return {
        "eksik": len(un),
        "sakat": sum(1 for u in un if (u.get("unavailability") or {}).get("type") == "injury"),
        "cezali": sum(1 for u in un if (u.get("unavailability") or {}).get("type") != "injury"),
        "eksik_deger": mv_un,
        "ilk11_deger": mv_st,
        "eksik_oran": round(mv_un / (mv_st + mv_un), 4) if (mv_st + mv_un) else None,
    }


def main() -> None:
    now = datetime.now().astimezone()
    out = baglam._read(OUT, {})
    tmap = baglam._read(baglam.TEAM_MAP, {})
    fixtures: dict[int, list] = {}
    rows = [json.loads(l) for l in ARSIV.open(encoding="utf-8")]
    rows = [r for r in rows if r.get("sonuc") and r["mac_id"] not in out]
    print(f"[eksik] {len(rows)} maç işlenecek")
    done = miss = 0
    for r in rows:
        tid = baglam.fotmob_team_id(r["ev_sahibi"], tmap, now)
        if not tid:
            miss += 1
            continue
        if tid not in fixtures:
            team = baglam._get(baglam.FOTMOB_TEAM, {"id": tid, "ccode3": "TUR"}) or {}
            fixtures[tid] = (((team.get("fixtures") or {}).get("allFixtures") or {}).get("fixtures") or [])
            time.sleep(0.4)
        ko = baglam._parse(r["baslama_utc"])
        best = None
        for f in fixtures[tid]:
            t = (f.get("status") or {}).get("utcTime")
            if not t or abs(baglam._parse(t) - ko) > timedelta(hours=30):
                continue
            opp = (f.get("away") or {}).get("name", "")
            score = baglam.similarity(r["deplasman"], opp)
            if score >= 0.55 and (not best or score > best[0]):
                best = (score, f["id"])
        if not best:
            miss += 1
            continue
        md = baglam._get(MATCH, {"matchId": best[1]})
        time.sleep(0.4)
        lu = ((md or {}).get("content") or {}).get("lineup") or {}
        if not lu.get("homeTeam"):
            miss += 1
            continue
        out[r["mac_id"]] = {"fotmob_id": best[1], "ev": side_summary(lu["homeTeam"]), "dep": side_summary(lu["awayTeam"])}
        done += 1
        if done % 25 == 0:
            baglam._write(OUT, out)
            print(f"[eksik] {done} tamam, {miss} bulunamadı")
    baglam._write(OUT, out)
    baglam._write(baglam.TEAM_MAP, tmap)
    print(f"[eksik] bitti: {done} yeni, {miss} bulunamadı, toplam {len(out)}")


if __name__ == "__main__":
    main()
