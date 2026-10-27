"""Test support: a throwaway Postgres with Hearth's schema, and a stand-in for the Supabase
Management API (POST /v1/projects/<ref>/database/query) that runs the SQL against it.

Needs Postgres >= 15 binaries (initdb/pg_ctl/psql) and psycopg 3 (`pip install "psycopg[binary]"`).
"""
import glob
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.normpath(os.path.join(HERE, "..", ".."))


def available():
    try:
        import psycopg  # noqa: F401
    except ImportError:
        return "psycopg is not installed"
    if not _pg_bin():
        return "no Postgres binaries (initdb/pg_ctl)"
    return None


def _pg_bin():
    cands = [os.path.dirname(shutil.which("pg_ctl") or "")] + sorted(glob.glob("/usr/lib/postgresql/*/bin")) \
        + sorted(glob.glob("/opt/homebrew/opt/postgresql@*/bin"))
    for c in reversed(cands):
        if c and os.path.exists(os.path.join(c, "initdb")):
            return c
    return None


class TempPostgres:
    def __init__(self):
        self.bin = _pg_bin()
        self.tmp = tempfile.mkdtemp(prefix="hearth-pg-")
        self.port = _free_port()
        self.as_root = os.geteuid() == 0
        if self.as_root:
            shutil.chown(self.tmp, "postgres")
        self._run([os.path.join(self.bin, "initdb"), "-D", f"{self.tmp}/data", "-A", "trust", "-U", "postgres"])
        self._run([os.path.join(self.bin, "pg_ctl"), "-D", f"{self.tmp}/data", "-l", f"{self.tmp}/log", "-o",
                   f"-p {self.port} -k {self.tmp} -c listen_addresses=''", "start"])
        self.dsn = f"host={self.tmp} port={self.port} user=postgres dbname=postgres"
        for _ in range(50):
            if os.path.exists(f"{self.tmp}/.s.PGSQL.{self.port}"):
                break
            time.sleep(0.1)

    def _run(self, argv):
        if self.as_root:
            argv = ["runuser", "-u", "postgres", "--"] + argv
        subprocess.run(argv, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def psql_file(self, path):
        subprocess.run(["psql", self.dsn, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", path], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def setup_schema(self):
        self.psql_file(os.path.join(APP, "tests", "db", "supabase_stub.sql"))
        for f in sorted(glob.glob(os.path.join(APP, "supabase", "migrations", "0*.sql"))):
            self.psql_file(f)

    def query(self, sql):
        return run_sql(self.dsn, sql)

    def stop(self):
        try:
            self._run([os.path.join(self.bin, "pg_ctl"), "-D", f"{self.tmp}/data", "stop", "-m", "fast"])
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)


def run_sql(dsn, sql):
    """Execute like the Management API: all statements, rows of the last one, JSON types."""
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        with psycopg.ClientCursor(conn) as cur:      # simple protocol: several statements per call
            cur.execute(sql)
            rows = []
            while True:
                if cur.description:
                    rows = cur.fetchall()
                if not cur.nextset():
                    break
    return json.loads(json.dumps(rows, default=str))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MockManagementAPI:
    def __init__(self, dsn, token="test-token", ref="testref"):
        self.calls = []
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.headers.get("Authorization") != f"Bearer {token}":
                    return self._send(401, {"message": "Unauthorized"})
                if self.path != f"/v1/projects/{ref}/database/query":
                    return self._send(404, {"message": "not found"})
                api.calls.append(body.get("query", ""))
                try:
                    return self._send(201, run_sql(dsn, body.get("query", "")))
                except Exception as e:  # psycopg errors → like the real API: 400 + message
                    return self._send(400, {"message": f"Failed to run sql query: {e}"})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
