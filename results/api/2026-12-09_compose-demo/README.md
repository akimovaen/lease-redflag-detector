# The demo page from `docker compose up`

On 2026-12-09 (after the pitch, for the Quick start of the README) the stack was
started as the Quick start says, `docker compose up --build`, on an Apple Silicon Mac,
at `5793319` with the README changes of this pull request not yet committed (they
change no code). The image and the volumes of the search models were there from
before, so the build reused them. No model was called: $0.

| Request | What happened |
|---|---|
| `docker compose up --build -d` | built; `api` and `redis` healthy, `worker` up |
| `GET /health` | `{"status":"ok"}` |
| `GET /demo` | 200, `text/html`, with its Content-Security-Policy (`connect-src 'self'`) |
| the page in headless Chrome | rendered in full: key, full check, question, waiting for your yes, alerts, service (a screenshot, kept out of the repository) |
| `GET /stats` | all zero, as for a fresh start |
| `GET /alerts` | `{"prometheus":"not configured","alerts":[]}`: compose runs no Prometheus |
| `POST /checks` without a key | 401 |

Found for the README: a full check asks Yes or No only with "also submit for the
committee's review" ticked, which the page leaves off.

Not covered: a check or a question in the container (a check took 177 s there in
`2026-12-03_container-latency`), and the first download of the models on a machine
without them.
