import logging

from bridge_core.console_ribbon import (
    AccessCompactFilter,
    AccessRibbonFilter,
    AccessRibbonFormatter,
    RuntimeLogFormatter,
    build_uvicorn_log_config,
    print_section_banner,
)


def _access_record(status_code: int) -> logging.LogRecord:
    return logging.makeLogRecord(
        {
            "name": "uvicorn.access",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": '%s - "%s %s HTTP/%s" %s',
            "args": ("127.0.0.1", "GET", "/health", "1.1", status_code),
        }
    )


def test_access_ribbon_is_inserted_at_configured_interval():
    ribbon_filter = AccessRibbonFilter(every=2)
    first = _access_record(200)
    second = _access_record(200)

    ribbon_filter.filter(first)
    ribbon_filter.filter(second)

    assert "SEE2 · LIVE LOG STREAM" not in first.getMessage()
    assert not hasattr(first, "_see2_ribbon")
    assert second._see2_ribbon is True

    rendered = AccessRibbonFormatter(fmt="%(message)s", use_colors=False).format(second)
    assert "SEE2  ·  ACCESS STREAM" in rendered
    assert "GET" in rendered
    assert "/health" in rendered
    assert "200 OK" in rendered


def test_access_ribbon_ignores_non_success_records():
    ribbon_filter = AccessRibbonFilter(every=1)
    record = _access_record(500)

    ribbon_filter.filter(record)

    assert "SEE2 · LIVE LOG STREAM" not in record.getMessage()


def test_access_compact_filter_keeps_first_and_emits_periodic_summary():
    compact_filter = AccessCompactFilter(every=3, paths=("/health",))
    first = _access_record(200)
    second = _access_record(200)
    third = _access_record(200)

    assert compact_filter.filter(first) is True
    assert compact_filter.filter(second) is False
    assert compact_filter.filter(third) is True
    assert third._see2_compact_count == 3

    rendered = AccessRibbonFormatter(use_colors=False).format(third)
    assert "200 OK x3" in rendered or "200 OK ×3" in rendered


def test_access_compact_filter_leaves_non_heartbeat_requests_visible():
    compact_filter = AccessCompactFilter(every=2, paths=("/health",))
    record = _access_record(200)
    record.args = ("127.0.0.1", "GET", "/v1/swarm/ping", "1.1", 200)

    assert compact_filter.filter(record) is True
    assert compact_filter.filter(record) is True


def test_access_compact_filter_coalesces_pending_task_polls_across_tab_queries():
    compact_filter = AccessCompactFilter(every=2, paths=("/v1/swarm/pending_tasks",))
    first = _access_record(200)
    second = _access_record(200)
    first.args = (
        "127.0.0.1",
        "GET",
        "/v1/swarm/pending_tasks?tab_id=910001",
        "1.1",
        200,
    )
    second.args = (
        "127.0.0.1",
        "GET",
        "/v1/swarm/pending_tasks?tab_id=910002",
        "1.1",
        200,
    )

    assert compact_filter.filter(first) is True
    assert compact_filter.filter(second) is True
    assert second._see2_compact_count == 2


def test_uvicorn_config_attaches_ribbon_only_to_access_handler():
    config = build_uvicorn_log_config()

    assert config["handlers"]["access"]["filters"] == [
        "see2_access_compact",
        "see2_access_ribbon",
    ]
    assert "filters" not in config["handlers"]["default"]
    assert config["formatters"]["access"]["()"] == "bridge_core.console_ribbon.AccessRibbonFormatter"
    assert config["filters"]["see2_access_compact"]["every"] == "8"
    assert "/v1/swarm/pending_tasks" in config["filters"]["see2_access_compact"]["paths"]


def test_section_banner_has_one_compact_lifecycle_block(capsys):
    print_section_banner("Starting Swarm Engine")

    output = capsys.readouterr().out
    assert output.count("Starting Swarm Engine") == 1
    assert output.endswith("\n\n")


def test_access_formatter_redacts_query_credentials():
    record = logging.makeLogRecord(
        {
            "name": "uvicorn.access",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": '%s - "%s %s HTTP/%s" %s',
            "args": (
                "127.0.0.1:1234",
                "GET",
                "/v1/events?token=super-secret&keep=1",
                "1.1",
                200,
            ),
        }
    )

    rendered = AccessRibbonFormatter(use_colors=False).format(record)

    assert "super-secret" not in rendered
    assert "token=%2A%2A%2A" in rendered
    assert "keep=1" in rendered


def test_runtime_formatter_removes_repeated_info_prefix():
    record = logging.makeLogRecord(
        {
            "name": "app",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": "[OK] Application startup complete.",
            "args": (),
        }
    )

    rendered = RuntimeLogFormatter(use_colors=False).format(record)

    assert "INFO:" not in rendered
    assert "CORE" in rendered
    assert "Application startup complete" in rendered
