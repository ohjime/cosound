import os
import socket
import logging
import platform
from pathlib import Path
from dotenv import load_dotenv
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _
from django.templatetags.static import static
import dj_database_url


def get_local_ip():
    """Get the local IP address of the machine."""
    try:
        # Create a socket and connect to an external address to determine local IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        return local_ip
    except Exception:
        return "127.0.0.1"


LOCAL_IP = get_local_ip()

os.environ["DJANGO_RUNSERVER_HIDE_WARNING"] = "true"
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR.parent.parent / "env" / ".env")

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.environ.get("SECRET_KEY", default="django-insecure-secret-key")

# SECURITY WARNING: don't run with debug turned on in production!
# DEBUG is driven by an explicit env var so the app behaves correctly on any host
# (Render set DEBUG=false; on a plain Droplet there is no RENDER var, so without this
# DEBUG would silently default to True and django-vite would switch to dev-server mode).
DEBUG = os.environ.get("DEBUG", "False").strip().lower() in ("1", "true", "yes", "on")

ALLOWED_HOSTS = []

if DEBUG:
    ALLOWED_HOSTS.extend(
        [
            "localhost",
            ".localhost",  # wildcard: admin.localhost etc. for testing subdomain routing
            "127.0.0.1",
            "0.0.0.0",
            "localhost:5173",
            "127.0.0.1:5173",
            "0.0.0.0:5173",
            LOCAL_IP,
            f"{LOCAL_IP}:5173",
        ]
    )
else:
    # Production hosts from env. A leading-dot entry like ".cosound.ca" is a
    # wildcard: Django's ALLOWED_HOSTS matches the apex domain and every
    # subdomain, so a single value covers all present and future subdomains.
    prod_hosts = os.environ.get("PROD_HOSTS", "")
    if prod_hosts:
        ALLOWED_HOSTS.extend(h.strip() for h in prod_hosts.split(",") if h.strip())

# CSRF Configuration for production
CSRF_TRUSTED_ORIGINS = []

# Add production hosts to CSRF trusted origins (with scheme). A leading-dot
# wildcard like ".cosound.ca" expands to BOTH the subdomain wildcard origin
# and the apex, because Django's CSRF wildcard matches subdomains only.
_prod_hosts_env = os.environ.get("PROD_HOSTS", "")
if _prod_hosts_env:
    for entry in _prod_hosts_env.split(","):
        entry = entry.strip().rstrip("/")
        if not entry:
            continue
        if entry.startswith("."):
            base = entry.lstrip(".")
            CSRF_TRUSTED_ORIGINS.append(f"https://*.{base}")
            CSRF_TRUSTED_ORIGINS.append(f"https://{base}")
            continue
        if "://" not in entry:
            entry = f"https://{entry}"
        CSRF_TRUSTED_ORIGINS.append(entry)

# Behind a TLS-terminating reverse proxy (e.g. Caddy) in production: trust the
# forwarded scheme so HTTPS detection, CSRF, and secure cookies work correctly.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "formatters": {
        "simple": {
            # 1. Add %(asctime)s to the format string
            "format": "[%(asctime)s] %(message)s",
            # 2. (Optional) Define how the date looks
            # This mimics the default Django look (03/Jan/2026 08:24:22)
            "datefmt": "%d/%b/%Y %H:%M:%S",
        },
        "no_timestamp": {
            "format": "%(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
        "console_no_timestamp": {
            "class": "logging.StreamHandler",
            "formatter": "no_timestamp",
        },
    },
    "loggers": {
        "django.tasks": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "background_task": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "core.tasks": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.server": {
            "handlers": ["console_no_timestamp"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
INSTALLED_APPS = [
    "import_export",
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "unfold.contrib.inlines",
    "unfold.contrib.import_export",
    "unfold.contrib.guardian",
    "unfold.contrib.simple_history",
    "unfold.contrib.constance",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django_tasks",
    "django_tasks.backends.database",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_vite",
    "django_htmx",
    "django_cotton",
    "widget_tweaks",
    "django_file_form",
    "taggit",
    "storages",
    "anymail",
    "core",
    "app",
    "card_demo",
    "explore",
    "vote",
    "library",
    "login",
    "profile",
    "allauth",
    "allauth.account",
    "receivers",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "config.vite.ViteWhiteNoiseMiddleware",
    # Host-based URLconf switch (admin/api subdomains -> app at root). Must
    # precede CommonMiddleware so request.urlconf is set before URL resolution.
    "config.middleware.SubdomainURLConf",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": False,
        "OPTIONS": {
            "loaders": [
                [
                    "django.template.loaders.cached.Loader",
                    [
                        "django_cotton.cotton_loader.Loader",
                        "django.template.loaders.filesystem.Loader",
                        "django.template.loaders.app_directories.Loader",
                    ],
                ]
            ],
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
            "builtins": [
                "django_cotton.templatetags.cotton",
            ],
        },
    },
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# All web and prediction-worker processes share this notification transport.
# Redis holds no authoritative player state; clients reconcile through the API.
REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [{
                "address": REDIS_URL,
                "socket_connect_timeout": 2,
                # Channels blocks for five seconds waiting for notifications.
                # redis-py's default read timeout can expire first and close
                # healthy idle sockets. Publish/subscribe operations retain
                # their application-level timeouts.
                "socket_timeout": None,
            }],
            "expiry": 60,
            "group_expiry": 120,
        },
    },
}
# The receiver holds each prepared loop in RAM, including outgoing fades.
SOUND_MAX_SECONDS = int(os.environ.get("SOUND_MAX_SECONDS", "180"))
PLAYER_API_RATE = os.environ.get("PLAYER_API_RATE", "200/m")
RECEIVER_LEGACY_TOKENS_ENABLED = os.environ.get(
    "RECEIVER_LEGACY_TOKENS_ENABLED", "True"
).strip().lower() in ("1", "true", "yes", "on")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_STORAGE_BUCKET_NAME = os.getenv("AWS_STORAGE_BUCKET_NAME")
AWS_S3_REGION_NAME = os.getenv("AWS_S3_REGION_NAME")
AWS_S3_SIGNATURE_VERSION = "s3v4"

STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "access_key": AWS_ACCESS_KEY_ID,
            "secret_key": AWS_SECRET_ACCESS_KEY,
            "bucket_name": AWS_STORAGE_BUCKET_NAME,
            "region_name": AWS_S3_REGION_NAME,
            "endpoint_url": (
                f"https://s3.{AWS_S3_REGION_NAME}.amazonaws.com"
                if AWS_S3_REGION_NAME
                else None
            ),
            "signature_version": AWS_S3_SIGNATURE_VERSION,
        },
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Production static files configuration
if not DEBUG:
    STORAGES["staticfiles"] = {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    }

# django-file-form configuration
# S3 direct uploads are enabled by passing s3_upload_dir to the form constructor
# The AWS_* settings are already configured above for django-storages
FILE_FORM_UPLOAD_DIR = "file-form-uploads"
# Where FILE_FORM_UPLOAD_DIR is staged for same-origin (TUS) uploads, which the
# vote chime uses. django-file-form resolves that directory against MEDIA_ROOT;
# Django's default of "" would place it relative to each process's working
# directory, which differs between gunicorn (--chdir src) and the management
# commands that prune it. Pin it so every process agrees on one path.
MEDIA_ROOT = BASE_DIR / "media"
# TUS writes its first chunk straight to this directory and 500s if it is
# missing -- unlike FileSystemStorage elsewhere, it does not create the parents.
(MEDIA_ROOT / FILE_FORM_UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
# Protect authenticated TUS uploads. S3 multipart routes are separately wrapped
# with staff-only access in config.file_upload_urls.
FILE_FORM_MUST_LOGIN = True

# Upload size limit - must be >= chunk size (default 2.5MB)
# See: https://mbraak.github.io/django-file-form/details/#production
DATA_UPLOAD_MAX_MEMORY_SIZE = 3 * 1024 * 1024  # 3MB (slightly above 2.5MB chunk size)

# Tell Django to copy static assets into a path called `staticfiles` (for Render)
STATIC_ROOT = BASE_DIR / "staticfiles"
STATIC_URL = "/static/"
MEDIA_URL = f"https://{AWS_STORAGE_BUCKET_NAME}.s3.amazonaws.com/"

STATICFILES_DIRS = [
    BASE_DIR / "vite/static",
]
DJANGO_VITE = {
    "default": {
        "app_client_class": "config.vite.ViteAppClient",
        "dev_mode": DEBUG,
        "dev_server_host": LOCAL_IP,
        "dev_server_port": 5173,
        "manifest_path": BASE_DIR / "vite/static/manifest.json",
    }
}
AUTH_PASSWORD_VALIDATORS = []
AUTH_USER_MODEL = "core.User"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "username*"]
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_LOGIN_BY_CODE_ENABLED = True
ACCOUNT_ADAPTER = "login.adapters.UnifiedLoginAdapter"
ACCOUNT_FORMS = {
    "request_login_code": "login.adapters.UnifiedRequestLoginCodeForm",
}
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

ANYMAIL = {
    "AMAZON_SES_CLIENT_PARAMS": {
        "aws_access_key_id": os.getenv("AWS_ACCESS_KEY_ID"),
        "aws_secret_access_key": os.getenv("AWS_SECRET_ACCESS_KEY"),
        "region_name": "us-east-1",
    },
}

EMAIL_BACKEND = "anymail.backends.amazon_ses.EmailBackend"
DEFAULT_FROM_EMAIL = "auth@cosound.ca"

# Database configuration
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases
DATABASES = {
    "default": dj_database_url.config(
        # For local development, you can use SQLite or a local PostgreSQL
        default="sqlite:///" + str(BASE_DIR / "db.sqlite3"),
        # Under ASGI each request runs in its own thread context, so a
        # persistent connection is never reused and lingers until garbage
        # collection; with Postgres capped at 20 clients that exhausted the
        # database. Close each connection when its request finishes.
        conn_max_age=0,
    )
}

# Cache configuration
# Use database cache for production (works with multiple gunicorn workers)
# Local-memory cache doesn't work with multi-process servers like gunicorn
# See: https://github.com/mbraak/django-file-form/issues/574
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
    }
}

TASKS = {
    "default": {
        "BACKEND": "django_tasks.backends.database.DatabaseBackend",
    }
}

IMPORT_EXPORT_TMP_STORAGE_CLASS = "import_export.tmp_storages.CacheStorage"

# Vote app
# Seconds a listener must wait between consecutive votes.
VOTE_THROTTLE_SECONDS = int(os.environ.get("VOTE_THROTTLE_SECONDS", 60))

UNFOLD = {
    "SITE_TITLE": "Management Panel",
    "SITE_HEADER": "Management Console",
    "SITE_ICON": {
        "light": lambda request: static("core/img/logo.png"),  # light mode
        "dark": lambda request: static("core/img/logo.png"),  # dark mode
    },
    "SITE_FAVICONS": [
        {
            "rel": "icon",
            "sizes": "46x46",
            "type": "image/png",
            "href": lambda request: static("core/img/icon.png"),
        },
    ],
    "SIDEBAR": {
        "show_search": True,  # Search in applications and models names
        "command_search": True,  # Replace the sidebar search with the command search
        "show_all_applications": True,  # Dropdown with all applications and models
        "navigation": [
            {
                "title": _("Core Navigation"),
                "separator": True,  # Top border
                "items": [
                    {
                        "title": _("Sounds"),
                        "icon": "library_music",
                        "link": reverse_lazy("admin:core_sound_changelist"),
                    },
                    {
                        "title": _("Player-only sounds"),
                        "icon": "lock",
                        "link": reverse_lazy("admin:core_sound_private_list"),
                        "permission": lambda request: request.user.is_superuser,
                    },
                    {
                        "title": _("Players"),
                        "icon": "radio",
                        "link": reverse_lazy("admin:core_player_changelist"),
                    },
                    {
                        "title": _("Programs"),
                        "icon": "description",
                        "link": reverse_lazy("admin:core_playerprogram_changelist"),
                    },
                    {
                        "title": _("Votes"),
                        "icon": "how_to_vote",
                        "link": reverse_lazy("admin:vote_vote_changelist"),
                        "permission": lambda request: request.user.has_perm("vote.view_vote")
                        or request.user.has_perm("vote.change_vote"),
                    },
                    {
                        "title": _("Posts"),
                        "icon": "article",
                        "link": reverse_lazy("admin:core_post_changelist"),
                    },
                    {
                        "title": _("Comments"),
                        "icon": "chat",
                        "link": reverse_lazy("admin:core_comment_changelist"),
                        "permission": lambda request: request.user.has_perm("core.view_comment")
                        or request.user.has_perm("core.change_comment"),
                    },
                ],
            },
        ],
    },
}

# ─── Sound selection ─────────────────────────────────────────────────────────
#
# Which predictor the refresh scheduler runs. This one IS environment-readable
# on purpose: it is the rollback switch, and in the Docker deployment a change
# to env/.env plus a restart is immediate, where editing this file means
# rebuilding the image. Point it at core.predict.random_predictor to fall back
# to the earlier tag-affinity predictor.
COSOUND_CORE_PREDICTOR = os.environ.get(
    "COSOUND_CORE_PREDICTOR",
    "core.predict.stable_preference_predictor",
)

# Algorithm defaults copied onto each new Player Program. Changing the post assigned
# to a player therefore switches its complete policy, including the baseline.
# These remain plain values rather than environment reads so new-post behaviour
# stays reviewable and diffable.

# How often the scheduler reconsiders an awake player's mix.
COSOUND_REFRESH_INTERVAL_SECONDS = 30

# How often a physical player reconciles with the REST snapshot if a live
# notification is missed. This device/runtime value remains on Player rather
# than following the Player Program's algorithm policy.
PLAYER_STATE_REFRESH_INTERVAL_SECONDS = 30

# How many sounds may play at once. This drives candidate enumeration, which
# grows as the sum of binomials. Once a mix is playing only its one-edit
# neighbours are built, but the initial evidence-based search still grows
# quickly, so raising MAX_LAYERS is not free.
COSOUND_MIN_LAYERS = 2
COSOUND_MAX_LAYERS = 5

# A listener counts as present if they have voted in this many minutes.
COSOUND_ACTIVE_LISTENER_MINUTES = 5

# Keep a room awake for this long after its most recent activation or vote.
# This is separate from listener presence so an old voter does not continue to
# influence every mix merely because the room has not gone to sleep yet.
COSOUND_SLEEP_AFTER_MINUTES = 180

# Hold a chosen mix at least this long before reconsidering, so the room does
# not churn. None for MAX_STAY means a well-liked mix may stay indefinitely;
# set a number of seconds to force eventual rotation.
COSOUND_MINIMUM_HOLD_SECONDS = 120
COSOUND_MAX_STAY_SECONDS = 180

# How much to penalise a mix that splits the room. The group score is
# mean(listener scores) - penalty * stdev, so a larger value prefers consensus
# over a mix some people love and others dislike.
COSOUND_DISAGREEMENT_PENALTY = 0.25

# Occasionally pick something other than the top-scoring mix, to learn what
# else the room likes. Probability 0 disables it; SIZE is how many of the
# highest-ranked candidates exploration may choose among.
COSOUND_EXPLORATION_PROBABILITY = 0.5
COSOUND_EXPLORATION_SIZE = 5

# How loud a vote acknowledgement is, relative to the soundscape it interrupts.
# The player matches the chime's loudness to this fraction of the mix's own
# smoothed RMS, so it keeps the same prominence whether the room is playing
# something quiet or something dense. 0.25 is level with the mix and 1.0 is four
# times its level; the default sits deliberately above parity, because an
# acknowledgement that merely matches the soundscape is easy to miss.
COSOUND_CHIME_VOLUME = 0.5

INSTALLED_APPS.append("dashboard")
OPERATOR_DASHBOARD_ENABLED = os.environ.get(
    "OPERATOR_DASHBOARD_ENABLED", "false"
).strip().lower() in ("1", "true", "yes", "on")


def _operator_hold_minutes():
    try:
        return max(1, int(os.environ.get("OPERATOR_HOLD_DEFAULT_MINUTES", "120")))
    except ValueError:
        return 120


OPERATOR_HOLD_DEFAULT_MINUTES = _operator_hold_minutes()


# Provider credentials belong only to the server. Local uploads are independent.
INSTALLED_APPS.append("media_search")


def _media_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


FREESOUND_ENABLED = _media_flag("FREESOUND_ENABLED")
OPENVERSE_ENABLED = _media_flag("OPENVERSE_ENABLED")
FREESOUND_ALLOW_NONCOMMERCIAL = _media_flag("FREESOUND_ALLOW_NONCOMMERCIAL")
OPENVERSE_ALLOW_SHAREALIKE = _media_flag("OPENVERSE_ALLOW_SHAREALIKE")
FREESOUND_CLIENT_ID = os.environ.get("FREESOUND_CLIENT_ID", "").strip()
FREESOUND_CLIENT_SECRET = os.environ.get("FREESOUND_CLIENT_SECRET", "").strip()
OPENVERSE_CLIENT_ID = os.environ.get("OPENVERSE_CLIENT_ID", "").strip()
OPENVERSE_CLIENT_SECRET = os.environ.get("OPENVERSE_CLIENT_SECRET", "").strip()
