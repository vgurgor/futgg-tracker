"""Dashboard sunucusu: http://127.0.0.1:8765

  python server.py [--host 127.0.0.1] [--port 8765]

Sunucuda dışarıdan erişim için --host 0.0.0.0 verilir. Bu durumda FUTGG_PASSWORD ortam
değişkeni zorunludur: dashboard HTTP Basic Auth ile korunur (kullanıcı adı: FUTGG_USER, varsayılan
"futgg"). Şifre internete açık sunucuda HTTPS (ör. önde bir ters vekil) olmadan düz metin gider.
API:
  GET  /api/summary                 -> havuzdaki kartların analizi
  GET  /api/player/<eaId>           -> tek kart detayı
  GET  /api/config                  -> config.json
  POST /api/config                  -> config.json'u kaydeder (JSON gövde)
  GET  /api/collector               -> sürekli toplayıcının durumu
  GET  /api/alerts                  -> son 50 fırsat alarmı
  POST /api/alerts/<id>             -> alarmı işaretler: {"status": "got"|"gone"|"sold"|null, "paid", "sold_price"}
  GET  /api/profits                 -> alınan / satılan kartlar, gerçek kâr, saate göre alarm dağılımı
  POST /api/estimate                -> gövdedeki ayarlarla son 24 saatte kaç fırsat çıkardı (kaydetmez)
  GET  /api/source                  -> EA Web App kaynak modunun durumu
  POST /api/source/next             -> (eklenti) sıradaki arama işi
  POST /api/source/result           -> (eklenti) arama sonucu
  POST /api/source/resume           -> EA uyarısı sonrası duraklatmayı kaldırır
  POST /api/source/check/<eaId>     -> (dashboard) kart açılınca EA'da canlı fiyatı sorar (öncelikli arama)
  POST /api/source/collectors       -> (dashboard) yeni toplayıcı: {"name"} -> anahtar
  POST /api/source/collectors/<key> -> (dashboard) {"enabled": bool} | {"delete": true} | {"resume": true}

Toplayıcı eklentileri /api/source/next ve /api/source/result uçlarına "X-Collector-Key" başlığıyla
bağlanır; geçerli anahtar dashboard şifresinin yerini tutar (başka hiçbir uca erişim vermez).
  POST /api/notify/test             -> ayarlı bildirim kanallarına test bildirimi gönderir
  POST /api/collector/start         -> toplayıcı çalışmıyorsa başlatır (collect.py --loop)
"""
import argparse
import base64
import hmac
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import backtest
from futgg import analysis, config, db, notify, source

WEB = os.path.join(db.ROOT, "web")
ALIVE_SEC = 120  # heartbeat bundan eskiyse toplayıcı çalışmıyor sayılır
AUTH = None      # "Basic ..." başlığının beklenen değeri (FUTGG_PASSWORD verilmişse)


def collector_status(con):
    s = db.get_status(con)
    hb = s.get("heartbeat")
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb.replace("Z", "+00:00"))).total_seconds() if hb else None
    s["alive"] = age is not None and age < ALIVE_SEC
    s["heartbeat_age_sec"] = age
    return s


ALERT_COLS = """a.*, p.name, p.overall, p.position, p.rarity, p.card_type, p.image_url, p.url
                FROM alerts a JOIN players p ON p.ea_id = a.ea_id"""


def _alert_row(r, tax):
    """Alarm satırı + başa baş fiyatı ve (satıldıysa) gerçek kâr."""
    d = dict(r)
    paid = d["paid"] or d["buy"]
    d["break_even"] = analysis.break_even(paid, tax)
    d["real_profit"] = round(d["sold_price"] * (1 - tax) - paid) if d["status"] == "sold" and d["sold_price"] else None
    return d


def profits(con, cfg):
    """Kâr takibi: 'aldım' / 'sattım' diye işaretlenen alarmlar ve özetleri."""
    tax = cfg["ea_tax_pct"] / 100
    rows = [_alert_row(r, tax) for r in con.execute(
        f"SELECT {ALERT_COLS} WHERE a.status IN ('got', 'sold') ORDER BY COALESCE(a.sold_at, a.created_at) DESC")]
    sold = [r for r in rows if r["status"] == "sold"]
    now = datetime.now(timezone.utc)

    def total(days):
        since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ") if days else ""
        xs = [r["real_profit"] for r in sold if r["real_profit"] is not None and (r["sold_at"] or "") >= since]
        return {"profit": sum(xs), "count": len(xs)}

    counts = {r[0] or "open": r[1] for r in con.execute("SELECT status, COUNT(*) FROM alerts GROUP BY status")}
    got, gone = counts.get("got", 0) + counts.get("sold", 0), counts.get("gone", 0)
    by_hour = [0] * 24  # alarmların UTC saatine göre dağılımı (dashboard yerel saate çevirir)
    for (created,) in con.execute("SELECT created_at FROM alerts"):
        by_hour[int(created[11:13])] += 1
    return {
        "totals": {"day": total(1), "week": total(7), "month": total(30), "all": total(0)},
        "waiting": [r for r in rows if r["status"] == "got"], "sold": sold[:100],
        "got": got, "gone": gone, "hit_rate": got / (got + gone) if got + gone else None,
        "alerts": sum(counts.values()), "by_hour_utc": by_hour,
    }


def mark_alert(con, alert_id, body):
    """Alarmı aldım / kaçtı / sattım diye işaretler ya da işareti kaldırır (status: null)."""
    row = con.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
    if not row:
        return None
    status = body.get("status")
    if status not in (None, "got", "gone", "sold"):
        raise ValueError("status 'got', 'gone', 'sold' ya da null olmalı")

    def money(k):
        v = body.get(k)
        if v in (None, ""):
            return None
        try:
            v = int(float(v))
        except (TypeError, ValueError):
            raise ValueError(f"{k} sayı olmalı")
        if not 0 < v <= 15_000_000:
            raise ValueError(f"{k} 1 ile 15.000.000 arasında olmalı")
        return v
    paid, sold_price = money("paid"), money("sold_price")
    if status == "sold" and not sold_price:
        raise ValueError("satış fiyatı gerekli")
    if status in (None, "gone"):
        paid = sold_price = sold_at = None
    else:
        paid = paid or row["paid"] or row["buy"]
        sold_at = (row["sold_at"] or db.now_iso()) if status == "sold" else None
        sold_price = sold_price if status == "sold" else None
    con.execute("UPDATE alerts SET status=?, paid=?, sold_price=?, sold_at=? WHERE id=?",
                (status, paid, sold_price, sold_at, alert_id))
    con.commit()
    return dict(con.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone())


def start_collector():
    """collect.py --loop'u bu süreçten bağımsız başlatır (dashboard kapansa da çalışmaya devam eder)."""
    exe, kw = sys.executable, {}
    if sys.platform == "win32":
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")  # konsol penceresi açılmasın
        if os.path.exists(pyw):
            exe = pyw
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([exe, os.path.join(db.ROOT, "collect.py"), "--loop"], cwd=db.ROOT, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, *a):
        pass

    def _authorized(self):
        if AUTH is None:
            return True
        if hmac.compare_digest(self.headers.get("Authorization", ""), AUTH):
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="futgg-tracker", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _same_origin(self, path=""):
        """Başka bir sitenin tarayıcı üzerinden POST atmasını engeller (CSRF).
        Kaynak modu eklentisi (chrome-extension://...) sadece kendi iki ucuna yazabilir."""
        origin = self.headers.get("Origin")
        if not origin or urlparse(origin).netloc == self.headers.get("Host"):
            return True
        return origin.startswith("chrome-extension://") and path in ("/api/source/next", "/api/source/result")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._authorized():
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            return super().do_GET()
        con = db.connect()
        try:
            if path == "/api/collector":
                return self._json(collector_status(con))
            if path == "/api/alerts":
                tax = config.read_raw().get("ea_tax_pct", 5)
                tax = tax / 100 if isinstance(tax, (int, float)) and 0 <= tax < 100 else 0.05
                rows = con.execute(f"SELECT {ALERT_COLS} ORDER BY a.created_at DESC, a.id DESC LIMIT 50").fetchall()
                return self._json([_alert_row(r, tax) for r in rows])
            if path == "/api/config":
                try:
                    return self._json(config.load())
                except ValueError as e:
                    return self._json({"error": str(e), "raw": config.read_raw()}, 409)
            try:
                cfg = config.load()
            except ValueError as e:
                return self._json({"error": f"Ayar hatası: {e}", "config_error": True}, 409)
            if path == "/api/summary":
                return self._json(analysis.summary(con, cfg))
            if path == "/api/profits":
                return self._json(profits(con, cfg))
            if path == "/api/source":
                return self._json(source.status(con, cfg))
            if path.startswith("/api/player/"):
                ea_id = path.rsplit("/", 1)[-1]
                if not ea_id.isdigit():
                    return self._json({"error": "geçersiz kart numarası"}, 400)
                d = analysis.player_detail(con, int(ea_id), cfg)
                return self._json(d) if d else self._json({"error": "bulunamadı"}, 404)
            return self._json({"error": "yok"}, 404)
        finally:
            con.close()

    def _collector(self, path):
        """Toplayıcı anahtarıyla gelen istek: (toplayıcı satırı | None, anahtar gönderildi mi)."""
        key = self.headers.get("X-Collector-Key")
        if not key or path not in ("/api/source/next", "/api/source/result"):
            return None, False
        key = key.strip()[:64]
        if key == source.LOCAL:  # sahip anahtarsız (şifreyle) bağlanır; bu ad anahtar olarak kabul edilmez
            return None, True
        con = db.connect()
        try:
            return source.collector(con, key), True
        finally:
            con.close()

    def do_POST(self):
        path = urlparse(self.path).path
        coll, keyed = self._collector(path)
        if keyed and not coll:
            return self._json({"error": "toplayıcı anahtarı geçersiz ya da kapatılmış", "wait": 300}, 403)
        if not coll and not self._authorized():
            return
        if not self._same_origin(path):
            return self._json({"error": "başka siteden gelen istek reddedildi"}, 403)
        if path.startswith("/api/source/"):
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json({"error": "Content-Type application/json olmalı"}, 415)
            con = db.connect()
            try:
                raw = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if not isinstance(raw, dict):
                    raise ValueError("gövde bir JSON nesnesi olmalı")
                if path == "/api/source/resume":
                    source.resume(con)
                    return self._json({"ok": True})
                if path == "/api/source/collectors":
                    return self._json(source.add_collector(con, raw.get("name")))
                if path.startswith("/api/source/collectors/"):
                    key = path.rsplit("/", 1)[-1]
                    if raw.get("resume"):
                        source.resume(con, key)
                        return self._json({"ok": True})
                    r = source.update_collector(con, key, raw)
                    return self._json(r) if r else self._json({"error": "bulunamadı"}, 404)
                if path.startswith("/api/source/check/"):
                    ea_id = path.rsplit("/", 1)[-1]
                    if not ea_id.isdigit():
                        return self._json({"error": "geçersiz kart numarası"}, 400)
                    r = source.request_check(con, config.load(), int(ea_id))
                    return self._json(r) if r else self._json({"error": "bulunamadı"}, 404)
                try:
                    cfg = config.load()
                except ValueError as e:
                    return self._json({"wait": 60, "off": True, "reason": f"Ayar hatası: {e}"})
                if path == "/api/source/next":
                    return self._json(source.next_job(con, cfg, raw, coll))
                if path == "/api/source/result":
                    r = source.handle_result(con, cfg, raw, coll)
                    return self._json(r) if r else self._json({"error": "iş bulunamadı"}, 404)
                return self._json({"error": "yok"}, 404)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            finally:
                con.close()
        if path.startswith("/api/alerts/") or path == "/api/estimate":
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json({"error": "Content-Type application/json olmalı"}, 415)
            con = db.connect()
            try:
                raw = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if not isinstance(raw, dict):
                    raise ValueError("gövde bir JSON nesnesi olmalı")
                if path == "/api/estimate":
                    # formdaki (kaydedilmemiş) ayarlarla dener; config.json'a dokunmaz
                    return self._json(backtest.estimate(con, config._clean(dict(config.read_raw(), **raw))))
                alert_id = path.rsplit("/", 1)[-1]
                if not alert_id.isdigit():
                    return self._json({"error": "geçersiz alarm numarası"}, 400)
                row = mark_alert(con, int(alert_id), raw)
                return self._json(row) if row else self._json({"error": "bulunamadı"}, 404)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            finally:
                con.close()
        if path == "/api/config":
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json({"error": "Content-Type application/json olmalı"}, 415)
            try:
                raw = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                return self._json(config.save(dict(config.read_raw(), **raw)))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/notify/test":
            try:
                cfg = config.load()
            except ValueError as e:
                return self._json({"error": str(e)}, 409)
            sent = []
            if cfg["notify_desktop"] and notify.desktop("FUT Fiyat Takibi — test",
                                                        "Bildirimler çalışıyor / Notifications work"):
                sent.append("desktop")
            if cfg["discord_webhook"]:
                notify.discord(cfg["discord_webhook"], {
                    "name": "Test", "overall": None, "rarity": "futgg-tracker", "buy": 100000, "ref": 120000,
                    "rule": "test", "listing_ref": 115000, "listing_hours": cfg["listing_hours"],
                    "sell_at": 114000, "profit": 8300, "roi": 0.083, "drop": 0.167, "url": None,
                    "image_url": None, "platform": cfg["platform"], "verified": True, "break_even": 105500})
                sent.append("discord")
            return self._json({"sent": sent})
        if path == "/api/collector/wake":
            con = db.connect()
            try:
                db.set_status(con, wake=1)
                return self._json({"ok": True}, 202)
            finally:
                con.close()
        if path == "/api/collector/start":
            con = db.connect()
            try:
                if not collector_status(con)["alive"]:
                    start_collector()
                return self._json({"ok": True}, 202)
            finally:
                con.close()
        self._json({"error": "yok"}, 404)


def main():
    global AUTH
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.environ.get("FUTGG_HOST", "127.0.0.1"),
                    help="dinlenecek adres; dışarıdan erişim için 0.0.0.0 (FUTGG_PASSWORD gerekir)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("FUTGG_PORT", 8765)))
    a = ap.parse_args()
    password = os.environ.get("FUTGG_PASSWORD")
    if password:
        user = os.environ.get("FUTGG_USER", "futgg")
        AUTH = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    elif a.host not in ("127.0.0.1", "localhost", "::1"):
        sys.exit(f"--host {a.host} dışarıya açık: önce FUTGG_PASSWORD ortam değişkenini ayarla.")
    # kaynak modu olayları (EA'da bulunan ilanlar, duraklatma) toplayıcıyla aynı loga yazılır
    os.makedirs(os.path.join(db.ROOT, "data"), exist_ok=True)
    logging.basicConfig(filename=os.path.join(db.ROOT, "data", "collect.log"), level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(message)s")
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Dashboard: http://{a.host}:{a.port}" + (" (şifreli)" if AUTH else ""), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
