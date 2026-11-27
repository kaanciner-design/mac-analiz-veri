# Kendi xG modelimiz: arşiv testi

Maç: 422 (iki takımın da en az 4 önceki maçı olan arşiv maçları; model her maçta yalnız öncesini gördü)

| Yöntem | Log kaybı (düşük iyi) | Kazananı bilme |
|---|---:|---:|
| Piyasa | 0.9012 | %62.1 |
| Kendi xG modelimiz (piyasasız) | 0.9535 | %55.9 |

Çapraz doğrulamalı birleşim: piyasa 0.9010 → piyasa+model 0.9023 (katlarda model ağırlığı [0.0, 0.0, 0.1, 0.05, 0.0])

Model ile piyasa aynı favoriyi seçti: 332/422. Aynı seçtiklerinde isabet %64.5, ayrıştıklarında piyasa %53.3 / model %24.4.
