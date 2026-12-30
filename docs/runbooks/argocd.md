# Argo CD 운영 절차

`https://homelab.robinjoon.xyz/argocd/`의 로그인, 설정 변경, 업그레이드와 복구 절차다. Argo CD는 공식 `argo-cd` Helm 차트로 설치하고, 버전과 설정은 [`argocd` Application](../../argocd/managed/apps/argocd.yaml)이 원본이다. Argo CD가 이 선언을 읽어 자기 자신에게 적용한다.

## 로그인

로그인 화면에서 `LOG IN VIA SMS`를 누르면 SMS가 GitHub로 사람을 확인한다. `argocd-rbac-cm`에 적은 GitHub 숫자 ID만 관리자다. SMS에 초대된 다른 사람은 로그인해도 아무것도 볼 수 없다. 로그인은 30분마다 만료되고, 보통 입력 없이 다시 지나간다.

**SMS나 GitHub가 멈췄을 때:** 시크릿 창에서 `https://homelab.robinjoon.xyz/argocd/login`을 열고 `admin` 계정으로 들어간다. SMS도 Argo CD로 배포하므로 이 계정을 끄지 않는다. 화면 자체가 안 열리면 `kubectl --context homelab -n argocd get applications`로 상태를 본다. Git에서 읽는 자동 동기화는 로그인과 관계없이 계속된다.

## 설정 변경

1. [`argocd` Application](../../argocd/managed/apps/argocd.yaml)의 `values`를 고친다. 서버에서 직접 고친 값은 Git 내용으로 되돌아간다.
2. [병합 전 확인](#병합-전-확인)을 한 뒤 병합한다. Argo CD가 스스로 적용하고, 설정이 바뀐 Pod는 저절로 다시 만들어진다. 그동안 Argo CD 화면이 잠시 끊길 수 있지만 앱은 계속 돈다.
3. `argocd` Application이 `Synced`, `Healthy`인지 보고, SMS 로그인과 `admin` 로그인 화면이 열리는지 확인한다.

비밀 값(`argocd-secret`, `argocd-notifications-secret`, `argocd-redis`)은 Git에 넣지 않는다. 차트도 앞의 두 개를 만들거나 고치지 않는다.

**화면에서 `argocd` Application을 지우거나 Prune을 켜서 Sync하지 않는다.** CRD가 지워지면 모든 Application이 함께 사라진다. 자동 삭제는 꺼 두었으므로, 차트에서 빠진 리소스는 이름을 확인하고 직접 지운다.

## 업그레이드

1. `targetRevision`에 [차트 버전](https://github.com/argoproj/argo-helm/releases)을 적는다. 차트에 맞는 Argo CD 버전이 있으면 `global.image.tag`, `dex.image`, `redis.image`를 지운다.
2. 사이에 있는 Argo CD 릴리스의 업그레이드 문서와 차트의 변경 내용을 모두 읽는다.
3. [설정 변경](#설정-변경)의 2번부터 따른다.

## 병합 전 확인

실제로 적용하지 않고 서버가 받아들이는지 본다.

```bash
read_app() { kubectl patch --local --type=merge -p '{}' -f argocd/managed/apps/argocd.yaml -o jsonpath="{.spec.source.$1}"; }
version=$(read_app targetRevision)
read_app helm.values > /tmp/argocd-values.yaml
curl -fsSL -o /tmp/argo-cd.tgz "https://github.com/argoproj/argo-helm/releases/download/argo-cd-$version/argo-cd-$version.tgz"
helm template argocd /tmp/argo-cd.tgz --namespace argocd --include-crds --no-hooks \
  -f /tmp/argocd-values.yaml > /tmp/argocd.yaml
kubectl --context homelab apply --server-side --force-conflicts --field-manager=argocd-controller \
  --dry-run=server -n argocd -f /tmp/argocd.yaml
```

명령이 오류(`is invalid`)로 끝나면 병합하지 않는다. 바꿀 수 없는 필드가 달라진 리소스는 직접 지우고 다시 만들어야 하며, 그동안 Argo CD가 멈춘다.

## 멈췄을 때 복구

설정을 잘못 바꾸면 Git을 고쳐도 스스로 돌아오지 못할 수 있다. 앱은 계속 돌고 자동 배포만 멈춘다. 먼저 문제가 된 PR을 되돌려 병합하고, 그 커밋을 받는다.

**Argo CD는 떠 있는데 동기화가 `Running`에서 멈췄을 때:** 없는 이미지 버전을 적으면 준비 작업(`argocd-redis-secret-init`)이 끝나지 않는다. 화면의 `argocd` Application에서 `TERMINATE`를 누르거나 다음 명령으로 동기화를 끝내면, 고친 내용으로 다시 동기화한다. Job을 직접 지우면 지워지지 않고 멈춘다.

```bash
kubectl --context homelab -n argocd patch application argocd --type=merge \
  -p '{"status":{"operationState":{"phase":"Terminating"}}}'
```

**Argo CD Pod가 뜨지 않을 때:**

1. `kubectl --context homelab apply -f argocd/managed/apps/argocd.yaml`을 실행한다.
2. [병합 전 확인](#병합-전-확인)의 명령에서 `--dry-run=server`만 빼고 실행한다.
3. `argocd-application-controller-0`이 계속 준비되지 않으면 `kubectl --context homelab -n argocd delete pod argocd-application-controller-0`으로 지운다. StatefulSet은 고장 난 Pod를 스스로 새 설정으로 바꾸지 않는다.
4. `kubectl --context homelab -n argocd get pods`에서 모두 준비됐는지 보고, 모든 Application이 `Synced`, `Healthy`인지 확인한다.
