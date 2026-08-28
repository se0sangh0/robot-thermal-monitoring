# 로봇 열화상 모니터링 Ubuntu 22.04 패키지

이 디렉터리는 다음 두 CPU 아키텍처의 CI 패키징을 정의한다.

- Ubuntu 22.04 `amd64` (일반 x86_64 PC)
- JetPack 6 / Ubuntu 22.04 `arm64` (Jetson)

## 결과물

- `robot-thermal-monitoring-linux-<arch>-<version>.tar.gz`: 압축 해제 후 실행하는 onedir 번들
- `robot-thermal-monitoring_<version>_<arch>.deb`: `/opt/robot-thermal-monitoring/portable` 설치 패키지
- `SHA256SUMS-<arch>`: 위 두 파일의 SHA-256 체크섬

GitHub Actions에서 내려받는 ZIP 이름은
`robot-thermal-monitoring-ubuntu22-<arch>.zip`이다. ZIP 안의 체크섬을 먼저
검증한 뒤 `.deb`를 설치한다.

```sh
sha256sum -c SHA256SUMS-$(dpkg --print-architecture)
sudo apt install ./robot-thermal-monitoring_*_$(dpkg --print-architecture).deb
robot-thermal-monitoring
```

첫 실행 시 `config.json`과 로그 디렉터리가 자동 생성된다. Telegram 환경 파일
`dashboard.env`는 환경설정 화면에서 Telegram 값을 처음 저장할 때 생성된다.

- 설정: `~/.config/robot-thermal-monitoring`
- 로그: `~/.local/state/robot-thermal-monitoring/logs`

1.0.1 이하 패키지에서 생성된 `~/.config/thermoguard/config.json`이 있고 새 설정이
아직 없다면, 데이터 손실이나 비밀값의 무단 복사를 피하기 위해 기존 config/state
경로를 그대로 사용한다. 신규 경로로 자동 이동하거나 기존 파일을 덮어쓰지 않는다.
전환 기간에는 이전 명령 `thermoguard-dashboard`도 새 실행 명령의 호환 별칭으로
제공한다.

`config.json`, `.env`, `dashboard.env`, 카메라 보정 파일, 열화상 데이터, DB 비밀번호는
패키지에 포함하지 않는다. 공장용 `/opt/robot-thermal-monitoring/current` + systemd
배포는 `deployment/FACTORY_RUNBOOK.ko.md`를 따른다. 이 portable `.deb`는 백엔드나
MariaDB를 설치하거나 활성화하지 않는다.

CI의 Xvfb smoke test는 GUI가 즉시 종료되지 않는지와 기본 설정 자동 생성을 확인한다.
실제 Jetson 화면, FLIR 카메라, ExifTool 메타데이터, DB, 성능 및 장시간 안정성은 실제
장비에서 별도 승인해야 한다.

## tar 번들 실행

```sh
tar -xzf robot-thermal-monitoring-linux-<arch>-<version>.tar.gz
./robot-thermal-monitoring/robot-thermal-monitoring
```

tar 번들은 압축을 푼 디렉터리 안에 설정과 로그를 만든다.

## 로컬 Linux 빌드

Ubuntu 22.04의 해당 CPU 아키텍처에서 의존성과 PyInstaller를 설치한 후 실행한다.

```sh
bash packaging/linux/build.sh 1.0.0
bash packaging/linux/smoke-test.sh \
  .packaging-build/$(dpkg --print-architecture)/dist/robot-thermal-monitoring \
  $(dpkg --print-architecture)
```
