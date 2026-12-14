# Example contents for PythonAnywhere's WSGI configuration file
# (Web tab -> "WSGI configuration file", e.g. /var/www/greypawloski2_pythonanywhere_com_wsgi.py).
# Replace greypawloski2 with your PythonAnywhere username if different.
import sys

project_home = "/home/greypawloski2/mysite"
if project_home not in sys.path:
    sys.path.insert(0, project_home)

# Secrets live in /home/greypawloski2/mysite/.env (loaded automatically by the app).
from flask_app import app as application  # noqa: E402,F401
