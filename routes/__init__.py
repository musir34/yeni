"""
Central blueprint registration for the Flask app.
"""
def register_blueprints(app):
    # Import blueprint objects
    from siparisler import siparisler_bp
    from product_service import product_service_bp
    from claims_service import claims_service_bp
    from order_service import order_service_bp
    from update_service import update_service_bp
    from archive import archive_bp
    from order_list_service import order_list_service_bp
    from login_logout import login_logout_bp
    from degisim import degisim_bp
    from home import home_bp
    from get_products import get_products_bp
    from all_orders_service import all_orders_service_bp
    from new_orders_service import new_orders_service_bp, qr_utils_bp
    from processed_orders_service import processed_orders_service_bp
    from iade_islemleri import iade_islemleri
    from siparis_fisi import siparis_fisi_bp
    from stock_report import stock_report_bp
    from user_logs import user_logs_bp
    from stock_management import stock_management_bp
    from commission_update_routes import commission_update_bp
    from product_label import product_label_bp
    from image_manager import image_manager_bp
    from routes.common.health import health_bp
    from kasa import kasa_bp
    from raf_sistemi import raf_bp
    from rapor_gir import rapor_gir_bp
    from profit import profit_bp
    from canli_panel import canli_panel_bp
    from siparis_hazirla import siparis_hazirla_bp
    from shopify_site import shopify_bp  # 🛍️ SHOPIFY API SİSTEMİ
    from amazon import amazon_bp  # 🛍️ AMAZON SP-API SİSTEMİ
    from hepsiburada import hb_bp  # 🟠 HEPSİBURADA ENTEGRASYONU
    from stock_sync.routes import stock_sync_bp  # 📦 STOK SENKRONİZASYON SİSTEMİ
    from gizli_ozellikler import gizli_ozellikler_bp  # 🔒 GİZLİ ÖZELLİKLER
    from komisyon_tarife import komisyon_tarife_bp  # 📊 KOMİSYON TARİFE (liste API'si hala kullanılıyor)
    from akilli_motor import akilli_motor_bp  # 🧠 AKILLI KOMİSYON MOTORU
    from flas_indirim import flas_indirim_bp  # ⚡ FLAŞ İNDİRİM MOTORU
    from agent_api import agent_api  # 🤖 OPENCLAW AGENT API
    from order_audit_routes import order_audit_bp  # 🔎 SİPARİŞ İZ SÜRME
    from siparis_zaman import siparis_zaman_bp  # 🕒 SİPARİŞ ZAMAN ÇİZGİSİ
    from trendyol_qna import qna_bp  # 💬 TRENDYOL SORU-CEVAP
    from trendyol_qna.shopify_qna import shopify_q_bp  # 🛍️ SHOPIFY SİTE SORULARI (public intake)
    from trendyol_qna.instagram_dm import instagram_bp  # 📷 INSTAGRAM DM (public webhook)
    from uretim_routes import uretim_bp  # 🏭 ÜRETİM MODU
    from takip_notu import takip_bp  # 📌 TAKİP NOTLARI
    from kargo_degistir import kargo_degistir_bp  # 🚚 KARGO FİRMASI DEĞİŞTİRME
    from siparis_notu import siparis_notu_bp  # 📝 SİPARİŞ NOTLARI
    from hazirla_telefon import hazirla_telefon_bp  # 📱 SİPARİŞ HAZIRLA — TELEFON EŞLİK
    from kargo_mutabakat import kargo_mutabakat_bp  # 🚚 KARGO MUTABAKAT
    from mng_kargo.routes import kargo_gonderi_bp  # 🚚 MNG GİDEN GÖNDERİLER
    from mng_kargo.shopify_webhook import shopify_webhook_bp  # 🚚 SHOPIFY SİPARİŞ WEBHOOK (public, MNG tutar/etiket)
    from iade_yonetimi import iade_yonetimi_bp  # 📦 SİTE İADE YÖNETİMİ
    from gelen_yorumlar import gelen_yorumlar_bp  # 💬 GELEN YORUMLAR (Güllü Yorum, salt okunur)
    from giden_epostalar import giden_epostalar_bp  # ✉️ GİDEN E-POSTALAR (Güllü Posta + Güllü Yorum, salt okunur)
    from whatsapp_baglanti import whatsapp_baglanti_bp  # 📱 WHATSAPP COEXISTENCE BAĞLANTISI
    from whatsapp_webhook import whatsapp_webhook_bp  # 📱 WHATSAPP WEBHOOK (public, Coexistence şartı)
    from whatsapp_duyuru import whatsapp_duyuru_bp  # 📣 WHATSAPP DUYURU
    from finans import finans_bp  # 💰 FİNANS KASASI (üç hesaplı yeni kasa)
    from alissa.routes import alissa_bp  # 👞 MUHAMMET ALİSSA HESABI
    from tek_adet_teyit_routes import tek_adet_teyit_bp  # 🔎 TEK ADET RAF TEYİDİ

    # Register all blueprints
    for bp in [
        siparisler_bp,
        product_service_bp,
        claims_service_bp,
        # Sipariş listesi route'ları eski order_service route'larıyla aynı URL'leri
        # paylaşıyor; canonical liste blueprint'i önce kaydedilmeli.
        order_list_service_bp,
        order_service_bp,
        update_service_bp,
        archive_bp,
        login_logout_bp,
        degisim_bp,
        home_bp,
        get_products_bp,
        all_orders_service_bp,
        new_orders_service_bp,
        qr_utils_bp,
        processed_orders_service_bp,
        iade_islemleri,
        siparis_fisi_bp,
        stock_report_bp,
        user_logs_bp,
        stock_management_bp,
        commission_update_bp,
        product_label_bp,
        image_manager_bp,
        health_bp,
        raf_bp,
        kasa_bp,
        rapor_gir_bp,
        profit_bp,
        canli_panel_bp,
        siparis_hazirla_bp,
        shopify_bp,  # 🛍️ SHOPIFY API SİSTEMİ
        amazon_bp,  # 🛍️ AMAZON SP-API SİSTEMİ
        hb_bp,  # 🟠 HEPSİBURADA ENTEGRASYONU
        stock_sync_bp,  # 📦 STOK SENKRONİZASYON SİSTEMİ
        gizli_ozellikler_bp,  # 🔒 GİZLİ ÖZELLİKLER
        komisyon_tarife_bp,  # 📊 KOMİSYON TARİFE OPTİMİZASYONU
        akilli_motor_bp,  # 🧠 AKILLI KOMİSYON MOTORU
        flas_indirim_bp,  # ⚡ FLAŞ İNDİRİM MOTORU
        agent_api,  # 🤖 OPENCLAW AGENT API
        order_audit_bp,  # 🔎 SİPARİŞ İZ SÜRME
        siparis_zaman_bp,  # 🕒 SİPARİŞ ZAMAN ÇİZGİSİ
        qna_bp,  # 💬 TRENDYOL SORU-CEVAP
        shopify_q_bp,  # 🛍️ SHOPIFY SİTE SORULARI (public intake)
        instagram_bp,  # 📷 INSTAGRAM DM (public webhook)
        uretim_bp,  # 🏭 ÜRETİM MODU
        takip_bp,  # 📌 TAKİP NOTLARI
        kargo_degistir_bp,  # 🚚 KARGO FİRMASI DEĞİŞTİRME
        siparis_notu_bp,  # 📝 SİPARİŞ NOTLARI
        hazirla_telefon_bp,  # 📱 SİPARİŞ HAZIRLA — TELEFON EŞLİK
        kargo_mutabakat_bp,  # 🚚 KARGO MUTABAKAT
        kargo_gonderi_bp,  # 🚚 MNG GİDEN GÖNDERİLER
        shopify_webhook_bp,  # 🚚 SHOPIFY SİPARİŞ WEBHOOK (public, MNG tutar/etiket)
        iade_yonetimi_bp,  # 📦 SİTE İADE YÖNETİMİ
        gelen_yorumlar_bp,  # 💬 GELEN YORUMLAR (Güllü Yorum, salt okunur)
        giden_epostalar_bp,  # ✉️ GİDEN E-POSTALAR (Güllü Posta + Güllü Yorum, salt okunur)
        whatsapp_baglanti_bp,  # 📱 WHATSAPP COEXISTENCE BAĞLANTISI
        whatsapp_webhook_bp,  # 📱 WHATSAPP WEBHOOK (public, Coexistence şartı)
        whatsapp_duyuru_bp,  # 📣 WHATSAPP DUYURU
        finans_bp,  # 💰 FİNANS KASASI
        alissa_bp,  # 👞 MUHAMMET ALİSSA HESABI
        tek_adet_teyit_bp,  # 🔎 TEK ADET RAF TEYİDİ
    ]:
        app.register_blueprint(bp)
