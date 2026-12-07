"""Günün Kombinasyonları: günün maçlarından üç hazır paket (Sağlam 3, Dengeli 4, Cesur 5 tercih).

Akış:
 1. Tercih olasılıkları (kod): piyasanın 1/X/2 + toplam gol olasılığından Poisson skor dağılımı; birleşik tercihler
    (ör. "ev sahibi kazanır ve en az 2 gol") bu dağılımdan hesaplanır. Ek veri/kredi gerekmez.
 2. Öğrenme (kod): her tercih türünün kendi kaydımızdaki gerçek isabeti beklenenle karşılaştırılır; yeterli örnek
    birikince olasılık o yönde (sınırlı) düzeltilir. Aynı karne yapay zekaya geri bildirim olarak verilir.
 3. Seçim (yapay zeka): adaylar + bağlam + Analiz Üçlüsü'nün o günkü internet araştırması + karne → model her paket
    için yalnız VERİLEN seçeneklerden seçer ve kısa bir mantık yazar. Yanıt geçersizse kural tabanlı seçim yapılır.
 4. Paketler günde bir kez seçilir, sonra değişmez; maç sonu skoruyla işaretlenir. Paket olasılığı = bacakların çarpımı
    (farklı maçlar bağımsız sayılır).
Uygulamada "kupon/oran/bahis" dili yok: paket, tercih, olasılık.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

import analiz_uclu as au

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "kombinasyonlar.json"
OPENROUTER_URL = au.OPENROUTER_URL
BANNED = au.BANNED

# Tercih türleri: kod -> (etiket, sonuç fonksiyonu (ev, dep) -> bool)
MARKETS = {
    "1": ("{ev} kazanır", lambda h, a: h > a),
    "X": ("Maç berabere biter", lambda h, a: h == a),
    "2": ("{dep} kazanır", lambda h, a: a > h),
    "1X": ("{ev} kazanır ya da maç berabere biter", lambda h, a: h >= a),
    "X2": ("{dep} kazanır ya da maç berabere biter", lambda h, a: a >= h),
    "12": ("Maç berabere bitmez, bir takım kazanır", lambda h, a: h != a),
    "ust15": ("Maçta toplam 2 veya daha fazla gol olur", lambda h, a: h + a >= 2),
    "ust": ("Maçta toplam 3 veya daha fazla gol olur", lambda h, a: h + a >= 3),
    "alt": ("Maçta toplam en fazla 2 gol olur (0, 1 ya da 2)", lambda h, a: h + a <= 2),
    "alt35": ("Maçta toplam en fazla 3 gol olur (0 ile 3 arası)", lambda h, a: h + a <= 3),
    "kg_var": ("İki takım da en az 1 gol atar", lambda h, a: h > 0 and a > 0),
    "kg_yok": ("Takımlardan en az biri gol atamaz", lambda h, a: h == 0 or a == 0),
    "ev_gol": ("{ev} en az 1 gol atar", lambda h, a: h > 0),
    "dep_gol": ("{dep} en az 1 gol atar", lambda h, a: a > 0),
    "1_ust15": ("{ev} kazanır ve maçta toplam 2 veya daha fazla gol olur", lambda h, a: h > a and h + a >= 2),
    "2_ust15": ("{dep} kazanır ve maçta toplam 2 veya daha fazla gol olur", lambda h, a: a > h and h + a >= 2),
    "1_kg": ("{ev} kazanır ve iki takım da en az 1 gol atar", lambda h, a: h > a and a > 0),
    "2_kg": ("{dep} kazanır ve iki takım da en az 1 gol atar", lambda h, a: a > h and h > 0),
    "kg_ust": ("İki takım da en az 1 gol atar ve maçta toplam 3 veya daha fazla gol olur", lambda h, a: h > 0 and a > 0 and h + a >= 3),
    "1X_ust15": ("{ev} kazanır ya da berabere biter; maçta toplam 2 veya daha fazla gol olur", lambda h, a: h >= a and h + a >= 2),
    "X2_ust15": ("{dep} kazanır ya da berabere biter; maçta toplam 2 veya daha fazla gol olur", lambda h, a: a >= h and h + a >= 2),
    "1_fark2": ("{ev} en az 2 gol farkla kazanır", lambda h, a: h - a >= 2),
    "2_fark2": ("{dep} en az 2 gol farkla kazanır", lambda h, a: a - h >= 2),
}

# Paketler: bacak sayısı ve her bacağın olasılık bandı.
PACKAGES = {
    "saglam": {"ad": "Sağlam", "n": 3, "band": (0.72, 0.93)},
    "dengeli": {"ad": "Dengeli", "n": 4, "band": (0.55, 0.78)},
    "cesur": {"ad": "Cesur", "n": 5, "band": (0.33, 0.60)},
}
MAX_MATCHES = 14          # modele gösterilen en fazla maç (öncelik sırasıyla)
OPTS_PER_PACKAGE = 4      # her maç için paket başına en fazla seçenek
LEARN_DAYS = 60           # öğrenme penceresi
LEARN_MIN_N = 25          # düzeltme için en az örnek
LEARN_K = 40              # küçültme (az örnekte düzeltme zayıf kalır)
LEARN_CLIP = (0.85, 1.12)


# ------------------------------------------------------------------ olasılıklar

def match_probs(m: dict) -> dict[str, float] | None:
    if m.get("durum") != "ok" or not m.get("olasiliklar"):
        return None
    p = m["olasiliklar"]
    ou = (m.get("alt_ust") or {}).get("olasiliklar") or {}
    lh, la = au.fit_lambdas(p, ou.get("ust"))
    g = au._grid(lh, la)
    n = len(g)
    tot = sum(g[i][j] for i in range(n) for j in range(n))
    out = {code: sum(g[i][j] for i in range(n) for j in range(n) if fn(i, j)) / tot for code, (_, fn) in MARKETS.items()}
    # Tek tercihlerde piyasanın kendi olasılığı daha doğrudur.
    out.update({"1": p["1"], "X": p["X"], "2": p["2"], "1X": p["1"] + p["X"], "X2": p["X"] + p["2"],
                "12": p["1"] + p["2"]})
    if ou.get("ust") is not None:
        out["ust"], out["alt"] = ou["ust"], 1 - ou["ust"]
    out["_lambda"] = (round(lh, 2), round(la, 2))
    return out


def settle(code: str, skor: str | None) -> bool | None:
    try:
        h, a = (int(x) for x in str(skor).split("-"))
    except (ValueError, AttributeError):
        return None
    mk = MARKETS.get(code)
    return mk[1](h, a) if mk else None


def label(code: str, m: dict) -> str:
    return MARKETS[code][0].format(ev=m["ev_sahibi"], dep=m["deplasman"])


# ------------------------------------------------------------------ öğrenme: kendi karnemiz

def graded_legs(stores: list[dict], results: dict, today: str, days: int = LEARN_DAYS) -> list[tuple[str, float, bool]]:
    """Son N günün sonuçlanmış tercihleri: (kod, verdiğimiz olasılık, tuttu)."""
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    out = []
    for store, kind in stores:
        for d, rec in store.items():
            if d < since or d >= today:
                continue
            legs = rec.get("secimler", []) if kind == "uclu" else [
                leg for pk in (rec.get("paketler") or {}).values() for leg in pk.get("secimler", [])]
            seen = set()
            for leg in legs:
                key = (leg["mac_id"], leg["kod"])
                if key in seen:
                    continue
                seen.add(key)
                r = results.get(leg["mac_id"])
                ok = settle(leg["kod"], r["skor"]) if r else None
                if ok is not None:
                    out.append((leg["kod"], float(leg.get("olasilik_ham", leg["olasilik"])), ok))
    return out


def learn(legs: list[tuple[str, float, bool]]) -> dict[str, dict]:
    """Tercih türü başına karne ve olasılık düzeltme katsayısı."""
    by: dict[str, list] = {}
    for code, p, ok in legs:
        s = by.setdefault(code, [0, 0, 0.0])
        s[0] += 1
        s[1] += ok
        s[2] += p
    out = {}
    for code, (n, hits, exp) in by.items():
        f = 1.0
        if n >= LEARN_MIN_N:
            f = (hits + LEARN_K * exp / n) / (exp + LEARN_K * exp / n)
            f = max(LEARN_CLIP[0], min(LEARN_CLIP[1], f))
        out[code] = {"n": n, "tutan": hits, "beklenen": round(exp, 1), "katsayi": round(f, 3)}
    return out


def feedback_lines(stats: dict[str, dict], pkg_hist: list[str]) -> list[str]:
    lines = []
    for code, s in sorted(stats.items(), key=lambda x: -x[1]["n"]):
        if s["n"] < 5:
            continue
        lines.append(f"- {MARKETS[code][0].format(ev='ev sahibi', dep='deplasman') if code in MARKETS else code}: "
                     f"{s['n']} tercihin {s['tutan']}'i tuttu (olasılıklara göre beklenen {s['beklenen']})")
    return lines + pkg_hist


# ------------------------------------------------------------------ adaylar

def build_candidates(day_matches: list[dict], stats: dict[str, dict]) -> list[dict]:
    cands = []
    for m in day_matches:
        probs = match_probs(m)
        if not probs:
            continue
        adj = {}
        for code in MARKETS:
            f = (stats.get(code) or {}).get("katsayi", 1.0)
            adj[code] = min(0.97, probs[code] * f)
        cands.append({"m": m, "ham": probs, "p": adj, "prio": au.LEAGUE_PRIORITY.get(m["lig"], 1)})
    cands.sort(key=lambda c: (-c["prio"], c["m"]["baslama_utc"]))
    # Kullanıcının tanıdığı maçlar: yeterince büyük lig maçı varsa alt lig/erken tur kupa maçları havuza girmez.
    major = [c for c in cands if c["prio"] >= 5]
    if len(major) >= 8:
        cands = major
    return cands[:MAX_MATCHES]


def package_options(c: dict, pkg: dict) -> dict[str, float]:
    lo, hi = pkg["band"]
    opts = {k: v for k, v in c["p"].items() if lo <= v <= hi}
    return dict(sorted(opts.items(), key=lambda x: -x[1])[:OPTS_PER_PACKAGE])


def prompt(cands, contexts, notes, feedback) -> str:
    L = ["Bugünün maçları, bağlamları ve her paket için hesapladığımız seçenekler aşağıda.", ""]
    for i, c in enumerate(cands, 1):
        m = c["m"]
        L.append(f"[M{i}] {m['ev_sahibi']} - {m['deplasman']} ({m['lig']}, {m['baslama_utc'][11:16]} UTC), "
                 f"beklenen gol {c['ham']['_lambda'][0]}-{c['ham']['_lambda'][1]}")
        for key, pkg in PACKAGES.items():
            opts = package_options(c, pkg)
            if opts:
                L.append(f"   {pkg['ad']} için: " + "; ".join(
                    f"M{i}:{k} = {label(k, m)} (%{v * 100:.0f})" for k, v in opts.items()))
        for line in contexts.get(m["mac_id"], []):
            L.append(f"   - {line}")
        note = notes.get(m["mac_id"])
        if note:
            L.append("   Güncel araştırma (internet):")
            L += [f"     {ln.strip()}" for ln in note.splitlines() if ln.strip()][:12]
    if feedback:
        L += ["", "Kendi geçmiş karnen (son 60 gün; bundan ders çıkar, tutmayan tercih türlerinde daha seçici ol):"]
        L += feedback
    L += ["",
          "Sen deneyimli bir futbol analistisin. Üç hazır paket oluştur:",
          f"- saglam: {PACKAGES['saglam']['n']} tercih, yalnız 'Sağlam için' seçeneklerinden; amaç hepsinin birlikte "
          "gerçekleşmesi. En güvenilir tercihleri seç.",
          f"- dengeli: {PACKAGES['dengeli']['n']} tercih, yalnız 'Dengeli için' seçeneklerinden.",
          f"- cesur: {PACKAGES['cesur']['n']} tercih, yalnız 'Cesur için' seçeneklerinden; daha düşük olasılıklı ama "
          "bugünkü duruma göre gerçekçi tercihler.",
          "- Bir paketteki tercihler FARKLI maçlardan olmalı. Paketler arasında aynı maç kullanılabilir.",
          "- Güncel araştırmadaki eksikleri, rotasyonu, formu, motivasyonu ve yorgunluğu bizim olasılıklarla birleştir. "
          "Kilit eksikleri ya da rotasyon riski olan favorinin galibiyetini Sağlam pakete koyma.",
          "- Yalnız verilen seçenek kodlarını kullan; yeni seçenek ya da olasılık uydurma.",
          "- Her paket için 'mantik' yaz: NEDEN bu tercihler? Bağlamdan ve güncel araştırmadan 1-2 somut gerekçe ver "
          "(ör. 'Sevilla evinde son 5 maçta kaybetmedi, Málaga'nın üç eksiği var; Kasımpaşa-Göztepe maçlarında iki "
          "takım da son haftalarda sık gol buluyor'). Tercihleri tek tek sayma, liste yapma. En fazla 30 kelime, akıcı "
          "Türkçe. Gol sayısı geçen tercihler iki takımın TOPLAM golüdür; bir takımın attığı gol gibi yazma. "
          "Gerekçede 'kaybetmez', 'beraberlik olmaz', 'üst', 'alt', 'KG' gibi kısaltma ya da bülten dili kullanma; "
          "tercihleri yukarıdaki açık adlarıyla an.",
          "- Yalnız verilen bilgileri kullan; verilmeyen oyuncu, sakatlık ya da istatistik uydurma; seçenek kodlarını yazma.",
          "- 'kupon', 'banko', 'iddaa', 'bahis', 'oran' kelimelerini kullanma.",
          "Yalnız şu JSON'u döndür:",
          '{"saglam": {"secimler": ["M2:1X_ust15", "M5:ust15", "M7:1X"], "mantik": "..."},'
          ' "dengeli": {"secimler": [4 kod], "mantik": "..."}, "cesur": {"secimler": [5 kod], "mantik": "..."}}']
    return "\n".join(L)


def ask(text: str, model: str, key: str, log=print) -> tuple[dict | None, float]:
    cost = 0.0
    for attempt in range(3):
        try:
            r = requests.post(OPENROUTER_URL, headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "messages": [{"role": "user", "content": text}],
                                    "temperature": 0.2, "max_tokens": 4000, "reasoning": {"effort": "low"},
                                    "usage": {"include": True}}, timeout=120)
            if r.status_code != 200:
                log(f"kombinasyon modeli HTTP {r.status_code}: {r.text[:200]}")
                continue
            b = r.json()
            cost += float((b.get("usage") or {}).get("cost") or 0)
            c = b["choices"][0]["message"]["content"] or ""
            return json.loads(re.search(r"\{.*\}", c, re.S).group(0)), cost
        except Exception as e:
            log(f"kombinasyon modeli yanıtı okunamadı (deneme {attempt + 1}): {type(e).__name__}")
            continue
    return None, cost


def _clean(text: str) -> str | None:
    t = au.plain(str(text or "").strip())
    for code in sorted(MARKETS, key=len, reverse=True):
        if "_" in code and code in t:
            return None
    if not t or BANNED.search(t.replace("İ", "i").lower()):
        return None
    return t[:240]


def fill_package(key: str, legs: list[tuple[int, str]], cands: list[dict]) -> list[tuple[int, str]] | None:
    """Modelin geçerli seçimlerini korur, eksik kalan bacakları kural tabanlı seçimle (farklı maçlardan) tamamlar."""
    pkg = PACKAGES[key]
    used = {i for i, _ in legs}
    for i, code in rule_package_all(key, cands):
        if len(legs) >= pkg["n"]:
            break
        if i not in used:
            legs.append((i, code))
            used.add(i)
    return legs if len(legs) >= pkg["n"] else None


def validate_package(key: str, raw: dict, cands: list[dict]) -> list[tuple[int, str]] | None:
    pkg = PACKAGES[key]
    legs, used = [], set()
    for s in (raw or {}).get("secimler") or []:
        mt = re.fullmatch(r"M(\d+):(\w+)", str(s).strip())
        if not mt:
            continue
        i, code = int(mt.group(1)) - 1, mt.group(2)
        if not (0 <= i < len(cands)) or i in used or code not in package_options(cands[i], pkg):
            continue
        used.add(i)
        legs.append((i, code))
    return legs[:pkg["n"]]


def rule_package_all(key: str, cands: list[dict]) -> list[tuple[int, str]]:
    pkg = PACKAGES[key]
    best = []
    for i, c in enumerate(cands):
        opts = package_options(c, pkg)
        if opts:
            code, p = next(iter(opts.items()))
            best.append((p, i, code))
    best.sort(reverse=True)
    return [(i, code) for _, i, code in best]


def rule_package(key: str, cands: list[dict]) -> list[tuple[int, str]] | None:
    """Yedek: her maçtan bandın en olası seçeneği, olasılık sırasıyla (Sağlam en yüksekler, diğerleri bant içi)."""
    pkg = PACKAGES[key]
    best = []
    for i, c in enumerate(cands):
        opts = package_options(c, pkg)
        if opts:
            code, p = next(iter(opts.items()))
            best.append((p, i, code))
    best.sort(reverse=True)
    return [(i, code) for _, i, code in best[:pkg["n"]]] if len(best) >= pkg["n"] else None


# ------------------------------------------------------------------ günlük seçim

def package_history(store: dict, results: dict, today: str, days: int = 30) -> list[str]:
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    lines = []
    for key, pkg in PACKAGES.items():
        done = won = 0
        for d, rec in store.items():
            if not (since <= d < today):
                continue
            legs = ((rec.get("paketler") or {}).get(key) or {}).get("secimler") or []
            res = [settle(x["kod"], (results.get(x["mac_id"]) or {}).get("skor")) for x in legs]
            if legs and all(r is not None for r in res):
                done += 1
                won += all(res)
        if done:
            lines.append(f"- {pkg['ad']} paket: {done} günün {won}'inde tamamen tuttu")
    return lines


def choose_day(day: str, day_matches: list[dict], context_fn, recent_fn, notes: dict[str, str], stats: dict,
               feedback: list[str], model: str, key: str, log) -> dict | None:
    cands = build_candidates(day_matches, stats)
    if len(cands) < PACKAGES["cesur"]["n"]:
        log(f"kombinasyon {day}: yeterli maç yok ({len(cands)})")
        return None
    contexts = {}
    for c in cands:
        try:
            ctx, _ = context_fn(c["m"])
        except Exception:
            ctx = {}
        try:
            recent = recent_fn(c["m"])
        except Exception:
            recent = {}
        contexts[c["m"]["mac_id"]] = au._ctx_lines(c["m"], ctx, recent)
    j, cost = ask(prompt(cands, contexts, notes, feedback), model, key, log) if key else (None, 0.0)
    if key and j is None:
        log(f"kombinasyon {day}: model yanıt vermedi, kural tabanlı seçim")
    packages = {}
    for pk in PACKAGES:
        raw = (j or {}).get(pk) or {}
        ai_legs = validate_package(pk, raw, cands) if j is not None else []
        n = PACKAGES[pk]["n"]
        source = "yapay_zeka" if len(ai_legs) >= n else ("yapay_zeka+kural" if ai_legs else "kural")
        if j is not None and len(ai_legs) < n:
            log(f"kombinasyon {day} {pk}: modelin {len(ai_legs)}/{n} seçimi geçerli {raw.get('secimler')}")
        legs = fill_package(pk, ai_legs, cands)
        # Mantık cümlesi yalnız paketin tamamı modelin seçimiyse gösterilir (aksi halde seçimle çelişebilir).
        mantik = _clean(raw.get("mantik")) if source == "yapay_zeka" else None
        if source == "yapay_zeka" and not mantik:
            log(f"kombinasyon {day} {pk}: mantık cümlesi reddedildi: {str(raw.get('mantik'))[:120]}")
        if not legs:
            continue
        sel = []
        joint = 1.0
        for i, code in legs:
            m = cands[i]["m"]
            p = cands[i]["p"][code]
            joint *= p
            sel.append({"mac_id": m["mac_id"], "lig": m["lig"], "ev_sahibi": m["ev_sahibi"], "deplasman": m["deplasman"],
                        "baslama_utc": m["baslama_utc"], "kod": code, "etiket": label(code, m),
                        "olasilik": round(p, 4), "olasilik_ham": round(cands[i]["ham"][code], 4)})
        packages[pk] = {"ad": PACKAGES[pk]["ad"], "secimler": sel, "olasilik": round(joint, 4),
                        "mantik": mantik, "kaynak": source}
    if not packages:
        return None
    rec = {"paketler": packages, "aday_mac": len(cands), "model": model, "maliyet_usd": round(cost, 5),
           "ogrenme": {k: v for k, v in stats.items() if v["katsayi"] != 1.0},
           "kayit_utc": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}
    log(f"kombinasyon {day}: " + " | ".join(
        f"{p['ad']} %{p['olasilik'] * 100:.0f} ({p['kaynak']})" for p in packages.values()) + f" (${cost:.4f})")
    return rec


def public(store: dict, results: dict, today: str, yesterday: str) -> dict:
    def day(d):
        out = {}
        for key, pk in (store[d].get("paketler") or {}).items():
            sel = []
            for s in pk["secimler"]:
                r = results.get(s["mac_id"])
                sel.append({k: v for k, v in s.items() if k != "olasilik_ham"} |
                           {"skor": r["skor"] if r else None, "tuttu": settle(s["kod"], r["skor"]) if r else None})
            done = all(x["tuttu"] is not None for x in sel)
            out[key] = {**{k: v for k, v in pk.items() if k != "secimler"}, "secimler": sel,
                        "tuttu": (all(x["tuttu"] for x in sel) if done else None),
                        "tutan": sum(x["tuttu"] is True for x in sel)}
        return {"tarih": d, "paketler": out}

    days = [day(d) for d in sorted(store)]
    done_days = [d for d in days if d["tarih"] < today]
    genel = {}
    for key in PACKAGES:
        fin = [d["paketler"][key]["tuttu"] for d in done_days if key in d["paketler"]
               and d["paketler"][key]["tuttu"] is not None]
        genel[key] = {"gun": len(fin), "tuttu": sum(fin)}
    return {"gunler": [d for d in days if d["tarih"] >= today],
            "dun": next((d for d in days if d["tarih"] == yesterday), None),
            "genel": genel}
