from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
# create_engine gerekli değil, db instance'ı kullanılıyor
from sqlalchemy import Column, String, DateTime, ForeignKey, Integer, Float, Boolean, Text, Index, UniqueConstraint
# declarative_base gerekli değil, db.Model kullanılıyor
from datetime import datetime
import uuid
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy import Column, Integer, String
from sqlalchemy.ext.declarative import declarative_base
from datetime import date
from sqlalchemy.dialects.postgresql import JSONB # Eğer PostgreSQL kullanıyorsan bu daha verimli
from sqlalchemy import JSON
from flask_login import UserMixin
from sqlalchemy import func
# models.py (EN ÜSTE ek importlar)
from enum import Enum
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.ext.hybrid import hybrid_property
import enum


db = SQLAlchemy()


# ════════════════════════════════════════════════════════════════════
# BARKOD ALIAS SİSTEMİ
# ════════════════════════════════════════════════════════════════════
class BarcodeAlias(db.Model):
    """
    Barkod alias (takma ad) sistemi.
    Birden fazla barkod aynı ürünü gösterebilir.
    
    Örnek:
    alias_barcode='ABC123' -> main_barcode='XYZ789'
    alias_barcode='DEF456' -> main_barcode='XYZ789'
    
    Tüm barkod işlemleri ana barkod üzerinden yapılır.
    """
    __tablename__ = 'barcode_aliases'
    
    alias_barcode = db.Column(db.String(100), primary_key=True)  # Alternatif barkod
    main_barcode = db.Column(db.String(100), nullable=False, index=True)  # Ana (gerçek) barkod
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_by = db.Column(db.String(100))  # Hangi kullanıcı ekledi
    note = db.Column(db.String(255))  # Açıklama (opsiyonel)
    
    def __repr__(self):
        return f"<BarcodeAlias {self.alias_barcode} -> {self.main_barcode}>"


# Bu Enum'ı ve Odeme modelini Kasa modelinden ÖNCE ekle
class KasaDurum(enum.Enum):
    ODENMEDI = 'ödenmedi'
    KISMI_ODENDI = 'kısmi ödendi'
    TAMAMLANDI = 'tamamlandı'

class Odeme(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    kasa_id = db.Column(db.Integer, db.ForeignKey('kasa.id'), nullable=False)
    tutar = db.Column(db.Numeric(10, 2), nullable=False)
    odeme_tarihi = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    def __repr__(self):
        return f'<Odeme {self.id} - {self.tutar}>'


# models.py içine ekle
class UretimSecimPreset(db.Model):
    __tablename__ = "uretim_secim_preset"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    payload_json = db.Column(db.Text, nullable=False)  # [{"model":"X","colors":["Siyah","Kırmızı"]}, ...]
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class DailySales(db.Model):
    __tablename__ = "daily_sales"

    id = db.Column(db.Integer, primary_key=True)
    barcode = db.Column(db.String(64), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    qty = db.Column(db.Integer, nullable=False, default=0)

    __table_args__ = (
        db.UniqueConstraint("barcode", "date", name="uq_daily_sales_barcodedate"),
    )


class DailySalesStatus(db.Model):
    __tablename__ = "daily_sales_status"

    id = db.Column(db.Integer, primary_key=True)
    last_run_start = db.Column(db.DateTime(timezone=True))
    last_run_end = db.Column(db.DateTime(timezone=True))
    processed_days = db.Column(db.Integer, nullable=False, default=0)
    total_days = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(16), nullable=False, default="idle")  # idle/running/done/error
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())


# ---- Forecast cache (öneri ön-hesap tablosu) ----
class ForecastCache(db.Model):
    __tablename__ = "forecast_cache"

    barcode     = db.Column(db.String(64), primary_key=True)
    days        = db.Column(db.Integer,     primary_key=True)  # 7 / 14 / 30 vb.
    avg_base    = db.Column(db.Float,       nullable=False)
    avg_prophet = db.Column(db.Float)       # NULL olabilir
    avg_ai_used = db.Column(db.Float)       # clip sonrası; NULL olabilir
    avg_final   = db.Column(db.Float,       nullable=False)
    updated_at  = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        db.Index("ix_fcache_barcode", "barcode"),
        db.Index("ix_fcache_days", "days"),
    )


# ---- Kirli barkod kuyruğu (opsiyonel) ----
class ForecastDirty(db.Model):
    __tablename__ = "forecast_dirty"

    barcode    = db.Column(db.String(64), primary_key=True)
    reason     = db.Column(db.String(32), nullable=False, default="event")  # event/rebuild
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())



# --- Varsayılan seçimler (tek kayıt yeter)
class UretimOneriDefaults(db.Model):
    __tablename__ = "uretim_oneri_defaults"
    id = db.Column(db.Integer, primary_key=True)
    models_json = db.Column(db.Text, nullable=False, default="[]")       # ["gll012","gll088",...]
    days = db.Column(db.Integer, nullable=False, default=7)
    min_cover_days = db.Column(db.Float, nullable=False, default=14.0)
    safety_factor = db.Column(db.Float, nullable=False, default=0.10)
    only_positive = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, server_default=func.now(), onupdate=func.now())

# --- Haftalık üretim planı kaydı (snapshot)
class UretimPlan(db.Model):
    __tablename__ = "uretim_plan"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)                    # örn: "Haftalık Plan 2025-09-24"
    models_json = db.Column(db.Text, nullable=False)                      # ["gll012","gll088"]
    params_json = db.Column(db.Text, nullable=False)                      # {"days":7,"min_cover_days":14,...}
    snapshot_json = db.Column(db.Text, nullable=False)                    # API çıktısı (groups vb.)
    total_suggest = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(24), nullable=False, default="calisacak")# calisacak|tamamlandi|iptal
    created_at = db.Column(db.DateTime, server_default=func.now(), nullable=False)



class UretimOneriWatch(db.Model):
    __tablename__ = "uretim_oneri_watchlist"
    id = db.Column(db.Integer, primary_key=True)
    product_barcode = db.Column(db.String(64), unique=True, index=True, nullable=False)
    product_main_id = db.Column(db.String, index=True)     # grup için
    note = db.Column(db.String(255))
    min_cover_days = db.Column(db.Integer, default=10)
    safety_factor = db.Column(db.Float, default=0.20)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())


class CentralStock(db.Model):
    __tablename__ = "central_stock"

    barcode = db.Column(db.String, primary_key=True)   # Ürün barkodu
    qty = db.Column(db.Integer, nullable=False, default=0)  # Merkezdeki toplam adet
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class StockListingPolicy(db.Model):
    """Barkod bazlı ekstra listeleme tamponu — iptal-eğilimli (çok satan + son-adet
    yarışında iptal edilen) ürünleri korumak için.

    Pazaryerine gönderilen adet ``max(0, stok - rezerv - (global_tampon + extra_buffer))``
    olur. ``extra_buffer=2`` bir SKU için son 2 adedi ilana açmaz → aynı senkron
    penceresinde iki müşteri son adedi kapıp birinin iptal edilmesini engeller.

    ``auto=True`` kayıtlar iptal geçmişinden otomatik türetilir ve ürün artık
    iptal-eğilimli değilse ``refresh_policies`` tarafından temizlenir. ``auto=False``
    kayıtlar operatörün elle koyduğu kalıcı override'lardır, otomatik silinmez.
    """
    __tablename__ = "stock_listing_policy"

    barcode = db.Column(db.String, primary_key=True)
    extra_buffer = db.Column(db.Integer, nullable=False, default=0)
    cancel_count = db.Column(db.Integer, nullable=False, default=0)  # policy'yi doğuran iptal sayısı
    reason = db.Column(db.String(200))
    auto = db.Column(db.Boolean, nullable=False, default=True)       # otomatik mi, elle mi
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<StockListingPolicy {self.barcode} +{self.extra_buffer} auto={self.auto}>"


class StokTeyit(db.Model):
    """Tek adet (central_stock.qty == 1) raf teyidi — /tek-adet-teyit sayfası.

    Kayıtta 1 görünen ama rafta olmayan ürün satılıp "tedarik edilemedi" oluyordu.
    qty == 1 olan barkod, biri rafa bakıp "Var" diyene kadar platformlara 0 gider.
    Teyit geçerli ⇔ qty == 1 VE teyit_at >= central_stock.updated_at (stok değişince
    teyit kendiliğinden düşer). Kural: stock_sync/tek_adet_teyit.py. Tablo additive:
    scripts/create_stok_teyit_table.py.
    """
    __tablename__ = "stok_teyit"

    barcode = db.Column(db.String, primary_key=True)
    teyit_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # naive UTC
    teyit_by = db.Column(db.String(150))  # teyit eden kullanıcı adı

    def __repr__(self):
        return f"<StokTeyit {self.barcode} {self.teyit_at}>"


### --- STOK HAREKET DEFTERİ (LEDGER) ---
# Append-only fiziksel stok hareketleri. Her giriş/çıkış (mal kabul, paketleme,
# kargo, iptal iadesi, manuel düzeltme) buraya bir satır olarak yazılır.
# Amaç: stok mutasyonunu tek merkezden, bildirimsel ve idempotent yönetmek —
# "her statü-geçişinde elle stok düş" deseninin yarattığı hayalet stok bug
# sınıfını kökten bitirmek. RafUrun.adet operasyonel kaynak olarak KALIR;
# bu defter paralel doğruluk/audit + mutabakat zeminidir.
class StockMovement(db.Model):
    __tablename__ = "stock_movement"

    # Geçerli reason değerleri (CHECK constraint ile eşleşmeli):
    REASONS = (
        "goods_in",        # mal kabul / rafa ekleme
        "pack_out",        # paketleme onayı (Picking) — seçili raftan düşüm
        "ship_out",        # paketlemeden geçmeden Shipped/Delivered (eksik olan düşüm)
        "cancel_return",   # Picking→İptal: rafa iade
        "manual_adjust",   # operatör manuel düzeltme
        "opening_balance", # ledger devreye alınırken mevcut raf snapshot'ı
        "exchange",        # değişim/iade hareketleri
        "reconcile",       # hayalet stok mutabakatı (fiziksel gerçeğe indirme)
    )

    # BigInteger tek-kolon PK Postgres'te BIGSERIAL olur (otomatik artar);
    # SQLite (test) BIGINT PK'yi rowid'e bağlamadığından Integer varyantı ekle.
    id = db.Column(db.BigInteger().with_variant(db.Integer(), "sqlite"), primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    barcode = db.Column(db.String(64), nullable=False, index=True)   # normalize_barcode'dan geçmiş
    shelf_code = db.Column(db.String(64), nullable=True)
    delta = db.Column(db.Integer, nullable=False)                    # +giriş / -çıkış
    reason = db.Column(db.String(32), nullable=False, index=True)
    order_number = db.Column(db.String(64), nullable=True, index=True)

    # Anahtarlı (lifecycle) hareketler çift-apply'a karşı korunur; NULL anahtarlar
    # (manuel/mal kabul) Postgres'te unique constraint'i ihlal etmez.
    idempotency_key = db.Column(db.String(128), nullable=True, unique=True)
    source = db.Column(db.String(32), nullable=True)   # order_audit ile aynı etiket sözlüğü
    note = db.Column(db.Text, nullable=True)

    __table_args__ = (
        db.Index("ix_stock_movement_barcode_created", "barcode", "created_at"),
        db.CheckConstraint(
            "reason IN ('goods_in','pack_out','ship_out','cancel_return',"
            "'manual_adjust','opening_balance','exchange','reconcile')",
            name="ck_stock_movement_reason",
        ),
    )

    def __repr__(self):
        return (
            f"<StockMovement {self.id} {self.reason} {self.barcode} "
            f"delta={self.delta} ord={self.order_number}>"
        )


### --- SİPARİŞ + STOK AUDİT LOG MODELİ ---
# Sipariş yaşam döngüsü ve stok hareketleri için event tabanlı log.
# Sipariş kaybolursa/raftan çıkmazsa bu tablodan iz sürülür.
class OrderAuditLog(db.Model):
    __tablename__ = 'order_audit_logs'

    # BigInteger tek-kolon PK Postgres'te BIGSERIAL olur (otomatik artar);
    # sqlite'ta BIGINT PRIMARY KEY rowid alias OLMADIĞI için autoincrement
    # etmez → testlerde NOT NULL hatası. with_variant ile sqlite=INTEGER.
    id = db.Column(db.BigInteger().with_variant(db.Integer(), "sqlite"), primary_key=True)
    ts = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    # Sipariş kimlikleri (en az biri olmalı; index'li arama)
    order_number = db.Column(db.String(64), index=True, nullable=True)
    package_number = db.Column(db.String(64), index=True, nullable=True)
    barcode = db.Column(db.String(64), index=True, nullable=True)

    # event_type — küçük bir kontrollü kelime listesi:
    # "order_received"    → Trendyol'dan ilk kez DB'ye yazıldı
    # "raf_assigned"      → Otomatik raf ataması
    # "status_changed"    → Created→Picking, Picking→Shipped vs.
    # "stock_changed"     → CentralStock.qty değişti (otomatik)
    # "raf_changed"       → RafUrun.adet değişti (otomatik)
    # "trendyol_stock_pushed" → Trendyol API'a stok push edildi
    # "shopify_stock_pushed"  → Shopify'a push
    # "order_picked"      → Personel paketledi
    # "order_archived"    → Arşive taşındı (iptal vs.)
    # "warning"           → Anomali (stok 0 ama sipariş geldi vs.)
    # "manual_note"       → Operatör notu
    event_type = db.Column(db.String(32), nullable=False, index=True)

    # Stok snapshot'ı (event anında)
    central_qty_before = db.Column(db.Integer, nullable=True)
    central_qty_after = db.Column(db.Integer, nullable=True)
    raf_total_before = db.Column(db.Integer, nullable=True)
    raf_total_after = db.Column(db.Integer, nullable=True)

    # Bağlam
    raf_kodu = db.Column(db.String(64), nullable=True, index=True)
    status_from = db.Column(db.String(32), nullable=True)
    status_to = db.Column(db.String(32), nullable=True)
    quantity = db.Column(db.Integer, nullable=True)
    source = db.Column(db.String(32), nullable=True)  # SYSTEM / TRENDYOL_SYNC / USER / SHOPIFY_SYNC ...
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)

    severity = db.Column(db.String(8), nullable=False, default='info')  # info / warning / critical

    message = db.Column(db.Text, nullable=True)  # tek satır insanca özet
    details = db.Column(JSON, nullable=True)     # serbest yapı: ekstra alanlar

    user = db.relationship('User', backref=db.backref('order_audit_events', lazy='dynamic'))

    __table_args__ = (
        db.Index('ix_oal_order_ts', 'order_number', 'ts'),
        db.Index('ix_oal_pkg_ts', 'package_number', 'ts'),
        db.Index('ix_oal_barcode_ts', 'barcode', 'ts'),
    )

    def __repr__(self):
        return (
            f"<OrderAuditLog {self.id} {self.event_type} "
            f"ord={self.order_number} bar={self.barcode} ts={self.ts}>"
        )


### --- YENİ EKLENEN GÜNLÜK RAPOR MODELİ --- ###
class Rapor(db.Model):
    __tablename__ = 'raporlar'

    id = db.Column(db.Integer, primary_key=True)
    icerik = db.Column(db.Text, nullable=True)
    zaman_damgasi = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    kullanici = db.relationship('User', backref=db.backref('raporlar', lazy=True))
    kategori = db.Column(db.String(100), nullable=False)
    aciklama = db.Column(db.Text, nullable=True)
    veri = db.Column(JSON, nullable=True)

    def __repr__(self):
        kullanici_adi = self.kullanici.username if self.kullanici else 'Bilinmeyen'
        return f'<Rapor ID: {self.id} - Kullanıcı: {kullanici_adi} - Zaman: {self.zaman_damgasi.strftime("%Y-%m-%d %H:%M")}>'

class Raf(db.Model):
    __tablename__ = 'raflar'

    id = db.Column(db.Integer, primary_key=True)
    kod = db.Column(db.String, unique=True, nullable=False)
    ana = db.Column(db.String, nullable=False)
    ikincil = db.Column(db.String, nullable=False)
    kat = db.Column(db.String, nullable=False)
    barcode_path = db.Column(db.String)
    qr_path = db.Column(db.String)

class RafUrun(db.Model):
    __tablename__ = "raf_urunleri"

    id = db.Column(db.Integer, primary_key=True)
    raf_kodu = db.Column(db.String, db.ForeignKey("raflar.kod"), nullable=False)
    urun_barkodu = db.Column(db.String, nullable=False)
    adet = db.Column(db.Integer, default=1)

    __table_args__ = (
        db.UniqueConstraint("raf_kodu", "urun_barkodu", name="u_raf_urun"),
        db.CheckConstraint("adet >= 0", name="ck_raf_urun_adet_non_negative"),
    )


# ════════════════════════════════════════════════════════════════════
# RAF → CENTRAL STOCK OTOMATİK SENK: SQLAlchemy Event Listeners
# Her RafUrun değişikliğinde CentralStock otomatik güncellenir.
# ════════════════════════════════════════════════════════════════════
from sqlalchemy import event

_SYNC_KEY = '_raf_barcodes_to_sync'


def _track_raf_change(mapper, connection, target):
    """RafUrun insert/update/delete olduğunda barkodu session.info'ya ekle"""
    session = db.session
    if target.urun_barkodu:
        if _SYNC_KEY not in session.info:
            session.info[_SYNC_KEY] = set()
        session.info[_SYNC_KEY].add(target.urun_barkodu)


def _sync_central_after_commit(session):
    """Commit sonrası etkilenen barkodların CentralStock'unu güncelle.

    NOT: after_commit event'ında aynı session 'committed' durumda olduğundan
    yeni SQL çalıştırılamaz. Bu yüzden bağımsız bir session kullanıyoruz.
    Başarısız olursa 2 kez daha dener (toplam 3 deneme).
    """
    barcodes = session.info.pop(_SYNC_KEY, None)

    if not barcodes:
        return

    import logging
    _logger = logging.getLogger(__name__)
    max_retries = 2

    for attempt in range(max_retries + 1):
        try:
            from sqlalchemy import func
            from sqlalchemy.orm import Session as SaSession

            bind = session.get_bind()
            new_session = SaSession(bind=bind)

            try:
                for barcode in barcodes:
                    raf_toplam = new_session.query(
                        func.coalesce(func.sum(RafUrun.adet), 0)
                    ).filter(
                        RafUrun.urun_barkodu == barcode,
                        RafUrun.adet > 0
                    ).scalar()

                    raf_toplam = int(raf_toplam or 0)

                    cs = new_session.get(CentralStock, barcode)
                    if cs:
                        if cs.qty != raf_toplam:
                            cs.qty = raf_toplam
                            cs.updated_at = datetime.utcnow()
                    else:
                        if raf_toplam > 0:
                            cs = CentralStock(barcode=barcode, qty=raf_toplam)
                            new_session.add(cs)

                    # Product.quantity'yi de CentralStock ile senkronize et
                    product = new_session.get(Product, barcode)
                    if product and product.quantity != raf_toplam:
                        product.quantity = raf_toplam

                new_session.commit()
                return  # Başarılı — çık
            except Exception:
                new_session.rollback()
                raise
            finally:
                new_session.close()
        except Exception:
            if attempt < max_retries:
                _logger.warning(
                    f"[AUTO-SYNC] Deneme {attempt + 1}/{max_retries + 1} başarısız, "
                    f"tekrar deneniyor ({len(barcodes)} barkod)..."
                )
                import time
                time.sleep(0.1 * (attempt + 1))
            else:
                _logger.error(
                    "[AUTO-SYNC] RafUrun -> CentralStock otomatik sync hatası "
                    f"(tüm {max_retries + 1} deneme başarısız)",
                    exc_info=True
                )


# Event listener'ları kaydet
event.listen(RafUrun, 'after_insert', _track_raf_change)
event.listen(RafUrun, 'after_update', _track_raf_change)
event.listen(RafUrun, 'after_delete', _track_raf_change)
event.listen(db.session, 'after_commit', _sync_central_after_commit)


# Bu modeller db.Model'dan türetilmeli
class Shipment(db.Model):
    __tablename__ = 'shipments'
    id = db.Column(db.Integer, primary_key=True)
    # order_id ForeignKey tanımlaması düzeltildi (önceki kodda 'orders.id' string idi)
    order_id = db.Column(db.Integer, db.ForeignKey('orders.id')) # 'orders' tablosu var mı kontrol et, yoksa ilgili tablo adı yazılmalı
    shipping_cost = db.Column(db.Float, nullable=False)
    shipping_provider = db.Column(db.String(100))
    date_shipped = db.Column(db.DateTime, default=datetime.utcnow)
    # Order ilişkisi (isteğe bağlı)
    # order = db.relationship('Order', backref=db.backref('shipments', lazy=True)) # Eğer Order modeli varsa

class Expense(db.Model):
    __tablename__ = 'expenses'
    id = db.Column(db.Integer, primary_key=True)
    expense_type = db.Column(db.String(100))
    description = db.Column(db.String(255))
    amount = db.Column(db.Float, nullable=False)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)

class ExcelUpload(db.Model):
    __tablename__ = 'excel_uploads'
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    upload_time = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<ExcelUpload filename={self.filename}, upload_time={self.upload_time}>"

# Sipariş Fişi - Bu model diğer sipariş yapısıyla pek uyumlu görünmüyor.
# Belki ayrı bir işlev için kullanılıyor. Şimdilik dokunmuyoruz.
class SiparisFisi(db.Model):
    __tablename__ = 'siparis_fisi'
    siparis_id = db.Column(db.Integer, primary_key=True)
    urun_model_kodu = db.Column(db.String(255))
    renk = db.Column(db.String(100))
    kalemler_json = db.Column(db.Text, default='[]')
    barkod_35 = db.Column(db.String(100))
    barkod_36 = db.Column(db.String(100))
    barkod_37 = db.Column(db.String(100))
    barkod_38 = db.Column(db.String(100))
    barkod_39 = db.Column(db.String(100))
    barkod_40 = db.Column(db.String(100))
    barkod_41 = db.Column(db.String(100))
    beden_35 = db.Column(db.Integer, default=0)
    beden_36 = db.Column(db.Integer, default=0)
    beden_37 = db.Column(db.Integer, default=0)
    beden_38 = db.Column(db.Integer, default=0)
    beden_39 = db.Column(db.Integer, default=0)
    beden_40 = db.Column(db.Integer, default=0)
    beden_41 = db.Column(db.Integer, default=0)
    cift_basi_fiyat = db.Column(db.Float, default=0)
    toplam_adet = db.Column(db.Integer, default=0)
    toplam_fiyat = db.Column(db.Float, default=0)
    created_date = db.Column(db.DateTime, default=None)
    print_date = db.Column(db.DateTime, default=None)
    teslim_kayitlari = db.Column(db.Text, default=None)
    kalan_adet = db.Column(db.Integer, default=0)
    is_printed = db.Column(db.Boolean, default=False, nullable=False)
    printed_barcodes = db.Column(JSON, default=list, nullable=False)
    image_url = db.Column(db.String)


# İade Siparişleri - db.Model'dan türetilmeli
class ReturnOrder(db.Model): # db.Model'dan türedi
    __tablename__ = 'return_orders'
    id = db.Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4) # db.Column kullanıldı
    order_number = db.Column(db.String) # db.String
    return_request_number = db.Column(db.String, unique=True, nullable=True, index=True) # unique ve index eklenebilir
    status = db.Column(db.String, index=True) # db.String
    return_date = db.Column(db.DateTime, default=datetime.utcnow) # db.DateTime
    process_date = db.Column(db.DateTime, nullable=True)
    customer_first_name = db.Column(db.String, nullable=True)
    customer_last_name = db.Column(db.String, nullable=True)
    cargo_tracking_number = db.Column(db.String, nullable=True)
    cargo_provider_name = db.Column(db.String, nullable=True)
    cargo_sender_number = db.Column(db.String, nullable=True) # Trendyol'un iade için verdiği kod olabilir
    cargo_tracking_link = db.Column(db.String, nullable=True)
    processed_by = db.Column(db.String, nullable=True) # User.id ile ForeignKey olabilir
    return_reason = db.Column(db.String, nullable=True)
    customer_explanation = db.Column(db.Text, nullable=True) # Text daha uygun olabilir
    return_category = db.Column(db.String, nullable=True)
    notes = db.Column(db.Text, nullable=True) # Text daha uygun olabilir
    approval_reason = db.Column(db.Text, nullable=True) # Text daha uygun olabilir
    refund_amount = db.Column(db.Float, nullable=True)
    products = db.relationship('ReturnProduct', backref='return_order', lazy='dynamic', cascade="all, delete-orphan") # lazy='dynamic' çok ürün varsa iyi


# İade Edilen Ürünler - db.Model'dan türetilmeli
class ReturnProduct(db.Model):
    __tablename__ = 'return_products'
    id = db.Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    return_order_id = db.Column(PG_UUID(as_uuid=True), db.ForeignKey('return_orders.id'), nullable=False) # nullable=False olmalı
    # product_id = db.Column(db.String) # Bu bizim sistemimizdeki ürün ID'si mi? Product.barcode ile FK olabilir.
    barcode = db.Column(db.String, index=True) # db.String
    # model_number = db.Column(db.String) # product_code veya merchant_sku olabilir
    product_name = db.Column(db.String, nullable=True) # İade anındaki ürün adı
    size = db.Column(db.String, nullable=True)
    color = db.Column(db.String, nullable=True)
    quantity = db.Column(db.Integer, nullable=False, default=1) # Genelde 1 olur ama API farklı verebilir
    reason = db.Column(db.String, nullable=True) # Satır bazlı iade nedeni
    claim_line_item_id = db.Column(db.String, index=True, nullable=True) # Trendyol iade satır ID'si
    product_condition = db.Column(db.String, nullable=True)
    damage_description = db.Column(db.Text, nullable=True)
    inspection_notes = db.Column(db.Text, nullable=True)
    return_to_stock = db.Column(db.Boolean, default=False, nullable=False)


# Kullanıcı Modeli
class User(db.Model, UserMixin):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    first_name = db.Column(db.String(150), nullable=False)
    last_name = db.Column(db.String(150), nullable=False)
    username = db.Column(db.String(150), unique=True, nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(256), nullable=False) # Hashlenmiş şifre saklanmalı
    role = db.Column(db.String(50), default='worker') # Varsayılan rol
    status = db.Column(db.String(50), default='pending') # Onay bekliyor durumu
    totp_secret = db.Column(db.String(16))
    totp_confirmed = db.Column(db.Boolean, default=False)
    session_version = db.Column(db.Integer, default=1)  # oturum geçersizleme için
    notify_events = db.Column(db.Text, default='')  # virgülle ayrılmış bildirim olayları
    max_pc = db.Column(db.Integer, default=1)  # kullanıcı başına izin verilen PC sayısı
    notification_image = db.Column(db.String(300), nullable=True)  # admin tarafından atanan bildirim görseli
    whatsapp_no = db.Column(db.String(32), nullable=True)  # WhatsApp bildirimi için, 905xxxxxxxxx biçiminde
    is_owner = db.Column(db.Boolean, default=False, nullable=False, server_default='false')  # Sahip: her sayfa + sayfa yetkilerini yalnız o düzenler
    # backref ile UserLog ilişkisi UserLog modelinde tanımlandı


class KullaniciSayfaYetki(db.Model):
    """Sayfa yetkisi istisnası: rol varsayılanından FARK. izin=True → ekle, izin=False → kaldır.
    Sayfa kataloğu ve rol varsayılanları sayfa_yetki.py'de (kodda)."""
    __tablename__ = 'kullanici_sayfa_yetki'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    sayfa_kodu = db.Column(db.String(64), nullable=False)
    izin = db.Column(db.Boolean, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'sayfa_kodu', name='uq_kullanici_sayfa_yetki'),)


class UserDevice(db.Model):
    """Kayıtlı (güvenilen) cihaz. Cookie token ile eşleşir."""
    __tablename__ = 'user_devices'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    device_token = db.Column(db.String(128), unique=True, nullable=False, index=True)
    device_type = db.Column(db.String(10))   # 'pc' veya 'mobile'
    device_name = db.Column(db.String(200))  # "Chrome - MacOS"
    ip_address = db.Column(db.String(45))
    last_active = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('devices', lazy=True, cascade='all, delete-orphan'))

# Analiz ve hesaplar için kullanılacak OrderItem (Bu muhtemelen eski Order modeliyle ilişkili)
# Eğer yeni sipariş yapısıyla (OrderBase) kullanılacaksa ilişkiler güncellenmeli.
class OrderItem(db.Model):
    __tablename__ = 'order_items'
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('orders.id', ondelete='CASCADE'), nullable=False) # Eski 'orders' tablosuna bağlı
    product_barcode = db.Column(db.String, db.ForeignKey('products.barcode')) # products.barcode'a bağlı
    product_name = db.Column(db.String)
    quantity = db.Column(db.Integer, default=1)
    unit_price = db.Column(db.Float) # Satış fiyatı (KDV dahil?)
    unit_cost = db.Column(db.Float) # Maliyet (USD mi TRY mi?)
    commission = db.Column(db.Float) # Komisyon
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # İlişkiler (Eski Order ve Product modeliyle)
    order = db.relationship('Order', backref=db.backref('items', lazy=True, cascade="all, delete-orphan")) # cascade eklendi
    product = db.relationship('Product', backref=db.backref('order_items', lazy=True)) # backref eklendi


# ──────────────────────────────────────────────────────────────────────────────
# Temel sipariş modeli - tüm statüler için ortak alanlar
# ──────────────────────────────────────────────────────────────────────────────
class OrderBase(db.Model):
    __abstract__ = True

    id = db.Column(db.Integer, primary_key=True)  # Her tabloya ayrı sequence
    order_number = db.Column(db.String, index=True, nullable=False)
    order_date = db.Column(db.DateTime, index=True, nullable=True)

    # API'den gelen orijinal statü (bilgi amaçlı)
    status = db.Column(db.String, nullable=True)

    # Müşteri Bilgileri
    customer_name = db.Column(db.String, nullable=True)
    customer_surname = db.Column(db.String, nullable=True)
    customer_address = db.Column(db.Text, nullable=True)

    # Ürün ve Sipariş Detayları
    merchant_sku = db.Column(db.Text, nullable=True)
    product_barcode = db.Column(db.Text, nullable=True)
    product_name = db.Column(db.Text, nullable=True)
    product_code = db.Column(db.Text, nullable=True)
    product_size = db.Column(db.Text, nullable=True)
    product_color = db.Column(db.Text, nullable=True)
    product_main_id = db.Column(db.Text, nullable=True)
    stockCode = db.Column(db.Text, nullable=True)
    line_id = db.Column(db.Text, nullable=True)
    details = db.Column(db.Text, nullable=True)  # JSON string
    quantity = db.Column(db.Integer, nullable=True)

    # Fiyat ve Finansal Bilgiler
    amount = db.Column(db.Float, nullable=True)
    discount = db.Column(db.Float, default=0.0, nullable=True)
    vat_base_amount = db.Column(db.Float, nullable=True)
    commission = db.Column(db.Float, default=0.0, nullable=True)
    currency_code = db.Column(db.String(10), nullable=True)

    # Kargo ve Paket Bilgileri
    package_number = db.Column(db.String, index=True, nullable=True)
    shipment_package_id = db.Column(db.String, index=True, nullable=True)
    cargo_tracking_number = db.Column(db.String, index=True, nullable=True)
    cargo_provider_name = db.Column(db.String, nullable=True)
    cargo_tracking_link = db.Column(db.String, nullable=True)

    # Tarihler
    origin_shipment_date = db.Column(db.DateTime, nullable=True)
    estimated_delivery_start = db.Column(db.DateTime, nullable=True)
    estimated_delivery_end = db.Column(db.DateTime, index=True, nullable=True)
    agreed_delivery_date = db.Column(db.DateTime, nullable=True)

    # Kayıt Zaman Damgaları
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    
    # 🆕 Sipariş Kaynağı (TRENDYOL / WOOCOMMERCE)
    source = db.Column(db.String(20), default='TRENDYOL', nullable=False)


# ──────────────────────────────────────────────────────────────────────────────
# Statü tabloları
# ──────────────────────────────────────────────────────────────────────────────

# Yeni sipariş (Created)
class OrderCreated(OrderBase):
    __tablename__ = 'orders_created'
    atanan_raf = db.Column(db.String, nullable=True)  # Toplu hazırlamada atanan raf kodu
    stok_yok_mail_at = db.Column(db.DateTime, nullable=True)  # anlık stok-yok bildirimi gönderildiği an


# Hazırlanıyor — stoğu teyit edilip Trendyol'da Picking'e çekilmiş, fiziksel toplanmayı bekleyen.
# Stok REZERVİ bu statüde tutulur (get_reserved_barcodes buradan okur). Fiziksel stok hâlâ
# paketleme onayında düşer. Yeni (Created) ile Picking arasındaki ara statü.
class OrderHazirlaniyor(OrderBase):
    __tablename__ = 'orders_hazirlaniyor'
    atanan_raf = db.Column(db.String, nullable=True)            # Toplamada atanan raf kodu (bilgi amaçlı; artık otomatik atanmaz)
    hazirlaniyor_since = db.Column(db.DateTime, default=datetime.utcnow)  # bu statüye geçtiği an
    toplandi_at = db.Column(db.DateTime, nullable=True)        # fiziksel toplandığı (raftan düşüldüğü) an
    toplandi_raf = db.Column(db.String, nullable=True)         # okutulan/düşülen raf kodu


# İşleme alınan (Picking)
class OrderPicking(OrderBase):
    __tablename__ = 'orders_picking'
    picking_start_time = db.Column(db.DateTime, default=datetime.utcnow)
    picked_by = db.Column(db.String)


# Kargoda (Shipped)
class OrderShipped(OrderBase):
    __tablename__ = 'orders_shipped'
    shipping_time = db.Column(db.DateTime, default=datetime.utcnow)
    tracking_updated = db.Column(db.Boolean, default=False)


# Teslim (Delivered)
class OrderDelivered(OrderBase):
    __tablename__ = 'orders_delivered'
    delivery_confirmed = db.Column(db.Boolean, default=False)


# İptal (Cancelled)
class OrderCancelled(OrderBase):
    __tablename__ = 'orders_cancelled'
    cancellation_date = db.Column(db.DateTime, default=datetime.utcnow)
    cancellation_reason = db.Column(db.String)


# Arşiv (Archived)
class OrderArchived(OrderBase):
    __tablename__ = 'orders_archived'
    archive_date = db.Column(db.DateTime, default=datetime.utcnow)
    archive_reason = db.Column(db.String)


# 🔥 YENİ: Hazır Gönderim (ReadyToShip)
class OrderReadyToShip(OrderBase):
    __tablename__ = 'orders_ready_to_ship'
    # İstersen bu statüye özgü küçük alanlar:
    ready_since = db.Column(db.DateTime, default=datetime.utcnow)   # “hazır”a geçtiği an
    label_printed = db.Column(db.Boolean, default=False)            # etiketi basıldı mı


# 🏭 Üretim Modu siparişleri — üretim modundaki modellere gelen siparişlerin
# takip kaydı. Sipariş normal yaşam döngüsünde (orders_created → ...) kalır;
# bu tablo /uretim sayfası listesi + mail dedupe + terfi-bekletme için paralel izdir.
class UretimSiparis(db.Model):
    __tablename__ = 'uretim_siparis'
    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(50), nullable=False, index=True)
    package_number = db.Column(db.String(50))
    product_main_id = db.Column(db.String(255))   # eşleşen model kod(lar)ı, virgüllü
    details = db.Column(db.Text)                  # eşleşen satırlar JSON (barkod, adet, renk, beden)
    customer_name = db.Column(db.String(255))
    order_date = db.Column(db.DateTime)
    uretildi = db.Column(db.Boolean, default=False, nullable=False, index=True)
    uretildi_at = db.Column(db.DateTime)
    isleme_alindi = db.Column(db.Boolean, default=False, nullable=False)  # üretime başlandı (ara statü)
    isleme_alindi_at = db.Column(db.DateTime)
    paketlendi = db.Column(db.Boolean, default=False, nullable=False)  # üretim bitti + paketlendi (kargo öncesi)
    paketlendi_at = db.Column(db.DateTime)
    mail_sent_at = db.Column(db.DateTime)
    iptal_mail_at = db.Column(db.DateTime)  # pazaryeri iptali bildirimi (dedupe)
    hazirlayan = db.Column(db.String(150))  # siparişi hazırlayan (raf okutan / etiketi basan) kullanıcı adı
    arsivlendi_at = db.Column(db.DateTime)  # elle arşivlendi (kargo tespiti düşmeyen eski paketlenmiş sipariş); scripts/add_uretim_arsiv.py
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('order_number', name='uq_uretim_siparis_order'),)

    def __repr__(self):
        return f"<UretimSiparis {self.order_number} uretildi={self.uretildi}>"


# 📝 Sipariş Notu — siparişe özel serbest metin (sipariş listesi + sipariş hazırla).
# Sipariş satırları statü geçişinde tablolar arasında fiziksel taşındığı için not
# yaşam döngüsü tablolarına kolon olarak değil, order_number ile bu ayrı tabloya
# yazılır — sipariş hangi statüde olursa olsun notu takip eder.
class SiparisNotu(db.Model):
    __tablename__ = 'siparis_notu'
    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    note = db.Column(db.Text, nullable=False)
    updated_by = db.Column(db.String(150))  # notu son kaydeden kullanıcı adı
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<SiparisNotu {self.order_number}>"


# MNG (DHL eCommerce) GİDEN gönderi kaydı — değişim / manuel sipariş / Shopify siparişi
# oluştuğu anda API ile açılır (mng_kargo/servis.py), takip işi durumunu günceller ve
# kaynak kaydın statüsünü (Kargoya Verildi / Kargoda / Teslim Edildi) kendisi düşürür.
# Tablo: scripts/create_kargo_gonderi_table.py (additive, migration yok).
class KargoGonderi(db.Model):
    __tablename__ = 'kargo_gonderi'
    id = db.Column(db.Integer, primary_key=True)
    kaynak = db.Column(db.String(20), nullable=False, index=True)       # degisim | manuel | shopify
    kaynak_ref = db.Column(db.String(120), nullable=False, index=True)  # degisim_no | siparis_no | Shopify order id
    kaynak_ad = db.Column(db.String(60))                                 # ekranda görünen ad (#1428, SP..., 555...)
    referans = db.Column(db.String(20), nullable=False, unique=True)    # MNG referenceId (BÜYÜK, ≤20)
    ortam = db.Column(db.String(10), default='sandbox')                 # sandbox | prod
    shipment_id = db.Column(db.String(30), index=True)                   # MNG takip no (12 hane)
    fatura_id = db.Column(db.String(30))
    barkod = db.Column(db.String(60))                                    # kuryenin okuttuğu barkod metni
    zpl = db.Column(db.Text)                                             # MNG'nin ürettiği etiket (Zebra)
    durum = db.Column(db.String(20), nullable=False, default='bekliyor', index=True)  # mng_kargo.durum sabitleri + bekliyor/hata
    kaynak_durum = db.Column(db.String(30))                              # kaynağa başarıyla yazılan son statü (yeniden deneme için)
    barkod_istendi = db.Column(db.Boolean, default=False, nullable=False)  # işleme alındı / etiket basıldı → barkod (ve MNG 'hazırlandı' SMS'i)
    parca_adet = db.Column(db.Integer, default=1, nullable=False)       # paketteki ürün (çift) sayısı → desi = 2 × adet, kg = adet
    desi = db.Column(db.Integer)                                         # elle girilen desi; boşsa parca_adet'ten hesaplanır
    mng_durum_kodu = db.Column(db.Integer)
    mng_durum_metni = db.Column(db.String(80))
    takip_url = db.Column(db.String(255))
    kapida_odeme_tutari = db.Column(db.Numeric(10, 2))
    tahsil_edildi = db.Column(db.Boolean, default=False, nullable=False)
    teslim_alan = db.Column(db.String(120))
    teslim_zamani = db.Column(db.DateTime)
    alici_ad = db.Column(db.String(120))
    alici_telefon = db.Column(db.String(30))
    alici_adres = db.Column(db.Text)
    il = db.Column(db.String(40))
    ilce = db.Column(db.String(40))
    hata = db.Column(db.Text)                                            # son API hatası (yeniden deneme için)
    deneme = db.Column(db.Integer, default=0, nullable=False)
    son_sorgu_at = db.Column(db.DateTime)
    kargoda_at = db.Column(db.DateTime)                                  # kurye aldı (ilk YOLDA görülme)
    iptal_at = db.Column(db.DateTime)
    olusturuldu_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    guncellendi_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index('ix_kargo_gonderi_kaynak_kaynak_ref', 'kaynak', 'kaynak_ref'),
    )

    def __repr__(self):
        return f"<KargoGonderi {self.referans} {self.durum}>"


# Trendyol sipariş no → müşteri hesabı (customerId). Soru-Cevap kartında soruyu soranın
# siparişlerini göstermek için (soru API'si sipariş no vermez, ortak anahtar customerId).
# Sipariş satırları statü değişiminde tablolar arasında taşındığından ayrı tabloda tutulur.
# Tablo additive: trendyol_qna.qna_service.ensure_table_exists (checkfirst).
class TrendyolSiparisMusteri(db.Model):
    __tablename__ = 'trendyol_siparis_musteri'
    order_number = db.Column(db.String(50), primary_key=True)
    customer_id = db.Column(db.BigInteger, nullable=False, index=True)
    order_date = db.Column(db.DateTime, nullable=True)   # naive UTC
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class UretimDogrulama(db.Model):
    """Üretim kalemi doğrulama okutması: paketlemede üretilen ürünün barkodu
    ADET ADET okutulur (yanlış ürün gitmesin). Stok düşümü YOKTUR — ürün raftan
    gelmediği için ledger'a yazılmaz; yalnız 'doğru ürün pakete girdi' izidir.
    Etiket, siparişin tüm kalemleri (raf + üretim) okutulmadan verilmez."""
    __tablename__ = 'uretim_dogrulama'
    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(50), nullable=False, index=True)
    barcode = db.Column(db.String(100), nullable=False)
    adet_no = db.Column(db.Integer, nullable=False, default=1)  # aynı barkodun kaçıncı adedi
    okutan = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('order_number', 'barcode', 'adet_no',
                                          name='uq_uretim_dogrulama_adet'),)


# Geriye dönük uyumluluk için mevcut sipariş tablosu ('orders')
# Bu tablodan da original_product_barcode kaldırılıyor.
# Eğer bu tablo artık kullanılmıyorsa tamamen kaldırılabilir.
class Order(db.Model):
    __tablename__ = 'orders'
    __table_args__ = (
        db.Index('idx_orders_order_number', 'order_number'), # Index isimleri düzeltildi
        db.Index('idx_orders_status', 'status'),
        db.Index('idx_orders_order_date', 'order_date'),
    )

    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String)
    order_date = db.Column(db.DateTime)
    merchant_sku = db.Column(db.String)
    product_barcode = db.Column(db.Text) # Virgülle ayrılmış orijinal barkodlar
    # original_product_barcode = db.Column(db.String) # --- BU ALAN KALDIRILDI ---
    status = db.Column(db.String)
    line_id = db.Column(db.String) # Text olabilir
    match_status = db.Column(db.String)
    customer_name = db.Column(db.String)
    customer_surname = db.Column(db.String)
    customer_address = db.Column(db.Text)
    shipping_barcode = db.Column(db.String)
    cargo_tracking_number = db.Column(db.String) # Tekrarlı alan?
    product_name = db.Column(db.Text)
    product_code = db.Column(db.Text)
    amount = db.Column(db.Float)
    discount = db.Column(db.Float, default=0.0)
    currency_code = db.Column(db.String(10))
    vat_base_amount = db.Column(db.Float)
    package_number = db.Column(db.String)
    stockCode = db.Column(db.Text)
    estimated_delivery_start = db.Column(db.DateTime)
    images = db.Column(db.Text)
    product_model_code = db.Column(db.Text)
    estimated_delivery_end = db.Column(db.DateTime)
    origin_shipment_date = db.Column(db.DateTime)
    product_size = db.Column(db.Text)
    product_main_id = db.Column(db.Text)
    cargo_provider_name = db.Column(db.String)
    agreed_delivery_date = db.Column(db.DateTime)
    product_color = db.Column(db.Text)
    cargo_tracking_link = db.Column(db.String)
    shipment_package_id = db.Column(db.String)
    details = db.Column(db.Text)
    # archive_date = db.Column(db.DateTime) # Bu alan OrderArchived tablosunda
    # archive_reason = db.Column(db.String) # Bu alan OrderArchived tablosunda
    quantity = db.Column(db.Integer)
    # delivery_date = db.Column(db.DateTime) # Bu alan OrderDelivered tablosunda
    commission = db.Column(db.Float, default=0.0)
    product_cost_total = db.Column(db.Float, default=0.0)
    # İlişkiler (OrderItem'a) - Zaten OrderItem modelinde tanımlı

class ProductArchive(db.Model):
    __tablename__ = 'product_archive'

    # --- Önceki tüm alanlar burada yer alıyor ---
    # ... (barcode, title, brand, category_name, vs.)
    barcode = db.Column(db.String, primary_key=True)
    title = db.Column(db.String)
    product_main_id = db.Column(db.String)
    quantity = db.Column(db.Integer)
    images = db.Column(db.String)
    variants = db.Column(db.String)
    size = db.Column(db.String)
    color = db.Column(db.String)
    archived = db.Column(db.Boolean)
    locked = db.Column(db.Boolean)
    on_sale = db.Column(db.Boolean)
    reject_reason = db.Column(db.String)
    sale_price = db.Column(db.Float)
    list_price = db.Column(db.Float)
    currency_type = db.Column(db.String)
    archive_date = db.Column(db.DateTime, default=datetime.utcnow)
    description = db.Column(db.Text, nullable=True)
    attributes = db.Column(db.Text, nullable=True)
    brand = db.Column(db.String(255), nullable=True)
    category_name = db.Column(db.String(255), nullable=True)
    category_id = db.Column(db.Integer, nullable=True)
    stock_code = db.Column(db.String(255), nullable=True)
    shipment_address_id = db.Column(db.Integer, nullable=True)
    delivery_duration = db.Column(db.Integer, nullable=True)
    cargo_company_id = db.Column(db.Integer, nullable=True)
    dimensional_weight = db.Column(db.Float, nullable=True)
    vat_rate = db.Column(db.Integer, nullable=True)

    # --- YENİ EKLENEN ALANLAR (07.07.2025) ---
    status = db.Column(db.String(50), nullable=True)
    gtin = db.Column(db.String(255), nullable=True)
    last_update_date = db.Column(db.DateTime, nullable=True)
    brand_id = db.Column(db.Integer, nullable=True)
    create_date_time = db.Column(db.DateTime, nullable=True)
    gender = db.Column(db.String(50), nullable=True)
    has_active_campaign = db.Column(db.Boolean, nullable=True)
    trendyol_id = db.Column(db.String(255), nullable=True)
    pim_category_id = db.Column(db.Integer, nullable=True)
    platform_listing_id = db.Column(db.String(255), nullable=True)
    product_code = db.Column(db.String(255), nullable=True)
    product_content_id = db.Column(db.Integer, nullable=True)
    stock_unit_type = db.Column(db.String(50), nullable=True)
    supplier_id = db.Column(db.Integer, nullable=True)
    is_rejected = db.Column(db.Boolean, nullable=True)
    is_blacklisted = db.Column(db.Boolean, nullable=True)
    has_html_content = db.Column(db.Boolean, nullable=True)
    product_url = db.Column(db.Text, nullable=True)
    is_approved = db.Column(db.Boolean, nullable=True)

    def __init__(self, **kwargs):
        super(ProductArchive, self).__init__(**kwargs)


class Product(db.Model):
    __tablename__ = 'products'

    barcode = db.Column(db.String, primary_key=True)
    # WooCommerce mapping
    woo_product_id = db.Column(db.Integer, index=True, nullable=True)  # WooCommerce product_id
    woo_barcode = db.Column(db.String(64), index=True, nullable=True)   # Gerçek barkod (CSV'den)
    title = db.Column(db.String)
    hidden = db.Column(db.Boolean, default=False)
    product_main_id = db.Column(db.String)
    quantity = db.Column(db.Integer)
    images = db.Column(db.String)
    variants = db.Column(db.String)
    size = db.Column(db.String)
    color = db.Column(db.String)
    archived = db.Column(db.Boolean)
    locked = db.Column(db.Boolean)
    on_sale = db.Column(db.Boolean)
    reject_reason = db.Column(db.String)
    sale_price = db.Column(db.Float)
    list_price = db.Column(db.Float)
    currency_type = db.Column(db.String)
    cost_usd = db.Column(db.Float, default=0.0)
    cost_date = db.Column(db.DateTime)
    cost_try = db.Column(db.Float, default=0)
    description = db.Column(db.Text, nullable=True)
    attributes = db.Column(db.Text, nullable=True)
    brand = db.Column(db.String(255), nullable=True)
    category_name = db.Column(db.String(255), nullable=True)
    category_id = db.Column(db.Integer, nullable=True)
    stock_code = db.Column(db.String(255), nullable=True)
    shipment_address_id = db.Column(db.Integer, nullable=True)
    delivery_duration = db.Column(db.Integer, nullable=True)
    cargo_company_id = db.Column(db.Integer, nullable=True)
    dimensional_weight = db.Column(db.Float, nullable=True)
    vat_rate = db.Column(db.Integer, nullable=True)

    # --- YENİ EKLENEN ALANLAR (TÜM VERİLER) ---
    brand_id = db.Column(db.Integer, nullable=True)
    create_date_time = db.Column(db.DateTime, nullable=True)
    gender = db.Column(db.String(50), nullable=True)
    has_active_campaign = db.Column(db.Boolean, nullable=True)
    trendyol_id = db.Column(db.String(255), nullable=True) # Trendyol'un kendi ürün ID'si
    pim_category_id = db.Column(db.Integer, nullable=True)
    platform_listing_id = db.Column(db.String(255), nullable=True)
    product_code = db.Column(db.String(255), nullable=True)
    product_content_id = db.Column(db.Integer, nullable=True)
    stock_unit_type = db.Column(db.String(50), nullable=True)
    supplier_id = db.Column(db.Integer, nullable=True)
    is_rejected = db.Column(db.Boolean, nullable=True)
    is_blacklisted = db.Column(db.Boolean, nullable=True)
    has_html_content = db.Column(db.Boolean, nullable=True)
    product_url = db.Column(db.Text, nullable=True)
    is_approved = db.Column(db.Boolean, nullable=True)
    status = db.Column(db.String(50), nullable=True)
    gtin = db.Column(db.String(255), nullable=True)
    last_update_date = db.Column(db.DateTime, nullable=True)
    
    # --- PLATFORM BİLGİLERİ ---
    # Ürünün satıldığı platformlar (JSON array: ["trendyol", "idefix", "hepsiburada", "woocommerce"])
    platforms = db.Column(db.Text, nullable=True, default='["trendyol"]')
    
    # Idefix spesifik alanlar
    idefix_product_id = db.Column(db.String(255), nullable=True)  # Idefix'teki ürün reference ID
    idefix_status = db.Column(db.String(50), nullable=True)  # approved, pending, not_matched vs.
    idefix_last_sync = db.Column(db.DateTime, nullable=True)  # Son senkronizasyon tarihi
    
    # Amazon spesifik alanlar
    amazon_asin = db.Column(db.String(20), nullable=True)  # Amazon ASIN kodu
    amazon_sku = db.Column(db.String(100), nullable=True)  # Amazon'daki gerçek seller SKU
    amazon_status = db.Column(db.String(50), nullable=True)
    amazon_last_sync = db.Column(db.DateTime, nullable=True)

    # Tedarikçi bilgileri
    tedarikci_kodu = db.Column(db.String(100), nullable=True, index=True)
    tedarikci_adi = db.Column(db.String(255), nullable=True)


class Tedarikci(db.Model):
    __tablename__ = 'tedarikcilar'
    id = db.Column(db.Integer, primary_key=True)
    kod = db.Column(db.String(100), unique=True, nullable=False, index=True)
    adi = db.Column(db.String(255), nullable=True)
    created_date = db.Column(db.DateTime, default=datetime.utcnow)


# ════════════════════════════════════════════════════════════════════
# MALİYET KALEMLERİ SİSTEMİ
# ════════════════════════════════════════════════════════════════════
class MaliyetKategori(db.Model):
    """Maliyet ana başlıkları: Kesim Giderleri, Kalfa Giderleri, vb."""
    __tablename__ = 'maliyet_kategori'
    id = db.Column(db.Integer, primary_key=True)
    ad = db.Column(db.String(255), nullable=False)
    sira = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    kalemler = db.relationship('MaliyetKalem', backref='kategori', lazy=True,
                               cascade='all, delete-orphan', order_by='MaliyetKalem.sira')


class MaliyetKalem(db.Model):
    """Maliyet kalemleri: Astar, Çelik Taban, vb. Alt başlık ile gruplandırılır.
    model_id NULL = şablon (tüm modellerde), dolu = sadece o modele özel."""
    __tablename__ = 'maliyet_kalem'
    id = db.Column(db.Integer, primary_key=True)
    kategori_id = db.Column(db.Integer, db.ForeignKey('maliyet_kategori.id', ondelete='CASCADE'), nullable=False)
    model_id = db.Column(db.String(255), nullable=True, index=True)  # NULL=şablon, değer=modele özel
    alt_baslik = db.Column(db.String(255), nullable=True)  # "Malzemeler", "İşçilik", vb.
    ad = db.Column(db.String(255), nullable=False)
    varsayilan_deger = db.Column(db.Float, default=0.0)
    birim = db.Column(db.String(10), default='USD')  # USD veya TRY
    sira = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ModelMaliyet(db.Model):
    """Model bazlı gerçek maliyet değerleri."""
    __tablename__ = 'model_maliyet'
    id = db.Column(db.Integer, primary_key=True)
    model_id = db.Column(db.String(255), nullable=False, index=True)
    kalem_id = db.Column(db.Integer, db.ForeignKey('maliyet_kalem.id', ondelete='CASCADE'), nullable=False)
    deger = db.Column(db.Float, default=0.0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('model_id', 'kalem_id', name='uq_model_kalem'),)


class ModelDirekMaliyet(db.Model):
    """Model bazlı direkt toplam maliyet (kalem kalem girmek istemeyenler için)."""
    __tablename__ = 'model_direk_maliyet'
    model_id = db.Column(db.String(255), primary_key=True)
    deger = db.Column(db.Float, default=0.0)
    birim = db.Column(db.String(10), default='USD')
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# Eğer farklıysa, buradan da original_product_barcode'u kaldıralım.
class Archive(db.Model):
    __tablename__ = 'archive' # Bu tablo adı OrderArchived ile çakışıyor mu? Dikkat!

    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String)
    order_date = db.Column(db.DateTime)
    merchant_sku = db.Column(db.String)
    product_barcode = db.Column(db.Text) # Orijinal barkodlar
    # original_product_barcode = db.Column(db.String) # --- BU ALAN KALDIRILDI ---
    status = db.Column(db.String) # Arşivlendiğindeki statü?
    line_id = db.Column(db.String) # Text olabilir
    match_status = db.Column(db.String)
    customer_name = db.Column(db.String)
    customer_surname = db.Column(db.String)
    customer_address = db.Column(db.Text)
    shipping_barcode = db.Column(db.String)
    product_name = db.Column(db.Text)
    product_code = db.Column(db.Text)
    amount = db.Column(db.Float)
    discount = db.Column(db.Float)
    currency_code = db.Column(db.String(10))
    vat_base_amount = db.Column(db.Float)
    package_number = db.Column(db.String)
    stockCode = db.Column(db.Text)
    estimated_delivery_start = db.Column(db.DateTime)
    images = db.Column(db.Text)
    product_model_code = db.Column(db.Text)
    estimated_delivery_end = db.Column(db.DateTime)
    origin_shipment_date = db.Column(db.DateTime)
    product_size = db.Column(db.Text)
    product_main_id = db.Column(db.Text)
    cargo_provider_name = db.Column(db.String)
    agreed_delivery_date = db.Column(db.DateTime)
    product_color = db.Column(db.Text)
    cargo_tracking_link = db.Column(db.String)
    shipment_package_id = db.Column(db.String)
    details = db.Column(db.Text)
    archive_date = db.Column(db.DateTime, default=datetime.utcnow)
    archive_reason = db.Column(db.String)
    source = db.Column(db.String(20), default='trendyol')  # 'trendyol' veya 'woocommerce'
    # quantity, commission gibi alanlar eksikse OrderArchived'dan eklenebilir.

    def __repr__(self):
        return f"<Archive {self.order_number}>"

# Değişim Modeli ('yeni_siparisler' ve 'siparis_urunler' ile ilişkili mi?)
class YeniSiparis(db.Model):
    __tablename__ = 'yeni_siparisler' # Değişim talepleri için ayrı tablo daha iyi olabilir
    id = db.Column(db.Integer, primary_key=True)
    siparis_no = db.Column(db.String, unique=True, nullable=False) # Boş olmamalı
    musteri_adi = db.Column(db.String)
    musteri_soyadi = db.Column(db.String)
    musteri_adres = db.Column(db.Text)
    musteri_telefon = db.Column(db.String)
    siparis_tarihi = db.Column(db.DateTime, default=datetime.utcnow)
    toplam_tutar = db.Column(db.Float)
    durum = db.Column(db.String, default='Yeni') # Değişim durumu? (Bekliyor, Onaylandı, Kargoda...)
    notlar = db.Column(db.Text)
    kapida_odeme = db.Column(db.Boolean, default=False)  # Kapıda ödeme var mı?
    kapida_odeme_tutari = db.Column(db.Numeric(10, 2))  # Kapıda ödenecek tutar
    # İlişki
    urunler = db.relationship('SiparisUrun', backref='yeni_siparis', lazy=True, cascade="all, delete-orphan")

class SiparisUrun(db.Model):
    __tablename__ = 'siparis_urunler' # Değişim ürünleri tablosu?
    id = db.Column(db.Integer, primary_key=True)
    siparis_id = db.Column(db.Integer, db.ForeignKey('yeni_siparisler.id'))
    urun_barkod = db.Column(db.String) # Gelen/Giden ürün barkodu?
    urun_adi = db.Column(db.String)
    adet = db.Column(db.Integer)
    birim_fiyat = db.Column(db.Float)
    toplam_fiyat = db.Column(db.Float)
    renk = db.Column(db.String)
    beden = db.Column(db.String)
    urun_gorseli = db.Column(db.String)
    raf_kodu = db.Column(db.String)  # Hangi raftan alındığı



### ----> İSTEDİĞİN GÜNCELLEME BURADA <---- ###
class Degisim(db.Model):
    __tablename__ = 'degisim'
    id = db.Column(db.Integer, primary_key=True)
    degisim_no = db.Column(db.String, unique=True, nullable=False, index=True)
    siparis_no = db.Column(db.String, index=True)
    ad = db.Column(db.String)
    soyad = db.Column(db.String)
    adres = db.Column(db.Text)
    telefon_no = db.Column(db.String)
    degisim_tarihi = db.Column(db.DateTime, default=datetime.utcnow)
    degisim_durumu = db.Column(db.String, index=True)
    kargo_kodu = db.Column(db.String)
    degisim_nedeni = db.Column(db.Text)
    # GÜNCELLENDİ: Tekil ürün alanları kaldırıldı, yerine JSON alanı eklendi.
    urunler_json = db.Column(db.Text, nullable=False)
    musteri_kargo_takip = db.Column(db.String(64), nullable=True)


    def __repr__(self):
        return f"<Degisim {self.degisim_no}>"

# İade Modeli (Bu model ReturnOrder/ReturnProduct ile çakışıyor gibi?)
# Eğer bu kullanılacaksa, ReturnOrder/ReturnProduct kaldırılabilir.
class Return(db.Model):
    """İade bilgilerini tutan tablo"""
    __tablename__ = 'returns'
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.String(50), unique=True, nullable=False, index=True) # Trendyol iade ID
    order_number = db.Column(db.String(50), index=True)
    order_line_id = db.Column(db.String(50), index=True) # İade edilen ürün satır ID
    status = db.Column(db.String(50), index=True) # İade durumu (Created, Accepted, Rejected, Refunded...)
    reason = db.Column(db.String(255)) # İade nedeni
    barcode = db.Column(db.String(100)) # İade edilen ürün barkodu
    product_name = db.Column(db.String(255))
    product_color = db.Column(db.String(50))
    product_size = db.Column(db.String(50))
    quantity = db.Column(db.Integer, default=1) # Genelde 1 olur
    customer_name = db.Column(db.String(100)) # API'den geliyorsa
    address = db.Column(db.Text) # API'den geliyorsa
    create_date = db.Column(db.DateTime) # İade talebi oluşturulma tarihi
    last_modified_date = db.Column(db.DateTime, onupdate=datetime.utcnow) # Son güncelleme
    notes = db.Column(db.Text) # Manuel notlar
    details = db.Column(db.Text) # API'den gelen tüm JSON detayları

    def __repr__(self):
        return f"<Return {self.claim_id}>"

# Kullanıcı Log Modeli
class UserLog(db.Model):
    __tablename__ = 'user_logs'
    id = db.Column(db.Integer, primary_key=True)
    # user_id null olabilir (örn: sistem logları için)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    action = db.Column(db.String(255), nullable=False, index=True)
    details = db.Column(db.Text)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    ip_address = db.Column(db.String(45)) # IPv6 desteği için 45 karakter
    page_url = db.Column(db.String(255)) # Logun oluştuğu sayfa URL'si
    status_code = db.Column(db.Integer, nullable=True) # İşlem sonucu (örn: HTTP status)
    # İlişki
    user = db.relationship('User', backref=db.backref('logs', lazy='dynamic')) # lazy='dynamic' çok sayıda log varsa performansı artırır

# Mevcut Kasa modelini silip bunu yapıştır
# Ana Kasa Modeli - Tüm gelirlerin kaynağı
class AnaKasa(db.Model):
    __tablename__ = 'ana_kasa'
    id = db.Column(db.Integer, primary_key=True)
    bakiye = db.Column(db.Numeric(12, 2), nullable=False, default=0)  # Mevcut bakiye
    guncelleme_tarihi = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)  # naive=UTC
    
    def __repr__(self):
        return f'<AnaKasa {self.id} - Bakiye: {self.bakiye}>'


# Ana Kasa İşlem Geçmişi - Her işlemi kaydet
class AnaKasaIslem(db.Model):
    __tablename__ = 'ana_kasa_islemler'
    id = db.Column(db.Integer, primary_key=True)
    islem_tipi = db.Column(db.String(50), nullable=False)  # 'gelir_eklendi', 'normal_kasaya_aktarildi', 'manuel_ekleme', 'manuel_cikis'
    tutar = db.Column(db.Numeric(12, 2), nullable=False)
    aciklama = db.Column(db.String(500), nullable=False)
    onceki_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    yeni_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    tarih = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    
    # İlişkili kasa kaydı (eğer varsa)
    kasa_id = db.Column(db.Integer, db.ForeignKey('kasa.id'), nullable=True)
    
    kullanici = db.relationship('User', backref=db.backref('ana_kasa_islemleri', lazy='dynamic'))
    kasa_kaydi = db.relationship('Kasa', backref=db.backref('ana_kasa_islemi', uselist=False))
    
    def __repr__(self):
        return f'<AnaKasaIslem {self.id} - {self.islem_tipi}: {self.tutar}>'


class Kasa(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tip = db.Column(db.String(10), nullable=False) # gelir, gider
    aciklama = db.Column(db.String(255), nullable=False)
    tutar = db.Column(db.Numeric(10, 2), nullable=False) # Bu artık BORCUN/ALACAĞIN TOPLAM TUTARI
    kategori = db.Column(db.String(100))
    tarih = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fis_yolu = db.Column(db.String(255))
    
    # Ana Kasadan çekildi mi? (Sadece gelir tipleri için)
    ana_kasadan = db.Column(db.Boolean, default=False, nullable=False)

    # DURUM ARTIK ENUM OLDU
    durum = db.Column(db.Enum(KasaDurum, native_enum=False), default=KasaDurum.ODENMEDI, nullable=False)

    # YENİ: Ödemelerle ilişki kuruyoruz
    odemeler = db.relationship('Odeme', backref='kasa_kaydi', lazy='dynamic', cascade="all, delete-orphan")

    kullanici = db.relationship('User', backref=db.backref('kasa_kayitlari', lazy='dynamic'))

    # Bu iki fonksiyon, ödenen ve kalan tutarı bizim için otomatik hesaplar
    @hybrid_property
    def odenen_tutar(self):
        return sum(odeme.tutar for odeme in self.odemeler)

    @hybrid_property
    def kalan_tutar(self):
        return self.tutar - self.odenen_tutar

    def __repr__(self):
        return f'<Kasa {self.id} - {self.aciklama}>'





# Kasa Kategori modeli - Kategori yönetimi (aynen kalsın)
class KasaKategori(db.Model):
    __tablename__ = 'kasa_kategoriler'
    id = db.Column(db.Integer, primary_key=True)
    kategori_adi = db.Column(db.String(100), nullable=False, unique=True)
    aciklama = db.Column(db.Text, nullable=True)
    renk = db.Column(db.String(7), default='#007bff')  # Hex renk kodu
    aktif = db.Column(db.Boolean, default=True)
    olusturma_tarihi = db.Column(db.DateTime, default=datetime.utcnow)
    olusturan_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    olusturan_kullanici = db.relationship('User', backref='olusturulan_kategoriler')

    def __repr__(self):
        return f"<KasaKategori {self.kategori_adi}>"

        


        # --- GÖREV MODELLERİ (temiz) ---

class TaskTemplate(db.Model):
    __tablename__ = "task_templates"
    id             = db.Column(db.Integer, primary_key=True)
    assignee       = db.Column(db.String(80),  nullable=False)
    assignee_email = db.Column(db.String(120))
    title          = db.Column(db.String(120), nullable=False)
    due_h          = db.Column(db.Integer,      nullable=False, default=11)
    due_m          = db.Column(db.Integer,      nullable=False, default=0)
    weekdays       = db.Column(db.String(20),   nullable=False, default="0,1,2,3,4")
    priority       = db.Column(db.Integer,      nullable=False, default=2)
    proof_required = db.Column(db.Boolean,      nullable=False, default=False)
    active         = db.Column(db.Boolean,      nullable=False, default=True)

    __table_args__ = (
        db.UniqueConstraint("assignee", "title", name="uq_ttpl_assignee_title"),
    )


class Task(db.Model):
    __tablename__ = "tasks"

    id              = db.Column(db.Integer, primary_key=True)
    assignee        = db.Column(db.String(80),  nullable=False)
    assignee_email  = db.Column(db.String(120))
    title           = db.Column(db.String(120), nullable=False)
    date_           = db.Column(db.Date,        nullable=False, index=True)
    due             = db.Column(db.DateTime(timezone=True), nullable=False, index=True)  # klasik due (esnekte yedek)
    priority        = db.Column(db.Integer,     nullable=False, default=2)
    status          = db.Column(db.String(16),  nullable=False, default="bekliyor")
    proof_required  = db.Column(db.Boolean,     nullable=False, default=False)
    proof_url       = db.Column(db.String(300))
    reminded_30     = db.Column(db.Boolean,     nullable=False, default=False)
    reminded_10     = db.Column(db.Boolean,     nullable=False, default=False)

    # --- ESNEK GÖREV alanları ---
    flexible        = db.Column(db.Boolean,     nullable=False, default=True)          # çalışan planlar mı?
    expected_window = db.Column(db.String(12),  nullable=False, default="this_week")   # today|this_week|custom
    sla_latest      = db.Column(db.Date)                                               # en geç gün (opsiyonel)
    acceptance      = db.Column(db.Text)                                               # kabul kriteri (opsiyonel)
    effort          = db.Column(db.Integer,     default=1)                              # iş yükü puanı
    commit_due      = db.Column(db.DateTime(timezone=True), index=True)                 # çalışanın taahhüt ettiği teslim
    commit_at       = db.Column(db.DateTime(timezone=True))                             # taahhüt zamanı

    __table_args__ = (
        db.UniqueConstraint("assignee", "title", "date_", name="uq_tasks_assignee_title_date"),
        db.Index("ix_tasks_assignee_date", "assignee", "date_"),
        db.Index("ix_tasks_commit_due", "commit_due"),
    )




class MasterTask(db.Model):
    __tablename__ = "master_tasks"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.Text)
    default_due_h = db.Column(db.Integer, default=11, nullable=False)
    default_due_m = db.Column(db.Integer, default=0,  nullable=False)
    default_weekdays = db.Column(db.String(20), default="0,1,2,3,4", nullable=False)
    default_priority = db.Column(db.Integer, default=2, nullable=False)
    proof_required = db.Column(db.Boolean, default=False, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)


# ════════════════════════════════════════════════════════════════════
# STOK SENKRONİZASYON SİSTEMİ MODELLERİ
# ════════════════════════════════════════════════════════════════════

class PlatformConfig(db.Model):
    """Platform yapılandırmaları"""
    __tablename__ = 'platform_configs'
    
    id = db.Column(db.Integer, primary_key=True)
    platform = db.Column(db.String(50), unique=True, nullable=False)  # trendyol, idefix, amazon, woocommerce
    is_active = db.Column(db.Boolean, default=True)
    batch_size = db.Column(db.Integer, default=100)
    rate_limit_delay = db.Column(db.Float, default=0.1)
    max_retries = db.Column(db.Integer, default=3)
    last_sync_at = db.Column(db.DateTime)
    sync_interval_minutes = db.Column(db.Integer, default=60)
    extra_config = db.Column(db.JSON, default={})
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SyncSession(db.Model):
    """Senkronizasyon oturumu"""
    __tablename__ = 'sync_sessions'
    
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.String(36), unique=True, nullable=False)
    platform = db.Column(db.String(50), nullable=False)
    status = db.Column(db.String(20), default='pending')
    
    total_products = db.Column(db.Integer, default=0)
    sent_count = db.Column(db.Integer, default=0)
    success_count = db.Column(db.Integer, default=0)
    error_count = db.Column(db.Integer, default=0)
    skipped_count = db.Column(db.Integer, default=0)
    
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    duration_seconds = db.Column(db.Float)
    
    triggered_by = db.Column(db.String(50))
    triggered_by_user = db.Column(db.String(100))
    error_message = db.Column(db.Text)
    
    details = db.relationship('SyncDetail', backref='session', lazy='dynamic', cascade='all, delete-orphan')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    @property
    def progress_percent(self):
        if self.total_products == 0:
            return 0
        return round((self.sent_count / self.total_products) * 100, 1)
    
    @property
    def success_rate(self):
        if self.sent_count == 0:
            return 0
        return round((self.success_count / self.sent_count) * 100, 1)
    
    @staticmethod
    def _utc_to_istanbul(dt):
        """UTC datetime'ı Istanbul saat dilimine çevir"""
        if dt is None:
            return None
        from zoneinfo import ZoneInfo
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ZoneInfo('Europe/Istanbul'))
    
    @staticmethod
    def _format_istanbul(dt):
        """UTC datetime'ı Istanbul saatinde 'HH:MM DD/MM/YYYY' formatına çevir"""
        if dt is None:
            return None
        from zoneinfo import ZoneInfo
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        ist = dt.astimezone(ZoneInfo('Europe/Istanbul'))
        return ist.strftime('%H:%M %d/%m/%Y')
    
    def to_dict(self):
        return {
            'id': self.id, 'session_id': self.session_id, 'platform': self.platform,
            'status': self.status, 'total_products': self.total_products,
            'sent_count': self.sent_count, 'success_count': self.success_count,
            'error_count': self.error_count, 'skipped_count': self.skipped_count,
            'progress_percent': self.progress_percent, 'success_rate': self.success_rate,
            'started_at': self._format_istanbul(self.started_at),
            'completed_at': self._format_istanbul(self.completed_at),
            'duration_seconds': self.duration_seconds, 'triggered_by': self.triggered_by,
            'triggered_by_user': self.triggered_by_user, 'error_message': self.error_message,
            'created_at': self._format_istanbul(self.created_at)
        }


class SyncDetail(db.Model):
    """Senkronizasyon detayı - Her ürün için kayıt"""
    __tablename__ = 'sync_details'
    
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey('sync_sessions.id'), nullable=False)
    
    barcode = db.Column(db.String(100), nullable=False, index=True)
    platform = db.Column(db.String(50), nullable=False)
    
    stock_before = db.Column(db.Integer)
    stock_sent = db.Column(db.Integer, nullable=False)
    
    status = db.Column(db.String(20), default='pending')
    error_message = db.Column(db.Text)
    response_data = db.Column(db.JSON)
    
    sent_at = db.Column(db.DateTime)
    response_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    __table_args__ = (
        db.Index('ix_sync_detail_session_status', 'session_id', 'status'),
        db.Index('ix_sync_detail_barcode_platform', 'barcode', 'platform'),
    )
    
    def to_dict(self):
        return {
            'id': self.id, 'barcode': self.barcode, 'platform': self.platform,
            'stock_before': self.stock_before, 'stock_sent': self.stock_sent,
            'status': self.status, 'error_message': self.error_message,
            'sent_at': self.sent_at.isoformat() if self.sent_at else None
        }


class ShopifyMapping(db.Model):
    """Shopify barkod eşleştirme tablosu - Panel barkodu <-> Shopify variant eşleşmesi"""
    __tablename__ = 'shopify_mappings'

    id = db.Column(db.Integer, primary_key=True)
    barcode = db.Column(db.String(100), nullable=False, index=True)
    shopify_variant_id = db.Column(db.String(100), unique=True, nullable=False)
    shopify_inventory_item_id = db.Column(db.String(100), nullable=False)
    shopify_product_title = db.Column(db.String(500), nullable=True)
    shopify_variant_title = db.Column(db.String(500), nullable=True)
    shopify_sku = db.Column(db.String(200), nullable=True)
    shopify_barcode = db.Column(db.String(200), nullable=True)
    last_stock_sent = db.Column(db.Integer, nullable=True)
    last_sync_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'barcode': self.barcode,
            'shopify_variant_id': self.shopify_variant_id,
            'shopify_inventory_item_id': self.shopify_inventory_item_id,
            'shopify_product_title': self.shopify_product_title,
            'shopify_variant_title': self.shopify_variant_title,
            'shopify_sku': self.shopify_sku,
            'shopify_barcode': self.shopify_barcode,
            'last_stock_sent': self.last_stock_sent,
            'last_sync_at': self.last_sync_at.isoformat() if self.last_sync_at else None,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }



### --- TRENDYOL MÜŞTERİ SORULARI (SORU-CEVAP) ---
# Trendyol Q&A API'sinden 10 sn'de bir çekilen müşteri soruları.
# id = Trendyol'un soru ID'si (upsert anahtarı). raw_json ham API cevabını
# saklar; API'ye yeni alan eklenirse veri kaybolmaz.
class TrendyolQuestion(db.Model):
    __tablename__ = 'trendyol_questions'

    id = db.Column(db.BigInteger().with_variant(db.Integer(), "sqlite"), primary_key=True, autoincrement=False)
    text = db.Column(db.Text, nullable=False)
    user_name = db.Column(db.String(255))
    show_user_name = db.Column(db.Boolean)
    customer_id = db.Column(db.BigInteger)

    product_name = db.Column(db.Text)
    product_main_id = db.Column(db.String(255), index=True)   # model kodu → canlı stok eşleşmesi
    image_url = db.Column(db.Text)
    web_url = db.Column(db.Text)

    status = db.Column(db.String(40), index=True)  # WAITING_FOR_ANSWER / ANSWERED / REJECTED / REPORTED / UNANSWERED
    public = db.Column(db.Boolean)
    reason = db.Column(db.Text)
    report_reason = db.Column(db.Text)
    creation_date = db.Column(db.DateTime(timezone=True), index=True)  # sorunun Trendyol'daki tarihi (UTC)

    # Trendyol'daki aktif cevap
    answer_id = db.Column(db.BigInteger)
    answer_text = db.Column(db.Text)
    answer_date = db.Column(db.DateTime(timezone=True))
    rejected_answer_text = db.Column(db.Text)
    rejected_date = db.Column(db.DateTime(timezone=True))

    # Panel tarafı
    answered_by = db.Column(db.String(120))            # cevabı panelden gönderen kullanıcı
    answered_via_panel_at = db.Column(db.DateTime(timezone=True))

    # AI taslak
    ai_draft = db.Column(db.Text)
    ai_draft_status = db.Column(db.String(20), default='none')  # none|pending|ready|failed
    ai_draft_at = db.Column(db.DateTime(timezone=True))

    raw_json = db.Column(db.Text)
    first_seen_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    last_synced_at = db.Column(db.DateTime(timezone=True))
    # Panel içi arşiv (pazaryerine/müşteriye bir şey gitmez; senkron dokunmaz).
    # Kolonlar additive: scripts/add_soru_arsiv.py
    archived_at = db.Column(db.DateTime(timezone=True))
    archived_by = db.Column(db.String(120))


class ShopifyQuestion(db.Model):
    """gullushoes.com 'Hızlı Soru Sor' widget'ından gelen sorular.

    Tablo oluşturma: trendyol_qna/shopify_qna.py ensure_table_exists (app init'te,
    TrendyolQuestion deseniyle aynı — migration'sız, additive).
    """
    __tablename__ = 'shopify_questions'

    id = db.Column(db.Integer, primary_key=True)
    contact_type = db.Column(db.String(10), nullable=False)   # 'email' | 'phone'
    email = db.Column(db.String(255), default='')
    phone = db.Column(db.String(32), default='')              # 05xxxxxxxxx normalize
    name = db.Column(db.String(120), default='')
    question = db.Column(db.Text, nullable=False)
    page_url = db.Column(db.String(500), default='')
    product_title = db.Column(db.String(300), default='')
    product_sku = db.Column(db.String(120), default='')       # Shopify SKU / model kodu
    product_image = db.Column(db.String(500), default='')     # yalnızca cdn.shopify.com
    status = db.Column(db.String(20), default='new', index=True)  # 'new' | 'answered'
    answer = db.Column(db.Text, default='')
    answered_by = db.Column(db.String(120))                   # cevabı panelden gönderen kullanıcı
    ip = db.Column(db.String(64), default='')
    ai_draft = db.Column(db.Text)
    ai_draft_status = db.Column(db.String(20), default='none')  # none|pending|ready|failed
    ai_draft_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), index=True)
    answered_at = db.Column(db.DateTime(timezone=True))
    # Panel içi arşiv (pazaryerine/müşteriye bir şey gitmez; senkron dokunmaz).
    # Kolonlar additive: scripts/add_soru_arsiv.py
    archived_at = db.Column(db.DateTime(timezone=True))
    archived_by = db.Column(db.String(120))


class InstagramConversation(db.Model):
    """Instagram DM konuşması — /soru-cevap ekranında tek kart = tek müşteri.

    Trendyol/Shopify sorusundan farkı: tek mesaj değil karşılıklı yazışmadır;
    mesajlar InstagramMessage'da tutulur. status müşterinin son mesajı
    cevaplanmadıysa 'new', cevaplandıysa 'answered' olur.

    Tablo oluşturma: trendyol_qna/instagram_dm.py ensure_table_exists (app
    init'te, ShopifyQuestion deseniyle aynı — migration'sız, additive).
    """
    __tablename__ = 'instagram_conversations'

    id = db.Column(db.Integer, primary_key=True)
    igsid = db.Column(db.String(64), unique=True, nullable=False)  # Instagram-scoped müşteri ID'si
    username = db.Column(db.String(120), default='')
    name = db.Column(db.String(160), default='')
    status = db.Column(db.String(20), default='new', index=True)   # 'new' | 'answered'
    last_customer_at = db.Column(db.DateTime(timezone=True), index=True)  # 24 saat penceresi buradan sayılır
    last_message_at = db.Column(db.DateTime(timezone=True), index=True)
    answered_by = db.Column(db.String(120))
    answered_at = db.Column(db.DateTime(timezone=True))
    ai_draft = db.Column(db.Text)
    ai_draft_status = db.Column(db.String(20), default='none')  # none|pending|ready|failed
    ai_draft_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    # Panel içi arşiv (pazaryerine/müşteriye bir şey gitmez; senkron dokunmaz).
    # Kolonlar additive: scripts/add_soru_arsiv.py
    archived_at = db.Column(db.DateTime(timezone=True))
    archived_by = db.Column(db.String(120))


class InstagramMessage(db.Model):
    """Instagram DM konuşmasındaki tek mesaj (gelen veya giden)."""
    __tablename__ = 'instagram_messages'

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('instagram_conversations.id'),
                                nullable=False, index=True)
    mid = db.Column(db.String(400), unique=True, nullable=False)  # Instagram mesaj ID'si (tekilleştirme anahtarı)
    direction = db.Column(db.String(3), nullable=False)           # 'in' | 'out'
    text = db.Column(db.Text, default='')
    attachment_type = db.Column(db.String(40), default='')        # image|video|audio|share|story_mention|...
    attachment_url = db.Column(db.Text, default='')               # yalnızca https; Meta CDN linki geçicidir
    sent_by = db.Column(db.String(120))                           # panelden gönderen kullanıcı (giden mesaj)
    created_at = db.Column(db.DateTime(timezone=True), index=True)


class InstagramAttachment(db.Model):
    """Panelden Instagram konuşmasına gönderilecek / gönderilmiş ek (görsel, video, dosya).

    Dosya static/uploads/instagram/<conversation_id>/ altında durur; Instagram
    görseli/videoyu herkese açık HTTPS adresinden çeker (PUBLIC_BASE_URL), dosyalar
    (pdf vb.) Instagram'da ek olarak desteklenmediği için metne bağlantı olarak girer.
    status 'staged': cevapla birlikte gidecek (AI taslağı bu ekleri görür ve nota
    göre yazar), 'sent': gönderildi.

    Tablo oluşturma: trendyol_qna/instagram_dm.py ensure_table_exists (additive).
    """
    __tablename__ = 'instagram_attachments'

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('instagram_conversations.id'),
                                nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False, default='file')   # image | video | file
    filename = db.Column(db.String(200), nullable=False)               # diskteki ad (uuid.uzantı)
    original_name = db.Column(db.String(255), default='')
    mime = db.Column(db.String(100), default='')
    size = db.Column(db.Integer, default=0)
    note = db.Column(db.String(500), default='')                       # kullanıcının "bu ne" notu (AI için)
    status = db.Column(db.String(10), default='staged', index=True)    # staged | sent
    uploaded_by = db.Column(db.String(120))
    message_mid = db.Column(db.String(400))                            # gönderilince Instagram mesaj ID'si
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    sent_at = db.Column(db.DateTime(timezone=True))


class InstagramComment(db.Model):
    """Instagram gönderi yorumu — /soru-cevap ekranında tek kart = tek yorum.

    Cevap iki mesajdır: asıl cevap yorum sahibine özelden (DM) gider, yorumun
    altına da herkese açık kısa bir not ("özelden yanıtladık") yazılır.

    Tablo oluşturma: trendyol_qna/instagram_dm.py ensure_table_exists (additive).
    """
    __tablename__ = 'instagram_comments'

    id = db.Column(db.Integer, primary_key=True)
    comment_id = db.Column(db.String(64), unique=True, nullable=False)  # Instagram yorum ID'si
    media_id = db.Column(db.String(64), nullable=False, index=True)
    media_caption = db.Column(db.Text, default='')
    media_permalink = db.Column(db.String(500), default='')
    media_thumb = db.Column(db.Text, default='')                  # Meta CDN linki geçicidir
    username = db.Column(db.String(120), default='')
    text = db.Column(db.Text, default='')
    status = db.Column(db.String(20), default='new', index=True)  # 'new' | 'answered' | 'ignored'
    answer = db.Column(db.Text, default='')                       # özelden giden cevap
    public_note = db.Column(db.Text, default='')                  # yorumun altına yazılan not
    answered_by = db.Column(db.String(120))
    answered_at = db.Column(db.DateTime(timezone=True))
    ai_draft = db.Column(db.Text)
    ai_draft_status = db.Column(db.String(20), default='none')    # none|pending|ready|failed
    ai_draft_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), index=True)  # yorumun yazıldığı an
    # Panel içi arşiv (pazaryerine/müşteriye bir şey gitmez; senkron dokunmaz).
    # Kolonlar additive: scripts/add_soru_arsiv.py
    archived_at = db.Column(db.DateTime(timezone=True))
    archived_by = db.Column(db.String(120))


class InstagramMediaProduct(db.Model):
    """Instagram gönderisi ↔ site (Shopify) ürünü bağı.

    Yorumlar ürünü söylemez ("fiyat nedir?"); gönderi bir kez ürüne bağlanır,
    o gönderinin yorumlarına AI taslağı ürünün canlı fiyat/stok/bağlantısıyla
    hazırlanır. confirmed=False → AI önerisi, kullanıcı onayı bekliyor
    (onaysız bağ taslağa fiyat olarak girmez).

    Tablo oluşturma: trendyol_qna/instagram_dm.py ensure_table_exists (additive).
    """
    __tablename__ = 'instagram_media_products'

    id = db.Column(db.Integer, primary_key=True)
    media_id = db.Column(db.String(64), unique=True, nullable=False)
    shopify_product_id = db.Column(db.String(32), nullable=False)
    title = db.Column(db.String(300), default='')
    url = db.Column(db.String(500), default='')
    color = db.Column(db.String(120), default='')      # '' = ürünün tüm renkleri
    confirmed = db.Column(db.Boolean, default=False)
    updated_by = db.Column(db.String(120))
    updated_at = db.Column(db.DateTime(timezone=True))


class MotorOneriLog(db.Model):
    """Akıllı motor öneri geçmişi — geri besleme döngüsü.

    Her analiz koşusunda TUT dışındaki öneriler (DÜŞÜR/TASFİYE) günde bir kez
    kaydedilir. /akilli-motor/oneri-gecmisi bu kayıtları önerinin öncesi ve
    sonrasındaki 30 günün gerçekleşen satış hızıyla karşılaştırır; motorun
    isabet oranı buradan izlenir.

    Tablo oluşturma: scripts/create_motor_oneri_log_table.py (additive,
    idempotent — stock_movement deseniyle aynı).
    """
    __tablename__ = 'motor_oneri_log'

    id = db.Column(db.Integer, primary_key=True)
    # Yerel saat (TZ=Europe/Istanbul): karşılaştıran kod datetime.now()
    # kullanıyor; utcnow karışımı ~3 saatlik kayma yaratır (bkz. geciken
    # siparişler UTC hatası).
    created_at = db.Column(db.DateTime, default=datetime.now, index=True)
    model_kodu = db.Column(db.String(64), nullable=False, index=True)
    renk = db.Column(db.String(128), nullable=False, default='')
    # Satış eşleşmesinde kullanılan DB renk adı (tarife renk adından farklı olabilir)
    eff_renk = db.Column(db.String(128), nullable=False, default='')
    aksiyon = db.Column(db.String(16), nullable=False)          # DÜŞÜR | TASFİYE
    mevcut_fiyat = db.Column(db.Float)
    onerilen_fiyat = db.Column(db.Float)
    onerilen_kademe = db.Column(db.Integer)
    skor = db.Column(db.Float)
    gunluk_satis = db.Column(db.Float)                          # öneri anındaki hız
    stok = db.Column(db.Integer)
    strateji = db.Column(db.String(24))
    tarife_donemi = db.Column(db.String(4))


class AiSohbet(db.Model):
    """AI asistanı sohbet başlığı — kullanıcı başına çoklu sohbet.

    claude_session_id: headless Claude Code oturumu; --resume ile gerçek
    bağlam devamlılığı sağlar (geçmişi prompta metin olarak yapıştırmak yerine).
    Tablo: migrations/versions/add_ai_sohbet.py (additive, idempotent).
    """
    __tablename__ = 'ai_sohbet'

    id = db.Column(db.Integer, primary_key=True)
    kullanici = db.Column(db.String(64), nullable=False, index=True)
    baslik = db.Column(db.String(120), nullable=False, default='Yeni sohbet')
    claude_session_id = db.Column(db.String(64))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)


class AiMesaj(db.Model):
    """AI asistanı sohbet mesajı.

    durum: 'hazir' | 'bekliyor' (arka planda Claude çalışıyor) | 'hata'.
    Asenkron akış: /sor mesajı 'bekliyor' yazar, thread cevabı doldurur,
    frontend /durum/<id> ile yoklar — gunicorn worker'ı bloklanmaz.
    """
    __tablename__ = 'ai_mesaj'

    DURUMLAR = ('hazir', 'bekliyor', 'hata')

    id = db.Column(db.Integer, primary_key=True)
    sohbet_id = db.Column(db.Integer, db.ForeignKey('ai_sohbet.id', ondelete='CASCADE'),
                          nullable=False, index=True)
    rol = db.Column(db.String(16), nullable=False)              # kullanici | asistan
    metin = db.Column(db.Text, nullable=False, default='')
    durum = db.Column(db.String(16), nullable=False, default='hazir')
    # Cevabı üretirken çalıştırılan SON SELECT (Codex motoru). Doluysa cevabın
    # altında "Excel indir" çıkar; sorgu indirme anında ai_readonly ile yeniden
    # çalıştırılır (sohbete beslenen 200 satır sınırı olmadan).
    son_sql = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


# ═══════════════════════════════════════════════════════════════════════
#  FİNANS KASASI — mevcut kasa (AnaKasa/Kasa/KasaKategori) modülünden
#  BAĞIMSIZ, üç hesaplı (Beyazıt / Elde / Banka) yeni kasa.
#  Tablolar additive: scripts/create_finans_tables.py
#  Bakiyenin tek gerçek kaynağı finans_hesap.bakiye; finans_islem satırları
#  o anki snapshot'ı taşır ve silinmez, "iptal" işaretlenir (ters delta).
# ═══════════════════════════════════════════════════════════════════════
class FinansHesap(db.Model):
    __tablename__ = 'finans_hesap'
    id = db.Column(db.Integer, primary_key=True)
    kod = db.Column(db.String(20), nullable=False, unique=True)  # beyazit / elde / banka
    ad = db.Column(db.String(100), nullable=False)
    bakiye = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    sira = db.Column(db.SmallInteger, nullable=False, default=0)
    guncelleme_tarihi = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)  # naive=UTC

    def __repr__(self):
        return f'<FinansHesap {self.kod}: {self.bakiye}>'


class FinansKategori(db.Model):
    __tablename__ = 'finans_kategori'
    id = db.Column(db.Integer, primary_key=True)
    tur = db.Column(db.String(20), nullable=False)  # gelir / kucuk_gider / ana_gider
    ad = db.Column(db.String(100), nullable=False)
    aktif = db.Column(db.Boolean, nullable=False, default=True)
    sira = db.Column(db.SmallInteger, nullable=False, default=0)
    olusturma_tarihi = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    olusturan_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    __table_args__ = (UniqueConstraint('tur', 'ad', name='uq_finans_kategori_tur_ad'),)

    gider_adlari = db.relationship('FinansGiderAdi', backref='kategori', lazy='dynamic')

    def __repr__(self):
        return f'<FinansKategori {self.tur}/{self.ad}>'


class FinansGiderAdi(db.Model):
    """Küçük gider kategorisi altındaki hazır gider adları (Çay, Kargo poşeti...)."""
    __tablename__ = 'finans_gider_adi'
    id = db.Column(db.Integer, primary_key=True)
    kategori_id = db.Column(db.Integer, db.ForeignKey('finans_kategori.id'), nullable=False)
    ad = db.Column(db.String(150), nullable=False)
    varsayilan_tutar = db.Column(db.Numeric(12, 2), nullable=True)
    aktif = db.Column(db.Boolean, nullable=False, default=True)
    olusturma_tarihi = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC

    __table_args__ = (UniqueConstraint('kategori_id', 'ad', name='uq_finans_gider_adi_kat_ad'),)

    def __repr__(self):
        return f'<FinansGiderAdi {self.ad}>'


class FinansAnaGiderKalem(db.Model):
    """Aylık veya haftalık tekrar eden düzenli ödeme."""
    __tablename__ = 'finans_ana_gider_kalem'
    id = db.Column(db.Integer, primary_key=True)
    ad = db.Column(db.String(150), nullable=False, unique=True)
    kategori_id = db.Column(db.Integer, db.ForeignKey('finans_kategori.id'), nullable=True)
    varsayilan_tutar = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    varsayilan_hesap_kodu = db.Column(db.String(20), nullable=True)  # elde / banka
    baslangic_donem = db.Column(db.String(7), nullable=False)  # 'YYYY-MM'
    bitis_donem = db.Column(db.String(7), nullable=True)
    siklik = db.Column(db.String(10), nullable=False, default='aylik', server_default='aylik')
    ilk_odeme_tarihi = db.Column(db.Date, nullable=True)  # haftalık takvimin ilk günü
    tutar_degisken = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    calisan_cari_id = db.Column(db.Integer, db.ForeignKey('finans_cari.id'), nullable=True)
    calisan_cari = db.relationship('FinansCari', foreign_keys=[calisan_cari_id])
    aktif = db.Column(db.Boolean, nullable=False, default=True)
    sira = db.Column(db.SmallInteger, nullable=False, default=0)
    notlar = db.Column(db.Text, nullable=True)
    olusturma_tarihi = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    olusturan_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    kategori = db.relationship('FinansKategori', backref=db.backref('ana_gider_kalemleri', lazy='dynamic'))

    def __repr__(self):
        return f'<FinansAnaGiderKalem {self.ad}>'


class FinansIslem(db.Model):
    """Birleşik kayıt defteri: gelir, küçük gider, ana gider ödemesi ve transfer bacakları."""
    __tablename__ = 'finans_islem'
    id = db.Column(db.Integer, primary_key=True)
    hesap_id = db.Column(db.Integer, db.ForeignKey('finans_hesap.id'), nullable=False)
    tur = db.Column(db.String(20), nullable=False)  # gelir / kucuk_gider / ana_gider / transfer_cikis / transfer_giris
    yon = db.Column(db.SmallInteger, nullable=False)  # +1 artış, -1 azalış
    tutar = db.Column(db.Numeric(12, 2), nullable=False)
    onceki_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    yeni_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    tarih = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # naive=UTC (işlem tarihi)
    aciklama = db.Column(db.String(500), nullable=True)
    kategori_id = db.Column(db.Integer, db.ForeignKey('finans_kategori.id'), nullable=True)
    gider_adi_id = db.Column(db.Integer, db.ForeignKey('finans_gider_adi.id'), nullable=True)
    kalem_id = db.Column(db.Integer, db.ForeignKey('finans_ana_gider_kalem.id'), nullable=True)
    donem = db.Column(db.String(10), nullable=True)  # aylık: YYYY-MM; haftalık: planlanan YYYY-MM-DD
    transfer_grup = db.Column(PG_UUID(as_uuid=True), nullable=True)  # transferin iki bacağını bağlar
    iptal = db.Column(db.Boolean, nullable=False, default=False)
    iptal_tarihi = db.Column(db.DateTime, nullable=True)  # naive=UTC
    iptal_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    iptal_neden = db.Column(db.String(255), nullable=True)
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    olusturma_tarihi = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # naive=UTC

    hesap = db.relationship('FinansHesap', backref=db.backref('islemler', lazy='dynamic'))
    kategori = db.relationship('FinansKategori', foreign_keys=[kategori_id])
    gider_adi = db.relationship('FinansGiderAdi', foreign_keys=[gider_adi_id])
    kalem = db.relationship('FinansAnaGiderKalem', foreign_keys=[kalem_id])
    kullanici = db.relationship('User', foreign_keys=[kullanici_id],
                                backref=db.backref('finans_islemleri', lazy='dynamic'))
    iptal_kullanici = db.relationship('User', foreign_keys=[iptal_kullanici_id])

    @property
    def delta(self):
        return self.tutar * self.yon

    def __repr__(self):
        return f'<FinansIslem {self.id} {self.tur} {self.yon * self.tutar}>'


# ── Finans: Cari hesaplar (tedarikçi / müşteri defteri) ─────────────────────
# bakiye = "bizim borcumuz": pozitif → biz ona borçluyuz, negatif → o bize borçlu (alacak).
# Kasa bağlantılı hareketler (odeme/tahsilat) finans_islem satırıyla çift yönlü bağlıdır.
class FinansCari(db.Model):
    __tablename__ = 'finans_cari'
    id = db.Column(db.Integer, primary_key=True)
    ad = db.Column(db.String(150), nullable=False, unique=True)
    tur = db.Column(db.String(20), nullable=False, default='tedarikci')  # tedarikci / musteri / diger
    telefon = db.Column(db.String(50), nullable=True)
    notlar = db.Column(db.Text, nullable=True)
    para_birimi = db.Column(db.String(3), nullable=False, default='TRY', server_default='TRY')  # TRY / USD
    bakiye = db.Column(db.Numeric(12, 2), nullable=False, default=0)  # carinin para biriminde
    aktif = db.Column(db.Boolean, nullable=False, default=True)
    olusturma_tarihi = db.Column(db.DateTime, default=datetime.utcnow)  # naive=UTC
    guncelleme_tarihi = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    olusturan_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    def __repr__(self):
        return f'<FinansCari {self.ad}: {self.bakiye}>'


class FinansCalisanHakedis(db.Model):
    """Bir çalışanın bir dönemlik hak edişi; nakit ödemelerinden bağımsızdır."""
    __tablename__ = 'finans_calisan_hakedis'
    id = db.Column(db.Integer, primary_key=True)
    kalem_id = db.Column(db.Integer, db.ForeignKey('finans_ana_gider_kalem.id'), nullable=False)
    donem = db.Column(db.String(10), nullable=False)
    tutar = db.Column(db.Numeric(12, 2), nullable=True)  # None: değişken tutar henüz belirlenmedi
    kalem = db.relationship('FinansAnaGiderKalem')
    __table_args__ = (UniqueConstraint('kalem_id', 'donem', name='uq_finans_calisan_hakedis'),)


class FinansCariHareket(db.Model):
    __tablename__ = 'finans_cari_hareket'
    id = db.Column(db.Integer, primary_key=True)
    cari_id = db.Column(db.Integer, db.ForeignKey('finans_cari.id'), nullable=False)
    tur = db.Column(db.String(20), nullable=False)  # alim / odeme / satis / tahsilat
    yon = db.Column(db.SmallInteger, nullable=False)  # +1 borcumuz artar, -1 borcumuz azalır
    tutar = db.Column(db.Numeric(12, 2), nullable=False)
    onceki_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    yeni_bakiye = db.Column(db.Numeric(12, 2), nullable=False)
    tarih = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # naive=UTC
    aciklama = db.Column(db.String(500), nullable=True)
    islem_id = db.Column(db.Integer, db.ForeignKey('finans_islem.id'), nullable=True)  # kasa bağı
    kur = db.Column(db.Numeric(12, 4), nullable=True)  # USD cari kasa bağında: 1 $ = kur ₺ (islem.tutar = tutar×kur)
    hakedis_id = db.Column(db.Integer, db.ForeignKey('finans_calisan_hakedis.id'), nullable=True)
    odeme_anahtari = db.Column(db.String(36), nullable=True, unique=True)
    hakedis = db.relationship('FinansCalisanHakedis', backref='hareketler')
    iptal = db.Column(db.Boolean, nullable=False, default=False)
    iptal_tarihi = db.Column(db.DateTime, nullable=True)
    iptal_kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    kullanici_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    olusturma_tarihi = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    cari = db.relationship('FinansCari', backref=db.backref('hareketler', lazy='dynamic'))
    islem = db.relationship('FinansIslem', foreign_keys=[islem_id],
                            backref=db.backref('cari_hareket', uselist=False))
    kalemler = db.relationship('FinansCariKalem', backref='hareket', cascade='all, delete-orphan',
                               order_by='FinansCariKalem.id')
    kullanici = db.relationship('User', foreign_keys=[kullanici_id])
    iptal_kullanici = db.relationship('User', foreign_keys=[iptal_kullanici_id])

    def __repr__(self):
        return f'<FinansCariHareket {self.id} {self.tur} {self.yon * self.tutar}>'


class FinansCariKalem(db.Model):
    """Mal girişi / satış hareketinin dökümü (ne aldık: ad, adet, birim fiyat)."""
    __tablename__ = 'finans_cari_kalem'
    id = db.Column(db.Integer, primary_key=True)
    hareket_id = db.Column(db.Integer, db.ForeignKey('finans_cari_hareket.id'), nullable=False)
    ad = db.Column(db.String(200), nullable=False)
    adet = db.Column(db.Numeric(12, 2), nullable=False, default=1)
    birim_fiyat = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    tutar = db.Column(db.Numeric(12, 2), nullable=False, default=0)

    def __repr__(self):
        return f'<FinansCariKalem {self.ad} x{self.adet}>'


# ──────────────────────────────────────────────────────────────────────────────
# Sipariş Hazırla — Telefon Eşlik (QR ile eşleşen telefon, PC ekranının canlı aynası)
# Mantık hazirla_telefon.py'de. Tablolar additive; scripts/add_hazirla_telefon.py ile açılır.
# ──────────────────────────────────────────────────────────────────────────────
class HazirlaEslesme(db.Model):
    """PC'deki sipariş hazırla ekranı ile telefon arasındaki eşleşme (QR oturumu).

    durum: bekliyor (QR üretildi, okutulmadı) → bagli → kapandi | suresi_doldu
    aktif_payload: PC'nin yazdığı anlık ekran görüntüsü (JSON; sipariş + kalemler + okutma durumları)
    surum: payload her değiştiğinde artar; telefon yalnız sürüm değişince yeniden çizer.
    """
    __tablename__ = 'hazirla_eslesme'
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(32), unique=True, nullable=False, index=True)
    pc_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    telefon_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    # Cihaz anahtarları: QR üretilirken PC'ye, QR okutulurken telefona verilir; her istek bununla
    # doğrulanır → aynı hesabın başka cihazı/sekmesi eşleşme kimliğini bilse de erişemez.
    pc_anahtar = db.Column(db.String(64), nullable=True)
    telefon_anahtar = db.Column(db.String(64), nullable=True)
    durum = db.Column(db.String(16), nullable=False, default='bekliyor', index=True)
    kapanma_sebebi = db.Column(db.String(32), nullable=True)   # pc_kes | telefon_kes | pc_kapandi | yeni_qr | hareketsizlik
    aktif_order_number = db.Column(db.String(50), nullable=True)
    aktif_payload = db.Column(db.Text, nullable=True)
    surum = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)   # naive=UTC
    bagli_at = db.Column(db.DateTime, nullable=True)
    son_islem_at = db.Column(db.DateTime, nullable=True)        # hareketsizlik sayacı (okutma / sipariş değişimi)
    pc_son_gorulme_at = db.Column(db.DateTime, nullable=True)   # PC sayfası son ne zaman sordu
    kapandi_at = db.Column(db.DateTime, nullable=True)

    pc_user = db.relationship('User', foreign_keys=[pc_user_id])
    telefon_user = db.relationship('User', foreign_keys=[telefon_user_id])

    def __repr__(self):
        return f"<HazirlaEslesme {self.id} {self.durum} pc={self.pc_user_id} tel={self.telefon_user_id}>"


class HazirlaOkutma(db.Model):
    """Telefondan gelen okutma olayı; PC sayfası sırayla çeker ve kendi kutusuna yazar."""
    __tablename__ = 'hazirla_okutma'
    id = db.Column(db.Integer, primary_key=True)
    eslesme_id = db.Column(db.Integer, db.ForeignKey('hazirla_eslesme.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    tip = db.Column(db.String(8), nullable=False)        # raf | urun
    kalem = db.Column(db.Integer, nullable=False, default=0)   # ürün kartı sırası (loop.index0)
    adet = db.Column(db.Integer, nullable=False, default=0)    # kutu barkodu sırası (q)
    deger = db.Column(db.String(128), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    islendi_at = db.Column(db.DateTime, nullable=True)

    def __repr__(self):
        return f"<HazirlaOkutma {self.id} {self.tip} {self.deger}>"
