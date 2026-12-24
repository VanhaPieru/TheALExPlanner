"""The ALEX Planner (Athlete Logbook & EXercise planner): engine package.

The app's name lives here and in ``web/i18n/en.json`` only (docs/DECISIONS.md#first-decisions).
"""

APP_NAME = "The ALEX Planner"
APP_SHORT_NAME = "ALEX Planner"
APP_EXPANSION = "Athlete Logbook & EXercise planner"

#: Version of ``workspace.json`` this code reads and writes (docs/schema/workspace.schema.json).
SCHEMA_VERSION = 9

#: Share files exported by WP14.
SHARE_FILE_SUFFIX = ".alex.json"

__version__ = "0.9.0"
