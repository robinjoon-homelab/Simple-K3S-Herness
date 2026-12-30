"""합성 입력으로 Alloy 감사, 중복 제거 및 출발지 후보 판정을 검사한다."""

import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from tests.test_monitoring import CONFIG


def check(directory):
    code = 'loki.echo "test" {}\n'
    code += CONFIG[CONFIG.index('loki.process "safe"'):CONFIG.index('loki.write "nas"')]
    code += CONFIG[CONFIG.index('loki.process "audit"'):CONFIG.index('discovery.relabel "infra_logs"')]
    code += CONFIG[CONFIG.index('loki.process "infra"'):]
    code = code.replace('loki.write.nas.receiver', 'loki.echo.test.receiver')
    # 같은 Pod의 여러 포트와 서로 다른 앱이 같은 주소로 관측된 경우를 구분한다.
    targets = [("example", 1), ("example", 1), ("other", 2), ("old", 3), ("new", 3)]
    source = [f'{{"service"="{app}", "namespace"="{app}", "__meta_kubernetes_pod_ip"="192.0.2.{ip}"}}'
              for app, ip in targets]
    code = code.replace('discovery.relabel.apps.output', "[" + ", ".join(source) + "]")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    access = dict(kind="access", StartedAt=now, TraceId="a"*32, SpanId="b"*16, ParentSpanId="c"*16,
                  RequestMethod="GET", RequestHost="example.org", SourceIP="192.0.2.1", Signal="xss",
                  DestinationIP="192.0.2.2", DurationMs=15, RequestContentSize=2, DownstreamContentSize=7,
                  DownstreamStatus=200, extra="FAKE")
    legacy = "info http.method=GET http.host=example.org http.version=HTTP/2 http.status=201 duration=5ms"
    cases = [
        ("safe", "sms", [json.dumps(dict(event="sms_audit", action="secret_read", outcome="denied",
                                        status=403, caller="agent", extra="FAKE")), "password=FAKE login failed"]),
        ("audit", "argocd", [json.dumps({"grpc.service": "session.SessionService", "grpc.method": "Create",
                                         "grpc.code": "OK", "other": "FAKE"}),
                               json.dumps({"grpc.service": "session.SessionService", "grpc.method": "GetUserInfo",
                                           "grpc.code": "OK", "other": "FAKE"}),
                               json.dumps({"login.type": "sso", "msg": "Web login successful", "claims": "FAKE"}),
                               json.dumps({"login.type": "sso", "msg": "Login failed", "error": "FAKE"}),
                               json.dumps({"login.type": "local", "msg": "Login failed", "username": "FAKE"}), "FAKE"]),
        ("audit", "postgresql", [json.dumps({"record": {"sql_state_code": "28P01", "message": "FAKE"}})]),
        ("audit", "sshd", ["Accepted publickey for FAKE", "Failed password for FAKE", "FAKE"]),
        ("audit", "sudo", ["pam_unix(sudo:session): session opened for FAKE", "FAKE"]),
        ("infra", "central-egress", [legacy]),
        ("infra", "central-egress", [legacy, json.dumps(access),
                                     json.dumps(dict(access, SourceIP="192.0.2.2")),
                                     json.dumps(dict(access, SourceIP="192.0.2.3")),
                                     json.dumps(dict(access, SourceIP="192.0.2.4")),
                                     json.dumps(dict(access, StartedAt="2020-01-01T00:00:00Z"))]),
    ]
    for i, (receiver, service, lines) in enumerate(cases):
        path = directory / str(i)
        path.write_text("\n".join(lines)+"\n")
        labels = {"__path__": str(path), "service": service, "job": service}
        if i == len(cases)-1:
            labels["gateway_format"] = "json"
        target = ", ".join(f'{json.dumps(k)} = {json.dumps(v)}' for k, v in labels.items())
        code += f'''loki.source.file "input{i}" {{
            targets = [{{{target}}}]
            forward_to = [loki.process.{receiver}.receiver]
        }}
'''
    (directory / "test.alloy").write_text(code)
    proc = subprocess.Popen([os.environ["ALLOY"], "run", "--disable-reporting",
                             "--server.http.listen-addr=127.0.0.1:19877", "--storage.path=data", "test.alloy"],
                            cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(2)
    proc.terminate()
    output = proc.communicate(timeout=8)[0]
    assert "FAKE" not in output
    labels = [json.loads(m) for m in re.findall(r' labels=(".*?") entry=', output)]
    assert sum('kind="audit"' in x for x in labels) == 10
    assert sum('kind="access"' in x for x in labels) == 6
    assert sum('event="sms_audit"' in x for x in labels) == 1
    assert all("TraceId" not in x and "SourceIP" not in x for x in labels)
    rows = [json.loads(json.loads(m)) for m in re.findall(r' entry=(".*?") entry_timestamp=', output)]
    audit = [r for r in rows if r["kind"] == "audit"]
    assert sorted(r["Action"] for r in audit) == ["Create", "GetUserInfo", "auth", "authentication", "login", "login", "login", "login", "secret_read", "sudo"]
    assert sorted(r["Result"] for r in audit if r["Action"] == "login") == ["failure", "failure", "success", "success"]
    assert len(rows) == 16
    current = {r["SourceIP"]: r for r in rows if r.get("StartedAt") == now}
    for suffix, name in [(1, "example"), (2, "other"), (3, "unknown"), (4, "unknown")]:
        row = current[f"192.0.2.{suffix}"]
        assert row["SourceApp"] == name
        assert row["SourceAttribution"] == ("unknown" if name == "unknown" else "live_ip_candidate")
    old, = [r for r in rows if r.get("StartedAt", "").startswith("2020")]
    assert old["SourceApp"] == old["SourceAttribution"] == "unknown"
    assert all(r["Signal"] == "xss" and "StartMs" in r for r in rows if "SourceIP" in r)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
