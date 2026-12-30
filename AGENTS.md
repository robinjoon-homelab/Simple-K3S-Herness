# 에이전트 시작 지침

이 파일은 이 저장소에서 시작하는 에이전트의 공통 진입점이다. 이전 대화나 개인 메모리에 의존하지 말고 아래 시스템 요약과 작업에 해당하는 문서를 먼저 읽는다. 사용자 요청과 작업 범위는 그대로 존중하며, 이 문서 자체가 커밋·push·배포·계정 변경을 승인하지는 않는다.

## 전체 시스템

- `robinjoon-homelab`은 단일 운영자의 개인용 앱과 공통 홈랩 인프라를 관리하는 GitHub Organization이다. 노션 블로그는 여러 동등한 앱 중 하나이며 구조의 중심이 아니다. 직접 개발한 앱과 직접 구축한 오픈소스 서비스를 함께 운영한다.
- 이 저장소 `Simple-K3S-Herness`는 **배포 하네스**다. 일반 앱 소스와 비밀 값의 저장소가 아니다. 워크로드 계약, 공통 Helm Chart, 공통 인프라 선언, 구성 CLI, CI 릴리스·워크로드 적용 워크플로, `load-ci-secrets` Action, 하네스 자체 서비스인 배포 요청 API(`server/`)의 소스와 이미지 빌드를 소유한다.
- SMS 구현 코드는 별도 비공개 저장소 [`robinjoon-homelab/Secret-Manager-System`](https://github.com/robinjoon-homelab/Secret-Manager-System)에 있다. 일반 앱의 소스·빌드 CI도 해당 앱 저장소가 소유한다. SMS의 클래스·DB 스키마·관리 UI 내부 구현을 이 하네스에 복제하지 않는다.
- **제1원칙은 앱 간 격리 최소화**다. namespace와 논리 DB는 운영상의 구분이며, 공유 PostgreSQL 계정과 레지스트리 계정을 사용한다. 외부 접근 인증과 비밀의 Git·로그 노출 방지는 유지한다.

주 배포 흐름은 `앱 소스 → 앱 CI → zot 이미지 발행 → 하네스 릴리스 요청 → 하네스 Git → Argo CD → k3s 앱 실행`이다. 운영자·에이전트는 구성 CLI로 배포 계약을 변경한다. 앱 CI는 릴리스 워크플로로 기존 이미지 태그만 바꾼다. Argo CD가 읽는 것은 원격 Git이며 로컬 파일 수정이나 커밋만으로는 배포되지 않는다.

앱 저장소에서 일하는 에이전트는 배포 요청 API(`https://deploy.homelab.robinjoon.xyz`)로 워크로드를 조회·생성·수정한다. API는 GitHub API로 조회하고 호출자 GitHub 토큰으로 `apply-workload.yml`을 실행하며, 그 워크플로가 CLI로 파일을 수정해 커밋한다. 서버는 파일 수정·클러스터 접근·비밀 값 보관을 하지 않는다.

k3s의 공통 서비스는 Argo CD(GitOps 동기화), zot(이미지), 공유 PostgreSQL/CNPG(DB), Kubernetes Secrets(실행 설정), cert-manager(TLS)이며 Traefik은 기본 앱 접속을 담당한다. SMS도 하네스로 배포하는 서비스다. 다이어그램에서는 이 서비스들을 내부 컨트롤러까지 나누지 않는다. Tailscale 서브넷 라우터는 홈 LAN 접근용 별도 인프라 앱으로 배포하며 장애 복구용이 아니다. Tailscale 계정·tailnet 정책·DNS는 외부 계층에서 관리한다. VPN의 초기 인증 등록과 접속 확인 절차는 `docs/runbooks/vpn.md`에 있다. 중앙 egress TLS 검사 프록시도 별도 인프라 앱으로 배포하며, 공통 Chart가 호환 예외를 제외한 앱에 프록시와 검사 CA를 기본 제공한다. 호환 예외는 chart/values-platform.json에서 이유와 함께 관리하며 앱 코드·앱별 values는 바꾸지 않는다. 같은 프록시가 앱의 LLM 호출 입구 `llm.internal:18443`도 맡아 앱 가상 키를 확인하고, Git 밖 Secret `llm-vendor-keys`의 벤더 키로 OpenAI·Anthropic을 호출한다.

하네스는 `traefik-policy` Application으로 공용 Traefik의 HTTPS 정책을 관리한다. `infrastructure/traefik/resources.yaml`의 `HelmChartConfig`와 공용 HSTS Middleware가 일반 앱·Argo CD·레지스트리에 HTTP→HTTPS 443 전환과 HSTS를 적용한다. cert-manager는 기존 인증서 발급·갱신을 담당한다. push 후 k3s Helm Controller가 Traefik을 갱신하므로 Application의 Synced 상태와 Traefik 적용 완료는 구분한다. Traefik 갱신 중 일시적인 접속 영향이 있을 수 있으며 Argo CD 서버 재시작은 필요하지 않다. 적용 확인은 `docs/runbooks/traefik-https.md`를 따른다.

의심 IP는 `ip-block` Application의 수신 서비스가 Grafana 경보를 받아 7일간 막는다. 차단 목록은 서비스가 만드는 `ip-block/auto-blocked-clients` IngressRoute 하나에 있으며 Git에 선언하지 않는다. 조회와 해제는 `tools/ip_block.py`로만 하고, 수신 서비스나 공개 입구에 해제 기능을 두지 않는다. 운영자가 정한 고정 차단은 `infrastructure/traefik/resources.yaml`에서 따로 관리한다.

공통 워크로드 Chart의 Ingress는 Traefik과 cert-manager TLS를 필수로 사용한다. HTTP 요청은 HTTPS로 전환하고 앱 응답은 HTTPS 경로에서만 제공하며, 워크로드 values로 이 정책을 해제할 수 없다. Ingress가 없는 내부 앱은 계속 지원한다. 상세 계약과 Traefik 사전 조건은 `docs/contracts/workload.md`를 따른다.

CI와 앱 실행용 비밀은 다음처럼 구분한다.

- `load-ci-secrets` Action은 **호출 앱의 GitHub-hosted runner job 안에서** 실행된다. GitHub OIDC로 호출 저장소의 실행 신원을 증명하고 `https://secrets.homelab.robinjoon.xyz`의 SMS에서 CI 자격증명을 조회해 같은 job의 후속 step에 환경변수로 전달한다. 별도 러너 인프라나 컨테이너 서버가 아니다.
- SMS는 CI 값과 OIDC 허용 정책을 기존 공유 PostgreSQL에 저장한다. 운영자가 SMS UI·관리 API에서 직접 관리하며 하네스 배포 values에 정책을 넣지 않는다. 허용된 실행은 필요한 앱 이름(`zot`, `harness` 등)을 조회한다. 앱 이름은 권한 경계가 아니다. Organization 소속만으로 모든 실행이 허용되는 것도 아니다.
- 운영자는 SMS에서 모든 namespace의 일반 앱용 `Opaque` Kubernetes Secret을 조회·생성·수정한다. 실행용 값은 Kubernetes에만 저장하고 CI 조회에 포함하지 않는다. 전용 ServiceAccount의 클러스터 접근 권한은 하네스가 제공하며 대상·입력 제약은 SMS가 검사한다. 앱 재배포는 SMS의 역할이 아니다. SMS 자체 CI는 SMS 장애 중에도 배포할 수 있도록 GitHub Secrets를 유지한다.

## 작업별 문서

전체 관계의 대표 그림은 [단일 draw.io 관계도와 설명](docs/diagrams/README.md)이다. 이미지 도구가 없어도 위 요약과 해당 문서의 텍스트로 관계를 파악할 수 있다. 사람용 전체 문서 목록은 [문서 색인](docs/README.md)이다. 다음 상세 문서는 관련 작업에만 읽으며, 매 세션 모든 API 필드와 운영 명령을 로딩할 필요는 없다.

| 작업 | 먼저 읽을 문서 |
| --- | --- |
| 전체 관계·책임 경계 확인 | [전체 설계](docs/architecture/system.md) |
| 앱 추가·배포 구성 수정 | [워크로드 스킬](.agents/skills/homelab-k3s-workloads/SKILL.md), [워크로드 계약](docs/contracts/workload.md) |
| 하네스 CLI·Chart·공통 인프라 자체 개발 | [워크로드 계약](docs/contracts/workload.md), [테스트](docs/development/testing.md), 해당 [운영 절차](docs/README.md#운영-절차) |
| Argo CD 로그인·설정·업그레이드·복구 | [Argo CD 운영 절차](docs/runbooks/argocd.md) |
| 공용 Traefik HTTPS·HSTS 정책 | [정책 적용과 확인](docs/runbooks/traefik-https.md) |
| 의심 IP 자동 차단 확인·해제·변경 | [운영 절차](docs/runbooks/ip-block.md), [설계](docs/design/active/2026-12-27-ip-auto-block.md) |
| Slack 알림 규칙·정책 변경 | [알림 기준](docs/design/active/2026-12-27-slack-alerts.md), [정책과 복구](docs/runbooks/monitoring.md) |
| 홈 네트워크 VPN 설치·인증·접속 확인 | [VPN 운영 절차](docs/runbooks/vpn.md) |
| SMS와의 연결·허용 정책 확인 | [SMS 외부 계약](docs/contracts/sms.md), [CI 자격증명 연동 절차](docs/runbooks/load-ci-secrets.md); 내부 변경은 SMS 구현 저장소에서 수행 |
| `load-ci-secrets` Action 수정·소비 앱 CI 연결 | [`load-ci-secrets` Action](docs/contracts/load-ci-secrets.md), [Action 개발과 검증](docs/development/testing.md#공통-action-개발과-검증), [CI 자격증명 연동 절차](docs/runbooks/load-ci-secrets.md) |
| 배포 요청 API·앱 에이전트 연동 | [배포 요청 API](docs/contracts/deploy-api.md), [운영 절차](docs/runbooks/deploy-api.md) |
| 레지스트리·초기 연동 운영 | [레지스트리](docs/runbooks/registry.md), [초기 연동](docs/runbooks/bootstrap.md) |
| 중앙 egress TLS 검사 프록시 운영·앱 온보딩, LLM 게이트웨이 | [운영 절차](docs/runbooks/egress-proxy.md) |
| 문서 작성·수정 | [문서 작성 규칙](docs/development/documentation.md). 수정 후 확인 목록으로 점검한다 |

## 작업 경계와 확인

- 작업을 시작할 때 Git 상태를 확인하고 기존 사용자 변경을 보존한다. 문서의 완료 기록은 과거 확인 결과이며 현재 클러스터 건강 상태를 보증하지 않는다. 현재 상태 확인이 필요할 때만 해당 원격 Git·CI·클러스터를 읽기 전용으로 점검한다.
- **일반 앱 배포 구성 작업**은 `tools/platform.py`와 워크로드 스킬의 범위에서 처리한다. values·Argo Application을 직접 편집하거나 `kubectl apply`로 GitOps를 우회하지 않는다. 하네스 자체 기능 개발은 이 일반 앱 작업과 구분하고, 요청된 범위의 CLI·Chart·계약을 함께 수정·검증한다.
- **배포 선언은 Helm으로 만든다.** 앱은 공통 Chart를 쓴다. 인프라는 공식 차트가 있으면 그 차트를 쓰고, 없으면 `infrastructure/<이름>`에 `Chart.yaml`과 `templates/`를 둔다. 이미 있는 일반 YAML 선언은 그대로 둔다.
- **이 저장소에서 쓰지 않던 기술, 도구, 배포 방식은 사용자에게 먼저 묻고 승인을 받은 뒤 넣는다.** 무엇이고 왜 필요한지, 지금 쓰는 것으로는 왜 안 되는지를 함께 알린다. "알아서 하라"는 말은 새 기술을 들여도 된다는 승인이 아니다.
- 비밀 값은 Git·문서·로그·이미지에 기록하지 않는다. 온보딩을 위해 `local.env`, Secret의 `data`, SMS 응답이나 DB 내용을 열람·덤프하지 않는다. 값 대신 참조 이름·공개 설정·상태로 먼저 확인한다. 앱 간 공동 신뢰가 인증 생략이나 임의 권한 확대를 뜻하지 않는다.
- 앱 구성 변경은 CLI `create`·`patch`의 내장 검증과 `git diff`, 하네스 코드 변경은 관련 기존 테스트, Action 변경은 문서에 정의된 Node 24 테스트·번들 재생성을 확인한다. 문서만 바꾸었다면 링크·현재 선언과의 일치·diff를 점검한다. 로컬 검증과 실제 CI·Argo CD·앱 준비 상태 검증을 구분해 보고한다.
- 새 설계는 `docs/design/active/YYYY-MM-DD-주제.md`에 쓰고, 구현 계획이 따로 필요하면 같은 폴더에 `-plan.md`로 둔다. 도구의 기본 출력 경로(예: superpowers 스킬의 `docs/superpowers/`) 대신 이 경로를 쓴다. 구현을 마치면 결과를 계약·운영 문서에 반영하고 설계는 `docs/design/archive/`로 옮긴다.
- 구조가 바뀌면 이 요약·전체 관계도와 해당 계약 문서의 일치를 유지한다. 비밀 값이나 일시적인 이미지 태그·토큰 ID를 이 시작 지침에 복제하지 않는다.
