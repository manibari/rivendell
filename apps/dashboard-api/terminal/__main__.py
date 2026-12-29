import uvicorn

from .settings import PORT

uvicorn.run("terminal.app:app", host="127.0.0.1", port=PORT, access_log=False,
            proxy_headers=False, ws_max_size=65536, ws_max_queue=4,
            ws_per_message_deflate=False, log_level="critical")
