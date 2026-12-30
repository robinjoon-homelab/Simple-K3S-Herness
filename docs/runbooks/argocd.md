# Argo CD 운영 절차

`https://homelab.robinjoon.xyz/argocd/`의 로그인, 설정 변경과 업그레이드 절차다. Argo CD 자체는 Root Application이 관리하지 않는다. 설정과 버전은 [설치 파일](../../argocd/install/)이 원본이고, 병합해도 저절로 적용되지 않으므로 운영자가 아래 명령으로 적용한다.

## 로그인

로그인 화면에서 `LOG IN VIA SMS`를 누르면 SMS가 GitHub로 사람을 확인한다. `argocd-rbac-cm`에 적은 GitHub 숫자 ID만 관리자다. SMS에 초대된 다른 사람은 로그인해도 아무것도 볼 수 없다. 로그인은 30분마다 만료되고, 보통 입력 없이 다시 지나간다.

**SMS나 GitHub가 멈췄을 때:** 시크릿 창에서 `https://homelab.robinjoon.xyz/argocd/login`을 열고 `admin` 계정으로 들어간다. SMS도 Argo CD로 배포하므로 이 계정을 끄지 않는다. 화면 자체가 안 열리면 `kubectl --context homelab -n argocd get applications`로 상태를 본다. Git에서 읽는 자동 동기화는 로그인과 관계없이 계속된다.

## 설정 변경과 업그레이드

1. [설치 파일](../../argocd/install/)을 고친다. 버전은 `kustomization.yaml`의 주소에 있다. 버전을 올릴 때는 사이에 있는 릴리스의 `Potentially-breaking changes`를 모두 읽는다.
2. 달라지는 내용을 본다. `argocd-cmd-params-cm`의 `data`가 지워지면 `/argocd` 주소가 열리지 않으므로 적용하지 않는다.

   ```bash
   kubectl --context homelab diff --server-side -k argocd/install
   ```

3. PR을 병합한 뒤 그 커밋에서 적용한다. 공식 `install.yaml`을 직접 적용하지 않는다. 우리 설정이 빠져 있어 2번의 문제가 생긴다.

   ```bash
   kubectl --context homelab apply --server-side -k argocd/install
   kubectl --context homelab -n argocd rollout restart deployment/argocd-server
   kubectl --context homelab -n argocd rollout status deployment/argocd-server --timeout=5m
   kubectl --context homelab -n argocd rollout status statefulset/argocd-application-controller --timeout=5m
   ```

   `oidc.config`를 바꾸면 서버를 반드시 재시작한다. 재시작하지 않으면 토큰을 확인하는 부분이 이전 인증서 설정을 계속 써서, SMS 로그인에 성공해도 로그인 화면으로 돌아온다. 서버 로그에는 `certificate signed by unknown authority`가 남는다.

   `timeout.reconciliation`을 바꾸면 `statefulset/argocd-application-controller`와 `deployment/argocd-repo-server`도 재시작한다. 이 값은 예전에 `kubectl patch`로 넣었기 때문에 처음 바꿀 때 충돌이 난다. 충돌 상대가 `kubectl-patch`뿐이면 `--force-conflicts`를 한 번 붙인다.

4. `kubectl --context homelab -n argocd get applications`에서 모든 앱이 `Synced`, `Healthy`인지 보고, SMS 로그인과 `admin` 로그인 화면이 열리는지 확인한다.

적용하는 동안 Argo CD 화면과 자동 동기화가 잠시 멈춘다. 배포된 앱은 재시작하지 않는다.

버전을 되돌릴 때는 `kustomization.yaml`의 버전만 낮추고 3번을 실행한다. `argocd/install`을 지우거나 공식 `install.yaml`로 되돌리면 `/argocd` 주소가 열리지 않는다. 3.5.9보다 낮추면 로그인하지 않은 요청으로 서버가 죽는 문제가 돌아온다.

SMS 로그인만 끄려면 `argocd-cm.yaml`에서 `oidc.config`를 지우고 3번을 실행한다. 주소를 바꾸면 SMS의 [앱 목록](https://github.com/robinjoon-homelab/Secret-Manager-System/blob/main/docs/central-login.md#앱-추가)에 등록한 주소도 함께 바꾼다.
