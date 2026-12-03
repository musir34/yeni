# -*- coding: utf-8 -*-
"""
/urun-yukleme — panelden AI destekli Trendyol ürün açma.

Akış: form → AI taslak (başlık 95-100 + açıklama) → önizleme/elle düzeltme →
ONAY → görsellerin CDN'e taşınması + v2 gönderim + batch sonucu.
Onaysız hiçbir şey Trendyol'a gitmez (Soru-Cevap'taki insan-onayı ilkesi).

Uzun süren işler (AI üretimi, CDN, Trendyol batch) istek içinde BEKLETİLMEZ:
ai_asistan'daki kanıtlanmış desenle arka plan iş parçacığında koşar, ilerleme
taslak.json'a yazılır, ön yüz /api/taslak-durum ucundan sorgular — gunicorn
worker zaman aşımı (502) yaşanmaz.

Kod tahsisi TASLAK anında rezerve edilir: AI üretimi + insan onayı dakikalar
sürebilir; rezerv beklemeseydi eşzamanlı iki taslağa aynı barkod bloğu önerilirdi.
"""
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from werkzeug.utils import secure_filename

from login_logout import roles_required
from . import katalog
from . import shopify_urun
from .ai_metin import (metin_uret, aciklama_kur, shopify_aciklama_kur,
                       site_metin_uret, alt_uret)
from .gorsel import cdn_yukle

GECERLI_HEDEFLER = ("trendyol", "shopify")

logger = logging.getLogger(__name__)

urun_yukleme_bp = Blueprint("urun_yukleme", __name__)

KOK = Path(__file__).resolve().parent.parent
TASLAK_DIR = KOK / "uploads" / "urun_yukleme"
IZINLI_UZANTILAR = {".jpg", ".jpeg", ".png"}
MAKS_GORSEL = 8   # Trendyol sınırı: barkod başına en fazla 8 görsel


def _taslak_yolu(taslak_id: str) -> Path:
    guvenli = secure_filename(taslak_id)
    if not guvenli:
        raise ValueError("Geçersiz taslak kimliği")
    return TASLAK_DIR / guvenli


def _taslak_kaydet(taslak_id: str, veri: dict) -> None:
    yol = _taslak_yolu(taslak_id)
    yol.mkdir(parents=True, exist_ok=True)
    (yol / "taslak.json").write_text(json.dumps(veri, ensure_ascii=False, indent=1),
                                     encoding="utf-8")


def _taslak_oku(taslak_id: str) -> dict:
    dosya = _taslak_yolu(taslak_id) / "taslak.json"
    if not dosya.exists():
        raise ValueError("Taslak bulunamadı")
    return json.loads(dosya.read_text(encoding="utf-8"))


def _hata_yaz(taslak_id: str, asama: str, e: Exception) -> None:
    logger.error("[URUN] %s hatası (%s): %s", asama, taslak_id, e, exc_info=True)
    try:
        taslak = _taslak_oku(taslak_id)
    except Exception:
        taslak = {"taslak_id": taslak_id}
    # Admin+2FA korumalı panel: kök sebep aksiyon almak için gerekir, kırpılmış verilir.
    taslak.update({"durum": "hata", "hata": f"{asama}: {str(e)[:300]}"})
    _taslak_kaydet(taslak_id, taslak)


@urun_yukleme_bp.route("/urun-yukleme")
@roles_required("admin")
def sayfa():
    return render_template("urun_yukleme.html")


@urun_yukleme_bp.route("/urun-yukleme/api/kategori-ara")
@roles_required("admin")
def kategori_ara():
    try:
        return jsonify({"success": True, "kategoriler": katalog.kategori_ara(request.args.get("q", ""))})
    except Exception as e:
        logger.error("[URUN] kategori arama: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Kategori listesi alınamadı."}), 500


# Mağazanın fiilen sattığı kategoriler (panel ürünleri + gullushoes koleksiyonlarından):
# spor/tenis/krampon/ev terliği gibi alakasızlar listeye girmez (kullanıcı emri).
KULLANILAN_KATEGORILER = {
    "Abiye Ayakkabı", "Dolgu Topuklu Ayakkabı", "Klasik Topuklu Ayakkabı", "Stiletto",
    "Sandalet", "Terlik",
    "Babet", "Casual Ayakkabı", "Loafer Ayakkabı",
    "Bot & Bootie", "Çizme",
}


@urun_yukleme_bp.route("/urun-yukleme/api/kategoriler")
@roles_required("admin")
def kategoriler():
    """
    Seçim kutusu için yaprak kategoriler. Varsayılan: yalnızca mağazanın
    kullandığı Ayakkabı kategorileri (KULLANILAN_KATEGORILER beyaz listesi).
    ?hepsi=1 → tam ağaç (yeni bir kategoriye girilecekse).
    """
    try:
        yapraklar = katalog.kategori_yapraklari()
        if request.args.get("hepsi") != "1":
            yapraklar = [k for k in yapraklar
                         if k["yol"].split(" > ")[0] == "Ayakkabı"
                         and k["ad"] in KULLANILAN_KATEGORILER]
        return jsonify({"success": True, "kategoriler": yapraklar})
    except Exception as e:
        logger.error("[URUN] kategori listesi: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Kategori listesi alınamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/ozellikler")
@roles_required("admin")
def ozellikler():
    try:
        cid = int(request.args.get("cid", "0"))
        return jsonify({"success": True, "ozellikler": katalog.kategori_ozellikleri(cid)})
    except Exception as e:
        logger.error("[URUN] özellik listesi: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Özellik listesi alınamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/ozellik-degerleri")
@roles_required("admin")
def ozellik_degerleri():
    try:
        cid, aid = int(request.args.get("cid", "0")), int(request.args.get("aid", "0"))
        q = (request.args.get("q") or "").strip().lower()
        degerler = katalog.ozellik_degerleri(cid, aid)
        toplam = len(degerler)
        if q:
            degerler = [v for v in degerler if q in str(v["ad"]).lower()]
        # Kırpma YOK: Beden gibi 300+ değerli listelerde "35" ilk 100'e girmeyip
        # beden eşlemesi boş kalıyordu; dropdown'lar da tam listeyi kaldırır.
        return jsonify({"success": True, "degerler": degerler, "toplam": toplam})
    except Exception as e:
        logger.error("[URUN] özellik değerleri: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Değer listesi alınamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/onek-oner")
@roles_required("admin")
def onek_oner():
    """Seçilen kategorinin barkod öneki (mevcut ürünlerden öğrenilir)."""
    try:
        return jsonify({"success": True,
                        **katalog.onek_oner(request.args.get("kategori", ""))})
    except Exception as e:
        logger.error("[URUN] önek önerisi: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Önek önerisi alınamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/gorsel", methods=["POST"])
@roles_required("admin")
def gorsel_yukle():
    """Renk başına görselleri sunucuya alır; taslak klasöründe saklar."""
    try:
        taslak_id = request.form.get("taslak_id") or uuid.uuid4().hex[:12]
        renk = secure_filename(request.form.get("renk") or "renk")
        dosyalar = request.files.getlist("gorseller")
        if not dosyalar:
            return jsonify({"success": False, "error": "Görsel seçilmedi."}), 400
        hedef = _taslak_yolu(taslak_id) / "gorsel" / renk
        hedef.mkdir(parents=True, exist_ok=True)
        mevcut = len(list(hedef.glob("*")))
        kayitli = []
        for f in dosyalar:
            uzanti = Path(f.filename or "").suffix.lower()
            if uzanti not in IZINLI_UZANTILAR:
                return jsonify({"success": False,
                                "error": f"Desteklenmeyen dosya türü: {uzanti or '(uzantısız)'} — jpg/png yükleyin."}), 400
            if mevcut + len(kayitli) >= MAKS_GORSEL:
                break
            sira = mevcut + len(kayitli) + 1
            ad = f"{sira}{uzanti}"
            f.save(hedef / ad)
            kayitli.append(str(hedef / ad))
        return jsonify({"success": True, "taslak_id": taslak_id, "renk": renk,
                        "kayitli": len(kayitli), "toplam": mevcut + len(kayitli)})
    except Exception as e:
        logger.error("[URUN] görsel yükleme: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Görsel kaydedilemedi."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/gorsel-liste")
@roles_required("admin")
def gorsel_liste():
    """Rengin sunucudaki görsel dosya adlarını döner (önizleme şeridi için)."""
    try:
        taslak_id = secure_filename(request.args.get("taslak_id") or "")
        renk = secure_filename(request.args.get("renk") or "")
        if not (taslak_id and renk):
            return jsonify({"success": False, "error": "taslak_id ve renk gerekli."}), 400
        klasor = _taslak_yolu(taslak_id) / "gorsel" / renk
        adlar = sorted(p.name for p in klasor.glob("*")) if klasor.exists() else []
        return jsonify({"success": True, "adlar": adlar})
    except Exception as e:
        logger.error("[URUN] görsel listesi: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Görsel listesi alınamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/gorsel-onizle")
@roles_required("admin")
def gorsel_onizle():
    """Taslak klasöründeki tek görseli servis eder (secure_filename ile sınırlı)."""
    taslak_id = secure_filename(request.args.get("taslak_id") or "")
    renk = secure_filename(request.args.get("renk") or "")
    ad = secure_filename(request.args.get("ad") or "")
    yol = _taslak_yolu(taslak_id) / "gorsel" / renk / ad
    if not (taslak_id and renk and ad and yol.is_file()):
        return jsonify({"success": False, "error": "Görsel bulunamadı."}), 404
    return send_file(yol, max_age=3600)


# ------------------------------------------------------------- taslak üretimi

# Paket Görseli / Kullanım Talimatı: Trendyol görsel/dosya LİNKİ ister; düz yazı gidince batch reddeder.
# shortcut: ada göre eleme — Trendyol başka link isteyen özellik eklerse buraya ad eklenir.
_LINK_ISTEYEN_OZELLIK = re.compile(r"paket görseli|kullanım talimatı", re.I)
_GEREKSIZ_OZELLIK = re.compile(r"ithalatçı|üretici|analiz testi|" + _LINK_ISTEYEN_OZELLIK.pattern, re.I)


def _ozellik_katalogu(cid: int) -> tuple[dict, dict]:
    """
    AI'nın seçim yapacağı özellik kataloğu.
    Döner: ({"secmeli": {ad: [değerler ≤80]}, "serbest": [adlar]},
            {ad_lower: {"attr": ozellik, "degerler": {ad_lower: id}}})
    Değer listeleri paralel çekilir (kategori başına ilk seferde N ayrı uç çağrısı).
    """
    from concurrent.futures import ThreadPoolExecutor

    adaylar = [o for o in katalog.kategori_ozellikleri(cid)
               if not o.get("varyant") and (o.get("ad") or "") != "Renk"
               and not _GEREKSIZ_OZELLIK.search(o.get("ad") or "")]
    with ThreadPoolExecutor(max_workers=6) as havuz:
        deger_listeleri = list(havuz.map(lambda o: katalog.ozellik_degerleri(cid, o["id"]), adaylar))

    katalog_ai, harita = {"secmeli": {}, "serbest": []}, {}
    for o, degerler in zip(adaylar, deger_listeleri):
        ad = o.get("ad") or ""
        if degerler:
            katalog_ai["secmeli"][ad] = [str(v["ad"]) for v in degerler[:80]]
        elif o.get("serbest"):
            katalog_ai["serbest"].append(ad)
        else:
            continue
        harita[ad.lower()] = {"attr": o,
                              "degerler": {str(v["ad"]).strip().lower(): v["id"] for v in degerler}}
    return katalog_ai, harita


def _ozellik_onerileri(ai_secimleri: dict, harita: dict) -> list[dict]:
    """AI'nın ad→değer seçimlerini Trendyol attribute kimliklerine çevirir."""
    oneriler = []
    for ad, deger in (ai_secimleri or {}).items():
        kayit = harita.get(str(ad).strip().lower())
        if not kayit:
            continue
        deger = str(deger).strip()
        deger_id = kayit["degerler"].get(deger.lower())
        if deger_id:
            oneriler.append({"attributeId": kayit["attr"]["id"], "attributeValueId": deger_id,
                             "ad": kayit["attr"]["ad"], "deger": deger})
        elif (kayit["attr"].get("serbest") and deger
              and not deger.startswith("(")):  # yer tutucu/parantezli cevapları eleme
            oneriler.append({"attributeId": kayit["attr"]["id"],
                             "customAttributeValue": deger[:100],
                             "ad": kayit["attr"]["ad"], "deger": deger})
    return oneriler


def _baglamli(app, fn, *args):
    """
    Havuz iş parçacığında çalışacak işi uygulama bağlamına sarar: ThreadPool
    iş parçacıkları Flask app_context'ini devralmaz, motor ayarı/model seçimi
    DB'den okunurken "Working outside of application context" düşer (canlı ders).
    """
    def _kos():
        with app.app_context():
            return fn(*args)
    return _kos


def _taslak_worker(app, taslak_id: str, f: dict, bilgi: dict,
                   renkler: list[str], bedenler: list[str],
                   mevcut: dict | None = None) -> None:
    try:
        with app.app_context():
            hedefler = bilgi.get("hedefler") or ["trendyol"]

            ozel = (f.get("ozel_model_kodu") or "").strip()
            mevcut_renkler: list[str] = []
            mevcut_varyantlar: list[list[str]] = []
            yeni_varyant_yok = False
            # Sitedeki durum (eksik tamamlama modu): {"pid", "handle", "title", "barkodlar"}
            site: dict = {"pid": None, "handle": "", "title": "", "barkodlar": {}}
            atlanan: list[tuple[str, str]] = []  # yalnız-site hedefinde barkodsuz bırakılan ikililer
            if mevcut and mevcut.get("model_kodu"):
                # REVİZYON: kodlar korunur, yeniden tahsis/rezerv YAPILMAZ
                kodlar = {"model_kodu": mevcut["model_kodu"],
                          "renk_bloklari": [mevcut["renkler"][r]["barkodlar"] for r in renkler]}
                mevcut_renkler = list(mevcut.get("mevcut_renkler") or [])
                mevcut_varyantlar = list(mevcut.get("mevcut_varyantlar") or [])
                site = mevcut.get("site") or site
            elif ozel and (harita := katalog.mevcut_renk_haritasi(ozel)):
                # MEVCUT MODEL: var olan (renk, beden) ikilileri Trendyol'daki
                # barkodları AYNEN kullanır (Shopify/Trendyol tutarlılığı); yalnız
                # YENİ ikililere (yeni renk ya da mevcut renge yeni/buçuk beden)
                # aynı serinin devamından barkod tahsis edilir.
                # SİTE EKSİK TAMAMLAMA: modelin barkodları Shopify'da bir üründe
                # kayıtlıysa tam-set (productSet) yerine yalnız sitede OLMAYAN
                # varyantlar eklenir; mevcut varyant/medya/metne dokunulmaz.
                # Tarama başarısızsa taslak ÜRETİLMEZ (tam-set moduna sessizce
                # düşmek mevcut ürünü yeniden yazardı).
                if "shopify" in hedefler:
                    try:
                        site = shopify_urun.sitedeki_barkodlar(
                            [bc for r in harita.values() for bc in r.values()])
                    except Exception as e:
                        raise ValueError(f"Shopify barkod taraması yapılamadı: {str(e)[:200]}")
                site_eksik = bool(site.get("pid"))
                # Site TAM-SET modunda modelin TÜM mevcut renkleri formda olmalı:
                # productSet tam seti yeniden yazar, eksik renk siteden SİLİNİR.
                # (Eksik tamamlama modunda gereksiz — ekleme yapılır, silme yok.)
                disarida = [r for r in harita if r not in renkler]
                if disarida and "shopify" in hedefler and not site_eksik:
                    raise ValueError(
                        f"{ozel} modelinin Trendyol'daki {', '.join(disarida)} "
                        "renkleri formda yok. Site tek-ürün kuralı gereği tüm "
                        "renkler birlikte gönderilmeli — modeli 'Trendyol'dan "
                        "Aktar' ile doldurup yeni rengi listeye ekleyin.")
                # Aynı güvence bedenler için: mevcut bir beden formda eksikse
                # site güncellemesi o bedeni SİLERDİ.
                eksik_beden = sorted({b for r in renkler
                                      for b in (harita.get(r) or {}) if b not in bedenler})
                if eksik_beden and "shopify" in hedefler and not site_eksik:
                    raise ValueError(
                        f"{ozel} modelinin Trendyol'daki şu bedenleri formda yok: "
                        f"{', '.join(eksik_beden)}. Site tam seti yeniden yazar — "
                        "beden listesinde mevcut bedenler de kalmalı (buçuk eklerken "
                        "tam bedenleri silmeyin).")
                yeni_kombin = [(r, b) for r in renkler for b in bedenler
                               if b not in (harita.get(r) or {})]
                # YALNIZ SİTE hedefinde Trendyol'daki bir rengin Trendyol'da OLMAYAN
                # bedenine barkod TAHSİS EDİLMEZ (011 dersi: Getir bedenleri tüm
                # renklerin birleşimi olarak doldurur, buçuğu olmayan renklerde
                # "yeni varyant" çıkıp önek dolu hatası veriyordu). Site aynı
                # barkodlarla beslenir; o ikililer atlanır (boş barkod = atla).
                # Trendyol'da hiç olmayan YENİ renk ise yine tahsis alır.
                if "trendyol" not in hedefler:
                    atlanan = [(r, b) for r, b in yeni_kombin if r in harita]
                    yeni_kombin = [(r, b) for r, b in yeni_kombin if r not in harita]
                yeni_varyant_yok = not yeni_kombin
                yeni_barkodlar: list[str] = []
                if yeni_kombin:
                    ornek_bc = next(iter(next(iter(harita.values())).values()))
                    onek = (f.get("barkod_onek") or "").strip() or ornek_bc[:6]
                    yeni = katalog.kod_oner(onek, 1, len(yeni_kombin),
                                            ozel_model=ozel, model_dolu_ok=True)
                    yeni_barkodlar = yeni["renk_bloklari"][0]
                    katalog.rezerv_ekle(ozel, yeni_barkodlar)
                sirali = iter(yeni_barkodlar)
                atlanan_kume = set(atlanan)
                bloklar = []
                for r in renkler:
                    kayit = harita.get(r) or {}
                    bloklar.append([kayit[b] if b in kayit
                                    else ("" if (r, b) in atlanan_kume else next(sirali))
                                    for b in bedenler])
                kodlar = {"model_kodu": ozel, "renk_bloklari": bloklar}
                mevcut_renkler = [r for r in renkler
                                  if all(b in (harita.get(r) or {}) for b in bedenler)]
                mevcut_varyantlar = [[r, b] for r in renkler for b in bedenler
                                     if b in (harita.get(r) or {})]
            else:
                # Kod tahsisi + ANINDA rezerv — barkod/model kodu HER hedefte ortak
                # standarttır (Shopify SKU/barkodları Trendyol'la aynı havuzdan gelir).
                kategori_ad = (f.get("kategori_yolu") or "").split(" > ")[-1]
                kodlar = katalog.kod_oner(
                    f["barkod_onek"], len(renkler), len(bedenler),
                    model_onek=katalog.model_onek_oner(kategori_ad),
                    ozel_model=ozel or None)
                tum_barkodlar = [b for blok in kodlar["renk_bloklari"] for b in blok]
                katalog.rezerv_ekle(kodlar["model_kodu"], tum_barkodlar)

            # Sitedeki fark (eksik tamamlama modu): bire bir BARKOD eşlemesi —
            # rengin hiçbir barkodu sitede yoksa "eksik renk" (görselleriyle
            # eklenir), bazı bedenleri yoksa yalnız o varyantlar eklenir.
            site_eksik = bool(site.get("pid"))
            sitede = site.get("barkodlar") or {}
            site_eksik_varyantlar = [[r, b] for i, r in enumerate(renkler)
                                     for b, bc in zip(bedenler, kodlar["renk_bloklari"][i])
                                     if bc and bc not in sitede] if site_eksik else []
            site_mevcut_varyantlar = [[r, b] for i, r in enumerate(renkler)
                                      for b, bc in zip(bedenler, kodlar["renk_bloklari"][i])
                                      if bc and bc in sitede] if site_eksik else []
            site_eksik_renkler = [r for i, r in enumerate(renkler)
                                  if not any(bc and bc in sitede for bc in kodlar["renk_bloklari"][i])
                                  ] if site_eksik else []
            # Sitede KAPAKSIZ mevcut renkler: görsel yüklendiyse kapak atanır
            # (011 dersi: hiçbir rengin varyant görseli yoktu, vitrin hepsinde
            # siyahı gösteriyordu). Sorgu düşerse özellik atlanır, taslak sürer.
            site_kapaksiz: list[str] = []
            if site_eksik:
                try:
                    site_kapaksiz = [r for r in shopify_urun.site_kapaksiz_renkler(site["pid"])
                                     if r in renkler and r not in site_eksik_renkler]
                except Exception:
                    logger.warning("[URUN] sitedeki kapaksız renkler okunamadı", exc_info=True)

            if f.get("aisiz"):
                # AI'SIZ HIZLI YOL (aktarımla gelen mevcut başlık/açıklamalar
                # aynen kullanılır): yalnız Trendyol hedefiyle çalışır — site
                # içeriği (H1/SEO/açıklama) AI üretimi ister.
                if "shopify" in hedefler:
                    raise ValueError("AI'sız hızlı yükleme yalnız Trendyol hedefiyle "
                                     "kullanılır — site için 'AI ile Üret'i kullanın.")
                metin, oneriler, site_metin = {}, [], {}
            else:
                # Trendyol özellik kataloğu yalnız Trendyol hedefliyken gerekir
                harita = {}
                if "trendyol" in hedefler:
                    try:
                        bilgi["ozellik_katalogu"], harita = _ozellik_katalogu(int(f["kategori_id"]))
                    except Exception:
                        logger.warning("[URUN] özellik kataloğu kurulamadı, AI seçimi atlanıyor", exc_info=True)

                # İki hedef = iki AYRI üretim (Trendyol kuralları / Google SEO
                # kuralları), paralel koşar. Eksik tamamlama modunda site metni
                # üretilmez (sitedeki ürünün metnine dokunulmaz).
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=2) as havuz:
                    ty_is = (havuz.submit(_baglamli(app, metin_uret, bilgi))
                             if "trendyol" in hedefler else None)
                    site_is = (havuz.submit(_baglamli(app, site_metin_uret, bilgi))
                               if "shopify" in hedefler and not site_eksik else None)
                    metin = ty_is.result() if ty_is else {}
                    site_metin = site_is.result() if site_is else {}
                oneriler = _ozellik_onerileri(metin.get("ozellikler"), harita)

            # Görsel başına ALT metni (Google Görseller): siteye görsel gidecek
            # renkler için AI her görsele bakıp ayrı metin yazar — tam modda tüm
            # renkler, eksik modda yalnız sitede olmayan renkler. Revizyonda önceki
            # ALT'lar korunur (görsel değişmedi).
            alt_metinleri: dict[str, list[str]] = {}
            if "shopify" in hedefler and not f.get("aisiz"):
                gorseller = bilgi.get("gorseller") or {}
                # eksik modda: yeni renkler + görseli yüklenmiş her mevcut renk
                # (kapaksıza kapak, kapaklıya ek görsel — ikisi de siteye gider)
                alt_renkler = (site_eksik_renkler
                               + [r for r in renkler if r not in site_eksik_renkler and gorseller.get(r)]
                               if site_eksik else renkler)
                urun_adi = ((site_metin.get("genel") or {}).get("h1")
                            or site.get("title") or f.get("urun_turu") or "").strip()
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=3) as havuz:
                    isler = {}
                    for r in alt_renkler:
                        onceki_alt = ((mevcut or {}).get("renkler") or {}).get(r, {}).get("alt") or []
                        if onceki_alt and len(onceki_alt) == len(gorseller.get(r) or []):
                            alt_metinleri[r] = onceki_alt
                        else:
                            isler[r] = havuz.submit(
                                _baglamli(app, alt_uret, r, gorseller.get(r) or [], urun_adi))
                    for r, t in isler.items():
                        alt_metinleri[r] = t.result()

            renk_taslaklari, uyarilar = {}, []
            if atlanan:
                uyarilar.append(
                    "Trendyol'da olmayan şu renk/beden ikilileri ATLANDI (yalnız site "
                    "hedefinde yeni barkod tahsis edilmez, site aynı barkodlarla beslenir): "
                    + ", ".join(f"{r} {b}" for r, b in atlanan)
                    + ". Bunları Trendyol'a da eklemek istiyorsanız hedefi 'İkisi' yapın.")
            if yeni_varyant_yok and "trendyol" in hedefler:
                uyarilar.append(
                    "DİKKAT: Formdaki tüm renk/beden ikilileri zaten Trendyol'da — "
                    "yüklerseniz Trendyol'a YENİ bir şey gönderilmez. Buçuk eklemek "
                    "istiyorsanız beden listesine buçukları (35,5 gibi) ekleyin.")
            for i, renk in enumerate(renkler):
                icerik = (metin.get("renkler") or {}).get(renk) or {}
                baslik = (icerik.get("baslik") or "").strip()
                if not baslik and f.get("aisiz"):
                    baslik = ((f.get("trendyol_basliklar") or {}).get(renk)
                              or f.get("trendyol_baslik") or "").strip()
                kayit = {"barkodlar": kodlar["renk_bloklari"][i]}
                if alt_metinleri.get(renk):
                    kayit["alt"] = alt_metinleri[renk]
                if "trendyol" in hedefler:
                    # AI'sız yolda başlık Trendyol'daki mevcut başlıktır —
                    # 95-100 karakter kuralına zorlanmaz.
                    hata = None if f.get("aisiz") else katalog.baslik_denetle(baslik)
                    if hata:
                        uyarilar.append(f"{renk}: {hata}")
                    # Aktarımda "açıklamayı aynen koru" ya da AI'sız yol: AI iskeleti
                    # yerine Trendyol'daki mevcut açıklama (renk bazlısı öncelikli)
                    if f.get("aisiz") or (f.get("aciklama_koru") and f.get("trendyol_aciklama")):
                        aciklama = ((f.get("trendyol_aciklamalar") or {}).get(renk)
                                    or f.get("trendyol_aciklama") or "")
                    else:
                        aciklama = aciklama_kur(renk, icerik, bilgi, metin.get("renk_secenekleri", ""))
                    yasak = katalog.yasak_tara(aciklama)
                    if yasak:
                        uyarilar.append(f"{renk} açıklamasında yasaklı ifade: {', '.join(yasak)}")
                    kayit.update({"baslik": baslik, "aciklama": aciklama})
                renk_taslaklari[renk] = kayit

            # Site (Shopify) içeriği: renk-nötr tek ürün (tema renk kuralı)
            shopify = None
            if "shopify" in hedefler and site_eksik:
                # EKSİK TAMAMLAMA: sitedeki ürünün metni korunur, yalnız fark listesi
                shopify = {
                    "mod": "eksik",
                    "mevcut_pid": site["pid"], "mevcut_handle": site.get("handle", ""),
                    "mevcut_baslik": site.get("title", ""),
                    "mevcut_url": f"https://www.gullushoes.com/products/{site.get('handle', '')}",
                    "eksik_renkler": site_eksik_renkler,
                    "eksik_varyantlar": site_eksik_varyantlar,
                    "sitede_var": site_mevcut_varyantlar,
                    "kapaksiz_renkler": site_kapaksiz,
                    # kapak atanacaklar = kapaksız + görseli yüklenmiş
                    "kapak_atanacak": [r for r in site_kapaksiz if (bilgi.get("gorseller") or {}).get(r)],
                    # kapaklı mevcut renge EK görsel (bloğuna taşınır — 009 dersi)
                    "ek_gorsel_renkler": [r for r in renkler
                                          if r not in site_eksik_renkler and r not in site_kapaksiz
                                          and (bilgi.get("gorseller") or {}).get(r)],
                }
                kapak_atanacak = shopify["kapak_atanacak"]
                if not site_eksik_varyantlar and not kapak_atanacak and not shopify["ek_gorsel_renkler"]:
                    uyarilar.append("Sitede bu modelin tüm renk/beden varyantları zaten var — "
                                    "Shopify'a yeni bir şey gönderilmez.")
                gorselsiz_kapaksiz = [r for r in site_kapaksiz if r not in kapak_atanacak]
                if gorselsiz_kapaksiz:
                    uyarilar.append("Sitede kapak görseli olmayan renkler (görsel yüklerseniz kapak "
                                    "atanır, yüklemezseniz vitrin ürünün ilk görselini gösterir): "
                                    + ", ".join(gorselsiz_kapaksiz))
            elif "shopify" in hedefler:
                genel = site_metin.get("genel") or {}
                seo_baslik = (genel.get("seo_baslik") or "").strip()
                if not genel.get("h1"):
                    uyarilar.append("Site: H1 üretilemedi — önizlemede elle doldurun.")
                if seo_baslik and not 40 <= len(seo_baslik) <= 60:
                    uyarilar.append(f"Site SEO başlığı {len(seo_baslik)} karakter — 50-60 hedeflenir.")
                eksik_bolum = [r for r in renkler if not (site_metin.get("renk_bolumleri") or {}).get(r)]
                if eksik_bolum:
                    uyarilar.append(f"Site: şu renklerin özel paragrafı üretilemedi: {', '.join(eksik_bolum)}")
                shopify = {
                    "h1": (genel.get("h1") or "").strip(),
                    "seo_baslik": seo_baslik,
                    "seo_aciklama": (genel.get("seo_aciklama") or "").strip(),
                    "aciklama": shopify_aciklama_kur(genel, bilgi, renkler,
                                                     site_metin.get("renk_secenekleri", ""),
                                                     site_metin.get("renk_bolumleri")),
                }
                yasak = katalog.yasak_tara(shopify["aciklama"], shopify["h1"])
                if yasak:
                    uyarilar.append(f"Site açıklamasında yasaklı ifade: {', '.join(yasak)}")

            taslak = {"taslak_id": taslak_id, "form": f, "model_kodu": kodlar["model_kodu"],
                      "hedefler": hedefler, "mevcut_renkler": mevcut_renkler,
                      "mevcut_varyantlar": mevcut_varyantlar,
                      "renkler": renk_taslaklari, "bedenler": bedenler,
                      "shopify": shopify, "site": site,
                      "ozellik_onerileri": oneriler,
                      "uyarilar": uyarilar, "durum": "hazir"}
            _taslak_kaydet(taslak_id, taslak)
    except Exception as e:
        _hata_yaz(taslak_id, "Taslak üretimi", e)


def _beden_normalize(b: str) -> str:
    """Ondalık beden ayracı birliği: '35.5' → '35,5' (JS'teki normalize'ın ikizi)."""
    return str(b).strip().replace(".", ",")


def _bilgi_kur(taslak_id: str, f: dict, renkler: list[str], bedenler: list[str],
               hedefler: list[str]) -> dict:
    gorsel_yollari, gorseller = [], {}
    for renk in renkler:
        klasor = _taslak_yolu(taslak_id) / "gorsel" / secure_filename(renk)
        hepsi = sorted(klasor.glob("*"))[:MAKS_GORSEL] if klasor.exists() else []
        gorsel_yollari += [str(p) for p in hepsi[:1]]
        gorseller[renk] = [str(p) for p in hepsi]  # ALT üretimi: her görsel ayrı
    return {
        "gorseller": gorseller,
        "kategori_yolu": f.get("kategori_yolu", ""),
        "urun_turu": f.get("urun_turu", ""),
        "renkler": renkler,
        "beden_araligi": f"{bedenler[0]}-{bedenler[-1]}" if len(bedenler) > 1 else bedenler[0],
        "teknik": f.get("teknik") or [],
        "not": f.get("not", ""),
        "gorsel_yollari": gorsel_yollari,
        "genel_talimat": katalog.talimat_getir(),
        "hedefler": hedefler,
        "trendyol_aciklama": f.get("trendyol_aciklama", ""),
    }


@urun_yukleme_bp.route("/urun-yukleme/api/taslak", methods=["POST"])
@roles_required("admin")
def taslak_uret():
    """AI taslağını ARKA PLANDA başlatır; sonuç /api/taslak-durum'dan sorgulanır."""
    try:
        f = request.json or {}
        taslak_id = f.get("taslak_id") or uuid.uuid4().hex[:12]
        renkler = [r.strip() for r in (f.get("renkler") or []) if r.strip()]
        bedenler = [_beden_normalize(b) for b in (f.get("bedenler") or []) if str(b).strip()]
        f["bedenler"] = bedenler  # taslağa da tek biçim yazılsın
        hedefler = [h for h in (f.get("hedefler") or ["trendyol"]) if h in GECERLI_HEDEFLER]
        if not hedefler:
            return jsonify({"success": False, "error": "Hedef seçin: Trendyol, Shopify veya ikisi."}), 400
        if not renkler or not bedenler:
            return jsonify({"success": False, "error": "En az bir renk ve beden gerekli."}), 400
        if not (f.get("barkod_onek") or "").strip():
            return jsonify({"success": False,
                            "error": "Barkod öneki boş — kategori seçince otomatik dolar, bulunamadıysa elle girin."}), 400

        bilgi = _bilgi_kur(taslak_id, f, renkler, bedenler, hedefler)
        _taslak_kaydet(taslak_id, {"taslak_id": taslak_id, "form": f, "durum": "uretiliyor"})
        app = current_app._get_current_object()
        threading.Thread(target=_taslak_worker, daemon=True,
                         args=(app, taslak_id, f, bilgi, renkler, bedenler)).start()
        return jsonify({"success": True, "taslak_id": taslak_id, "durum": "uretiliyor"})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.error("[URUN] taslak başlatma: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Taslak başlatılamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/taslak-duzelt", methods=["POST"])
@roles_required("admin")
def taslak_duzelt():
    """Q&A'daki 'Düzelttir' deseni: talimatla yeniden üretim — kodlar KORUNUR."""
    try:
        f = request.json or {}
        talimat = (f.get("talimat") or "").strip()
        if not talimat:
            return jsonify({"success": False, "error": "Düzeltme talimatı boş."}), 400
        taslak = _taslak_oku(f.get("taslak_id") or "")
        if taslak.get("durum") not in ("hazir", "hata"):
            return jsonify({"success": False,
                            "error": f"Taslak düzeltmeye uygun durumda değil: {taslak.get('durum')}"}), 400
        form = taslak["form"]
        renkler = list(taslak["renkler"].keys())
        bedenler = taslak["bedenler"]
        hedefler = taslak.get("hedefler") or ["trendyol"]

        bilgi = _bilgi_kur(taslak["taslak_id"], form, renkler, bedenler, hedefler)
        bilgi["duzeltme_talimati"] = talimat
        bilgi["onceki_metin"] = {
            "renkler": {r: {k: v for k, v in taslak["renkler"][r].items() if k != "barkodlar"}
                        for r in renkler},
            "shopify": taslak.get("shopify"),
        }
        taslak["durum"] = "uretiliyor"
        _taslak_kaydet(taslak["taslak_id"], taslak)
        app = current_app._get_current_object()
        threading.Thread(target=_taslak_worker, daemon=True,
                         args=(app, taslak["taslak_id"], form, bilgi, renkler, bedenler, taslak)).start()
        return jsonify({"success": True, "taslak_id": taslak["taslak_id"], "durum": "uretiliyor"})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.error("[URUN] taslak düzeltme: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Düzeltme başlatılamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/trendyol-getir", methods=["POST"])
@roles_required("admin")
def trendyol_getir():
    """
    Trendyol'daki mevcut ürünü tek tıkla aktarım için hazırlar: paketi çözer,
    görselleri sunucuya indirir, formu dolduracak veriyi döndürür.
    Barkod/model kodu AYNEN korunur (platformlar arası tutarlılık kuralı).
    """
    import requests as _requests
    try:
        model = ((request.json or {}).get("model") or "").strip()
        if not model:
            return jsonify({"success": False, "error": "Model kodu girin."}), 400
        # Görseller VARSAYILAN olarak Trendyol'dan İNDİRİLMEZ: Trendyol kopyaları
        # düşük kaliteli, kullanıcı her renge kendi görselini yükler (kullanıcı
        # emri, 2026-09-25). İsteğe bağlı gorseller_indir=true ile eski davranış.
        gorseller_indir = bool((request.json or {}).get("gorseller_indir"))
        paket = katalog.trendyol_urun_paketi(model)

        taslak_id = uuid.uuid4().hex[:12]
        gorsel_sayilari = {}
        for renk, urller in (paket["gorseller"].items() if gorseller_indir else []):
            hedef = _taslak_yolu(taslak_id) / "gorsel" / secure_filename(renk)
            hedef.mkdir(parents=True, exist_ok=True)
            for i, url in enumerate(urller, 1):
                try:
                    r = _requests.get(url, timeout=30)
                    r.raise_for_status()
                    uzanti = ".png" if url.lower().endswith(".png") else ".jpg"
                    (hedef / f"{i}{uzanti}").write_bytes(r.content)
                except Exception:
                    logger.warning("[URUN] Trendyol görseli indirilemedi: %s", url)
            gorsel_sayilari[renk] = len(list(hedef.glob("*")))
        if gorseller_indir and not any(gorsel_sayilari.values()):
            return jsonify({"success": False, "error": "Ürün görselleri indirilemedi."}), 502

        return jsonify({"success": True, "taslak_id": taslak_id,
                        "paket": {k: v for k, v in paket.items() if k != "gorseller"},
                        "gorsel_sayilari": gorsel_sayilari})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.error("[URUN] Trendyol getir: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Ürün Trendyol'dan çekilemedi."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/son-taslak")
@roles_required("admin")
def son_taslak():
    """Sayfa yenilense de kayıp yok: sunucudaki en güncel taslağı döndürür."""
    try:
        dosyalar = sorted(TASLAK_DIR.glob("*/taslak.json"),
                          key=lambda p: p.stat().st_mtime, reverse=True)
        for p in dosyalar[:5]:
            try:
                t = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if t.get("durum") in ("hazir", "hata", "uretiliyor", "yukleniyor", "gonderiliyor"):
                gorseller = {}
                for renk_dizin in sorted((p.parent / "gorsel").glob("*")) if (p.parent / "gorsel").exists() else []:
                    gorseller[renk_dizin.name] = len(list(renk_dizin.glob("*")))
                t["gorsel_sayilari"] = gorseller
                return jsonify({"success": True, "taslak": t})
        return jsonify({"success": True, "taslak": None})
    except Exception as e:
        logger.error("[URUN] son taslak: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Son taslak okunamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/taslak-durum")
@roles_required("admin")
def taslak_durum():
    try:
        return jsonify({"success": True, "taslak": _taslak_oku(request.args.get("taslak_id") or "")})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 404
    except Exception as e:
        logger.error("[URUN] taslak durumu: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Durum okunamadı."}), 500


# ------------------------------------------------------------------ yükleme

def _trendyol_gonder(taslak: dict, form: dict, renk_gorselleri: dict) -> dict:
    bedenler = taslak["bedenler"]
    beden_deger = form.get("beden_degerleri") or {}
    ortak_ozellikler = list(form.get("ozellik_secimleri") or [])
    beden_attr_id = form.get("beden_attr_id")

    # Mevcut modele ekleme (yeni renk/buçuk beden): formda seçilmeyen özellikler
    # Trendyol'daki MEVCUT üründen devralınır — AI'sız yolda Topuk Boyu/Tipi gibi
    # varsayılansız zorunlular bu sayede eşlenir, içerik modelle tutarlı kalır.
    if taslak.get("mevcut_varyantlar") or taslak.get("mevcut_renkler"):
        try:
            secili = {int(s["attributeId"]) for s in ortak_ozellikler if s.get("attributeId")}
            for s in katalog.model_ozellikleri(taslak["model_kodu"]):
                if s["attributeId"] not in secili:
                    ortak_ozellikler.append(s)
                    secili.add(s["attributeId"])
        except Exception:
            logger.warning("[URUN] mevcut model özellikleri devralınamadı", exc_info=True)

    # Link isteyen özelliklere yazılmış düz metin gönderilmez (eski taslaklardaki AI
    # önerileri ya da elle yazılan not batch'i reddettirir); gerçek link (http…) kalır.
    link_idler = {int(o["id"]) for o in katalog.kategori_ozellikleri(int(form["kategori_id"]))
                  if o.get("id") and _LINK_ISTEYEN_OZELLIK.search(o.get("ad") or "")}
    ortak_ozellikler = [
        s for s in ortak_ozellikler
        if not (s.get("attributeId") and int(s["attributeId"]) in link_idler
                and not str(s.get("customAttributeValue") or "").startswith("http"))]

    # Zorunlu özellik güvencesi: eksikler otomatik tamamlanır (Web Color renk
    # bazlı eşlenir); tamamlanamayan kalırsa batch'e gitmeden hata verilir.
    ortak_ek, renk_web_color, eksikler = katalog.zorunlu_tamamla(
        int(form["kategori_id"]), ortak_ozellikler, list(taslak["renkler"].keys()))
    if eksikler:
        raise ValueError("Şu zorunlu özellikler eşlenemedi, Adım 1'den seçin: "
                         + ", ".join(eksikler))

    # Zaten Trendyol'da olan varyantlar YENİDEN gönderilmez (çift barkod hatası
    # olur); yeni renk / mevcut renge yeni-buçuk beden yollarında yalnız yeni
    # (renk, beden) ikilileri batch'e girer.
    zaten_var = set(taslak.get("mevcut_renkler") or [])
    zaten_var_vb = {(v[0], v[1]) for v in taslak.get("mevcut_varyantlar") or []}
    items = []
    for renk, r in taslak["renkler"].items():
        if renk in zaten_var:
            continue
        renk_ozel = [renk_web_color[renk]] if renk_web_color.get(renk) else []
        for beden, barkod in zip(bedenler, r["barkodlar"]):
            if (renk, beden) in zaten_var_vb:
                continue
            if not barkod:
                continue  # yalnız-site taslağında barkodsuz bırakılan ikili (Trendyol'da yok)
            if len(barkod) != katalog.BARKOD_UZUNLUK:
                raise ValueError(f"Barkod {katalog.BARKOD_UZUNLUK} hane değil: {barkod}")
            items.append({
                "barcode": barkod,
                "title": r["baslik"],
                "productMainId": taslak["model_kodu"],
                "brandId": katalog.MARKA_ID,
                "categoryId": int(form["kategori_id"]),
                "quantity": int(form.get("stok", 5)),
                "stockCode": f"{taslak['model_kodu']}-{beden} {renk}",
                "description": r["aciklama"],
                "currencyType": "TRY",
                "listPrice": float(form["liste_fiyat"]),
                "salePrice": float(form["satis_fiyat"]),
                "vatRate": int(form.get("kdv", 10)),
                "images": [{"url": u} for u in renk_gorselleri[renk]],
                "attributes": [{"attributeId": 47, "customAttributeValue": renk}]
                              + ortak_ozellikler + ortak_ek + renk_ozel
                              + [{"attributeId": int(beden_attr_id),
                                  "attributeValueId": int(beden_deger[beden])}],
            })

    # Tekrar denemede yalnız önceki batch'te REDDEDİLEN barkodlar gider; kabul
    # edilenler yeniden gönderilmez (çift barkod hatası olmasın).
    reddedilen = {h.get("barkod") for h in (taslak.get("batch_sonuc") or {}).get("hatalar") or []}
    if reddedilen:
        items = [i for i in items if i["barcode"] in reddedilen]

    if not items:
        return {"varyant": 0,
                "mesaj": "Tüm renk/beden varyantları zaten Trendyol'da — yeni gönderim gerekmedi."}

    batch_id = katalog.urun_gonder(items)
    sonuc = {"batch_id": batch_id, "varyant": len(items)}
    for _ in range(9):
        time.sleep(10)
        durum = katalog.batch_durum(batch_id)
        sonuc.update(durum)
        if durum.get("durum") == "COMPLETED":
            break
    return sonuc


def _yukle_worker(app, taslak_id: str) -> None:
    try:
        with app.app_context():
            taslak = _taslak_oku(taslak_id)
            form = taslak["form"]
            hedefler = taslak.get("hedefler") or ["trendyol"]

            # Görselleri CDN'e taşı (iki hedef de aynı HTTPS adresleri kullanır).
            # Dosya adı Google Görseller için açıklayıcı: model-ürünadı-renk-sıra.
            # Eksik tamamlama + yalnız site hedefinde sitede zaten olan renklerin
            # görseli gerekmez (yeniden yüklenmez).
            sh = taslak.get("shopify") or {}
            urun_slug = shopify_urun._slug(sh.get("h1") or sh.get("mevcut_baslik")
                                           or form.get("urun_turu") or "")[:60]
            # Görsel ŞART olan renkler: Trendyol'a yeni varyant gidecekler + sitede
            # yeni açılacaklar (tam yüklemede tümü). Diğerleri (eksik modda) isteğe
            # bağlı: görseli varsa siteye kapak/ek görsel olarak gider, yoksa hata
            # değil. Getir görsel indirmediğinden mevcut renklere görsel zorlanmaz.
            zaten_var = set(taslak.get("mevcut_renkler") or [])
            zaten_var_vb = {(v[0], v[1]) for v in taslak.get("mevcut_varyantlar") or []}
            gerekli: set[str] = set()
            if "trendyol" in hedefler:
                gerekli |= {renk for renk, r in taslak["renkler"].items()
                            if renk not in zaten_var
                            and any(bc and (renk, b) not in zaten_var_vb
                                    for b, bc in zip(taslak["bedenler"], r["barkodlar"]))}
            if "shopify" in hedefler:
                if sh.get("mod") == "eksik":
                    gerekli |= set(sh.get("eksik_renkler") or [])
                else:
                    gerekli = set(taslak["renkler"])  # tam yükleme: her rengin görseli şart
            istege_bagli: set[str] = (set(taslak["renkler"]) - gerekli
                                      if sh.get("mod") == "eksik" else set())
            renk_gorselleri = taslak.get("cdn") or {}
            if not renk_gorselleri:
                for renk in taslak["renkler"]:
                    if renk not in gerekli and renk not in istege_bagli:
                        continue
                    klasor = _taslak_yolu(taslak_id) / "gorsel" / secure_filename(renk)
                    yerel = sorted(klasor.glob("*"))[:MAKS_GORSEL] if klasor.exists() else []
                    if not yerel:
                        if renk in istege_bagli:
                            continue
                        raise ValueError(f"{renk} için görsel yüklenmemiş.")
                    on_ad = f"{taslak['model_kodu']}-{urun_slug + '-' if urun_slug else ''}{shopify_urun._slug(renk)}"
                    adlar = [(f"{on_ad}-{i+1}{p.suffix.lower()}", str(p))
                             for i, p in enumerate(yerel)]
                    renk_gorselleri[renk] = cdn_yukle(
                        adlar, altlar=(taslak["renkler"][renk] or {}).get("alt"))
                taslak["cdn"] = renk_gorselleri
                _taslak_kaydet(taslak_id, taslak)

            # Hedefler bağımsız ve İDEMPOTENT denenir: daha önce başarılmış hedef
            # yeniden gönderilmez (tekrar denemede çift batch / çift ürün oluşmaz).
            hatalar = []
            # Batch COMPLETED olsa da reddedilen varyant varsa (hatali > 0) Trendyol tamam sayılmaz.
            trendyol_tamam = (bool(taslak.get("batch_sonuc")) and not taslak["batch_sonuc"].get("hata")
                              and not taslak["batch_sonuc"].get("hatali"))
            if "trendyol" in hedefler and not trendyol_tamam:
                taslak["durum"] = "gonderiliyor"
                _taslak_kaydet(taslak_id, taslak)
                try:
                    taslak["batch_sonuc"] = _trendyol_gonder(taslak, form, renk_gorselleri)
                except Exception as e:
                    logger.error("[URUN] Trendyol gönderimi: %s", e, exc_info=True)
                    taslak["batch_sonuc"] = {"hata": str(e)[:300]}
                    hatalar.append("Trendyol")
                _taslak_kaydet(taslak_id, taslak)

            shopify_tamam = bool((taslak.get("shopify_sonuc") or {}).get("product_id"))
            if "shopify" in hedefler and not shopify_tamam:
                try:
                    if sh.get("mod") == "eksik":
                        # Sitedeki ürüne yalnız eksik varyantlar eklenir (additive)
                        taslak["shopify_sonuc"] = shopify_urun.eksik_tamamla(taslak, form, renk_gorselleri)
                    else:
                        taslak["shopify_sonuc"] = shopify_urun.urun_ac(taslak, form, renk_gorselleri)
                except Exception as e:
                    logger.error("[URUN] Shopify gönderimi: %s", e, exc_info=True)
                    taslak["shopify_sonuc"] = {"hata": str(e)[:300]}
                    hatalar.append("Shopify")
                _taslak_kaydet(taslak_id, taslak)

            # HERHANGİ bir hedef başarısızsa durum "hata" kalır → "Onayla ve Yükle"
            # tekrar çalışır; başarılan hedefler yukarıdaki kontrollerle atlanır.
            taslak["durum"] = "hata" if hatalar else "gonderildi"
            if hatalar:
                taslak["hata"] = (f"Şu hedefler başarısız: {', '.join(hatalar)} — "
                                  "düzeltip tekrar 'Onayla ve Yükle' diyebilirsiniz; "
                                  "başarılan hedefler yeniden gönderilmez.")
            else:
                taslak.pop("hata", None)
            _taslak_kaydet(taslak_id, taslak)
    except Exception as e:
        _hata_yaz(taslak_id, "Yükleme", e)


@urun_yukleme_bp.route("/urun-yukleme/api/yukle", methods=["POST"])
@roles_required("admin")
def yukle():
    """ONAY sonrası yükleme: hızlı denetimler burada, uzun işler arka planda."""
    try:
        f = request.json or {}
        taslak_id = f.get("taslak_id") or ""
        taslak = _taslak_oku(taslak_id)
        # "gonderildi" ama Trendyol bazı varyantları reddettiyse düzeltip yeniden yüklenebilir.
        reddedilen_var = (taslak.get("durum") == "gonderildi"
                          and (taslak.get("batch_sonuc") or {}).get("hatali"))
        if taslak.get("durum") not in ("hazir", "hata") and not reddedilen_var:
            return jsonify({"success": False,
                            "error": f"Taslak yüklemeye uygun durumda değil: {taslak.get('durum')}"}), 400
        if isinstance(f.get("form"), dict):  # fiyat/özellik seçimleri yükleme anında gelir
            taslak["form"].update(f["form"])
        if f.get("renkler"):  # önizlemede elle düzeltilmiş metinler
            for renk, duzeltme in f["renkler"].items():
                if renk in taslak["renkler"]:
                    taslak["renkler"][renk].update(
                        {k: duzeltme[k] for k in ("baslik", "aciklama", "alt") if duzeltme.get(k)})
        if isinstance(f.get("shopify"), dict) and taslak.get("shopify"):
            taslak["shopify"].update({k: f["shopify"][k]
                                      for k in ("h1", "seo_baslik", "seo_aciklama", "aciklama")
                                      if f["shopify"].get(k)})

        # Yükleme anındaki hedef seçimi esastır (taslak sonrasında değiştirilebilir)
        if f.get("hedefler"):
            secilen = [h for h in f["hedefler"] if h in GECERLI_HEDEFLER]
            if secilen:
                taslak["hedefler"] = secilen

        form = taslak["form"]
        hedefler = taslak.get("hedefler") or ["trendyol"]

        # Ondalık ayraç birliği: eski taslakta '35.5' kalmışsa tarayıcının
        # virgüllü ("35,5") beden eşlemesiyle çakışıp yüklemeyi düşürmesin.
        taslak["bedenler"] = [_beden_normalize(b) for b in taslak.get("bedenler") or []]
        if isinstance(form.get("beden_degerleri"), dict):
            form["beden_degerleri"] = {_beden_normalize(k): v
                                       for k, v in form["beden_degerleri"].items()}

        for alan, ad in (("kategori_id", "Kategori"), ("satis_fiyat", "Satış fiyatı"),
                         ("liste_fiyat", "Liste fiyatı")):
            if not form.get(alan):
                return jsonify({"success": False, "error": f"{ad} eksik."}), 400

        if "trendyol" in hedefler:
            if not form.get("beden_attr_id"):
                return jsonify({"success": False, "error": "Beden (varyant) özelliği seçilmemiş."}), 400
            beden_deger = form.get("beden_degerleri") or {}
            eksik = [b for b in taslak["bedenler"] if not beden_deger.get(b)]
            if eksik:
                return jsonify({"success": False,
                                "error": f"Şu bedenlerin Trendyol değeri eşlenmemiş: {', '.join(eksik)}"}), 400
            # Son denetim: başlık sınırı + yasaklı ifadeler (elle düzeltme sonrası
            # hali). AI'sız yolda metinler Trendyol'da ZATEN yayında olan mevcut
            # metinlerdir — kurala zorlanmaz, boş başlık yine engellenir.
            for renk, r in taslak["renkler"].items():
                if form.get("aisiz"):
                    if not (r.get("baslik") or "").strip():
                        return jsonify({"success": False,
                                        "error": f"{renk}: başlık boş — mevcut üründen alınamadı."}), 400
                    continue
                hata = katalog.baslik_denetle(r.get("baslik", ""))
                yasak = katalog.yasak_tara(r.get("aciklama", ""))
                if hata or yasak:
                    sebep = hata or f"açıklamada yasaklı ifade: {', '.join(yasak)}"
                    return jsonify({"success": False, "error": f"{renk}: {sebep}"}), 400

        if "shopify" in hedefler and (taslak.get("shopify") or {}).get("mod") == "eksik":
            # Eksik tamamlama: sitedeki metne dokunulmaz, H1/SEO denetimi gerekmez
            if not (taslak["shopify"].get("mevcut_pid")):
                return jsonify({"success": False, "error": "Sitedeki ürün kimliği taslakta yok — taslağı yeniden hazırlayın."}), 400
        elif "shopify" in hedefler:
            sh = taslak.get("shopify") or {}
            if not sh.get("h1") or not sh.get("aciklama"):
                return jsonify({"success": False, "error": "Site içeriği (H1/açıklama) eksik."}), 400
            if sh.get("seo_baslik") and len(sh["seo_baslik"]) > 60:
                return jsonify({"success": False,
                                "error": f"Site SEO başlığı {len(sh['seo_baslik'])} karakter — en fazla 60."}), 400
            yasak = katalog.yasak_tara(sh.get("aciklama", ""), sh.get("h1", ""))
            if yasak:
                return jsonify({"success": False,
                                "error": f"Site açıklamasında yasaklı ifade: {', '.join(yasak)}"}), 400

        taslak["durum"] = "yukleniyor"
        _taslak_kaydet(taslak_id, taslak)
        app = current_app._get_current_object()
        threading.Thread(target=_yukle_worker, daemon=True, args=(app, taslak_id)).start()
        return jsonify({"success": True, "taslak_id": taslak_id, "durum": "yukleniyor",
                        "model_kodu": taslak["model_kodu"]})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.error("[URUN] yükleme başlatma: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Yükleme başlatılamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/motor", methods=["GET", "POST"])
@roles_required("admin")
def motor():
    """Ürün yükleme AI motoru + model seçimi (motor_ayar 'urun' alanı)."""
    from ai_asistan.motor_ayar import (aktif_motor, motor_ayarla,
                                       codex_model, codex_model_ayarla)
    try:
        if request.method == "POST":
            f = request.json or {}
            if f.get("motor"):
                motor_ayarla("urun", f["motor"])
            if "claude_model" in f:
                katalog.claude_model_kaydet(f["claude_model"])
            if "codex_model" in f:
                codex_model_ayarla("urun", f["codex_model"])
        return jsonify({"success": True, "motor": aktif_motor("urun"),
                        "claude_model": katalog.claude_model_getir(),
                        "codex_model": codex_model("urun")})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.error("[URUN] motor ayarı: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Motor ayarı kaydedilemedi/okunamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/motor-dene", methods=["POST"])
@roles_required("admin")
def motor_dene():
    """Kayıtlı motor + modeli küçük bir çağrıyla dener (yanlış/kalkmış model adı kayıt anında görünsün)."""
    from . import ai_metin  # uç adıyla çakışmasın diye modül olarak
    try:
        return jsonify({"success": True, **ai_metin.motor_dene()})
    except Exception as e:
        logger.error("[URUN] motor denemesi: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Motor denenemedi."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/talimat", methods=["GET", "POST"])
@roles_required("admin")
def talimat():
    """Kalıcı özel talimatlar — her AI taslağında prompta eklenir."""
    try:
        if request.method == "POST":
            katalog.talimat_kaydet((request.json or {}).get("talimat", ""))
        return jsonify({"success": True, "talimat": katalog.talimat_getir()})
    except Exception as e:
        logger.error("[URUN] talimat: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Talimat kaydedilemedi/okunamadı."}), 500


@urun_yukleme_bp.route("/urun-yukleme/api/durum")
@roles_required("admin")
def durum():
    try:
        model = (request.args.get("model") or "").strip()
        if not model:
            return jsonify({"success": False, "error": "model parametresi gerekli"}), 400
        return jsonify({"success": True, "durum": katalog.onay_durumu(model)})
    except Exception as e:
        logger.error("[URUN] durum sorgusu: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Durum alınamadı."}), 500
