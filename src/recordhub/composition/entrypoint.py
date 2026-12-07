from __future__ import annotations

import sys

from recordhub.composition.checks import check_configuration
from recordhub.composition.schedules import load_schedule_config
from recordhub.composition.settings import AppSettings, load_env_file
from recordhub.composition.organization import init_organization_database
from recordhub.composition.tls import ensure_ca_bundle
from recordhub.external.api.app import create_app
from recordhub.external.cli.commands import run
from recordhub.external.observability.setup import query_diagnostics, setup_logging


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    # 出站 HTTPS 的 CA 证书包：没配就用 certifi 自带的。
    ensure_ca_bundle()
    settings = AppSettings.from_env()
    schedules = load_schedule_config(settings.schedule_config_path)
    def check() -> tuple[dict[str, object], int]:
        return check_configuration(settings, schedules)

    def build():
        from recordhub.composition.runtime import build_application

        return build_application(settings, schedules)

    return run(
        argv,
        settings=settings,
        check_config=check,
        query_diagnostics=query_diagnostics,
        build_application=build,
        create_app=create_app,
        setup_logging=setup_logging,
        init_database=lambda: init_organization_database(settings),
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
