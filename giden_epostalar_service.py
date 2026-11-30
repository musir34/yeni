# giden_epostalar_service.py — ✉️ Giden E-postalar (mağazanın müşteriye gönderdiği tüm e-postalar) — SALT OKUNUR
# İki kaynak, ikisi de panelle aynı sunucuda ayrı uygulamaların SQLite dosyası:
#  - Güllü Posta  (sends / suppressions / announcements / job_runs): hoş geldin, geri çağırma, yeni model
#  - Güllü Yorum  (requests): yorum isteği + hatırlatma — bağlantı ve maskeleme gelen_yorumlar_service'ten
# Kurallar (brif 2026-11-27):
#  - Yalnız okuma: bağlantı mode=ro, her çağrıda aç-kapat; hiçbir tabloya yazılmaz, e-posta gönderilmez.
#  - Kaynaklar bağımsız: biri yoksa/kilitliyse diğeri gösterilir, sorun `hatalar`a yazılır (ekran çökmez).
#  - Tablo yoksa boş, sütun yoksa NULL okunur (Güllü Posta 0.2.0 sütunları henüz gelmemiş olabilir).
#  - 0.3.0: sends.order_name/ordered_at + clicks tablosu; yoksa iki sütun '—' kalır. Tıklamalar tek sorguda.
#  - Kişisel veri: adres varsayılan olarak maskeli çıkar; tam adres yalnız oku(yonetici=True) ile döner.
#    job_runs ayrıntısındaki adres benzeri metin herkese maskelenir.
# Flask/DB bağımlılığı yok → saf testlenebilir (tests/test_giden_epostalar.py).
from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

import gelen_yorumlar_service as yorum_servis
from gelen_yorumlar_service import GelenYorumHata, _baglan, _yuzde, email_maskele, utc_parse
from time_utils import to_ist

VARSAYILAN_POSTA_DB = "/home/musir/shopify-uygulamalari/gullu-posta/data/gullu_posta.sqlite3"
POSTA_DB_YOLU = os.getenv("GULLU_POSTA_DB", VARSAYILAN_POSTA_DB)

TUR_YORUM_ISTEGI = "yorum-istegi"
TUR_YORUM_HATIRLATMA = "yorum-hatirlatma"
# Ekrandaki 7 tür (sıra = kart ve süzgeç sırası); bilinmeyen tür olduğu gibi gösterilir
TURLER = {
    "hos-geldin": "Hoş geldin",
    "geri-cagirma": "Geri çağırma",
    "yeni-model": "Yeni model",
    "sepet-hatirlatma": "Sepet hatırlatma",  # Güllü Posta 0.4.0 (30 Kasım 2026)
    "uye-hatirlatma": "Üye hatırlatma",
    TUR_YORUM_ISTEGI: "Yorum isteği",
    TUR_YORUM_HATIRLATMA: "Yorum hatırlatma",
}
ENGEL_HARD_BOUNCE = "hard_bounce"
# "Abonelikten çıkan" = sayfadan çıkan + posta programındaki tek tık düğmesi (brif 2026-11-27 güncellemesi);
# 'unsubscribe' brifin ilk hâlindeki ad, eski kayıt varsa o da sayılır
ENGEL_CIKISLAR = ("unsubscribe_link", "one_click", "unsubscribe")
ENGEL_ETIKETLERI = {
    ENGEL_HARD_BOUNCE: ("Adres reddetti", "danger"),
    "unsubscribe_link": ("Abonelikten çıktı (sayfadan)", "secondary"),
    "one_click": ("Abonelikten çıktı (tek tık)", "secondary"),
    "unsubscribe": ("Abonelikten çıktı", "secondary"),
}
OZET_GUN = 30
SON_IS_SINIRI = 20
DENEME_SONEKI = "(deneme)"
_ADRES_DESENI = re.compile(r"[\w.+-]+@[\w.-]+")
_EN_ESKI = datetime.min.replace(tzinfo=timezone.utc)
AYLAR = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
TIKLANAN_SINIRI = 3             # satırda gösterilen farklı bağlantı; fazlası "+N"
MAGAZA_ALANI = "gullushoes.com"  # yalnız https + bu alan adı (ve alt alanları) bağlantı yapılır
_GUVENLI_URL = re.compile(r"[!-\[\]-~]+")   # boşluk, denetim karakteri, ters bölü yok


@dataclass(frozen=True)
class Tiklanan:
    ad: str                    # okunur kısa ad; bağlantı yapılamıyorsa adresin kendisi (düz metin)
    url: str                   # yalnız https + mağaza alan adıysa dolu, değilse ''


@dataclass(frozen=True)
class Gonderim:
    sent_at: datetime | None
    tur: str
    kime: str                  # maskeli adres (tam adres yalnız oku(yonetici=True) ile); yoksa ''
    basvuru: str               # sipariş no / duyuru kimliği / dönem
    gitti: bool                # delivered = 1
    tikladi_at: datetime | None
    tiklama: int = 0
    tiklananlar: tuple[Tiklanan, ...] = ()   # farklı bağlantılar, ilk tıklanan önce, en çok TIKLANAN_SINIRI
    tiklanan_fazla: int = 0                  # gösterilmeyen farklı bağlantı sayısı
    siparis: str = ""                        # e-postadan sonraki 7 günde verilen sipariş no (Güllü Posta yazar)
    siparis_at: datetime | None = None
    acildi_at: datetime | None = None        # ilk açılış (görünmez görsel; yaklaşık). Sütun yoksa None
    acilma: int = 0

    @property
    def acildi(self) -> bool:
        """Açılış damgası dolu YA DA tıklama var (tıklayan açmıştır) — brif 2026-11-30."""
        return self.acildi_at is not None or self.tikladi_at is not None

    @property
    def tur_etiketi(self) -> str:
        return TURLER.get(self.tur, self.tur or "?")


@dataclass(frozen=True)
class Engel:
    created_at: datetime | None
    neden: str

    @property
    def neden_etiketi(self) -> str:
        return ENGEL_ETIKETLERI.get(self.neden, (self.neden or "?", "secondary"))[0]

    @property
    def neden_renk(self) -> str:
        return ENGEL_ETIKETLERI.get(self.neden, ("", "secondary"))[1]


@dataclass(frozen=True)
class Is:
    job: str
    ran_at: datetime | None
    ayrinti: str
    deneme: bool


@dataclass(frozen=True)
class Duyuru:
    kimlik: str
    created_at: datetime | None
    modeller: tuple[tuple[str, str], ...]   # (kod, başlık)
    onizleme_at: datetime | None


@dataclass(frozen=True)
class Ozet:
    bugun: dict = field(default_factory=dict)       # tür → bugün giden (İstanbul günü)
    son_donem: dict = field(default_factory=dict)   # tür → son OZET_GUN gün giden
    tiklayan: int = 0                               # son dönemde gidenlerden tıklayan
    yarida_kalan: int = 0                           # son dönemde delivered = 0
    reddedilen: int = 0                             # suppressions hard_bounce (tümü)
    cikan: int = 0                                  # suppressions unsubscribe (tümü)
    siparis_veren: int = 0                          # son dönemde gidenlerden sonraki 7 günde sipariş (farklı sipariş no)
    acan: int = 0                                   # son dönemde gidenlerden açan (yaklaşık; tıklayan da açmış sayılır)

    @property
    def acma_yuzde(self) -> int:
        return _yuzde(self.acan, self.son_donem_toplam)

    @property
    def bugun_toplam(self) -> int:
        return sum(self.bugun.values())

    @property
    def son_donem_toplam(self) -> int:
        return sum(self.son_donem.values())

    @property
    def tiklama_yuzde(self) -> int:
        return _yuzde(self.tiklayan, self.son_donem_toplam)


@dataclass(frozen=True)
class TurSatir:
    tur: str | None                     # None = Toplam satırı
    gun: tuple[int, int, int]           # seçilen gün: (gitti, açıldı, tıkladı)
    donem: tuple[int, int, int]         # son OZET_GUN gün: (gitti, açıldı, tıkladı)


@dataclass(frozen=True)
class TurTablosu:
    gun: date                           # seçilen İstanbul günü (geçersiz/gelecek tarih → bugün)
    bugun: date
    satirlar: tuple[TurSatir, ...]      # 7 tür sabit sırada, ardından bilinmeyen türler
    toplam: TurSatir

    @property
    def gun_basligi(self) -> str:
        return "Bugün" if self.gun == self.bugun else f"{self.gun.day} {AYLAR[self.gun.month - 1]} {self.gun.year}"

    @property
    def onceki(self) -> date:
        return self.gun - timedelta(days=1)

    @property
    def sonraki(self) -> date | None:
        """Bugünden ileri gidilmez."""
        return self.gun + timedelta(days=1) if self.gun < self.bugun else None


@dataclass(frozen=True)
class Veri:
    ozet: Ozet = field(default_factory=Ozet)
    gonderimler: tuple[Gonderim, ...] = ()     # yeniden eskiye
    engeller: tuple[Engel, ...] = ()
    basarisiz_isler: tuple[Is, ...] = ()
    duyurular: tuple[Duyuru, ...] = ()         # yalnız taslaklar
    hatalar: tuple[tuple[str, str], ...] = ()  # (kaynak adı, günlük mesajı)


# ──────────────────────────── Yardımcılar ────────────────────────────

def _tam(deger) -> int:
    try:
        return int(deger or 0)
    except (TypeError, ValueError):
        return 0


def _metin(deger) -> str:
    return "" if deger is None else str(deger)


def _sec(conn: sqlite3.Connection, tablo: str, sutunlar: tuple[str, ...]) -> list[sqlite3.Row]:
    """Tablo yoksa []; tabloda olmayan sütun NULL okunur (eski uygulama sürümüyle de çalışsın).
    Tablo/sütun adları yalnız bu dosyadaki sabitlerden gelir."""
    mevcut = {c["name"] for c in conn.execute(f"PRAGMA table_info({tablo})")}
    if not mevcut:
        return []
    alanlar = ", ".join(s if s in mevcut else f"NULL AS {s}" for s in sutunlar)
    return conn.execute(f"SELECT {alanlar} FROM {tablo}").fetchall()


def _yeniden_eskiye(liste: list, tarih) -> list:
    return sorted(liste, key=lambda x: tarih(x) or _EN_ESKI, reverse=True)


def _ayrinti(deger) -> str:
    """job_runs.detail JSON'u → 'due 3 · sent 2'. JSON değilse metnin kendisi; adres benzeri her şey maskelenir."""
    metin = _metin(deger).strip()
    try:
        veri = json.loads(metin)
    except ValueError:
        veri = None
    if isinstance(veri, dict):
        metin = " · ".join(f"{k} {v}" for k, v in veri.items() if not isinstance(v, (dict, list)))
    return _ADRES_DESENI.sub(lambda m: email_maskele(m.group()), metin)


def _modeller(deger) -> tuple[tuple[str, str], ...]:
    try:
        liste = json.loads(deger) if isinstance(deger, str) else None
    except ValueError:
        return ()
    if not isinstance(liste, list):
        return ()
    return tuple((_metin(m.get("code")), _metin(m.get("title"))) for m in liste if isinstance(m, dict))


def _kime(tam, maskeli: str, yonetici: bool) -> str:
    """Tam adres YALNIZ yonetici=True iken ve doluysa döner; aksi hâlde maskeli (o da yoksa tamdan maskelenir)."""
    tam = _metin(tam).strip()
    return tam if (yonetici and tam) else (maskeli or email_maskele(tam))


def _tiklanan(url: str) -> Tiklanan:
    """Kısa ad: /products/<ad> → ad, /collections/<ad> → 'Koleksiyon: <ad>', kök → 'Ana sayfa'.
    Bağlantı yalnız https + mağaza alan adında; başka her şey düz metin (url='')."""
    try:
        parca = urlsplit(url)
        alan = (parca.hostname or "").lower()
    except ValueError:
        return Tiklanan(url, "")
    guvenli = (parca.scheme == "https" and bool(_GUVENLI_URL.fullmatch(url))
               and (alan == MAGAZA_ALANI or alan.endswith("." + MAGAZA_ALANI)))
    if not guvenli:
        return Tiklanan(url, "")
    yol = [p for p in parca.path.split("/") if p]
    if not yol:
        return Tiklanan("Ana sayfa", url)
    ad = unquote(yol[-1])
    return Tiklanan(f"Koleksiyon: {ad}" if len(yol) >= 2 and yol[-2] == "collections" else ad, url)


def _tiklananlar(conn: sqlite3.Connection) -> dict:
    """clicks tablosu TEK sorguda → {send_id: [farklı url, ilk tıklanan önce]}; tablo yoksa {}."""
    sonuc: dict = {}
    for r in sorted(_sec(conn, "clicks", ("send_id", "url", "clicked_at")), key=lambda r: _metin(r["clicked_at"])):
        url = _metin(r["url"]).strip()
        liste = sonuc.setdefault(r["send_id"], [])
        if url and url not in liste:
            liste.append(url)
    return sonuc


# ──────────────────────────── Okuma ────────────────────────────

def _posta_oku(conn: sqlite3.Connection, yonetici: bool = False) -> tuple[list[Gonderim], list[Engel], list[Is], list[Duyuru]]:
    tiklanan = _tiklananlar(conn)
    gonderimler = [
        Gonderim(
            sent_at=utc_parse(r["sent_at"]),
            tur=_metin(r["kind"]),
            kime=_kime(r["email"], _metin(r["email_masked"]), yonetici),
            basvuru=_metin(r["ref"]),
            gitti=_tam(r["delivered"]) == 1,
            tikladi_at=utc_parse(r["first_clicked_at"]),
            tiklama=_tam(r["click_count"]),
            tiklananlar=tuple(_tiklanan(u) for u in tiklanan.get(r["id"], ())[:TIKLANAN_SINIRI]),
            tiklanan_fazla=max(0, len(tiklanan.get(r["id"], ())) - TIKLANAN_SINIRI),
            siparis=_metin(r["order_name"]).strip(),
            siparis_at=utc_parse(r["ordered_at"]),
            acildi_at=utc_parse(r["first_opened_at"]),
            acilma=_tam(r["open_count"]),
        )
        for r in _sec(conn, "sends", ("first_opened_at", "open_count", "id", "order_name", "ordered_at", "kind", "ref", "sent_at", "delivered", "email", "email_masked", "first_clicked_at", "click_count"))
    ]
    engeller = [Engel(utc_parse(r["created_at"]), _metin(r["reason"]))
                for r in _sec(conn, "suppressions", ("created_at", "reason"))]
    isler = [
        Is(job=_metin(r["job"]), ran_at=utc_parse(r["ran_at"]), ayrinti=_ayrinti(r["detail"]),
           deneme=_metin(r["job"]).strip().endswith(DENEME_SONEKI))
        for r in _sec(conn, "job_runs", ("job", "ran_at", "ok", "detail"))
        if r["ok"] is not None and _tam(r["ok"]) == 0
    ]
    duyurular = [
        Duyuru(_metin(r["id"]), utc_parse(r["created_at"]), _modeller(r["models_json"]), utc_parse(r["preview_sent_at"]))
        for r in _sec(conn, "announcements", ("id", "created_at", "status", "models_json", "preview_sent_at"))
        if r["status"] == "draft"
    ]
    return gonderimler, engeller, isler, duyurular


def _yorum_oku(conn: sqlite3.Connection, yonetici: bool = False) -> list[Gonderim]:
    """requests → yorum isteği satırı + (hatırlatma gittiyse) ayrı hatırlatma satırı.
    Tıklama (first_viewed_at) tek satıra yazılır: hatırlatmadan sonraysa hatırlatmaya, değilse isteğe."""
    gonderimler = []
    for r in _sec(conn, "requests", ("order_name", "email", "sent_at", "delivered", "reminder_sent_at", "first_viewed_at",
                                     "opened_at", "reminder_opened_at")):
        kime, basvuru = _kime(r["email"], email_maskele(r["email"]), yonetici), _metin(r["order_name"])
        gonderim, hatirlatma, bakti = utc_parse(r["sent_at"]), utc_parse(r["reminder_sent_at"]), utc_parse(r["first_viewed_at"])
        hatirlatmayla = bool(bakti and hatirlatma and bakti >= hatirlatma)
        if gonderim:
            gonderimler.append(Gonderim(gonderim, TUR_YORUM_ISTEGI, kime, basvuru, _tam(r["delivered"]) == 1,
                                        None if hatirlatmayla else bakti, acildi_at=utc_parse(r["opened_at"])))
        if hatirlatma:
            # requests'te hatırlatmanın ayrı teslim bilgisi yok; damga varsa gitti sayılır
            gonderimler.append(Gonderim(hatirlatma, TUR_YORUM_HATIRLATMA, kime, basvuru, True,
                                        bakti if hatirlatmayla else None, acildi_at=utc_parse(r["reminder_opened_at"])))
    return gonderimler


def _kaynak_oku(db_yolu: str, okuyucu, yonetici: bool):
    conn = _baglan(db_yolu)
    try:
        return okuyucu(conn, yonetici)
    except sqlite3.Error as e:
        raise GelenYorumHata(f"sorgu başarısız: {e}") from e
    finally:
        conn.close()


def _ozetle(gonderimler: list[Gonderim], engeller: list[Engel], simdi: datetime) -> Ozet:
    bugun_gun = to_ist(simdi).date()
    esik = simdi - timedelta(days=OZET_GUN)
    bugun = {t: 0 for t in TURLER}
    son_donem = {t: 0 for t in TURLER}
    tiklayan = yarida = acan = 0
    siparisler = set()
    for g in gonderimler:
        if not g.sent_at or g.sent_at < esik:
            continue
        if not g.gitti:
            yarida += 1
            continue
        son_donem[g.tur] = son_donem.get(g.tur, 0) + 1
        tiklayan += g.tikladi_at is not None
        acan += g.acildi
        if g.siparis:
            siparisler.add(g.siparis)
        if to_ist(g.sent_at).date() == bugun_gun:
            bugun[g.tur] = bugun.get(g.tur, 0) + 1
    return Ozet(bugun=bugun, son_donem=son_donem, tiklayan=tiklayan, yarida_kalan=yarida, siparis_veren=len(siparisler), acan=acan,
                reddedilen=sum(e.neden == ENGEL_HARD_BOUNCE for e in engeller),
                cikan=sum(e.neden in ENGEL_CIKISLAR for e in engeller))


def oku(posta_db: str | None = None, yorum_db: str | None = None, simdi: datetime | None = None,
        yonetici: bool = False) -> Veri:
    """İki kaynağı okur, birleştirir. Ulaşılamayan kaynak `hatalar`a yazılır, diğeri yine gösterilir.
    yonetici=True açıkça verilmedikçe dönen veride tam adres HİÇ bulunmaz (Komutan kararı 2026-11-27)."""
    simdi = simdi or datetime.now(timezone.utc)
    hatalar = []
    try:
        gonderimler, engeller, isler, duyurular = _kaynak_oku(posta_db or POSTA_DB_YOLU, _posta_oku, yonetici)
    except GelenYorumHata as e:
        hatalar.append(("Güllü Posta", str(e)))
        gonderimler, engeller, isler, duyurular = [], [], [], []
    try:
        gonderimler = gonderimler + _kaynak_oku(yorum_db or yorum_servis.DB_YOLU, _yorum_oku, yonetici)
    except GelenYorumHata as e:
        hatalar.append(("Güllü Yorum", str(e)))
    return Veri(
        ozet=_ozetle(gonderimler, engeller, simdi),
        gonderimler=tuple(_yeniden_eskiye(gonderimler, lambda g: g.sent_at)),
        engeller=tuple(_yeniden_eskiye(engeller, lambda e: e.created_at)),
        basarisiz_isler=tuple(_yeniden_eskiye(isler, lambda i: i.ran_at)[:SON_IS_SINIRI]),
        duyurular=tuple(_yeniden_eskiye(duyurular, lambda d: d.created_at)),
        hatalar=tuple(hatalar),
    )


def tur_tablosu(gonderimler, gun: date | None = None, simdi: datetime | None = None) -> TurTablosu:
    """Tür başına (gitti, açıldı, tıkladı): seçilen İstanbul günü + son OZET_GUN gün (özet kartlarıyla aynı eşik).
    Yalnız delivered=1. Zaten okunmuş satırlardan tek geçişte toplanır: ek sorgu yok, panel hiçbir yere yazmaz."""
    simdi = simdi or datetime.now(timezone.utc)
    bugun = to_ist(simdi).date()
    if gun is None or gun > bugun:
        gun = bugun
    esik = simdi - timedelta(days=OZET_GUN)
    sayac = {t: ([0, 0, 0], [0, 0, 0]) for t in TURLER}     # tür → (gün, dönem)
    for g in gonderimler:
        if not g.sent_at or not g.gitti:
            continue
        for hucre, icinde in zip(sayac.setdefault(g.tur, ([0, 0, 0], [0, 0, 0])),
                                 (to_ist(g.sent_at).date() == gun, g.sent_at >= esik)):
            if icinde:
                hucre[0] += 1
                hucre[1] += g.acildi
                hucre[2] += g.tikladi_at is not None
    satirlar = tuple(TurSatir(t, tuple(s[0]), tuple(s[1])) for t, s in sayac.items() if t in TURLER or any(s[0] + s[1]))
    toplam = TurSatir(None, *(tuple(sum(getattr(s, alan)[i] for s in satirlar) for i in range(3)) for alan in ("gun", "donem")))
    return TurTablosu(gun, bugun, satirlar, toplam)


def suz(gonderimler, tur: str | None = None, bas: date | None = None, bit: date | None = None) -> list[Gonderim]:
    """Tür ve tarih süzgeci; bas/bit İstanbul günü, ikisi de dahil. Tarih süzülürken tarihi okunamayan satır elenir."""
    def uyar(g: Gonderim) -> bool:
        if tur and g.tur != tur:
            return False
        if not (bas or bit):
            return True
        gun = to_ist(g.sent_at).date() if g.sent_at else None
        return gun is not None and (not bas or gun >= bas) and (not bit or gun <= bit)
    return [g for g in gonderimler if uyar(g)]
