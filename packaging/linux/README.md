# ThermoGuard Ubuntu 22.04 packages

이 디렉터리는 다음 두 CPU 아키텍처의 재현 가능한 CI 패키징을 정의한다.

- Ubuntu 22.04 `amd64`
- JetPack 6 / Ubuntu 22.04 `arm64`

## 결과물

- `ThermoGuard-linux-<arch>-<version>.tar.gz`: 압축 해제 후 실행하는 onedir 번들
- `thermoguard-dashboard_<version>_<arch>.deb`: `/opt/thermoguard/portable` 설치 패키지
- `SHA256SUMS-<arch>`: 위 두 파일의 SHA-256

`.deb` 설치 후에는 `thermoguard-dashboard` 명령으로 실행한다. 설정과 Telegram 환경
파일은 각각 사용자의 XDG config 디렉터리에 생성되고, 로그는 XDG state 디렉터리에
저장된다. tar 번들은 압축 해제 디렉터리 옆에 런타임 상태를 만든다.

`config.json`, `.env`, `dashboard.env`, 카메라 보정 파일, 열화상 데이터, DB 비밀번호는
패키지에 포함하지 않는다. 기존 공장용 `/opt/thermoguard/current` + systemd 배포는
`deployment/FACTORY_RUNBOOK.ko.md`를 따른다. 이 portable `.deb`는 백엔드 또는 MariaDB를
설치하거나 활성화하지 않는다.

CI의 Xvfb smoke test는 GUI가 즉시 종료되지 않는지와 기본 설정 자동 생성을 확인한다.
실제 Jetson 화면, FLIR 카메라, ExifTool 메타데이터, DB, 성능 및 장시간 안정성은 실제
장비에서 별도 승인해야 한다.

## 로컬 Linux 빌드

Ubuntu 22.04의 해당 CPU 아키텍처에서 의존성과 PyInstaller를 설치한 후 실행한다.

```sh
bash packaging/linux/build.sh 1.0.0
bash packaging/linux/smoke-test.sh \
  .packaging-build/$(dpkg --print-architecture)/dist/ThermoGuard \
  $(dpkg --print-architecture)
```
