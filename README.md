# 로봇 열화상 모니터링

> **3개 테이블 신규 버전 후보**: 이전 자료는 별도 백업하고, 빈 DB와 새 설정으로 시작합니다.
> 실제 MariaDB 및 대상 장비에서 검증하기 전에는 시험·현장에 적용하지 마세요.
> 별도 DB용 후보 DDL과 신규 설치 순서는 [스키마 안내](backend/migrations/README.md)를 확인합니다.

FLIR A50 Bi-spectrum 카메라로 산업용 로봇의 열 상태를 감시하고, 측정 결과를
FastAPI와 MariaDB에 저장하며 Critical 이벤트를 Telegram으로 알리는 시제품입니다.

현재 운영 범위는 **카메라 1대와 로봇 1대**입니다. DB 스키마와 일부 분석 코드는
확장 가능한 형태를 유지하지만, 장비 선택이나 여러 로봇 간 ID 비교는 현재 운영의
핵심 요구사항이 아닙니다. 한 카메라 안에 여러 ROI를 설정하는 것은 지원합니다.

> 운영 정책: 수집·분석·알림·DB 기록은 프로젝트 루트의
> `python dashboard.py` 한 경로로만 실행합니다. `monitor.py`, `pipeline.py`,
> `backend/collector/`는 과거 구현을 보관하지만 의도적으로
> 실행을 차단합니다. FastAPI 백엔드는 대시보드의 지원 서비스이므로 유지합니다.

## 동작 흐름

```text
FLIR A50
  → Thermal/Visual 이미지 수집
  → Thermal JPEG에서 온도 행렬(.npy) 추출
  → ROI별 온도 및 핫스팟 분석
  → Normal / Warning / Critical 판정
  → Product Dashboard 표시
  → FastAPI를 통해 MariaDB 기록
  → Critical 알람 승인 시 Telegram 전송
```

상태별 동작은 다음과 같습니다.

| 상태 | 기본 수집 주기 | DB 측정 기록 | Telegram |
|---|---:|---|---|
| Normal | 30초 | 기록 | 전송 안 함 |
| Warning | 5초 | 기록 | 전송 안 함 |
| Critical | 5초 | 기록 | 상태 전환 및 쿨다운 조건 충족 시 전송 |

Warning은 빠른 재촬영을 위한 상태이며 알람 전송 조건이 아닙니다.
`events`의 알람 기록은 분석 상태만으로 생성되지 않고, 상태 머신이 Critical 알람을
승인하여 측정 요청의 `do_alarm`이 `true`일 때 생성됩니다.

## 주요 실행 파일

| 파일 | 역할 |
|---|---|
| `dashboard.py` | **유일한 운영 진입점.** 수집, 분석, 설정, DB 연동, 이벤트 확인, Telegram을 통합 |
| `monitor.py` | 비운영 경로. 실행 시 대시보드 사용 안내 후 종료 |
| `pipeline.py` | 비운영 경로. 실행 시 대시보드 사용 안내 후 종료 |
| `backend/app.py` | FastAPI 백엔드 |
| `backend/database.py` | MariaDB 연결 설정 |

## 프로젝트 구조

```text
로봇 열화상 모니터링/
├── dashboard.py
├── monitor.py                 # 차단된 과거 CLI 진입점
├── pipeline.py                # 차단된 과거 배치 진입점
├── config.example.json        # 공장 설치용 전체 설정 예시
├── config.json                # 일반 실행 시 자동 생성되는 로컬 설정(Git 제외)
├── requirements.txt
│
├── thermal_monitoring/
│   ├── config.py                 # 통합 설정 dataclass와 JSON 입출력
│   ├── logger.py                 # logs/app.log 기록
│   ├── capture/
│   │   ├── capture.py            # FLIR 이미지 수집
│   │   └── thermal_utils.py      # 온도 행렬 추출과 Planck 변환
│   ├── analysis/
│   │   ├── roi.py                # ROI 통계와 핫스팟 분석
│   │   ├── threshold.py          # 상태 머신과 Critical 알람 승인
│   │   ├── overlay.py            # 분석 오버레이
│   │   └── notifier.py           # Telegram 전송과 전송 결과 기록
│   ├── data/
│   │   ├── checking.py           # 데이터 무결성 검사
│   │   ├── metadata.py           # metadata.csv 관리
│   │   ├── pairs.py              # 파일쌍 스캔·서브디렉토리 유틸
│   │   ├── cleanup.py            # 보존 기간 정리 + 12h Normal 쌍 제거
│   │   └── quality.py            # 이미지 품질 검사
│   ├── monitoring/               # 촬영 및 분석 흐름
│   ├── pipeline/
│   │   └── ...                # 보관된 비운영 구현
│   ├── ui/
│   │   ├── product_dashboard.py  # 운영 대시보드
│   │   ├── calibration.py        # Thermal↔RGB 위치 보정
│   │   └── tk_image_dialogs.py   # ROI 설정 화면
│   ├── services/
│   │   ├── settings_service.py   # 로컬 설정 저장
│   │   ├── history_api.py        # 이력 조회·확인
│   │   ├── measurement_recorder.py # 측정 이력 전송
│   │   └── telegram_dispatcher.py # Telegram 알람 처리
│   └── tools/                    # 이전 도구와 구 API 클라이언트
│
├── backend/
│   ├── app.py                    # FastAPI 실행 진입점
│   ├── three_table_app.py        # FastAPI 라우트와 DB 기록 로직
│   ├── database.py
│   └── collector/                # 차단된 과거 수집기 stub
│
├── tests/
├── logs/
└── thermal_dataset/
```

## 소스·공장 설치

GitHub Actions에서 받은 Ubuntu/Jetson `.deb` 사용자는 이 절의 Python 설치 명령을
실행할 필요가 없습니다. 아래 [실행](#실행) 절의 다운로드 패키지 방법을 사용합니다.

공장 전환 기준으로 검증할 Python 버전은 **3.10–3.12**이며, 현재 현장 런타임
기준선은 3.10입니다. 임의의 전역 Python 대신 승인된 전용 가상환경을 사용합니다.

실제 라인 전환 후보 가상환경은 일반 `requirements.txt`가 아니라
[고정 의존성 기준선](requirements/README.ko.md)의 후보 환경 절차로 만들고 검증합니다.

```bash
python -m pip install -r requirements.txt
python -m pip install pytest
```

소스 대시보드는 시작 화면의 아이콘을 그릴 때 Tk를 사용합니다. Ubuntu 기본 Python에는
`python3-tk`가 필수입니다. OpenCV용 `libgl1`과 FLIR 메타데이터를 읽는 ExifTool도
함께 설치합니다.

```bash
sudo apt install python3-tk libgl1 libimage-exiftool-perl
```

deadsnakes의 Python 3.10으로 가상환경을 만들었다면 해당 버전의 Tk 패키지인
`python3.10-tk`를 설치합니다.

개발 환경에서는 환경변수 파일을 만들고 실제 값을 입력합니다.

```bash
cp deployment/env/robot-thermal-monitoring-dashboard.env.example .env
```

```dotenv
BOT_TOKEN=
CHAT_ID=
TELEGRAM_ENABLED=false
FASTAPI_URL=http://127.0.0.1:8000
```

공장 장비에서는 불변 릴리스 안에 `.env`나 `config.json`을 만들지 않습니다.
`/var/lib/robot-thermal-monitoring/dashboard.env`와 `/var/lib/robot-thermal-monitoring/config.json`을 쓰고,
각각 `ROBOT_THERMAL_MONITORING_DASHBOARD_ENV`, `ROBOT_THERMAL_MONITORING_CONFIG`로 지정합니다. 대시보드
운영자는 코드에 고정된 `/run/thermoguard/dashboard.lock`을 공용으로 사용합니다.
이 한 경로는 첫 명칭 변경 호환 코드가 legacy 설치 루트와 새 설치 루트에서 실행될
때 이중 카메라 소유를 막기 위해 유지합니다. 잠금 기능이 없던 이전 바이너리는 전환
전에 반드시 별도로 종료해야 합니다.
GUI는 `dashboard.env`와 `config.json`의 소유자인 전용 `robot-thermal` 런타임 계정으로
실행합니다. `robot-thermal` 그룹은 root가 만든 lock 파일을 읽기 위한 용도일 뿐, 다른
계정에 비밀 파일이나 lock 파일의 쓰기 권한을 부여하지 않습니다.
권한·런처·tmpfiles의 정확한 설치는
[공장 전환 런북](deployment/FACTORY_RUNBOOK.ko.md)을 따릅니다.

Telegram 자격 증명과 활성화 여부는 Dashboard 설정 화면에서도 외부
`dashboard.env`에 저장할 수 있습니다. `FASTAPI_URL`은 전송 결과 감사 기록을
시도할 Backend 주소이며, 생략하면 `http://127.0.0.1:8000`을 사용합니다. DB
자격 증명은 별도의 backend 환경 파일에만 두며, `.env`는 저장소에 커밋하지
않습니다. 기본값은 `TELEGRAM_ENABLED=false`입니다.

## 실행

### 다운로드한 Ubuntu/Jetson 패키지 실행

GitHub Actions에서 받은 `.deb`는 직접 실행하는 파일이 아닙니다. 장비에 맞는 ZIP을
압축 해제하고 체크섬을 검증한 뒤, `.deb`를 한 번 설치하고 새 실행 명령을 사용합니다.

```bash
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

`amd64`는 일반 Ubuntu 22.04 PC용이고, `arm64`는 JetPack 6 기반 Jetson용입니다.
설치할 때만 `sudo`를 사용하고 프로그램은 그래픽 데스크톱에 로그인한 일반 사용자로
실행합니다. 첫 실행 시 사용자 설정과 로그 폴더가 자동 생성되며, 같은 Linux 사용자로
실행한 두 번째 인스턴스는 차단됩니다. 전체 다운로드, 최초 설정, 업데이트와 오류 확인 절차는
[Linux 패키지 설치·실행 안내](packaging/linux/README.md)를 따릅니다.

### 공장·소스 배포: MariaDB와 백엔드

DB 스키마가 준비된 MariaDB를 먼저 실행한 뒤 백엔드를 시작합니다.

```bash
cd backend
uvicorn app:app --host 127.0.0.1 --port 8000
```

기본 확인 주소:

- 프로세스 상태(liveness): `http://127.0.0.1:8000/api/health`
- DB 준비(readiness): `http://127.0.0.1:8000/api/ready`
- Swagger UI: `http://127.0.0.1:8000/docs`

systemd로 설치된 운영 장비에서는 다음 서비스 로그를 확인합니다.

```bash
sudo systemctl status robot-thermal-monitoring-backend.service
sudo journalctl -u robot-thermal-monitoring-backend.service -n 200 --no-pager
```

`hotspot-flir-collector.service`는 대시보드와 중복 수집을 만들 수 있으므로
**disabled 상태로 유지**합니다. 현재 저장소의 collector 스크립트도 안전하게
종료하도록 차단되어 있습니다.

### 공장·소스 배포: Product Dashboard

대시보드는 호스트 단위 단일 인스턴스 잠금을 사용하며, 유효하지 않은 설정·마운트
루트 데이터 경로·잘못된 임계값에서는 카메라에 접근하지 않고 종료합니다. 공장에서는
외부 설정·환경 파일과 공용 lock을 지정하는 런처로만 실행합니다. 전환 전에는 다음
읽기 전용 점검을 먼저 통과해야 합니다.

```bash
sudo -u robot-thermal env \
  ROBOT_THERMAL_MONITORING_CONFIG=/var/lib/robot-thermal-monitoring/config.json \
  ROBOT_THERMAL_MONITORING_DASHBOARD_ENV=/var/lib/robot-thermal-monitoring/dashboard.env \
  ROBOT_THERMAL_MONITORING_LOG_DIR=/var/log/robot-thermal-monitoring \
  ROBOT_THERMAL_MONITORING_FACTORY_MODE=1 \
  /opt/robot-thermal-monitoring/venv/bin/python -m thermal_monitoring.preflight --online
```

`--online`은 카메라와 `/api/ready`를 조회하므로 승인된 시험 창에서만 사용합니다.
DB 3개 필수 테이블과 DDL fingerprint는 backend 가상환경에서 별도로 읽기 전용
확인합니다. 현재 후보에는 검증된 fingerprint가 없어 아래 지문 검사는 실패합니다.
스테이징 검증과 기준선 확정 전에는 현장 전환을 진행하지 않습니다.

```bash
cd backend
python schema_preflight.py --json --verify-fingerprint
```

`drifted`, `not_ready`, 또는 exit code 1/2이면 DB를 자동 변경하지 말고 전환을
중단합니다. 그 다음에만 실행합니다.

```bash
/usr/local/bin/robot-thermal-monitoring
```

개발 환경에서만 프로젝트 루트의 `python dashboard.py`를 직접 실행할 수 있습니다.
공장 런처의 전체 내용과 `/run/thermoguard` provision은
[공장 전환 런북](deployment/FACTORY_RUNBOOK.ko.md)에 있습니다.

권장 초기 설정 순서:

1. 기본 카메라 주소가 이미 응답해 촬영이 시작됐다면 **촬영 정지**를 먼저 누릅니다.
2. 환경설정에서 카메라 주소와 저장 폴더를 확인하고 DB 연결을 활성화합니다. 일반 실행에서는 **DB 사용**을 선택합니다.
3. **촬영 시작**을 누르고 Thermal/Visual 이미지 쌍을 한 번 수집합니다.
4. 환경설정에서 **캘리브레이션**을 실행합니다.
5. 환경설정에서 **ROI 설정**을 열고 ROI를 저장합니다.
6. 임계값을 저장하고 모니터링을 시작합니다.

캘리브레이션 버튼은 대시보드 내부에 별도 보정 알고리즘을 구현하지 않습니다.
`thermal_monitoring.ui.calibration.run_calibration()`을 호출하며 결과는
`paths.homography_path`에 저장합니다. 캘리브레이션 창 크기 계산은
`thermal_monitoring/ui/calibration.py`의 `run_calibration()` 안에서
`max_window_width`, `max_window_height` 값으로 조정합니다.

`monitor.py`, `pipeline.py`, `python -m thermal_monitoring.capture.capture`는 운영
데이터와 알림을 중복 처리하지 않도록 차단되어 있습니다. 수집·분석·수동 촬영은
대시보드에서만 수행합니다. 대량 무결성 복구·metadata 재생성·삭제 보존 작업은
자동 타이머에서 실행하지 않으며, 백업과 승인된 별도 유지보수 절차에서만 수행합니다.

## 통합 설정

`config.json`은 애플리케이션의 단일 설정 파일입니다. 운영 대시보드는
`0 < warning_delta < critical_delta`, 전용 데이터 하위 폴더, 유효 ROI/주기/URL을
엄격하게 검증합니다. 잘못된 파일을 기본값으로 덮어쓰지 않습니다.

새 설치는 저장소의 전체 예시인 [config.example.json](config.example.json)을 복사해
승인된 값을 채운 뒤 `preflight`로 검증합니다. 문서에 있는 일부 JSON 조각을 복사해
새 설정을 만들면 엄격한 스키마를 충족하지 못할 수 있습니다. 공장에서는 다음처럼
릴리스 밖의 일반 파일을 사용합니다. 예시의 데이터셋·오버레이·보정 행렬 경로도
`/var/lib/robot-thermal-monitoring` 아래의 절대 경로이므로, 현장 전용 볼륨 하위 경로로 바꿀 경우
세 경로를 함께 검토합니다.

```bash
install -o robot-thermal -g robot-thermal -m 0640 \
  config.example.json /var/lib/robot-thermal-monitoring/config.json
ROBOT_THERMAL_MONITORING_CONFIG=/var/lib/robot-thermal-monitoring/config.json \
ROBOT_THERMAL_MONITORING_DASHBOARD_ENV=/var/lib/robot-thermal-monitoring/dashboard.env \
ROBOT_THERMAL_MONITORING_LOG_DIR=/var/log/robot-thermal-monitoring \
ROBOT_THERMAL_MONITORING_FACTORY_MODE=1 \
  /opt/robot-thermal-monitoring/venv/bin/python -m thermal_monitoring.preflight
```

Dashboard의 설정 저장은 `ROBOT_THERMAL_MONITORING_CONFIG`가 가리키는 파일에 원자적으로
반영됩니다. 수동 편집과 Dashboard 저장을 동시에 수행하지 말고, 변경 전 백업·두 명
교차 검토·preflight를 운영 절차로 둡니다.

카메라·로봇 식별자, ROI와 온도 기준은 로컬 설정 파일에서 관리합니다. 보정은
로컬 보정 파일에 저장하며, 설정 저장이나 감시 판정에 DB 설정값을 조회하지 않습니다.
일반 실행에서는 환경설정의 **DB 사용**으로 측정·알람 이력 전송 여부를 선택합니다.
이전 설치의 DB ID는 이력 전송에 사용하지 않습니다.

## DB 기록 계약

Product Dashboard는 DB에 직접 INSERT하지 않고 기존 FastAPI 경로를 사용합니다.

| 기능 | 경로 | 주요 결과 |
|---|---|---|
| 프로세스 상태 | `GET /api/health` | FastAPI liveness 확인 |
| DB 준비 상태 | `GET /api/ready` | DB 연결과 3개 테이블 주요 컬럼 확인 |
| 측정 저장 | `POST /api/measurements` | 촬영·ROI 측정과 적용 당시 설정 정보를 기록 |
| 이벤트 조회·확인 | `GET /api/alerts`, `PATCH /api/alerts/{id}` | `events`의 알람 표시 및 확인 |
| 전송 결과 | `POST /api/notification-deliveries` | Telegram 성공·실패 기록 |

DB는 `captures`, `measurements`, `events`로 촬영, ROI별 측정, 사건을 기록합니다.
측정에는 당시 카메라·로봇 코드, ROI 이름·좌표와 온도 기준을 함께 보관합니다.
이는 과거 기록을 해석하기 위한 정보이며 현재 감시 설정으로 다시 읽지 않습니다.
DB가 일시적으로 사용 불가능한 동안 전송하지 못한 기록은 자동으로 복구된다고
가정하지 않습니다.

`measurements`에 기록되는데 알람 `events`가 없을 수 있는 정상적인 경우도
있습니다. Warning이거나, Critical 상태가 계속 유지 중이거나, 알람 쿨다운 중이면
`do_alarm=false`이므로 이벤트를 만들지 않습니다. Telegram 전송 결과는 백엔드가
반환한 `alert_id`가 있을 때만 전송 결과를 `events`에 연결할 수 있습니다.

Critical Telegram 전송은 느리거나 사용할 수 없는 DB 저장을 기다리지 않고 즉시
시도합니다. 따라서 Telegram은 도착했지만 `alert_id`가 아직 없어
`events`의 전송 결과 이력이 없을 수 있습니다. Telegram 전달 성공과 DB
기록 성공은 서로 독립적으로 확인해야 하며, 전송 이력은 best-effort 감사 정보입니다.

## 데이터와 로그

### 디렉토리 구조

이미지는 6시간 블록 단위로 날짜별 서브디렉토리에 저장됩니다.

```text
thermal_dataset/
├── 2026-08-11/
│   ├── 00-06/   ← 00:00 ~ 05:59
│   ├── 06-12/   ← 06:00 ~ 11:59
│   ├── 12-18/   ← 12:00 ~ 17:59
│   └── 18-24/   ← 18:00 ~ 23:59
│       ├── 20260811183015_123456.jpg              ← thermal JPEG
│       ├── 20260811183015_123456_visual.jpg       ← visual JPEG
│       └── 20260811183015_123456_thermal.npy      ← 온도 행렬
├── overlay/
│   └── 20260811183015_123456_overlay.jpg           ← 알람 오버레이
└── metadata.csv                                    ← 메타데이터
```

### 데이터 정리 (Cleanup)

현재 운영 대시보드는 촬영 중 데이터셋 복구나 삭제 작업을 자동으로 실행하지
않습니다. 다음 기능은 구현되어 있지만, 백업 확인과 승인된 유지보수 창에서 데이터셋
marker를 확인한 뒤 관리자가 명시적으로 실행하는 용도입니다.

| 유지보수 기능 | 기본 재실행 간격 | 대상 |
|---|---|---|
| 보존 기간 정리 | 15분 | 촬영 당시 Normal 판정과 파일 경로가 확인된 오래된 이미지 쌍 |
| Normal 쌍 제거 | 12시간마다 | 촬영 당시 Normal 판정이 확인된 이미지 쌍 |

표의 간격은 자동 실행 약속이 아니라 수동 유지보수 함수가 연속 실행을 제한할 때
사용하는 기준입니다. 촬영 당시 분석에서 생성된 Normal 기록만 정리 근거로 사용합니다.
기존 CSV, 수동 재분석, 손상된 행과 중복 이미지 ID 등 당시 판정이 확인되지 않은 자료는
보존하며 메타데이터를 읽지 못하면 정리를 중단합니다. 경로가 기록되지 않은 가시광 파일과 오버레이, 고아 파일도 보존합니다.
기존 CSV는 자동 변환하지 않으며 새 버전의 실시간 기록은 새 데이터 폴더를 사용합니다.
정리 직전의 파일 검증과 삭제 사이에 다른 프로그램이 같은 파일을 교체하는 경합은
완전히 막지 못하므로, 수동 정리는 촬영과 외부 파일 변경을 중지한 상태에서 수행합니다.
운영자는 디스크
사용량을 별도로 감시해야 합니다.

소스 실행의 애플리케이션 로그는 `logs/app.log`에 기록됩니다. portable `.deb`는
`~/.local/state/robot-thermal-monitoring-v2/logs/app.log`, 공장 런처는
`/var/log/robot-thermal-monitoring/app.log`를 사용합니다.

`ROBOT_THERMAL_MONITORING_LOG_DIR` 환경변수로만 로그 위치를 명시적으로 바꿀 수 있습니다.
로그 초기화는 `config.json`을 생성·수정하지 않습니다.

```bash
tail -f logs/app.log
rg "measurement POST|ALARM|Telegram|notification" logs/app.log
```

MariaDB 테이블의 실제 컬럼은 추정하지 말고 먼저 확인합니다.

```sql
DESCRIBE captures;
DESCRIBE measurements;
DESCRIBE events;
SELECT * FROM events WHERE kind = 'alert' ORDER BY event_id DESC LIMIT 30;
SELECT * FROM events WHERE kind = 'delivery' ORDER BY event_id DESC LIMIT 30;
```

`events`의 기록 종류와 정렬 기준은 `kind`, `event_id`입니다.

## Ubuntu 22.04 패키지

GitHub Actions는 같은 소스에서 두 개의 독립된 Linux 패키지를 생성합니다.

- Ubuntu 22.04 `amd64`
- JetPack 6 / Ubuntu 22.04 `arm64`

각 빌드는 PyInstaller onedir tarball, portable `.deb`, SHA-256 목록을 산출합니다.
CI는 ELF 아키텍처, Python 런타임 import, Xvfb 가상 화면 실행, 기본 `config.json`
자동 생성, 사용자 설정 기준 데이터 경로, 같은 사용자의 중복 실행 차단·재실행 및
비밀·현장 파일 미포함 여부를 검사합니다.

- Actions ZIP: `robot-thermal-monitoring-ubuntu22-amd64.zip`,
  `robot-thermal-monitoring-ubuntu22-arm64.zip`
- Debian 패키지: `robot-thermal-monitoring_<version>_<arch>.deb`
- 설치 후 실행 명령: `robot-thermal-monitoring`

새 패키지는
[Linux 패키지 Actions](https://github.com/se0sangh0/robot-thermal-monitoring/actions/workflows/build-linux.yml)의
최신 성공한 실행에서 받습니다. 이전에 받은 `thermoguard-ubuntu22-*` ZIP은 파일명만
바꿔도 내부 실행 파일과 패키지명이 갱신되지 않으므로 사용하지 않습니다.

압축 해제, CPU 확인, 체크섬 검증, `.deb` 설치, 최초 실행과 문제 확인 방법은
[Linux 패키지 설치·실행 안내](packaging/linux/README.md)를 참고합니다.

## 테스트

현재 `tests/`의 3개 테이블 전환 테스트는 모의 응답과 SQLite 대역을 사용합니다.
실제 FastAPI, MariaDB, 스키마와 잠금 동작을 검증한 결과는 아닙니다. Linux
패키지는 [GitHub Actions workflow](.github/workflows/build-linux.yml)의 정적 검사와
Xvfb GUI smoke test로 기본 실행 여부를 검사합니다. 카메라, Jetson 화면, ExifTool,
MariaDB 및 장시간 수집은 실제 장비에서 별도 승인해야 합니다.

### WSL에서 전체 테스트 실행

이 브랜치의 `tests/`는 Git에서 제외합니다. 같은 버전의 로컬 테스트 파일을 저장소
루트의 `tests/`에 복사한 뒤 실행하세요. Ubuntu 24.04에서 Python 3.10과 가상 화면을
처음 준비할 때는 아래 명령을 사용합니다.

```bash
sudo apt update
sudo apt install software-properties-common
sudo add-apt-repository ppa:deadsnakes/ppa
sudo apt update
sudo apt install python3.10 python3.10-venv python3.10-tk xvfb xauth fonts-noto-cjk libimage-exiftool-perl libgl1
```

Windows PowerShell에서는 저장소 루트에서 실행합니다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\wsl\run_tests.ps1
```

WSL 셸에서는 `bash scripts/wsl/run_tests.sh`를 실행합니다. 두 명령 모두 끝에
`-k "telegram or settings"`처럼 pytest 옵션을 붙일 수 있습니다. Windows에서
배포판을 지정할 때는 pytest 옵션 앞에 `-Distribution 배포판이름`을 붙입니다.

처음 실행할 때 `~/.venvs/thermoguard-test`에 공장 제약 버전으로 의존성을 설치합니다.
제약 설치가 실패하면 `requirements.txt`와 pytest로 설치하고 기준선 점검 결과를 출력합니다.
이후 실행은 같은 가상환경을 재사용합니다. 테스트는 임시 설정·환경 파일과 별도 Xvfb 화면을
사용하며, 스크립트는 pytest 종료 코드를 반환합니다. 다른 Python 버전으로 비교하려면
WSL에서 `THERMOGUARD_PYTHON=python3.12 bash scripts/wsl/run_tests.sh`로 실행합니다.

## 관련 문서

- [아키텍처](ARCHITECTURE.md)
- [공장 배포·전환 런북](deployment/FACTORY_RUNBOOK.ko.md)

## 보안

- `.env`, `config.json`, 운영 로그와 촬영 데이터에는 자격 증명이나 현장 정보가
  포함될 수 있으므로 외부에 공개하지 않습니다.
- Telegram Bot Token과 DB 비밀번호를 코드나 문서에 직접 입력하지 않습니다.
- 운영 로그를 전달할 때 IP, 토큰, Chat ID와 현장 식별 정보를 먼저 마스킹합니다.

## 라이선스

Private project. All rights reserved.
