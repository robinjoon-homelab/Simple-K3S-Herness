"""OTLP/HTTP protobuf를 받아 허용된 필드만 NAS Loki에 쓴다."""
import base64
from collections import Counter
import http.client
import json
import re
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from db_shape import summarize
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

APP = r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?"
POD = re.compile(rf"({APP})-[a-z0-9]{{8,10}}-[a-z0-9]{{5}}")
# 공통 Chart가 만드는 앱의 Service 주소와 공개 주소만 남긴다.
APP_PEER = re.compile(rf"(?P<app>{APP})-web\.(?P=app)\.svc(?:\.cluster\.local)?|{APP}\.homelab\.robinjoon\.xyz")
PEERS = {
    "api.github.com", "raw.githubusercontent.com", "github.com", "api.notion.com",
    "api.openai.com", "api.anthropic.com", "llm.internal", "oauth2.googleapis.com",
    "accounts.google.com", "www.googleapis.com", "generativelanguage.googleapis.com",
    "shared-db-rw.database-system.svc.cluster.local",
}
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}
DB_OPS = set("SELECT INSERT UPDATE DELETE MERGE CALL EXECUTE BEGIN COMMIT ROLLBACK SET SHOW WITH CREATE DROP ALTER TRUNCATE COPY EXPLAIN BATCH SAVEPOINT RELEASE".split())
KINDS = {1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}
LABELS = {"job": "app-traces", "cluster": "k3s"}


def attributes(items):
    return {item.key: item.value.string_value or item.value.int_value for item in items}


def from_app(service, pod):
    """앱 이름을 목록으로 두지 않는다. 이름 형식과, Pod 이름이 그 앱의 Deployment에서 나왔는지만 본다."""
    match = POD.fullmatch(pod) if isinstance(pod, str) else None
    return match is not None and match[1] == service


def allowed_peer(peer):
    return isinstance(peer, str) and (peer in PEERS or APP_PEER.fullmatch(peer) is not None)


def project(service, pod, span):
    start, end = span.start_time_unix_nano, span.end_time_unix_nano
    if (len(span.trace_id) != 16 or not any(span.trace_id)
            or len(span.span_id) != 8 or not any(span.span_id)
            or len(span.parent_span_id) not in (0, 8) or not 0 < start <= end):
        return None
    seconds, ns = divmod(start, 10**9)
    a = attributes(span.attributes)
    kind = KINDS.get(span.kind, "INTERNAL")
    method = a.get("http.request.method") or a.get("http.method")
    status = a.get("http.response.status_code") or a.get("http.status_code")
    peer = a.get("server.address") or a.get("net.peer.name")
    db = a.get("db.operation.name") or a.get("db.operation")
    is_db = db or a.get("db.system.name") or a.get("db.system")
    operation = (db if db in DB_OPS else "DB") if is_db else (
        method if method in METHODS else "HTTP" if method else kind
    )
    shape, fingerprint = summarize(a.get("db.query.text") or a.get("db.statement"), db)
    return {
        "TraceId": span.trace_id.hex(), "SpanId": span.span_id.hex(),
        "ParentSpanId": span.parent_span_id.hex() if any(span.parent_span_id) else "",
        "StartedAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{ns:09d}Z",
        "StartMs": start / 1e6, "DurationMs": (end - start) / 1e6,
        "SpanKind": kind, "Service": service, "Pod": pod, "Operation": operation,
        "Peer": peer if allowed_peer(peer) else "database" if is_db else "external" if kind == "CLIENT" and method else "",
        "DbOperation": operation if is_db else "",
        "DbShape": shape, "DbFingerprint": fingerprint,
        "HttpStatus": status if isinstance(status, int) and 100 <= status <= 599 else 0,
        "Status": {1: "OK", 2: "ERROR"}.get(span.status.code, "UNSET"),
    }


def records(body):
    for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
        attrs = attributes(resource.resource.attributes)
        service, pod = attrs.get("service.name"), attrs.get("k8s.pod.name")
        if not from_app(service, pod):
            continue
        for scope in resource.scope_spans:
            for span in scope.spans:
                row = project(service, pod, span)
                if row:
                    yield row


def push(rows):
    now = time.time_ns()
    values = [[str(now + i), json.dumps(row, separators=(",", ":"))] for i, row in enumerate(rows)]
    data = json.dumps({"streams": [{"stream": LABELS, "values": values}]}).encode()
    auth = base64.b64encode(b"alloy:" + Path("/etc/nas/password").read_bytes().strip()).decode()
    conn = http.client.HTTPSConnection("192.168.0.222", 18443, timeout=3, context=TLS)
    try:
        conn.request("POST", "/loki/api/v1/push", data, {
            "Authorization": "Basic " + auth, "Content-Type": "application/json",
        })
        if conn.getresponse().status != 204:
            raise OSError
    finally:
        conn.close()


counts = Counter()
counts_lock = threading.Lock()
last_report = 0


def report(rows):
    # 성공 여부는 앱별 건수로만 확인한다.
    global last_report
    with counts_lock:
        for row in rows:
            kind = "DB" if row["DbOperation"] else row["SpanKind"]
            counts[row["Service"] + "." + kind] += 1
        if time.monotonic() - last_report >= 60:
            print(json.dumps(dict(counts)), flush=True)
            last_report = time.monotonic()


class Receiver(BaseHTTPRequestHandler):
    # 원본 요청, 경로, 예외는 로그에 기록하지 않는다.
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/traces" or self.headers.get_content_type() != "application/x-protobuf":
            return self.send_error(400)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024**2 or self.headers.get("Transfer-Encoding"):
                return self.send_error(413)
            rows = list(records(self.rfile.read(size)))
            if rows:
                push(rows)
                report(rows)
        except (DecodeError, ValueError):
            return self.send_error(400)
        except (OSError, http.client.HTTPException):
            print("trace delivery failed", flush=True)
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", "0")
        self.end_headers()


class Server(ThreadingHTTPServer):
    slots = threading.BoundedSemaphore(6)

    def process_request(self, request, address):
        request.settimeout(5)
        self.slots.acquire()
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        print("trace request failed", flush=True)


if __name__ == "__main__":
    TLS = ssl.create_default_context(cafile="/config/nas-ca.crt")
    Server(("0.0.0.0", 4318), Receiver).serve_forever()
