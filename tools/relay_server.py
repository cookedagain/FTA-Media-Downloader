"""FTA region relay: a small authenticated HTTP proxy for a VPS in the
country your region-locked services are available in.

Usage (on the VPS, Python 3):
    python3 relay_server.py --port 8899 --user fta --token CHANGE_ME

Then, on your PC:
    fta relay add uk1 UK http://fta:CHANGE_ME@<vps-ip>:8899
    fta relay check uk1          # should report country=GB
    fta probe https://www.bbc.co.uk/iplayer/episode/...

Notes:
  - It is a plain forward proxy (HTTP CONNECT for HTTPS + absolute-URI HTTP).
    Nothing is stored or logged; it only relays bytes.
  - Open the port in the VPS firewall / security group.
  - Use a long random token; Basic auth is over plain TCP, so keep it to
    services you trust (or put the VPS behind a firewall you control).
  - Runs on any tiny VPS (1 vCPU is plenty); ~120 lines, no dependencies.
"""
from __future__ import annotations

import argparse
import base64
import select
import socket
import socketserver
import sys

MAX_HEADER = 64 * 1024


def _recv_until(sock, marker=b"\r\n\r\n", limit=MAX_HEADER):
    buf = b""
    while marker not in buf and len(buf) < limit:
        try:
            chunk = sock.recv(8192)
        except OSError:
            return b""
        if not chunk:
            return b""
        buf += chunk
    return buf


def _pipe(a, b):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 60)
            if not r:
                continue
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        return


class ProxyHandler(socketserver.BaseRequestHandler):
    auth_header = None  # bytes of the expected Proxy-Authorization value

    def handle(self):
        client = self.request
        raw = _recv_until(client)
        if not raw:
            return
        try:
            head, rest = raw.split(b"\r\n\r\n", 1)
        except ValueError:
            return
        lines = head.decode("latin-1").split("\r\n")
        if not lines:
            return
        req_line = lines[0].split()
        if len(req_line) < 3:
            self._reply(client, 400, "Bad Request")
            return
        method, target, version = req_line[0], req_line[1], req_line[2]
        headers = []
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers.append((k.strip(), v.strip()))

        # auth check
        if self.auth_header:
            got = ""
            for k, v in headers:
                if k.lower() == "proxy-authorization":
                    got = v
                    break
            if got != self.auth_header:
                self._reply(client, 407, "Proxy Authentication Required",
                            extra=b"Proxy-Authenticate: Basic realm=\"fta\"\r\n")
                return

        if method.upper() == "CONNECT":
            self._connect(client, target)
        else:
            self._forward(client, method, target, version, headers, rest)

    def _reply(self, sock, code, text, extra=b""):
        try:
            sock.sendall(("HTTP/1.1 %d %s\r\nConnection: close\r\n%sContent-Length: 0\r\n\r\n"
                          % (code, text, extra.decode("latin-1"))).encode("latin-1"))
        except OSError:
            pass

    def _connect(self, client, target):
        if target.startswith("["):
            host, _, rest = target.partition("]")
            host = host[1:]
            port = rest[1:] if rest.startswith(":") else "443"
        elif ":" in target:
            host, _, port = target.rpartition(":")
        else:
            host, port = target, "443"
        try:
            port = int(port)
        except ValueError:
            self._reply(client, 400, "Bad Request")
            return
        try:
            upstream = socket.create_connection((host, port), timeout=20)
        except OSError:
            self._reply(client, 502, "Bad Gateway")
            return
        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _pipe(client, upstream)
        finally:
            try:
                upstream.close()
            except OSError:
                pass

    def _forward(self, client, method, target, version, headers, rest):
        import urllib.parse
        u = urllib.parse.urlsplit(target)
        if not u.hostname:
            self._reply(client, 400, "Bad Request")
            return
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        try:
            upstream = socket.create_connection((host, port), timeout=20)
        except OSError:
            self._reply(client, 502, "Bad Gateway")
            return
        out = ["%s %s %s" % (method, path, version or "HTTP/1.1")]
        for k, v in headers:
            if k.lower() in ("proxy-authorization", "proxy-connection", "connection"):
                continue
            out.append("%s: %s" % (k, v))
        out.append("Connection: close")
        try:
            upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + rest)
            while True:
                data = upstream.recv(65536)
                if not data:
                    break
                client.sendall(data)
        except OSError:
            pass
        finally:
            try:
                upstream.close()
            except OSError:
                pass


class ThreadingProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main(argv=None):
    ap = argparse.ArgumentParser(description="FTA region relay (tiny HTTP proxy)")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--user", default="fta")
    ap.add_argument("--token", required=True, help="password/token clients must send")
    args = ap.parse_args(argv)
    token = base64.b64encode(("%s:%s" % (args.user, args.token)).encode()).decode()
    ProxyHandler.auth_header = "Basic " + token
    print("FTA relay listening on %s:%d (user %s)" % (args.bind, args.port, args.user), flush=True)
    with ThreadingProxy((args.bind, args.port), ProxyHandler) as srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
