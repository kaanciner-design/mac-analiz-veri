#!/usr/bin/env python3
"""Günlük veri toplama: oranlar, olasılıklar, tahminler, sonuçlar.

Sadece standart kütüphane + requests. Tüm zamanlar UTC.
API anahtarları ortam değişkenlerinden okunur ve hiçbir yere yazılmaz.
"""

from __future__ import annotations

import csv
import functools
import json
import os
import re
import statistics
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import difflib
import unicodedata

import requests

import analiz_uclu
import kombinasyon
import kural_yarisi
import baglam
import xg_model

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW_ODDS = DATA / "raw" / "odds"
RAW_SCORES = DATA / "raw" / "scores"
RAW_SCORES_ESPN = DATA / "raw" / "scores_espn"  # ESPN skorları, The Odds API kimlik ve adlarına eşlenmiş
PREDICTIONS = DATA / "predictions"
CREDIT_LOG = DATA / "kredi_log.csv"
TRACK_RECORD = DATA / "track_record.json"
PUBLIC_TODAY = ROOT / "public" / "bugun.json"
PUBLIC_RECORD = ROOT / "public" / "basari.json"
PUBLIC_HISTORY = ROOT / "public" / "gecmis.json"
HEALTH_DIR = DATA / "health"
FREE_PICKS = DATA / "ucretsiz_tahminler.json"
TOP_PICKS = DATA / "gunun_en_guclu_3.json"
TOP_PICKS_SIZE = 3
# Yeterli güçlü aday yoksa o gün üçlü yayınlanmaz (az maçlı günlerde zayıf tahminler listeye girmesin).
# Günün Üçlüsü ve "güçlü" etiketi için olasılık aralığı. Üstü çok bariz (oran karşılığı ~1.30 altı): kullanıcıya
# bir şey katmıyor; arşivde de piyasanın favorileri en çok hafife aldığı aralık %60-80.
PICK_BAND = (0.50, 0.75)
NET_FAVORITE = 0.80  # bu olasılığın üstü "Net favori": listede görünür, güçlü/üçlü sayılmaz
LOCAL_TZ = ZoneInfo("Europe/Istanbul")  # "gün" kavramı (günün ücretsiz tahmini, aylık kırılım) Türkiye saatine göre
HIGH_CONFIDENCE = 0.30
HISTORY_LIMIT = 300

ODDS_API_BASE = "https://api.the-odds-api.com/v4"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
# Sadece eksik AI yorumlarını tamamla ve yayınla: The Odds API'ye hiç istek atılmaz (kredi harcanmaz).
AI_ONLY = os.environ.get("SADECE_AI") == "1"

OUTCOMES = ("1", "X", "2")
CONFIDENCE_BUCKETS = (("0-0.15", 0.0, 0.15), ("0.15-0.30", 0.15, 0.30), ("0.30+", 0.30, float("inf")))
BANNED_WORDS = re.compile(r"\b(kupon|banko|iddaa|iddia|bahis|oran)", re.IGNORECASE)

# Uygulama toplam golü "3 veya daha fazla gol / en fazla 2 gol" diye anlatır; bülten dili ("2.5 üst/alt") kullanılmaz.
# Eski AI metinleri ve modelin arada kaçırdıkları yayınlanırken bu dile çevrilir (tahminin kendisi değişmez).
GOALS_OVER, GOALS_UNDER = "3 veya daha fazla gol", "en fazla 2 gol"


def _goal_side(word: str) -> str:
    return GOALS_OVER if word.lower().startswith("ü") else GOALS_UNDER


GOAL_LINE_PHRASES = (
    (re.compile(r"2[.,]5\s+(?:gol\s+)?(üst|alt)[üuı]?\s+(?:gol(?:le)?\s+)?(bit|sonuçlan)", re.IGNORECASE),
     lambda m: f"{_goal_side(m.group(1))}le {m.group(2)}"),
    (re.compile(r"2[.,]5\s+golden\s+(fazla|az)(?:\s+gol)?", re.IGNORECASE),
     lambda m: GOALS_OVER if m.group(1).lower() == "fazla" else GOALS_UNDER),
    (re.compile(r"2[.,]5\s*(?:gol\s+)?(üst|alt)[üuı]?(?:\s+gol)?", re.IGNORECASE), lambda m: _goal_side(m.group(1))),
    (re.compile(r"(üst|alt)\s*2[.,]5(?:\s+gol)?", re.IGNORECASE), lambda m: _goal_side(m.group(1))),
    (re.compile(r"(%\d+(?:[.,]\d+)?)\s+(üst|alt)\b", re.IGNORECASE),
     lambda m: f"{m.group(1)} ihtimalle {_goal_side(m.group(2))}"),
)


def plain_goals(text: str | None) -> str | None:
    """AI metnindeki "2.5 üst/alt" ifadelerini uygulamanın diline çevirir."""
    if not text:
        return text
    for pattern, repl in GOAL_LINE_PHRASES:
        text = pattern.sub(repl, text)
    return text


LEAGUE_NAMES = {
    "soccer_turkey_super_league": "Süper Lig",
    "soccer_epl": "Premier Lig",
    "soccer_spain_la_liga": "La Liga",
    "soccer_italy_serie_a": "Serie A",
    "soccer_germany_bundesliga": "Bundesliga",
    "soccer_france_ligue_one": "Ligue 1",
    "soccer_uefa_champs_league": "UEFA Şampiyonlar Ligi",
    "soccer_uefa_nations_league": "UEFA Uluslar Ligi",
    "soccer_uefa_euro_qualification": "Avrupa Şampiyonası Elemeleri",
    "soccer_fifa_world_cup_qualifiers_europe": "Dünya Kupası Elemeleri (Avrupa)",
    "soccer_fifa_world_cup_qualifiers_south_america": "Dünya Kupası Elemeleri (G. Amerika)",
    "soccer_england_league1": "İngiltere League One",
    "soccer_england_league2": "İngiltere League Two",
    "soccer_spain_segunda_division": "İspanya 2. Lig",
    "soccer_brazil_campeonato": "Brezilya Série A",
    "soccer_fa_cup": "FA Cup",
    "soccer_england_efl_cup": "İngiltere Lig Kupası",
    "soccer_spain_copa_del_rey": "İspanya Kral Kupası",
    "soccer_italy_coppa_italia": "İtalya Kupası",
    "soccer_germany_dfb_pokal": "Almanya Kupası",
    "soccer_france_coupe_de_france": "Fransa Kupası",
    "soccer_uefa_europa_league": "UEFA Avrupa Ligi",
    "soccer_uefa_europa_conference_league": "UEFA Konferans Ligi",
    "soccer_portugal_primeira_liga": "Portekiz Ligi",
    "soccer_netherlands_eredivisie": "Hollanda Ligi",
    "soccer_saudi_arabia_pro_league": "Suudi Arabistan Ligi",
}

# AI bağlamı: lig ortalaması ve kendi başarı kaydımız ancak bu kadar örnekle anlamlı sayılır.
CONTEXT_MIN_LEAGUE_SAMPLES = 30
CONTEXT_MIN_RECORD_SAMPLES = 10
# Kaynak sapması eşikleri, arşivdeki 274 maçın dağılımından (2026-10-13; medyan 0.0077):
# alt %10 ve üst %10 dilimleri. Sadece uç durumlar yoruma bağlam olarak verilir.
SPREAD_LOW = 0.005
SPREAD_HIGH = 0.0125

NOW = datetime.now(timezone.utc)
TODAY = NOW.date()
TODAY_STR = TODAY.isoformat()


# Çalışma boyunca toplanan sorunlar ve sayılar; sonunda data/health/YYYY-MM-DD.json'a yazılır,
# scripts/health_check.py buna bakıp gerekirse uyarı (GitHub Issue) açar.
HEALTH: dict = {"hatalar": [], "uyarilar": [], "sayilar": {}}


# ---------------------------------------------------------------- yardımcılar

def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {redact(msg)}", flush=True)


def error(msg: str) -> None:
    log(f"HATA {msg}")
    HEALTH["hatalar"].append(redact(msg))


def warn(msg: str) -> None:
    log(f"UYARI: {msg}")
    HEALTH["uyarilar"].append(redact(msg))


def redact(text: str) -> str:
    """Anahtarlar bir hata mesajına (ör. URL içinde) sızarsa maskele."""
    for secret in (ODDS_API_KEY, OPENROUTER_API_KEY):
        if secret:
            text = text.replace(secret, "***")
    return text


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def read_json(path: Path, default=None):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def load_config() -> dict:
    return read_json(ROOT / "config.json")


# ------------------------------------------------------------- The Odds API

class OddsClient:
    def __init__(self, min_remaining: int):
        self.min_remaining = min_remaining
        self.remaining: int | None = None
        self.spent = 0

    @property
    def budget_ok(self) -> bool:
        return self.remaining is None or self.remaining >= self.min_remaining

    def get(self, path: str, league: str, **params):
        params["apiKey"] = ODDS_API_KEY
        try:
            resp = requests.get(f"{ODDS_API_BASE}{path}", params=params, timeout=30)
        except requests.RequestException as e:
            raise RuntimeError(f"istek hatası: {type(e).__name__}: {redact(str(e))}") from None
        self._record_credits(path, league, resp)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {redact(resp.text[:300])}")
        return resp.json()

    def _record_credits(self, path: str, league: str, resp) -> None:
        h = resp.headers
        remaining, used, last = h.get("x-requests-remaining"), h.get("x-requests-used"), h.get("x-requests-last")
        try:
            if remaining is not None:
                self.remaining = int(float(remaining))
            self.spent += int(float(last or 0))
        except ValueError:
            pass
        log(f"kredi: {path} [{league or '-'}] kalan={remaining} kullanılan={used} son={last}")
        CREDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        new_file = not CREDIT_LOG.exists()
        with CREDIT_LOG.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(["zaman_utc", "endpoint", "lig", "http_durum", "kalan", "kullanilan", "son_istek_maliyeti"])
            w.writerow([iso(datetime.now(timezone.utc)), path, league, resp.status_code, remaining, used, last])


def save_raw(base: Path, league: str, endpoint: str, params: dict, data) -> None:
    path = base / TODAY_STR / f"{league}.json"
    if path.exists():
        # Aynı gün ikinci çalışma: eski anlık görüntü kaybolmasın (analiz arşivi için). Okuyucular bu klasöre bakmaz.
        prev = read_json(path, {}) or {}
        stamp = (prev.get("fetched_at_utc") or "").replace(":", "").replace("-", "") or "bilinmiyor"
        keep = DATA / "raw" / "_onceki" / base.name / TODAY_STR / f"{league}@{stamp}.json"
        keep.parent.mkdir(parents=True, exist_ok=True)
        path.replace(keep)
    write_json(path, {
        "fetched_at_utc": iso(datetime.now(timezone.utc)),
        "league": league,
        "endpoint": endpoint,
        "params": params,
        "response": data,  # API yanıtı olduğu gibi
    })


def fetch_active_leagues(client: OddsClient, leagues: list[str]) -> list[str]:
    sports = client.get("/sports", "")  # kota harcamaz
    active = {s["key"] for s in sports if s.get("active")}
    result = [lg for lg in leagues if lg in active]
    for lg in leagues:
        if lg not in active:
            log(f"{lg}: aktif değil, atlanıyor")
    return result


def fetch_odds(client: OddsClient, leagues: list[str], cfg: dict) -> None:
    oc = cfg["odds"]
    params = {"regions": oc["regions"], "markets": oc["markets"], "oddsFormat": oc["odds_format"]}
    for lg in leagues:
        if not client.budget_ok:
            warn(f"kalan kredi {client.remaining} < {client.min_remaining}, oran çekme durduruldu")
            return
        try:
            data = client.get(f"/sports/{lg}/odds", lg, **params)
            save_raw(RAW_ODDS, lg, f"/v4/sports/{lg}/odds", params, data)
            log(f"{lg}: {len(data)} maç oranı kaydedildi")
        except Exception as e:
            error(f"{lg} oran: {e}")


def latest_odds_file(league: str) -> tuple[date, dict] | None:
    """Bir lig için en yeni ham oran dosyası (tarih, içerik)."""
    if not RAW_ODDS.exists():
        return None
    for folder in sorted((p for p in RAW_ODDS.glob("*") if p.is_dir()), reverse=True):
        raw = read_json(folder / f"{league}.json")
        if raw is not None:
            try:
                return date.fromisoformat(folder.name), raw
            except ValueError:
                continue
    return None


def credits_spent_today() -> int:
    """Bugün (UTC) The Odds API'ye harcanan kredi; elle tetiklenen ek çalışmalar dahil."""
    total = 0
    try:
        with CREDIT_LOG.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get("zaman_utc") or "").startswith(TODAY_STR):
                    try:
                        total += int(float(r.get("son_istek_maliyeti") or 0))
                    except ValueError:
                        pass
    except FileNotFoundError:
        pass
    return total


def days_until_credit_reset(reset_day: int) -> int:
    """Bugün dahil, kredinin yenileneceği güne kadar kalan gün (en az 1)."""
    if TODAY.day < reset_day:
        reset = TODAY.replace(day=reset_day)
    else:
        y, m = (TODAY.year + 1, 1) if TODAY.month == 12 else (TODAY.year, TODAY.month + 1)
        reset = date(y, m, reset_day)
    return max(1, (reset - TODAY).days)


def has_upcoming(leagues: list[str], cfg: dict) -> bool:
    """Bu liglerin en yeni oran dosyalarında önümüzdeki odds_lookahead_hours içinde maç var mı (kredi harcamaz)."""
    horizon = NOW + timedelta(hours=cfg["odds"]["odds_lookahead_hours"])
    for lg in leagues:
        latest = latest_odds_file(lg)
        if latest and any(NOW < parse_time(ev["commence_time"]) <= horizon
                          for ev in latest[1].get("response") or []):
            return True
    return False


def has_event_soon(client: "OddsClient | None", league: str, horizon: datetime) -> bool:
    """Ücretsiz /events uç noktasıyla ligde horizon'a kadar maç var mı. Bilinemezse True (eski davranış)."""
    if client is None:
        return True
    try:
        events = client.get(f"/sports/{league}/events", league)  # kota harcamaz
    except Exception as e:
        log(f"{league}: fikstür kontrolü yapılamadı ({e}); oran çekilecek")
        return True
    return any(NOW < parse_time(ev["commence_time"]) <= horizon for ev in events or [])


def plan_odds(leagues: list[str], cfg: dict, remaining: int | None, client: "OddsClient | None" = None) -> list[str]:
    """Hangi liglerin oranı çekilecek; aylık krediyi ay sonuna kadar yetecek şekilde böler.

    Zorunlu: 48 saat içinde tahmini henüz kaydedilmemiş maçı olan lig ya da fikstür bilgisi eski olan lig.
    Tazeleme: maçları yaklaşan ama tahmini zaten kayıtlı lig. Tahmini değiştirmez, analiz arşivine maça daha
    yakın bir oran görüntüsü ekler. Sadece günlük pay izin verirse, en yakın maç önce olacak şekilde çekilir.
    """
    oc = cfg["odds"]
    horizon = NOW + timedelta(hours=oc["odds_lookahead_hours"])
    cost = len(oc["regions"].split(",")) * len(oc["markets"].split(","))
    predicted = {p["mac_id"] for p in load_all_predictions()}
    mandatory: list[str] = []
    optional: list[tuple[datetime, str]] = []
    for lg in leagues:
        latest = latest_odds_file(lg)
        if latest is None or (TODAY - latest[0]).days >= oc["odds_refresh_days"]:
            # Kupalar gibi seyrek oynanan ligler için boşuna kredi harcanmasın: önce ücretsiz fikstüre bak.
            if has_event_soon(client, lg, horizon):
                mandatory.append(lg)
            else:
                log(f"{lg}: fikstürde {oc['odds_lookahead_hours']} saat içinde maç yok, oran çekilmiyor (kredi harcanmadı)")
            continue
        upcoming = [ev for ev in latest[1].get("response") or [] if NOW < parse_time(ev["commence_time"]) <= horizon]
        if not upcoming:
            log(f"{lg}: önümüzdeki {oc['odds_lookahead_hours']} saatte maç yok, oran çekilmiyor")
        elif latest[0] == TODAY:
            log(f"{lg}: bugün zaten çekildi, tekrar çekilmiyor")
        elif any(ev["id"] not in predicted for ev in upcoming):
            mandatory.append(lg)
        else:
            optional.append((min(parse_time(ev["commence_time"]) for ev in upcoming), lg))

    spent_today = credits_spent_today()
    days_left = days_until_credit_reset(oc["kredi_yenilenme_gunu"])
    plan = {"zorunlu": mandatory, "tazeleme": [], "atlanan_tazeleme": [], "kalan_kredi": remaining,
            "ay_sonuna_gun": days_left, "bugun_harcanan_onceden": spent_today}
    if remaining is None:
        warn("kalan kredi bilinmiyor; sadece zorunlu oranlar çekiliyor")
        plan["atlanan_tazeleme"] = [lg for _, lg in sorted(optional)]
    else:
        # Günün başındaki krediden (bugün harcanan geri eklenir) rezerv ve taban düşülür, kalan günlere bölünür.
        usable = remaining + spent_today - oc["kredi_rezerv"] - oc["min_remaining_credits"]
        daily = max(0.0, usable / days_left)
        left = daily - spent_today - cost * len(mandatory)
        plan["gunluk_pay"] = round(daily, 1)
        for _, lg in sorted(optional):
            if left >= cost:
                plan["tazeleme"].append(lg)
                left -= cost
            else:
                plan["atlanan_tazeleme"].append(lg)
        need = cost * len(mandatory)
        if remaining - need < oc["min_remaining_credits"]:
            warn(f"kredi sınırda: zorunlu oranlar için {need} kredi gerekiyor, {remaining} kalan; "
                 "bazı ligler çekilemeyebilir")
    HEALTH["sayilar"]["kredi_plani"] = plan
    log(f"kredi planı: kalan={remaining}, ay sonuna {days_left} gün, günlük pay={plan.get('gunluk_pay')}, "
        f"zorunlu={mandatory}, tazeleme={plan['tazeleme']}, atlanan={plan['atlanan_tazeleme']}")
    return mandatory + plan["tazeleme"]


def leagues_needing_scores(leagues: list[str], cfg: dict) -> list[str]:
    """Sadece bitmiş ama skoru henüz alınmamış tahmini olan ligler."""
    if os.environ.get("FORCE_SCORES") == "1":
        return leagues
    oc = cfg["odds"]
    oldest = NOW - timedelta(days=oc["scores_days_from"])
    newest = NOW - timedelta(hours=oc["scores_after_kickoff_hours"])
    results = load_final_scores()
    needed = set()
    for p in load_all_predictions():
        if p["lig"] not in leagues or p["mac_id"] in results:
            continue
        start = parse_time(p["baslama_utc"])
        if oldest < start <= newest:
            needed.add(p["lig"])
        elif oldest - timedelta(days=1) < start <= oldest:  # sadece sınırı yeni geçen maç için bir kez uyar
            warn(f"{p['ev_sahibi']} - {p['deplasman']} ({p['baslama_utc']}) skoru "
                f"{oc['scores_days_from']} günden eski, artık alınamaz")
    return [lg for lg in leagues if lg in needed]


# ESPN (resmi olmayan, ücretsiz) skor servisi: asıl skor kaynağı. Bulunamayan maçlar için
# The Odds API skorları yedek olarak çekilir (leagues_needing_scores, ESPN'den sonra hesaplanır).
# 10 Ekim - 5 Kasım arşivinde 241 maçın 241'inde The Odds API ile aynı skoru verdi.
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
    "soccer_fa_cup": "eng.fa",
    "soccer_england_efl_cup": "eng.league_cup",
    "soccer_spain_copa_del_rey": "esp.copa_del_rey",
    "soccer_italy_coppa_italia": "ita.coppa_italia",
    "soccer_germany_dfb_pokal": "ger.dfb_pokal",
    "soccer_france_coupe_de_france": "fra.coupe_de_france",
    "soccer_uefa_europa_league": "uefa.europa",
    "soccer_uefa_europa_conference_league": "uefa.europa.conf",
    "soccer_portugal_primeira_liga": "por.1",
    "soccer_netherlands_eredivisie": "ned.1",
    "soccer_saudi_arabia_pro_league": "ksa.1",
}
ESPN_KICKOFF_TOLERANCE = timedelta(minutes=20)
ESPN_LOOKBACK_DAYS = 7  # The Odds API en fazla 3 gün geriye skor verir; ESPN'de birkaç günlük kesinti de telafi edilir
ESPN_MIN_SIMILARITY = 0.45


def _fold_team(name: str) -> str:
    """Takım adını karşılaştırma için sadeleştirir (aksan, kulüp kısaltmaları, noktalama)."""
    s = unicodedata.normalize("NFKD", name.replace("ı", "i").replace("İ", "I")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    drop = {"fc", "sk", "fk", "ac", "as", "sc", "cf", "afc", "ssc", "us", "rc", "club", "de", "calcio", "the"}
    return " ".join(w for w in s.split() if w not in drop)


def _team_similarity(a: str, b: str) -> float:
    fa, fb = _fold_team(a), _fold_team(b)
    if fa and fb and (fa in fb or fb in fa):
        return 1.0
    return difflib.SequenceMatcher(None, fa, fb).ratio()


# Uzatma/penaltı olabilen kupalar: skor 90 dakikaya göre değerlendirilir.
CUP_LEAGUES = {"soccer_fa_cup", "soccer_england_efl_cup", "soccer_spain_copa_del_rey", "soccer_italy_coppa_italia",
               "soccer_germany_dfb_pokal", "soccer_france_coupe_de_france",
               # Avrupa kupalarının eleme turlarında da uzatma var
               "soccer_uefa_champs_league", "soccer_uefa_europa_league", "soccer_uefa_europa_conference_league"}
_MINUTE = re.compile(r"^\s*(\d+)")


def _regulation_score(comp: dict, teams: dict) -> tuple[int, int] | None:
    """Uzatmaya/penaltıya giden kupa maçında 90 dakika skoru (tahminler 90 dakikaya göre).

    ESPN'in skoru uzatma gollerini içerir; gol listesinden 90+ uzatma dakikaları dahil, 91. dakikadan önceki
    goller sayılır. Gol listesi son skorla tutmazsa (eksik veri) None: maç değerlendirilmez, yanlış sonuç yazılmaz.
    """
    side = {c["team"]["id"]: c.get("homeAway") for c in teams.values()}
    reg = {"home": 0, "away": 0}
    total = {"home": 0, "away": 0}
    for g in comp.get("details") or []:
        if not g.get("scoringPlay") or g.get("shootout"):
            continue
        who = side.get((g.get("team") or {}).get("id"))
        m = _MINUTE.match(((g.get("clock") or {}).get("displayValue")) or "")
        if who not in reg or not m:
            return None
        total[who] += 1
        if int(m.group(1)) <= 90:
            reg[who] += 1
    if total["home"] != int(teams["home"]["score"]) or total["away"] != int(teams["away"]["score"]):
        return None
    return reg["home"], reg["away"]


def _espn_finished(slug: str, day: date) -> list[dict] | None:
    """ESPN'de o günün biten maçları; iki denemede de cevap yoksa None."""
    for attempt in range(2):
        try:
            resp = requests.get(ESPN_URL.format(slug=slug), params={"dates": day.strftime("%Y%m%d")}, timeout=20)
            if resp.status_code != 200:
                log(f"ESPN {slug} {day}: HTTP {resp.status_code} (deneme {attempt + 1})")
                continue
            events = resp.json().get("events") or []
            break
        except (requests.RequestException, ValueError) as e:
            log(f"ESPN {slug} {day}: {type(e).__name__} (deneme {attempt + 1})")
    else:
        return None
    games = []
    for ev in events:
        comp = (ev.get("competitions") or [{}])[0]
        teams = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if not ((ev.get("status") or {}).get("type") or {}).get("completed") or not {"home", "away"} <= teams.keys():
            continue
        try:
            h, a = int(teams["home"]["score"]), int(teams["away"]["score"])
            status = (((ev.get("status") or {}).get("type") or {}).get("name")) or ""
            if status in ("STATUS_FINAL_AET", "STATUS_FINAL_PEN"):
                reg = _regulation_score(comp, teams)
                if reg is None:
                    log(f"ESPN {slug}: {ev.get('name')} uzatmalı, 90 dk skoru çıkarılamadı; atlanıyor")
                    continue
                h, a = reg
            games.append({"id": ev["id"], "start": parse_time(ev["date"]),
                          "home": teams["home"]["team"]["displayName"], "away": teams["away"]["team"]["displayName"],
                          "h": h, "a": a})
        except (KeyError, TypeError, ValueError):
            continue
    return games


def fetch_espn_scores(leagues: list[str], cfg: dict) -> None:
    """Skoru beklenen maçları ESPN'den bulur ve The Odds API /scores biçiminde RAW_SCORES_ESPN'e yazar.
    Eşleştirme, oran arşivimizdeki maçlar (kimlik ve takım adları) üzerinden başlama saati ve isim benzerliğiyle."""
    oc = cfg["odds"]
    oldest = NOW - timedelta(days=ESPN_LOOKBACK_DAYS)
    newest = NOW - timedelta(hours=oc["scores_after_kickoff_hours"])
    known = load_final_scores()
    found = 0
    for lg in leagues:
        slug = ESPN_LEAGUES.get(lg)
        if not slug:
            continue
        events: dict[str, dict] = {}
        for folder in sorted(p for p in RAW_ODDS.glob("*") if p.is_dir()):
            if folder.name < (TODAY - timedelta(days=ESPN_LOOKBACK_DAYS + 4)).isoformat():
                continue
            for ev in (read_json(folder / f"{lg}.json", {}) or {}).get("response") or []:
                if oldest < parse_time(ev["commence_time"]) <= newest:
                    events[ev["id"]] = ev  # en yeni dosyadaki hâli kalır (saat değişmiş olabilir)
        pending = [ev for ev in events.values() if ev["id"] not in known]
        if not pending:
            continue
        # ESPN günleri ABD saatine göre olabilir; maç gününü ve bir önceki günü sorgula.
        days = sorted({(parse_time(ev["commence_time"]) - delta).date()
                       for ev in pending for delta in (timedelta(0), timedelta(hours=8))})
        games, unreachable = [], 0
        for d in days:
            got = _espn_finished(slug, d)
            if got is None:
                unreachable += 1
            else:
                games += got
        records = []
        for ev in pending:
            start = parse_time(ev["commence_time"])
            best, best_sim = None, 0.0
            for g in games:
                if abs(g["start"] - start) > ESPN_KICKOFF_TOLERANCE:
                    continue
                sim = (_team_similarity(ev["home_team"], g["home"]) + _team_similarity(ev["away_team"], g["away"])) / 2
                if sim > best_sim:
                    best, best_sim = g, sim
            if best is None or best_sim < ESPN_MIN_SIMILARITY:
                continue
            records.append({
                "id": ev["id"], "sport_key": lg, "commence_time": ev["commence_time"], "completed": True,
                "home_team": ev["home_team"], "away_team": ev["away_team"],
                "scores": [{"name": ev["home_team"], "score": str(best["h"])},
                           {"name": ev["away_team"], "score": str(best["a"])}],
                "kaynak": "espn", "espn_id": best["id"], "espn_mac": f"{best['home']} - {best['away']}",
                "espn_benzerlik": round(best_sim, 2),
            })
        if records:
            # Aynı gün ikinci çalışmada önceki kayıtlar korunur.
            old = (read_json(RAW_SCORES_ESPN / TODAY_STR / f"{lg}.json", {}) or {}).get("response") or []
            merged = {r["id"]: r for r in old + records}
            save_raw(RAW_SCORES_ESPN, lg, f"espn/{slug}/scoreboard", {"dates": [d.isoformat() for d in days]},
                     list(merged.values()))
        found += len(records)
        log(f"{lg}: ESPN {len(records)}/{len(pending)} maç sonucu buldu"
            + (f", {unreachable} gün sorgusu cevapsız" if unreachable else ""))
        if unreachable:
            warn(f"ESPN {lg} için {unreachable} gün sorgusu cevap vermedi; eksikler The Odds API'den çekilecek")
    HEALTH["sayilar"]["espn_sonuc"] = found


def fetch_scores(client: OddsClient, leagues: list[str], cfg: dict) -> None:
    params = {"daysFrom": cfg["odds"]["scores_days_from"]}
    for lg in leagues:
        if not client.budget_ok:
            warn(f"kalan kredi {client.remaining} < {client.min_remaining}, sonuç çekme durduruldu")
            return
        try:
            data = client.get(f"/sports/{lg}/scores", lg, **params)
            save_raw(RAW_SCORES, lg, f"/v4/sports/{lg}/scores", params, data)
            log(f"{lg}: {len(data)} maç sonucu kaydedildi")
        except Exception as e:
            error(f"{lg} sonuç: {e}")


# ---------------------------------------------------------- olasılık hesabı

def latest_odds_events(leagues: list[str], max_age_days: int) -> list[dict]:
    """Her lig için en güncel ham oran dosyasındaki maçlar (bugün yoksa eski veriye düşer)."""
    events = []
    folders = sorted((p for p in RAW_ODDS.glob("*") if p.is_dir()), reverse=True) if RAW_ODDS.exists() else []
    for lg in leagues:
        for folder in folders:
            try:
                folder_date = date.fromisoformat(folder.name)
            except ValueError:
                continue
            if (TODAY - folder_date).days > max_age_days:
                break
            raw = read_json(folder / f"{lg}.json")
            if raw is not None:
                for ev in raw.get("response") or []:
                    ev = dict(ev)
                    ev["_league"] = lg
                    events.append(ev)
                break
    return events


def bookmaker_probs(bm: dict, home: str, away: str, pc: dict) -> dict | None:
    market = next((m for m in bm.get("markets", []) if m.get("key") == "h2h"), None)
    if not market:
        return None
    prices = {}
    for o in market.get("outcomes", []):
        name, price = o.get("name"), o.get("price")
        key = "1" if name == home else "2" if name == away else "X" if name == "Draw" else None
        if key is None or not isinstance(price, (int, float)) or price <= 1.0:
            return None
        prices[key] = price
    if set(prices) != set(OUTCOMES):
        return None
    raw = {k: 1.0 / v for k, v in prices.items()}
    overround = sum(raw.values())
    if not (pc["min_overround"] <= overround <= pc["max_overround"]):
        return None
    return {k: v / overround for k, v in raw.items()}


def bookmaker_totals(bm: dict, line: float, pc: dict) -> dict | None:
    """Bir şirketin alt/üst (totals) fiyatlarından, verilen gol çizgisi için normalize olasılıklar."""
    market = next((m for m in bm.get("markets", []) if m.get("key") == "totals"), None)
    if not market:
        return None
    prices = {o.get("name"): o.get("price") for o in market.get("outcomes", []) if o.get("point") == line}
    if set(prices) != {"Over", "Under"} or any(not isinstance(v, (int, float)) or v <= 1.0 for v in prices.values()):
        return None
    raw = {"ust": 1.0 / prices["Over"], "alt": 1.0 / prices["Under"]}
    overround = sum(raw.values())
    if not (pc["min_overround"] <= overround <= pc["max_overround"]):
        return None
    return {k: v / overround for k, v in raw.items()}


def compute_totals(ev: dict, pc: dict) -> dict | None:
    """Alt/üst tahmini; yeterli kaynak yoksa None. Güven = iki olasılık arasındaki fark."""
    line = pc["totals_line"]
    valid = [p for bm in ev.get("bookmakers", []) if (p := bookmaker_totals(bm, line, pc))]
    if len(valid) < pc["min_bookmakers"]:
        return None
    probs = {k: round(sum(p[k] for p in valid) / len(valid), 4) for k in ("ust", "alt")}
    pick = "ust" if probs["ust"] >= probs["alt"] else "alt"
    return {"cizgi": line, "olasiliklar": probs, "tahmin": pick,
            "guven": round(abs(probs["ust"] - probs["alt"]), 4), "kaynak_sayisi": len(valid)}


def calibrate(probs: dict, cal: dict | None) -> dict:
    """Piyasa ortalamasının sistematik hatasını düzeltir: skor = a·log p + b (softmax). Favoriler biraz yükselir,
    beraberlik biraz düşer. Katsayılar tarihsel veride ölçüldü ve görülmemiş sezonlarda test edildi."""
    if not cal:
        return probs
    import math
    s = {k: cal["a"] * math.log(max(probs[k], 1e-6)) + cal["b"][i] for i, k in enumerate(OUTCOMES)}
    mx = max(s.values())
    e = {k: math.exp(v - mx) for k, v in s.items()}
    t = sum(e.values())
    return {k: v / t for k, v in e.items()}


def compute_event(ev: dict, pc: dict) -> dict:
    home, away = ev["home_team"], ev["away_team"]
    valid = []
    for bm in ev.get("bookmakers", []):
        p = bookmaker_probs(bm, home, away, pc)
        if p:
            valid.append(p)
    base = {
        "mac_id": ev["id"],
        "lig": ev["_league"],
        "ev_sahibi": home,
        "deplasman": away,
        "baslama_utc": ev["commence_time"],
        "gecerli_kaynak_sayisi": len(valid),
    }
    if len(valid) < pc["min_bookmakers"]:
        return {**base, "durum": "yetersiz_veri"}
    probs = {k: sum(p[k] for p in valid) / len(valid) for k in OUTCOMES}
    probs = {k: round(v, 4) for k, v in calibrate(probs, pc.get("kalibrasyon")).items()}
    ranked = sorted(OUTCOMES, key=lambda k: probs[k], reverse=True)
    return {
        **base,
        "durum": "ok",
        "olasiliklar": probs,
        "tahmin": ranked[0],
        "guven": round(probs[ranked[0]] - probs[ranked[1]], 4),
        # Kaynakların en olası sonuca verdiği olasılıkların standart sapması: düşükse kaynaklar hemfikir.
        "kaynak_sapma": round(statistics.pstdev(p[ranked[0]] for p in valid), 4),
        "alt_ust": compute_totals(ev, pc),
    }


# --------------------------------------------------------------- AI analizi

def _pct(x: float) -> str:
    return f"%{x * 100:.0f}"


def favourite_label(m: dict) -> str:
    g = m["guven"]
    if m["tahmin"] == "X":
        return "beraberlik en olası sonuç"
    side = "ev sahibi" if m["tahmin"] == "1" else "deplasman"
    if g >= HIGH_CONFIDENCE:
        return f"{side} belirgin favori"
    if g >= 0.15:
        return f"{side} favori"
    return f"dengeli maç, {side} çok hafif önde"


def ai_context(m: dict, history: list[dict], record: dict | None) -> list[str]:
    """Yapay zekaya verilecek, sadece kendi verimizden hesaplanmış bağlam cümleleri."""
    facts: list[str] = form_facts(m, current_forms())
    league = LEAGUE_NAMES.get(m["lig"], m["lig"])

    same = [h for h in history if h.get("lig") == m["lig"] and h.get("mac_id") != m["mac_id"] and h.get("olasiliklar")]
    if len(same) >= CONTEXT_MIN_LEAGUE_SAMPLES:
        n = len(same)
        avg = {k: sum(h["olasiliklar"][k] for h in same) / n for k in OUTCOMES}
        facts.append(
            f"{league} için arşivimizdeki {n} maçın ortalaması: ev sahibi kazanır {_pct(avg['1'])}, "
            f"beraberlik {_pct(avg['X'])}, deplasman kazanır {_pct(avg['2'])}."
        )
        totals = [h["alt_ust"]["olasiliklar"]["ust"] for h in same if h.get("alt_ust")]
        if len(totals) >= CONTEXT_MIN_LEAGUE_SAMPLES:
            facts.append(f"{league} maçlarında 3 veya daha fazla gol ortalama olasılığı {_pct(sum(totals) / len(totals))}.")

    spread = m.get("kaynak_sapma")
    if spread is not None and m.get("gecerli_kaynak_sayisi", 0) >= 5:
        if spread <= SPREAD_LOW:
            facts.append(
                f"{m['gecerli_kaynak_sayisi']} veri kaynağı en olası sonuç konusunda alışılmadık ölçüde hemfikir."
            )
        elif spread >= SPREAD_HIGH:
            facts.append(
                f"{m['gecerli_kaynak_sayisi']} veri kaynağı arasında belirgin görüş farkı var; belirsizlik normalden yüksek."
            )

    if record:
        bucket = bucket_of(m["guven"])
        stats = (record.get("lig_guven_bazinda", {}).get(m["lig"], {}) or {}).get(bucket)
        scope = f"{league} maçlarında bu güven seviyesindeki"
        if not stats or stats.get("toplam_tahmin", 0) < CONTEXT_MIN_RECORD_SAMPLES:
            stats = record.get("guven_araligi_bazinda", {}).get(bucket)
            scope = "Bu güven seviyesindeki"
        if stats and stats.get("toplam_tahmin", 0) >= CONTEXT_MIN_RECORD_SAMPLES and stats.get("isabet_orani") is not None:
            facts.append(
                f"{scope} geçmiş tahminlerimiz {stats['toplam_tahmin']} maçta {_pct(stats['isabet_orani'])} isabet etti "
                f"(olasılıklara göre beklenen {_pct(stats['beklenen_isabet'])})."
            )
    return facts


def ai_prompt(m: dict, facts: list[str]) -> str:
    p = m["olasiliklar"]
    home, away = m["ev_sahibi"], m["deplasman"]
    lines = [
        f"Maç: {home} (ev sahibi) - {away} (deplasman)",
        f"Organizasyon: {LEAGUE_NAMES.get(m['lig'], m['lig'])}",
        f"Olasılıklar: {home} kazanır {_pct(p['1'])}, beraberlik {_pct(p['X'])}, {away} kazanır {_pct(p['2'])}",
        f"Genel tablo: {favourite_label(m)}",
    ]
    if m.get("alt_ust"):
        au = m["alt_ust"]["olasiliklar"]
        lines.append(f"Toplam gol: 3 veya daha fazla gol {_pct(au['ust'])}, en fazla 2 gol {_pct(au['alt'])}")
    if facts:
        lines.append("Bağlam (hesaplanmış olgular):")
        lines += [f"- {f}" for f in facts]
    return "\n".join(lines) + (
        "\n\nSen deneyimli bir futbol veri analistisin. Bu maç için uygulama kullanıcısına Türkçe, 2-3 cümlelik "
        "(toplam en fazla 60 kelime), akıcı ve içgörü veren bir değerlendirme yaz. Aynı bilgiyi tekrar etme.\n"
        "Nasıl yazmalısın:\n"
        "- Maçın genel resmini net söyle (kim önde, ne kadar belirgin).\n"
        "- Bağlamda puan durumu, eksik oyuncu, Avrupa maçı ya da motivasyon bilgisi varsa bunları olasılıklarla "
        "birleştirip maçın asıl hikâyesini anlat; bunlar sayılardan daha önemlidir.\n"
        "- Bağlamda maçın güçlü tahmin listesine neden alındığı ya da neden alınmadığı yazıyorsa bunu son cümlede "
        "açıkça ve sade bir dille belirt.\n"
        "- Kullanıcı tüm olasılıkları ekranda zaten görüyor: en fazla 2-3 sayı kullan; yüzdeleri tam sayı ve %49 "
        "biçiminde yaz.\n"
        "Kurallar:\n"
        "- Sadece yukarıdaki bilgileri kullan. Sakatlık, ceza, kadro, puan durumu, Avrupa maçı, form gibi bilgileri "
        "YALNIZ bağlamda yazıyorsa kullan; bağlamda olmayan hiçbir oyuncu adı, sakatlık, istatistik, geçmiş maç, hava "
        "durumu ya da taraftar bilgisi uydurma.\n"
        "- 'güçlü kadro', 'tecrübe', 'ev sahibi avantajı', 'oyun tarzı' gibi bağlamda dayanağı olmayan genel kanılar yazma.\n"
        "- Kesinlik ya da kazanç vaadi verme; 'kesin', 'garanti' gibi ifadeler kullanma.\n"
        "- Bahis dili kullanma; 'kupon', 'banko', 'iddaa', 'bahis', 'oran' kelimelerini ve türevlerini asla kullanma "
        "('oran' yerine 'olasılık' de). Toplam golü '3 veya daha fazla gol' ya da 'en fazla 2 gol' diye anlat; "
        "'2.5', 'alt', 'üst' ifadelerini kullanma.\n"
        "- Sadece değerlendirme metnini yaz; başlık, madde işareti veya emoji ekleme."
    )


# Bu konular yalnız olgu listesinde varsa yorumda geçebilir (uydurma sakatlık/kadro/puan durumu engeli).
CLAIM_TOPICS = (
    (re.compile(r"sakat|cezal|eksik|kadro|forma giyem", re.I), ("eksik",)),
    (re.compile(r"rotasyon|avrupa|şampiyonlar ligi|uefa|konferans ligi|avrupa ligi", re.I), ("gün sonra",)),
    (re.compile(r"puan durum|sırada|\bsıra\b|küme|lider|şampiyonluk|ligde kal", re.I), ("sırada",)),
)


INJURY_WORDS = re.compile(r"sakat|cezal|eksik|forma giyem|oynayam", re.I)
NAME_TOKEN = re.compile(r"\b[A-ZÇĞİÖŞÜÁÉÍÓÚÑÃÕÂÊÔÄËÏÜČĆŠŽ][\wçğıöşüáéíóúñãõâêôäëïüčćšž\-]+")
NAME_STOP = {"ancak", "bu", "ayrıca", "öte", "ev", "deplasman", "maç", "maçta", "her", "iki", "üstelik", "bununla",
             "dolayısıyla", "yine", "buna", "özellikle", "rakip", "favori", "beraberlik", "toplam", "kadroda",
             "kadrosunda", "ligde", "olasılık", "sonuç", "üç", "eksik", "eksikler", "önemli"}


def _fold_tr(x: str) -> str:
    return x.replace("İ", "i").replace("I", "ı").lower()


def unsupported_claim(text: str, facts_text: str) -> str | None:
    for pattern, needles in CLAIM_TOPICS:
        hit = pattern.search(text)
        if hit and not any(n in facts_text for n in needles):
            return hit.group(0)
    # Sakatlık/ceza geçen cümlede adı geçen her özel isim olgularda (oyuncu ya da takım adı) bulunmalı.
    ft = _fold_tr(facts_text)
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if not INJURY_WORDS.search(sentence):
            continue
        for tok in NAME_TOKEN.findall(sentence):
            base = _fold_tr(re.split(r"['’]", tok)[0])
            if len(base) < 3 or base in NAME_STOP:
                continue
            if base not in ft:
                return tok
    return None


LIST_NEG = re.compile(r"alınma(?:dı|mış|ma|yan|z)|alınamı|almıyor|almadı|almama|almaz|girmi|girmedi|girmeme|giremi|giremedi|"
                      r"listesinde değil|yeterli değil|yetmiyor|yetersiz|yetmedi|dışında", re.I)
LIST_POS = re.compile(r"alın(?:dı|mış|ıyor|ması)|yer al|gir(?:di|iyor|miş|mesi)|listesinde|aday", re.I)


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", text.strip())


def bad_list_sentence(sentence: str, strong: bool) -> bool:
    """Cümle, maçın güçlü tahmin listesindeki gerçek durumuyla çelişiyor ya da istemdeki 'bağlam'dan söz ediyor mu?"""
    if re.search(r"\bbağlam", sentence, re.I):
        return True
    if not re.search(r"güçlü (?:bir )?tahmin", sentence, re.I):
        return False
    if LIST_NEG.search(sentence):
        return strong
    return bool(LIST_POS.search(sentence)) and not strong


def list_conflict(text: str, strong: bool) -> bool:
    return any(bad_list_sentence(x, strong) for x in _sentences(text))


def drop_bad_list_sentences(text: str, strong: bool) -> str | None:
    """Son çare: çelişen cümleyi atar; geriye en az iki cümle kalmazsa None."""
    keep = [x for x in _sentences(text) if not bad_list_sentence(x, strong)]
    return " ".join(keep) if len(keep) >= 2 else None


AI_MAX_ATTEMPTS = 3  # bir maçın yorumu / bir dildeki çevirisi en fazla bu kadar çalışmada denenir, sonra bırakılır
_AI_CAP_WARNED = False


def ai_budget_ok(cfg: dict) -> bool:
    """Bu çalışmada AI'a harcanan tutar tavanı aştıysa yeni istek atılmaz (kontrolden çıkan harcamaya karşı sigorta)."""
    global _AI_CAP_WARNED
    cap = cfg["openrouter"].get("calisma_tavani_usd")
    if cap is None or HEALTH["sayilar"].get("ai_maliyet_usd", 0) < cap:
        return True
    if not _AI_CAP_WARNED:
        warn(f"AI harcama tavanı aşıldı (${cap}); bu çalışmada başka AI isteği atılmıyor")
        _AI_CAP_WARNED = True
    return False


def ai_analysis(m: dict, cfg: dict, history: list[dict] | None = None, record: dict | None = None,
                model: str | None = None, extra_facts: list[str] | None = None) -> str | None:
    if not OPENROUTER_API_KEY:
        log("OPENROUTER_API_KEY yok, AI metni boş bırakılıyor")
        return None
    if not ai_budget_ok(cfg):
        return None
    oc = cfg["openrouter"]
    facts = (extra_facts or []) + ai_context(m, history or [], record)
    messages = [{"role": "user", "content": ai_prompt(m, facts)}]
    facts_text = " ".join(facts + [LEAGUE_NAMES.get(m["lig"], m["lig"]), m["ev_sahibi"], m["deplasman"]]).lower()
    fallback = None
    for attempt in range(3):
        try:
            resp = requests.post(
                OPENROUTER_URL,
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": model or oc["model"],
                    "messages": messages,
                    "max_tokens": oc["max_tokens"],
                    "temperature": oc["temperature"],
                    # Kısa bir yorum için modelin ayrıca "düşünmesine" gerek yok; düşünen modellerde
                    # bu, token sınırını yiyip yanıtı boş bırakıyordu.
                    "reasoning": oc.get("reasoning", {"enabled": False}),
                    "usage": {"include": True},  # yanıtta maliyet bilgisi (izleme için)
                },
                timeout=oc["timeout_seconds"],
            )
            if resp.status_code != 200:
                log(f"HATA OpenRouter HTTP {resp.status_code}: {redact(resp.text[:200])}")
                continue
            body = resp.json()
            text = (body["choices"][0]["message"]["content"] or "").strip()
            cost = float((body.get("usage") or {}).get("cost") or 0)
            HEALTH["sayilar"]["ai_maliyet_usd"] = round(HEALTH["sayilar"].get("ai_maliyet_usd", 0) + cost, 5)
            log(f"{m['mac_id']}: AI yanıtı, maliyet ${cost:.5f}, token={(body.get('usage') or {}).get('total_tokens')}")
        except Exception as e:
            log(f"HATA OpenRouter: {type(e).__name__}: {redact(str(e))}")
            continue
        normalized = text.replace("İ", "i").replace("I", "ı")
        # "isabet oranı" bahis dili değil, kendi başarı kaydımızı anlatıyor; yasak bahis oranları için.
        # Aynı uzunlukta maskelendiği için banned.start() orijinal metinle hizalı kalır.
        normalized = re.sub(r"isabet oran", lambda x: "x" * len(x.group(0)), normalized, flags=re.IGNORECASE)
        banned = BANNED_WORDS.search(normalized)
        finish = body["choices"][0].get("finish_reason")
        # Yarıda kesilen yanıt (token sınırı ya da sağlayıcı hatası) kullanıcıya yarım cümle olarak gitmesin.
        truncated = finish not in (None, "stop") or not text.rstrip().endswith((".", "!", "?", "…"))
        invented = unsupported_claim(text, facts_text)
        if invented and not banned and text and not truncated:
            log(f"{m['mac_id']}: AI metni verilmeyen bilgi içeriyor ('{invented}'), deneme {attempt + 1}")
            messages = messages[:1] + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": (
                    f"Yanıtında verilmeyen bir bilgi var ('{invented}'). Sadece yukarıdaki bilgileri kullanarak "
                    "aynı değerlendirmeyi yeniden yaz. Sadece yeni metni yaz.")},
            ]
            continue
        if not text or banned or truncated:
            reason = f"yasak kelime '{banned.group(0)}'" if banned else ("boş yanıt" if not text else "yarım yanıt")
            shown = text[max(0, banned.start() - 80):banned.end() + 80] if banned else text[:160]
            log(f"{m['mac_id']}: AI metni kurallara uymadı: {reason}, bitiş={finish} (deneme {attempt + 1}): {shown!r}")
            if banned:
                # Aynı istemle tekrar sormak aynı kelimeyi getiriyor; modele hatasını söyleyip düzelttir.
                messages = messages[:1] + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": (
                        f"Yanıtında yasaklı '{banned.group(0)}' ifadesi geçiyor. Aynı değerlendirmeyi bu kelimeyi ve "
                        "türevlerini (oran, oranı, oranında vb.) hiç kullanmadan yeniden yaz; yerine 'olasılık' ya da "
                        "'ihtimal' de. Sadece yeni metni yaz."
                    )},
                ]
            continue
        if list_conflict(text, is_strong(m)):
            log(f"{m['mac_id']}: AI metni liste durumuyla çelişiyor (deneme {attempt + 1})")
            fallback = drop_bad_list_sentences(text, is_strong(m)) or fallback
            state = "listesinde" if is_strong(m) else "listesinde değil"
            messages = messages[:1] + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": (
                    f"Bu maç güçlü tahmin {state}; yanıtın bununla çelişiyor ya da 'bağlam' sözcüğünü kullanıyor. "
                    "Aynı değerlendirmeyi bunu düzelterek yeniden yaz. Sadece yeni metni yaz.")},
            ]
            continue
        return text
    return fallback


@functools.lru_cache(maxsize=1)
def match_context() -> "baglam.Context":
    return baglam.Context(NOW)


_CTX_CACHE: dict[str, tuple[dict, dict]] = {}


def is_strong(m: dict) -> bool:
    """Güçlü (Premium) tahmin kuralı: rozet, liste ve yapay zeka yorumu hep buradan beslenir."""
    return (m.get("guven") or 0) >= HIGH_CONFIDENCE


def context_and_decision(m: dict) -> tuple[dict, dict]:
    """Maçın olgu katmanı + kural tabanlı kararı (bir çalışmada maç başına bir kez). Hata olursa boş bağlam."""
    mid = m["mac_id"]
    if mid not in _CTX_CACHE:
        try:
            ctx = match_context().match(m)
        except Exception as e:
            warn(f"bağlam hesaplanamadı {mid}: {type(e).__name__}: {e}")
            ctx = {}
        dec = baglam.decide(m, ctx, PICK_BAND, NET_FAVORITE)
        dec["guclu"] = is_strong(m)
        _CTX_CACHE[mid] = (ctx, dec)
    return _CTX_CACHE[mid]


@functools.lru_cache(maxsize=1)
def current_forms() -> dict[str, dict]:
    """Bu çalışmanın takım formları; skorlar çekildikten sonra ilk kullanımda bir kez hesaplanır."""
    return team_forms(load_finished_matches())


# --------------------------------------------------------------- tahminler

def load_all_predictions() -> list[dict]:
    preds = []
    for f in sorted(PREDICTIONS.glob("*.json")):
        preds.extend(read_json(f, []))
    return preds


def window_end(computed: list[dict], cfg: dict) -> datetime:
    """Tahmin/yayın penceresinin sonu. Normalde NOW + window_hours; o aralıkta bos_donem_min_mac'tan az maç
    varsa (milli ara gibi) pencere, en az o kadar maç kapsanana kadar uzar (en fazla bos_donem_max_gun)."""
    pc = cfg["prediction"]
    base = NOW + timedelta(hours=pc["window_hours"])
    cap = NOW + timedelta(days=pc.get("bos_donem_max_gun", 7))
    need = pc.get("bos_donem_min_mac", 5)
    starts = sorted(t for t in (parse_time(m["baslama_utc"]) for m in computed) if NOW < t <= cap)
    if not starts or sum(1 for t in starts if t <= base) >= need:
        return base
    kth = starts[min(need, len(starts)) - 1]
    end = max(base, min(cap, kth + timedelta(hours=24)))
    if end > base:
        log(f"önümüzdeki {pc['window_hours']} saatte {need}'ten az maç var; pencere uzatıldı: {iso(end)}")
    return end

def save_new_predictions(computed: list[dict], cfg: dict) -> None:
    history = load_all_predictions()
    existing_ids = {p["mac_id"] for p in history}
    record = read_json(PUBLIC_RECORD)  # önceki çalışmanın başarı kaydı; AI bağlamı için
    end = window_end(computed, cfg)
    path = PREDICTIONS / f"{TODAY_STR}.json"
    todays = read_json(path, [])
    added = no_ai = 0
    for m in computed:
        if m["durum"] != "ok" or m["mac_id"] in existing_ids:
            continue
        start = parse_time(m["baslama_utc"])
        if not (NOW < start <= end):
            continue
        try:
            ctx, dec = context_and_decision(m)
            text = ai_analysis(m, cfg, history, record, extra_facts=baglam.facts_for_ai(m, ctx, dec))
        except Exception as e:
            log(f"AI hatası {m['mac_id']}: {redact(str(e))}")
            text = None
        todays.append({
            "mac_id": m["mac_id"],
            "lig": m["lig"],
            "ev_sahibi": m["ev_sahibi"],
            "deplasman": m["deplasman"],
            "baslama_utc": m["baslama_utc"],
            "olasiliklar": m["olasiliklar"],
            "tahmin": m["tahmin"],
            "guven": m["guven"],
            "gecerli_kaynak_sayisi": m["gecerli_kaynak_sayisi"],
            "kaynak_sapma": m.get("kaynak_sapma"),
            "alt_ust": m.get("alt_ust"),
            "ai_metin": text,
            "ai_model": cfg["openrouter"]["model"] if text else None,
            "kayit_utc": iso(datetime.now(timezone.utc)),
        })
        existing_ids.add(m["mac_id"])
        added += 1
        no_ai += text is None
        write_json(path, todays)  # her tahminden sonra yaz; yarıda kesilirse kaybolmasın
    log(f"{added} yeni tahmin kaydedildi")
    HEALTH["sayilar"]["yeni_tahmin"] = added
    if no_ai:
        warn(f"{no_ai} tahmin AI metni olmadan kaydedildi (OpenRouter hatası, anahtar ya da yasak kelime)")


# ---------------------------------------------------------- AI yorumunun diğer dillere çevirisi
# Yorum Türkçe üretilir; config openrouter.ceviri_dilleri listesindeki diller için çevrilip "ai_metinler"de saklanır.
# Liste boşken (varsayılan) hiçbir istek atılmaz. Uygulama yorumu kullanıcının dilinde gösterir, yoksa göstermez.
TRANSLATION_LANGS = {"en": "English", "es": "Spanish", "de": "German", "fr": "French", "it": "Italian",
                     "pt": "Brazilian Portuguese", "ar": "Modern Standard Arabic"}
# Her dilde bahis dili yasak (Türkçedeki BANNED_WORDS'ün karşılıkları).
BANNED_FOREIGN = re.compile(
    r"\b(bet|bets|betting|odds|tips|tipster|bookmakers?|apuestas?|cuotas?|momios|wetten|wette|\w*wetten|wettanbieter\w*|quoten|tipps?|"
    r"paris sportifs?|cotes?|parieurs?|scommess\w*|quote|apostas?|bolão|quiniela|"
    r"رهان\w*|الرهان\w*|مراهن\w*|المراهن\w*|قمار|القمار|كازينو|المقامر\w*|مقامر\w*)\b",
    re.IGNORECASE,
)


# Model bazen metni çevirmeden Türkçe geri veriyor (19 Ara testi: 30'da 2). Takım adlarında Türkçe harf
# olabildiği için harfe değil, yorumlarda geçen Türkçe kelimelere bakılır.
TURKISH_WORDS = re.compile(
    r"\b(olasılı\w*|maç(?:ın|ı|ta|lar\w*)?|galibiyet\w*|beraberli\w*|göster\w*|nedeniyle|ancak|çünkü|için|"
    r"tahmin\w*|deplasman\w*|sahibi\w*|görünü\w*|yüksek|düşük)\b",
    re.IGNORECASE,
)


def is_turkish(text: str) -> bool:
    return bool(TURKISH_WORDS.search(text))  # tek kelime de yeter: yarım çeviriler de yakalansın


def _numbers(text: str) -> set[str]:
    """Çeviride korunması gereken sayılar. Gol sınırını anlatan 2 ve 3 yazıyla da yazılabildiği için
    ("üç veya daha fazla gol" -> "3 or more goals") karşılaştırmaya alınmaz; olasılıklar ve maç sayıları alınır."""
    return set(re.findall(r"\d+", text)) - {"2", "3"}


def numbers_ok(source: str, out: str) -> bool:
    """Yüzdeler ve 20'den büyük sayılar aynen kalmalı, yeni sayı eklenmemeli. Küçük sayılar (5 maç, 6. sıra)
    çeviride yazıyla geçebilir; Arapça çeviriler bu yüzden gereksiz reddediliyordu."""
    src, got = _numbers(source), _numbers(out)
    pct = set(re.findall(r"%\s?(\d+)", source)) - {"2", "3"}
    must = pct | {n for n in src if int(n) > 20}
    return got <= src and must <= got


def translate_ai(text: str, lang: str, cfg: dict, mac_id: str = "") -> str | None:
    """Türkçe AI yorumunu çevirir. Sayılar birebir korunmalı, yasak kelime olmamalı, yanıt tam cümleyle bitmeli."""
    oc = cfg["openrouter"]
    name = TRANSLATION_LANGS[lang]
    pct = "49 %" if lang == "fr" else "49%"
    prompt = (
        f"Translate the following football match assessment from Turkish into natural {name} for app users.\n"
        f"- Keep every number exactly as it is; write percentages like {pct}.\n"
        "- Keep team names unchanged.\n"
        "- Describe total goals as '3 or more goals' / 'at most 2 goals' in the target language; never use "
        "'over/under' or '2.5'.\n"
        "- Never use betting words (bet, odds, tips, bookmaker or their equivalents); say 'probability' instead.\n"
        + ("- Write all numbers with Western digits (0-9), never Arabic-Indic digits.\n" if lang == "ar" else "")
        + "- Output only the translated text, no title, quotes or notes.\n\n"
        f"{text}"
    )
    for attempt in range(2):
        if not ai_budget_ok(cfg):
            return None
        try:
            resp = requests.post(
                OPENROUTER_URL,
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": oc.get("ceviri_model") or oc["model"],
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": oc["max_tokens"],
                    "temperature": 0.2,
                    "reasoning": {"enabled": False},  # çeviri için düşünmeye gerek yok, token yakmasın
                    "usage": {"include": True},
                },
                timeout=oc["timeout_seconds"],
            )
            if resp.status_code != 200:
                log(f"HATA çeviri HTTP {resp.status_code}: {redact(resp.text[:200])}")
                continue
            body = resp.json()
            out = (body["choices"][0]["message"]["content"] or "").strip()
            cost = float((body.get("usage") or {}).get("cost") or 0)
            HEALTH["sayilar"]["ai_maliyet_usd"] = round(HEALTH["sayilar"].get("ai_maliyet_usd", 0) + cost, 5)
        except Exception as e:
            log(f"HATA çeviri: {type(e).__name__}: {redact(str(e))}")
            continue
        banned = BANNED_FOREIGN.search(out)
        complete = body["choices"][0].get("finish_reason") in (None, "stop") and out.endswith((".", "!", "?", "…", "؟"))
        turkish = is_turkish(out)
        if out and not banned and not turkish and complete and numbers_ok(text, out):
            log(f"{mac_id}: AI çevirisi {lang}, maliyet ${cost:.5f}")
            return out
        why = (f"yasak kelime '{banned.group(0)}'" if banned else "çevrilmemiş" if turkish
               else "yarım" if not complete else "sayılar değişti")
        log(f"{mac_id}: AI çevirisi {lang} kurallara uymadı: {why} (deneme {attempt + 1})")
    return None


def fill_ai_translations(cfg: dict) -> None:
    """Başlamamış maçların Türkçe yorumunu açık dillere çevirir (eksik olanları). Liste boşsa hiçbir şey yapmaz."""
    langs = [l for l in cfg["openrouter"].get("ceviri_dilleri", []) if l in TRANSLATION_LANGS]
    if not langs:
        return
    if not OPENROUTER_API_KEY:
        log("OPENROUTER_API_KEY yok, çeviri yapılmıyor")
        return
    done = failed = 0
    for path in sorted(PREDICTIONS.glob("*.json")):
        preds = read_json(path, [])
        changed = False
        for p in preds:
            if not p.get("ai_metin") or parse_time(p["baslama_utc"]) <= NOW:
                continue
            have = p.setdefault("ai_metinler", {})
            tries = p.setdefault("ceviri_deneme", {})
            for lang in langs:
                if have.get(lang) and is_turkish(have[lang]):
                    del have[lang]  # eski çevrilmemiş kayıt: yeniden çevrilsin
                    changed = True
                if have.get(lang) or tries.get(lang, 0) >= AI_MAX_ATTEMPTS:
                    continue
                if not ai_budget_ok(cfg):
                    break
                out = translate_ai(plain_goals(p["ai_metin"]), lang, cfg, p["mac_id"])
                changed = True
                if out:
                    have[lang] = out
                    done += 1
                else:
                    tries[lang] = tries.get(lang, 0) + 1
                    failed += 1
        if changed:
            write_json(path, preds)
    log(f"{done} AI çevirisi eklendi ({', '.join(langs)})")
    if failed:
        warn(f"{failed} AI çevirisi yapılamadı")


def fill_missing_ai(cfg: dict) -> None:
    """Henüz başlamamış maçlardan AI metni eksik kalanları (ör. OpenRouter kesintisi) tamamlar.
    Tahminin kendisi değişmez; yalnızca ai_metin ve ai_model alanları doldurulur."""
    history = load_all_predictions()
    record = read_json(PUBLIC_RECORD)
    filled = failed = 0
    for path in sorted(PREDICTIONS.glob("*.json")):
        preds = read_json(path, [])
        changed = False
        for p in preds:
            if parse_time(p["baslama_utc"]) <= NOW:
                continue
            if p.get("ai_metin") and list_conflict(p["ai_metin"], is_strong(p)):
                log(f"{p['mac_id']}: eski yorum liste durumuyla çelişiyor, yeniden yazılacak")
                p.update(ai_metin=None, ai_metinler={}, ceviri_deneme={}, ai_deneme=0)
                changed = True
            if p.get("ai_metin") or p.get("ai_deneme", 0) >= AI_MAX_ATTEMPTS:
                continue
            if not ai_budget_ok(cfg):
                break
            p["ai_deneme"] = p.get("ai_deneme", 0) + 1
            changed = True
            try:
                extra = None
                if parse_time(p["baslama_utc"]) > NOW and p.get("olasiliklar"):
                    ctx, dec = context_and_decision({**p, "durum": "ok"})
                    extra = baglam.facts_for_ai(p, ctx, dec)
                text = ai_analysis(p, cfg, history, record, extra_facts=extra)
            except Exception as e:
                log(f"AI hatası {p['mac_id']}: {redact(str(e))}")
                text = None
            if not text:
                failed += 1
                continue
            p["ai_metin"] = text
            p["ai_model"] = cfg["openrouter"]["model"]
            changed = True
            filled += 1
        if changed:
            write_json(path, preds)
    log(f"{filled} tahminin eksik AI metni tamamlandı")
    if failed:
        warn(f"{failed} tahminin eksik AI metni tamamlanamadı (OpenRouter hatası, anahtar ya da yasak kelime)")


# ---------------------------------------------------------- sonuç eşleştirme

def load_finished_matches() -> dict[str, dict]:
    """Arşivdeki bütün biten maçlar (tahmin edilmemiş olanlar dahil): mac_id -> maç bilgisi ve skor."""
    matches = {}
    # Önce ESPN, sonra The Odds API: ikisi de varsa The Odds API skoru geçerli olur.
    files = sorted(RAW_SCORES_ESPN.glob("*/*.json")) + sorted(RAW_SCORES.glob("*/*.json"))
    for f in files:
        raw = read_json(f, {})
        for ev in raw.get("response") or []:
            if not ev.get("completed") or not ev.get("scores"):
                continue
            goals = {s.get("name"): s.get("score") for s in ev["scores"]}
            try:
                h, a = int(goals[ev["home_team"]]), int(goals[ev["away_team"]])
            except (KeyError, TypeError, ValueError):
                continue
            matches[ev["id"]] = {"lig": f.stem, "baslama_utc": ev["commence_time"], "ev_sahibi": ev["home_team"],
                                 "deplasman": ev["away_team"], "ev_gol": h, "dep_gol": a}
    return matches


def load_final_scores() -> dict[str, dict]:
    """mac_id -> {"sonuc": '1'/'X'/'2', "skor": "2-1", "toplam_gol": 3} (sadece biten maçlar)."""
    return {
        mid: {"sonuc": "1" if h > a else "2" if a > h else "X", "skor": f"{h}-{a}", "toplam_gol": h + a}
        for mid, m in load_finished_matches().items()
        for h, a in [(m["ev_gol"], m["dep_gol"])]
    }


# ----------------------------------------------------------------- takım formu

FORM_LAST = 5        # formda gösterilen son maç sayısı
FORM_MIN_AI = 3      # AI yorumunda formdan bahsetmek için gereken en az maç


def _form_summary(games: list[dict]) -> dict:
    return {
        "mac": len(games),
        "galibiyet": sum(g["sonuc"] == "G" for g in games),
        "beraberlik": sum(g["sonuc"] == "B" for g in games),
        "maglubiyet": sum(g["sonuc"] == "M" for g in games),
        "atilan": sum(g["atilan"] for g in games),
        "yenilen": sum(g["yenilen"] for g in games),
        "ust25": sum(g["atilan"] + g["yenilen"] > 2.5 for g in games),
    }


def team_forms(finished: dict[str, dict]) -> dict[str, dict]:
    """Takım adı -> son maçları ve özetleri (tüm organizasyonlar; en yeni önce).

    Takım adları oran ve skor verisinde aynı kaynaktan (The Odds API) geldiği için doğrudan eşleşir.
    Arşiv 2026-10-10'da başladı; sezonun önceki maçları yok, bu yüzden puan durumu hesaplanmaz.
    """
    games: dict[str, list[dict]] = {}
    for m in finished.values():
        for team, rival, home, scored, conceded in (
            (m["ev_sahibi"], m["deplasman"], True, m["ev_gol"], m["dep_gol"]),
            (m["deplasman"], m["ev_sahibi"], False, m["dep_gol"], m["ev_gol"]),
        ):
            games.setdefault(team, []).append({
                "tarih": m["baslama_utc"][:10], "lig": m["lig"], "rakip": rival, "ic_saha": home,
                "atilan": scored, "yenilen": conceded,
                "sonuc": "G" if scored > conceded else "M" if scored < conceded else "B",
            })
    forms = {}
    for team, gs in games.items():
        gs.sort(key=lambda g: g["tarih"], reverse=True)
        last = gs[:FORM_LAST]
        forms[team] = {
            "son_maclar": last,
            "son": _form_summary(last),
            "ic_saha": _form_summary([g for g in gs if g["ic_saha"]][:FORM_LAST]),
            "deplasman": _form_summary([g for g in gs if not g["ic_saha"]][:FORM_LAST]),
        }
    return forms


def form_facts(m: dict, forms: dict[str, dict]) -> list[str]:
    """AI bağlamı: yeterli maçı olan takımların son form cümleleri."""
    facts = []
    for team, venue, venue_name in ((m["ev_sahibi"], "ic_saha", "iç sahada"), (m["deplasman"], "deplasman", "deplasmanda")):
        f = forms.get(team)
        if not f or f["son"]["mac"] < FORM_MIN_AI:
            continue
        s = f["son"]
        facts.append(
            f"{team} son {s['mac']} maçında {s['galibiyet']} galibiyet, {s['beraberlik']} beraberlik, "
            f"{s['maglubiyet']} mağlubiyet aldı; {s['atilan']} gol attı, {s['yenilen']} gol yedi; "
            f"bu maçların {s['ust25']} tanesinde 3 veya daha fazla gol oldu."
        )
        v = f[venue]
        if v["mac"] >= FORM_MIN_AI:
            facts.append(
                f"{team} {venue_name} son {v['mac']} maçında {v['galibiyet']} galibiyet, {v['beraberlik']} beraberlik, "
                f"{v['maglubiyet']} mağlubiyet aldı ({v['atilan']} attı, {v['yenilen']} yedi)."
            )
    return facts


def bucket_of(conf: float) -> str:
    for name, lo, hi in CONFIDENCE_BUCKETS:
        if lo <= conf < hi:
            return name
    return CONFIDENCE_BUCKETS[-1][0]


class RecordBuilder:
    """Bir market için isabet istatistiklerini toplar: genel, lig, güven aralığı, lig × güven, ay."""

    def __init__(self) -> None:
        self.overall = self._empty()
        self.by_league: dict[str, dict] = {}
        self.by_bucket = self._buckets()
        self.by_league_bucket: dict[str, dict] = {}
        self.by_month: dict[str, dict] = {}  # "2026-10" -> {"genel": stats, "0.30+": stats, ...}
        self.pending = 0

    @staticmethod
    def _empty() -> dict:
        return {"toplam_tahmin": 0, "tutan": 0, "isabet_orani": None, "beklenen_isabet": None,
                "sonuc_bekleyen": 0, "_olasilik_toplami": 0.0}

    @classmethod
    def _buckets(cls) -> dict:
        return {name: cls._empty() for name, _, _ in CONFIDENCE_BUCKETS}

    def add(self, league: str, kickoff: str, confidence: float, pick_prob: float, hit: bool | None) -> None:
        """hit None ise sonuç bekleniyor; pick_prob, tahmin edilen sonuca verilen olasılık."""
        bucket = bucket_of(confidence)
        month = parse_time(kickoff).astimezone(LOCAL_TZ).strftime("%Y-%m")
        month_stats = self.by_month.setdefault(month, {"genel": self._empty(), **self._buckets()})
        targets = (self.overall, self.by_league.setdefault(league, self._empty()), self.by_bucket[bucket],
                   self.by_league_bucket.setdefault(league, self._buckets())[bucket],
                   month_stats["genel"], month_stats[bucket])
        if hit is None:
            self.pending += 1
            for stats in targets:
                stats["sonuc_bekleyen"] += 1
            return
        for stats in targets:
            stats["toplam_tahmin"] += 1
            stats["tutan"] += int(hit)
            # Ortalaması "beklenen isabet" oranını verir: olasılıklar doğruysa isabet buna yakın çıkar.
            stats["_olasilik_toplami"] += pick_prob

    def build(self) -> dict:
        all_stats = (self.overall, *self.by_league.values(), *self.by_bucket.values(),
                     *(s for lb in self.by_league_bucket.values() for s in lb.values()),
                     *(s for mb in self.by_month.values() for s in mb.values()))
        for stats in all_stats:
            prob_sum = stats.pop("_olasilik_toplami", 0.0)
            if stats["toplam_tahmin"]:
                stats["isabet_orani"] = round(stats["tutan"] / stats["toplam_tahmin"], 4)
                stats["beklenen_isabet"] = round(prob_sum / stats["toplam_tahmin"], 4)
        return {
            **self.overall,
            "lig_bazinda": dict(sorted(self.by_league.items())),
            "guven_araligi_bazinda": self.by_bucket,
            "lig_guven_bazinda": dict(sorted(self.by_league_bucket.items())),
            "aylik": dict(sorted(self.by_month.items(), reverse=True)),
        }


def update_track_record() -> None:
    preds = load_all_predictions()
    results = load_final_scores()
    free_ids = {mid for ids in read_json(FREE_PICKS, {}).values() for mid in ids}
    h2h, totals = RecordBuilder(), RecordBuilder()
    history = []
    for p in preds:
        res = results.get(p["mac_id"])
        hit = p["tahmin"] == res["sonuc"] if res else None
        h2h.add(p["lig"], p["baslama_utc"], p["guven"], p["olasiliklar"][p["tahmin"]], hit)

        au = p.get("alt_ust")  # eski tahminlerde yok
        au_hit = None
        if au:
            if res:
                au_hit = au["tahmin"] == ("ust" if res["toplam_gol"] > au["cizgi"] else "alt")
            totals.add(p["lig"], p["baslama_utc"], au["guven"], au["olasiliklar"][au["tahmin"]], au_hit)

        if parse_time(p["baslama_utc"]) <= NOW:  # başlamış maçlar skor beklenirken de geçmişte görünür
            history.append({
                "mac_id": p["mac_id"],
                "lig": p["lig"],
                "ev_sahibi": p["ev_sahibi"],
                "deplasman": p["deplasman"],
                "baslama_utc": p["baslama_utc"],
                "olasiliklar": p["olasiliklar"],
                "tahmin": p["tahmin"],
                "guven": p["guven"],
                "alt_ust": au,
                "ai_metin": plain_goals(p["ai_metin"]),
                "ai_metinler": p.get("ai_metinler") or None,
                "gercek_sonuc": res["sonuc"] if res else None,
                "skor": res["skor"] if res else None,
                "toplam_gol": res["toplam_gol"] if res else None,
                "tuttu": hit,
                "alt_ust_tuttu": au_hit,
                "ucretsiz": p["mac_id"] in free_ids,
            })

    record = {"guncelleme_utc": iso(NOW), **h2h.build(), "alt_ust": totals.build()}
    write_json(TRACK_RECORD, record)
    write_json(PUBLIC_RECORD, record)
    history.sort(key=lambda x: x["baslama_utc"], reverse=True)
    write_json(PUBLIC_HISTORY, {"guncelleme_utc": iso(NOW), "mac_sayisi": len(history),
                                "maclar": history[:HISTORY_LIMIT]})
    log(f"track record: maç sonucu {record['tutan']}/{record['toplam_tahmin']}, "
        f"alt/üst {record['alt_ust']['tutan']}/{record['alt_ust']['toplam_tahmin']}, {h2h.pending} bekliyor")
    HEALTH["sayilar"].update(sonuclanan=record["toplam_tahmin"], tutan=record["tutan"], bekleyen=h2h.pending,
                             alt_ust_sonuclanan=record["alt_ust"]["toplam_tahmin"],
                             alt_ust_tutan=record["alt_ust"]["tutan"])

    # Bugün skoru çekilen bir ligde, çoktan bitmiş olması gereken maç hâlâ eşleşmediyse
    # (ertelendi ya da takım adı farklı) haber ver.
    for p in preds:
        start = parse_time(p["baslama_utc"])
        fetched_today = any((base / TODAY_STR / f"{p['lig']}.json").exists() for base in (RAW_SCORES, RAW_SCORES_ESPN))
        if fetched_today and p["mac_id"] not in results and NOW - timedelta(days=3) < start <= NOW - timedelta(hours=6):
            warn(f"{p['ev_sahibi']} - {p['deplasman']} ({p['baslama_utc']}) için skor gelmedi; "
                 "maç ertelenmiş ya da API'de bitmemiş görünüyor olabilir")


# ---------------------------------------------------------- uygulama çıktısı

MOVEMENT_LOOKBACK_DAYS = 7


def odds_movement(ids: set[str], pc: dict) -> dict[str, dict]:
    """Maç başlamadan önceki ilk ve son oran görüntüsündeki piyasa olasılıkları (uygulamadaki "olasılık değişimi").
    Tek görüntüsü olan maç listede yer almaz. Aynı gün üzerine yazılmış eski görüntüler de kullanılır."""
    oldest = (TODAY - timedelta(days=MOVEMENT_LOOKBACK_DAYS)).isoformat()
    files = [f for base in (RAW_ODDS, DATA / "raw" / "_onceki" / "odds") if base.exists()
             for f in base.glob("*/*.json") if f.parent.name >= oldest]
    seen: dict[str, dict[str, dict]] = {}
    for f in files:
        raw = read_json(f, {}) or {}
        fetched = raw.get("fetched_at_utc")
        if not fetched:
            continue
        for ev in raw.get("response") or []:
            if ev.get("id") not in ids or parse_time(fetched) >= parse_time(ev["commence_time"]):
                continue
            c = compute_event({**ev, "_league": raw.get("league") or f.stem.split("@")[0]}, pc)
            if c["durum"] == "ok":
                seen.setdefault(ev["id"], {})[fetched] = c["olasiliklar"]
    out = {}
    for mid, snaps in seen.items():
        if len(snaps) < 2:
            continue
        first, last = min(snaps), max(snaps)
        out[mid] = {"ilk_utc": first, "son_utc": last, "ilk": snaps[first], "son": snaps[last]}
    return out


LIVE_KEEP = timedelta(hours=4)


def write_public(computed: list[dict], cfg: dict) -> None:
    end = window_end(computed, cfg)
    saved = {p["mac_id"]: p for p in load_all_predictions()}
    finished = load_final_scores()
    matches = []
    for m in computed:
        start = parse_time(m["baslama_utc"])
        p = saved.get(m["mac_id"])
        # Başlayan maç, sonucu işlenip Geçmiş'e geçene kadar listede kalır (canlı skor bu satırda gösteriliyor).
        playing = bool(p) and NOW - LIVE_KEEP < start <= NOW and m["mac_id"] not in finished
        if not (playing or NOW < start <= end):
            continue
        item = {
            "mac_id": m["mac_id"],
            "lig": m["lig"],
            "ev_sahibi": m["ev_sahibi"],
            "deplasman": m["deplasman"],
            "baslama_utc": m["baslama_utc"],
        }
        if p:  # kayıtlı tahmin varsa onu göster (sonradan değişmez)
            item.update(durum="ok", olasiliklar=p["olasiliklar"], tahmin=p["tahmin"],
                        guven=p["guven"], alt_ust=p.get("alt_ust"), ai_metin=plain_goals(p["ai_metin"]),
                        ai_metinler=p.get("ai_metinler") or None)
        else:
            item.update(durum="yetersiz_veri", olasiliklar=None, tahmin=None, guven=None, alt_ust=None,
                        ai_metin=None, ai_metinler=None)
        # Arşivden hesaplanan son maçlar; takımın kaydı yoksa null. Uygulama 1.1'de gösterecek.
        forms = current_forms()
        item["form"] = {"ev_sahibi": forms.get(m["ev_sahibi"]), "deplasman": forms.get(m["deplasman"])}
        matches.append(item)
    matches.sort(key=lambda x: x["baslama_utc"])
    try:
        movement = odds_movement({m["mac_id"] for m in matches}, cfg["probability"])
    except Exception as e:  # olasılık değişimi ek bilgi; hesaplanamazsa yayın yine çıkar
        warn(f"olasılık değişimi hesaplanamadı: {e}")
        movement = {}
    for item in matches:
        item["hareket"] = movement.get(item["mac_id"])

    # Olgu + karar katmanı (baglam.py): seçim bandı, eleme nedenleri. Olasılık değişmez.
    sel_log = read_json(baglam.SELECTION_LOG, {})
    counts = {"guclu": 0, "net_favori": 0, "elenen": 0, "surpriz": 0}
    for item in matches:
        if item["durum"] != "ok":
            item["baglam"] = item["secim"] = None
            continue
        ctx, dec = context_and_decision(item)
        item["baglam"] = baglam.public_context(ctx)
        # Güçlü (Premium) tahmin: güven puanı eşiği. 26 Kas-6 Ara'daki %50-75 bant kuralı isabeti düşürdü
        # (ücretsiz 10/10 -> 3/5, güçlü %74 -> %56); bağlam yalnız gösterilir ve kaydedilir, seçimi daraltmaz.
        strong = is_strong(item)
        item["secim"] = {"guclu": strong, "net_favori": dec["net_favori"], "secildi": False,
                         "elenme": dec["elenme"] or None, "elenme_nedeni": dec["elenme_nedeni"],
                         "surpriz_ihtimali": dec["surpriz_ihtimali"]}
        baglam.record_selection(item, ctx, dec, NOW, sel_log)
        counts["guclu"] += strong
        counts["net_favori"] += dec["net_favori"]
        counts["elenen"] += bool(dec["elenme"])
        counts["surpriz"] += bool(dec["surpriz_ihtimali"])
    HEALTH["sayilar"]["baglam"] = counts
    write_json(baglam.SELECTION_LOG, dict(sorted(sel_log.items())))
    try:
        match_context().save()
    except Exception as e:
        warn(f"bağlam önbelleği yazılamadı: {e}")

    # Seçimler yalnız başlamamış maçlardan yapılır.
    upcoming = [x for x in matches if parse_time(x["baslama_utc"]) > NOW]
    free = choose_free_picks(upcoming, cfg["premium"]["gunluk_ucretsiz_guclu"], end)
    for item in matches:
        item["ucretsiz"] = item["mac_id"] in free
    picks = choose_top_picks(upcoming, end)
    chosen = {mid for ids in picks.values() for mid in ids}
    for item in matches:
        if item.get("secim"):
            item["secim"]["secildi"] = item["mac_id"] in chosen
    top = top_picks_public(picks, saved, load_final_scores())
    try:
        uclu = analysis_trio(matches, end, cfg)
    except Exception as e:  # ek özellik; çökerse yayın yine çıkar
        warn(f"analiz üçlüsü hazırlanamadı: {type(e).__name__}: {e}")
        uclu = None
    try:
        kombo = combinations(matches, end, cfg)
    except Exception as e:  # ek özellik; çökerse yayın yine çıkar
        warn(f"kombinasyonlar hazırlanamadı: {type(e).__name__}: {e}")
        kombo = None
    write_json(PUBLIC_TODAY, {"guncelleme_utc": iso(NOW), "mac_sayisi": len(matches), "maclar": matches,
                              "en_guclu_3": top, "analiz_uclu": uclu, "kombinasyonlar": kombo})
    log(f"public/bugun.json: {len(matches)} maç")
    HEALTH["sayilar"]["bugun_mac"] = len(matches)


def recent_games(m: dict) -> dict:
    """Takımların son 5 resmi maçı (kendi skoru önce, xG ile); FotMob önbelleğinden, eksikse çekilir."""
    out = {}
    ctx = match_context()
    kickoff = parse_time(m["baslama_utc"])
    for key in ("ev_sahibi", "deplasman"):
        tid = baglam.fotmob_team_id(m[key], ctx.tmap, NOW)
        if not tid:
            continue
        games = xg_model.collect({tid}, NOW)
        rows = []
        for g in games.values():
            if not g.get("utc") or g.get("ev_gol") is None or parse_time(g["utc"]) >= kickoff:
                continue
            xg = (lambda a, b: f" (xG {a}-{b})" if a is not None and b is not None else "")
            if g["ev"] == tid:
                rows.append((g["utc"], f"ev {g['ev_gol']}-{g['dep_gol']}" + xg(g["ev_xg"], g["dep_xg"])))
            elif g["dep"] == tid:
                rows.append((g["utc"], f"deplasman {g['dep_gol']}-{g['ev_gol']}" + xg(g["dep_xg"], g["ev_xg"])))
        out[key] = [txt for _, txt in sorted(rows, reverse=True)[:5]]
    return out


def analysis_trio(matches: list[dict], visible_until: datetime, cfg: dict) -> dict | None:
    """Günün Analiz Üçlüsü: gün tamamen yayın penceresine girince bir kez seçilir, sonra değişmez."""
    ac = cfg.get("analiz_uclu") or {}
    store = read_json(analiz_uclu.STORE, {})
    today_s = NOW.astimezone(LOCAL_TZ).date().isoformat()
    # Öğrenme: üçlü ve kombinasyon karnesi (tercih türü başına) modele geri bildirim olarak verilir.
    fb_stats = kombinasyon.learn(kombinasyon.graded_legs(
        [(store, "uclu"), (read_json(kombinasyon.STORE, {}), "kombo")], load_final_scores(), today_s))
    trio_feedback = kombinasyon.feedback_lines(fb_stats, [])
    if ac.get("acik") and OPENROUTER_API_KEY:
        by_day: dict[str, list[dict]] = {}
        for m in matches:
            if m["durum"] == "ok" and parse_time(m["baslama_utc"]) > NOW:
                by_day.setdefault(local_day(m["baslama_utc"]), []).append(m)
        for day, ms in sorted(by_day.items()):
            day_end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), LOCAL_TZ)
            if day in store or day_end > visible_until or not ai_budget_ok(cfg):
                continue
            rec = analiz_uclu.choose_day(day, ms, context_and_decision, recent_games, ac["model"],
                                         OPENROUTER_API_KEY, log, today=today_s, feedback=trio_feedback)
            if rec:
                store[day] = rec
                HEALTH["sayilar"]["ai_maliyet_usd"] = round(HEALTH["sayilar"].get("ai_maliyet_usd", 0)
                                                            + rec["maliyet_usd"], 5)
                write_json(analiz_uclu.STORE, dict(sorted(store.items())))
        # Gerekçe çevirileri (uygulama kullanıcının dilinde gösterir; yoksa Türkçe yerine hiç göstermez)
        langs = [l for l in cfg["openrouter"].get("ceviri_dilleri", []) if l in TRANSLATION_LANGS]
        changed = False
        for day, rec in store.items():
            if day < NOW.astimezone(LOCAL_TZ).date().isoformat():
                continue
            for item in rec["secimler"] + rec.get("elenenler", []):
                field = "gerekce" if "gerekce" in item else "neden"
                tr = item.setdefault(field + "_ceviri", {})
                for lang in langs:
                    if lang in tr or not ai_budget_ok(cfg):
                        continue
                    t = translate_ai(item[field], lang, cfg, item["mac_id"])
                    if t:
                        tr[lang] = t
                        changed = True
        if changed:
            write_json(analiz_uclu.STORE, dict(sorted(store.items())))
        try:
            match_context().save()
        except Exception:
            pass
    if not store:
        return None
    today = NOW.astimezone(LOCAL_TZ).date()
    return analiz_uclu.public(store, load_final_scores(), today.isoformat(), (today - timedelta(days=1)).isoformat())


def combinations(matches: list[dict], visible_until: datetime, cfg: dict) -> dict | None:
    """Günün Kombinasyonları (Sağlam/Dengeli/Cesur): gün tamamen yayın penceresine girince bir kez seçilir.
    Öğrenme: kendi karnemizden tercih türü başına olasılık düzeltmesi + yapay zekaya geri bildirim."""
    ac = cfg.get("analiz_uclu") or {}
    store = read_json(kombinasyon.STORE, {})
    results = load_final_scores()
    today = NOW.astimezone(LOCAL_TZ).date().isoformat()
    trio_store = read_json(analiz_uclu.STORE, {})
    legs = kombinasyon.graded_legs([(store, "kombo"), (trio_store, "uclu")], results, today)
    stats = kombinasyon.learn(legs)
    HEALTH["sayilar"]["kombinasyon_ogrenme"] = {k: v for k, v in stats.items() if v["n"] >= 5}
    feedback = kombinasyon.feedback_lines(stats, kombinasyon.package_history(store, results, today))
    by_day: dict[str, list[dict]] = {}
    for m in matches:
        if m["durum"] == "ok" and parse_time(m["baslama_utc"]) > NOW:
            by_day.setdefault(local_day(m["baslama_utc"]), []).append(m)
    for day, ms in sorted(by_day.items()):
        day_end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), LOCAL_TZ)
        if day in store or day_end > visible_until:
            continue
        use_ai = bool(ac.get("acik") and OPENROUTER_API_KEY and ai_budget_ok(cfg))
        notes = (trio_store.get(day) or {}).get("arastirma") or {}
        rec = kombinasyon.choose_day(day, ms, context_and_decision, recent_games, notes, stats, feedback,
                                     ac.get("kombinasyon_model") or ac.get("model", ""),
                                     OPENROUTER_API_KEY if use_ai else "", log)
        if rec:
            store[day] = rec
            HEALTH["sayilar"]["ai_maliyet_usd"] = round(HEALTH["sayilar"].get("ai_maliyet_usd", 0)
                                                        + rec["maliyet_usd"], 5)
            write_json(kombinasyon.STORE, dict(sorted(store.items())))
    # Paket mantık cümlelerinin çevirileri (Analiz Üçlüsü ile aynı yöntem)
    langs = [l for l in cfg["openrouter"].get("ceviri_dilleri", []) if l in TRANSLATION_LANGS]
    changed = False
    for day, rec in store.items():
        if day < today:
            continue
        for pk in (rec.get("paketler") or {}).values():
            if not pk.get("mantik"):
                continue
            tr = pk.setdefault("mantik_ceviri", {})
            for lang in langs:
                if lang in tr or not ai_budget_ok(cfg):
                    continue
                t = translate_ai(pk["mantik"], lang, cfg, pk["secimler"][0]["mac_id"])
                if t:
                    tr[lang] = t
                    changed = True
    if changed:
        write_json(kombinasyon.STORE, dict(sorted(store.items())))
    if not store:
        return None
    return kombinasyon.public(store, results, today,
                              (date.fromisoformat(today) - timedelta(days=1)).isoformat())


def choose_free_picks(matches: list[dict], per_day: int, visible_until: datetime) -> set[str]:
    """Her gün (TR saati, maç günü) güçlü tahminlerden N tanesini herkese açar.
    Hangisinin açılacağını kural yarışı belirler: kurallar yan yana çalışır, son 30 günde en çok tutan yayına geçer.
    Seçim kaydedilir ve değişmez: bir kez ücretsiz gösterilen tahmin ertesi gün kilitlenmez."""
    picks: dict[str, list[str]] = read_json(FREE_PICKS, {})
    race = read_json(kural_yarisi.STORE, {})
    today = NOW.astimezone(LOCAL_TZ).date().isoformat()
    rule, race_scores = kural_yarisi.active_rule(race, load_final_scores(), today, race.get("_aktif"))
    if rule != race.get("_aktif"):
        log(f"kural yarışı: ücretsiz tahmin kuralı {race.get('_aktif')} -> {rule} ({race_scores})")
    race["_aktif"] = rule
    HEALTH["sayilar"]["kural_yarisi"] = {"aktif": rule, "skorlar": race_scores}
    by_day: dict[str, list[dict]] = {}
    for m in matches:
        if m["durum"] == "ok" and (m.get("secim") or {}).get("guclu"):
            day = parse_time(m["baslama_utc"]).astimezone(LOCAL_TZ).date().isoformat()
            by_day.setdefault(day, []).append(m)
    for day, candidates in by_day.items():
        # Günün tüm maçları henüz tahmin penceresine girmediyse seçimi sonraki çalışmaya bırak.
        day_end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), LOCAL_TZ)
        if day not in picks and day_end > visible_until:
            continue
        kural_yarisi.record(day, candidates, race)
        chosen = picks.setdefault(day, [])
        first = kural_yarisi.RULES[rule](candidates)
        order = ([first] if first else []) + sorted(candidates, key=lambda x: x["guven"], reverse=True)
        for m in order:
            if len(chosen) >= per_day:
                break
            if m["mac_id"] not in chosen:
                chosen.append(m["mac_id"])
    write_json(FREE_PICKS, dict(sorted(picks.items())))
    write_json(kural_yarisi.STORE, dict(sorted(race.items())))
    return {mid for ids in picks.values() for mid in ids}


def local_day(utc_iso: str) -> str:
    return parse_time(utc_iso).astimezone(LOCAL_TZ).date().isoformat()


def choose_top_picks(matches: list[dict], visible_until: datetime) -> dict[str, list[str]]:
    """Her gün (TR saati) güçlü adaylardan (olasılık %50-75, eleme yok) güveni en yüksek 3'ünü "Günün En Güçlü 3'ü" seçer.
    Seçim, günün bütün maçları tahmin penceresine girince bir kez yapılır ve sonradan değişmez."""
    picks: dict[str, list[str]] = read_json(TOP_PICKS, {})
    by_day: dict[str, list[dict]] = {}
    for m in matches:
        # Aday: olasılık PICK_BAND içinde (çok bariz favoriler değil) ve hiçbir eleme kuralı tetiklenmemiş.
        if m["durum"] == "ok" and (m.get("secim") or {}).get("guclu"):
            by_day.setdefault(local_day(m["baslama_utc"]), []).append(m)
    for day, candidates in by_day.items():
        day_end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), LOCAL_TZ)
        if day in picks or day_end > visible_until or len(candidates) < TOP_PICKS_SIZE:
            continue
        best = sorted(candidates, key=lambda x: x["guven"], reverse=True)[:TOP_PICKS_SIZE]
        picks[day] = [m["mac_id"] for m in best]
    write_json(TOP_PICKS, dict(sorted(picks.items())))
    return picks


def top_picks_public(picks: dict[str, list[str]], saved: dict[str, dict], results: dict[str, dict]) -> dict:
    """Uygulamaya: bugünden itibaren seçilen günler, dünün sonucu ve tüm günlerin toplamı.
    Maç bilgisi karta gömülür; maç başlayınca bugun.json'dan düşse de kart eksiksiz kalır."""
    today = NOW.astimezone(LOCAL_TZ).date()

    def item(mid: str) -> dict | None:
        p = saved.get(mid)
        if not p:
            return None
        res = results.get(mid)
        return {"mac_id": mid, "lig": p["lig"], "ev_sahibi": p["ev_sahibi"], "deplasman": p["deplasman"],
                "baslama_utc": p["baslama_utc"], "tahmin": p["tahmin"], "olasilik": p["olasiliklar"][p["tahmin"]],
                "guven": p["guven"], "skor": res["skor"] if res else None,
                "tuttu": p["tahmin"] == res["sonuc"] if res else None}

    def day(d: str) -> dict:
        items = [x for x in (item(mid) for mid in picks[d]) if x]
        return {"tarih": d, "maclar": items, "tutan": sum(x["tuttu"] is True for x in items),
                "sonuclanan": sum(x["tuttu"] is not None for x in items)}

    days = [day(d) for d in sorted(picks)]
    done = [d for d in days if d["tarih"] < today.isoformat() and d["sonuclanan"] == len(d["maclar"]) > 0]
    yesterday = (today - timedelta(days=1)).isoformat()
    return {
        "gunler": [d for d in days if d["tarih"] >= today.isoformat()],
        "dun": next((d for d in days if d["tarih"] == yesterday), None),
        "genel": {"gun": len(done), "tam_isabet_gun": sum(d["tutan"] == len(d["maclar"]) for d in done),
                  "tahmin": sum(len(d["maclar"]) for d in done), "tutan": sum(d["tutan"] for d in done)},
    }


# ---------------------------------------------------------------------- main

def step(name: str, fn, *args) -> bool:
    log(f"== {name}")
    try:
        fn(*args)
        return True
    except Exception:
        log(traceback.format_exc())
        error(f"'{name}' adımı çöktü: {traceback.format_exc(limit=1).strip().splitlines()[-1]}")
        return False


def main() -> int:
    cfg = load_config()
    main_leagues = cfg["leagues"]
    # Milli takım turnuvaları yalnız ana liglerde maç yokken (milli ara) sorgulanır; kredi korunur.
    fallback = [lg for lg in cfg.get("yedek_ligler", []) if lg not in main_leagues]
    leagues = main_leagues + fallback  # skor, olasılık ve yayın tüm listeyle çalışır (kredi harcamaz)
    ok = True

    client = None
    if AI_ONLY:
        log("Kredisiz güncelleme: The Odds API'ye istek yok; ESPN skorları ve eksik AI yorumları")
        # ESPN ücretsiz: gün içinde biten maçların sonucu sabahı beklemeden işlenir.
        ok &= step("ESPN SONUÇ", fetch_espn_scores, leagues, cfg)
    elif ODDS_API_KEY:
        client = OddsClient(cfg["odds"]["min_remaining_credits"])
        active = []
        try:
            active = fetch_active_leagues(client, leagues)
        except Exception as e:
            ok = False
            error(f"aktif lig kontrolü: {e}")
        active_main = [lg for lg in active if lg in main_leagues]
        active_fallback = [lg for lg in active if lg in fallback]
        odds_leagues = []
        if active_main:
            odds_leagues = plan_odds(active_main, cfg, client.remaining, client)
            ok &= step("ORAN ÇEK", fetch_odds, client, odds_leagues, cfg)
        if active_fallback and not has_upcoming(active_main, cfg):
            log(f"ana liglerde {cfg['odds']['odds_lookahead_hours']} saatte maç yok; milli takım turnuvalarına bakılıyor")
            extra = plan_odds(active_fallback, cfg, client.remaining, client)
            odds_leagues = odds_leagues + extra
            ok &= step("MİLLİ MAÇ ORAN ÇEK", fetch_odds, client, extra, cfg)
        HEALTH["sayilar"]["oran_ligleri"] = odds_leagues
        # Skorlar önce ESPN'den (ücretsiz); bulunamayanların ligleri için The Odds API yedek.
        # Sezonu biten ligin bekleyen tahminleri olabilir; skor için aktiflik şartı yok.
        ok &= step("ESPN SONUÇ", fetch_espn_scores, leagues, cfg)
        score_leagues = leagues_needing_scores(leagues, cfg)
        # Kupalarda The Odds API skoru uzatma gollerini içerebilir (tahmin 90 dakikaya göre) → yedek kullanılmaz.
        skipped_cups = [lg for lg in score_leagues if lg in CUP_LEAGUES]
        if skipped_cups:
            warn(f"kupa maçı skoru ESPN'de bulunamadı, yedek kaynak kullanılmıyor (uzatma riski): {skipped_cups}")
        score_leagues = [lg for lg in score_leagues if lg not in CUP_LEAGUES]
        HEALTH["sayilar"]["skor_ligleri"] = score_leagues
        if score_leagues:
            ok &= step("SONUÇ ÇEK", fetch_scores, client, score_leagues, cfg)
        else:
            log("Skoru beklenen bitmiş maç yok, sonuç çekilmiyor")
    else:
        ok = False
        error("ODDS_API_KEY yok; sadece mevcut veriyle devam edildi")

    computed = []
    try:
        events = latest_odds_events(leagues, cfg["odds"]["stale_odds_max_days"])
        computed = [compute_event(ev, cfg["probability"]) for ev in events]
        insufficient = sum(1 for m in computed if m["durum"] != "ok")
        log(f"== OLASILIK: {len(computed)} maç, {insufficient} yetersiz veri")
    except Exception:
        ok = False
        log(traceback.format_exc())
        error(f"'OLASILIK' adımı çöktü: {traceback.format_exc(limit=1).strip().splitlines()[-1]}")

    # Önceki günlerden eksik kalanlar önce; yeni tahminler kendi AI denemesini yapıyor.
    ok &= step("EKSİK AI TAMAMLA", fill_missing_ai, cfg)
    if not AI_ONLY:
        ok &= step("TAHMİN KAYDET", save_new_predictions, computed, cfg)
    # API'ye istek atmaz (arşivdeki skorlarla çalışır); sadece-AI çalışmasında da geçmiş metinleri tazelenir.
    ok &= step("AI ÇEVİRİ", fill_ai_translations, cfg)
    ok &= step("SONUÇ EŞLEŞTİR", update_track_record)
    ok &= step("UYGULAMA ÇIKTISI", write_public, computed, cfg)

    ok = ok and not HEALTH["hatalar"]
    if client is not None:
        HEALTH["sayilar"].update(kalan_kredi=client.remaining, harcanan_kredi=client.spent)
    if AI_ONLY:
        merge_todays_health()
    write_health()
    log("Bitti" + ("" if ok else " (bazı adımlarda hata var, yukarıya bakın)"))
    return 0 if ok else 1


def merge_todays_health() -> None:
    """Sadece-AI çalışması günün asıl durum dosyasını ezmesin: sayıları ve diğer uyarıları koru,
    eksik AI uyarısını bu çalışmanın sonucuyla değiştir."""
    old = read_json(HEALTH_DIR / f"{TODAY_STR}.json", {}) or {}
    HEALTH["hatalar"] = old.get("hatalar", []) + HEALTH["hatalar"]
    kept = [w for w in old.get("uyarilar", []) if "AI metni" not in w]
    HEALTH["uyarilar"] = list(dict.fromkeys(kept + HEALTH["uyarilar"]))
    HEALTH["sayilar"] = {**old.get("sayilar", {}), **HEALTH["sayilar"]}


def write_health() -> None:
    try:
        write_json(HEALTH_DIR / f"{TODAY_STR}.json", {"tarih": TODAY_STR, "zaman_utc": iso(NOW), **HEALTH})
    except Exception as e:  # durum dosyası yazılamasa da günlük iş tamamlanmış sayılır
        log(f"durum dosyası yazılamadı: {e}")


if __name__ == "__main__":
    sys.exit(main())
