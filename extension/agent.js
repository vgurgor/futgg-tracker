// Eklentinin Web App sekmesindeki yarısı. Sunucuya "sıradaki iş ne?" diye sorar; iş gelirse page.js'e
// tek bir arama yaptırır ve sonucu sunucuya gönderir. Ne zaman, hangi kartı ve ne sıklıkla arayacağına
// SUNUCU karar verir (saatlik/günlük sınırlar, aramalar arası süre, EA uyarısında durma).
// Sekme gizliyken Chrome zamanlayıcıları yavaşlatır; sekmenin görünür olması gerekir.
(() => {
  const CH = "__futTrackerSource";
  const VERSION = chrome.runtime.getManifest().version;
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  // ---- page.js ile konuşma ----
  let seq = 0;
  const pending = new Map();
  window.addEventListener("message", e => {
    if (e.source !== window) return;
    const m = e.data;
    if (!m || m[CH] !== "page" || !pending.has(m.id)) return;
    pending.get(m.id)(m.result);
    pending.delete(m.id);
  });
  function page(type, payload) {
    return new Promise(resolve => {
      const id = ++seq;
      pending.set(id, resolve);
      window.postMessage({ [CH]: "agent", id, type, payload }, location.origin);
      setTimeout(() => { if (pending.delete(id)) resolve({ ok: false, kind: "timeout" }); }, 25000);
    });
  }

  // ---- sunucu (background.js üzerinden) ----
  const api = (path, body) => chrome.runtime.sendMessage({ type: "api", path, body });

  // ---- sayfadaki küçük durum kutusu ----
  const box = document.createElement("div");
  box.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:2147483647;max-width:300px;padding:8px 12px;border-radius:10px;" +
    "background:rgba(20,20,24,.92);color:#f0efec;font:12px/1.4 system-ui,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.4);pointer-events:none";
  const dot = document.createElement("span");
  dot.style.cssText = "display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:#888";
  const text = document.createElement("span");
  box.append(dot, text);
  (document.body || document.documentElement).appendChild(box);
  function show(color, msg) { dot.style.background = color; text.textContent = "FUT Tracker: " + msg; }

  let searches = 0, lastHit = "";

  async function loop() {
    show("#888", "başlıyor…");
    for (;;) {
      let wait = 15;
      try {
        const st = await page("status");
        const r = await api("/api/source/next", { ready: !!st.ready, logged_in: !!st.loggedIn, version: VERSION, account: st.account || null });
        if (!r || r.error) {
          show("#d03b3b", "sunucuya ulaşılamıyor" + (r && r.error ? ` (${r.error})` : "") + " - eklenti ayarlarını kontrol et");
          wait = 30;
        } else if (r.job) {
          show("#4a94ee", `aranıyor: ${r.job.name} ≤ ${r.job.max_buy.toLocaleString("tr-TR")}`);
          const res = await page("search", r.job);
          const ack = await api("/api/source/result", { job_id: r.job.id, ...res });
          searches++;
          if (ack && ack.found && res.ok && res.items.length) lastHit = ` · son bulunan: ${r.job.name} ${res.items[0].buy_now.toLocaleString("tr-TR")}`;
          if (ack && ack.paused_until) show("#d03b3b", "EA uyarı verdi, kaynak modu durdu. Doğrulamayı kendin çöz ve ara ver.");
          else show(res.ok ? "#2fc46a" : "#fab219", `${searches} arama${lastHit}` + (res.ok ? "" : ` · son arama: ${res.kind}`));
          wait = r.wait ?? 30;
        } else {
          show(r.paused ? "#d03b3b" : r.off ? "#888" : "#fab219", r.reason || "bekliyor");
          wait = r.wait ?? 15;
        }
      } catch (e) {
        show("#d03b3b", "hata: " + String((e && e.message) || e));
        wait = 30;
      }
      await sleep(Math.max(2, Math.min(120, wait)) * 1000);
    }
  }
  loop();
})();
