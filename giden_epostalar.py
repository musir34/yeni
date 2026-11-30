# giden_epostalar.py — ✉️ Giden E-postalar sayfası (Gelen Yorumlar'ın kardeşi)
# Mağazanın müşterilere gönderdiği bütün e-postalar tek ekranda: Güllü Posta (hoş geldin, geri çağırma,
# yeni model) + Güllü Yorum (yorum isteği, hatırlatma). Veri iki SQLite dosyasından SALT OKUNUR gelir
# (giden_epostalar_service); panel hiçbir şeye yazmaz, e-posta göndermez, Shopify'a gitmez.
from __future__ import annotations

from datetime import date, datetime

from flask import Blueprint, render_template, request, session

from login_logout import login_required, roles_required
from gelen_yorumlar import _sayfa_no
from giden_epostalar_service import TURLER, _tam, gunluk, oku, suz
from logger_config import app_logger as logger

giden_epostalar_bp = Blueprint('giden_epostalar_bp', __name__)

SAYFA_BOYU = 50  # brif: gönderim listesi sayfa başına 50


def _gun(deger) -> date | None:
    try:
        return datetime.strptime(deger or '', '%Y-%m-%d').date()
    except ValueError:
        return None


@giden_epostalar_bp.route('/giden-epostalar', methods=['GET'])
@login_required
@roles_required('admin')
def giden_epostalar_page():
    # Tam adres yalnız rolü 'admin' olana (Komutan kararı 2026-11-27). Sayfa yetkisi istisnayla başka role
    # açılmış olsa bile o kullanıcıya servis maskeli veri döndürür; tam adres yanıtına hiç girmez.
    yonetici = session.get('role') == 'admin'
    veri = oku(yonetici=yonetici)
    for kaynak, mesaj in veri.hatalar:
        logger.warning(f"[GIDEN-EPOSTALAR] {kaynak} verisine ulaşılamadı: {mesaj}")
    tur = request.args.get('tur') if request.args.get('tur') in TURLER else None
    bas, bit = _gun(request.args.get('bas')), _gun(request.args.get('bit'))
    satirlar = suz(veri.gonderimler, tur=tur, bas=bas, bit=bit)
    satir_toplam = len(satirlar)
    sayfa_toplam = max(1, -(-satir_toplam // SAYFA_BOYU))
    sayfa = min(_sayfa_no(request.args.get('sayfa')), sayfa_toplam)
    satirlar = satirlar[(sayfa - 1) * SAYFA_BOYU:sayfa * SAYFA_BOYU]
    return render_template('giden_epostalar.html', veri=veri, ozet=veri.ozet, satirlar=satirlar,
                           turler=TURLER, tur=tur, bas=bas, bit=bit,
                           # 120 dönem ≈ 10 yıl: tarih taşmasın diye üst sınır
                           gunluk=gunluk(veri.gonderimler, sayfa=min(max(0, _tam(request.args.get('gunluk'))), 120)),
                           hatali_kaynaklar=[k for k, _ in veri.hatalar],
                           satir_toplam=satir_toplam, sayfa=sayfa, sayfa_toplam=sayfa_toplam)
