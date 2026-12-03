# Shopify fiyat eşitleme: Trendyol − 100 TL (3 Aralık 2026)

**Ne değişti:** Shopify ↔ Trendyol Fiyat Karşılaştırma sayfasındaki "eşitle" artık Trendyol satış
fiyatını aynen yazmıyor; hedef fiyatı yazıyor: `Product.sale_price − 100 TL`, taban 649,90 TL
(`shopify_site/shopify_price_compare.py`: `PRICE_OFFSET`, `PRICE_FLOOR`, `_target_price`).

**Kurallar:**
- Site Trendyol'u izler: fiyat hedeften pahalıysa düşürülür, ucuzsa yükseltilir (Komutan düzeltmesi, 3 Aralık).
- Üretim modu modelleri dahil (Komutan kararı, 3 Aralık).
- compareAtPrice (üstü çizili fiyat) ve stok gönderilmez.
- Sayfadaki fark ve durum artık hedefe göre: Hedefte / Site pahalı / Site ucuz. Tabloya ve
  CSV'ye "Hedef (TL)" sütunu eklendi.

**Neden:** Komutan: site Trendyol'dan 100 TL ucuz olsun (1999,90 → 1899,90). İlk adım elle düğme;
otomatik çalışma ve Trendyol kampanyasına katılım bilgisi sonraki aşama.

**Test:** `python -m pytest --noconftest tests/test_shopify_price_sync.py` (24 geçti).

## Ek (3 Aralık 2026, akşamüstü): canlı müşteri fiyatı ve otomatik takip

- Kaynak fiyat artık Trendyol'un `products/approved` cevabındaki `price.priceSeenByCustomer`
  (müşterinin gördüğü, indirim dahil fiyat); yoksa `salePrice`, Trendyol'dan gelmeyen barkodda
  `Product.sale_price`. Komutan 099 / 073 / 078 üzerinden alanın doğru olduğunu teyit etti.
- Satışta olmayan bedende indirim görünmediği için, ilandaki satıştaki bedenlerin en düşük fiyatı
  ilanın tüm bedenlerine uygulanır (`fetch_trendyol_prices`).
- `app.py` zamanlanmış iş `shopify_price_follow` (15 dk, Komutan emri): `follow_trendyol_prices`. Koruma: tek
  çalışmada varyantların %30'undan fazlası değişecekse hiçbir şey yazmaz, günlüğe uyarı düşer;
  o durumda sayfadan "Tümünü eşitle" ile elle yapılır (ilk kurulum böyle olacak).
  Kapatmak için: `DISABLE_JOBS_IDS=shopify_price_follow`.
- Kupon okunmuyor (Trendyol entegrasyon belgelerinde ucu yok). Ucuz model denetçi henüz yok.
- Test: 28 geçti. Canlı okuma denendi (4.435 barkod); Shopify'a yazma denenmedi.

## Ek (3 Aralık 2026, akşam): üstü çizili fiyat

- Eşitleme artık `compareAtPrice` da yazar: Trendyol müşteri fiyatı (site fiyatının 100 TL üstü).
  Hedef tabana takılıp müşteri fiyatından düşük kalmıyorsa (müşteri fiyatı ≤ 649,90) boşaltılır.
- Neden: ilk eşitlemeden sonra 48 üründe (495 beden) eski üstü çizili fiyat satış fiyatının altında kaldı.
- Otomatik iş artık fiyatı tutan modelleri de eşitlemeden geçirir (eskimiş üstü çizili fiyat için);
  %30 koruması yalnız satış fiyatı değişimini sayar.
