# 로봇 열화상 모니터링 Ubuntu 22.04 패키지

이 문서는 GitHub Actions에서 받은 로봇 열화상 모니터링 패키지를 Ubuntu PC 또는
Jetson에서 설치하고 실행하는 방법을 설명합니다. 2.0 버전은 기존 자료를 별도
백업한 뒤 빈 DB와 새 설정으로 시작합니다. 실제 MariaDB와 대상 장비에서 검증하기
전에는 시험·현장에 적용하지 마십시오.

지원 대상은 다음 두 환경입니다.

- Ubuntu 22.04 `amd64` (일반 Intel/AMD x86_64 PC)
- JetPack 6 / Ubuntu 22.04 `arm64` (NVIDIA Jetson)

GUI의 최소 창 크기는 1180×760이며 1440×900 이상의 디스플레이를 권장합니다.

## 1. 장비 종류 확인

설치할 Linux 장비의 터미널에서 다음 명령을 실행합니다.

```sh
dpkg --print-architecture
```

출력과 받아야 하는 Actions 파일은 다음과 같습니다.

| 출력 | 장비 | 다운로드할 파일 |
| --- | --- | --- |
| `amd64` | 일반 Ubuntu 22.04 PC | `robot-thermal-monitoring-ubuntu22-amd64.zip` |
| `arm64` | JetPack 6 기반 Jetson | `robot-thermal-monitoring-ubuntu22-arm64.zip` |

다른 아키텍처의 패키지는 설치하거나 실행할 수 없습니다.

## 2. GitHub Actions에서 다운로드

1. [Linux 패키지 Actions](https://github.com/se0sangh0/robot-thermal-monitoring/actions/workflows/build-linux.yml)를 엽니다.
2. `setup_version` 또는 배포 대상 브랜치의 최신 성공한 실행을 선택합니다.
3. 화면 아래 `Artifacts`에서 장비에 맞는 파일을 받습니다.

GitHub 화면의 Artifact 이름에는 확장자가 표시되지 않을 수 있지만, 다운로드하면
`.zip` 파일로 저장됩니다. ZIP 안에는 다음 세 파일이 들어 있습니다.

- `robot-thermal-monitoring_<version>_<arch>.deb`: 권장 설치 패키지
- `robot-thermal-monitoring-linux-<arch>-<version>.tar.gz`: 설치하지 않고 실행하는 번들
- `SHA256SUMS-<arch>`: 위 두 파일의 SHA-256 체크섬

## 3. DEB 설치 및 실행 — 권장

아래 명령은 다운로드 파일이 `~/Downloads`에 있다는 기준입니다. 실행할 때마다 날짜와
시각이 붙은 새 폴더를 사용하므로 이전 버전의 파일과 섞이지 않습니다. `unzip` 명령이
없다면 패키지 목록을 갱신한 뒤 `sudo apt install unzip`을 실행합니다.

깨끗한 Ubuntu/Jetson 장비에서는 설치 전에 패키지 목록을 한 번 갱신합니다.

```sh
sudo apt update
```

```sh
cd ~/Downloads
ARCH=$(dpkg --print-architecture)
EXTRACT_DIR="robot-thermal-monitoring-${ARCH}-$(date +%Y%m%d-%H%M%S)"
unzip "robot-thermal-monitoring-ubuntu22-${ARCH}.zip" \
  -d "${EXTRACT_DIR}"
cd "${EXTRACT_DIR}"
sha256sum -c "SHA256SUMS-${ARCH}"
sudo apt install ./robot-thermal-monitoring_*_"${ARCH}".deb
robot-thermal-monitoring
```

체크섬 검사에서는 `.deb`와 `.tar.gz` 두 항목 모두 `OK`가 나와야 합니다. 하나라도
실패하면 설치하지 말고 ZIP을 다시 받습니다.

`.deb` 파일 자체를 실행하는 방식이 아닙니다. `sudo apt install`은 한 번만 사용해
패키지와 시스템 의존성을 설치하고, 이후에는 로그인한 일반 사용자로 다음 명령만
실행합니다.

```sh
robot-thermal-monitoring
```

실행할 때 `sudo`를 붙이지 마십시오. root 사용자 설정이 별도로 만들어져 기존 설정과
촬영 데이터가 보이지 않거나 권한 문제가 생길 수 있습니다. 이 프로그램은 GUI
프로그램이므로 Ubuntu 또는 Jetson의 그래픽 데스크톱에 로그인한 터미널에서 실행해야
합니다. 화면이 없는 SSH 세션에서는 정상적으로 창을 열 수 없습니다.

Linux에서는 같은 사용자 계정으로 두 번째 대시보드를 실행하면 즉시 차단됩니다.
portable 패키지는 서로 다른 Linux 사용자 계정 사이의 중복 실행까지 막지는 않으므로,
한 장비에서는 하나의 전용 데스크톱 계정만 사용합니다. 여러 계정을 포함한 호스트
전체 잠금이 필요한 공장 운영은 아래 공장 고정 설치 절차를 사용합니다.

## 4. 최초 실행과 설정 파일

처음 실행하면 다음 사용자 전용 경로가 자동으로 만들어집니다.

- 설정: `~/.config/robot-thermal-monitoring-v2/config.json`
- 촬영 데이터 기본 경로: `~/.config/robot-thermal-monitoring-v2/thermal_dataset`
- 캘리브레이션 기본 파일: `~/.config/robot-thermal-monitoring-v2/thermal_to_rgb.npy`
- 로그: `~/.local/state/robot-thermal-monitoring-v2/logs/app.log`

위 경로는 `XDG_CONFIG_HOME`과 `XDG_STATE_HOME`을 별도로 지정하지 않은 기본값입니다.
촬영 데이터는 자동으로 계속 쌓일 수 있고 portable 패키지가 자동 삭제하지 않으므로,
운영 중 디스크 사용량과 백업 정책을 별도로 확인합니다.

```sh
du -sh ~/.config/robot-thermal-monitoring-v2/thermal_dataset
```

Telegram 환경 파일
`~/.config/robot-thermal-monitoring-v2/dashboard.env`는 환경설정 화면에서 Telegram 값을
처음 저장할 때 만들어집니다. Bot Token, Chat ID, DB 비밀번호와 현장 설정은 패키지에
포함되지 않습니다.

권장 초기 설정 순서는 다음과 같습니다.

1. 새 빈 MariaDB와 FastAPI Backend를 별도로 준비합니다. 이 패키지는 둘을 설치하거나
   자동으로 실행하지 않습니다. 실제 DB 시험 전에는 현장에서 사용하지 않습니다.
2. 기본 카메라 주소가 이미 응답해 촬영이 시작됐다면 `촬영 정지`를 먼저 누릅니다.
3. `환경설정`에서 카메라 IP와 데이터 저장 폴더를 확인하고 **DB 사용**을 선택해
   장비 정보를 저장합니다. ROI 저장에는 Backend 연결이 필요합니다.
4. `촬영 시작`을 누르고 Thermal/Visual 이미지 쌍을 한 번 수집합니다.
5. `캘리브레이션`을 실행합니다.
6. `ROI 설정`에서 감시 영역을 지정하고 저장합니다.
7. 기준 온도와 Warning/Critical 임계값을 확인한 뒤 모니터링을 시작합니다.
8. Telegram 알림이 필요하면 해당 기능을 설정하고 활성화합니다.

새 설정의 DB 사용은 기본적으로 꺼져 있습니다. DB를 사용하지 않으면 로컬 촬영과
보정은 사용할 수 있지만 ROI 설정을 DB에 저장할 수 없습니다.

## 5. 업데이트와 제거

먼저 실행 중인 대시보드 창을 정상적으로 닫습니다. 새 버전으로 업데이트할 때도 새
Actions ZIP을 받은 뒤 3절 명령으로 새 폴더에 압축을 풀고 체크섬을 검증한 다음 아래
설치 명령을 실행합니다.

```sh
ARCH=$(dpkg --print-architecture)
sudo apt install ./robot-thermal-monitoring_*_"${ARCH}".deb
```

사용자 설정, 로그와 촬영 데이터는 홈 디렉터리에 있으므로 패키지 업데이트로
덮어쓰지 않습니다.

프로그램 패키지만 제거하려면 다음 명령을 사용합니다.

```sh
sudo apt remove robot-thermal-monitoring
```

이 명령은 사용자 홈의 설정, 로그와 촬영 데이터를 삭제하지 않습니다.

2.0 버전은 이전 `robot-thermal-monitoring` 또는 `thermoguard` 설정을 자동으로
사용하거나 옮기지 않습니다. 이전 설정, 보정 파일, 이미지, 로그와 DB는 별도로 백업하고
새 설정과 별도의 빈 DB를 사용합니다. 기존 파일은 패키지가 삭제하지 않습니다.
이전 명령 `thermoguard-dashboard`는 새 실행 명령의 호환 별칭으로 제공합니다.

## 6. TAR 번들로 실행 — 선택 사항

시스템에 설치하지 않으려면 ZIP 안의 `.tar.gz`를 사용할 수 있습니다. `.deb`와 달리
시스템 의존성을 자동으로 설치하지 않으므로 일반 사용자에게는 `.deb`를 권장합니다.

TAR 번들을 사용해야 한다면 Ubuntu 22.04에서 다음 시스템 의존성과 한글 글꼴을 먼저
설치합니다.

```sh
sudo apt install libgl1 libglib2.0-0 libx11-6 libxext6 libxrender1 \
  libxft2 libfontconfig1 libsm6 libice6 libimage-exiftool-perl fonts-noto-cjk
```

```sh
ARCH=$(dpkg --print-architecture)
TAR_DIR="robot-thermal-monitoring-tar-${ARCH}-$(date +%Y%m%d-%H%M%S)"
mkdir "${TAR_DIR}"
tar -xzf robot-thermal-monitoring-linux-"${ARCH}"-*.tar.gz -C "${TAR_DIR}"
cd "${TAR_DIR}/robot-thermal-monitoring"
./robot-thermal-monitoring
```

실행할 때 `sudo`를 붙이지 마십시오. TAR 번들은 압축을 푼 디렉터리 안에
`config.json`, `thermal_dataset`과 `logs`를 만듭니다. 폴더를 삭제하면 이 데이터도
함께 없어질 수 있으므로 먼저 백업해야 합니다.

## 7. 실행되지 않을 때

현재 패키지는 별도의 애플리케이션 아이콘을 설치하지 않습니다. `.deb` 파일을 반복해서
열거나 설치하지 말고 터미널에서 다음 명령을 실행해 오류 메시지를 확인합니다.

```sh
dpkg --print-architecture
dpkg -s robot-thermal-monitoring
robot-thermal-monitoring
```

프로그램이 시작된 뒤 발생한 오류는 다음 로그에서도 확인할 수 있습니다.

```sh
tail -n 100 ~/.local/state/robot-thermal-monitoring-v2/logs/app.log
tail -n 100 ~/.local/state/robot-thermal-monitoring-v2/logs/startup-error.log
```

이전 버전의 로그는 이전 `robot-thermal-monitoring` 또는 `thermoguard` 상태 폴더에
남아 있습니다. `XDG_STATE_HOME`을 직접 지정한 경우에는 해당 경로 아래를 확인합니다.

- `package architecture ... does not match system`이면 잘못된 CPU용 ZIP을 받은 것입니다.
- `cannot open display` 또는 `$DISPLAY` 관련 오류이면 그래픽 데스크톱에서 실행합니다.
- `No module named 'PIL._tkinter_finder'`가 나오면 빌드 담당자에게 로그를 전달합니다.
  빌드 담당자는 venv를 활성화한 뒤 TAR를 푼 실행 파일 디렉터리에서
  `pyi-archive_viewer -r -b ./robot-thermal-monitoring`을 실행해
  PYZ 목록에 `PIL._tkinter_finder`가 있는지 확인합니다.
- `libtk8.6.so` 또는 `libtcl8.6.so` 로딩 오류는 번들의 `_internal`을
  `LD_LIBRARY_PATH`로 지정한 뒤 `_tkinter*.so`에 `ldd`를 실행해 확인합니다.
  `init.tcl`이나 `tk.tcl`을 찾지 못하면 번들의 `_internal/_tcl_data`와
  `_internal/_tk_data`에서 해당 파일을 확인합니다.
- 카메라 연결 오류이면 장비 전원, 네트워크 대역과 환경설정의 카메라 IP를 확인합니다.
- Backend 오류이면 Backend가 필요한 구성인지 먼저 확인합니다. Backend가 필요하지
  않다면 환경설정에서 연동을 비활성화합니다.

CI는 가상 화면에서 프로그램이 즉시 종료되지 않는지, `.deb` 설치, 기본
`config.json` 자동 생성, 사용자 설정 기준 데이터 경로, 같은 사용자의 중복 실행 차단과
종료 후 재실행을 확인합니다. 실제 Jetson 화면, FLIR 카메라, ExifTool 메타데이터, DB,
성능과 장시간 안정성은 실제 장비에서 별도로 확인해야 합니다.

## 공장 고정 설치와 로컬 빌드

공장용 `/opt/robot-thermal-monitoring/current`와 systemd의 설치 절차는 소스 저장소의
`deployment/FACTORY_RUNBOOK.ko.md`에 있습니다.
portable `.deb`와 공장 전환 절차를 섞어 사용하지 마십시오.

### WSL에서 카메라 없이 소스 확인

소스 대시보드와 빌드 venv에는 Python 3.10에 맞는 Tk가 필수입니다.
Ubuntu 22.04 기본 Python은 `python3-tk`, deadsnakes의 Python 3.10은
`python3.10-tk`를 설치합니다. 가상 화면용 `xvfb`와 `xauth`를 준비한 뒤
저장소 루트에서 실행합니다.

```sh
python3.10 -m venv "$HOME/.venvs/thermoguard-pkg"
. "$HOME/.venvs/thermoguard-pkg/bin/activate"
python -m pip install -c requirements/factory-runtime.constraints.txt Pillow
env -u WAYLAND_DISPLAY -u DISPLAY xvfb-run -a python packaging/linux/check-imagetk.py
```

이 검사는 메모리의 RGBA 픽셀을 `ImageTk.PhotoImage`에 전달하고 Tk에서 RGB
`(19, 91, 173)`를 다시 읽습니다. 카메라와 DB 접속은 필요하지 않습니다.
전체 소스 테스트는 저장소 `README.md`의 ‘WSL에서 전체 테스트 실행’ 절에 따라
로컬 테스트 파일을 준비한 뒤 `bash scripts/wsl/run_tests.sh`로 실행합니다.
이 스크립트는 테스트 전용 venv를 사용합니다.

### Ubuntu 22.04에서 실제 배포 파일 검증

`amd64`와 `arm64`에서 각각 빌드합니다. 저장소 `.github/workflows/build-linux.yml`의
`Install build and smoke-test system packages` 단계에 있는 시스템 패키지를 준비한 뒤
Python 3.10 venv를 활성화하고 저장소 루트에서 실행합니다.

```sh
python -m pip install -r requirements/factory-runtime.in 'pyinstaller==6.16.0'
arch=$(dpkg --print-architecture)
version=2.0.0+local1
bash packaging/linux/build.sh "$version"
(cd dist-packaging && sha256sum -c "SHA256SUMS-$arch")
bash packaging/linux/smoke-test.sh \
  "dist-packaging/robot-thermal-monitoring-linux-$arch-$version.tar.gz" "$arch"
```

TAR 검사는 압축을 풀어 ELF 아키텍처와 설정·자격 증명·촬영 데이터·로그의 포함 여부를
확인합니다. 이어서 대시보드를 Xvfb에서 15초 동안 실행해 기본 `config.json` 생성을
검사합니다.

배포 패키지에는 PyInstaller가 Tcl/Tk 라이브러리와 데이터를 동봉합니다. DEB 설치를
검증하려면 빌드 venv와 `python3-tk`가 없는 같은 아키텍처의 Ubuntu 22.04를 준비합니다.
장비망에서 분리한 테스트 호스트의 새 일반 사용자로 다음 명령을 실행합니다.

```sh
arch=$(dpkg --print-architecture)
version=2.0.0+local1
sudo apt update
sudo apt install "./dist-packaging/robot-thermal-monitoring_${version}_${arch}.deb" xvfb xauth
status=0
env -u WAYLAND_DISPLAY -u DISPLAY xvfb-run -a \
  timeout --signal=TERM 15s /usr/bin/robot-thermal-monitoring || status=$?
test "$status" -eq 124 && test -s "${XDG_CONFIG_HOME:-$HOME/.config}/robot-thermal-monitoring-v2/config.json"
```

워크플로의 `Install and smoke-test Debian package` 단계에서는 두 번째 실행이
종료 코드 1과 `already running` 메시지를 반환하는지, 첫 실행 종료 후 같은
사용자가 다시 시작할 수 있는지까지 확인합니다.
