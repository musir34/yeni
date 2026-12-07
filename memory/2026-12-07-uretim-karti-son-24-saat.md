# Üretim kartı: son 24 saat çift + ortalama fiyat (2026-12-07)

**İstek:** Anasayfa "Üretim Modelleri" kartına son 24 saatte gelen siparişlerin toplam çifti ve
ortalama satış fiyatı (Komutan kart seçimi: Üretim kartı).

**Değişen:**
- `uretim_gorevi.py`: `_son24()` — 30 günlük satırları son 24 saate süzüp aynı `_hesapla` ile
  özetler; sonuç `uretim_ozeti()["son24"]` (toplam_siparis, toplam_cift, ort_fiyat, ort_fiyat_str).
- `templates/home.html`: özet kutularının altına iki kutu + bilgi (i) açıklamasına bir satır.
- `tests/test_uretim_son24.py`: saf hesap testi (DB yok).

**Notlar:**
- Pencere kayan 24 saattir (takvim günü değil), kesim `utcnow` (order_date naive UTC).
- Yenilenme kartın mevcut 5 dk önbelleğiyle; ayrı saatlik iş yok.
- Fiyat kuralı kartın geri kalanıyla aynı: Trendyol satır fiyatı; SH-/DG- çifte girer, fiyata girmez.
- Commit yok, deploy bekliyor.
