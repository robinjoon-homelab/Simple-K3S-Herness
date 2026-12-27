# 관측 설정 복구

[Grafana 설정](../../monitoring/grafana/)은 운영 담당자가 수동으로 복구할 때 쓴다. Argo CD가 읽는 `infrastructure/monitoring`과 분리되어 있어 병합만으로 운영 설정이 바뀌지 않는다. 로그·메트릭 원본, 계정, 폴더 권한, 알림 전송 설정은 포함하지 않는다.

## Grafana 복구

TrueNAS가 자동 생성하던 구형 `home.json`은 복구 대상에서 제외한다. 백업을 되돌릴 때도 파일과 생성 설정을 복원하지 않는다. 자동 생성이 계속되면 NAS 담당자에게 비활성화 여부를 확인하고 중복 대시보드를 가져오지 않는다.

1. 통합 이후의 복구 커밋을 고른다. 저장소 루트에서 `python3 -m unittest discover -s tests -p test_grafana_recovery.py`로 파일 구성과 참조를 검사한다. 기존 인스턴스라면 변경 전에 대시보드, 규칙, 연락 지점, 알림 정책과 폴더 권한을 비공개로 백업한다. 같은 UID로 다른 항목이 있으면 덮어쓰지 않는다.
2. 대상 조직에서 대시보드용 폴더와 경보용 폴더를 정하고 이름과 UID를 비공개 복구 기록에 적는다. 폴더는 공유해도 된다. 기존 접근 권한을 복구하고 아래 대응표를 Git 밖 작업 사본에 적용한다. 데이터소스 접속 정보와 인증 값, 웹훅 주소는 운영자가 기존 비밀 저장소에서 가져와 대상 UI에만 입력한다.
3. 운영 현황(`homelab-apps`), 요청과 보안(`homelab-requests`), 요청 추적(`homelab-trace`) JSON 3개만 지정한 폴더로 가져온다. UID는 파일명에서 확장자를 뺀 값으로 유지한다. 운영 현황에서 앱 필터와 감사·네트워크 행을 확인한다. 요청과 보안에서 접힌 탐지 근거 행을 펼쳐 수집된 경로(`RequestPath`)를 확인한다. 점검 이유와 추적 ID를 각각 눌러 같은 요청의 탐지 위치와 응답으로 연결되는지 확인한다. 다른 UID가 필요하면 대시보드와 메시지의 `/d/<UID>/` 링크도 함께 바꾼다.
4. [경보 그룹](../../monitoring/grafana/alert-groups.json)은 수동 입력용 배열이다. 각 그룹의 `title`과 초 단위 `interval`로 같은 경보 폴더에 평가 그룹을 만든다. 같은 UID의 기존 규칙부터 대조한다. UI가 UID를 생성하면 원본과 새 UID 대응을 기록한다.

   | 평가 간격 | 그룹과 규칙 수 |
   | --- | --- |
   | 30초 | `k3s-health` 7개, `home-service` 3개, `home-ip-blocked` 1개 |
   | 1분 | `home-observability` 2개, `home-ip-block` 1개, `home-upkeep` 6개 |
   | 10분 | `home-destinations` 1개 |

5. 알림 전송을 차단한 상태에서 Grafana 관리 규칙을 복원한다. 모든 쿼리의 식, 조회 범위와 즉시 조회 설정, `B`의 임계값이나 계산식, 조건, 대기 시간, 데이터 없음·오류 처리, 라벨과 주석을 각 규칙대로 옮긴다. 값이 있는 규칙은 `keep_firing_for`(Keep firing for)와 `missingSeriesEvalsToResolve`(Missing series evaluations to resolve)도 옮긴다. 새 목적지 규칙은 과거 7일과 최근 10분을 비교하므로 복구 직후에는 데이터 범위도 확인한다. `home-service`는 Explore에서 `probe_success`가 조회되는지 확인한 뒤 만든다. 이 지표가 없으면 `hl-collect-stopped`가 서버 중단으로 보고 멘션한다. `hl-ip-block`과 `hl-auth-burst`는 실제 차단으로 이어지므로 일시정지 상태로 만들고 7번을 마친 뒤 켠다. 두 규칙의 이름, 쿼리 이름 `A`, 조회 오류 처리 `Keep Last State`는 바꾸지 않는다.
6. [Slack 알림 정책](#slack-알림-정책)에 따라 연락 지점과 정책을 복구한다. 전송 대상 주소는 비공개 백업에서 가져온다. 설치 버전이 Webhook의 [Custom Payload](https://grafana.com/docs/grafana/latest/alerting/configure-notifications/manage-contact-points/integrations/webhook-notifier/)와 `data.ToJSON`을 지원하는지 확인한다.
7. 정책 미리보기에서 각 규칙이 가는 연락 지점을 확인한다. `k3s-health`의 7개는 어느 Slack 연락 지점으로도 가지 않아야 한다. 실제 테스트 메시지는 보내지 않는다. 쿼리와 경보 평가 결과를 확인한 뒤 운영 담당자가 전송 재개 여부를 결정한다.

| 원본 | 대상 인스턴스에서 맞출 값 |
| --- | --- |
| `homelab-vm`, `homelab-loki` | 각각 Prometheus 호환 VictoriaMetrics와 Loki의 UID다. 대시보드·변수의 `datasource.uid`, 경보의 `datasourceUid`와 `model.datasource.uid`를 함께 맞춘다. 내부 표현식 `__expr__`는 유지한다. |
| `__GRAFANA_ORIGIN__` | 끝 슬래시 없는 Grafana 기본 URL로 바꾼다. `message-template.json`에 두 곳이 있다. 하위 경로 설치라면 대시보드 내부의 루트 기준 링크도 확인한다. |
| `cluster="k3s"`, `job`, `namespace` | 수집 라벨, 앱 목록과 목적지 제외 조건을 대조한다. Grafana의 변수 표현식은 보존하고 IP·호스트·추적 ID에 실제 조회값을 저장하지 않는다. |

복구에 실패하면 전송 차단을 유지하고 이번에 만든 항목만 분리한다. 비공개 백업이나 직전 정상 커밋에서 통합 대시보드 3개와 경보·메시지 설정만 골라 같은 대응표로 다시 복구한다. 폴더 권한, 규칙의 평가·일시정지 상태와 연락 지점, 정책까지 이전 상태와 대조한다. Git 변경만 되돌려도 UI에는 반영되지 않는다.

## Slack 알림 정책

무엇을 왜 알리는지는 [Slack 알림 기준](../design/active/2026-12-27-slack-alerts.md)에 있다. 정책은 허용 목록이다. 아래 네 조건 중 하나에 맞는 규칙만 전송하고, 나머지는 기본 수신자 `empty`에서 끝난다. `system = homelab`처럼 넓은 조건을 추가하면 `k3s-health`의 규칙과 조회 오류 경보까지 Slack으로 간다.

연락 지점 두 개는 같은 Slack 주소를 쓴다. 주소는 Grafana에만 입력한다.

| 항목 | `homelab-slack` | `homelab-slack-event` |
| --- | --- | --- |
| Integration | Webhook | Webhook |
| Custom Payload | [메시지](../../monitoring/grafana/message-template.json)의 `template`을 JSON으로 디코딩하고 `__GRAFANA_ORIGIN__`을 바꾼 값 | 왼쪽과 같은 값 |
| Disable resolved message | 끈다 | 켠다 |
| Max Alerts | 비워 둔다 | `20` |

정책은 이 순서로 두고 모두 Continue matching을 끈다.

| 순서 | Matcher | 연락 지점 | Group by | Group wait | Group interval | Repeat interval |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `action = ip-block` | `homelab-ip-block` | `alertname`, `ClientHost` | `0s` | `1m` | `1h` |
| 2 | `event =~ .+` | `homelab-slack-event` | `alertname`, `ip`, `until` | `10s` | `5m` | `1d` |
| 3 | `notify = urgent` | `homelab-slack` | `alertname` | `90s` | `5m` | `4h` |
| 4 | `notify = quiet` | `homelab-slack-event` | `alertname` | `1m` | `1h` | `3d` |

- 1번과 2번 규칙에도 `notify` 라벨이 있으므로 3번과 4번보다 앞에 있어야 한다. `homelab-ip-block`의 설정은 [의심 IP 자동 차단](ip-block.md#처음-적용하는-순서)에 있다.
- 2번의 Repeat interval은 1시간보다 길어야 같은 차단을 두 번 알리지 않는다. `ip`와 `until`로 나누므로 차단은 IP마다 따로 알리고, 이 라벨이 없는 노출과 새 목적지는 규칙마다 메시지 하나로 묶는다.
- 3번의 Group wait는 접속 확인 간격인 1분보다 길어야 한다. 서비스마다 확인 시점이 달라 함께 멈춰도 실패가 최대 1분 차이로 확정된다.
- Grafana는 전송 기록을 기본 5일 보관한다. Repeat interval을 이보다 길게 잡지 않는다.

연락 지점의 Test를 누르면 조치할 일이 없다는 시험 메시지가 Slack에 간다.

## 접속 확인 대상 추가

공개 Ingress가 있는 앱을 추가하면 [수집 설정](../../infrastructure/monitoring/config.alloy)의 `prometheus.exporter.blackbox "public"`에 한 줄을 넣는다. 넣지 않으면 그 앱의 접속 불가와 인증서 만료를 알리지 않는다. 오류 급증은 대상에 없어도 알린다.

1. 로그인 없이 200을 돌려주는 경로를 고른다. DB 연결까지 보는 준비 상태 경로가 있으면 먼저 고른다. 리디렉션은 실패로 본다.
2. `service`에는 Traefik 지표 `traefik_service_requests_total`의 `service` 라벨을 그대로 적는다. 일반 앱은 `<namespace>-<Service 이름>-<포트 이름>@kubernetes`다.
3. 병합하면 Alloy가 재시작한다. Explore에서 `probe_success{app="<name>"}`이 1인지 확인한다.

접속 확인을 모두 없앨 때는 `hl-collect-stopped`를 먼저 지운다.

## TrueNAS Custom App의 Loki 보관 정책 복구

2026-12-26 운영 담당자가 TrueNAS Custom App에 아래 보관 정책을 적용했다. 실행 중인 Loki 3.7.11에서 TSDB v13, 인덱스 주기 24시간과 아래 Compactor 설정을 확인했다. `/ready`와 `/loki/api/v1/labels`는 모두 HTTP 200을 반환했다. 이 확인은 보관 기한이 지난 데이터의 삭제 검증까지 포함하지 않는다.

기본 보관 기간은 30일이다. 두 프록시의 접근·보안 로그와 앱 추적은 90일, 감사 로그는 180일 동안 보관한다. 여러 조건에 맞으면 우선순위가 높은 감사 규칙을 적용한다.

복구할 때는 TrueNAS Custom App이 마운트하는 Loki 설정에 아래 항목을 병합한다. `retention_stream` 목록은 다섯 선택자를 모두 포함해 교체한다. `/loki/retention`은 쓰기 가능한 영구 볼륨에 둔다.

```yaml
compactor:
  working_directory: /loki/retention
  retention_enabled: true
  delete_request_store: filesystem
limits_config:
  retention_period: 720h
  retention_stream:
    - selector: '{job=~"traefik|central-egress",kind=~"access|security"}'
      priority: 10
      period: 2160h
    - selector: '{job="app-traces"}'
      priority: 10
      period: 2160h
    - selector: '{job=~"argocd|postgresql|node-auth"}'
      priority: 20
      period: 4320h
    - selector: '{event="sms_audit"}'
      priority: 20
      period: 4320h
    - selector: '{kind="audit"}'
      priority: 20
      period: 4320h
```

보관 선택자는 스트림 라벨만 사용한다. 2026-12-26 운영 담당자가 Grafana에서 [수집 설정](../../infrastructure/monitoring/config.alloy)의 `kind` 값으로 `access`, `security`, `audit`를 확인했다. 복구 후에는 두 프록시의 `job`과 `kind` 조합, 앱 추적과 감사 대상의 `job`, SMS 감사의 `event="sms_audit"`를 대조한다.

[Grafana Loki 보관 문서](https://grafana.com/docs/loki/latest/operations/storage/retention/)를 기준으로 다음을 점검한다.

1. TSDB v13과 인덱스 주기 24시간을 확인한다. Compactor는 한 인스턴스만 실행하고 재시작 후에도 삭제 표시 파일을 보존한다. 압축과 보관 검사 주기, 삭제 지연 시간은 복구 대상의 설정에서 확인한다.
2. 테넌트별 스트림 설정이 있으면 전역 선택자가 무시될 수 있다. 조회 기간 제한도 감사 로그 180일 조회를 허용하는지 확인한다.
3. 분류별 하루 저장량에 목표 일수를 곱해 합산하고 인덱스, 압축 작업, 삭제 지연과 스냅샷 공간을 더한다. 여유 디스크와 증가율을 감시한다. 보관 기간으로 디스크 사용량 상한을 보장할 수 없다.
4. 변경 전에 기존 설정과 데이터를 백업한다. 설정을 저장하면 앱이 재시작될 수 있다. 적용 후에는 두 확인 경로의 HTTP 200 응답을 확인하고 Compactor 오류와 새 스트림별 보관 경계를 확인한다. 기간 변경은 기존 수집분에 소급되지 않는다. 설정을 원복해도 삭제된 데이터는 백업에서 복구해야 한다.
