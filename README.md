# Developer Job Alert Bot

Telegram'da yazılım işi ilanlarını kısa özet ve ilan bağlantısıyla gönderen bot. Her kişi kendi sohbetinde **🇹🇲 Türkmenistan**, **🌍 Worldwide** veya **🔔 İkisi** seçebilir. `/pause` ve `/resume` diğer aboneleri etkilemez.

- Türkmenistan: [Aýterek işveren ilanları](https://ayterek.com/tk/category/Is-orunlar-(isgar-gozleyanler)-2366) ve [Business Turkmenistan](https://business.com.tm/tm/work/ish/is-orunlary).
- Worldwide: Görsel Atölyesi uygulamasının `job_search.py` araması (Arbeitnow, Remotive, Himalayas, Remote OK, Habr Career, DOU Jobs ve halka açık LinkedIn sonuçları) ile hh.ru'nun herkese açık RSS akışı. rabota.by, HeadHunter'ın Belarus sitesi olduğu için ilanları aynı akıştan okunur; hesap gerekmez. Arama motorunun bağımsız kopyası bu depoda da bulunur. `WORLDWIDE_APP_PATH` ayarlanırsa kurulu Görsel Atölyesi'nin arama kodu ve kaydedilmiş kategorileri kullanılır.

## Kurulum

Python 3.10+ gerekir. Depoyu klonlayın:

```sh
git clone https://github.com/Dadebay/developer-job-alert-bot.git
cd developer-job-alert-bot
```

macOS veya Linux:

```sh
python3 -m venv job_alert_bot/.venv
job_alert_bot/.venv/bin/python -m pip install -r job_alert_bot/requirements.txt
cp job_alert_bot/.env.example job_alert_bot/.env
```

Windows PowerShell:

```powershell
py -3 -m venv job_alert_bot\.venv
job_alert_bot\.venv\Scripts\python.exe -m pip install -r job_alert_bot\requirements.txt
Copy-Item job_alert_bot\.env.example job_alert_bot\.env
```

Telegram'da [@BotFather](https://t.me/BotFather) ile bot oluşturup token'ı **yalnızca kendi bilgisayarınızdaki** `job_alert_bot/.env` dosyasının `TELEGRAM_BOT_TOKEN` satırına yazın. `.env`, veritabanı ve önbellek Git tarafından dışlanır. Başka bir bilgisayara taşırken aynı bot token'ıyla iki çalışan süreç bırakmayın; Telegram güncellemeleri çakışır.

İlk kontrol (Telegram mesajı göndermez):

```sh
job_alert_bot/.venv/bin/python -m job_alert_bot --check
```

Botu çalıştırın:

```sh
job_alert_bot/.venv/bin/python -m job_alert_bot
```

Windows'ta son iki komutta `job_alert_bot\.venv\Scripts\python.exe` kullanın. macOS'ta `job_alert_bot/start.command`, Windows'ta `job_alert_bot/start.bat` de kullanılabilir. Terminal açık kaldığı sürece bot çalışır. Başka kişilerin botu kendi bilgisayarında çalıştırması gerekmez; bot bağlantısını açıp `/start` göndermeleri yeterlidir.

## Telegram komutları

- `/start` — abonelik açar ve bölge düğmelerini gösterir.
- `/region` — Türkmenistan, Worldwide veya ikisini seçtirir. `/region worldwide` gibi yazılabilir.
- `/filter` — kişisel tercihleri gösterir. Örnekler: `/filter tech React,Flutter`, `/filter city Aşgabat`, `/filter remote on`, `/filter salary 5000`. Filtreyi kapatmak için ilgili değere `off` yazın; hepsini silmek için `/filter clear` kullanın. Teknolojilerden biri eşleşirse ilan gösterilir. Maaş filtresi yalnızca TMT tutarı belirtilmiş ilanları kapsar.
- `/digest 09:00` — günlük tek özet mesajı açar (Aşgabat saati). Varsayılan anlık bildirimdir; `/digest off` ile geri dönülür. Özet en fazla 20 ilan içerir, kalanlar sonraki özete kalır.
- `/search` — önce ülkeyi, sonra zaman aralığını (1 hafta, 1 ay, 3 ay, 1 yıl) sorar ve uyan kayıtlı ilanları gösterir. Bölge olarak Worldwide seçilince de aynı sorular gelir. Bot yalnızca çalışmaya başladığından beri topladığı ilanları bilir. Bildirim bölgesini değiştirmez; `/filter` tercihleri geçerli kalır.
- `/latest` — seçilen bölgedeki son 5 ilanı gösterir.
- İlan altındaki `☆ Kaydet` ve `✕ Gizle` düğmeleri kişiye özeldir. `/saved` kaydedilenleri, `/hidden` gizlenenleri gösterir. `↩ Geri al` ile ilan tekrar görünür.
- `/pause`, `/resume` — bildirimleri durdurur veya yeniden açar.
- `/status` — seçimi, filtreleri, bildirim sıklığını ve kaynakların son başarılı tarama zamanını gösterir.

Bot bağlantısı: [t.me/searching_job_job_bot](https://t.me/searching_job_job_bot). Kendi bot token'ınızı kullanırsanız bağlantı kendi botunuzun kullanıcı adına göre değişir.

## Bağlantı ve çalışma süresi

`SOURCE_FETCH_MODE=direct` sitelere doğrudan bağlanır. Çalıştığı ağda Türkmenistan sitelerine bağlantı kapanıyorsa `translate` seçeneği halka açık ilanları Google Translate geçidi üzerinden okur; token bu geçide gönderilmez. `translate` geçidinin erişimi değişebilir.

Türkmenistan kaynakları varsayılan olarak 30 dakikada bir taranır. Worldwide araması 6 saatte bir yenilenir (LinkedIn, istek sınırına takılmamak için günde bir kez) ve kurulu Görsel Atölyesi varsa onun kategorilerini kullanır. İş ilanı kaynakları kısmi sonuç veya hız sınırı verebilir; sorunlar terminal günlüğünde görünür. İlanlar ve gönderim kayıtları SQLite'ta tutulur. Bilgisayar kapalı veya uykudaysa bot yanıt vermez; 7/24 kullanım için sürekli açık bir sunucu gerekir.

İlanlar yazılım rolü ve seçilen filtrelerle eşleştirilir. Aynı şirketin benzer başlık ve konumdaki yakın tarihli ilanları tek kez gösterilir. Otomatik eşleştirme bazen bir ilanı kaçırabilir; `/filter clear` ile filtreleri sıfırlayabilirsiniz.

Bot başvuru göndermez; yalnızca herkese açık ilanları bildirir.
