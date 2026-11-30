"""SQLite şeması ve yazma yardımcıları."""
import os
import sqlite3
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "data", "futgg.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    ea_id       INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    overall     INTEGER,
    position    TEXT,
    rarity      TEXT,
    club        TEXT,
    league      TEXT,
    nation      TEXT,
    image_url   TEXT,
    url         TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    added_at    TEXT NOT NULL
);

-- Her toplama turunda oyuncu başına bir anlık görüntü
CREATE TABLE IF NOT EXISTS price_snapshots (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ea_id             INTEGER NOT NULL REFERENCES players(ea_id),
    platform          TEXT NOT NULL,
    fetched_at        TEXT NOT NULL,
    current_price     INTEGER,
    lowest_live_bin   INTEGER,
    live_count        INTEGER,
    average_bin       INTEGER,
    cheapest_sale     INTEGER,
    yesterday_avg_bin INTEGER,
    momentum24        REAL,
    min_price         INTEGER,
    max_price         INTEGER,
    is_extinct        INTEGER
);
CREATE INDEX IF NOT EXISTS ix_snap ON price_snapshots(ea_id, platform, fetched_at);

-- Recent Sales (tekrar eden satış yazılmaz)
CREATE TABLE IF NOT EXISTS sales (
    ea_id      INTEGER NOT NULL REFERENCES players(ea_id),
    platform   TEXT NOT NULL,
    sold_date  TEXT NOT NULL,
    sold_price INTEGER NOT NULL,
    is_bid     INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (ea_id, platform, sold_date, sold_price)
);
CREATE INDEX IF NOT EXISTS ix_sales ON sales(ea_id, platform, sold_date);

-- fut.gg'nin günlük fiyat geçmişi (her turda son HISTORY_DAYS gün yazılır)
CREATE TABLE IF NOT EXISTS daily_history (
    ea_id    INTEGER NOT NULL REFERENCES players(ea_id),
    platform TEXT NOT NULL,
    date     TEXT NOT NULL,
    price    INTEGER NOT NULL,
    PRIMARY KEY (ea_id, platform, date)
);

-- Kartın son görülen açık ilanları (her turda üzerine yazılır)
CREATE TABLE IF NOT EXISTS live_listings (
    ea_id        INTEGER NOT NULL REFERENCES players(ea_id),
    platform     TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    buy_now      INTEGER,
    starting_bid INTEGER,
    end_date     TEXT
);
CREATE INDEX IF NOT EXISTS ix_live ON live_listings(ea_id, platform);

-- Fırsat alarmları (bildirim gönderilenler)
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ea_id       INTEGER NOT NULL REFERENCES players(ea_id),
    platform    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    buy         INTEGER NOT NULL,
    ref         INTEGER,
    listing_ref INTEGER,
    sell_at     INTEGER,
    profit      INTEGER,
    roi         REAL,
    drop_pct    REAL,
    verified    INTEGER NOT NULL,   -- 1: fiyat API'den o an doğrulandı, 0: sadece toplu dosyadan
    source      TEXT,               -- tarama | tur
    status      TEXT                -- NULL | got (aldım) | gone (kaçtı) | sold (sattım)
);
CREATE INDEX IF NOT EXISTS ix_alerts ON alerts(ea_id, platform, created_at);

-- Hızlı taramanın bulduğu adaylar (fiyatı fırsat seviyesine düşen kartlar; sıcak kart sıralaması için)
CREATE TABLE IF NOT EXISTS scan_candidates (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ea_id    INTEGER NOT NULL,
    platform TEXT NOT NULL,
    at       TEXT NOT NULL,
    bulk     INTEGER,
    signal   TEXT
);
CREATE INDEX IF NOT EXISTS ix_cand ON scan_candidates(platform, at);

-- EA Web App kaynak modu: aranacak adaylar ve yapılan aramalar (bkz. futgg/source.py)
CREATE TABLE IF NOT EXISTS ea_queue (
    ea_id      INTEGER PRIMARY KEY,
    max_buy    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    reason     TEXT
);
CREATE TABLE IF NOT EXISTS ea_searches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ea_id       INTEGER NOT NULL,
    platform    TEXT,
    at          TEXT NOT NULL,
    max_buy     INTEGER,
    reason      TEXT,
    done_at     TEXT,
    ok          INTEGER,
    kind        TEXT,
    found       INTEGER,
    min_buy_now INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ea_at ON ea_searches(at);
-- Kaynak modu toplayıcıları: kurulumun sahibi ('local') ve anahtar verilen arkadaşlar
CREATE TABLE IF NOT EXISTS ea_collectors (
    key          TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    enabled      INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    ack          INTEGER NOT NULL DEFAULT 0,   -- risk onayı (eklentide verilir)
    seen         TEXT,
    ready        INTEGER,
    logged_in    INTEGER,
    version      TEXT,
    account      TEXT,                         -- hesap özeti (JSON)
    pause_until  TEXT,
    pause_reason TEXT
);
-- Her kartın EA'da en son ne zaman, hangi fiyata kadar kontrol edildiği (kart tazeliği)
CREATE TABLE IF NOT EXISTS ea_checked (
    ea_id       INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    max_buy     INTEGER,
    min_buy_now INTEGER,   -- o fiyatın altında bulunan en ucuz ilan (yoksa NULL)
    via         TEXT       -- tek | toplu
);
-- Toplu araması kullanılamayan gruplar (tür:reyting), bir süre tek tek aranır
CREATE TABLE IF NOT EXISTS ea_sweep_skip (
    group_key TEXT PRIMARY KEY,
    until     TEXT NOT NULL,
    why       TEXT
);

-- Sürekli toplayıcının durumu (dashboard okur)
CREATE TABLE IF NOT EXISTS collector_status (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""

# Eski sürümlerden kalan veritabanına eklenen sütunlar
MIGRATIONS = [
    ("players", "pool_price", "INTEGER"),   # toplu dosyadaki son fiyat
    ("players", "excluded", "INTEGER NOT NULL DEFAULT 0"),  # SBC/objective vb. -> takip dışı
    ("players", "card_type", "TEXT"),       # gold | silver | bronze | special | icon | hero
    ("price_snapshots", "live_median_bin", "INTEGER"),     # açık ilanların medyan BIN'i
    ("price_snapshots", "live_floor_count", "INTEGER"),    # en ucuz ilanın %3 yakınındaki ilan sayısı
    ("players", "created_at", "TEXT"),      # kartın fut.gg'ye eklendiği an (yeni kart etiketi için)
    ("players", "rarity_ea_id", "INTEGER"), # EA'daki tür numarası (toplu arama için)
    ("players", "refresh_min", "REAL"),     # akıllı sıra: bu kart kaç dakikada bir çekilsin (satış hızından)
    ("price_snapshots", "price_updated_at", "TEXT"),  # fut.gg'nin bu fiyatı en son güncellediği an
    ("ea_checked", "found", "INTEGER"),     # o fiyatın altında kaç ilan görüldü
    ("ea_checked", "full_page", "INTEGER"), # 1: EA sayfayı doldurdu (daha fazla ilan var, görülen en ucuz kesin taban değil)
    ("ea_searches", "collector", "TEXT"),   # aramayı yapan toplayıcının anahtarı
    ("ea_searches", "job_key", "TEXT"),     # g:<tür>:<reyting> | c:<ea_id>
    ("ea_searches", "sweep", "INTEGER"),    # 1: toplu arama
    ("ea_searches", "rarity_id", "INTEGER"),
    ("ea_searches", "ovr", "INTEGER"),
    ("ea_searches", "label", "TEXT"),
    ("ea_searches", "covered", "TEXT"),     # tam kapsanan kartların ea_id listesi (JSON)
    ("alerts", "kind", "TEXT"),             # firsat | hata (ilan hatası)
    ("alerts", "paid", "INTEGER"),          # "aldım": ödenen fiyat
    ("alerts", "sold_price", "INTEGER"),    # "sattım": satış fiyatı (kesinti öncesi)
    ("alerts", "sold_at", "TEXT"),
]

HISTORY_DAYS = 30
FLOOR_PCT = 0.03


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso_plus(seconds):
    from datetime import timedelta
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    con.commit()
    return con


def set_status(con, **kv):
    con.executemany("INSERT OR REPLACE INTO collector_status VALUES (?, ?)",
                    [(k, None if v is None else str(v)) for k, v in kv.items()])
    con.commit()


def get_status(con):
    return {r["k"]: r["v"] for r in con.execute("SELECT k, v FROM collector_status")}


def prune(con, days):
    """`days` günden eski satış, anlık görüntü ve alarmları; HISTORY_DAYS günden eski günlük
    geçmişi siler (veritabanı şişmesin). Alınmış / satılmış diye işaretlenen alarmlar silinmez
    (kâr takibi)."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist_cutoff = (now - timedelta(days=HISTORY_DAYS + 1)).strftime("%Y-%m-%d")
    n = con.execute("DELETE FROM sales WHERE sold_date < ?", (cutoff,)).rowcount
    n += con.execute("DELETE FROM price_snapshots WHERE fetched_at < ?", (cutoff,)).rowcount
    n += con.execute("DELETE FROM alerts WHERE created_at < ? AND (status IS NULL OR status='gone')",
                     (cutoff,)).rowcount
    n += con.execute("DELETE FROM daily_history WHERE date < ?", (hist_cutoff,)).rowcount
    n += con.execute("DELETE FROM scan_candidates WHERE at < ?", (cutoff,)).rowcount
    n += con.execute("DELETE FROM ea_searches WHERE at < ?", (cutoff,)).rowcount
    con.commit()
    return n


def save_prices(con, ea_id, platform, d):
    """Fiyat yanıtını kaydeder; eklenen yeni satış sayısını döner."""
    import statistics
    fetched = now_iso()
    cur = d.get("currentPrice") or {}
    ov = d.get("overview") or {}
    rng = d.get("priceRange") or {}
    auctions = [a for a in d.get("liveAuctions") or [] if a.get("buyNowPrice")]
    live = sorted(a["buyNowPrice"] for a in auctions)
    floor = sum(1 for v in live if v <= live[0] * (1 + FLOOR_PCT)) if live else 0
    con.execute(
        """INSERT INTO price_snapshots (ea_id, platform, fetched_at, current_price, lowest_live_bin,
               live_count, average_bin, cheapest_sale, yesterday_avg_bin, momentum24,
               min_price, max_price, is_extinct, live_median_bin, live_floor_count, price_updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ea_id, platform, fetched, cur.get("price"), live[0] if live else None, len(live),
         ov.get("averageBin"), ov.get("cheapestSale"), ov.get("yesterdayAverageBin"),
         ov.get("momentum24"), rng.get("minPrice"), rng.get("maxPrice"),
         int(bool(cur.get("isExtinct"))),
         round(statistics.median(live)) if live else None, floor, cur.get("priceUpdatedAt")),
    )
    con.execute("DELETE FROM live_listings WHERE ea_id=? AND platform=?", (ea_id, platform))
    con.executemany(
        "INSERT INTO live_listings VALUES (?,?,?,?,?,?)",
        [(ea_id, platform, fetched, a["buyNowPrice"], a.get("startingBid"), a.get("endDate")) for a in auctions],
    )
    # fut.gg geçmişi karışık verir: eski günler günlük, son ~3 gün saatlik. Gün başına tek değer
    # tutulur (günün son kaydı), son HISTORY_DAYS gün yazılır.
    daily = {}
    for h in d.get("history") or []:
        if h.get("price") and h.get("date"):
            daily[h["date"][:10]] = h["price"]
    con.executemany(
        "INSERT OR REPLACE INTO daily_history VALUES (?,?,?,?)",
        [(ea_id, platform, day, daily[day]) for day in sorted(daily)[-HISTORY_DAYS:]],
    )
    before = con.total_changes
    con.executemany(
        "INSERT OR IGNORE INTO sales VALUES (?,?,?,?,?,?)",
        [(ea_id, platform, s["soldDate"], s["soldPrice"], int(bool(s.get("isBid"))), fetched)
         for s in d.get("completedAuctions") or []],
    )
    new_sales = con.total_changes - before
    con.commit()
    return new_sales
