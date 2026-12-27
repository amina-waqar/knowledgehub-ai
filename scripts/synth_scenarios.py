"""
Scenario data for the synthetic log generator (scripts/synth_logs.py).

Only data lives here: services, message templates, scenarios and incident
descriptions. Nothing in this file is read by the application or by the
investigation engine, and the labels the generator derives from it are written
to a separate directory.

Every scenario message has up to three wordings ("variants"). The development
split uses A and B; the held-out split uses C, different service names and
different incident descriptions, and one scenario the development split never
contains. A template's *id* says what happened; its *variant* is how one
application chose to word it. Two variants of one id are different message
templates, so a clustering method must keep them apart, while a retrieval
method must treat either as evidence for the same event.
"""

# Roles are fixed; the names the logs carry differ per split.
SERVICE_NAMES = {
    "dev": {
        "gw": "gateway", "auth": "auth-service", "orders": "orders-service",
        "pay": "payments-service", "inv": "inventory-service", "db": "db-primary",
        "cache": "redis-cache", "worker": "report-worker",
    },
    "fresh": {
        "gw": "front-door", "auth": "login-api", "orders": "shop-backend",
        "pay": "payments-gateway", "inv": "warehouse-api", "db": "main-database",
        "cache": "page-cache", "worker": "batch-runner",
    },
    # A fourth naming, for the evaluation set written for the second correction cycle.
    "fresh2": {
        "gw": "traffic-router", "auth": "accounts-api", "orders": "store-core",
        "pay": "billing-bridge", "inv": "catalogue-api", "db": "ledger-db",
        "cache": "fast-store", "worker": "job-farm",
    },
    "heldout": {
        "gw": "edge-proxy", "auth": "identity-service", "orders": "checkout-api",
        "pay": "billing-service", "inv": "stock-service", "db": "pg-main",
        "cache": "session-cache", "worker": "job-runner",
    },
}

# How each role writes its logs (formats the application's parser reads).
ROLE_FORMAT = {
    "gw": "access", "auth": "json", "orders": "bracket", "pay": "logfmt",
    "inv": "python", "db": "dash", "cache": "dash", "worker": "bracket",
}

# (role, level, {variant: text}). {name} placeholders are filled from VARIABLES
# in synth_logs.py. Status codes, error codes and exception names are written
# out because they change what a message means.
TEMPLATES = {
    # database connection pool exhaustion
    "pool_exhausted": ("orders", "ERROR", {
        "A": "Timed out waiting for a database connection: pool size {pool} exhausted, {waiters} waiting",
        "B": "DB connection pool exhausted (max={pool}); request {rid} timed out after {ms} ms waiting for a connection",
        "C": "Could not acquire connection from pool within {ms}ms (active={pool}, pending={waiters})",
    }),
    "pool_queue": ("orders", "WARN", {
        "A": "Request waiting for a database connection, queue depth {waiters}",
        "B": "Connection pool saturated: {waiters} callers queued",
        "C": "Pool wait queue growing: {waiters} pending acquisitions",
    }),
    "db_conn_limit": ("db", "ERROR", {
        "A": "FATAL: remaining connection slots are reserved for non-replication superuser connections",
        "B": "FATAL: sorry, too many clients already",
        "C": "FATAL: connection limit exceeded for non-superusers",
    }),
    "orders_slow": ("orders", "INFO", {
        "A": "Order {order} completed in {slowms} ms",
        "B": "order={order} finished slowly elapsed_ms={slowms}",
        "C": "Order {order} processed (took {slowms} ms)",
    }),
    # cache latency and timeouts
    "redis_slow": ("cache", "WARN", {
        "A": "Slow command GET session:{n} took {slowms} ms",
        "B": "slowlog: command=GET key=cart:{n} duration_ms={slowms}",
        "C": "Latency spike: HGETALL profile:{n} took {slowms} ms",
    }),
    "redis_timeout": ("orders", "ERROR", {
        "A": "Redis timeout after {ms}ms reading key cart:{n}",
        "B": "Cache read timed out (RedisTimeoutError) for session:{n} after {ms} ms",
        "C": "RedisTimeoutError: operation GET exceeded {ms}ms",
    }),
    "session_slow": ("auth", "WARN", {
        "A": "Session lookup slow for user {user} ({slowms} ms)",
        "B": "session store latency above threshold: {slowms}ms",
        "C": "Slow session read for {user}: {slowms} ms",
    }),
    # authentication failures
    "login_failed": ("auth", "WARN", {
        "A": "Login failed for user {user} from {ip}: invalid credentials",
        "B": "Authentication rejected: bad password for {user} (client {ip})",
        "C": "Invalid credentials presented by {ip} for account {user}",
    }),
    "account_locked": ("auth", "WARN", {
        "A": "Account {user} locked after {n} failed attempts",
        "B": "Too many failed logins; locking {user} (attempts={n})",
        "C": "Lockout triggered for {user} after {n} consecutive failures",
    }),
    # upstream service failure
    "upstream_502": ("pay", "ERROR", {
        "A": "Upstream provider api.paymentgateway.example returned 502 for charge {order}",
        "B": "payment provider error status=502 charge={order}",
        "C": "Charge {order} failed: provider responded 502 Bad Gateway",
    }),
    "payment_failed": ("orders", "ERROR", {
        "A": "Payment failed for order {order}: upstream error",
        "B": "Checkout aborted for {order}; payment service unavailable",
        "C": "Could not complete payment for order {order} (upstream failure)",
    }),
    "upstream_429": ("pay", "WARN", {
        "A": "Upstream provider api.paymentgateway.example returned 429 rate limited for charge {order}",
        "B": "payment provider throttled us status=429 charge={order}",
        "C": "Provider rate limit hit (429) while charging {order}",
    }),
    # resource exhaustion
    "worker_oom": ("worker", "ERROR", {
        "A": "Job {job} crashed: out of memory\nTraceback (most recent call last):\n  File \"worker/runner.py\", line 88, in run\n    rows = load_all(report)\n  File \"worker/loader.py\", line 41, in load_all\n    return list(cursor)\nMemoryError",
        "B": "Unhandled exception in {job}\nTraceback (most recent call last):\n  File \"jobs/export.py\", line 120, in build\n    data = fetch_everything()\nMemoryError: unable to allocate {n} MiB",
        "C": "Task {job} terminated\nTraceback (most recent call last):\n  File \"tasks/agg.py\", line 57, in aggregate\n    buf = bytearray(size)\nMemoryError",
    }),
    "worker_restart": ("worker", "WARN", {
        "A": "Worker {job} restarted by supervisor (exit code 137)",
        "B": "supervisor: child {job} killed by signal 9, restarting",
        "C": "Process {job} exited with status 137; scheduling restart",
    }),
    "gc_pause": ("inv", "WARN", {
        "A": "GC pause of {slowms} ms detected",
        "B": "Long garbage collection: {slowms}ms stop-the-world",
        "C": "Runtime paused {slowms} ms for collection",
    }),
    # deployment regression
    "npe_mapper": ("orders", "ERROR", {
        "A": "Unhandled NullPointerException in OrderMapper.toDto (build {ver})\nCaused by: java.lang.NullPointerException: Cannot invoke \"Address.getCity()\" because \"address\" is null",
        "B": "Request failed: NullPointerException at OrderMapper.toDto, release {ver}\nCaused by: java.lang.NullPointerException: address is null",
        "C": "500 handler error NullPointerException OrderMapper.toDto version={ver}\nCaused by: java.lang.NullPointerException: null address",
    }),
    "deploy_marker": ("orders", "INFO", {
        "A": "Deployment {ver} rolled out to {pods}/{podtotal} pods",
        "B": "release {ver} promoted: {pods} of {podtotal} instances updated",
        "C": "Rollout of {ver} progressing ({pods}/{podtotal})",
    }),
    # certificate expiry (held-out split only)
    "tls_expired": ("gw", "ERROR", {
        "C": "upstream TLS handshake failed: certificate has expired (notAfter={date})",
    }),
    "tls_auth": ("auth", "WARN", {
        "C": "Peer certificate rejected: expired on {date}",
    }),
    # disk full (second-cycle evaluation set only)
    "disk_full": ("db", "ERROR", {
        "C": "PANIC: could not write to file \"pg_wal/{n}\": No space left on device",
    }),
    "persist_fail": ("orders", "ERROR", {
        "C": "Failed to save order {order}: could not write to the database (I/O error)",
    }),
    # database down (second-cycle evaluation set only)
    "db_down": ("db", "FATAL", {
        "C": "the database system is shutting down",
    }),
    "db_refused": ("orders", "ERROR", {
        "C": "could not connect to server: Connection refused (is the database running on port {port}?)",
    }),
    # distractors: loud, real, and unrelated to every incident above
    "img_resize_fail": ("inv", "ERROR", {
        "A": "Thumbnail generation failed for sku {sku}: unsupported colour profile",
        "B": "image pipeline error sku={sku} reason=unsupported_icc_profile",
        "C": "Could not resize image for {sku}: unsupported colour profile",
    }),
    "cert_warn": ("auth", "WARN", {
        "A": "Internal CA certificate expires in {days} days",
        "B": "certificate for internal-ca will expire in {days} days",
        "C": "Reminder: internal CA certificate valid for another {days} days",
    }),
    "disk_warn": ("db", "WARN", {
        "A": "WAL archive lagging by {n} segments",
        "B": "archiver is {n} segments behind",
        "C": "WAL archiving delayed ({n} segments pending)",
    }),
    "fatal_cron": ("worker", "FATAL", {
        "A": "Nightly cleanup job {job} aborted: lock file {n} is stale",
        "B": "cleanup {job} cannot start, stale lock held by pid {n}",
        "C": "Maintenance task {job} failed to acquire lock (holder pid {n})",
    }),
    "deprecated_api": ("orders", "WARN", {
        "A": "Deprecated API v1 called by client {ip}",
        "B": "client {ip} is still using the v1 endpoints",
        "C": "Legacy v1 request from {ip} (deprecated)",
    }),
    "slow_query": ("db", "WARN", {
        "A": "duration: {slowms} ms statement: SELECT * FROM audit_log WHERE created_at > $1",
        "B": "slow statement ({slowms} ms): audit_log range scan",
        "C": "Long-running query {slowms}ms on audit_log",
    }),
}

# Gateway access lines are "METHOD path status": (method, {variant: path}, status).
ACCESS = {
    "gw_504_orders": ("POST", {"A": "/api/orders", "B": "/api/v2/orders/{order}/submit", "C": "/checkout/api/orders"}, 504),
    "gw_504_cart": ("GET", {"A": "/api/cart/{n}", "B": "/api/v2/cart/{n}", "C": "/basket/{n}"}, 504),
    "gw_502_checkout": ("POST", {"A": "/api/checkout", "B": "/api/v2/checkout/pay", "C": "/pay/start"}, 502),
    "gw_500_orders": ("GET", {"A": "/api/orders/{order}", "B": "/api/v2/orders/{order}", "C": "/checkout/api/orders/{order}"}, 500),
    "gw_500_persist": ("POST", {"C": "/checkout/api/orders/{order}/confirm"}, 500),
    "gw_503_orders": ("GET", {"C": "/checkout/api/orders/{order}"}, 503),
    "gw_401_login": ("POST", {"A": "/api/login", "B": "/api/v2/session", "C": "/identity/token"}, 401),
    "gw_429_login": ("POST", {"A": "/api/login", "B": "/api/v2/session", "C": "/identity/token"}, 429),
    "gw_404_static": ("GET", {"A": "/static/old-{n}.png", "B": "/assets/legacy/{n}.js", "C": "/img/missing-{n}.png"}, 404),
}
ACCESS_ROLE = "gw"

# Routine traffic: (role, level, weight, text). Same wording in every split.
BACKGROUND = {
    "auth": [
        ("INFO", 5, "User {user} logged in from {ip}"),
        ("INFO", 3, "Token refreshed for {user}"),
        ("INFO", 1, "Password reset email queued for {user}"),
    ],
    "orders": [
        ("INFO", 5, "Order {order} created for user {user}"),
        ("INFO", 4, "Fetched cart {n} with {items} items"),
        ("INFO", 2, "Order {order} shipped via carrier {carrier}"),
        ("DEBUG", 2, "Cache hit for product {sku}"),
    ],
    "pay": [
        ("INFO", 5, "charge succeeded order={order} amount={amt}"),
        ("INFO", 1, "refund issued order={order} amount={amt}"),
        ("WARN", 0.2, "card declined order={order} reason=insufficient_funds"),
    ],
    "inv": [
        ("INFO", 5, "Reserved {items} units of {sku}"),
        ("INFO", 2, "Stock level for {sku} updated to {n}"),
        ("DEBUG", 2, "Inventory sync tick {n}"),
    ],
    "db": [
        ("INFO", 3, "checkpoint complete: wrote {n} buffers ({pct}%)"),
        ("INFO", 4, "connection received: host={ip} port={port}"),
        ("INFO", 2, "automatic vacuum of table orders: removed {n} row versions"),
    ],
    "cache": [
        ("INFO", 3, "Background saving started by pid {n}"),
        ("INFO", 3, "{n} clients connected, {items} blocked"),
        ("INFO", 1, "DB saved on disk"),
    ],
    "worker": [
        ("INFO", 5, "Job {job} finished in {ms} ms"),
        ("INFO", 2, "Scheduled report {rep} generated"),
        ("DEBUG", 2, "Polling queue reports, {items} pending"),
    ],
}
BACKGROUND_ACCESS = [
    ("GET", "/api/products/{sku}", 200, 5),
    ("GET", "/api/cart/{n}", 200, 4),
    ("POST", "/api/orders", 201, 2),
    ("GET", "/healthz", 200, 3),
    ("GET", "/static/app-{n}.js", 304, 2),
]

# Scenarios. "cause" and "symptom" templates are evidence for the incident;
# "distractor" templates fire in the same window but are unrelated to it.
SCENARIOS = {
    "pool_exhaustion": dict(
        cause=["pool_exhausted"], symptom=["pool_queue", "db_conn_limit", "orders_slow", "gw_504_orders"],
        distractor=["img_resize_fail", "cert_warn"], services=["orders", "db", "gw"], uncertainty="sufficient",
    ),
    "cache_latency": dict(
        cause=["redis_slow"], symptom=["redis_timeout", "session_slow", "gw_504_cart"],
        distractor=["fatal_cron", "slow_query"], services=["cache", "orders", "auth", "gw"], uncertainty="sufficient",
    ),
    "auth_failures": dict(
        cause=["login_failed", "account_locked"], symptom=["gw_401_login", "gw_429_login"],
        distractor=["img_resize_fail", "deprecated_api"], services=["auth", "gw"], uncertainty="sufficient",
    ),
    "upstream_failure": dict(
        cause=["upstream_502"], symptom=["payment_failed", "gw_502_checkout"],
        distractor=["upstream_429", "disk_warn"], services=["pay", "orders", "gw"], uncertainty="sufficient",
    ),
    "resource_exhaustion": dict(
        cause=["worker_oom"], symptom=["worker_restart", "gc_pause"],
        distractor=["cert_warn", "deprecated_api"], services=["worker", "inv"], uncertainty="sufficient",
    ),
    "deployment_regression": dict(
        cause=["npe_mapper", "deploy_marker"], symptom=["gw_500_orders"],
        distractor=["img_resize_fail", "slow_query"], services=["orders", "gw"], uncertainty="sufficient",
    ),
    # Evidence of a problem, but the logs never show where it started.
    "upstream_partial": dict(
        cause=[], symptom=["payment_failed", "gw_502_checkout"],
        distractor=["cert_warn", "fatal_cron"], services=["orders", "gw"], uncertainty="partial",
    ),
    # Two plausible causes at once; the description does not say which.
    "ambiguous": dict(
        cause=["pool_exhausted", "redis_slow"], symptom=["pool_queue", "redis_timeout", "gw_504_orders", "gw_504_cart"],
        distractor=["img_resize_fail", "disk_warn"], services=["orders", "db", "cache", "gw"], uncertainty="ambiguous",
    ),
    # Nothing in the logs relates to the report.
    "healthy": dict(
        cause=[], symptom=[], distractor=["cert_warn", "deprecated_api", "slow_query", "disk_warn"],
        services=[], uncertainty="insufficient",
    ),
    "cert_expiry": dict(
        cause=["tls_expired"], symptom=["tls_auth", "gw_502_checkout"],
        distractor=["img_resize_fail", "cert_warn"], services=["gw", "auth"], uncertainty="sufficient",
    ),
}
SCENARIOS["disk_full"] = dict(
    cause=["disk_full"], symptom=["persist_fail", "gw_500_persist"],
    distractor=["cert_warn", "deprecated_api"], services=["db", "orders", "gw"], uncertainty="sufficient",
)
SCENARIOS["db_down"] = dict(
    cause=["db_down"], symptom=["db_refused", "gw_503_orders"],
    distractor=["img_resize_fail", "cert_warn"], services=["db", "orders", "gw"], uncertainty="sufficient",
)
SPLIT_SCENARIOS = {
    "dev": ["pool_exhaustion", "cache_latency", "auth_failures", "upstream_failure", "resource_exhaustion",
            "deployment_regression", "upstream_partial", "ambiguous", "healthy"],
    "heldout": ["pool_exhaustion", "cache_latency", "auth_failures", "upstream_failure", "resource_exhaustion",
                "deployment_regression", "upstream_partial", "ambiguous", "healthy", "cert_expiry"],
    # A third set written after the retrieval corrections were built, for the
    # final check of them; the original held-out set is left as it was.
    # Second correction cycle: new names and wording, and two scenario families
    # (disk full, database down) that no earlier set contains.
    "fresh2": ["pool_exhaustion", "cache_latency", "auth_failures", "upstream_failure", "resource_exhaustion",
               "deployment_regression", "upstream_partial", "ambiguous", "healthy", "cert_expiry",
               "disk_full", "db_down"],
    "fresh": ["pool_exhaustion", "cache_latency", "auth_failures", "upstream_failure", "resource_exhaustion",
              "deployment_regression", "upstream_partial", "ambiguous", "healthy", "cert_expiry"],
}

# Incident reports. Styles: precise (names the symptom and service), vague (a
# user-visible effect only), nontechnical (no system vocabulary), misleading
# (blames a service that is not the cause). {svc} is the name of a role's service.
DESCRIPTIONS = {
    "dev": {
        "pool_exhaustion": {
            "precise": ["Checkout requests to {orders} are timing out waiting for a database connection.", "{orders} reports pool exhaustion and requests are failing with 504 at the gateway."],
            "vague": ["Orders are slow and some fail.", "Checkout is very slow for some customers."],
            "nontechnical": ["Customers cannot finish buying anything right now."],
            "misleading": ["{pay} seems to be down, customers cannot pay."],
        },
        "cache_latency": {
            "precise": ["Carts and sessions are loading slowly; we see Redis timeouts in {orders}.", "{cache} latency looks high and {orders} is timing out on cache reads."],
            "vague": ["The site feels sluggish when logged in.", "Pages take a long time to load for signed-in users."],
            "nontechnical": ["People say their basket keeps disappearing or loading forever."],
            "misleading": ["The database is overloaded, everything is slow."],
        },
        "auth_failures": {
            "precise": ["Spike in failed logins on {auth}, several accounts locked.", "{auth} is rejecting valid users and the gateway returns 401 and 429."],
            "vague": ["A lot of users cannot sign in.", "Login problems reported by support."],
            "nontechnical": ["Customers are locked out of their accounts."],
            "misleading": ["The gateway is blocking traffic from our office."],
        },
        "upstream_failure": {
            "precise": ["Card payments fail; {pay} reports 502 from the payment provider.", "Checkout returns 502 because the payment provider is erroring."],
            "vague": ["Payments are failing for some orders.", "Some checkouts do not go through."],
            "nontechnical": ["People get an error when they try to pay."],
            "misleading": ["{orders} is broken after our last change."],
        },
        "resource_exhaustion": {
            "precise": ["{worker} jobs keep dying with out-of-memory errors and restarting.", "Report generation fails; {worker} is being killed with exit code 137."],
            "vague": ["Reports are not being generated.", "Background jobs seem stuck or crashing."],
            "nontechnical": ["The weekly reports never arrived."],
            "misleading": ["{db} ran out of disk space."],
        },
        "deployment_regression": {
            "precise": ["Order lookups return 500 since the latest release of {orders}.", "After the rollout, {orders} throws NullPointerException in the order mapper."],
            "vague": ["Errors started after the deploy.", "Something broke after the latest release."],
            "nontechnical": ["Looking at an old order shows an error page now."],
            "misleading": ["{inv} is failing and causing order errors."],
        },
        "upstream_partial": {
            "precise": ["Checkout returns 502 but we do not know which upstream is failing.", "Gateway 502 on checkout; {orders} reports payments unavailable."],
            "vague": ["Some payments fail and we cannot tell why.", "Intermittent checkout errors."],
            "nontechnical": ["Buying sometimes just fails."],
            "misleading": ["{auth} is rejecting sessions during checkout."],
        },
        "ambiguous": {
            "precise": ["{orders} is slow and returning 504 at the gateway, cause unknown.", "Gateway 504 on orders and carts; could be the database or the cache."],
            "vague": ["The whole site is slow.", "Everything is timing out intermittently."],
            "nontechnical": ["Customers say the shop is broken."],
            "misleading": ["{pay} is the problem."],
        },
        "healthy": {
            "precise": ["Customers reported intermittent slowness yesterday afternoon in {orders}.", "Please check {orders} for errors around midday."],
            "vague": ["Users said things felt slow at some point.", "Someone mentioned a problem earlier."],
            "nontechnical": ["A customer was unhappy with the website."],
            "misleading": ["{db} was down for an hour."],
        },
    },
    "heldout": {
        "pool_exhaustion": {
            "precise": ["{orders} cannot get connections from its pool; calls are failing at {gw}.", "Requests to {orders} time out before a connection is available."],
            "vague": ["The shop hangs on the last step.", "Some orders never complete."],
            "nontechnical": ["Buying things has stopped working for many people."],
            "misleading": ["{cache} must be down, pages are not loading."],
        },
        "cache_latency": {
            "precise": ["{cache} commands are slow and {orders} reports RedisTimeoutError.", "Session reads in {auth} are slow; suspect {cache}."],
            "vague": ["Logged in pages are slow to open.", "Slowness for returning customers only."],
            "nontechnical": ["The site is slow once you sign in."],
            "misleading": ["{db} is overloaded."],
        },
        "auth_failures": {
            "precise": ["{auth} shows repeated invalid credentials from the same addresses and lockouts.", "Many 401 and 429 responses on the token endpoint at {gw}."],
            "vague": ["Sign-in is failing for many people.", "Lots of login tickets today."],
            "nontechnical": ["Customers say their password stopped working."],
            "misleading": ["{orders} is rejecting logged in users."],
        },
        "upstream_failure": {
            "precise": ["{pay} gets 502 Bad Gateway from the card processor.", "Charges fail at the provider; checkout returns 502 from {gw}."],
            "vague": ["Payments are unreliable today.", "A share of purchases fail."],
            "nontechnical": ["Paying at the till of the website gives an error."],
            "misleading": ["{inv} is returning errors during checkout."],
        },
        "resource_exhaustion": {
            "precise": ["{worker} tasks are terminated with MemoryError and restarted by the supervisor.", "Exit status 137 on {worker} processes."],
            "vague": ["Scheduled exports are failing.", "Jobs do not finish."],
            "nontechnical": ["Exports we rely on are missing."],
            "misleading": ["{cache} is out of memory."],
        },
        "deployment_regression": {
            "precise": ["500 errors on order detail after rollout; {orders} logs NullPointerException.", "New release of {orders} breaks order pages."],
            "vague": ["It broke after we shipped.", "New errors today after the update."],
            "nontechnical": ["The order page shows an error since this morning."],
            "misleading": ["{db} migrations failed."],
        },
        "upstream_partial": {
            "precise": ["502 from {gw} on pay start; {orders} says payment unavailable.", "Checkout fails with 502; origin unknown."],
            "vague": ["Some purchases error out.", "We see sporadic failures when buying."],
            "nontechnical": ["The pay button sometimes errors."],
            "misleading": ["{auth} sessions are expiring too early."],
        },
        "ambiguous": {
            "precise": ["504 from {gw} on {orders} and basket endpoints; database or cache?", "{orders} and basket timeouts at the gateway."],
            "vague": ["Slow everywhere.", "Timeouts all over the place."],
            "nontechnical": ["The shop is not working properly."],
            "misleading": ["{pay} is failing."],
        },
        "healthy": {
            "precise": ["A customer saw slowness in {orders} last night.", "Check {orders} around 3pm for anything odd."],
            "vague": ["Heard about a slow period.", "There may have been an issue."],
            "nontechnical": ["Someone said the site was bad."],
            "misleading": ["{db} crashed earlier."],
        },
        "cert_expiry": {
            "precise": ["{gw} cannot reach upstreams: TLS handshake fails with expired certificate.", "Certificate expiry suspected on the internal TLS between {gw} and {auth}."],
            "vague": ["Secure connections between our services are failing.", "Gateway errors on checkout and login."],
            "nontechnical": ["Several parts of the site stopped working at the same time."],
            "misleading": ["{orders} is overloaded."],
        },
    },
}

DESCRIPTIONS["fresh"] = {
    "pool_exhaustion": {
        "precise": ["{orders} keeps running out of database connections and checkouts time out.", "Orders fail with a connection pool timeout in {orders}."],
        "vague": ["Requests are taking much longer than usual.", "Buying something takes forever and sometimes fails."],
        "nontechnical": ["My website keeps freezing when people check out.", "The shop hangs on the payment page."],
        "misleading": ["I think {gw} is broken, nothing loads."],
        "incomplete": ["Checkout is slow.", "Orders failing."],
    },
    "cache_latency": {
        "precise": ["{cache} responses are slow and {orders} reports Redis timeouts.", "Sessions in {auth} are loading slowly because of {cache}."],
        "vague": ["My application suddenly became slow.", "Pages are slow for logged in people."],
        "nontechnical": ["The website feels slow and the basket takes ages to show up.", "People keep waiting for pages after signing in."],
        "misleading": ["{db} must be the problem, everything is crawling."],
        "incomplete": ["Slow after login.", "Basket page slow."],
    },
    "auth_failures": {
        "precise": ["Many failed sign-in attempts on {auth} and accounts are being locked.", "{gw} returns lots of 401 and 429 on the login route."],
        "vague": ["Users report problems signing in.", "Login support tickets are piling up."],
        "nontechnical": ["People cannot log in.", "Customers say the password they always use no longer works."],
        "misleading": ["{orders} is refusing logged in customers."],
        "incomplete": ["Login broken.", "Cannot sign in."],
    },
    "upstream_failure": {
        "precise": ["{pay} receives 502 responses from the card provider.", "Payments fail because the payment provider returns 502."],
        "vague": ["Some payments are failing today.", "A portion of purchases do not complete."],
        "nontechnical": ["The page keeps showing an error when customers pay.", "People see an error message at the last step of buying."],
        "misleading": ["{inv} is throwing errors during orders."],
        "incomplete": ["Payment errors.", "Pay button error."],
    },
    "resource_exhaustion": {
        "precise": ["{worker} processes are killed with MemoryError and restarted.", "Exit code 137 for {worker}; jobs keep restarting."],
        "vague": ["Scheduled jobs are not finishing.", "Background work keeps stopping."],
        "nontechnical": ["The reports our team needs every morning did not show up.", "The nightly export just stopped working."],
        "misleading": ["{cache} has run out of memory."],
        "incomplete": ["Jobs failing.", "Reports missing."],
    },
    "deployment_regression": {
        "precise": ["Order pages return 500 after the new {orders} release; NullPointerException in the mapper.", "Since the rollout {orders} fails on order lookups."],
        "vague": ["Errors began right after we released.", "Something is wrong since the last update."],
        "nontechnical": ["Everything stopped working after an update.", "The order page shows an error since we changed something."],
        "misleading": ["{db} migration is probably broken."],
        "incomplete": ["Broken after update.", "Order page error."],
    },
    "upstream_partial": {
        "precise": ["Checkout answers 502 at {gw}; {orders} says payment is unavailable.", "Intermittent 502 on checkout, upstream unclear."],
        "vague": ["Checkout fails now and then.", "Some purchases give errors and we do not know why."],
        "nontechnical": ["Sometimes buying just does not work.", "The page keeps showing an error at checkout."],
        "misleading": ["{auth} is logging people out during checkout."],
        "incomplete": ["Checkout error sometimes.", "502 somewhere."],
    },
    "ambiguous": {
        "precise": ["{gw} returns 504 for {orders} and basket calls; database or cache, not sure.", "Gateway timeouts on orders and baskets, cause unclear."],
        "vague": ["Everything is slow and timing out.", "Lots of timeouts at random."],
        "nontechnical": ["The whole website is acting up.", "Customers say nothing loads properly."],
        "misleading": ["{pay} seems to be the cause."],
        "incomplete": ["Timeouts.", "Site slow."],
    },
    "healthy": {
        "precise": ["A customer complained of slowness in {orders} yesterday evening.", "Look at {orders} for problems around noon."],
        "vague": ["Somebody said something was off earlier.", "There was probably a hiccup."],
        "nontechnical": ["A user felt the website was bad."],
        "misleading": ["{db} was offline last night."],
        "incomplete": ["Possible issue.", "Something odd."],
    },
    "cert_expiry": {
        "precise": ["TLS handshakes fail between {gw} and {auth}: certificate has expired.", "{gw} logs expired certificate errors toward upstreams."],
        "vague": ["Secure calls between our services fail.", "Gateway and login errors started together."],
        "nontechnical": ["Several parts of the website broke at the same moment.", "Logging in and buying both stopped working."],
        "misleading": ["{orders} is overloaded."],
        "incomplete": ["Many errors at once.", "Gateway errors."],
    },
}

# Development-only extra style: a short, incomplete report.
_INCOMPLETE_DEV = {
    "pool_exhaustion": ["Orders are slow.", "Checkout failing."],
    "cache_latency": ["Slow when signed in.", "Basket slow."],
    "auth_failures": ["Login problems.", "Cannot log in."],
    "upstream_failure": ["Payments erroring.", "Pay fails."],
    "resource_exhaustion": ["Reports missing.", "Jobs crashing."],
    "deployment_regression": ["Broke after deploy.", "Order page error."],
    "upstream_partial": ["Checkout 502.", "Checkout error."],
    "ambiguous": ["Timeouts.", "Slow."],
    "healthy": ["Maybe a problem.", "Something odd."],
}
for _scenario, _texts in _INCOMPLETE_DEV.items():
    DESCRIPTIONS["dev"][_scenario]["incomplete"] = _texts


DESCRIPTIONS["fresh2"] = {
    "pool_exhaustion": {
        "precise": ["{orders} cannot get a database connection for new orders.", "Order submission in {orders} stalls on the connection pool."],
        "vague": ["Placing an order takes a very long time.", "Orders time out for lots of people."],
        "nontechnical": ["The checkout page just spins and spins.", "Nobody can complete their purchase at the moment."],
        "misleading": ["{pay} is not answering, that is why buying fails."],
        "incomplete": ["Spinning checkout.", "Order stuck."],
    },
    "cache_latency": {
        "precise": ["Reads from {cache} are slow and {orders} logs cache timeouts.", "{auth} session lookups are delayed by {cache}."],
        "vague": ["Everything got sluggish for people who are signed in.", "Pages crawl once you log in."],
        "nontechnical": ["The shopping basket takes ages to open.", "After signing in everything is painfully slow."],
        "misleading": ["{db} is overloaded, queries are crawling."],
        "incomplete": ["Basket slow.", "Slow once signed in."],
    },
    "auth_failures": {
        "precise": ["Accounts are being locked in {auth} after repeated failed logins.", "{gw} shows 401 and 429 for the sign-in route."],
        "vague": ["Several customers cannot get into their accounts.", "Sign-in complaints keep arriving."],
        "nontechnical": ["Customers say their password is rejected and they are locked out.", "People are shut out of their accounts."],
        "misleading": ["{orders} is rejecting logged-in users."],
        "incomplete": ["Locked out.", "Sign-in fails."],
    },
    "upstream_failure": {
        "precise": ["{pay} gets 502 answers from the card provider.", "Card charges fail with 502 from the provider."],
        "vague": ["Card payments are not going through.", "Many payments end in an error."],
        "nontechnical": ["Customers see an error when they try to pay by card.", "Paying fails at the very last step."],
        "misleading": ["{inv} is failing during checkout."],
        "incomplete": ["Cards failing.", "Payment error."],
    },
    "resource_exhaustion": {
        "precise": ["{worker} workers die from MemoryError and are restarted with status 137.", "Jobs in {worker} are killed by the supervisor."],
        "vague": ["Scheduled jobs are failing to complete.", "Background processing keeps restarting."],
        "nontechnical": ["The morning figures did not arrive.", "The overnight reports never appeared."],
        "misleading": ["{cache} has run out of memory."],
        "incomplete": ["Jobs dying.", "No reports."],
    },
    "deployment_regression": {
        "precise": ["Order lookups in {orders} throw NullPointerException after the latest build.", "{orders} returns 500 since the rollout."],
        "vague": ["Errors started the moment we shipped.", "Things broke after the release."],
        "nontechnical": ["The order page broke after we put out a new version.", "Since yesterday's update the site shows errors."],
        "misleading": ["{db} schema change broke it."],
        "incomplete": ["Release broke it.", "500s."],
    },
    "upstream_partial": {
        "precise": ["{gw} answers 502 on checkout and {orders} reports payment unavailable.", "Checkout is intermittently 502."],
        "vague": ["Checkout fails sometimes.", "A few purchases error out, reason unknown."],
        "nontechnical": ["Buying sometimes just fails.", "An error appears now and then at checkout."],
        "misleading": ["{auth} keeps signing customers out in the middle of checkout."],
        "incomplete": ["Sometimes 502.", "Checkout flaky."],
    },
    "ambiguous": {
        "precise": ["{gw} returns 504 for orders and basket requests; database or cache?", "Timeouts at {gw} for order and basket calls."],
        "vague": ["Lots of things time out.", "Slow and timing out all over."],
        "nontechnical": ["The website is misbehaving in many ways.", "Pages do not load properly for customers."],
        "misleading": ["{pay} is clearly at fault."],
        "incomplete": ["Timeouts everywhere.", "Very slow."],
    },
    "healthy": {
        "precise": ["A user reported slowness in {orders} last night.", "Please check {orders} around lunchtime."],
        "vague": ["Someone thought something was wrong earlier.", "A small blip, maybe."],
        "nontechnical": ["One customer said the site felt off."],
        "misleading": ["{db} was down for an hour."],
        "incomplete": ["Maybe a problem.", "Odd."],
    },
    "cert_expiry": {
        "precise": ["{gw} cannot complete TLS handshakes; the certificate has expired.", "Expired certificate errors between {gw} and {auth}."],
        "vague": ["Secure connections between services are failing.", "Errors on the gateway and the login service at once."],
        "nontechnical": ["Several things stopped working together.", "Customers cannot log in or buy anything."],
        "misleading": ["{orders} is overloaded."],
        "incomplete": ["Everything erroring.", "Gateway failing."],
    },
    "disk_full": {
        "precise": ["{db} cannot write to disk: no space left on device.", "Orders in {orders} fail to save because the database cannot write."],
        "vague": ["Saving orders fails.", "New orders are not being stored."],
        "nontechnical": ["Customers place orders but they do not go through.", "Orders vanish after people click confirm."],
        "misleading": ["{cache} is full and dropping orders."],
        "incomplete": ["Cannot save.", "Orders lost."],
    },
    "db_down": {
        "precise": ["{db} is shutting down and {orders} gets connection refused.", "The database is unreachable: {orders} reports connection refused."],
        "vague": ["Nothing works that needs data.", "All order pages fail at once."],
        "nontechnical": ["The whole shop stopped working.", "Every page that shows orders is broken."],
        "misleading": ["{gw} is down."],
        "incomplete": ["Shop down.", "Database?"],
    },
}
