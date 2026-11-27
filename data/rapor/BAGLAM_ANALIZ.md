# Bağlam etkenleri: piyasaya katkı analizi

Veri: 25303 lig maçı (8 lig, 2018/2019'den itibaren). Eğitim 15801 maç (2018/19–2022/23), test 9502 maç (2023/24 ve sonrası; model bu maçları hiç görmedi).

## Model karşılaştırması (test, düşük daha iyi)

| Model | Log kaybı | Brier |
|---|---:|---:|
| Piyasa (bugünkü yöntem) | 0.98514 | 0.58767 |
| Piyasa + kalibrasyon | 0.98395 | 0.58711 |
| Piyasa + kalibrasyon + bağlam | 0.98405 | 0.58720 |

Bağlamın kalibrasyona ek katkısı (log kaybı): -0.00010

## Etken başına etki (gerçekleşen − piyasanın beklediği)

| Etken | Eğitim n | Eğitim fark | Test n | Test fark |
|---|---:|---:|---:|---:|
| Ev sahibi küme baskısında → ev kazanır | 2260 | +0.4 | 1545 | -0.0 |
| Deplasman küme baskısında → deplasman kazanır | 2198 | -1.1 | 1450 | -0.7 |
| Hedefsiz favori, rakip küme baskısında → favori kazanır | 85 | -2.6 | 51 | +0.2 |
| Hedefsiz takım (her durum) → o takım kazanır | 506 | -0.5 | 357 | -0.6 |
| Şampiyonluk yarışındaki takım → kazanır | 1272 | +1.2 | 719 | +5.0 |
| Favori 3 gün veya daha az dinlendi, rakip daha fazla → favori kazanır | 863 | +0.4 | 319 | +3.1 |
| İki takım küme baskısında → beraberlik | 1130 | +0.9 | 827 | +2.6 |

Not: Avrupa kupası maçları bu veride yok; dinlenme yalnız lig maçlarından hesaplandı. Eksik oyuncu etkisi ayrı ölçülüyor (FotMob, arşivimizdeki maçlar).

## Eksik oyuncular (FotMob, arşivimizdeki 459 maç, Ekim–Kasım 2026)

| Durum | n | Beklenen | Gerçekleşen | Fark |
|---|---:|---:|---:|---:|
| Favorinin eksik değeri rakipten 10+ puan fazla → favori kazanır | 37 | %53.4 | %67.6 | +14.1 (±16.1) |
| Rakibin eksik değeri favoriden 10+ puan fazla → favori kazanır | 44 | %54.9 | %63.6 | +8.7 (±14.7) |
| Tüm maçlar → favori kazanır | 459 | %53.8 | %61.4 | +7.7 (±4.6) |

5 katlı çapraz doğrulama: piyasa 0.9013, piyasa+eksik 0.9031 (eksik bilgisi tahmini kötüleştirdi).
Not: FotMob'un maç sonrası eksik listesi seyrek (takım başına ortalama 0.4 oyuncu); ölçüm sınırlı.

## Sonuç
Puan durumu, motivasyon, dinlenme ve eksik oyuncu bilgisi piyasa olasılığına eklenince tahmin iyileşmiyor:
piyasa bu açık bilgileri zaten fiyatlıyor. Kanıtlanmış tek iyileştirme kalibrasyon (piyasanın favorileri
sistematik olarak hafife alması). Avrupa maçı/rotasyon etkisi henüz ölçülmedi (veri yok).
