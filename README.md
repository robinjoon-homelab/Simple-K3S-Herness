# Simple-K3S-Herness

k3s 홈랩에 개인용 앱을 배포하는 GitOps 하네스다. 에이전트와 운영자는 Kubernetes YAML이나 Argo CD Application을 직접 쓰지 않고, 제한된 JSON 계약과 CLI(`tools/platform.py`)로 `workloads/<app>/values.json`을 관리한다. 앱 CI의 새 버전 배포는 `tools/release.py`가 기존 컨테이너의 이미지 태그만 바꾼다. 앱 저장소의 에이전트는 [배포 요청 API](https://deploy.homelab.robinjoon.xyz)로 같은 작업을 요청한다.

- 에이전트는 [AGENTS.md](AGENTS.md)부터 읽는다.
- 사람은 [문서 색인](docs/README.md)에서 필요한 문서를 찾는다.

## 저장소 구조

```text
.agents/skills/           에이전트 스킬 원본 (Codex 등이 읽음)
.claude/skills/           .agents/skills를 가리키는 심볼릭 링크 (Claude Code가 읽음)
AGENTS.md                 에이전트 공통 지침 (CLAUDE.md, GEMINI.md가 import)
argocd/                   Root Application, 앱별 Application, AppProject
chart/                    유일한 공통 Helm Chart, 모든 앱의 공통 기본값(values-platform.json), JSON Schema
docs/                     설계·계약·운영 절차·검증 기록 (docs/README.md가 색인)
grafana/                  NAS의 Grafana에 사람이 넣는 대시보드와 경보 (Argo CD가 읽지 않음)
infrastructure/           Argo CD가 배포하는 공통 인프라
  central-egress/         중앙 egress 프록시와 LLM 게이트웨이
  ip-block/               의심 IP 자동 차단
  monitoring/             로그, 메트릭, 앱 추적 수집기
  object-storage/         JuiceFS 파일 저장소
  registry/               zot의 NetworkPolicy
  shared-db/              공유 PostgreSQL
  sms-secret-access/      SMS의 Kubernetes Secret 접근 권한
  tailscale/              홈 LAN 접근용 서브넷 라우터
  traefik/                공용 HTTPS 정책
server/                   배포 요청 API 서버 소스와 이미지
tests/                    루트 테스트
tools/platform.py         워크로드 구성 CLI
tools/release.py          CI 전용 이미지 태그 변경 CLI
tools/check_docs.py       추적 문서의 링크·구조 검사
tools/render_diagram.py   draw.io 원본에서 PNG 생성
workloads/                CLI가 만든 앱별 values.json
.github/actions/          load-ci-secrets Action
.github/workflows/        릴리스, 워크로드 적용, 서버 빌드, 테스트 워크플로
```

공식 Helm 차트를 쓰는 인프라(Argo CD, zot, CNPG, Reflector, Tailscale Operator)의 값은 `argocd/managed/apps/`의 Application 안에 있다.
