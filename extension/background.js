// Arka plan: Web App sekmesinden gelen iki isteği (sıradaki iş, arama sonucu) ayarlardaki sunucuya iletir.
// Sunucuya giden tek veri: Web App'in hazır olup olmadığı ve aranan kartın ilan fiyatları.
// EA oturum bilgisi (çerez, token, şifre) okunmaz ve hiçbir yere gönderilmez.
// collectorKey: arkadaşının sunucusuna "toplayıcı" olarak bağlanmak için ondan aldığın anahtar.
// ack: risk onayı (ayar sayfasındaki kutu); anahtarla bağlananlar için sunucu bunu şart koşar.
const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", user: "futgg", password: "", collectorKey: "", ack: false };
const ALLOWED = ["/api/source/next", "/api/source/result"];

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.type !== "api" || !ALLOWED.includes(msg.path)) return;
  (async () => {
    const s = { ...DEFAULTS, ...(await chrome.storage.local.get(Object.keys(DEFAULTS))) };
    const headers = { "Content-Type": "application/json" };
    if (s.collectorKey) headers["X-Collector-Key"] = s.collectorKey;
    else if (s.password) headers.Authorization = "Basic " + btoa(unescape(encodeURIComponent(`${s.user}:${s.password}`)));
    const body = msg.path === "/api/source/next" ? { ...(msg.body || {}), ack: !!s.ack } : (msg.body || {});
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 15000);
    try {
      const r = await fetch(s.serverUrl.replace(/\/+$/, "") + msg.path, { method: "POST", headers, body: JSON.stringify(body), signal: ctrl.signal });
      if (r.status === 401) return sendResponse({ error: "şifre yanlış" });
      if (r.status === 403) return sendResponse({ error: "toplayıcı anahtarı geçersiz ya da kapatılmış" });
      sendResponse(await r.json());
    } finally { clearTimeout(timer); }
  })().catch(e => sendResponse({ error: String((e && e.message) || e) }));
  return true;  // yanıt sonradan gelecek
});

chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
