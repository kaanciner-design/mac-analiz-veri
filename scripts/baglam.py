"""Maç bağlamı: olgu katmanı + kural tabanlı eleme. Yapay zeka KULLANMAZ.

Kaynaklar (ücretsiz, resmi olmayan uç noktalar; biri çökerse o olgu boş kalır, akış durmaz):
- ESPN puan durumu: sıra, puan, oynanan maç, bölge notu (Champions League / Europa League / Relegation ...)
- FotMob takım verisi: tüm turnuvalardaki fikstür (Avrupa maçı → rotasyon riski), sakat/cezalı oyuncular,
  oyuncu önemi (takımın puan/gol/asist ilk 3'ü veya kadronun en değerli 5 oyuncusu)

Olasılığı DEĞİŞTİRMEZ. Sadece etiket, eleme nedeni ve "sürpriz ihtimali" notu üretir; etkileri
arşivde ölçülüp kanıtlanmadan tahmin hesabına girmez (data/baglam/secim_kaydi.json bu ölçüm için).
"""

from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
BAGLAM_DIR = ROOT / "data" / "baglam"
TEAM_MAP = BAGLAM_DIR / "fotmob_takimlar.json"     # Odds API takım adı -> FotMob takım kimliği
TEAM_CACHE = BAGLAM_DIR / "fotmob_onbellek.json"   # FotMob takım verisinden çıkarılan özet (ham veri saklanmaz)
SELECTION_LOG = BAGLAM_DIR / "secim_kaydi.json"    # her maçın etiket/eleme durumu (ölçüm için)

ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings"
FOTMOB_SEARCH = "https://www.fotmob.com/api/data/search/suggest"
FOTMOB_TEAM = "https://www.fotmob.com/api/data/teams"
UA = {"User-Agent": "Mozilla/5.0 (compatible; mac-analiz/1.0)"}

# Puan durumu yalnız lig maçları için anlamlı.
DOMESTIC_ESPN = {
    "soccer_turkey_super_league": "tur.1",
    "soccer_epl": "eng.1",
    "soccer_spain_la_liga": "esp.1",
    "soccer_italy_serie_a": "ita.1",
    "soccer_germany_bundesliga": "ger.1",
    "soccer_france_ligue_one": "fra.1",
    "soccer_england_league1": "eng.3",
    "soccer_england_league2": "eng.4",
    "soccer_spain_segunda_division": "esp.2",
    "soccer_brazil_campeonato": "bra.1",
}

TEAM_CACHE_HOURS = 6          # FotMob takım özeti bu kadar saat taze sayılır (sadece-AI çalışmaları tekrar çekmesin)
MAP_RETRY_DAYS = 7            # bulunamayan takım eşlemesi bu kadar gün sonra yeniden denenir
ROTATION_DAYS = 3             # maçtan sonraki bu kadar gün içinde Avrupa maçı → rotasyon riski
TITLE_RACE_POINTS = 3         # lider/ikinci arasında bu kadar puan fark varsa şampiyonluk yarışı "sıkı"
RELEGATION_PRESSURE_POINTS = 3  # küme hattına bu kadar puan yakın (veya içinde) → küme baskısı
LATE_SEASON_GAMES = 6         # son bu kadar maçta, ligde kalmayı garantilememiş her takım küme baskısında sayılır
KEY_ABSENCE_LIMIT = 2         # favorinin bu kadar önemli oyuncusu yoksa elenir
EUROPEAN = re.compile(r"champions league|europa league|conference league", re.I)

_SESSION = requests.Session()


def _log(msg: str) -> None:
    print(f"[baglam] {msg}", flush=True)


def _get(url: str, params: dict | None = None, timeout: int = 20):
    for attempt in range(2):
        try:
            r = _SESSION.get(url, params=params, headers=UA, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            _log(f"HTTP {r.status_code}: {url}")
        except Exception as e:  # ağ hatası olgu eksikliğidir, akışı durdurmaz
            _log(f"istek hatası {type(e).__name__}: {url}")
        time.sleep(1 + attempt)
    return None


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def fold(name: str) -> str:
    s = unicodedata.normalize("NFKD", name.replace("ı", "i").replace("İ", "I")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    drop = {"fc", "sk", "fk", "ac", "as", "sc", "cf", "afc", "ssc", "us", "rc", "club", "de", "calcio", "the",
            "jk", "spor"}
    return " ".join(w for w in s.split() if w not in drop)


def similarity(a: str, b: str) -> float:
    fa, fb = fold(a), fold(b)
    if not fa or not fb:
        return 0.0
    if fa == fb:
        return 1.0
    if fa in fb or fb in fa:  # "Brighton" / "Brighton Hove Albion": yüksek ama birebir eşleşmenin altında
        return 0.75 + 0.2 * min(len(fa), len(fb)) / max(len(fa), len(fb))
    return difflib.SequenceMatcher(None, fa, fb).ratio()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# ------------------------------------------------------------------ puan durumu (ESPN)

def _zone_kind(note: str | None) -> str | None:
    n = (note or "").lower()
    if "relegat" in n or "descenso" in n:
        return "kume"
    if any(k in n for k in ("champions league", "europa", "conference", "promotion", "libertadores",
                            "sudamericana")):
        return "avrupa"
    return None


def league_table(slug: str) -> list[dict] | None:
    data = _get(ESPN_STANDINGS.format(slug=slug))
    try:
        entries = data["children"][0]["standings"]["entries"]
    except Exception:
        return None
    rows = []
    for e in entries:
        st = {a["name"]: a.get("value") for a in e.get("stats", [])}
        try:
            rows.append({"takim": e["team"]["displayName"], "sira": int(st["rank"]), "puan": int(st["points"]),
                         "oynanan": int(st["gamesPlayed"]), "bolge": _zone_kind((e.get("note") or {}).get("description"))})
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda r: r["sira"])
    return rows or None


def standing_facts(table: list[dict], team: str) -> dict | None:
    """Takımın puan durumundan hesaplanan olgular. Kalan maç × 3 ile matematiksel durumlar."""
    best = max(table, key=lambda r: similarity(team, r["takim"]), default=None)
    if not best or similarity(team, best["takim"]) < 0.55:
        return None
    n = len(table)
    total_games = 2 * (n - 1)
    rem = {r["takim"]: max(0, total_games - r["oynanan"]) for r in table}
    maxp = {r["takim"]: r["puan"] + 3 * rem[r["takim"]] for r in table}
    me = best
    others = [r for r in table if r is not me]
    rel_rows = [r for r in table if r["bolge"] == "kume"]
    eur_rows = [r for r in table if r["bolge"] == "avrupa"]
    rel_count = len(rel_rows)
    leader = table[0]
    second = table[1] if n > 1 else None

    f = {
        "sira": me["sira"], "takim_sayisi": n, "puan": me["puan"], "kalan_mac": rem[me["takim"]],
        "lidere_fark": leader["puan"] - me["puan"],
    }
    # Şampiyonluk
    rivals_max = max((maxp[r["takim"]] for r in others), default=0)
    f["sampiyonlugu_garantiledi"] = me["sira"] == 1 and me["puan"] > rivals_max
    if me["sira"] == 1 and second:
        f["ikinciye_fark"] = me["puan"] - second["puan"]
    f["sampiyonluk_yarisi"] = (me["sira"] == 1 and second is not None and me["puan"] - second["puan"] <= TITLE_RACE_POINTS) \
        or (me["sira"] > 1 and leader["puan"] - me["puan"] <= TITLE_RACE_POINTS)
    # Avrupa / üst sıralar
    if eur_rows:
        last_eur = max(eur_rows, key=lambda r: r["sira"])
        f["avrupa_hattina_fark"] = last_eur["puan"] - me["puan"]  # artı: hattın gerisinde
        f["avrupa_imkansiz"] = me["bolge"] != "avrupa" and maxp[me["takim"]] < last_eur["puan"]
    # Küme
    if rel_count:
        first_rel = min(rel_rows, key=lambda r: r["sira"])
        safe_rows = [r for r in table if r["sira"] == first_rel["sira"] - 1]
        last_safe = safe_rows[0] if safe_rows else None
        f["kume_hattina_fark"] = me["puan"] - first_rel["puan"]  # artı: hattın önünde
        # En az rel_count takım bu takımı kesin geçemiyorsa ligde kalmayı garantilemiştir.
        can_reach = sum(1 for r in others if maxp[r["takim"]] >= me["puan"])
        f["ligde_kalmayi_garantiledi"] = can_reach <= n - rel_count - 1
        # Bu takımın en iyi ihtimalle ulaşabileceği puandan fazlasına sahip takım sayısı güvenli bölgeyi doldurduysa düştü.
        above = sum(1 for r in others if r["puan"] > maxp[me["takim"]])
        f["matematiksel_dustu"] = above >= n - rel_count
        gap_to_safety = (last_safe["puan"] - me["puan"]) if (last_safe and me["bolge"] == "kume") else None
        in_or_near = (me["bolge"] == "kume" or f["kume_hattina_fark"] <= RELEGATION_PRESSURE_POINTS
                      or (rem[me["takim"]] <= LATE_SEASON_GAMES and not f["ligde_kalmayi_garantiledi"]))
        f["kume_baskisi"] = bool(in_or_near and not f["matematiksel_dustu"] and not f["ligde_kalmayi_garantiledi"])
        if gap_to_safety is not None:
            f["kurtulusa_fark"] = gap_to_safety
    else:
        f["ligde_kalmayi_garantiledi"] = False
        f["matematiksel_dustu"] = False
        f["kume_baskisi"] = False
    f["hedefi_kalmadi"] = bool(
        f.get("sampiyonlugu_garantiledi")
        or (f.get("ligde_kalmayi_garantiledi") and f.get("avrupa_imkansiz") and not f.get("sampiyonluk_yarisi"))
        or f.get("matematiksel_dustu")
    )
    return f


# ------------------------------------------------------------------ FotMob: eşleme, fikstür, eksikler

def _fotmob_search(name: str) -> int | None:
    for term in (name, fold(name)):
        data = _get(FOTMOB_SEARCH, {"term": term, "lang": "en"})
        if not data:
            continue
        cands = [s for grp in data for s in grp.get("suggestions", []) if s.get("type") == "team"]
        scored = sorted(((similarity(name, c.get("name", "")), c) for c in cands), key=lambda x: -x[0])
        if scored and scored[0][0] >= 0.6:
            return int(scored[0][1]["id"])
    return None


def fotmob_team_id(name: str, tmap: dict, now: datetime) -> int | None:
    e = tmap.get(name)
    if e and e.get("id"):
        return e["id"]
    if e and e.get("denendi") and now - _parse(e["denendi"]) < timedelta(days=MAP_RETRY_DAYS):
        return None
    tid = _fotmob_search(name)
    tmap[name] = {"id": tid, "denendi": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    return tid


def _player_key_set(team: dict) -> set[int]:
    """Önemli oyuncular: puan/gol/asist sıralamasında ilk 3 veya kadronun en değerli 5 oyuncusu."""
    keys: set[int] = set()
    tp = (team.get("overview") or {}).get("topPlayers") or {}
    for cat in ("byRating", "byGoals", "byAssists"):
        for p in ((tp.get(cat) or {}).get("players") or [])[:3]:
            if p.get("id"):
                keys.add(int(p["id"]))
    members = []
    for grp in ((team.get("squad") or {}).get("squad") or []):
        if grp.get("title") == "coach":
            continue
        members += grp.get("members") or []
    for p in sorted(members, key=lambda m: m.get("transferValue") or 0, reverse=True)[:5]:
        if p.get("id"):
            keys.add(int(p["id"]))
    return keys


def team_summary(tid: int) -> dict | None:
    """FotMob takım verisinden yalnız ihtiyacımız olan özet (ham veri saklanmaz)."""
    team = _get(FOTMOB_TEAM, {"id": tid, "ccode3": "TUR"})
    if not team:
        return None
    keys = _player_key_set(team)
    absent = []
    for u in ((team.get("overview") or {}).get("lastLineupStats") or {}).get("unavailable") or []:
        un = u.get("unavailability") or {}
        absent.append({
            "ad": u.get("name"), "tur": un.get("type"),  # injury / suspension / ...
            "donus": un.get("expectedReturn"), "onemli": int(u.get("id") or 0) in keys,
        })
    fixtures = []
    for fx in (((team.get("fixtures") or {}).get("allFixtures") or {}).get("fixtures") or []):
        st = fx.get("status") or {}
        if st.get("finished") or st.get("cancelled") or not st.get("utcTime"):
            continue
        fixtures.append({"utc": st["utcTime"], "turnuva": (fx.get("tournament") or {}).get("name"),
                         "ev": (fx.get("home") or {}).get("name"), "dep": (fx.get("away") or {}).get("name"),
                         "tarih_belirsiz": bool(st.get("matchDateTbd"))})
    return {"eksikler": absent, "fikstur": fixtures[:12]}


# ------------------------------------------------------------------ olgular ve eleme

def _team_facts(name: str, kickoff: datetime, table: list[dict] | None, summary: dict | None) -> dict:
    f: dict = {"takim": name}
    if table:
        sf = standing_facts(table, name)
        if sf:
            f["puan_durumu"] = sf
    if summary:
        f["eksikler"] = summary["eksikler"]
        f["onemli_eksik_sayisi"] = sum(1 for a in summary["eksikler"] if a["onemli"])
        nxt = None
        for fx in summary["fikstur"]:
            t = _parse(fx["utc"])
            if kickoff + timedelta(hours=3) < t <= kickoff + timedelta(days=ROTATION_DAYS) and not fx["tarih_belirsiz"] \
                    and EUROPEAN.search(fx["turnuva"] or ""):
                nxt = fx
                break
        if nxt:
            days = max(1, round((_parse(nxt["utc"]) - kickoff).total_seconds() / 86400))
            rakip = nxt["dep"] if similarity(name, nxt["ev"] or "") >= similarity(name, nxt["dep"] or "") else nxt["ev"]
            f["rotasyon_riski"] = {"gun": days, "turnuva": nxt["turnuva"], "rakip": rakip}
    return f


def _absence_text(team: dict) -> str:
    names = [a["ad"] for a in team.get("eksikler", []) if a["onemli"]][:3]
    return ", ".join(names)


def decide(m: dict, ctx: dict, band: tuple[float, float], net_favorite: float) -> dict:
    """Kural tabanlı karar: olasılık bandı + eleme kuralları. Olasılık değiştirilmez."""
    out = {"net_favori": False, "aday": False, "elenme_nedeni": None, "elenme_kodlari": [], "elenme": [],
           "surpriz_ihtimali": None}
    if m.get("durum") != "ok" or not m.get("olasiliklar") or not m.get("tahmin"):
        return out
    p = m["olasiliklar"][m["tahmin"]]
    if p >= net_favorite:
        out["net_favori"] = True
    lo, hi = band
    in_band = lo <= p <= hi and m["tahmin"] != "X"
    fav_key, opp_key = ("ev_sahibi", "deplasman") if m["tahmin"] == "1" else ("deplasman", "ev_sahibi")
    fav, opp = ctx.get(fav_key) or {}, ctx.get(opp_key) or {}
    # (kod, Türkçe metin, uygulamanın kendi dilinde kurabilmesi için yapılandırılmış veri)
    reasons: list[tuple[str, str, dict]] = []
    if m["tahmin"] != "X":
        rot = fav.get("rotasyon_riski")
        fav_st = fav.get("puan_durumu") or {}
        # Sıkı şampiyonluk yarışındaki favori lig maçında rotasyona gitmez; o durumda eleme yok.
        if rot and not fav_st.get("sampiyonluk_yarisi"):
            reasons.append(("rotasyon_riski",
                            f"Rotasyon riski: {fav['takim']} {rot['gun']} gün sonra {rot['turnuva']} maçına çıkıyor",
                            {"takim": fav_key, "gun": rot["gun"], "turnuva": rot["turnuva"]}))
        # Motivasyon farkı ve önemli eksikler ELEME değil: 25.303 tarihsel + 459 güncel maçta piyasanın bunları zaten
        # fiyatladığı ölçüldü (data/rapor/BAGLAM_ANALIZ.md). Ekranda ve yorumda bilgi olarak kalır.
        # Rotasyon riski ölçülemedi (geçmiş Avrupa fikstürü yok); canlı kayıtla ölçülene kadar eleme olarak kalır.
    if reasons:
        out["elenme_kodlari"] = [c for c, _, _ in reasons]
        out["elenme"] = [{"kod": c, **d} for c, _, d in reasons]
        out["elenme_nedeni"] = "; ".join(t for _, t, _ in reasons)
        # Sürpriz notu: rotasyon riskine ek olarak önemli eksik ya da motivasyon farkı da varsa (bilgi amaçlı).
        opp_st = opp.get("puan_durumu") or {}
        fav_st = fav.get("puan_durumu") or {}
        extra = []
        if (fav.get("onemli_eksik_sayisi") or 0) >= KEY_ABSENCE_LIMIT:
            extra.append(f"{fav['takim']} kadrosunda {_absence_text(fav)} yok ya da şüpheli")
        if fav_st.get("hedefi_kalmadi") and opp_st.get("kume_baskisi"):
            extra.append(f"{fav['takim']} için ligde hedef kalmadı, {opp['takim']} küme baskısında")
        if extra:
            out["surpriz_ihtimali"] = "; ".join([out["elenme_nedeni"]] + extra)
    out["aday"] = in_band and not reasons
    return out


class Context:
    """Bir çalışma için bağlam. Ağ istekleri önbellekli; hata durumunda olgular boş kalır."""

    def __init__(self, now: datetime):
        self.now = now
        self.tables: dict[str, list[dict] | None] = {}
        self.tmap = _read(TEAM_MAP, {})
        self.cache = _read(TEAM_CACHE, {})
        self.dirty = False

    def _table(self, league: str):
        slug = DOMESTIC_ESPN.get(league)
        if not slug:
            return None
        if league not in self.tables:
            self.tables[league] = league_table(slug)
        return self.tables[league]

    def _summary(self, name: str):
        tid = fotmob_team_id(name, self.tmap, self.now)
        self.dirty = True
        if not tid:
            return None
        key = str(tid)
        c = self.cache.get(key)
        if c and self.now - _parse(c["alindi"]) < timedelta(hours=TEAM_CACHE_HOURS):
            return c["ozet"]
        s = team_summary(tid)
        if s:
            self.cache[key] = {"alindi": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"), "takim": name, "ozet": s}
            return s
        return c["ozet"] if c else None  # yeni veri gelmezse eski özet

    def match(self, m: dict) -> dict:
        kickoff = _parse(m["baslama_utc"])
        table = self._table(m["lig"])
        return {k: _team_facts(m[k], kickoff, table, self._summary(m[k])) for k in ("ev_sahibi", "deplasman")}

    def save(self) -> None:
        if self.dirty:
            # Eski önbellek kayıtlarını at (3 gün)
            cut = self.now - timedelta(days=3)
            self.cache = {k: v for k, v in self.cache.items() if _parse(v["alindi"]) > cut}
            _write(TEAM_MAP, self.tmap)
            _write(TEAM_CACHE, self.cache)


def facts_for_ai(m: dict, ctx: dict, dec: dict) -> list[str]:
    """Yorum katmanına verilecek olgu cümleleri: yalnız hesaplanmış bilgiler."""
    lines: list[str] = []
    for key in ("ev_sahibi", "deplasman"):
        t = ctx.get(key) or {}
        name = t.get("takim", m.get(key))
        st = t.get("puan_durumu")
        if st:
            s = f"{name} ligde {st['sira']}. sırada, {st['puan']} puan, {st['kalan_mac']} maç kaldı"
            if st["sira"] > 1:
                s += f", lidere {st['lidere_fark']} puan uzakta"
            if st.get("kume_baskisi"):
                s += "; küme düşme hattında ya da hatta çok yakın"
            if st.get("sampiyonlugu_garantiledi"):
                s += "; şampiyonluğu matematiksel olarak garantiledi"
            elif st.get("matematiksel_dustu"):
                s += "; matematiksel olarak küme düştü"
            elif st.get("hedefi_kalmadi"):
                s += "; ligde ulaşabileceği bir hedef kalmadı"
            lines.append(s + ".")
        absent = [a for a in t.get("eksikler", []) if a["onemli"]]
        if absent:
            desc = ", ".join(f"{a['ad']} ({'şüpheli' if (a['donus'] or '').lower() == 'doubtful' else 'yok'})"
                             for a in absent[:4])
            lines.append(f"{name} için önemli eksikler: {desc}.")
        rot = t.get("rotasyon_riski")
        if rot:
            lines.append(f"{name} bu maçtan {rot['gun']} gün sonra {rot['turnuva']} maçına çıkacak.")
    # Liste durumu uygulamadaki rozetle aynı kaynaktan gelir (dec["guclu"], run_daily.context_and_decision).
    # Rotasyon/eleme ve olasılık bandı 6 Aralık'tan beri seçimi etkilemiyor; yorumda gerekçe olarak verilmez.
    if dec.get("guclu"):
        lines.append("Bu maç güçlü tahmin listesinde. Neden: favorinin olasılığı rakibinden belirgin biçimde yüksek.")
    else:
        lines.append("Bu maç güçlü tahmin listesinde değil. Neden: favorinin rakibiyle olasılık farkı yeterince büyük değil.")
    return lines


def record_selection(m: dict, ctx: dict, dec: dict, now: datetime, log: dict) -> None:
    """Ölçüm için: maç başlayana kadar etiket/eleme durumu güncellenir, sonra donar."""
    if _parse(m["baslama_utc"]) <= now:
        return
    p = m["olasiliklar"][m["tahmin"]] if m.get("olasiliklar") and m.get("tahmin") else None
    log[m["mac_id"]] = {
        "baslama_utc": m["baslama_utc"], "lig": m["lig"], "tahmin": m.get("tahmin"), "olasilik": p,
        "net_favori": dec["net_favori"], "aday": dec["aday"], "elenme_kodlari": dec["elenme_kodlari"],
        "surpriz": bool(dec["surpriz_ihtimali"]),
        "ev_eksik": (ctx.get("ev_sahibi") or {}).get("onemli_eksik_sayisi"),
        "dep_eksik": (ctx.get("deplasman") or {}).get("onemli_eksik_sayisi"),
        "guncelleme": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def public_context(ctx: dict) -> dict | None:
    """Uygulamaya gidecek kısa bağlam: sıra/puan/durum, önemli eksikler, Avrupa maçı. Ham kaynak verisi değil."""
    out = {}
    for key in ("ev_sahibi", "deplasman"):
        t = ctx.get(key) or {}
        st = t.get("puan_durumu")
        side = {}
        if st:
            side["sira"] = st["sira"]
            side["puan"] = st["puan"]
            side["kalan_mac"] = st["kalan_mac"]
            side["durum"] = next((k for k in ("sampiyonlugu_garantiledi", "matematiksel_dustu", "ligde_kalmayi_garantiledi",
                                              "kume_baskisi", "sampiyonluk_yarisi", "hedefi_kalmadi") if st.get(k)), None)
        absent = [{"ad": a["ad"], "supheli": (a["donus"] or "").lower() == "doubtful", "tur": a["tur"]}
                  for a in t.get("eksikler", []) if a["onemli"]]
        if absent:
            side["onemli_eksikler"] = absent[:4]
        if t.get("rotasyon_riski"):
            r = t["rotasyon_riski"]
            side["avrupa_maci"] = {"gun": r["gun"], "turnuva": r["turnuva"]}
        if side:
            out[key] = side
    return out or None
