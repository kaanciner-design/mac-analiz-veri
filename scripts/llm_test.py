"""Yapay zeka modeli maç olasılığı tahmin edebiliyor mu? Arşivdeki maçlarda geriye dönük test.

Her maç için modele YALNIZ maç öncesi bilgiler verilir (son 5 maç skor + xG, eksik oyuncular; B varyantında
piyasa olasılıkları da). Model 1/X/2 olasılığı ve kısa gerekçe döndürür. Sonuç gerçek skorla karşılaştırılır.
  A: piyasasız (modelin kendi tahmin gücü)      B: piyasa olasılıkları da verilir (piyasaya katkısı)
Ortam: OPENROUTER_API_KEY. Model: argüman ya da LLM_MODEL (varsayılan google/gemini-2.5-flash-lite).
Çıktı: data/rapor/LLM_TEST.md, data/baglam/llm_test_sonuc.json
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baglam  # noqa: E402
import xg_model  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_MD = ROOT / "data" / "rapor" / "LLM_TEST.md"
OUT_JSON = ROOT / "data" / "baglam" / "llm_test_sonuc.json"
EKSIK = ROOT / "data" / "baglam" / "tarihsel_eksikler.json"
KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
MODEL = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LLM_MODEL", "google/gemini-2.5-flash-lite"))


def last_games(tid: int, before, matches: dict, n: int = 5) -> list[str]:
    g = []
    for m in matches.values():
        if not m.get("utc") or m.get("ev_gol") is None:
            continue
        t = xg_model._p(m["utc"])
        if t >= before:
            continue
        if m["ev"] == tid:
            g.append((t, f"ev {m['ev_gol']}-{m['dep_gol']} (xG {m['ev_xg']}-{m['dep_xg']}), {m['turnuva']}"))
        elif m["dep"] == tid:
            g.append((t, f"deplasman {m['dep_gol']}-{m['ev_gol']} (xG {m['dep_xg']}-{m['ev_xg']}), {m['turnuva']}"))
    g.sort(reverse=True)
    return [f"{t:%d.%m} {s}" for t, s in g[:n]]


def prompt(r, h_games, a_games, eks, with_market: bool) -> str:
    L = [f"Maç: {r['ev_sahibi']} (ev sahibi) - {r['deplasman']} (deplasman), {r['lig']}, {r['baslama_utc'][:10]}",
         f"{r['ev_sahibi']} son maçları (kendi skoru önce): " + ("; ".join(h_games) or "veri yok"),
         f"{r['deplasman']} son maçları (kendi skoru önce): " + ("; ".join(a_games) or "veri yok")]
    if eks:
        L.append(f"Eksik oyuncu: ev {eks['ev']['eksik']} (ilk 11 değerine oranı {eks['ev']['eksik_oran']}), "
                 f"deplasman {eks['dep']['eksik']} (oran {eks['dep']['eksik_oran']})")
    if with_market:
        p = r["P"]
        L.append(f"Bahis piyasası ortalama olasılıkları: ev %{p[0]*100:.0f}, beraberlik %{p[1]*100:.0f}, deplasman %{p[2]*100:.0f}")
    L.append("Bu bilgilere dayanarak maç sonucunun olasılıklarını tahmin et. Yalnız şu JSON'u döndür: "
             '{"ev": 0.xx, "beraberlik": 0.xx, "deplasman": 0.xx, "gerekce": "en fazla 25 kelime"}')
    return "\n".join(L)


def ask(text: str) -> tuple[list[float] | None, str, float]:
    for _ in range(3):
        try:
            r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                              headers={"Authorization": f"Bearer {KEY}"},
                              json={"model": MODEL, "messages": [{"role": "user", "content": text}], "temperature": 0,
                                    "max_tokens": 200, "usage": {"include": True}}, timeout=60)
            if r.status_code != 200:
                continue
            b = r.json()
            c = b["choices"][0]["message"]["content"] or ""
            m = re.search(r"\{.*\}", c, re.S)
            j = json.loads(m.group(0))
            p = [float(j["ev"]), float(j["beraberlik"]), float(j["deplasman"])]
            s = sum(p)
            if s <= 0:
                continue
            return [max(x / s, 0.01) for x in p], j.get("gerekce", ""), float((b.get("usage") or {}).get("cost") or 0)
        except Exception:
            continue
    return None, "", 0.0


def main():
    import numpy as np
    if not KEY:
        sys.exit("OPENROUTER_API_KEY yok")
    now = datetime.now().astimezone()
    tmap = baglam._read(baglam.TEAM_MAP, {})
    matches = baglam._read(xg_model.MATCHES, {})
    eks = baglam._read(EKSIK, {})
    jobs = []
    for r in xg_model.archive_rows():
        h = baglam.fotmob_team_id(r["ev_sahibi"], tmap, now)
        a = baglam.fotmob_team_id(r["deplasman"], tmap, now)
        if not h or not a:
            continue
        ko = xg_model._p(r["baslama_utc"])
        hg, ag = last_games(h, ko, matches), last_games(a, ko, matches)
        if len(hg) < 3 or len(ag) < 3:
            continue
        jobs.append((r, hg, ag, eks.get(r["mac_id"])))
    print(f"[llm] {MODEL}: {len(jobs)} maç", flush=True)

    def run(job):
        r, hg, ag, e = job
        pa, ga, ca = ask(prompt(r, hg, ag, e, False))
        pb, gb, cb = ask(prompt(r, hg, ag, e, True))
        return {"mac_id": r["mac_id"], "mac": f"{r['ev_sahibi']} - {r['deplasman']}", "y": r["y"], "P": r["P"],
                "A": pa, "B": pb, "gerekce_A": ga, "gerekce_B": gb, "maliyet": ca + cb}

    with ThreadPoolExecutor(8) as ex:
        res = [x for x in ex.map(run, jobs)]
    ok = [x for x in res if x["A"] and x["B"]]
    y = np.array([x["y"] for x in ok])

    def score(key):
        Q = np.array([x[key] for x in ok])
        return (float(-np.mean(np.log(np.clip(Q[np.arange(len(y)), y], 1e-9, 1)))),
                float(np.mean(Q.argmax(1) == y)), float(np.mean(np.sum((Q - np.eye(3)[y]) ** 2, 1))))

    sP, sA, sB = score("P"), score("A"), score("B")
    cost = sum(x["maliyet"] for x in res)
    L = [f"# Yapay zeka tahmin testi: {MODEL}", "",
         f"Arşivdeki {len(ok)} maç (yanıt alınamayan {len(res) - len(ok)}). Toplam maliyet ${cost:.3f}.", "",
         "| Yöntem | Log kaybı (düşük iyi) | Brier (düşük iyi) | Kazananı bilme |", "|---|---:|---:|---:|",
         f"| Piyasa | {sP[0]:.4f} | {sP[2]:.4f} | %{sP[1] * 100:.1f} |",
         f"| Yapay zeka, piyasasız (A) | {sA[0]:.4f} | {sA[2]:.4f} | %{sA[1] * 100:.1f} |",
         f"| Yapay zeka, piyasayı görerek (B) | {sB[0]:.4f} | {sB[2]:.4f} | %{sB[1] * 100:.1f} |", ""]
    A = np.array([x["A"] for x in ok]); P = np.array([x["P"] for x in ok])
    dis = A.argmax(1) != P.argmax(1)
    if dis.any():
        L.append(f"Yapay zeka (A) piyasadan farklı sonucu seçti: {int(dis.sum())} maç. Bu maçlarda yapay zeka "
                 f"%{np.mean(A.argmax(1)[dis] == y[dis]) * 100:.0f}, piyasa %{np.mean(P.argmax(1)[dis] == y[dis]) * 100:.0f} bildi.")
    L += ["", "## Örnek gerekçeler", ""] + [f"- {x['mac']}: {x['gerekce_A']}" for x in ok[:8]]
    OUT_MD.write_text("\n".join(L) + "\n", encoding="utf-8")
    OUT_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
