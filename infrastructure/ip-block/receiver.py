"""Grafana 경보 웹훅을 받아 의심 IP를 차단 목록에 넣고, 기한이 지난 차단을 뺀다.

목록을 조회하거나 차단을 푸는 기능은 두지 않는다. 해제는 tools/ip_block.py가 맡는다.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import blocklist

HOME_HOST = "homelab.robinjoon.xyz"
ALERT_NAME = "의심 IP 자동 차단"
THRESHOLD = 3
PATH = "/grafana"
SIGNATURE_HEADER = "X-Grafana-Alerting-Signature"
TIMESTAMP_HEADER = "X-Grafana-Alerting-Timestamp"
MAX_SKEW = 300
MAX_BODY = 256 * 1024
MIN_KEY = 32
KEY_FILE = Path("/etc/webhook/hmac-secret")
ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def log(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


class Home:
    """마지막으로 조회에 성공한 홈 공인 주소. 한 번도 성공하지 못했으면 None이다."""

    def __init__(self, resolve=socket.getaddrinfo):
        self.resolve = resolve
        self.networks = None

    def refresh(self):
        try:
            answers = self.resolve(HOME_HOST + ".", 443, type=socket.SOCK_STREAM)
        except OSError:
            answers = []
        found = {blocklist.normalize(answer[4][0]) for answer in answers}
        # 홈의 기기는 IPv6 /64 안에서 서로 다른 주소를 쓴다.
        networks = {ipaddress.ip_network((ip, 32 if ip.version == 4 else 64), strict=False)
                    for ip in found if ip.is_global}
        if networks:
            self.networks = networks
        else:
            log("home_lookup_failed", using_last=self.networks is not None)
        return self.networks


class ApiStore:
    """자기 namespace의 IngressRoute 하나만 읽고 쓴다."""

    base = f"/apis/traefik.io/v1alpha1/namespaces/{blocklist.NAMESPACE}"

    def call(self, method, path, body=None):
        conn = http.client.HTTPSConnection(
            os.environ["KUBERNETES_SERVICE_HOST"], int(os.environ["KUBERNETES_SERVICE_PORT"]), timeout=5,
            context=ssl.create_default_context(cafile=str(ACCOUNT / "ca.crt")))
        try:
            conn.request(method, self.base + path, body and json.dumps(body), {
                "Authorization": "Bearer " + (ACCOUNT / "token").read_text().strip(),
                "Content-Type": "application/json",
            })
            reply = conn.getresponse()
            data = reply.read()
        finally:
            conn.close()
        if reply.status == 409:
            raise blocklist.Conflict
        if reply.status == 404 and method == "GET":
            return None
        if reply.status >= 300:
            raise OSError(f"Kubernetes API {method} {reply.status}")
        return json.loads(data)

    def read(self):
        return self.call("GET", f"/ingressroutes/{blocklist.NAME}")

    def write(self, obj):
        if "resourceVersion" in obj["metadata"]:
            self.call("PUT", f"/ingressroutes/{blocklist.NAME}", obj)
        else:
            self.call("POST", "/ingressroutes", obj)

    def denies(self):
        return self.call("GET", f"/middlewares/{blocklist.MIDDLEWARE}") is not None


def verified(headers, body, key, now):
    timestamp = headers.get(TIMESTAMP_HEADER, "")
    if not (timestamp.isascii() and timestamp.isdigit()) or abs(now - int(timestamp)) > MAX_SKEW:
        return False
    expected = hmac.new(key, timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), headers.get(SIGNATURE_HEADER, "").encode("utf-8", "replace"))


def suspects(payload):
    """차단 규칙이 보낸 발생 경보에서 주소와 건수만 꺼낸다."""
    for alert in payload["alerts"]:
        labels = alert["labels"]
        # 데이터 조회 오류 경보도 원래 라벨을 달고 오므로 이름과 건수를 함께 확인한다.
        if alert["status"] != "firing" or labels.get("alertname") != ALERT_NAME:
            continue
        count = (alert.get("values") or {}).get("A")
        if not isinstance(count, (int, float)) or count < THRESHOLD:
            log("ignored", why="count")
            continue
        try:
            yield blocklist.normalize(labels.get("ClientHost", "")), int(count)
        except ValueError:
            log("ignored", why="address")


def handle(payload, store, home, now):
    found = list(suspects(payload))
    if not found:
        return []
    networks = home.refresh()

    def change(state):
        removed = blocklist.prune(state, now, networks)
        return removed + [(blocklist.block(state, ip, f"의심 경로 {count}건/10분", now, networks), str(ip))
                          for ip, count in found]

    events = blocklist.update(store, change)
    for event, ip in events:
        log(event, ip=ip)
    return events


def reconcile(store, home, now):
    networks = home.refresh()
    for event, ip in blocklist.update(store, lambda state: blocklist.prune(state, now, networks)):
        log(event, ip=ip)
    if not store.denies():
        log("middleware_missing", effect="차단이 적용되지 않음")


class Receiver(BaseHTTPRequestHandler):
    timeout = 5

    # 원본 요청과 헤더는 로그에 남기지 않는다.
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != PATH:
            return self.send_error(404)
        size = self.headers.get("Content-Length", "")
        if not (size.isascii() and size.isdigit()) or self.headers.get("Transfer-Encoding"):
            return self.send_error(411)
        if int(size) > MAX_BODY:
            return self.send_error(413)
        body = self.rfile.read(int(size))
        try:
            key = KEY_FILE.read_bytes().strip()
        except OSError:
            key = b""
        if len(key) < MIN_KEY:
            log("key_unusable")
            return self.send_error(503)
        if not verified(self.headers, body, key, time.time()):
            log("signature_rejected")
            return self.send_error(401)
        try:
            handle(json.loads(body), self.server.store, self.server.home, datetime.now(timezone.utc))
        except (AttributeError, KeyError, TypeError, ValueError):
            log("payload_invalid")
            return self.send_error(400)
        except (OSError, http.client.HTTPException, blocklist.Conflict, blocklist.StateError) as error:
            # 2xx가 아니면 Grafana가 다음 그룹 간격에 다시 보낸다.
            log("update_failed", error=type(error).__name__)
            return self.send_error(503)
        self.send_response(204)
        self.end_headers()


class Server(HTTPServer):
    def __init__(self, address, store, home):
        self.store, self.home = store, home
        super().__init__(address, Receiver)

    def handle_error(self, request, address):
        log("request_failed")


if __name__ == "__main__":
    api, home = ApiStore(), Home()
    threading.Thread(target=Server(("0.0.0.0", 8080), api, home).serve_forever, daemon=True).start()
    while True:
        try:
            reconcile(api, home, datetime.now(timezone.utc))
        except (OSError, ValueError, http.client.HTTPException, blocklist.Conflict, blocklist.StateError) as error:
            log("reconcile_failed", error=type(error).__name__)
        time.sleep(60)
