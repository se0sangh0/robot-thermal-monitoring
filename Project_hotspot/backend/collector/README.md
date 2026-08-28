# Retired FLIR collector scripts

로봇 열화상 모니터링의 운영 수집·분석 경로는 하나뿐이다.

```bash
python dashboard.py
```

The Product Dashboard owns camera capture, ROI analysis, state transitions,
database persistence, and Telegram delivery. The scripts in this directory
are intentional safe stubs retained to prevent old commands or an old
`hotspot-flir-collector.service` unit from starting a second camera loop.

Keep `hotspot-flir-collector.service` disabled. The separate
`robot-thermal-monitoring-backend.service` remains required because it provides the dashboard's
FastAPI and MariaDB integration.
