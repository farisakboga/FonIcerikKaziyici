import os
import re
import json
from datetime import datetime

import pandas as pd
from playwright.sync_api import sync_playwright

FON_LISTESI = ["AEV", "AK3", "BIO", "BUY", "DHJ", "GKV", "GMR", "GRT", "GSP", "GTM", "HGM", "HRZ", "HVS", "ICZ", "IHK", "IIH", "IVF", "KLH", "KPC", "MAC", "MHF", "RBH", "TCD", "TI2", "TI3", "TLZ", "YHK", "YHZ"]

DOSYA_ADI_JSON = "fonlar_portfoy_gecmisi.json"
FVT_URL = "https://fvt.com.tr/fonlar/yatirim-fonlari/{fon}/dagilim"
# FVT_DEBUG=1 olursa sayfa HTML'i ve yakalanan JSON yanıtları fvt_debug/ klasörüne kaydedilir
FVT_DEBUG = os.getenv("FVT_DEBUG", "0") == "1"

AYLAR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
         "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
TICKER_RE = re.compile(r"^[A-Z0-9]{3,6}$")


# ═══════════════════════════════════════════════════════
# YARDIMCILAR
# ═══════════════════════════════════════════════════════
def temizle_ve_sayi_yap_oran(deger_str):
    deger_str = str(deger_str).strip().replace('%', '').replace(',', '.')
    if deger_str == '-' or deger_str == "" or not deger_str:
        return None
    try:
        return float(deger_str)
    except ValueError:
        return None


def _json_icinde_hisse_bul(obj, bulunan):
    """JSON içinde [{kod/sembol..., ağırlık/oran...}, ...] biçimli listeleri özyinelemeli arar."""
    if isinstance(obj, list):
        if len(obj) >= 3 and all(isinstance(x, dict) for x in obj):
            kayitlar = []
            for x in obj:
                ticker, oran = None, None
                for k, v in x.items():
                    kl = str(k).lower()
                    if ticker is None and isinstance(v, str) and TICKER_RE.match(v.strip().upper()) \
                            and any(s in kl for s in ("kod", "code", "symbol", "sembol", "ticker", "hisse", "name", "ad")):
                        ticker = v.strip().upper()
                    if oran is None and isinstance(v, (int, float, str)) \
                            and any(s in kl for s in ("agirlik", "ağırlık", "oran", "weight", "percent", "ratio", "pay")):
                        oran = temizle_ve_sayi_yap_oran(str(v))
                if ticker and oran is not None:
                    kayitlar.append((ticker, oran))
            if len(kayitlar) >= 3:
                bulunan.append(kayitlar)
        for x in obj:
            _json_icinde_hisse_bul(x, bulunan)
    elif isinstance(obj, dict):
        for v in obj.values():
            _json_icinde_hisse_bul(v, bulunan)


def _dom_tablosundan_hisse_bul(page):
    """DOM'daki <tr> satırlarından (HİSSE ... %oran) çiftlerini çıkarır."""
    satirlar = page.evaluate("""
        () => Array.from(document.querySelectorAll('tr')).map(tr =>
            Array.from(tr.querySelectorAll('td, th')).map(td => td.innerText.trim().replace(/\\s+/g, ' ')))
    """)
    kayitlar = {}
    for hucreler in satirlar:
        if len(hucreler) < 2:
            continue
        ticker = None
        for h in hucreler:
            ilk = h.split()[0].upper() if h.split() else ""
            if TICKER_RE.match(ilk):
                ticker = ilk
                break
        oran = None
        for h in hucreler:
            if '%' in h:
                oran = temizle_ve_sayi_yap_oran(h)
                if oran is not None:
                    break
        if ticker and oran is not None and ticker not in kayitlar:
            kayitlar[ticker] = oran
    return list(kayitlar.items())


def _fvt_tarih_etiketi(page):
    """Sayfadaki 'Son Güncelleme 11 Aralık 2026' ifadesinden 'Aralık 2026' üretir."""
    try:
        metin = page.inner_text("body")
    except Exception:
        metin = ""
    m = re.search(r"Son Güncelleme\s*(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", metin)
    if m and m.group(2) in AYLAR:
        return f"{m.group(2)} {m.group(3)}"
    simdi = datetime.now()
    return f"{AYLAR[simdi.month - 1]} {simdi.year}"


# ═══════════════════════════════════════════════════════
# FVT'DEN VERİ ÇEKME
# ═══════════════════════════════════════════════════════
def fvt_fon_verisi_topla(page, yakalanan, fon_kodu):
    """Dönüş: (ay_etiketi, [(ticker, oran), ...]) veya (None, [])"""
    url = FVT_URL.format(fon=fon_kodu)
    print(f"\n[{fon_kodu}] FVT adresine gidiliyor: {url}")
    yakalanan.clear()
    page.goto(url)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass  # SPA'da websocket olabilir, networkidle gelmeyebilir
    page.wait_for_timeout(3000)

    def dene():
        # 1) Ağ yanıtlarındaki JSON
        adaylar = []
        for govde in yakalanan:
            _json_icinde_hisse_bul(govde, adaylar)
        if adaylar:
            en_iyi = max(adaylar, key=len)
            return list(dict(en_iyi).items()), "JSON"
        # 2) DOM tablosu
        dom = _dom_tablosundan_hisse_bul(page)
        if len(dom) >= 3:
            return dom, "DOM"
        return [], None

    kayitlar, yontem = dene()

    # Bulunamadıysa 'Fon Pozisyonları' sekmesini açmayı dene
    if not kayitlar:
        for sekme in ("Fon Pozisyonları", "Portföy Dağılımı"):
            try:
                page.get_by_text(sekme, exact=False).first.click(timeout=3000)
                page.wait_for_timeout(2500)
                kayitlar, yontem = dene()
                if kayitlar:
                    break
            except Exception:
                continue

    if FVT_DEBUG:
        os.makedirs("fvt_debug", exist_ok=True)
        with open(f"fvt_debug/{fon_kodu}.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        with open(f"fvt_debug/{fon_kodu}_json.json", "w", encoding="utf-8") as f:
            json.dump(yakalanan, f, ensure_ascii=False, indent=1)

    if not kayitlar:
        print(f"UYARI: [{fon_kodu}] FVT sayfasında hisse listesi bulunamadı (FVT_DEBUG=1 ile inceleyin).")
        return None, []

    ay_etiketi = _fvt_tarih_etiketi(page)
    print(f"[{fon_kodu}] FVT: {len(kayitlar)} hisse ({yontem}), dönem: {ay_etiketi}")
    return ay_etiketi, kayitlar


# ═══════════════════════════════════════════════════════
# GEÇMİŞ + YENİ AY BİRLEŞTİRME
# ═══════════════════════════════════════════════════════
def mevcut_gecmisi_yukle():
    """Önceki çalıştırmanın JSON'unu okur: {fon: DataFrame}. Dosya yoksa boş döner."""
    if not os.path.exists(DOSYA_ADI_JSON):
        return {}
    try:
        with open(DOSYA_ADI_JSON, encoding="utf-8") as f:
            ham = json.load(f)
        fonlar = ham.get("fonlar", ham)
        return {fon: pd.DataFrame(kayit) for fon, kayit in fonlar.items() if kayit}
    except Exception as e:
        print(f"UYARI: Mevcut geçmiş dosyası okunamadı, sıfırdan başlanıyor: {e}")
        return {}


def aya_ekle(df, ay_etiketi, kayitlar):
    """FVT anlık verisini DataFrame'e ay sütunu olarak ekler; aynı ay varsa günceller."""
    ilk_kolon = "Şirket"
    oran_kolon = f"{ay_etiketi} ORAN (%)"

    if df is None or df.empty:
        df = pd.DataFrame({ilk_kolon: []})
    else:
        df = df.drop(columns=[c for c in (ay_etiketi, oran_kolon) if c in df.columns])

    oranlar = dict(kayitlar)
    mevcut = set(df[ilk_kolon])
    yeni_satirlar = [{ilk_kolon: t} for t in oranlar if t not in mevcut]
    if yeni_satirlar:
        df = pd.concat([df, pd.DataFrame(yeni_satirlar)], ignore_index=True)

    df = df.astype(object)
    df[ay_etiketi] = None                          # adet bilgisi FVT'den gelmiyor
    df[oran_kolon] = df[ilk_kolon].map(oranlar)    # listede olmayanlar NaN -> None (çıkış)
    return df


# ═══════════════════════════════════════════════════════
# ANA AKIŞ
# ═══════════════════════════════════════════════════════
def main():
    fonlar = list(dict.fromkeys(f.strip().upper() for f in FON_LISTESI if f.strip()))
    if not fonlar:
        print("Geçerli bir fon kodu tanımlanmadı. İşlem iptal edildi.")
        return

    gecmis = mevcut_gecmisi_yukle()
    print(f"Mevcut geçmiş: {len(gecmis)} fon")
    fvt_veri = {}

    with sync_playwright() as p:
        print("\nFirefox başlatılıyor (headless)...")
        browser = p.firefox.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        yakalanan = []

        def yanit_dinle(resp):
            try:
                if "json" in (resp.headers.get("content-type") or "").lower():
                    yakalanan.append(resp.json())
            except Exception:
                pass

        page.on("response", yanit_dinle)

        for fon in fonlar:
            try:
                ay, kayitlar = fvt_fon_verisi_topla(page, yakalanan, fon)
                if kayitlar:
                    fvt_veri[fon] = (ay, kayitlar)
            except Exception as e:
                print(f"HATA: [{fon}] işlemesi sırasında beklenmeyen bir hata oluştu: {e}")

        context.close()
        browser.close()

    if not fvt_veri:
        print("\nKaydedilecek hiçbir veri başarıyla çekilemedi.")
        exit(1)

    # Sonuç: önceki geçmiş + yeni ay. Bu çalışmada çekilemeyen fonlar eski haliyle korunur.
    sonuc = dict(gecmis)
    for fon, (ay, kayitlar) in fvt_veri.items():
        sonuc[fon] = aya_ekle(gecmis.get(fon), ay, kayitlar)

    json_verisi = {
        "guncelleme_zamani": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "fonlar": {}
    }
    for fon_kodu, df in sonuc.items():
        temiz_df = df.astype(object).where(pd.notnull(df), None)
        json_verisi["fonlar"][fon_kodu] = temiz_df.to_dict(orient='records')

    with open(DOSYA_ADI_JSON, 'w', encoding='utf-8') as f:
        json.dump(json_verisi, f, ensure_ascii=False, indent=2)

    print(f"\nTAMAMLANDI: {len(fvt_veri)}/{len(fonlar)} fon güncellendi, "
          f"toplam {len(sonuc)} fon '{DOSYA_ADI_JSON}' dosyasına kaydedildi.")


if __name__ == "__main__":
    main()
