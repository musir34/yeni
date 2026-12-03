# -*- coding: utf-8 -*-

import os
import json
import time  # 🔧 time.time() için eklendi
from dotenv import load_dotenv
load_dotenv()
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo  # 🔧 Timezone için eklendi

from flask import Flask, request, url_for, redirect, flash, session, render_template
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from werkzeug.routing import BuildError
from flask_login import LoginManager, current_user
from archive import format_turkish_date_filter
from models import db, User, CentralStock  # OrderCreated içerden import edilecek
from logger_config import app_logger as logger
from cache_config import cache
from flask_restx import Api
from routes import register_blueprints
from user_logs import log_user_action
from celery_app import init_celery
from sqlalchemy import text
from trendyol_api import SUPPLIER_ID, API_KEY, API_SECRET
from apscheduler.schedulers.background import BackgroundScheduler  # <-- DOĞRU YER

# ──────────────────────────────────────────────────────────────────────────────
# Platform-safe lock import (Unix: fcntl, Windows: msvcrt+tempfile)
# ──────────────────────────────────────────────────────────────────────────────
try:
    import fcntl  # Unix
except ImportError:
    fcntl = None
    import msvcrt  # Windows
    import tempfile

# ──────────────────────────────────────────────────────────────────────────────
# Flask Uygulaması
# ──────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)

env = os.getenv('FLASK_ENV', 'development')
app.config.from_object(
    __import__('config').config_map.get(env, __import__('config').DevelopmentConfig)
)

# >>>>>> BURAYA EKLENDİ (register_blueprints'ten önce) <<<<<<
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app.config.setdefault('UPLOAD_FOLDER', os.path.join(BASE_DIR, 'uploads', 'receipts'))
app.config.setdefault('ALLOWED_IMAGE_EXTENSIONS', {'png', 'jpg', 'jpeg', 'webp', 'heic', 'heif'})
app.config.setdefault('MAX_CONTENT_LENGTH', 10 * 1024 * 1024)  # 10 MB
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
# <<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<

import platform, os, time
from zoneinfo import ZoneInfo

# Türkiye saati için timezone ayarı
os.environ['TZ'] = 'Europe/Istanbul'
if platform.system() in ('Linux', 'Darwin'):  # Windows'ta tzset yok
    try:
        time.tzset()
    except Exception:
        pass

# İstanbul timezone objesi
IST = ZoneInfo("Europe/Istanbul")

app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv("DATABASE_URL")
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Jinja filtre kaydı
app.add_template_filter(format_turkish_date_filter, name='turkce_tarih')

# Saat dilimi filtresi: naive(UTC varsay) / tz-aware datetime → Europe/Istanbul
# Kullanım: {{ dt | ist }}  veya  {{ dt | ist('%H:%M') }}
from time_utils import fmt_ist as _fmt_ist
app.add_template_filter(_fmt_ist, name='ist')

cache.init_app(app)
db.init_app(app)
CORS(app)
celery = init_celery(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login_logout.login"

logger.info("Veritabanı bağlantı ayarı yüklendi: %s", "evet" if os.getenv("DATABASE_URL") else "hayır")

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

# ──────────────────────────────────────────────────────────────────────────────
# JINJA FİLTRELERİ
# ──────────────────────────────────────────────────────────────────────────────
@app.template_filter('from_json')
def from_json(value):
    try:
        return json.loads(value) if value else {}
    except Exception:
        return {}

def format_datetime_filter(value, format='full'):
    """Türkiye saati ile tarih formatı"""
    from weather_service import get_istanbul_time
    dt = get_istanbul_time()
    
    aylar = ["Ocak","Şubat","Mart","Nisan","Mayıs","Haziran","Temmuz","Ağustos","Eylül","Ekim","Kasım","Aralık"]
    gunler = ["Pazartesi","Salı","Çarşamba","Perşembe","Cuma","Cumartesi","Pazar"]
    
    if format == 'full':
        return f"{dt.day} {aylar[dt.month - 1]} {dt.year}, {gunler[dt.weekday()]} - {dt.strftime('%H:%M:%S')}"
    elif format == 'short':
        return f"{dt.strftime('%d.%m.%Y %H:%M')}"
    elif format == 'time':
        return f"{dt.strftime('%H:%M:%S')}"
    else:
        return f"{dt.strftime('%d/%m/%Y')}"

app.jinja_env.filters['format_datetime'] = format_datetime_filter
app.jinja_env.filters['format_date'] = format_turkish_date_filter

# ──────────────────────────────────────────────────────────────────────────────
# Blueprint & API
# ──────────────────────────────────────────────────────────────────────────────
register_blueprints(app)

# Idefix Blueprint
from idefix.idefix_routes import idefix_bp
app.register_blueprint(idefix_bp)

# AI Asistanı Blueprint (salt-okunur DB sorgulayan panel içi asistan)
from ai_asistan.blueprint import ai_asistan_bp
app.register_blueprint(ai_asistan_bp)

# Ürün Yükleme Blueprint (AI destekli Trendyol ürün açma)
from urun_yukleme.routes import urun_yukleme_bp
app.register_blueprint(urun_yukleme_bp)

# Agentation görsel geri bildirim çubuğu (yalnız sahip + 2FA görür)
from agentation_cubugu import agentation_bp
app.register_blueprint(agentation_bp)

# 🔎 Sipariş audit log: tablo + event listener'lar
try:
    from order_audit import ensure_table_exists as _audit_ensure, install_listeners as _audit_install
    with app.app_context():
        _audit_ensure()
    _audit_install()
except Exception as _e:
    import logging as _logging
    _logging.getLogger(__name__).exception("[ORDER_AUDIT] init başarısız: %s", _e)

# 🔐 Sayfa yetkileri: users.is_owner + kullanici_sayfa_yetki garantisi (kataloğu sayfa_yetki.py)
try:
    from sayfa_yetki import ensure_schema as _yetki_ensure
    with app.app_context():
        _yetki_ensure()
except Exception as _e:
    import logging as _logging
    _logging.getLogger(__name__).exception("[SAYFA-YETKI] init başarısız: %s", _e)

# 💬 Trendyol Soru-Cevap: tablo garantisi
try:
    from trendyol_qna.qna_service import ensure_table_exists as _qna_ensure
    with app.app_context():
        _qna_ensure()
except Exception as _e:
    import logging as _logging
    _logging.getLogger(__name__).exception("[QNA] init başarısız: %s", _e)

# 🛍️ Shopify site soruları: tablo garantisi
try:
    from trendyol_qna.shopify_qna import ensure_table_exists as _shq_ensure
    with app.app_context():
        _shq_ensure()
except Exception as _e:
    import logging as _logging
    _logging.getLogger(__name__).exception("[SHOPIFY-QNA] init başarısız: %s", _e)

# 📷 Instagram DM: tablo garantisi
try:
    from trendyol_qna.instagram_dm import ensure_table_exists as _ig_ensure
    with app.app_context():
        _ig_ensure()
except Exception as _e:
    import logging as _logging
    _logging.getLogger(__name__).exception("[INSTAGRAM] init başarısız: %s", _e)

# 🔥 Stok Senkronizasyon Blueprint

# >>> Forecast cache fonksiyonlarını blueprint yüklendikten sonra import et
try:
    # Eğer uretim_oneri blueprint'in kök dizindeyse:
    from uretim_oneri import forecast_worker_loop, rebuild_daily_sales
except Exception:
    # routes paketinde ise:
    from routes.uretim_oneri import forecast_worker_loop, rebuild_daily_sales

@app.route('/')
def index():
    return redirect(url_for('home.home'))

api = Api(app, title='Güllü Shoes API', version='1.0', doc='/docs')

def custom_url_for(endpoint, **values):
    try:
        return url_for(endpoint, **values)
    except BuildError:
        if '.' not in endpoint:
            for blueprint in app.blueprints.values():
                try:
                    return url_for(f"{blueprint.name}.{endpoint}", **values)
                except BuildError:
                    continue
        raise BuildError(endpoint, values, method=None)

app.jinja_env.globals['url_for'] = custom_url_for

# 🔐 Sayfa yetkileri: menü görünürlüğü = açılabilirlik (sayfa_yetki.py kataloğu)
from sayfa_yetki import kullanici_erisebilir as _sayfa_erisebilir, istek_engelli_sayfa as _istek_engelli_sayfa, menu_sayfalari as _menu_sayfalari
from sayfa_yetki_routes import sayfa_yetki_bp
app.jinja_env.globals['sayfa_erisebilir'] = _sayfa_erisebilir
app.jinja_env.globals['menu_sayfalari'] = _menu_sayfalari
app.register_blueprint(sayfa_yetki_bp)

# ──────────────────────────────────────────────────────────────────────────────
# Request log & Basit auth kalkanı
# ──────────────────────────────────────────────────────────────────────────────
@app.before_request
def log_request():
    if request.path.startswith('/static/'):
        return
    if request.path.startswith('/api/') or request.path.startswith('/agent/api/'):
        return  # API isteklerini loglama
    try:
        endpoint_name = request.endpoint or 'bilinmeyen'
        log_user_action(
            action=f'PAGE_VIEW: {endpoint_name}',
            details={
                'yol': request.path,
                'metod': request.method
            },
            force_log=True
        )
    except Exception as e:
        logger.error(f"Log kaydedilemedi: {e}")

@app.before_request
def check_authentication():
    if (request.path.startswith('/enhanced_product_label')
        or request.path.startswith('/static/')
        or request.path.startswith('/api/')
        or request.path.startswith('/agent/api/')
        or request.path.startswith('/health')):
        return None

    # 2FA dahil tüm auth akışı sayfaları — bunlar giriş sürecinin parçası
    allowed = [
        'login_logout.login','login_logout.register','login_logout.static',
        'login_logout.verify_totp','login_logout.setup_totp','login_logout.logout',
        'qr_utils.generate_qr_labels_pdf',
        'health.health_check','enhanced_label.advanced_label_editor',
        'enhanced_label.enhanced_product_label'
    ]

    app.permanent_session_lifetime = timedelta(days=30)

    # 1) Giriş yapmamışsa login'e yönlendir
    if request.endpoint not in allowed and not current_user.is_authenticated:
        flash('Lütfen giriş yapınız.', 'danger')
        return redirect(url_for('login_logout.login'))

    # 2) Giriş yapmış ama 2FA doğrulanmamışsa → TOTP sayfasına yönlendir
    if (request.endpoint not in allowed
        and current_user.is_authenticated
        and not session.get('totp_verified')):
        flash('İki adımlı doğrulama gereklidir.', 'warning')
        return redirect(url_for('login_logout.verify_totp'))


@app.before_request
def check_sayfa_yetkisi():
    """Sayfa yetkisi: rol varsayılanı ± kişiye özel istisna (sayfa_yetki.py).
    check_authentication ile aynı muafiyetler; giriş/2FA yoksa oraya bırakır. Katalog dışı
    endpoint'ler dokunulmaz. Hata → engelleme yok (panel yetki modülü yüzünden kapanmaz)."""
    if (request.path.startswith('/enhanced_product_label')
        or request.path.startswith('/static/')
        or request.path.startswith('/api/')
        or request.path.startswith('/agent/api/')
        or request.path.startswith('/health')):
        return None
    if not current_user.is_authenticated or not session.get('totp_verified'):
        return None
    try:
        sayfa = _istek_engelli_sayfa()
    except Exception:
        logger.error("Sayfa yetkisi kontrolü başarısız, istek serbest bırakıldı", exc_info=True)
        return None
    if sayfa is None:
        return None
    logger.warning(f"Yetkisiz sayfa isteği - Kullanıcı: {current_user.username}, Sayfa: {sayfa.kod}, Yol: {request.path}")
    if request.headers.get('X-Requested-With') or request.is_json or request.accept_mimetypes.best == 'application/json':
        return {'success': False, 'error': f'Bu sayfaya erişim yetkiniz yok: {sayfa.ad}'}, 403
    flash(f'Bu sayfaya erişim yetkiniz yok: {sayfa.ad}', 'warning')
    return redirect(url_for('home.home'))

# ──────────────────────────────────────────────────────────────────────────────
# Global Error Handlers
# ──────────────────────────────────────────────────────────────────────────────
@app.errorhandler(404)
def not_found_error(error):
    """404 - Sayfa Bulunamadı"""
    # Static dosyalar için loglama yapma (gereksiz spam'i önler)
    if not request.path.startswith('/static/'):
        logger.warning(f"404 Hatası - Yol: {request.path}, IP: {request.remote_addr}")
    if request.path.startswith('/api/') or request.path.startswith('/agent/api/'):
        return {'error': 'Endpoint bulunamadı', 'path': request.path}, 404
    return render_template('errors/404.html'), 404

@app.errorhandler(403)
def forbidden_error(error):
    """403 - Yetkisiz Erişim"""
    logger.warning(f"403 Hatası - Kullanıcı: {current_user.username if current_user.is_authenticated else 'Anonim'}, Yol: {request.path}")
    if request.path.startswith('/api/') or request.path.startswith('/agent/api/'):
        return {'error': 'Bu işlem için yetkiniz yok', 'path': request.path}, 403
    return render_template('errors/403.html'), 403

@app.errorhandler(500)
def internal_error(error):
    """500 - Sunucu Hatası"""
    import uuid
    error_id = str(uuid.uuid4())[:8]
    logger.error(f"500 Hatası [ID: {error_id}] - Yol: {request.path}, Kullanıcı: {current_user.username if current_user.is_authenticated else 'Anonim'}", exc_info=True)
    db.session.rollback()  # Veritabanı işlemini geri al
    if request.path.startswith('/api/') or request.path.startswith('/agent/api/'):
        return {'error': 'Sunucu hatası oluştu', 'error_id': error_id}, 500
    return render_template('errors/500.html', error_id=error_id), 500

@app.errorhandler(Exception)
def handle_exception(error):
    """Tüm yakalanmamış hataları yakala"""
    import uuid
    error_id = str(uuid.uuid4())[:8]
    
    # 404, 403, 500 gibi HTTP hataları için özel handler'ları kullan
    if hasattr(error, 'code'):
        if error.code == 404:
            return not_found_error(error)
        elif error.code == 403:
            return forbidden_error(error)
        elif error.code == 500:
            return internal_error(error)
    
    # Diğer tüm hatalar için genel handler
    logger.error(f"Beklenmeyen Hata [ID: {error_id}] - Yol: {request.path}, Tip: {type(error).__name__}, Mesaj: {str(error)}", exc_info=True)
    db.session.rollback()
    
    if request.path.startswith('/api/') or request.path.startswith('/agent/api/'):
        return {
            'error': 'Beklenmeyen bir hata oluştu',
            'error_id': error_id,
            'type': type(error).__name__
        }, 500
    return render_template('errors/500.html', error_id=error_id), 500

# ──────────────────────────────────────────────────────────────────────────────
# Favicon Route
# ──────────────────────────────────────────────────────────────────────────────
@app.route('/favicon.ico')
def favicon():
    """Favicon için özel route"""
    from flask import send_from_directory
    return send_from_directory(
        os.path.join(app.root_path, 'static'),
        'favicon.ico',
        mimetype='image/vnd.microsoft.icon'
    )

# ──────────────────────────────────────────────────────────────────────────────
# İşlevler: İade Çekme • Sipariş Çekme • Stok Push
# ──────────────────────────────────────────────────────────────────────────────
def fetch_and_save_returns():
    with app.app_context():
        try:
            from iade_islemleri import fetch_data_from_api, save_to_database
            # İade talebi günler sonra Accepted olabilir. Son 1 günü çekmek eski
            # kaydın durumunu güncelleyemiyordu; 60 günlük pencere upsert edilir.
            data = fetch_data_from_api(datetime.now() - timedelta(days=60), datetime.now())
            if data:
                save_to_database(data, db.session)
        except Exception as e:
            logger.warning(f"İade çekme hatası: {e}")

def pull_orders_job():
    """Siparişleri Trendyol'dan çeker (Created rezervleri sistemde güncellenir)."""
    with app.app_context():
        try:
            # Stale cache'i temizle — toggle değişikliği farklı worker/request'te
            # commit edilmiş olabilir, session expire ile taze veriyi oku
            db.session.expire_all()
            from models import PlatformConfig
            cfg = PlatformConfig.query.filter_by(platform='order_pull').first()
            if cfg and not cfg.is_active:
                logger.info("[ORDER-PULL] Otomatik sipariş çekme devre dışı, atlanıyor.")
                return
            from order_service import fetch_trendyol_orders_async
            asyncio.run(fetch_trendyol_orders_async())
        except Exception as e:
            logger.error(f"pull_orders_job hata: {e}", exc_info=True)


def pull_qna_job():
    """Trendyol'dan cevap bekleyen müşteri sorularını çeker (10 sn'de bir, hafif tur)."""
    with app.app_context():
        try:
            from trendyol_qna.qna_service import quick_poll
            quick_poll()
        except Exception as e:
            logger.error(f"pull_qna_job hata: {e}", exc_info=True)


def pull_instagram_dm_job():
    """Instagram konuşmalarını çeker (yalnız INSTAGRAM_POLL=1 ise; asıl yol webhook)."""
    if str(os.getenv("INSTAGRAM_POLL", "0")).lower() not in ("1", "true", "yes"):
        return
    with app.app_context():
        try:
            from trendyol_qna.instagram_dm import sync_conversations
            sync_conversations()
        except Exception as e:
            logger.error(f"pull_instagram_dm_job hata: {e}", exc_info=True)


def pull_instagram_comments_job():
    """Instagram gönderi yorumlarını çeker (yalnız INSTAGRAM_COMMENTS=1 ise)."""
    if str(os.getenv("INSTAGRAM_COMMENTS", "0")).lower() not in ("1", "true", "yes"):
        return
    with app.app_context():
        try:
            from trendyol_qna.instagram_dm import sync_comments
            sync_comments()
        except Exception as e:
            logger.error(f"pull_instagram_comments_job hata: {e}", exc_info=True)


def instagram_token_job():
    """Instagram erişim anahtarını (60 gün ömürlü) süresi dolmadan yeniler."""
    with app.app_context():
        try:
            from trendyol_qna.instagram_dm import refresh_token_if_needed
            refresh_token_if_needed()
        except Exception as e:
            logger.error(f"instagram_token_job hata: {e}", exc_info=True)


def qna_reconcile_job():
    """Soru statülerini geniş pencerede (14 gün, tüm statüler) mutabakata alır."""
    with app.app_context():
        try:
            from trendyol_qna.qna_service import sync_questions
            sync_questions(days=14)
        except Exception as e:
            logger.error(f"qna_reconcile_job hata: {e}", exc_info=True)


def reconcile_orders_job():
    """Aktif tablolarda takılı kalan eski siparişleri Trendyol'da gerçek statüsüne göre senkronlar."""
    with app.app_context():
        try:
            from order_service import reconcile_active_orders_async
            asyncio.run(reconcile_active_orders_async())
        except Exception as e:
            logger.error(f"reconcile_orders_job hata: {e}", exc_info=True)


# ──────────────────────────────────────────────────────────────────────────────
# Forecast cache wrapper'ları (app context ile)
# ──────────────────────────────────────────────────────────────────────────────
def _run_fcache_loop():
    with app.app_context():
        # 14 günlük cache, her döngüde 50 barkod
        forecast_worker_loop(days=14, batch=50)

def _nightly_rebuild():
    with app.app_context():
        # DailySales gece güvenlik senkronu (son 30 gün)
        rebuild_daily_sales(days=30)

# ──────────────────────────────────────────────────────────────────────────────
# Zamanlayıcı (ENV kontrollü) — ÇEK (0dk) ↔ PUSHA (2dk) ping-pong + iade cron + forecast jobs
# ──────────────────────────────────────────────────────────────────────────────
scheduler = BackgroundScheduler(
    timezone="Europe/Istanbul",
    job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 60}
)

# ENV bayrakları
# DISABLE_JOBS=1  -> tüm job'lar kapalı (local test için birebir)
# DISABLE_JOBS_IDS=pull_orders -> seçili job'lar kapalı (virgülle ayır)
ENABLE_JOBS = str(os.getenv("DISABLE_JOBS", "0")).lower() not in ("1", "true", "yes")
DISABLED_IDS = set([s.strip() for s in os.getenv("DISABLE_JOBS_IDS", "").split(",") if s.strip()])

# Gunicorn veya zorla çalıştırma bayrağı
is_gunicorn = "gunicorn" in os.environ.get("SERVER_SOFTWARE", "").lower() \
              or "GUNICORN_CMD_ARGS" in os.environ
force_sched = os.getenv("FORCE_SCHEDULER", "0").lower() in ("1", "true", "yes")

# Eski satırın yerine bu satırı kullan:
is_main_proc = force_sched or is_gunicorn or (not app.debug) or (os.getenv("WERKZEUG_RUN_MAIN") == "true")

# Çoklu worker’da yalnız 1 süreç scheduler/push çalıştırsın (leader lock)
_leader_fd = None          # Unix
_leader_handle = None      # Windows

def become_leader(lock_path=None):
    """
    Unix: fcntl ile non-blocking file lock
    Windows: msvcrt.locking ile lock
    """
    global _leader_fd, _leader_handle

    if os.name == "nt":  # Windows
        if lock_path is None:
            lock_path = os.path.join(tempfile.gettempdir(), "gullupanel_leader.lock")
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        if not os.path.exists(lock_path):
            open(lock_path, "wb").close()
        try:
            _leader_handle = open(lock_path, "r+b")
            msvcrt.locking(_leader_handle.fileno(), msvcrt.LK_NBLCK, 1)  # 1 byte lock
            return True
        except OSError:
            if _leader_handle:
                try: _leader_handle.close()
                except: pass
                _leader_handle = None
            return False

    # Unix (Linux/macOS)
    lock_path = lock_path or "/tmp/gullupanel_leader.lock"
    _leader_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(_leader_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, OSError):
        try: os.close(_leader_fd)
        except: pass
        _leader_fd = None
        return False

def _add_job_safe(func, *, trigger, id, **kw):
    if id in DISABLED_IDS:
        logger.info(f"Job disabled by DISABLE_JOBS_IDS: {id}")
        return
    scheduler.add_job(func, trigger=trigger, id=id, **kw)

def schedule_jobs():
    now = datetime.now()

    def _finans_calisan_hakedis_job():
        with app.app_context():
            from finans_calisan_service import hakedisleri_isle
            hakedisleri_isle()

    _add_job_safe(
        _finans_calisan_hakedis_job,
        trigger='interval', id='finans_calisan_hakedis', hours=1,
        next_run_time=now + timedelta(minutes=2)
    )

    # ÇEK: hemen başla, her 4 dk
    _add_job_safe(
        pull_orders_job,
        trigger='interval',
        id="pull_orders",
        minutes=4,
        next_run_time=now
    )

    # İade: her gece 23:50
    _add_job_safe(
        fetch_and_save_returns,
        trigger='cron',
        id="pull_returns_daily",
        hour=23,
        minute=50,
        # Deploy/restart sonrasında geçmiş durumları bir kez hemen iyileştir.
        next_run_time=now + timedelta(minutes=1)
    )

    # >>> Sipariş mutabakatı: her 3 saatte bir
    # Normal sync tarihsiz çalışır ve Trendyol v2 yalnızca son ~7 günü döndürür;
    # pencereden sonra iptal/UnSupplied/teslim olan eski aktif siparişler tabloda
    # takılı kalır. Bu job onları orderNumber ile (tarih penceresinden bağımsız)
    # sorgulayıp gerçek statüsüne taşır.
    _add_job_safe(
        reconcile_orders_job,
        trigger='interval',
        id="reconcile_orders",
        hours=3,
        next_run_time=now + timedelta(minutes=5)
    )

    # >>> Trendyol Soru-Cevap: 10 sn'de bir hafif poll (limit: 1000 istek/dk, biz 6/dk)
    _add_job_safe(
        pull_qna_job,
        trigger='interval',
        id="pull_qna",
        seconds=10,
        next_run_time=now + timedelta(seconds=20)
    )

    # >>> Soru-Cevap mutabakatı: 3 saatte bir tüm statüler (reddedilen cevap,
    # süre dolan, Trendyol tarafında değişen statüler yakalanır)
    _add_job_safe(
        qna_reconcile_job,
        trigger='interval',
        id="qna_reconcile",
        hours=3,
        next_run_time=now + timedelta(minutes=3)
    )

    # >>> Instagram DM yoklaması: dakikada bir (INSTAGRAM_POLL=1 değilse boş döner)
    _add_job_safe(
        pull_instagram_dm_job,
        trigger='interval',
        id="pull_instagram_dm",
        seconds=60,
        next_run_time=now + timedelta(seconds=45)
    )

    # >>> Instagram gönderi yorumları: 2 dakikada bir (INSTAGRAM_COMMENTS=1 değilse boş döner)
    _add_job_safe(
        pull_instagram_comments_job,
        trigger='interval',
        id="pull_instagram_comments",
        seconds=120,
        next_run_time=now + timedelta(seconds=75)
    )

    # >>> Instagram erişim anahtarı yenileme: günde bir kontrol
    _add_job_safe(
        instagram_token_job,
        trigger='interval',
        id="instagram_token",
        hours=24,
        next_run_time=now + timedelta(minutes=7)
    )

    # >>> Forecast cache worker: her 10 saniye
    _add_job_safe(
        _run_fcache_loop,
        trigger='interval',
        id="fcache_loop",
        seconds=30
    )

    # >>> DailySales gece rebuild: her gece 03:10
    _add_job_safe(
        _nightly_rebuild,
        trigger='cron',
        id="daily_sales_rebuild",
        hour=3,
        minute=10
    )

    # >>> sync_details gece temizliği: her gece 03:40 (SYNC_DETAY_SAKLAMA_GUN, varsayılan 7 günden eskiler)
    # 17 Ekim 2026: temizliksiz tablo 41 GB'a çıkıp diski doldurdu (panel + iade köprüsü düştü).
    def _sync_detay_temizlik_job():
        with app.app_context():
            from stock_sync.temizlik import temizlik_isi
            temizlik_isi()

    _add_job_safe(
        _sync_detay_temizlik_job,
        trigger='cron',
        id="sync_detay_temizlik",
        hour=3,
        minute=40
    )

    # >>> Stok Sync: 3 dakikada bir (Idefix hariç)
    # Önceden 15 dk idi — overselling penceresini küçültmek için 3 dk'ya indirildi.
    from stock_sync.service import auto_sync_platforms_except_idefix

    def _stock_sync_job():
        with app.app_context():
            auto_sync_platforms_except_idefix()

    _add_job_safe(
        _stock_sync_job,
        trigger='interval',
        id="stock_sync_auto",
        minutes=3,
        next_run_time=now + timedelta(minutes=2)  # İlk çalışma 2 dk sonra
    )

    # >>> Shopify Stok Sağlık İzleme: her 6 saatte bir
    from stock_sync.health_monitor import run_all_checks as _stock_health_checks

    def _stock_health_job():
        with app.app_context():
            _stock_health_checks()

    _add_job_safe(
        _stock_health_job,
        trigger='interval',
        id="stock_sync_health_monitor",
        hours=6,
        next_run_time=now + timedelta(minutes=10)  # İlk çalışma 10 dk sonra
    )

    # >>> Shopify fiyat takibi: site fiyatı = Trendyol müşteri fiyatı − 100 TL (15 dakikada bir)
    def _shopify_price_follow_job():
        with app.app_context():
            from shopify_site.shopify_price_compare import price_compare_service
            if price_compare_service.is_configured():
                price_compare_service.follow_trendyol_prices()

    _add_job_safe(
        _shopify_price_follow_job,
        trigger='interval',
        id="shopify_price_follow",
        minutes=15,
        next_run_time=now + timedelta(minutes=12)
    )

    # >>> Stoksuz bekleyen siparişler — günlük hatırlatma maili (her gün 09:00)
    def _stock_shortage_reminder_job():
        with app.app_context():
            from stock_alert_service import send_periodic_reminder
            send_periodic_reminder()

    _add_job_safe(
        _stock_shortage_reminder_job,
        trigger='cron',
        id="stock_shortage_reminder",
        hour=9,
        minute=0
    )

    # >>> İptal-eğilimli listeleme tamponu: her 24 saatte bir
    # Son 30 günde >=2 iptali olan ürünlere ekstra listeleme tamponu uygular (son-adet
    # yarışı iptallerini azaltır); artık eğilimli olmayan OTOMATİK kayıtları temizler.
    # Elle (auto=False) override'lara dokunmaz. İlk çalışma başlangıçtan 15 dk sonra.
    def _listing_policy_refresh_job():
        with app.app_context():
            try:
                from models import db, StockListingPolicy
                StockListingPolicy.__table__.create(bind=db.engine, checkfirst=True)
                from stock_sync.listing_policy import refresh_policies
                res = refresh_policies()
                logger.info(f"[LISTING-POLICY] günlük güncelleme: {res}")
            except Exception:
                logger.exception("[LISTING-POLICY] refresh job hatası (yutuldu)")

    _add_job_safe(
        _listing_policy_refresh_job,
        trigger='interval',
        id="listing_policy_refresh",
        hours=24,
        next_run_time=now + timedelta(minutes=15)
    )

    # >>> Üretim modu — web sitesi (Shopify) siparişleri: her 5 dakikada bir
    # Site siparişleri panele tablo olarak inmediğinden Trendyol sync'indeki
    # üretim yakalama onları görmüyordu (site siparişinde mail gitmiyordu).
    # Bu job beklemedeki site siparişlerini tarayıp uretim_siparis kaydı +
    # abone maili atar; dedupe/raf önceliği uretim_modu içinde.
    def _uretim_shopify_job():
        with app.app_context():
            from uretim_modu import isle_shopify_siparisler
            isle_shopify_siparisler()

    _add_job_safe(
        _uretim_shopify_job,
        trigger='interval',
        id="uretim_shopify_orders",
        minutes=5,
        next_run_time=now + timedelta(minutes=4)
    )

    # >>> WhatsApp gecikme bildirimleri: 08:00–20:00 arası saat başı
    # Süresi dolmak üzere (4 saatten az) ve dolmuş siparişleri çalışanlara bildirir;
    # her sipariş her tür için bir kez gider (dedupe whatsapp_gecikme içinde).
    def _whatsapp_gecikme_job():
        with app.app_context():
            from whatsapp_gecikme import gecikme_bildir
            gecikme_bildir()

    _add_job_safe(
        _whatsapp_gecikme_job,
        trigger='cron',
        id="whatsapp_gecikme",
        hour='8-20',
        minute=0
    )

    # >>> MNG giden gönderi (değişim / manuel / site siparişi) — MNG_OTOMATIK_GONDERI=1 iken
    # Shopify yeni siparişleri 5 dk'da bir taranıp sipariş açılır; takip işi 5 dk'da bir
    # bekleyenleri yeniden dener, açılmış siparişlerin barkodunu alır (MNG iki aşama kuralı),
    # açık gönderileri 20 dk'da bir sorar, kaynak statüsünü düşürür.
    def _mng_shopify_job():
        with app.app_context():
            from mng_kargo.shopify_tarama import yeni_siparisleri_tara
            yeni_siparisleri_tara()

    def _mng_takip_job():
        with app.app_context():
            from mng_kargo.servis import takip_isi
            takip_isi()

    _add_job_safe(
        _mng_shopify_job,
        trigger='interval',
        id="mng_shopify_gonderi",
        minutes=5,
        next_run_time=now + timedelta(minutes=3)
    )
    _add_job_safe(
        _mng_takip_job,
        trigger='interval',
        id="mng_takip",
        minutes=5,
        next_run_time=now + timedelta(minutes=2)
    )

    # >>> WooCommerce sipariş senkronizasyonu: her 10 dakika - DEVRE DIŞI
    # _add_job_safe(
    #     sync_woo_orders_background,
    #     trigger='interval',
    #     id="woo_sync_orders",
    #     minutes=10,
    #     next_run_time=now + timedelta(minutes=1)  # 1 dk sonra başlasın
    # )

# ENV ve liderlik kontrolü
_leader_ok = False
if ENABLE_JOBS and is_main_proc:
    _leader_ok = become_leader()
    if _leader_ok:
        scheduler.start()
        schedule_jobs()
        logger.info("Scheduler started (ENABLE_JOBS=on, leader ok).")
    else:
        logger.info("Scheduler NOT started (ENABLE_JOBS=on, leader=false)")
else:
    logger.info(
        "Scheduler NOT started (ENABLE_JOBS=%s, is_main_proc=%s, leader=%s)",
        ENABLE_JOBS, is_main_proc, _leader_ok
    )

# ──────────────────────────────────────────────────────────────────────────────
# DB bağlantı testi
# ──────────────────────────────────────────────────────────────────────────────
with app.app_context():
    try:
        with db.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        print("✅ Neon veritabanına bağlantı başarılı!")
        print("✅ Veritabanı tabloları kontrol edildi (migrate ile yönetiliyor)")
    except Exception as e:
        print(f"❌ Veritabanı bağlantı hatası: {str(e)[:50]}...")
        print("⚠️ Uygulama veritabanısız modda başlatılıyor")

# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    debug_mode = os.environ.get('FLASK_DEBUG', 'False') == 'True'
    default_port = 443 if os.getenv("APP_ENV", "development") == "production" else 8080
    port = int(os.getenv("PORT", str(default_port)))

    if os.environ.get("RUN_DB_SETUP") == "True":
        try:
            from db_setup import run_setup
            run_setup()
        except Exception as e:
            logger.warning(f"Veritabanı kurulumu sırasında hata: {e}")

    print("Uygulama başlatılıyor...")

    app_env = os.getenv("APP_ENV", "development")

    try:
        app.run(host='0.0.0.0', port=port, debug=debug_mode, use_reloader=False)
    except Exception as e:
        print(f"Başlatma hatası: {e}")
        import traceback
        traceback.print_exc()
