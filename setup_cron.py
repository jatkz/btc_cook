#!/usr/bin/env python3
"""
Setup cron job for BTC candle monitoring.
"""

import os
import subprocess
import logging
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


class CronManager:
    """Manage cron jobs for BTC monitoring."""

    def __init__(self):
        self.script_path = os.path.abspath("candle_fetcher.py")
        self.project_dir = os.path.dirname(self.script_path)
        self.python_path = self._get_python_path()
        self.log_file = os.path.join(self.project_dir, "cron.log")

    def _get_python_path(self) -> str:
        """Get the path to the current Python executable."""
        import sys

        return sys.executable

    def _get_cron_command(self, interval: str = "*/5") -> str:
        """
        Generate cron command for running the candle fetcher.

        Args:
            interval: Cron interval (default: every 5 minutes)

        Returns:
            Complete cron command line
        """
        # Change to project directory and run script
        command = (
            f"cd {self.project_dir} && "
            f"{self.python_path} {self.script_path} "
            f">> {self.log_file} 2>&1"
        )
        return command

    def add_cron_job(self, interval: str = "*/5") -> bool:
        """
        Add a cron job to run the candle fetcher.

        Args:
            interval: Cron interval expression (default: every 5 minutes)
                     Examples:
                     - "*/1" = every minute
                     - "*/5" = every 5 minutes
                     - "0 * * * *" = every hour
                     - "0 */4 * * *" = every 4 hours

        Returns:
            True if successful, False otherwise
        """
        try:
            # Get current crontab
            crontab_list = subprocess.run(
                ["crontab", "-l"],
                capture_output=True,
                text=True,
            )

            existing_crontab = crontab_list.stdout
            returncode = crontab_list.returncode

            # Handle case where no crontab exists (returns error code 1)
            if returncode != 0 and "no crontab" not in crontab_list.stderr.lower():
                logger.error(f"Error reading crontab: {crontab_list.stderr}")
                return False

            existing_crontab = existing_crontab if returncode == 0 else ""

            # Build the new cron expression
            cron_expr = f"{interval} * * * *" if len(interval.split()) == 1 else interval
            cron_command = self._get_cron_command(interval)

            # Check if job already exists
            if self.script_path in existing_crontab:
                logger.warning(
                    "Cron job for this script already exists. "
                    "Please remove it manually if you want to change the interval."
                )
                return False

            # Add new job
            new_crontab = existing_crontab
            if new_crontab and not new_crontab.endswith("\n"):
                new_crontab += "\n"

            new_crontab += f"# BTC Candle Monitor\n"
            new_crontab += f"{cron_expr} {cron_command}\n"

            # Write new crontab
            process = subprocess.Popen(
                ["crontab", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            stdout, stderr = process.communicate(input=new_crontab)

            if process.returncode != 0:
                logger.error(f"Error writing crontab: {stderr}")
                return False

            logger.info(f"✓ Cron job added successfully!")
            logger.info(f"  Interval: {cron_expr}")
            logger.info(f"  Script: {self.script_path}")
            logger.info(f"  Logs: {self.log_file}")
            return True

        except FileNotFoundError:
            logger.error("crontab command not found. This script requires crontab to be installed.")
            return False
        except Exception as e:
            logger.error(f"Unexpected error: {e}")
            return False

    def remove_cron_job(self) -> bool:
        """Remove the cron job for BTC candle monitoring."""
        try:
            crontab_list = subprocess.run(
                ["crontab", "-l"],
                capture_output=True,
                text=True,
            )

            if crontab_list.returncode != 0:
                logger.warning("No crontab found")
                return False

            existing_crontab = crontab_list.stdout
            script_name = os.path.basename(self.script_path)

            # Filter out lines related to this script
            lines = existing_crontab.split("\n")
            new_lines = []
            removed = False

            for i, line in enumerate(lines):
                if script_name in line or (i > 0 and "BTC Candle Monitor" in lines[i - 1]):
                    removed = True
                    logger.info(f"Removing: {line}")
                else:
                    new_lines.append(line)

            if not removed:
                logger.warning("Cron job not found")
                return False

            new_crontab = "\n".join(new_lines)

            # Write updated crontab
            process = subprocess.Popen(
                ["crontab", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            stdout, stderr = process.communicate(input=new_crontab)

            if process.returncode != 0:
                logger.error(f"Error writing crontab: {stderr}")
                return False

            logger.info("✓ Cron job removed successfully!")
            return True

        except Exception as e:
            logger.error(f"Unexpected error: {e}")
            return False

    def list_cron_jobs(self) -> bool:
        """List all cron jobs including the BTC monitor."""
        try:
            crontab_list = subprocess.run(
                ["crontab", "-l"],
                capture_output=True,
                text=True,
            )

            if crontab_list.returncode != 0:
                logger.info("No crontab found")
                return False

            logger.info("Current crontab entries:")
            logger.info(crontab_list.stdout)
            return True

        except Exception as e:
            logger.error(f"Error: {e}")
            return False


def main():
    """Main function for command-line usage."""
    import sys

    manager = CronManager()

    if len(sys.argv) < 2:
        print("Usage: python setup_cron.py [add|remove|list] [interval]")
        print()
        print("Commands:")
        print("  add [interval]  - Add cron job (default interval: */5 = every 5 minutes)")
        print("  remove          - Remove cron job")
        print("  list            - List cron jobs")
        print()
        print("Interval examples:")
        print("  */1             - Every minute")
        print("  */5             - Every 5 minutes")
        print("  */15            - Every 15 minutes")
        print("  0 * * * *       - Every hour (at minute 0)")
        print("  0 */4 * * *     - Every 4 hours")
        sys.exit(1)

    command = sys.argv[1].lower()

    if command == "add":
        interval = sys.argv[2] if len(sys.argv) > 2 else "*/5"
        success = manager.add_cron_job(interval)
        sys.exit(0 if success else 1)

    elif command == "remove":
        success = manager.remove_cron_job()
        sys.exit(0 if success else 1)

    elif command == "list":
        success = manager.list_cron_jobs()
        sys.exit(0 if success else 1)

    else:
        print(f"Unknown command: {command}")
        sys.exit(1)


if __name__ == "__main__":
    main()
