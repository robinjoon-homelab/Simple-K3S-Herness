# 공용 Traefik HTTPS 정책 적용과 확인

`infrastructure/traefik/resources.yaml`을 바꾼 뒤 정책이 실제 Traefik에 적용됐는지 확인하는 절차다. 정책의 의미와 워크로드 Ingress 계약은 [워크로드 HTTPS 계약](../contracts/workload.md#워크로드-https-계약)이 정한다. 지난 확인 결과는 [검증 기록](../records/traefik-https.md)에 있다.

## 정책 요약

`traefik-policy` Application이 `infrastructure/traefik/resources.yaml`을 자동 동기화한다. 이 Application은 자동 동기화와 self-heal을 쓰고 prune은 끈다. 파일은 `kube-system`의 `platform-https-headers` Middleware와 `traefik` HelmChartConfig, [출발지 IP 차단](#출발지-ip-차단)에 쓰는 리소스를 선언한다. `web` 요청은 HTTPS 443으로 영구 리다이렉트하고, `websecure`에는 TLS와 `Strict-Transport-Security: max-age=31536000`을 적용한다. `includeSubDomains`와 `preload`는 쓰지 않는다. 앱이 보낸 `Clear-Site-Data` 응답 헤더는 뺀다. 이 헤더는 `robinjoon.xyz` 아래 모든 앱의 쿠키를 지워서, 앱 하나에서 로그아웃해도 모든 앱에서 로그아웃된다. 이 정책은 일반 앱, Argo CD, 레지스트리를 포함한 Traefik 웹 접속 전체에 적용된다.

인증서 발급과 갱신은 cert-manager가 맡는다. 일반 앱 Chart는 HTTPS Ingress와 Certificate만 만들고 앱별 HTTP Ingress나 Middleware를 만들지 않는다. Argo CD의 Ingress와 서버 설정은 `argocd` Application이 관리하며, 이 정책을 바꿀 때 Argo CD 서버를 재시작할 필요는 없다.

## 적용 확인

변경을 원격 `main`에 push하면 `root-apps`가 정책 Application을 동기화하고, k3s Helm Controller가 HelmChartConfig를 읽어 Traefik Deployment를 갱신한다. 정적 설정이 바뀌므로 자동 rollout 중에 접속이 잠깐 끊길 수 있다.

Application의 `Synced`는 HelmChartConfig가 동기화됐다는 뜻일 뿐 Helm 적용이 끝났다는 뜻이 아니다. 다음 순서로 확인한다.

1. 동기화 상태와 revision을 확인한다.
2. Traefik의 실제 실행 인자가 새 정책으로 바뀌었는지 확인한다. 아직 이전 값이면 Helm Controller의 적용을 기다린다.
3. rollout 완료를 확인한다.

```bash
kubectl --context homelab -n argocd get application traefik-policy \
  -o jsonpath='{.status.sync.status}{"\n"}{.status.sync.revision}{"\n"}'
kubectl --context homelab -n kube-system get deployment traefik \
  -o jsonpath='{.spec.template.spec.containers[*].args}{"\n"}'
kubectl --context homelab -n kube-system rollout status deployment/traefik --timeout=5m
```

실행 인자에는 `web`의 리다이렉트 대상 `:443`, scheme `https`, permanent `true`와 `websecure`의 TLS, `kube-system-platform-https-headers@kubernetescrd` Middleware가 있어야 한다.

## 외부 접속 확인

외부 클라이언트에서 상태 줄과 접속 정책 헤더만 확인한다. 일반 앱, Argo CD, 레지스트리 주소마다 반복한다.

```bash
curl --silent --show-error --output /dev/null --dump-header - \
  http://homelab.robinjoon.xyz/argocd/ \
  | awk '/^HTTP\// || tolower($0) ~ /^(location|strict-transport-security):/'
curl --silent --show-error --output /dev/null --dump-header - \
  https://homelab.robinjoon.xyz/argocd/ \
  | awk '/^HTTP\// || tolower($0) ~ /^(location|strict-transport-security):/'
```

HTTP는 301 또는 308로 같은 HTTPS 경로에 전환돼야 한다. HTTPS는 인증서 검증에 성공하고 HSTS 헤더를 포함해야 한다. UI와 레지스트리 인증이 기존대로 동작하는지도 확인한다. 로컬 선언·렌더링 검사는 실제 적용과 외부 접속 확인을 대신하지 않는다.

## 공개 인증서 재발급 확인

공통 Chart와 `storage-system/juicefs-gateway`는 Certificate에 P-384 키 정책을 선언한다. zot와 Argo CD는 각 Application의 Helm values에 있는 Ingress 주석으로 같은 정책을 전달한다. [cert-manager Ingress 주석](https://cert-manager.io/docs/usage/ingress/#supported-annotations)

1. 변경 전 각 Certificate의 `status.revision`을 기록한다. GitOps 변경이 동기화된 뒤 다음 명령으로 키 정책이 `ECDSA`, `384`, `Always`이고 revision이 올라갔으며 `Ready=True`인지 확인한다.

   ```bash
   kubectl --context homelab get certificates -A \
     -o 'custom-columns=NS:.metadata.namespace,NAME:.metadata.name,HOST:.spec.dnsNames[*],ALGO:.spec.privateKey.algorithm,SIZE:.spec.privateKey.size,ROTATE:.spec.privateKey.rotationPolicy,REV:.status.revision,READY:.status.conditions[?(@.type=="Ready")].status'
   ```

2. 신규 발급이 지연되면 해당 namespace의 Certificate와 CertificateRequest, Order, Challenge의 상태를 확인한다. 발급 중에는 Traefik이 기존 인증서를 계속 제공하도록 TLS Secret을 보존한다.
3. 프록시를 거치지 않는 클라이언트에서 각 공개 호스트로 접속한다. 아래 검사에서 호스트 이름·CA 체인 검증이 성공하고 서버가 보낸 리프의 공개키 곡선이 `secp384r1`이어야 한다. 이어서 기존 서비스 경로의 HTTPS 응답과 인증 요구가 전환 전과 같은지 확인한다.

   ```bash
   set -o pipefail
   host=homelab.robinjoon.xyz
   openssl s_client -connect "${host}:443" -servername "$host" \
     -verify_hostname "$host" -verify_return_error </dev/null \
     | openssl x509 -noout -text | grep -F 'ASN1 OID: secp384r1'
   curl --noproxy '*' --silent --show-error --output /dev/null \
     --write-out '%{http_code}\n' "https://${host}/argocd/"
   ```

## 외부 요청 출발지 확인

Traefik의 외부 LoadBalancer Service는 `externalTrafficPolicy: Local`로 노드에서 출발지 주소가 바뀌는 것을 막는다. 이 노드에 준비된 Traefik Pod가 없으면 외부 요청도 실패한다. 노드를 추가할 때는 각 수신 노드의 로컬 엔드포인트와 ServiceLB 준비 상태를 확인한다. 외부 NAT를 거치는 경우 [K3s ServiceLB 주의 사항](https://docs.k3s.io/networking/networking-services#usage)에 따라 `node-external-ip`를 설정하지 않는다.

배포 뒤 LAN에서 HTTP와 HTTPS 요청을 보내고 상태 코드와 HSTS를 확인한다. 요청을 보낸 장비의 연결 주소와 Traefik `ClientAddr`에서 포트를 뺀 주소를 대조한다. 주소 자체를 보고서에 남기지 않는다. 두 값이 다르면 NAT와 Service 정책을 확인한다. 전달 헤더를 임의로 신뢰하지 않는다.

## 출발지 IP 차단

`platform-blocked-clients` IngressRoute는 `match`에 적힌 출발지의 HTTPS 요청을 호스트와 경로에 관계없이 403으로 거부한다. 거부 응답은 `platform-deny-all` Middleware가 만든다. 출발지는 연결 상대 주소로 판단하고 `X-Forwarded-For`는 보지 않는다. HTTP 요청은 차단 대상이어도 301로 전환하고, 이어지는 HTTPS 요청을 거부한다. 이 IngressRoute만 바꾸면 Traefik은 재시작하지 않는다. 경보로 막은 IP는 이 목록이 아니라 [의심 IP 자동 차단](ip-block.md)에서 확인하고 푼다.

1. `infrastructure/traefik/resources.yaml`에서 `platform-blocked-clients`의 `match`를 고친다. 주소는 하나씩 적고 대역은 쓰지 않는다. 추가할 주소가 운영자의 접속 주소가 아닌지 먼저 확인한다.
   - 추가: ``ClientIP(`주소1`) || ClientIP(`주소2`)``처럼 `||`로 잇는다.
   - 해제: 해제할 주소의 `ClientIP` 항목을 뺀다. 마지막 주소를 해제할 때는 ``ClientIP(`255.255.255.255`)``로 바꾼다. `match`는 비워 둘 수 없고, 이 주소는 출발지로 쓰이지 않는다.
2. `tests/test_traefik_policy.py`의 `blocked` 목록을 같은 순서로 고치고 `python3 -m unittest tests.test_traefik_policy`를 실행한다.
3. 변경이 `main`에 반영되면 동기화 상태와 클러스터의 규칙을 확인한다.

   ```bash
   kubectl --context homelab -n argocd get application traefik-policy \
     -o jsonpath='{.status.sync.status}{"\n"}{.status.sync.revision}{"\n"}'
   kubectl --context homelab -n kube-system get ingressroutes.traefik.io platform-blocked-clients \
     -o jsonpath='{.spec.routes[*].match}{"\n"}'
   ```

4. Grafana의 Loki에서 거부한 요청을 확인한다. 앱이 보낸 403은 `RouterName`이 달라 섞이지 않는다. 차단 대상이 다시 요청하기 전에는 결과가 없다. 거부한 요청은 Traefik의 Prometheus 요청 수에 포함되지 않는다.

   ```logql
   sum by (ClientHost, DownstreamStatus) (count_over_time({job="traefik"} | json | kind="access" | RouterName=~"kube-system-platform-blocked-clients-.+" [1h]))
   ```

`match`에서 주소를 빼면 동기화와 함께 차단이 풀린다. 파일에서 IngressRoute를 통째로 지우면 차단이 풀리지 않는다. Application의 prune이 꺼져 있고 리소스에도 `Prune=false`가 있어 클러스터에 남은 IngressRoute가 계속 거부하기 때문이다. 리소스를 없애려면 파일에서 지운 변경이 동기화된 뒤 아래 순서로 직접 삭제한다. 파일에 남아 있을 때 삭제하면 self-heal이 다시 만든다.

```bash
kubectl --context homelab -n kube-system delete ingressroutes.traefik.io platform-blocked-clients
kubectl --context homelab -n kube-system delete middlewares.traefik.io platform-deny-all
```

## 인프라 로그 확인

Traefik은 HTTP(S) 요청을 처리한 뒤 상태 코드나 라우팅 성공 여부로 거르지 않고 JSON 한 줄을 남긴다. HTTP 리다이렉트도 내부 라우터를 거치므로 `addInternals`를 켠다. 경로, 쿼리, 헤더와 본문은 접근 로그에 넣지 않는다. 경로 분류는 별도의 보안 기록에서 확인한다. TLS 협상 단계에서 끝난 연결도 HTTP 요청 수에 포함되지 않는다.

Grafana에서 Loki를 선택하고 다음 식으로 상태별 건수를 확인한다. 원문을 열지 않고 HTTP 리다이렉트와 HTTPS 요청 전후를 비교할 수 있다.

```logql
sum by (DownstreamStatus) (count_over_time({job="traefik"} | json | kind="access" [5m]))
```

- Alloy는 두 대상의 로그를 일반 앱과 별도로 처리한다. `kube-system`의 `traefik`과 `central-egress`의 `egress-proxy`에 각각 한 포트만 선택한다. 두 네임스페이스에만 추가한 RoleBinding은 해당 네임스페이스의 모든 Pod와 로그를 읽을 수 있으므로 실제 대상은 [수집 설정](../../infrastructure/monitoring/config.alloy)에서 제한한다.
- 인덱스 라벨은 `cluster`, `namespace`, `pod`, `container`, `job`, `service`다. `job`과 `service`는 각각 같은 값인 `traefik` 또는 `central-egress`를 쓴다. 167시간 59분이 지난 로그는 제외한다. 일반 로그는 `kind=general`과 허용한 수준·사건 분류인 `level`, `event`만 남긴다.
- 두 대상의 `kind=access`에는 `RequestMethod`, `RequestHost`, `DownstreamStatus`가 있다. 알 수 없는 방식은 `OTHER`, 코드가 없는 프록시 요청은 0이다. 공통 프록시는 지연이 있을 때 `DurationMs`를 남긴다.
- Traefik은 `OriginStatus`, `RequestContentSize`, `DownstreamContentSize`(바이트), `Duration`(나노초), `RouterName`, `ServiceName`, `RequestProtocol`, `EntryPointName`, `ClientHost`도 남긴다. 원본 `ClientAddr`에서 포트를 제거한 연결 상대 주소만 JSON에 쓴다. 전달 헤더를 쓰지 않으며 NAT가 있으면 중간 장비 주소일 수 있다. 미일치 라우트의 라우터와 서비스는 빈 문자열이며 원본 응답 코드가 없으면 0이다.

## 요청·응답 보안 분류

`kind=access`는 요청 수와 응답 상태를 세는 기준이다. 같은 스트림에 있는 `kind=security`는 Traefik의 로컬 미들웨어가 처리 중에 분류한 결과다. 두 종류를 합산하면 중복 집계된다. 라우터가 없는 요청은 기본 404 처리기로 바로 가므로 `RouteMatched=false`인 접근 기록만 있다. 백엔드가 돌려준 404는 라우터를 거친다.

```logql
sum by (PathClass) (count_over_time({job="traefik"} | json | kind="security" [5m]))
```

- `EntryPointName`은 TLS 여부로 구분한 `web` 또는 `websecure`다. 두 레코드의 JSON `TraceId`와 `SpanId`로 같은 요청을 조회한다. 진입점에서 클라이언트가 보낸 추적 문맥을 지우고 새 128비트 ID와 64비트 스팬 ID로 앱에 W3C traceparent를 보낸다. 요청 헤더로 전달할 수 없는 내부 키를 처리 종료 시 응답 맵에 넣어 접근 기록과 연결한다. 기본 404는 Pod, 요청 순번과 시작 시각에서 별도의 128비트 ID를 만들며 연결할 보안 기록이 없다. 접근 기록의 `StartMs`와 `DurationMs` 단위는 밀리초다. ID는 인덱스 라벨에 넣지 않는다.
- 요청을 점검할 때는 보안 기록의 `RequestPath`를 쓴다. Traefik이 라우팅 단계에서 정규화한 URL의 이스케이프 경로로, 쿼리와 프래그먼트는 없다. 4096바이트를 넘으면 `PathTruncated=true`다. 인덱스 라벨에는 넣지 않는다. 일반 식별자, 숫자, UUID와 파일명은 그대로 남으므로 경로에 포함된 개인정보도 조회할 수 있다.
- 토큰·비밀번호·API 키·세션 키 등 명시적인 비밀 키의 값, 비밀번호 재설정과 인증 확인 값, JWT나 알려진 공급자 키 형식은 `[redacted]`로 대체하고 `PathRedacted=true`로 표시한다. 키 표시나 알려진 형식이 없는 임의 문자열은 비밀인지 판별할 수 없다. 기존 기록이나 기본 404에는 이 경로가 없다.
- 집계용 `PathShape`에는 고정된 공개 경로 단어와 민감 파일명만 남긴다. 숫자는 `:number`, UUID는 `:uuid`, 알려진 확장자가 있는 파일은 `:file.확장자`, 그 외는 `:unknown`으로 바꾼다. 예를 들어 `/.git/HEAD`, `/.git/config`, `/.env.local`, `/.env.backup`은 구분하고, 임의 이름이 붙은 백업 ZIP은 `/backup:file.zip`으로 표시한다.
- `PathClass`는 신호 유형, `PathRule`은 일치한 규칙, `PathSegment`는 첫 구간을 1로 세는 위치다. 미일치는 `none`과 0이다. 경로 이동, Git 파일·시스템 암호 파일, 기타 민감 파일, 관리, 인증·상태 확인, API 순으로 우선하고 동순위에서는 첫 일치를 남긴다. 예를 들어 `/.git/HEAD`는 `git_head`와 2, `/.env.local`은 `env_variant`와 1이다. `backup_prefix`, `env_prefix`는 접두어만으로도 생기며 `PathClass=other`일 수 있다. 일반 단어가 비슷하다는 이유로 관리 경로로 분류하지 않는다.
- `RedirectClass`는 같은 호스트·경로의 HTTP→HTTPS 전환(`https_upgrade`), 로그인 경로(`login`), 외부 이동(`external`), 기타 내부 이동(`local`), 판별 불가(`missing`), 이동 없음(`none`)이다. 301·302 상태만으로 앱 응답을 단정하지 않는다. 같은 `TraceId`의 접근 기록에서 `OriginStatus`와 `DownstreamStatus`를 비교한다. `ContentClass`는 응답 콘텐츠 유형, `ResponseBytes`는 미들웨어가 쓴 바이트 수다. 전송 인코딩 이후의 크기와 다를 수 있다. 스트림에는 세 필드가 없다.
- `QueryCount`는 구분자로 센 항목 수다. `QueryClass`는 리다이렉트, 자격증명, 검색, 페이지 이동, 스크립트·SQL 패턴 등을 분류한다. 경로와 쿼리는 각각 앞 4096바이트, 경로는 최대 12개 구간을 쓰며 초과하면 `TargetTruncated=true`다.
- `RequestHeaders`와 `ResponseHeaders`는 메서드 재정의, 인증 방식, 교차 사이트 요청, 절대 주소 리다이렉트, HttpOnly가 없는 쿠키 등 첫 번째 일치 신호만 남긴다. `RequestBody`와 `ResponseBody`는 실제 통과한 텍스트·JSON·XML·폼의 앞 4096바이트에서 자격증명, 경로 이동, SQL·스크립트 패턴을 찾는다. 원문을 별도 파일이나 로그에 쓰지 않는다. `RequestTruncated`와 `ResponseTruncated`는 버린 뒷부분이 있음을 뜻한다.
- `none`은 검사 범위에 일치 신호가 없는 경우다. `empty`, `unread`, `encoded`, `unsupported`, `invalid`는 각각 빈 데이터, 읽지 못한 데이터, 인코딩된 본문, 미지원 형식, 디코딩 오류다. CONNECT, 프로토콜 전환, gRPC와 명시적 SSE 요청은 연결을 감싸지 않고 `stream`으로 표시한다. 이때 응답 상태는 접근 기록에서 확인한다. 이 미들웨어는 요청을 차단하지 않는다. 차단은 [출발지 IP 차단](#출발지-ip-차단)의 고정 목록과, `PathClass` 기록을 근거로 하는 [의심 IP 자동 차단](ip-block.md)이 맡는다.
- TLS 협상 실패, Traefik을 통하지 않는 내부 통신과 TLS 패스스루는 HTTP 미들웨어의 범위 밖이다. 공통 송신 프록시는 이미 원본 경로를 제외한 메타데이터만 제공한다. 헤더와 본문을 분석하려면 프록시 자체의 처리 지점에 별도 구현이 필요하다.

## Traefik과 Alloy 업그레이드 전 필수 검사

차트, 바이너리 또는 플러그인을 변경할 때 병합 전에 아래 통합 검사를 실행한다. 새 버전의 접근 기록이 처리 종료 시 응답 맵을 읽지 않거나 추적 ID 연결이 끊기면 배포를 중지한다.

로컬에서는 `TRAEFIK_POLICY_TEST_CHART`에 운영 차트 경로, `TRAEFIK`과 `ALLOY`에 실행 파일의 절대 경로를 지정하고 `python3 -m tests.verify_security_observer`를 실행한다. 운영에서는 일반 상태 확인 요청으로 `PathClass=health`와 두 진입점의 기록을 대조한다. 플러그인 변경 시 Traefik 재시작이 필요하다. 문제가 생기면 Git에서 변경을 되돌리고 Helm 적용과 외부 접속을 다시 확인한다.

## 수집기 감사 기록과 범위

Grafana에서 Loki의 `{job=~"argocd|postgresql|node-auth|sms"} | json | kind="audit"`로 감사 기록을 찾는다. `TraceId`, `SpanId`, IP는 인덱스 라벨로 쓰지 않는다. 인프라와 감사 기록에는 허용된 JSON 분류만 `kind=access|security|general|audit`로 붙인다. 기존 일반 앱 로그는 그대로 두며 실제 보관 기간은 Loki 설정에 따른다.

- 일반 앱의 민감 정보 의심 줄은 원문 대신 `Action`과 `Result`만 남긴다. 문자열 분류 결과는 인증 시스템이 확정한 성공·실패와 다를 수 있다. SMS의 `event=sms_audit`는 허용된 작업, 결과, 호출자 유형, 상태 코드와 추적 ID만 재구성한다.
- Argo CD는 서버의 완료된 gRPC 세션 생성·삭제, 세션 조회와 권한 확인 및 허용된 관리 작업의 서비스, 작업, 상태, 결과만 남긴다. `GetUserInfo`와 `CanI`의 성공은 조회 RPC가 완료됐다는 뜻이다. 로그인이나 권한 부여 성공 여부는 알 수 없다. SMS로 하는 로그인은 gRPC를 거치지 않으므로 서버 로그의 성공과 실패만 `Action=login`으로 남긴다. PostgreSQL은 기존 로그의 인증 실패와 접속·종료 문구만 분류한다. 앱과 DB의 사용자명, SQL, 명령은 감사 레코드에 넣지 않는다. 두 RoleBinding은 각각 `argocd`, `database-system` 안의 모든 Pod와 로그에 대한 get 권한을 부여하며 실제 수집은 서버와 공유 DB 컨테이너로 제한한다.
- Alloy의 UID는 65534이며 보조 그룹 999로 이 노드의 `/var/log/journal`을 읽는다. 마운트는 하위 경로까지 읽기 전용이지만 프로세스는 이 그룹이 읽을 수 있는 저널 전체에 접근할 수 있다. 최초 조회는 최근 1시간부터 시작한다. `service=sshd`는 `sshd`, `sshd-session`, `sshd-auth` 프로세스 이름의 로그인 결과, `service=sudo`는 인증 실패·거부와 세션 열림만 기록한다. 세션 열림은 명령 실행 결과가 아니다. 다른 노드로 이전하기 전에 저널 경로와 GID를 다시 확인한다.
- `sum by (datname, state) (cnpg_backends_total{job="cnpg"})`는 DB별 현재 연결 수다. 30초마다 기존 exporter에서 연결 수와 대기 수를 읽고 사용자·앱 원문 대신 행 구분용 해시를 쓴다. 연결·종료 누계는 제공되지 않으며 DB의 접속 원문 기록도 켜지 않는다.
- 공통 프록시는 기존 이미지에서만 텍스트 접근 기록을 해석한다. 새 이미지에서는 JSON 접근 기록의 목적지, 크기, 지연, 추적 ID와 허용된 신호를 남긴다. 시작 후 5초 미만이고 현재 IP에 일치하는 앱이 하나면 `SourceAttribution=live_ip_candidate`로 표시한다. IP 재사용이나 NAT로 틀릴 수 있으므로 확정된 발신자가 아니다. 같은 앱의 여러 포트는 한 후보로 센다. 서로 다른 앱이 같은 IP를 쓰거나 요청이 오래됐거나 정보가 부족하면 `unknown`이다. 모든 요청이 `unknown`이면 `loki.process.infra`의 앱 목록이 여러 대상에서도 유효한 JSON 배열인지 확인한다. 주소나 로그 원문은 출력하지 않는다.
- 수집 설정 변경 시 `ALLOY`에 바이너리 절대 경로를 지정하고 `python3 -m tests.verify_audit`로 합성 이벤트의 민감값 제거, 중복 제외, 과거 IP 귀속 제외를 확인한다.
