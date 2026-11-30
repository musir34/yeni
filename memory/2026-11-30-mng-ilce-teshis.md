# MNG "ilçe bulunamadı" teşhisi (2026-11-30, yerelde, commit yok)

Komutan: "ilçeyi bulamama sorunu devam ediyor, 7 hatalı var, kalıcı çözüm lazım."

## 7 kaydın dökümü (kargo_gonderi, durum=hata, hepsi Shopify)
- 5 kayıt (#1764 Muş/Sunay, #1763 Bursa/Şehreküstü, #1759 Batman/Fatih, #1757 Adana/Mithat Paşa,
  #1699 Ankara/Eryaman Tunahan): adreste İLÇE ADI HİÇ YOK, yalnız mahalle. Müşteri Shopify "şehir"
  alanına ili yazıyor (ödeme sayfasında ilçe alanı yok) → alici_kur ilçeyi boşaltıyor. Kod yalnız
  ilçe adını metinde arıyor (cbs.ilce_coz), mahalleden ilçeye giden veri yok.
- 1 kayıt (#1754 Mersin "yemişehir"): yazım hatası. DÜZELTİLDİ: cbs.ilce_coz birebir bulamazsa
  difflib ile yakın ad (sözcük ve ilçe adı ≥6 harf, eşik 0.85). Test: tests/test_mng_adres.py.
- 1 kayıt (#1756): il KARABÜK seçili, şehir alanı "TRABZON" (adres Trabzon Sanayi Mah. Ayakkabıcılar
  Sitesi) → il çelişkisi; otomatik çözülmedi, insan bakmalı.

## Bilgiler
- MNG ilçe listesi sağlam: 82 il, 994 ilçe; 882 ad Türkiye'de tek, 28 ad birden çok ilde.
- Yerel .env MNG şifresi bayat (401/20013) → MNG yoklamaları sunucudan koşturulmalı.
- Canlı DB okuması oturumda engelli; sorgu scratchpad'e yazılıp Komutan `! ssh ... psql -f - < dosya`
  ile koşturuyor (`!` satırı Git Bash, PowerShell değil).

## Mahalleden ilçe (aynı gün yazıldı)
- MNG CBS'de mahalle servisi YOK (getneighborhoods vb. sunucudan yoklandı, hepsi 404).
- Kaynak: github.com/ubeydeozdmr/turkiye-api (MIT) → `scripts/mahalle_ilce_uret.py` ile
  `mng_kargo/mahalle_ilce.json` ({plaka: {mahalle anahtarı: [ilçe adları]}}, 27.899 anahtar, 700 KB).
- `cbs.mahalle_ilceleri(il_kodu, adres)`: "X mah/mh/mahallesi/mahalesi" önündeki 3-2-1 sözcük aranır.
  `alici_tamamla` sırası: ilçe adı birebir → mahalle TEK ilçedeyse o → yazım hatası (difflib).
  Mahalle birden çok ilçedeyse tahmin yok; `servis._ilce_hatasi` adayları hata mesajına yazar.
- Yan düzeltmeler: MNG "PÜTÜRGE " (sonda boşluk) ve "12 ŞUBAT" (= Onikişubat) artık eşleşiyor.
- 7 kaydın sonucu (gerçek MNG listesiyle yerelde): #1763 OSMANGAZİ, #1759 MERKEZ, #1699 ETİMESGUT,
  #1754 YENİŞEHİR çözülüyor; #1764 (Hasköy/Merkez) ve #1757 (Ceyhan/Seyhan) aday gösterir;
  #1756 il çelişkisi elle.
- Testler: test_mng_adres + test_mng_kargo + test_kargo_gonderi 101 geçti (--noconftest).

## AÇIK
- Çift ilçeli mahallede posta kodu ayırt edebilir (veri setinde mahalle posta kodu var) ama
  kargo_gonderi'de posta kodu saklanmıyor → kolon gerekir, yapılmadı.
- İl çelişkisi (#1756): mahalle seçili ilde yok, şehir alanındaki ilde tek → otomatik il değiştirme yapılmadı.
- Deploy: commit + push, git pull && systemctl restart gullupanel.service; sonra hatalı kayıtlarda Yeniden Dene.
