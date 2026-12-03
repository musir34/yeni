# Eritme kartı: 259 eklendi + stoğa göre sıralama (2026-12-03)

Komutan anasayfa geri bildirimi (Agentation çubuğu):

- `eritme_gorevi.py` `COK_SATAN_MODELLER` listesine **259** eklendi (grup Komutan'a soruldu: Çok Satan).
  Aynı liste `stok_katalog.py` PDF kataloğunu da besler → 259 orada da çıkar.
- `_grup_stoklari`: model çipleri artık stoğa göre çoktan aza sıralı; stoğu 0 olanlar en altta.
  Eşit stokta sabit liste sırası korunur. "Kopyala" düğmesi de bu sırayla kopyalar.
- Neden: 0 stoklu modeller üstte kalabalık yapıyordu.
- Yerelde, commit yok. Deploy: `git pull && systemctl restart gullupanel.service`.
