# Ürün yükleme "AI motoru yanıt vermedi" teşhisi (2026-12-02)

**Belirti:** /urun-yukleme taslak üretiminde "AI motoru yanıt vermedi — motor ayarını ve sunucu
kurulumunu kontrol edin." (30 Kasım 2026 16:10, taslak 17a4951062e5).

**Bulgu:** Sunucu günlüğünde `[URUN-AI] claude hata:` satırının devamı BOŞ. Claude
`--output-format json` ile çalışırken hata nedenini stderr'e değil stdout'a yazıyor; kod yalnız
stderr'i günlüğe alıyordu.

**Değişiklik:** `urun_yukleme/ai_metin.py` `_claude_calistir` — günlük satırı stderr boşsa stdout'u
yazar (tek satır). Davranış değişmedi, yalnız günlük.

**Kök neden:** Sunucuda elle `claude -p` → `401 OAuth access token is invalid`. 20 Kasım'da .env'e
yazılan 1 yıllık CLAUDE_CODE_OAUTH_TOKEN ~10 günde geçersiz olmuş (neden iptal olduğu bilinmiyor);
.env satırı biçimce sağlam. Çözüm: yeniden `claude setup-token` + .env + gunicorn HUP.

**İkinci sebep (2026-12-03):** Token düzeldikten sonra hata sürdü. Sayfadaki Claude model kutusunda
elle yazılmış `claude-fable-5.2` (noktalı) vardı → 404. Doğrusu `claude-fable-5-2` (tireli; sunucuda
denendi). `templates/urun_yukleme.html` öneri listesine eklendi.

**Yan bulgu (aynı günlük):** "730734 önekinde barkod aralığı doldu" — Stiletto için yeni önek
kararı Komutan'da.

## 2026-12-03 — Kaydederken motoru dene (Komutan kararı)

Codex'te de aynı arıza çıktı: 'urun' Codex modeli `gpt-5.6` ChatGPT hesabıyla desteklenmiyor. Model
listesini canlı çekmenin yolu yok (abonelik oturumu liste vermiyor); bunun yerine:

- `urun_yukleme/ai_metin.py`: `_claude_ham` (cevap, hata) döner; `_claude_hata_mesaji` nedeni stdout
  JSON'undan alır; `motor_dene()` kayıtlı motor+modeli küçük çağrıyla dener (90 sn).
- `urun_yukleme/routes.py`: POST `/urun-yukleme/api/motor-dene`.
- `ai_asistan/blueprint.py`: `_codex_hata_mesaji` — Codex hata metni artık stdout'taki gerçek neden
  (AI Asistan ve Q&A'yı da etkiler; yalnız hata metni değişir).
- `templates/urun_yukleme.html`: "Motoru Kaydet" sonrası deneme sonucu (yeşil/kırmızı); öneri listesi
  kısa adlar (opus/sonnet/fable) + claude-fable-5-2; Codex listesinden gpt-5.2/5.6 çıktı.
- Test: tests/test_urun_yukleme_shopify_eksik.py (17 geçti, --noconftest + sqlite).

Uçtan uca (sunucuda gerçek çağrı) denenmedi; deploy bekliyor.

## 2026-12-03 — Trendyol "link gerektiren özellik" reddi (040, 39 varyantın 29'u)

Motor düzelince ilk yüklemede batch reddi: AI, serbest metinli "Paket Görseli (arka/ön)" ve
"Kullanım Talimatı" özelliklerine düz yazı yazmış; Trendyol bunlarda görsel/dosya LİNKİ istiyor.
Fix: `urun_yukleme/routes.py` `_GEREKSIZ_OZELLIK` desenine iki ad eklendi → AI kataloğuna girmez,
öneri üretilmez. Ada göre eleme; Trendyol başka link özelliği eklerse desene eklenir.
Mevcut taslakta (040) bu üç kutu elle boşaltılıp yeniden yüklenmeli.

## 2026-12-03 — Kısmen reddedilen batch taslağı kilitliyordu

040'ta özellik kutuları boşaltılıp yeniden yüklenmek istenince "Taslak yüklemeye uygun durumda
değil: gonderildi". Kök: batch COMPLETED gelince reddedilen varyant (hatali > 0) olsa da taslak
"gonderildi" sayılıyor, yukle() yalnız hazir/hata kabul ediyordu. Fix (`urun_yukleme/routes.py`):
- yukle(): durum "gonderildi" + batch_sonuc.hatali > 0 ise yeniden yüklemeye izin.
- _yukle_worker: hatali > 0 ise Trendyol "tamam" sayılmaz, yeniden gönderilir.
- _trendyol_gonder: tekrar denemede yalnız önceki batch'in reddettiği barkodlar gider.
Test: test_trendyol_tekrar_denemede_yalniz_reddedilen_barkodlar_gider (18 geçti).

## 2026-12-03 — Link isteyen özellikler gönderim anında ayıklanıyor

040, 041, 036 üst üste aynı retle düştü: deploy'dan önce üretilmiş taslaklarda AI'nın yazdığı
"Kullanım Talimatı" / "Paket Görseli" metni duruyordu ve elle silme adımı atlanıyordu.
Fix (`urun_yukleme/routes.py` `_trendyol_gonder`): kategori özelliklerinden adı
`_LINK_ISTEYEN_OZELLIK` desenine uyanların düz metin değeri gönderimden çıkarılır (http ile
başlayan gerçek link kalır). Elle silmeye gerek kalmadı; eski taslaklar da düzelir.
Trendyol kimlikleri (Stiletto): 1324 Kullanım Talimatı, 1244/1245 Paket Görseli.
