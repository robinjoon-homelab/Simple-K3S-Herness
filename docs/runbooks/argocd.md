# Argo CD 운영 절차

`https://homelab.robinjoon.xyz/argocd/`의 로그인과 업그레이드 주의 사항이다. Argo CD는 운영자가 직접 설치하며 Root Application이 관리하지 않는다.

## 로그인

로그인 화면에서 `LOG IN VIA SMS`를 누르면 SMS가 GitHub로 사람을 확인한다. `argocd-rbac-cm`에 적은 GitHub 숫자 ID만 관리자다. SMS에 초대된 다른 사람은 로그인해도 아무것도 볼 수 없다. 로그인은 30분마다 만료되고, 보통 입력 없이 다시 지나간다.

**SMS나 GitHub가 멈췄을 때:** 시크릿 창에서 `https://homelab.robinjoon.xyz/argocd/login`을 열고 `admin` 계정으로 들어간다. SMS도 Argo CD로 배포하므로 이 계정을 끄지 않는다. 화면 자체가 안 열리면 `kubectl --context homelab -n argocd get applications`로 상태를 본다. Git에서 읽는 자동 동기화는 로그인과 관계없이 계속된다.

## 업그레이드 주의

공식 `install.yaml`을 그대로 적용하면 `argocd` 네임스페이스에 직접 넣은 아래 값이 지워져 `/argocd` 주소와 SMS 로그인이 열리지 않는다. 적용하기 전에 값을 저장하고, 적용한 뒤 다시 넣고 `argocd-server`를 재시작한다.

- `argocd-cmd-params-cm`: `data` 전체
- `argocd-cm`: `url`, `oidc.config`
- `argocd-rbac-cm`: `data` 전체
