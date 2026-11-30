// Web App'in kendi JavaScript dünyasında çalışır (manifest: "world": "MAIN").
// İki işi var: (1) Web App'in kendi servisleriyle transfer pazarında BİR arama yapıp ilan fiyatlarını
// agent.js'e geri vermek, (2) dashboard'da göstermek için hesabın adını, kulübünü, platformunu ve
// coin'ini okumak. Satın alma, listeleme ya da başka hiçbir işlem YOKTUR; e-posta, hesap numarası
// ya da oturum bilgisi okunmaz.
//
// Web App'in iç nesnelerini kullanır (services.Item, UTSearchCriteriaDTO, item._auction).
// EA bunları bir güncellemede değiştirebilir; aramalar "hazır değil" ya da hata vermeye
// başlarsa düzeltilecek dosya budur.
(() => {
  const CH = "__futTrackerSource";

  const app = {
    services: () => (typeof services !== "undefined" ? services : null),
    Criteria: () => (typeof UTSearchCriteriaDTO !== "undefined" ? UTSearchCriteriaDTO : null),
    playerType: () => (typeof SearchType !== "undefined" && SearchType.PLAYER ? SearchType.PLAYER : "player"),
  };

  function isReady() {
    try { return !!(app.services() && app.services().Item && app.Criteria()); } catch { return false; }
  }
  function isLoggedIn() {
    try { return !!app.services().User.getUser(); } catch { return false; }
  }

  // Hesap özeti (dashboard için). Sadece bu alanlar; e-posta / kimlik / oturum bilgisi alınmaz.
  function account() {
    try {
      const u = app.services().User.getUser();
      if (!u) return null;
      const persona = u.getSelectedPersona ? u.getSelectedPersona() : null;
      const club = persona && persona.getCurrentClub ? persona.getCurrentClub() : null;
      return {
        persona: persona && persona.name ? String(persona.name) : "",
        club: club && club.name ? String(club.name) : "",
        // PC'nin pazarı ayrıdır; konsollar (PlayStation, Xbox) ortak pazarı kullanır
        platform: club ? (club.isPC ? "pc" : (club.isPlaystation || club.isXbox) ? "ps5" : "") : "",
        coins: u.coins && typeof u.coins.amount === "number" ? u.coins.amount : null,
        trade_access: typeof u.hasTradeAccess === "function" ? !!u.hasTradeAccess() : true,
        unopened_packs: typeof u._unopenedPacks === "number" ? u._unopenedPacks : null,
      };
    } catch { return null; }
  }

  // Web App çağrıları "observable" döner: sonucu bir kez bekle.
  function waitOnce(observable, ms = 15000) {
    return new Promise(resolve => {
      const owner = {};
      const timer = setTimeout(() => resolve({ success: false, status: "timeout" }), ms);
      observable.observe(owner, (sender, response) => {
        clearTimeout(timer);
        try { sender.unobserve(owner); } catch {}
        resolve(response || { success: false });
      });
    });
  }

  // EA'nın bilinen yanıt kodları. Doğrulama ve sınırlama kodlarında sunucu modu durdurur.
  function errorKind(code) {
    code = Number(code);
    if (code === 458) return "captcha";                               // doğrulama isteniyor
    if (code === 429 || code === 512 || code === 521) return "rate_limited";  // çok fazla istek / geçici engel
    if (code === 401) return "session_expired";
    return "error";
  }

  // Web App aynı arama ölçütünü kendi önbelleğinden yanıtlayabilir. Güncel sonuç için aramadan önce
  // Web App'in kendi "pazar önbelleğini temizle" işlevi çağrılır. O işlev yoksa (eski/yeni sürüm)
  // zararsız bir alt fiyat her aramada değiştirilir (hep aranan üst fiyatın çok altında kalır).
  const MIN_STEPS = [0, 150, 200, 250, 300, 350, 400, 450, 500];
  let step = 0;

  // Tek kart: { ea_id, max_buy }.  Toplu arama: { rarity, max_buy } -> o türdeki bütün kartlar tek
  // aramada, max_buy fiyatına kadar. (EA pazar aramasında reyting filtresi yoktur.)
  async function search({ ea_id, max_buy, rarity }) {
    if (!isReady()) return { ok: false, kind: "not_ready" };
    if (!isLoggedIn()) return { ok: false, kind: "session_expired" };
    const sweep = rarity !== undefined && rarity !== null;
    const want = Number(ea_id), maxBuy = Number(max_buy);
    if ((!sweep && !want) || !maxBuy) return { ok: false, kind: "error", error: "geçersiz iş" };
    const criteria = new (app.Criteria())();
    criteria.type = app.playerType();
    if (sweep) {
      criteria.rarities = [Number(rarity)];
    } else criteria.defId = [want];
    criteria.maxBuy = maxBuy;
    const svc = app.services().Item;
    if (typeof svc.clearTransferMarketCache === "function") {
      try { svc.clearTransferMarketCache(); } catch {}
    } else {
      step = (step + 1) % MIN_STEPS.length;
      criteria.minBuy = MIN_STEPS[step] < maxBuy ? MIN_STEPS[step] : 0;
    }

    const res = await waitOnce(svc.searchTransferMarket(criteria, 1));
    if (!res.success) {
      const code = res.status ?? (res.error && res.error.code) ?? null;
      return { ok: false, kind: code === "timeout" ? "timeout" : errorKind(code), code };
    }
    const all = ((res.data && res.data.items) || []).filter(it => it && it._auction);
    // EA bazen başka kartları da döndürür: sadece istenen kart sayılır.
    const mine = sweep ? all : all.filter(it => Number(it.definitionId) === want || Number(it.resourceId) === want);
    const items = mine
      .filter(it => !it._auction.tradeState || it._auction.tradeState === "active")
      .map(it => ({ def_id: Number(it.definitionId) || 0, buy_now: Number(it._auction.buyNowPrice) || 0,
                    expires: Number(it._auction.expires) || null,
                    rating: typeof it.rating === "number" ? it.rating : null, rare: typeof it.rareflag === "number" ? it.rareflag : null }))
      .filter(l => l.buy_now > 0)
      .sort((a, b) => a.buy_now - b.buy_now);
    return { ok: true, kind: "ok", items, total: all.length };
  }

  const actions = {
    status: async () => ({ ok: true, ready: isReady(), loggedIn: isReady() && isLoggedIn(), account: isReady() ? account() : null }),
    search,
  };

  window.addEventListener("message", async e => {
    if (e.source !== window) return;
    const m = e.data;
    if (!m || m[CH] !== "agent") return;
    let result;
    try {
      result = actions[m.type] ? await actions[m.type](m.payload || {}) : { ok: false, kind: "error", error: "bilinmeyen işlem" };
    } catch (err) {
      result = { ok: false, kind: "error", error: String((err && err.message) || err) };
    }
    window.postMessage({ [CH]: "page", id: m.id, result }, location.origin);
  });
})();
