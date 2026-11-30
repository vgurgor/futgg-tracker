"""Bildirimler: masaüstü bildirimi (Windows / macOS / Linux) ve (isteğe bağlı) Discord webhook.

Sunucuda (ekransız Linux) masaüstü bildirimi gösterilemez; orada Discord kullanılır.
Masaüstü bildirimi gösterilemezse hata verilmez, sadece bir kez loga yazılır.
"""
import json
import logging
import os
import shutil
import subprocess
import sys
import urllib.request

_warned = False

# Windows PowerShell'in kayıtlı uygulama kimliği: ek kurulum gerektirmeden bildirim gösterebilir
_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [Security.SecurityElement]::Escape($env:FUTGG_TOAST_TITLE)
$b = [Security.SecurityElement]::Escape($env:FUTGG_TOAST_BODY)
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual><audio src='ms-winsoundevent:Notification.Default'/></toast>")
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:FUTGG_TOAST_APP).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


# macOS: metinler argüman olarak geçirilir (betiğe gömülmez)
_OSA = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'


def _desktop_cmd():
    """(komut, ek ortam değişkenleri) ya da gösterilemiyorsa None."""
    if sys.platform == "win32":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-Command", _TOAST_PS], True
    if sys.platform == "darwin":
        return ["osascript", "-e", _OSA], False
    # Linux: notify-send ve bir masaüstü oturumu gerekir (sunucuda genelde yoktur)
    if shutil.which("notify-send") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return ["notify-send", "--app-name=futgg-tracker"], False
    return None


def desktop(title, body):
    """Masaüstü bildirimi. Gösterilemiyorsa sessizce geçer (loga bir kez yazılır)."""
    global _warned
    found = _desktop_cmd()
    if not found:
        if not _warned:
            logging.info("Masaüstü bildirimi bu ortamda gösterilemiyor (ekran yok); Discord kullanın.")
            _warned = True
        return False
    cmd, via_env = found
    env = dict(os.environ)
    if via_env:  # Windows: metinler ortam değişkeniyle geçirilir (komut satırına gömülmez)
        env.update(FUTGG_TOAST_TITLE=title, FUTGG_TOAST_BODY=body, FUTGG_TOAST_APP=_AUMID)
    else:
        cmd = cmd + [title, body]
    try:
        subprocess.Popen(cmd, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError as e:
        logging.info(f"Masaüstü bildirimi gösterilemedi: {e}")
        return False


def discord(webhook, a):
    """a: alarm sözlüğü (name, rating, rarity, buy, ref, listing_ref, sell_at, profit, roi, drop, url, image_url...)."""
    fields = [
        {"name": "Hemen al / Buy now", "value": f"{a['buy']:,}", "inline": True},
        {"name": "Son satışlar / Sales ref", "value": f"{a['ref']:,} ({a['rule']})", "inline": True},
    ]
    if a.get("listing_ref"):
        fields.append({"name": f"Tipik ilan / Typical listing ({a['listing_hours']}s)", "value": f"{a['listing_ref']:,}", "inline": True})
    if a.get("break_even"):
        fields.append({"name": "Başa baş / Break-even", "value": f"{a['break_even']:,}", "inline": True})
    fields += [
        {"name": "Sat / Sell at", "value": f"{a['sell_at']:,}+", "inline": True},
        {"name": "Kesinti sonrası kâr / Profit after tax", "value": f"+{a['profit']:,} ({a['roi'] * 100:.1f}%)", "inline": True},
    ]
    payload = {"embeds": [{
        "title": ("⚠ İLAN HATASI / LISTING ERROR · " if a.get("is_error") else "")
                 + f"{a['name']} {a.get('overall') or ''} · {a.get('rarity') or ''} — {a['buy']:,}",
        "url": a.get("url"),
        "description": f"{a['ref'] - a['buy']:,} altında / under ({a['drop'] * 100:.0f}%)",
        "color": 0xD03B3B if a.get("is_error") else 0x0CA30C if a["verified"] else 0xFAB219,
        "fields": fields,
        "thumbnail": {"url": a["image_url"]} if a.get("image_url") else None,
        "footer": {"text": f"{a['platform'].upper()} · " + (
            "fiyat az önce doğrulandı / price just verified" if a["verified"]
            else "doğrulanamadı, toplu fiyat dosyası / unverified, bulk price file")},
    }]}
    payload["embeds"][0] = {k: v for k, v in payload["embeds"][0].items() if v is not None}
    req = urllib.request.Request(webhook, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "futgg-tracker"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        logging.info(f"Discord bildirimi gönderilemedi: {e}")
