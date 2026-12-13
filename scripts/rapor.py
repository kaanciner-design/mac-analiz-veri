"""Kalibrasyon raporu: "%X denen sonuçlar gerçekte yüzde kaç gerçekleşti?"

data/arsiv/maclar.jsonl'den (önce scripts/arsiv.py) üretilir. Kredi harcamaz, ağa çıkmaz.
Her maçın maçtan önceki SON piyasa ortalaması kullanılır; üç sonucun (1, X, 2) her biri ayrı bir gözlemdir.

Çıktılar:
  data/rapor/kalibrasyon.json  Bütün tablolar (ileride uygulama/panel için)
  data/rapor/RAPOR.md          Okunabilir özet

Not: Küçük örneklemde fark görmek kolaydır, gerçek olması zordur. Bir satır ancak örneklem yeterliyse
(MIN_N) ve beklenen değer %95 güven aralığının dışındaysa "anlamlı" işaretlenir.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARSIV = ROOT / "data" / "arsiv" / "maclar.jsonl"
OUT = ROOT / "data" / "rapor"
SECIM = ROOT / "data" / "baglam" / "secim_kaydi.json"
OUTCOMES = ("1", "X", "2")
BUCKET = 0.05
MIN_N = 30
LIG = {
    "soccer_turkey_super_league": "Süper Lig", "soccer_epl": "Premier Lig", "soccer_spain_la_liga": "La Liga",
    "soccer_italy_serie_a": "Serie A", "soccer_germany_bundesliga": "Bundesliga",
    "soccer_france_ligue_one": "Ligue 1", "soccer_uefa_champs_league": "Şampiyonlar Ligi",
    "soccer_uefa_nations_league": "Uluslar Ligi", "soccer_uefa_euro_qualification": "EURO Elemeleri",
    "soccer_fifa_world_cup_qualifiers_europe": "DK Elemeleri (Avrupa)",
    "soccer_fifa_world_cup_qualifiers_south_america": "DK Elemeleri (G. Amerika)",
    "soccer_england_league1": "League One", "soccer_england_league2": "League Two", "soccer_spain_segunda_division": "İspanya 2. Lig", "soccer_brazil_campeonato": "Brezilya Série A",
    "soccer_fa_cup": "FA Cup", "soccer_england_efl_cup": "İngiltere Lig Kupası", "soccer_spain_copa_del_rey": "Kral Kupası",
    "soccer_italy_coppa_italia": "İtalya Kupası", "soccer_germany_dfb_pokal": "Almanya Kupası", "soccer_france_coupe_de_france": "Fransa Kupası",
    "soccer_uefa_europa_league": "Avrupa Ligi", "soccer_uefa_europa_conference_league": "Konferans Ligi",
    "soccer_portugal_primeira_liga": "Portekiz Ligi", "soccer_netherlands_eredivisie": "Hollanda Ligi", "soccer_saudi_arabia_pro_league": "Suudi Ligi",
}
SONUC = {"1": "Ev sahibi", "X": "Beraberlik", "2": "Deplasman"}
ROL = ("Favori", "İkinci", "En zayıf ihtimal")


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = hits / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


class Cell:
    def __init__(self):
        self.n = 0
        self.p_sum = 0.0
        self.hits = 0

    def add(self, p: float, hit: bool):
        self.n += 1
        self.p_sum += p
        self.hits += hit

    def row(self, label: str) -> dict:
        exp = self.p_sum / self.n
        act = self.hits / self.n
        lo, hi = wilson(self.hits, self.n)
        return {"grup": label, "n": self.n, "beklenen": round(exp, 4), "gerceklesen": round(act, 4),
                "fark": round(act - exp, 4), "ga_alt": round(lo, 4), "ga_ust": round(hi, 4),
                "beklenen_sayi": round(self.p_sum, 1), "gerceklesen_sayi": self.hits,
                "anlamli": self.n >= MIN_N and not (lo <= exp <= hi)}


def table(cells: dict, order=None) -> list[dict]:
    keys = order if order else sorted(cells)
    return [cells[k].row(str(k)) for k in keys if k in cells and cells[k].n]


def bucket_label(p: float) -> str:
    b = min(int(p / BUCKET), int(1 / BUCKET) - 1)
    return f"%{int(b * BUCKET * 100):02d}-{int((b + 1) * BUCKET * 100):02d}"


def load() -> list[dict]:
    rows = []
    with ARSIV.open(encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if not m.get("sonuc"):
                continue
            pre = [s for s in m["goruntuler"] if s["maca_saat"] > 0 and s["ozet"].get("piyasa")]
            if pre:
                m["_son"], m["_ilk"] = pre[-1]["ozet"], pre[0]["ozet"]
                rows.append(m)
    return rows


def scores(rows: list[dict], key) -> dict | None:
    """Brier (düşük iyi), log kaybı (düşük iyi), favori isabeti; key(m) olasılık sözlüğü ya da None döner."""
    br, ll, acc, n = 0.0, 0.0, 0, 0
    for m in rows:
        p = key(m)
        if not p:
            continue
        res = m["sonuc"]["sonuc"]
        br += sum((p[o] - (o == res)) ** 2 for o in OUTCOMES)
        ll += -math.log(max(p[res], 1e-6))
        acc += max(OUTCOMES, key=lambda o: p[o]) == res
        n += 1
    if not n:
        return None
    return {"n": n, "brier": round(br / n, 4), "log_kayip": round(ll / n, 4), "favori_isabet": round(acc / n, 4)}


def build(rows: list[dict]) -> dict:
    buckets, by_outcome, by_role = defaultdict(Cell), defaultdict(Cell), defaultdict(Cell)
    by_league_role, by_outcome_bucket = defaultdict(Cell), defaultdict(Cell)
    team_win, totals, movement = defaultdict(Cell), defaultdict(Cell), defaultdict(Cell)

    for m in rows:
        p, res = m["_son"]["piyasa"], m["sonuc"]["sonuc"]
        lig = LIG.get(m["lig"], m["lig"])
        ranked = sorted(OUTCOMES, key=lambda o: p[o], reverse=True)
        for o in OUTCOMES:
            hit = o == res
            buckets[bucket_label(p[o])].add(p[o], hit)
            by_outcome[SONUC[o]].add(p[o], hit)
            by_outcome_bucket[f"{SONUC[o]} {bucket_label(p[o])}"].add(p[o], hit)
            role = ROL[ranked.index(o)]
            by_role[role].add(p[o], hit)
            if role == "Favori":
                by_league_role[lig].add(p[o], hit)
        team_win[m["ev_sahibi"]].add(p["1"], res == "1")
        team_win[m["deplasman"]].add(p["2"], res == "2")

        if (g := m["_son"].get("gol")):
            total = m["sonuc"]["ev_gol"] + m["sonuc"]["dep_gol"]
            totals[bucket_label(g["ust"])].add(g["ust"], total > g["cizgi"])

        # Piyasa hareketi: ilk görüntüden son görüntüye olasılığı artan / azalan sonuçlar ne yaptı?
        if m["_ilk"] is not m["_son"]:
            q = m["_ilk"]["piyasa"]
            for o in OUTCOMES:
                d = p[o] - q[o]
                key = "Yükselen (+3 puan ve üstü)" if d >= 0.03 else "Düşen (-3 puan ve altı)" if d <= -0.03 else "Sabit"
                movement[key].add(p[o], o == res)

    teams = [r for r in (c.row(t) for t, c in team_win.items()) if r["n"] >= 3]
    teams.sort(key=lambda r: r["gerceklesen_sayi"] - r["beklenen_sayi"], reverse=True)
    for r in teams:
        r["fazla_galibiyet"] = round(r["gerceklesen_sayi"] - r["beklenen_sayi"], 1)

    return {
        "olusturma_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mac_sayisi": len(rows),
        "donem": [min(m["baslama_utc"] for m in rows)[:10], max(m["baslama_utc"] for m in rows)[:10]] if rows else None,
        "min_orneklem": MIN_N,
        "kaynak_karsilastirma": {
            "piyasa_ortalamasi": scores(rows, lambda m: m["_son"]["piyasa"]),
            "pinnacle": scores(rows, lambda m: m["_son"].get("pinnacle")),
            "betfair_borsa": scores(rows, lambda m: m["_son"].get("betfair")),
            "ilk_goruntu_piyasa": scores(rows, lambda m: m["_ilk"]["piyasa"]),
            "yayinlanan_tahminimiz": scores(rows, lambda m: (m.get("tahmin") or {}).get("olasiliklar")),
        },
        "olasilik_dilimleri": table(buckets),
        "sonuc_turu": table(by_outcome, list(SONUC.values())),
        "rol": table(by_role, list(ROL)),
        "sonuc_turu_dilim": table(by_outcome_bucket),
        "lig_favori": table(by_league_role),
        "gol_ust_2_5": table(totals),
        "piyasa_hareketi": table(movement),
        "takim_galibiyet": teams,
    }


ELENME_AD = {"rotasyon_riski": "Elendi: rotasyon riski", "motivasyon_farki": "Elendi: motivasyon farkı",
             "onemli_eksikler": "Elendi: önemli eksikler"}


def selection_report(rows: list[dict]) -> list[dict]:
    """Bağlam katmanının ölçümü: seçilebilir (aday) / elenen / net favori gruplarında favori ne kadar tuttu."""
    try:
        log = json.loads(SECIM.read_text(encoding="utf-8"))
    except Exception:
        return []
    result = {m["mac_id"]: m["sonuc"]["sonuc"] for m in rows if m.get("sonuc", {}).get("sonuc") in OUTCOMES}
    groups: dict[str, list[tuple[float, bool]]] = defaultdict(list)
    for mid, e in log.items():
        if mid not in result or not e.get("tahmin") or e.get("olasilik") is None:
            continue
        obs = (e["olasilik"], result[mid] == e["tahmin"])
        if e.get("net_favori"):
            groups["Net favori (%80+)"].append(obs)
        if e.get("aday"):
            groups["Seçilebilir (bant içi, eleme yok)"].append(obs)
        for code in e.get("elenme_kodlari") or []:
            groups[ELENME_AD.get(code, code)].append(obs)
        if e.get("surpriz"):
            groups["Sürpriz ihtimali etiketli"].append(obs)
    out = []
    for name, obs in groups.items():
        n = len(obs); hits = sum(h for _, h in obs); exp = sum(p for p, _ in obs) / n
        lo, hi = wilson(hits, n)
        out.append({"grup": name, "n": n, "beklenen": round(exp, 4), "gerceklesen": round(hits / n, 4),
                    "fark": round(hits / n - exp, 4), "ci": [round(lo, 4), round(hi, 4)],
                    "anlamli": n >= MIN_N and not (lo <= exp <= hi)})
    return sorted(out, key=lambda r: r["grup"])


def pct(x: float) -> str:
    return f"%{x * 100:.1f}"


def md_table(rows: list[dict], label: str) -> list[str]:
    out = [f"| {label} | Gözlem | Beklenen | Gerçekleşen | Fark | %95 aralık | |", "|---|---:|---:|---:|---:|---|---|"]
    for r in rows:
        flag = "**anlamlı**" if r["anlamli"] else ("az veri" if r["n"] < MIN_N else "")
        lo, hi = (r["ga_alt"], r["ga_ust"]) if "ga_alt" in r else tuple(r["ci"])  # iki tablo biçimi
        out.append(f"| {r['grup']} | {r['n']} | {pct(r['beklenen'])} | {pct(r['gerceklesen'])} | "
                   f"{r['fark'] * 100:+.1f} | {pct(lo)}–{pct(hi)} | {flag} |")
    return out


def markdown(rep: dict) -> str:
    L = [
        "# Kalibrasyon raporu",
        "",
        f"Oluşturma: {rep['olusturma_utc']} · Maç: {rep['mac_sayisi']} · Dönem: "
        f"{' – '.join(rep['donem']) if rep['donem'] else '-'}",
        "",
        "**Nasıl okunur:** \"Beklenen\", piyasanın o gruba verdiği ortalama olasılık. \"Gerçekleşen\", o grubun gerçekte "
        "tutma oranı. Fark artıysa piyasa o grubu hafife almış, eksiyse abartmış demektir. "
        f"Bir satır ancak en az {rep['min_orneklem']} gözlem varsa ve beklenen değer %95 aralığın dışında kalıyorsa "
        "**anlamlı** sayılır. Diğer farklar şans olabilir.",
        "",
        "## Kaynakların isabeti",
        "",
        "| Kaynak | Maç | Brier (düşük iyi) | Log kaybı (düşük iyi) | Favori tuttu |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, s in rep["kaynak_karsilastirma"].items():
        if s:
            L.append(f"| {name.replace('_', ' ')} | {s['n']} | {s['brier']:.4f} | {s['log_kayip']:.4f} | {pct(s['favori_isabet'])} |")
    sections = [
        ("Olasılık dilimleri (bütün sonuçlar)", "olasilik_dilimleri", "Dilim"),
        ("Favori / ikinci / en zayıf ihtimal", "rol", "Rol"),
        ("Sonuç türü", "sonuc_turu", "Sonuç"),
        ("Sonuç türü × dilim", "sonuc_turu_dilim", "Grup"),
        ("Ligde favoriler", "lig_favori", "Lig"),
        ("2.5 üst (3+ gol)", "gol_ust_2_5", "Dilim"),
        ("Piyasa hareketi (ilk → son görüntü)", "piyasa_hareketi", "Hareket"),
        ("Bağlam katmanı: seçilen / elenen maçlarda favori tuttu mu", "baglam_secim", "Grup"),
    ]
    for title, key, label in sections:
        L += ["", f"## {title}", ""] + (md_table(rep[key], label) if rep.get(key) else ["Henüz sonuçlanmış veri yok."])
    teams = rep["takim_galibiyet"]
    if teams:
        L += ["", "## Takımlar: beklenenden fazla / az kazananlar (en az 3 maç)", "",
              "| Takım | Maç | Beklenen galibiyet | Gerçek | Fazla |", "|---|---:|---:|---:|---:|"]
        shown = teams if len(teams) <= 20 else teams[:10] + [None] + teams[-10:]
        for r in shown:
            if r is None:
                L.append("| … | | | | |")
                continue
            L.append(f"| {r['grup']} | {r['n']} | {r['beklenen_sayi']} | {r['gerceklesen_sayi']} | {r['fazla_galibiyet']:+} |")
    return "\n".join(L) + "\n"


def main() -> None:
    rows = load()
    rep = build(rows)
    rep["baglam_secim"] = selection_report(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "kalibrasyon.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "RAPOR.md").write_text(markdown(rep), encoding="utf-8")
    flagged = sum(r["anlamli"] for k, v in rep.items() if isinstance(v, list) for r in v if isinstance(r, dict) and "anlamli" in r)
    print(f"[rapor] {rep['mac_sayisi']} maç işlendi, {flagged} anlamlı sapma")


if __name__ == "__main__":
    main()
