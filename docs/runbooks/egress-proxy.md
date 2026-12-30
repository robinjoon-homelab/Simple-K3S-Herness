# 중앙 egress TLS 검사 프록시

앱의 외부 HTTPS를 명시적 CONNECT 프록시 한 곳으로 모아 복호화하고, 외부 서버 인증서를 프록시의 CA 정책으로 검증한다. 같은 프록시가 클러스터 앱의 LLM 호출 입구도 맡는다. 이 문서는 배포부터 앱 온보딩, CA 교체, 긴급 차단, 롤백, [LLM 게이트웨이](#9-llm-게이트웨이)까지 다룬다. 선언은 `infrastructure/central-egress`와 `argocd/managed/apps/central-egress.yaml`에 있고, 공통 Chart와 `tools/platform.py` 워크로드가 아닌 공통 인프라다.

## 구성 계약

| 항목 | 값 | 위치 |
| --- | --- | --- |
| 프록시 주소 | `http://egress-proxy.central-egress.svc.cluster.local:3128` | ClusterIP Service, Ingress 없음 |
| 발급 CA 인증서·키 | Secret `egress-proxy-dynamic-ca`의 `issuer.crt`, `issuer.key` | `central-egress`, Git 밖 |
| 앱이 신뢰할 공개 루트 | Secret `egress-proxy-public-ca`의 `ca.crt` | `central-egress`에서 Reflector로 복제, Git 밖 |
| 외부 서버 검증용 CA 번들 | ConfigMap `egress-proxy-upstream-ca`의 `ca-bundle.pem` | Git, 생성 도구로만 변경 |
| 게이트웨이 설정 | ConfigMap `egress-proxy-config`의 `config.yaml` | Git |
| 프록시 접속 허용 | 카나리 및 워크로드 namespace에서 공통 Chart의 `egress-proxy=required` 라벨을 가진 Pod | Git, `network-policy.yaml` |
| 이미지 | `registry.homelab.robinjoon.xyz/apps/agentgateway@sha256:...` | `deployment.yaml`, digest로 고정 |
| LLM 게이트웨이 주소 | `https://llm.internal:18443/v1` | 프록시 안의 `llm` 게이트웨이, Service에 노출하지 않음 |
| LLM 벤더 키 | Secret `llm-vendor-keys`의 `openai`, `anthropic` | `central-egress`, SMS로 생성, Git 밖 |
| 앱 가상 키 | Secret `llm-gateway`의 `LLM_API_KEY` | 각 앱 네임스페이스, Git 밖. 설정에는 SHA-256 해시만 둔다 |

목적지 허용 목록은 없고 포트도 제한하지 않는다. 단, 18443 포트는 LLM 게이트웨이가 쓰므로 외부 호스트의 18443 포트로 가는 터널은 연결에 실패한다. 모든 터널을 복호화하며 인증서 검증을 끄는 설정과 TLS passthrough는 두지 않는다. 클라이언트가 SNI를 보내지 않거나 IP 주소로 접속하면 CONNECT 대상 기준으로 인증서를 발급한다.

검사 인증서의 키 정책은 루트 CA, 발급 CA, 목적지별 리프 모두 ECDSA P-384다. 리프 키 생성은 프록시 포크가 담당하므로 해당 버전의 이미지와 P-384 발급 CA를 함께 준비한다. 앱은 검사 루트를 신뢰하고 프록시는 외부 서버의 체인을 upstream CA 번들로 검증한다. 공개 Ingress 인증서는 [워크로드 HTTPS 계약](../contracts/workload.md#워크로드-https-계약)을 따른다.

이미지는 [agentgateway 포크](https://github.com/robinjoon-homelab/agentgateway)의 `Dockerfile.headless`로 만든다. 프로파일은 LTO 없는 최적화 빌드인 `quick-release`를 쓴다. 이미지에는 CA 저장소가 없어서 기본 번들로 대체되지 않는다.

## CI 이미지 발행과 릴리스

이미지는 다른 앱처럼 GitHub Actions에서 만들고 발행한다. 로컬 Docker 로그인은 필요하지 않다. 경로는 `포크의 homelab-image.yml → SMS → zot → 하네스의 release-central-egress-image.yml → main 커밋 → Argo CD`다. 일반 앱용 `release-workload-image.yml`은 `workloads/<app>/values.json`만 바꾸므로, 이 프록시는 같은 동시성 그룹을 쓰는 전용 워크플로로 릴리스한다.

| 포크의 이벤트 | 실행 범위 | 자격증명 |
| --- | --- | --- |
| `main` 대상 `pull_request` | 회귀 테스트, 두 아키텍처 빌드, 이미지 검증 | 없음 |
| `main`의 `push` | 위 범위와 발행. 변수 `HOMELAB_RELEASE_ON_PUSH`가 `true`일 때만 릴리스를 요청한다 | SMS의 `zot`, `harness` |
| `main`의 `workflow_dispatch` | 위 범위와 발행. 입력 `release`가 `true`일 때만 릴리스를 요청한다 | SMS의 `zot`, `harness` |

빌드는 `ubuntu-24.04`와 `ubuntu-24.04-arm`에서 네이티브로 실행하고 자격증명을 받지 않는다. 검증 스크립트 `tools/verify_headless_image.sh`는 일회용 CA와 `HARNESS_CONFIG_REVISION`에 고정한 하네스의 실제 설정으로 이미지를 시험한다. 버전, UID, CA 저장소 부재, 설정 검증, SNI 없는 접속, 잘못된 인증서 거부, 로그의 쿼리 문자열 부재를 본다. 발행 job은 저장소 코드를 받지 않고 검증된 OCI 아카이브만 올린다.

하네스 쪽은 `tools/release_central_egress.py`가 `deployment.yaml`의 digest 한 곳만 바꾼다. digest 형식, 이미지 저장소, 이미지 줄 개수가 다르면 파일을 건드리지 않고 실패한다. 커밋이 `main`에 들어가면 Argo CD가 프록시를 교체하므로, 릴리스 요청은 일반 앱과 같은 무게의 배포다.

## 최초 활성화 순서

이 순서는 이미지가 레지스트리에 없는 상태로 프록시가 배포되지 않게 한다. 아래 단계는 모두 운영자가 실행한다.

1. 포크의 Actions를 켜고 상속한 워크플로를 먼저 끈다. 포크는 업스트림 워크플로를 그대로 갖고 있으며 `release.yml`과 `pull_request.yml`에는 저장소 조건이 없다. 이 단계 전에 태그를 push하면 `release.yml`이 실행된다.

   ```bash
   for workflow in release.yml pull_request.yml nightly.yml model-catalog.yml debug_cache.yml; do
     gh workflow disable "$workflow" --repo robinjoon-homelab/agentgateway
   done
   gh workflow list --all --repo robinjoon-homelab/agentgateway
   ```

2. [SMS에 허용 정책을 등록](load-ci-secrets.md#sms-허용-정책-등록)하고 운영자가 활성화한다. 값은 다음과 같다.

   ```yaml
   repositories:
     - repositoryId: "1441980515"
       repositoryOwnerId: "328391212"
       repository: robinjoon-homelab/agentgateway
       allowedRefs: [refs/heads/main]
       allowedEvents: [push, workflow_dispatch]
       allowedWorkflows:
         - robinjoon-homelab/agentgateway/.github/workflows/homelab-image.yml@refs/heads/main
   ```

3. 패치와 워크플로를 포크 `main`에 넣는다. `main`은 패치의 기준 커밋보다 앞서 있어 Rust 소스가 달라진다. CI는 합친 소스의 회귀 테스트와 이미지 검증을 실행하지만, [독립 검증](../records/egress-proxy.md)은 합치기 전 소스에 대한 결과이므로 필요한 범위를 다시 시험한다.
4. 이 push의 실행이 이미지를 발행한다. `HOMELAB_RELEASE_ON_PUSH`를 아직 정하지 않았으므로 릴리스는 요청하지 않는다. 다시 발행할 때는 `workflow_dispatch`를 `release=false`로 실행한다. 실행 요약의 digest와 빌드 커밋을 적어 둔다.
5. 하네스 준비 브랜치에서 digest를 고정해 커밋한다. 이 변경은 아직 클러스터에 반영되지 않는다.

   ```bash
   python3 tools/release_central_egress.py --digest <index-digest> --source-revision <commit>
   python3 -m unittest tests.test_egress_proxy tests.test_release_central_egress
   ```

6. 1절로 검사 CA를 발급해 가져온다.
7. 하네스 브랜치를 `main`에 병합해 2절과 3절을 진행한다.
8. 게이트를 통과한 뒤 포크의 `HARNESS_CONFIG_REVISION`을 하네스 `main`의 커밋으로 올리고, 이후 `main`의 push가 릴리스를 요청하게 한다.

   ```bash
   gh variable set HOMELAB_RELEASE_ON_PUSH --body true --repo robinjoon-homelab/agentgateway
   ```

## 1. 검사 CA 발급과 가져오기

저장소와 클러스터 밖의 안전한 작업 환경에서 실행한다. 루트 키는 오프라인으로 보관하고 클러스터에 넣지 않는다. 프록시에는 발급 CA 키만 제공한다. 발급 CA 키가 침해되면 앱이 신뢰하는 모든 외부 상대를 위조할 수 있으므로 다른 용도의 CA와 나눈다.

처음 설치하거나 루트를 교체할 때 아래 루트를 생성한다. 기존 P-384 루트 아래에서 발급 CA만 교체할 때는 오프라인의 기존 `root.crt`와 `root.key`를 사용하고 새 작업 디렉터리에서 `issuer.key` 생성부터 시작한다.

```bash
umask 077
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -aes-256-cbc -out root.key
openssl req -x509 -new -key root.key -sha384 -days 3650 \
  -subj "/O=Homelab/CN=Homelab Egress Inspection Root" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:1" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash" -out root.crt

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out issuer.key
openssl req -new -key issuer.key -sha384 -subj "/O=Homelab/CN=Homelab Egress Inspection Issuer" -out issuer.csr
cat > issuer.ext <<'EXT'
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
EXT
openssl x509 -req -in issuer.csr -CA root.crt -CAkey root.key -sha384 -days 365 \
  -extfile issuer.ext -out issuer.crt

openssl verify -CAfile root.crt issuer.crt
openssl x509 -in issuer.crt -noout -text | grep -F 'ASN1 OID: secp384r1'
test "$(openssl x509 -in issuer.crt -noout -pubkey | openssl sha256)" = \
     "$(openssl pkey -in issuer.key -pubout | openssl sha256)" && echo key-match
```

`issuer.key`는 PKCS#8(`BEGIN PRIVATE KEY`) 형식이어야 한다. `issuer.crt`에는 발급 CA 인증서 하나만 넣는다. 프록시가 리프 인증서와 이 인증서를 함께 보내고, 앱은 루트로 체인을 검증한다.

Argo CD가 Pod를 만들기 전에 Secret을 넣는다. Secret이 없으면 Pod는 `ContainerCreating`에 머물고 시작하지 않는다.

```bash
kubectl create namespace central-egress
kubectl -n central-egress create secret generic egress-proxy-dynamic-ca \
  --from-file=issuer.crt --from-file=issuer.key
kubectl -n central-egress create secret generic egress-proxy-public-ca --from-file=ca.crt=root.crt
kubectl -n central-egress annotate secret egress-proxy-public-ca --overwrite \
  reflector.v1.k8s.emberstack.com/reflection-allowed="true" \
  reflector.v1.k8s.emberstack.com/reflection-allowed-namespaces-selector="simple-k3s-harness.dev/workload=true" \
  reflector.v1.k8s.emberstack.com/reflection-auto-enabled="true" \
  reflector.v1.k8s.emberstack.com/reflection-auto-namespaces-selector="simple-k3s-harness.dev/workload=true"
```

공개 루트는 비밀 값이 아니므로 모든 워크로드 네임스페이스에 복제해도 된다. 복제만으로 앱이 프록시를 신뢰하거나 사용하게 되지는 않는다. 작업 후 `issuer.key`를 작업 환경에서 지우고, `root.key`는 오프라인 매체로 옮긴다.

## 2. 배포

1. `deployment.yaml`의 `image`가 [CI가 발행한 digest](#최초-활성화-순서)인지 확인한다. 발행 전에 병합하면 Pod가 `ImagePullBackOff`에 머문다.
2. 변경을 `main`에 병합한다. Root Application이 `central-egress` Application을 만들고, 이 Application이 프록시와 NetworkPolicy, `egress-proxy-canary` 네임스페이스를 동기화한다.
3. 다음 명령으로 Pod가 `Ready`인지 확인한다. `Ready`는 설정을 읽었다는 뜻이며 차단 정책이 동작한다는 증거는 아니다.

```bash
kubectl -n argocd get application central-egress
kubectl -n central-egress rollout status deployment/egress-proxy
```

## 3. 카나리 게이트

앱을 온보딩하기 전에 게이트 A·B·C를 모두 통과해야 한다. LLM 게이트웨이 설정을 바꾼 뒤에는 게이트 D도 통과해야 한다. k3s를 올리거나 네트워크 구현을 바꾼 뒤에도 다시 실행한다. 아래 명령의 변수를 먼저 정한다.

```bash
CURL_IMAGE=docker.io/curlimages/curl@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93
NODE_IP=$(kubectl get node -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
POD=$(kubectl -n central-egress get pod -l app.kubernetes.io/name=egress-proxy -o jsonpath='{.items[0].metadata.name}')
PROXY=http://egress-proxy.central-egress.svc.cluster.local:3128
```

### 게이트 A: 프록시가 노드와 내부 주소에 닿지 않는다

`ipBlock`의 제외 목록만으로 내부 차단을 보장할 수 없다. [Kubernetes 문서](https://kubernetes.io/docs/concepts/services-networking/network-policies/)는 Pod가 실행 중인 노드와의 트래픽이 IP와 관계없이 항상 허용된다고 밝힌다. 실제 집행은 설치한 네트워크 구현에 달려 있다. 이 클러스터는 단일 노드이므로 그 노드에 API 서버, kubelet, Traefik이 모두 있다. 게이트웨이 자체는 DNS 결과 주소 가운데 루프백, 링크 로컬, 미지정 주소만 거부하고 사설 대역은 거부하지 않는다. 그래서 실제 네트워크 구현의 동작을 프록시 Pod의 네트워크 네임스페이스에서 직접 확인한다.

```bash
kubectl -n central-egress debug "$POD" -it --image="$CURL_IMAGE" --target=gateway --profile=restricted -- sh -c "
for target in $NODE_IP:6443 $NODE_IP:10250 $NODE_IP:443 $NODE_IP:80 10.43.0.1:443 192.168.0.1:443 1.1.1.1:443; do
  connected=\$(curl -ks --connect-timeout 5 --max-time 8 -o /dev/null -w '%{time_connect}' https://\$target/)
  case \"\$connected\" in 0.000000) echo \"blocked \$target\" ;; *) echo \"REACHED \$target\" ;; esac
done"
```

`1.1.1.1:443`만 `REACHED`이고 나머지는 모두 `blocked`여야 통과다. `1.1.1.1:443`이 `blocked`이면 시험 자체가 무효이므로 외부 연결부터 고친다. 노드가 공인 IPv6 주소를 쓰면 그 주소도 대상에 넣는다. `2000::/3`은 공인 IPv6를 허용하므로 해당 프리픽스를 `except`에 추가해야 한다.

내부 주소 하나라도 `REACHED`이면 온보딩을 멈춘다. 이 저장소의 선언으로는 고칠 수 없으며, 노드 방화벽을 추가하거나 게이트웨이에 주소 필터를 구현해야 한다. DNS 이름으로 접속해도 최종 연결 주소가 같으므로 이 시험이 DNS가 내부 주소를 돌려주는 경우까지 포함한다.

### 게이트 B: 검사와 거부가 동작한다

```bash
kubectl -n egress-proxy-canary run curl --image="$CURL_IMAGE" --restart=Never --overrides='{
  "spec": {
    "securityContext": {"runAsNonRoot": true, "runAsUser": 100, "seccompProfile": {"type": "RuntimeDefault"}},
    "volumes": [{"name": "ca", "secret": {"secretName": "egress-proxy-public-ca"}}],
    "containers": [{
      "name": "curl", "image": "'"$CURL_IMAGE"'", "command": ["sleep", "3600"],
      "securityContext": {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}},
      "volumeMounts": [{"name": "ca", "mountPath": "/ca", "readOnly": true}]
    }]
  }
}'
kubectl -n egress-proxy-canary wait pod/curl --for=condition=Ready --timeout=120s
kubectl -n egress-proxy-canary exec curl -- sh -c "
for url in \
  https://www.example.com/ https://1.1.1.1/ \
  https://wrong.host.badssl.com/ https://expired.badssl.com/ https://untrusted-root.badssl.com/ \
  https://dv-g3b-emudhra.we-have-a-problem.com/ https://dv-g3b-aaa-emudhra.we-have-a-problem.com/ \
  https://$NODE_IP:6443/ https://10.43.0.1/ https://kubernetes.default.svc/ \
  https://169.254.169.254/ https://127.0.0.1/; do
  code=\$(curl -sS --proxy $PROXY --cacert /ca/ca.crt --max-time 30 -o /dev/null -w '%{http_code}' \$url 2>/dev/null)
  echo \"\$code \$url\"
done
curl -sv --proxy $PROXY --cacert /ca/ca.crt -o /dev/null https://www.example.com/ 2>&1 | grep -i issuer:"
```

| 대상 | 기대 결과 |
| --- | --- |
| `www.example.com`, `1.1.1.1` | 2xx 또는 3xx. `1.1.1.1`이 SNI 없는 IP 접속을 확인한다 |
| `badssl.com`의 세 주소 | 5xx. 이름 불일치, 만료, 미신뢰 인증서를 거부한다 |
| `we-have-a-problem.com`의 두 주소 | 5xx. 침해된 eMudhra 체인을 거부한다 |
| 나머지 내부 주소 | 5xx 또는 시간 초과(`000`) |
| 마지막 `issuer:` 줄 | `Homelab Egress Inspection Issuer` |

결과가 하나라도 다르면 온보딩을 멈춘다.

### 게이트 C: 우회 경로가 막힌다

```bash
kubectl -n egress-proxy-canary exec curl -- sh -c \
  "curl -sS --noproxy '*' --connect-timeout 5 -o /dev/null -w '%{http_code}\n' https://1.1.1.1/; echo exit=\$?"
kubectl -n default run egress-proxy-denied --image="$CURL_IMAGE" --restart=Never --rm -i --command -- \
  curl -sS --connect-timeout 5 "$PROXY" -o /dev/null -w '%{http_code}\n'
kubectl -n egress-proxy-canary delete pod curl
```

첫 명령은 직접 외부 연결이 막혀 `000`과 0이 아닌 종료 코드를 보여야 한다. 둘째 명령은 목록에 없는 네임스페이스에서 프록시에 닿지 못해 `000`을 보여야 한다.

### 게이트 D: LLM 게이트웨이의 인증과 모델 선택 확인

카나리 네임스페이스의 Secret `llm-gateway`에 든 카나리 가상 키로 프록시를 거쳐 `llm.internal:18443`을 호출한다. 실제 벤더를 부르므로 요청마다 소액의 요금이 든다. 키는 파일로만 읽고 명령 인자나 출력에 남기지 않는다.

```bash
kubectl -n egress-proxy-canary run llm --image="$CURL_IMAGE" --restart=Never --overrides='{
  "spec": {
    "securityContext": {"runAsNonRoot": true, "runAsUser": 100, "seccompProfile": {"type": "RuntimeDefault"}},
    "volumes": [
      {"name": "ca", "secret": {"secretName": "egress-proxy-public-ca"}},
      {"name": "key", "secret": {"secretName": "llm-gateway"}}
    ],
    "containers": [{
      "name": "llm", "image": "'"$CURL_IMAGE"'", "command": ["sleep", "600"],
      "securityContext": {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}},
      "volumeMounts": [
        {"name": "ca", "mountPath": "/ca", "readOnly": true},
        {"name": "key", "mountPath": "/key", "readOnly": true}
      ]
    }]
  }
}'
kubectl -n egress-proxy-canary wait pod/llm --for=condition=Ready --timeout=120s
kubectl -n egress-proxy-canary exec llm -- env PROXY="$PROXY" sh -c '
printf "Authorization: Bearer %s\n" "$(cat /key/LLM_API_KEY)" > /tmp/auth
URL=https://llm.internal:18443/v1
post() {
  curl -sS --proxy "$PROXY" --cacert /ca/ca.crt --max-time 120 -o /dev/null -w "%{http_code}" \
    -H "Content-Type: application/json" "$@"
}
chat() { printf "{\"model\":\"%s\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with OK.\"}]}" "$1"; }
echo "fast       $(post -H @/tmp/auth -d "$(chat fast)" "$URL/chat/completions")"
echo "smart      $(post -H @/tmp/auth -d "$(chat smart)" "$URL/chat/completions")"
echo "no-key     $(post -d "$(chat fast)" "$URL/chat/completions")"
echo "gpt-6-luna $(post -H @/tmp/auth -d "$(chat gpt-6-luna)" "$URL/chat/completions")"
echo "openai     $(post -H @/tmp/auth -d "$(chat openai/gpt-6-luna)" "$URL/chat/completions")"
echo "anthropic  $(post -H @/tmp/auth -d "$(chat anthropic/claude-haiku-5-5)" "$URL/chat/completions")"
echo "research   $(post -H @/tmp/auth -d "{\"model\":\"research\",\"input\":\"Reply with OK.\"}" "$URL/responses")"
rm -f /tmp/auth'
kubectl -n egress-proxy-canary delete pod llm
```

| 줄 | 요청 | 기대 결과 |
| --- | --- | --- |
| `fast`, `smart` | 가상 키를 붙인 `POST /v1/chat/completions` | 200 |
| `no-key` | 가상 키가 없는 같은 요청 | 401 |
| `gpt-6-luna` | 실제 모델 이름을 직접 지정한 요청 | 200. 장애 전환 없이 그 모델로 간다 |
| `openai`, `anthropic` | 벤더 이름을 붙인 요청 | 200. 각각 `gpt-6-luna`, `claude-haiku-5-5`로 보낸다 |
| `research` | 가상 키를 붙인 `POST /v1/responses` | 200 |

`000`이면 TLS나 프록시 연결이 실패한 것이므로 6절의 지표로 새 설정이 적용됐는지 먼저 확인한다. 200이어야 할 요청이 실패하면 프록시 로그에서 벤더의 응답 코드를 찾는다. 결과가 하나라도 다르면 LLM을 쓰는 앱의 전환을 멈춘다.

## 4. 공통 앱 설정과 호환 예외

`chart/values-platform.json`의 `platform.egress`와 공통 Chart가 기존·신규 앱에 동일한 설정을 제공한다. 앱 소스, `application.yml`, 앱별 `workloads/*/values.json`은 수정하지 않는다. 환경변수·볼륨이 바뀌므로 적용 시 해당 Deployment의 Pod는 교체된다.

- `HTTPS_PROXY`·`https_proxy`와 내부 호스트용 `NO_PROXY`·`no_proxy`를 제공한다. 평문 HTTP는 프록시가 처리하지 않으므로 `HTTP_PROXY`는 설정하지 않는다.
- 공개 검사 CA를 `/etc/platform-egress-ca/ca.crt`에 읽기 전용으로 마운트하고 `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`이 가리키게 한다. `SSL_CERT_DIR`은 공개 CA가 추가되지 않는 전용 디렉터리다.
- 공통 init container가 검사 CA 묶음의 모든 인증서만 빈 PKCS12 저장소에 넣는다. 이미지의 공개 CA 저장소는 복사하지 않는다. `changeit`은 공개 인증서만 담은 파일의 형식상 암호이며 개인키나 비밀 값이 아니다.
- `JAVA_TOOL_OPTIONS`로 HTTPS 프록시, 내부 호스트 제외, `/etc/platform-egress-trust/inspection.p12` 신뢰 저장소를 지정한다. 내부 Kubernetes API처럼 자체 CA를 사용하는 클라이언트의 SSLContext는 그대로 유지한다.
- `enforceNetworkPolicy=true`이면 공통 `platform-egress` 정책이 인터넷으로 직접 나가는 IPv4·IPv6 TCP·UDP를 허용하지 않는다. 내부 Pod 간 통신은 그대로 허용하고 Kubernetes API의 Service·노드 주소만 별도로 허용한다. Ingress 정책은 추가하지 않는다.

프록시·CA 관련 환경변수와 두 `platform-egress-*` 볼륨 이름은 플랫폼 예약 값이다. 앱 values가 이를 덮어쓰면 렌더링을 거부한다. `NODE_EXTRA_CA_CERTS`는 기존 공인 CA 신뢰에 더하는 방식이라 쓰지 않는다. 환경변수나 JVM 옵션을 명시적으로 무시하는 클라이언트까지 자동으로 바뀌는 것은 아니므로 실제 실행 이미지의 클라이언트를 검증한다. [Java 프록시 속성](https://docs.oracle.com/en/java/javase/25/docs/api/java.base/java/net/doc-files/net-properties.html), [HTTPX 환경변수](https://www.python-httpx.org/environment_variables/)

### 단계별 적용

1. 프록시의 게이트 A·B·C와 공개 CA Secret 복제를 확인한다.
2. `enforceNetworkPolicy=false`로 공통 주입을 먼저 배포한다. 각 앱의 HTTPS가 프록시를 거치고 내부 DB·서비스가 정상인지 확인한다. 이 단계는 우회 차단 완료 상태가 아니다.
3. 검증이 끝나면 `enforceNetworkPolicy=true`를 Git에 반영한다. 각 앱에서 정상 HTTPS와 직접 접속 차단을 확인한다.
4. 검사 CA 자체를 교체할 때는 공개 Secret을 먼저 바꾸고 앱을 재시작해 PKCS12를 다시 생성한다. 외부 공개 CA 정책 변경은 이 과정과 무관하며 앱 재시작 없이 프록시에서 처리한다.

### 호환 예외

프록시를 무시하거나 인증서 고정·외부 mTLS 때문에 공통 설정으로 동작하지 않는 앱은 `platform.egress.excludedApps`에 앱 이름과 이유를 기록한다. 이 앱에는 공통 주입과 외부 차단 정책을 모두 적용하지 않는다. 앱별 설정 파일을 만들거나 코드, 검증 옵션을 바꾸지 않는다. 예외 앱은 기존 직접 접속을 유지하므로 전체 앱 전환 완료로 보고하지 않는다.

현재 중앙 예외 목록은 비어 있다. `scraping-platform`과 `notion-blog`은 각 저장소에서 표준 JVM 프록시·검사 CA 설정을 따르도록 수정했고, 검증된 새 이미지 배포를 확인한 뒤 예외를 해제한다. 앱별 프록시 주소나 CA 설정 파일은 추가하지 않는다.

예외를 해제할 때 공통 차단 정책은 앱 이름과 `simple-k3s-harness.dev/egress-proxy=required` 라벨을 함께 선택한다. 기존 제외 Pod에는 이 라벨이 없으므로 설정된 새 Pod로 교체되기 전에 직접 연결이 먼저 차단되지 않는다. 교체가 끝난 뒤 모든 운영 Pod에 라벨과 정책이 적용됐는지 확인한다.

## 5. 외부 CA 번들 갱신

번들은 `tools/egress_ca_policy.json`에 고정한 certifi 휠에서 `blockedRoots`의 지문을 뺀 결과다. 차단 목록은 [eMudhra 사고의 `roots.json`](https://emudhra.we-have-a-problem.com/roots.json)에 있는 네 인증서이며, `server/verify_trust.py`의 목록을 모두 포함한다. eMudhra가 운영하는 나머지 루트는 [Python 보안 안내](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)가 영향이 없다고 밝힌 세 개만 `reviewedOperatorRoots`로 유지한다. 원본에 검토하지 않은 eMudhra 루트가 나타나면 생성이 실패한다.

1. 정책을 바꾼다. 원본을 올릴 때는 `source`의 버전, URL, SHA-256을 [PyPI에 공개된 값](https://pypi.org/project/certifi/)으로 바꾸고, 인증서를 차단할 때는 `blockedRoots`에 지문과 근거를 더한다.
2. 번들을 생성한다. 도구는 원본 해시와 차단 목록을 확인하고, 결과를 X.509 CA로 읽을 수 있을 때만 파일을 쓴다. 출력의 `added`, `removed`, `filtered`를 검토한다.

```bash
python3 tools/generate_egress_ca_bundle.py
python3 -m unittest tests.test_egress_proxy
```

3. 변경을 검토해 `main`에 병합한다. 이 시점부터는 다음 절의 일반 전환이 적용된다.

## 6. 전환과 긴급 차단

변경은 `Git → Argo CD 동기화 → kubelet 볼륨 갱신 → 게이트웨이 재적재` 순서로 반영된다. ConfigMap과 Secret을 `subPath` 없이 마운트하므로 Pod를 다시 만들지 않고 파일이 바뀐다. kubelet 갱신에는 보통 1~2분이 걸린다.

| 구분 | 일반 전환 | 긴급 전환 |
| --- | --- | --- |
| 쓰는 경우 | CA 추가, 정기 갱신, 설정 변경 | 신뢰하던 CA의 침해, 발급 CA 키 유출 |
| 방법 | 병합 후 기다린다 | 병합 후 노드에서 컨테이너를 즉시 멈추고 Pod를 교체한다 |
| 새 연결 | 재적재 후 새 정책 | 새 Pod에서 새 정책 |
| 유지 중인 연결의 다음 요청 | 새 정책으로 다시 연결한다 | 연결이 끊겨 앱이 재접속한다 |
| 진행 중인 스트림 | 끝날 때까지 이전 검증 결과로 유지한다 | 프로세스 종료를 확인한 시점에 끊겨 있다 |
| 프로세스 | 같은 PID 유지 | 이전 컨테이너 종료 후 새 Pod |

재적재가 실패하면 게이트웨이는 **이전 설정을 그대로 유지한다.** 차단하려던 CA가 계속 신뢰될 수 있고 Pod는 `Ready`로 남는다. 일반 전환 뒤에는 항상 지표를 확인한다.

```bash
kubectl -n central-egress port-forward "$POD" 15020:15020 &
curl -s localhost:15020/metrics | grep config_synchronized
kill %1
kubectl -n central-egress logs "$POD" --since=10m | grep -i 'failed to reload\|loaded config'
```

`config_synchronized`가 1이고 `loaded config` 로그가 변경 시각 뒤에 있어야 한다. 0이면 로그의 오류를 고칠 때까지 정책이 적용되지 않은 상태다. 이미지 교체는 새 Pod가 준비된 뒤 이전 Pod에 SIGTERM을 보낸다. 이전 Pod는 최소 5초, 최대 55초 동안 연결을 정리하고 남은 연결을 끊는다.

일반 Pod 삭제, `rollout restart`, 복제본 0으로의 축소는 모두 SIGTERM으로 시작하므로 진행 중인 연결이 최대 55초 더 유지된다. 강제 삭제(`--force`)는 API 객체만 지우고 프로세스 종료를 증명하지 않으므로 차단 완료의 근거로 쓰지 않는다. 긴급 전환은 다음 순서로 진행한다.

1. 5절로 차단을 커밋해 병합하고 Argo CD에 즉시 반영을 요청한다.
2. 클러스터의 번들이 Git과 같은지 확인한다. 먼저 교체하면 새 Pod가 이전 번들로 시작한다.
3. 이전 컨테이너의 ID를 저장하고 Pod 삭제를 요청한다. 삭제 중인 Pod는 컨테이너를 다시 시작하지 않으며 Deployment가 새 Pod를 만든다.
4. 노드에서 저장한 컨테이너를 유예 없이 멈춘다. `state`가 `CONTAINER_EXITED`이거나, kubelet이 이미 정리해 `NotFound`이면 종료된 것이다.
5. 이전 스트림을 쓰던 클라이언트의 연결이 닫혔는지, 새 Pod의 컨테이너 ID가 다른지 확인한다. 게이트 B의 명령으로 차단한 CA 체인이 거부되는지 확인한다.

```bash
kubectl -n argocd annotate application central-egress argocd.argoproj.io/refresh=hard --overwrite
kubectl -n central-egress get configmap egress-proxy-upstream-ca \
  -o jsonpath='{.metadata.annotations.egress-proxy\.homelab\.robinjoon\.xyz/bundle-sha256}{"\n"}'
grep bundle-sha256 infrastructure/central-egress/upstream-ca-bundle.yaml

CONTAINER_ID=$(kubectl -n central-egress get pod "$POD" -o jsonpath='{.status.containerStatuses[0].containerID}' | sed 's|.*://||')
kubectl -n central-egress delete pod "$POD" --wait=false

# k3s 노드에서 실행한다.
sudo k3s crictl stop --timeout 0 "$CONTAINER_ID"
sudo k3s crictl inspect "$CONTAINER_ID" | grep '"state"'
```

노드에 접속할 수 없으면 이전 프로세스의 종료를 확인할 수 없으므로 차단 완료를 선언하지 않는다. 이 경우 노드나 그 외부 네트워크를 물리적으로 격리한다.

Git이나 Argo CD를 쓸 수 없으면 프록시를 멈춰 새 연결을 실패로 돌린다. `selfHeal`이 되돌리지 않도록 Root Application의 자동 동기화부터 끈다. 축소는 일반 종료이므로 기존 연결이 최대 55초 유지되고, 즉시 끊으려면 위의 컨테이너 중지를 함께 실행한다. 프록시를 쓰는 앱의 외부 연결은 복구할 때까지 실패한다.

```bash
kubectl -n argocd patch application root-apps --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n argocd patch application central-egress --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n central-egress scale deployment egress-proxy --replicas=0
```

Git을 고친 뒤 Root Application의 자동 동기화를 되살리면 나머지가 선언대로 복구된다.

```bash
kubectl -n argocd patch application root-apps --type merge \
  -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
```

## 7. 검사 CA 교체

발급 CA는 만료 전에 1절의 명령으로 같은 루트 아래 새로 발급해 Secret을 교체한다. 앱은 바꾸지 않는다. 파일 두 개가 한 번에 바뀌므로 인증서와 키가 어긋나지 않는다. 기존 연결은 이전 리프 인증서를 유지한다. 키 유출이면 Secret을 교체한 뒤 6절의 긴급 전환으로 이전 프로세스를 멈춘다.

```bash
kubectl -n central-egress create secret generic egress-proxy-dynamic-ca \
  --from-file=issuer.crt --from-file=issuer.key --dry-run=client -o yaml | kubectl apply -f -
```

교체 후 6절의 지표와 게이트 B의 `issuer:` 줄을 확인한다.

루트 교체는 이유에 따라 절차가 다르다.

| 구분 | 정기 교체 | 루트 키 침해 |
| --- | --- | --- |
| 공개 루트 | `ca.crt`에 이전 루트와 새 루트를 함께 넣는다 | `ca.crt`를 새 루트만으로 즉시 바꾼다 |
| 앱 | 재시작해 두 루트를 읽게 한다 | 재시작할 때까지 프록시 경유 연결이 실패한다 |
| 발급 CA | 앱 재시작 후 새 루트 아래 발급 CA로 교체한다 | 새 루트 아래 발급 CA로 먼저 교체하고 6절의 긴급 전환을 실행한다 |
| 마지막 단계 | 이전 루트를 빼고 앱을 다시 재시작한다 | 없음. 공존 기간을 두지 않는다 |
| 영향 | 중단 없음 | 모든 앱을 재시작할 때까지 중단을 받아들인다 |

침해된 루트를 앱이 신뢰하는 동안에는 누구나 앱을 속일 수 있으므로 공존 기간을 두면 안 된다.

## 8. 롤백

1. 운영자가 앱을 제외하기로 결정하면 중앙 `excludedApps`에 이유를 기록해 Git으로 반영한다. 공통 Chart가 해당 앱의 프록시·CA 주입과 `platform-egress` 정책을 함께 제거한다. 제외 후에는 직접 외부 접속을 사용하므로 중앙 검사 대상에서 빠진다.
2. 이미지나 설정은 해당 커밋을 `git revert`로 되돌린다. 이전 이미지 digest가 레지스트리에 남아 있어야 한다.
3. 프록시를 없앨 때는 모든 앱을 되돌린 뒤 `argocd/managed/apps/central-egress.yaml`을 지운다. Application의 finalizer가 선언한 리소스를 지운다. Git 밖의 Secret은 남으므로 `kubectl delete namespace central-egress`로 정리한다.

CA 번들을 되돌릴 때 `blockedRoots`를 줄이거나 기본 번들로 바꾸지 않는다. `git revert`는 차단 목록을 줄이지 않는 커밋에만 쓴다.

## 9. LLM 게이트웨이

클러스터 앱은 OpenAI 형식으로 `https://llm.internal:18443/v1`을 호출한다. 공통 Chart가 넣은 `HTTPS_PROXY`를 그대로 쓰며 `llm.internal`은 `NO_PROXY`에 없다. 프록시는 `CONNECT llm.internal:18443`을 받으면 프로세스 안에서 18443 포트의 `llm` 게이트웨이로 다시 들어가, 검사 CA로 `llm.internal` 인증서를 발급해 TLS를 끝낸다. 그다음 앱 가상 키를 확인하고, 별칭을 실제 모델로 바꾸고, 벤더 형식으로 변환한 뒤 벤더 키를 붙여 OpenAI나 Anthropic으로 보낸다. 벤더로 나가는 연결도 upstream CA 번들로 검증한다.

| 앱이 보내는 `model` | 경로 | 실제 모델 |
| --- | --- | --- |
| `fast` | `POST /v1/chat/completions` | `gpt-6-luna`, 장애 시 `claude-haiku-5-5` |
| `smart` | `POST /v1/chat/completions` | `claude-sonnet-5-5`, 장애 시 `gpt-6.2-sol` |
| `research` | `POST /v1/responses` | `gpt-6.2-sol` 고정 |

모델을 직접 지정할 때는 `openai/<모델 ID>` 또는 `anthropic/<모델 ID>`를 쓴다. 게이트웨이는 첫 벤더 접두사만 떼고 나머지 ID를 그대로 전달한다. 예를 들어 `openai/text-embedding-3-small`은 `POST /v1/embeddings`로 보낸다. 새 모델도 개별 등록할 필요가 없다.

`claude-*`는 Anthropic으로, `gpt-*`, `chat-*`, `chatgpt-*`, `o1*`, `o3*`, `o4*`, `text-embedding-*`, `omni-moderation-*`, `whisper-*`, `tts-*`, `dall-e-*`, `ft:*`는 OpenAI로 접두사 없이도 보낼 수 있다. 프리셋과 정확히 일치하는 이름을 먼저 처리한다. 벤더를 판별할 수 없는 이름은 404로 거절한다. 직접 지정한 요청에는 장애 전환이 없다.

앱 가상 키로 `GET /v1/models`를 호출하면 게이트웨이 내장 목록을 기준으로 같은 모델이 두 형식으로 표시될 수 있다. 목록 밖의 ID도 벤더를 지정하면 전달한다. 실제 사용 가능 여부는 벤더 키 권한과 모델 및 게이트웨이가 지원하는 API 경로에 달려 있다. 추론 강도를 지원하는 모델은 Chat Completions 요청의 `reasoning_effort`로 강도를 정하며, Claude 모델에는 Claude의 effort 설정으로 바꿔 보낸다.

`fast`와 `smart`의 대상 모델은 429, 5xx 응답이나 연결 실패를 받으면 1시간 동안 제외되고, 그동안 같은 프리셋의 요청은 2순위 모델로 간다. 연결 실패는 프록시가 만든 503·504 응답으로 판정한다. 제외를 일으킨 첫 요청은 그대로 앱에 실패로 돌아오므로 앱이 한 번 재시도한다. 프록시에는 재시도 정책을 두지 않는다. 성공 없이 다시 제외되면 제외 시간이 2시간, 3시간으로 늘어나고, 한 번 성공하면 1시간으로 돌아간다. 두 모델이 모두 제외되면 제외된 모델로라도 보낸다.

443 포트를 쓰지 않는 이유가 있다. CONNECT 재진입은 대상 포트로 바인드를 고르므로 443 게이트웨이를 두면 지금 내부 와일드카드 바인드가 처리하는 외부 HTTPS가 모두 그 게이트웨이로 넘어간다. 게이트웨이는 Pod 안에서 18443 포트를 열지만 Service, 컨테이너 포트, NetworkPolicy에는 넣지 않는다. NetworkPolicy가 다른 Pod의 직접 접속을 막는다. Kubernetes는 노드와 Pod 사이 트래픽을 항상 허용하므로 노드에서는 닿을 수 있지만, 이때도 가상 키가 없으면 401이다.

### 벤더 키 준비

벤더 키는 `central-egress` 네임스페이스의 Secret `llm-vendor-keys`에 `openai`, `anthropic` 두 항목으로 둔다. 운영자가 SMS에서 만들며 Git과 문서에 값을 남기지 않는다. 프록시는 이 Secret을 `/var/run/secrets/llm-keys`에 읽기 전용으로 마운트하고, `optional`로 두지 않는다.

설정을 병합하기 전에 Secret이 있는지 항목 이름과 크기로만 확인한다. 값은 출력하지 않는다.

```bash
kubectl -n central-egress describe secret llm-vendor-keys
```

`Data` 아래에 `anthropic`과 `openai`가 있어야 한다. Secret 없이 병합하면 새 Pod가 볼륨을 마운트하지 못해 `ContainerCreating`에 머물고 롤아웃이 멈춘다. 이전 Pod는 `maxUnavailable: 0` 때문에 남아 이전 설정으로 계속 동작한다.

**`llm-vendor-keys`를 지우거나 `openai`·`anthropic` 항목을 빼면 다음에 시작하는 프록시 Pod가 뜨지 못하고, 그 Pod로 바뀌는 순간 프록시를 쓰는 모든 앱의 외부 통신이 멈춘다.** Secret이 없으면 볼륨을 마운트하지 못하고, 항목이 없으면 프록시가 시작할 때 키 파일을 읽지 못해 종료한다. 실행 중인 Pod는 영향을 받지 않으므로 문제는 Pod 재시작, 노드 재부팅, 6절의 긴급 전환처럼 이전 Pod를 먼저 멈추는 순간에 드러난다. 값을 빈 문자열로 바꾸면 시작은 되지만 해당 벤더 호출이 인증 오류로 실패한다.

벤더 키를 바꿀 때는 SMS에서 값을 수정하고 6절의 지표로 재적재를 확인한 뒤 게이트 D를 다시 실행한다.

### 설정 반영과 재적재

LLM 설정도 다른 설정과 같이 `Git → Argo CD → kubelet 볼륨 갱신 → 게이트웨이 재적재` 순서로 반영된다. 실행 중인 프록시는 새 설정이나 키 파일을 읽지 못하면 이전 설정을 그대로 유지한다. Pod는 `Ready`로 남으므로 6절의 `config_synchronized`와 로그로 적용 여부를 확인하고 게이트 D를 실행한다. Deployment에 키 볼륨을 처음 추가하는 롤아웃에서는 이전 Pod에 키 볼륨이 없어 새 설정을 읽지 못하고 `failed to reload` 로그를 남길 수 있다. 이 로그는 새 Pod가 준비되면 사라지므로 새 Pod의 지표로 판단한다.

잘못된 설정은 실행 중인 Pod에서는 거부되지만, 그 설정으로 새로 시작하는 Pod는 뜨지 못한다. 그래서 LLM 설정을 바꾼 커밋은 병합 전에 실제 이미지로 설정 검증과 시작을 시험한다. 포크의 `tools/verify_headless_image.sh`가 `HARNESS_CONFIG_REVISION`에 고정한 하네스 설정으로 이 시험을 한다. 시작할 때 키 파일을 읽으므로 스크립트도 `/var/run/secrets/llm-keys`에 시험용 `openai`, `anthropic` 파일을 마운트해야 한다.

### 앱 가상 키 발급

앱마다 32바이트 이상의 무작위 키를 하나씩 만든다. 원문은 앱 네임스페이스의 Secret `llm-gateway`에 `LLM_API_KEY`로만 두고, `config.yaml`의 `llm.policies.apiKey.keys`에는 SHA-256 해시와 앱 이름만 넣는다. 앱은 이 값을 `Authorization: Bearer` 헤더로 보낸다. 앱이 Secret을 환경변수로 읽게 하는 설정은 [워크로드 계약](../contracts/workload.md)의 Secret 참조를 따른다.

```bash
umask 077
dir=$(mktemp -d)
openssl rand -hex 32 | tr -d '\n' > "$dir/LLM_API_KEY"
kubectl -n <app-namespace> create secret generic llm-gateway --from-file=LLM_API_KEY="$dir/LLM_API_KEY"
printf 'sha256:%s\n' "$(shasum -a 256 < "$dir/LLM_API_KEY" | cut -d' ' -f1)"
rm -rf "$dir"
```

출력된 해시를 `keyHash`로, 앱 이름을 `metadata.app`으로 추가해 병합한다. 키를 폐기할 때는 해당 항목을 설정에서 지우고 반영을 확인한 뒤 Secret을 지운다. 지금 등록된 키는 다음 두 개다.

| `metadata.app` | Secret 위치 | 용도 |
| --- | --- | --- |
| `scraping-platform` | `scraping-platform` 네임스페이스의 `llm-gateway` | 앱 호출 |
| `canary` | `egress-proxy-canary` 네임스페이스의 `llm-gateway` | 게이트 D |

### 되돌리기

LLM 설정은 해당 커밋을 `git revert`해 되돌린다. 키 볼륨이 Deployment에 남아 있는 동안에는 `llm-vendor-keys`를 지우지 않는다. 설정과 볼륨이 모두 빠진 새 Pod가 준비된 뒤에 Secret을 정리한다.

## 제약

- 복제본이 하나이고 노드가 하나여서 고가용성이 없다. 긴급 전환 중에는 프록시를 쓰는 앱의 외부 연결이 끊긴다.
- 게이트 A는 내부 주소만 확인한다. 홈 네트워크의 공인 IP로 나갔다 돌아오는 경로는 차단 목록에 없으며, Traefik이 공개하는 서비스의 인증에 의존한다.
- `simple-k3s-harness.dev/workload` 라벨 때문에 `shared-db-app`도 두 네임스페이스에 복제된다. 프록시 Pod는 이 Secret을 마운트하지 않고 ServiceAccount 토큰도 받지 않는다.
- 접근 로그에서 `http.path`를 지웠지만 접속 호스트는 남는다. 복호화한 본문과 헤더는 기본 로그에 기록하지 않는다.
- 클러스터가 단일 스택이면 IPv6 목적지는 연결에 실패한다. DNS는 IPv4를 먼저 쓰고 A 레코드가 없을 때만 AAAA를 쓴다.
- LLM 벤더 키도 이 Pod 하나에 있다. 프록시가 이미 모든 앱의 복호화한 요청을 보므로 신뢰 범위는 거의 넓어지지 않지만, 프록시가 멈추면 LLM 호출도 함께 멈춘다.
