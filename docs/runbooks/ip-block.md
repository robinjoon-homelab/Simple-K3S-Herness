# 의심 IP 자동 차단

Grafana 경보로 의심 IP를 7일간 막는 기능의 적용, 확인, 해제 절차다. 기준과 구조를 정한 이유는 [설계](../design/active/2026-12-27-ip-auto-block.md)에 있다. 운영자가 직접 정한 IP를 기한 없이 막을 때는 [출발지 IP 차단](traefik-https.md#출발지-ip-차단)을 따른다.

## 차단 확인과 해제

저장소 루트에서 실행한다. 운영자의 kubeconfig로 Kubernetes API에 직접 접근하므로 홈 LAN이나 [VPN](vpn.md)에 연결되어 있어야 한다. 수신 서비스가 멈춰 있어도 동작한다.

```bash
python3 tools/ip_block.py list
python3 tools/ip_block.py unblock <IP>
python3 tools/ip_block.py unblock <IP> --hours 72
python3 tools/ip_block.py unblock <IP> --forever
python3 tools/ip_block.py unexempt <IP>
```

- `list`: 차단 중인 IP의 출처, 이유, 차단 시각, 만료 시각과 자동 차단 제외 목록을 보여 준다.
- `unblock`: 차단을 풀고 기본 24시간 동안 자동 차단에서 제외한다. `--hours`는 제외 시간을 바꾸고, `--forever`는 취소할 때까지 제외한다. 아직 막히지 않은 IP도 미리 제외할 수 있다.
- `unexempt`: 제외를 취소한다. 의심 요청이 남아 있으면 다음 경보에서 다시 막힐 수 있다.

출처가 `고정(Git)`인 IP는 `unblock`으로 풀리지 않는다. CLI가 오류로 끝나며 PR이 필요하다고 알린다.

외부에서 접속하다 스스로 막혔으면 VPN에 연결한 뒤 `unblock`을 실행한다. VPN으로 들어온 요청은 차단 대상이 아니다.

## 처음 적용하는 순서

경보 규칙은 마지막에 만든다. 규칙이 평가되는 순간부터 실제로 차단한다.

1. PR을 병합한다. Argo CD가 `ip-block` namespace와 수신 서비스를 만든다. Traefik과 다른 앱은 재시작하지 않는다. 수신 Pod는 서명 키가 없어 `ContainerCreating`에서 기다린다.
2. SMS에서 `Opaque` Secret을 만든다. Pod는 Secret을 찾으면 스스로 시작하며, 재시도 간격 때문에 몇 분 걸릴 수 있다.

   | 항목 | 값 |
   | --- | --- |
   | namespace | `ip-block` |
   | 이름 | `grafana-webhook` |
   | 키 | `hmac-secret` |
   | 값 | 32자 이상의 임의 문자열. 예를 들어 `openssl rand -hex 32`의 출력 |

3. 수신 서비스가 준비됐는지 확인한다. 로그에 `home_lookup_failed`나 `reconcile_failed`가 없고 `list`가 오류 없이 끝나야 한다.

   ```bash
   kubectl --context homelab -n ip-block rollout status deployment/ip-block --timeout=5m
   kubectl --context homelab -n ip-block logs deployment/ip-block
   python3 tools/ip_block.py list
   ```

4. Grafana에 연락 지점 `homelab-ip-block`을 만든다.

   | 항목 | 값 |
   | --- | --- |
   | Integration | Webhook |
   | URL | `http://192.168.0.195:30922/grafana` |
   | HTTP Method | POST |
   | HMAC Signature의 Secret | 2번에서 만든 값 |
   | HMAC Signature의 Header | 비워 둔다 |
   | HMAC Signature의 Timestamp Header | `X-Grafana-Alerting-Timestamp` |
   | Custom Payload | 비워 둔다 |
   | Disable resolved message | 켠다 |

   저장하기 전에 Test로 전송해 성공하는지 확인한다. 시험 경보는 서명만 확인하고 아무도 막지 않는다. 401이면 키나 Timestamp Header가 다르고, 연결 오류면 NAS가 `192.168.0.222`가 아닌 주소로 나가는지 확인한다.

5. 알림 정책의 맨 앞에 아래 두 정책을 순서대로 넣는다. 둘 다 matcher는 `action = ip-block`이다. 다른 정책은 바꾸지 않는다.

   | 항목 | 첫째 정책 | 둘째 정책 |
   | --- | --- | --- |
   | 연락 지점 | `homelab-ip-block` | `homelab-slack` |
   | Continue matching | 켠다 | 끈다 |
   | Group by | `alertname`, `ClientHost` | `alertname`, `notify`, `area` |
   | Group wait | `0s` | 기존 Slack 정책과 같게 |
   | Group interval | `1m` | 기존 Slack 정책과 같게 |
   | Repeat interval | `1h` | 기존 Slack 정책과 같게 |

   첫째 정책의 Continue matching을 끄면 Slack 알림이 오지 않는다. 전송에 실패하면 Grafana가 Group interval마다 다시 보낸다.

6. [경보 그룹](../../monitoring/grafana/alert-groups.json)의 `home-ip-block`에서 쿼리 A를 Explore에 넣고 지난 7일을 조회한다. 값이 3 이상인 IP가 차단 대상이다. 막히면 안 되는 IP가 있으면 `unblock <IP> --forever`로 먼저 제외한다.
7. 평가 간격 1분인 그룹 `home-ip-block`에 규칙 `hl-ip-block`을 만든다. 이름은 `의심 IP 자동 차단`, 건수 쿼리의 이름은 `A`여야 한다. 수신 서비스가 두 값을 확인한다. 조회 오류 처리는 `Keep Last State`, 데이터 없음은 `Normal`로 둔다.
8. 첫 경보가 오면 Slack 알림, `list`, 수신 서비스 로그의 `blocked`가 같은 IP를 가리키는지 확인한다.

## 이상할 때 확인할 것

수신 서비스는 판단 결과를 한 줄 JSON으로 남긴다. 이 로그는 Loki로 보내지 않으므로 3번의 `kubectl logs`로 본다.

| `event` | 뜻과 할 일 |
| --- | --- |
| `protected`, `exempt`, `already_blocked` | 보호 대상, 제외 목록, 이미 차단한 IP라 바꾸지 않았다. |
| `limit_reached` | 자동 차단이 200개라 새로 막지 않았다. `list`로 원인을 확인한다. |
| `home_unknown`, `home_lookup_failed` | 홈 주소를 조회하지 못했다. `home_unknown`이면 아무도 막지 않으므로 클러스터 DNS를 확인한다. |
| `signature_rejected` | 서명이나 시각이 맞지 않는다. 키, Timestamp Header, NAS와 노드의 시계 차이가 5분 이내인지 확인한다. |
| `key_unusable` | 서명 키가 없거나 32자보다 짧다. |
| `middleware_missing` | `deny-all` Middleware가 없어 차단이 풀린 상태다. Argo CD의 `ip-block` Application을 동기화한다. |
| `update_failed`, `reconcile_failed` | Kubernetes API에 쓰지 못했거나 목록 주석을 해석하지 못했다. `StateError`면 IngressRoute `auto-blocked-clients`의 주석을 확인한다. |

- 수신 서비스가 멈추면 새 차단과 만료 처리도 멈춘다. 기존 차단은 유지된다. `list`에서 `지남, 정리 대기`로 보이는 IP는 서비스가 돌아오면 1분 안에 풀린다.
- 이미 열린 WebSocket과 SSE 연결은 차단해도 끊기지 않는다.
- Slack의 정상 복구 알림은 의심 요청이 멈췄다는 뜻이다. 차단은 만료 시각까지 유지된다.
- 서명 키를 바꿀 때는 SMS와 Grafana의 값을 함께 바꾼다. 재시작은 필요 없다. Pod에 반영되기까지 몇 분 동안 `signature_rejected`가 남을 수 있다.

## 끄기

Grafana에서 `hl-ip-block` 규칙을 일시정지하면 새 차단이 멈추고 기존 차단은 만료 시각에 풀린다. 바로 풀려면 IP마다 `unblock`을 실행한다.

기능을 없앨 때는 규칙, 정책, 연락 지점을 먼저 지운다. `argocd/managed/apps/ip-block.yaml`과 `infrastructure/ip-block`을 지운 변경이 동기화되면 `kubectl --context homelab delete namespace ip-block`으로 남은 차단 목록과 Secret을 지운다.
