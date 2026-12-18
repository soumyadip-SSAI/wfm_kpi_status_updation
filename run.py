"""WFM KPI status update: surveys with new CLOSED dlm_status_event rows get their ris_view_data rebuilt and
ris_view_kpi updated. See README.md.

    python run.py                          # newest pull vs the previous one; DB dry run (read only)
    python run.py --dry-run false          # ... and UPDATE ris_view_kpi
    python run.py --no-db                  # detect + rebuild + reports only, no DB connection
    python run.py --latest-date 2026-12-18 --previous-date 2026-12-17    # these two pulls
    python run.py --dry-run false --force  # live again for pulls already pushed

Exit code 0: done (also when nothing changed, or the pulls were already pushed); 1: something failed (a survey, the
DB push or the run itself) - see the log.
"""
import argparse
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--latest-date", type=date.fromisoformat, help="pull to use as the latest (YYYY-MM-DD)")
    p.add_argument("--previous-date", type=date.fromisoformat, help="pull to compare it with (YYYY-MM-DD)")
    p.add_argument("--dry-run", choices=["true", "false"], default="true",
                   help="true (default): the DB is only read; false: ris_view_kpi is updated")
    p.add_argument("--no-db", action="store_true", help="no DB connection: detect, rebuild and write the reports")
    p.add_argument("--force", action="store_true", help="live run even if these two pulls were already pushed")
    return p.parse_args(argv)


def setup_logging(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    for stream in (sys.stdout, sys.stderr):           # a console that cannot show a character must not fail the log
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(path, encoding="utf-8")):
        handler.setFormatter(fmt)
        root.addHandler(handler)
    for noisy in ("botocore", "boto3", "s3transfer", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv=None):
    args = parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wfm_status import config, pipeline
    from wfm_status.storage import join, put_file

    run_time = datetime.now(timezone.utc)
    log_path = Path(config.LOG_DIR) / f"run_{run_time:%Y%m%d_%H%M%S}.log"
    setup_logging(log_path)
    log = logging.getLogger("run")
    dry_run = args.dry_run == "true"
    log.info("WFM KPI status update | settings: %s (%s) | DIC_ROOT %s | SILVER_ROOT %s | OUTPUT_DIR %s | "
             "ALLOW_INSERT %s", config.ENV_FILE, "found" if config.ENV_FILE_FOUND else "not found - defaults",
             config.DIC_ROOT, config.SILVER_ROOT, config.OUTPUT_DIR, config.ALLOW_INSERT)
    code, run_dir = 1, None
    try:
        result = pipeline.run(args.latest_date, args.previous_date, dry_run=dry_run, use_db=not args.no_db,
                              force=args.force, run_time=run_time)
        run_dir = None if result["skipped"] else result["run_dir"]
        code = 1 if result["failed"] else 0
        if result["failed"]:
            log.error("FAILED: %s", "; ".join(result["failed"]))
    except Exception:
        log.exception("Run FAILED")
    finally:
        log.info("Exit code %s | log %s", code, log_path)
        logging.shutdown()
        if run_dir is not None:
            try:
                put_file(log_path, join(run_dir, "run.log"))
                print(f"Log copied to {join(run_dir, 'run.log')}")
            except Exception as e:                      # the run result does not depend on the log copy
                print(f"!! Log not copied to {run_dir}: {e}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
