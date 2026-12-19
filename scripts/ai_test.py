#!/usr/bin/env python3
"""AI yorumu denemesi: son ham oran verisinden yaklaşan birkaç maç için, verilen modellerle yorum üretir
ve sadece ekrana yazar. Hiçbir dosyaya yazmaz, The Odds API kredisi harcamaz.

Kullanım: python scripts/ai_test.py "model1,model2" [maç_sayısı] [reasoning_json]
          python scripts/ai_test.py "ceviri:model1,model2" [yorum_sayısı]   (çeviri karşılaştırması)
"""

from __future__ import annotations

import glob
import json
import sys

import run_daily as r


def ceviri_testi(models: list[str], count: int) -> None:
    """Kayıtlı son yorumları verilen modellerle bütün dillere çevirir (üretimdeki istem ve kontrollerle)."""
    from concurrent.futures import ThreadPoolExecutor

    cfg = r.load_config()
    texts = [p["ai_metin"] for path in sorted(r.PREDICTIONS.glob("*.json"))[-6:]
             for p in r.read_json(path, []) if p.get("ai_metin")][-count:]
    langs = cfg["openrouter"]["ceviri_dilleri"]
    jobs = [(i, lang, model) for i in range(len(texts)) for lang in langs for model in models]

    def run(job: tuple[int, str, str]) -> str | None:
        i, lang, model = job
        c = {**cfg, "openrouter": {**cfg["openrouter"], "ceviri_model": model}}
        return r.translate_ai(r.plain_goals(texts[i]), lang, c, f"{model} #{i}")

    with ThreadPoolExecutor(6) as ex:
        out = dict(zip(jobs, ex.map(run, jobs)))
    for i, text in enumerate(texts):
        print("=" * 80 + f"\nTR: {r.plain_goals(text)}")
        for lang in langs:
            for model in models:
                print(f"\n[{lang}] {model}\n{out[(i, lang, model)]}")
    for model in models:
        ok = [v for k, v in out.items() if k[2] == model]
        print(f"SONUÇ {model}: {sum(v is not None for v in ok)}/{len(ok)} kontrolden geçti")


def main() -> None:
    if sys.argv[1].startswith("ceviri:"):
        ceviri_testi([m.strip() for m in sys.argv[1][7:].split(",") if m.strip()],
                     int(sys.argv[2]) if len(sys.argv) > 2 else 5)
        return
    models = [m.strip() for m in sys.argv[1].split(",") if m.strip()]
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    cfg = r.load_config()
    if len(sys.argv) > 3 and sys.argv[3].strip():
        cfg["openrouter"]["reasoning"] = json.loads(sys.argv[3])

    latest: dict[str, dict] = {}
    for path in sorted(glob.glob(str(r.RAW_ODDS / "*" / "*.json"))):
        data = r.read_json(r.Path(path))
        for ev in data["response"]:
            ev["_league"] = data["league"]
            latest[ev["id"]] = ev
    upcoming = [
        m for m in (r.compute_event(ev, cfg["probability"]) for ev in latest.values())
        if m["durum"] == "ok" and r.parse_time(m["baslama_utc"]) > r.NOW
    ]
    upcoming.sort(key=lambda m: m["baslama_utc"])
    # Çeşitlilik: farklı güven seviyelerinden seç (net favori, favori, dengeli).
    by_bucket: dict[str, list[dict]] = {}
    for m in upcoming:
        by_bucket.setdefault(r.bucket_of(m["guven"]), []).append(m)
    picked: list[dict] = []
    while len(picked) < count and any(by_bucket.values()):
        for bucket in list(by_bucket):
            if by_bucket[bucket] and len(picked) < count:
                picked.append(by_bucket[bucket].pop(0))

    history = r.load_all_predictions()
    record = r.read_json(r.PUBLIC_RECORD)
    for m in picked:
        facts = r.ai_context(m, history, record)
        print("=" * 80)
        print(f"{m['ev_sahibi']} - {m['deplasman']} ({r.LEAGUE_NAMES.get(m['lig'], m['lig'])})")
        print(f"olasılıklar={m['olasiliklar']} güven={m['guven']} sapma={m['kaynak_sapma']} "
              f"alt_üst={(m.get('alt_ust') or {}).get('olasiliklar')}")
        print("bağlam:", json.dumps(facts, ensure_ascii=False))
        for model in models:
            text = r.ai_analysis(m, cfg, history, record, model=model)
            print(f"\n--- {model}\n{text}")
    print("=" * 80)


if __name__ == "__main__":
    main()
