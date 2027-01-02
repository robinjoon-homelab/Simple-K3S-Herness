# 워크로드 계약

## 1. 목적과 범위

워크로드 JSON의 허용 범위, 구성 CLI와 CI 릴리스 인터페이스, Argo CD의 적용 규칙을 정한다. AI 에이전트는 Kubernetes 매니페스트를 직접 생성하지 않고 이 계약과 CLI로 k3s 홈랩 앱을 배포한다.

현재 공식 지원 범위는 단순한 `Deployment` 기반 앱이다. 고가용성, 앱별 데이터베이스 인스턴스, 앱별 PostgreSQL 계정/Secret은 목표가 아니다. 공유 데이터베이스와 자체 컨테이너 레지스트리는 이 계약으로 생성하는 워크로드가 아니라, 별도의 공통 인프라로 관리한다.

### 핵심 원칙

1. 에이전트는 개별 Kubernetes YAML을 작성하지 않는다.
2. 모든 앱은 하나의 공통 Helm Chart로 렌더링한다.
3. 에이전트가 조작하는 것은 `workloads/<name>/values.json`뿐이다.
4. 앱마다 네임스페이스를 사용한다.
5. PostgreSQL은 공유 Cluster와 공유 `defaultuser`를 사용하고, 논리적 database 이름만 앱별로 나눈다.
6. 앱 CI의 릴리스 경로는 에이전트용 CLI와 분리하고 기존 컨테이너의 이미지 태그만 변경한다.

## 2. 처리 흐름

배포 구성을 생성·수정하는 흐름은 다음과 같다.

1. 운영자나 하네스의 AI 에이전트가 `tools/platform.py`의 `create`·`get`·`patch`로 워크로드를 조회하거나 변경한다. CLI가 관리하는 파일은 `workloads/<app>/values.json`과 `argocd/managed/apps/<app>.yaml`이다.
2. 운영자가 변경을 커밋·push하면 Argo CD Root Application이 Child Application을 동기화한다.
3. Child Application은 공통 Helm Chart로 워크로드를 렌더링하고 k3s에 적용한다. 앱 저장소의 에이전트는 [배포 요청 API와 워크로드 적용 워크플로](#배포-요청-api와-워크로드-적용-workflow)로 같은 CLI를 호출한다.

앱 CI는 기존 컨테이너의 이미지 태그만 바꾼다.

1. 앱 CI가 이미지를 발행한 뒤 `app`·`container`·`tag`를 입력으로 하네스 릴리스 워크플로를 호출한다.
2. 하네스의 GitHub Actions job이 `tools/release.py`로 태그를 바꾸고 커밋·push한다.
3. Argo CD Child Application이 공통 Helm Chart로 변경된 워크로드를 렌더링해 k3s에 적용한다.

Chart가 계약에 따라 다음 리소스를 렌더링한다.

- Deployment
- 선택적 Service, ConfigMap, Ingress
- Ingress 선언 시 cert-manager Certificate
- `database.name`이 있을 때 CNPG `Database`
- `database.name`이 있을 때 모든 컨테이너에 플랫폼 관리 `DB_HOST` FQDN

워크로드 계약에는 컨테이너 이미지/포트, replicas, 기존 registry Secret을 가리키는 `imagePullSecrets`, 환경변수와 ConfigMap·Secret 참조, 볼륨·마운트, 서비스·Ingress·TLS, 논리적 database 이름이 포함된다. Database 워크로드의 `DB_HOST`는 플랫폼 예약 이름이며 워크로드 values에서 직접 정의할 수 없다. StatefulSet, DaemonSet, CronJob, 임의 raw manifest, existing-secret TLS 모드는 공식 계약이 아니다.

`workload.serviceAccountName`은 선택 항목이며 같은 namespace에 이미 존재하는 ServiceAccount 이름을 받는다. 생략하면 Kubernetes 기본 ServiceAccount를 사용한다. 앱의 ServiceAccount와 권한은 별도 인프라 선언으로 관리한다. Chart는 각 앱 네임스페이스에 수집기 전용 RoleBinding을 만든다. 이 바인딩으로 `monitoring/alloy` ServiceAccount가 해당 네임스페이스의 Pod와 로그를 읽는다. SMS의 연결은 [SMS 외부 계약](sms.md#kubernetes-secret-접근-권한)을 따른다.

`imagePullSecrets`는 Secret 이름만 받는다. 레지스트리 사용자 이름, 비밀번호, 토큰은 values에 저장하지 않으며, 워크로드는 Reflector가 미리 복제한 `registry-credentials` Secret의 이름만 참조한다.

### 컨테이너 자원 요청량

공통 Chart는 `workload.containers`의 각 컨테이너에 CPU `50m`, 메모리 `512Mi`를 기본 요청량으로 설정한다. 기본값은 [플랫폼 설정](../../chart/values-platform.json)의 `platform.resourceRequests`에서 읽는다. 새 앱도 같은 값을 상속하며 CLI는 앱 values에 기본값을 복사하지 않는다.

컨테이너의 `resources.requests`에는 기본값과 다른 항목만 지정한다. `cpu`는 양의 정수에 `m`을, `memory`는 양의 정수에 `Mi`를 붙인 문자열로 쓴다. 예를 들어 `"resources": {"requests": {"memory": "768Mi"}}`를 지정하면 CPU 요청량은 `50m`로 유지된다. 두 항목을 모두 상속하려면 `resources`를 생략한다.

워크로드에서 `limits`와 `ephemeral-storage`는 허용하지 않는다. 이 규칙은 플랫폼 초기화 컨테이너와 별도 인프라에는 적용하지 않는다.

CLI와 배포 요청 API의 `patch`는 배열 전체를 교체한다. 요청량을 바꿀 때는 기존 컨테이너와 이미지 태그를 유지한 채 `workload.containers` 전체를 보낸다.

### 준비 확인

`app` 컨테이너에 `http`라는 이름의 포트가 있으면 Chart가 준비 확인을 붙인다. 3초마다 TCP로 접속하며, 포트가 열려야 새 Pod가 트래픽을 받는다. 추적을 꺼도 유지되고 앱 values로는 바꿀 수 없다.

### 전용 메트릭 포트

Pod에 `metrics`라는 이름의 컨테이너 포트를 하나 선언하면 Alloy가 해당 TCP 포트의 `/actuator/prometheus`를 수집한다. 전용 포트는 Service나 Ingress에 연결하지 않는다. Chart는 이 포트가 있는 앱에만 `platform-metrics` 수신 NetworkPolicy를 만든다. 메트릭 포트는 `monitoring` 네임스페이스에서 `app=alloy`인 Pod에만 허용하고 다른 TCP 포트와 UDP·SCTP는 허용한다. Kubernetes 수신 정책은 허용 범위를 합치므로 기존 수신 정책이 있는 앱에서는 메트릭 포트가 다른 정책으로도 열리는지, 기존 차단 범위가 달라지는지 먼저 확인한다.

### 워크로드 HTTPS 계약

공통 Chart에 `ingresses`를 선언하면 각 Ingress는 `tls.mode: cert-manager`를 반드시 지정해야 하며 Ingress class는 `traefik`으로 고정한다. Ingress를 선언하지 않는 내부 앱은 허용한다. TLS 생략·비활성화나 다른 Ingress class로 HTTP 앱 응답을 허용하는 구성은 검증에 실패한다.

Chart는 각 Ingress 선언마다 `websecure` entrypoint의 TLS Ingress 하나와 Certificate를 만든다. 기존 TLS Ingress·Certificate·Secret 이름은 유지한다. 앱별 HTTP Ingress·Traefik Middleware는 만들지 않으며 Ingress 이름은 63자 이하 DNS-1123 label이다. HTTPS 강제 설정은 워크로드 annotations로 해제할 수 없다. TLS는 Traefik에서 종료하며 Service·Pod까지의 내부 통신을 TLS로 전환하는 계약은 아니다.

공개 HTTPS 서버 인증서의 키는 ECDSA P-384로 고정한다. Chart가 각 Certificate의 `spec.privateKey`에 `algorithm: ECDSA`, `size: 384`, `rotationPolicy: Always`를 지정한다. cert-manager는 발급 때마다 새 키를 준비한 뒤 서명된 인증서와 함께 기존 TLS Secret에 반영한다. 앱별 values, CLI, 배포 요청 API에 키 선택 항목은 없다. [cert-manager의 키 교체 동작](https://cert-manager.io/docs/usage/certificate/#issuance-behavior-rotation-of-the-private-key)

HTTP→HTTPS와 HSTS는 `default` Project의 `traefik-policy` Application이 관리하는 공통 인프라 정책이다. `infrastructure/traefik/resources.yaml`은 `kube-system/platform-https-headers` Middleware와 `kube-system/traefik` HelmChartConfig를 선언한다. HelmChartConfig는 `ports.web.http.redirections.entryPoint`로 `websecure`의 외부 443 포트에 영구 리다이렉트하고, `ports.websecure.http`에서 TLS와 공용 HSTS Middleware를 적용한다. HSTS는 `max-age=31536000`이며 `includeSubDomains`·`preload`는 사용하지 않는다. 이 정책은 일반 앱·Argo CD·레지스트리를 포함한 Traefik 웹 접속에 공통으로 적용한다. cert-manager는 기존 인증서 발급·갱신을 계속 담당한다.

배포 전 Traefik의 `web`·`websecure` entrypoint, Kubernetes Ingress·CRD provider, `traefik.io`의 `Middleware` CRD와 k3s Helm Controller가 준비되어 있어야 한다. cert-manager와 플랫폼에서 지정한 ClusterIssuer도 필요하다. 공용 정책의 Application 동기화 이후 Helm Controller가 실제 Traefik 설정을 갱신하고 자동 rollout을 완료했는지 확인한다. Argo CD 서버 설정과 기존 리소스 관리 주체는 바뀌지 않고 서버 재시작도 필요하지 않다. CLI의 내장 검증과 로컬 Helm 렌더링은 정책 적용이나 실제 접속 검증을 대신하지 않는다. 적용 확인은 [공용 Traefik HTTPS 정책 적용과 확인](../runbooks/traefik-https.md)을 따른다.

## 3. 데이터베이스 모델

`infrastructure/shared-db`의 CloudNativePG Cluster 하나가 `database-system`에 배포된다. 앱이 `database.name`을 선언하면 공통 Cluster 안에 CNPG `Database` 리소스를 만들고 owner는 공유 `defaultuser`를 사용한다. 접속 Secret도 공유 `shared-db-app`을 Reflector로 앱 네임스페이스에 복제한다.

CNPG가 생성한 Secret의 `host`와 `pgpass`는 같은 네임스페이스의 짧은 Service 이름을 사용하므로 다른 네임스페이스의 복제본에서는 유효하지 않다. `dbname`과 모든 URI 키는 공유 Cluster의 bootstrap database를 가리켜 앱별 논리적 database와 일치하지 않는다. 하네스는 원본 Secret의 `data`를 수정하지 않고, 워크로드가 `database`를 선언하면 `chart/values-platform.json`이 관리하는 `shared-db-rw.database-system.svc.cluster.local`을 모든 컨테이너의 첫 번째 환경변수 `DB_HOST`로 주입한다. 이후 환경변수의 `$(DB_HOST)` 확장이 이 값을 사용할 수 있도록 순서를 고정하고, values의 수동 `DB_HOST` 선언은 렌더 단계에서 거부한다. 복제 Secret은 명시적인 `port`, `username`, `password` 참조에만 사용할 수 있으며, 다른 키 참조와 전체 `envFrom`·볼륨 마운트는 렌더 단계에서 거부한다.

CLI가 생성하는 Child Application은 Argo CD `managedNamespaceMetadata`로 앱 네임스페이스에 `simple-k3s-harness.dev/workload=true` 라벨을 붙인다. Reflector는 이 라벨 셀렉터와 일치하는 네임스페이스에만 `shared-db-app`을 자동 복제한다. 따라서 Secret 공유 범위는 모든 네임스페이스가 아니라 하네스가 관리하는 워크로드 네임스페이스로 제한된다.

데이터베이스 이름은 앱별로 구분되지만 PostgreSQL 서버, 계정, Secret은 공유된다. 이 단순화는 홈랩 목표에 맞춘 의도적인 선택이며, 계정별 권한 격리나 앱별 인스턴스 분리를 제공하지 않는다.

## 4. 컨테이너 레지스트리 모델

자체 컨테이너 레지스트리는 공식 zot Helm Chart를 사용하는 `default` Argo CD Project의 인프라 Application이다. `registry-system` 네임스페이스에 `replicaCount: 1`인 StatefulSet으로 배포하고, 이미지 데이터는 `local-path` StorageClass의 RWO PVC 하나에 저장한다. zot의 Service는 `ClusterIP`으로만 열며 외부 요청은 cert-manager 인증서로 TLS를 종료하는 Traefik Ingress를 거친다. NetworkPolicy는 `kube-system`의 Traefik에서 zot의 `5000/TCP` 포트로 들어오는 요청만 허용한다.

zot에 내장된 htpasswd 인증과 저장소 ACL을 사용하고 익명 접근은 허용하지 않는다. CI와 클러스터는 `admin` 계정 하나만 사용하며 모든 저장소의 읽기, 생성, 갱신, 삭제를 허용한다. 사람은 웹 화면에 SMS로 로그인하고, 저장소 정책에 적은 GitHub 숫자 ID만 같은 권한을 갖는다. 자세한 내용은 [웹 화면 로그인](../runbooks/registry.md#웹-화면-로그인)에 있다.

평문 비밀번호는 Git에서 제외한 `local.env`와 비밀번호 관리 도구에 보관한다. 이 값으로 htpasswd 형식의 `zot-auth`와 같은 `admin` 자격 증명을 담은 `kubernetes.io/dockerconfigjson` 형식의 `registry-credentials`를 `registry-system`에 만든다. Reflector는 `registry-credentials`를 `simple-k3s-harness.dev/workload=true` 셀렉터에 맞는 네임스페이스에만 자동 복제하고, 워크로드 values는 복제된 Secret의 이름만 `imagePullSecrets`로 참조한다. 이 단순화로 인해 해당 Secret을 읽을 수 있는 워크로드는 레지스트리의 이미지를 pull할 뿐 아니라 push, 덮어쓰기, 삭제도 할 수 있으며, 이를 홈랩 단일 운영자 환경의 의도적인 절충으로 받아들인다.

이 구성은 홈랩용 단일 인스턴스이므로 고가용성을 제공하지 않는다. zot 또는 해당 노드가 중단되면 새 Pod의 이미지 pull과 신규 배포가 실패할 수 있지만, 이미 실행 중인 Pod는 이미지를 다시 요청하지 않는 한 계속 동작한다. `local-path` 볼륨의 스냅샷과 외부 백업, 복구 검증은 이 저장소 밖의 운영 책임이며, 노드나 디스크를 잃으면 백업이 없는 이미지는 복구할 수 없다.

`registry.homelab.robinjoon.xyz`가 Traefik 진입점을 가리키도록 하는 DNS 레코드는 외부 접근의 선행 조건이지만 이 저장소에서 생성하지 않는다. Tailscale Operator와 홈 LAN 서브넷 라우터는 `default` Project의 별도 인프라 Application으로 선언한다. 공식 전용 Chart와 Connector를 사용하며 일반 워크로드 계약의 지원 범위를 확장하지 않는다. 계정·tailnet 접근 정책·경로 승인은 외부 Tailscale 관리 영역에 남고, OAuth 자격증명은 Git 밖의 Kubernetes Secret으로 등록한다. VPN은 zot 인증과 ACL을 대체하지 않으며 TLS와 zot 접근 제어는 유지한다. 설치 절차는 [VPN 운영 절차](../runbooks/vpn.md)를 따른다.

중앙 egress TLS 검사 프록시도 `default` Project의 인프라 Application이며 `central-egress` 네임스페이스의 ClusterIP Service로만 제공한다. 프록시 자체는 별도 인프라이고, 공통 Chart는 `chart/values-platform.json`의 `platform.egress`에서 프록시 환경변수·검사 CA 볼륨·Java truststore 초기화와 외부 직접 접속 차단 정책을 모든 워크로드의 기본값으로 제공한다. 앱 코드와 앱별 values는 바꾸지 않는다. 프록시 설정을 무시하는 앱은 중앙 `excludedApps`에 근거를 기록하고 주입·차단을 모두 생략한다. 예외 앱은 중앙 검사를 받지 않는 상태다. `enforceNetworkPolicy`는 기존 앱의 설정 전환과 검증을 먼저 마치기 위한 중앙 배포 단계 값이며 최종 상태는 `true`다. 이미지 digest는 `tools/release.py`가 아니라 전용 워크플로 `release-central-egress-image.yml`이 바꾸며 같은 동시성 그룹으로 직렬화한다. 절차는 [중앙 egress TLS 검사 프록시](../runbooks/egress-proxy.md)를 따른다. 같은 프록시가 앱의 LLM 호출 입구 `https://llm.internal:18443/v1`도 제공한다. 앱은 공통 `HTTPS_PROXY`를 그대로 쓰고, 자기 네임스페이스의 Secret `llm-gateway`에 든 가상 키로 인증하며, `model`에는 프리셋 `fast`, `smart`, `research` 또는 실제 모델 ID를 쓴다. 개별 등록 없이 벤더를 지정하려면 `openai/<모델 ID>` 또는 `anthropic/<모델 ID>` 형식을 쓴다. 키 발급과 확인은 [LLM 게이트웨이](../runbooks/egress-proxy.md#9-llm-게이트웨이)를 따른다.

## 5. 변경 인터페이스 계약

### AI 에이전트 CLI

에이전트가 사용할 명령은 다음 형식으로 고정한다.

```text
create NAME --image IMAGE [--kind KIND] [--db-name NAME] [--file JSON]
get NAME
patch NAME --file JSON [--if-match SHA]
```

`create`·`patch`는 스키마·Helm lint를 통과한 뒤에만 파일을 쓴다. 별도 검증·렌더링 명령은 없다. `--if-match`는 `values.json`의 Git blob SHA를 받아, values를 읽은 뒤의 변경을 덮어쓰지 않게 한다.

일반 앱 배포 구성 작업에서는 에이전트가 CLI를 우회해 values 파일, Argo Application, Helm Chart를 직접 수정하지 않는다. 하네스 자체 기능을 개발하는 작업은 이 제한과 구분하며, 요청된 범위의 CLI·Chart·계약을 함께 수정하고 검증한다. `delete`는 제공하지 않으므로 삭제가 필요하면 운영자가 별도 절차로 삭제한다.

VPN 인프라가 사용하는 `tailscale` namespace는 일반 앱 이름으로 예약하여 CLI에서 생성할 수 없게 한다.

검증은 JSON Schema와 Helm lint/렌더링에 초점을 둔다. 이것은 클러스터 API 검증, Secret 존재 확인, 네트워크 연결 확인 또는 무중단 배포 보장이 아니다.

<a id="배포-요청-api와-워크로드-적용-workflow"></a>

### 배포 요청 API와 워크로드 적용 워크플로

앱 저장소의 에이전트는 [배포 요청 API](deploy-api.md)를 사용한다. 서버는 조회를 GitHub API로 처리하고, 생성·수정은 호출자 GitHub 토큰으로 `.github/workflows/apply-workload.yml`을 실행한다. 이 워크플로는 입력을 `platform.py create`·`patch --if-match` 인자로 넘기고, 변경 파일 범위를 확인한 뒤 릴리스 워크플로와 같은 동시성 그룹에서 커밋·push한다. 계약 판단은 CLI만 한다.

### CI 릴리스 CLI

`tools/release.py NAME --container NAME --tag TAG`는 앱 CI의 이미지 push 이후 실행되는 별도 인터페이스다. 기존 워크로드와 컨테이너가 정확히 하나 존재할 때 이미지 repository와 나머지 워크로드 설정은 그대로 두고 태그만 바꾼다. OCI 태그 문법에 맞지 않는 값과 `latest`를 거부하며, 변경된 전체 values가 Helm lint를 통과하기 전에는 파일을 쓰지 않는다.

`.github/workflows/release-workload-image.yml`은 수동 또는 외부 앱 CI의 `workflow_dispatch` 입력을 받아 Python과 Helm을 준비하고, 릴리스 CLI 실행, 변경 파일 범위 확인, 커밋과 push를 처리한다. Git 인증과 경합 처리는 Actions 워크플로의 책임이며 `release.py`는 Git, 레지스트리, Argo CD, Kubernetes를 직접 조작하지 않는다. 모든 릴리스 요청은 하나의 동시성 그룹에서 직렬화한다.

AI 에이전트는 구성 변경에 `release.py`를 사용하지 않고, 앱 CI는 `platform.py patch`로 이미지 태그를 갱신하지 않는다. 이 인터페이스들 밖에서 `workloads/*/values.json`을 직접 수정하지 않는다.

## 6. Argo CD 정책

`homelab-workloads` AppProject는 소스 저장소를 이 저장소 URL(`https://github.com/robinjoon-homelab/Simple-K3S-Herness.git`)로 제한한다. 대상 서버는 기본 Kubernetes API 서버이며 앱마다 namespace가 달라 destinations의 `namespace: "*"`는 유지한다. 이는 모든 namespace에 임의로 배포한다는 운영 목표가 아니라, Child Application의 앱별 namespace를 하나의 Project에서 수용하기 위한 설정이다.

워크로드 Project는 Namespace 생성과 공통 Chart가 직접 만드는 Deployment, Service, ConfigMap, Ingress, cert-manager Certificate, CNPG Database를 허용한다. Argo CD 리소스 트리에서 컨트롤러가 만든 하위 리소스를 확인할 수 있도록 ReplicaSet, Pod, Secret, CertificateRequest, Order, Challenge도 허용한다. 공통 외부 접속 정책의 `NetworkPolicy`와 수집기용 `RoleBinding`도 허용한다. 이 하위 리소스들은 JSON 계약이 직접 생성하지 않는다. 기존 앱별 Traefik Middleware의 조회·정리를 위해 해당 허용 항목은 유지하지만 공통 Chart가 새 Middleware를 생성하지는 않는다.

공유 CNPG Cluster, zot 레지스트리, Tailscale Operator·Connector, 공용 Traefik HTTPS 정책 같은 인프라 리소스는 `default` Project의 인프라 Application과 Root Application이 관리하며, 워크로드 Project에는 이 리소스의 생성 권한을 주지 않는다. `chart/values-platform.json`은 모든 앱 values보다 먼저 병합되고 워크로드 계약에서는 덮어쓸 수 없다.

CLI가 만드는 앱 Application은 자동 동기화에 prune과 self-heal을 켠다. 공용 Traefik 정책의 `traefik-policy` Application과 Argo CD 자신을 관리하는 `argocd` Application은 자동 동기화와 self-heal을 쓰되 prune은 끈다.

## 앱 요청 추적 수집

`monitoring`의 내부 Service `app-traces`가 `simple-k3s-harness.dev/workload=true` 라벨이 있는 네임스페이스에서 OTLP/HTTP protobuf(`4318/v1/traces`, 무압축, 요청당 최대 1 MiB)를 받는다. 수신기는 앱 이름의 형식과 Pod 이름이 그 앱의 Deployment에서 나왔는지만 검사한다. 원본은 디스크나 로그에 남기지 않는다. 기존 NAS CA와 `alloy-nas`를 참조하고 NAS Loki로만 전송한다. 전송 실패 시 503을 돌려주며 SDK 재시도 한도와 메모리 대기열을 넘으면 누락될 수 있다.

Loki 레이블은 `job=app-traces`, `cluster=k3s`로 고정한다. 한 줄에 span 하나를 JSON으로 기록한다.

- `TraceId`는 소문자 16진수 32자다. `SpanId`와 `ParentSpanId`는 16자이며 부모가 없으면 빈 문자열을 쓴다.
- `StartedAt`은 UTC 기준 소수점 9자리 RFC 3339 시각이다. `StartMs`는 Unix 시각, `DurationMs`는 경과 시간이며 단위는 밀리초다. Loki 저장 시각과 호출 순서는 다를 수 있다.
- `Service`와 `Pod`는 앱과 복제본을 식별한다. `SpanKind`는 SERVER, CLIENT, INTERNAL, PRODUCER, CONSUMER 중 하나다. `Status`는 OK, ERROR, UNSET 중 하나이며 HTTP 상태가 없으면 `HttpStatus`는 0이다.
- `Operation`은 허용한 HTTP 메서드, DB 작업 또는 종류다. `DbOperation`은 DB 호출에만 쓰며 알 수 없는 작업은 DB로 표시한다. `Peer`는 허용한 호스트만 남긴다. 나머지 HTTP 클라이언트와 DB 대상은 각각 external과 database로 표시한다. 대상 목록은 [수신기](../../infrastructure/monitoring/app_traces.py)에서 관리한다.

SQL, 테이블명, 원래 span 이름, 경로, 헤더, 본문, 예외, 상태 메시지와 임의 속성은 저장하지 않는다. 수신기 로그에는 앱별 누적 건수와 고정 오류 문구만 남긴다.

### 계측과 원복

공통 Chart는 앱의 `app` 컨테이너에 공식 OpenTelemetry Java 에이전트 2.34.0을 기본으로 주입한다. JVM이 아닌 앱은 이 설정을 읽지 않는다. 초기화 컨테이너는 digest로 고정한 이미지에서 JAR를 복사한다. 기존 `JAVA_TOOL_OPTIONS`의 프록시와 truststore 설정에 `-javaagent`를 덧붙인다. `deployApi`는 [배포 API의 Python 계측](deploy-api.md#요청-추적)을 제어한다.

외부에서 들어오는 추적 문맥을 Traefik이 교체하고 중앙 프록시가 인터넷으로 내보내기 전에 제거하는지 먼저 확인한다. 프록시 예외 앱에는 계측을 주입하지 않는다. 앱이 `OTEL_` 환경변수를 직접 지정할 수 없다. SDK는 W3C Trace Context를 전달하고 HTTP 서버·클라이언트와 JDBC를 100% 표본 추출한다. 자동 로그·메트릭 전송은 끈다. 100%는 수집 성공률을 보장하지 않는다.

장애가 나면 `chart/values-platform.json`의 `platform.tracing.excludedApps`에 앱 이름과 이유를 적거나 `deployApi`를 false로 바꾸고 Git으로 반영한다. 복구 후 준비 상태와 기존 HTTPS 응답을 다시 확인한다.

### DB 호출 구분

개별 실행은 `SpanId`로 식별한다. 수신기는 `db.query.text` 또는 `db.statement`가 있고 작업과 문법이 일치할 때만 SELECT, INSERT, UPDATE, DELETE의 구조를 요약한다. `DbShape`에는 [허용한 문법](../../infrastructure/monitoring/db_shape.py)의 고정 키워드와 구두점, 연산자만 남기고 식별자·바인딩·리터럴은 모두 `?`로 표시한다. `DbFingerprint`는 이 요약만 SHA-256으로 해시한 앞 16자리 소문자 16진수다. 두 필드는 JSON 본문에만 둔다.

이름이나 값만 다른 호출은 같은 그룹에 속할 수 있다. 주석, 여러 문장, 지원하지 않는 문법, 8,192자 또는 256토큰 초과 입력은 두 필드를 비우고 기존 작업과 시간을 유지한다. 쿼리 속성이 없어도 같은 규칙을 적용한다.
