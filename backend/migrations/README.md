# 데이터베이스 기준선과 전환 절차

> **신규 설치 후보**: 이전 자료는 별도로 백업하고 분리된 빈 DB와 새 설정으로 시작합니다.
> 기존 데이터와 ID를 이관하지 않습니다. 실제 MariaDB·장비 검증 전에는 현장에 적용하지 않습니다.
> `schema_three_tables.sql`은 새 빈 DB용 후보입니다. 검증된 DDL 지문이 없으므로
> `--verify-fingerprint`와 DB 사용 공장 런처의 사전 점검은 현재 실패합니다.

이 디렉터리는 **자동 마이그레이션 실행기**가 아니다. 현장 DB에 예고되지 않은
DDL을 적용하는 위험을 피하기 위해, 현재 릴리스는 읽기 전용 기준선 검사만
제공한다.

기준선은 상위 디렉터리의 [`schema_manifest.json`](../schema_manifest.json)에
소스 관리된다. 이 파일에는 필요한 3개 테이블만 포함하며 검증된 DDL 지문은 아직 없다.
DB 접속 정보·운영 데이터·시드 데이터는 포함하지 않는다.

## 현장 전환 전 확인

백엔드 가상환경과 `backend` 작업 경로에서 다음을 실행한다.

```bash
./venv/bin/python schema_preflight.py --json
./venv/bin/python schema_preflight.py --verify-fingerprint --json
```

공장 설치에서는 backend 서비스와 같은 보호 환경 파일을 명시하되, DB 비밀번호를
명령행에 쓰지 않는다. 이 파일은 root만 읽고, 점검 명령도 root가 실행한다.

```bash
cd /opt/robot-thermal-monitoring/current/backend
sudo /usr/bin/env -i \
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  PYTHONDONTWRITEBYTECODE=1 \
  ROBOT_THERMAL_MONITORING_BACKEND_ENV=/etc/robot-thermal-monitoring/backend.env \
  /opt/robot-thermal-monitoring/venv/bin/python schema_preflight.py --verify-fingerprint --json
```

첫 명령은 `SHOW TABLES`로 필요한 테이블의 존재만 검사한다. 두 번째 명령은
추가로 각 테이블에 `SHOW CREATE TABLE`을 실행해, 정규화한 DDL이
`schema_manifest.json`의 기준선과 일치하는지 확인한다. 두 명령 모두
`CREATE`, `ALTER`, `INSERT`, `UPDATE`, `DELETE`, `DROP`을 실행하지 않는다.

- 종료 코드 `0`: 기준선 검사 통과
- 종료 코드 `1`: 필수 테이블 누락 또는 구조 드리프트
- 종료 코드 `2`: DB 연결 또는 매니페스트를 확인할 수 없음

`drifted`, `not_ready`, `error` 결과에서는 대시보드 자동 기동을 진행하지 말고,
운영 DB 백업과 승인된 변경 이력을 먼저 확인한다. 매니페스트를 운영 DB 결과에
맞춰 즉시 바꾸는 것은 기존 드리프트를 정상으로 승인하는 행위이므로 금지한다.

## 기준선 지문의 범위

지문은 테이블 이름을 정렬한 뒤 각 `SHOW CREATE TABLE` 결과를 연결하여 계산한다.
운영 중 증가하는 `AUTO_INCREMENT` 카운터만 `<dynamic>`으로 정규화하고, 컬럼,
인덱스, 제약 조건, 문자셋 및 테이블 옵션의 다른 차이는 모두 드리프트로
취급한다. 따라서 MariaDB 버전 또는 기본 문자셋을 바꾸는 작업도 사전 검증이
필요하다.

## 신규 DB의 지문 확인

테이블을 만든 별도 시험 DB에 대해 아래 명령으로 실제 구조의 지문을 계산한다.
이 명령은 읽기 전용이며 결과를 기준선에 자동 저장하거나 승인하지 않는다.

```bash
python schema_preflight.py --show-fingerprint --json
```

`fingerprint_calculated`는 계산 성공이며 검증 통과가 아니다. DDL과 실제 DB 시험
결과를 검토하고 승인한 뒤에만 `schema_manifest.json`에 아래 형식으로 값을 기록한다.
그 다음 `--verify-fingerprint`로 실제 DB와 비교한다.

```json
{
  "schema_version": 2,
  "required_tables": ["captures", "measurements", "events"],
  "schema_fingerprint": {
    "algorithm": "sha256",
    "normalization": "show_create_table_v1",
    "value": "여기에 검토한 64자리 실제 지문을 입력"
  }
}
```

## 스키마 변경 승인 절차

1. 운영과 분리된 스테이징 DB에서, 리뷰되고 백업 가능한 변경안을 적용한다.
2. 기존 API 계약과 백업/복구 절차를 검증한다.
3. 스테이징에서 `schema_preflight.py --show-fingerprint --json`으로
   `actual_fingerprint`를 계산하고 실제 DDL과 함께 검토한다. 계산만으로 승인되거나
   매니페스트가 자동 수정되지는 않는다.
4. 승인된 변경의 테이블 목록과 지문만 `schema_manifest.json`에 반영하고,
   변경 사유와 복구 절차를 같은 변경 요청에 기록한다.
5. 현장 배포 직전에 다시 읽기 전용 검사를 실행한다. 이 저장소의 도구가
   현장 DB에 DDL을 실행하도록 확장하지 않는다.

## 신규 설치 순서

1. 이전 DB, 설정, 보정 파일, 이미지와 로그는 별도 위치에 백업한다. 이 작업은
   아직 이 컴퓨터에서 수행하지 않았다. 기존 DB나 폴더를 삭제하지 않는다.
2. 기존 DB와 분리된 새 빈 MariaDB를 준비하고 `schema_three_tables.sql`을 그 DB에만
   적용한다. 이 SQL은 아직 실제 MariaDB에서 검증되지 않았다.
3. 백엔드 환경 파일의 DB 연결 대상을 새 DB로 지정한다. DB 비밀번호는 명령줄이나
   공개 문서에 적지 않는다.
4. 기존 설정·데이터 폴더와 완전히 분리된 새 설정과 새 데이터 폴더를 사용한다.
   예전 `roi_config.json`, `experiment_config.json`이 새 설정과 나란히 있으면
   기존 설정 자동 읽기가 일어날 수 있으므로 두지 않는다. Windows에서는 자동 생성된
   기본 설정을 사용하고, Linux 공장 예시는 현장 경로에 맞춰 준비한다.
5. 새 로컬 설정에서 장비 식별자·ROI·보정·온도 기준을 설정한 뒤 측정·조회·알람을 시험한다.
   실제 MariaDB에서 DDL·API·동시 처리와 새 백업 복구를 검증하고 지문을 확정한다.

기존 DB와 설정의 자동 이관이나 삭제는 수행하지 않는다.
