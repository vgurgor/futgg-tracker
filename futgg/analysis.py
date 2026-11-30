"""Fırsat analizi: anlık fiyat vs son N satış, EA kesintisi sonrası kâr.

Oyuncu başına (tüm parametreler config.json'dan):
  buy        alış fiyatı. require_listing açıkken (varsayılan): açık ilan varsa en ucuz açık ilan,
             yoksa fut.gg anlık fiyatı. fut.gg'nin anlık fiyatı çoğu zaman az önce SATILMIŞ ucuz
             kopyayı gösterir (ölçüldü: ilanın %5+ altındaki 32 fiyatın 27'sinde o fiyata satış vardı);
             o fiyattan alınabilecek ilan yoksa fırsat değildir. Kapalıyken min(anlık, en ucuz ilan).
             Hızlı taramada (buy_override) toplu dosyadaki fiyat aday bulmak için kullanılır;
             aday API'den çekilip ilanlarıyla doğrulanır.
  ref        referans satışların medyanı (ya da ortalaması). Hangi satışlar olduğu kart tipine
             göre reference_rules'tan gelir: ör. gold -> son 5 saat, special -> son 20 satış;
             kuralı olmayan tip -> son `sales_window` satış
  drop       1 - buy / ref                  -> anlık fiyat referansın yüzde kaç altında
  listing_ref  son `listing_hours` saatte kaydedilen en ucuz ilanların medyanı (tipik ilan)
  sell_at    min(ref, listing_ref) fiyatının bir EA fiyat adımı altı -> gerçekçi satış fiyatı
             (pazarda daha ucuz ilan varken referans fiyatına satılamaz; listing_cap=false ise sadece ref)
  net_sell   sell_at * (1 - ea_tax_pct/100) -> satınca eline geçen
  profit     net_sell - buy                 -> kesinti sonrası net kâr
  target     min(ref * (1 - min_drop_pct/100), net_sell - min_profit)
             -> iki şartı da sağlayan en yüksek alış fiyatı

Muhafazakâr fiyatlama (conservative_pricing açıkken, varsayılan):
  - Aykırı satışlar ayıklanır: pencerenin medyanından %25'ten fazla sapan satışlar sayılmaz
    (ölçüldü: satışların ~%4'ü, neredeyse hepsi yukarı yönde).
  - Satış fiyatı tek pencereden değil, son 5, son 10, son 20 satış medyanlarının ve referansın
    EN DÜŞÜĞÜNDEN alınır: eski yüksek satışlar güncel satış tahminini yükseltmesin.
  - 4 saatlik ve 24 saatlik değerler ortalama değil medyandır.
  - İlan yoğunluğu: en ucuz ilanın %3 yakınında 8+ ilan varsa satış fiyatı bir, 16+ ise iki fiyat
    adımı daha aşağıdan hesaplanır (sıraya girmemek için fiyat kırmak gerekir); hedef alış da düşer.

Sinyal (sırayla):
  VERI_AZ      kuralın istediği kadar satış yok (son N satış / saat kuralında min_sales)
  ILAN_HATASI  anlık fiyat kartın değerinin yarısı ya da altında (72 saatte satış yoksa çeyreği)
               ve kesinti sonrası en az 5.000 kâr bırakıyor. Kalite kurallarına takılmaz.
  ARALIK_DISI  anlık fiyat price_min..price_max dışında
  FIRSAT       drop >= min_drop_pct  VE  profit >= min_profit  VE  roi >= min_profit_pct
               VE kalite kurallarından geçiyor
  RISKLI       rakamlar Fırsat diyor ama kalite kurallarına takıldı (alarm verilmez):
               - risk_filter açıkken risk etiketi var (flags)
               - all_three_pct > 0 iken üç kârdan biri eşiğin altında ya da son 24 saatte satış yok
  YAKIN        anlık fiyat hedefin en fazla %3 üstünde
  NORMAL       diğerleri

Üç kâr (checks): kart şu üç fiyattan satılırsa kesinti sonrası kâr
  next   bir sonraki en ucuz ilanın bir fiyat adımı altı
  avg    son 4 saatteki satışların ortalamasının bir adım altı
  sales  son 24 saatteki satışların medyanı (3'ten az satış varsa son satış)

Risk etiketleri (flags):
  falling         4 saatlik ortalama 24 saatlik ortalamanın %5'ten fazla altında (fiyat düşüyor)
  slow            son 24 saatte 6'dan az satış (yavaş satıyor)
  no_recent_sale  son 24 saatte hiç satış yok
  new_card        kart fut.gg'ye son 24 saatte eklenmiş (yeni çıkmış kart; ilk gün fiyat çok oynar)

reasons: kart neden Fırsat değil (dashboard'da gösterilir): [{code, ...}]
break_even: zarar etmeden satılabilecek en düşük fiyat (alış / (1 - kesinti), bir üst fiyat adımı)

Bilgi amaçlı ek metrikler (sinyali ETKİLEMEZ):
  hist_pos       anlık fiyatın son 30 günün en düşük-en yüksek aralığındaki yeri (0 = dip, 1 = tepe)
  vs_hist_avg    anlık fiyatın 30 günlük ortalamaya farkı
  live_count     fut.gg'nin gördüğü açık ilan sayısı (pazarın tamamı değil, bir örnek)
  live_floor_count  en ucuz ilanın %3 yakınındaki ilan sayısı (taban derinliği)
  live_change_1h ilan sayısının ~1 saat önceye göre değişimi (arz artıyor mu)
"""
import statistics
from datetime import datetime, timezone

NEAR_PCT = 0.03
FALLING_PCT = -0.05          # 4s ort. / 24s ort. - 1 bunun altındaysa "fiyat düşüyor"
SLOW_SALES_24H = 6           # son 24 saatte bundan az satış -> "yavaş satıyor"
NEW_CARD_HOURS = 24          # kart bundan yeniyse "yeni kart"
OUTLIER_PCT = 0.25           # medyandan bu kadar sapan satış aykırı sayılır
DENSE_FLOOR = 8              # tabanda bu kadar ilan -> bir adım daha ucuza sat; iki katı -> iki adım
FRESH_MIN = 15               # fut.gg detay verisi bundan yeniyse "taze"
STALE_MIN = 45               # bundan eskiyse "bayat" (arası "normal")


def freshness(age_min, interval=None):
    """Verinin yaşı (dk) -> taze | normal | bayat | yok. Kartın kendi yenileme aralığı biliniyorsa ona
    göre: az satılan kart seyrek çekilir, bu onu bayat yapmaz (aralığın 1,5 katına kadar taze, 3 katına kadar normal)."""
    if age_min is None:
        return "yok"
    fresh, stale = (max(FRESH_MIN, interval * 1.5), max(STALE_MIN, interval * 3)) if interval else (FRESH_MIN, STALE_MIN)
    return "taze" if age_min <= fresh else "normal" if age_min <= stale else "bayat"


def refresh_minutes(sold_dates, fast, slow):
    """Kartın yenileme aralığı (dk), satış hızından: yaklaşık 12 yeni satış birikene kadar geçen süre,
    fast..slow arasına sıkıştırılır. sold_dates: fut.gg'nin verdiği son satışların ISO tarihleri."""
    ts = sorted(datetime.fromisoformat(d.replace("Z", "+00:00")).timestamp() for d in sold_dates if d)
    if len(ts) < 10:
        return float(slow)  # neredeyse hiç satılmıyor
    per_sale = (ts[-1] - ts[0]) / 60 / (len(ts) - 1)
    return float(min(slow, max(fast, per_sale * 12)))


def ea_check(con, ea_id):
    """Kartın EA Web App'te en son kontrolü (kaynak modu): {at, age_min, max_buy, min_buy_now, via} ya da None."""
    r = con.execute("SELECT * FROM ea_checked WHERE ea_id=?", (ea_id,)).fetchone()
    return dict(r, age_min=_age_min(r["at"])) if r else None
ERROR_MIN_PROFIT = 5000      # ilan hatası için en az net kâr
ERROR_RATIO = 0.5            # ilan hatası: fiyat <= değer * bu oran
ERROR_RATIO_STALE = 0.25     # son 72 saatte satış yoksa daha sıkı oran


def _sales(con, ea_id, platform, cfg, limit, since=None):
    q = "SELECT sold_date, sold_price, is_bid FROM sales WHERE ea_id=? AND platform=?"
    args = [ea_id, platform]
    if not cfg["include_bids"]:
        q += " AND is_bid=0"
    if since:
        q += " AND sold_date >= ?"
        args.append(since)
    return con.execute(q + " ORDER BY sold_date DESC LIMIT ?", (*args, limit)).fetchall()


def rule_for(card_type, cfg):
    """Kart tipinin referans kuralı. icon/hero için kural yoksa special'ınki, o da yoksa sales_window."""
    rules = cfg.get("reference_rules") or {}
    r = rules.get(card_type)
    if r is None and card_type in ("icon", "hero"):
        r = rules.get("special")
    if r is None:
        r = {"type": "sales", "value": cfg["sales_window"], "default": True}
    return r


def rule_label(r):
    return f"son {r['value']} satış" if r["type"] == "sales" else f"son {r['value']} saat"


def window_sales(con, ea_id, platform, cfg, rule):
    """Kurala göre referans satışları (yeniden eskiye) ve gereken en az satış sayısı."""
    if rule["type"] == "sales":
        return _sales(con, ea_id, platform, cfg, rule["value"]), rule["value"]
    since = _iso_minutes_ago(rule["value"] * 60)
    return _sales(con, ea_id, platform, cfg, 100000, since), rule.get("min_sales", 3)


def _iso_minutes_ago(m):
    from datetime import timedelta
    return (datetime.now(timezone.utc) - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age_min(iso):
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - t).total_seconds() / 60


def tick(price):
    """EA transfer pazarı fiyat adımı."""
    if price < 1000:
        return 50
    if price < 10000:
        return 100
    if price < 50000:
        return 250
    if price < 100000:
        return 500
    return 1000


def tick_below(price):
    """Fiyatın bir adım altındaki geçerli EA fiyatı (rakip ilanın altına koymak için)."""
    price = int(price)
    t = tick(price)
    p = (price // t) * t  # geçerli adıma yuvarla (aşağı)
    if p >= price:  # zaten geçerli fiyat: bir alttaki geçerli fiyat (aralık sınırında adım küçülür)
        t2 = tick(price - 1)
        p = ((price - 1) // t2) * t2
    return max(p, 0)


def clean_prices(prices):
    """Aykırı satışları ayıklar (sıra korunur): medyandan OUTLIER_PCT'den fazla sapanlar çıkarılır."""
    if len(prices) < 4:
        return list(prices)
    med = statistics.median(prices)
    return [p for p in prices if abs(p / med - 1) <= OUTLIER_PCT] or list(prices)


def conservative_sale(prices, ref=None):
    """prices: yeniden eskiye son satışlar (en fazla 20 tanesine bakılır). Aykırılar ayıklandıktan
    sonra son 5, son 10 ve son 20 satış medyanlarının (ve verilmişse referansın) en düşüğü:
    (dayanak, değer, {pencere: medyan}). Dayanak: sales (referans) | recent5 | recent10 | recent20."""
    c = clean_prices(list(prices)[:20])
    meds = {f"recent{n}": statistics.median(c[:n]) for n in (5, 10, 20) if len(c) >= n}
    if ref is not None:
        meds["sales"] = ref
    if not meds:
        meds["sales"] = statistics.median(c)
    basis = min(meds, key=lambda k: (meds[k], k != "sales"))
    return basis, meds[basis], meds


def density_ticks(floor_count):
    """Tabandaki ilan sayısına göre satış fiyatının kaç ek adım aşağıdan hesaplanacağı."""
    if not floor_count:
        return 0
    return 2 if floor_count >= 2 * DENSE_FLOOR else 1 if floor_count >= DENSE_FLOOR else 0


def tick_floor(price):
    """Fiyata eşit ya da altındaki ilk geçerli EA fiyatı."""
    price = int(price)
    t = tick(price)
    return (price // t) * t


def tick_up(price):
    """Fiyata eşit ya da üstündeki ilk geçerli EA fiyatı."""
    price = int(-(-price // 1))
    t = tick(price)
    return -(-price // t) * t


def break_even(buy, tax):
    """Zarar etmeden satılabilecek en düşük fiyat (kesinti sonrası alış fiyatını karşılayan)."""
    return tick_up(buy / (1 - tax)) if buy else None


def typical_listing(con, ea_id, platform, hours):
    """Son `hours` saatte kaydedilen en ucuz ilan fiyatlarının medyanı ve kaç kayıttan çıktığı."""
    vals = [r[0] for r in con.execute(
        "SELECT lowest_live_bin FROM price_snapshots WHERE ea_id=? AND platform=? AND fetched_at>=? "
        "AND lowest_live_bin IS NOT NULL", (ea_id, platform, _iso_minutes_ago(hours * 60)))]
    return (statistics.median(vals) if vals else None), len(vals)


def evaluate(con, ea_id, cfg, platform=None, card_type=None, buy_override=None):
    platform = platform or cfg["platform"]
    row = con.execute("SELECT card_type, created_at, refresh_min FROM players WHERE ea_id=?", (ea_id,)).fetchone()
    if card_type is None:
        card_type = row["card_type"] if row else None
    card_age_min = _age_min(row["created_at"]) if row else None
    rule = rule_for(card_type, cfg)
    base = {"rule": rule_label(rule), "rule_obj": rule, "rule_default": bool(rule.get("default"))}
    snap = con.execute(
        "SELECT * FROM price_snapshots WHERE ea_id=? AND platform=? ORDER BY fetched_at DESC LIMIT 1",
        (ea_id, platform)).fetchone()
    if not snap:
        return dict(base, signal="VERI_AZ", freshness="yok", ea_check=ea_check(con, ea_id))
    sales, n = window_sales(con, ea_id, platform, cfg, rule)
    prices = [s["sold_price"] for s in sales]
    # Alınabilecek en ucuz fiyat: fut.gg'nin anlık fiyatı ile açık ilanların en ucuzu
    candidates = [v for v in (snap["current_price"], snap["lowest_live_bin"]) if v]
    if buy_override:
        buy = buy_override
    elif cfg["require_listing"] and snap["lowest_live_bin"]:
        buy = snap["lowest_live_bin"]  # gerçekten alınabilecek en ucuz kopya
    else:
        buy = min(candidates) if candidates else None
    tax = cfg["ea_tax_pct"] / 100
    min_drop = cfg["min_drop_pct"] / 100

    # --- Bilgi amaçlı (sinyali etkilemez): 30 günlük fiyat aralığı ve arz ---
    hist = [h["price"] for h in con.execute(
        "SELECT price FROM daily_history WHERE ea_id=? AND platform=? ORDER BY date DESC LIMIT 30",
        (ea_id, platform))]
    h_min, h_max = (min(hist), max(hist)) if hist else (None, None)
    h_avg = statistics.fmean(hist) if hist else None
    hist_pos = (buy - h_min) / (h_max - h_min) if buy and hist and h_max > h_min else None
    prev = con.execute(
        "SELECT live_count FROM price_snapshots WHERE ea_id=? AND platform=? AND fetched_at<=? "
        "ORDER BY fetched_at DESC LIMIT 1",
        (ea_id, platform, _iso_minutes_ago(60))).fetchone()
    live_change = (snap["live_count"] - prev["live_count"]
                   if prev and prev["live_count"] is not None and snap["live_count"] is not None else None)

    # --- Üç kâr, trend, risk etiketleri: son 72 saatin satışlarından ---
    recent = _sales(con, ea_id, platform, cfg, 100000, _iso_minutes_ago(72 * 60))
    p24 = [s["sold_price"] for s in recent if _age_min(s["sold_date"]) <= 24 * 60]
    p4 = [s["sold_price"] for s in recent if _age_min(s["sold_date"]) <= 4 * 60]
    cons = cfg["conservative_pricing"]
    if cons:  # aykırılar ayıklanır, ortalama yerine medyan
        p24, p4 = clean_prices(p24), clean_prices(p4)
    mid = statistics.median if cons else statistics.fmean
    avg4h = mid(p4) if len(p4) >= 3 else None
    avg24h = mid(p24) if len(p24) >= 3 else None
    trend = avg4h / avg24h - 1 if avg4h and avg24h else None
    recent_sale = statistics.median(p24) if len(p24) >= 3 else (p24[0] if p24 else None)
    next_up = con.execute(
        "SELECT MIN(buy_now) FROM live_listings WHERE ea_id=? AND platform=? AND buy_now>?",
        (ea_id, platform, buy or 0)).fetchone()[0] if buy else None

    def at(sell, under=True):
        if not sell or not buy:
            return None
        s = tick_below(sell) if under else (int(sell) // tick(int(sell))) * tick(int(sell))
        pr = s * (1 - tax) - buy
        return {"sell": s, "profit": pr, "pct": pr / buy}
    checks = {"next": at(next_up), "avg": at(avg4h), "sales": at(recent_sale, under=False)}

    flags = []
    if trend is not None and trend <= FALLING_PCT:
        flags.append("falling")
    if not p24:
        flags.append("no_recent_sale")
    elif len(p24) < SLOW_SALES_24H:
        flags.append("slow")
    if card_age_min is not None and card_age_min < NEW_CARD_HOURS * 60:
        flags.append("new_card")

    r = {
        **base, "min_needed": n,
        "checks": checks, "flags": flags, "reasons": [], "next_up": next_up,
        "avg4h": avg4h, "avg24h": avg24h, "trend": trend, "sales_24h": len(p24),
        "break_even": break_even(buy, tax), "listing_error": False,
        "hist_min": h_min, "hist_max": h_max, "hist_avg": h_avg, "hist_days": len(hist),
        "hist_pos": hist_pos, "vs_hist_avg": buy / h_avg - 1 if buy and h_avg else None,
        "live_median_bin": snap["live_median_bin"], "live_floor_count": snap["live_floor_count"],
        "live_change_1h": live_change,
        "buy": buy, "current": snap["current_price"], "lowest_live_bin": snap["lowest_live_bin"],
        "live_count": snap["live_count"], "momentum24": snap["momentum24"],
        "min_price": snap["min_price"], "max_price": snap["max_price"],
        "fetched_at": snap["fetched_at"], "data_age_min": _age_min(snap["fetched_at"]),
        "freshness": freshness(_age_min(snap["fetched_at"]), row["refresh_min"] if row else None),
        "refresh_min": row["refresh_min"] if row else None,
        "price_updated_at": snap["price_updated_at"], "price_age_min": _age_min(snap["price_updated_at"]),
        "last_sale_at": sales[0]["sold_date"] if sales else None, "ea_check": ea_check(con, ea_id),
        "sales_count": len(prices), "spark": prices[:60][::-1],
        "ref": None, "drop": None, "net_sell": None, "profit": None, "roi": None, "target": None,
        "listing_ref": None, "listing_points": 0, "sell_at": None, "sell_basis": None,
        "medians": None, "outliers": 0, "density_ticks": 0,
        "window_min": None, "last_sale_age_min": _age_min(sales[0]["sold_date"]) if sales else None,
    }
    if len(prices) < n or not buy:
        r["signal"] = "VERI_AZ"
        return r

    medians, outliers, extra = None, 0, 0
    if cons:
        cleaned = clean_prices(prices)
        outliers = len(prices) - len(cleaned)
        ref = statistics.median(cleaned) if cfg["reference"] == "median" else statistics.fmean(cleaned)
        # Satış dayanağı: son 5 / 10 / 20 satış medyanlarının ve referansın en düşüğü
        # (referans penceresi ayarı ne olursa olsun son 20 satışa bakılır)
        wide = [s["sold_price"] for s in _sales(con, ea_id, platform, cfg, 20)]
        basis, sell_base, medians = conservative_sale(wide, ref)
    else:
        ref = statistics.median(prices) if cfg["reference"] == "median" else statistics.fmean(prices)
        basis, sell_base = "sales", ref
    # Tipik ilan sınırı: pazarda daha ucuz ilan varken satış referansına satılamaz.
    listing_ref, listing_points = (typical_listing(con, ea_id, platform, cfg["listing_hours"])
                                   if cfg["listing_cap"] else (None, 0))
    if listing_ref and listing_ref < sell_base:
        basis, sell_base = "listing", listing_ref
    sell_at = tick_below(sell_base)
    if cons:  # taban kalabalıksa sıraya girmemek için daha da kırmak gerekir
        extra = density_ticks(snap["live_floor_count"])
        for _ in range(extra):
            sell_at = tick_below(sell_at)
    net_sell = sell_at * (1 - tax)
    profit = net_sell - buy
    min_roi = cfg["min_profit_pct"] / 100
    roi = profit / buy
    target = min(ref * (1 - min_drop), net_sell - cfg["min_profit"], net_sell / (1 + min_roi))

    # İlan hatası: kartın değeri = referans, 24 saatlik ortalama ve son satışın en düşüğü
    worth = min(v for v in (ref, avg24h * 0.98 if avg24h else None,
                            recent[0]["sold_price"] if recent else None) if v)
    is_error = (buy <= worth * (ERROR_RATIO if recent else ERROR_RATIO_STALE)
                and worth * (1 - tax) - buy >= ERROR_MIN_PROFIT)

    # Neden Fırsat değil: rakam şartları ve kalite kuralları
    reasons, quality = [], []
    if 1 - buy / ref < min_drop:
        reasons.append({"code": "drop", "have": 1 - buy / ref, "need": min_drop})
    if profit < cfg["min_profit"]:
        reasons.append({"code": "profit", "have": profit, "need": cfg["min_profit"]})
    if min_roi > 0 and roi < min_roi:
        reasons.append({"code": "roi", "have": roi, "need": min_roi})
    if cfg["risk_filter"]:
        quality += [{"code": "flag", "flag": f} for f in flags]
    need3 = cfg["all_three_pct"] / 100
    if need3 > 0:
        if not checks["sales"]:
            quality.append({"code": "three_missing"})
        quality += [{"code": "three", "which": k, "have": c["pct"], "need": need3}
                    for k, c in checks.items() if c and c["pct"] < need3]
    first = datetime.fromisoformat(sales[-1]["sold_date"].replace("Z", "+00:00"))
    last = datetime.fromisoformat(sales[0]["sold_date"].replace("Z", "+00:00"))
    r.update(ref=ref, drop=1 - buy / ref, net_sell=net_sell, profit=profit, roi=roi,
             target=target, window_min=(last - first).total_seconds() / 60,
             listing_ref=listing_ref, listing_points=listing_points, sell_at=sell_at, sell_basis=basis,
             medians=medians, outliers=outliers, density_ticks=extra,
             listing_error=is_error, worth=worth)

    if is_error and buy <= cfg["price_max"]:
        # Hatalı ilan fiyatı price_min'in altına düşebilir; kartın kendisi havuzda olduğu için sayılır.
        r["signal"] = "ILAN_HATASI"
    elif not (cfg["price_min"] <= buy <= cfg["price_max"]):
        r["signal"] = "ARALIK_DISI"
        reasons = [{"code": "range"}]
    elif not reasons:
        r["signal"] = "RISKLI" if quality else "FIRSAT"
        reasons = quality
    elif target > 0 and buy <= target * (1 + NEAR_PCT):
        r["signal"] = "YAKIN"
    else:
        r["signal"] = "NORMAL"
    r["reasons"] = [] if r["signal"] in ("FIRSAT", "ILAN_HATASI") else reasons
    return r


ORDER = {"ILAN_HATASI": 0, "FIRSAT": 1, "RISKLI": 2, "YAKIN": 3, "NORMAL": 4, "ARALIK_DISI": 5, "VERI_AZ": 6}
ALERT_SIGNALS = ("FIRSAT", "ILAN_HATASI")


def hot_cards(con, platform, limit, hours=48):
    """Son `hours` saatte fiyatı en çok fırsat seviyesine düşen kartlar: {ea_id: {"alerts": n}}.
    Hem alarmlar hem de hızlı taramanın adayları (ilanı biz bakana kadar satılmış olsa bile) sayılır;
    alarm 3 aday değerindedir. En çok düşenden başlayarak sıralı (dict sırası = öncelik sırası)."""
    if limit <= 0:
        return {}
    since = _iso_minutes_ago(hours * 60)
    rows = con.execute(
        """SELECT ea_id, SUM(n) n, SUM(w) w FROM (
               SELECT ea_id, 1 n, 3 w FROM alerts WHERE platform=? AND created_at>=?
               UNION ALL
               SELECT ea_id, 1 n, 1 w FROM scan_candidates WHERE platform=? AND at>=?)
           GROUP BY ea_id ORDER BY w DESC, n DESC LIMIT ?""",
        (platform, since, platform, since, limit)).fetchall()
    return {r["ea_id"]: {"alerts": r["n"]} for r in rows}


def summary(con, cfg, platform=None):
    platform = platform or cfg["platform"]
    hot = hot_cards(con, platform, cfg["hot_cards"])
    out = [dict(dict(p), **evaluate(con, p["ea_id"], cfg, platform, p["card_type"]),
                alerts_48h=hot.get(p["ea_id"], {}).get("alerts", 0))
           for p in con.execute("SELECT * FROM players WHERE active=1").fetchall()]
    out.sort(key=lambda r: (ORDER[r["signal"]], -(r.get("profit") or -1e12)))
    last = con.execute("SELECT MAX(fetched_at) FROM price_snapshots WHERE platform=?", (platform,)).fetchone()[0]
    return {"platform": platform, "last_collect": last, "config": cfg, "players": out}


def player_detail(con, ea_id, cfg, platform=None, extra_sales=30):
    platform = platform or cfg["platform"]
    p = con.execute("SELECT * FROM players WHERE ea_id=?", (ea_id,)).fetchone()
    if not p:
        return None
    rule = rule_for(p["card_type"], cfg)
    in_window, _ = window_sales(con, ea_id, platform, cfg, rule)
    # referans penceresindeki satışlar + bağlam için daha eski extra_sales satış
    sales = _sales(con, ea_id, platform, cfg, len(in_window) + extra_sales)[::-1]
    since = sales[0]["sold_date"] if sales else "9999"
    return {
        "player": dict(p),
        "metrics": evaluate(con, ea_id, cfg, platform, p["card_type"]),
        "window": len(in_window),
        "rule": rule_label(rule),
        "rule_obj": rule,
        "sales": [dict(s) for s in sales],
        "snapshots": [dict(r) for r in con.execute(
            "SELECT fetched_at, current_price FROM price_snapshots WHERE ea_id=? AND platform=? "
            "AND fetched_at>=? ORDER BY fetched_at", (ea_id, platform, since))],
        "history": [dict(r) for r in con.execute(
            "SELECT date, price FROM daily_history WHERE ea_id=? AND platform=? ORDER BY date DESC LIMIT 30",
            (ea_id, platform))][::-1],
        "listings": [dict(r) for r in con.execute(
            "SELECT buy_now, starting_bid, end_date, fetched_at FROM live_listings "
            "WHERE ea_id=? AND platform=? ORDER BY buy_now", (ea_id, platform))],
        "supply": [dict(r) for r in con.execute(
            "SELECT fetched_at, live_count, lowest_live_bin FROM price_snapshots WHERE ea_id=? AND platform=? "
            "AND fetched_at>=? ORDER BY fetched_at", (ea_id, platform, _iso_minutes_ago(24 * 60)))],
    }
