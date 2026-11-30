# Giden E-postalar ekranı (2026-11-27, commit yok)

Neden: Komutan mağazanın müşterilere gönderdiği bütün e-postaları panelde tek ekranda izlemek istedi
(brif: Shopify/Uygulamalar/Gullu-Posta/PANEL-GIDEN-EPOSTALAR-BRIFI.md).

- Sayfa `/giden-epostalar` (giden_epostalar.py, giden_epostalar_service.py, templates/giden_epostalar.html),
  Gelen Yorumlar'ın kardeşi; admin, sayfa_yetki kodu `giden_epostalar`, Paneller → Shopify (Site) menüsü +
  ana sayfa hızlı düğmesi.
- Yalnız okuma, iki SQLite `mode=ro`: Güllü Posta (`GULLU_POSTA_DB`, varsayılan
  /home/musir/shopify-uygulamalari/gullu-posta/data/gullu_posta.sqlite3 → sends, suppressions,
  announcements, job_runs) + Güllü Yorum (`requests`; bağlantı/maskeleme gelen_yorumlar_service'ten).
- Kaynaklar bağımsız: biri yoksa diğeri görünür, üstte "… verisine ulaşılamadı" bandı. Tablo yoksa boş,
  sütun yoksa NULL (`_sec`) → Güllü Posta 0.2.0 sütunları (email_masked, first_clicked_at, click_count)
  gelince kod değişmeden dolar.
- Kararlar: sayılar yalnız delivered=1; "bugün" İstanbul günü; hatırlatma ayrı satır ve gitti sayılır;
  yorum tıklaması (first_viewed_at) hatırlatmadan sonraysa hatırlatmaya, değilse isteğe yazılır (çift sayılmaz);
  job_runs ayrıntısındaki adres benzeri metin maskelenir; ok=0 son 20 iş, (deneme) soluk.
- Adres görünürlüğü (Komutan kararı 2026-11-27: "sadece adminlere tam görünsün diğerlerine maskeli"):
  karar sunucuda; rota `session.get('role') == 'admin'` ise `oku(yonetici=True)` çağırır, servis varsayılanı
  maskeli. Sayfa istisnayla başka role açılsa da o kullanıcının yanıtında tam adres hiç yok. Tam adres
  kaynağı: sends.email (boş/sütun yoksa email_masked), Güllü Yorum'da requests.email. Sahip (is_owner)
  bayrağı ayrıca sayılmaz, yalnız rol; job_runs ayrıntısı yöneticiye de maskeli. Gelen Yorumlar değişmedi.
- Abonelikten çıkan = suppressions.reason `unsubscribe_link` + `one_click` (eski `unsubscribe` de sayılır).
- Test: tests/test_giden_epostalar.py (`python -m pytest tests/test_giden_epostalar.py --noconftest -q`),
  14 test; 2026-11-27'de gelen_yorumlar + sayfa_yetki testleriyle birlikte 35 geçti.
- 2026-11-30 (Komutan: "iki sütunu da ekle"; ilk hâli commit dbf703c, bu ek yerelde, commit yok):
  listeye "Neye tıkladı" + "Sipariş" sütunları, özet kartına "E-postadan sonra sipariş veren".
  - Neye tıkladı: Güllü Posta `clicks` (send_id, url, clicked_at) TEK sorguda okunur (`_tiklananlar`),
    gönderim başına farklı url, ilk tıklanan önce, en çok 3 + "+N". Kısa ad: /products/<ad> → ad,
    /collections/<ad> → "Koleksiyon: <ad>", kök → "Ana sayfa". Bağlantı YALNIZ https + gullushoes.com
    (ve alt alanları), ters bölü/boşluk içeren reddedilir; başkası düz metin (`_tiklanan`).
  - Sipariş: sends.order_name + ordered_at (İstanbul); panel hesaplamaz, Güllü Posta yazar. Başlıkta
    "e-postadan sonraki 7 günde" (kanıt değil, yardım kutusunda yazıyor).
  - Kart sayısı: son 30 günde giden e-postalardaki FARKLI sipariş no (aynı sipariş iki e-postada bir sayılır).
  - Güllü Yorum satırlarında iki sütun da "—". clicks tablosu / sütunlar yoksa eskisi gibi çalışır.
  - Test: 18 test (gelen_yorumlar ile 30 geçti).
- 2026-11-30 (Komutan: "her gün kaç tane ne gitti, kaç tane ne açıldı… günlük kaydı görebileyim";
  yerelde, commit yok; önceki ekler 11d004b ile yayında): açılma + "Günlük Kayıt".
  - Türler 7: sepet-hatirlatma, uye-hatirlatma eklendi (Güllü Posta 0.4.0; koordinatör düzeltmesi).
  - Açılma sütunları: sends.first_opened_at / open_count; requests.opened_at (istek) / reminder_opened_at
    (hatırlatma). Sütun yoksa NULL okunur, ekran eskisi gibi. `Gonderim.acildi` = açılış damgası dolu YA DA
    tıklama var. Listede "Açıldı (yaklaşık)" sütunu: damga varsa saat, yalnız tıklama varsa "Açıldı" rozeti,
    yoksa "—" (sütun henüz yokken "Açılmadı" demek yanlış olurdu). Özet kartı "Açan (yaklaşık)" + oran.
  - Günlük Kayıt: `gunluk(gonderimler, sayfa, simdi)` zaten okunan satırlardan tek geçişte toplar (ek sorgu
    yok, panel yazmaz). Gün × tür, hücre gitti / açıldı / tıkladı, Toplam sütunu, üstte dönem toplamı;
    İstanbul günü, yalnız delivered=1; yalnız gönderim olan günler satır olur. `?gunluk=N` 30'ar gün geriye
    (üst sınır 120), "Daha eski" yalnız daha eski gönderim varsa görünür.
  - Test: 22 test (gelen_yorumlar ile 34 geçti).
- 2026-11-30 akşam (Komutan canlıda gördü, 5f2e1e8 yayında: Günlük Kayıt için "çok karışık olmuş istemiyorum
  bunu", Tür Bazında Gönderim için "buraya eklensinler daha kompakt kolay anlaşılır"; yerelde, commit yok):
  - Gün × tür ızgarası ("30 / 12 / 4" hücreleri), `gunluk()`, `?gunluk=N` ve "Daha eski" KALDIRILDI.
  - Yerine `tur_tablosu(gonderimler, gun, simdi)`: tür başına (gitti, açıldı, tıkladı) seçilen İstanbul günü +
    son 30 gün; hücrede tek sayı, sıfır soluk "0", altta kalın Toplam. Son 30 gün özet kartlarıyla aynı eşik
    (şimdi − 30 gün), seçilen günden bağımsız. Bilinmeyen tür 7 türün altına satır olur.
  - Gün seçici kart başlığında: ‹ tarih › + "Bugün"; `?gun=YYYY-MM-DD`, geçersiz/gelecek tarih bugün sayılır,
    bugünde › düğmesi kapalı. tur/bas/bit/sayfa korunur, sayfa `#tur-bazinda`ya döner. 30 günden eski gün de seçilebilir.
  - Test: 22 test (gelen_yorumlar ile 34 geçti).
- Deploy: tablo/migration yok; git pull + restart yeter. Yol farklıysa .env'e GULLU_POSTA_DB.
