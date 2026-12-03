-- New empty database only. Operating settings remain on the monitoring PC.
CREATE TABLE captures (
    capture_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    camera_code VARCHAR(191) NOT NULL,
    robot_code VARCHAR(191) NOT NULL,
    capture_key VARCHAR(191) NULL,
    captured_at DATETIME(6) NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (capture_id),
    UNIQUE KEY uq_capture_camera_key (camera_code, capture_key),
    KEY ix_captures_captured_at (captured_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE measurements (
    measurement_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    capture_id BIGINT UNSIGNED NOT NULL,
    roi_name VARCHAR(191) NOT NULL,
    measured_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    min_temp DOUBLE NULL,
    max_temp DOUBLE NOT NULL,
    mean_temp DOUBLE NOT NULL,
    percentile_95_temp DOUBLE NOT NULL,
    ambient_temp DOUBLE NULL,
    delta_temp DOUBLE NULL,
    over_temp_pixels INT NOT NULL,
    max_hotspot_size INT NOT NULL,
    status VARCHAR(24) NOT NULL,
    trend_max_temp DOUBLE NULL,
    payload LONGTEXT NOT NULL CHECK (JSON_VALID(payload)),
    PRIMARY KEY (measurement_id),
    UNIQUE KEY uq_measurement_capture_roi (capture_id, roi_name),
    KEY ix_measurements_measured_at (measured_at),
    CONSTRAINT fk_measurements_capture FOREIGN KEY (capture_id) REFERENCES captures (capture_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE events (
    event_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    kind VARCHAR(24) NOT NULL,
    measurement_id BIGINT UNSIGNED NULL,
    parent_event_id BIGINT UNSIGNED NULL,
    occurred_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    event_status VARCHAR(24) NULL,
    acknowledged_at DATETIME(6) NULL,
    resolved_at DATETIME(6) NULL,
    payload LONGTEXT NOT NULL CHECK (JSON_VALID(payload)),
    PRIMARY KEY (event_id),
    KEY ix_events_kind_time (kind, occurred_at),
    KEY ix_events_parent (parent_event_id),
    CONSTRAINT fk_events_measurement FOREIGN KEY (measurement_id) REFERENCES measurements (measurement_id),
    CONSTRAINT fk_events_parent FOREIGN KEY (parent_event_id) REFERENCES events (event_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
