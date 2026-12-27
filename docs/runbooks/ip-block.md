# 의심 IP 자동 차단

Grafana 경보로 의심 IP를 7일간 막는 기능의 적용, 확인, 해제 절차다. 실제로 막으면 IP마다 한 번 Slack에 알리고, 만료와 해제는 알리지 않는다. 기준과 구조를 정한 이유는 [설계](../design/active/2026-12-27-ip-auto-block.md)에 있다. 운영자가 직접 정한 IP를 기한 없이 막을 때는 [출발지 IP 차단](traefik-https.md#출발지-ip-차단)을 따른다.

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

차단 규칙 `hl-ip-block`과 `hl-auth-burst`는 마지막에 만든다. 이 규칙이 평가되는 순간부터 실제로 차단한다.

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

   Grafana Explore에서 `up{job="ip-block"}`이 1인지도 확인한다.

4. Grafana에 차단을 요청하는 연락 지점 `homelab-ip-block`을 만든다.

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

5. 차단 결과, 민감 파일 노출, 앱의 새 목적지를 Slack에 알리는 연락 지점 `homelab-slack-event`를 만든다.

   | 항목 | 값 |
   | --- | --- |
   | Integration | Webhook |
   | URL | `homelab-slack`과 같은 Slack 주소. Grafana에만 입력한다 |
   | HTTP Method | `homelab-slack`과 같게 |
   | Max Alerts | `20` |
   | Custom Payload | [사건 메시지](../../monitoring/grafana/event-message-template.json)의 `template`을 JSON으로 디코딩하고 `__GRAFANA_ORIGIN__`을 Grafana 기본 URL로 바꾼 값 |
   | Disable resolved message | 켠다. 끄면 차단 1시간 뒤에 해제로 오해할 알림이 간다 |

   Test를 누르면 조치할 일이 없다는 연결 시험 메시지가 Slack에 간다.

6. 알림 정책의 맨 앞에 아래 두 정책을 넣는다. 둘 다 Continue matching을 꺼서 기존 Slack 정책으로 넘어가지 않게 한다. 다른 정책은 바꾸지 않는다.

   | 항목 | 첫째 정책 | 둘째 정책 |
   | --- | --- | --- |
   | Matcher | `action = ip-block` | `event =~ .+` |
   | 연락 지점 | `homelab-ip-block` | `homelab-slack-event` |
   | Continue matching | 끈다 | 끈다 |
   | Group by | `alertname`, `ClientHost` | `alertname`, `ip`, `until` |
   | Group wait | `0s` | `10s` |
   | Group interval | `1m` | `5m` |
   | Repeat interval | `1h` | `1d` |

   전송에 실패하면 Grafana가 Group interval마다 다시 보낸다. 둘째 정책의 Repeat interval은 1시간보다 길어야 같은 차단을 두 번 알리지 않는다. Group by에 `ip`와 `until`이 있어 차단은 IP마다 따로 알리고, 이 라벨이 없는 노출과 새 목적지는 규칙마다 메시지 하나로 묶는다.

7. [경보 그룹](../../monitoring/grafana/alert-groups.json)에서 `hl-ip-block`과 `hl-auth-burst`의 쿼리 A를 Explore에 넣고 지난 7일을 조회한다. 값이 각각 3 이상, 20 이상인 IP가 차단 대상이다. 막히면 안 되는 IP가 있으면 `unblock <IP> --forever`로 먼저 제외한다.
8. 규칙을 아래 순서대로 만든다. 모두 조회 오류 처리는 `Keep Last State`, 데이터 없음은 `Normal`로 둔다.
   - `hl-ip-blocked`: 평가 간격 30초인 그룹 `home-ip-blocked`에 만든다. 쿼리의 조회 범위 `1h`와 임계값 3600초를 함께 유지한다. 규칙을 만들면 최근 1시간 안에 막은 IP를 한 번 알린다. 그 사이에 푼 IP도 들어갈 수 있으므로 `list`로 확인한다.
   - `hl-sensitive-2xx`, `hl-egress-new`: 기존 그룹 `home-observability`, `home-destinations`에 둔다.
   - `hl-auth-burst`, `hl-ip-block`: 평가 간격 1분인 그룹 `home-observability`, `home-ip-block`에 둔다. 이름은 각각 `인증 실패 IP 자동 차단`, `의심 IP 자동 차단`이고 건수 쿼리의 이름은 `A`여야 한다. 수신 서비스가 이름과 값을 확인한다.
9. 첫 차단이 생기면 Slack 알림, `list`, 수신 서비스 로그의 `blocked`가 같은 IP를 가리키는지 확인한다. 의심 요청부터 Slack 도착까지 보통 2분 안팎이 걸린다.

기준 건수나 규칙 이름을 바꿀 때는 [수신 서비스](../../infrastructure/ip-block/receiver.py)의 `RULES`와 경보 그룹을 같은 PR에서 고친다. 수신 서비스를 먼저 배포한 뒤 Grafana를 바꾼다.

## 이상할 때 확인할 것

Slack에 대상이 `ip-block`인 `개별 수집 대상 연결 실패`가 오면 수신 서비스가 멈췄거나 새 IP를 막을 수 없는 상태다. 원인은 Pod 상태와 아래 로그에서 찾는다.

수신 서비스는 판단 결과를 한 줄 JSON으로 남긴다. 이 로그는 Loki로 보내지 않으므로 3번의 `kubectl logs`로 본다.

| `event` | 뜻과 할 일 |
| --- | --- |
| `protected`, `exempt`, `already_blocked` | 보호 대상, 제외 목록, 이미 차단한 IP라 바꾸지 않았다. Slack 알림도 없다. |
| `limit_reached` | 자동 차단이 200개라 새로 막지 않았다. Slack 알림은 없다. `list`로 원인을 확인한다. |
| `home_unknown`, `home_lookup_failed` | 홈 주소를 조회하지 못했다. `home_unknown`이면 아무도 막지 않으므로 클러스터 DNS를 확인한다. |
| `signature_rejected` | 서명이나 시각이 맞지 않는다. 키, Timestamp Header, NAS와 노드의 시계 차이가 5분 이내인지 확인한다. |
| `key_unusable` | 서명 키가 없거나 32자보다 짧다. |
| `middleware_missing` | `deny-all` Middleware가 없어 차단이 풀린 상태다. Argo CD의 `ip-block` Application을 동기화한다. |
| `update_failed`, `reconcile_failed` | Kubernetes API에 쓰지 못했거나 목록 주석을 해석하지 못했다. `StateError`면 IngressRoute `auto-blocked-clients`의 주석을 확인한다. |

- 수신 서비스가 멈추면 새 차단과 만료 처리도 멈춘다. 기존 차단은 유지된다. `list`에서 `지남, 정리 대기`로 보이는 IP는 서비스가 돌아오면 1분 안에 풀린다.
- 이미 열린 WebSocket과 SSE 연결은 차단해도 끊기지 않는다.
- 차단했는데 Slack 알림이 없으면 Explore에서 `ip_block_blocked_timestamp_seconds`를 조회한다. 메트릭 수집이 1시간 넘게 끊기면 그 사이의 차단은 알리지 않는다.
- Grafana의 `hl-ip-blocked` 경보는 차단 1시간 뒤 정상으로 바뀐다. 해제됐다는 뜻이 아니다. 차단은 만료 시각까지 유지된다.
- 서명 키를 바꿀 때는 SMS와 Grafana의 값을 함께 바꾼다. 재시작은 필요 없다. Pod에 반영되기까지 몇 분 동안 `signature_rejected`가 남을 수 있다.

## 끄기

Grafana에서 `hl-ip-block`과 `hl-auth-burst` 규칙을 일시정지하면 새 차단이 멈추고 기존 차단은 만료 시각에 풀린다. 바로 풀려면 IP마다 `unblock`을 실행한다.

기능을 없앨 때는 두 규칙과 `hl-ip-blocked`, 첫째 정책, `homelab-ip-block` 연락 지점을 먼저 지운다. `argocd/managed/apps/ip-block.yaml`, `infrastructure/ip-block`과 [수집 설정](../../infrastructure/monitoring/config.alloy)의 `ip_block` 수집을 지운 변경이 동기화되면 `kubectl --context homelab delete namespace ip-block`으로 남은 차단 목록과 Secret을 지운다.
