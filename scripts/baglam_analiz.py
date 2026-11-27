"""Bağlam etkenlerinin piyasa olasılığına KATKISINI ölçer (yapay zeka yok, saf istatistik).

Veri: data/tarihsel_ham/Matches.csv (2000-2026, maç öncesi ortalama oranlar; 2018/19'dan itibaren kullanılır).
Her maç için o tarihteki puan durumu yalnız önceki sonuçlardan hesaplanır (geleceği görmeden).

Üç model, aynı çok sınıflı lojistik çerçevede:
  P  piyasa:        skor_k = log p_k
  K  kalibrasyon:   skor_k = a·log p_k + b_k                (piyasanın sistematik hatası)
  B  bağlam:        K + w_k·x                               (puan durumu, motivasyon, dinlenme)
Eğitim 2018/19–2022/23, test 2023/24 ve sonrası. Bağlamın katkısı = B'nin K'ya göre test log kaybı farkı.
Çıktı: data/rapor/BAGLAM_ANALIZ.md + data/rapor/baglam_katsayilar.json
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baglam  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "tarihsel_ham" / "Matches.csv"
OUT_MD = ROOT / "data" / "rapor" / "BAGLAM_ANALIZ.md"
OUT_JSON = ROOT / "data" / "rapor" / "baglam_katsayilar.json"

LEAGUES = {"E0": "Premier Lig", "SP1": "La Liga", "I1": "Serie A", "D1": "Bundesliga", "F1": "Ligue 1",
           "T1": "Süper Lig", "E1": "Championship", "SP2": "İspanya 2. Lig"}
# Yaklaşık bölgeler (sezona göre küçük farklar olabilir): küme = son R sıra, "avrupa/yükselme" = ilk E sıra.
ZONES = {"E0": (3, 6), "SP1": (3, 6), "I1": (3, 6), "D1": (3, 6), "F1": (3, 5), "T1": (3, 4), "E1": (3, 6), "SP2": (4, 6)}
START = "2018-07-01"
TEST_FROM = "2023-07-01"
MIN_PLAYED = 8          # sezonun ilk haftalarında puan durumu anlamsız; etiketler bu maçtan sonra
FEATURES = ["ev_kume", "dep_kume", "ev_hedefsiz", "dep_hedefsiz", "ev_kume_x_dep_hedefsiz", "dep_kume_x_ev_hedefsiz",
            "ev_sampiyonluk", "dep_sampiyonluk", "dinlenme_farki", "ev_kisa_dinlenme", "dep_kisa_dinlenme"]


def season_of(d: str) -> str:
    y, m = int(d[:4]), int(d[5:7])
    return f"{y}-{y + 1}" if m >= 7 else f"{y - 1}-{y}"


def load() -> list[dict]:
    rows = []
    with SRC.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["Division"] not in LEAGUES or r["MatchDate"] < START:
                continue
            try:
                oh, od, oa = float(r["OddHome"]), float(r["OddDraw"]), float(r["OddAway"])
                hg, ag = int(float(r["FTHome"])), int(float(r["FTAway"]))
            except (ValueError, TypeError):
                continue
            if min(oh, od, oa) <= 1.0:
                continue
            inv = [1 / oh, 1 / od, 1 / oa]
            s = sum(inv)
            rows.append({"lig": r["Division"], "tarih": r["MatchDate"], "ev": r["HomeTeam"], "dep": r["AwayTeam"],
                         "p": [x / s for x in inv], "sonuc": 0 if hg > ag else (1 if hg == ag else 2), "hg": hg, "ag": ag})
    rows.sort(key=lambda r: (r["tarih"], r["lig"]))
    return rows


def add_context(rows: list[dict]) -> None:
    """Her maça, maçtan ÖNCEKİ puan durumundan ve dinlenme süresinden özellikler ekler."""
    pts = defaultdict(lambda: defaultdict(int))       # (lig, sezon) -> takım -> puan
    played = defaultdict(lambda: defaultdict(int))
    last = {}                                          # takım -> son maç tarihi (lig maçı)
    teams_in = defaultdict(set)
    for r in rows:  # takım sayısını önceden bil (toplam maç sayısı için)
        teams_in[(r["lig"], season_of(r["tarih"]))] |= {r["ev"], r["dep"]}
    for r in rows:
        key = (r["lig"], season_of(r["tarih"]))
        teams = teams_in[key]
        rel, eur = ZONES[r["lig"]]
        table = sorted(teams, key=lambda t: (-pts[key][t], t))
        rows_t = [{"takim": t, "sira": i + 1, "puan": pts[key][t], "oynanan": played[key][t],
                   "bolge": "kume" if i >= len(teams) - rel else ("avrupa" if i < eur else None)}
                  for i, t in enumerate(table)]
        x = dict.fromkeys(FEATURES, 0.0)
        ok = min(played[key][r["ev"]], played[key][r["dep"]]) >= MIN_PLAYED
        if ok:
            fh = baglam.standing_facts(rows_t, r["ev"]) or {}
            fa = baglam.standing_facts(rows_t, r["dep"]) or {}
            x["ev_kume"] = float(bool(fh.get("kume_baskisi")))
            x["dep_kume"] = float(bool(fa.get("kume_baskisi")))
            x["ev_hedefsiz"] = float(bool(fh.get("hedefi_kalmadi")))
            x["dep_hedefsiz"] = float(bool(fa.get("hedefi_kalmadi")))
            x["ev_kume_x_dep_hedefsiz"] = x["ev_kume"] * x["dep_hedefsiz"]
            x["dep_kume_x_ev_hedefsiz"] = x["dep_kume"] * x["ev_hedefsiz"]
            x["ev_sampiyonluk"] = float(bool(fh.get("sampiyonluk_yarisi")))
            x["dep_sampiyonluk"] = float(bool(fa.get("sampiyonluk_yarisi")))
        d = date.fromisoformat(r["tarih"])
        rh = (d - last[r["ev"]]).days if r["ev"] in last else None
        ra = (d - last[r["dep"]]).days if r["dep"] in last else None
        if rh is not None and ra is not None and rh <= 14 and ra <= 14:
            x["dinlenme_farki"] = max(-5, min(5, rh - ra)) / 5
            x["ev_kisa_dinlenme"] = float(rh <= 3)
            x["dep_kisa_dinlenme"] = float(ra <= 3)
        r["x"] = x
        r["etiket_ok"] = ok
        # sonucu işle
        hg, ag = r["hg"], r["ag"]
        pts[key][r["ev"]] += 3 if hg > ag else (1 if hg == ag else 0)
        pts[key][r["dep"]] += 3 if ag > hg else (1 if hg == ag else 0)
        played[key][r["ev"]] += 1
        played[key][r["dep"]] += 1
        last[r["ev"]] = last[r["dep"]] = d


def fit(logp, X, y, use_cal: bool, use_ctx: bool, l2=1.0, iters=3000, lr=0.5):
    """Çok sınıflı lojistik: skor = a·logp + b + X·W  (b ve W için deplasman sınıfı referans)."""
    n, k = X.shape
    a = np.array(1.0)
    b = np.zeros(3)
    W = np.zeros((k, 3))
    Y = np.eye(3)[y]
    for _ in range(iters):
        s = (a * logp if use_cal else logp) + b + (X @ W if use_ctx else 0)
        s -= s.max(axis=1, keepdims=True)
        P = np.exp(s)
        P /= P.sum(axis=1, keepdims=True)
        G = (P - Y) / n
        if use_cal:
            a -= lr * (G * logp).sum()
            gb = G.sum(axis=0)
            gb[2] = 0
            b -= lr * gb
        if use_ctx:
            gW = X.T @ G + l2 * W / n
            gW[:, 2] = 0
            W -= lr * gW
    return a, b, W


def predict(logp, X, a, b, W, use_cal, use_ctx):
    s = (a * logp if use_cal else logp) + b + (X @ W if use_ctx else 0)
    s -= s.max(axis=1, keepdims=True)
    P = np.exp(s)
    return P / P.sum(axis=1, keepdims=True)


def logloss(P, y):
    return float(-np.mean(np.log(np.clip(P[np.arange(len(y)), y], 1e-12, 1))))


def brier(P, y):
    return float(np.mean(np.sum((P - np.eye(3)[y]) ** 2, axis=1)))


def group_effect(rows, cond, outcome_of):
    """Etiketli grupta gerçekleşen - piyasanın beklediği (yüzde puan), test ve eğitim ayrı."""
    out = {}
    for name, part in (("egitim", [r for r in rows if r["tarih"] < TEST_FROM]), ("test", [r for r in rows if r["tarih"] >= TEST_FROM])):
        g = [r for r in part if cond(r)]
        if not g:
            out[name] = None
            continue
        k = [outcome_of(r) for r in g]
        exp = sum(r["p"][k_] for r, k_ in zip(g, k)) / len(g)
        act = sum(r["sonuc"] == k_ for r, k_ in zip(g, k)) / len(g)
        out[name] = {"n": len(g), "beklenen": round(exp, 4), "gerceklesen": round(act, 4), "fark": round(act - exp, 4)}
    return out


def main() -> None:
    rows = load()
    add_context(rows)
    tr = [r for r in rows if r["tarih"] < TEST_FROM]
    te = [r for r in rows if r["tarih"] >= TEST_FROM]
    arr = lambda rs: (np.log(np.array([r["p"] for r in rs])), np.array([[r["x"][f] for f in FEATURES] for r in rs]),
                      np.array([r["sonuc"] for r in rs]))
    Ltr, Xtr, ytr = arr(tr)
    Lte, Xte, yte = arr(te)

    res = {}
    z = np.zeros((len(FEATURES), 3))
    res["P"] = predict(Lte, Xte, 1.0, np.zeros(3), z, False, False)
    aK, bK, _ = fit(Ltr, Xtr, ytr, True, False)
    res["K"] = predict(Lte, Xte, aK, bK, z, True, False)
    aB, bB, WB = fit(Ltr, Xtr, ytr, True, True)
    res["B"] = predict(Lte, Xte, aB, bB, WB, True, True)
    scores = {m: {"log_kayip": round(logloss(P, yte), 5), "brier": round(brier(P, yte), 5)} for m, P in res.items()}

    # Etken başına doğrudan etki (piyasa beklentisine göre), yorumlanabilir tablo
    fav = lambda r: 0 if r["p"][0] >= r["p"][2] else 2
    effects = {
        "Ev sahibi küme baskısında → ev kazanır": group_effect(rows, lambda r: r["x"]["ev_kume"] and not r["x"]["dep_kume"], lambda r: 0),
        "Deplasman küme baskısında → deplasman kazanır": group_effect(rows, lambda r: r["x"]["dep_kume"] and not r["x"]["ev_kume"], lambda r: 2),
        "Hedefsiz favori, rakip küme baskısında → favori kazanır": group_effect(
            rows, lambda r: (fav(r) == 0 and r["x"]["ev_hedefsiz"] and r["x"]["dep_kume"]) or (fav(r) == 2 and r["x"]["dep_hedefsiz"] and r["x"]["ev_kume"]), fav),
        "Hedefsiz takım (her durum) → o takım kazanır": group_effect(
            rows, lambda r: r["x"]["ev_hedefsiz"] != r["x"]["dep_hedefsiz"], lambda r: 0 if r["x"]["ev_hedefsiz"] else 2),
        "Şampiyonluk yarışındaki takım → kazanır": group_effect(
            rows, lambda r: r["x"]["ev_sampiyonluk"] != r["x"]["dep_sampiyonluk"], lambda r: 0 if r["x"]["ev_sampiyonluk"] else 2),
        "Favori 3 gün veya daha az dinlendi, rakip daha fazla → favori kazanır": group_effect(
            rows, lambda r: (fav(r) == 0 and r["x"]["ev_kisa_dinlenme"] and not r["x"]["dep_kisa_dinlenme"])
            or (fav(r) == 2 and r["x"]["dep_kisa_dinlenme"] and not r["x"]["ev_kisa_dinlenme"]), fav),
        "İki takım küme baskısında → beraberlik": group_effect(rows, lambda r: r["x"]["ev_kume"] and r["x"]["dep_kume"], lambda r: 1),
    }
    coef = {"a": float(aB), "b": [float(v) for v in bB], "W": {f: [float(v) for v in WB[i]] for i, f in enumerate(FEATURES)},
            "kalibrasyon": {"a": float(aK), "b": [float(v) for v in bK]}}
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"skorlar": scores, "etkiler": effects, "katsayilar": coef,
                                    "egitim_mac": len(tr), "test_mac": len(te)}, ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# Bağlam etkenleri: piyasaya katkı analizi", "",
         f"Veri: {len(rows)} lig maçı (8 lig, {START[:4]}/{int(START[:4]) + 1}'den itibaren). Eğitim {len(tr)} maç "
         f"(2018/19–2022/23), test {len(te)} maç (2023/24 ve sonrası; model bu maçları hiç görmedi).", "",
         "## Model karşılaştırması (test, düşük daha iyi)", "", "| Model | Log kaybı | Brier |", "|---|---:|---:|"]
    names = {"P": "Piyasa (bugünkü yöntem)", "K": "Piyasa + kalibrasyon", "B": "Piyasa + kalibrasyon + bağlam"}
    for m in ("P", "K", "B"):
        L.append(f"| {names[m]} | {scores[m]['log_kayip']:.5f} | {scores[m]['brier']:.5f} |")
    L += ["", f"Bağlamın kalibrasyona ek katkısı (log kaybı): {scores['K']['log_kayip'] - scores['B']['log_kayip']:+.5f}", "",
          "## Etken başına etki (gerçekleşen − piyasanın beklediği)", "",
          "| Etken | Eğitim n | Eğitim fark | Test n | Test fark |", "|---|---:|---:|---:|---:|"]
    for name, e in effects.items():
        a_, b_ = e.get("egitim"), e.get("test")
        L.append(f"| {name} | {a_['n'] if a_ else 0} | {a_['fark'] * 100:+.1f} | {b_['n'] if b_ else 0} | {b_['fark'] * 100:+.1f} |"
                 if a_ and b_ else f"| {name} | - | - | - | - |")
    L += ["", "Not: Avrupa kupası maçları bu veride yok; dinlenme yalnız lig maçlarından hesaplandı. Eksik oyuncu etkisi "
          "ayrı ölçülüyor (FotMob, arşivimizdeki maçlar)."]
    OUT_MD.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
