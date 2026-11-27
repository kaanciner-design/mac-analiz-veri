"""Kendi modelimiz: FotMob xG verisinden, piyasadan BAĞIMSIZ maç olasılığı (Poisson).

Her takım için maçtan ÖNCEKİ son resmi maçlarının (hazırlık maçı hariç) üretilen/yenen xG'si üstel ağırlıkla
ortalanır, lig ortalamasına göre hücum/savunma gücüne çevrilir; ev/deplasman gol beklentisi Poisson'a girer.
Az maçı olan takımın gücü ortalamaya doğru çekilir.

Kullanım:
  python3 scripts/xg_model.py topla      arşivdeki maçların takımları için FotMob maç özetlerini toplar (önbellekli)
  python3 scripts/xg_model.py test       arşivdeki maçlarda model / piyasa / birleşim karşılaştırması
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baglam  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ARSIV = ROOT / "data" / "arsiv" / "maclar.jsonl"
MATCHES = ROOT / "data" / "baglam" / "fotmob_maclar.json"   # {mac_id: özet} (bitmiş maçlar değişmez)
TEAMLIST = ROOT / "data" / "baglam" / "fotmob_takim_maclari.json"  # {takim_id: {alindi, maclar: [id...]}}
MATCH_URL = "https://www.fotmob.com/api/data/matchDetails"
OUT_MD = ROOT / "data" / "rapor" / "XG_MODEL.md"

HALF_LIFE = 6        # maç; yakın maçlar daha ağır
MAX_GAMES = 12
PRIOR_GAMES = 4      # gücü lig ortalamasına çeken sanal maç sayısı
MIN_GAMES = 4        # bundan az maçı olan takıma model olasılığı verilmez
HOME_ADV = 1.12      # ev sahibi gol çarpanı (xG ortalamalarından ayrıca da öğrenilebilir)
SKIP_TOURN = ("friendl",)


def _p(ts: str) -> datetime:
    return baglam._parse(ts)


def match_summary(mid: int) -> dict | None:
    d = baglam._get(MATCH_URL, {"matchId": mid})
    if not d:
        return None
    g = d.get("general") or {}
    h = d.get("header") or {}
    teams = h.get("teams") or []
    if len(teams) != 2 or not (h.get("status") or {}).get("finished"):
        return None
    xg = [None, None]
    periods = (((d.get("content") or {}).get("stats") or {}).get("Periods") or {})
    for grp in ((periods.get("All") or {}).get("stats") or []):
        for st in (grp or {}).get("stats") or []:
            if st.get("key") == "expected_goals":
                try:
                    xg = [float(st["stats"][0]), float(st["stats"][1])]
                except (TypeError, ValueError, KeyError, IndexError):
                    pass
    return {"utc": (g.get("matchTimeUTCDate") or (h.get("status") or {}).get("utcTime")),
            "ev": int(teams[0]["id"]), "dep": int(teams[1]["id"]),
            "ev_gol": teams[0].get("score"), "dep_gol": teams[1].get("score"),
            "ev_xg": xg[0], "dep_xg": xg[1], "turnuva": (g.get("leagueName") or "")}


def team_match_ids(tid: int, cache: dict, now: datetime) -> list[int]:
    c = cache.get(str(tid))
    if c and now - _p(c["alindi"]) < timedelta(hours=12):
        return c["maclar"]
    team = baglam._get(baglam.FOTMOB_TEAM, {"id": tid, "ccode3": "TUR"}) or {}
    ids = []
    for f in (((team.get("fixtures") or {}).get("allFixtures") or {}).get("fixtures") or []):
        st = f.get("status") or {}
        tn = ((f.get("tournament") or {}).get("name") or "").lower()
        if st.get("finished") and not any(s in tn for s in SKIP_TOURN):
            ids.append(int(f["id"]))
    cache[str(tid)] = {"alindi": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "maclar": ids}
    time.sleep(0.4)
    return ids


def collect(team_ids: set[int], now: datetime) -> dict:
    matches = baglam._read(MATCHES, {})
    tlist = baglam._read(TEAMLIST, {})
    todo = set()
    for tid in team_ids:
        todo |= {m for m in team_match_ids(tid, tlist, now) if str(m) not in matches}
    baglam._write(TEAMLIST, tlist)
    print(f"[xg] {len(team_ids)} takım, {len(todo)} yeni maç özeti çekilecek", flush=True)
    for i, mid in enumerate(sorted(todo), 1):
        try:
            s = match_summary(mid)
        except Exception as e:  # tek maçın bozuk verisi toplamayı durdurmasın
            print(f"[xg] {mid} atlandı: {type(e).__name__}", flush=True)
            s = None
        if s:
            matches[str(mid)] = s
        time.sleep(0.35)
        if i % 100 == 0:
            baglam._write(MATCHES, matches)
            print(f"[xg] {i}/{len(todo)}", flush=True)
    baglam._write(MATCHES, matches)
    baglam._write(TEAMLIST, tlist)
    return matches


def team_strength(tid: int, before: datetime, matches: dict) -> dict | None:
    games = []
    for m in matches.values():
        if m.get("ev_xg") is None or not m.get("utc"):
            continue
        t = _p(m["utc"])
        if t >= before - timedelta(hours=2):
            continue
        if m["ev"] == tid:
            games.append((t, m["ev_xg"], m["dep_xg"], True))
        elif m["dep"] == tid:
            games.append((t, m["dep_xg"], m["ev_xg"], False))
    games.sort(reverse=True)
    games = games[:MAX_GAMES]
    if len(games) < MIN_GAMES:
        return None
    wsum = xf = xa = 0.0
    for i, (_, f, a, home) in enumerate(games):
        w = 0.5 ** (i / HALF_LIFE)
        # ev/deplasman etkisini ayıkla: evde üretilen xG biraz şişkin, deplasmanda biraz düşük
        f_adj = f / (HOME_ADV if home else 1 / HOME_ADV) ** 0.5
        a_adj = a / (1 / HOME_ADV if home else HOME_ADV) ** 0.5
        xf += w * f_adj
        xa += w * a_adj
        wsum += w
    return {"xgf": xf / wsum, "xga": xa / wsum, "n": len(games), "w": wsum}


def poisson_probs(lh: float, la: float, maxg: int = 10) -> list[float]:
    ph = [math.exp(-lh) * lh ** k / math.factorial(k) for k in range(maxg + 1)]
    pa = [math.exp(-la) * la ** k / math.factorial(k) for k in range(maxg + 1)]
    p1 = sum(ph[i] * pa[j] for i in range(maxg + 1) for j in range(maxg + 1) if i > j)
    px = sum(ph[i] * pa[i] for i in range(maxg + 1))
    p2 = max(0.0, 1 - p1 - px)
    t = p1 + px + p2
    return [p1 / t, px / t, p2 / t]


def model_probs(home_id: int, away_id: int, kickoff: datetime, matches: dict, base: float = 1.35) -> dict | None:
    sh = team_strength(home_id, kickoff, matches)
    sa = team_strength(away_id, kickoff, matches)
    if not sh or not sa:
        return None
    k = PRIOR_GAMES

    def shrink(v, n):
        return (v * n + base * k) / (n + k)

    att_h, def_h = shrink(sh["xgf"], sh["n"]) / base, shrink(sh["xga"], sh["n"]) / base
    att_a, def_a = shrink(sa["xgf"], sa["n"]) / base, shrink(sa["xga"], sa["n"]) / base
    lh = base * att_h * def_a * HOME_ADV ** 0.5
    la = base * att_a * def_h / HOME_ADV ** 0.5
    p = poisson_probs(lh, la)
    return {"1": p[0], "X": p[1], "2": p[2], "ev_beklenen_gol": round(lh, 2), "dep_beklenen_gol": round(la, 2),
            "ev_xg_ort": round(sh["xgf"], 2), "ev_xga_ort": round(sh["xga"], 2),
            "dep_xg_ort": round(sa["xgf"], 2), "dep_xga_ort": round(sa["xga"], 2), "ev_mac": sh["n"], "dep_mac": sa["n"]}


def archive_rows():
    rows = []
    for line in ARSIV.open(encoding="utf-8"):
        r = json.loads(line)
        s = r.get("sonuc") or {}
        g = [x for x in r["goruntuler"] if x.get("maca_saat", 0) > 0 and x["ozet"].get("piyasa")]
        if s.get("sonuc") in ("1", "X", "2") and g:
            p = g[-1]["ozet"]["piyasa"]
            rows.append({**r, "P": [p["1"], p["X"], p["2"]], "y": "1X2".index(s["sonuc"])})
    return rows


def cmd_collect():
    now = datetime.now().astimezone()
    tmap = baglam._read(baglam.TEAM_MAP, {})
    ids = set()
    for r in archive_rows():
        for k in ("ev_sahibi", "deplasman"):
            t = baglam.fotmob_team_id(r[k], tmap, now)
            if t:
                ids.add(t)
    baglam._write(baglam.TEAM_MAP, tmap)
    collect(ids, now)


def cmd_test():
    import numpy as np
    now = datetime.now().astimezone()
    tmap = baglam._read(baglam.TEAM_MAP, {})
    matches = baglam._read(MATCHES, {})
    data = []
    for r in archive_rows():
        h = baglam.fotmob_team_id(r["ev_sahibi"], tmap, now)
        a = baglam.fotmob_team_id(r["deplasman"], tmap, now)
        if not h or not a:
            continue
        m = model_probs(h, a, _p(r["baslama_utc"]), matches)
        if m:
            data.append((r["P"], [m["1"], m["X"], m["2"]], r["y"]))
    n = len(data)
    P = np.array([d[0] for d in data]); M = np.array([d[1] for d in data]); y = np.array([d[2] for d in data])

    def ll(Q):
        return float(-np.mean(np.log(np.clip(Q[np.arange(len(y)), y], 1e-12, 1))))

    def acc(Q):
        return float(np.mean(Q.argmax(1) == y))

    # Birleşim: log-doğrusal karışım, ağırlık 5 katlı çapraz doğrulamayla seçilir
    def blend(w, idx):
        s = (1 - w) * np.log(P[idx]) + w * np.log(np.clip(M[idx], 1e-9, 1))
        e = np.exp(s - s.max(1, keepdims=True))
        return e / e.sum(1, keepdims=True)

    rs = np.random.RandomState(7).permutation(n)
    folds = np.array_split(rs, 5)
    ws = np.linspace(0, 1, 21)
    cv_b, cv_p, chosen = [], [], []
    for i in range(5):
        te = folds[i]; tr = np.concatenate([folds[j] for j in range(5) if j != i])
        w = ws[np.argmin([-np.mean(np.log(blend(w_, tr)[np.arange(len(tr)), y[tr]])) for w_ in ws])]
        chosen.append(float(w))
        Q = blend(w, te)
        cv_b.append(-np.mean(np.log(Q[np.arange(len(te)), y[te]])))
        cv_p.append(-np.mean(np.log(P[te][np.arange(len(te)), y[te]])))
    agree = (P.argmax(1) == M.argmax(1))
    L = ["# Kendi xG modelimiz: arşiv testi", "",
         f"Maç: {n} (iki takımın da en az {MIN_GAMES} önceki maçı olan arşiv maçları; model her maçta yalnız öncesini gördü)", "",
         "| Yöntem | Log kaybı (düşük iyi) | Kazananı bilme |", "|---|---:|---:|",
         f"| Piyasa | {ll(P):.4f} | %{acc(P) * 100:.1f} |",
         f"| Kendi xG modelimiz (piyasasız) | {ll(M):.4f} | %{acc(M) * 100:.1f} |",
         "", f"Çapraz doğrulamalı birleşim: piyasa {np.mean(cv_p):.4f} → piyasa+model {np.mean(cv_b):.4f} "
         f"(katlarda model ağırlığı {chosen})", "",
         f"Model ile piyasa aynı favoriyi seçti: {agree.sum()}/{n}. Aynı seçtiklerinde isabet %{np.mean(P.argmax(1)[agree] == y[agree]) * 100:.1f}, "
         f"ayrıştıklarında piyasa %{np.mean(P.argmax(1)[~agree] == y[~agree]) * 100:.1f} / model %{np.mean(M.argmax(1)[~agree] == y[~agree]) * 100:.1f}."]
    OUT_MD.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    {"topla": cmd_collect, "test": cmd_test}[sys.argv[1] if len(sys.argv) > 1 else "test"]()
