"""Analiz arşivi: bütün ham veriyi maç başına tek kayıtta birleştirir.

Ham dosyalardan (data/raw) her çalışmada baştan üretilir; ham veri kaybolmadığı sürece arşiv de kaybolmaz
ve hesaplama yöntemi değişirse geçmiş baştan, tutarlı şekilde yeniden çıkarılır. Kredi harcamaz, ağa çıkmaz.

Çıktılar:
  data/arsiv/maclar.jsonl  Maç başına bir satır: bütün oran anlık görüntüleri (şirket şirket ham fiyatlar),
                           yayınladığımız tahmin, sonuç. Eksiksiz kayıt budur.
  data/arsiv/maclar.csv    Excel/Numbers için düz tablo: maç başına bir satır, maçtan önceki son anlık görüntü.
"""
from __future__ import annotations

import csv
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
OUT = DATA / "arsiv"
OUTCOMES = ("1", "X", "2")
# Keskin (doğru fiyatlayan) kaynaklar ayrıca saklanır; ileride piyasa ortalamasıyla karşılaştırmak için.
SHARP = {"pinnacle": "pinnacle", "betfair_ex_eu": "betfair", "matchbook": "matchbook"}


def read_json(path: Path, default=None):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def snapshot_files(kind: str) -> list[Path]:
    """Bir veri türünün bütün ham dosyaları; aynı gün üzerine yazılmadan önce saklanan sürümler dahil."""
    files = list((RAW / kind).glob("*/*.json")) + list((RAW / "_onceki" / kind).glob("*/*.json"))
    return sorted(files)


# ------------------------------------------------------------------ fiyatlar

def bookmaker_prices(bm: dict, home: str, away: str) -> dict:
    """Bir şirketin ham ondalık fiyatları: {"1","X","2"} ve gol çizgileri {"2.5": {"ust","alt"}}."""
    out: dict = {"guncelleme": bm.get("last_update")}
    for m in bm.get("markets", []):
        if m.get("key") == "h2h":
            for o in m.get("outcomes", []):
                key = "1" if o.get("name") == home else "2" if o.get("name") == away else "X" if o.get("name") == "Draw" else None
                if key and isinstance(o.get("price"), (int, float)):
                    out[key] = o["price"]
        elif m.get("key") == "totals":
            lines: dict = out.setdefault("gol", {})
            for o in m.get("outcomes", []):
                if o.get("point") is None or not isinstance(o.get("price"), (int, float)):
                    continue
                side = "ust" if o.get("name") == "Over" else "alt" if o.get("name") == "Under" else None
                if side:
                    lines.setdefault(str(o["point"]), {})[side] = o["price"]
    return out


def normalize(prices: dict, keys: tuple, lo: float, hi: float) -> dict | None:
    """Fiyatları marj çıkarılmış olasılığa çevirir; eksik ya da anormal marjlı fiyatta None."""
    if any(not isinstance(prices.get(k), (int, float)) or prices[k] <= 1.0 for k in keys):
        return None
    raw = {k: 1.0 / prices[k] for k in keys}
    over = sum(raw.values())
    if not (lo <= over <= hi):
        return None
    return {k: v / over for k, v in raw.items()}


def summarize(books: dict, pc: dict) -> dict:
    """Bir anlık görüntünün özeti: piyasa ortalaması, keskin kaynaklar, en iyi fiyat, kaynak uyumu."""
    lo, hi, line = pc["min_overround"], pc["max_overround"], str(pc["totals_line"])
    h2h = {k: p for k, b in books.items() if (p := normalize(b, OUTCOMES, lo, hi))}
    tot = {k: p for k, b in books.items() if (p := normalize((b.get("gol") or {}).get(line, {}), ("ust", "alt"), lo, hi))}
    s: dict = {"kaynak_1x2": len(h2h), "kaynak_gol": len(tot)}
    if h2h:
        s["piyasa"] = {o: round(statistics.fmean(p[o] for p in h2h.values()), 4) for o in OUTCOMES}
        s["sapma"] = {o: round(statistics.pstdev(p[o] for p in h2h.values()), 4) for o in OUTCOMES}
        s["en_iyi_fiyat"] = {o: max(b[o] for b in books.values() if isinstance(b.get(o), (int, float))) for o in OUTCOMES}
    # Keskin kaynaklarda marj filtresi uygulanmaz (borsalarda toplam 1'in altına inebilir); sadece normalize edilir.
    for key, name in SHARP.items():
        if key in books and (p := normalize(books[key], OUTCOMES, 0.9, 1.2)):
            s[name] = {o: round(p[o], 4) for o in OUTCOMES}
    if tot:
        s["gol"] = {"cizgi": pc["totals_line"], "ust": round(statistics.fmean(p["ust"] for p in tot.values()), 4)}
    return s


# ------------------------------------------------------------------ toplama

def collect_odds(pc: dict) -> dict[str, dict]:
    matches: dict[str, dict] = {}
    for f in snapshot_files("odds"):
        raw = read_json(f, {}) or {}
        fetched = raw.get("fetched_at_utc")
        league = raw.get("league") or f.stem.split("@")[0]
        if not fetched:
            continue
        for ev in raw.get("response") or []:
            if not ev.get("id") or not ev.get("commence_time"):
                continue
            kickoff = parse_time(ev["commence_time"])
            hours = (kickoff - parse_time(fetched)).total_seconds() / 3600
            m = matches.setdefault(ev["id"], {
                "mac_id": ev["id"], "lig": league, "ev_sahibi": ev["home_team"], "deplasman": ev["away_team"],
                "baslama_utc": ev["commence_time"], "goruntuler": [],
            })
            m["baslama_utc"] = ev["commence_time"]  # ertelenen maçta en yeni saat geçerli
            books = {bm["key"]: bookmaker_prices(bm, ev["home_team"], ev["away_team"]) for bm in ev.get("bookmakers", [])}
            if not books:
                continue
            m["goruntuler"].append({
                "zaman_utc": fetched,
                "maca_saat": round(hours, 1),  # negatifse maç başlamış (canlı oran), analizde kullanılmaz
                "ozet": summarize(books, pc),
                "sirketler": books,
            })
    for m in matches.values():
        snaps = sorted({s["zaman_utc"]: s for s in m["goruntuler"]}.values(), key=lambda s: s["zaman_utc"])
        m["goruntuler"] = snaps
    return matches


def collect_results() -> dict[str, dict]:
    """mac_id -> sonuç. Önce ESPN, sonra The Odds API (ikisi de varsa The Odds API geçerli; run_daily ile aynı)."""
    out: dict[str, dict] = {}
    for kind in ("scores_espn", "scores"):
        for f in snapshot_files(kind):
            for ev in (read_json(f, {}) or {}).get("response") or []:
                if not ev.get("completed") or not ev.get("scores"):
                    continue
                goals = {s.get("name"): s.get("score") for s in ev["scores"]}
                try:
                    h, a = int(goals[ev["home_team"]]), int(goals[ev["away_team"]])
                except (KeyError, TypeError, ValueError):
                    continue
                out[ev["id"]] = {"ev_gol": h, "dep_gol": a, "sonuc": "1" if h > a else "2" if a > h else "X",
                                 "kaynak": "espn" if kind == "scores_espn" else "odds_api",
                                 "ev_sahibi": ev["home_team"], "deplasman": ev["away_team"],
                                 "baslama_utc": ev["commence_time"], "lig": ev.get("sport_key") or f.stem.split("@")[0]}
    return out


def collect_predictions() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for f in sorted((DATA / "predictions").glob("*.json")):
        for p in read_json(f, []) or []:
            if p.get("mac_id"):
                out[p["mac_id"]] = {k: p.get(k) for k in
                                    ("olasiliklar", "tahmin", "guven", "gecerli_kaynak_sayisi", "kaynak_sapma",
                                     "alt_ust", "kayit_utc")} | {"dosya": f.stem}
    return out


def last_prematch(m: dict) -> dict | None:
    pre = [s for s in m["goruntuler"] if s["maca_saat"] > 0 and s["ozet"].get("piyasa")]
    return pre[-1] if pre else None


def first_prematch(m: dict) -> dict | None:
    pre = [s for s in m["goruntuler"] if s["maca_saat"] > 0 and s["ozet"].get("piyasa")]
    return pre[0] if pre else None


CSV_COLS = [
    "mac_id", "lig", "baslama_utc", "ev_sahibi", "deplasman", "goruntu_sayisi",
    "ilk_maca_saat", "ilk_p1", "ilk_px", "ilk_p2",
    "son_maca_saat", "p1", "px", "p2", "kaynak_1x2", "sapma_fav",
    "pinnacle_p1", "pinnacle_px", "pinnacle_p2", "betfair_p1", "betfair_px", "betfair_p2",
    "en_iyi_1", "en_iyi_x", "en_iyi_2", "p_ust25",
    "tahminimiz", "tahmin_p1", "tahmin_px", "tahmin_p2", "tahmin_guven",
    "ev_gol", "dep_gol", "sonuc", "skor_kaynak",
]


def csv_row(m: dict) -> dict:
    row = {k: m.get(k) for k in ("mac_id", "lig", "baslama_utc", "ev_sahibi", "deplasman")}
    row["goruntu_sayisi"] = len(m["goruntuler"])
    if (first := first_prematch(m)):
        row["ilk_maca_saat"] = first["maca_saat"]
        row["ilk_p1"], row["ilk_px"], row["ilk_p2"] = (first["ozet"]["piyasa"][o] for o in OUTCOMES)
    if (last := last_prematch(m)):
        oz = last["ozet"]
        row["son_maca_saat"] = last["maca_saat"]
        row["p1"], row["px"], row["p2"] = (oz["piyasa"][o] for o in OUTCOMES)
        row["kaynak_1x2"] = oz["kaynak_1x2"]
        fav = max(OUTCOMES, key=lambda o: oz["piyasa"][o])
        row["sapma_fav"] = oz["sapma"][fav]
        for src in ("pinnacle", "betfair"):
            if src in oz:
                row[f"{src}_p1"], row[f"{src}_px"], row[f"{src}_p2"] = (oz[src][o] for o in OUTCOMES)
        row["en_iyi_1"], row["en_iyi_x"], row["en_iyi_2"] = (oz["en_iyi_fiyat"][o] for o in OUTCOMES)
        row["p_ust25"] = (oz.get("gol") or {}).get("ust")
    if (t := m.get("tahmin")):
        row["tahminimiz"] = t.get("tahmin")
        probs = t.get("olasiliklar") or {}
        row["tahmin_p1"], row["tahmin_px"], row["tahmin_p2"] = (probs.get(o) for o in OUTCOMES)
        row["tahmin_guven"] = t.get("guven")
    if (r := m.get("sonuc")):
        row["ev_gol"], row["dep_gol"], row["sonuc"], row["skor_kaynak"] = r["ev_gol"], r["dep_gol"], r["sonuc"], r["kaynak"]
    return row


def main() -> None:
    pc = read_json(ROOT / "config.json")["probability"]
    matches = collect_odds(pc)
    results = collect_results()
    preds = collect_predictions()
    for mid, r in results.items():
        m = matches.setdefault(mid, {k: r[k] for k in ("lig", "ev_sahibi", "deplasman", "baslama_utc")}
                               | {"mac_id": mid, "goruntuler": []})
        m["sonuc"] = {k: r[k] for k in ("ev_gol", "dep_gol", "sonuc", "kaynak")}
    for mid, p in preds.items():
        if mid in matches:
            matches[mid]["tahmin"] = p

    ordered = sorted(matches.values(), key=lambda m: (m["baslama_utc"], m["mac_id"]))
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "maclar.jsonl.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        for m in ordered:
            f.write(json.dumps(m, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp.replace(OUT / "maclar.jsonl")

    tmp = OUT / "maclar.csv.tmp"
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        for m in ordered:
            w.writerow(csv_row(m))
    tmp.replace(OUT / "maclar.csv")

    finished = sum(1 for m in ordered if m.get("sonuc"))
    usable = sum(1 for m in ordered if m.get("sonuc") and last_prematch(m))
    print(f"[arsiv] {len(ordered)} maç, {finished} sonuçlu, {usable} analize uygun (maç öncesi oran + sonuç), "
          f"{sum(1 for m in ordered if m.get('tahmin'))} tahminli")


if __name__ == "__main__":
    main()
