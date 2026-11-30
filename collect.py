"""Havuzdaki (min-max aralığındaki) TÜM kartların fiyat + Recent Sales verisini çeker.

  python collect.py          # tek tur
  python collect.py --loop   # sürekli: tur biter, round_pause_sec bekler, yeniden başlar

Her turun başında config.json yeniden okunur ve havuz yenilenir; ayar değişikliği
bir sonraki turda geçerli olur. Kartlar "akıllı sıra" ile çekilir (bkz. run_round): her kartın satış
hızına göre kendi yenileme aralığı vardır, fiyatı değişen kart öne geçer, sıcak kartlar daha sık çekilir.
fut.gg engellerse (doğrulama / 403 / 429) sürekli modda block_wait_min dakika beklenir.
Tur sırasında ve beklerken hızlı tarama yapılır (bkz. futgg/scanner.py): fut.gg'nin küçük sürüm dosyası
manifest_poll_sec'te bir yoklanır ve toplu fiyat dosyası yenilenir yenilenmez taranır;
fırsatlar Windows bildirimi / Discord ile bildirilir.
Aynı anda yalnızca bir toplayıcı çalışır.
"""
import argparse
import logging
import os
import socket
import sys
import time
from datetime import datetime, timezone

from futgg import analysis, client, config, db, pool, scanner

LOG = os.path.join(db.ROOT, "data", "collect.log")
LOCK_PORT = 8766  # tek kopya kilidi
_last_scan = 0.0     # son taramanın zamanı
_last_poll = 0.0     # sürüm dosyasına son bakış
_bulk_version = None  # en son taranan toplu fiyat dosyasının sürümü


class Stop(Exception):
    pass


def maybe_scan(con, cfg, log, verify=True):
    """Zamanı geldiyse hızlı tarama yapar. fut.gg doğrulamayı engellediyse True döner."""
    global _last_scan, _last_poll, _bulk_version
    now = time.time()
    if now - _last_poll < cfg["manifest_poll_sec"]:
        return False
    _last_poll = now
    try:
        # fut.gg toplu dosyayı 40-95 sn'de bir yeniler. Küçük sürüm dosyasına sık bakıp dosya
        # yenilenir yenilenmez taranır; sürüm değişmediyse en geç scan_interval_sec'te bir taranır.
        version = client.bulk_version(cfg["platform"])
        if version == _bulk_version and now - _last_scan < cfg["scan_interval_sec"]:
            return False
        _bulk_version, _last_scan = version, now
        cands, alerts, blocked = scanner.scan(con, cfg, verify=verify, log=log, version=version)
    except client.BlockedError:
        return True
    except Exception as e:  # tarama hatası toplamayı durdurmasın
        log(f"TARAMA HATASI: {e}")
        return False
    if cands:
        logging.info(f"Tarama: {cands} aday, {alerts} alarm")
    return blocked


ROUND_MIN = 15          # bir tur: havuz yenilenir, sonra bu kadar dakika sırası gelen kartlar çekilir
MIN_REFETCH_MIN = 5     # fiyatı değişen kart bile en erken bu kadar dakika sonra yeniden çekilir
CHANGE_PCT = 0.01       # toplu dosyadaki fiyat son çekimdekinden bu kadar farklıysa "fiyatı değişti"


def _epoch(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def run_round(con, cfg, log):
    """Akıllı sıra. fut.gg saatlik kota uyguladığı için her kart eşit sıklıkta çekilmez:
      - Her kartın kendi yenileme aralığı vardır (players.refresh_min): satış hızına göre
        refresh_fast_min (çok satılan) ile refresh_slow_min (az satılan) arasında. Az satılan kartta
        fut.gg'nin verdiği son 100 satış bir günü kapsar; onu sık çekmek yeni bilgi getirmez.
      - Toplu fiyat dosyası (kotasız) bir kartın fiyatının değiştiğini gösterirse o kart öne geçer.
      - Sıcak kartlar en geç hot_refresh_min'de bir, hiç verisi olmayan kartlar en önce çekilir.
    Sırası gelen kart yoksa beklenir (hızlı tarama sürer); istek boşa harcanmaz."""
    client.set_rate(cfg["api_cards_per_hour"])
    db.set_status(con, phase="havuz", message="Havuz yenileniyor")
    try:
        pool.sync(con, cfg, delay=cfg["collect_delay_sec"], log=log)
    except client.BlockedError as e:  # havuz yenilemede gelen engel de artan beklemeyle ele alınır
        raise Stop(f"havuz yenilenirken: {e}")
    platform = cfg["platform"]
    players = con.execute("SELECT * FROM players WHERE active=1").fetchall()
    last = {r[0]: (_epoch(r[1]), r[2]) for r in con.execute(
        "SELECT ea_id, MAX(fetched_at), current_price FROM price_snapshots WHERE platform=? GROUP BY ea_id", (platform,))}
    # kart -> [son çekim (epoch), o andaki fiyat, yenileme aralığı (dk)]
    state = {p["ea_id"]: [*last.get(p["ea_id"], (None, None)), p["refresh_min"]] for p in players}
    hot = set(analysis.hot_cards(con, platform, cfg["hot_cards"]))
    started, total, n = time.time(), 0, len(players)
    counts = {"ilk": 0, "fiyat": 0, "süre": 0}
    touched = set()

    def pick():
        """(kart, neden, sırası gelmiş kart sayısı) ya da (None, None, 0)."""
        now, bulk = time.time(), scanner.last_bulk
        best, due = None, 0
        for p in players:
            at, price, interval = state[p["ea_id"]]
            interval = interval or cfg["refresh_fast_min"] * 2
            if p["ea_id"] in hot and cfg["hot_refresh_min"]:
                interval = min(interval, cfg["hot_refresh_min"])
            if at is None:
                score, why = 1e6, "ilk"
            else:
                age = (now - at) / 60
                b = bulk.get(p["ea_id"]) or p["pool_price"]
                if b and price and abs(b / price - 1) >= CHANGE_PCT and age >= MIN_REFETCH_MIN:
                    score, why = 10 + age / interval, "fiyat"
                elif age >= interval:
                    score, why = age / interval, "süre"
                else:
                    continue
            due += 1
            if best is None or score > best[0]:
                best = (score, p, why)
        return (best[1], best[2], due) if best else (None, None, 0)

    def fetch(p):
        """Bir kartı çeker, kaydeder, gerekiyorsa alarm verir. Yeni satış sayısını döner."""
        if maybe_scan(con, cfg, log):
            raise Stop("hızlı taramada doğrulama engellendi (HTTP 429)")
        try:
            d = client.player_prices(p["ea_id"], platform)
        except client.BlockedError as e:
            raise Stop(str(e))
        except Exception as e:  # tek karttaki hata turu bozmasın
            log(f"HATA {p['ea_id']} {p['name']}: {e}")
            state[p["ea_id"]][0] = time.time()  # hemen tekrar denenmesin
            time.sleep(cfg["collect_delay_sec"])
            return 0
        new = db.save_prices(con, p["ea_id"], platform, d)
        interval = analysis.refresh_minutes([s.get("soldDate") for s in d.get("completedAuctions") or []],
                                            cfg["refresh_fast_min"], cfg["refresh_slow_min"])
        con.execute("UPDATE players SET refresh_min=? WHERE ea_id=?", (interval, p["ea_id"]))
        con.commit()
        state[p["ea_id"]] = [time.time(), (d.get("currentPrice") or {}).get("price"), interval]
        # tur sırasında yeni çekilen veri de Fırsat gösteriyorsa alarm (veri o an taze)
        m = analysis.evaluate(con, p["ea_id"], cfg, platform, p["card_type"])
        scanner.maybe_alert(con, cfg, dict(p), m, True, "tur", log)
        time.sleep(cfg["collect_delay_sec"])
        return new

    done, last_status = 0, 0.0
    while time.time() - started < ROUND_MIN * 60:
        p, why, due = pick()
        if time.time() - last_status >= 20:
            db.set_status(con, phase="toplama", progress=f"{done}", heartbeat=db.now_iso(),
                          message=(f"{due} kart sırada · bu tur {done} kart, {total} yeni satış" if p
                                   else f"Sırası gelen kart yok (hepsi taze) · bu tur {done} kart"))
            last_status = time.time()
        if not p:
            if maybe_scan(con, cfg, log):
                raise Stop("hızlı taramada doğrulama engellendi (HTTP 429)")
            time.sleep(2)
            continue
        total += fetch(p)
        done += 1
        counts[why] += 1
        touched.add(p["ea_id"])
    pruned = db.prune(con, cfg["retention_days"])
    mins = (time.time() - started) / 60
    log(f"Tur bitti ({platform}): {n} karttan {done} çekim ({len(touched)} kart; {counts['ilk']} ilk kez, "
        f"{counts['fiyat']} fiyatı değişti, {counts['süre']} süresi doldu), {n - len(touched)} kart taze olduğu için atlandı, "
        f"{total} yeni satış, {mins:.1f} dk" + (f", {pruned} eski kayıt silindi" if pruned else ""))
    db.set_status(con, last_round_end=db.now_iso(), last_round_min=f"{mins:.1f}", last_round_cards=done)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="sürekli çalış")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    logging.basicConfig(filename=LOG, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(message)s")

    def log(m):
        if sys.stdout:
            print(m, flush=True)
        logging.info(m)

    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        log("Başka bir toplayıcı zaten çalışıyor, çıkılıyor.")
        sys.exit(0)

    con = db.connect()
    db.set_status(con, pid=os.getpid(), mode="sürekli" if a.loop else "tek tur", started=db.now_iso(),
                  heartbeat=db.now_iso(), progress=None, phase="başlıyor", message=None)
    rnd = 0
    blocks = 0  # art arda engel sayısı: bekleme her seferinde ikiye katlanır (en fazla 2 saat)
    # Önceki çalıştırmadan kalan engel: yeniden başlatınca hemen denenmez (yeni bir engel yememek için)
    st = db.get_status(con)
    try:
        left = (datetime.fromisoformat((st.get("blocked_until") or "").replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
    except ValueError:
        left = 0
    if left > 0 and a.loop:
        blocks = int(st.get("blocks") or 1)
        log(f"Önceki fut.gg engeli sürüyor, {left / 60:.0f} dk daha bekleniyor")
        db.set_status(con, phase="engel", message=f"fut.gg engeli sürüyor, {left / 60:.0f} dk bekleniyor", heartbeat=db.now_iso())
        try:
            _sleep(con, left, config.load(), log, verify=False, wakeable=False)
        except ValueError:
            time.sleep(min(left, 60))
    while True:
        rnd += 1
        try:
            cfg = config.load()
        except ValueError as e:
            log(f"AYAR HATASI: {e}")
            db.set_status(con, phase="ayar hatası", message=str(e), heartbeat=db.now_iso())
            if not a.loop:
                sys.exit(1)
            time.sleep(60)
            continue
        db.set_status(con, round=rnd, heartbeat=db.now_iso())
        try:
            run_round(con, cfg, log)
        except Stop as e:
            log(f"ENGEL: {e}")
            if not a.loop:
                sys.exit(2)
            blocks += 1
            wait = min(cfg["block_wait_min"] * 2 ** (blocks - 1), 120)
            slow = client.slow_down()
            log(f"{blocks}. art arda engel, {wait} dk bekleniyor; tempo düşürüldü "
                f"(saatte en fazla {cfg['api_cards_per_hour'] / slow:.0f} kart)")
            db.set_status(con, blocked_until=db.now_iso_plus(wait * 60), blocks=blocks)
            db.set_status(con, phase="engel", message=f"fut.gg engelledi ({blocks}. kez), {wait} dk bekleniyor",
                          heartbeat=db.now_iso())
            # engel sırasında da tarama sürer (toplu dosya CDN'den gelir), ama API ile doğrulanmaz
            _sleep(con, wait * 60, cfg, log, verify=False, wakeable=False)
            continue
        except Exception as e:
            log(f"TUR HATASI: {e}")
            if not a.loop:
                sys.exit(1)
            _sleep(con, 60, cfg, log)
            continue
        blocks = 0
        db.set_status(con, blocked_until=None, blocks=0)
        if not a.loop:
            db.set_status(con, phase="bitti", heartbeat=db.now_iso())
            break
        db.set_status(con, phase="bekliyor", message=f"Sonraki tur {cfg['round_pause_sec']} sn sonra")
        _sleep(con, cfg["round_pause_sec"], cfg, log)


def _sleep(con, seconds, cfg=None, log=logging.info, verify=True, wakeable=True):
    """Bekler; heartbeat günceller ve zamanı gelince hızlı tarama yapar.
    Dashboard'dan 'Şimdi dene' basılırsa (wake=1) hemen döner; fut.gg engeli beklenirken dönmez
    (erken denemek yeni bir engele ve daha uzun beklemeye yol açar)."""
    end = time.time() + seconds
    db.set_status(con, wait_until=db.now_iso_plus(seconds), wake=None)
    last_hb = 0
    while time.time() < end:
        if time.time() - last_hb >= 30:
            db.set_status(con, heartbeat=db.now_iso())
            last_hb = time.time()
        if cfg and maybe_scan(con, cfg, log, verify=verify):
            verify = False  # doğrulama engellendi: bu beklemenin geri kalanında sadece toplu dosya
        if not wakeable and db.get_status(con).get("wake") == "1":
            db.set_status(con, wake=None)
        elif db.get_status(con).get("wake") == "1":
            db.set_status(con, wake=None, wait_until=None, message="Elle tetiklendi")
            logging.info("Bekleme elle kesildi")
            return
        time.sleep(2)
    db.set_status(con, wait_until=None)


if __name__ == "__main__":
    main()
