"""WSGI entry point. PythonAnywhere's WSGI file imports `app` from here."""
from producer_iq import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=False)
