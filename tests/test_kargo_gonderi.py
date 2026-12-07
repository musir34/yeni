"""MNG giden gönderi servisi — izole sqlite + sahte MNG istemcisi (ağ yok).

Kapsam: kayıt oluşturunca MNG siparişi açılır (idempotent), barkod ikinci aşamada alınır
(MNG iki aşama kuralı), API hatasında kayıt 'bekliyor' kalır ve takip işi yeniden dener,
durum geçişleri kaynak statüsünü ileri yönde düşürür (değişim 'Kargoya Verildi'/'Teslim Edildi',
manuel 'Kargoda'/'Teslim Edildi', Shopify fulfillment bir kez + etiket), kapıda ödeme teslimde
tahsil sayılır ve 20 TL altı reddedilir, silmede iptal (barkodluysa cancelshipment),
anahtar kapalıyken hiçbir şey olmaz / tabloya gidilmez.

Çalıştırma (çıplak pytest YASAK — conftest canlı uygulamayı yükler):
  DISABLE_JOBS=1 python -m pytest --noconftest tests/test_kargo_gonderi.py -q
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

_tmp_db = tempfile.NamedTemporaryFile(suffix="_kargo_gonderi_test.db", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"
os.environ["DISABLE_JOBS"] = "1"
os.environ["MNG_OTOMATIK_GONDERI"] = "1"
os.environ["MNG_ORTAM"] = "sandbox"

from flask import Flask  # noqa: E402

from models import Degisim, KargoGonderi, YeniSiparis, db  # noqa: E402
from mng_kargo import servis  # noqa: E402
from mng_kargo.client import MngClient, MngHata  # noqa: E402
from mng_kargo.durum import GonderiDurumu, kod_cevir  # noqa: E402
from mng_kargo.govde import Alici  # noqa: E402

app = Flask(__name__)
app.config.update(SECRET_KEY="t", SQLALCHEMY_DATABASE_URI=os.environ["DATABASE_URL"],
                  SQLALCHEMY_TRACK_MODIFICATIONS=False, TESTING=True)
db.init_app(app)

SUBE_YOK = MngHata("MNG POST /barcodecmdapi/createbarcode HTTP 500 [20001] <WERR> X NO'LU SİPARİŞ KAYDI İÇİN VARIŞ ŞUBESİ BULUNAMADI ! DAHA SONRA TEKRAR DENEYİN ! </WERR>", kod="20001", http=500)
COD_SINIR = MngHata("MNG POST /barcodecmdapi/createbarcode HTTP 500 [20001] <WERR>Tahsilatlı Kapıda Gönderi Tutar en az 20 TL ve üstü olmalıdır.</WERR>", kod="20001", http=500)


class SahteAyar:
    ortam = "sandbox"
    customer_number = "800169398"


class SahteClient:
    """Çağrıları kaydeder; davranış senaryoya göre ayarlanır."""

    def __init__(self):
        self.ayar = SahteAyar()
        self.siparisler = []             # createOrder istekleri
        self.barkodlar = []              # createbarcode istekleri
        self.iptaller = []               # cancelorder referansları
        self.iptal_gonderiler = []       # cancelshipment (ref, shipmentId)
        self.hata = None                 # MngHata → siparis_olustur fırlatır
        self.barkod_hatasi = None        # MngHata → barkod_olustur fırlatır
        self.durumlar = {}               # referans → GonderiDurumu
        self.siparis_kaydi = None        # siparis_getir cevabı (getorder)

    def siparis_olustur(self, istek):
        if self.hata:
            raise self.hata
        self.siparisler.append(istek)
        return {"orderInvoiceId": "1816638341", "shipperBranchCode": "03412900", "referenceId": istek.referans}

    def siparis_getir(self, referans):
        return self.siparis_kaydi

    def barkod_olustur(self, istek, tekrar=True):
        if self.barkod_hatasi:
            raise self.barkod_hatasi
        self.barkodlar.append(istek)
        return {"shipmentId": "195991365254", "invoiceId": "RZ880714",
                "barcodes": [{"barcode": "D@53BH21RZ13CKAAA6J", "value": "^XA^PW831^LL0959^XZ"}]}

    def barkod_sonucu(self, istek, cevap, siparis=None):
        return MngClient.barkod_sonucu(self, istek, cevap, siparis)

    def durum(self, referans):
        return self.durumlar.get(referans)

    def iptal(self, referans):
        self.iptaller.append(referans)
        return {}

    def iptal_gonderi(self, referans, shipment_id):
        self.iptal_gonderiler.append((referans, shipment_id))
        return {}


def _durum(kod, **ek):
    d = kod_cevir(kod)
    return GonderiDurumu(kod=kod, durum=d, mng_metni=ek.get("metin", ""), shipment_id="195991365254",
                         teslim_edildi=(d == "teslim"), teslim_alan=ek.get("alan", ""), teslim_zamani=None,
                         takip_url="")


@pytest.fixture()
def ctx():
    # Yalnız gerekli tablolar: tüm metadata'da (tasks.commit_due) çift indeks sqlite'ı kırıyor
    tablolar = [KargoGonderi.__table__, Degisim.__table__, YeniSiparis.__table__]
    with app.app_context():
        db.metadata.drop_all(bind=db.engine, tables=tablolar)
        db.metadata.create_all(bind=db.engine, tables=tablolar)
        sahte = SahteClient()
        servis._client = sahte
        yield sahte
        db.session.remove()


def _alici():
    return Alici(ad_soyad="Ayşe Yılmaz", adres="Moda Cad. 3", telefon="5321234567", il="İSTANBUL", ilce="KADIKÖY")


def _eskit(k, saniye=120):
    """Kaydın son yazımını geriye al (sayılan deneme aralığı için)."""
    k.guncellendi_at = datetime.utcnow() - timedelta(seconds=saniye)
    db.session.commit()


def _ac_ve_barkodla(kaynak, ref, ad, referans, **ek):
    """Sipariş aç + işleme al (barkod_iste) → hazırlandı."""
    k = servis.gonderi_ac(kaynak, ref, ad, referans, _alici(), **ek)
    servis.barkod_iste(kaynak, ref)
    return KargoGonderi.query.get(k.id)


def _yenile(k):
    k.son_sorgu_at = None
    db.session.commit()


# ---------------------------------------------------------------- açma (iki aşama)
def test_gonderi_ac_siparisi_acar_barkod_ikinci_asamada(ctx):
    k1 = servis.gonderi_ac("degisim", "uuid-1", "5551234567", servis.degisim_referansi("5551234567"), _alici())
    k2 = servis.gonderi_ac("degisim", "uuid-1", "5551234567", servis.degisim_referansi("5551234567"), _alici())
    assert k1.id == k2.id and k1.referans == "DG5551234567"
    assert k1.durum == "siparis_acildi" and k1.shipment_id is None
    assert len(ctx.siparisler) == 1 and ctx.siparisler[0].alici.il == "İSTANBUL"

    servis.takip_isi()                                    # işleme alınmadı → barkod (ve SMS) istenmez
    assert ctx.barkodlar == [] and not k1.barkod_istendi
    assert servis.barkod_iste("degisim", "uuid-1")        # "İşleme Al" → barkod
    k = KargoGonderi.query.get(k1.id)
    assert k.barkod_istendi
    assert k.durum == "hazirlandi" and k.shipment_id == "195991365254" and k.barkod.startswith("D@")
    assert k.zpl.startswith("^XA") and k.takip_url.endswith("takipNo=195991365254")


def test_sube_cozulmediyse_barkod_sonraki_turda(ctx):
    ctx.barkod_hatasi = SUBE_YOK
    k = servis.gonderi_ac("manuel", "SP1", "SP1", "MN1", _alici())
    _eskit(k)
    servis.barkod_iste("manuel", "SP1")
    assert k.durum == "siparis_acildi" and k.barkod_istendi and "şubesini henüz çözmedi" in k.hata
    ctx.barkod_hatasi = None
    assert servis.takip_isi()["barkod"] == 1              # bayrak duruyor → takip işi alır
    assert KargoGonderi.query.get(k.id).durum == "hazirlandi"


def test_barkod_iste_siparis_henuz_acilmadiysa_bayrak_kalir(ctx):
    ctx.hata = MngHata("MNG token hatası", http=500)
    k = servis.gonderi_ac("manuel", "SP1b", "SP1b", "MN1B", _alici())
    assert k.durum == "bekliyor"
    assert servis.barkod_iste("manuel", "SP1b") is False
    assert KargoGonderi.query.get(k.id).barkod_istendi
    ctx.hata = None
    ozet = servis.takip_isi()                            # önce açar, aynı turda barkodu alır
    assert ozet["acildi"] == 1 and ozet["barkod"] == 1
    assert KargoGonderi.query.get(k.id).durum == "hazirlandi"


def test_barkod_kalici_hatasi_hataya_duser(ctx):
    ctx.barkod_hatasi = COD_SINIR
    k = _ac_ve_barkodla("manuel", "SP2", "SP2", "MN2", kapida_odeme_tutari=25)
    assert k.durum == "hata" and "20 TL" in k.hata


def test_kapida_odeme_20_tl_alti_api_ye_gitmez(ctx):
    k = servis.gonderi_ac("manuel", "SP3", "SP3", "MN3", _alici(), kapida_odeme_tutari=15)
    assert k.durum == "hata" and "alt sınır" in k.hata and ctx.siparisler == []


def test_api_hatasi_kaydi_bekliyor_birakir_ve_takip_yeniden_dener(ctx):
    ctx.hata = MngHata("MNG token hatası", http=500)
    k = servis.gonderi_ac("manuel", "SP4", "SP4", servis.manuel_referansi(7), _alici(), kapida_odeme_tutari=1249.9)
    assert k.durum == "bekliyor" and k.deneme == 1 and float(k.kapida_odeme_tutari) == 1249.9
    ctx.hata = None
    assert servis.takip_isi()["acildi"] == 1
    k = KargoGonderi.query.get(k.id)
    assert k.durum == "siparis_acildi" and k.hata is None
    assert ctx.siparisler[0].kapida_odeme_tutari == 1249.9


def test_deneme_siniri_dolunca_hata(ctx):
    ctx.hata = MngHata("kimlik", kod="401", http=401)
    k = servis.gonderi_ac("manuel", "SP5", "SP5", "MN5", _alici())
    for _ in range(servis.MAX_DENEME):
        servis.takip_isi()
    assert KargoGonderi.query.get(k.id).durum == "hata"


def test_bekliyor_pencere_dolunca_hata(ctx):
    ctx.hata = MngHata("x")
    k = servis.gonderi_ac("manuel", "SP6", "SP6", "MN6", _alici())
    k.olusturuldu_at = datetime.utcnow() - timedelta(days=4); db.session.commit()
    servis.takip_isi()
    k = KargoGonderi.query.get(k.id)
    assert k.durum == "hata" and "süresi doldu" in k.hata


def test_anahtar_kapaliyken_hicbir_sey_olmaz(ctx, monkeypatch):
    monkeypatch.setenv("MNG_OTOMATIK_GONDERI", "0")
    assert servis.gonderi_ac("manuel", "SP7", "SP7", "MN7", _alici()) is None
    assert KargoGonderi.query.count() == 0 and ctx.siparisler == []


def test_anahtar_kapaliyken_tabloya_dokunulmaz(ctx, monkeypatch):
    """Kod tablo betiğinden önce deploy edilse de (tablo yok) silme/liste akışları bozulmaz."""
    db.metadata.drop_all(bind=db.engine, tables=[KargoGonderi.__table__])
    monkeypatch.setenv("MNG_OTOMATIK_GONDERI", "0")
    assert servis.gonderi_haritasi("degisim", ["d1"]) == {}
    assert servis.gonderi_iptal("degisim", "d1") is False
    assert servis.gonderi_bul("manuel", "SP1") is None


def test_anahtar_acikken_tablo_yoksa_savepoint_ile_yutulur(ctx):
    db.metadata.drop_all(bind=db.engine, tables=[KargoGonderi.__table__])
    assert servis.gonderi_haritasi("degisim", ["d1"]) == {}
    assert servis.gonderi_ac("manuel", "SPX", "SPX", "MNX", _alici()) is None
    db.session.add(YeniSiparis(siparis_no="SPY", musteri_adi="A"))   # oturum hâlâ kullanılabilir
    db.session.commit()
    assert YeniSiparis.query.filter_by(siparis_no="SPY").one()


# ---------------------------------------------------------------- takip → kaynak
def test_degisim_statusu_kargoda_sonra_teslim(ctx):
    db.session.add(Degisim(degisim_no="d1", siparis_no="S1", degisim_durumu="İşleme Alındı",
                           kargo_kodu="5550000001", urunler_json="[]"))
    db.session.commit()
    k = _ac_ve_barkodla("degisim", "d1", "5550000001", "DG5550000001")

    ctx.durumlar[k.referans] = _durum(1)
    _yenile(k); servis.takip_isi()
    assert Degisim.query.filter_by(degisim_no="d1").one().degisim_durumu == "İşleme Alındı"   # hazırlandı ≠ yolda

    ctx.durumlar[k.referans] = _durum(2, metin="Transfer_Asamasinda")
    _yenile(k); servis.takip_isi()
    assert Degisim.query.filter_by(degisim_no="d1").one().degisim_durumu == "Kargoya Verildi"
    k = KargoGonderi.query.get(k.id)
    assert k.durum == "kargoda" and k.kargoda_at is not None and k.kaynak_durum == "Kargoya Verildi"

    ctx.durumlar[k.referans] = _durum(5, alan="AYSE YILMAZ")
    _yenile(k); servis.takip_isi()
    assert Degisim.query.filter_by(degisim_no="d1").one().degisim_durumu == "Teslim Edildi"
    k = KargoGonderi.query.get(k.id)
    assert k.durum == "teslim" and k.teslim_alan == "AYSE YILMAZ" and k.teslim_zamani is not None
    assert servis.acik_gonderiler() == []        # kapanmış, bir daha sorulmaz


def test_manuel_kapida_odeme_teslimde_tahsil(ctx):
    db.session.add(YeniSiparis(siparis_no="SP9", musteri_adi="A", durum="Hazırlanıyor", kapida_odeme=True))
    db.session.commit()
    k = _ac_ve_barkodla("manuel", "SP9", "SP9", "MN9", kapida_odeme_tutari=500)
    assert ctx.barkodlar[-1].kapida_odeme_tutari == 500
    ctx.durumlar[k.referans] = _durum(4)
    _yenile(k); servis.takip_isi()
    assert YeniSiparis.query.filter_by(siparis_no="SP9").one().durum == "Kargoda"
    assert not KargoGonderi.query.get(k.id).tahsil_edildi

    ctx.durumlar[k.referans] = _durum(5)
    _yenile(k); servis.takip_isi()
    assert YeniSiparis.query.filter_by(siparis_no="SP9").one().durum == "Teslim Edildi"
    assert KargoGonderi.query.get(k.id).tahsil_edildi


def test_kaynak_statusu_geri_alinmaz(ctx):
    db.session.add(YeniSiparis(siparis_no="SP10", musteri_adi="A", durum="Teslim Edildi"))
    db.session.commit()
    k = _ac_ve_barkodla("manuel", "SP10", "SP10", "MN10")
    ctx.durumlar[k.referans] = _durum(2)
    _yenile(k); servis.takip_isi()
    assert YeniSiparis.query.filter_by(siparis_no="SP10").one().durum == "Teslim Edildi"


def test_bilinmeyen_kaynak_statusu_ezilmez(ctx):
    db.session.add(YeniSiparis(siparis_no="SP21", musteri_adi="A", durum="İade"))
    db.session.commit()
    k = _ac_ve_barkodla("manuel", "SP21", "SP21", "MN21")
    ctx.durumlar[k.referans] = _durum(2)
    _yenile(k); servis.takip_isi()
    assert YeniSiparis.query.filter_by(siparis_no="SP21").one().durum == "İade"
    assert KargoGonderi.query.get(k.id).kaynak_durum == "Kargoda"     # bir daha denenmez


def test_gonderi_kaydi_geri_gitmez_ve_hata_temizlenir(ctx):
    k = _ac_ve_barkodla("manuel", "SP22", "SP22", "MN22")
    k.hata = "sorgu: eski hata"; db.session.commit()
    ctx.durumlar[k.referans] = _durum(3)
    _yenile(k); servis.takip_isi()
    k = KargoGonderi.query.get(k.id)
    assert k.durum == "kargoda" and k.hata is None
    ctx.durumlar[k.referans] = _durum(1)
    _yenile(k); servis.takip_isi()
    assert KargoGonderi.query.get(k.id).durum == "kargoda"


def test_sorgu_araligi_icinde_tekrar_sorulmaz(ctx):
    k = _ac_ve_barkodla("manuel", "SP11", "SP11", "MN11")
    ctx.durumlar[k.referans] = _durum(2)
    _yenile(k)
    assert servis.takip_isi()["sorgulandi"] == 1
    assert servis.takip_isi()["sorgulandi"] == 0


# ---------------------------------------------------------------- iptal
def test_silmede_barkodlu_gonderi_cancelshipment_ve_cancelorder(ctx):
    k = _ac_ve_barkodla("degisim", "d2", "5550000002", "DG5550000002")
    assert servis.gonderi_iptal("degisim", "d2")
    assert ctx.iptal_gonderiler == [("DG5550000002", "195991365254")] and ctx.iptaller == ["DG5550000002"]
    assert KargoGonderi.query.get(k.id).durum == "iptal" and servis.gonderi_bul("degisim", "d2") is None


def test_silmede_barkodsuz_siparis_yalniz_cancelorder(ctx):
    servis.gonderi_ac("manuel", "SP12", "SP12", "MN12", _alici())
    assert servis.gonderi_iptal("manuel", "SP12")
    assert ctx.iptal_gonderiler == [] and ctx.iptaller == ["MN12"]


def test_bekleyen_kayit_iptalinde_api_cagrilmaz(ctx):
    ctx.hata = MngHata("x")
    servis.gonderi_ac("manuel", "SP13", "SP13", "MN13", _alici())
    assert servis.gonderi_iptal("manuel", "SP13")
    assert ctx.iptaller == [] and ctx.iptal_gonderiler == []


def test_teslim_edilmis_iptal_edilmez(ctx):
    k = _ac_ve_barkodla("manuel", "SP14", "SP14", "MN14")
    k.durum = "teslim"; db.session.commit()
    assert not servis.gonderi_iptal("manuel", "SP14")


def test_iptal_edilen_kaynaga_ikinci_gonderi_acilmaz(ctx):
    servis.gonderi_ac("manuel", "SP20", "SP20", "MN20", _alici())
    assert servis.gonderi_iptal("manuel", "SP20")
    assert servis.gonderi_ac("manuel", "SP20", "SP20", "MN20", _alici()) is None
    assert KargoGonderi.query.filter_by(kaynak_ref="SP20").count() == 1


# ---------------------------------------------------------------- Shopify
def _shopify_yama(monkeypatch, sahte):
    """shopify_site paketi login_logout/qrcode zincirini çeker (yerelde yok) → modülü sahteyle değiştir."""
    paket = types.ModuleType("shopify_site")
    modul = types.ModuleType("shopify_site.shopify_service")
    modul.shopify_service = sahte
    paket.shopify_service = modul
    monkeypatch.setitem(sys.modules, "shopify_site", paket)
    monkeypatch.setitem(sys.modules, "shopify_site.shopify_service", modul)


class SahteShopify:
    def __init__(self, basarili=True):
        self.basarili = basarili
        self.fulfillments = []
        self.etiketler = []

    def create_fulfillment(self, **kw):
        self.fulfillments.append(kw)
        return {"success": self.basarili, "error": None if self.basarili else "api"}

    def update_order_status(self, order_id, new_status):
        self.etiketler.append(new_status)
        return {"success": self.basarili}


def test_shopify_fulfillment_bir_kez_ve_hatada_yeniden_denenir(ctx, monkeypatch):
    sahte = SahteShopify(basarili=False)
    _shopify_yama(monkeypatch, sahte)
    k = _ac_ve_barkodla("shopify", "77001", "#1428", "SH1428")
    ctx.durumlar[k.referans] = _durum(2)
    _yenile(k); servis.takip_isi()                       # Shopify hata → kaynak_durum boş kalır
    assert KargoGonderi.query.get(k.id).kaynak_durum is None

    sahte.basarili = True
    _yenile(k); servis.takip_isi()                       # aynı durum, yeniden dener → başarı
    k = KargoGonderi.query.get(k.id)
    assert k.kaynak_durum == "Kargoda"
    assert len(sahte.fulfillments) == 2 and sahte.fulfillments[-1]["tracking_number"] == "195991365254"
    assert sahte.fulfillments[-1]["tracking_url"].endswith("takipNo=195991365254")
    assert sahte.etiketler[-1] == "Kargoda"

    ctx.durumlar[k.referans] = _durum(4)                 # dağıtımda: yine 'Kargoda' hedefi → hiçbir çağrı yok
    _yenile(k); servis.takip_isi()
    assert len(sahte.fulfillments) == 2 and sahte.etiketler.count("Kargoda") == 1

    ctx.durumlar[k.referans] = _durum(5)                 # teslim: yalnız etiket, fulfillment tekrar yok
    _yenile(k); servis.takip_isi()
    assert len(sahte.fulfillments) == 2 and sahte.etiketler[-1] == "Teslim Edildi"
    assert KargoGonderi.query.get(k.id).kaynak_durum == "Teslim Edildi"


def test_shopify_ilk_gorulen_teslimse_fulfillment_yine_acilir(ctx, monkeypatch):
    sahte = SahteShopify()
    _shopify_yama(monkeypatch, sahte)
    k = _ac_ve_barkodla("shopify", "77002", "#1429", "SH1429")
    ctx.durumlar[k.referans] = _durum(5)
    _yenile(k); servis.takip_isi()
    assert len(sahte.fulfillments) == 1 and sahte.etiketler == ["Teslim Edildi"]


# ---------------------------------------------------------------- referans
def test_referanslar():
    assert servis.degisim_referansi("5551234567") == "DG5551234567"
    assert servis.manuel_referansi(42) == "MN42"
    assert servis.shopify_referansi("#1428") == "SH1428"
    with pytest.raises(ValueError):
        servis.shopify_referansi("abc")


# ---------------------------------------------------------------- Shopify kapıda ödeme tespiti
def test_shopify_kapida_odeme_yalniz_odenmemis_cod():
    from mng_kargo.shopify_tarama import kapida_odeme_mi, kapida_odeme_tutari
    cod = {"paymentGatewayNames": ["Cash on Delivery (COD)"], "displayFinancialStatus": "PENDING",
           "currentTotalPriceSet": {"shopMoney": {"amount": "1249.90"}}}
    assert kapida_odeme_mi(cod) and kapida_odeme_tutari(cod) == 1249.9
    assert not kapida_odeme_mi({"paymentGatewayNames": ["Cash on Delivery (COD)", "manual"], "displayFinancialStatus": "PAID"})
    assert not kapida_odeme_mi({"paymentGatewayNames": ["iyzico sandbox"], "displayFinancialStatus": "PAID"})
    assert not kapida_odeme_mi({"paymentGatewayNames": ["manual"], "displayFinancialStatus": "PENDING"})
    assert not kapida_odeme_mi({"paymentGatewayNames": ["Money Order"], "displayFinancialStatus": "PENDING"})


# ---------------------------------------------------------------- desi = 2 × çift
def test_desi_cift_sayisina_gore(ctx):
    k = _ac_ve_barkodla("manuel", "SP30", "SP30", "MN30", adet=3)
    assert k.parca_adet == 3
    parca = ctx.siparisler[-1].parcalar[0]
    assert (parca.desi, parca.kg) == (6, 3)
    assert ctx.barkodlar[-1].parcalar[0].desi == 6
    k1 = servis.gonderi_ac("manuel", "SP31", "SP31", "MN31", _alici())
    assert k1.parca_adet == 1 and ctx.siparisler[-1].parcalar[0].desi == 2


def test_desi_guncelle_barkodsuz_yeniden_acar(ctx):
    k = servis.gonderi_ac("shopify", "77100", "#1600", "SH1600", _alici())          # 2 desiyle açıldı
    assert servis.desi_guncelle(k, 7) is True
    assert ctx.iptaller == ["SH1600"] and ctx.iptal_gonderiler == []               # eski sipariş iptal
    assert k.desi == 7 and k.durum == "siparis_acildi" and ctx.siparisler[-1].parcalar[0].desi == 7
    servis.barkod_iste("shopify", "77100")
    assert ctx.barkodlar[-1].parcalar[0].desi == 7                                  # etiket de 7


def test_desi_guncelle_barkodluysa_eski_etiket_gecersiz(ctx):
    k = _ac_ve_barkodla("degisim", "uuid-d1", "5550000001", "DG5550000001")
    eski_takip = k.shipment_id
    assert servis.desi_guncelle(k, 4) is True
    assert ctx.iptal_gonderiler == [("DG5550000001", eski_takip)] and ctx.iptaller == ["DG5550000001"]
    assert k.zpl is None and k.shipment_id is None and k.barkod_istendi is True     # yeni barkod takip işinde
    assert k.durum == "siparis_acildi" and ctx.siparisler[-1].parcalar[0].desi == 4


def test_desi_guncelle_kurye_aldiysa_ve_iptal_reddinde_degismez(ctx):
    k = _ac_ve_barkodla("manuel", "SP33", "SP33", "MN33")
    ctx.iptal_gonderi = lambda *a: (_ for _ in ()).throw(MngHata("şube kabul etti", kod="20001", http=500))
    assert servis.desi_guncelle(k, 9) is False
    assert k.desi is None and k.durum == "hazirlandi" and k.shipment_id and "iptal edilemedi" in k.hata
    k.durum = "kargoda"; db.session.commit()
    assert servis.desi_guncelle(k, 9) is False and k.desi is None


def test_desi_oku_sinirlar():
    from mng_kargo.govde import desi_oku
    assert desi_oku("") is None and desi_oku(None) is None and desi_oku(" 6 ") == 6
    for kotu in ("0", "-3", "abc", "2.5", "151"):
        with pytest.raises(ValueError):
            desi_oku(kotu)


def test_shopify_urun_adedi():
    from mng_kargo.shopify_tarama import urun_adedi
    assert urun_adedi({"line_items": [{"quantity": 2, "currentQuantity": 2}, {"quantity": 1, "currentQuantity": 0}]}) == 2
    assert urun_adedi({"lineItems": {"edges": [{"node": {"quantity": 3}}]}}) == 3
    assert urun_adedi({"line_items": []}) == 1


# ---------------------------------------------------------------- Shopify iptal taraması
class SahteShopifyIptal:
    def __init__(self, iptal_idler):
        self.iptal_idler = iptal_idler

    def get_orders(self, limit=20, query_filter=None, **kw):
        assert "status:cancelled" in query_filter
        return {"success": True, "orders": [{"legacyResourceId": i} for i in self.iptal_idler]}


def test_shopify_yonetiminden_iptal_mng_gonderisini_iptal_eder(ctx, monkeypatch):
    from mng_kargo.shopify_tarama import iptalleri_tara
    _shopify_yama(monkeypatch, SahteShopifyIptal(["77010", "77012"]))
    k1 = _ac_ve_barkodla("shopify", "77010", "#1510", "SH1510")        # barkodlu, kurye almadı → iptal
    k2 = servis.gonderi_ac("shopify", "77011", "#1511", "SH1511", _alici())   # iptal değil → kalır
    k3 = _ac_ve_barkodla("shopify", "77012", "#1512", "SH1512")
    k3.durum = "kargoda"; db.session.commit()                            # kurye aldı → iptal edilmez (taramaya girmez)
    assert iptalleri_tara() == 1
    assert KargoGonderi.query.get(k1.id).durum == "iptal" and ctx.iptal_gonderiler == [("SH1510", "195991365254")]
    assert KargoGonderi.query.get(k2.id).durum == "siparis_acildi"
    assert KargoGonderi.query.get(k3.id).durum == "kargoda"


def test_shopify_gonderi_bul_iki_ad_bicimi_ve_etiket_hazirligi(ctx):
    """/order-label: site siparişi 'SH-<id>' ya da '#1446' adıyla gelir; MNG gönderisi varsa MNG etiketi."""
    k = servis.gonderi_ac("shopify", "77020", "#1520", "SH1520", _alici())      # sipariş açık, barkod yok
    assert servis.shopify_gonderi_bul("SH-77020").id == k.id
    assert servis.shopify_gonderi_bul("#1520").id == k.id
    assert servis.shopify_gonderi_bul("1520") is None                           # Trendyol/manuel numarası sayılır
    assert servis.shopify_gonderi_bul("") is None
    assert servis.etiketi_var(k)                                                # sipariş açık → etiket sayfası barkodu alır
    k.durum = "bekliyor"; db.session.commit()
    assert not servis.etiketi_var(k)                                            # MNG'de açılmadı → klasik etiket
    k2 = _ac_ve_barkodla("shopify", "77021", "#1521", "SH1521")
    assert servis.etiketi_var(servis.shopify_gonderi_bul("#1521")) and k2.zpl
    assert servis.kayit_iptal(k2)
    assert servis.shopify_gonderi_bul("#1521") is None                          # iptal edilen gönderi etiket vermez


def test_ilce_cozulemezse_api_ye_gitmeden_acik_hata(ctx):
    """Shopify adresinde yalnız 'Ankara' (ilçe yok): MNG 20311 ile reddeder; API'ye gitmeden kalıcı hata + yol gösteren mesaj."""
    alici = Alici(ad_soyad="Gülşah K.", adres="Yayla mahallesi 1412.sokak no:22", telefon="5345416417", il="ANKARA", ilce="")
    k = servis.gonderi_ac("shopify", "77030", "#1530", "SH1530", alici)
    assert k.durum == "hata" and "İlçe bulunamadı" in k.hata and ctx.siparisler == []
    assert servis.shopify_gonderi_bul("#1530").id == k.id and not servis.etiketi_var(k)   # klasik etiket çıkar


def test_ilce_mng_listesinde_yoksa_api_ye_gitmeden_gecerli_ilceler_yazilir(ctx):
    """ANKARA / '19 MAYIS' (mahalle adı) → MNG 20311; artık API'ye gitmeden geçerli ilçeleri sayan hata."""
    from mng_kargo import cbs
    cbs.bellek_ayarla({"zaman": 9e12, "iller": [{"code": "06", "name": "ANKARA"}],
                       "ilceler": {"06": [{"code": "1", "name": "KEÇİÖREN"}, {"code": "2", "name": "ÇANKAYA"}]}})
    try:
        alici = Alici(ad_soyad="Gülşah K.", adres="Yayla mah. 1412.sokak", telefon="5345416417", il="ANKARA", ilce="19 MAYIS")
        k = servis.gonderi_ac("shopify", "77031", "#1531", "SH1531", alici)
        assert k.durum == "hata" and "19 MAYIS" in k.hata and "KEÇİÖREN" in k.hata and ctx.siparisler == []
        k.ilce = "KEÇİÖREN"; k.durum = "hata"                                     # Yeniden Dene ile düzeltme
        assert servis._api_ile_ac(k) and k.durum == "siparis_acildi" and ctx.siparisler[-1].alici.ilce_kodu == 1
        assert cbs.il_ilce_haritasi() == {"ANKARA": ["KEÇİÖREN", "ÇANKAYA"]}
    finally:
        cbs.bellek_ayarla(None)


KESILMIS = MngHata("MNG POST /barcodecmdapi/createbarcode HTTP 500 [20001] <WERR>SİPARİŞ 16.10.26 17:05:40 Tarihinde SA-509509 NO İLE DAHA ÖNCE KESİLMİŞ ! </WERR>", kod="20001", http=500)


def test_barkod_daha_once_kesilmisse_takip_no_varsa_hazirlandi(ctx):
    """#1454 (16.10): etiket basımı + Shopify tetiklemesi aynı anda barkod istedi; ikinci istek 'DAHA ÖNCE
    KESİLMİŞ' alıp kaydı hataya düşürüyordu. Takip no kayıttaysa barkod vardır → hazırlandı."""
    k = servis.gonderi_ac("shopify", "77040", "#1540", "SH1540", _alici())
    k.shipment_id = "588538089696"; k.barkod = "DBDV@X"; k.zpl = "^XA^XZ"; db.session.commit()   # diğer işçi almış
    ctx.barkod_hatasi = KESILMIS
    assert servis.barkod_al(k) is True
    assert k.durum == "hazirlandi" and k.hata is None and k.shipment_id == "588538089696"


def test_barkod_kesilmis_takip_no_yoksa_getorderdan_alinir(ctx):
    k = servis.gonderi_ac("shopify", "77041", "#1541", "SH1541", _alici())
    ctx.barkod_hatasi = KESILMIS
    ctx.siparis_kaydi = {"order": {"shipmentId": "588538089697", "referenceId": "SH1541"}}
    assert servis.barkod_al(k) is True
    assert k.durum == "hazirlandi" and k.shipment_id == "588538089697" and "588538089697" in k.takip_url
    assert k.zpl is None and "ZPL" in k.hata                                     # etiket yeniden alınamaz, bilgi notu
    ctx.siparis_kaydi = None
    k2 = servis.gonderi_ac("shopify", "77042", "#1542", "SH1542", _alici())
    assert servis.barkod_al(k2) is False and k2.durum == "hata"                   # takip no hiç bulunamadı → insan baksın


def test_yeniden_dene_barkodlu_kaydi_mngde_yeniden_acmaz(ctx):
    """19.10: #1454'te Yeniden Dene createOrder'a gitti (MNG 'zaten var'), ardından createbarcode yine
    'kesilmiş' verdi. Barkodlu kayıt yeniden açılmaz, doğrudan takibe döner."""
    k = _ac_ve_barkodla("shopify", "77043", "#1543", "SH1543")
    k.durum = "hata"; k.hata = "eski hata"; db.session.commit()
    siparis_sayisi = len(ctx.siparisler)
    assert servis._api_ile_ac(k) is True
    assert k.durum == "hazirlandi" and k.hata is None and len(ctx.siparisler) == siparis_sayisi


def test_il_merkezi_ilcesi_mng_kodu_00_gecerli_sayilir(ctx):
    """#1455/#1456 (19.10): MNG MERKEZ ilçesine "00" kodu verir; int("00") = 0 'çözülmedi' sanılıp
    'listede yok' hatası veriliyordu. Doğrulama ada göre yapılır, sipariş açılır."""
    from mng_kargo import cbs
    cbs.bellek_ayarla({"zaman": 9e12, "iller": [{"code": "68", "name": "AKSARAY"}],
                       "ilceler": {"68": [{"code": "00", "name": "MERKEZ"}, {"code": "1", "name": "ORTAKÖY"}]}})
    try:
        alici = Alici(ad_soyad="Fati A.", adres="Taspazar mah. Atatürk bulvarı", telefon="5534706163", il="AKSARAY", ilce="MERKEZ")
        k = servis.gonderi_ac("shopify", "77050", "#1550", "SH1550", alici)
        assert k.durum == "siparis_acildi" and ctx.siparisler[-1].alici.ilce == "MERKEZ" and ctx.siparisler[-1].alici.ilce_kodu == 0
    finally:
        cbs.bellek_ayarla(None)


def test_varis_subesi_defalarca_cozulmezse_hata_ve_yol_gosterme(ctx):
    """#1464: adres 'denizli sarayköy' derken il/ilçe MERSİN/YENİŞEHİR; MNG her turda 'varış şubesi bulunamadı'.
    Sonsuza dek 'sonraki turda' yerine sınırda hata + sebep (denemeler 90 sn aralıklı sayılır)."""
    ctx.barkod_hatasi = SUBE_YOK
    k = servis.gonderi_ac("shopify", "77060", "#1560", "SH1560", _alici())
    _eskit(k)
    servis.barkod_iste("shopify", "77060")
    assert k.durum == "siparis_acildi" and "(1. deneme)" in k.hata
    for _ in range(servis.SUBE_DENEME_SINIRI - 1):
        _eskit(k)
        servis.barkod_al(k)
    assert k.durum == "hata" and "varış şubesini bulamadı" in k.hata and "Yeniden Dene" in k.hata


def test_ust_uste_tiklama_sube_denemesi_sayilmaz(ctx):
    """#1482: açılıştan saniyeler sonra üst üste 3 tıklama sayaç doldurup kaydı boşuna hataya düşürüyordu."""
    ctx.barkod_hatasi = SUBE_YOK
    k = servis.gonderi_ac("shopify", "77063", "#1563", "SH1563", _alici())       # az önce açıldı
    for _ in range(5):
        assert servis.barkod_al(k, bekle=True) is False
    assert k.durum == "siparis_acildi" and (k.deneme or 0) == 0 and not k.hata     # hiçbiri sayılmadı
    _eskit(k)
    servis.barkod_al(k)
    assert k.deneme == 1 and "(1. deneme)" in k.hata


def test_yeniden_ac_adres_duzeltir_mng_siparisini_iptal_edip_yeniden_acar(ctx):
    ctx.barkod_hatasi = SUBE_YOK
    k = _ac_ve_barkodla("shopify", "77061", "#1561", "SH1561")
    k.durum = "hata"; db.session.commit()
    acilan = len(ctx.siparisler)
    assert servis.yeniden_ac(k, il="denizli", ilce="sarayköy", adres="Cumhuriyet  Mah. GMK Bulvarı No 242") is True
    assert ctx.iptaller[-1] == "SH1561"                                   # MNG'deki eski (yanlış adresli) sipariş iptal
    assert len(ctx.siparisler) == acilan + 1 and ctx.siparisler[-1].alici.adres == "Cumhuriyet Mah. GMK Bulvarı No 242"
    assert k.il == "DENİZLİ" and k.ilce == "SARAYKÖY" and k.durum == "siparis_acildi" and k.deneme == 0 and k.hata is None


def test_yeniden_ac_barkodlu_kaydi_iptal_etmez(ctx):
    k = _ac_ve_barkodla("shopify", "77062", "#1562", "SH1562")
    k.durum = "hata"; db.session.commit()
    assert servis.yeniden_ac(k) is True and k.durum == "hazirlandi" and "SH1562" not in ctx.iptaller


def test_yeniden_ac_sube_cozulmeyen_acik_siparisi_de_duzeltir(ctx):
    """Yeniden Dene sonrası kayıt siparis_acildi'ye döner; adres kutusu kaybolmasın, düzeltme yine yapılabilsin."""
    ctx.barkod_hatasi = SUBE_YOK
    k = servis.gonderi_ac("shopify", "77070", "#1570", "SH1570", _alici())
    _eskit(k)
    servis.barkod_iste("shopify", "77070")
    assert k.durum == "siparis_acildi" and k.hata
    assert servis.yeniden_ac(k, adres="Cumhuriyet Mah. GMK Bulvarı No 242") is True
    assert ctx.iptaller[-1] == "SH1570" and k.alici_adres == "Cumhuriyet Mah. GMK Bulvarı No 242" and k.durum == "siparis_acildi"
    ctx.barkod_hatasi = None
    k2 = _ac_ve_barkodla("shopify", "77071", "#1571", "SH1571")                 # barkodlu kayıt: yeniden açılmaz
    assert k2.durum == "hazirlandi" and servis.yeniden_ac(k2, adres="x") is False


class SahteShopifyKarsilama:
    """fulfillment_status:shipped sorgusuna sipariş → takip numaraları döner."""
    def __init__(self, siparisler):
        self.siparisler = siparisler        # {legacyResourceId: [takip no, ...]}

    def get_orders(self, limit=20, query_filter=None, **kw):
        assert "fulfillment_status:shipped" in query_filter
        return {"success": True, "orders": [
            {"legacyResourceId": i, "fulfillments": [{"trackingInfo": [{"number": n} for n in nums]}]}
            for i, nums in self.siparisler.items()]}


def test_shopify_baska_takip_numarasiyla_karsilanan_siparisin_mng_kaydi_iptal(ctx, monkeypatch):
    """#1464: ekip eski usul DHL etiketi kesip takip numarasını Shopify'a elle girdi; MNG'deki sipariş
    'barkod bekliyor' diye takılı kaldı. Başka numarayla karşılanan sipariş → MNG iptal; kendi numaramızla
    karşılanmış ya da numarasız karşılanmış sipariş → dokunulmaz."""
    from mng_kargo.shopify_tarama import baska_kargoyla_karsilananlari_tara
    k1 = servis.gonderi_ac("shopify", "77080", "#1580", "SH1580", _alici())              # MNG'de açık, barkodsuz
    k2 = _ac_ve_barkodla("shopify", "77081", "#1581", "SH1581")                            # kendi numaramızla karşılanmış
    k3 = servis.gonderi_ac("shopify", "77082", "#1582", "SH1582", _alici())              # numarasız karşılama
    _shopify_yama(monkeypatch, SahteShopifyKarsilama({"77080": ["251613035913"], "77081": [k2.shipment_id], "77082": []}))
    assert baska_kargoyla_karsilananlari_tara() == 1
    assert k1.durum == "iptal" and "251613035913" in k1.hata and "SH1580" in ctx.iptaller
    assert k2.durum == "hazirlandi" and k3.durum == "siparis_acildi"


class SahteShopifySiparis:
    """get_order → güncel sipariş (kalem çıkarılmış toplam)."""
    def __init__(self, siparisler):
        self.siparisler = siparisler        # {id: order dict}

    def get_order(self, order_id):
        return {"success": True, "order": self.siparisler.get(str(order_id))}


def _cod_siparis(tutar, adet, **ek):
    return {"paymentGatewayNames": ["Cash on Delivery (COD)"], "displayFinancialStatus": "PENDING",
            "currentTotalPriceSet": {"shopMoney": {"amount": str(tutar)}},
            "line_items": [{"quantity": 4, "currentQuantity": adet}], **ek}


def test_shopify_kalem_cikarilinca_kapida_odeme_tutari_guncellenir(ctx, monkeypatch):
    """4 ürün 2000 TL açıldı, 2 ürün Shopify'da çıkarıldı → MNG'de 1000 TL ile yeniden açılır (barkodlu ve barkodsuz);
    kurye aldıysa, tutar aynıysa ya da sipariş iptalse dokunulmaz."""
    from mng_kargo.shopify_tarama import tutarlari_tara
    k1 = servis.gonderi_ac("shopify", "77090", "#1590", "SH1590", _alici(), kapida_odeme_tutari=2000, adet=4)   # barkodsuz
    k2 = _ac_ve_barkodla("shopify", "77091", "#1591", "SH1591", kapida_odeme_tutari=2000, adet=4)                # etiket basılmış
    k3 = _ac_ve_barkodla("shopify", "77092", "#1592", "SH1592", kapida_odeme_tutari=2000, adet=4)
    k3.durum = "kargoda"; db.session.commit()                                                                    # kurye aldı
    k4 = servis.gonderi_ac("shopify", "77093", "#1593", "SH1593", _alici(), kapida_odeme_tutari=2000, adet=4)   # değişmedi
    k5 = servis.gonderi_ac("shopify", "77094", "#1594", "SH1594", _alici(), kapida_odeme_tutari=2000, adet=4)   # iptal
    _shopify_yama(monkeypatch, SahteShopifySiparis({
        "77090": _cod_siparis(1000, 2), "77091": _cod_siparis(1000, 2), "77092": _cod_siparis(1000, 2),
        "77093": _cod_siparis("2000.00", 4), "77094": _cod_siparis(1000, 2, cancelledAt="2026-11-27T10:00:00Z")}))
    acilan = len(ctx.siparisler)
    assert tutarlari_tara() == 2
    assert len(ctx.siparisler) == acilan + 2 and all(s.kapida_odeme_tutari == 1000 for s in ctx.siparisler[-2:])
    assert float(k1.kapida_odeme_tutari) == 1000 and k1.parca_adet == 2 and k1.durum == "siparis_acildi" and "SH1590" in ctx.iptaller
    assert ctx.iptal_gonderiler == [("SH1591", "195991365254")] and "SH1591" in ctx.iptaller
    assert k2.durum == "siparis_acildi" and k2.shipment_id is None and k2.zpl is None and k2.barkod_istendi
    servis.takip_isi()                                                    # yeni barkod yeni tutarla
    assert k2.durum == "hazirlandi" and ctx.barkodlar[-1].kapida_odeme_tutari == 1000
    assert float(k3.kapida_odeme_tutari) == 2000 and float(k4.kapida_odeme_tutari) == 2000 and float(k5.kapida_odeme_tutari) == 2000
    assert tutarlari_tara() == 0                                          # ikinci turda yeniden açılmaz


def test_tutar_guncelle_mng_iptali_reddederse_eski_tutar_kalir(ctx):
    k = _ac_ve_barkodla("shopify", "77095", "#1595", "SH1595", kapida_odeme_tutari=2000)
    ctx.iptal_gonderi = lambda *a: (_ for _ in ()).throw(MngHata("şube kabul etti", kod="20001", http=500))
    assert servis.tutar_guncelle(k, 1000) is False
    assert float(k.kapida_odeme_tutari) == 2000 and k.durum == "hazirlandi" and k.shipment_id and "iptal edilemedi" in k.hata


# ---------------------------------------------------------------- Shopify sipariş webhook'u (anlık tetikleme)
def _webhook_post(payload, sir="gizli"):
    import base64, hashlib, hmac, json
    from mng_kargo.shopify_webhook import WEBHOOK_YOLU, shopify_webhook_bp
    if "shopify_webhook" not in app.blueprints:
        app.register_blueprint(shopify_webhook_bp)
    govde = json.dumps(payload).encode()
    imza = base64.b64encode(hmac.new(sir.encode(), govde, hashlib.sha256).digest()).decode()
    return app.test_client().post(WEBHOOK_YOLU, data=govde,
                                  headers={"Content-Type": "application/json", "X-Shopify-Hmac-Sha256": imza})


def test_shopify_webhook_imza_ve_siparis_id(ctx, monkeypatch):
    from mng_kargo import shopify_webhook as wh
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "gizli")
    gelen = []
    monkeypatch.setattr(wh, "_arka_planda", lambda uygulama, oid: gelen.append(oid))
    assert _webhook_post({"id": 77100}, sir="yanlis").status_code == 401
    assert _webhook_post({"id": 77100}).status_code == 200
    assert _webhook_post({"order_edit": {"order_id": 77101}}).status_code == 200
    assert _webhook_post({"baska": 1}).status_code == 200                 # sipariş id yok → sessizce kabul
    import time; time.sleep(0.2)
    assert sorted(gelen) == ["77100", "77101"]
    monkeypatch.delenv("SHOPIFY_CLIENT_SECRET")
    assert _webhook_post({"id": 77100}).status_code == 401                # sır yoksa hiçbir istek kabul edilmez


def test_shopify_webhook_etiketi_basilmis_gonderide_yeni_barkodu_hemen_alir(ctx, monkeypatch):
    from mng_kargo.shopify_webhook import siparis_degisti
    k = _ac_ve_barkodla("shopify", "77102", "#1602", "SH1602", kapida_odeme_tutari=2000, adet=4)
    odenmis = _ac_ve_barkodla("shopify", "77103", "#1603", "SH1603")      # kapıda ödeme değil → dokunulmaz
    _shopify_yama(monkeypatch, SahteShopifySiparis({"77102": _cod_siparis(1000, 2), "77103": _cod_siparis(1000, 2)}))
    assert siparis_degisti("77102", barkod_bekleme=0) is True
    assert k.durum == "hazirlandi" and float(k.kapida_odeme_tutari) == 1000 and k.zpl
    assert ctx.iptal_gonderiler == [("SH1602", "195991365254")] and ctx.barkodlar[-1].kapida_odeme_tutari == 1000
    assert siparis_degisti("77102", barkod_bekleme=0) is False            # aynı olay ikinci kez (edited + updated)
    assert siparis_degisti("77103", barkod_bekleme=0) is False and odenmis.durum == "hazirlandi"
    assert siparis_degisti("99999", barkod_bekleme=0) is False            # gönderisi olmayan sipariş
