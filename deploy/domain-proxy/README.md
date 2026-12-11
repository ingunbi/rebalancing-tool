# 선택 사항 · 커스텀 도메인 프록시

이미 운영 중인 HTTPS 리밸런싱 서버에 별도의 공개 도메인을 붙이는 Cloudflare Worker 예제입니다. 단일 주소에서 운영하는 경우에는 기본 HTTPS 프록시 설정만으로 충분합니다.

1. `worker.mjs`의 `PUBLIC`을 방문자용 도메인으로, `UPSTREAM`을 비밀번호로 보호된 HTTPS 원본으로 바꿉니다.
2. `wrangler.jsonc`의 커스텀 도메인이 `PUBLIC`과 일치하도록 바꿉니다. 원본 서버의 `--public-origin` 값은 `UPSTREAM`과 일치해야 합니다.
3. `npm ci`, `npx wrangler deploy`를 실행합니다. 개발 중에는 `node --test worker.test.mjs`로 원본 URL, 로그인 쿠키, Origin 처리와 실패 응답을 검증할 수 있습니다. 도메인을 변경했다면 테스트의 예제 호스트도 맞춥니다.

요청과 계좌 응답을 캐시하거나 주문 요청을 자동 재시도하지 않습니다. 원본 앱의 비밀번호 인증, HTTPS, 세션 쿠키와 CSRF 토큰을 사용합니다.

기존 원본에서 메뉴·목표 설정을 새 주소로 옮길 필요가 있다면 양쪽 앱에서 `static/settings-transfer.js`의 `oldOrigin`과 `newOrigin`에 두 HTTPS 주소를 설정합니다. 기존 주소의 `/settings-transfer.html`을 열어 이전합니다. 주소가 바뀌면 로그인 세션이 새로 필요합니다.
