# 📺 Live TV DVR Plex & Home Assistant Add-on

Локален HTTP M3U8 & XMLTV EPG сървър за **Elemental.TV** и **Bulsatcom**, създаден специално за **Home Assistant**, **Plex DVR**, **M3U Proxy** и **TiviMate**.

---

## 🚀 Начин на инсталиране в Home Assistant (Add-on Store)

1. Уверете се, че репозиторито в GitHub е настроено като **Public**.
2. Влезте в **Home Assistant** -> **Settings (Настройки)** -> **Add-ons (Добавки)** -> **Add-on Store (Магазин за добавки)**.
3. Натиснете **трите точки `⋮`** горе вдясно -> **Repositories**.
4. Добавете линка:
   ```
   https://github.com/sovenik/Live-TV-DVR-Plex
   ```
5. В намерената добавка **Live TV DVR Plex** натиснете **Install**.
6. В таб **Configuration** въведете вашите `username` и `password` за Elemental.TV или Bulsatcom.
7. Натиснете **Start**.

---

## 🎛️ Стрийм Ендпоинти (Endpoints)

- **M3U Плейлист URL**: `http://HOME_ASSISTANT_IP:8080/playlist.m3u` *(или `/get.php`)*
- **XMLTV EPG URL**: `http://HOME_ASSISTANT_IP:8080/epg.xml` *(или `/xmltv.php`)*
- **Xtream Codes Player API**: `http://HOME_ASSISTANT_IP:8080/player_api.php`
  - Потребител: `admin`
  - Парола: `admin`

---

## ⚡ Поддържани функции
- 📺 Автоматично извличане на HD/4K канали от Elemental.TV и Bulsatcom
- 📅 7-дневен пълен денонощен EPG справочник
- ⏪ Превъртане назад и Catchup Replay (включително на текущо течащи предавания)
- 🏠 Пълна съвместимост с Home Assistant, Plex DVR и TiviMate
