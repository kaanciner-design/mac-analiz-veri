"""Günün Analiz Üçlüsü: günün en çok takip edilen maçlarındaki tercihlerden (maç sonucu, kaybetmez, 3+ gol,
karşılıklı gol) en olası 3 tanesini yapay zeka analiziyle seçer.

Akış:
 1. Olasılıklar (kod): piyasanın maç sonucu + toplam gol olasılığından Poisson gol beklentisi (λ ev, λ dep) çözülür;
    her tercihin olasılığı buradan hesaplanır. Ek veri/kredi gerekmez.
 2. Aday havuzu (kod): günün öncelikli liglerindeki maçlar; tercihler TERCIH_BANDI içinde (çok bariz olanlar ve
    yazı-tura olanlar dışarıda).
 3. Analiz (yapay zeka): adaylar + bağlam (puan durumu, eksikler, Avrupa maçı, son 5 maç skor/xG) modele verilir;
    tuzakları eler, VERİLEN seçenekler arasından en olası 3'ü (farklı maçlardan) seçer, gerekçe yazar.
    Model olasılık uyduramaz; olasılıklar bizim hesabımızdır.
 4. Seçim günde bir kez yapılır ve değişmez; sonuçlar maç sonu skoruyla işaretlenir.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import requests

import baglam

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "analiz_uclu.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Üst sınır ~1.32 oran karşılığı: daha yükseği "suni banko" (kazanç değeri yok); alt sınır yazı-tura bölgesi dışı.
TERCIH_BANDI = (0.58, 0.76)
TWO_WAY = {"1X", "X2"}   # kullanıcı kararı: iki sonuçlu "kaybetmez" tercihi verilmez
RESEARCH_N = 6        # internetten güncel araştırma yapılan (en popüler) maç sayısı
EXTRA_N = 4           # araştırmasız ek adaylar (model listede olmayan maçı da seçebilsin)
PICKS = 3
MAX_CANDIDATES = 14
# Takip önceliği (popülerlik vekili): büyük ligler ve Avrupa önce.
LEAGUE_PRIORITY = {
    "soccer_uefa_champs_league": 10, "soccer_epl": 9, "soccer_spain_la_liga": 9, "soccer_turkey_super_league": 9,
    "soccer_italy_serie_a": 8, "soccer_germany_bundesliga": 8, "soccer_france_ligue_one": 7,
    "soccer_uefa_nations_league": 6, "soccer_uefa_euro_qualification": 6, "soccer_fifa_world_cup_qualifiers_europe": 6,
    "soccer_brazil_campeonato": 5, "soccer_fifa_world_cup_qualifiers_south_america": 5,
    "soccer_spain_segunda_division": 3, "soccer_england_league1": 2, "soccer_england_league2": 2,
    # Kupaların erken turlarında alt lig takımları çok: öncelik düşük (büyük maçlar yine lig önceliğiyle yarışır).
    "soccer_fa_cup": 4, "soccer_spain_copa_del_rey": 4, "soccer_italy_coppa_italia": 4, "soccer_germany_dfb_pokal": 4,
    "soccer_france_coupe_de_france": 2, "soccer_england_efl_cup": 4,
    "soccer_uefa_europa_league": 8, "soccer_uefa_europa_conference_league": 6,
    "soccer_portugal_primeira_liga": 6, "soccer_netherlands_eredivisie": 6, "soccer_saudi_arabia_pro_league": 5,
}
LABELS = {"1": "{ev} kazanır", "X": "Beraberlik", "2": "{dep} kazanır", "1X": "{ev} kaybetmez",
          "X2": "{dep} kaybetmez", "ust": "3 veya daha fazla gol", "alt": "En fazla 2 gol",
          "kg_var": "İki takım da gol atar", "kg_yok": "En az bir takım gol atamaz"}
BANNED = re.compile(r"\b(kupon|banko|iddaa|iddia|bahis|oran)", re.I)


# ------------------------------------------------------------------ olasılıklar

def _pois(lam: float, maxg: int = 10) -> list[float]:
    return [math.exp(-lam) * lam ** k / math.factorial(k) for k in range(maxg + 1)]


def _grid(lh: float, la: float):
    ph, pa = _pois(lh), _pois(la)
    return [[ph[i] * pa[j] for j in range(len(pa))] for i in range(len(ph))]


def _summ(g) -> dict:
    n = len(g)
    p1 = sum(g[i][j] for i in range(n) for j in range(n) if i > j)
    px = sum(g[i][i] for i in range(n))
    over = sum(g[i][j] for i in range(n) for j in range(n) if i + j >= 3)
    btts = sum(g[i][j] for i in range(1, n) for j in range(1, n))
    t = sum(g[i][j] for i in range(n) for j in range(n))
    return {"1": p1 / t, "X": px / t, "2": (t - p1 - px) / t, "ust": over / t, "kg_var": btts / t}


def fit_lambdas(p: dict, p_over: float | None) -> tuple[float, float]:
    """Piyasanın 1/X/2 (+ varsa 3+ gol) olasılığına en yakın Poisson gol beklentileri (kaba ızgara + iyileştirme)."""
    target_over = p_over

    def err(lh, la):
        s = _summ(_grid(lh, la))
        e = (s["1"] - p["1"]) ** 2 + (s["2"] - p["2"]) ** 2 + 0.5 * (s["X"] - p["X"]) ** 2
        if target_over is not None:
            e += (s["ust"] - target_over) ** 2
        return e

    best = min(((err(a / 10, b / 10), a / 10, b / 10) for a in range(2, 41, 2) for b in range(2, 41, 2)))
    _, lh, la = best
    step = 0.1
    for _ in range(4):
        cand = [(err(lh + dx, la + dy), lh + dx, la + dy) for dx in (-step, 0, step) for dy in (-step, 0, step)
                if lh + dx > 0.05 and la + dy > 0.05]
        _, lh, la = min(cand)
        step /= 2
    return lh, la


def market_options(m: dict) -> dict | None:
    """Maçın tercih olasılıkları: kod -> olasılık (bizim hesabımız)."""
    if m.get("durum") != "ok" or not m.get("olasiliklar"):
        return None
    p = m["olasiliklar"]
    au = (m.get("alt_ust") or {}).get("olasiliklar") or {}
    lh, la = fit_lambdas(p, au.get("ust"))
    s = _summ(_grid(lh, la))
    ust = au.get("ust", s["ust"])
    return {"1": p["1"], "X": p["X"], "2": p["2"], "1X": p["1"] + p["X"], "X2": p["X"] + p["2"],
            "ust": ust, "alt": 1 - ust, "kg_var": s["kg_var"], "kg_yok": 1 - s["kg_var"],
            "_lambda": [round(lh, 2), round(la, 2)]}


def settle(code: str, skor: str) -> bool | None:
    try:
        h, a = (int(x) for x in skor.split("-"))
    except (ValueError, AttributeError):
        return None
    return {"1": h > a, "X": h == a, "2": a > h, "1X": h >= a, "X2": a >= h, "ust": h + a >= 3, "alt": h + a <= 2,
            "kg_var": h > 0 and a > 0, "kg_yok": h == 0 or a == 0}.get(code)


def label(code: str, m: dict) -> str:
    return LABELS[code].format(ev=m["ev_sahibi"], dep=m["deplasman"])


# ------------------------------------------------------------------ adaylar ve bağlam

def candidates(day_matches: list[dict]) -> list[dict]:
    out = []
    for m in day_matches:
        opts = market_options(m)
        if not opts:
            continue
        # Yalnız tek sonuçlu tercihler: "kaybetmez" (iki sonucu birden kapsayan 1X/X2) sunulmaz.
        good = {k: v for k, v in opts.items()
                if not k.startswith("_") and k not in TWO_WAY and TERCIH_BANDI[0] <= v <= TERCIH_BANDI[1]}
        if not good:
            continue
        out.append({"m": m, "opts": opts, "good": good, "prio": LEAGUE_PRIORITY.get(m["lig"], 1)})
    out.sort(key=lambda c: (-c["prio"], -max(c["good"].values())))
    return out[:MAX_CANDIDATES]


def _ctx_lines(m: dict, ctx: dict, recent: dict) -> list[str]:
    lines = []
    for key in ("ev_sahibi", "deplasman"):
        t = ctx.get(key) or {}
        name = m[key]
        st = t.get("puan_durumu")
        if st:
            s = f"{name}: ligde {st['sira']}. ({st['puan']} puan, {st['kalan_mac']} maç kaldı)"
            for flag, txt in (("kume_baskisi", "küme hattında"), ("sampiyonluk_yarisi", "şampiyonluk yarışında"),
                              ("hedefi_kalmadi", "ligde hedefi kalmadı")):
                if st.get(flag):
                    s += f", {txt}"
            lines.append(s)
        absent = [a for a in t.get("eksikler", []) if a.get("onemli")]
        if absent:
            lines.append(f"{name} önemli eksikler: " + ", ".join(
                f"{a['ad']}{' (şüpheli)' if (a.get('donus') or '').lower() == 'doubtful' else ''}" for a in absent[:4]))
        if t.get("rotasyon_riski"):
            r = t["rotasyon_riski"]
            lines.append(f"{name} {r['gun']} gün sonra {r['turnuva']} maçına çıkıyor")
        if recent.get(key):
            lines.append(f"{name} son maçlar (kendi skoru önce): " + "; ".join(recent[key]))
    return lines


def research(m: dict, today: str, model: str, key: str) -> tuple[str | None, float]:
    """Maç için internetten güncel durum (Gemini'nin Google araması). Tarih açıkça verilir; eski bilgi istenmez."""
    q = (f"Bugünün tarihi {today}. {m['baslama_utc'][:10]} tarihinde oynanacak {m['ev_sahibi']} - {m['deplasman']} "
         "futbol maçı için internette GÜNCEL bilgileri araştır (son 7 güne ait kaynaklar). Şunları kısa maddelerle yaz: "
         "1) sakat/cezalı/şüpheli oyuncular, 2) muhtemel ilk 11 veya rotasyon beklentisi, 3) iki takımın son 5 maç formu, "
         "4) motivasyon (puan durumu, hedef, derbi), 5) yorgunluk (son maçtan bu yana gün, yaklaşan Avrupa/kupa maçı), "
         "6) hava durumu veya saha. Bulamadığın maddeye 'bulunamadı' yaz; tahmin yürütme, uydurma. En fazla 150 kelime, Türkçe.")
    for _ in range(2):
        try:
            r = requests.post(OPENROUTER_URL, headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "messages": [{"role": "user", "content": q}], "temperature": 0.1,
                                    "max_tokens": 500, "plugins": [{"id": "web"}],
                                    "usage": {"include": True}}, timeout=120)
            if r.status_code != 200:
                continue
            b = r.json()
            text = (b["choices"][0]["message"]["content"] or "").strip()
            if text:
                return text, float((b.get("usage") or {}).get("cost") or 0)
        except Exception:
            continue
    return None, 0.0


def prompt(cands: list[dict], contexts: dict[str, list[str]], research_notes: dict[str, str] | None = None,
           feedback: list[str] | None = None) -> str:
    research_notes = research_notes or {}
    L = ["Bugünün en çok takip edilen maçları ve her maç için hesapladığımız tercih olasılıkları aşağıda. "
         "İlk maçlar için internetten güncel araştırma da var.", ""]
    for i, c in enumerate(cands, 1):
        m = c["m"]
        L.append(f"[M{i}] {m['ev_sahibi']} - {m['deplasman']} ({m['lig']}, {m['baslama_utc'][11:16]} UTC), "
                 f"beklenen gol {c['opts']['_lambda'][0]}-{c['opts']['_lambda'][1]}")
        for code, pv in sorted(c["good"].items(), key=lambda x: -x[1]):
            L.append(f"   seçenek M{i}:{code} = {label(code, m)} (olasılık %{pv * 100:.0f})")
        for line in contexts.get(m["mac_id"], []):
            L.append(f"   - {line}")
        note = research_notes.get(m["mac_id"])
        if note:
            L.append("   Güncel araştırma (internet):")
            L += [f"     {ln.strip()}" for ln in note.splitlines() if ln.strip()]
    if feedback:
        L += ["", "Kendi geçmiş karnen (son 60 gün; bundan ders çıkar, tutmayan tercih türlerinde daha seçici ol):"]
        L += feedback
    L += ["",
          "Sen deneyimli bir futbol analistisin. Görevin bu seçeneklerden gerçekleşme ihtimali EN YÜKSEK 3 tanesini, "
          "FARKLI maçlardan seçmek.",
          "- Her maçı tek tek değerlendir: güncel araştırmadaki eksikler, muhtemel kadro/rotasyon, form, motivasyon, "
          "yorgunluk ve hava ile bizim olasılıklarımızı birleştir. Takımın adına ya da ününe göre değil, bugünkü "
          "durumuna göre karar ver.",
          "- Önce tuzakları ele: olasılığı yüksek görünse de güncel durumu aleyhine olan seçenekleri (kilit eksikler, "
          "rotasyon, motivasyonsuzluk, kötü form) seçme ve nedenini yaz.",
          "- Değer tuzaklarına dikkat et: olasılığı cazip görünen ama sahadaki gerçekle örtüşmeyen seçenekler tuzaktır "
          "(ünlü/favori takım ama kilit eksikleri var, yorgun ya da rotasyonda, zor deplasmanda; ya da rakip motivasyonlu "
          "ve formda). Bu durumda o maçı ele ve nedenini yaz.",
          "- Çok yüksek olasılıklı seçenekler listede zaten yok; kalanlar arasında da sırf favori olduğu için seçme.",
          "- Toplam bir hedef gözetme; sadece gerçekleşme ihtimali en yüksek 3 seçeneği seç.",
          "- Yalnız yukarıda verilen seçenek kodlarını kullan; yeni seçenek ya da olasılık uydurma.",
          "- Gerekçede yalnız verilen bilgileri kullan; verilmeyen oyuncu, sakatlık ya da istatistik yazma.",
          "- Gerekçede seçenek kodlarını (1X, X2, ust, kg_var gibi) ASLA yazma; tercihi kelimelerle anlat "
          "(ör. 'ev sahibinin kaybetmemesi', 'iki takımın da gol atması').",
          "- 'kupon', 'banko', 'iddaa', 'bahis', 'oran' kelimelerini kullanma; 'olasılık' de.",
          "Yalnız şu JSON'u döndür:",
          '{"secimler": [{"kod": "M3:ust", "gerekce": "en fazla 35 kelime"}, ...3 adet],'
          ' "elenenler": [{"mac": "M1", "neden": "en fazla 20 kelime"}, ...en fazla 3 adet]}']
    return "\n".join(L)


def ask_model(text: str, model: str, key: str) -> tuple[dict | None, float]:
    for _ in range(3):
        try:
            r = requests.post(OPENROUTER_URL, headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "messages": [{"role": "user", "content": text}],
                                    "temperature": 0.2, "max_tokens": 900, "usage": {"include": True}}, timeout=90)
            if r.status_code != 200:
                continue
            b = r.json()
            c = b["choices"][0]["message"]["content"] or ""
            j = json.loads(re.search(r"\{.*\}", c, re.S).group(0))
            return j, float((b.get("usage") or {}).get("cost") or 0)
        except Exception:
            continue
    return None, 0.0


CODE_WORDS = {"1X": "ev sahibinin kaybetmemesi", "X2": "deplasmanın kaybetmemesi", "kg_var": "iki takımın da gol atması",
              "kg_yok": "en az bir takımın gol atamaması"}  # "alt"/"ust" Türkçede kelime olarak da geçer; dönüştürülmez


def plain(text: str) -> str:
    """Modelin kaçırdığı seçenek kodlarını düz metne çevirir ('1X seçeneği' -> 'ev sahibinin kaybetmemesi')."""
    for code, words in CODE_WORDS.items():
        text = re.sub(rf"['\"]?\b{code}\b['\"]?(\s+(seçeneği|seçeneğini|seçeneğinin|tercihi|tercihini))?", words, text)
    return text


def validate(j: dict, cands: list[dict]) -> tuple[list[dict], list[dict]] | None:
    picks, used = [], set()
    for s in (j.get("secimler") or []):
        mt = re.fullmatch(r"M(\d+):(\w+)", str(s.get("kod", "")).strip())
        if not mt:
            continue
        i, code = int(mt.group(1)) - 1, mt.group(2)
        if not (0 <= i < len(cands)) or code not in cands[i]["good"] or i in used:
            continue
        why = plain(str(s.get("gerekce", "")).strip())
        if not why or BANNED.search(why.replace("İ", "i").lower()):
            continue
        used.add(i)
        picks.append({"i": i, "kod": code, "gerekce": why})
    if len(picks) < PICKS:
        return None
    elim = []
    for e in (j.get("elenenler") or [])[:3]:
        mt = re.fullmatch(r"M(\d+)", str(e.get("mac", "")).strip())
        why = plain(str(e.get("neden", "")).strip())
        if mt and 0 <= int(mt.group(1)) - 1 < len(cands) and why and not BANNED.search(why.lower()):
            elim.append({"i": int(mt.group(1)) - 1, "neden": why})
    return picks[:PICKS], elim


def choose_day(day: str, day_matches: list[dict], context_fn, recent_fn, model: str, key: str, log,
               today: str | None = None, feedback: list[str] | None = None) -> dict | None:
    cands = candidates(day_matches)[:RESEARCH_N + EXTRA_N]
    if len(cands) < PICKS:
        log(f"analiz üçlüsü {day}: yeterli aday yok ({len(cands)})")
        return None
    contexts = {}
    for c in cands:
        m = c["m"]
        try:
            ctx, _ = context_fn(m)
        except Exception:
            ctx = {}
        contexts[m["mac_id"]] = _ctx_lines(m, ctx, recent_fn(m))
    from concurrent.futures import ThreadPoolExecutor
    today = today or datetime.utcnow().strftime("%Y-%m-%d")
    with ThreadPoolExecutor(RESEARCH_N) as ex:
        found = list(ex.map(lambda c: research(c["m"], today, model, key), cands[:RESEARCH_N]))
    notes = {c["m"]["mac_id"]: t for c, (t, _) in zip(cands, found) if t}
    research_cost = sum(c_ for _, c_ in found)
    j, cost = ask_model(prompt(cands, contexts, notes, feedback), model, key)
    cost += research_cost
    res = validate(j or {}, cands)
    if not res:
        log(f"analiz üçlüsü {day}: model yanıtı geçersiz, sonraki çalışmada tekrar denenecek")
        return None
    picks, elim = res

    def item(c, extra):
        m = c["m"]
        return {"mac_id": m["mac_id"], "lig": m["lig"], "ev_sahibi": m["ev_sahibi"], "deplasman": m["deplasman"],
                "baslama_utc": m["baslama_utc"], **extra}

    rec = {
        "secimler": [item(cands[p["i"]], {"kod": p["kod"], "olasilik": round(cands[p["i"]]["good"][p["kod"]], 4),
                                          "gerekce": p["gerekce"]}) for p in picks],
        "elenenler": [item(cands[e["i"]], {"neden": e["neden"]}) for e in elim],
        "aday_sayisi": len(cands), "arastirilan": len(notes), "model": model, "maliyet_usd": round(cost, 5),
        "arastirma": notes,
        "kayit_utc": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    log(f"analiz üçlüsü {day}: " + ", ".join(f"{s['ev_sahibi']}-{s['deplasman']} {s['kod']}" for s in rec["secimler"])
        + f" (${cost:.4f})")
    return rec


def public(store: dict, results: dict, today: str, yesterday: str) -> dict:
    def day(d):
        rec = store[d]
        sel = []
        for s in rec["secimler"]:
            r = results.get(s["mac_id"])
            sel.append({**s, "skor": r["skor"] if r else None, "tuttu": settle(s["kod"], r["skor"]) if r else None})
        return {"tarih": d, "secimler": sel, "elenenler": rec.get("elenenler", []),
                "tutan": sum(x["tuttu"] is True for x in sel), "sonuclanan": sum(x["tuttu"] is not None for x in sel)}

    days = [day(d) for d in sorted(store)]
    done = [d for d in days if d["tarih"] < today and d["sonuclanan"] == len(d["secimler"]) > 0]
    return {
        "gunler": [d for d in days if d["tarih"] >= today],
        "dun": next((d for d in days if d["tarih"] == yesterday), None),
        "genel": {"gun": len(done), "tam_isabet_gun": sum(d["tutan"] == len(d["secimler"]) for d in done),
                  "tahmin": sum(len(d["secimler"]) for d in done), "tutan": sum(d["tutan"] for d in done)},
    }
