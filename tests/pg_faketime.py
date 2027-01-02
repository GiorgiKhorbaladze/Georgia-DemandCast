"""A disposable PostgreSQL cluster whose clock starts at a chosen instant (libfaketime), so that the
real, installed issue_forecast(jsonb) guard and clock_timestamp() run unchanged at fixed times.
Nothing here touches another database, the host clock or any production system."""
import glob
import os
import shutil
import subprocess
import tempfile

LIB = next(iter(sorted(glob.glob("/usr/lib/*/faketime/libfaketimeMT.so.1"))), None)
BIN = next(iter(sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True)), None)
REQUIRED = os.environ.get("DEMANDCAST_REQUIRE_FAKETIME") == "1"      # CI: a missing tool fails, not skips


def available():
    return bool(LIB and BIN and os.path.exists(os.path.join(BIN, "pg_ctl")))


class Cluster:
    PORT = 55499

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="pgfake-")
        os.chmod(self.dir, 0o777)
        self.data = os.path.join(self.dir, "data")
        self._sh(f"{BIN}/initdb -D {self.data} -U postgres --auth=trust")
        self.dsn = f"postgresql://postgres@localhost:{self.PORT}/postgres"
        self.running = False

    def _sh(self, cmd, env=""):
        full = f"env TZ=UTC {env} {cmd}"
        if os.geteuid() == 0:                                       # initdb refuses root
            shutil.chown(self.dir, "postgres")
            args = ["su", "postgres", "-c", full]
        else:
            args = ["sh", "-c", full]
        subprocess.run(args, check=True, capture_output=True, text=True)

    def at(self, instant_utc):
        """(Re)start the cluster with its clock starting at instant_utc ('YYYY-MM-DD HH:MM:SS', UTC)."""
        self.stop()
        self._sh(f"{BIN}/pg_ctl -D {self.data} -o '-p {self.PORT} -k {self.dir}' -l {self.dir}/log -w start",
                 env=f"LD_PRELOAD={LIB} FAKETIME='@{instant_utc}' FAKETIME_DONT_RESET=1")
        self.running = True
        return self.dsn

    def stop(self):
        if self.running:
            self._sh(f"{BIN}/pg_ctl -D {self.data} -m fast -w stop")
            self.running = False

    def close(self):
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
