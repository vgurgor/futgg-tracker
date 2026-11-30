"""Geçmiş veride eşik denemesi (backtest).

  python backtest.py                     # varsayılan ızgara
  python backtest.py --hours 24          # sadece son 24 saatin anlık görüntüleri

Her kayıtlı anlık görüntü (kart, zaman t, o anki alış fiyatı) için:
  - referans  = t'den ÖNCEKİ son N satışın medyanı (include_bids ayarına uyulur).
                İlk satır ("ayarlar") canlı sinyaldeki gibi kart tipine göre reference_rules'u kullanır;
                diğer satırlar tüm kartlara aynı N'yi uygular
  - tipik ilan = [t - listing_hours, t] arasındaki en ucuz ilanların medyanı
  - satış fiyatı, net kâr, düşüş -> analiz modülüyle aynı formüller
Fırsat sayılırsa "gerçekleşti mi" diye bakılır: t'den sonraki `resell_hours` saat içinde
satış fiyatı ya da üstünde en az bir "hemen al" satışı olduysa kart o fiyata satılabilirdi.
Aynı kart için `dedup_min` dakika içindeki tekrarlar tek fırsat sayılır.

Ayrıca "Satış fiyatı tahmini" bölümü eski kuralı (referans medyanı) ve yeni muhafazakâr kuralı
(aykırı ayıklama + son 5/10/20 medyanlarının en düşüğü) yan yana koyar: geçmişteki her an için iki
kuralın önerdiği satış fiyatına sonraki `resell_hours` saatte gerçekten satış olmuş mu?
İlan yoğunluğu indirimi geçmişe dönük sınanamaz (eski ilan derinliği kayıtlı değil).

Not: Sadece toplanmış veriye bakar; veri ne kadar uzunsa sonuç o kadar güvenilir.
"""
import argparse
import bisect
import itertools
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from futgg import config, db
from futgg.analysis import clean_prices, conservative_sale, rule_for, tick_below


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load(con, platform, hours, include_bids):
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sales = defaultdict(list)
    for r in con.execute("SELECT ea_id, sold_date, sold_price FROM sales WHERE platform=? "
                         + ("" if include_bids else "AND is_bid=0 ") + "ORDER BY sold_date", (platform,)):
        sales[r[0]].append((ts(r[1]), r[2]))
    snaps = defaultdict(list)
    for r in con.execute("SELECT ea_id, fetched_at, current_price, lowest_live_bin FROM price_snapshots "
                         "WHERE platform=? ORDER BY fetched_at", (platform,)):
        snaps[r[0]].append((ts(r[1]), r[2], r[3]))
    types = {r[0]: r[1] for r in con.execute("SELECT ea_id, card_type FROM players")}
    cutoff = ts(since)
    return sales, snaps, types, cutoff


def _ref_sales(sl, times, k, t, rule):
    """t'den önceki referans satışları ve gereken en az satış sayısı (analysis.window_sales ile aynı mantık)."""
    if rule["type"] == "sales":
        return [x[1] for x in sl[max(0, k - rule["value"]):k]], rule["value"]
    j = bisect.bisect_left(times, t - rule["value"] * 3600)
    return [x[1] for x in sl[j:k]], rule.get("min_sales", 3)


def run(sales, snaps, types, cutoff, cfg, p):
    tax = cfg["ea_tax_pct"] / 100
    lh = p["listing_hours"] * 3600
    found = hit = 0
    profit_sum = 0
    for ea, ss in snaps.items():
        sl = sales.get(ea, [])
        times = [x[0] for x in sl]
        snap_times = [x[0] for x in ss]
        rule = rule_for(types.get(ea), cfg) if p["window"] == "ayarlar" else {"type": "sales", "value": p["window"]}
        last_alert = -1e18
        for idx, (t, cur, low) in enumerate(ss):
            if t < cutoff:
                continue
            if cfg["require_listing"] and low:
                buy = low  # gerçekten alınabilecek en ucuz kopya (fut.gg fiyatı satılmış kopya olabilir)
            else:
                buy = min(v for v in (cur, low) if v) if (cur or low) else None
            if not buy or not (cfg["price_min"] <= buy <= cfg["price_max"]):
                continue
            k = bisect.bisect_left(times, t)
            prev, need = _ref_sales(sl, times, k, t, rule)
            if not prev or len(prev) < need:
                continue
            base = None
            if p.get("v2"):  # muhafazakâr fiyatlama: aykırılar ayıklanır, son 5/10/20 en düşüğü
                prev = clean_prices(prev)
            ref = statistics.median(prev) if cfg["reference"] == "median" else statistics.fmean(prev)
            if p.get("v2"):
                base = conservative_sale([x[1] for x in sl[max(0, k - 20):k]][::-1], ref)[1]
            j = bisect.bisect_left(snap_times, t - lh)
            lows = [l for (_, _, l) in ss[j:idx + 1] if l]
            lst = statistics.median(lows) if lows and p["cap"] else None
            sell_base = base if base is not None else ref
            sell = tick_below(min(sell_base, lst) if lst else sell_base)
            profit = sell * (1 - tax) - buy
            if 1 - buy / ref < p["drop"] / 100 or profit < p["profit"] or profit / buy < p.get("roi", 0) / 100:
                continue
            if t - last_alert < p["dedup_min"] * 60:
                continue
            last_alert = t
            found += 1
            profit_sum += profit
            later = sl[k:bisect.bisect_right(times, t + p["resell_hours"] * 3600)]
            if any(price >= sell for _, price in later):
                hit += 1
    return found, hit, profit_sum


def compare_sell(sales, cfg, hours=24, resell_hours=2, step_min=30):
    """Eski ve yeni satış fiyatı kuralını geçmiş satışlarda karşılaştırır (ilan verisi gerekmez).
    Her kart için `step_min` dakikada bir: o ana kadarki satışlardan iki kuralın önerdiği satış fiyatı
    hesaplanır ve sonraki `resell_hours` saatteki gerçek satışlara bakılır."""
    now = datetime.now(timezone.utc).timestamp()
    start, end = now - hours * 3600, now - resell_hours * 3600
    n = max(cfg["sales_window"], 20)
    out = {k: dict(points=0, sellable=0, share=0.0, price=0.0, over=0) for k in ("eski", "yeni")}
    for sl in sales.values():
        times = [x[0] for x in sl]
        if len(sl) < n + 3:
            continue
        t = max(start, times[n - 1] + 1)
        while t <= end:
            k = bisect.bisect_left(times, t)
            later = [x[1] for x in sl[k:bisect.bisect_right(times, t + resell_hours * 3600)]]
            if k >= n and len(later) >= 3:
                window = [x[1] for x in sl[k - cfg["sales_window"]:k]]
                last20 = [x[1] for x in sl[k - 20:k]][::-1]
                old = tick_below(statistics.median(window))
                new = tick_below(conservative_sale(last20, statistics.median(clean_prices(window)))[1])
                later_med = statistics.median(later)
                for key, price in (("eski", old), ("yeni", new)):
                    o = out[key]
                    o["points"] += 1
                    o["sellable"] += any(x >= price for x in later)
                    o["share"] += sum(x >= price for x in later) / len(later)
                    o["price"] += price
                    o["over"] += price > later_med * 1.03   # sonraki satışların medyanından %3+ yüksek tahmin
            t += step_min * 60
    return out


def print_compare(sales, cfg, hours, resell_hours):
    c = compare_sell(sales, cfg, hours, resell_hours)
    n = c["eski"]["points"]
    print(f"\nSatış fiyatı tahmini: eski ve yeni kural ({n:,} an, sonraki {resell_hours:g} saatteki gerçek satışlarla)")
    if not n:
        print("  Karşılaştırma için yeterli satış geçmişi yok.")
        return
    print(f"{'kural':>6} | {'ort. satış fiyatı':>17} {'o fiyata satış oldu':>19} {'satışların payı':>15} {'fazla iyimser':>13}")
    for key in ("eski", "yeni"):
        o = c[key]
        print(f"{key:>6} | {o['price'] / n:>17,.0f} {o['sellable'] / n * 100:>18.1f}% {o['share'] / n * 100:>14.1f}% {o['over'] / n * 100:>12.1f}%")
    print("  o fiyata satış oldu: sonraki saatlerde önerilen fiyata ya da üstüne en az bir satış var")
    print("  satışların payı: sonraki satışların yüzde kaçı önerilen fiyatta ya da üstünde")
    print("  fazla iyimser: önerilen fiyat, sonraki satışların medyanından %3'ten fazla yüksek")


def estimate(con, cfg, hours=24, resell_hours=2):
    """Verilen ayarlarla son `hours` saatte kaç fırsat çıkardı (dashboard'daki "Tahmin et").
    Kalite kuralları (risk etiketleri, üç kâr) ve ilan hataları hesaba katılmaz: sayı bir üst sınırdır."""
    sales, snaps, types, cutoff = load(con, cfg["platform"], hours, cfg["include_bids"])
    in_range = [s[0] for ss in snaps.values() for s in ss if s[0] >= cutoff]
    if not in_range:
        return {"snapshots": 0}
    span_h = max((max(in_range) - min(in_range)) / 3600, 1 / 60)
    p = dict(window="ayarlar", drop=cfg["min_drop_pct"], profit=cfg["min_profit"], roi=cfg["min_profit_pct"],
             v2=cfg["conservative_pricing"], cap=cfg["listing_cap"], listing_hours=cfg["listing_hours"], resell_hours=resell_hours,
             dedup_min=cfg["alert_cooldown_min"] or 30)
    found, hit, profit_sum = run(sales, snaps, types, cutoff, cfg, p)
    return {"snapshots": len(in_range), "span_hours": span_h, "found": found, "sellable": hit,
            "per_day": found / span_h * 24, "avg_profit": profit_sum / found if found else 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=72)
    ap.add_argument("--resell-hours", type=float, default=2)
    a = ap.parse_args()
    cfg = config.load()
    con = db.connect()
    sales, snaps, types, cutoff = load(con, cfg["platform"], a.hours, cfg["include_bids"])
    in_range = [s[0] for ss in snaps.values() for s in ss if s[0] >= cutoff]
    if not in_range:
        print(f"{cfg['platform']}: son {a.hours:g} saatte kayıtlı anlık görüntü yok. "
              "Önce collect.py ile veri topla (en az 1-2 gün önerilir).")
        return
    n_snaps = len(in_range)
    span_h = (max(in_range) - min(in_range)) / 3600
    print(f"{cfg['platform']} {cfg['price_min']:,}-{cfg['price_max']:,}: {len(snaps)} kart, {n_snaps} anlık görüntü, "
          f"~{span_h:.1f} saatlik veri\n")
    print_compare(sales, cfg, a.hours, a.resell_hours)
    print("\nFırsat sayısı (mevcut ayarlar, eski ve yeni fiyatlama kuralıyla)")
    print(f"{'N satış':>7} {'düşüş%':>6} {'min kâr':>8} {'ilan':>5} | {'fırsat':>6} {'satılabilir':>11} {'oran':>5} {'ort. kâr':>9}")
    for label, v2 in (("eski", False), ("yeni", True)):
        p = dict(window="ayarlar", drop=cfg["min_drop_pct"], profit=cfg["min_profit"], cap=cfg["listing_cap"], v2=v2,
                 listing_hours=cfg["listing_hours"], roi=cfg["min_profit_pct"], resell_hours=a.resell_hours,
                 dedup_min=cfg["alert_cooldown_min"] or 30)
        f, h, s = run(sales, snaps, types, cutoff, cfg, p)
        print(f"{label:>7} {cfg['min_drop_pct']:>6} {cfg['min_profit']:>8,} {'evet' if cfg['listing_cap'] else 'hayır':>5} | {f:>6} {h:>11} "
              f"{(h / f * 100 if f else 0):>4.0f}% {(s / f if f else 0):>9,.0f}")
    print(f"\nEşik denemeleri ({'yeni' if cfg['conservative_pricing'] else 'eski'} fiyatlama kuralıyla)")
    print(f"{'N satış':>7} {'düşüş%':>6} {'min kâr':>8} {'ilan':>5} | {'fırsat':>6} {'satılabilir':>11} {'oran':>5} {'ort. kâr':>9}")
    combos = list(itertools.product((10, 20), (5, 7, 10), (2000, 3000, 5000), (True,)))
    for window, drop, profit, cap in combos:
        p = dict(window=window, drop=drop, profit=profit, cap=cap, listing_hours=cfg["listing_hours"],
                 v2=cfg["conservative_pricing"],
                 roi=cfg["min_profit_pct"], resell_hours=a.resell_hours, dedup_min=cfg["alert_cooldown_min"] or 30)
        f, h, s = run(sales, snaps, types, cutoff, cfg, p)
        print(f"{window:>7} {drop:>6} {profit:>8,} {'evet' if cap else 'hayır':>5} | {f:>6} {h:>11} "
              f"{(h / f * 100 if f else 0):>4.0f}% {(s / f if f else 0):>9,.0f}")


if __name__ == "__main__":
    main()
