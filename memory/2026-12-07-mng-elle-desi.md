# MNG gönderilerinde elle desi (2026-12-07)

**İstek:** Site siparişi / değişim / yeni sipariş gönderilerinde desi girilemiyordu, hep çift başına 2 desi
gidiyordu. Komutan şartı: gönderi girilen desiyle açılmalı; MNG kaydı 2 desi, etiket başka desi OLMAZ.

**Kök:** `mng_kargo/govde.py` `parca_adetle` desiyi yalnız çift sayısından hesaplıyordu; giriş yeri yoktu.

**Değişen:**
- `models.py` + `scripts/create_kargo_gonderi_table.py`: `kargo_gonderi.desi INTEGER NULL` (additive).
  Boşsa eski hesap (2 × çift) aynen sürer. **Betik restart ÖNCESİ çalıştırılmalı.**
- `govde.py`: `desi_oku()` (boş → None, 1..150 tam sayı, değilse ValueError), `parca_adetle(adet, desi)`.
- `servis.py`: `_istek_kur` hem createOrder hem createbarcode için kayıttaki desiyi
  kullanır (ikisi hep aynı); `desi_guncelle()` — MNG'de desi güncelleme servisi yok, bu yüzden
  `tutar_guncelle` ile aynı desen: iptal + aynı referansla yeniden aç; barkodluysa eski etiket geçersiz,
  yeni barkodu takip işi alır. Kurye aldıysa ya da MNG iptali reddederse desi değişmez.
- `routes.py`: `POST /kargo-gonderi/<id>/desi`; liste sayfasında Desi sütunu (kurye alana kadar düzenlenir)
  + "!" yardım düğmesi.
- Formlara (değişim / yeni sipariş) desi kutusu önce eklendi, Komutan emriyle aynı gün GERİ ALINDI:
  desi açılışta hep otomatik (ürün sayısına göre), elle düzenleme YALNIZ /kargo-gonderi sayfasından.
- `tests/test_kargo_gonderi.py`: 4 yeni test (50 geçti, izole sqlite).

**Notlar:**
- Site siparişi otomatik açıldığı için formu yok; desi /kargo-gonderi sayfasından, tercihen etiket basılmadan
  önce girilir (sayfa admin/manager).
- kg beyanı değişmedi (çift başına 1 kg).
- Commit yok, deploy bekliyor.
