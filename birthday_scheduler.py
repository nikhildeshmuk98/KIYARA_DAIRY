"""KIYARA Dairy birthday scheduler.

Runs once daily at 09:00 Asia/Kolkata.
Default mode is READ-ONLY preview. Actual birthday offer emails are blocked unless
BIRTHDAY_AUTOMATION_ENABLED=1 is explicitly configured by the owner.
"""
import logging
import os
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app import app

IST = ZoneInfo("Asia/Kolkata")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def run_birthday_job():
    """Invoke the Flask birthday command without starting another web server."""
    send_enabled = os.getenv("BIRTHDAY_AUTOMATION_ENABLED", "0").strip() == "1"
    args = ["birthday-process"]
    if send_enabled:
        args.append("--send")
        logging.warning("Birthday automation send mode is enabled by environment configuration.")
    else:
        logging.info("Birthday scheduler running in safe read-only mode.")

    runner = app.test_cli_runner()
    result = runner.invoke(args=args)
    if result.output:
        print(result.output, flush=True)
    if result.exception:
        logging.error("Birthday job failed: %s", result.exception, exc_info=result.exception)
        raise result.exception
    if result.exit_code != 0:
        raise RuntimeError(f"Birthday command exited with code {result.exit_code}")
    logging.info("Birthday scheduled job completed.")


def main():
    scheduler = BlockingScheduler(timezone=IST)
    scheduler.add_job(
        run_birthday_job,
        trigger=CronTrigger(hour=9, minute=0, timezone=IST),
        id="kiyara_birthday_daily",
        name="KIYARA Dairy Birthday Daily Automation",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    logging.info("KIYARA birthday scheduler ready; next run is daily at 09:00 IST.")
    logging.info("BIRTHDAY_AUTOMATION_ENABLED=%s", os.getenv("BIRTHDAY_AUTOMATION_ENABLED", "0"))
    scheduler.start()


if __name__ == "__main__":
    main()
