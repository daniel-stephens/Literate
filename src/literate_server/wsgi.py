"""The WSGI application, for tools that need one; the server itself runs the ASGI app."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "literate_server.settings")
application = get_wsgi_application()
