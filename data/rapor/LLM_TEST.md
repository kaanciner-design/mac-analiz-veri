# Yapay zeka tahmin testi: google/gemini-2.5-flash-lite

Arşivdeki 432 maç (yanıt alınamayan 2). Toplam maliyet $0.066.

| Yöntem | Log kaybı (düşük iyi) | Brier (düşük iyi) | Kazananı bilme |
|---|---:|---:|---:|
| Piyasa | 0.8986 | 0.5255 | %61.8 |
| Yapay zeka, piyasasız (A) | 0.9496 | 0.5611 | %55.6 |
| Yapay zeka, piyasayı görerek (B) | 0.9018 | 0.5276 | %62.3 |

Yapay zeka (A) piyasadan farklı sonucu seçti: 87 maç. Bu maçlarda yapay zeka %22, piyasa %53 bildi.

## Örnek gerekçeler

- Eyüpspor - Goztepe: Eyüpspor'un evinde daha iyi performans göstermesi ve Goztepe'nin deplasmanlarda zorlanması, beraberlik ihtimalini de artırıyor.
- Torino - Udinese: Torino'nun ev sahibi avantajı ve Udinese'nin son deplasmanlardaki zayıf savunması göz önüne alındığında ev sahibi galibiyeti daha olası.
- Levante - Sevilla: Sevilla'nın son maçlardaki daha iyi formu ve Levante'nin evdeki zayıf savunması göz önüne alındığında deplasman galibiyeti daha olası.
- Coventry City - Newcastle United: Newcastle'ın son form ve xG verileri Coventry'ye göre daha iyi. Eksik oyuncu durumu da deplasman ekibini destekliyor.
- Villarreal - Napoli: Villarreal evinde güçlü, Napoli ise deplasmanda gol bulabiliyor. Beraberlik de olası.
- Viking FK - Bayern Munich: Bayern Munich'in son maçlardaki üstün performansı ve gol atma gücü, Viking FK'ya karşı favori olmalarını sağlıyor.
- Arsenal - Lille: Arsenal evinde daha güçlü ve son maçlarında daha iyi performans gösterdi. Lille'in deplasman performansı zayıf.
- Atlético Madrid - Manchester United: Atlético Madrid'in ev sahibi avantajı ve son lig maçlarındaki form üstünlüğü, Manchester United'ın ise deplasman ve ligdeki istikrarsızlığı dikkate alındı.
