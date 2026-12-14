"""Queue tasks, one module each. Importing this package registers them all with jobqueue (tick.py and the task CLIs
do). Adding a task = a module here, one line below, its rules in config.TASKS."""
from tasks import analyse, fetch_page  # noqa: F401  (each registers itself)
