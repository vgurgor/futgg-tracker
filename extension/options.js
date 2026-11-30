const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", user: "futgg", password: "", collectorKey: "", ack: false };
const $ = id => document.getElementById(id);
const msg = (t, ok) => { $("msg").textContent = t; $("msg").style.color = ok ? "#0a7d0a" : "#c02020"; };

chrome.storage.local.get(Object.keys(DEFAULTS)).then(s => {
  for (const k of Object.keys(DEFAULTS)) {
    if ($(k).type === "checkbox") $(k).checked = !!(s[k] ?? DEFAULTS[k]); else $(k).value = s[k] ?? DEFAULTS[k];
  }
});

$("save").onclick = async () => {
  let url;
  try { url = new URL(($("serverUrl").value || DEFAULTS.serverUrl).trim()); } catch { return msg("Adres geçersiz"); }
  if (!["http:", "https:"].includes(url.protocol)) return msg("Adres http:// ya da https:// ile başlamalı");
  // Yerel adres dışındaki sunucular için Chrome'dan erişim izni istenir
  if (!["127.0.0.1", "localhost"].includes(url.hostname)) {
    const granted = await chrome.permissions.request({ origins: [`${url.protocol}//${url.host}/*`] });
    if (!granted) return msg("Bu adrese erişim izni verilmedi");
  }
  const s = { serverUrl: url.origin, user: $("user").value.trim() || DEFAULTS.user, password: $("password").value,
              collectorKey: $("collectorKey").value.trim(), ack: $("ack").checked };
  if (s.collectorKey && !s.ack) return msg("Anahtarla bağlanmak için önce onay kutusunu işaretle");
  await chrome.storage.local.set(s);
  try {
    const headers = { "Content-Type": "application/json" };
    if (s.collectorKey) headers["X-Collector-Key"] = s.collectorKey;
    else if (s.password) headers.Authorization = "Basic " + btoa(unescape(encodeURIComponent(`${s.user}:${s.password}`)));
    const r = await fetch(s.serverUrl + "/api/source/next", { method: "POST", headers, body: JSON.stringify({ ready: false, logged_in: false, ack: s.ack }) });
    if (r.status === 401) return msg("Kaydedildi, ama şifre yanlış");
    if (r.status === 403) return msg("Kaydedildi, ama toplayıcı anahtarı geçersiz ya da kapatılmış");
    const j = await r.json();
    msg("Kaydedildi. Sunucu yanıt verdi: " + (j.reason || "hazır"), true);
  } catch (e) {
    msg("Kaydedildi, ama sunucuya ulaşılamadı: " + e.message);
  }
};
