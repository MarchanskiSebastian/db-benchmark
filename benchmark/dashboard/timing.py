"""Server-side execution time: how long the database itself spent on a run.

Each probe reads the engine's own statistics before and after the timed run(), so its queries
are not part of the measured time. end() returns milliseconds, or None if the engine cannot
report them; `note` says why.

- mysql: performance_schema statement totals of the benchmark connection's thread (read over a
  separate root connection, the benchmark user has no access to performance_schema)
- postgres: pg_stat_statements totals (needs shared_preload_libraries=pg_stat_statements)
- mongodb: serverStatus opLatencies (reads + writes + commands), minus the probe's own cost
- neo4j: result_available_after + result_consumed_after of every execute_query summary
"""

import statistics


class Probe:
    note = "no server-side timing for this engine"

    def __init__(self, conn, load):
        pass

    def wrap(self, conn):
        return conn

    def begin(self, conn):
        return None

    def end(self, conn, token):
        return None

    def close(self):
        pass


class MySQLProbe(Probe):
    note = "performance_schema statement time of the benchmark connection"

    def __init__(self, conn, load):
        import mysql.connector

        e = load.env()
        self.admin = mysql.connector.connect(
            host=e.get("MYSQL_HOST", "127.0.0.1"), port=int(e.get("MYSQL_PORT", 3306)),
            user="root", password=e["MYSQL_ROOT_PASSWORD"], autocommit=True)
        rows = self._query("SELECT THREAD_ID FROM performance_schema.threads WHERE PROCESSLIST_ID = %s",
                           (conn.connection_id,))
        self.thread = rows[0][0]

    def _query(self, sql, args=()):
        cur = self.admin.cursor()
        cur.execute(sql, args)
        rows = cur.fetchall()
        cur.close()
        return rows

    def _total_ps(self):
        return self._query("SELECT COALESCE(SUM(SUM_TIMER_WAIT), 0) "
                           "FROM performance_schema.events_statements_summary_by_thread_by_event_name "
                           "WHERE THREAD_ID = %s", (self.thread,))[0][0]

    def begin(self, conn):
        return self._total_ps()

    def end(self, conn, token):
        return float(self._total_ps() - token) / 1e9

    def close(self):
        self.admin.close()


class PostgresProbe(Probe):
    note = "pg_stat_statements execution time"
    FILTER = "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) " \
             "AND query NOT LIKE '%pg_stat_statements%'"

    def __init__(self, conn, load):
        self.admin = load.connect()
        self.admin.autocommit = True
        cur = self.admin.cursor()
        cur.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        cur.close()
        self._total()

    def _total(self):
        cur = self.admin.cursor()
        cur.execute(f"SELECT COALESCE(SUM(total_plan_time + total_exec_time), 0) FROM pg_stat_statements {self.FILTER}")
        total = float(cur.fetchone()[0])
        cur.close()
        return total

    def begin(self, conn):
        return self._total()

    def end(self, conn, token):
        return self._total() - token

    def close(self):
        self.admin.close()


class MongoProbe(Probe):
    note = "serverStatus opLatencies, minus the probe's own serverStatus calls"

    def __init__(self, conn, load):
        self.admin = (conn.client if hasattr(conn, "client") else conn).admin
        self.baseline = 0.0
        self.baseline = statistics.median(self.end(conn, self.begin(conn)) for _ in range(5))

    def _total_us(self):
        latencies = self.admin.command("serverStatus", repl=0, metrics=0, locks=0, wiredTiger=0)["opLatencies"]
        return sum(latencies[kind]["latency"] for kind in ("reads", "writes", "commands"))

    def begin(self, conn):
        return self._total_us()

    def end(self, conn, token):
        return max((self._total_us() - token) / 1000 - self.baseline, 0.0)


class Neo4jProbe(Probe):
    note = "result_available_after + result_consumed_after of every query"

    def wrap(self, driver):
        return TimedDriver(driver)

    def begin(self, driver):
        driver.server_ms, driver.complete = 0.0, True

    def end(self, driver, token):
        return driver.server_ms if driver.complete else None


class TimedDriver:
    """Neo4j driver that adds up the server times reported in each execute_query summary.

    A scenario that opens its own session bypasses execute_query, so its time is not reported.
    """

    def __init__(self, driver):
        self._driver = driver
        self.server_ms, self.complete = 0.0, True

    def execute_query(self, *args, **kwargs):
        result = self._driver.execute_query(*args, **kwargs)
        summary = result.summary
        self.server_ms += (summary.result_available_after or 0) + (summary.result_consumed_after or 0)
        return result

    def __getattr__(self, name):
        if name == "session":
            self.complete = False
        return getattr(self._driver, name)


PROBES = {"mysql": MySQLProbe, "postgres": PostgresProbe, "mongodb": MongoProbe, "neo4j": Neo4jProbe}


def make_probe(engine, conn, load):
    """The engine's probe, or a Probe that reports None with the reason it could not start."""
    try:
        return PROBES.get(engine, Probe)(conn, load)
    except Exception as exc:
        probe = Probe(conn, load)
        probe.note = f"server-side timing unavailable: {type(exc).__name__}: {exc}"
        return probe
