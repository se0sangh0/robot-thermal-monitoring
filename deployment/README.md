# 로봇 열화상 모니터링 배포 자산

공장 현장 전환에는 [FACTORY_RUNBOOK.ko.md](FACTORY_RUNBOOK.ko.md)를 사용한다.

- `env/`: 비밀값 없는 환경 파일 예시
- `systemd/`: root 전용 `EnvironmentFile`과 별도 `robot-thermal-backend` 계정을
  사용하는 백엔드 unit 템플릿
- `tmpfiles.d/`: root가 생성하는 호스트 공용 Dashboard lock 규칙. 첫 명칭 변경
  호환 코드의 legacy-root·canonical-root 실행이 같은 파일을 잠그도록 실제 lock
  경로만 `/run/thermoguard/dashboard.lock`으로 유지한다. 잠금을 구현하지 않은 이전
  바이너리는 전환 전에 별도로 종료해야 한다.
- `bin/`: 외부 config/env/log 경로를 고정하는 `robot-thermal-monitoring` 런처

예시를 복사해 채운 실제 환경 파일은 저장소 밖의 보호된 경로에만 둔다.
