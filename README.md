# futgg-tracker

`config.json`'daki min–max fiyat aralığındaki **tüm** FUT kartlarının fut.gg fiyatlarını ve **Recent Sales** verisini sürekli toplayıp SQLite'a kaydeder. Anlık fiyatı son 20 satışla karşılaştırır ve EA kesintisi sonrası kâr bırakan alış fırsatlarını işaretler. Sadece Python standart kütüphanesini kullanır (3.9+). Linux, macOS ve Windows'ta çalışır.

## Nasıl çalışır

| Ne | Nasıl |
|---|---|
| Toplayıcı | `python3 collect.py --loop` (ya da `./collect.sh --loop`). Arka planda sürekli çalışır. Sunucuda systemd ile başlatılır, aşağıya bak. |
| Dashboard | `python3 server.py` (ya da `./dashboard.sh`) → http://127.0.0.1:8765. Sağ üstte toplayıcının durumu görünür. Toplayıcı çalışmıyorsa **Toplayıcıyı başlat** düğmesi çıkar. |
| Elle tek tur | `python3 collect.py` (ya da `./collect.sh`) |

## Sunucuda çalıştırma (Linux, systemd)

```sh
sudo useradd --system --home /opt/futgg-tracker futgg
sudo cp -r futgg-tracker /opt/ && sudo chown -R futgg: /opt/futgg-tracker
sudo cp /opt/futgg-tracker/deploy/*.service /etc/systemd/system/
# dashboard şifresi (dışarıdan erişilecekse zorunlu)
printf 'FUTGG_PASSWORD=guclu-bir-sifre\nFUTGG_HOST=0.0.0.0\n' | sudo tee /etc/futgg-tracker.env
sudo chmod 600 /etc/futgg-tracker.env
sudo systemctl daemon-reload
sudo systemctl enable --now futgg-collect futgg-dashboard
journalctl -u futgg-collect -f      # canlı log (ayrıca data/collect.log)
```

- Dashboard varsayılan olarak sadece `127.0.0.1`'i dinler. Dışarıdan erişim için `--host 0.0.0.0` (ya da `FUTGG_HOST`) verilir. Bu durumda `FUTGG_PASSWORD` zorunludur: tarayıcı kullanıcı adı (`FUTGG_USER`, varsayılan `futgg`) ve şifre sorar.
- Şifre HTTPS olmadan düz metin gider. İnternete açık sunucuda dashboard'u `127.0.0.1`'de bırakıp önüne HTTPS'li bir ters vekil (Caddy, nginx) koymak ya da SSH tüneliyle (`ssh -L 8765:127.0.0.1:8765 sunucu`) bağlanmak daha güvenlidir.
- Sunucuda ekran olmadığı için masaüstü bildirimi gösterilemez. Alarmlar için `discord_webhook` ayarla.
- **Buluta kurulum:** `deploy/Caddyfile` dashboard'un önüne HTTPS koyar (Caddy sertifikayı kendisi alır). Bu durumda dashboard'u `127.0.0.1`'de bırak ve `FUTGG_PASSWORD` ayarla. Arkadaşların eklentiye `https://alan-adın` adresini ve kendi anahtarlarını girer.
- fut.gg bulut IP'lerine evdeki bağlantıdan daha sıkı davranabilir; bu ölçülmedi. İlk gün `api_cards_per_hour`'u düşük tut (ör. 200) ve logda "ENGEL" satırlarına bak.
- `deploy/` içindeki dosyalarda `User` ve `WorkingDirectory`'yi kendi kurulumuna göre düzenle.

Her tur şöyle ilerler:
1. **Havuz yenilenir.** fut.gg'nin toplu fiyat dosyası tek istekle çekilir. Aralıktaki kartlar takibe alınır, aralıktan çıkanlar bırakılır (verileri silinmez). SBC, objective ve evolution kartları ile fut.gg oyuncu listesinde olmayan, neredeyse hiç işlem görmeyen eski kartlar takip dışıdır.
2. **Veri toplanır.** Takipteki her kartın anlık fiyatı ve son satışları çekilir. Sıra, verisi en eski olan karttan başlar.
3. **Eski kayıtlar silinir** (`retention_days`), ardından `round_pause_sec` kadar beklenip yeni tur başlar.

`config.json` her turun başında yeniden okunur, yani ayar değişikliği bir sonraki turda geçerli olur. **Min ve max fiyat zorunludur.** İkisi girilmeden toplayıcı çalışmaz, dashboard da analiz göstermez.

## Ayarlar (`config.json`)

Dashboard'daki **Ayarlar** panelinden ya da dosyayı düzenleyerek değiştirebilirsin, koda dokunmak gerekmez.

| Alan | Örnek | Anlamı |
|---|---|---|
| `platform` | `pc` | `ps5` ya da `pc` |
| `price_min` / `price_max` | 75000 / 700000 | **Zorunlu.** Bu aralıktaki tüm kartlar takip edilir |
| `sales_window` | 20 | Kural tanımlanmamış kart tipleri için referansın son kaç satıştan hesaplanacağı |
| `reference_rules` | aşağıya bak | Kart tipine göre referans kuralı |
| `reference` | `median` | `median` ya da `average` |
| `include_bids` | `false` | Teklifle olan satışlar referansa dahil mi |
| `min_drop_pct` | 10 | Anlık fiyat referansın en az % kaç altında olmalı |
| `ea_tax_pct` | 5 | Satışta EA kesintisi (%) |
| `min_profit` | 5000 | Kesinti sonrası minimum net kâr |
| `min_profit_pct` | 0 | Kesinti sonrası minimum net kâr, alış fiyatının yüzdesi olarak. 0 = kapalı |
| `all_three_pct` | 0 | Üç kâr kuralı: üç satış fiyatına göre kârın üçü de en az bu yüzde olmalı. 0 = kapalı |
| `conservative_pricing` | `true` | Muhafazakâr fiyatlama: aykırı satışlar ayıklanır, satış fiyatı son 5 / 10 / 20 satış medyanlarının en düşüğünden alınır, kalabalık tabanda ek indirim uygulanır. Aşağıya bak |
| `require_listing` | `true` | Alış fiyatı, açık ilan varsa en ucuz açık ilandır. Kapatılırsa fut.gg'nin anlık fiyatı da sayılır; o fiyat çoğu zaman az önce satılmış kopyadır |
| `risk_filter` | `true` | Risk etiketi olan kartlar Fırsat yerine "Riskli" olur ve alarm verilmez |
| `max_data_age_min` | 180 | fut.gg engelliyken doğrulanamayan alarm, kartın verisi bundan eskiyse gönderilmez. 0 = sınır yok |
| `hot_cards` | 15 | Son 48 saatte en çok fırsat veren kaç kart turun başına alınsın. 0 = kapalı |
| `hot_refresh_min` | 10 | Bu kartlar tur sürerken kaç dakikada bir yeniden çekilsin. 0 = sadece tur başında |
| `api_cards_per_hour` | 400 | fut.gg'den saatte en fazla kaç kart çekilsin. Tur, sıcak kart yenilemesi ve tarama doğrulaması aynı bütçeyi kullanır. fut.gg saatlik kota uygular (yaklaşık 700 çekimden sonra engelliyor); her engelde bütçe kendiliğinden küçülür |
| `collect_delay_sec` | 3 | Kartlar arası en az bekleme (sn) |
| `round_pause_sec` | 60 | İki tur arası bekleme (sn) |
| `block_wait_min` | 30 | fut.gg engellerse kaç dakika beklenip tekrar denensin |
| `retention_days` | 7 | Bundan eski satış ve fiyat kayıtları silinir |
| `listing_cap` | `true` | Satış fiyatını tipik ilanla sınırla |
| `listing_hours` | 4 | Tipik ilan için son kaç saatin kayıtlarına bakılacağı |
| `manifest_poll_sec` | 12 | fut.gg'nin küçük sürüm dosyası kaç saniyede bir yoklansın (en az 5). Fiyatlar yenilenir yenilenmez taranır |
| `scan_interval_sec` | 60 | Sürüm değişmese bile en geç bu sürede bir tarama (en az 30) |
| `ea_source`, `ea_source_ack` | `false` | EA Web App kaynak modu ve risk onayı. Aşağıya bak |
| `ea_searches_per_hour` | 30 | Web App'te saatte en fazla arama (1–240) |
| `ea_gap_sec` | 30 | İki arama arası en az süre (en az 10 sn) |
| `ea_daily_max` | 400 | Günde en fazla arama. 0 = sınır yok |
| `ea_pause_hours` | 6 | EA doğrulama isterse ya da istekleri sınırlarsa kaç saat durulsun |
| `max_verify_per_scan` | 5 | Taramada anında doğrulanacak en fazla kart sayısı |
| `alert_cooldown_min` | 30 | Aynı kart için tekrar bildirim aralığı |
| `notify_desktop` | `false` | Masaüstü bildirimi (Windows, macOS, masaüstü olan Linux). Sunucuda etkisizdir. Eski adı `notify_windows` da okunur |
| `discord_webhook` | `""` | Discord webhook adresi. Boşsa Discord'a gönderilmez |

### Kart tipine göre referans (`reference_rules`)

Kart tipleri şunlar: `gold`, `silver`, `bronze` (özel olmayan kartlar), `special` (TOTW, promo vb.), `icon` ve `hero`. Her tip için iki tür kural tanımlanabilir:

```json
"reference_rules": {
  "gold":    {"type": "hours", "value": 5, "min_sales": 5},
  "special": {"type": "sales", "value": 20}
}
```

- `"type": "sales"`: Referans son `value` satıştan hesaplanır.
- `"type": "hours"`: Referans son `value` saatteki satışlardan hesaplanır. Bu aralıkta en az `min_sales` satış yoksa kart "Veri az" olur.
- Kuralı olmayan tip `sales_window` kullanır. İkon ve hero kartların kuralı yoksa `special` kuralı geçerli olur.

Kurallar dashboard'da **Ayarlar → Kart tipine göre referans** bölümünden de düzenlenebilir. Tabloda her kartın referans değerinin altında hangi kuralın kullanıldığı ve kaç satış alındığı yazar. Tablo kart tipine göre de filtrelenebilir.

## Dashboard

- **Sekmeler:** Piyasa (kart tablosu), Alarmlar, Kâr takibi.
- **Filtreler** sağdan açılan panelde: kart tipi, fiyat aralığı, en az kâr, en az düşüş, reyting, 24 saatteki satış sayısı, sadece sıcak kartlar, risk etiketi olanları gizle. Açık filtreler tablonun üstünde çip olarak görünür ve tek tek kaldırılabilir. Filtreler tarayıcıda hatırlanır.
- **Tablo araçları:** arama (isim, kulüp, kart türü), sinyale göre çipler, sütun seçimi, sıkı/rahat görünüm, sayfalama ve filtrelenmiş kartları CSV olarak indirme.
- **Kart detayı** bir satıra tıklayınca yandan açılır: kart görseli, özet rakamlar (anlık fiyat, satış fiyatı, net kâr, hedef alış, başa baş), grafikler, üç fiyata göre kâr ve "neden fırsat değil" açıklaması. Esc ya da dışarı tıklamak kapatır.
- **Ayarlar** sağ üstteki düğmeyle açılan panelde, gruplara ayrılmış haldedir.
- Sağ üstte tema (otomatik / koyu / açık), ses ve dil düğmeleri vardır.

## Dil

Dashboard'un sağ üstündeki **TR / EN** düğmesiyle arayüz Türkçe ya da İngilizce olur. Seçim tarayıcıda hatırlanır. Ayar kaydederken sunucudan dönen hata mesajları şimdilik Türkçedir.

## Eşikleri denemek (backtest)

```
python backtest.py --hours 24
```

Toplanmış veride farklı satış sayısı, düşüş ve minimum kâr kombinasyonlarını dener. İlk satır (`ayarlar`) mevcut `config.json`'u, kart tipine göre `reference_rules` dahil, canlı sinyaldeki gibi uygular. `include_bids` ayarına uyulur. Her kombinasyon için kaç fırsat çıkacağını ve bunların kaçının sonradan gerçekten o satış fiyatına satılabildiğini gösterir; satılabilirlik için alımdan sonraki 2 saatteki satışlara bakılır. Ayarları değiştirmeden önce burada denemek iyi olur. Veri ne kadar uzunsa sonuç o kadar güvenilir; en az 1–2 günlük veriyle bakılması önerilir.

## Hızlı tarama ve bildirimler

fut.gg tüm kartların anlık fiyatını tek bir dosyada yaklaşık 45 saniyede bir yeniliyor. Bu dosya CDN'den geliyor, hız sınırı olan API'den değil.
- Toplayıcı fut.gg'nin küçük sürüm dosyasına `manifest_poll_sec` saniyede bir (varsayılan 8) bakar ve toplu dosya yenilenir yenilenmez onu çeker. Böylece fiyat yayınlandıktan birkaç saniye sonra taranır. Takipteki tüm kartları bu taze fiyatla ve veritabanındaki referanslarla değerlendirir. Bu iş yarım saniye kadar sürer.
- Fırsat görünen kartlardan en kârlı `max_verify_per_scan` tanesi API'den hemen tekrar çekilir; satışlar ve ilanlar güncellenip yeniden hesaplanır. Hâlâ fırsatsa alarm verilir.
- Tarama tur sırasında da, turlar arasında da, fut.gg engeli beklenirken de devam eder. Engel varken API ile doğrulama yapılamaz, bu yüzden alarm "doğrulanmadı" olarak gelir.
- `notify_desktop` açıksa alarmlar masaüstü bildirimi olarak gelir. `discord_webhook` doluysa Discord kanalına da gönderilir. Dashboard'da **Son alarmlar** listesinde görünür.
- Aynı kart `alert_cooldown_min` dakika içinde tekrar bildirilmez. Fiyat son bildirimden en az %2 daha düşerse bu süre beklenmez.
- **Ayarlar → Test bildirimi gönder** düğmesiyle açık bildirim kanalları denenebilir.

## Fırsat hesabı

- **Anlık fiyat** = açık ilan varsa en ucuz açık ilan, yoksa fut.gg'nin anlık fiyatı. fut.gg'nin anlık fiyatı çoğu zaman az önce satılmış ucuz kopyayı gösterir; o fiyattan alınabilecek ilan yoksa kart fırsat sayılmaz (`require_listing`). Hızlı taramada toplu dosyadaki fiyat sadece aday bulmak için kullanılır, aday ilanlarıyla doğrulanır.
- **Referans** = kart tipinin kuralına göre seçilen satışların medyanı
- **Düşüş** = 1 − anlık fiyat / referans
- **Tipik ilan** = son `listing_hours` saatte (varsayılan 4) kaydedilen en ucuz ilanların medyanı
- **Satış fiyatı** = min(referans, tipik ilan) değerinin bir EA fiyat adımı altı. Pazarda daha ucuz ilan varken referans fiyatına satamazsın. Fiyat adımları: 10 bine kadar 100, 50 bine kadar 250, 100 bine kadar 500, üstü 1.000. `listing_cap: false` yapılırsa sadece referans kullanılır.
- **Net satış** = satış fiyatı × (1 − %5)
- **Net kâr** = net satış − anlık fiyat
- **Hedef alış** = min(referans × (1 − %10), net satış − 5000, net satış ÷ (1 + min kâr yüzdesi)). Bütün şartları birden sağlayan en yüksek alış fiyatı.

- **Başa baş fiyatı** = alış fiyatı ÷ (1 − %5), bir üst fiyat adımına yuvarlanır. Bunun altına satarsan zarar edersin. Alarmlarda ve kart detayında yazar.

Sinyaller:
- **İlan hatası**: anlık fiyat kartın değerinin yarısı ya da altında (son 72 saatte satış yoksa çeyreği) ve en az 5.000 kâr bırakıyor. Kartın değeri referans, 24 saatlik ortalama ve son satışın en düşüğüdür. Kalite kurallarına takılmaz, taramada en önce doğrulanır, ayrı ses ve bildirimle gelir.
- **Fırsat**: düşüş ≥ `min_drop_pct`, net kâr ≥ `min_profit`, kâr oranı ≥ `min_profit_pct` ve kalite kurallarından geçiyor.
- **Riskli**: rakamlar fırsat diyor ama kart kalite kurallarına takıldı. Alarm verilmez.
- **Hedefe yakın** (anlık fiyat hedefin en fazla %3 üstünde), **Aralık dışı**, **Veri az** (henüz yeterli satış yok).

### Muhafazakâr fiyatlama

`conservative_pricing` açıkken (varsayılan) satış fiyatı şöyle hesaplanır:

- **Aykırı satışlar ayıklanır.** Medyandan %25'ten fazla sapan satışlar sayılmaz. Ölçümde satışların yaklaşık %4'ü böyleydi ve neredeyse hepsi yukarı yöndeydi.
- **Son 5, 10 ve 20 satış.** Satış fiyatı bu üç medyanın ve referansın en düşüğünden alınır. Eski yüksek satışlar güncel satış tahminini yükseltmez. Referans penceresi (`sales_window`) ne olursa olsun son 20 satışa bakılır.
- **4 saatlik ve 24 saatlik değerler medyandır**, ortalama değil.
- **İlan yoğunluğu.** En ucuz ilanın %3 yakınında 8 ya da daha fazla ilan varsa satış fiyatı bir, 16 ya da daha fazlaysa iki fiyat adımı daha aşağıdan hesaplanır; hedef alış da buna göre düşer.

Kart detayındaki hesap kutusu üç medyanı, ayıklanan satış sayısını ve yoğunluk indirimini gösterir. `python backtest.py` eski ve yeni kuralı yan yana koyar: geçmişteki her an için iki kuralın önerdiği satış fiyatına sonraki 2 saatte gerçekten satış olmuş mu? İlk ölçümde (2.660 an) yeni kuralın önerdiği fiyata satış olma oranı %88'den %93'e çıktı, fazla iyimser tahmin oranı %34'ten %21'e indi; önerilen fiyat ortalama %3 düştü.

### Kalite kuralları

**Üç kâr.** Kart detayında kâr üç ayrı satış fiyatına göre gösterilir: bir sonraki en ucuz ilanın bir adım altı, son 4 saatteki satışların ortalamasının bir adım altı ve son 24 saatteki satışların medyanı. `all_three_pct` 0'dan büyükse üçü de bu yüzdeyi geçmelidir; son 24 saatte satış yoksa kural sağlanmaz.

**Risk etiketleri.** `risk_filter` açıkken bu etiketlerden birini taşıyan kart Fırsat olmaz:

| Etiket | Anlamı |
|---|---|
| Fiyat düşüyor | 4 saatlik ortalama, 24 saatlik ortalamanın %5'ten fazla altında |
| Yavaş satıyor | Son 24 saatte 6'dan az satış |
| 24s satış yok | Son 24 saatte hiç satış yok |
| Yeni kart | Kart fut.gg'ye son 24 saatte eklenmiş; ilk gün fiyat çok oynar |

Bir kart Fırsat değilse detayında **Neden fırsat değil** başlığı altında hangi şarta takıldığı yazar.

## Akıllı sıra

fut.gg kart fiyatı uçlarına saatlik kota uyguluyor, bu yüzden her kart eşit sıklıkta çekilmez:

- **Her kartın kendi yenileme aralığı vardır.** Satış hızına göre `refresh_fast_min` (çok satılan, varsayılan 15 dk) ile `refresh_slow_min` (az satılan, varsayılan 180 dk) arasında hesaplanır: yaklaşık 12 yeni satış birikene kadar geçen süre. Az satılan bir kartta fut.gg'nin verdiği son 100 satış bir günü kapsar; onu sık çekmek yeni bilgi getirmez.
- **Fiyatı değişen kart öne geçer.** Toplu fiyat dosyası (kotaya sayılmaz) bir kartın fiyatının son çekimden bu yana %1'den fazla değiştiğini gösterirse o kart beklemeden çekilir (en erken 5 dakikada bir).
- **Hiç verisi olmayan kartlar en önce**, sıcak kartlar en geç `hot_refresh_min`'de bir çekilir.
- Sırası gelen kart yoksa toplayıcı bekler; istek boşa harcanmaz.

Tablodaki tazelik rengi kartın kendi aralığına göredir: 3 saatte bir çekilen az satılan bir kart 2 saatlik veriyle "taze" sayılır. Kart detayındaki tazelik kutusu kartın kaç dakikada bir çekildiğini yazar. Tur sonu log satırı kaç kartın neden çekildiğini ve kaçının taze olduğu için atlandığını gösterir.

## Sıcak kartlar

Son 48 saatte fiyatı en çok fırsat seviyesine düşen kartlar (ilk `hot_cards` tanesi) her turun başında çekilir. Hem alarmlar hem de hızlı taramanın adayları sayılır; ilan biz bakana kadar satılmış olsa bile kart "sık düşen" olarak işaretlenir. Bu kartlar ve tur sürerken `hot_refresh_min` dakikada bir yenilenir. Böylece tur uzun sürse bile bu kartların referans ve ilan verisi taze kalır. Tabloda 🔥 ile işaretlenirler.

## EA Web App kaynak modu (riskli)

fut.gg fiyatları gecikmelidir: kart başına 45–200 saniyede bir yenilenir ve ucuz kopyaların çoğu o sürede satılır. Gecikmesiz tek kaynak EA'nın kendi pazarıdır. Bu modda **kendi** EA Web App sekmen, `extension/` klasöründeki Chrome eklentisiyle pazarda arama yapar ve sonucu tracker'a gönderir.

**EA, Web App'te otomasyonu yasaklar.** Hesabın pazar yasağı alabilir, coin'lerin silinebilir ya da hesabın kalıcı kapatılabilir. Risk tamamen sana aittir; ana hesabınla kullanma.

Nasıl çalışır:
- Sadece **arar**. Satın alma, listeleme ya da başka bir işlem yoktur.
- Ne zaman ve neyi arayacağına sunucu karar verir. Önce hızlı taramanın son 2 dakikada bulduğu adaylar aranır (fut.gg fiyatı düşmüş; ilan hâlâ duruyor mu?), sonra plandaki işler en uzun süredir bakılmayandan başlayarak yapılır.
- **Toplu arama:** aynı türdeki kartlar (ör. Team of the Week) tek aramada taranır. Üst fiyat, gruptaki en ucuz kartın tabanının bir adım altıdır. Hedef alışı bu fiyatın altında kalan kartlar tam kapsanır; gruptaki diğer kartlar için de o fiyatın altına konmuş kopyalar (ilan hataları) yakalanır. EA pazar aramasında reyting filtresi yoktur, bu yüzden gruplama sadece türe göredir. Sıradan gold/silver/bronze kartlar toplu aranmaz. Bir grubun sonucu takipte olmayan ucuz kartlarla dolarsa o grup 12 saat toplu aranmaz, kartları tek tek aranır.
- **Tek kart araması:** toplu aramanın tam kapsamadığı kartlar hedef alış fiyatına kadar tek tek aranır.
- O fiyatın altında ilan çıkarsa kart değerlendirilir; Fırsat ya da İlan hatası ise alarm verilir (alarm kaynağı `ea`).
- Sınırlar sunucudadır: aramalar arası süre, saatlik ve günlük üst sınır. Sıradan aramalar saate eşit yayılır (saatte 30 için 2 dakikada bir); kısa aralık sadece taze tarama adayları içindir.
- **Kart açınca canlı fiyat:** dashboard'da bir kartın detayını açtığında o kart öncelikli olarak EA'da aranır ve "EA canlı fiyat" kutusunda en ucuz ilan ile ilan sayısı görünür (genelde 5–30 saniyede). Arama, fut.gg'nin gördüğü tabanın biraz üstüne kadar yapılır. Her kart açışı bir arama harcar: aynı kart 2 dakikada bir kereden fazla sorulmaz ve saatlik sınır geçerlidir.
- Dashboard hesabını gösterir: hesap adı, kulüp, platform, coin ve pazar erişimi (üst barda kulüp ve coin, Ayarlar'da tamamı). Hesabın platformu ayarlardaki platformla aynı değilse arama yapılmaz; pazarlar platforma göre ayrıdır.
- EA doğrulama (captcha) isterse ya da "çok fazla istek" derse mod `ea_pause_hours` saat durur. Doğrulamayı aşmaya çalışan hiçbir şey yoktur; Web App'te kendin çözer, ara verir, sonra Ayarlar'dan **Devam et**'e basarsın.
- EA şifren, e-postan, çerezin ya da oturum bilgin tarayıcıdan çıkmaz. Sunucuya ilan fiyatları ve yukarıdaki hesap özeti gider.

### Arkadaşlarla kullanmak (toplayıcılar)

Aramayı birden fazla kişi kendi EA Web App sekmesiyle yapabilir; herkesin bulduğu fırsat ortak alarm olarak görünür.

1. Dashboard'da **Ayarlar → EA Web App kaynağı → Toplayıcılar** altında arkadaşının adını yazıp **Toplayıcı ekle**'ye bas; bir anahtar üretilir.
2. Arkadaşın `extension/` klasörünü Chrome'a yükler, eklentinin ayar sayfasına sunucu adresini ve anahtarı girer, risk onay kutusunu işaretler.
3. Kendi EA Web App'ini açıp giriş yapar. Dashboard'daki listede "bağlı" görünür.

- Anahtar sadece arama işi alıp sonuç göndermeye yarar; dashboard'a, ayarlara ya da diğer toplayıcılara erişim vermez. Arkadaşına dashboard şifresini vermen gerekmez.
- Sınırlar (saatlik, günlük, aramalar arası süre) **kişi başınadır**. Bir kişinin hesabı EA uyarısı alırsa sadece o durur.
- Risk onayını her kişi kendi eklentisinde verir; vermeden arama yapılmaz. Hesap adı, kulübü, platformu ve coin'i sana (dashboard'da) görünür.
- İşler ortak plandan dağıtılır: aynı kart ya da grup iki kişiye aynı anda verilmez. İki kişi bağlıyken havuz iki kat hızlı döner.
- Bir anahtarı listeden kapatabilir ya da silebilirsin; anında çalışmaz olur.
- Şimdilik herkes aynı platformda olmalı (ayarlardaki platform). Farklı platformdaki hesap arama yapmaz.

### Kurulum

1. Chrome'da `chrome://extensions` aç, **Geliştirici modu**'nu aç, **Paketlenmemiş öğe yükle** ile `extension/` klasörünü seç.
2. Tracker başka bir bilgisayarda ya da şifreliyse eklenti simgesine tıkla, sunucu adresini ve şifreyi gir.
3. Dashboard'da **Ayarlar → EA Web App kaynağı**: onay kutusunu işaretle, modu aç, kaydet.
4. EA Web App'i aç ve giriş yap. Sekme görünür kalmalı; Chrome gizli sekmeleri yavaşlatır. Sağ altta küçük bir durum kutusu çıkar; dashboard'un üst barında da "EA" göstergesi görünür.

Eklenti Web App'in iç işlevlerini kullanır (`extension/page.js`). EA bir güncellemede bunları değiştirirse aramalar hata verir; düzeltilecek dosya odur.

## Veri tazeliği

Her kartın verisinin ne kadar güncel olduğu görünür. Tablodaki **Veri** sütunu fut.gg kart verisinin yaşını renkli bir noktayla gösterir: 15 dakikaya kadar taze (yeşil), 45 dakikaya kadar normal (sarı), daha eskisi bayat (kırmızı). Kaynak modu açıksa kartın EA'da en son ne zaman kontrol edildiği de altında yazar.

Kart detayındaki **Veri tazeliği** kutusu kaynakları tek tek listeler: fut.gg kart verisi (ilanlar, satışlar), fut.gg'nin fiyatı en son ne zaman güncellediği, son satış, hızlı tarama ve EA Web App kontrolü (hangi fiyata kadar bakıldı, ilan bulundu mu).

## Kâr takibi

**Son alarmlar** listesinde her alarmı **Aldım** ya da **Kaçtı** diye işaretleyebilirsin. Aldıkların **Kâr takibi** bölümünde bekler; satınca satış fiyatını yazıp Enter'a bas (88000, 88.000 ve 88k aynı şeydir). Bölüm, kesinti sonrası gerçek kârı (son 24 saat, 7 gün, 30 gün, tüm zamanlar), yakalama oranını ve alarmların saate göre dağılımını gösterir. Alındı ya da satıldı diye işaretlenen alarmlar `retention_days` ile silinmez.

## Hazır ayarlar, tahmin ve ses

- **Hazır ayar** düğmeleri (Temkinli, Dengeli, Agresif) fırsat eşiklerini formda doldurur; kaydetmek için Kaydet'e basman gerekir.
- **Tahmin et**, formdaki ayarlarla son 24 saatlik veride kaç fırsat çıkacağını söyler, ayarı kaydetmez. Kalite kuralları ve ilan hataları hesaba katılmadığı için sayı üst sınırdır.
- Sağ üstteki **Ses** düğmesi açıkken yeni alarmda ses çalar: fırsatta tek bip, ilan hatasında üç hızlı nota. Tarayıcı, sayfaya bir kez tıklamadan ses çalmaz.

Varsayılan ayarlarla, referansı 100 binin altındaki kartlarda belirleyici olan kâr şartıdır. Örneğin 75.000'lik bir kartta hedef alış 66.250, yani %11,7'lik bir düşüş gerekir. 100 binin üstünde ise %10 düşüş şartı belirleyicidir.

## Bilgi amaçlı veriler (sinyali etkilemez)

- **30g aralık**: Anlık fiyatın son 30 günün en düşük (0%) ile en yüksek (100%) günlük fiyatı arasındaki yeri. Detayda 30 günlük grafik, ortalama ve ortalamaya göre fark da var.
- **İlan**: fut.gg'nin gördüğü açık ilan sayısı ve 1 saatlik değişimi. Detayda son 24 saatin ilan sayısı grafiği, taban derinliği (en ucuz ilanın %3 yakınındaki ilan sayısı) ve en ucuz 10 ilan var. Bu ilanlar pazarın tamamı değil, fut.gg'nin gördüğü bir örnek.

## Klasör yapısı

```
config.json         ayarlar
collect.py          toplayıcı (tek tur ya da --loop ile sürekli)
collect.sh          toplayıcı başlatıcı
dashboard.sh        dashboard başlatıcı
deploy/             systemd servis dosyaları
extension/          EA Web App kaynak modu için Chrome eklentisi (isteğe bağlı, riskli)
futgg/source.py     kaynak modunun sunucu tarafı: iş sırası, sınırlar, sonuçların değerlendirilmesi
server.py           dashboard + JSON API
web/index.html      dashboard
futgg/client.py     fut.gg istekleri
futgg/pool.py       min-max havuzunun yenilenmesi
futgg/analysis.py   referans, düşüş, net kâr, hedef alış, sinyaller
futgg/config.py     config.json okuma/doğrulama
futgg/db.py         SQLite şeması ve kayıt
data/futgg.sqlite   veritabanı
data/collect.log    toplayıcı logu
```

## Notlar

- fut.gg fiyatları imzalı, 2 dakika geçerli linklerle veriyor. Site doğrulama isterse ya da 403/429 dönerse toplayıcı bekler, doğrulamayı aşmaya çalışmaz. Bekleme `block_wait_min` ile başlar ve engel art arda geldikçe ikiye katlanır (30 → 60 → 120 dk). Başarılı bir turdan sonra sıfırlanır. Engel sırasında "Şimdi dene" işlemez ve toplayıcı yeniden başlatılsa bile engel süresi dolmadan denemez; erken denemek yeni bir engele yol açıyor.
- `collect_delay_sec: 1` ile yaklaşık 20 dakika, 3 ile yaklaşık 1 saat sonra 429 (çok fazla istek) alındı. Sorun anlık hız değil saatlik toplamdır; bu yüzden `api_cards_per_hour` bütçesi vardır.
- Aynı anda sadece bir toplayıcı çalışır. İkinci bir kopya başlatılırsa kendiliğinden kapanır.
- Toplayıcıyı durdurmak için: sunucuda `sudo systemctl stop futgg-collect`, elle başlattıysan işlemi sonlandır (Ctrl+C ya da `kill`).
- Eski satış, anlık görüntü ve alarm kayıtları `retention_days` gün sonra, günlük fiyat geçmişi 30 günden sonra silinir.
