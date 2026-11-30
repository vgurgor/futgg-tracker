"""Havuz: config.json'daki min-max fiyat aralığındaki TÜM kartlar.

fut.gg'nin toplu fiyat dosyası (tek istek) ile aralıktaki kartlar bulunur:
  - aralığa giren kartlar active=1, çıkanlar active=0 (verisi silinmez)
  - yeni kartların bilgileri (isim, kulüp, görsel, kart tipi) 30'arlı paketlerle çekilir;
    kart tipi eksik olan eski kayıtlar da aynı şekilde tamamlanır
  - SBC / objective / evolution kartları takip dışı bırakılır (alınıp satılamaz)
"""
from . import client
from .db import now_iso

BATCH = 30
CARD_TYPES = ("gold", "silver", "bronze", "special", "icon", "hero")


def _name(x):
    return x.get("name") if isinstance(x, dict) else None


def card_type(p):
    """icon | hero | special | gold | silver | bronze"""
    if p.get("isIcon"):
        return "icon"
    if p.get("isHero"):
        return "hero"
    if p.get("isSpecial"):
        return "special"
    q = (p.get("quality") or "").lower()
    return q if q in ("gold", "silver", "bronze") else "gold"


def _row(p):
    return {
        "ea_id": p["eaId"],
        "name": p.get("commonName") or f"{p.get('firstName', '')} {p.get('lastName', '')}".strip(),
        "overall": p.get("overall"), "position": p.get("position"), "rarity": p.get("rarityName"),
        "club": _name(p.get("uniqueClub")) or _name(p.get("club")),
        "league": _name(p.get("league")), "nation": _name(p.get("nation")),
        "image_url": p.get("cardImageUrl"),
        "url": client.BASE + p["url"] if p.get("url") else None,
        "excluded": int(bool(p.get("isSbc") or p.get("isObjective") or p.get("isEvolutionPlayerItem"))),
        "card_type": card_type(p),
        "created_at": p.get("createdAt"),
        "rarity_ea_id": p.get("rarityEaId"),
    }


UPSERT = """INSERT INTO players (ea_id, name, overall, position, rarity, club, league, nation,
                image_url, url, active, added_at, excluded, card_type, created_at, rarity_ea_id)
            VALUES (:ea_id, :name, :overall, :position, :rarity, :club, :league, :nation,
                :image_url, :url, 0, :added_at, :excluded, :card_type, :created_at, :rarity_ea_id)
            ON CONFLICT(ea_id) DO UPDATE SET name=excluded.name, overall=excluded.overall,
                position=excluded.position, rarity=excluded.rarity, club=excluded.club,
                league=excluded.league, nation=excluded.nation, image_url=excluded.image_url,
                url=excluded.url, excluded=excluded.excluded, card_type=excluded.card_type,
                created_at=excluded.created_at, rarity_ea_id=excluded.rarity_ea_id"""


def sync(con, cfg, delay=1.0, log=print):
    prices = client.bulk_prices(cfg["platform"])
    in_range = {i: p for i, p in prices.items() if cfg["price_min"] <= p <= cfg["price_max"]}
    known = {r[0] for r in con.execute("SELECT ea_id FROM players")}
    # bilgisi eksik olanlar: yeni kartlar + kart tipi henüz kaydedilmemiş eski kartlar
    no_type = {r[0] for r in con.execute(
        "SELECT ea_id FROM players WHERE (card_type IS NULL OR created_at IS NULL OR rarity_ea_id IS NULL) AND name NOT LIKE '#%'")}
    need = [i for i in in_range if i not in known or i in no_type]

    added = unlisted = 0
    for k in range(0, len(need), BATCH):
        chunk = need[k:k + BATCH]
        got = client.players_by_ids(chunk)
        for p in got:
            con.execute(UPSERT, dict(_row(p), added_at=now_iso()))
            added += 1
        # fut.gg oyuncu listesinde olmayan kartlar: eski / neredeyse hiç işlem görmeyen.
        # Takip dışı kaydedilir ki her turda tekrar sorulmasın.
        for i in set(chunk) - {p["eaId"] for p in got}:
            con.execute(
                """INSERT OR IGNORE INTO players (ea_id, name, rarity, active, added_at, excluded)
                   VALUES (?, ?, 'fut.gg listesinde yok', 0, ?, 1)""", (i, f"#{i}", now_iso()))
            unlisted += 1
        con.commit()
        client.polite_sleep(delay)

    con.execute("UPDATE players SET active=0, pool_price=NULL")
    con.executemany("UPDATE players SET active=1-excluded, pool_price=? WHERE ea_id=?",
                    [(p, i) for i, p in in_range.items()])
    con.commit()
    active = con.execute("SELECT COUNT(*) FROM players WHERE active=1").fetchone()[0]
    log(f"Havuz {cfg['platform']} {cfg['price_min']:,}-{cfg['price_max']:,}: "
        f"{len(in_range)} kart, {active} takipte ({len(in_range) - active} takip dışı: "
        f"SBC/objective/evolution ya da fut.gg listesinde yok)"
        + (f", {added} kartın bilgisi güncellendi" if added else "")
        + (f", {unlisted} listede yok" if unlisted else ""))
    return active
