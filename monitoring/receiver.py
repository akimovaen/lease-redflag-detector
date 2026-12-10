"""The receiver of the alerts in `docker compose --profile monitoring up`: a webhook of
the Alertmanager that writes each alert it is sent as one JSON line to its log
(`docker compose logs receiver`). It stands for the person on duty, whom a deployment
would reach by e-mail or Slack. The standard library only: it runs in the project's
image, mounted, with nothing to install.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = 8080


def lines(payload: dict) -> list[dict]:
    """One line per alert of an Alertmanager webhook: firing or resolved, what it is
    and where its runbook is."""
    return [
        {
            "status": alert.get("status"),
            "alert": alert.get("labels", {}).get("alertname"),
            "severity": alert.get("labels", {}).get("severity"),
            "summary": alert.get("annotations", {}).get("summary"),
            "description": alert.get("annotations", {}).get("description"),
            "runbook": alert.get("annotations", {}).get("runbook"),
            "starts_at": alert.get("startsAt"),
            "ends_at": alert.get("endsAt"),
        }
        for alert in payload.get("alerts", [])
    ]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # the name http.server calls
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            for line in lines(json.loads(body)):
                print(json.dumps(line, ensure_ascii=False), flush=True)
            self.send_response(200)
        except (ValueError, AttributeError):
            self.send_response(400)
        self.end_headers()

    def log_message(self, *args):  # the alerts are the log, not the requests
        pass


if __name__ == "__main__":
    print(f"receiver listening on {PORT}", file=sys.stderr, flush=True)
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
