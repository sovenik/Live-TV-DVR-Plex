#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live TV DVR Plex & Home Assistant Add-on Server
Supports Elemental.TV and Bulsatcom with M3U, XMLTV EPG, 7-day Catchup, and Xtream Codes API.
"""

import os
import sys
import time
import json
import socket
import urllib.request
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

# Load Home Assistant Add-on options from /data/options.json
OPTIONS_FILE = "/data/options.json"
options = {
    "provider_mode": "ELEMENTAL",
    "username": "",
    "password": "",
    "elemental_token": "",
    "host_ip": "",
    "server_port": 8080
}

if os.path.exists(OPTIONS_FILE):
    try:
        with open(OPTIONS_FILE, "r", encoding="utf-8") as f:
            options.update(json.load(f))
    except Exception as e:
        print(f"[Live TV DVR] Warning reading options.json: {e}")

PROVIDER_MODE = options.get("provider_mode", "ELEMENTAL").upper()
USERNAME = options.get("username", "").strip()
PASSWORD = options.get("password", "").strip()
ELEMENTAL_TOKEN = options.get("elemental_token", "").strip()
CONFIG_HOST_IP = options.get("host_ip", "").strip()
PORT = int(options.get("server_port", 8080))

active_access_token = ""
cached_channels = []
cached_epg_xml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><tv></tv>"
cached_playlist_m3u = "#EXTM3U\n"


def sanitize_header(val):
    if not val:
        return ""
    return str(val).replace("\r", "").replace("\n", "").strip()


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
            with urllib.request.urlopen(req, timeout=3) as resp:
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

    return "127.0.0.1"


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
        with urllib.request.urlopen(req, timeout=15) as resp:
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
            msg = err_json.get("message") or err_json.get("error_info", {}).get("description") or "Невалидни данни за вход"
            raise ValueError(f"Elemental.TV: {msg}")
        except Exception:
            if e.code == 400:
                raise ValueError("Грешен имейл или парола за Elemental.TV! Моля проверете данните си в таб Configuration.")
            raise ValueError(f"Грешка при вход в Elemental.TV (код: {e.code})")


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
        with urllib.request.urlopen(c_req, timeout=15) as c_resp:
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
            logo_file = images.get("png350White") or images.get("png700White") or images.get("svgColor") or ""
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
            idx += 1

    ch_ids = [ch["id"] for ch in ch_list]
    print(f"[Live TV DVR] Зареждане на EPG програма за {len(ch_ids)} канала...")
    seen_events = set()
    for prog in epg_list:
        seen_events.add((prog["channel_id"], prog["start"]))

    try:
        # Fetch real EPG across 5 days: -2 (2 days ago), -1 (yesterday), 0 (today), 1 (tomorrow), 2 (day after tomorrow)
        for offset in [-2, -1, 0, 1, 2]:
            items = [{"id": cid, "offset": offset, "utcOffset": 0} for cid in ch_ids]
            e_req = urllib.request.Request(
                "https://play.elemental.tv/v1/epgs/day",
                data=json.dumps({"channels": items}).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": "okhttp/3.12.1",
                    "Content-Type": "application/json"
                }
            )
            with urllib.request.urlopen(e_req, timeout=15) as e_resp:
                e_data = json.loads(e_resp.read().decode("utf-8")).get("data", [])
                for prog in e_data:
                    cid = prog.get("chanId") or prog.get("chan_id")
                    st = prog.get("start")
                    sp = prog.get("stop")
                    tit = prog.get("title")
                    if cid and st and sp and tit:
                        key = (str(cid), int(st))
                        if key not in seen_events:
                            seen_events.add(key)
                            epg_list.append({
                                "channel_id": str(cid),
                                "title": tit,
                                "desc": prog.get("fulltext") or prog.get("shorttext") or prog.get("subtitle") or "",
                                "start": int(st),
                                "stop": int(sp),
                                "category": prog.get("major_category") or ""
                            })
    except Exception as e:
        print(f"[Live TV DVR] EPG /epgs/day fetch error: {e}")

    cached_channels = ch_list
    generate_xmltv_epg(ch_list, epg_list)
    print(f"[Live TV DVR] ✅ Успешно заредeни {len(ch_list)} канала и {len(epg_list)} EPG предавания от Elemental.TV!")


def xml_escape(text):
    if not text:
        return ""
    return (str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&apos;"))


def generate_xmltv_epg(channels, epg_programs):
    global cached_epg_xml
    sb = ['<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="Live TV DVR Plex Server">']

    for ch in channels:
        ch_id = xml_escape(ch["id"])
        ch_name = xml_escape(ch["name"])
        sb.append(f'  <channel id="elemental.{ch_id}">')
        sb.append(f'    <display-name>{ch_name}</display-name>')
        if ch.get("logo"):
            sb.append(f'    <icon src="{xml_escape(ch["logo"])}" />')
        sb.append('  </channel>')

    # Sort all real EPG programs by start time
    epg_programs_sorted = sorted(epg_programs, key=lambda x: x.get("start", 0))

    # Add all real EPG programs with standard UTC format
    for prog in epg_programs_sorted:
        ch_id = xml_escape(prog.get("channel_id", ""))
        title = xml_escape(prog.get("title") or "Телевизионна програма")
        desc = xml_escape(prog.get("desc") or "")
        start_ts = prog.get("start", 0)
        stop_ts = prog.get("stop", 0)
        cat = xml_escape(prog.get("category") or "")

        if start_ts and stop_ts and stop_ts > start_ts:
            t_start = time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(start_ts))
            t_stop = time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(stop_ts))
            sb.append(f'  <programme start="{t_start}" stop="{t_stop}" channel="elemental.{ch_id}">')
            sb.append(f'    <title lang="bg">{title}</title>')
            if desc:
                sb.append(f'    <desc lang="bg">{desc}</desc>')
            if cat:
                sb.append(f'    <category lang="bg">{cat}</category>')
            sb.append('  </programme>')

    sb.append('</tv>')
    cached_epg_xml = "\n".join(sb)


def build_m3u_playlist(host_with_port):
    clean_host = host_with_port.replace("http://", "").replace("https://", "").rstrip("/")
    sb = [f'#EXTM3U url-tvg="http://{clean_host}/epg.xml" catchup="default" catchup-days="7"']

    for idx, ch in enumerate(cached_channels, start=1):
        ch_id = ch["id"]
        clean_name = ch["name"].replace('"', "'")
        logo = ch.get("logo", "")
        cat = ch.get("category", "Общи")

        stream_url = f"http://{clean_host}/elemental/{ch_id}.m3u8"
        catchup_source = f"{stream_url}?begin={{utc}}&utc={{utc}}&start={{utc}}"

        sb.append(f'#EXTINF:-1 tvg-id="elemental.{ch_id}" tvg-name="{clean_name}" tvg-chno="{idx}" tvg-logo="{logo}" group-title="{cat}" catchup="default" catchup-days="7" catchup-source="{catchup_source}",{clean_name}')
        sb.append(stream_url)

    return "\n".join(sb)


def rewrite_manifest_content(manifest_text, base_url, host_header, token):
    clean_host = host_header.replace("http://", "").replace("https://", "").rstrip("/")
    lines = manifest_text.splitlines()
    rewritten = []
    for line in lines:
        line_str = line.strip()
        if line_str and not line_str.startswith("#"):
            full_url = line_str if line_str.startswith("http") else f"{base_url}{line_str}"
            if "access_token=" not in full_url and token:
                delimiter = "&" if "?" in full_url else "?"
                full_url += f"{delimiter}access_token={token}"
            encoded = urllib.parse.quote(full_url, safe="")
            proxy_chunk = f"http://{clean_host}/elemental_proxy?url={encoded}"
            rewritten.append(proxy_chunk)
        else:
            rewritten.append(line)
    return "\n".join(rewritten)


def get_elemental_stream_manifest(channel_id, begin_ts, host_header):
    global active_access_token
    token = active_access_token or ELEMENTAL_TOKEN
    if not token or token.startswith("ИЛИ"):
        token = login_elemental(USERNAME, PASSWORD)

    current_epoch = int(time.time())

    urls = []
    if begin_ts:
        max_end = min(begin_ts + 7200, current_epoch)
        urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&end={max_end}&access_token={token}")
        urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={begin_ts}&access_token={token}")
    else:
        target_begin = current_epoch - 60
        urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?begin={target_begin}&access_token={token}")
        urls.append(f"https://play.elemental.tv/v1/playlists/{channel_id}/playlist.m3u8?access_token={token}")

    for u in urls:
        try:
            req = urllib.request.Request(
                u,
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "Referer": "https://play.elemental.tv/",
                    "Origin": "https://play.elemental.tv"
                }
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                content = resp.read().decode("utf-8")
                if "#EXTM3U" in content:
                    base_url = f"https://play.elemental.tv/v1/playlists/{channel_id}/"
                    return rewrite_manifest_content(content, base_url, host_header, token)
        except Exception as e:
            print(f"[Live TV DVR] Manifest fetch attempt error: {e}")

    return None


def proxy_chunk_request(target_url, host_header):
    token = active_access_token or ELEMENTAL_TOKEN
    url_to_fetch = target_url
    if "access_token=" not in url_to_fetch and token:
        delimiter = "&" if "?" in url_to_fetch else "?"
        url_to_fetch += f"{delimiter}access_token={token}"

    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Origin": "https://play.elemental.tv",
        "Referer": "https://play.elemental.tv/"
    }

    req = urllib.request.Request(url_to_fetch, headers=req_headers)

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            content_type = resp.headers.get("Content-Type", "video/mp2t")
            bytes_data = resp.read()

            # If this is a child M3U8 playlist, rewrite its TS chunks so Plex / TiviMate can stream them through our proxy
            if "mpegurl" in content_type or ".m3u8" in url_to_fetch:
                manifest_text = bytes_data.decode("utf-8", errors="ignore")
                if "#EXTM3U" in manifest_text:
                    base_url = url_to_fetch.split("?")[0].rsplit("/", 1)[0] + "/"
                    rewritten = rewrite_manifest_content(manifest_text, base_url, host_header, token)
                    return "application/vnd.apple.mpegurl", rewritten.encode("utf-8")

            return content_type, bytes_data
    except urllib.error.HTTPError as e:
        print(f"[Live TV DVR] Proxy chunk HTTP {e.code} for: {url_to_fetch}")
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
            self.wfile.write(bytes_data)
            return

        # 2. XMLTV EPG Endpoints
        if parsed.path in ["/epg.xml", "/epg", "/xmltv.php"]:
            bytes_data = cached_epg_xml.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/xml; charset=utf-8")
            self.send_header("Content-Length", str(len(bytes_data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(bytes_data)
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
            self.wfile.write(bytes_data)
            return

        # 4. Elemental Channel Stream Manifest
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
                self.wfile.write(bytes_data)
            else:
                self.send_response(404)
                self.end_headers()
            return

        # 5. Elemental Proxy Video Segment Chunks
        if parsed.path == "/elemental_proxy":
            target_url = None
            if "url=" in parsed.query:
                raw_url_part = parsed.query.split("url=", 1)[1]
                target_url = urllib.parse.unquote(raw_url_part)
            else:
                target_url_encoded = params.get("url", [None])[0]
                if target_url_encoded:
                    target_url = urllib.parse.unquote(target_url_encoded)

            if target_url:
                res = proxy_chunk_request(target_url, host_header)
                if res:
                    c_type, b_data = res
                    self.send_response(200)
                    self.send_header("Content-Type", c_type)
                    self.send_header("Content-Length", str(len(b_data)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(b_data)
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
    print("🚀 LIVE TV DVR PLEX & HOME ASSISTANT SERVER v1.1.1")
    print(f"   Локален IP адрес: {ip_label}")
    print(f"   M3U Плейлист:     http://<ИП_НА_HOME_ASSISTANT>:{PORT}/playlist.m3u")
    print(f"   XMLTV EPG:        http://<ИП_НА_HOME_ASSISTANT>:{PORT}/epg.xml")
    print("==========================================================")

    if not USERNAME and not PASSWORD and not ELEMENTAL_TOKEN:
        print("[Live TV DVR] ⚠️ Моля въведете вашите Elemental.TV имейл и парола в таб Configuration на добавката!")
    else:
        try:
            fetch_elemental_channels()
        except Exception as e:
            print(f"[Live TV DVR] ❌ Грешка при начално зареждане на канали: {e}")

    server = ThreadedHTTPServer(("0.0.0.0", PORT), ProxyRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Live TV DVR] Сървърът е спрян.")


if __name__ == "__main__":
    main()
