#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
if ! compgen -G 'tests/test_*.py' >/dev/null; then
    printf '%s\n' '저장소 루트의 tests/에 이 버전의 테스트 파일을 복사하세요.' >&2
    exit 1
fi
for program in xvfb-run Xvfb xauth; do
    if ! command -v "$program" >/dev/null; then
        printf '%s\n' '가상 화면 실행에 xvfb와 xauth 패키지가 필요합니다.' >&2
        exit 1
    fi
done
interpreter=${THERMOGUARD_PYTHON:-python3.10}
if ! command -v "$interpreter" >/dev/null; then
    printf '인터프리터를 찾을 수 없습니다: %s\n' "$interpreter" >&2
    printf '%s\n' 'Ubuntu 24.04에서 기본 Python 3.10을 준비하는 명령입니다.' \
        'sudo apt update' \
        'sudo apt install software-properties-common' \
        'sudo add-apt-repository ppa:deadsnakes/ppa' \
        'sudo apt update' \
        'sudo apt install python3.10 python3.10-venv python3.10-tk xvfb xauth fonts-noto-cjk libimage-exiftool-perl libgl1' >&2
    exit 1
fi

version_query='import sys; print("%d.%d" % sys.version_info[:2])'
version=$("$interpreter" -c "$version_query")
venv_dir="$HOME/.venvs/thermoguard-test"
if [[ "$version" != 3.10 ]]; then
    venv_dir+="-py${version/./}"
fi
python="$venv_dir/bin/python"
manifest="$venv_dir/.thermoguard-requirements.sha256"
mkdir -p -- "$venv_dir"
# 같은 가상환경을 쓰는 동안 다른 실행이 패키지 버전을 바꾸지 않도록 합니다.
exec 9>"$venv_dir/.thermoguard.lock"
flock 9
if [[ -x "$python" && "$("$python" -c "$version_query")" != "$version" ]]; then
    printf '%s에 다른 Python 버전이 있습니다. 기존 폴더의 이름을 바꾼 뒤 다시 실행하세요.\n' "$venv_dir" >&2
    exit 1
fi

if [[ ! -x "$python" || ! -s "$manifest" ]] || ! sha256sum --check --status "$manifest"; then
    : > "$manifest"
    "$interpreter" -m venv "$venv_dir"
    printf '공장 기준선의 테스트 의존성을 설치합니다.\n'
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    if ! "$python" -m pip install -c requirements/factory-runtime.constraints.txt -r requirements/factory-test.in; then
        printf '공장 제약 설치에 실패해 requirements.txt와 pytest로 설치합니다.\n' >&2
        "$python" -m pip install -r requirements.txt pytest
    fi
    sha256sum requirements/factory-test.in requirements/factory-runtime.in \
        requirements/factory-runtime.constraints.txt requirements.txt > "$manifest"
else
    printf '가상환경을 재사용합니다: %s\n' "$venv_dir"
fi

export PYTHONDONTWRITEBYTECODE=1
if ! "$python" requirements/verify_factory_baseline.py; then
    printf '공장 의존성 기준선 검증에 실패했습니다. pytest를 계속 실행합니다.\n' >&2
fi

run_dir=$(mktemp -d /tmp/thermoguard-test.XXXXXXXX)
trap 'rm -rf -- "$run_dir"' EXIT
export ROBOT_THERMAL_MONITORING_CONFIG="$run_dir/config.json"
export ROBOT_THERMAL_MONITORING_DASHBOARD_ENV="$run_dir/dashboard.env"
export ROBOT_THERMAL_MONITORING_BACKEND_ENV="$run_dir/backend.env"
export ROBOT_THERMAL_MONITORING_LOG_DIR="$run_dir/logs"
unset BOT_TOKEN CHAT_ID FASTAPI_URL DB_HOST DB_PORT DB_USER DB_PASSWORD DB_NAME
unset ROBOT_THERMAL_MONITORING_FACTORY_MODE THERMOGUARD_FACTORY_MODE WAYLAND_DISPLAY
export TELEGRAM_ENABLED=false QT_QPA_PLATFORM=xcb
touch "$ROBOT_THERMAL_MONITORING_DASHBOARD_ENV" "$ROBOT_THERMAL_MONITORING_BACKEND_ENV"

if ! "$python" -c 'import tkinter'; then
    printf '%s\n' '선택한 Python 버전의 Tk 패키지가 필요합니다.' >&2
    exit 1
fi
xvfb-run -a -s '-screen 0 2560x1440x24 -dpi 96 -nolisten tcp' \
    "$python" -m pytest -q -p no:cacheprovider "$@"
