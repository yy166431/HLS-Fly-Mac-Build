# -*- coding: utf-8 -*-
"""
HLS-Fly_play v2.0.0 — macOS 精简版（自用）

依赖：
    pip3 install requests rsa pycryptodome urllib3
播放器（任选其一，按优先级）：
    brew install mpv        # 推荐，命令行最灵活
    或 IINA.app / VLC.app   # 自动探测

运行：
    python3 HLS-Fly_play_mac.py

与 Windows 版差异：
  - 删除：反调试、单实例 Mutex、自动更新、系统托盘
  - 替换：PotPlayer → mpv/IINA/VLC；winreg → IOPlatformUUID
  - 配置：默认放 ~/Library/Application Support/HLS-Fly_play/settings.json
"""
import base64
import html
import hashlib
import hmac as _hmac
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from requests.adapters import HTTPAdapter
import rsa
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

APP_VERSION = "2.0.0-mac"
SETTINGS_FILE = "settings.json"

# ====== 服务端地址（XOR 加密，与 Windows 版完全一致） ======
_XOR_KEY = b'hls_fly_v2_2026!'
_LIC_BASE_ENC = "ABgHL1xDVm5DC3EFBRwHFUZdSmxcWUlvRg=="   # http://159.75.14.193:5000
_LIC_APPID_ENC = "AxkdNhMzHzAERT5AVFdE"                   # kuniu_forwarder
_API_BASE_ENC = "ABgHL1xDVm5DC3EFBRwHFUZdSmxcVElnTg=="    # http://159.75.14.193:8088

_RESP_SIGN_KEY = b"uW4jriWiCNZ8AAUy7OZr0XuCrP7PguoEuP-IUa6o19s"


def _xor_decode(enc: str) -> str:
    if not enc or not enc.strip():
        return ""
    try:
        d = base64.b64decode(enc)
        o = bytearray(len(d))
        for i in range(len(d)):
            o[i] = d[i] ^ _XOR_KEY[i % len(_XOR_KEY)]
        return bytes(o).decode("utf-8")
    except Exception:
        return ""


def _dec_or_raise(name: str, s: str) -> str:
    if not s or not s.strip():
        raise ValueError(f"{name} 为空")
    result = _xor_decode(s)
    if not result:
        raise ValueError(f"{name} 解密失败")
    return result


def _su_deobf(obf: str, seed: str) -> str:
    if not obf:
        return ""
    try:
        raw = base64.b64decode(obf.encode())
        seed = (seed or "fallback_seed_key")[:64]
        k = (seed * (len(raw) // len(seed) + 1)).encode()[:len(raw)]
        return bytes(a ^ b for a, b in zip(raw, k)).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _verify_response_sig(data: dict) -> bool:
    if not isinstance(data, dict):
        return False
    sig = data.get("sig", "")
    if not sig:
        return False
    payload_data = {k: v for k, v in data.items() if k != "sig"}
    payload = json.dumps(payload_data, separators=(',', ':'),
                         sort_keys=True, ensure_ascii=False)
    expected = _hmac.new(
        _RESP_SIGN_KEY, payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]
    return _hmac.compare_digest(sig, expected)


class _LicState:
    def __init__(self):
        self._salt = os.urandom(16)
        self._state = self._encode(False)

    def _encode(self, val: bool) -> bytes:
        raw = (b'\x01' if val else b'\x00') + self._salt + os.urandom(8)
        return hashlib.sha256(raw).digest() + raw

    def _decode(self) -> bool:
        if len(self._state) < 57:
            return False
        raw = self._state[32:]
        if hashlib.sha256(raw).digest() != self._state[:32]:
            return False
        return raw[0:1] == b'\x01'

    def set(self, val: bool):
        self._salt = os.urandom(16)
        self._state = self._encode(val)

    def get(self) -> bool:
        return self._decode()

    def is_tampered(self) -> bool:
        raw = self._state[32:]
        return hashlib.sha256(raw).digest() != self._state[:32]


# ====== EXE 完整性校验（macOS 下始终返回空，服务端可不校验此字段） ======
def get_exe_integrity() -> str:
    return ""


# ====== 机器码（macOS 用 IOPlatformUUID） ======
def get_machine_id() -> str:
    raw = ""
    try:
        out = subprocess.check_output(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            stderr=subprocess.DEVNULL, timeout=3
        ).decode("utf-8", errors="ignore")
        m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
        if m:
            raw = m.group(1)
    except Exception:
        pass
    if not raw:
        import uuid
        raw = f"{uuid.getnode()}|{socket.gethostname()}|{os.environ.get('USER', '')}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


# ====== 动态 TTL 适配器 ======
class SourceAddressAdapter(HTTPAdapter):
    def __init__(self, source_address=None, ttl=64, **kwargs):
        self._source_address = (source_address, 0) if source_address else None
        self._ttl = ttl
        super().__init__(**kwargs)

    def init_poolmanager(self, num_pools, maxsize, block=False, **kwargs):
        from urllib3.connection import HTTPConnection
        kwargs['socket_options'] = HTTPConnection.default_socket_options + [
            (socket.IPPROTO_IP, socket.IP_TTL, self._ttl),
        ]
        if self._source_address:
            kwargs['source_address'] = self._source_address
        import urllib3 as _u3
        self.poolmanager = _u3.PoolManager(
            num_pools=num_pools, maxsize=maxsize, block=block, **kwargs
        )


# ====== 路径 ======
def _app_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _settings_path() -> str:
    # 优先脚本同目录（便携），不可写则回退 ~/Library/Application Support/HLS-Fly_play/
    primary = os.path.join(_app_dir(), SETTINGS_FILE)
    try:
        test = os.path.join(_app_dir(), ".write_test_tmp")
        with open(test, "w") as f:
            f.write("1")
        os.remove(test)
        return primary
    except Exception:
        pass
    fallback_dir = os.path.expanduser("~/Library/Application Support/HLS-Fly_play")
    try:
        os.makedirs(fallback_dir, exist_ok=True)
    except Exception:
        pass
    return os.path.join(fallback_dir, SETTINGS_FILE)


def load_settings() -> dict:
    p = _settings_path()
    try:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f) or {}
    except Exception:
        pass
    return {}


def save_settings(d: dict) -> bool:
    p = _settings_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


# ====== 播放器探测（mpv > IINA > VLC） ======
def find_player() -> tuple:
    """返回 (kind, cmd_or_path)。kind in {'mpv','iina','vlc',''}。"""
    mpv = shutil.which("mpv")
    if mpv:
        return ("mpv", mpv)
    iina_cli = "/Applications/IINA.app/Contents/MacOS/iina-cli"
    if os.path.exists(iina_cli):
        return ("iina", iina_cli)
    iina_bundle = "/Applications/IINA.app"
    if os.path.isdir(iina_bundle):
        return ("iina-open", iina_bundle)
    vlc_cli = "/Applications/VLC.app/Contents/MacOS/VLC"
    if os.path.exists(vlc_cli):
        return ("vlc", vlc_cli)
    vlc_bin = shutil.which("vlc")
    if vlc_bin:
        return ("vlc", vlc_bin)
    return ("", "")


# ====== 工具 ======
TEXTAREA_RE = re.compile(
    r"<textarea[^>]*\bid\s*=\s*['\"]content['\"][^>]*>(.*?)</textarea>",
    re.S | re.I
)


def mask_url(u: str) -> str:
    try:
        p = urllib.parse.urlparse(u)
        if not p.scheme or not p.netloc:
            return "URL?***"
        return f"{p.scheme}://{p.netloc}{p.path}?***"
    except Exception:
        return "URL?***"


def wait_local_ready(url: str, timeout_sec: float = 2.5) -> bool:
    s = requests.Session()
    s.trust_env = False
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        try:
            r = s.get(url, timeout=0.5, verify=False)
            if r.status_code in (200, 400, 404, 503):
                return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


# ====== 卡密验证客户端 ======
class LicenseClient:
    def __init__(self):
        self.base = _dec_or_raise("_LIC_BASE_ENC", _LIC_BASE_ENC).rstrip("/")
        self.app_id = _dec_or_raise("_LIC_APPID_ENC", _LIC_APPID_ENC)
        self.machine_id = get_machine_id()
        self.s = requests.Session()
        self.s.trust_env = False

        self.access_token = ""
        self.relay_config = {}
        self.stream_url = ""

    def _post(self, path, payload, timeout=8.0):
        r = self.s.post(self.base + path, json=payload, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def login(self, card_no, password, timeout=8.0):
        payload = {
            "account": card_no.strip(),
            "password": password.strip(),
            "machine_id": self.machine_id,
            "app_id": self.app_id,
        }
        try:
            data = self._post("/api/login", payload, timeout=timeout)
        except Exception as e:
            return False, f"连接验证服务器失败：{e}", {}
        code = int(data.get("code", -1))
        if code == 0:
            d = data.get("data") or {}
            if not _verify_response_sig(d):
                return False, "响应签名无效", {}
            seed = (self.machine_id + card_no.strip())[:48] or "default_seed_2024"
            if d.get("su"):
                self.stream_url = _su_deobf(d["su"], seed)
            self.access_token = d.get("at", "")
            rc_obf = d.get("rc", "")
            if rc_obf:
                rc_json = _su_deobf(rc_obf, seed + "_rc")
                try:
                    self.relay_config = json.loads(rc_json)
                except Exception:
                    self.relay_config = {}
            return True, "验证通过", d
        return False, (data.get("msg") or f"验证失败(code={code})"), data.get("data") or {}

    def ping(self, card_no, password, timeout=8.0):
        payload = {
            "card_no": card_no.strip(),
            "password": password.strip(),
            "machine_id": self.machine_id,
            "app_id": self.app_id,
            "integrity": get_exe_integrity(),
        }
        try:
            data = self._post("/api/ping", payload, timeout=timeout)
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return True, "SKIP", {}
            return False, f"心跳失败：{e}", {}
        except Exception as e:
            return False, f"心跳失败：{e}", {}

        code = int(data.get("code", -1))
        if code == 0:
            d = data.get("data") or {}
            if not _verify_response_sig(d):
                return False, "心跳响应签名无效", {}
            ts_min = time.strftime("%Y-%m-%d %H", time.localtime())
            seed2 = (self.machine_id + card_no.strip() + ts_min[:13])[:48]
            if d.get("su"):
                self.stream_url = _su_deobf(d["su"], seed2)
            if d.get("at"):
                self.access_token = d["at"]
            rc_obf2 = d.get("rc", "")
            if rc_obf2:
                rc_json2 = _su_deobf(rc_obf2, seed2 + "_rc")
                try:
                    self.relay_config = json.loads(rc_json2)
                except Exception:
                    pass
            return True, "OK", d
        return False, (data.get("msg") or f"心跳失败(code={code})"), data.get("data") or {}

    def report_ban(self, card_no, password, reason):
        try:
            self._post("/api/ban", {
                "account": card_no, "password": password,
                "machine_id": self.machine_id, "app_id": self.app_id,
                "reason": reason,
            }, timeout=5)
        except Exception:
            pass


# ====== 本地代理核心 ======
class ProxyCore:
    def __init__(self, log_fn, api_base: str):
        self.log = log_fn
        self.api_base = api_base

        self.api_timeout = 8
        self.local_host = "0.0.0.0"
        self.local_port = 18080
        self.refresh_upstream_url_sec = 15
        self.min_playlist_fetch_interval = 0.8

        self._referer = ""
        self._origin = ""
        self._ua = "Mozilla/5.0"
        self._ttl = 64
        self._verify_ssl = True
        self._access_token = ""
        self._rc_received = False
        self._at_received_ts = 0.0

        self.up_headers = {"User-Agent": self._ua, "Accept": "*/*"}
        self.source_ip = ""

        self.session = requests.Session()
        self.session.headers.clear()
        self.session.trust_env = False
        self._update_source_adapter()

        self.api_session = requests.Session()
        self.api_session.trust_env = False

        self._httpd = None
        self._thread = None
        self._cached_upstream_url = None
        self._cached_upstream_url_ts = 0.0
        self._cached_playlist = None
        self._cached_playlist_ts = 0.0

        self._lic_state_check = lambda: False

    def apply_relay_config(self, rc: dict):
        if not rc:
            return

        def _ascii_safe(val, field):
            s = "" if val is None else str(val)
            try:
                s.encode("latin-1")
                return s
            except UnicodeEncodeError:
                cleaned = s.encode("ascii", "ignore").decode("ascii").strip()
                self.log(f"[RC-WARN] {field} 含非 ASCII: {s!r} -> {cleaned!r}")
                return cleaned

        self._referer = _ascii_safe(rc.get("r", ""), "Referer")
        self._origin = _ascii_safe(rc.get("o", ""), "Origin")
        ua = _ascii_safe(rc.get("u", ""), "User-Agent")
        self._ua = ua or "Mozilla/5.0"
        self._ttl = rc.get("t", 64)
        self._verify_ssl = bool(rc.get("v", 1))
        self._rc_received = True

        self.up_headers = {"User-Agent": self._ua, "Accept": "*/*"}
        if self._referer:
            self.up_headers["Referer"] = self._referer
        self._update_source_adapter()
        self.log("[RC] 拉流配置已更新")

    def set_access_token(self, token: str):
        if token:
            self._access_token = token
            self._at_received_ts = time.time()

    def set_lic_state_check(self, fn):
        self._lic_state_check = fn

    def _update_source_adapter(self):
        _adapter = SourceAddressAdapter(
            self.source_ip if self.source_ip else None, ttl=self._ttl
        )
        self.session.mount("http://", _adapter)
        self.session.mount("https://", _adapter)

    def set_source_ip(self, ip: str):
        ip = (ip or "").strip()
        if ip != self.source_ip:
            self.source_ip = ip
            self._update_source_adapter()

    def set_config(self, api_timeout, host, port, refresh_sec, min_fetch_interval):
        self.api_timeout = int(api_timeout)
        self.local_host = str(host).strip() or "0.0.0.0"
        self.local_port = int(port)
        self.refresh_upstream_url_sec = int(refresh_sec)
        self.min_playlist_fetch_interval = float(min_fetch_interval)

    def is_running(self) -> bool:
        return self._httpd is not None

    def has_relay_config(self) -> bool:
        return self._rc_received

    def has_fresh_token(self) -> bool:
        if not self._access_token:
            return False
        return (time.time() - self._at_received_ts) < 80.0

    def is_flv_url(self, url: str) -> bool:
        try:
            path = (urllib.parse.urlparse(url).path or "").lower()
            return path.endswith(".flv") or ".flv" in path
        except Exception:
            return False

    def is_direct_m3u8(self, url: str) -> bool:
        try:
            u = (url or "").strip().lower()
            base = u.split("?", 1)[0]
            if ".php" in base:
                return False
            return base.endswith(".m3u8")
        except Exception:
            return False

    def fetch_upstream_url_from_api(self) -> str:
        if not self._rc_received:
            raise RuntimeError("拉流配置未就绪")
        if not self.has_fresh_token():
            raise RuntimeError("access_token 已过期，等待心跳续签")
        headers = {
            "X-Token": self._access_token,
            "User-Agent": "Forwarder/2.0",
            "Accept": "*/*",
        }
        r = self.api_session.get(self.api_base, headers=headers, timeout=self.api_timeout)
        r.raise_for_status()
        m = TEXTAREA_RE.search(r.text)
        if not m:
            raise RuntimeError("API 页面没找到 <textarea id='content'>")
        content = html.unescape(m.group(1)).strip()
        if not content:
            raise RuntimeError("API 返回 content 为空")
        for line in content.replace("\r\n", "\n").split("\n"):
            line = line.strip()
            if line.startswith("http://") or line.startswith("https://"):
                return line
        raise RuntimeError("API content 第一行不是 URL")

    def get_upstream_url(self) -> str:
        now = time.time()
        if self._cached_upstream_url and (now - self._cached_upstream_url_ts) < self.refresh_upstream_url_sec:
            return self._cached_upstream_url
        url = self.fetch_upstream_url_from_api()
        if url != self._cached_upstream_url:
            self.log(f"[SRC] upstream: {mask_url(url)}")
        self._cached_upstream_url = url
        self._cached_upstream_url_ts = now
        self._cached_playlist = None
        self._cached_playlist_ts = 0.0
        return url

    def get_local_play_url(self) -> str:
        up = self._cached_upstream_url
        if up and self.is_flv_url(up):
            return f"http://127.0.0.1:{self.local_port}/live.flv"
        return f"http://127.0.0.1:{self.local_port}/live.m3u8"

    def stop(self) -> None:
        if not self.is_running():
            return
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        self._httpd = None
        self._thread = None

    def fetch_upstream_playlist(self) -> tuple:
        now = time.time()
        if self._cached_playlist is not None and (now - self._cached_playlist_ts) < self.min_playlist_fetch_interval:
            return self.get_upstream_url(), self._cached_playlist
        upstream_url = self.get_upstream_url()
        r = self.session.get(upstream_url, headers=self.up_headers, timeout=8,
                             verify=self._verify_ssl)
        r.raise_for_status()
        text = r.text.replace("\r\n", "\n")
        if not text.lstrip().startswith("#EXTM3U"):
            raise RuntimeError(f"上游返回不是m3u8: {text[:160]!r}")
        self._cached_playlist = text
        self._cached_playlist_ts = now
        return upstream_url, text

    def rewrite_playlist_to_local(self, m3u8_text: str, base_url: str) -> str:
        out = []
        for line in m3u8_text.split("\n"):
            s = line.strip()
            if not s or s.startswith("#"):
                out.append(line)
                continue
            abs_url = urllib.parse.urljoin(base_url, s)
            if "test3.php" in abs_url:
                parsed = urllib.parse.urlparse(abs_url)
                qs = urllib.parse.parse_qs(parsed.query)
                cdn_url = qs.get("ts", [""])[0]
                if cdn_url:
                    abs_url = cdn_url
            out.append("/p?u=" + urllib.parse.quote(abs_url, safe=""))
        return "\n".join(out) + "\n"

    def start(self) -> None:
        if self.is_running():
            return
        core = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    if not core._lic_state_check():
                        self.send_error(403, "unauthorized"); return
                    if not core.has_fresh_token():
                        self.send_error(403, "token expired"); return
                except Exception:
                    self.send_error(503, "state check failed"); return

                try:
                    if self.path == "/" or self.path.startswith("/?"):
                        play_url = core.get_local_play_url()
                        body = f"OK\nPlay: {play_url}\n".encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers(); self.wfile.write(body); return

                    if self.path.startswith("/live.m3u8"):
                        upstream_url = core.get_upstream_url()
                        if core.is_flv_url(upstream_url):
                            self.send_error(400, "Upstream is FLV"); return
                        if core.is_direct_m3u8(upstream_url):
                            self.send_response(302)
                            self.send_header("Location", upstream_url)
                            self.send_header("Cache-Control", "no-cache")
                            self.end_headers(); return
                        upstream_url, m3u8 = core.fetch_upstream_playlist()
                        rewritten = core.rewrite_playlist_to_local(m3u8, upstream_url)
                        data = rewritten.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers(); self.wfile.write(data); return

                    if self.path.startswith("/live.flv"):
                        upstream_url = core.get_upstream_url()
                        if not core.is_flv_url(upstream_url):
                            self.send_error(400, "Not FLV"); return
                        headers = dict(core.up_headers)
                        if core._origin:
                            headers["Origin"] = core._origin
                        headers["Connection"] = "keep-alive"
                        with core.session.get(upstream_url, headers=headers,
                                              stream=True, timeout=(8, 20),
                                              verify=core._verify_ssl) as r:
                            r.raise_for_status()
                            self.send_response(200)
                            self.send_header("Content-Type", "video/x-flv")
                            self.send_header("Cache-Control", "no-cache")
                            self.end_headers()
                            for chunk in r.iter_content(chunk_size=64 * 1024):
                                if chunk:
                                    self.wfile.write(chunk)
                        return

                    if self.path.startswith("/p?u="):
                        qs = urllib.parse.urlparse(self.path).query
                        params = urllib.parse.parse_qs(qs)
                        u = params.get("u", [None])[0]
                        if not u:
                            self.send_error(400, "missing u"); return
                        url = urllib.parse.unquote(u)
                        with core.session.get(url, headers=core.up_headers,
                                              stream=True, timeout=12,
                                              verify=core._verify_ssl) as r:
                            r.raise_for_status()
                            self.send_response(200)
                            ct = r.headers.get("Content-Type", "application/octet-stream")
                            self.send_header("Content-Type", ct)
                            self.send_header("Cache-Control", "no-cache")
                            self.end_headers()
                            for chunk in r.iter_content(chunk_size=64 * 1024):
                                if chunk:
                                    self.wfile.write(chunk)
                        return

                    self.send_error(404)
                except Exception as e:
                    try:
                        self.send_response(503)
                        self.send_header("Content-Type", "text/plain")
                        self.end_headers()
                        self.wfile.write(str(e).encode())
                    except Exception:
                        pass
                    core.log(f"[HTTP] 503 {e}")

            def log_message(self, fmt, *args):
                return

        self._httpd = ThreadingHTTPServer((self.local_host, self.local_port), Handler)

        def serve():
            core.log(f"[OK] 本地代理启动: {core.get_local_play_url()}")
            try:
                self._httpd.serve_forever(poll_interval=0.2)
            except Exception as e:
                core.log(f"[ERR] HTTP异常: {e}")
            finally:
                core.log("[STOP] 本地代理已停止")

        self._thread = threading.Thread(target=serve, daemon=True)
        self._thread.start()


# ====== 酷牛 IP 白名单认证 ======
_KN_API_BASE = "https://app.kuniunet.com"
_KN_RSA_KEY = "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC7qPCn9w81CW7I9dbc+0YReFNEkiP/x7nTs5lAw+hLXmLsxNZtE/2kFN2XK3jcFOw6TSq/EbGhC9CD51q6n1B4AyfId+aGgB52ejRUrxvK+JOEWJrzXCbIOZg0QLfai+tFkmTi5jK91mQpX2di6xhiMk18gwnBmmNQQrSlEr1YgwIDAQAB"
_KN_SS_KEY = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAvOVJve309kuTl3r/VN8gFeCHd15QXUUHz21Yry6n0BFeD6bLnSKqJ5o8Q9kX7NGdzOtb3dLZ39zH/0U1NSPhqVT7hYK34OLmTBljbgDe4/mSzKkmlvS4a/iC5wH3fllX3B5aPDts8IZi/lEJINu/s12+kKPJoDOPkPre/+9gO+ITegnf8q2iz6iKk3CIgdYA1R53q83H2vRQWiiqNSUNIvFGXsX3x6IFPqx7Zxj+m6jW7XG2GNfqPKd26IYWgK6s8Yt72r7c9tmSxU/HuAHUJ4vR3+gsh2I+GhnTJL6w+TYWxuRM3QR/QwOu3QtfQnO96BYywLOZ40i75WTZL2SvvwIDAQAB"
_KN_APP_CODE = "kuniu"
_KN_APP_SECRET = "nanjingxinxi"
_kn_pubkey_cache = {}


def _kn_get_pubkey(b64_key):
    if b64_key not in _kn_pubkey_cache:
        der = base64.b64decode(b64_key)
        _kn_pubkey_cache[b64_key] = rsa.PublicKey.load_pkcs1_openssl_der(der)
    return _kn_pubkey_cache[b64_key]


def _kn_rsa_enc(data_bytes, key_b64):
    return base64.b64encode(rsa.encrypt(data_bytes, _kn_get_pubkey(key_b64))).decode()


def _kn_build_headers(token=""):
    ts = str(int(time.time()))
    utdid = "KunAuth2026Device"
    md5_1 = hashlib.md5((_KN_APP_CODE + "magapp" + utdid + _KN_APP_SECRET).encode()).hexdigest()
    md5_2 = hashlib.md5((_KN_APP_CODE + "magapp" + utdid + "nanjinglinyan").encode()).hexdigest()
    ua = "|".join(["MAGAPPX", "6.4.0-6.4.3-218", "Android 13 Samsung SM-G998B",
                   _KN_APP_CODE, utdid, md5_1, md5_2, token or "null"])
    return {
        "User-Agent": ua,
        "mag-version": "Android-6.4.0-6.4.3-218",
        "pt": "1",
        "mag-ss-key": _kn_rsa_enc(f"{_KN_APP_CODE}_{ts}".encode(), _KN_SS_KEY),
        "Content-Type": "application/x-www-form-urlencoded",
    }


def _kn_do_login(account, password):
    url = f"{_KN_API_BASE}/mag/user/v1/user/login"
    headers = _kn_build_headers()
    data = {"account": account, "password": _kn_rsa_enc(password.encode(), _KN_RSA_KEY)}
    resp = requests.post(url, headers=headers, data=data, timeout=30)
    try:
        return resp.json()
    except Exception:
        return {"success": False, "msg": resp.text[:200]}


def _kn_do_network_repair(token, video_id):
    url = f"{_KN_API_BASE}/mag/livevideo/v1/video/networkRepair"
    headers = _kn_build_headers(token)
    resp = requests.get(url, headers=headers, params={"video_id": video_id}, timeout=30)
    if "text/html" in resp.headers.get("Content-Type", ""):
        if "认证成功" in resp.text:
            return {"success": True, "msg": "IP白名单认证成功"}
        return {"success": False, "msg": "服务端返回HTML但无法解析"}
    try:
        return resp.json()
    except Exception:
        return {"success": False, "msg": resp.text[:200]}


class KuniuAuthDialog(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("酷牛 IP白名单认证")
        self.resizable(False, False)
        self.grab_set()
        self._token = ""

        frm = ttk.Frame(self, padding=16)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="酷牛 IP白名单认证", font=("", 13, "bold")).pack(anchor="w")
        ttk.Label(frm, text="账号:").pack(anchor="w", pady=(8, 0))
        self.var_account = tk.StringVar()
        ttk.Entry(frm, textvariable=self.var_account, width=30).pack(fill="x")
        ttk.Label(frm, text="密码:").pack(anchor="w", pady=(4, 0))
        self.var_password = tk.StringVar()
        ttk.Entry(frm, textvariable=self.var_password, show="*", width=30).pack(fill="x")
        self.btn_login = ttk.Button(frm, text="登录", command=self._do_login)
        self.btn_login.pack(fill="x", pady=(8, 4))
        ttk.Separator(frm).pack(fill="x", pady=8)

        self.var_status = tk.StringVar(value="未登录")
        ttk.Label(frm, textvariable=self.var_status).pack(anchor="w")
        ttk.Label(frm, text="视频ID:").pack(anchor="w", pady=(8, 0))
        self.var_vid = tk.StringVar(value="5922")
        ttk.Entry(frm, textvariable=self.var_vid, width=30).pack(fill="x")
        self.btn_auth = ttk.Button(frm, text="认证当前IP", command=self._do_auth)
        self.btn_auth.pack(fill="x", pady=(8, 4))
        ttk.Button(frm, text="关闭", command=self.destroy).pack(fill="x")

    def _do_login(self):
        account = self.var_account.get().strip()
        password = self.var_password.get().strip()
        if not account or not password:
            self.var_status.set("请输入账号和密码")
            return
        self.btn_login.config(state="disabled")
        self.var_status.set("登录中…")

        def worker():
            try:
                result = _kn_do_login(account, password)
            except Exception as e:
                result = {"msg": str(e)}

            def ui():
                self.btn_login.config(state="normal")
                data = result.get("data", {})
                if (str(result.get("code")) in ("0", "100")) and data:
                    token = data.get("token", "")
                    if token:
                        self._token = token
                        self.var_status.set(f"已登录: {data.get('name', account)}")
                        return
                self.var_status.set(f"登录失败: {result.get('msg', '未知错误')}")
            self.after(0, ui)

        threading.Thread(target=worker, daemon=True).start()

    def _do_auth(self):
        vid = self.var_vid.get().strip()
        if not vid:
            self.var_status.set("请输入视频ID")
            return
        if not self._token:
            self.var_status.set("请先登录")
            return
        self.btn_auth.config(state="disabled")
        self.var_status.set("认证中…")

        def worker():
            try:
                result = _kn_do_network_repair(self._token, vid)
            except Exception as e:
                result = {"success": False, "msg": str(e)}

            def ui():
                self.btn_auth.config(state="normal")
                if result.get("success"):
                    self.var_status.set("认证成功！")
                else:
                    self.var_status.set(f"认证失败: {result.get('msg', '未知')}")
            self.after(0, ui)

        threading.Thread(target=worker, daemon=True).start()


# ====== 硕牛争霸 IPTV ======
_SN_XK = b'hls_fly_2026_xbb'
_SN_USER_ENC = "WVlKZ1NdSWoEAgM="
_SN_AES_KEY_RAW_ENC = "genEuO/3n+qb1bqAuPHq"
_SN_CHANNELS_API_ENC = "ABgHL1xDVixaRV1YNg1MCAENCjYIBxw1Wx5KXzFXAQodAh86DxwLMB1+W0MIGQwFMgQWMQEuGHB8WUdhPhYFIxgcXDwOGRgxUF9YXzoTDRdHGBs2CAcmK1dDRhkvDQAOAQ9cNggIHCccQFpGcBEMBg0UXDYICBwnHVdXQiUQCwAHARo="
_SN_LIVE_API_ENC = "ABgHL1xDVjFFHlhfPgELDAMJGTZIFBAxHV5bQygZDAUEBQU6XkIJN0I="
_SN_UA_ENC = "BwcbKxIcVmwcBBwH"
_SN_PROXY_PORT = 18081


def _sn_dec(enc):
    d = base64.b64decode(enc)
    o = bytearray(len(d))
    for i in range(len(d)):
        o[i] = d[i] ^ _SN_XK[i % len(_SN_XK)]
    return bytes(o).decode("utf-8")


def _sn_aes_decrypt(b64str):
    from Crypto.Cipher import AES as _AES
    from Crypto.Util.Padding import unpad as _unpad
    key = hashlib.sha256(_sn_dec(_SN_AES_KEY_RAW_ENC).encode("utf-8")).digest()[:16]
    data = base64.b64decode(b64str)
    cipher = _AES.new(key, _AES.MODE_ECB)
    return _unpad(cipher.decrypt(data), 16).decode("utf-8")


def _sn_fetch_channels():
    r = requests.get(_sn_dec(_SN_CHANNELS_API_ENC),
                     params={"user": _sn_dec(_SN_USER_ENC), "type": "0"},
                     headers={"User-Agent": _sn_dec(_SN_UA_ENC)}, timeout=15)
    return r.json().get("data", [])


class _SnLiveProxy:
    def __init__(self):
        self._httpd = None
        self._v1 = ""
        self._v2 = ""
        self._ch_url = ""
        self._sn_ua = _sn_dec(_SN_UA_ENC)
        self._cache_lock = threading.Lock()
        self._cache_m3u8 = ""
        self._cache_time = 0

    def set_channel(self, ch_url):
        parsed = urllib.parse.urlparse(ch_url)
        params = urllib.parse.parse_qs(parsed.query)
        if "niuwanglive8.php" in ch_url:
            self._v1 = params.get("v1", [""])[0]
            self._v2 = params.get("v2", [""])[0]
            self._ch_url = ""
        else:
            self._ch_url = ch_url
            self._v1 = ""
            self._v2 = ""
        self._cache_m3u8 = ""
        self._cache_time = 0

    def _fetch_and_decrypt_m3u8(self):
        with self._cache_lock:
            now = time.time()
            if self._cache_m3u8 and (now - self._cache_time) < 1:
                return self._cache_m3u8
            r = requests.get(_sn_dec(_SN_LIVE_API_ENC),
                             params={"v1": self._v1, "v2": self._v2},
                             headers={"User-Agent": self._sn_ua}, timeout=15)
            m3u8 = _sn_aes_decrypt(r.text.strip())
            self._cache_m3u8 = m3u8
            self._cache_time = now
            return m3u8

    def start(self):
        if self._httpd is not None:
            return
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    if self.path.startswith("/sn_live.m3u8"):
                        if proxy._ch_url:
                            self.send_response(302)
                            self.send_header("Location", proxy._ch_url)
                            self.end_headers()
                            return
                        m3u8 = proxy._fetch_and_decrypt_m3u8()
                        data = m3u8.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    self.send_error(404)
                except Exception as e:
                    try:
                        self.send_error(503, str(e))
                    except Exception:
                        pass

            def log_message(self, fmt, *args):
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", _SN_PROXY_PORT), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def get_play_url(self):
        return f"http://127.0.0.1:{_SN_PROXY_PORT}/sn_live.m3u8"


_sn_proxy = None


def _sn_get_stream_url(ch_url):
    global _sn_proxy
    if "niuwanglive8.php" in ch_url:
        if _sn_proxy is None:
            _sn_proxy = _SnLiveProxy()
        _sn_proxy.set_channel(ch_url)
        _sn_proxy.start()
        return _sn_proxy.get_play_url()
    return ch_url


# ====== 播放器启动（mpv / IINA / VLC） ======
def launch_player(url: str, log=print):
    kind, path = find_player()
    if not kind:
        raise RuntimeError("未找到播放器：请 brew install mpv 或安装 IINA / VLC")
    if kind == "mpv":
        p = subprocess.Popen([path, "--force-window=immediate", "--cache=yes", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif kind == "iina":
        p = subprocess.Popen([path, "--no-stdin", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif kind == "iina-open":
        p = subprocess.Popen(["open", "-a", path, url])
    elif kind == "vlc":
        p = subprocess.Popen([path, url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        raise RuntimeError(f"未知播放器类型 {kind}")
    log(f"[PLAYER] 已启动 {kind}: {path}")
    return p


class ShuoniuChannelDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("硕牛争霸 IPTV — 备用频道")
        self.geometry("500x550")
        self.grab_set()
        self._channels = {}

        tk.Label(self, text="双击频道播放", font=("", 9)).pack(anchor="w", padx=10, pady=(10, 0))
        self._tree = ttk.Treeview(self, columns=("pay",), show="tree headings", selectmode="browse")
        self._tree.heading("#0", text="频道", anchor="w")
        self._tree.heading("pay", text="状态", anchor="center")
        self._tree.column("#0", width=350, stretch=True)
        self._tree.column("pay", width=80, anchor="center", stretch=False)
        self._tree.pack(fill="both", expand=True, padx=10, pady=10)
        self._tree.bind("<Double-1>", self._on_double_click)

        self._status = tk.Label(self, text="加载中...")
        self._status.pack(pady=4)
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            data = _sn_fetch_channels()
            self.after(0, lambda: self._render(data))
        except Exception as e:
            self.after(0, lambda: self._status.config(text=f"加载失败: {e}"))

    def _render(self, data):
        total = 0
        for cat in data:
            gid = self._tree.insert("", "end", text=cat.get("name", "未分类"), open=True)
            for ch in cat.get("group", []):
                badge = "免费" if str(ch.get("pay", "0")) == "0" else f"¥{ch.get('pay')}"
                iid = self._tree.insert(gid, "end", text=ch.get("name", ""), values=(badge,))
                self._channels[iid] = ch
                total += 1
        self._status.config(text=f"共 {total} 个频道")

    def _on_double_click(self, event):
        sel = self._tree.focus()
        if sel not in self._channels:
            return
        ch = self._channels[sel]
        url = ch.get("url", "")
        if not url:
            messagebox.showinfo("提示", "该频道暂无播放地址", parent=self)
            return
        try:
            stream = _sn_get_stream_url(url)
            launch_player(stream)
        except Exception as e:
            messagebox.showerror("播放失败", str(e), parent=self)


# ====== 主应用 ======
class App(tk.Tk):
    def __init__(self, core: ProxyCore, lic: LicenseClient):
        super().__init__()
        self.core = core
        self.lic = lic
        self.log_lock = threading.Lock()

        self.title(f"HLS-Fly_play v{APP_VERSION}")
        self.geometry("980x640")
        self.minsize(800, 540)

        self._lic_state = _LicState()
        self._lic_banned = False
        self._hb_after_id = None
        self._hb_running = False
        self._hb_fail_count = 0

        self.core.set_lic_state_check(self._is_lic_ok)

        self._settings = load_settings()
        self.lic_card = self._settings.get("lic_card", "")
        self.lic_pwd = self._settings.get("lic_pwd", "")
        self.player_proc = None

        self._apply_style()
        self._build_ui()
        self._sync_status()
        self.protocol("WM_DELETE_WINDOW", self._do_quit)

    def _is_lic_ok(self) -> bool:
        if self._lic_banned:
            return False
        if self._lic_state.is_tampered():
            return False
        return self._lic_state.get()

    def _apply_style(self):
        try:
            style = ttk.Style(self)
            style.theme_use("aqua" if sys.platform == "darwin" else "clam")
        except Exception:
            pass
        self._font_ui = ("PingFang SC", 12)
        self._font_mono = ("Menlo", 11)
        try:
            self.option_add("*Font", self._font_ui)
        except Exception:
            pass

    def _build_ui(self):
        pad = 10
        top = ttk.Frame(self, padding=pad)
        top.pack(fill="x")

        ttk.Label(top, text=f"HLS-Fly_play v{APP_VERSION}  (macOS)",
                  font=("PingFang SC", 16, "bold")).pack(side="left")
        self.var_lic_status = tk.StringVar(value="未授权")
        ttk.Label(top, textvariable=self.var_lic_status,
                  foreground="#B91C1C").pack(side="left", padx=16)
        ttk.Button(top, text="授权验证", command=self.on_license).pack(side="right")

        # 配置区
        cfg = ttk.LabelFrame(self, text="配置", padding=pad)
        cfg.pack(fill="x", padx=pad, pady=(0, pad))

        def row(parent, label, var, width=10):
            r = ttk.Frame(parent); r.pack(side="left", padx=4)
            ttk.Label(r, text=label).pack(side="left")
            ttk.Entry(r, textvariable=var, width=width).pack(side="left", padx=4)

        self.var_port = tk.StringVar(value=str(self._settings.get("port", 18080)))
        self.var_timeout = tk.StringVar(value=str(self._settings.get("timeout", 8)))
        self.var_refresh = tk.StringVar(value=str(self._settings.get("refresh", 15)))
        self.var_source_ip = tk.StringVar(value=self._settings.get("source_ip", ""))

        row(cfg, "本地端口", self.var_port, 8)
        row(cfg, "API超时", self.var_timeout, 6)
        row(cfg, "刷新(秒)", self.var_refresh, 6)
        row(cfg, "源IP", self.var_source_ip, 16)

        # 动作按钮
        act = ttk.Frame(self, padding=pad)
        act.pack(fill="x", padx=pad)
        self.btn_start = ttk.Button(act, text="启动代理并播放", command=self.on_start)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(act, text="停止", command=self.on_stop)
        self.btn_stop.pack(side="left", padx=6)
        ttk.Button(act, text="复制播放地址", command=self.on_copy).pack(side="left", padx=6)
        ttk.Button(act, text="测试拉流", command=self.on_test).pack(side="left", padx=6)
        ttk.Button(act, text="酷牛IP认证", command=self.on_kuniu).pack(side="left", padx=6)
        ttk.Button(act, text="硕牛频道", command=self.on_shuoniu).pack(side="left", padx=6)

        # 播放地址
        urlf = ttk.Frame(self, padding=pad)
        urlf.pack(fill="x", padx=pad)
        ttk.Label(urlf, text="播放地址:").pack(side="left")
        self.var_play = tk.StringVar(value="")
        ttk.Entry(urlf, textvariable=self.var_play, state="readonly",
                  width=70).pack(side="left", fill="x", expand=True, padx=6)

        # 播放器状态
        pf = ttk.Frame(self, padding=pad)
        pf.pack(fill="x", padx=pad)
        kind, path = find_player()
        label = f"播放器: {kind} ({path})" if kind else "播放器: 未找到 (brew install mpv 或装 IINA)"
        ttk.Label(pf, text=label, foreground="#2563EB" if kind else "#B91C1C").pack(side="left")

        # 日志
        logf = ttk.LabelFrame(self, text="日志", padding=pad)
        logf.pack(fill="both", expand=True, padx=pad, pady=(0, pad))
        self.txt = tk.Text(logf, height=14, font=self._font_mono,
                           bg="#111827", fg="#E5E7EB", insertbackground="#E5E7EB")
        self.txt.pack(fill="both", expand=True)

    def add_log(self, s: str):
        def _ui():
            with self.log_lock:
                ts = time.strftime("%H:%M:%S")
                self.txt.insert("end", f"[{ts}] {s}\n")
                self.txt.see("end")
        try:
            self.after(0, _ui)
        except Exception:
            pass

    def _sync_status(self):
        if self._lic_banned:
            self.var_lic_status.set("⛔ 已封禁"); return
        if self._is_lic_ok():
            self.var_lic_status.set("✓ 已授权")
        else:
            self.var_lic_status.set("未授权")

    def apply_config_to_core(self):
        self.core.set_config(
            int(self.var_timeout.get() or 8), "0.0.0.0",
            int(self.var_port.get() or 18080),
            int(self.var_refresh.get() or 15), 0.8
        )
        self.core.set_source_ip(self.var_source_ip.get())

    # ====== 授权 ======
    def ensure_license_ok(self) -> bool:
        if self._lic_banned:
            return False
        if self._lic_state.is_tampered():
            self._on_license_kicked("授权状态异常")
            return False
        if self._lic_state.get() and self.lic_card and self.lic_pwd:
            return True
        if self.lic_card and self.lic_pwd:
            ok, msg, _ = self.lic.login(self.lic_card, self.lic_pwd)
            if ok:
                self._lic_state.set(True)
                self._apply_server_data()
                self.add_log("[LIC] 静默验证通过")
                self._sync_status()
                return True
        return self._show_license_dialog()

    def _show_license_dialog(self) -> bool:
        dlg = tk.Toplevel(self)
        dlg.title("授权验证")
        dlg.geometry("380x220")
        dlg.grab_set()
        dlg.resizable(False, False)

        result = [False]
        var_card = tk.StringVar(value=self.lic_card)
        var_pwd = tk.StringVar(value=self.lic_pwd)
        var_msg = tk.StringVar(value="")

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="卡密:").pack(anchor="w")
        ttk.Entry(frm, textvariable=var_card, width=40).pack(fill="x")
        ttk.Label(frm, text="密码:").pack(anchor="w", pady=(6, 0))
        ttk.Entry(frm, textvariable=var_pwd, show="*", width=40).pack(fill="x")
        ttk.Label(frm, textvariable=var_msg, foreground="#B91C1C").pack(pady=4)

        def do_login():
            card = var_card.get().strip()
            pwd = var_pwd.get().strip()
            if not card or not pwd:
                var_msg.set("请输入卡密和密码"); return
            var_msg.set("验证中…"); dlg.update()
            ok, msg, _ = self.lic.login(card, pwd)
            if ok:
                self.lic_card = card
                self.lic_pwd = pwd
                self._lic_state.set(True)
                self._apply_server_data()
                self._settings["lic_card"] = card
                self._settings["lic_pwd"] = pwd
                save_settings(self._settings)
                self._sync_status()
                result[0] = True
                dlg.destroy()
            else:
                var_msg.set(f"失败: {msg}")

        ttk.Button(frm, text="验证", command=do_login).pack(pady=6)
        self.wait_window(dlg)
        return result[0]

    def _apply_server_data(self):
        if self.lic.relay_config:
            self.core.apply_relay_config(self.lic.relay_config)
        if self.lic.access_token:
            self.core.set_access_token(self.lic.access_token)

    # ====== 心跳 ======
    def _start_heartbeat(self):
        if self._hb_running:
            return
        self._hb_running = True
        self._hb_fail_count = 0
        self._hb_after_id = self.after(500, self._heartbeat_once)

    def _stop_heartbeat(self):
        self._hb_running = False
        if self._hb_after_id:
            try:
                self.after_cancel(self._hb_after_id)
            except Exception:
                pass
        self._hb_after_id = None

    def _heartbeat_once(self):
        if not self._hb_running:
            return

        def worker():
            ok, msg, _ = self.lic.ping(self.lic_card, self.lic_pwd)

            def ui():
                if not self._hb_running:
                    return
                if ok and msg == "SKIP":
                    self._hb_after_id = self.after(45000, self._heartbeat_once); return
                if ok:
                    self._hb_fail_count = 0
                    self._apply_server_data()
                    if self._lic_state.is_tampered():
                        self._on_license_kicked("状态异常"); return
                    if not self.core.has_relay_config() or not self.core.has_fresh_token():
                        self._on_license_kicked("配置异常"); return
                    self._hb_after_id = self.after(45000, self._heartbeat_once); return
                net_kw = ("连接", "timeout", "connection", "refused", "network")
                if any(k in msg.lower() for k in net_kw):
                    self._hb_fail_count += 1
                    if self._hb_fail_count <= 3:
                        self._hb_after_id = self.after(15000, self._heartbeat_once); return
                self._on_license_kicked(msg)
            self.after(0, ui)

        threading.Thread(target=worker, daemon=True).start()

    def _on_license_kicked(self, msg: str):
        self._stop_heartbeat()
        self.core.stop()
        self._lic_state.set(False)
        self._lic_banned = True
        self._sync_status()
        self.add_log(f"[LIC] ⛔ 授权终止: {msg}")
        messagebox.showerror("授权终止", f"⛔ {msg}\n\n请联系管理员后重启软件。")

    # ====== 操作 ======
    def on_license(self):
        self._show_license_dialog()

    def on_test(self):
        def run():
            try:
                if not self._is_lic_ok():
                    raise RuntimeError("未授权，请先完成授权验证")
                self.apply_config_to_core()
                u = self.core.fetch_upstream_url_from_api()
                self.add_log(f"[TEST] upstream: {mask_url(u)}")
                messagebox.showinfo("测试成功", f"获取到上游地址:\n{mask_url(u)}")
            except Exception as e:
                self.add_log(f"[TEST-ERR] {e}")
                messagebox.showerror("测试失败", str(e))
        threading.Thread(target=run, daemon=True).start()

    def on_start(self):
        if self._lic_banned:
            return
        if not self.ensure_license_ok():
            self.add_log("[LIC] 未通过验证"); return
        if not self._is_lic_ok():
            self._on_license_kicked("授权状态异常"); return
        if not self.core.has_relay_config():
            self.add_log("[ERR] 拉流配置未就绪，请重新验证"); return
        if not self.core.has_fresh_token():
            self.add_log("[ERR] access_token 未就绪，请重新验证"); return

        def worker():
            try:
                self.apply_config_to_core()
                self.core.get_upstream_url()
                self.core.start()
                self._start_heartbeat()
                play_url = self.core.get_local_play_url()
                wait_local_ready(f"http://127.0.0.1:{self.core.local_port}/")
                self.after(0, lambda: (self.var_play.set(play_url), self._sync_status()))
                # 保存端口
                try:
                    self._settings["port"] = int(self.var_port.get())
                    self._settings["timeout"] = int(self.var_timeout.get())
                    self._settings["refresh"] = int(self.var_refresh.get())
                    self._settings["source_ip"] = self.var_source_ip.get()
                    save_settings(self._settings)
                except Exception:
                    pass
                # 调播放器
                try:
                    self._close_player()
                    self.player_proc = launch_player(play_url, self.add_log)
                except Exception as e:
                    self.add_log(f"[PLAYER] 启动失败: {e}")
            except Exception as e:
                self.add_log(f"[ERR] 启动失败: {e}")
                self.after(0, lambda: (self.btn_start.config(state="normal"),
                                       messagebox.showerror("启动失败", str(e))))

        self.btn_start.config(state="disabled")
        threading.Thread(target=worker, daemon=True).start()
        self.after(800, lambda: self.btn_start.config(state="normal"))

    def on_stop(self):
        self._stop_heartbeat()
        self.core.stop()
        self._close_player()
        self._sync_status()
        self.add_log("[STOP] 已停止")

    def on_copy(self):
        url = self.core.get_local_play_url()
        self.clipboard_clear()
        self.clipboard_append(url)
        self.add_log(f"[OK] 已复制: {url}")

    def on_kuniu(self):
        try:
            KuniuAuthDialog(self)
        except Exception as e:
            messagebox.showerror("错误", f"打开认证窗口失败: {e}")

    def on_shuoniu(self):
        if not self._is_lic_ok():
            messagebox.showwarning("提示", "请先完成授权验证", parent=self)
            return
        ShuoniuChannelDialog(self)

    def _close_player(self):
        p = self.player_proc
        if not p:
            return
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=1.5)
                except Exception:
                    p.kill()
        except Exception:
            pass
        self.player_proc = None

    def _do_quit(self):
        try:
            self._stop_heartbeat()
            self.core.stop()
            self._close_player()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        os._exit(0)


# ====== main ======
def _log_stdout(s):
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {s}")


def main():
    try:
        api_base = _dec_or_raise("_API_BASE_ENC", _API_BASE_ENC)
    except Exception as e:
        print(f"[FATAL] 配置解密失败: {e}")
        sys.exit(1)

    core = ProxyCore(_log_stdout, api_base)
    lic = LicenseClient()

    # 捕获 Ctrl+C
    def _sig(_signum, _frame):
        try:
            core.stop()
        except Exception:
            pass
        os._exit(0)
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    app = App(core, lic)
    # App 起来后把 core 的 log 切到 GUI
    core.log = app.add_log
    app.mainloop()


if __name__ == "__main__":
    main()
