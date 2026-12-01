
"""
Settings for the Restaurant Management System.

Database: Supabase PostgreSQL
Static files: WhiteNoise
Media files: Supabase Storage (S3-compatible)
"""

import os
from pathlib import Path

from dotenv import load_dotenv


# --------------------------------------------------
# BASE CONFIGURATION
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables
load_dotenv(BASE_DIR / ".env")


# --------------------------------------------------
# SECURITY
# --------------------------------------------------

DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() == "true"
SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY",
    "django-insecure-dev-only-change-me"
)

if not DEBUG and SECRET_KEY == "django-insecure-dev-only-change-me":
    raise ValueError("DJANGO_SECRET_KEY must be set in production.")


ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get(
        "DJANGO_ALLOWED_HOSTS",
        "localhost,127.0.0.1,restaurent-2-yfn1.onrender.com"
    ).split(",")
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "https://restaurent-2-yfn1.onrender.com"
    ).split(",")
    if origin.strip()
]


# --------------------------------------------------
# APPLICATIONS
# --------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    "storages",

    "rms",
]


# --------------------------------------------------
# MIDDLEWARE
# --------------------------------------------------

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",

    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# --------------------------------------------------
# URL CONFIGURATION
# --------------------------------------------------

ROOT_URLCONF = "config.urls"

WSGI_APPLICATION = "config.wsgi.application"


# --------------------------------------------------
# TEMPLATES
# --------------------------------------------------

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "rms" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "rms.context_processors.restaurant",
            ],
        },
    },
]


# --------------------------------------------------
# DATABASE - SUPABASE POSTGRESQL
# --------------------------------------------------

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",

        "NAME": os.environ.get("DB_NAME", "postgres"),
        "USER": os.environ.get("DB_USER"),
        "PASSWORD": os.environ.get("DB_PASSWORD"),
        "HOST": os.environ.get("DB_HOST"),
        "PORT": os.environ.get("DB_PORT", "5432"),

        "CONN_MAX_AGE": 60,

        "OPTIONS": {
            "sslmode": "require",
        },
    }
}


# --------------------------------------------------
# DATABASE BACKUP - SQLITE
# --------------------------------------------------

# Original SQLite database configuration
# Keep this commented for future local development.

# DATABASES = {
#     "default": {
#         "ENGINE": "django.db.backends.sqlite3",
#         "NAME": BASE_DIR / "db.sqlite3",
#     }
# }


# --------------------------------------------------
# PASSWORD VALIDATION
# --------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"
    },
]


# --------------------------------------------------
# INTERNATIONALIZATION
# --------------------------------------------------

LANGUAGE_CODE = "en-us"

TIME_ZONE = os.environ.get("TZ", "Asia/Dhaka")

USE_I18N = True

USE_TZ = True


# --------------------------------------------------
# STATIC FILES - WHITENOISE
# --------------------------------------------------

STATIC_URL = "/static/"

STATIC_ROOT = BASE_DIR / "staticfiles"

STATICFILES_DIRS = [
    BASE_DIR / "rms" / "static"
]


# --------------------------------------------------
# MEDIA FILES - SUPABASE STORAGE
# --------------------------------------------------

AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID")

AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY")

AWS_STORAGE_BUCKET_NAME = os.environ.get(
    "AWS_STORAGE_BUCKET_NAME",
    "restaurant-media"
)

AWS_S3_ENDPOINT_URL = os.environ.get(
    "AWS_S3_ENDPOINT_URL"
)

AWS_S3_REGION_NAME = os.environ.get(
    "AWS_S3_REGION_NAME",
    "ap-southeast-2"
)

# Supabase S3-compatible connection
AWS_S3_ADDRESSING_STYLE = "path"

AWS_S3_SIGNATURE_VERSION = "s3v4"

AWS_S3_FILE_OVERWRITE = False

# Supabase does not support S3 object ACL operations.
AWS_DEFAULT_ACL = None

# The bucket is public, so generated image URLs do not need signatures.
AWS_QUERYSTRING_AUTH = False

AWS_S3_URL_PROTOCOL = "https:"

# Public URL domain for existing and newly uploaded images.
SUPABASE_PROJECT_REF = os.environ.get(
    "SUPABASE_PROJECT_REF",
    "puvrwdhfqwkjhlzqvyaz"
)

AWS_S3_CUSTOM_DOMAIN = (
    f"{SUPABASE_PROJECT_REF}.supabase.co/"
    f"storage/v1/object/public/{AWS_STORAGE_BUCKET_NAME}"
)

MEDIA_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/"

# Local media folder retained for reference/backup.
# Default file storage now uses Supabase.
MEDIA_ROOT = BASE_DIR / "media"


# --------------------------------------------------
# DJANGO STORAGE BACKENDS
# --------------------------------------------------

STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
    },

    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}


# --------------------------------------------------
# DEFAULT PRIMARY KEY
# --------------------------------------------------

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------

LOGIN_URL = "/login/"

LOGIN_REDIRECT_URL = "/dashboard/"

LOGOUT_REDIRECT_URL = "/login/"


# --------------------------------------------------
# RESTAURANT BUSINESS CONFIGURATION
# --------------------------------------------------

RESTAURANT_NAME = os.environ.get(
    "RESTAURANT_NAME",
    "Swad Ghar"
)

RESTAURANT_NAME_BN = os.environ.get(
    "RESTAURANT_NAME_BN",
    "স্বাদঘর"
)

VAT_RATE = "0.05"

SERVICE_CHARGE_RATE = "0.10"

CURRENCY = "৳"


# --------------------------------------------------
# GUEST ORDER RATE LIMIT
# --------------------------------------------------

GUEST_ORDER_RATE_LIMIT = 10


# --------------------------------------------------
# KITCHEN / POS POLLING
# --------------------------------------------------

POLL_INTERVAL_MS = 4000


# --------------------------------------------------
# HTTPS / SECURITY CONFIGURATION
# --------------------------------------------------

if os.environ.get("DJANGO_COOKIE_SECURE", "False") == "True":
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True


if os.environ.get("DJANGO_SSL_REDIRECT", "False") == "True":
    SECURE_SSL_REDIRECT = True
    SECURE_PROXY_SSL_HEADER = (
        "HTTP_X_FORWARDED_PROTO",
        "https"
    )


if os.environ.get("DJANGO_HSTS_SECONDS"):
    SECURE_HSTS_SECONDS = int(
        os.environ["DJANGO_HSTS_SECONDS"]
    )

    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True



LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "loggers": {
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}