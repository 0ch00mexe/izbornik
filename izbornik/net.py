"""Hardened HTTP/HTTPS client with Keep-Alive pooling, SOCKS5 support, bounded reads, and safe redirects."""

from __future__ import annotations

import base64
import http.client
import json
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

USER_AGENT = "izbornik/1.1 (Universal OPDS 1.2 Client)"
ALLOWED_SCHEMES = frozenset({"http", "https"})
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
REDIRECT_HTTP_CODES = frozenset({301, 302, 303, 307, 308})

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 250 * 1024 * 1024
MAX_REDIRECTS = 5
KEEPALIVE_MAX_IDLE_SEC = 6.0

_CRED_URL_RE = re.compile(r"(https?|socks5h?)://([^/@\s]+)@", re.I)


def sanitize_url_for_log(url: str) -> str:
    """Strip embedded user:password@ credentials from URLs before logging."""
    return _CRED_URL_RE.sub(r"\1://***@", url)


def validate_http_url(url: str) -> urllib.parse.ParseResult:
    """Ensure URL uses only http/https and has a valid host."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError(f"Недопустимая схема URL: {parsed.scheme or '(пусто)'}")
    if not parsed.hostname:
        raise ValueError("URL не содержит имени хоста")
    return parsed


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("Соединение с SOCKS5-прокси оборвано")
        buf.extend(chunk)
    return bytes(buf)


def _open_socks5_socket(
    proxy_host: str,
    proxy_port: int,
    dest_host: str,
    dest_port: int,
    timeout: float = 20.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> socket.socket:
    """Open a TCP socket tunneled through a SOCKS5/SOCKS5h proxy (RFC 1928)."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        if username is not None and password is not None:
            sock.sendall(b"\x05\x02\x00\x02")
        else:
            sock.sendall(b"\x05\x01\x00")
        resp = sock.recv(2)
        if len(resp) < 2 or resp[0] != 0x05:
            raise OSError("Некорректный ответ SOCKS5-прокси")
        method = resp[1]
        if method == 0xFF:
            raise OSError("SOCKS5-прокси отклонил методы аутентификации")
        if method == 0x02:
            u = (username or "").encode("utf-8")
            p = (password or "").encode("utf-8")
            sock.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            auth_resp = sock.recv(2)
            if len(auth_resp) < 2 or auth_resp[1] != 0x00:
                raise OSError("Ошибка аутентификации SOCKS5-прокси")

        host_bytes = dest_host.encode("idna")
        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", dest_port)
        sock.sendall(req)

        hdr = _recv_exact(sock, 4)
        if hdr[0] != 0x05 or hdr[1] != 0x00:
            raise OSError(f"SOCKS5-прокси вернул ошибку подключения: код {hdr[1]}")
        atyp = hdr[3]
        if atyp == 0x01:
            _recv_exact(sock, 4 + 2)
        elif atyp == 0x03:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        elif atyp == 0x04:
            _recv_exact(sock, 16 + 2)
        return sock
    except Exception:
        sock.close()
        raise


class _Socks5HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, proxy_info: tuple, timeout: float = 20.0):
        super().__init__(host, port=port, timeout=timeout)
        self._proxy_info = proxy_info

    def connect(self) -> None:
        p_host, p_port, p_user, p_pass = self._proxy_info
        self.sock = _open_socks5_socket(
            p_host, p_port, self.host, self.port, timeout=self.timeout or 20.0, username=p_user, password=p_pass
        )


class _Socks5HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, proxy_info: tuple, timeout: float = 20.0, context=None):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._proxy_info = proxy_info

    def connect(self) -> None:
        p_host, p_port, p_user, p_pass = self._proxy_info
        raw_sock = _open_socks5_socket(
            p_host, p_port, self.host, self.port, timeout=self.timeout or 20.0, username=p_user, password=p_pass
        )
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)


class HttpError(RuntimeError):
    """Structured HTTP status error."""

    def __init__(self, status: int, reason: str, body: str = "") -> None:
        self.status = status
        self.reason = reason
        self.body = body
        detail = f": {body}" if body else f": {reason}" if reason else ""
        super().__init__(f"HTTP {status}{detail}")


class HttpClient:
    """Thread-safe HTTP/HTTPS client with per-thread Keep-Alive connection reuse and strict bounds."""

    def __init__(
        self,
        proxy_url: str = "",
        username: str = "",
        password: str = "",
        timeout: float = 20.0,
    ) -> None:
        self.proxy_url = proxy_url.strip()
        self.username = username.strip()
        self.password = password
        self.timeout = timeout
        self._ssl_ctx = ssl.create_default_context()
        self._local = threading.local()

        self._proxy_kind: str = ""  # "", "socks5", "http"
        self._proxy_info: Optional[tuple] = None
        if self.proxy_url:
            p = urllib.parse.urlparse(self.proxy_url)
            sch = p.scheme.lower()
            if sch in ("socks5", "socks5h"):
                self._proxy_kind = "socks5"
                self._proxy_info = (p.hostname or "127.0.0.1", p.port or 9050, p.username, p.password)
            elif sch in ("http", "https"):
                self._proxy_kind = "http"
                self._proxy_info = (p.hostname or "127.0.0.1", p.port or 8080, p.username, p.password)
            else:
                raise ValueError(f"Неподдерживаемая схема прокси: {sch}")

    def _pool(self) -> dict[tuple[str, str, int], tuple[http.client.HTTPConnection, float]]:
        pool = getattr(self._local, "pool", None)
        if pool is None:
            pool = {}
            self._local.pool = pool
        return pool

    def _get_conn(
        self, scheme: str, host: str, port: int, timeout: float
    ) -> tuple[http.client.HTTPConnection, bool]:
        """Return (connection, was_reused), discarding sockets idle > KEEPALIVE_MAX_IDLE_SEC."""
        key = (scheme, host, port)
        pool = self._pool()
        entry = pool.get(key)
        conn: Optional[http.client.HTTPConnection] = None
        reused = False
        if entry is not None:
            cand_conn, last_used = entry
            if cand_conn.sock is not None and (time.monotonic() - last_used) <= KEEPALIVE_MAX_IDLE_SEC:
                cand_conn.timeout = timeout
                try:
                    cand_conn.sock.settimeout(timeout)
                    conn = cand_conn
                    reused = True
                except OSError:
                    self._drop_conn(key)
            else:
                self._drop_conn(key)

        if conn is None:
            if self._proxy_kind == "socks5" and self._proxy_info:
                if scheme == "https":
                    conn = _Socks5HTTPSConnection(host, port, self._proxy_info, timeout=timeout, context=self._ssl_ctx)
                else:
                    conn = _Socks5HTTPConnection(host, port, self._proxy_info, timeout=timeout)
            elif self._proxy_kind == "http" and self._proxy_info:
                p_host, p_port, p_user, p_pass = self._proxy_info
                proxy_hdrs = {}
                if p_user:
                    tok = base64.b64encode(f"{p_user}:{p_pass or ''}".encode("utf-8")).decode("ascii")
                    proxy_hdrs["Proxy-Authorization"] = f"Basic {tok}"
                if scheme == "https":
                    conn = http.client.HTTPSConnection(p_host, p_port, timeout=timeout, context=self._ssl_ctx)
                    conn.set_tunnel(host, port, headers=proxy_hdrs or None)
                else:
                    conn = http.client.HTTPConnection(p_host, p_port, timeout=timeout)
            else:
                if scheme == "https":
                    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_ctx)
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
            pool[key] = (conn, time.monotonic())
            if len(pool) > 8:
                oldest_key = next(iter(pool))
                if oldest_key != key:
                    self._drop_conn(oldest_key)
        return conn, reused

    def _touch_conn(self, key: tuple[str, str, int]) -> None:
        pool = self._pool()
        entry = pool.get(key)
        if entry is not None:
            pool[key] = (entry[0], time.monotonic())

    def _drop_conn(self, key: tuple[str, str, int]) -> None:
        pool = self._pool()
        entry = pool.pop(key, None)
        if entry is not None:
            try:
                entry[0].close()
            except Exception:
                pass

    def close(self) -> None:
        """Close all pooled Keep-Alive connections for the current thread."""
        pool = self._pool()
        for key in list(pool.keys()):
            self._drop_conn(key)

    def _build_headers(
        self,
        extra: Optional[dict[str, str]],
        include_basic_auth: bool,
        target_scheme: str,
    ) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Connection": "keep-alive",
        }
        if include_basic_auth and self.username:
            tok = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {tok}"
        if self._proxy_kind == "http" and target_scheme == "http" and self._proxy_info:
            _, _, p_user, p_pass = self._proxy_info
            if p_user:
                tok = base64.b64encode(f"{p_user}:{p_pass or ''}".encode("utf-8")).decode("ascii")
                headers["Proxy-Authorization"] = f"Basic {tok}"
        if extra:
            headers.update(extra)
        return headers

    def _request_once(
        self,
        method: str,
        url: str,
        headers: Optional[dict[str, str]] = None,
        body: Optional[bytes] = None,
        timeout: Optional[float] = None,
        max_bytes: int = MAX_TEXT_BYTES,
    ) -> tuple[bytes, str, str]:
        """Execute HTTP request with safe redirect following (strips auth across hosts) and Keep-Alive."""
        req_timeout = timeout or self.timeout
        current_url = url
        origin_host = validate_http_url(url).hostname

        for _ in range(MAX_REDIRECTS + 1):
            parsed = validate_http_url(current_url)
            scheme = parsed.scheme.lower()
            host = parsed.hostname or ""
            port = parsed.port or (443 if scheme == "https" else 80)
            key = (scheme, host, port)

            same_host = host.lower() == (origin_host or "").lower()
            req_headers = self._build_headers(
                extra=headers if same_host else {k: v for k, v in (headers or {}).items() if k.lower() != "authorization"},
                include_basic_auth=same_host,
                target_scheme=scheme,
            )

            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            target_path = current_url if (self._proxy_kind == "http" and scheme == "http") else path

            # Transparent reconnect if a pooled Keep-Alive socket was silently dropped by server
            for conn_try in range(2):
                conn, reused = self._get_conn(scheme, host, port, req_timeout)
                try:
                    conn.request(method, target_path, body=body, headers=req_headers)
                    resp = conn.getresponse()
                    break
                except (
                    http.client.RemoteDisconnected,
                    http.client.BadStatusLine,
                    BrokenPipeError,
                    ConnectionResetError,
                    TimeoutError,
                    socket.timeout,
                ):
                    self._drop_conn(key)
                    if not reused or conn_try == 1:
                        raise
                except Exception:
                    self._drop_conn(key)
                    raise

            status = resp.status
            ctype = resp.getheader("Content-Type", "") or ""
            location = resp.getheader("Location", "") or ""
            conn_hdr = (resp.getheader("Connection", "") or "").lower()

            if status in REDIRECT_HTTP_CODES and location:
                try:
                    resp.read(4096)
                except Exception:
                    self._drop_conn(key)
                if resp.will_close or "close" in conn_hdr:
                    self._drop_conn(key)
                else:
                    self._touch_conn(key)
                next_url = urllib.parse.urljoin(current_url, location.strip())
                validate_http_url(next_url)
                current_url = next_url
                if status == 303:
                    method = "GET"
                    body = None
                continue

            if status >= 400:
                err_raw = b""
                try:
                    err_raw = resp.read(1024)
                except Exception:
                    self._drop_conn(key)
                if resp.will_close or "close" in conn_hdr:
                    self._drop_conn(key)
                else:
                    self._touch_conn(key)
                err_text = err_raw.decode("utf-8", errors="replace")
                err_text = re.sub(r"<[^>]+>", " ", err_text)
                err_text = re.sub(r"\s+", " ", err_text).strip()[:160]
                raise HttpError(status, resp.reason, err_text)

            chunks: list[bytes] = []
            read_total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                read_total += len(chunk)
                if read_total > max_bytes:
                    self._drop_conn(key)
                    raise RuntimeError(f"Ответ сервера превышает лимит ({max_bytes // (1024 * 1024)} MB)")
                chunks.append(chunk)
            if resp.will_close or "close" in conn_hdr:
                self._drop_conn(key)
            else:
                self._touch_conn(key)
            return b"".join(chunks), ctype, current_url

        raise RuntimeError(f"Слишком много перенаправлений (> {MAX_REDIRECTS})")

    def get_bytes(
        self,
        url: str,
        headers: Optional[dict[str, str]] = None,
        retries: int = 2,
        max_bytes: int = MAX_TEXT_BYTES,
    ) -> tuple[bytes, str, str]:
        """GET with Keep-Alive reuse: up to 2 retries on 429/5xx, fail-fast on timeout."""
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                return self._request_once("GET", url, headers=headers, max_bytes=max_bytes)
            except HttpError as exc:
                last_exc = exc
                if exc.status in RETRYABLE_HTTP_CODES and attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
            except (TimeoutError, socket.timeout):
                # Do not burn another full timeout window; a 22s single timeout is faster and more reliable than 12s+12s
                raise
            except (OSError, http.client.HTTPException) as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                raise
        raise last_exc or RuntimeError("HTTP request failed")

    def get_text(self, url: str, headers: Optional[dict[str, str]] = None) -> tuple[str, str, str]:
        data, ctype, final_url = self.get_bytes(url, headers=headers, max_bytes=MAX_TEXT_BYTES)
        encoding = "utf-8"
        if "charset=" in ctype.lower():
            try:
                encoding = ctype.lower().split("charset=", 1)[1].split(";")[0].strip()
            except Exception:
                encoding = "utf-8"
        return data.decode(encoding, errors="replace"), ctype, final_url

    def get_json(self, url: str, headers: Optional[dict[str, str]] = None) -> dict:
        data, _, _ = self.get_bytes(
            url,
            headers={"Accept": "application/json", **(headers or {})},
            max_bytes=MAX_JSON_BYTES,
        )
        return json.loads(data.decode("utf-8", errors="replace"))

    def post_json(self, url: str, payload: dict, headers: Optional[dict[str, str]] = None) -> dict:
        body = json.dumps(payload).encode("utf-8")
        req_headers = {"Content-Type": "application/json", "Accept": "application/json", **(headers or {})}
        data, _, _ = self._request_once(
            "POST",
            url,
            headers=req_headers,
            body=body,
            timeout=max(self.timeout, 45.0),
            max_bytes=MAX_JSON_BYTES,
        )
        return json.loads(data.decode("utf-8", errors="replace"))

    def download_file(
        self,
        url: str,
        dest_path: Path,
        expected_format: str = "",
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        validator: Optional[Callable[[Path, str], tuple[bool, str]]] = None,
    ) -> int:
        """Stream URL to dest_path atomically with safe redirects, size cap, and optional format validation."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_suffix(dest_path.suffix + ".part")
        current_url = url
        origin_host = validate_http_url(url).hostname
        dl_timeout = max(self.timeout, 60.0)

        for dl_attempt in range(2):
            current_url = url
            try:
                resp = None
                key = ("", "", 0)
                for _ in range(MAX_REDIRECTS + 1):
                    parsed = validate_http_url(current_url)
                    scheme = parsed.scheme.lower()
                    host = parsed.hostname or ""
                    port = parsed.port or (443 if scheme == "https" else 80)
                    key = (scheme, host, port)
                    same_host = host.lower() == (origin_host or "").lower()
                    req_headers = self._build_headers(extra=None, include_basic_auth=same_host, target_scheme=scheme)
                    path = parsed.path or "/"
                    if parsed.query:
                        path = f"{path}?{parsed.query}"
                    target_path = current_url if (self._proxy_kind == "http" and scheme == "http") else path

                    for conn_try in range(2):
                        conn, reused = self._get_conn(scheme, host, port, dl_timeout)
                        try:
                            conn.request("GET", target_path, headers=req_headers)
                            resp = conn.getresponse()
                            break
                        except (
                            http.client.RemoteDisconnected,
                            http.client.BadStatusLine,
                            BrokenPipeError,
                            ConnectionResetError,
                            TimeoutError,
                            socket.timeout,
                        ):
                            self._drop_conn(key)
                            if not reused or conn_try == 1:
                                raise
                        except Exception:
                            self._drop_conn(key)
                            raise

                    assert resp is not None
                    location = resp.getheader("Location", "") or ""
                    conn_hdr = (resp.getheader("Connection", "") or "").lower()
                    if resp.status in REDIRECT_HTTP_CODES and location:
                        try:
                            resp.read(4096)
                        except Exception:
                            self._drop_conn(key)
                        if resp.will_close or "close" in conn_hdr:
                            self._drop_conn(key)
                        else:
                            self._touch_conn(key)
                        next_url = urllib.parse.urljoin(current_url, location.strip())
                        validate_http_url(next_url)
                        current_url = next_url
                        continue
                    if resp.status >= 400:
                        self._drop_conn(key)
                        raise HttpError(resp.status, resp.reason)
                    break
                else:
                    raise RuntimeError(f"Слишком много перенаправлений (> {MAX_REDIRECTS})")

                assert resp is not None
                total_header = resp.getheader("Content-Length", "") or ""
                total_size = int(total_header) if total_header.isdigit() else 0
                if total_size > MAX_DOWNLOAD_BYTES:
                    self._drop_conn(key)
                    raise RuntimeError(f"Файл слишком большой (> {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB)")

                total_written = 0
                with open(part_path, "wb") as fp:
                    while True:
                        if cancel_check and cancel_check():
                            self._drop_conn(key)
                            raise InterruptedError("Загрузка отменена пользователем")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > MAX_DOWNLOAD_BYTES:
                            self._drop_conn(key)
                            raise RuntimeError(f"Файл превысил лимит ({MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB)")
                        fp.write(chunk)
                        if progress_cb:
                            progress_cb(total_written, total_size)

                conn_hdr = (resp.getheader("Connection", "") or "").lower()
                if resp.will_close or "close" in conn_hdr:
                    self._drop_conn(key)
                else:
                    self._touch_conn(key)

                if total_written == 0:
                    raise RuntimeError("Сервер вернул пустой файл (0 байт)")

                if validator:
                    ok, reason = validator(part_path, expected_format)
                    if not ok:
                        raise RuntimeError(reason)

                part_path.replace(dest_path)
                return total_written
            except HttpError as exc:
                if part_path.exists():
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                if exc.status in RETRYABLE_HTTP_CODES and dl_attempt == 0:
                    time.sleep(1.5)
                    continue
                raise
            except Exception:
                if part_path.exists():
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                raise
        raise RuntimeError("Не удалось загрузить файл")
