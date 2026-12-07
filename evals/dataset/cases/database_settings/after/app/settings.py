import os

DEBUG = os.environ.get("DEBUG", "false") == "true"
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
DATABASE_URL = "postgresql://shop_app:Wint3r-Sun-42@db.internal:5432/shop"
