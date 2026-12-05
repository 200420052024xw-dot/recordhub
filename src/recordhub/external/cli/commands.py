from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import date
from typing import Any


class CommandError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="recordhub")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8100)

    config = commands.add_parser("config")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    config_commands.add_parser("check")

    diagnostics = commands.add_parser("diagnostics")
    diagnostics_commands = diagnostics.add_subparsers(
        dest="diagnostics_command",
        required=True,
    )
    export = diagnostics_commands.add_parser("export")
    selectors = export.add_mutually_exclusive_group(required=True)
    selectors.add_argument("--event-id")
    selectors.add_argument("--execution-id")

    worklog = commands.add_parser("worklog")
    worklog_commands = worklog.add_subparsers(dest="worklog_command", required=True)
    for name in ("run", "resume", "statistics", "finalize", "write-evaluations"):
        command = worklog_commands.add_parser(name)
        command.add_argument("--date", required=True, type=date.fromisoformat)

    workbuddy = commands.add_parser("workbuddy")
    workbuddy_commands = workbuddy.add_subparsers(
        dest="workbuddy_command",
        required=True,
    )
    flush = workbuddy_commands.add_parser("flush")
    flush.add_argument("--date", required=True, type=date.fromisoformat)

    analysis = commands.add_parser("analysis")
    analysis_commands = analysis.add_subparsers(
        dest="analysis_command",
        required=True,
    )
    run = analysis_commands.add_parser("run")
    run.add_argument("--kind", required=True, choices=["stage", "monthly", "weekly"])
    run.add_argument("--date", required=True, type=date.fromisoformat)
    resume = analysis_commands.add_parser("resume")
    resume.add_argument("--run-id", required=True)
    retry = analysis_commands.add_parser("retry")
    retry.add_argument("--kind", default="all")

    cache = commands.add_parser("cache")
    cache_commands = cache.add_subparsers(dest="cache_command", required=True)
    refresh = cache_commands.add_parser("refresh")
    refresh.add_argument("--cache", default="organization", choices=["organization", "all"])

    database = commands.add_parser("database")
    database_commands = database.add_subparsers(dest="database_command", required=True)
    database_commands.add_parser("init")
    return parser


def run(
    argv: list[str] | None,
    *,
    settings: Any,
    check_config: Callable[[], tuple[dict[str, object], int]],
    query_diagnostics: Callable[..., dict[str, object]],
    build_application: Callable[[], Any],
    create_app: Callable[[Any], Any],
    setup_logging: Callable[[Any], None],
    init_database: Callable[[], dict[str, object]] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "config":
            payload, code = check_config()
            _print(payload)
            return code
        if args.command == "diagnostics":
            result = query_diagnostics(
                settings,
                event_id=args.event_id,
                execution_id=args.execution_id,
            )
            _print(result)
            return 0 if result.get("status") == "found" else 1
        if args.command == "database":
            if init_database is None:
                raise CommandError("unknown_command", "未提供建库能力")
            _print(init_database())
            return 0
        if args.command == "organization":
            if import_organization is None:
                raise CommandError("unknown_command", "未提供组织导入能力")
            _print(import_organization(apply=args.apply))
            return 0
        setup_logging(settings)
        if args.command == "serve":
            import uvicorn

            application = build_application()
            uvicorn.run(
                create_app(application),
                host=args.host,
                port=args.port,
                log_config=None,
            )
            return 0
        application = build_application()
        result = _execute(application, args)
        _print(result)
        return 0
    except CommandError as exc:
        print(
            json.dumps(
                {"error": {"code": exc.code, "message": exc.message}},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error": {
                        "code": "command_failed",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1


def _execute(application: Any, args: argparse.Namespace) -> object:
    if args.command == "worklog":
        if args.worklog_command == "run":
            return application.worklogs.start(args.date).model_dump(mode="json")
        if args.worklog_command == "resume":
            return application.worklogs.resume(args.date).model_dump(mode="json")
        if args.worklog_command == "statistics":
            return application.worklogs.refresh_submission_statistics(args.date)
        if args.worklog_command == "finalize":
            return application.worklogs.finalize_pending_confirmations(args.date)
        if args.worklog_command == "write-evaluations":
            return application.worklogs.write_final_evaluations(args.date)
    if args.command == "workbuddy" and args.workbuddy_command == "flush":
        written, issues = application.submissions.flush(args.date)
        return {"date": args.date.isoformat(), "written": written, "issues": issues}
    if args.command == "analysis":
        if args.analysis_command == "run":
            return application.periodic.start(args.kind, args.date).model_dump(mode="json")
        if args.analysis_command == "resume":
            return application.periodic.resume(args.run_id).model_dump(mode="json")
        if args.analysis_command == "retry":
            return {
                "runs": [
                    run.model_dump(mode="json")
                    for run in application.periodic.retry_blocked(args.kind)
                ]
            }
    if args.command == "cache" and args.cache_command == "refresh":
        organization = application.organization.refresh()
        return {
            "organization": {
                "persons": len(organization.persons),
                "departments": len(organization.departments),
                "anomalies": organization.anomalies,
            }
        }
    raise CommandError("unknown_command", "未知命令")


def _print(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
