import os

PORT = int(os.getenv("RV_TERMINAL_PORT", "8007"))
HOST = f"term.sk.localhost:{PORT}"
SCHEME = os.getenv("RV_TERMINAL_SCHEME", "http")
if SCHEME not in ("http", "https"):
    raise ValueError("不支援的通訊協定")
ORIGIN = f"{SCHEME}://{HOST}"
DASHBOARD = f"{SCHEME}://dash.sk.localhost:{int(os.getenv('RV_DASHBOARD_PORT', '3000'))}"
SOCKET = ORIGIN.replace("http", "ws", 1)
COOKIE = "rv_terminal"


def json_request(headers):
    types = headers.getlist("content-type")
    return len(types) == 1 and types[0].split(";")[0].strip().lower() == "application/json"
