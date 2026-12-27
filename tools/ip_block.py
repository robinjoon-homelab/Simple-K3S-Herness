#!/usr/bin/env python3
"""자동 차단 목록을 보고 푸는 운영자용 CLI. kubectl로 Kubernetes API에 직접 접근한다."""
import argparse
import json
import re
import subprocess
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infrastructure/ip-block"))
import blocklist

RESOURCE = "ingressroutes.traefik.io"
FIXED = ("kube-system", "platform-blocked-clients")


def fail(message):
    sys.stdout.flush()
    print(f"오류: {message}", file=sys.stderr)
    raise SystemExit(1)


class KubectlStore:
    def __init__(self, context):
        self.context = context

    def run(self, *args, data=None):
        try:
            result = subprocess.run(["kubectl", "--context", self.context, "--request-timeout=10s", *args],
                                    input=data, text=True, capture_output=True)
        except FileNotFoundError:
            fail("kubectl을 찾을 수 없습니다.")
        if result.returncode:
            if "(Conflict)" in result.stderr or "(AlreadyExists)" in result.stderr:
                raise blocklist.Conflict
            fail(result.stderr.strip() or "kubectl 실행에 실패했습니다.")
        return json.loads(result.stdout) if result.stdout.strip() else None

    def get(self, resource, namespace, name):
        return self.run("get", resource, name, "-n", namespace, "--ignore-not-found", "-o", "json")

    def read(self):
        return self.get(RESOURCE, blocklist.NAMESPACE, blocklist.NAME)

    def write(self, obj):
        verb = "replace" if "resourceVersion" in obj["metadata"] else "create"
        self.run(verb, "-f", "-", "-o", "json", data=json.dumps(obj))

    def denies(self):
        return self.get("middlewares.traefik.io", blocklist.NAMESPACE, blocklist.MIDDLEWARE) is not None

    def fixed(self):
        """Git에 선언해 Argo CD가 관리하는 고정 차단 주소."""
        obj = self.get(RESOURCE, *FIXED) or {"spec": {"routes": []}}
        rules = " ".join(route["match"] for route in obj["spec"]["routes"])
        # 고정 목록이 비었을 때 쓰는 자리표시 주소는 뺀다.
        return sorted(set(re.findall(r"ClientIP\(`([^`]+)`\)", rules)) - {"255.255.255.255"})


def local(text, now=None):
    if text is None:
        return "계속"
    moment = blocklist.moment(text)
    late = " (지남, 정리 대기)" if now and moment <= now else ""
    return moment.astimezone().strftime("%Y-%m-%d %H:%M %Z") + late


def table(rows):
    def width(text):
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    widths = [max(map(width, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(cell + " " * (size - width(cell)) for cell, size in zip(row, widths)).rstrip())


def show(store, now):
    state, fixed = blocklist.load(store.read()), store.fixed()
    print("차단 중")
    rows = [(ip, "고정(Git)", "운영자가 선언", "-", "없음") for ip in fixed]
    rows += [(ip, "자동", e["reason"], local(e["at"]), local(e["until"], now))
             for ip, e in sorted(state["blocks"].items(), key=lambda item: item[1]["at"])]
    table([("IP", "출처", "이유", "차단 시각", "만료 시각"), *rows]) if rows else print("없음")
    print("\n자동 차단 제외")
    rows = [(ip, local(e["until"], now)) for ip, e in sorted(state["exempt"].items())]
    table([("IP", "만료 시각"), *rows]) if rows else print("없음")
    if state["blocks"] and not store.denies():
        fail(f"{blocklist.NAMESPACE}/{blocklist.MIDDLEWARE} Middleware가 없어 자동 차단이 적용되지 않습니다.")


def release(store, ip, now, hours):
    fixed = str(ip) in store.fixed()
    if not fixed or str(ip) in blocklist.load(store.read())["blocks"]:
        removed = blocklist.update(store, lambda state: blocklist.unblock(state, ip, now, hours))
        until = f"{hours}시간 동안" if hours else "취소할 때까지"
        print(f"{ip}: " + ("자동 차단 목록에서 뺐습니다." if removed else "자동 차단 목록에 없습니다.")
              + f" {until} 자동 차단에서 제외합니다.")
    if fixed:
        fail(f"{ip}은(는) Git에 선언한 고정 차단이라 아직 막혀 있습니다. "
             "infrastructure/traefik/resources.yaml에서 빼는 PR이 필요합니다. "
             "절차는 docs/runbooks/traefik-https.md의 '출발지 IP 차단'에 있습니다.")


def unexempt(store, ip):
    removed = blocklist.update(store, lambda state: state["exempt"].pop(str(ip), None))
    print(f"{ip}: " + ("제외를 취소했습니다. 다음 경보부터 다시 차단할 수 있습니다." if removed
                       else "제외 목록에 없습니다."))


def address(text):
    try:
        return blocklist.normalize(text)
    except ValueError:
        raise argparse.ArgumentTypeError("IP 주소 하나를 입력하세요. 대역은 받지 않습니다.") from None


def hours(text):
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 8760:
        raise argparse.ArgumentTypeError("1에서 8760 사이의 정수를 입력하세요.")
    return int(text)


def main(argv=None, store=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", default="homelab", help="kubectl context (기본값: homelab)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="차단 목록과 제외 목록을 보여 준다")
    command = commands.add_parser("unblock", help="차단을 풀고 자동 차단에서 제외한다")
    command.add_argument("ip", type=address)
    length = command.add_mutually_exclusive_group()
    length.add_argument("--hours", type=hours, default=blocklist.EXEMPT_HOURS,
                        help=f"제외할 시간 (기본값: {blocklist.EXEMPT_HOURS})")
    length.add_argument("--forever", action="store_true", help="취소할 때까지 제외한다")
    command = commands.add_parser("unexempt", help="자동 차단 제외를 취소한다")
    command.add_argument("ip", type=address)
    args = parser.parse_args(argv)
    store = store or KubectlStore(args.context)
    now = datetime.now(timezone.utc)
    try:
        if args.command == "list":
            show(store, now)
        elif args.command == "unblock":
            release(store, args.ip, now, None if args.forever else args.hours)
        else:
            unexempt(store, args.ip)
    except (blocklist.Conflict, blocklist.StateError) as error:
        fail(str(error))


if __name__ == "__main__":
    main()
