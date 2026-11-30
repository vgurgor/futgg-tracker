"""Ayarlar: proje kökündeki config.json. Kod değiştirmeden buradan oynanır.

Alanlar (README'de de var):
  platform           ps5 | pc
  price_min/max      ZORUNLU. Bu aralıktaki TÜM kartlar takip edilir (havuz)
  sales_window       referans için son kaç satış (kart tipine kural yoksa)
  reference_rules    kart tipine göre referans kuralı (gold/silver/bronze/special/icon/hero),
                     ör. {"gold": {"type": "hours", "value": 5, "min_sales": 5},
                          "special": {"type": "sales", "value": 20}}
  reference          median | average  -> son satışların ortası mı ortalaması mı
  include_bids       teklifle (bid) olan satışlar referansa dahil mi
  min_drop_pct       anlık fiyat referansın en az % kaç altında olmalı
  ea_tax_pct         satışta EA kesintisi (%)
  min_profit         kesinti sonrası minimum net kâr (coin)
  min_profit_pct     kesinti sonrası minimum net kâr, alış fiyatının yüzdesi olarak (0 = kapalı)
  all_three_pct      üç kâr kuralı: sonraki ilan, 4s ortalama ve son satışlara göre kârın üçü de
                     en az bu yüzde olmalı; son 24 saatte satış yoksa geçmez (0 = kapalı)
  require_listing    alış fiyatı = en ucuz açık ilan (ilan varsa). Kapalıyken fut.gg anlık fiyatı da
                     sayılır; o fiyat çoğu zaman az önce satılmış kopyadır
  conservative_pricing  muhafazakâr fiyatlama: aykırı satışlar ayıklanır, satış fiyatı son 5 / son 10 /
                     pencere medyanlarının en düşüğünden alınır, kalabalık tabanda ek fiyat adımı düşülür
  risk_filter        risk etiketi olan kartlar (fiyat düşüyor, yavaş satıyor, satış yok, yeni kart)
                     Fırsat yerine "Riskli" olur ve alarm verilmez
  max_data_age_min   doğrulanamayan alarm, kartın verisi bundan eskiyse gönderilmez (0 = sınır yok)
  hot_cards          son 48 saatte en çok fırsat veren kaç kart turda öne alınsın (0 = kapalı)
  hot_refresh_min    bu kartlar tur sırasında kaç dakikada bir yeniden çekilsin (0 = sadece tur başında)
  api_cards_per_hour fut.gg'den saatte en fazla kaç kart çekilsin (tur + sıcak kartlar + tarama doğrulaması).
                     fut.gg saatlik kota uygular; ~700'den sonra engelliyor. Engellendikçe kendiliğinden düşer
  refresh_fast_min   akıllı sıra: çok satılan kart en sık kaç dakikada bir çekilsin
  refresh_slow_min   akıllı sıra: az satılan kart en geç kaç dakikada bir çekilsin
  collect_delay_sec  oyuncular arası en az bekleme (sn)
  round_pause_sec    sürekli modda iki tur arası bekleme (sn)
  block_wait_min     fut.gg engellerse kaç dakika beklenip tekrar denensin
  retention_days     kaç günden eski satış/fiyat kaydı silinsin
  listing_cap        satış fiyatı = min(referans, tipik ilan) - 1 fiyat adımı (true) ya da sadece referans
  listing_hours      tipik ilan için son kaç saatin en ucuz ilanlarına bakılsın
  manifest_poll_sec  fut.gg'nin küçük sürüm dosyası kaç saniyede bir yoklansın (en az 5). Toplu fiyat
                     dosyası yenilenir yenilenmez taranır
  scan_interval_sec  sürüm değişmese bile en geç bu sürede bir tarama (en az 30)
  ea_source          EA Web App kaynak modu (RİSKLİ, bkz. futgg/source.py). ea_source_ack ile birlikte açılır
  ea_source_ack      "EA hesabım banlanabilir, riski kabul ediyorum" onayı
  ea_searches_per_hour  Web App'te saatte en fazla kaç arama
  ea_gap_sec         iki arama arası en az süre (sn; en az 10)
  ea_daily_max       günde en fazla arama (0 = sınır yok)
  ea_pause_hours     EA doğrulama isterse / istekleri sınırlarsa kaç saat durulsun
  max_verify_per_scan  taramada aday çıkan en fazla kaç kart anında doğrulansın
  alert_cooldown_min aynı kart için tekrar bildirim aralığı (fiyat daha da düşerse beklenmez)
  notify_desktop     masaüstü bildirimi (Windows / macOS / Linux masaüstü; sunucuda etkisiz)
  discord_webhook    Discord webhook adresi; boşsa Discord'a gönderilmez
"""
import json
import os

from .db import ROOT

PATH = os.path.join(ROOT, "config.json")

DEFAULTS = {
    "platform": "ps5",
    "price_min": 5000,
    "price_max": 3000000,
    "sales_window": 20,
    "reference": "median",
    "include_bids": True,
    "min_drop_pct": 10,
    "ea_tax_pct": 5,
    "min_profit": 5000,
    "min_profit_pct": 0,          # min net kâr yüzdesi (0 = kapalı)
    "all_three_pct": 0,           # üç kâr kuralı (0 = kapalı)
    "risk_filter": True,          # risk etiketli kartlara alarm verme
    "require_listing": True,      # alış fiyatı için açık ilan şartı
    "conservative_pricing": True, # aykırı ayıklama + son 5/10/20 en düşüğü + ilan yoğunluğu
    "max_data_age_min": 180,      # doğrulanamayan alarm için en eski veri yaşı (0 = sınır yok)
    "hot_cards": 15,              # turda öne alınacak "sıcak" kart sayısı (0 = kapalı)
    "hot_refresh_min": 10,        # sıcak kartların tur içinde yenilenme aralığı
    "manifest_poll_sec": 12,      # fut.gg sürüm dosyasını yoklama sıklığı
    "ea_source": False,           # EA Web App kaynak modu (riskli)
    "ea_source_ack": False,       # ban riskini kabul ediyorum
    "ea_searches_per_hour": 30,
    "ea_gap_sec": 30,
    "ea_daily_max": 400,
    "ea_pause_hours": 6,
    "api_cards_per_hour": 400,    # fut.gg kart çekimi bütçesi (saatlik)
    "refresh_fast_min": 15,       # akıllı sıra: çok satılan kartın yenileme aralığı
    "refresh_slow_min": 180,      # akıllı sıra: az satılan kartın yenileme aralığı
    "collect_delay_sec": 2,
    "round_pause_sec": 60,
    "block_wait_min": 30,
    "retention_days": 7,
    "listing_cap": True,          # satış fiyatını tipik en ucuz ilanla sınırla
    "listing_hours": 4,           # tipik ilan için kaç saatlik kayıt
    "scan_interval_sec": 60,      # hızlı tarama sıklığı (toplu fiyat dosyası, tek istek)
    "max_verify_per_scan": 5,     # taramada aday çıkan en fazla kaç kart anında doğrulansın
    "alert_cooldown_min": 30,     # aynı kart için tekrar bildirim bekleme süresi (fiyat düşmedikçe)
    "notify_desktop": False,      # masaüstü bildirimi (sunucuda ekran olmadığından etkisiz)
    "discord_webhook": "",        # Discord kanal webhook adresi (boşsa gönderilmez)
    # Kart tipine göre referans: {"type": "sales", "value": N} -> son N satış
    #                            {"type": "hours", "value": H, "min_sales": K} -> son H saatteki satışlar (en az K)
    # Kuralı olmayan tip sales_window kullanır. icon/hero için kural yoksa special kuralı kullanılır.
    "reference_rules": {
        "gold": {"type": "hours", "value": 5, "min_sales": 5},
        "special": {"type": "sales", "value": 20},
    },
}

REQUIRED = ("price_min", "price_max")
CARD_TYPES = ("gold", "silver", "bronze", "special", "icon", "hero")


def _clean_rules(raw):
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("reference_rules bir sözlük olmalı")
    out = {}
    for t, r in raw.items():
        if t not in CARD_TYPES:
            raise ValueError(f"reference_rules: bilinmeyen kart tipi '{t}' (olabilecekler: {', '.join(CARD_TYPES)})")
        if not r:  # boş bırakılan tip -> varsayılan
            continue
        typ = r.get("type")
        if typ not in ("sales", "hours"):
            raise ValueError(f"reference_rules.{t}.type 'sales' ya da 'hours' olmalı")
        try:
            val = float(r.get("value"))
            min_sales = int(float(r.get("min_sales", 3)))
        except (TypeError, ValueError):
            raise ValueError(f"reference_rules.{t}: değer sayı olmalı")
        if typ == "sales":
            val = int(val)
            if val < 3:
                raise ValueError(f"reference_rules.{t}: satış sayısı en az 3 olmalı")
            out[t] = {"type": "sales", "value": val}
        else:
            if val <= 0:
                raise ValueError(f"reference_rules.{t}: saat 0'dan büyük olmalı")
            if min_sales < 1:
                raise ValueError(f"reference_rules.{t}: min_sales en az 1 olmalı")
            out[t] = {"type": "hours", "value": int(val) if val == int(val) else val, "min_sales": min_sales}
    return out


# Eski ayar adları -> yeni adları (eski config.json'lar çalışmaya devam etsin)
RENAMED = {"notify_windows": "notify_desktop"}


def _clean(raw):
    raw = dict(raw)
    for old, new in RENAMED.items():
        if old in raw:
            v = raw.pop(old)
            raw.setdefault(new, v)
    for k in REQUIRED:
        if raw.get(k) in (None, "", 0, "0"):
            raise ValueError(f"'{k}' zorunlu: min ve max fiyat girilmeden takip çalışmaz")
    out = dict(DEFAULTS)
    for k, default in DEFAULTS.items():
        if k not in raw:
            continue
        v = raw[k]
        if isinstance(default, dict):
            out[k] = _clean_rules(v)
            continue
        try:
            if isinstance(default, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "evet", "on")
            elif isinstance(default, int):
                v = int(float(v))
            elif isinstance(default, float):
                v = float(v)
            else:
                v = str(v)
        except (TypeError, ValueError):
            raise ValueError(f"'{k}' için geçersiz değer: {raw[k]!r}")
        out[k] = v
    if out["platform"] not in ("ps5", "pc"):
        raise ValueError("platform 'ps5' ya da 'pc' olmalı")
    if out["reference"] not in ("median", "average"):
        raise ValueError("reference 'median' ya da 'average' olmalı")
    if out["sales_window"] < 3:
        raise ValueError("sales_window en az 3 olmalı")
    if out["price_min"] <= 0 or out["price_max"] <= 0:
        raise ValueError("min ve max fiyat 0'dan büyük olmalı")
    if out["price_min"] > out["price_max"]:
        raise ValueError("price_min, price_max'tan büyük olamaz")
    if out["collect_delay_sec"] < 1:
        raise ValueError("collect_delay_sec en az 1 olmalı")
    if out["scan_interval_sec"] < 30:
        raise ValueError("scan_interval_sec en az 30 olmalı (fut.gg dosyayı ~45 sn'de bir yeniliyor)")
    for k in ("min_profit_pct", "all_three_pct", "max_data_age_min", "hot_cards", "hot_refresh_min"):
        if out[k] < 0:
            raise ValueError(f"{k} 0'dan küçük olamaz")
    if out["refresh_fast_min"] < 5 or out["refresh_slow_min"] < out["refresh_fast_min"]:
        raise ValueError("refresh_fast_min en az 5 olmalı ve refresh_slow_min ondan küçük olamaz")
    if not 30 <= out["api_cards_per_hour"] <= 3600:
        raise ValueError("api_cards_per_hour 30 ile 3600 arasında olmalı")
    if out["manifest_poll_sec"] < 5:
        raise ValueError("manifest_poll_sec en az 5 olmalı")
    if out["ea_source"] and not out["ea_source_ack"]:
        raise ValueError("EA kaynak modunu açmak için önce risk onay kutusunu işaretle")
    if out["ea_gap_sec"] < 10:
        raise ValueError("ea_gap_sec en az 10 olmalı")
    if not 1 <= out["ea_searches_per_hour"] <= 240:
        raise ValueError("ea_searches_per_hour 1 ile 240 arasında olmalı")
    if out["ea_daily_max"] < 0 or out["ea_pause_hours"] < 1:
        raise ValueError("ea_daily_max 0'dan, ea_pause_hours 1'den küçük olamaz")
    if out["hot_cards"] > 200:
        raise ValueError("hot_cards en fazla 200 olabilir")
    if out["listing_hours"] < 1:
        raise ValueError("listing_hours en az 1 olmalı")
    hook = out["discord_webhook"].strip()
    if hook and not (hook.startswith("https://discord.com/api/webhooks/")
                     or hook.startswith("https://discordapp.com/api/webhooks/")):
        raise ValueError("discord_webhook bir Discord webhook adresi olmalı (https://discord.com/api/webhooks/...)")
    out["discord_webhook"] = hook
    return out


def load():
    try:
        with open(PATH, encoding="utf-8-sig") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise ValueError("config.json yok: price_min ve price_max içeren bir config.json oluştur")
    return _clean(raw)


def read_raw():
    """Doğrulamadan dosya içeriği (hatalı ayarı panelden düzeltebilmek için)."""
    try:
        with open(PATH, encoding="utf-8-sig") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save(raw):
    cfg = _clean(raw)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return cfg
