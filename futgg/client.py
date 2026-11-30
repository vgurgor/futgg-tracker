"""fut.gg HTTP istemcisi (sadece standart kütüphane).

Fiyat verisi tarayıcıdaki akışla alınır:
  1) POST /api/fut/price-access/sign/  -> 120 sn geçerli imzalı URL
  2) GET  o URL                         -> fiyat, satışlar, geçmiş
Site doğrulama (challenge) isterse ya da 403/429 dönerse BlockedError fırlatılır;
bu durumda toplayıcı durur, aşmaya çalışılmaz.
"""
import gzip
import json
import time
import urllib.error
import urllib.request

BASE = "https://www.fut.gg"
GAME = 27
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")


# fut.gg kart fiyatı uçlarına saatlik bir kota uyguluyor (ölçüldü: 3 sn arayla ~43 dk, yani yaklaşık
# 700 kart çekiminden sonra 429; engel 15 dakikada kalkmıyor). Bu yüzden kart çekimleri saatlik bir
# bütçeyle sınırlanır: tur, sıcak kart yenilemesi ve tarama doğrulaması aynı bütçeden harcar.
_min_interval = 0.0   # iki kart çekimi arası en az süre (sn)
_last_fetch = 0.0
_slow = 1.0           # engellendikçe büyür: bütçe bu oranda küçülür


def set_rate(cards_per_hour):
    """Saatte en fazla kaç kart çekilsin (0 = sınırsız)."""
    global _min_interval
    _min_interval = 3600 / cards_per_hour * _slow if cards_per_hour else 0.0


def slow_down(factor=1.3, limit=4.0):
    """Engel sonrası tempoyu düşürür (bu çalıştırma boyunca). Yeni çarpanı döner."""
    global _slow
    _slow = min(limit, _slow * factor)
    return _slow


class BlockedError(RuntimeError):
    """fut.gg doğrulama istedi veya isteği engelledi."""


def _request(url, body=None, referer=BASE + "/players/", timeout=30):
    headers = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "Accept-Language": "tr-TR,tr;q=0.9",
        "Origin": BASE,
        "Referer": referer,
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise BlockedError(f"HTTP {e.code}: {url}") from e
        raise
    return json.loads(raw)


def list_players(page):
    """Oyuncu listesi (sayfa başına 30 kart)."""
    return _request(f"{BASE}/api/fut/players/v2/{GAME}/?page={page}")


def players_by_ids(ea_ids):
    """Kart bilgileri (isim, kulüp, görsel...) eaId listesiyle; istek başına en fazla 30."""
    ids = ",".join(str(i) for i in ea_ids)
    return _request(f"{BASE}/api/fut/players/v2/{GAME}/?page=1&ea_ids={ids}")["data"]


def bulk_version(platform="ps5"):
    """Toplu fiyat dosyasının güncel sürümü (küçük manifest dosyası; sık yoklanabilir)."""
    return _request(f"https://r2.fut.gg/{GAME}/manifest.json", timeout=15)[f"player-prices-{platform}"]


def bulk_prices(platform="ps5", version=None):
    """fut.gg'nin toplu fiyat dosyası: {eaId: fiyat}. id'ler fark (delta) kodlu."""
    name = f"player-prices-{platform}"
    version = version or bulk_version(platform)
    j = _request(f"https://r2.fut.gg/{GAME}/{name}.v1.{version}.json", timeout=60)
    ids = [j["id0"]]
    for delta in j["d"]:
        ids.append(ids[-1] + delta)
    return {i: p for i, p in zip(ids, j["p"]) if p}


def player_prices(ea_id, platform="ps5"):
    """Anlık fiyat, son 100 satış, açık ilanlar, günlük geçmiş, momentum. Saatlik bütçeye uyar."""
    global _last_fetch
    wait = _last_fetch + _min_interval - time.time()
    if wait > 0:
        time.sleep(wait)
    _last_fetch = time.time()
    path = f"/api/fut/player-prices/{GAME}/{ea_id}/?platform={platform}"
    referer = f"{BASE}/players/{ea_id}/"
    signed = _request(BASE + "/api/fut/price-access/sign/", {"url": path}, referer=referer)["data"]
    if signed.get("challengeRequired"):
        raise BlockedError("fut.gg doğrulama (challenge) istedi")
    return _request(BASE + signed["url"], referer=referer)["data"]


def polite_sleep(seconds):
    time.sleep(seconds)
