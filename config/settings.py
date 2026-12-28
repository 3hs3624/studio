import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get('DEBUG', '0') == '1'
SECRET_KEY = os.environ.get('SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured('SECRET_KEY is required; use DEBUG=1 for local development only.')
    SECRET_KEY = 'local-development-only-do-not-deploy-this-key'
ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'localhost,127.0.0.1,[::1],testserver' if DEBUG else '').split(',')
INSTALLED_APPS = ['django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions',
                  'django.contrib.messages', 'django.contrib.staticfiles', 'desk']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware', 'desk.middleware.RequestIDMiddleware',
              'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware',
              'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'desk.access_cache.AccessCacheMiddleware','desk.middleware.SessionBindingMiddleware', 'desk.middleware.SecurityPolicyMiddleware','desk.middleware.MenuAccessMiddleware', 'desk.tenancy.Middleware',
              'django.contrib.messages.middleware.MessageMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [], 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.request',
               'django.contrib.auth.context_processors.auth', 'django.contrib.messages.context_processors.messages']}}]
WSGI_APPLICATION = 'config.wsgi.application'
if os.environ.get('DATABASE_URL'):
    from desk.deployment import postgres_url
    DATABASES = {'default':postgres_url(os.environ['DATABASE_URL'])}
elif os.environ.get('DB_ENGINE') == 'postgresql':
    DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': os.environ['DB_NAME'],
                  'USER': os.environ['DB_USER'], 'PASSWORD': os.environ.get('DB_PASSWORD', ''),
                  'HOST': os.environ.get('DB_HOST', 'localhost'), 'PORT': os.environ.get('DB_PORT', '5432')}}
    if os.environ.get('DB_SSLMODE'):  # DB on another server: verify-full checks its certificate and name (ADR-087)
        DATABASES['default']['OPTIONS'] = {'sslmode': os.environ['DB_SSLMODE']}
        if os.environ.get('DB_SSLROOTCERT'):
            DATABASES['default']['OPTIONS']['sslrootcert'] = os.environ['DB_SSLROOTCERT']
else:
    if not DEBUG:
        raise ImproperlyConfigured('Production requires DB_ENGINE=postgresql.')
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': os.environ.get('SQLITE_PATH',BASE_DIR / 'db.sqlite3'),
                             'OPTIONS': {'timeout': 15}}}
    if os.environ.get('E2E') == '1':
        # A browser sends requests at the same time. The threads of the test server share the one connection of an in-memory
        # database and spoil each other's queries; with a file every thread has its own.
        DATABASES['default']['TEST'] = {'NAME': BASE_DIR / 'e2e-test.sqlite3'}
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'}]
LANGUAGE_CODE = 'ko-kr'
TIME_ZONE = 'Asia/Seoul'
USE_I18N = True
USE_TZ = True
FORMAT_MODULE_PATH = ['desk.formats']  # one way to write dates and numbers (ADR-095)
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'
# Plain HTTP for the PC installation (docker-compose.yml, ADR-066). Accepted only while every allowed host is loopback.
LOCAL_HTTP = os.environ.get('STUDIO_LOCAL_HTTP', '0') == '1'
if LOCAL_HTTP and not {h.strip() for h in ALLOWED_HOSTS} <= {'localhost', '127.0.0.1', '[::1]'}:
    raise ImproperlyConfigured('STUDIO_LOCAL_HTTP=1 allows only localhost, 127.0.0.1 or [::1] in ALLOWED_HOSTS.')
HTTPS_ONLY = not DEBUG and not LOCAL_HTTP
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = HTTPS_ONLY
CSRF_COOKIE_SECURE = HTTPS_ONLY
SESSION_COOKIE_SAMESITE = 'Lax'
SECURE_SSL_REDIRECT = HTTPS_ONLY
# Probes come from the load balancer or container runtime over plain HTTP inside the network (ADR-035).
SECURE_REDIRECT_EXEMPT = [r'^healthz$', r'^readyz$', r'^metrics$']
SECURE_HSTS_SECONDS = 31536000 if HTTPS_ONLY else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = HTTPS_ONLY
SECURE_HSTS_PRELOAD = HTTPS_ONLY
CSRF_TRUSTED_ORIGINS = [s for s in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',') if s]
CSRF_FAILURE_VIEW = 'desk.api.csrf_failure'
DATA_UPLOAD_MAX_MEMORY_SIZE = 65536
SESSION_COOKIE_AGE = 28800
SESSION_SAVE_EVERY_REQUEST = False

# local: password only. hybrid: password + SSO buttons. sso: SSO only, except break-glass accounts.
# IdP settings live per organization in the console (/console/sso); see docs/sso.md.
AUTH_MODE = os.environ.get('AUTH_MODE','local')
if AUTH_MODE not in ('local','hybrid','sso'):
    raise ImproperlyConfigured('AUTH_MODE must be local, hybrid, or sso.')
# Usernames allowed to change platform-wide background job schedules (ADR-037); they also need console access.
STUDIO_PLATFORM_OPERATORS = [v.strip() for v in os.environ.get('STUDIO_PLATFORM_OPERATORS','').split(',') if v.strip()]
SSO_BREAK_GLASS_USERS = [v.strip() for v in os.environ.get('SSO_BREAK_GLASS_USERS','').split(',') if v.strip()]
if AUTH_MODE == 'sso' and not SSO_BREAK_GLASS_USERS:
    raise ImproperlyConfigured('AUTH_MODE=sso requires SSO_BREAK_GLASS_USERS (local emergency administrator accounts).')
# Public origin used in notification links and the SSO redirect URI, e.g. https://itsm.example.com
STUDIO_BASE_URL = os.environ.get('STUDIO_BASE_URL','').rstrip('/')

# Recommendation panels (추천 · 추천 채택 기록 · 추천 채택·부적합) on incident and service request screens. Hidden unless 1;
# the engine, its API and past decisions stay (docs/recommendations.md).
RECOMMENDATIONS_VISIBLE = os.environ.get('RECOMMENDATIONS_VISIBLE','0') == '1'

# Outbound e-mail for notifications. Without EMAIL_HOST, e-mail is written to the console (DEBUG) or not sent.
if os.environ.get('EMAIL_HOST'):
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.environ['EMAIL_HOST']
    EMAIL_PORT = int(os.environ.get('EMAIL_PORT','587'))
    EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER','')
    EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD','')
    EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS','1') == '1'
    EMAIL_USE_SSL = os.environ.get('EMAIL_USE_SSL','0') == '1'
    EMAIL_TIMEOUT = 15
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend' if DEBUG else 'django.core.mail.backends.dummy.EmailBackend'
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL','no-reply@localhost')
AUTHENTICATION_BACKENDS = ['desk.auth_backend.PolicyBackend']
SECURITY_TRUSTED_PROXY_CIDRS = [v for v in os.environ.get('SECURITY_TRUSTED_PROXY_CIDRS','').split(',') if v]
# Enable only behind the private, non-published web service in deploy/compose.yaml.
if os.environ.get('TRUST_PROXY_HEADERS') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO','https')

# Provider-generated host is trusted configuration, never an incoming HTTP header.
if os.environ.get('RENDER_EXTERNAL_HOSTNAME'):
    from desk.deployment import render_host
    render_hostname=render_host(os.environ['RENDER_EXTERNAL_HOSTNAME'])
    ALLOWED_HOSTS=[h for h in ALLOWED_HOSTS if h]+[render_hostname]
    CSRF_TRUSTED_ORIGINS=CSRF_TRUSTED_ORIGINS+['https://'+render_hostname]
if os.environ.get('SERVE_STATIC') == '1':
    MIDDLEWARE.insert(1,'whitenoise.middleware.WhiteNoiseMiddleware')
    STORAGES={'default':{'BACKEND':'django.core.files.storage.FileSystemStorage'},
              'staticfiles':{'BACKEND':'whitenoise.storage.CompressedStaticFilesStorage'}}

# Explicit operator-facing environment identity; DEBUG=False alone does not imply production.
STUDIO_ENVIRONMENT = os.environ.get('STUDIO_ENVIRONMENT', 'development' if DEBUG else 'unspecified')
if STUDIO_ENVIRONMENT not in ('development', 'staging', 'production', 'unspecified'):
    raise ImproperlyConfigured('STUDIO_ENVIRONMENT must be development, staging, production, or unspecified.')

PASSWORD_RESET_TIMEOUT = 3600
