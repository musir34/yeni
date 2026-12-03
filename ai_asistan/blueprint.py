"""
AI Asistanı — Flask blueprint.

Panel içindeki sohbet kutusundan gelen soruyu, sunucuda headless çalışan
Claude Code'a (Max aboneliğiyle giriş yapılmış) iletir. Claude Code, salt-okunur
PostgreSQL MCP üzerinden veritabanını sorgulayıp Türkçe cevap döner.

MİMARİ (2026-07-10 revizyonu):
- Çoklu sohbet: kullanıcı başına ai_sohbet/ai_mesaj tabloları (JSON dosya yerine DB).
- ASENKRON cevap: /sor mesajı DB'ye yazar, Claude'u arka plan thread'inde başlatır
  ve anında döner; frontend /durum/<id> ile yoklar. Böylece gunicorn worker'ı
  90+ sn bloklanmaz → worker timeout kaynaklı "sunucu hatası" (502) biter.
- Bağlam: geçmişi prompta metin olarak yapıştırmak yerine claude --resume
  <session_id> ile gerçek oturum devamlılığı (sohbet başına session_id saklanır).
- Model: opus (premium cevap kalitesi).

GÜVENLİK:
- Terminal/keyfi komut YOK. Sadece 'sor' endpoint'i var.
- Claude Code yalnızca postgres MCP'nin salt-okunur 'query' aracını kullanabilir
  (--allowedTools ile beyaz listelenmiş).
- Veritabanı bağlantısı ai_readonly rolüyle → yazma fiziksel olarak imkânsız.
- login_required → sadece panele girmiş kullanıcılar sorabilir.
- Sohbet erişiminde sahiplik kontrolü (başkasının sohbet_id'si → 404).
- ANTHROPIC_API_KEY ortamdan TEMİZLENİR → abonelik kullanılır, API faturası oluşmaz.
"""
import json
import os
import re
import shutil
import subprocess
import threading
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    session,
)
from flask_login import current_user, login_required

from models import db, AiSohbet, AiMesaj

ai_asistan_bp = Blueprint("ai_asistan", __name__, url_prefix="/ai-asistan")


@ai_asistan_bp.before_request
def _iki_adim_kalkani():
    """
    Derinlemesine savunma: app-level check_authentication zaten 2FA'sız
    istekleri yönlendiriyor; burada blueprint seviyesinde de kesiyoruz ki
    global kalkanda bir gedik açılsa bile AI endpoint'leri (DB erişimli!)
    2FA doğrulanmadan ASLA çalışmasın.
    """
    if not _tam_dogrulanmis_mi():
        abort(403)

# Bu dosyanın bulunduğu klasör: .mcp.json burada.
BASE_DIR = Path(__file__).resolve().parent
# İş bilgisi: Obsidian vault klasöründeki tüm notlar (yoksa IS_KURALLARI.md'ye düş).
VAULT_DIR = BASE_DIR / "vault"
IS_KURALLARI = BASE_DIR / "IS_KURALLARI.md"
# Eski (dosya tabanlı) sohbet geçmişi — ilk listelemede DB'ye bir kez içeri alınır.
GECMIS_DIR = BASE_DIR / "gecmis"

# Sadece bu araca izin ver: postgres MCP'nin salt-okunur sorgu aracı.
ALLOWED_TOOLS = "mcp__gulludb__query"

# Widget'ı yalnızca bu rollere göster.
YONETICI_ROLLER = ("admin", "manager")

# Güvenlik sınırları
QUERY_TIMEOUT_SN = 240         # Claude Code'a verilen azami süre (asenkron: worker bloklanmaz)
MAX_SORU_UZUNLUK = 2000        # aşırı uzun promptları reddet
MAX_SOHBET_LISTE = 50          # geçmiş listesinde gösterilecek azami sohbet
BASLIK_UZUNLUK = 60            # sohbet başlığı = ilk sorunun ilk N karakteri

# Dosya ekleri (Excel/CSV/PDF): içerik sunucuda metne çevrilip soruya iliştirilir.
# Motorlar diskten dosya OKUYAMAZ (claude --allowedTools yalnız DB sorgusu,
# codex salt-okunur sandbox) — dosya diske de yazılmaz, bellekte işlenir.
DOSYA_UZANTILAR = {".xlsx", ".csv", ".pdf"}
# Görsel ekler (2026-10-14): metne çevrilemez, model görür. Soru başına geçici
# klasöre yazılır; Claude'a YALNIZ o klasör için Read izni + --add-dir, Codex'e -i
# ile verilir; cevap üretilince klasör silinir (gorsel_klasoru_sil).
GORSEL_UZANTILAR = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
GORSEL_IMZALAR = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8")   # uzantı sahte olmasın
MAX_DOSYA_SAYISI = 3
MAX_DOSYA_BOYUT = 10 * 1024 * 1024   # dosya başına 10 MB
MAX_DOSYA_METIN = 20000              # dosya başına prompta girecek azami karakter
MAX_EXCEL_SATIR = 300                # Excel sayfası başına azami satır
MAX_PDF_SAYFA = 30                   # PDF'ten okunacak azami sayfa

CLAUDE_MODEL = "opus"          # premium cevap kalitesi (abonelik dahilinde)

# Hangi AI motoru çalışsın: 'claude' (varsayılan) veya 'codex'. .env ile değiştirilir;
# sorun çıkarsa AI_MOTOR=claude ile tek satırda geri dönülür.
AI_MOTOR = (os.getenv("AI_MOTOR") or "claude").strip().lower()
# Boş bırakılırsa codex kendi yapılandırmasındaki varsayılan modeli kullanır.
CODEX_MODEL = (os.getenv("CODEX_MODEL") or "").strip()


def _tam_dogrulanmis_mi() -> bool:
    """
    Kullanıcı girişi TAMAMLAMIŞ mı: login + 2FA (TOTP) doğrulaması.
    Rol bilgisi session'a 2FA'dan ÖNCE yazıldığı için tek başına role
    bakmak yeterli değil — widget/endpoint'ler 2FA ekranına sızmasın.
    """
    try:
        if not current_user.is_authenticated:
            return False
    except Exception:
        return False
    return bool(session.get("totp_verified"))


def _yonetici_mi() -> bool:
    """Aktif kullanıcı tam doğrulanmış (login + 2FA) yönetici mi?"""
    return _tam_dogrulanmis_mi() and session.get("role") in YONETICI_ROLLER


def _kullanici_id() -> str:
    """Sohbet sahipliği için güvenli kullanıcı kimliği (yalnızca alfanümerik)."""
    try:
        ham = str(current_user.get_id() or "anon")
    except Exception:
        ham = "anon"
    return "".join(ch for ch in ham if ch.isalnum()) or "anon"


def _sohbet_getir(sohbet_id: int) -> AiSohbet:
    """Sohbeti sahiplik kontrolüyle getir; başkasının sohbeti → 404."""
    sohbet = db.session.get(AiSohbet, sohbet_id)
    if sohbet is None or sohbet.kullanici != _kullanici_id():
        abort(404)
    return sohbet


def _eski_json_ice_al(uid: str) -> None:
    """
    Eski dosya tabanlı geçmişi (gecmis/<uid>.json) bir kez DB'ye taşı.
    Başarılı taşımada dosya .imported uzantısına alınır; hata asistanı durdurmaz.
    """
    eski = GECMIS_DIR / f"{uid}.json"
    if not eski.is_file():
        return
    try:
        mesajlar = json.loads(eski.read_text(encoding="utf-8"))
        if mesajlar:
            sohbet = AiSohbet(kullanici=uid, baslik="Eski sohbet")
            db.session.add(sohbet)
            db.session.flush()
            for m in mesajlar:
                db.session.add(AiMesaj(
                    sohbet_id=sohbet.id,
                    rol=m.get("rol") or "asistan",
                    metin=m.get("metin") or "",
                    durum="hazir",
                ))
            db.session.commit()
        eski.rename(eski.with_suffix(".json.imported"))
    except Exception:
        db.session.rollback()
        current_app.logger.exception("[AI-ASISTAN] eski JSON geçmişi içeri alınamadı")


def _claude_bin() -> str | None:
    """
    'claude' çalıştırılabilirinin tam yolunu bul.
    systemd servisleri dar PATH ile çalışır ve ~/.bashrc'yi okumaz; bu yüzden
    interaktif shell'de bulunan 'claude' serviste bulunamaz. Sırayla dene:
    1) CLAUDE_BIN env değişkeni (en güvenilir — .env'de ayarla)
    2) PATH'te 'claude'
    3) Bilinen kurulum konumları
    """
    env_bin = os.getenv("CLAUDE_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin

    found = shutil.which("claude")
    if found:
        return found

    for aday in (
        Path.home() / ".local/bin/claude",
        Path("/usr/local/bin/claude"),
        Path("/usr/bin/claude"),
        Path.home() / ".npm-global/bin/claude",
    ):
        if aday.is_file():
            return str(aday)
    return None


def _codex_bin() -> str | None:
    """
    'codex' çalıştırılabilirinin tam yolunu bul (_claude_bin ile aynı mantık).
    """
    env_bin = os.getenv("CODEX_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin

    found = shutil.which("codex")
    if found:
        return found

    for aday in (
        Path.home() / ".local/bin/codex",
        Path("/usr/local/bin/codex"),
        Path("/usr/bin/codex"),
        Path.home() / ".npm-global/bin/codex",
    ):
        if aday.is_file():
            return str(aday)
    return None


def _codex_env() -> dict:
    """
    Codex alt süreci için ortam: abonelik (codex login) kullanılsın diye
    OPENAI_API_KEY temizlenir; üst süreçten sızan CODEX_* oturum/sandbox
    değişkenleri de (CODEX_BIN, CODEX_HOME hariç) alt sürecin sandbox'ını
    bozmasın diye atılır.
    """
    return {
        k: v for k, v in os.environ.items()
        if not (k.startswith("OPENAI")
                or (k.startswith("CODEX") and k not in ("CODEX_BIN", "CODEX_HOME")))
    }


def _codex_ciktisi_coz(stdout: str) -> tuple[str, str | None]:
    """
    'codex exec --json' JSONL akışını çöz → (cevap, thread_id).
    İlgilendiğimiz olaylar: thread.started (oturum kimliği) ve
    item.completed/agent_message (asistan metni; sonuncusu esas alınır).
    """
    cevap = ""
    thread_id = None
    for satir in stdout.splitlines():
        satir = satir.strip()
        if not satir.startswith("{"):
            continue
        try:
            olay = json.loads(satir)
        except json.JSONDecodeError:
            continue
        tur = olay.get("type")
        if tur == "thread.started":
            thread_id = olay.get("thread_id") or thread_id
        elif tur == "item.completed":
            item = olay.get("item") or {}
            if item.get("type") == "agent_message" and item.get("text"):
                cevap = item["text"]
    return cevap.strip(), thread_id


def _codex_hata_mesaji(stdout: str) -> str:
    """codex --json çıktısındaki son 'error' olayının mesajı (yoksa ''). Asıl neden
    (ör. model desteklenmiyor) buradadır; stderr yalnız MCP/stdin gürültüsü taşır."""
    mesaj = ""
    for satir in (stdout or "").splitlines():
        try:
            olay = json.loads(satir)
        except json.JSONDecodeError:
            continue
        if isinstance(olay, dict) and olay.get("type") == "error":
            mesaj = str(olay.get("message") or "")
    try:  # mesaj bazen iç içe JSON: {"error": {"message": ...}}
        mesaj = str(json.loads(mesaj)["error"]["message"])
    except (json.JSONDecodeError, KeyError, TypeError):
        pass
    return mesaj[:500]


def _codex_calistir(soru: str, sistem_prompt: str, timeout_sn: int,
                    resume_session_id: str | None = None,
                    cwd: Path | None = None,
                    model: str | None = None,
                    images: list[str] | None = None) -> dict:
    """
    Headless Codex CLI'yi çağırır; _claude_calistir ile AYNI sözleşmeyi döner:
    {'ok': bool, 'cevap'/'hata': str, 'session_id': str|None}

    Claude'dan farkları (codex 0.144):
    - '--append-system-prompt' yok → sistem promptu ilk soruya önekleniyor
      (resume'da gerekmez, oturumda zaten var).
    - Araç bazlı beyaz liste ('--allowedTools') yok → yazma engeli sandbox
      (read-only) ve DB tarafındaki ai_readonly rolüyle sağlanır.
    - Oturum sürdürme ayrı alt komut: 'codex exec resume <thread_id>'; bu alt
      komut '-s' kabul etmediği için sandbox/onay '-c' ile veriliyor.
    """
    codex_bin = _codex_bin()
    if not codex_bin:
        return {
            "ok": False, "session_id": None,
            "hata": "Codex CLI bulunamadı. Sunucuda 'which codex' ile yolu bulup "
                    ".env'e CODEX_BIN=<tam yol> ekleyin (systemd dar PATH kullanır).",
        }

    cmd = [codex_bin, "exec"]
    if resume_session_id:
        cmd += ["resume", resume_session_id, soru]
    else:
        cmd += [f"{sistem_prompt}\n\n---\n\n{soru}"]
    cmd += [
        "--json",
        "--skip-git-repo-check",
        "-c", 'sandbox_mode="read-only"',
        "-c", 'approval_policy="never"',
    ]
    # model=None → .env CODEX_MODEL; '' (panelden "Varsayılan") → codex config.toml varsayılanı.
    if model is None:
        model = CODEX_MODEL
    if model:
        cmd += ["-m", model]
    # Görsel ekler (ör. Instagram cevabıyla gidecek fotoğraf): codex exec -i <dosya>
    for g in images or []:
        cmd += ["-i", str(g)]

    try:
        sonuc = subprocess.run(
            cmd,
            cwd=str(cwd or BASE_DIR),
            env=_codex_env(),
            capture_output=True,
            text=True,
            timeout=timeout_sn,
            stdin=subprocess.DEVNULL,   # aksi halde codex prompt'u stdin'den bekler
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "session_id": None,
                "hata": "Sorgu zaman aşımına uğradı. Lütfen soruyu sadeleştirin."}
    except OSError as e:
        return {"ok": False, "session_id": None,
                "hata": f"Codex çalıştırılamadı: {e}"}

    if sonuc.returncode != 0:
        import logging
        logging.getLogger(__name__).error(
            "[AI-ASISTAN] codex rc=%s resume=%s stderr=%r stdout=%r",
            sonuc.returncode, bool(resume_session_id),
            (sonuc.stderr or "")[:500], (sonuc.stdout or "")[:500],
        )
        detay = (_codex_hata_mesaji(sonuc.stdout) or (sonuc.stderr or "").strip()
                 or (sonuc.stdout or "").strip()[:500])
        return {"ok": False, "session_id": None,
                "hata": f"Asistan hatası: {detay or 'bilinmeyen hata'}"}

    cevap, thread_id = _codex_ciktisi_coz(sonuc.stdout or "")
    if not cevap:
        return {"ok": False, "session_id": None, "hata": "Asistandan boş cevap geldi."}
    return {"ok": True, "cevap": cevap, "session_id": thread_id}


def _csv_metni(veri: bytes) -> str:
    """CSV baytlarını metne çevir — Türkçe Excel çıktıları için cp1254 denenir."""
    for kodlama in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            return veri.decode(kodlama)
        except UnicodeDecodeError:
            continue
    return veri.decode("utf-8", errors="replace")


def _xlsx_metni(veri: bytes) -> str:
    """Excel'i sayfa sayfa sekmeli metne çevir (read_only — büyük dosyada hızlı)."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(BytesIO(veri), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError(f"Excel dosyası açılamadı: {e}")
    parcalar = []
    for ws in wb.worksheets:
        satirlar = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= MAX_EXCEL_SATIR:
                satirlar.append(f"… (sayfa uzun — ilk {MAX_EXCEL_SATIR} satır gösteriliyor)")
                break
            satirlar.append("\t".join("" if h is None else str(h) for h in row))
        parcalar.append(f"[Sayfa: {ws.title}]\n" + "\n".join(satirlar))
    wb.close()
    return "\n\n".join(parcalar)


def _pdf_metni(veri: bytes, ad: str) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ValueError("PDF okumak için sunucuda 'pypdf' paketi gerekli: "
                         "venv/bin/pip install pypdf (requirements.txt'e eklendi).")
    try:
        okuyucu = PdfReader(BytesIO(veri))
        return "\n\n".join((s.extract_text() or "") for s in okuyucu.pages[:MAX_PDF_SAYFA])
    except Exception as e:
        raise ValueError(f"'{ad}' PDF'i okunamadı: {e}")


def _dosya_adi_uzanti(dosya) -> tuple[str, str]:
    ad = (dosya.filename or "dosya").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    uzanti = ("." + ad.rsplit(".", 1)[-1].lower()) if "." in ad else ""
    return ad, uzanti


def gorsel_mi(dosya) -> bool:
    return _dosya_adi_uzanti(dosya)[1] in GORSEL_UZANTILAR


def _gorsel_kaydet(dosya, klasor: Path, sira: int) -> tuple[str, Path]:
    """Görseli geçici klasöre güvenli adla yaz → (özgün ad, yol). Hata → ValueError."""
    ad, uzanti = _dosya_adi_uzanti(dosya)
    veri = dosya.read(MAX_DOSYA_BOYUT + 1)
    if len(veri) > MAX_DOSYA_BOYUT:
        raise ValueError(f"'{ad}' çok büyük (sınır {MAX_DOSYA_BOYUT // (1024 * 1024)} MB).")
    if not veri:
        raise ValueError(f"'{ad}' boş görünüyor.")
    if not veri.startswith(GORSEL_IMZALAR):
        raise ValueError(f"'{ad}' geçerli bir görsel dosyası değil.")
    yol = klasor / f"gorsel{sira}{'.jpg' if uzanti == '.jpeg' else uzanti}"
    yol.write_bytes(veri)
    return ad, yol


def gorsel_klasoru_olustur() -> Path:
    import tempfile
    return Path(tempfile.mkdtemp(prefix="gullu_ai_gorsel_"))


def gorsel_klasoru_sil(klasor: Path | None) -> None:
    if klasor is None:
        return
    import shutil
    shutil.rmtree(klasor, ignore_errors=True)


def _dosya_metni(dosya) -> tuple[str, str]:
    """
    Yüklenen dosyayı (werkzeug FileStorage) metne çevir → (dosya adı, metin).
    Geçersiz/okunamayan dosyada kullanıcıya gösterilecek ValueError fırlatır.
    """
    ad, uzanti = _dosya_adi_uzanti(dosya)
    if uzanti == ".xls":
        raise ValueError(f"'{ad}': eski .xls biçimi desteklenmiyor — dosyayı Excel'de "
                         f".xlsx olarak kaydedip yükleyin.")
    if uzanti not in DOSYA_UZANTILAR:
        raise ValueError(f"'{ad}': yalnızca Excel (.xlsx), CSV, PDF ve görsel "
                         f"(PNG, JPG, WEBP, GIF) yüklenebilir.")
    veri = dosya.read(MAX_DOSYA_BOYUT + 1)
    if len(veri) > MAX_DOSYA_BOYUT:
        raise ValueError(f"'{ad}' çok büyük (sınır {MAX_DOSYA_BOYUT // (1024 * 1024)} MB).")
    if not veri:
        raise ValueError(f"'{ad}' boş görünüyor.")
    if uzanti == ".csv":
        metin = _csv_metni(veri)
    elif uzanti == ".xlsx":
        metin = _xlsx_metni(veri)
    else:
        metin = _pdf_metni(veri, ad)
    metin = metin.strip()
    if not metin:
        raise ValueError(f"'{ad}' içinden okunabilir metin çıkarılamadı.")
    if len(metin) > MAX_DOSYA_METIN:
        metin = (metin[:MAX_DOSYA_METIN]
                 + f"\n… (dosya uzun — ilk {MAX_DOSYA_METIN} karakter gösteriliyor)")
    return ad, metin


def _system_prompt(sema: bool = False) -> str:
    """
    İş bilgisini sistem promptu olarak yükle.
    Öncelik: Obsidian vault klasöründeki tüm .md notları (ada göre sıralı, birleştirilmiş).
    Vault yoksa IS_KURALLARI.md; o da yoksa asgari bir prompt.
    Ardından kendini güncelleyen bilgi eki (bilgi_dizini): repo memory/ notlarının dizini
    ve (sema=True ise) canlı şema özeti — Codex yolu şemayı kendi talimatıyla ekler.
    Panelden girilen kalıcı genel talimat (varsa) her durumda sona eklenir.
    """
    from ai_asistan.bilgi_dizini import bilgi_eki
    try:
        ek = bilgi_eki(sema=sema)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("[AI-ASISTAN] bilgi eki üretilemedi", exc_info=True)
        ek = ""

    if VAULT_DIR.is_dir():
        notlar = sorted(VAULT_DIR.glob("*.md"))
        parcalar = []
        for not_dosyasi in notlar:
            try:
                parcalar.append(not_dosyasi.read_text(encoding="utf-8"))
            except OSError:
                continue
        if parcalar:
            return _genel_talimat_ekle("\n\n---\n\n".join(parcalar) + ek)

    try:
        return _genel_talimat_ekle(IS_KURALLARI.read_text(encoding="utf-8") + ek)
    except OSError:
        # Hiçbir bağlam yoksa asistan yine çalışır.
        return _genel_talimat_ekle(
            "Sen Güllü panelinin AI asistanısın. Soruları gulludb veritabanını sorgulayarak Türkçe yanıtla." + ek)


def _genel_talimat_ekle(prompt: str) -> str:
    """Panelden girilen kalıcı genel talimatı sistem promptunun sonuna ekle (boşsa dokunma)."""
    from ai_asistan.asistan_ayar import genel_talimat
    talimat = genel_talimat()
    if not talimat:
        return prompt
    return (prompt + "\n\n---\n\n# Panel Genel Talimatı\n"
            "Mağaza yöneticisinin panelden girdiği güncel talimat — TÜM cevaplarda uygula:\n\n"
            + talimat)


def _claude_calistir(soru: str, resume_session_id: str | None = None,
                     gorseller: list[Path] | None = None) -> dict:
    """
    Headless Claude Code'u çağırır.
    Dönen: {'ok': bool, 'cevap'/'hata': str, 'session_id': str|None}
    resume_session_id verilirse oturum --resume ile sürdürülür (tam bağlam);
    resume başarısız olursa (oturum dosyası silinmiş vb.) taze oturumla
    bir kez daha denenir — kullanıcıya hata yansımaz, sadece bağlam tazelenir.
    gorseller: geçici klasördeki görsel yolları; Read aracı YALNIZ o klasör için
    açılır (Read(//klasor/**)) ve klasör --add-dir ile çalışma alanına eklenir —
    .env/.mcp.json gibi dosyalar okunamaz.
    """
    claude_bin = _claude_bin()
    if not claude_bin:
        return {
            "ok": False, "session_id": None,
            "hata": "Claude Code bulunamadı. Sunucuda 'which claude' ile yolu bulup "
                    ".env'e CLAUDE_BIN=<tam yol> ekleyin (systemd dar PATH kullanır).",
        }

    # Abonelik kullanılsın ve üst süreçten sızan oturum değişkenleri
    # (CLAUDECODE, CLAUDE_CODE_SSE_PORT vb.) nested-session/401 hatasına yol
    # açmasın diye TÜM Anthropic/Claude env'lerini temizle (CLAUDE_BIN hariç).
    env = {
        k: v for k, v in os.environ.items()
        if not (k.startswith("ANTHROPIC") or (k.startswith("CLAUDE") and k not in ("CLAUDE_BIN", "CLAUDE_CODE_OAUTH_TOKEN")))
    }

    araclar = ALLOWED_TOOLS
    ek_args: list[str] = []
    if gorseller:
        klasor = gorseller[0].parent.resolve().as_posix()
        # İzin kuralı: '//' mutlak yol; yalnız bu klasörün altı okunabilir.
        araclar += f",Read(//{klasor.lstrip('/')}/**)"
        ek_args = ["--add-dir", klasor]

    def _dene(resume_id: str | None) -> dict:
        cmd = [
            claude_bin,
            "-p", soru,
            "--model", CLAUDE_MODEL,
            "--allowedTools", araclar,
            "--output-format", "json",
            *ek_args,
        ]
        if resume_id:
            # Oturum sürüyor: sistem promptu ve önceki konuşma oturumda zaten var.
            cmd += ["--resume", resume_id]
        else:
            cmd += ["--append-system-prompt", _system_prompt(sema=True)]

        try:
            sonuc = subprocess.run(
                cmd,
                cwd=str(BASE_DIR),          # .mcp.json buradan yüklenir
                env=env,
                capture_output=True,
                text=True,
                timeout=QUERY_TIMEOUT_SN,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "session_id": None,
                    "hata": "Sorgu zaman aşımına uğradı. Lütfen soruyu sadeleştirin."}
        except FileNotFoundError:
            return {"ok": False, "session_id": None,
                    "hata": "Claude Code sunucuda kurulu değil (PATH'te 'claude' yok)."}

        if sonuc.returncode != 0:
            # claude CLI hata detayını çoğu zaman stderr yerine stdout'a JSON
            # olarak yazar (ör. abonelik/limit/oturum hataları) — ikisine de bak.
            detay = (sonuc.stderr or "").strip()
            if not detay:
                ham = (sonuc.stdout or "").strip()
                try:
                    j = json.loads(ham)
                    detay = j.get("result") or j.get("error") or ham[:500]
                except (json.JSONDecodeError, AttributeError):
                    detay = ham[:500]
            import logging
            logging.getLogger(__name__).error(
                "[AI-ASISTAN] claude rc=%s resume=%s stderr=%r stdout=%r",
                sonuc.returncode, bool(resume_id),
                (sonuc.stderr or "")[:500], (sonuc.stdout or "")[:500],
            )
            return {"ok": False, "session_id": None,
                    "hata": f"Asistan hatası: {detay or 'bilinmeyen hata'}"}

        # --output-format json → {"result": "...", "session_id": "...", ...} bekleniyor
        try:
            data = json.loads(sonuc.stdout)
            cevap = data.get("result") or data.get("text") or ""
            session_id = data.get("session_id")
        except (json.JSONDecodeError, AttributeError):
            cevap = sonuc.stdout.strip()
            session_id = None

        if not cevap:
            return {"ok": False, "session_id": None, "hata": "Asistandan boş cevap geldi."}

        return {"ok": True, "cevap": cevap, "session_id": session_id}

    sonuc = _dene(resume_session_id)
    if not sonuc["ok"] and resume_session_id:
        # Oturum kayıp/bozuk olabilir → taze oturumla tek yeniden deneme.
        sonuc = _dene(None)
    return sonuc


SQL_BLOK = re.compile(r"```sql\s*(.+?)```", re.DOTALL | re.IGNORECASE)
AZAMI_SQL_TUR = 6      # Codex'in art arda yapabileceği azami sorgu sayısı

CODEX_SQL_TALIMATI = """
# Veritabanı erişimin (ÖNEMLİ)
Veriye ihtiyacın olduğunda SQL yaz; sorguyu senin adına ben çalıştırıp sonucu
sana geri veririm. Kurallar:
- Sorguyu TEK bir ```sql ... ``` bloğunda yaz ve o mesajda BAŞKA bir şey yazma.
- Tek seferde TEK sorgu; yalnızca SELECT (veya WITH ... SELECT).
- Sonucu alınca gerekirse yeni bir sorgu yazabilirsin (en fazla {tur} sorgu).
- Yeterli veriye ulaşınca ```sql bloğu YAZMA; doğrudan Türkçe nihai cevabı yaz.
- Veriyi uydurma; yalnızca sorgudan dönen sonuçlara dayan.
- Tarih sütunları UTC saklanır.

# Excel / dosya istenirse
Dosya üretemezsin, ama buna gerek yok: çalıştırdığın SON sorgunun sonucu panelde
cevabının altında çıkan "Excel indir" butonuyla TAM olarak (sana gösterilen 200
satır sınırı olmadan) indirilebilir. Bu yüzden:
- "Excel/tablo/liste ver" denince "yapamam" DEME; istenen tüm sütunları içeren,
  anlamlı sütun adları (AS) verilmiş tek bir SELECT yaz.
- O sorgu son sorgun olsun (sonrasında başka sorgu çalıştırma).
- Nihai cevapta kısa bir özet yaz ve "Tam listeyi aşağıdaki 'Excel indir'
  butonundan indirebilirsin" de.

# Veritabanı şeması (public)
{sema}
"""


def _codex_sql_dongusu(soru: str, resume_session_id: str | None = None,
                       gorseller: list[Path] | None = None) -> dict:
    """
    Codex için Claude'un MCP döngüsünün eşdeğeri: Codex ```sql bloğu yazar,
    sorgu burada ai_readonly ile çalıştırılır, sonuç bir sonraki tura beslenir.
    Codex sql bloğu yazmayı bırakınca son cevap kullanıcıya döner.

    MCP kullanılmamasının sebebi sql_kopru.py başında açıklanmıştır.
    """
    from ai_asistan.motor_ayar import codex_model
    from ai_asistan.sql_kopru import sema_ozeti, sql_calistir

    sistem = _system_prompt() + "\n\n" + CODEX_SQL_TALIMATI.format(
        tur=AZAMI_SQL_TUR, sema=sema_ozeti())
    model = codex_model("asistan")
    images = [str(g) for g in gorseller] if gorseller else None

    sonuc = _codex_calistir(soru, sistem, QUERY_TIMEOUT_SN, resume_session_id, model=model,
                            images=images)
    if not sonuc["ok"] and resume_session_id:
        # Oturum kayıp/bozuk olabilir → taze oturumla bir kez daha.
        sonuc = _codex_calistir(soru, sistem, QUERY_TIMEOUT_SN, None, model=model, images=images)

    son_sql = None            # başarıyla çalışan SON sorgu → "Excel indir" bunu kullanır
    for _ in range(AZAMI_SQL_TUR):
        if not sonuc["ok"]:
            return sonuc
        eslesme = SQL_BLOK.search(sonuc["cevap"])
        if not eslesme:
            sonuc["son_sql"] = son_sql
            return sonuc                      # sql istemedi → nihai cevap

        cikti = sql_calistir(eslesme.group(1))
        if not cikti.startswith(("SORGU REDDEDİLDİ", "SORGU HATASI")):
            son_sql = eslesme.group(1).strip()
        # Oturum sürdüğü için sistem promptu tekrar gönderilmez.
        sonuc = _codex_calistir(
            f"Sorgu sonucu:\n\n{cikti}\n\n"
            "Bu sonuca göre devam et: ya yeni bir ```sql bloğu yaz ya da "
            "kullanıcıya Türkçe nihai cevabı yaz.",
            "", QUERY_TIMEOUT_SN, sonuc.get("session_id"), model=model)

    # Tur sınırı doldu: elde ne varsa onu döndür, uydurma cevap üretme.
    if sonuc["ok"] and SQL_BLOK.search(sonuc["cevap"]):
        return {"ok": False, "session_id": sonuc.get("session_id"),
                "hata": "Soru çok fazla sorgu gerektirdi; lütfen daha dar bir "
                        "soru sorun (ör. tarih aralığı veya ürün belirtin)."}
    return sonuc


def _ai_calistir(soru: str, resume_session_id: str | None = None,
                 gorseller: list[Path] | None = None) -> dict:
    """
    Seçili motora göre Claude Code veya Codex CLI'yi çalıştırır (aynı sözleşme).
    Motor panelden değiştirilebilir; ayar yoksa .env'deki AI_MOTOR geçerlidir.
    Codex tarafında da resume başarısız olursa taze oturumla bir kez denenir.
    gorseller: soruya ekli görsel dosya yolları (geçici klasör), motor görür.
    """
    from ai_asistan.motor_ayar import aktif_motor

    if aktif_motor("asistan") != "codex":
        return _claude_calistir(soru, resume_session_id, gorseller)
    return _codex_sql_dongusu(soru, resume_session_id, gorseller)


def _arka_planda_cevapla(app, mesaj_id: int, sohbet_id: int, soru: str,
                         gorseller: list[Path] | None = None,
                         gorsel_klasor: Path | None = None) -> None:
    """
    Thread gövdesi: Claude'u çalıştır, sonucu 'bekliyor' durumundaki asistan
    mesajına yaz. İstek worker'ı bloklanmaz; frontend /durum/<id> ile yoklar.
    Görsel ekler cevap üretilince (hata olsa da) geçici klasörle birlikte silinir.
    """
    with app.app_context():
        try:
            sohbet = db.session.get(AiSohbet, sohbet_id)
            resume_id = sohbet.claude_session_id if sohbet else None

            sonuc = _ai_calistir(soru, resume_id, gorseller)

            mesaj = db.session.get(AiMesaj, mesaj_id)
            if mesaj is None:                      # sohbet bu arada silinmiş
                return
            if sonuc["ok"]:
                mesaj.metin = sonuc["cevap"]
                mesaj.durum = "hazir"
                mesaj.son_sql = sonuc.get("son_sql")
                if sohbet is not None and sonuc.get("session_id"):
                    sohbet.claude_session_id = sonuc["session_id"]
            else:
                mesaj.metin = sonuc.get("hata") or "Bilinmeyen hata."
                mesaj.durum = "hata"
            db.session.commit()
        except Exception:
            app.logger.exception("[AI-ASISTAN] arka plan cevaplama hatası")
            try:
                db.session.rollback()
                mesaj = db.session.get(AiMesaj, mesaj_id)
                if mesaj is not None and mesaj.durum == "bekliyor":
                    mesaj.metin = "Beklenmeyen bir hata oluştu. Lütfen tekrar deneyin."
                    mesaj.durum = "hata"
                    db.session.commit()
            except Exception:
                db.session.rollback()
        finally:
            db.session.remove()
            gorsel_klasoru_sil(gorsel_klasor)


def _bayat_bekleyenleri_isaretle(uid: str) -> None:
    """
    Zaman aşımını çoktan geçmiş 'bekliyor' mesajlarını 'hata'ya düşür.
    Cevap thread'i worker restart'ında (deploy, OOM) ölürse mesaj sonsuza dek
    bekliyor'da kalır ve tek-bekleyen kilidi kullanıcıyı kilitlerdi.
    """
    esik = datetime.utcnow() - timedelta(seconds=QUERY_TIMEOUT_SN + 60)
    bayatlar = (
        AiMesaj.query
        .join(AiSohbet, AiMesaj.sohbet_id == AiSohbet.id)
        .filter(AiSohbet.kullanici == uid,
                AiMesaj.durum == "bekliyor",
                AiMesaj.created_at < esik)
        .all()
    )
    if not bayatlar:
        return
    for m in bayatlar:
        m.metin = "Cevap tamamlanamadı (sunucu yeniden başlamış olabilir). Lütfen soruyu tekrar sorun."
        m.durum = "hata"
    db.session.commit()


def _utc_iso(dt) -> str | None:
    """Naive-UTC timestamp'ı JS'in yerel saate çevirebilmesi için 'Z' ekiyle döndür."""
    return (dt.isoformat() + "Z") if dt else None


@ai_asistan_bp.route("/", methods=["GET"])
@login_required
def sayfa():
    """Sohbet kutusu sayfası."""
    return render_template("ai_asistan.html")


@ai_asistan_bp.route("/motor", methods=["GET", "POST"])
@login_required
def motor():
    """
    AI motoru (claude|codex) ve alan bazlı Codex modelini oku/değiştir. Her iki
    ekran da (asistan, qna) bu endpoint'i kullanır. Değiştirme YALNIZCA
    yöneticiye açık — motor seçimi maliyet/gizlilik etkisi olan bir sistem ayarı.
    """
    from ai_asistan.motor_ayar import (
        CODEX_HAZIR_MODELLER, codex_model_ayarla, codex_modelleri_getir,
        motor_ayarla, motorlari_getir,
    )

    if request.method == "GET":
        return jsonify({"ok": True, "motorlar": motorlari_getir(),
                        "codex_modeller": codex_modelleri_getir(),
                        "codex_hazir": list(CODEX_HAZIR_MODELLER),
                        "duzenleyebilir": _yonetici_mi()})

    if not _yonetici_mi():
        return jsonify({"ok": False, "hata": "Bu ayarı yalnızca yönetici değiştirebilir."}), 403

    # Basit CSRF kalkanı (qna_routes.py:40 ile aynı desen): siteler arası form
    # POST'u bu özel başlığı gönderemez, fetch gönderir.
    if request.headers.get("X-Requested-With") != "fetch":
        return jsonify({"ok": False, "hata": "Geçersiz istek."}), 400

    payload = request.get_json(silent=True) or {}
    alan = (payload.get("alan") or "").strip()
    try:
        if "motor" in payload:
            secim = (payload.get("motor") or "").strip().lower()
            motor_ayarla(alan, secim)
            current_app.logger.info("[AI-MOTOR] %s → %s (kullanıcı=%s)", alan, secim, _kullanici_id())
        if "codex_model" in payload:
            model = (payload.get("codex_model") or "").strip()
            codex_model_ayarla(alan, model)
            current_app.logger.info("[AI-MOTOR] %s codex modeli → %r (kullanıcı=%s)",
                                    alan, model, _kullanici_id())
        if "motor" not in payload and "codex_model" not in payload:
            return jsonify({"ok": False, "hata": "Değiştirilecek ayar belirtilmedi."}), 400
    except ValueError as e:
        return jsonify({"ok": False, "hata": str(e)}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception("[AI-MOTOR] ayar yazılamadı")
        return jsonify({"ok": False, "hata": "Ayar kaydedilemedi."}), 500

    return jsonify({"ok": True, "motorlar": motorlari_getir(),
                    "codex_modeller": codex_modelleri_getir()})


@ai_asistan_bp.route("/genel-talimat", methods=["GET", "POST"])
@login_required
def genel_talimat_api():
    """
    Sohbet cevapları için kalıcı genel talimatı oku/değiştir. Motor ayarıyla
    aynı gerekçeyle değiştirme YALNIZCA yöneticiye açık; aynı fetch-başlığı
    CSRF kalkanı uygulanır. Süren sohbetlerde sistem promptu yeniden
    gönderilmediği için talimat yeni sohbetlerde etkili olur.
    """
    from ai_asistan.asistan_ayar import TALIMAT_MAX, genel_talimat, genel_talimat_ayarla

    if request.method == "GET":
        return jsonify({"ok": True, "talimat": genel_talimat(),
                        "azami": TALIMAT_MAX, "duzenleyebilir": _yonetici_mi()})

    if not _yonetici_mi():
        return jsonify({"ok": False, "hata": "Bu ayarı yalnızca yönetici değiştirebilir."}), 403
    if request.headers.get("X-Requested-With") != "fetch":
        return jsonify({"ok": False, "hata": "Geçersiz istek."}), 400

    payload = request.get_json(silent=True) or {}
    try:
        genel_talimat_ayarla(payload.get("talimat") or "")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("[ASISTAN-AYAR] genel talimat yazılamadı")
        return jsonify({"ok": False, "hata": "Talimat kaydedilemedi."}), 500
    return jsonify({"ok": True, "talimat": genel_talimat()})


@ai_asistan_bp.route("/sor", methods=["POST"])
@login_required
def sor():
    """
    Soruyu al, doğrula, DB'ye yaz, Claude'u ARKA PLANDA başlat ve anında dön.
    Dönen: {ok, sohbet_id, mesaj_id, baslik} — frontend /durum/<mesaj_id> yoklar.
    """
    # Dosya ekli istekler multipart/form-data gelir; düz sorular JSON (eski akış).
    dosyalar = []
    if request.content_type and "multipart/form-data" in request.content_type:
        # Multipart tarayıcıdan form ile de POST edilebilir (simple request) —
        # JSON yolundaki doğal CSRF korumasının karşılığı: fetch başlığı şartı.
        if request.headers.get("X-Requested-With") != "fetch":
            return jsonify({"ok": False, "hata": "Geçersiz istek."}), 400
        payload = request.form
        dosyalar = [f for f in request.files.getlist("dosyalar") if f and f.filename]
    else:
        payload = request.get_json(silent=True) or {}
    soru = (payload.get("soru") or "").strip()
    sohbet_id = payload.get("sohbet_id")

    # Girdi doğrulama (sistem sınırında)
    if len(dosyalar) > MAX_DOSYA_SAYISI:
        return jsonify({"ok": False, "hata": f"En fazla {MAX_DOSYA_SAYISI} dosya eklenebilir."}), 400
    ek_bloklar = []             # metne çevrilen ekler: (ad, metin)
    gorseller: list[Path] = []  # geçici klasöre yazılan görseller
    gorsel_adlari: list[str] = []
    gorsel_klasor: Path | None = None
    devir = {"thread": False}   # True → klasörün sahibi cevap thread'i (o siler)
    try:
        for dosya in dosyalar:
            try:
                if gorsel_mi(dosya):
                    if gorsel_klasor is None:
                        gorsel_klasor = gorsel_klasoru_olustur()
                    ad, yol = _gorsel_kaydet(dosya, gorsel_klasor, len(gorseller) + 1)
                    gorseller.append(yol)
                    gorsel_adlari.append(ad)
                else:
                    ek_bloklar.append(_dosya_metni(dosya))
            except ValueError as e:
                return jsonify({"ok": False, "hata": str(e)}), 400
            except Exception:
                current_app.logger.exception("[AI-ASISTAN] dosya okunamadı: %r", dosya.filename)
                return jsonify({"ok": False, "hata": f"'{dosya.filename}' okunamadı."}), 400
        if not soru and (ek_bloklar or gorseller):
            soru = "Ekli dosyaları incele ve özetle."
        if not soru:
            return jsonify({"ok": False, "hata": "Soru boş olamaz."}), 400
        if len(soru) > MAX_SORU_UZUNLUK:
            return jsonify({"ok": False, "hata": "Soru çok uzun."}), 400

        uid = _kullanici_id()
        _bayat_bekleyenleri_isaretle(uid)
        return _soruyu_kuyrukla(soru, sohbet_id, uid, ek_bloklar, gorseller,
                                gorsel_adlari, gorsel_klasor, devir)
    finally:
        if not devir["thread"]:
            gorsel_klasoru_sil(gorsel_klasor)   # 400/hata: thread başlamadı, burada temizle


def _soruyu_kuyrukla(soru: str, sohbet_id, uid: str, ek_bloklar: list, gorseller: list[Path],
                     gorsel_adlari: list[str], gorsel_klasor: Path | None, devir: dict):
    """Soruyu DB'ye yazıp cevabı arka plana ver. Thread başlayınca görsel klasörünün
    sahipliği ona geçer (devir['thread']=True); öncesinde dönen hatalarda sor() siler."""

    # Aynı anda kullanıcı başına tek bekleyen soru (Claude süreçleri yığılmasın).
    bekleyen = (
        db.session.query(AiMesaj.id)
        .join(AiSohbet, AiMesaj.sohbet_id == AiSohbet.id)
        .filter(AiSohbet.kullanici == uid, AiMesaj.durum == "bekliyor")
        .first()
    )
    if bekleyen:
        return jsonify({"ok": False, "hata": "Önceki sorunun cevabı hazırlanıyor; lütfen bekleyin."}), 429

    if sohbet_id:
        sohbet = _sohbet_getir(int(sohbet_id))
    else:
        sohbet = AiSohbet(kullanici=uid, baslik=soru[:BASLIK_UZUNLUK])
        db.session.add(sohbet)
        db.session.flush()

    # Sohbet geçmişinde ham içerik değil ek işareti görünür; AI'ya giden soruya
    # ise dosya içerikleri metin olarak iliştirilir (motorlar dosya okuyamaz).
    kayit_metin = (soru + "".join(f"\n📎 {ad}" for ad, _ in ek_bloklar)
                   + "".join(f"\n🖼️ {ad}" for ad in gorsel_adlari))
    ai_soru = soru
    if ek_bloklar:
        parcalar = [f"## Dosya: {ad}\n```\n{metin}\n```" for ad, metin in ek_bloklar]
        ai_soru = (soru + "\n\n# Kullanıcının eklediği dosyalar\n"
                   "Aşağıdaki içerikler kullanıcının yüklediği dosyalardan sunucuda "
                   "çıkarıldı. Soruyu bu içeriklere dayanarak yanıtla; gerekirse "
                   "veritabanı sorgularıyla birleştir. İçerikleri uydurma, yalnızca "
                   "verilenlere dayan:\n\n" + "\n\n".join(parcalar))
    if gorseller:
        # Claude: yolları Read ile açar (izin yalnız bu klasöre); Codex: -i ile görür.
        liste = "\n".join(f"- {ad} → {yol.as_posix()}" for ad, yol in zip(gorsel_adlari, gorseller))
        ai_soru += ("\n\n# Kullanıcının eklediği görseller\n"
                    "Aşağıdaki görselleri AÇIP İNCELE (Read aracı bu dosyalar için açık; "
                    "ekran görüntüsü, ürün fotoğrafı, tablo fotoğrafı olabilir). Gördüğünü "
                    "soruyla birlikte değerlendir, gerekirse veritabanıyla birleştir; "
                    "görselde olmayan şeyi uydurma:\n" + liste)

    sohbet.updated_at = datetime.utcnow()
    db.session.add(AiMesaj(sohbet_id=sohbet.id, rol="kullanici", metin=kayit_metin, durum="hazir"))
    cevap_mesaj = AiMesaj(sohbet_id=sohbet.id, rol="asistan", metin="", durum="bekliyor")
    db.session.add(cevap_mesaj)
    db.session.commit()

    t = threading.Thread(
        target=_arka_planda_cevapla,
        args=(current_app._get_current_object(), cevap_mesaj.id, sohbet.id, ai_soru,
              gorseller or None, gorsel_klasor),
        daemon=True,
    )
    t.start()
    devir["thread"] = True

    return jsonify({
        "ok": True,
        "sohbet_id": sohbet.id,
        "mesaj_id": cevap_mesaj.id,
        "baslik": sohbet.baslik,
    })


@ai_asistan_bp.route("/durum/<int:mesaj_id>", methods=["GET"])
@login_required
def durum(mesaj_id: int):
    """Bekleyen cevabın durumunu döndür (frontend 2 sn'de bir yoklar)."""
    mesaj = db.session.get(AiMesaj, mesaj_id)
    if mesaj is None:
        abort(404)
    _sohbet_getir(mesaj.sohbet_id)   # sahiplik kontrolü
    if mesaj.durum == "bekliyor":
        _bayat_bekleyenleri_isaretle(_kullanici_id())
        db.session.refresh(mesaj)
    return jsonify({"ok": True, "durum": mesaj.durum, "metin": mesaj.metin,
                    "excel": bool(mesaj.son_sql)})


@ai_asistan_bp.route("/excel/<int:mesaj_id>", methods=["GET"])
@login_required
def excel(mesaj_id: int):
    """
    Cevabı üretirken çalıştırılan SON sorguyu yeniden çalıştırıp .xlsx indirir.

    Neden sohbetteki tablo değil de sorgu: modele beslenen sonuç 200 satır /
    12.000 karakterle kırpılıyor (sql_kopru.py) — Excel'de TAM veri istiyoruz.
    Sorgu indirme anında çalıştığı için veri o anki hâlini yansıtır.
    Güvenlik: sahiplik kontrolü + sql_dogrula (salt-okunur tek SELECT) + ai_readonly.
    """
    from ai_asistan.sql_kopru import AZAMI_EXCEL_SATIR, sql_verisi

    mesaj = db.session.get(AiMesaj, mesaj_id)
    if mesaj is None or not mesaj.son_sql:
        abort(404)
    _sohbet_getir(mesaj.sohbet_id)   # sahiplik kontrolü

    try:
        sutunlar, satirlar = sql_verisi(mesaj.son_sql)
    except ValueError as e:
        return jsonify({"ok": False, "hata": str(e)}), 400
    except Exception:
        current_app.logger.exception("[AI-ASISTAN] Excel sorgusu çalıştırılamadı")
        return jsonify({"ok": False, "hata": "Veri alınamadı."}), 500

    cikti = _excel_uret(sutunlar, satirlar)
    current_app.logger.info("[AI-ASISTAN] Excel indirildi mesaj=%s satır=%s kullanıcı=%s",
                            mesaj_id, len(satirlar), _kullanici_id())
    if len(satirlar) >= AZAMI_EXCEL_SATIR:
        current_app.logger.warning("[AI-ASISTAN] Excel satır tavanına ulaşıldı mesaj=%s", mesaj_id)
    return send_file(
        cikti,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"asistan-{mesaj_id}.xlsx",
    )


def _excel_uret(sutunlar: list, satirlar: list) -> BytesIO:
    """Sorgu sonucunu tek sayfalık .xlsx'e yaz (bellek içi)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Veri"

    ws.append([str(s) for s in sutunlar])
    for hucre in ws[1]:
        hucre.font = Font(bold=True)

    for satir in satirlar:
        degerler = [_excel_deger(d) for d in satir]
        ws.append(degerler)
        # '=' ile başlayan metinler openpyxl tarafından formül sayılır; metne
        # sabitle ki Excel veriyi hesaplamaya çalışmasın (formül enjeksiyonu).
        for i, d in enumerate(degerler, start=1):
            if isinstance(d, str) and d.startswith("="):
                ws.cell(row=ws.max_row, column=i).data_type = "s"

    # Sütun genişliği: başlık/veri uzunluğuna göre kaba bir tahmin (okunabilirlik).
    for i, ad in enumerate(sutunlar, start=1):
        en = max([len(str(ad))] + [len(str(_excel_deger(s[i - 1]))) for s in satirlar[:200]])
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(en + 2, 10), 50)

    ws.freeze_panes = "A2"

    tampon = BytesIO()
    wb.save(tampon)
    tampon.seek(0)
    return tampon


def _excel_deger(deger):
    """
    Hücreye yazılabilir değere çevir. Excel'in doğrudan yazamadığı tipler
    (jsonb, list, Interval…) metne düşer.
    """
    if deger is None or isinstance(deger, (str, int, float, bool, datetime, date, time)):
        return deger
    if isinstance(deger, Decimal):
        return float(deger)
    return str(deger)


@ai_asistan_bp.route("/sohbetler", methods=["GET"])
@login_required
def sohbetler():
    """Kullanıcının sohbet listesi (en yeni üstte)."""
    uid = _kullanici_id()
    _eski_json_ice_al(uid)
    kayitlar = (
        AiSohbet.query.filter_by(kullanici=uid)
        .order_by(AiSohbet.updated_at.desc())
        .limit(MAX_SOHBET_LISTE)
        .all()
    )
    return jsonify({"ok": True, "sohbetler": [
        {"id": s.id, "baslik": s.baslik, "updated_at": _utc_iso(s.updated_at)}
        for s in kayitlar
    ]})


@ai_asistan_bp.route("/sohbet/<int:sohbet_id>", methods=["GET"])
@login_required
def sohbet_detay(sohbet_id: int):
    """Bir sohbetin mesajlarını döndür (tıkla-devam-et)."""
    sohbet = _sohbet_getir(sohbet_id)
    mesajlar = (
        AiMesaj.query.filter_by(sohbet_id=sohbet.id)
        .order_by(AiMesaj.id.asc())
        .all()
    )
    return jsonify({"ok": True, "baslik": sohbet.baslik, "mesajlar": [
        {"id": m.id, "rol": m.rol, "metin": m.metin, "durum": m.durum,
         "excel": bool(m.son_sql)}
        for m in mesajlar
    ]})


@ai_asistan_bp.route("/sohbet/<int:sohbet_id>/sil", methods=["POST"])
@login_required
def sohbet_sil(sohbet_id: int):
    """Sohbeti ve mesajlarını sil."""
    sohbet = _sohbet_getir(sohbet_id)
    AiMesaj.query.filter_by(sohbet_id=sohbet.id).delete()
    db.session.delete(sohbet)
    db.session.commit()
    return jsonify({"ok": True})


@ai_asistan_bp.after_app_request
def _widget_enjekte(response):
    """
    Her HTML sayfasının sonuna, kullanıcı yönetici ise AI widget'ını ekle.
    Böylece 66 şablonu tek tek düzenlemeye gerek kalmaz — tek kaynak, tüm sayfalar.
    """
    try:
        if not _yonetici_mi():
            return response
        ctype = response.headers.get("Content-Type", "")
        if "text/html" not in ctype or response.direct_passthrough:
            return response

        govde = response.get_data(as_text=True)
        if 'id="aiw-wrap"' in govde:
            return response

        # SON </body>'den önce enjekte et. İlk </body> sayfanın inline JS'i içinde
        # (ör. yazdırma fonksiyonundaki "</body></html>" string'i) olabilir; oraya
        # enjekte etmek script'i bozar. rfind ile gerçek kapanış etiketini hedefliyoruz.
        idx = govde.rfind("</body>")
        if idx == -1:
            return response

        widget = render_template("includes/ai_widget.html")
        response.set_data(govde[:idx] + widget + "\n" + govde[idx:])
    except Exception:
        current_app.logger.exception("AI widget enjeksiyonu başarısız")
    return response
