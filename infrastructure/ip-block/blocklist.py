"""자동 차단 목록을 IngressRoute 하나에 저장하는 규칙. 수신 서비스와 운영 CLI가 함께 쓴다."""
import copy
import ipaddress
import json
import random
import time
from datetime import datetime, timedelta, timezone

NAMESPACE = "ip-block"
NAME = "auto-blocked-clients"
MIDDLEWARE = "deny-all"
ANNOTATION = "ip-block.homelab/state"
BLOCK_DAYS = 7
EXEMPT_HOURS = 24
MAX_BLOCKS = 200
# 규칙 길이가 우선순위인 호스트 라우터보다 항상 앞선다.
PRIORITY = 1000000


class Conflict(Exception):
    """읽은 뒤에 다른 쪽이 먼저 고쳤다."""


class StateError(Exception):
    """저장된 목록을 해석할 수 없다. 덮어쓰면 기존 차단을 잃으므로 멈춘다."""


def normalize(text):
    ip = ipaddress.ip_address(str(text))
    if getattr(ip, "scope_id", None):
        raise ValueError("구역이 붙은 주소는 쓰지 않는다")
    return getattr(ip, "ipv4_mapped", None) or ip


def protected(ip, home):
    """사설, 루프백, 링크로컬, CGNAT, Pod·Service 대역은 모두 is_global이 거짓이다."""
    return not ip.is_global or ip.is_multicast or any(ip in network for network in home)


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load(obj):
    if obj is None:
        return {"blocks": {}, "exempt": {}}
    try:
        state = json.loads(obj["metadata"]["annotations"][ANNOTATION])
        for ip, entry in state["blocks"].items():
            moment(entry["at"]), moment(entry["until"]), entry["reason"] + ""
        for ip, entry in state["exempt"].items():
            entry["until"] is None or moment(entry["until"])
        for ip in (*state["blocks"], *state["exempt"]):
            if str(normalize(ip)) != ip:
                raise ValueError(ip)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise StateError(f"{NAMESPACE}/{NAME}의 {ANNOTATION} 주석을 해석할 수 없습니다") from error
    return state


def build(state, obj=None):
    """목록에서 라우트를 만든다. 비었으면 match가 없는 라우트 대신 빈 목록을 둔다."""
    obj = copy.deepcopy(obj) or {
        "apiVersion": "traefik.io/v1alpha1", "kind": "IngressRoute",
        "metadata": {"name": NAME, "namespace": NAMESPACE},
    }
    obj["metadata"].setdefault("annotations", {})[ANNOTATION] = json.dumps(
        state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    routes = [{
        "kind": "Rule",
        "match": " || ".join(f"ClientIP(`{ip}`)" for ip in sorted(state["blocks"])),
        "priority": PRIORITY,
        "middlewares": [{"name": MIDDLEWARE}],
        "services": [{"kind": "TraefikService", "name": "noop@internal"}],
    }] if state["blocks"] else []
    obj["spec"] = {"entryPoints": ["websecure"], "routes": routes}
    return obj


def update(store, change, attempts=5):
    """매번 다시 읽어 고치고, 충돌하면 새로 읽은 목록에 같은 변경을 다시 적용한다."""
    for attempt in range(1, attempts + 1):
        obj = store.read()
        state = load(obj)
        result = change(state)
        desired = build(state, obj)
        if desired == obj:
            return result
        try:
            store.write(desired)
            return result
        except Conflict:
            # 동시에 시작한 쪽끼리 같은 박자로 다시 부딪히지 않게 한다.
            time.sleep(random.uniform(0, 0.2 * attempt))
    raise Conflict(f"{attempts}번 시도했지만 다른 변경과 계속 충돌했습니다. 다시 실행하세요.")


def prune(state, now, home):
    """기한이 지난 항목과, 차단한 뒤에 보호 대상이 된 주소를 뺀다."""
    removed = []
    for ip, entry in list(state["blocks"].items()):
        event = ("expired" if moment(entry["until"]) <= now
                 else "protected_removed" if protected(normalize(ip), home or ()) else None)
        if event:
            del state["blocks"][ip]
            removed.append((event, ip))
    for ip, entry in list(state["exempt"].items()):
        if entry["until"] and moment(entry["until"]) <= now:
            del state["exempt"][ip]
            removed.append(("exemption_expired", ip))
    return removed


def block(state, ip, reason, now, home):
    key = str(ip)
    if home is None:
        return "home_unknown"
    if protected(ip, home):
        return "protected"
    if key in state["exempt"]:
        return "exempt"
    if key in state["blocks"]:
        return "already_blocked"
    if len(state["blocks"]) >= MAX_BLOCKS:
        return "limit_reached"
    state["blocks"][key] = {
        "reason": reason, "at": stamp(now), "until": stamp(now + timedelta(days=BLOCK_DAYS)),
    }
    return "blocked"


def unblock(state, ip, now, hours=EXEMPT_HOURS):
    """차단을 풀고 자동 차단에서 제외한다. hours가 None이면 취소할 때까지 제외한다."""
    state["exempt"][str(ip)] = {"until": stamp(now + timedelta(hours=hours)) if hours else None}
    return state["blocks"].pop(str(ip), None) is not None
