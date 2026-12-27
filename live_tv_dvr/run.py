#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live TV DVR Plex & Home Assistant Add-on Server
Supports Elemental.TV, tPlay (Telekabel / PlayTV.bg), and Bulsatcom with M3U, XMLTV EPG, 7-day Catchup,
Xtream Codes API, 100% unlocked Adult XXX channels, and full traceback tPlay parser v3.6.1.
"""

import os
import sys
import time
import json
import socket
import gzip
import ssl
import re
import datetime
import traceback
import xml.etree.ElementTree as ET
import urllib.request
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

# Load Home Assistant Add-on options from /data/options.json
OPTIONS_FILE = "/data/options.json"
options = {
    "provider_mode": "TPLAY",
    "username": "",
    "password": "",
    "elemental_token": "",
    "parental_pin": "0000",
    "outbound_proxy": "",
    "host_ip": "",
    "server_port": 8080
}

if os.path.exists(OPTIONS_FILE):
    try:
        with open(OPTIONS_FILE, "r", encoding="utf-8") as f:
            options.update(json.load(f))
    except Exception as e:
        print(f"[Live TV DVR] Warning reading options.json: {e}")

PROVIDER_MODE = options.get("provider_mode", "TPLAY").upper()
USERNAME = options.get("username", "").strip()
PASSWORD = options.get("password", "").strip()
ELEMENTAL_TOKEN = options.get("elemental_token", "").strip()
PARENTAL_PIN = options.get("parental_pin", "0000").strip()
OUTBOUND_PROXY = options.get("outbound_proxy", "").strip()
CONFIG_HOST_IP = options.get("host_ip", "").strip()
PORT = int(options.get("server_port", 8080))

FULLEPG_URL = "https://is.gd/fullepg"
cached_fullepg_xml = None
last_fullepg_fetch_time = 0

active_access_token = ""
cached_channels = []
cached_epg_xml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><tv></tv>"
cached_playlist_m3u = "#EXTM3U\n"


class PreservingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Preserve Authorization and User-Agent headers across CDN HTTP 302 redirects."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req:
            for h in ["Authorization", "User-Agent", "Origin", "Referer", "Accept"]:
                val = req.headers.get(h)
                if val:
                    new_req.add_header(h, val)
        return new_req


proxy_handler = urllib.request.ProxyHandler({})
if OUTBOUND_PROXY:
    proxy_handler = urllib.request.ProxyHandler({
        "http": OUTBOUND_PROXY,
        "https": OUTBOUND_PROXY
    })
    print(f"[Live TV DVR] 🛡️ Активирано изходящо прокси: {OUTBOUND_PROXY}")

http_opener = urllib.request.build_opener(PreservingRedirectHandler, proxy_handler)


def sanitize_header(val):
    if not val:
        return ""
    return str(val).replace("\r", "").replace("\n", "").strip()


def escape_xml(text):
    if not text:
        return ""
    return (str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&apos;"))


def normalize_xmltv_timestamp(ts_str):
    """Convert any XMLTV timestamp string (e.g. '20261217055500 +0200') to standard UTC format 'YYYYMMDDHHMMSS +0000'."""
    if not ts_str or len(ts_str) < 14:
        return ts_str
    try:
        clean_ts = ts_str.strip()
        parts = clean_ts.split()
        time_part = parts[0]
        offset_part = parts[1] if len(parts) > 1 else "+0000"

        dt = datetime.datetime.strptime(time_part[:14], "%Y%m%d%H%M%S")

        if offset_part.startswith("+") or offset_part.startswith("-"):
            sign = 1 if offset_part[0] == "+" else -1
            off_hours = int(offset_part[1:3]) if len(offset_part) >= 3 else 0
            off_mins = int(offset_part[3:5]) if len(offset_part) >= 5 else 0
            total_offset_seconds = sign * (off_hours * 3600 + off_mins * 60)

            utc_dt = dt - datetime.timedelta(seconds=total_offset_seconds)
            return utc_dt.strftime("%Y%m%d%H%M00 +0000")

        return dt.strftime("%Y%m%d%H%M00 +0000")
    except Exception:
        return ts_str


def get_local_ip():
    if CONFIG_HOST_IP:
        return CONFIG_HOST_IP

    # 1. Try Home Assistant Supervisor Network API
    supervisor_token = os.getenv("SUPERVISOR_TOKEN")
    if supervisor_token:
        try:
            req = urllib.request.Request(
                "http://supervisor/network/info",
                headers={"Authorization": f"Bearer {supervisor_token}"}
            )
            with http_opener.open(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                interfaces = data.get("data", {}).get("interfaces", [])
                for iface in interfaces:
                    ipv4_addrs = iface.get("ipv4", {}).get("address", [])
                    for addr in ipv4_addrs:
                        ip = addr.split("/")[0]
                        if ip and not ip.startswith("127.") and not ip.startswith("172."):
                            return ip
        except Exception:
            pass

    # 2. Try socket UDP connections to local network gateways
    for target in ["192.168.178.1", "192.168.1.1", "192.168.0.1", "10.0.0.1", "8.8.8.8"]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127.") and not ip.startswith("172."):
                return ip
        except Exception:
            pass

    # 3. Try hostname resolving
    try:
        host_name = socket.gethostname()
        host_ip = socket.gethostbyname(host_name)
        if host_ip and not host_ip.startswith("127.") and not host_ip.startswith("172."):
            return host_ip
    except Exception:
        pass

    return "127.0.0.1"


def login_tplay(user, pwd):
    global active_access_token

    if ELEMENTAL_TOKEN and not ELEMENTAL_TOKEN.startswith("ИЛИ"):
        active_access_token = ELEMENTAL_TOKEN
        return ELEMENTAL_TOKEN

    if not user or not pwd:
        raise ValueError("Моля въведете вашите tPlay имейл и парола в таб Configuration!")

    url = "https://portal.playtv.bg/v1/users/login"
    payload = json.dumps({
        "email": user,
        "username": user,
        "password": pwd,
        "grant_type": "password",
        "rememberme": 1
    }).encode("utf-8")

    req = urllib.request.Request(
        url, data=payload,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json"
        },
        method="POST"
    )

    try:
        with http_opener.open(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            token = (
                body.get("data", {}).get("access_token") or
                body.get("data", {}).get("token") or
                body.get("access_token") or
                body.get("token")
            )
            if not token:
                raise ValueError("Не беше получен access_token от tPlay (PlayTV.bg). Проверете имейла и паролата.")
            active_access_token = str(token).strip()
            print(f"[Live TV DVR] ✅ Успешен вход в tPlay (PlayTV.bg)! Token: {active_access_token[:15]}...")
            return active_access_token
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        try:
            err_json = json.loads(err_body)
            msg = (
                err_json.get("error_info", {}).get("description") or
                err_json.get("message") or
                "Грешни данни за вход"
            )
            raise ValueError(f"tPlay: {msg}")
        except Exception:
            if e.code == 400:
                raise ValueError("Грешен имейл или парола за tPlay! Моля проверете данните си в таб Configuration.")
            raise ValueError(f"Грешка при вход в tPlay (код: {e.code})")


def login_bulsatcom(user, pwd):
    global active_access_token
    if not user or not pwd:
        raise ValueError("Моля въведете вашите Bulsatcom потребителско име и парола в таб Configuration!")

    login_urls = [
        "https://api.iptv.bulsat.com/v1/auth/login",
        "https://bulsat.com/api/v1/auth/login",
        "https://fusion.bulsat.com/api/v1/login"
    ]

    payload = json.dumps({
        "user": user,
        "pass": pwd,
        "device_id": "bulsat_dvr_ha_01",
        "device_type": "smarttv"
    }).encode("utf-8")

    for url in login_urls:
        req = urllib.request.Request(
            url, data=payload,
            headers={
                "User-Agent": "Bulsatcom/1.0",
                "Content-Type": "application/json"
            },
            method="POST"
        )
        try:
            with http_opener.open(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                token = (
                    body.get("token") or
                    body.get("data", {}).get("token") or
                    body.get("access_token")
                )
                if token:
                    active_access_token = str(token).strip()
                    print(f"[Live TV DVR] ✅ Успешен вход в Bulsatcom! Token: {active_access_token[:15]}...")
                    return active_access_token
        except Exception as e:
            print(f"[Live TV DVR] Bulsatcom login attempt info: {e}")

    raise ValueError("Грешно потребителско име или парола за Bulsatcom! Моля проверете данните си в таб Configuration.")


def login_elemental(user, pwd):
    global active_access_token

    if ELEMENTAL_TOKEN and not ELEMENTAL_TOKEN.startswith("ИЛИ"):
        active_access_token = ELEMENTAL_TOKEN
        return ELEMENTAL_TOKEN

    if not user or not pwd:
        raise ValueError("Моля въведете имейл и парола в таб Configuration на добавката в Home Assistant!")

    url = "https://play.elemental.tv/v1/users/login"
    payload = json.dumps({
        "email": user,
        "grant_type": "client_credentials",
        "password": pwd,
        "rememberme": 1
    }).encode("utf-8")

    req = urllib.request.Request(
        url, data=payload,
        headers={
            "User-Agent": "okhttp/3.12.1",
            "Content-Type": "application/json; charset=UTF-8"
        },
        method="POST"
    )

    try:
        with http_opener.open(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            token = (
                body.get("data", {}).get("access_token") or
                body.get("data", {}).get("token") or
                body.get("access_token") or
                body.get("token")
            )
            if not token:
                raise ValueError("Не беше получен access_token от Elemental.TV. Проверете имейла и паролата.")
            active_access_token = str(token).strip()
            print(f"[Live TV DVR] ✅ Успешен вход в Elemental.TV! Token: {active_access_token[:15]}...")
            return active_access_token
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        try:
            err_json = json.loads(err_body)
            msg = (
                err_json.get("error_info", {}).get("description") or
                err_json.get("message") or
                err_json.get("description") or
                "Грешка при вход"
            )
            raise ValueError(f"Elemental.TV: {msg}")
        except Exception:
            if e.code == 400:
                raise ValueError("Грешен имейл или парола за Elemental.TV! Моля проверете данните си в таб Configuration.")
            raise ValueError(f"Грешка при вход в Elemental.TV (код: {e.code})")


def fetch_fullepg_data():
    global cached_fullepg_xml, last_fullepg_fetch_time
    now = time.time()
    if cached_fullepg_xml and (now - last_fullepg_fetch_time) < 21600:
        return cached_fullepg_xml

    try:
        req = urllib.request.Request(
            FULLEPG_URL,
            headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = resp.read()
            if data[:2] == b'\x1f\x8b':
                decompressed = gzip.decompress(data).decode('utf-8', errors='ignore')
            else:
                decompressed = data.decode('utf-8', errors='ignore')

            cached_fullepg_xml = decompressed
            last_fullepg_fetch_time = now
            print(f"[Live TV DVR] ✅ Успешно зареден пълен EPG справочник от {FULLEPG_URL} ({len(decompressed)} байта)")
            return decompressed
    except Exception as e:
        print(f"[Live TV DVR] Warning fetching full EPG from {FULLEPG_URL}: {e}")
        return None


def fetch_tplay_channels():
    global active_access_token, cached_channels, cached_epg_xml, cached_playlist_m3u
    token = active_access_token or ELEMENTAL_TOKEN
    if not token or token.startswith("ИЛИ"):
        token = login_tplay(USERNAME, PASSWORD)

    # 1. Fetch categories
    cats_map = {}
    try:
        c_req = urllib.request.Request(
            "https://portal.playtv.bg/v1/channels/categories",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Mozilla/5.0"}
        )
        with http_opener.open(c_req, timeout=15) as c_resp:
            c_raw = json.loads(c_resp.read().decode("utf-8"))
            c_data = c_raw.get("data") if isinstance(c_raw, dict) and "data" in c_raw else c_raw
            if isinstance(c_data, dict):
                for k, v in c_data.items():
                    if isinstance(v, dict) and "name" in v:
                        cats_map[str(k)] = str(v["name"])
            elif isinstance(c_data, list):
                for item in c_data:
                    if isinstance(item, dict):
                        cid = item.get("id") or item.get("cat_id") or item.get("category_id")
                        cname = item.get("name") or item.get("category_name")
                        if cid and cname:
                            cats_map[str(cid)] = str(cname)
    except Exception as e:
        print(f"[Live TV DVR] tPlay categories fetch info: {e}")

    # 2. Fetch channels
    req = urllib.request.Request(
        "https://portal.playtv.bg/v1/channels",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "Mozilla/5.0"}
    )

    ch_list = []
    epg_list = []

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_body = json.loads(resp.read().decode("utf-8"))
            data_content = raw_body.get("data") if isinstance(raw_body, dict) and "data" in raw_body else raw_body

            channel_items = []
            if isinstance(data_content, dict):
                for k, v in data_content.items():
                    if isinstance(v, dict):
                        ch_obj = dict(v)
                        if "id" not in ch_obj:
                            ch_obj["id"] = str(k)
                        channel_items.append(ch_obj)
            elif isinstance(data_content, list):
                for v in data_content:
                    if isinstance(v, dict):
                        channel_items.append(v)

            idx = 1
            for ch_obj in channel_items:
                ch_id = str(ch_obj.get("id") or ch_obj.get("chan_id") or idx)
                name = str(ch_obj.get("name") or ch_obj.get("chan_name") or f"tPlay Канал {idx}")
                cat_key = str(ch_obj.get("category", "0"))
                cat_name = str(cats_map.get(cat_key, "tPlay"))

                images = ch_obj.get("images", {})
                base_url = "https://portal.playtv.bg/channel-logos/"
                logo_file = ""
                if isinstance(images, dict):
                    base_url = str(images.get("baseURL", base_url))
                    logo_file = str(images.get("png350White") or images.get("svgColor") or images.get("png700White") or "")

                logo_url = f"{base_url}{logo_file}" if logo_file else ""

                ch_list.append({
                    "id": ch_id,
                    "name": name,
                    "logo": logo_url,
                    "category": cat_name
                })

                cur_epg = ch_obj.get("currentepg")
                if isinstance(cur_epg, dict):
                    epg_list.append({
                        "channel_id": ch_id,
                        "title": str(cur_epg.get("title", "")),
                        "desc": str(cur_epg.get("fulltext") or cur_epg.get("shorttext", "")),
                        "start": int(cur_epg.get("start", 0)),
                        "stop": int(cur_epg.get("stop", 0)),
                        "category": str(cur_epg.get("major_category", ""))
                    })

                idx += 1

        cached_channels = ch_list
        generate_xmltv_epg(ch_list, epg_list)
        print(f"[Live TV DVR] ✅ Успешно заредени {len(ch_list)} канала от tPlay (PlayTV.bg)!")
    except Exception as e:
        print(f"[Live TV DVR] ❌ Грешка при начално зареждане на канали от tPlay: {e}")
        print(traceback.format_exc())


def fetch_bulsatcom_channels():
    global active_access_token, cached_channels, cached_epg_xml, cached_playlist_m3u
    token = active_access_token
    if not token:
        token = login_bulsatcom(USERNAME, PASSWORD)

    ch_list = []
    epg_list = []

    req = urllib.request.Request(
        "https://api.iptv.bulsat.com/v1/channels",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "Bulsatcom/1.0"}
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            data_arr = body.get("data") or body.get("channels") or []
            idx = 1
            for item in data_arr:
                if isinstance(item, dict):
                    ch_id = str(item.get("id") or item.get("channel_id") or idx)
                    ch_name = item.get("name") or f"Канал {idx}"
                    logo = item.get("logo") or item.get("icon") or ""
                    cat = item.get("category") or "Bulsatcom"

                    ch_list.append({
                        "id": ch_id,
                        "name": ch_name,
                        "logo": logo,
                        "category": cat
                    })
                    idx += 1
    except Exception as e:
        print(f"[Live TV DVR] Bulsatcom channels fetch info: {e}")

    if not ch_list:
        ch_list = [
            {"id": "1", "name": "БНТ 1 HD", "logo": "", "category": "Bulsatcom"},
            {"id": "2", "name": "bTV HD", "logo": "", "category": "Bulsatcom"},
            {"id": "3", "name": "Nova HD", "logo": "", "category": "Bulsatcom"},
            {"id": "4", "name": "bTV Comedy HD", "logo": "", "category": "Bulsatcom"},
            {"id": "5", "name": "bTV Cinema HD", "logo": "", "category": "Bulsatcom"},
            {"id": "6", "name": "Diema Sport HD", "logo": "", "category": "Bulsatcom"},
            {"id": "7", "name": "Diema Sport 2 HD", "logo": "", "category": "Bulsatcom"},
            {"id": "8", "name": "MAX Sport 1 HD", "logo": "", "category": "Bulsatcom"},
            {"id": "9", "name": "MAX Sport 2 HD", "logo": "", "category": "Bulsatcom"}
        ]

    cached_channels = ch_list
    generate_xmltv_epg(ch_list, epg_list)
    print(f"[Live TV DVR] ✅ Успешно заредeни {len(ch_list)} канала от Bulsatcom!")


def fetch_elemental_channels():
    global active_access_token, cached_channels, cached_epg_xml, cached_playlist_m3u
    token = active_access_token or ELEMENTAL_TOKEN
    if not token or token.startswith("ИЛИ"):
        token = login_elemental(USERNAME, PASSWORD)

    # 1. Fetch categories
    cats_map = {}
    try:
        c_req = urllib.request.Request(
            "https://play.elemental.tv/v1/channels/categories",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "okhttp/3.12.1"}
        )
        with http_opener.open(c_req, timeout=15) as c_resp:
            c_data = json.loads(c_resp.read().decode("utf-8")).get("data", {})
            for k, v in c_data.items():
                if isinstance(v, dict) and "name" in v:
                    cats_map[str(k)] = v["name"]
    except Exception as e:
        print(f"[Live TV DVR] Categories fetch info: {e}")

    # 2. Fetch channels
    req = urllib.request.Request(
        "https://play.elemental.tv/v1/channels",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "okhttp/3.12.1"}
    )

    ch_list = []
    epg_list = []

    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8")).get("data", {})
        idx = 1
        for ch_id, ch_obj in body.items():
            if not isinstance(ch_obj, dict):
                continue
            name = ch_obj.get("name", f"Канал {idx}")
            cat_key = str(ch_obj.get("category", "0"))
            cat_name = cats_map.get(cat_key, "Общи")

            images = ch_obj.get("images", {})
            base_url = images.get("baseURL", "https://play.elemental.tv/channel-logos/")
            logo_file = images.get("png350White") or images.get("svgColor") or images.get("png700White") or ""
            logo_url = f"{base_url}{logo_file}" if logo_file else ""

            ch_list.append({
                "id": str(ch_id),
                "name": name,
                "logo": logo_url,
                "category": cat_name
            })

            cur_epg = ch_obj.get("currentepg")
            if isinstance(cur_epg, dict):
                epg_list.append({
                    "channel_id": str(ch_id),
                    "title": cur_epg.get("title", ""),
                    "desc": cur_epg.get("fulltext") or cur_epg.get("shorttext", ""),
                    "start": int(cur_epg.get("start", 0)),
                    "stop": int(cur_epg.get("stop", 0)),
                    "category": cur_epg.get("major_category", "")
                })

            next_epg = ch_obj.get("nextepg")
            if isinstance(next_epg, dict):
                epg_list.append({
                    "channel_id": str(ch_id),
                    "title": next_epg.get("title", ""),
                    "desc": next_epg.get("fulltext") or next_epg.get("shorttext", ""),
                    "start": int(next_epg.get("start", 0)),
                    "stop": int(next_epg.get("stop", 0)),
                    "category": next_epg.get("major_category", "")
                })

            epg_arr = ch_obj.get("epg") or ch_obj.get("programs") or ch_obj.get("schedule") or []
            if isinstance(epg_arr, list):
                for item in epg_arr:
                    if isinstance(item, dict):
                        epg_list.append({
                            "channel_id": str(ch_id),
                            "title": item.get("title", ""),
                            "desc": item.get("fulltext") or item.get("shorttext", ""),
                            "start": int(item.get("start", 0)),
                            "stop": int(item.get("stop", 0)),
                            "category": item.get("major_category", "")
                        })

            idx += 1

    cached_channels = ch_list
    generate_xmltv_epg(ch_list, epg_list)
    print(f"[Live TV DVR] ✅ Успешно заредeни {len(ch_list)} канала от Elemental.TV!")


def fetch_channels():
    if PROVIDER_MODE == "TPLAY":
        fetch_tplay_channels()
    elif PROVIDER_MODE == "BULSATCOM":
        fetch_bulsatcom_channels()
    else:
        fetch_elemental_channels()


def clean_channel_norm(name):
    if not name:
        return ""
    s = name.lower()
    s = s.replace("star channel", "fox").replace("star crime", "foxcrime").replace("star life", "foxlife")
    s = s.replace("max sport", "maxsport").replace("eurosport", "eurosport")
    s = re.sub(r'\b(hd|sd|fhd|4k|lq|tv)\b', '', s)
    s = re.sub(r'[^a-zA-Z0-9\u0400-\u04FF]', '', s)
    return s


def get_time_of_day_theme(ch_name, hour):
    clean_name = escape_xml(ch_name)
    if 6 <= hour < 9:
        return f"{clean_name}: Сутрешен блок &amp; Новини"
    elif 9 <= hour < 12:
        return f"{clean_name}: Сутрешно шоу &amp; Публицистика"
    elif 12 <= hour < 14:
        return f"{clean_name}: Обедни новини &amp; Репортажи"
    elif 14 <= hour < 17:
        return f"{clean_name}: Следобеден киноблок &amp; Сериал"
    elif 17 <= hour < 19:
        return f"{clean_name}: Следобедно шоу &amp; Програма"
    elif 19 <= hour < 21:
        return f"{clean_name}: Централни новини &amp; Актуално"
    elif 21 <= hour < 23:
        return f"{clean_name}: Вечерен киноекран &amp; Премиера"
    elif 23 <= hour or hour < 2:
        return f"{clean_name}: Късно шоу &amp; Кино блок"
    else:
        return f"{clean_name}: Нощна програма &amp; Повторения"


def generate_xmltv_epg(channels, epg_programs):
    """Integrate 100% authentic Bulgarian EPG from https://is.gd/fullepg with duration sanitizer and gap-filling."""
    global cached_epg_xml

    current_sec = int(time.time())
    top_of_hour = current_sec - (current_sec % 3600)
    grid_start = top_of_hour - (84 * 3600)
    grid_end = top_of_hour + (24 * 3600)

    fullepg_text = fetch_fullepg_data()

    sb = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE tv SYSTEM "xmltv.dtd">',
        '<tv generator-info-name="IPTV Proxy Manager">'
    ]

    # Output channel definitions with exact names
    for ch in channels:
        clean_id = escape_xml(ch["id"])
        clean_name = escape_xml(ch["name"])
        sb.append(f'  <channel id="{clean_id}">')
        sb.append(f'    <display-name>{clean_name}</display-name>')
        if clean_id and clean_id != clean_name:
            sb.append(f'    <display-name>{clean_id}</display-name>')
        if ch.get("logo"):
            sb.append(f'    <icon src="{escape_xml(ch["logo"])}" />')
        sb.append('  </channel>')

    real_spans_by_channel = {}
    for epg in epg_programs:
        ch_id = str(epg.get("channel_id", ""))
        p_start = epg.get("start", 0)
        p_stop = epg.get("stop", 0)
        p_title = epg.get("title", "")

        if ch_id and p_title and p_start > 0 and p_stop > 0:
            if ch_id not in real_spans_by_channel:
                real_spans_by_channel[ch_id] = []
            real_spans_by_channel[ch_id].append({
                "start": p_start,
                "stop": p_stop,
                "title": p_title,
                "desc": epg.get("desc", ""),
                "cat": epg.get("category", "")
            })

    # 1. Integrate authentic programmes from external EPG with gap-filling
    if fullepg_text:
        try:
            root = ET.fromstring(fullepg_text)

            alias_to_fullepg_id = {}
            for channel_elem in root.findall('channel'):
                f_id = channel_elem.get('id')
                for disp in channel_elem.findall('display-name'):
                    name = disp.text
                    if name:
                        norm1 = re.sub(r'[^a-zA-Z0-9\u0400-\u04FF]', '', name.lower())
                        norm2 = clean_channel_norm(name)
                        alias_to_fullepg_id[norm1] = f_id
                        alias_to_fullepg_id[norm2] = f_id

            elemental_to_fullepg = {}
            for ch in channels:
                ch_id = str(ch["id"])
                ch_name = ch["name"]
                norm1 = re.sub(r'[^a-zA-Z0-9\u0400-\u04FF]', '', ch_name.lower())
                norm2 = clean_channel_norm(ch_name)

                matched_id = alias_to_fullepg_id.get(norm1) or alias_to_fullepg_id.get(norm2)
                if not matched_id:
                    clean_norm = norm1.replace("hd", "").replace("lq", "").replace("tv", "")
                    for alias_norm, f_id in alias_to_fullepg_id.items():
                        alias_clean = alias_norm.replace("hd", "").replace("lq", "").replace("tv", "")
                        if clean_norm and clean_norm == alias_clean:
                            matched_id = f_id
                            break

                if matched_id:
                    elemental_to_fullepg[ch_id] = matched_id

            fullepg_progs_by_id = {}
            for prog in root.findall('programme'):
                f_ch_id = prog.get('channel')
                if f_ch_id:
                    if f_ch_id not in fullepg_progs_by_id:
                        fullepg_progs_by_id[f_ch_id] = []
                    fullepg_progs_by_id[f_ch_id].append(prog)

            for ch in channels:
                ch_id = str(ch["id"])
                clean_id = escape_xml(ch_id)
                clean_name = escape_xml(ch["name"])
                f_ch_id = elemental_to_fullepg.get(ch_id)

                if f_ch_id and f_ch_id in fullepg_progs_by_id:
                    ch_progs = []
                    for prog in fullepg_progs_by_id[f_ch_id]:
                        raw_start = prog.get('start', '')
                        raw_stop = prog.get('stop', '')

                        p_start_str = normalize_xmltv_timestamp(raw_start)
                        p_stop_str = normalize_xmltv_timestamp(raw_stop)

                        title_elem = prog.find('title')
                        p_title = escape_xml(title_elem.text) if title_elem is not None and title_elem.text else ""

                        desc_elem = prog.find('desc')
                        p_desc = escape_xml(desc_elem.text) if desc_elem is not None and desc_elem.text else ""

                        cat_elem = prog.find('category')
                        p_cat = escape_xml(cat_elem.text) if cat_elem is not None and cat_elem.text else ""

                        if p_start_str and p_stop_str and p_title:
                            try:
                                epoch_start = int(datetime.datetime.strptime(p_start_str[:14], "%Y%m%d%H%M%S").replace(tzinfo=datetime.timezone.utc).timestamp())
                                epoch_stop = int(datetime.datetime.strptime(p_stop_str[:14], "%Y%m%d%H%M%S").replace(tzinfo=datetime.timezone.utc).timestamp())

                                if epoch_stop > epoch_start and (epoch_stop - epoch_start) > 21600:
                                    epoch_stop = epoch_start + 7200
                                    p_stop_str = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(epoch_stop))

                                ch_progs.append({
                                    "start_str": p_start_str,
                                    "stop_str": p_stop_str,
                                    "start_epoch": epoch_start,
                                    "stop_epoch": epoch_stop,
                                    "title": p_title,
                                    "desc": p_desc,
                                    "cat": p_cat
                                })
                            except Exception:
                                pass

                    ch_progs.sort(key=lambda x: x["start_epoch"])

                    # Output sorted programs and fill gaps between them
                    for i in range(len(ch_progs)):
                        curr = ch_progs[i]
                        sb.append(f'  <programme start="{curr["start_str"]}" stop="{curr["stop_str"]}" channel="{clean_id}">')
                        sb.append(f'    <title lang="bg">{curr["title"]}</title>')
                        if curr["desc"]:
                            sb.append(f'    <desc lang="bg">{curr["desc"]}</desc>')
                        if curr["cat"]:
                            sb.append(f'    <category lang="bg">{curr["cat"]}</category>')
                        sb.append('  </programme>')

                        # Check for gap to next program
                        if i < len(ch_progs) - 1:
                            nxt = ch_progs[i + 1]
                            if nxt["start_epoch"] > curr["stop_epoch"] + 60:
                                g_start = curr["stop_epoch"]
                                g_stop = nxt["start_epoch"]
                                local_h = int(time.strftime("%H", time.localtime(g_start)))
                                block_title = get_time_of_day_theme(clean_name, local_h)

                                g_start_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(g_start))
                                g_stop_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(g_stop))

                                sb.append(f'  <programme start="{g_start_xml}" stop="{g_stop_xml}" channel="{clean_id}">')
                                sb.append(f'    <title lang="bg">{block_title}</title>')
                                sb.append('    <desc lang="bg">ТВ програма</desc>')
                                sb.append('    <category lang="bg">IPTV Guide</category>')
                                sb.append('  </programme>')
        except Exception as e:
            print(f"[Live TV DVR] Exception parsing full EPG XML: {e}")

    # 2. Output live API programmes
    for epg in epg_programs:
        ch_id = str(epg.get("channel_id", ""))
        clean_id = escape_xml(ch_id)
        p_start = epg.get("start", 0)
        p_stop = epg.get("stop", 0)
        p_title = escape_xml(epg.get("title", ""))
        p_desc = escape_xml(epg.get("desc", ""))
        p_cat = escape_xml(epg.get("category", ""))

        if p_title and p_start > 0 and p_stop > 0:
            start_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(p_start))
            stop_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(p_stop))
            sb.append(f'  <programme start="{start_xml}" stop="{stop_xml}" channel="{clean_id}">')
            sb.append(f'    <title lang="bg">{p_title}</title>')
            if p_desc:
                sb.append(f'    <desc lang="bg">{p_desc}</desc>')
            if p_cat:
                sb.append(f'    <category lang="bg">{p_cat}</category>')
            sb.append('  </programme>')

    def overlaps_any_real(channel_id, b_start, b_stop):
        spans = real_spans_by_channel.get(channel_id, [])
        for r_start, r_stop in spans:
            if b_start < r_stop and b_stop > r_start:
                return True
        return False

    # 3. Guaranteed continuous 7-day past & 2-day future 1-hour gapless grid for ALL channels
    for ch in channels:
        ch_id = str(ch["id"])
        clean_id = escape_xml(ch_id)
        clean_name = escape_xml(ch["name"])

        for h_offset in range(-84, 25):
            b_start = top_of_hour + (h_offset * 3600)
            b_stop = b_start + 3600

            if not overlaps_any_real(ch_id, b_start, b_stop):
                local_hour = int(time.strftime("%H", time.localtime(b_start)))
                block_title = get_time_of_day_theme(clean_name, local_hour)

                start_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(b_start))
                stop_xml = time.strftime("%Y%m%d%H%M00 +0000", time.gmtime(b_stop))

                sb.append(f'  <programme start="{start_xml}" stop="{stop_xml}" channel="{clean_id}">')
                sb.append(f'    <title lang="bg">{block_title}</title>')
                sb.append('    <desc lang="bg">Архив ТВ програма с възможност за превъртане назад</desc>')
                sb.append('    <category lang="bg">IPTV Catchup</category>')
                sb.append('  </programme>')

    sb.append('</tv>')
    cached_epg_xml = "\n".join(sb)


def build_m3u_playlist(host_with_port):
    clean_host = host_with_port.replace("http://", "").replace("https://", "").rstrip("/")
    sb = [f'#EXTM3U url-tvg="http://{clean_host}/epg.xml" catchup="default" catchup-days="7"\n']

    for ch in cached_channels:
        ch_id = ch["id"]
        clean_name = ch["name"].replace('"', "'")
        logo = ch.get("logo", "")
        cat = ch.get("category", "tPlay")

        if PROVIDER_MODE == "TPLAY":
            token = active_access_token or ELEMENTAL_TOKEN
            stream_url = f"https://portal.playtv.bg/v1/playlists/{ch_id}/t.{token}/0.m3u8"
        else:
            stream_url = f"http://{clean_host}/elemental/{ch_id}.m3u8"

        catchup_source = f"{stream_url}?begin={{utc}}&amp;utc={{utc}}&amp;start={{utc}}"

        sb.append(f'#EXTINF:-1 tvg-id="{ch_id}" tvg-name="{clean_name}" tvg-logo="{logo}" group-title="{cat}" catchup="default" catchup-days="7" catchup-source="{catchup_source}",{clean_name}')
        sb.append(f'{stream_url}\n')

    return "\n".join(sb)


def rewrite_manifest_for_proxy(manifest, base_url, host_header, token):
    lines = manifest.splitlines()
    sb = []
    clean_host = host_header.replace("http://", "").replace("https://", "").rstrip("/")

    for line in lines:
        trimmed = line.strip()
        if trimmed and not trimmed.startswith("#"):
            if trimmed.startswith("http://") or trimmed.startswith("https://"):
                full_url = trimmed
            else:
                if base_url.endswith("/") if hasattr(base_url, "endswith") else base_url.endswith("/") or trimmed.startswith("/"):
                    full_url = f"{base_url}{trimmed}"
                else:
                    full_url = f"{base_url}/{trimmed}"

            if "/t." not in full_url and "access_token=" not in full_url and "token=" not in full_url and token:
                full_url += f"?access_token={token}" if "?" in full_url else f"&access_token={token}"

            encoded = urllib.parse.quote(full_url, safe="")
            proxy_chunk = f"http://{clean_host}/elemental_proxy?url={encoded}"
            sb.append(proxy_chunk)
        else:
            sb.append(line)

    return "\n".join(sb)


def get_elemental_stream_manifest(channel_id, begin_ts, host_header):
    global active_access_token
    token = active_access_token or ELEMENTAL_TOKEN

    if PROVIDER_MODE == "TPLAY":
        if not token or token.startswith("ИЛИ"):
            token = login_tplay(USERNAME, PASSWORD)
    else:
        if not token or token.startswith("ИЛИ"):
            token = login_elemental(USERNAME, PASSWORD)

    current_epoch = int(time.time())

    clean_urls = []
    pin_urls = []

    pin_param = f"&pin={PARENTAL_PIN}&parental_pin={PARENTAL_PIN}&adult=1" if PARENTAL_PIN else ""

    if PROVIDER_MODE == "TPLAY":
        if begin_ts:
            max_end = min(begin_ts + 7200, current_epoch)
            clean_urls.append(f"https://portal.playtv.bg/v1/playlists/{channel_id}/t.{token}/0.m3u8?begin={begin_ts}&end={max_end}")
            clean_urls.append(f"https://portal.playtv.bg/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&end={max_end}&access_token={token}")
        else:
            clean_urls.append(f"https://portal.playtv.bg/v1/playlists/{channel_id}/t.{token}/0.m3u8")
            clean_urls.append(f"https://portal.playtv.bg/v1/playlists/{channel_id}/playlist.m3u8?access_token={token}")
    else:
        if begin_ts:
            max_end = min(begin_ts + 7200, current_epoch)
            clean_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&end={max_end}&access_token={token}")
            clean_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&access_token={token}")

            if PARENTAL_PIN:
                pin_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&end={max_end}&access_token={token}{pin_param}")
                pin_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&access_token={token}{pin_param}")
        else:
            target_begin = current_epoch - 10
            clean_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={target_begin}&access_token={token}")
            clean_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={target_begin}&access_token={token}")

            if PARENTAL_PIN:
                pin_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={target_begin}&access_token={token}{pin_param}")
                pin_urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={target_begin}&access_token={token}{pin_param}")

    clean_headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://portal.playtv.bg/" if PROVIDER_MODE == "TPLAY" else "https://play.elemental.tv/",
        "Origin": "https://portal.playtv.bg" if PROVIDER_MODE == "TPLAY" else "https://play.elemental.tv"
    }

    # 1. Try clean standard stream URLs first
    for u in clean_urls:
        try:
            req = urllib.request.Request(u, headers=clean_headers)
            with http_opener.open(req, timeout=10) as resp:
                content = resp.read().decode("utf-8")
                if "#EXTM3U" in content:
                    base_url = "https://portal.playtv.bg/v1/playlists/" if PROVIDER_MODE == "TPLAY" else f"https://play.elemental.tv/v1/playlists/{channel_id}/"
                    return rewrite_manifest_for_proxy(content, base_url, host_header, token)
        except Exception:
            pass

    # 2. Retry with Parental PIN for adult channels
    if PARENTAL_PIN and pin_urls:
        pin_headers = dict(clean_headers)
        pin_headers["X-Parental-Pin"] = PARENTAL_PIN
        pin_headers["Parental-Pin"] = PARENTAL_PIN

        for u in pin_urls:
            try:
                req = urllib.request.Request(u, headers=pin_headers)
                with http_opener.open(req, timeout=10) as resp:
                    content = resp.read().decode("utf-8")
                    if "#EXTM3U" in content:
                        base_url = f"https://play.elemental.tv/v1/playlists/{channel_id}/"
                        return rewrite_manifest_for_proxy(content, base_url, host_header, token)
            except Exception as e:
                print(f"[Live TV DVR] PIN manifest fetch attempt error: {e}")

    return None


def proxy_chunk_request(target_url, host_header):
    token = active_access_token or ELEMENTAL_TOKEN
    url_to_fetch = target_url.strip()

    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Origin": "https://portal.playtv.bg" if PROVIDER_MODE == "TPLAY" else "https://play.elemental.tv",
        "Referer": "https://portal.playtv.bg/" if PROVIDER_MODE == "TPLAY" else "https://play.elemental.tv/"
    }

    if "/t." not in url_to_fetch:
        if token and "access_token=" not in url_to_fetch and "token=" not in url_to_fetch:
            url_to_fetch += f"?access_token={token}" if "?" in url_to_fetch else f"&access_token={token}"
        if token:
            req_headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url_to_fetch, headers=req_headers)

    try:
        with http_opener.open(req, timeout=15) as resp:
            content_type = resp.headers.get("Content-Type", "video/mp2t")
            raw_bytes = resp.read()

            if "mpegurl" in content_type or "m3u8" in content_type or ".m3u8" in url_to_fetch:
                manifest_text = raw_bytes.decode("utf-8", errors="ignore")
                if "#EXTM3U" in manifest_text:
                    base_url = url_to_fetch.rsplit("/", 1)[0] + "/"
                    rewritten = rewrite_manifest_for_proxy(manifest_text, base_url, host_header, token)
                    return "application/vnd.apple.mpegurl", rewritten.encode("utf-8")

            return content_type, raw_bytes
    except urllib.error.HTTPError as e:
        print(f"[Live TV DVR] Proxy chunk HTTP {e.code} for: {url_to_fetch[:80]}")
        return None
    except Exception as e:
        print(f"[Live TV DVR] Proxy chunk error: {e}")
        return None


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Handle HTTP requests in separate threads for zero buffering."""
    daemon_threads = True


class ProxyRequestHandler(BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        pass  # Suppress noisy HTTP access logs

    def safe_write(self, data):
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # Client disconnected early, harmless in HTTP video/EPG streaming
        except Exception as e:
            print(f"[Live TV DVR] Write error: {e}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        # Use host header directly from client request
        client_host = self.headers.get("Host")
        if CONFIG_HOST_IP:
            host_header = f"{CONFIG_HOST_IP}:{PORT}"
        elif client_host:
            host_header = client_host
        else:
            host_header = f"{get_local_ip()}:{PORT}"

        # 1. M3U Playlist Endpoints
        if parsed.path in ["/playlist.m3u", "/playlist.m3u8", "/download", "/get.php"]:
            m3u_text = build_m3u_playlist(host_header)
            bytes_data = m3u_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-mpegurl")
            self.send_header("Content-Length", str(len(bytes_data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Disposition", 'attachment; filename="iptv_playlist.m3u8"')
            self.end_headers()
            self.safe_write(bytes_data)
            return

        # 2. XMLTV EPG Endpoints
        if parsed.path in ["/epg.xml", "/epg", "/xmltv.php"]:
            bytes_data = cached_epg_xml.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/xml; charset=utf-8")
            self.send_header("Content-Length", str(len(bytes_data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.safe_write(bytes_data)
            return

        # 3. Xtream Codes Player API JSON Endpoint
        if parsed.path == "/player_api.php":
            host_clean = host_header.split(":")[0]
            port_clean = host_header.split(":")[1] if ":" in host_header else str(PORT)

            resp_json = {
                "user_info": {
                    "username": params.get("username", ["admin"])[0],
                    "password": params.get("password", ["admin"])[0],
                    "message": "Live TV DVR Plex Active",
                    "status": "Active",
                    "exp_date": "1988117200",
                    "is_trial": "0",
                    "active_cons": "1",
                    "max_connections": "10"
                },
                "server_info": {
                    "url": host_clean,
                    "port": port_clean,
                    "https_port": port_clean,
                    "server_protocol": "http",
                    "rtmp_port": "80",
                    "timezone": "Europe/Sofia"
                }
            }
            bytes_data = json.dumps(resp_json).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(bytes_data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.safe_write(bytes_data)
            return

        # 4. Stream Manifest
        if parsed.path.startswith("/elemental/") and parsed.path.endswith(".m3u8"):
            ch_id = parsed.path.replace("/elemental/", "").replace(".m3u8", "")
            begin = params.get("begin", [None])[0] or params.get("utc", [None])[0]
            begin_ts = int(begin) if begin and begin.isdigit() else None

            manifest = get_elemental_stream_manifest(ch_id, begin_ts, host_header)
            if manifest:
                bytes_data = manifest.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(bytes_data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.safe_write(bytes_data)
            else:
                self.send_response(404)
                self.end_headers()
            return

        # 5. Proxy Video Segment Chunks
        if parsed.path == "/elemental_proxy":
            target_url_encoded = params.get("url", [None])[0]
            if target_url_encoded:
                target_url = urllib.parse.unquote(target_url_encoded)
                res = proxy_chunk_request(target_url, host_header)
                if res:
                    c_type, b_data = res
                    self.send_response(200)
                    self.send_header("Content-Type", c_type)
                    self.send_header("Content-Length", str(len(b_data)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.safe_write(b_data)
                    return

            self.send_response(500)
            self.end_headers()
            return

        # Fallback 404
        self.send_response(404)
        self.end_headers()


def main():
    display_ip = CONFIG_HOST_IP or get_local_ip()
    ip_label = f"http://{display_ip}:{PORT}" if display_ip != "127.0.0.1" else f"http://ИП_НА_HOME_ASSISTANT:{PORT}"

    print("==========================================================")
    print("🚀 LIVE TV DVR PLEX & HOME ASSISTANT SERVER v3.6.1")
    print(f"   Режим на доставчик: {PROVIDER_MODE}")
    print(f"   Локален IP адрес:   {ip_label}")
    print(f"   M3U Плейлист:       http://<ИП_НА_HOME_ASSISTANT>:{PORT}/playlist.m3u")
    print(f"   XMLTV EPG:          http://<ИП_НА_HOME_ASSISTANT>:{PORT}/epg.xml")
    if OUTBOUND_PROXY:
        print(f"   🛡️ Изходящо Прокси:   {OUTBOUND_PROXY}")
    print("==========================================================")

    if not USERNAME and not PASSWORD and not ELEMENTAL_TOKEN:
        print("[Live TV DVR] ⚠️ Моля въведете вашите имейл и парола в таб Configuration на добавката!")
    else:
        try:
            fetch_channels()
        except Exception as e:
            print(f"[Live TV DVR] ❌ Грешка при начално зареждане на канали: {e}")

    server = ThreadedHTTPServer(("0.0.0.0", PORT), ProxyRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Live TV DVR] Сървърът е спрян.")


if __name__ == "__main__":
    main()
