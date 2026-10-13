# Futbol Veri Arşivi

Futbol maçlarının oranlarını, bunlardan hesaplanan olasılıkları, kısa AI analizlerini ve maç sonuçlarını her gün toplayan arşiv. GitHub Actions günde bir kez (06:00 UTC) `scripts/run_daily.py` dosyasını çalıştırır ve değişen dosyaları `data: YYYY-MM-DD` mesajıyla commit'ler. Sunucu, veritabanı ya da ücretli servis kullanılmaz.

Gerekli GitHub Secrets: `ODDS_API_KEY`, `OPENROUTER_API_KEY`, `PUBLIC_DEPLOY_KEY` (yayın reposuna yazma izni olan deploy key).

Bu repo **private**: ham oranlar The Odds API şartları gereği yeniden dağıtılmaz. Workflow her çalışmada `public/*.json` dosyalarını (oran içermez) public [mac-analiz-public](https://github.com/kaanciner-design/mac-analiz-public) reposuna kopyalar. Sadece yayınlamak için workflow'u `sadece_yayinla` seçeneğiyle elle çalıştırabilirsin; bu kredi harcamaz.

## Klasör yapısı

```
config.json                   ligler, kredi eşiği, olasılık filtreleri, OpenRouter modeli
scripts/run_daily.py          günlük akışın tamamı
.github/workflows/daily.yml   zamanlanmış + elle tetiklenebilen workflow
data/
  kredi_log.csv               The Odds API'ye yapılan her isteğin kredi durumu
  raw/odds/YYYY-MM-DD/{lig}.json     ham oran yanıtları (her gün)
  raw/scores/YYYY-MM-DD/{lig}.json   ham skor yanıtları (skoru beklenen maçı olan günlerde)
  predictions/YYYY-MM-DD.json        o gün kaydedilen tahminler (sadece ekleme, değiştirme yok)
  track_record.json           isabet istatistikleri
public/
  bugun.json                  önümüzdeki 48 saatin maçları
  basari.json                 track_record.json'un kopyası
  gecmis.json                 sonuçlanmış tahminler (en yeni 300)
```

Uygulama bu dosyaları yayın reposundan okur: `https://raw.githubusercontent.com/kaanciner-design/mac-analiz-public/main/<dosya>`

## Dosya formatları

Tüm zamanlar UTC ve ISO 8601 (`2026-10-12T18:00:00Z`) biçimindedir. Sonuç kodları: `"1"` ev sahibi, `"X"` beraberlik, `"2"` deplasman.

**raw/…/{lig}.json**: API yanıtı `response` alanında hiç değiştirilmeden durur.
```json
{"fetched_at_utc": "...", "league": "soccer_epl", "endpoint": "/v4/sports/soccer_epl/odds",
 "params": {"regions": "eu", "markets": "h2h", "oddsFormat": "decimal"}, "response": [ ... ]}
```

**kredi_log.csv**: `zaman_utc, endpoint, lig, http_durum, kalan, kullanilan, son_istek_maliyeti`

**predictions/YYYY-MM-DD.json**: liste. Her eleman:
```json
{"mac_id": "...", "lig": "soccer_epl", "ev_sahibi": "...", "deplasman": "...",
 "baslama_utc": "...", "olasiliklar": {"1": 0.48, "X": 0.28, "2": 0.24},
 "tahmin": "1", "guven": 0.20, "gecerli_kaynak_sayisi": 12,
 "ai_metin": "...", "ai_model": "anthropic/claude-sonnet-5.5", "kayit_utc": "..."}
```
AI çağrısı başarısız olursa `ai_metin` alanı `null` olur.

AI yorumu (`ai_metin`) yalnızca kendi verimizden üretilir: maç olasılıkları, 2.5 alt/üst olasılığı ve bağlam olarak (yeterli örnek varsa) lig ortalaması, veri kaynakları arasındaki uyum (`kaynak_sapma`, sadece uç durumlarda) ve kendi başarı kaydımız. Sakatlık, form gibi veriler kullanılmaz ve model bunları uydurmaması için kısıtlanır. Model ve düşünme ayarı `config.json` → `openrouter`; istek maliyeti loglanır ve günlük toplamı sağlık raporunda `ai_maliyet_usd` olarak tutulur. Modelleri karşılaştırmak için `ai-test` iş akışı (elle çalıştırılır, dosya değiştirmez).

**track_record.json**
```json
{"guncelleme_utc": "...", "toplam_tahmin": 40, "tutan": 22, "isabet_orani": 0.55, "sonuc_bekleyen": 9,
 "lig_bazinda": {"soccer_epl": {"toplam_tahmin": 8, "tutan": 5, "isabet_orani": 0.625}},
 "guven_araligi_bazinda": {"0-0.15": {...}, "0.15-0.30": {...}, "0.30+": {...}}}
```
`toplam_tahmin` sadece sonucu belli olan tahminleri sayar. Bu dosya her çalışmada tüm tahminler ve skorlar kullanılarak sıfırdan hesaplanır.

**public/bugun.json**: oran ve bahis şirketi bilgisi içermez.
```json
{"guncelleme_utc": "...", "mac_sayisi": 2, "maclar": [
  {"mac_id": "...", "lig": "...", "ev_sahibi": "...", "deplasman": "...", "baslama_utc": "...",
   "durum": "ok", "olasiliklar": {...}, "tahmin": "1", "guven": 0.20, "ai_metin": "..."},
  {"...": "...", "durum": "yetersiz_veri", "olasiliklar": null, "tahmin": null, "guven": null, "ai_metin": null}]}
```

**public/gecmis.json**: `bugun.json`'daki alanlara ek olarak `gercek_sonuc` (`"1"/"X"/"2"`), `skor` (`"2-1"`) ve `tuttu` (bool). En yeni maç en başta.

## Olasılık hesabı

Sadece `h2h` marketi kullanılır. Her şirket için ham olasılık `1/oran` olarak hesaplanır. Toplamı (overround) 1.00 ile 1.15 arasında olmayan şirket o maç için elenir. Kalan şirketlerin olasılıkları normalize edilip ortalaması alınır. En az 3 geçerli şirket yoksa maç `yetersiz_veri` olarak işaretlenir. Güven skoru, en yüksek iki olasılık arasındaki farktır.

## Alt/Üst 2,5

Aynı oran isteğinde `totals` marketi de çekilir (`markets=h2h,totals`). Her şirketin 2,5 gol çizgisindeki üst/alt fiyatları aynı overround filtresinden geçirilip normalize edilir ve ortalaması alınır. En az 3 geçerli kaynak yoksa o maç için alt/üst tahmini üretilmez (`alt_ust: null`); bu durum, ana çizgiyi 3,5'e kaydırılan tek taraflı maçlarda görülür. Tahmin, olasılığı yüksek olan taraftır; güven, iki olasılık arasındaki farktır ve maç sonucu tahminiyle aynı seviye sınırlarını kullanır. Sonuç, skorun toplam golünden belirlenir. Başarı kaydı `basari.json` içindeki `alt_ust` bölümünde, maç sonucuyla aynı yapıda tutulur.

## Kredi bütçesi

The Odds API dokümanına göre `/v4/sports` kota harcamaz. `/odds` isteği 2 kredi (2 market × 1 bölge), `daysFrom` ile yapılan `/scores` isteği 2 kredi tutar. Krediyi korumak için istekler lig bazında seçilir:

- **Oran:** Sadece önümüzdeki 72 saatte maçı olan ligler (`odds_lookahead_hours`). Yeni fikstürleri görmek için her lig en geç 3 günde bir yenilenir (`odds_refresh_days`).
- **Skor:** Sadece başlamasının üzerinden 2,5 saat geçmiş (`scores_after_kickoff_hours`) ve skoru henüz alınmamış bir tahmini olan ligler. `daysFrom=3` ile son 3 gün kapsanır; böylece maç bittikten sonraki sabah sonuç gelir.

Ekim 2026 fikstürüyle yapılan hesaba göre aylık tüketim, alt/üst marketiyle birlikte (oran isteği 2 kredi) yaklaşık 440 kredidir. Kalan kredi 30'un altına düşerse istek atılmaz ve son 3 günün mevcut oran verisiyle devam edilir. Tüm aktif liglerin skorlarını zorla çekmek için: `FORCE_SCORES=1`.

## Günlük tetikleme

GitHub bu repoda `schedule` olaylarını başlatmadığı için (2026-10-12'de doğrulandı) workflow her sabah [cron-job.org](https://cron-job.org) üzerinden API ile başlatılır:

- `POST https://api.github.com/repos/kaanciner-design/mac-analiz-veri/actions/workflows/daily.yml/dispatches`
- Başlıklar: `Accept: application/vnd.github+json`, `Authorization: Bearer <token>`, `X-GitHub-Api-Version: 2022-11-28`
- Gövde: `{"ref":"main","inputs":{"otomatik":"true"}}`, başarılı yanıt `204`

Token, sadece bu repoya erişen ve yalnızca **Actions: Read and write** izni olan fine-grained bir token'dır. Süresi dolunca yenilenmelidir. `otomatik=true` ile başlatılan çalışma, günün verisi zaten varsa veri çekmez; bu yüzden aynı gün iki kez tetiklenmesi kredi harcamaz.

## Otomatik izleme

Her çalışmanın sonunda `scripts/health_check.py` çalışır ve sistemin durumunu değerlendirir. Kontrol ettiği durumlar:

- **Hata:** script, commit ya da yayın adımı başarısız oldu; bir ligin oran veya skor isteği hata verdi; API anahtarı eksik.
- **Uyarı:** AI metni olmadan kaydedilen tahminler; skoru gelmeyen ya da 3 günü geçtiği için artık alınamayacak maçlar; atlanan çalışma günleri; kalan kredinin 100'ün altına düşmesi; aylık tüketimin limite yaklaşması; tetikleyici token'ın süresinin dolmasına 30 günden az kalması.

Sorun olduğunda `sistem-uyarisi` etiketli bir GitHub Issue açılır (zaten açıksa yorum eklenir) ve repo sahibi e-postayla bilgilendirilir. Sorunlar düzeldiğinde issue otomatik kapanır. Her pazartesi kredi ve isabet oranlarını içeren `haftalik-ozet` issue'su gönderilir. Her çalışmanın ayrıntıları `data/health/YYYY-MM-DD.json` dosyasında saklanır. Eşikler `config.json` → `izleme` bölümündedir.

Bilinen sınır: cron-job.org tamamen durursa hiç çalışma olmaz, dolayısıyla uyarı da üretilmez. Bu durumda cron-job.org'un kendi hata bildirimleri devreye girer. Atlanan günler, bir sonraki çalışmada uyarı olarak bildirilir.
