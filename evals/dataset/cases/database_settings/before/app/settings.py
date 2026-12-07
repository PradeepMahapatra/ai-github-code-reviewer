import os

DEBUG = os.environ.get("DEBUG", "false") == "true"
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
