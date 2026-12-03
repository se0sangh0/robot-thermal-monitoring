"""Record captures and events; all operating settings belong to the client."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from database import engine

app = FastAPI(title="로봇 열화상 모니터링 API", version="2.0.0")
logger = logging.getLogger(__name__)


class MeasurementPolicy(BaseModel):
    baseline: float = Field(allow_inf_nan=False)
    warning_delta: float = Field(allow_inf_nan=False)
    critical_delta: float = Field(allow_inf_nan=False)
    hotspot_limits: list[StrictInt] = Field(min_length=2, max_length=2)


class CaptureFileCreate(BaseModel):
    file_type: str
    storage_path: str
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None
    checksum_sha256: str | None = None


class HotspotCreate(BaseModel):
    center_x: int
    center_y: int
    max_temp: float = Field(allow_inf_nan=False)
    area_pixels: int | None = None


class ImageQualityCreate(BaseModel):
    is_valid: bool
    reason_code: str
    reason_message: str | None = None
    thermal_width: int | None = None
    thermal_height: int | None = None
    visual_width: int | None = None
    visual_height: int | None = None
    mean_difference: float | None = Field(default=None, allow_inf_nan=False)


class MeasurementCreate(BaseModel):
    camera_code: str = Field(min_length=1, max_length=191)
    robot_code: str = Field(min_length=1, max_length=191)
    roi_name: str = Field(min_length=1, max_length=191)
    roi_bounds: list[StrictInt] = Field(min_length=4, max_length=4)
    policy: MeasurementPolicy
    min_temp: float | None = Field(default=None, allow_inf_nan=False)
    max_temp: float = Field(allow_inf_nan=False)
    mean_temp: float = Field(allow_inf_nan=False)
    percentile_95_temp: float = Field(allow_inf_nan=False)
    ambient_temp: float | None = Field(default=None, allow_inf_nan=False)
    delta_temp: float | None = Field(default=None, allow_inf_nan=False)
    over_temp_pixels: int = Field(default=0, ge=0)
    max_hotspot_size: int = Field(default=0, ge=0)
    status: str = "normal"
    algorithm_version: str = "v2.0"
    do_alarm: bool = False
    alarm_message: str | None = None
    captured_at: datetime | None = None
    capture_key: str | None = Field(default=None, max_length=191)
    trend_max_temp: float | None = Field(default=None, allow_inf_nan=False)
    capture_mode: str | None = None
    thermal_status: str = "success"
    visual_status: str = "skipped"
    pair_status: str = "complete"
    files: list[CaptureFileCreate] = Field(default_factory=list)
    hotspots: list[HotspotCreate] = Field(default_factory=list)
    image_quality: ImageQualityCreate | None = None


class OperationLogCreate(BaseModel):
    category: str
    action: str
    result: str
    detail: dict | list | str | int | float | bool | None = None
    user_id: int | None = None


class AlertUpdate(BaseModel):
    event_status: str


class NotificationDeliveryCreate(BaseModel):
    alert_id: int
    delivery_status: str
    http_status: int | None = None
    retry_count: int = 0
    error_message: str | None = None


@app.exception_handler(IntegrityError)
async def integrity_error_handler(_request: Request, _exc: IntegrityError):
    logger.warning("Database uniqueness or reference constraint failed")
    return JSONResponse(status_code=409, content={"detail": {"code": "conflict"}})


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(_request: Request, exc: SQLAlchemyError):
    logger.warning("Database operation failed (%s)", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": {"code": "database_unavailable"}})


def _error(code: str, status: int = 422):
    raise HTTPException(status_code=status, detail={"code": code})


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _payload(row) -> dict:
    value = row["payload"]
    return value if isinstance(value, dict) else json.loads(value)


def _period(hours, days):
    if hours is None:
        if days < 1 or days > 7:
            _error("invalid_period")
        return days * 24
    if hours not in {1, 24, 72, 168}:
        _error("invalid_period")
    return hours


@app.get("/")
def home():
    return {"system": "로봇 열화상 모니터링", "server": "Jetson AGX Orin", "status": "running"}


@app.get("/api/health")
def health():
    return {"server": "running", "device": "Jetson AGX Orin"}


@app.get("/api/ready")
def readiness():
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT TABLE_NAME AS table_name, COLUMN_NAME AS column_name
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME IN ('captures', 'measurements', 'events')
        """)).mappings().all()
    required = {
        "captures": {"capture_id", "camera_code", "robot_code", "capture_key", "captured_at", "created_at"},
        "measurements": {"measurement_id", "capture_id", "roi_name", "measured_at", "min_temp",
                         "max_temp", "mean_temp", "percentile_95_temp", "ambient_temp", "delta_temp",
                         "over_temp_pixels", "max_hotspot_size", "status", "trend_max_temp", "payload"},
        "events": {"event_id", "kind", "measurement_id", "parent_event_id", "occurred_at",
                   "event_status", "acknowledged_at", "resolved_at", "payload"},
    }
    actual = {name: set() for name in required}
    for row in rows:
        table_name = row["table_name"].lower()
        if table_name in actual:
            actual[table_name].add(row["column_name"].lower())
    if any(not columns.issubset(actual[name]) for name, columns in required.items()):
        _error("schema_not_ready", 503)
    return {"status": "ready", "database": "connected"}


def _insert_event(connection, kind, payload, *, measurement_id=None, parent_event_id=None,
                  event_status=None):
    result = connection.execute(text("""
        INSERT INTO events (kind, measurement_id, parent_event_id, event_status, payload)
        VALUES (:kind, :measurement_id, :parent_event_id, :event_status, :payload)
    """), {"kind": kind, "measurement_id": measurement_id, "parent_event_id": parent_event_id,
            "event_status": event_status, "payload": _dump(payload)})
    return int(result.lastrowid)


@app.post("/api/operation-logs")
def create_operation_log(data: OperationLogCreate):
    detail = data.detail
    if detail is not None and not isinstance(detail, (dict, list)):
        detail = {"message": detail}
    payload = data.model_dump(exclude={"detail"})
    payload["detail"] = detail
    with engine.begin() as connection:
        operation_id = _insert_event(connection, "operation", payload)
    return {"status": "created", "operation_id": operation_id}


@app.post("/api/notification-deliveries")
def create_notification_delivery(data: NotificationDeliveryCreate):
    if data.delivery_status not in {"pending", "success", "failed"}:
        _error("invalid_delivery_status")
    with engine.begin() as connection:
        alert = connection.execute(text(
            "SELECT event_id FROM events WHERE event_id = :id AND kind = 'alert'"
        ), {"id": data.alert_id}).fetchone()
        if alert is None:
            _error("alert_not_found", 404)
        delivery_id = _insert_event(connection, "delivery", data.model_dump(exclude={"alert_id"}),
                                    parent_event_id=data.alert_id, event_status=data.delivery_status)
    return {"status": "created", "delivery_id": delivery_id,
            "alert_id": data.alert_id, "delivery_status": data.delivery_status}


@app.get("/api/notification-deliveries")
def get_notification_deliveries(limit: int = 100):
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT * FROM events WHERE kind = 'delivery' ORDER BY event_id DESC LIMIT :limit
        """), {"limit": max(1, min(limit, 5000))}).mappings().all()
    deliveries = []
    for row in rows:
        deliveries.append({"delivery_id": row["event_id"], "alert_id": row["parent_event_id"],
                           "attempted_at": str(row["occurred_at"]),
                           "sent_at": str(row["occurred_at"]) if row["event_status"] == "success" else None,
                           **_payload(row)})
    return {"count": len(deliveries), "deliveries": deliveries}


def _validate_measurement(data: MeasurementCreate):
    for name in (data.camera_code, data.robot_code, data.roi_name):
        if not name.strip() or name != name.strip():
            _error("invalid_identity")
    if data.capture_key is not None and (
        not data.capture_key.strip() or data.capture_key != data.capture_key.strip()
    ):
        _error("invalid_capture_key")
    if data.captured_at is not None and data.captured_at.utcoffset() is not None:
        _error("invalid_capture_time")
    x1, y1, x2, y2 = data.roi_bounds
    if min(x1, y1) < 0 or x1 >= x2 or y1 >= y2:
        _error("invalid_roi_bounds")
    policy = data.policy
    if not 0 < policy.warning_delta < policy.critical_delta:
        _error("invalid_threshold_policy")
    minimum, maximum = policy.hotspot_limits
    if minimum <= 0 or maximum < minimum:
        _error("invalid_threshold_policy")
    if data.status not in {"normal", "warning", "critical"} or (data.do_alarm and data.status != "critical"):
        _error("invalid_measurement_status")
    # NumPy's float32 mean can exceed the maximum by a few rounding units,
    # even for a uniform frame. Do not reject that valid measurement.
    tolerance = max(1e-4, abs(data.max_temp) * 1e-6)
    if (data.min_temp is not None and data.min_temp > data.max_temp + tolerance
            or data.mean_temp > data.max_temp + tolerance
            or data.percentile_95_temp > data.max_temp + tolerance
            or data.min_temp is not None and data.mean_temp < data.min_temp - tolerance
            or data.min_temp is not None and data.percentile_95_temp < data.min_temp - tolerance
            or data.trend_max_temp is not None and data.trend_max_temp < data.max_temp - tolerance):
        _error("invalid_temperature_range")


def _capture_time(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


@app.post("/api/measurements")
def create_measurement(data: MeasurementCreate):
    _validate_measurement(data)
    request_snapshot = data.model_dump(mode="json")
    with engine.begin() as connection:
        # A unique key and InnoDB row lock serialize concurrent ROI posts for
        # one capture. Read by that key instead of relying on driver-specific
        # last-insert behavior for an upsert.
        created_capture = connection.execute(text("""
            INSERT INTO captures (camera_code, robot_code, capture_key, captured_at)
            VALUES (:camera_code, :robot_code, :capture_key, :captured_at)
            ON DUPLICATE KEY UPDATE capture_id = capture_id
        """), {"camera_code": data.camera_code, "robot_code": data.robot_code,
                "capture_key": data.capture_key, "captured_at": data.captured_at})
        if data.capture_key is None:
            capture = connection.execute(text(
                "SELECT * FROM captures WHERE capture_id = :id FOR UPDATE"
            ), {"id": int(created_capture.lastrowid)}).mappings().fetchone()
        else:
            capture = connection.execute(text(
                "SELECT * FROM captures "
                "WHERE camera_code = :camera_code AND capture_key = :capture_key FOR UPDATE"
            ), {"camera_code": data.camera_code, "capture_key": data.capture_key}).mappings().fetchone()
        if capture is None:
            _error("capture_unavailable", 503)
        capture_id = int(capture["capture_id"])
        if (capture["robot_code"] != data.robot_code
                or _capture_time(capture["captured_at"]) != data.captured_at):
            _error("capture_conflict", 409)

        existing = connection.execute(text("""
            SELECT * FROM measurements WHERE capture_id = :capture_id AND roi_name = :roi_name
        """), {"capture_id": capture_id, "roi_name": data.roi_name}).mappings().fetchone()
        if existing is not None:
            if _payload(existing).get("request") != request_snapshot:
                _error("measurement_conflict", 409)
            measurement_id = int(existing["measurement_id"])
            alert = connection.execute(text("""
                SELECT event_id FROM events WHERE kind = 'alert' AND measurement_id = :id
            """), {"id": measurement_id}).fetchone()
            alert_id = int(alert[0]) if alert else None
            return _measurement_response(data, capture_id, measurement_id, alert_id)

        result = connection.execute(text("""
            INSERT INTO measurements (capture_id, roi_name, min_temp, max_temp, mean_temp,
                percentile_95_temp, ambient_temp, delta_temp, over_temp_pixels, max_hotspot_size,
                status, trend_max_temp, payload)
            VALUES (:capture_id, :roi_name, :min_temp, :max_temp, :mean_temp,
                :percentile_95_temp, :ambient_temp, :delta_temp, :over_temp_pixels, :max_hotspot_size,
                :status, :trend_max_temp, :payload)
        """), {"capture_id": capture_id, "roi_name": data.roi_name, "min_temp": data.min_temp,
                "max_temp": data.max_temp, "mean_temp": data.mean_temp,
                "percentile_95_temp": data.percentile_95_temp, "ambient_temp": data.ambient_temp,
                "delta_temp": data.delta_temp, "over_temp_pixels": data.over_temp_pixels,
                "max_hotspot_size": data.max_hotspot_size, "status": data.status,
                "trend_max_temp": data.trend_max_temp, "payload": _dump({"request": request_snapshot})})
        measurement_id = int(result.lastrowid)
        alert_id = None
        if data.do_alarm:
            message = data.alarm_message or (
                f"ROI {data.roi_name} 온도 이상 감지: {data.max_temp}°C / 상태: {data.status}"
            )
            alert_id = _insert_event(connection, "alert", {
                "severity": data.status, "max_temp": data.max_temp, "message": message,
                "overlay": next(
                    (item.model_dump(mode="json") for item in data.files if item.file_type == "overlay"),
                    None,
                ),
            }, measurement_id=measurement_id, event_status="open")
    try:
        with engine.begin() as connection:
            _insert_event(connection, "api_request", {"endpoint_type": "measurements", "result": "success",
                         "http_status": 200, "retry_count": 0}, measurement_id=measurement_id)
    except SQLAlchemyError as exc:
        logger.warning("Measurement request log could not be saved (%s)", type(exc).__name__)
    return _measurement_response(data, capture_id, measurement_id, alert_id)


def _measurement_response(data, capture_id, measurement_id, alert_id):
    return {"status": "created", "capture_id": capture_id, "analysis_id": measurement_id,
            "measurement_id": measurement_id, "temperature_status": data.status,
            "warning_temp": data.policy.baseline + data.policy.warning_delta,
            "critical_temp": data.policy.baseline + data.policy.critical_delta,
            "alert_id": alert_id, "do_alarm": data.do_alarm, "algorithm_version": data.algorithm_version}


@app.get("/api/temperature-trend")
def get_temperature_trend(hours: int | None = None, days: int = 7, limit: int = 150000):
    selected_hours = _period(hours, days)
    cutoff = datetime.now() - timedelta(hours=selected_hours)
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT c.capture_id, COALESCE(c.captured_at, c.created_at) AS trend_time,
                   MAX(COALESCE(m.trend_max_temp, m.max_temp)) AS max_temp
            FROM captures c JOIN measurements m ON m.capture_id = c.capture_id
            WHERE COALESCE(c.captured_at, c.created_at) >= :cutoff
            GROUP BY c.capture_id, c.captured_at, c.created_at
            ORDER BY trend_time DESC LIMIT :limit
        """), {"cutoff": cutoff, "limit": max(1, min(limit, 150000))}).mappings().all()
    points = [{"capture_id": row["capture_id"], "measured_at": str(row["trend_time"]),
               "max_temp": float(row["max_temp"])} for row in rows]
    return {"count": len(points), "hours": selected_hours, "points": points}


@app.get("/api/measurements")
def get_measurements(limit: int = 100):
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT m.*, c.camera_code, c.robot_code FROM measurements m
            JOIN captures c ON c.capture_id = m.capture_id
            ORDER BY m.measured_at DESC, m.measurement_id DESC LIMIT :limit
        """), {"limit": max(1, min(limit, 5000))}).mappings().all()
    measurements = []
    for row in rows:
        snapshot = _payload(row)["request"]
        measurements.append({"measurement_id": row["measurement_id"], "capture_id": row["capture_id"],
            "analysis_id": row["measurement_id"], "camera_code": row["camera_code"],
            "robot_code": row["robot_code"], "roi_name": row["roi_name"],
            "roi_bounds": snapshot["roi_bounds"], "policy": snapshot["policy"],
            "measured_at": str(row["measured_at"]), "min_temp": row["min_temp"],
            "max_temp": row["max_temp"], "mean_temp": row["mean_temp"],
            "percentile_95_temp": row["percentile_95_temp"], "ambient_temp": row["ambient_temp"],
            "delta_temp": row["delta_temp"], "over_temp_pixels": row["over_temp_pixels"],
            "max_hotspot_size": row["max_hotspot_size"], "status": row["status"]})
    return {"count": len(measurements), "measurements": measurements}


@app.get("/api/alerts")
def get_alerts(limit: int = 100, hours: int | None = None, days: int = 7):
    selected_hours = _period(hours, days)
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT e.*, m.capture_id, m.roi_name, c.robot_code FROM events e
            JOIN measurements m ON m.measurement_id = e.measurement_id
            JOIN captures c ON c.capture_id = m.capture_id
            WHERE e.kind = 'alert' AND e.occurred_at >= :cutoff
            ORDER BY e.occurred_at DESC, e.event_id DESC LIMIT :limit
        """), {"cutoff": datetime.now() - timedelta(hours=selected_hours),
                "limit": max(1, min(limit, 5000))}).mappings().all()
    alerts = []
    for row in rows:
        payload = _payload(row)
        alerts.append({"alert_id": row["event_id"], "capture_id": row["capture_id"],
            "measurement_id": row["measurement_id"], "robot_code": row["robot_code"],
            "roi_name": row["roi_name"], "occurred_at": str(row["occurred_at"]),
            "severity": payload["severity"], "max_temp": float(payload["max_temp"]),
            "message": payload["message"], "event_status": row["event_status"],
            "acknowledged_at": str(row["acknowledged_at"]) if row["acknowledged_at"] else None,
            "resolved_at": str(row["resolved_at"]) if row["resolved_at"] else None})
    return {"count": len(alerts), "hours": selected_hours, "alerts": alerts}


@app.patch("/api/alerts/{alert_id}")
def update_alert(alert_id: int, data: AlertUpdate):
    if data.event_status not in {"open", "acknowledged", "resolved"}:
        _error("invalid_alert_status")
    with engine.begin() as connection:
        row = connection.execute(text(
            "SELECT event_id FROM events WHERE event_id = :id AND kind = 'alert' FOR UPDATE"
        ), {"id": alert_id}).fetchone()
        if row is None:
            _error("alert_not_found", 404)
        connection.execute(text("""
            UPDATE events SET event_status = :status,
                acknowledged_at = CASE WHEN :status = 'acknowledged' THEN NOW(6)
                    WHEN :status = 'open' THEN NULL ELSE acknowledged_at END,
                resolved_at = CASE WHEN :status = 'resolved' THEN NOW(6)
                    WHEN :status = 'open' THEN NULL ELSE resolved_at END
            WHERE event_id = :id
        """), {"id": alert_id, "status": data.event_status})
    return {"status": "updated", "alert_id": alert_id, "event_status": data.event_status}
