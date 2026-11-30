"""EA Web App kaynak modu (isteğe bağlı, RİSKLİ).

fut.gg fiyatları gecikmeli gelir; tek gecikmesiz kaynak EA'nın kendi transfer pazarıdır. Bu modda
kullanıcının KENDİ tarayıcısındaki EA Web App sekmesi (extension/ klasöründeki Chrome eklentisiyle)
pazarda arama yapar ve sonucu buraya gönderir. EA, Web App'te otomasyonu yasaklar: hesap pazar
yasağı alabilir, coin'ler silinebilir, hesap kalıcı kapatılabilir. Bu yüzden:

  - Mod ancak ayarlarda hem `ea_source` açılıp hem de risk onayı (`ea_source_ack`) verilirse çalışır.
  - Sadece OKUR: arama yapar. Satın alma, listeleme ya da başka bir işlem yoktur.
  - Bütün sınırlar burada, sunucuda uygulanır: aramalar arası süre, saatlik ve günlük üst sınır.
    Sıradan aramalar saate eşit yayılır; kısa aralık sadece taze tarama adayları içindir.
  - EA doğrulama (captcha) isterse ya da istekleri sınırlarsa mod `ea_pause_hours` saat durur.
    Doğrulamayı aşmaya çalışan hiçbir şey yoktur; kullanıcı Web App'te kendisi çözer.
  - Oturum bilgisi (şifre, çerez, token) tarayıcıdan çıkmaz. Sunucuya gelenler: ilan fiyatları ve
    dashboard'da göstermek için hesabın adı, kulüp adı, platformu, coin'i ve pazar erişimi.

Toplayıcılar: aramayı birden fazla kişi (arkadaşlar) kendi Web App sekmesiyle yapabilir. Her birine
dashboard'dan bir anahtar verilir (ea_collectors); eklenti bu anahtarla bağlanır, dashboard şifresi
gerekmez. Sınırlar (saatlik, günlük, aramalar arası süre), risk onayı ve EA uyarısında durma
TOPLAYICI BAŞINADIR: bir kişinin hesabı uyarı alırsa sadece o durur. İşler ortak plandan dağıtılır;
aynı iş iki toplayıcıya verilmez. Anahtarsız istek kurulumun sahibidir ("local"), onayı ayarlardaki
ea_source_ack'tir; diğerleri onayı kendi eklentilerinde verir.

Akış (eklenti birkaç saniyede bir sorar):
  POST /api/source/next    -> {"job": {...}, "wait": sn} ya da {"wait": sn, "reason": ...}
  POST /api/source/result  -> aramanın sonucu; hedef fiyatın altında ilan varsa kart değerlendirilir ve
                              Fırsat / İlan hatası ise alarm verilir (kaynak: "ea", doğrulanmış)

Hangi arama yapılır:
  1. Hızlı taramanın az önce (son 2 dakika) bulduğu adaylar: fut.gg fiyatı düşmüş, ilan hâlâ duruyor mu?
  2. Plandaki işler, en uzun süredir bakılmayandan başlayarak:
     - TOPLU ARAMA: aynı türdeki (ör. Team of the Week) kartlar tek aramada taranır. Üst fiyat,
       gruptaki en ucuz kartın tabanının bir adım altıdır (normal ilanlar sonucu doldurmasın diye).
       Hedef alışı bu fiyatın altında kalan kartlar TAM kapsanır; gruptaki diğer kartlar için de o
       fiyatın altına konmuş kopyalar (ilan hataları) yakalanır.
       EA pazar aramasında reyting filtresi yoktur (ölçüldü: ovrMin/ovrMax yok sayılıyor); tür filtresi
       çalışır. Sıradan gold/silver/bronze kartlar (tür 0 ve 1) toplu aranmaz: aralığımızın altında
       binlerce ucuz kart vardır. Bir grubun sonucu takipte olmayan ucuz kartlarla dolarsa o grup
       SWEEP_SKIP_HOURS saat toplu aranmaz.
     - TEK KART: toplu aramanın tam kapsamadığı kartlar, hedef alış fiyatına kadar tek tek aranır.
  Sonuç boşsa fırsat yoktur. Her kartın EA'da en son ne zaman kontrol edildiği ea_checked'te tutulur.
"""
import json
import logging
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from . import analysis, db, scanner

QUEUE_MAX_AGE_SEC = 120      # tarama adayı bundan eskiyse aranmaz (çoktan satılmıştır)
MANUAL_COOLDOWN_SEC = 120    # dashboard'da açılan kart EA'da en sık bu aralıkla sorulur
JOB_COOLDOWN_MIN = 10        # aynı iş (grup ya da kart) en erken bu kadar dakika sonra tekrar
PLAN_TTL_SEC = 120           # plan (gruplar, hedef fiyatlar) bu sıklıkla yeniden kurulur
SEEN_SEC = 60                # eklenti bu süredir sormadıysa "bağlı değil"
SWEEP_SKIP_HOURS = 12        # sonucu kullanılamayan grup bu süre toplu aranmaz
PAGE_SIZE = 20               # EA bir aramada en fazla ~21 ilan döndürür
BASIC_RARITIES = (0, 1)      # sıradan (common / rare) kartlar: toplu aramaya uygun değil
PAUSE_KINDS = ("captcha", "rate_limited")

_plan = {"at": 0.0, "key": None, "jobs": []}
_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc)


def _iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def enabled(cfg):
    return bool(cfg["ea_source"] and cfg["ea_source_ack"])


LOCAL = "local"


def collector(con, key=None):
    """Anahtara göre toplayıcı. Anahtarsız = kurulumun sahibi (yoksa oluşturulur). Geçersiz/kapalı anahtar -> None."""
    if key and key != LOCAL:
        return con.execute("SELECT * FROM ea_collectors WHERE key=? AND enabled=1", (key,)).fetchone()
    row = con.execute("SELECT * FROM ea_collectors WHERE key=?", (LOCAL,)).fetchone()
    if not row:
        con.execute("INSERT INTO ea_collectors (key, name, enabled, created_at) VALUES (?,?,1,?)", (LOCAL, "Sahip", db.now_iso()))
        con.commit()
        row = con.execute("SELECT * FROM ea_collectors WHERE key=?", (LOCAL,)).fetchone()
    return row


def add_collector(con, name):
    name = " ".join(str(name or "").split())[:30]
    if not name:
        raise ValueError("toplayıcı adı gerekli")
    key = secrets.token_urlsafe(18)
    con.execute("INSERT INTO ea_collectors (key, name, enabled, created_at) VALUES (?,?,1,?)", (key, name, db.now_iso()))
    con.commit()
    return {"key": key, "name": name}


def update_collector(con, key, body):
    """{"enabled": bool} ile açar/kapatır, {"delete": true} ile siler. Sahip silinemez."""
    if key == LOCAL or not con.execute("SELECT 1 FROM ea_collectors WHERE key=?", (key,)).fetchone():
        return None
    if body.get("delete"):
        con.execute("DELETE FROM ea_collectors WHERE key=?", (key,))
    elif "enabled" in body:
        con.execute("UPDATE ea_collectors SET enabled=? WHERE key=?", (int(bool(body["enabled"])), key))
    con.commit()
    return {"ok": True}


def _online(c):
    seen = _parse(c["seen"])
    return bool(seen and (_now() - seen).total_seconds() < SEEN_SEC)


def _paused(c):
    until = _parse(c["pause_until"])
    return bool(until and until > _now())


def _acked(c, cfg):
    return bool(cfg["ea_source_ack"]) if c["key"] == LOCAL else bool(c["ack"])


def _usable(c, cfg):
    """Şu an arama yapabilecek durumda mı (bağlı, giriş yapmış, onaylı, durmamış, doğru platform)."""
    acc = _account(c, cfg)
    return bool(c["enabled"] and _online(c) and c["logged_in"] and c["ready"] and _acked(c, cfg) and not _paused(c)
                and not (acc and (acc["platform_mismatch"] or acc.get("trade_access") is False)))


def ea_rarity(p):
    """Kartın EA'daki tür numarası. fut.gg sıradan gold/silver/bronze kartlarda 0 verir;
    EA'da 'Rare' = 1, 'Common' = 0'dır."""
    r = p["rarity_ea_id"]
    if r is None:
        return None
    if r == 0 and (p["rarity"] or "").strip().lower() == "rare":
        return 1
    return r


def request_check(con, cfg, ea_id):
    """Dashboard'da bir kart açılınca: EA'da "şu an en ucuz ilan ne?" diye öncelikli bir arama sıraya koyar.
    Arama, fut.gg'nin gördüğü tabanın biraz üstüne kadar yapılır; sonuç ea_checked'e yazılır.
    Her çağrı bir EA araması harcar: kart başına MANUAL_COOLDOWN_SEC'te bir, saatlik sınır geçerli."""
    if not enabled(cfg):
        return {"queued": False, "why": "off"}
    colls = con.execute("SELECT * FROM ea_collectors WHERE enabled=1").fetchall()
    usable = [c for c in colls if _usable(c, cfg)]
    if not usable:
        return {"queued": False, "why": "paused" if any(_online(c) and _paused(c) for c in colls) else "not_connected"}
    p = con.execute("SELECT * FROM players WHERE ea_id=?", (ea_id,)).fetchone()
    if not p:
        return None
    last = analysis.ea_check(con, ea_id)
    if last and last["age_min"] * 60 < MANUAL_COOLDOWN_SEC:
        return {"queued": False, "why": "recent", "check": last}
    def full(c):
        hour_n, _, day_n, _ = _counts(con, c["key"])
        return hour_n >= cfg["ea_searches_per_hour"] or (cfg["ea_daily_max"] and day_n >= cfg["ea_daily_max"])
    if all(full(c) for c in usable):
        return {"queued": False, "why": "limit"}
    m = analysis.evaluate(con, ea_id, cfg, cfg["platform"], p["card_type"])
    base = m.get("lowest_live_bin") or m.get("ref") or m.get("current") or p["pool_price"]
    if not base:
        return {"queued": False, "why": "no_price"}
    con.execute("INSERT OR REPLACE INTO ea_queue VALUES (?,?,?,?)",
                (ea_id, analysis.tick_up(base * 1.03), db.now_iso(), "elle"))
    con.commit()
    return {"queued": True, "max_buy": analysis.tick_up(base * 1.03)}


def _counts(con, key=None):
    """(son 1 saatteki arama, o saatin ilk araması, son 24 saatteki arama, son arama). key verilirse o toplayıcının."""
    now = _now()
    who, args = ("AND COALESCE(collector, 'local')=?", (key,)) if key else ("", ())
    hour = con.execute(f"SELECT COUNT(*), MIN(at) FROM ea_searches WHERE at>=? {who}", (_iso(now - timedelta(hours=1)), *args)).fetchone()
    day = con.execute(f"SELECT COUNT(*) FROM ea_searches WHERE at>=? {who}", (_iso(now - timedelta(days=1)), *args)).fetchone()[0]
    last = con.execute(f"SELECT MAX(at) FROM ea_searches WHERE 1=1 {who}", args).fetchone()[0]
    return hour[0], hour[1], day, last


def build_plan(con, cfg):
    """Sıradan aramaların listesi: toplu aramalar ve onların tam kapsamadığı kartlar için tek aramalar."""
    platform = cfg["platform"]
    skip = {r[0] for r in con.execute("SELECT group_key FROM ea_sweep_skip WHERE until>?", (db.now_iso(),))}
    cards = []
    for p in con.execute("SELECT * FROM players WHERE active=1").fetchall():
        m = analysis.evaluate(con, p["ea_id"], cfg, platform, p["card_type"])
        if not m.get("ref") or not m.get("target") or m["target"] < cfg["price_min"] * 0.5:
            continue
        floor = min(v for v in (m.get("lowest_live_bin"), m["ref"]) if v)
        cards.append({"ea_id": p["ea_id"], "name": p["name"], "rarity": p["rarity"], "overall": p["overall"],
                      "rar_id": ea_rarity(p), "target": analysis.tick_floor(m["target"]), "floor": floor})
    groups = {}
    for c in cards:
        if c["rar_id"] is not None and c["rar_id"] not in BASIC_RARITIES:
            groups.setdefault(c["rar_id"], []).append(c)
    jobs, covered = [], set()
    for rar_id, g in groups.items():
        key = str(rar_id)
        if len(g) < 2 or key in skip:
            continue
        max_buy = analysis.tick_below(min(c["floor"] for c in g))
        full = [c["ea_id"] for c in g if c["target"] <= max_buy]
        if not full or max_buy <= 0:
            continue
        covered.update(full)
        jobs.append({"key": "g:" + key, "sweep": True, "rarity": rar_id, "max_buy": max_buy,
                     "ea_id": min(g, key=lambda c: c["floor"])["ea_id"], "covered": full, "cards": [c["ea_id"] for c in g],
                     "label": f"{g[0]['rarity']} ({len(g)} kart, {len(full)} tam)"})
    for c in cards:
        if c["ea_id"] not in covered:
            jobs.append({"key": f"c:{c['ea_id']}", "sweep": False, "ea_id": c["ea_id"], "max_buy": c["target"],
                         "covered": [c["ea_id"]], "label": c["name"]})
    return jobs


def _plan_jobs(con, cfg):
    key = json.dumps({k: cfg[k] for k in sorted(cfg) if not k.startswith("ea_") and k != "discord_webhook"}, sort_keys=True, default=str)
    if time.time() - _plan["at"] > PLAN_TTL_SEC or _plan["key"] != key:
        _plan.update(at=time.time(), key=key, jobs=build_plan(con, cfg))
    return _plan["jobs"]


def _pick(con, cfg):
    """Sıradaki işi seçer (iş sözlüğü + neden) ya da None."""
    con.execute("DELETE FROM ea_queue WHERE created_at<?", (_iso(_now() - timedelta(seconds=QUEUE_MAX_AGE_SEC)),))
    q = con.execute("""SELECT q.*, p.name FROM ea_queue q JOIN players p USING(ea_id)
                       WHERE p.active=1 OR q.reason='elle' ORDER BY q.reason='elle' DESC, q.created_at DESC LIMIT 1""").fetchone()
    if q:
        con.execute("DELETE FROM ea_queue WHERE ea_id=?", (q["ea_id"],))
        return {"key": f"c:{q['ea_id']}", "sweep": False, "ea_id": q["ea_id"], "max_buy": q["max_buy"],
                "covered": [q["ea_id"]], "label": q["name"]}, ("kart açıldı" if q["reason"] == "elle" else "tarama adayı")
    jobs = _plan_jobs(con, cfg)
    if not jobs:
        return None
    last = dict(con.execute("SELECT job_key, MAX(at) FROM ea_searches WHERE job_key IS NOT NULL GROUP BY job_key").fetchall())
    hot = set(analysis.hot_cards(con, cfg["platform"], cfg["hot_cards"] or 15))
    cooldown = _iso(_now() - timedelta(minutes=JOB_COOLDOWN_MIN))
    now = _now()

    def score(j):
        at = last.get(j["key"])
        if at and at >= cooldown:
            return None
        age = (now - _parse(at)).total_seconds() if at else 10 ** 9
        # toplu aramalar ve sıcak kartlar, sıradan tek kartlardan iki kat sık
        weight = 2 if j["sweep"] or j["ea_id"] in hot else 1
        return age * weight

    best = max(((score(j), i) for i, j in enumerate(jobs) if score(j) is not None), default=None)
    if not best:
        return None
    j = jobs[best[1]]
    return j, "toplu arama" if j["sweep"] else ("sıcak kart" if j["ea_id"] in hot else "sıra")


def _clean_account(client):
    """Eklentinin gönderdiği hesap özeti (dashboard'da gösterilir). Kimlik/e-posta alınmaz."""
    a = client.get("account")
    if not isinstance(a, dict):
        return None
    def text(k):
        return str(a.get(k) or "")[:40]
    def num(k):
        try:
            return int(a.get(k))
        except (TypeError, ValueError):
            return None
    return json.dumps({"persona": text("persona"), "club": text("club"), "platform": text("platform")[:10],
                       "coins": num("coins"), "trade_access": bool(a.get("trade_access")),
                       "unopened_packs": num("unopened_packs"), "at": db.now_iso()}, ensure_ascii=False)


def _account(c, cfg):
    try:
        acc = json.loads(c["account"]) if c["account"] else None
    except ValueError:
        acc = None
    if acc:
        # Pazar platforma göre ayrıdır (PC ayrı, konsollar ortak): yanlış platformdaki fiyatlar anlamsız olur
        acc["platform_mismatch"] = bool(acc.get("platform")) and acc["platform"] != cfg["platform"]
    return acc


def next_job(con, cfg, client, coll=None):
    """Eklentinin 'sıradaki iş ne?' sorusuna cevap. Sınırların hepsi burada, toplayıcı başına uygulanır."""
    coll = coll or collector(con)
    key = coll["key"]
    ready, logged_in = bool(client.get("ready")), bool(client.get("logged_in"))
    acc_json = _clean_account(client) or coll["account"]
    ack = coll["ack"] or int(bool(client.get("ack")))  # onay bir kez verilince kalır
    con.execute("UPDATE ea_collectors SET seen=?, ready=?, logged_in=?, version=?, account=?, ack=? WHERE key=?",
                (db.now_iso(), int(ready), int(logged_in), str(client.get("version") or "")[:20], acc_json, ack, key))
    con.commit()
    coll = con.execute("SELECT * FROM ea_collectors WHERE key=?", (key,)).fetchone()
    if not enabled(cfg):
        return {"wait": 60, "off": True, "reason": "Kaynak modu kapalı (dashboard → Ayarlar)"}
    if not _acked(coll, cfg):
        return {"wait": 60, "off": True, "reason": "Risk onayı verilmemiş (eklenti ayarlarındaki onay kutusu)"}
    if _paused(coll):
        return {"wait": 120, "paused": True, "reason": f"EA uyarısı sonrası duraklatıldı: {coll['pause_reason'] or ''}",
                "paused_until": coll["pause_until"]}
    if not ready or not logged_in:
        return {"wait": 15, "reason": "Web App hazır değil ya da giriş yapılmamış"}
    acc = _account(coll, cfg)
    if acc and acc["platform_mismatch"]:
        return {"wait": 60, "reason": f"Hesabın platformu ({acc['platform']}) ayarlardaki platformla ({cfg['platform']}) aynı değil"}
    if acc and acc.get("trade_access") is False:
        return {"wait": 120, "reason": "Bu hesabın transfer pazarı erişimi yok"}
    with _lock:  # iki toplayıcı aynı anda sorarsa aynı işi / sınırı aşan işi almasın
        hour_n, hour_first, day_n, last = _counts(con, key)
        gap = cfg["ea_gap_sec"]
        fresh = con.execute("SELECT 1 FROM ea_queue WHERE created_at>=?",
                            (_iso(_now() - timedelta(seconds=QUEUE_MAX_AGE_SEC)),)).fetchone()
        if last:
            since = (_now() - _parse(last)).total_seconds()
            if since < gap:
                return {"wait": max(2, round(gap - since)), "reason": "aramalar arası bekleme"}
            # Sıradan aramalar saate eşit yayılır (30/saat -> 2 dakikada bir); patlama yapılmaz.
            # Sadece hızlı taramanın az önce bulduğu adaylar kısa aralıkla (ea_gap_sec) aranır.
            even = 3600 / cfg["ea_searches_per_hour"]
            if not fresh and since < even:
                # kısa bekleme: bu arada dashboard'da bir kart açılırsa hemen aransın
                return {"wait": max(2, min(5, round(even - since))), "reason": "sıradaki arama bekleniyor"}
        if cfg["ea_daily_max"] and day_n >= cfg["ea_daily_max"]:
            return {"wait": 120, "reason": f"günlük sınır doldu ({day_n}/{cfg['ea_daily_max']})"}
        if hour_n >= cfg["ea_searches_per_hour"]:
            free_in = 3600 - (_now() - _parse(hour_first)).total_seconds()
            return {"wait": max(5, min(120, round(free_in))), "reason": f"saatlik sınır doldu ({hour_n}/{cfg['ea_searches_per_hour']})"}
        pick = _pick(con, cfg)
        if not pick:
            con.commit()
            return {"wait": 20, "reason": "aranacak kart yok (veri bekleniyor)"}
        j, reason = pick
        cur = con.execute(
            """INSERT INTO ea_searches (ea_id, platform, at, max_buy, reason, job_key, sweep, rarity_id, ovr, label, covered, collector)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (j["ea_id"], cfg["platform"], db.now_iso(), j["max_buy"], reason, j["key"], int(j["sweep"]),
             j.get("rarity"), j.get("ovr"), j["label"], json.dumps(j["covered"]), key))
        con.commit()
    job = {"id": cur.lastrowid, "max_buy": j["max_buy"], "name": j["label"]}
    if j["sweep"]:
        job["rarity"] = j["rarity"]
    else:
        job["ea_id"] = j["ea_id"]
    return {"job": job, "wait": gap, "reason": reason}


def _items(body, max_buy):
    """Eklentiden gelen ilanlar: [(def_id, fiyat, reyting, tür)], sadece geçerli ve istenen fiyatın altındakiler."""
    out = []
    for it in (body.get("items") or [])[:60]:
        try:
            price = int(it.get("buy_now"))
            def_id = int(it.get("def_id") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 < price <= max_buy:
            out.append((def_id, price, it.get("rating"), it.get("rare")))
    return out


def handle_result(con, cfg, body, coll=None, log=logging.info):
    """Eklentiden gelen arama sonucu. Sadece işi alan toplayıcı sonucunu gönderebilir."""
    coll = coll or collector(con)
    try:
        job_id = int(body.get("job_id"))
    except (TypeError, ValueError):
        raise ValueError("job_id gerekli")
    row = con.execute("SELECT * FROM ea_searches WHERE id=?", (job_id,)).fetchone()
    if not row or (row["collector"] or LOCAL) != coll["key"]:
        return None
    if row["done_at"]:
        return {"ok": True, "duplicate": True}
    ok, kind = bool(body.get("ok")), str(body.get("kind") or "")[:30]
    if not ok:
        con.execute("UPDATE ea_searches SET done_at=?, ok=0, kind=? WHERE id=?", (db.now_iso(), kind or "error", job_id))
        con.commit()
        if kind in PAUSE_KINDS:
            until = _iso(_now() + timedelta(hours=cfg["ea_pause_hours"]))
            why = "EA doğrulama (captcha) istedi" if kind == "captcha" else "EA istekleri sınırladı"
            con.execute("UPDATE ea_collectors SET pause_until=?, pause_reason=? WHERE key=?", (until, why, coll["key"]))
            con.commit()
            log(f"EA KAYNAK DURDU ({coll['name']}): {why}. {cfg['ea_pause_hours']} saat bu toplayıcı arama yapmayacak. "
                "Web App'te kendisi çözmeli ve ara vermeli.")
            return {"ok": True, "paused_until": until}
        if kind == "session_expired":
            con.execute("UPDATE ea_collectors SET logged_in=0 WHERE key=?", (coll["key"],))
            con.commit()
        return {"ok": True}

    items, now = _items(body, row["max_buy"]), db.now_iso()
    platform = cfg["platform"]
    covered = json.loads(row["covered"] or "[]") or [row["ea_id"]]
    by_card = {}
    if row["sweep"]:
        # Toplu arama: EA tür filtresini gerçekten uyguladı mı? Uygulamadıysa bu grup bir süre
        # toplu aranmaz (kartları tek tek aranmaya devam eder).
        wrong = [i for i in items if i[3] is not None and int(i[3]) != row["rarity_id"]]
        tracked = {r[0] for r in con.execute("SELECT ea_id FROM players WHERE active=1")}
        unknown = [i for i in items if i[0] not in tracked]
        total = int(body.get("total") or len(items))
        bad = "filtre uygulanmadı" if wrong else ("sonuç takipte olmayan kartlarla doldu" if total >= PAGE_SIZE and len(unknown) > len(items) / 2 else None)
        if bad:
            con.execute("INSERT OR REPLACE INTO ea_sweep_skip VALUES (?,?,?)",
                        (str(row["rarity_id"]), _iso(_now() + timedelta(hours=SWEEP_SKIP_HOURS)), bad))
            _plan["at"] = 0  # planı yeniden kur
            log(f"EA toplu arama kullanılamadı ({row['label']}): {bad}; {SWEEP_SKIP_HOURS} saat tek tek aranacak")
            covered = [] if wrong else covered
        for def_id, price, _, _ in items:
            if def_id in tracked and not wrong:
                by_card[def_id] = min(price, by_card.get(def_id, price))
    elif items:
        by_card[row["ea_id"]] = min(i[1] for i in items)

    best = min(by_card.values()) if by_card else None
    con.execute("UPDATE ea_searches SET done_at=?, ok=1, kind='ok', found=?, min_buy_now=? WHERE id=?",
                (now, len(by_card) if row["sweep"] else len(items), best, job_id))
    # Tam kapsanan kartlar: "EA'da şu an şu fiyata kadar bakıldı" (kart tazeliği için)
    total = int(body.get("total") or len(items))
    for ea_id in set(covered) | set(by_card):
        con.execute("INSERT OR REPLACE INTO ea_checked (ea_id, at, max_buy, min_buy_now, via, found, full_page) VALUES (?,?,?,?,?,?,?)",
                    (ea_id, now, row["max_buy"], by_card.get(ea_id), "toplu" if row["sweep"] else "tek",
                     None if row["sweep"] else len(items), int(total >= PAGE_SIZE)))
    con.commit()
    alerted = 0
    for ea_id, price in sorted(by_card.items(), key=lambda kv: kv[1]):
        p = con.execute("SELECT * FROM players WHERE ea_id=?", (ea_id,)).fetchone()
        m = analysis.evaluate(con, ea_id, cfg, platform, p["card_type"], buy_override=price)
        log(f"EA'da ilan bulundu {p['name']}: {price:,} (aranan üst fiyat {row['max_buy']:,}) -> {m.get('signal')}")
        alerted += bool(scanner.maybe_alert(con, cfg, dict(p), m, True, "ea", log))
    return {"ok": True, "found": len(by_card), "alerted": bool(alerted)}


def status(con, cfg):
    """Dashboard için durum: toplam ve toplayıcı başına."""
    collector(con)  # sahip satırı yoksa oluştur
    hour_n, _, day_n, last = _counts(con)
    colls = []
    for c in con.execute("SELECT * FROM ea_collectors ORDER BY key!='local', created_at").fetchall():
        h, _, d, l = _counts(con, c["key"])
        colls.append({"key": c["key"], "name": c["name"], "local": c["key"] == LOCAL, "enabled": bool(c["enabled"]),
                      "connected": _online(c), "ready": bool(c["ready"]), "logged_in": bool(c["logged_in"]),
                      "ack": _acked(c, cfg), "usable": _usable(c, cfg), "version": c["version"],
                      "paused_until": c["pause_until"] if _paused(c) else None,
                      "pause_reason": c["pause_reason"] if _paused(c) else None,
                      "hour": h, "day": d, "last_search": l, "account": _account(c, cfg)})
    live = [c for c in colls if c["connected"] and c["enabled"]]
    paused = [c for c in live if c["paused_until"]]
    me = next((c for c in live if c["local"]), None) or (live[0] if live else None)
    recent = con.execute(
        """SELECT s.at, s.max_buy, s.reason, s.ok, s.kind, s.found, s.min_buy_now, s.sweep, s.ea_id,
                  COALESCE(s.label, p.name) name, COALESCE(c.name, '') collector
           FROM ea_searches s LEFT JOIN players p USING(ea_id)
           LEFT JOIN ea_collectors c ON c.key = COALESCE(s.collector, 'local') ORDER BY s.id DESC LIMIT 15""").fetchall()
    jobs = _plan["jobs"]
    total_cards = con.execute("SELECT COUNT(*) FROM players WHERE active=1").fetchone()[0]
    fresh_since = _iso(_now() - timedelta(hours=1))
    return {
        "enabled": enabled(cfg), "ack": bool(cfg["ea_source_ack"]),
        "connected": bool(live), "ready": any(c["ready"] for c in live), "logged_in": any(c["logged_in"] for c in live),
        "usable": sum(1 for c in colls if c["usable"]), "online": len(live),
        # hepsi durmuşsa mod durmuş sayılır
        "paused_until": min(c["paused_until"] for c in paused) if live and len(paused) == len(live) else None,
        "pause_reason": paused[0]["pause_reason"] if live and len(paused) == len(live) else None,
        "hour": hour_n, "hour_max": cfg["ea_searches_per_hour"] * max(1, sum(1 for c in colls if c["usable"])),
        "day": day_n, "day_max": cfg["ea_daily_max"],
        "last_search": last, "recent": [dict(r) for r in recent], "account": me["account"] if me else None,
        "collectors": colls,
        "plan": {"sweeps": sum(1 for j in jobs if j["sweep"]), "singles": sum(1 for j in jobs if not j["sweep"]),
                 "cards": total_cards,
                 "checked_1h": con.execute("SELECT COUNT(*) FROM ea_checked c JOIN players p USING(ea_id) WHERE p.active=1 AND c.at>=?",
                                           (fresh_since,)).fetchone()[0]},
    }


def resume(con, key=None):
    """Duraklatmayı elle kaldırır (kişi Web App'te doğrulamayı çözüp ara verdikten sonra). key yoksa hepsinin."""
    if key:
        con.execute("UPDATE ea_collectors SET pause_until=NULL, pause_reason=NULL WHERE key=?", (key,))
    else:
        con.execute("UPDATE ea_collectors SET pause_until=NULL, pause_reason=NULL")
    con.commit()
