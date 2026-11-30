"""Giden E-postalar — Güllü Posta + Güllü Yorum SQLite salt-okunur okuma testleri (canlı app/DB yok).

Çalıştırma (conftest canlı app'i yükler, o yüzden):
    DISABLE_JOBS=1 python -m pytest tests/test_giden_epostalar.py --noconftest -q
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from giden_epostalar_service import TURLER, oku, suz, tur_tablosu  # noqa: E402

SIMDI = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)   # İstanbul 18:00

# Güllü Posta 0.1.x: email_masked / first_clicked_at / click_count sütunları henüz yok
POSTA_SEMA = """
CREATE TABLE sends (id INTEGER PRIMARY KEY, email_hash TEXT, kind TEXT, ref TEXT, sent_at TEXT, delivered INTEGER);
CREATE TABLE suppressions (email_hash TEXT PRIMARY KEY, created_at TEXT, reason TEXT);
CREATE TABLE announcements (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT, models_json TEXT, preview_sent_at TEXT, sent_at TEXT);
CREATE TABLE job_runs (job TEXT, ran_at TEXT, ok INTEGER, detail TEXT);
"""
YORUM_SEMA = """
CREATE TABLE requests (
  order_id INTEGER PRIMARY KEY, order_name TEXT, email TEXT, customer_name TEXT,
  fulfilled_at TEXT, sent_at TEXT, delivered INTEGER, reminder_sent_at TEXT,
  incentive_amount INTEGER, refunded_at TEXT, first_viewed_at TEXT);
"""


def _olustur(yol, sema, eklemeler):
    conn = sqlite3.connect(yol)
    conn.executescript(sema)
    for sql, satirlar in eklemeler:
        conn.executemany(sql, satirlar)
    conn.commit()
    conn.close()
    return str(yol)


@pytest.fixture
def posta_db(tmp_path):
    return _olustur(tmp_path / "gullu_posta.sqlite3", POSTA_SEMA, [
        ("INSERT INTO sends (email_hash, kind, ref, sent_at, delivered) VALUES (?,?,?,?,?)", [
            ("h1", "hos-geldin", "", "2026-11-27T14:46:02Z", 1),       # bugün
            ("h2", "yeni-model", "7", "2026-11-26T22:30:00Z", 1),      # UTC dün, İstanbul bugün 01:30
            ("h3", "geri-cagirma", "2026-11", "2026-11-20T09:00:00Z", 0),  # yarıda kaldı
            ("h4", "hos-geldin", "", "2026-09-01T09:00:00Z", 1),       # 30 günden eski
        ]),
        ("INSERT INTO suppressions VALUES (?,?,?)", [
            ("h5", "2026-11-25T10:00:00Z", "hard_bounce"),
            ("h6", "2026-11-26T10:00:00Z", "unsubscribe_link"),
            ("h7", "2026-11-24T10:00:00Z", "baska-neden"),
            ("h8", "2026-11-23T10:00:00Z", "one_click"),
        ]),
        ("INSERT INTO announcements (created_at, status, models_json, preview_sent_at, sent_at) VALUES (?,?,?,?,?)", [
            ("2026-11-26T08:00:00Z", "draft", '[{"code": "0190", "title": "Taba Bot"}, "bozuk"]', "2026-11-26T08:05:00Z", None),
            ("2026-11-20T08:00:00Z", "sent", '[{"code": "0180", "title": "Eski"}]', None, "2026-11-20T09:00:00Z"),
            ("2026-11-27T08:00:00Z", "draft", "{bozuk", None, None),
        ]),
        ("INSERT INTO job_runs VALUES (?,?,?,?)", [
            ("send-welcome", "2026-11-27T14:46:00Z", 1, '{"due": 1, "sent": 1}'),
            ("send-welcome", "2026-11-26T14:46:00Z", 0, '{"due": 2, "failed": 2, "error": "ayse.yilmaz@gmail.com reddedildi"}'),
            ("send-welcome (deneme)", "2026-11-25T14:46:00Z", 0, "düz metin"),
        ]),
    ])


@pytest.fixture
def yorum_db(tmp_path):
    return _olustur(tmp_path / "gullu_yorum.sqlite3", YORUM_SEMA, [
        ("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            # istek gitti, hatırlatmadan ÖNCE baktı → tıklama isteğe yazılır
            (1, "#1372", "ayse.yilmaz@gmail.com", "Ayşe Y.", None, "2026-11-20T10:00:00Z", 1, "2026-11-23T10:00:00Z", 0, None, "2026-11-20T11:00:00Z"),
            # hatırlatmadan SONRA baktı → tıklama hatırlatmaya yazılır
            (2, "#1373", "mehmet@x.com", "Mehmet K.", None, "2026-11-21T10:00:00Z", 1, "2026-11-24T10:00:00Z", 0, None, "2026-11-24T12:00:00Z"),
            # yarıda kaldı
            (3, "#1374", "z@y.com", "Zeynep A.", None, "2026-11-27T09:00:00Z", 0, None, 0, None, None),
        ]),
    ])


def test_iki_kaynak_birlesir_ve_ozet(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    assert veri.hatalar == ()
    assert [g.sent_at for g in veri.gonderimler] == sorted((g.sent_at for g in veri.gonderimler), reverse=True)
    assert len(veri.gonderimler) == 4 + 5                      # 4 posta + 3 istek + 2 hatırlatma
    o = veri.ozet
    assert list(o.son_donem) == list(TURLER)                   # 7 tür, sabit sıra
    assert o.son_donem == {"hos-geldin": 1, "geri-cagirma": 0, "yeni-model": 1, "sepet-hatirlatma": 0, "uye-hatirlatma": 0, "yorum-istegi": 2, "yorum-hatirlatma": 2}
    assert o.bugun == {"hos-geldin": 1, "geri-cagirma": 0, "yeni-model": 1, "sepet-hatirlatma": 0, "uye-hatirlatma": 0, "yorum-istegi": 0, "yorum-hatirlatma": 0}
    assert o.bugun_toplam == 2 and o.son_donem_toplam == 6     # yarıda kalan ve 30 günden eski sayılmaz
    assert o.yarida_kalan == 2
    assert o.tiklayan == 2 and o.tiklama_yuzde == 33           # aynı bakış iki satıra yazılmaz
    assert o.reddedilen == 1 and o.cikan == 2                  # unsubscribe_link + one_click birlikte


def test_yorum_satirlari_maskeli_ve_tiklama_tek_satirda(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    yorum = {(g.basvuru, g.tur): g for g in veri.gonderimler if g.tur.startswith("yorum-")}
    assert yorum[("#1372", "yorum-istegi")].kime == "ay***@gmail.com"
    assert yorum[("#1372", "yorum-istegi")].tikladi_at and not yorum[("#1372", "yorum-hatirlatma")].tikladi_at
    assert yorum[("#1373", "yorum-hatirlatma")].tikladi_at and not yorum[("#1373", "yorum-istegi")].tikladi_at
    assert not yorum[("#1374", "yorum-istegi")].gitti
    assert all("@" not in g.kime or "***" in g.kime for g in veri.gonderimler)


def test_eski_semada_posta_sutunlari_yokken_calisir(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    posta = [g for g in veri.gonderimler if not g.tur.startswith("yorum-")]
    assert all(g.kime == "" and g.tikladi_at is None and g.tiklama == 0 for g in posta)


def test_yeni_sutunlar_gelince_okunur(posta_db, yorum_db):
    conn = sqlite3.connect(posta_db)
    for sutun in ("email_masked TEXT", "first_clicked_at TEXT", "click_count INTEGER"):
        conn.execute(f"ALTER TABLE sends ADD COLUMN {sutun}")
    conn.execute("UPDATE sends SET email_masked = 'ze***@gmail.com', first_clicked_at = '2026-11-27T14:50:00Z', click_count = 3 WHERE email_hash = 'h1'")
    conn.commit()
    conn.close()
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    g = veri.gonderimler[0]
    assert (g.tur, g.kime, g.tiklama) == ("hos-geldin", "ze***@gmail.com", 3) and g.tikladi_at
    assert veri.ozet.tiklayan == 3


TAM_POSTA, TAM_YORUM = "zeynep.kaya@gmail.com", "ayse.yilmaz@gmail.com"


def _sutun_ekle(posta_db, sutunlar, guncelleme):
    conn = sqlite3.connect(posta_db)
    for sutun in sutunlar:
        conn.execute(f"ALTER TABLE sends ADD COLUMN {sutun} TEXT")
    conn.execute(f"UPDATE sends SET {guncelleme} WHERE email_hash = 'h1'")
    conn.commit()
    conn.close()


def test_yonetici_tam_adresi_gorur_digerleri_maskeli(posta_db, yorum_db):
    _sutun_ekle(posta_db, ("email", "email_masked"), f"email = '{TAM_POSTA}', email_masked = 'ze***@gmail.com'")
    # varsayılan (bayrak verilmedi) ve yonetici=False: tam adres dönen verinin HİÇBİR yerinde yok
    for veri in (oku(posta_db, yorum_db, simdi=SIMDI), oku(posta_db, yorum_db, simdi=SIMDI, yonetici=False)):
        assert TAM_POSTA not in repr(veri) and TAM_YORUM not in repr(veri) and "mehmet@x.com" not in repr(veri)
        assert veri.gonderimler[0].kime == "ze***@gmail.com"
    yon = oku(posta_db, yorum_db, simdi=SIMDI, yonetici=True)
    assert yon.gonderimler[0].kime == TAM_POSTA                                     # Güllü Posta: sends.email
    yorum = {(g.basvuru, g.tur): g.kime for g in yon.gonderimler if g.tur.startswith("yorum-")}
    assert yorum[("#1372", "yorum-istegi")] == TAM_YORUM == yorum[("#1372", "yorum-hatirlatma")]   # Güllü Yorum: requests.email
    # email'i boş olan satır yöneticide de boş/maskeli kalır; iş ayrıntısı yöneticiye de maskeli
    assert all(g.kime == "" for g in yon.gonderimler[1:] if not g.tur.startswith("yorum-"))
    assert yon.basarisiz_isler[0].ayrinti.endswith("ay***@gmail.com reddedildi")
    assert yon.ozet == oku(posta_db, yorum_db, simdi=SIMDI).ozet                    # sayılar bayraktan etkilenmez


def test_email_sutunu_yokken_yoneticide_de_maskeli(posta_db, yorum_db):
    _sutun_ekle(posta_db, ("email_masked",), "email_masked = 'ze***@gmail.com'")
    yon = oku(posta_db, yorum_db, simdi=SIMDI, yonetici=True)
    assert yon.gonderimler[0].kime == "ze***@gmail.com"


def test_yalniz_email_sutunu_varsa_yonetici_olmayana_maskelenir(posta_db, yorum_db):
    _sutun_ekle(posta_db, ("email",), f"email = '{TAM_POSTA}'")                     # email_masked sütunu yok
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    assert veri.gonderimler[0].kime == "ze***@gmail.com" and TAM_POSTA not in repr(veri)


def test_sablon_yonetici_tam_digeri_maskeli(posta_db, yorum_db):
    """Yönetici olmayan yanıtının HTML'inde tam adres dizgisi hiç geçmez; yöneticide geçer."""
    flask = pytest.importorskip("flask")
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
    from time_utils import fmt_ist

    _sutun_ekle(posta_db, ("email", "email_masked"), f"email = '{TAM_POSTA}', email_masked = 'ze***@gmail.com'")
    app = flask.Flask(__name__)
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
    app.jinja_env.filters['ist'] = fmt_ist
    app.add_url_rule('/', endpoint='home.home', view_func=lambda: 'home')
    app.add_url_rule('/giden-epostalar', endpoint='giden_epostalar_bp.giden_epostalar_page', view_func=lambda: '')

    def bas(yonetici):
        veri = oku(posta_db, yorum_db, simdi=SIMDI, yonetici=yonetici)
        with app.test_request_context('/giden-epostalar'):
            return flask.render_template(
                'giden_epostalar.html', veri=veri, ozet=veri.ozet, satirlar=list(veri.gonderimler), turler=TURLER,
                tablo=tur_tablosu(veri.gonderimler, simdi=SIMDI),
                tur=None, bas=None, bit=None, hatali_kaynaklar=[], satir_toplam=len(veri.gonderimler),
                sayfa=1, sayfa_toplam=1)

    html = bas(False)
    assert TAM_POSTA not in html and TAM_YORUM not in html and "mehmet@x.com" not in html
    assert "ze***@gmail.com" in html and "ay***@gmail.com" in html
    html = bas(True)
    assert TAM_POSTA in html and TAM_YORUM in html


def test_sorunlar_ve_duyurular(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    assert [(e.neden, e.neden_etiketi) for e in veri.engeller] == [
        ("unsubscribe_link", "Abonelikten çıktı (sayfadan)"), ("hard_bounce", "Adres reddetti"),
        ("baska-neden", "baska-neden"), ("one_click", "Abonelikten çıktı (tek tık)")]
    assert [(i.job, i.deneme) for i in veri.basarisiz_isler] == [("send-welcome", False), ("send-welcome (deneme)", True)]
    assert veri.basarisiz_isler[0].ayrinti == "due 2 · failed 2 · error ay***@gmail.com reddedildi"   # adres maskelenir
    assert veri.basarisiz_isler[1].ayrinti == "düz metin"
    assert [d.modeller for d in veri.duyurular] == [(), (("0190", "Taba Bot"),)]     # yalnız taslaklar, yeniden eskiye
    assert veri.duyurular[1].onizleme_at and not veri.duyurular[0].onizleme_at


def test_suzgec(posta_db, yorum_db):
    g = oku(posta_db, yorum_db, simdi=SIMDI).gonderimler
    assert {x.tur for x in suz(g, tur="hos-geldin")} == {"hos-geldin"} and len(suz(g, tur="hos-geldin")) == 2
    bugun = suz(g, bas=date(2026, 11, 27), bit=date(2026, 11, 27))                  # İstanbul günü
    assert sorted(x.tur for x in bugun) == ["hos-geldin", "yeni-model", "yorum-istegi"]
    assert len(suz(g, bit=date(2026, 9, 30))) == 1 and len(suz(g)) == len(g)


def test_kaynak_yoksa_digeri_gosterilir_ve_cokmez(posta_db, yorum_db, tmp_path):
    yok = str(tmp_path / "yok.sqlite3")
    veri = oku(yok, yorum_db, simdi=SIMDI)
    assert [k for k, _ in veri.hatalar] == ["Güllü Posta"]
    assert len(veri.gonderimler) == 5 and veri.engeller == () and veri.duyurular == ()
    veri = oku(posta_db, yok, simdi=SIMDI)
    assert [k for k, _ in veri.hatalar] == ["Güllü Yorum"] and len(veri.gonderimler) == 4
    veri = oku(yok, yok, simdi=SIMDI)
    assert len(veri.hatalar) == 2 and veri.gonderimler == () and veri.ozet.son_donem_toplam == 0
    assert not Path(yok).exists()                                                   # mode=ro: dosya yaratılmaz


def test_tablo_yoksa_ve_bozuk_degerde_cokmez(tmp_path, yorum_db):
    bos = _olustur(tmp_path / "bos.sqlite3", "CREATE TABLE baska (x TEXT);", [])
    veri = oku(bos, yorum_db, simdi=SIMDI)
    assert veri.hatalar == () and len(veri.gonderimler) == 5
    bozuk = _olustur(tmp_path / "bozuk.sqlite3", POSTA_SEMA, [
        ("INSERT INTO sends (kind, ref, sent_at, delivered) VALUES (?,?,?,?)", [(None, None, "tarih değil", "x"), ("yepyeni-tur", 5, "2026-11-27T10:00:00Z", 1)]),
        ("INSERT INTO job_runs VALUES (?,?,?,?)", [(None, None, 0, None)]),
    ])
    veri = oku(bozuk, yorum_db, simdi=SIMDI)
    assert veri.hatalar == () and veri.ozet.son_donem["yepyeni-tur"] == 1
    assert veri.gonderimler[-1].sent_at is None                                     # tarihi okunamayan en sonda
    assert next(g for g in veri.gonderimler if g.tur == "yepyeni-tur").tur_etiketi == "yepyeni-tur"


def test_salt_okunur_dosyalar_degismez(posta_db, yorum_db):
    onceki = Path(posta_db).read_bytes(), Path(yorum_db).read_bytes()
    oku(posta_db, yorum_db, simdi=SIMDI)
    assert (Path(posta_db).read_bytes(), Path(yorum_db).read_bytes()) == onceki
    assert not Path(posta_db + "-wal").exists() and not Path(yorum_db + "-wal").exists()


def test_sablon_derlenir_ve_adres_sizmaz(posta_db, yorum_db):
    """Şablon gerçek veriyle ve iki kaynak da yokken hatasız basılır; açık adres HTML'e çıkmaz."""
    flask = pytest.importorskip("flask")
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
    from time_utils import fmt_ist

    app = flask.Flask(__name__)
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
    app.jinja_env.filters['ist'] = fmt_ist
    app.add_url_rule('/', endpoint='home.home', view_func=lambda: 'home')
    app.add_url_rule('/giden-epostalar', endpoint='giden_epostalar_bp.giden_epostalar_page', view_func=lambda: '')
    for veri in (oku(posta_db, yorum_db, simdi=SIMDI), oku("yok-1", "yok-2", simdi=SIMDI)):
        with app.test_request_context('/giden-epostalar'):
            html = flask.render_template(
                'giden_epostalar.html', veri=veri, ozet=veri.ozet, satirlar=list(veri.gonderimler), turler=TURLER,
                tablo=tur_tablosu(veri.gonderimler, simdi=SIMDI),
                tur='hos-geldin', bas=date(2026, 11, 1), bit=None, hatali_kaynaklar=[k for k, _ in veri.hatalar],
                satir_toplam=len(veri.gonderimler), sayfa=2, sayfa_toplam=3)
        assert "Giden E-postalar" in html and "ayse.yilmaz@gmail.com" not in html and "mehmet@x.com" not in html
        assert "sayfa=3" in html and "tur=hos-geldin" in html and "bas=2026-11-01" in html


# ---------------------------------------------------------------- 0.3.0: Neye tıkladı + Sipariş
def _v030(posta_db, clicks=True):
    conn = sqlite3.connect(posta_db)
    for sutun in ("order_name TEXT", "ordered_at TEXT"):
        conn.execute(f"ALTER TABLE sends ADD COLUMN {sutun}")
    conn.execute("UPDATE sends SET order_name = '#1502', ordered_at = '2026-11-27T20:30:00Z' WHERE email_hash IN ('h1', 'h2')")
    conn.execute("UPDATE sends SET order_name = '#1400', ordered_at = '2026-09-02T09:00:00Z' WHERE email_hash = 'h4'")
    if clicks:
        conn.execute("CREATE TABLE clicks (id INTEGER PRIMARY KEY, send_id INTEGER, clicked_at TEXT, url TEXT)")
        conn.executemany("INSERT INTO clicks (send_id, clicked_at, url) VALUES (?,?,?)", [
            (1, "2026-11-27T14:52:00Z", "https://www.gullushoes.com/collections/botlar"),
            (1, "2026-11-27T14:50:00Z", "https://www.gullushoes.com/products/779-gullu-shoes-bot"),
            (1, "2026-11-27T14:53:00Z", "https://www.gullushoes.com/products/779-gullu-shoes-bot"),   # yinelenen
            (1, "2026-11-27T14:54:00Z", "https://gullushoes.com/"),
            (1, "2026-11-27T14:55:00Z", "https://www.gullushoes.com/pages/iletisim"),
            (1, "2026-11-27T14:56:00Z", "https://www.gullushoes.com/cart"),
            (2, "2026-11-27T01:00:00Z", "http://www.gullushoes.com/products/a"),             # https değil
            (2, "2026-11-27T01:01:00Z", "https://kotu.example/gullushoes.com"),             # başka alan adı
            (2, "2026-11-27T01:02:00Z", "https://gullushoes.com@kotu.example/x"),           # kullanıcı adı hilesi
            (3, "2026-11-20T10:00:00Z", "javascript:alert(1)"),
            (3, "2026-11-20T10:01:00Z", "https://kotu.example\\@gullushoes.com/x"),         # ters bölü hilesi
            (3, "2026-11-20T10:02:00Z", ""),
            (999, "2026-11-20T10:00:00Z", "https://www.gullushoes.com/"),                   # sahipsiz
        ])
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- 0.4.0: açılma + günlük kayıt
def _acilma(posta_db, yorum_db):
    conn = sqlite3.connect(posta_db)
    for sutun in ("first_opened_at TEXT", "open_count INTEGER DEFAULT 0", "first_clicked_at TEXT"):
        conn.execute(f"ALTER TABLE sends ADD COLUMN {sutun}")
    conn.execute("UPDATE sends SET first_opened_at = '2026-11-27T14:48:00Z', open_count = 2 WHERE email_hash = 'h1'")
    conn.execute("UPDATE sends SET first_clicked_at = '2026-11-27T02:00:00Z' WHERE email_hash = 'h2'")   # açılış damgası yok, tıklama var
    conn.execute("UPDATE sends SET first_opened_at = '2026-11-20T09:30:00Z' WHERE email_hash = 'h3'")    # yarıda kaldı: sayılmaz
    conn.commit()
    conn.close()
    conn = sqlite3.connect(yorum_db)
    for sutun in ("opened_at TEXT", "reminder_opened_at TEXT"):
        conn.execute(f"ALTER TABLE requests ADD COLUMN {sutun}")
    conn.execute("UPDATE requests SET reminder_opened_at = '2026-11-23T11:00:00Z' WHERE order_id = 1")
    conn.commit()
    conn.close()


def test_acilma_sutunlari_yokken_eskisi_gibi(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    assert veri.hatalar == () and all(g.acildi_at is None and g.acilma == 0 for g in veri.gonderimler)
    assert veri.ozet.acan == veri.ozet.tiklayan == 2           # yalnız tıklayanlar açmış sayılır


def test_acildi_damga_ya_da_tiklama(posta_db, yorum_db):
    _acilma(posta_db, yorum_db)
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    posta = {g.tur: g for g in veri.gonderimler if g.sent_at.month == 11 and not g.tur.startswith("yorum-")}
    assert posta["hos-geldin"].acildi and posta["hos-geldin"].acilma == 2 and not posta["hos-geldin"].tikladi_at
    assert posta["yeni-model"].acildi and posta["yeni-model"].acildi_at is None        # tıklayan açmıştır
    yorum = {(g.basvuru, g.tur): g for g in veri.gonderimler if g.tur.startswith("yorum-")}
    assert yorum[("#1372", "yorum-hatirlatma")].acildi_at and not yorum[("#1372", "yorum-hatirlatma")].tikladi_at
    assert yorum[("#1372", "yorum-istegi")].acildi and yorum[("#1372", "yorum-istegi")].acildi_at is None
    assert not yorum[("#1374", "yorum-istegi")].acildi
    # son 30 gün, ulaşan 6: hos-geldin, yeni-model, #1372 istek + hatırlatma, #1373 hatırlatma
    assert veri.ozet.acan == 5 and veri.ozet.acma_yuzde == 83 and veri.ozet.tiklayan == 3


def test_tur_tablosu(posta_db, yorum_db):
    from giden_epostalar_service import Gonderim
    g = oku(posta_db, yorum_db, simdi=SIMDI).gonderimler
    t = tur_tablosu(g, simdi=SIMDI)                            # açılma sütunları yok: yalnız tıklayan açmış sayılır
    assert t.toplam.gun == (2, 0, 0) and t.toplam.donem == (6, 2, 2)
    _acilma(posta_db, yorum_db)
    g = oku(posta_db, yorum_db, simdi=SIMDI).gonderimler
    t = tur_tablosu(g, simdi=SIMDI)
    assert [s.tur for s in t.satirlar] == list(TURLER) and t.gun == t.bugun == date(2026, 11, 27)
    assert t.gun_basligi == "Bugün" and t.sonraki is None and t.onceki == date(2026, 11, 26)
    satir = {s.tur: s for s in t.satirlar}
    # UTC dün 22:30 → İstanbul bugün; yarıda kalan istek ve delivered=0 sayılmaz
    assert satir["hos-geldin"].gun == (1, 1, 0) and satir["yeni-model"].gun == (1, 1, 1)
    assert satir["yorum-istegi"].gun == (0, 0, 0) and satir["geri-cagirma"].donem == (0, 0, 0)
    assert satir["hos-geldin"].donem == (1, 1, 0)              # 30 günden eski (1 Eylül) dönemde yok
    assert satir["yorum-istegi"].donem == (2, 1, 1) and satir["yorum-hatirlatma"].donem == (2, 2, 1)
    assert t.toplam.tur is None and t.toplam.gun == (2, 2, 1) and t.toplam.donem == (6, 5, 3)
    assert t.toplam.donem[0] == oku(posta_db, yorum_db, simdi=SIMDI).ozet.son_donem_toplam   # özet kartıyla aynı
    eski = tur_tablosu(g, gun=date(2026, 11, 24), simdi=SIMDI)
    assert eski.gun_basligi == "24 Kasım 2026" and eski.sonraki == date(2026, 11, 25)
    assert eski.toplam.gun == (1, 1, 1) and eski.toplam.donem == (6, 5, 3)                    # dönem seçilen günden bağımsız
    assert tur_tablosu(g, gun=date(2026, 9, 1), simdi=SIMDI).toplam.gun == (1, 0, 0)          # 30 günden eski gün de seçilir
    for gun in (None, date(2026, 11, 28), date(2030, 1, 1)):   # geçersiz (rota None verir) ve gelecek → bugün
        assert tur_tablosu(g, gun=gun, simdi=SIMDI).gun == date(2026, 11, 27)
    bos = tur_tablosu((), simdi=SIMDI)
    assert len(bos.satirlar) == 7 and bos.toplam.gun == bos.toplam.donem == (0, 0, 0)
    bilinmeyen = tur_tablosu([Gonderim(SIMDI, "yepyeni-tur", "", "", True, None)], simdi=SIMDI)
    assert bilinmeyen.satirlar[-1].tur == "yepyeni-tur" and bilinmeyen.toplam.gun == (1, 0, 0)


def test_sablon_tur_tablosu(posta_db, yorum_db):
    flask = pytest.importorskip("flask")
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
    from time_utils import fmt_ist

    app = flask.Flask(__name__)
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
    app.jinja_env.filters['ist'] = fmt_ist
    app.add_url_rule('/', endpoint='home.home', view_func=lambda: 'home')
    app.add_url_rule('/giden-epostalar', endpoint='giden_epostalar_bp.giden_epostalar_page', view_func=lambda: '')

    def bas(veri, gun=None, tur=None):
        with app.test_request_context('/giden-epostalar'):
            return flask.render_template(
                'giden_epostalar.html', veri=veri, ozet=veri.ozet, satirlar=list(veri.gonderimler),
                tablo=tur_tablosu(veri.gonderimler, gun=gun, simdi=SIMDI), tur=tur, bas=None, bit=None, turler=TURLER,
                hatali_kaynaklar=[k for k, _ in veri.hatalar], satir_toplam=len(veri.gonderimler), sayfa=1, sayfa_toplam=1)

    for veri in (oku(posta_db, yorum_db, simdi=SIMDI), oku("yok-1", "yok-2", simdi=SIMDI)):   # açılma sütunları yok / kaynak yok
        html = bas(veri)
        assert "Tür Bazında Gönderim" in html and ">Toplam<" in html and "Son 30 gün" in html and "yaklaşık" in html
        assert 'id="gunluk"' not in html and "#gunluk" not in html and "Günlük Kayıt" not in html and "Daha eski" not in html
        assert "gun=2026-11-26" in html and "gun=2026-11-28" not in html and "disabled" in html   # bugünden ileri yok
    _acilma(posta_db, yorum_db)
    html = bas(oku(posta_db, yorum_db, simdi=SIMDI), gun=date(2026, 11, 24), tur='hos-geldin')
    assert "24 Kasım 2026" in html and "gun=2026-11-23" in html and "gun=2026-11-25" in html and ">Bugün</a>" in html
    assert 'value="2026-11-24"' in html and 'max="2026-11-27"' in html and "tur=hos-geldin" in html
    assert 'name="tur" value="hos-geldin"' in html and 'name="gun" value="2026-11-24"' in html   # süzgeçler birbirini korur
    assert "2 kez" in html and " / " not in html.split('id="tur-bazinda"')[1].split("</table>")[0]   # hücrede tek sayı


def test_neye_tikladi_ve_siparis(posta_db, yorum_db):
    _v030(posta_db)
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    g = {x.tur: x for x in veri.gonderimler if x.sent_at.month == 11 and not x.tur.startswith("yorum-")}
    h1 = g["hos-geldin"]
    assert [(t.ad, bool(t.url)) for t in h1.tiklananlar] == [
        ("779-gullu-shoes-bot", True), ("Koleksiyon: botlar", True), ("Ana sayfa", True)]     # ilk tıklanan önce, farklı, en çok 3
    assert h1.tiklanan_fazla == 2
    assert (h1.siparis, h1.siparis_at) == ("#1502", datetime(2026, 11, 27, 20, 30, tzinfo=timezone.utc))
    assert len(g["yeni-model"].tiklananlar) == 3 and len(g["geri-cagirma"].tiklananlar) == 2
    assert all(t.url == "" for tur in ("yeni-model", "geri-cagirma") for t in g[tur].tiklananlar)   # güvensizler düz metin
    assert veri.ozet.siparis_veren == 1                # aynı sipariş iki e-postada bir sayılır; 30 günden eski sayılmaz
    assert all(not x.tiklananlar and not x.siparis for x in veri.gonderimler if x.tur.startswith("yorum-"))


def test_clicks_tablosu_ve_siparis_sutunlari_yokken_calisir(posta_db, yorum_db):
    veri = oku(posta_db, yorum_db, simdi=SIMDI)                                               # eski şema
    assert veri.hatalar == () and veri.ozet.siparis_veren == 0
    assert all(not g.tiklananlar and not g.tiklanan_fazla and not g.siparis and g.siparis_at is None for g in veri.gonderimler)
    _v030(posta_db, clicks=False)                                                             # sütun var, tablo yok
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    assert veri.hatalar == () and veri.gonderimler[0].siparis == "#1502" and not veri.gonderimler[0].tiklananlar


def test_tiklamalar_tek_sorguda(posta_db):
    from giden_epostalar_service import _posta_oku
    _v030(posta_db)
    conn = sqlite3.connect(posta_db)
    conn.row_factory = sqlite3.Row
    sorgular = []
    conn.set_trace_callback(sorgular.append)
    _posta_oku(conn)
    conn.close()
    assert sum("FROM clicks" in s for s in sorgular) == 1 and sum("FROM sends" in s for s in sorgular) == 1


def test_sablon_baglanti_yalniz_magaza_alani(posta_db, yorum_db):
    import re
    flask = pytest.importorskip("flask")
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
    from time_utils import fmt_ist

    _v030(posta_db)
    app = flask.Flask(__name__)
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
    app.jinja_env.filters['ist'] = fmt_ist
    app.add_url_rule('/', endpoint='home.home', view_func=lambda: 'home')
    app.add_url_rule('/giden-epostalar', endpoint='giden_epostalar_bp.giden_epostalar_page', view_func=lambda: '')
    veri = oku(posta_db, yorum_db, simdi=SIMDI)
    with app.test_request_context('/giden-epostalar'):
        html = flask.render_template(
            'giden_epostalar.html', veri=veri, ozet=veri.ozet, satirlar=list(veri.gonderimler), turler=TURLER,
            tablo=tur_tablosu(veri.gonderimler, simdi=SIMDI),
            tur=None, bas=None, bit=None, hatali_kaynaklar=[], satir_toplam=len(veri.gonderimler), sayfa=1, sayfa_toplam=1)
    hedefler = [h for h in re.findall(r'href="([^"]+)"', html) if not h.startswith("/")]
    assert len(hedefler) == 3 and all(h.startswith(("https://www.gullushoes.com/", "https://gullushoes.com/")) for h in hedefler)
    assert "Koleksiyon: botlar" in html and "+2" in html and "#1502" in html
    assert fmt_ist(datetime(2026, 11, 27, 20, 30, tzinfo=timezone.utc)) in html
    assert "e-postadan sonraki 7 günde" in html and "E-postadan sonra sipariş veren" in html
    assert "kotu.example" in html and "javascript:alert(1)" in html                           # düz metin olarak görünür
