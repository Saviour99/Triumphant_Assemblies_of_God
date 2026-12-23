import os
from werkzeug.serving import WSGIRequestHandler
from app import create_app


class _QuietRequestHandler(WSGIRequestHandler):
    """The dev server writes its own "Server: Werkzeug/x.x Python/3.x.x"
    line straight to the socket, bypassing anything the app sets on the
    response — overriding version_string() is the only way to stop it
    from fingerprinting the framework/language in Network > Headers while
    testing locally. Not used in production (gunicorn, see below)."""
    def version_string(self):
        return 'TAG-Web'


# Module-level, not just inside __main__: README documents running
# production under `gunicorn -w 4 -b 0.0.0.0:8000 run:app`, which imports
# this module and looks up `app` as an attribute — it never executes the
# __main__ block below, so `app` has to exist at import time.
config_name = os.getenv('FLASK_ENV', 'development')
app = create_app(config_name)

if __name__ == '__main__':
    # Development server only (production runs under gunicorn, above).
    # Binds to localhost by default so the Werkzeug debugger — which allows
    # arbitrary code execution — is never reachable from the network. Set
    # RUN_HOST deliberately to override (and FLASK_DEBUG=0 if you do).
    host = os.getenv('RUN_HOST', '127.0.0.1')
    port = int(os.getenv('PORT', '5001'))
    debug_env = os.getenv('FLASK_DEBUG')
    if debug_env is None:
        debug = bool(app.config.get('DEBUG', False))
    else:
        debug = debug_env.strip().lower() in ('1', 'true', 'yes', 'on')
    app.run(debug=debug, host=host, port=port, request_handler=_QuietRequestHandler)
