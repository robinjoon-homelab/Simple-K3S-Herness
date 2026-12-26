"""실제 Traefik과 Alloy를 로컬 루프백에서만 실행해 합성 요청을 확인한다."""

import http.client
import http.server
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import tempfile
import threading
import time

from tests.test_traefik_policy import parse_yaml_documents, RESOURCES, ROOT


# 로컬 가상 서버에서만 사용하는 분류 표본이다.
CASES = [
    ("/.git/HEAD", "/.git/HEAD", "git_head", 2, "sensitive"),
    ("/.git/config", "/.git/config", "git_config", 2, "sensitive"),
    ("/.git/Sample", "/.git/:unknown", "git_path", 1, "sensitive"),
    ("/.env.local", "/.env.local", "env_variant", 1, "sensitive"),
    ("/.env.backup", "/.env.backup", "env_variant", 1, "sensitive"),
    ("/.env.Sample", "/.env:unknown", "env_prefix", 1, "sensitive"),
    ("/backup-Sample.zip", "/backup:file.zip", "backup_prefix", 1, "sensitive"),
    ("/backup.tar.gz", "/backup.tar.gz", "backup_name", 1, "sensitive"),
    ("/api/Sample.sql.gz", "/api/:file.sql.gz", "backup_extension", 2, "sensitive"),
    ("/api/users/567891/2e3be231-f1dc-49ce-a101-3b998ea64dae", "/api/users/:number/:uuid", "api", 1, "api"),
    ("/.github/Sample", "/:unknown/:unknown", "none", 0, "other"),
    ("/administrator/healthcare", "/:unknown/:unknown", "none", 0, "other"),
    ("/backupGuide", "/backup:unknown", "backup_prefix", 1, "other"),
    ("/assets/Sample.png", "/assets/:file.png", "none", 0, "other"),
    ("/.well-known/security.txt", "/.well-known/security.txt", "none", 0, "other"),
    ("/robots.txt", "/robots.txt", "none", 0, "other"),
]


PATHS = [
    ("/Docs/Report%20Q1.pdf?code=FAKE", "/Docs/Report%20Q1.pdf"),
    ("/docs/%22quoted%22/%ED%95%9C%EA%B8%80/%23link", "/docs/%22quoted%22/%ED%95%9C%EA%B8%80/%23link"),
    ("/auth/token/FAKE/ok", "/auth/token/[redacted]/ok"),
    ("/password/reset/FAKE", "/password/reset/[redacted]"),
    ("/auth/verify/FAKE", "/auth/verify/[redacted]"),
    ("/reset-password/FAKE", "/reset-password/[redacted]"),
    ("/test/access_token=FAKE", "/test/access_token=[redacted]"),
    ("/login/%70assword/FAKE", "/login/password/[redacted]"),
    ("/test/ghp_FAKE", "/test/[redacted]"),
    ("/test/eyJabc.FAKE.xyz", "/test/[redacted]"),
    ("/" + "z"*4100, "/" + "z"*4095),
]


class Backend(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.parents.append(self.headers.get("Traceparent"))
        assert not self.headers.get("Tracestate") and not self.headers.get("Baggage")
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", "dummy=FAKE")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Accept") != "text/event-stream":
            self.send_response(302)
            self.send_header("Location", "/login?next=FAKE")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"first\n")
        self.wfile.flush()
        self.server.flushed = self.server.resume.wait(3)
        self.wfile.write(b"last\n")

    def log_message(self, *args):
        pass


def check_http():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 19881), Backend) as backend:
        backend.parents = []
        backend.resume = threading.Event()
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        plain = http.client.HTTPConnection("127.0.0.1", 19880, timeout=4)
        plain.request("GET", "/actuator/health", headers={"Host": "localhost"})
        assert plain.getresponse().status == 301
        # 자체 서명 인증서를 쓰는 로컬 테스트 서버에만 연결한다.
        def request(method, path, data=None, host="localhost", **headers):
            conn = http.client.HTTPSConnection("127.0.0.1", 19882, timeout=5,
                                               context=ssl._create_unverified_context())
            conn.request(method, path, data, {"Host": host, "Traceparent": "00-" + "1"*32 + "-" + "2"*16 + "-01", "Baggage":"FAKE", "Tracestate":"FAKE", **headers})
            return conn.getresponse()

        assert request("GET", "/FAKE", host="unknown.invalid").status == 404
        for path, *_ in CASES + PATHS:
            reply = request("GET", path)
            assert reply.status == 302 and reply.getheader("Location") == "/login?next=FAKE"
            assert reply.read() == b"ok"
        for size in (42, 1024 * 1024):
            data = b'{"password":"FAKE"}' + b" " * size
            reply = request("POST", "/api/Sample?page=FAKE", data, Authorization="Bearer FAKE",
                            **{"Content-Type": "application/json"})
            assert reply.status == 201 and reply.read() == data
            assert reply.getheader("Set-Cookie") == "dummy=FAKE"
        malformed = request("PUT", "/.env/Sample?key=%ZZ", b"", **{"X-HTTP-Method-Override": "FAKE"})
        assert malformed.status == 501
        malformed.read()
        reply = request("GET", "/admin/Sample?token=FAKE", Accept="text/event-stream")
        assert reply.readline() == b"first\n" and not backend.resume.is_set()
        backend.resume.set()
        assert reply.read() == b"last\n"
        assert backend.flushed
        assert len(set(backend.parents)) == 2 and all(re.fullmatch("00-[a-f0-9]{32}-[a-f0-9]{16}-01", v) for v in backend.parents)
        backend.shutdown()
        return backend.parents


def check(directory):
    values = parse_yaml_documents(RESOURCES.read_text())[1]["spec"]["valuesContent"]
    (directory / "values.yaml").write_text(values)
    rendered = subprocess.check_output([
        "helm", "template", "traefik", os.environ["TRAEFIK_POLICY_TEST_CHART"],
        "-n", "kube-system", "-f", str(directory / "values.yaml"),
    ], text=True)
    objects = [o for o in parse_yaml_documents(rendered) if o]
    deployment, = [o for o in objects if o["kind"] == "Deployment"]
    args = deployment["spec"]["template"]["spec"]["containers"][0]["args"]
    flags = [a for a in args if a.startswith(("--accesslog", "--experimental.", "--entryPoints.web."))]
    flags = [a for a in flags if ".address=" not in a]
    target = directory / "plugins-local/src/homelab.local/observe"
    target.mkdir(parents=True)
    for obj in objects:
        if obj["kind"] != "ConfigMap":
            continue
        data = obj["data"]
        if "observe.go" in data:
            for name, content in data.items():
                (target / name).write_text(content)
        if "config.yml" in data:
            (directory / "file.yml").write_text(data["config.yml"] + """
  routers:
    local:
      rule: Host(`localhost`)
      service: local
      entryPoints: [websecure]
  services:
    local:
      loadBalancer:
        servers:
          - url: http://127.0.0.1:19881
""")
    proc = subprocess.Popen([
        os.environ["TRAEFIK"], "--global.checknewversion=false", "--global.sendanonymoususage=false",
        "--entrypoints.web.address=127.0.0.1:19880", "--entrypoints.websecure.address=127.0.0.1:19882",
        "--entrypoints.websecure.http.tls=true", "--entrypoints.websecure.http.middlewares=security-observation@file",
        "--providers.file.filename=file.yml", *flags,
    ], cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    captured = []
    reader = threading.Thread(target=lambda: captured.extend(proc.stdout))
    reader.start()
    try:
        time.sleep(2)
        parents = check_http()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        reader.join()
        lines = "".join(captured)
    assert "fake" not in lines.lower()
    (directory / "synthetic").write_text(lines)
    config = (ROOT / "infrastructure/monitoring/config.alloy").read_text()
    process = config[config.index('loki.process "infra"'):].replace("loki.write.nas.receiver", "loki.echo.test.receiver")
    process = process.replace("discovery.relabel.source_apps.output", "[]")
    (directory / "test.alloy").write_text(process + '''
loki.echo "test" {}
loki.source.file "test" {
    targets = [{"__path__" = "''' + str(directory / "synthetic") + '''", "job" = "traefik"}]
    forward_to = [loki.process.infra.receiver]
}
''')
    proc = subprocess.Popen([os.environ["ALLOY"], "run", "--disable-reporting",
                             "--server.http.listen-addr=127.0.0.1:19877", "--storage.path=data", "test.alloy"],
                            cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    captured = []
    reader = threading.Thread(target=lambda: captured.extend(proc.stdout))
    reader.start()
    time.sleep(2)
    proc.terminate()
    proc.wait(timeout=8)
    reader.join()
    output = "".join(captured)
    assert "FAKE" not in output
    labels = [json.loads(m) for m in re.findall(r' labels=(".*?") entry=', output)]
    assert sum('kind="security"' in x for x in labels) == 5 + (len(CASES) + len(PATHS))
    assert sum('kind="access"' in x for x in labels) == 6 + (len(CASES) + len(PATHS))
    assert all("TraceId" not in x and "ClientHost" not in x for x in labels)
    entries = [json.loads(json.loads(m)) for m in re.findall(r' entry=(".*?") entry_timestamp=', output)]
    access = [e for e in entries if e["kind"] == "access"]
    events = [e for e in entries if e["kind"] == "security"]
    assert sorted(r["DownstreamStatus"] for r in access) == [200, 201, 201, 301] + [302] * (len(CASES) + len(PATHS)) + [404, 501]
    assert len(events) == 5 + (len(CASES) + len(PATHS))
    redirects = [e for e in events if e["DownstreamStatus"] == 302]
    assert all("RequestPath" not in x for x in labels)
    assert all("RequestPath" not in r for r in access)
    by_path = {e["RequestPath"]: e for e in redirects}
    assert sorted(e["RequestPath"] for e in redirects) == sorted([c[0] for c in CASES] + [p[1] for p in PATHS])
    for _, expected in PATHS:
        assert by_path[expected]["PathRedacted"] == ("[redacted]" in expected)
        assert by_path[expected]["PathTruncated"] == (len(expected) == 4096)
    assert sorted((e["PathShape"], e["PathRule"], e["PathSegment"], e["PathClass"]) for e in [by_path[c[0]] for c in CASES]) == sorted(c[1:] for c in CASES)
    assert all(e["RedirectClass"] == "login" and e["ContentClass"] == "html"
               and e["ResponseBytes"] == 2 for e in redirects)
    assert any(e.get("RedirectClass") == "https_upgrade" and e["DownstreamStatus"] == 301 for e in events)
    assert all(e["OriginStatus"] == 302 for e in access if e["DownstreamStatus"] == 302)
    assert all("ResponseBytes" not in e for e in events if e["ResponseBody"] == "stream")
    assert len({r["TraceId"] for r in access}) == len(access)
    for r in access:
        assert re.fullmatch("[0-9a-f]{32}", r["TraceId"]) and r["TraceId"] != "1"*32
        paired = [e for e in events if e["TraceId"] == r["TraceId"]]
        assert len(paired) == int(r["RouteMatched"])
        if paired:
            assert paired[0]["SpanId"] == r["SpanId"] and len(r["SpanId"]) == 16
    assert set(parents) == {"00-"+e["TraceId"]+"-"+e["SpanId"]+"-01"
                            for e in events if e["RequestMethod"] == "POST"}
    assert all(r["StartUTC"] and abs(time.time()*1000-r["StartMs"]) < 30000 for r in access)
    assert all(abs(r["DurationMs"] - r["Duration"]/1e6) < 0.001 for r in access)
    assert all(e["StartedAt"] for e in events)
    assert any(e["PathClass"] == "sensitive" and e["QueryClass"] == "invalid"
               and e["RequestHeaders"] == "method_override" for e in events)
    assert any(r["DownstreamStatus"] == 404 and not r["RouteMatched"] for r in access)
    assert any(e["EntryPointName"] == "web" and e["PathClass"] == "health" for e in events)
    assert any(e["PathClass"] == "admin" and e["RequestBody"] == "stream" for e in events)
    posts = [e for e in events if e["RequestMethod"] == "POST"]
    assert len(posts) == 2 and all(e["EntryPointName"] == "websecure" for e in posts)
    assert all(e["RequestBody"] == e["ResponseBody"] == "credential" for e in posts)
    assert sorted(e["ResponseBytes"] for e in posts) == [42 + 19, 1024 * 1024 + 19]
    assert all(e["ContentClass"] == "json" and e["RedirectClass"] == "none" for e in posts)
    assert all(e["PathShape"] == "/api/:unknown" and e["QueryClass"] == "pagination" for e in posts)
    assert all(e["RequestHeaders"] == "bearer_auth" and e["ResponseHeaders"] == "cookie_without_httponly" for e in posts)
    assert sorted(e["RequestTruncated"] for e in posts) == [False, True]
    assert sorted(e["ResponseTruncated"] for e in posts) == [False, True]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
