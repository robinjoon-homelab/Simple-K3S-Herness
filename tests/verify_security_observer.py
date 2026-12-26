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
        for size in (42, 1024 * 1024):
            data = b'{"password":"FAKE"}' + b" " * size
            reply = request("POST", "/api/FAKE?page=FAKE", data, Authorization="Bearer FAKE",
                            **{"Content-Type": "application/json"})
            assert reply.status == 201 and reply.read() == data
            assert reply.getheader("Set-Cookie") == "dummy=FAKE"
        malformed = request("PUT", "/.env/FAKE?key=%ZZ", b"", **{"X-HTTP-Method-Override": "FAKE"})
        assert malformed.status == 501
        malformed.read()
        reply = request("GET", "/admin/FAKE?token=FAKE", Accept="text/event-stream")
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
    try:
        time.sleep(2)
        parents = check_http()
    finally:
        proc.terminate()
        lines = proc.communicate(timeout=10)[0]
    assert "FAKE" not in lines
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
    time.sleep(2)
    proc.terminate()
    output = proc.communicate(timeout=8)[0]
    assert "FAKE" not in output
    labels = [json.loads(m) for m in re.findall(r' labels=(".*?") entry=', output)]
    assert sum('kind="security"' in x for x in labels) == 5
    assert sum('kind="access"' in x for x in labels) == 6
    assert all("TraceId" not in x and "ClientHost" not in x for x in labels)
    entries = [json.loads(json.loads(m)) for m in re.findall(r' entry=(".*?") entry_timestamp=', output)]
    access = [e for e in entries if e["kind"] == "access"]
    events = [e for e in entries if e["kind"] == "security"]
    assert sorted(r["DownstreamStatus"] for r in access) == [200, 201, 201, 301, 404, 501]
    assert len(events) == 5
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
    assert all(e["PathShape"] == "/api/:masked" and e["QueryClass"] == "pagination" for e in posts)
    assert all(e["RequestHeaders"] == "bearer_auth" and e["ResponseHeaders"] == "cookie_without_httponly" for e in posts)
    assert sorted(e["RequestTruncated"] for e in posts) == [False, True]
    assert sorted(e["ResponseTruncated"] for e in posts) == [False, True]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
