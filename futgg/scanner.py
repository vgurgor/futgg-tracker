"""Hızlı tarama ve alarm.

Tarama (fut.gg toplu dosyayı yeniledikçe; en geç scan_interval_sec'te bir):
  1. fut.gg'nin toplu fiyat dosyası çekilir (CDN, tek istek; fut.gg ~45 sn'de bir yeniler).
  2. Takipteki her kart, bu taze fiyatla ve veritabanındaki referanslarla değerlendirilir.
  3. Fırsat görünen kartlardan en kârlı `max_verify_per_scan` tanesi API'den o an tekrar çekilir
     (satışlar + ilanlar güncellenir) ve yeniden değerlendirilir.
  4. Hâlâ Fırsat (ya da İlan hatası) ise alarm kaydedilir ve bildirim gönderilir.
fut.gg API'si engelliyse (429) doğrulama yapılmaz; alarm "doğrulanmadı" olarak işaretlenir.
Doğrulanamayan alarm, kartın veritabanındaki verisi max_data_age_min'den eskiyse gönderilmez
(referans bayatsa "fırsat" yanıltıcı olur). İlan hataları adaylar arasında en öne alınır.
"""
import logging
from datetime import datetime, timedelta, timezone

from . import analysis, client, db, notify

# Bekleme süresi içinde aynı kart ancak fiyat son bildirimden en az bu kadar düştüyse tekrar bildirilir
REALERT_DROP = 0.02


def _recent_alert(con, ea_id, platform, minutes):
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return con.execute(
        "SELECT buy FROM alerts WHERE ea_id=? AND platform=? AND created_at>=? ORDER BY created_at DESC LIMIT 1",
        (ea_id, platform, since)).fetchone()


def maybe_alert(con, cfg, player, m, verified, source, log=logging.info):
    """m: analysis.evaluate sonucu. Fırsat ya da ilan hatasıysa ve yakın zamanda (benzer fiyata)
    bildirilmediyse alarm verir."""
    if m.get("signal") not in analysis.ALERT_SIGNALS:
        return False
    is_error = m["signal"] == "ILAN_HATASI"
    age, max_age = m.get("data_age_min"), cfg["max_data_age_min"]
    if not verified and max_age and (age is None or age > max_age):
        return False  # doğrulanamadı ve eldeki veri bayat
    platform = cfg["platform"]
    last = _recent_alert(con, player["ea_id"], platform, cfg["alert_cooldown_min"])
    if last and m["buy"] > last["buy"] * (1 - REALERT_DROP):
        return False  # yakın zamanda aynı/benzer fiyata zaten bildirildi
    con.execute(
        """INSERT INTO alerts (ea_id, platform, created_at, buy, ref, listing_ref, sell_at, profit, roi,
               drop_pct, verified, source, kind) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (player["ea_id"], platform, db.now_iso(), m["buy"], round(m["ref"]),
         round(m["listing_ref"]) if m.get("listing_ref") else None, m["sell_at"], round(m["profit"]),
         m["roi"], m["drop"], int(verified), source, "hata" if is_error else "firsat"))
    con.commit()
    a = {**player, **m, "ref": round(m["ref"]), "profit": round(m["profit"]), "platform": platform,
         "listing_ref": round(m["listing_ref"]) if m.get("listing_ref") else None,
         "listing_hours": cfg["listing_hours"], "verified": verified, "is_error": is_error}
    label = "İLAN HATASI" if is_error else "ALARM"
    log(f"{label} {player['name']} {m['buy']:,} -> sat {m['sell_at']:,}, kâr {round(m['profit']):,}"
        + ("" if verified else " (doğrulanmadı)"))
    if cfg["notify_desktop"]:
        notify.desktop(
            f"{'İlan hatası' if is_error else 'Fırsat'}: {player['name']} {player.get('overall') or ''} — {m['buy']:,}",
            f"Sat {m['sell_at']:,}+ · kâr +{round(m['profit']):,} ({m['roi'] * 100:.1f}%) · "
            f"başa baş {m['break_even']:,}" + ("" if verified else " · doğrulanmadı"))
    if cfg["discord_webhook"]:
        notify.discord(cfg["discord_webhook"], a)
    return True


CANDIDATE_DEDUP_MIN = 10  # aynı kart bu süre içinde bir kez aday olarak kaydedilir
VERIFY_COOLDOWN_SEC = 600  # doğrulanıp fırsat çıkmayan kart, fiyatı daha da düşmedikçe bu süre tekrar çekilmez
_verified = {}             # ea_id -> (zaman, o anki toplu fiyat)
last_bulk = {}             # en son taranan toplu fiyat dosyası {ea_id: fiyat} (toplayıcının akıllı sırası kullanır)


def _record_candidate(con, cfg, p, m):
    """Adayı kaydeder ("sıcak kart" sıralaması bunlardan çıkar) ve EA kaynak modu açıksa
    Web App'te aranmak üzere sıraya koyar."""
    platform = cfg["platform"]
    since = (datetime.now(timezone.utc) - timedelta(minutes=CANDIDATE_DEDUP_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not con.execute("SELECT 1 FROM scan_candidates WHERE ea_id=? AND platform=? AND at>=?",
                       (p["ea_id"], platform, since)).fetchone():
        con.execute("INSERT INTO scan_candidates (ea_id, platform, at, bulk, signal) VALUES (?,?,?,?,?)",
                    (p["ea_id"], platform, db.now_iso(), m["buy"], m["signal"]))
    if cfg["ea_source"] and cfg["ea_source_ack"] and m.get("target") and m["target"] > 0:
        # hedef alışa kadar ara: orada ilan varsa gerçek fırsattır
        con.execute("INSERT OR REPLACE INTO ea_queue VALUES (?,?,?,?)",
                    (p["ea_id"], analysis.tick_floor(max(m["target"], m["buy"])), db.now_iso(), "tarama"))


def scan(con, cfg, verify=True, log=logging.info, version=None):
    """Bir tarama yapar. Dönüş: (aday sayısı, alarm sayısı, fut.gg engelledi mi)."""
    platform = cfg["platform"]
    global last_bulk
    prices = last_bulk = client.bulk_prices(platform, version)
    players = con.execute("SELECT * FROM players WHERE active=1").fetchall()
    candidates = []
    for p in players:
        bulk = prices.get(p["ea_id"])
        if not bulk:
            continue
        m = analysis.evaluate(con, p["ea_id"], cfg, platform, p["card_type"], buy_override=bulk)
        if m.get("signal") in analysis.ALERT_SIGNALS:
            candidates.append((m["profit"], p, m))
            _record_candidate(con, cfg, p, m)
    con.commit()
    # ilan hataları en önce (saniyeler içinde gider), sonra en kârlılar
    candidates.sort(key=lambda c: (c[2]["signal"] != "ILAN_HATASI", -c[0]))

    alerts, blocked = 0, False
    now = datetime.now(timezone.utc).timestamp()
    # az önce doğrulanıp fırsat çıkmayanlar (fut.gg fiyatı satılmış kopyayı göstermeye devam eder)
    # yeniden çekilmez: her taramada aynı kart için istek harcanmasın
    fresh = [c for c in candidates if not (c[1]["ea_id"] in _verified
             and now - _verified[c[1]["ea_id"]][0] < VERIFY_COOLDOWN_SEC
             and c[2]["buy"] >= _verified[c[1]["ea_id"]][1] * (1 - REALERT_DROP))]
    for i, (_, p, m) in enumerate(fresh[:cfg["max_verify_per_scan"]]):
        if verify and not blocked:
            try:
                _verified[p["ea_id"]] = (now, m["buy"])
                d = client.player_prices(p["ea_id"], platform)
                db.save_prices(con, p["ea_id"], platform, d)
                bulk = m["buy"]
                m = analysis.evaluate(con, p["ea_id"], cfg, platform, p["card_type"])
                if m.get("signal") not in analysis.ALERT_SIGNALS:
                    logging.info(f"Aday düştü {p['name']}: toplu fiyat {bulk:,}, en ucuz ilan "
                                 f"{m.get('lowest_live_bin') or 0:,} ({m.get('live_count') or 0} ilan), "
                                 f"referans {round(m['ref']) if m.get('ref') else 0:,} -> {m.get('signal')}")
                alerts += maybe_alert(con, cfg, dict(p), m, True, "tarama", log)
                client.polite_sleep(cfg["collect_delay_sec"])
                continue
            except client.BlockedError:
                blocked = True
            except Exception as e:
                log(f"Doğrulama hatası {p['name']}: {e}")
                continue
        alerts += maybe_alert(con, cfg, dict(p), m, False, "tarama", log)
    db.set_status(con, last_scan=db.now_iso(), last_scan_candidates=len(candidates), last_scan_alerts=alerts)
    return len(candidates), alerts, blocked
