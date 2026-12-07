"""Anasayfa üretim kartı: son 24 saat toplam çift + ortalama çift fiyatı (saf hesap, DB yok)."""
from datetime import datetime, timedelta

import uretim_gorevi as u

SIMDI = datetime(2026, 12, 7, 12, 0)
KALEM = '[{"barcode":"B1","quantity":2,"unit_price":1000}]'
MODEL_BILGI = {"M": {"baslik": "", "stok": 0, "renkler": []}}


def test_son24_yalniz_pencere_icini_sayar():
    satirlar = [
        ("A", SIMDI - timedelta(hours=1), KALEM),
        ("B", SIMDI - timedelta(hours=23), '[{"barcode":"B1","quantity":1,"unit_price":1300}]'),
        ("C", SIMDI - timedelta(hours=25), KALEM),   # pencere dışı
        ("D", None, KALEM),                          # tarihsiz → sayılmaz
    ]
    fiyat = {("A", "B1"): 1000.0, ("B", "B1"): 1300.0, ("C", "B1"): 1000.0, ("D", "B1"): 1000.0}
    sonuc = u._son24(satirlar, fiyat, {"B1": "M"}, MODEL_BILGI, simdi=SIMDI)
    assert sonuc == {"toplam_siparis": 2, "toplam_cift": 3,
                     "ort_fiyat": 1100.0, "ort_fiyat_str": "1.100,00"}


def test_son24_siparis_yoksa_sifir_ve_fiyat_yok():
    sonuc = u._son24([], {}, {"B1": "M"}, MODEL_BILGI, simdi=SIMDI)
    assert sonuc["toplam_cift"] == 0 and sonuc["ort_fiyat"] is None
