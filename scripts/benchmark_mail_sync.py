"""Benchmark mail ingestion and thread reads on disposable Frappe/MariaDB stacks.

Host commands build a stack per source revision from `git archive` (never a worktree), then run
interleaved trials. The same file runs inside the backend container (`inside ...`) and as the
loopback IMAP fixture (`imap-server ...`). Only rows of `bench-*` Email Accounts are touched, and
only on stacks this script created and marked with `mailclient_benchmark_stack`.

    uv run python scripts/benchmark_mail_sync.py prepare before --rev HEAD
    uv run python scripts/benchmark_mail_sync.py run --labels before --sizes 1000,10000 --trials 1
    uv run python scripts/benchmark_mail_sync.py run --labels before,after --trials 5
    uv run python scripts/benchmark_mail_sync.py profile before --size 10000 --scenario ingest_replies
    uv run python scripts/benchmark_mail_sync.py summarize
    uv run python scripts/benchmark_mail_sync.py down --all
"""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import importlib
import json
import os
import pstats
import secrets
import socketserver
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any, ClassVar

ROOT = Path(__file__).resolve().parent.parent
PROJECT_PREFIX = "mcbench-"
SITE = "mailclient.localhost"
BENCH_DIR = "/home/frappe/frappe-bench"
IN_CONTAINER_SCRIPT = "/tmp/benchmark_mail_sync.py"
IMAGE = os.environ.get("MAILCLIENT_BENCH_IMAGE", "ccm-e2e-frappe:16.56.0")
DEFAULT_WORKDIR = Path(tempfile.gettempdir()) / "mailclient-bench"
SCENARIOS = ("ingest_replies", "ingest_new", "imap_replies", "imap_new", "thread_reads")

ACCOUNT_A = "bench-a"
ACCOUNT_B = "bench-b"
BENCH_ACCOUNTS = (ACCOUNT_A, ACCOUNT_B)
BENCH_USER = "bench-reader@bench.example"
ACCOUNT_B_MESSAGES = 1000
UIDVALIDITY = 7001
SEED_EPOCH = datetime(2025, 1, 1, tzinfo=UTC)
BATCH_EPOCH = datetime(2025, 11, 1, tzinfo=UTC)

COMPOSE_TEMPLATE = """services:
  db:
    image: mariadb:11.8
    command:
      - --character-set-server=utf8mb4
      - --collation-server=utf8mb4_unicode_ci
      - --skip-character-set-client-handshake
      - --skip-innodb-read-only-compressed
      - --innodb-buffer-pool-size=1G
    environment:
      MYSQL_ROOT_PASSWORD: admin
    healthcheck:
      test: ["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"]
      interval: 3s
      timeout: 3s
      retries: 40
  redis-cache:
    image: redis:7.4-alpine
  redis-queue:
    image: redis:7.4-alpine
  backend:
    image: {image}
    depends_on:
      db:
        condition: service_healthy
      redis-cache:
        condition: service_started
      redis-queue:
        condition: service_started
    volumes:
      - {source}:/home/frappe/frappe-bench/apps/mailclient
      - bench-sites:/home/frappe/frappe-bench/sites
    entrypoint: ["/bin/bash", "/home/frappe/frappe-bench/apps/mailclient/docker/boot-frappe.sh"]
volumes:
  bench-sites:
"""


# Host side ------------------------------------------------------------------------------------


def _run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True, **kw)


def _state_path(workdir: Path) -> Path:
    return workdir / "stacks.json"


def _load_state(workdir: Path) -> dict[str, dict[str, str]]:
    path = _state_path(workdir)
    return json.loads(path.read_text()) if path.exists() else {}


def _save_state(workdir: Path, state: dict[str, dict[str, str]]) -> None:
    _state_path(workdir).write_text(json.dumps(state, indent=2) + "\n")


def _assert_safe_workdir(workdir: Path) -> None:
    resolved = workdir.resolve()
    if resolved == ROOT or ROOT in resolved.parents:
        raise SystemExit(f"Refusing workdir inside the repository: {resolved}")


def _assert_local_docker() -> None:
    host = _run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], capture_output=True
    ).stdout.strip()
    if not host.startswith("unix://"):
        raise SystemExit(f"Refusing non-local Docker endpoint: {host}")


def _compose(stack: dict[str, str]) -> list[str]:
    if not stack["project"].startswith(PROJECT_PREFIX):
        raise SystemExit(f"Refusing Compose project without {PROJECT_PREFIX} prefix: {stack['project']}")
    return ["docker", "compose", "-p", stack["project"], "-f", stack["compose"]]


def _container_python(stack: dict[str, str], args: list[str]) -> str:
    _run([*_compose(stack), "cp", str(Path(__file__).resolve()), f"backend:{IN_CONTAINER_SCRIPT}"])
    quoted = " ".join("'" + a.replace("'", "'\\''") + "'" for a in args)
    proc = subprocess.run(
        [
            *_compose(stack),
            "exec",
            "-T",
            "backend",
            "bash",
            "-lc",
            f"cd {BENCH_DIR}/sites && ../env/bin/python {IN_CONTAINER_SCRIPT} {quoted}",
        ],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-4000:] + proc.stderr[-8000:])
        raise SystemExit(f"Container command failed ({proc.returncode}): {args[:2]}")
    return proc.stdout


def _result_line(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.splitlines()):
        if line.startswith("BENCH_RESULT "):
            parsed: dict[str, Any] = json.loads(line.removeprefix("BENCH_RESULT "))
            return parsed
    raise SystemExit("Container command printed no BENCH_RESULT line:\n" + stdout[-4000:])


def cmd_prepare(args: argparse.Namespace) -> None:
    workdir: Path = args.workdir
    _assert_safe_workdir(workdir)
    _assert_local_docker()
    workdir.mkdir(parents=True, exist_ok=True)
    state = _load_state(workdir)
    if args.label in state:
        raise SystemExit(f"Stack '{args.label}' already exists; run `down {args.label}` first.")
    sha = _run(["git", "-C", str(ROOT), "rev-parse", "--verify", f"{args.rev}^{{commit}}"], capture_output=True).stdout.strip()
    stack_dir = Path(tempfile.mkdtemp(prefix=f"{args.label}-", dir=workdir))
    source = stack_dir / "source"
    source.mkdir()
    archive = subprocess.Popen(["git", "-C", str(ROOT), "archive", sha], stdout=subprocess.PIPE)
    _run(["tar", "-x", "-C", str(source)], stdin=archive.stdout)
    if archive.wait() != 0:
        raise SystemExit("git archive failed")
    compose_file = stack_dir / "compose.yml"
    compose_file.write_text(COMPOSE_TEMPLATE.format(image=IMAGE, source=source))
    stack = {
        "label": args.label,
        "rev": sha,
        "project": f"{PROJECT_PREFIX}{args.label}-{secrets.token_hex(3)}",
        "compose": str(compose_file),
        "source": str(source),
    }
    state[args.label] = stack
    _save_state(workdir, state)
    _run([*_compose(stack), "up", "-d", "backend"])
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        probe = subprocess.run(
            [*_compose(stack), "exec", "-T", "backend", "curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:8000/api/method/ping"],
            capture_output=True,
        )
        if probe.returncode == 0:
            break
        time.sleep(5)
    else:
        raise SystemExit(f"Stack {stack['project']} did not become ready; inspect `docker compose logs`.")
    _run([*_compose(stack), "exec", "-T", "backend", "bash", "-lc",
          f"cd {BENCH_DIR} && bench --site {SITE} migrate && bench --site {SITE} set-config -p mailclient_benchmark_stack 1"])
    print(json.dumps(stack, indent=2))


def cmd_down(args: argparse.Namespace) -> None:
    state = _load_state(args.workdir)
    labels = list(state) if args.all else [args.label]
    for label in labels:
        stack = state.pop(label)
        _run([*_compose(stack), "down", "-v", "--remove-orphans"])
        _save_state(args.workdir, state)


def _stacks(args: argparse.Namespace) -> list[dict[str, str]]:
    state = _load_state(args.workdir)
    missing = [label for label in args.labels if label not in state]
    if missing:
        raise SystemExit(f"Unknown stacks {missing}; run `prepare` first.")
    return [state[label] for label in args.labels]


def cmd_run(args: argparse.Namespace) -> None:
    stacks = _stacks(args)
    out: Path = args.out or args.workdir / "results.jsonl"
    params = {"batch": args.batch, "reads": args.reads, "scenarios": args.scenarios}
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for size in args.sizes:
        for stack in stacks:
            seeded = _result_line(
                _container_python(stack, ["inside", "seed", json.dumps({"size": size, "batch": args.batch})])
            )
            print(f"seeded {stack['label']} size={size} in {seeded['seconds']:.1f}s", flush=True)
        for trial in range(args.trials):
            order = stacks if trial % 2 == 0 else list(reversed(stacks))
            for stack in order:
                load = os.getloadavg()[0]
                result = _result_line(
                    _container_python(stack, ["inside", "trial", json.dumps({**params, "size": size})])
                )
                record = {
                    "run_id": run_id,
                    "label": stack["label"],
                    "rev": stack["rev"],
                    "size": size,
                    "trial": trial,
                    "host_load1": load,
                    **result,
                }
                with out.open("a") as fh:
                    fh.write(json.dumps(record, sort_keys=True) + "\n")
                brief = " ".join(
                    f"{name}={s['wall_s']:.2f}s{'' if s['ok'] else '!FAIL'}"
                    for name, s in result["scenarios"].items()
                )
                print(f"size={size} trial={trial} {stack['label']}: {brief}", flush=True)
    _summarize(out, run_id)


def _summarize(path: Path, run_id: str | None) -> None:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if run_id is None and rows:
        run_id = rows[-1]["run_id"]
    rows = [r for r in rows if r["run_id"] == run_id]
    groups: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        for name, sc in row["scenarios"].items():
            groups.setdefault((row["size"], name, row["label"]), []).append(sc)
    print(f"\nrun {run_id}: median wall seconds [min..max], n trials, SQL count, SQL share, failures, digest")
    for (size, name, label), scs in sorted(groups.items()):
        walls = [s["wall_s"] for s in scs]
        digests = {s["digest"] for s in scs}
        fails = sum(len(s["failures"]) for s in scs)
        sql_share = statistics.median(s["sql_s"] / s["wall_s"] for s in scs if s["wall_s"] > 0)
        print(
            f"{size:>7} {name:<15} {label:<8} {statistics.median(walls):9.3f} "
            f"[{min(walls):.3f}..{max(walls):.3f}] n={len(walls)} "
            f"sql={statistics.median(s['sql_count'] for s in scs):.0f} "
            f"sql_share={sql_share:.0%} failures={fails} digest={','.join(sorted(digests))}"
        )


def cmd_summarize(args: argparse.Namespace) -> None:
    _summarize(args.out or args.workdir / "results.jsonl", args.run_id)


def cmd_profile(args: argparse.Namespace) -> None:
    stack = _stacks(argparse.Namespace(workdir=args.workdir, labels=[args.label]))[0]
    _container_python(stack, ["inside", "seed", json.dumps({"size": args.size, "batch": args.batch})])
    stdout = _container_python(
        stack,
        ["inside", "profile", json.dumps({"size": args.size, "batch": args.batch, "reads": args.reads,
                                          "scenarios": [args.scenario]})],
    )
    print("\n".join(line for line in stdout.splitlines() if not line.startswith("BENCH_RESULT ")))


# Fixture ----------------------------------------------------------------------------------------


def _msgid(local: str) -> str:
    return f"{local}@bench.example"


def _seed_thread_count(size: int) -> int:
    return size // 4


def _reply_targets(size: int, batch: int) -> list[int]:
    threads = _seed_thread_count(size)
    targets = [(i * threads) // batch for i in range(batch)]
    if len(set(targets)) != batch:
        raise SystemExit(f"size {size} has fewer than {batch} threads for distinct reply targets")
    return targets


def _raw_message(*, msgid: str, sender: str, to: str, subject: str, body: str, when: datetime,
                 in_reply_to: str | None) -> bytes:
    msg = EmailMessage()
    msg["Message-ID"] = f"<{msgid}>"
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = format_datetime(when)
    if in_reply_to:
        msg["In-Reply-To"] = f"<{in_reply_to}>"
        msg["References"] = f"<{in_reply_to}>"
    msg.set_content(body)
    msg.add_alternative(f"<p>{body}</p>", subtype="html")
    return msg.as_bytes()


def _batch(kind: str, size: int, batch: int) -> list[dict[str, Any]]:
    """Fixed inbound batch; uids continue after the seeded INBOX uids; odd items carry \\Seen."""
    items = []
    targets = _reply_targets(size, batch) if kind == "replies" else []
    for i in range(batch):
        when = BATCH_EPOCH + timedelta(minutes=i)
        if kind == "replies":
            k = targets[i]
            msgid, parent = _msgid(f"r-{k}"), _msgid(f"a-{k}-0")
            sender, subject = f"sender-{k % 50}@customer.example", f"Re: Bench thread {k}"
            body = f"Bench reply {k} body. " * 8
        else:
            msgid, parent = _msgid(f"n-{i}"), None
            sender, subject = f"newcomer-{i % 50}@customer.example", f"Bench new thread {i}"
            body = f"Bench new thread {i} body. " * 8
        raw = _raw_message(msgid=msgid, sender=sender, to=f"{ACCOUNT_A}@bench.example", subject=subject,
                           body=body, when=when, in_reply_to=parent)
        items.append({"uid": size + 1 + i, "seen": i % 2 == 1, "msgid": msgid, "parent": parent,
                      "target": targets[i] if targets else None, "raw": raw})
    return items


# Loopback IMAP fixture --------------------------------------------------------------------------


class _ImapHandler(socketserver.StreamRequestHandler):
    """The IMAP4rev1 subset Frappe's EmailServer uses: LOGIN, STATUS, SELECT/EXAMINE, UID SEARCH/FETCH/STORE."""

    messages: ClassVar[dict[int, tuple[bytes, bool]]] = {}

    def _send(self, line: str | bytes) -> None:
        self.wfile.write((line.encode() if isinstance(line, str) else line) + b"\r\n")

    def _uidnext(self) -> int:
        return max(self.messages, default=0) + 1

    def _search(self, criteria: list[str]) -> list[int]:
        uids = sorted(self.messages)
        if len(criteria) >= 2 and criteria[0].upper() == "UID":
            lo_s, _, hi_s = criteria[1].partition(":")
            lo = int(lo_s)
            hi = int(hi_s) if hi_s and hi_s != "*" else (lo if not hi_s else None)
            hits = [u for u in uids if u >= lo and (hi is None or u <= hi)]
            return hits or ([uids[-1]] if hi is None and uids else [])
        if criteria and criteria[0].upper() == "UNSEEN":
            return [u for u in uids if not self.messages[u][1]]
        return uids

    def handle(self) -> None:
        self._send("* OK [CAPABILITY IMAP4rev1] bench IMAP ready")
        while line := self.rfile.readline():
            parts = line.decode().strip().split()
            if len(parts) < 2:
                continue
            tag, cmd, rest = parts[0], parts[1].upper(), parts[2:]
            if cmd == "CAPABILITY":
                self._send("* CAPABILITY IMAP4rev1")
            elif cmd == "LOGIN":
                if rest[-1].strip('"') != "bench":
                    self._send(f"{tag} NO bad credentials")
                    continue
            elif cmd == "STATUS":
                self._send(f'* STATUS "INBOX" (UIDVALIDITY {UIDVALIDITY} UIDNEXT {self._uidnext()})')
            elif cmd in ("SELECT", "EXAMINE"):
                self._send(f"* {len(self.messages)} EXISTS")
                self._send(f"* OK [UIDVALIDITY {UIDVALIDITY}] UIDs valid")
                self._send(f"* OK [UIDNEXT {self._uidnext()}] next")
            elif cmd == "UID" and rest and rest[0].upper() == "SEARCH":
                criteria = [c for c in rest[1:] if c.upper() not in ("CHARSET", "UTF-8")]
                self._send("* SEARCH " + " ".join(str(u) for u in self._search(criteria)))
            elif cmd == "UID" and rest and rest[0].upper() == "FETCH":
                uid = int(rest[1])
                if uid in self.messages:
                    raw, seen = self.messages[uid]
                    seq = sorted(self.messages).index(uid) + 1
                    flags = "(\\Seen)" if seen else "()"
                    self.wfile.write(f"* {seq} FETCH (UID {uid} BODY[] {{{len(raw)}}}\r\n".encode() + raw)
                    self._send(f" FLAGS {flags})")
            elif cmd == "LOGOUT":
                self._send("* BYE bench IMAP closing")
                self._send(f"{tag} OK LOGOUT completed")
                return
            self._send(f"{tag} OK {cmd} completed")


def cmd_imap_server(args: argparse.Namespace) -> None:
    spool = json.loads(Path(args.spool).read_text())
    _ImapHandler.messages = {int(m["uid"]): (bytes.fromhex(m["raw"]), bool(m["seen"])) for m in spool}
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _ImapHandler) as server:
        print(server.server_address[1], flush=True)
        server.serve_forever()


# Container side ---------------------------------------------------------------------------------


def _connect() -> Any:
    frappe: Any = importlib.import_module("frappe")
    frappe.init(site=SITE, sites_path=".")
    frappe.connect()
    if frappe.conf.get("mailclient_benchmark_stack") != 1 or frappe.conf.get("db_host") != "db":
        raise SystemExit("Refusing: site is not a mailclient benchmark stack.")
    frappe.set_user("Administrator")
    return frappe


def _accts_sql() -> str:
    return "(" + ", ".join(f"'{a}'" for a in BENCH_ACCOUNTS) + ")"


# (table, predicate, mode). "append" tables only grow during a trial, so reset deletes rows missing
# from the snapshot; "full" tables are deleted and reinserted from the snapshot.
RESET_REGISTRY: tuple[tuple[str, str, str], ...] = (
    ("tabCommunication Link", f"parent IN (SELECT name FROM `tabCommunication` WHERE email_account IN {_accts_sql()})", "full"),
    ("tabCommunication", f"email_account IN {_accts_sql()}", "append"),
    ("tabMail Thread State", f"email_account IN {_accts_sql()}", "full"),
    ("tabMail User Thread Flag", f"user = '{BENCH_USER}'", "full"),
    ("tabMail Event Log", f"email_account IN {_accts_sql()}", "full"),
    ("tabEmail Account", f"name IN {_accts_sql()}", "full"),
    ("tabIMAP Folder", f"parent IN {_accts_sql()}", "full"),
)


def _snap(table: str) -> str:
    return "_bench_snap_" + table.removeprefix("tab").replace(" ", "_").lower()


def _fingerprint(frappe: Any, table: str, pred: str) -> list[int]:
    cols = [r[0] for r in frappe.db.sql(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() "
        "AND table_name = %s ORDER BY ordinal_position", (table,))]
    concat = ", ".join(f"IFNULL(`{c}`, '<null>')" for c in cols)
    row = frappe.db.sql(f"SELECT COUNT(*), COALESCE(SUM(CRC32(CONCAT_WS('#', {concat}))), 0) FROM `{table}` WHERE {pred}")[0]
    return [int(row[0]), int(row[1])]


def _all_table_counts(frappe: Any) -> dict[str, int]:
    tables = [r[0] for r in frappe.db.sql(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_type = 'BASE TABLE' AND table_name NOT LIKE '\\_bench\\_snap\\_%%'")]
    return {t: int(frappe.db.sql(f"SELECT COUNT(*) FROM `{t}`")[0][0]) for t in tables}


def _ensure_accounts(frappe: Any) -> None:
    for name in BENCH_ACCOUNTS:
        if not frappe.db.exists("Email Account", name):
            doc = frappe.get_doc({
                "doctype": "Email Account", "email_account_name": name, "email_id": f"{name}@bench.example",
                "enable_incoming": 0, "enable_outgoing": 0, "use_imap": 1, "email_server": "127.0.0.1",
                "incoming_port": "143", "use_ssl": 0, "use_starttls": 0, "password": "bench",
                "email_sync_option": "ALL", "initial_sync_count": "100", "create_contact": 0,
                "imap_folder": [{"folder_name": "INBOX", "uidvalidity": UIDVALIDITY}],
            })
            doc.insert(ignore_permissions=True)
        frappe.db.set_value("Email Account", name, "enable_incoming", 1, update_modified=False)
    if not frappe.db.exists("User", BENCH_USER):
        frappe.get_doc({"doctype": "User", "email": BENCH_USER, "first_name": "Bench", "send_welcome_email": 0,
                        "user_type": "System User"}).insert(ignore_permissions=True)
    user = frappe.get_doc("User", BENCH_USER)
    if not any(r.email_account == ACCOUNT_A for r in user.user_emails):
        user.append("user_emails", {"email_account": ACCOUNT_A})
        user.save(ignore_permissions=True)


def _seed_account(frappe: Any, account: str, prefix: str, size: int, flagged: set[int]) -> None:
    now = "2025-12-01 00:00:00"
    comm_fields = ["name", "creation", "modified", "owner", "modified_by", "docstatus", "idx",
                   "communication_type", "communication_medium", "status", "sent_or_received",
                   "email_account", "sender", "recipients", "subject", "content", "text_content",
                   "communication_date", "message_id", "in_reply_to", "uid", "imap_folder", "seen",
                   "has_attachment"]
    state_fields = ["name", "creation", "modified", "owner", "modified_by", "docstatus", "idx",
                    "thread_id", "email_account", "root_communication", "subject", "snippet",
                    "participants_json", "last_message_at", "message_count", "folder_state",
                    "split_category", "thread_rev", "inbound_rev", "reply_reminder_active"]
    comms: list[tuple[Any, ...]] = []
    states: list[tuple[Any, ...]] = []
    for k in range(size // 4):
        sender = f"sender-{k % 50}@customer.example"
        root_name = f"bench-{prefix}-{k}-0"
        for j in range(4):
            when = (SEED_EPOCH + timedelta(minutes=4 * k + j)).strftime("%Y-%m-%d %H:%M:%S")
            body = f"Seed {prefix} thread {k} message {j}. " * 12
            comms.append((f"bench-{prefix}-{k}-{j}", now, now, "Administrator", "Administrator", 0, 0,
                          "Communication", "Email", "Open", "Received", account, sender,
                          f"{account}@bench.example", f"{'Re: ' if j else ''}Bench thread {k}",
                          f"<p>{body}</p>", body, when, _msgid(f"{prefix}-{k}-{j}"),
                          root_name if j else None, 4 * k + j + 1, "INBOX", 1, 0))
        states.append((_msgid(f"{prefix}-{k}-0"), now, now, "Administrator", "Administrator", 0, 0,
                       _msgid(f"{prefix}-{k}-0"), account, root_name, f"Bench thread {k}",
                       f"Seed {prefix} thread {k} message 3.", json.dumps([sender]),
                       (SEED_EPOCH + timedelta(minutes=4 * k + 3)).strftime("%Y-%m-%d %H:%M:%S"),
                       4, "inbox", "primary", 4, 4, 0))
    frappe.db.bulk_insert("Communication", comm_fields, comms, chunk_size=5000)
    frappe.db.bulk_insert("Mail Thread State", state_fields, states, chunk_size=5000)
    flag_keys = [(f"{_msgid(f'{prefix}-{k}-0')}::{BENCH_USER}", _msgid(f"{prefix}-{k}-0")) for k in sorted(flagged)]
    flags = [(key, now, now, "Administrator", "Administrator", 0, 0, key, thread_id, BENCH_USER, 1, 0, 0)
             for key, thread_id in flag_keys]
    frappe.db.bulk_insert("Mail User Thread Flag",
                          ["name", "creation", "modified", "owner", "modified_by", "docstatus", "idx",
                           "flag_key", "thread_id", "user", "seen", "starred", "pinned"], flags)


def inside_seed(params: dict[str, Any]) -> dict[str, Any]:
    frappe = _connect()
    started = time.perf_counter()
    size = int(params["size"])
    if not frappe.db.sql("SELECT 1 FROM information_schema.tables WHERE table_schema = DATABASE() "
                         "AND table_name = 'mail_event_log_id_seq'"):
        raise SystemExit("mail_event_log_id_seq is missing; run `bench migrate` on the stack.")
    _ensure_accounts(frappe)
    for table, pred, _mode in RESET_REGISTRY:
        if table not in ("tabEmail Account", "tabIMAP Folder"):
            frappe.db.sql(f"DELETE FROM `{table}` WHERE {pred}")
    frappe.db.sql(f"UPDATE `tabIMAP Folder` SET uidvalidity = {UIDVALIDITY}, uidnext = 0 WHERE parent IN {_accts_sql()}")
    _seed_account(frappe, ACCOUNT_A, "a", size, set(_reply_targets(size, int(params["batch"]))))
    _seed_account(frappe, ACCOUNT_B, "b", ACCOUNT_B_MESSAGES, set())
    fingerprints = {}
    for table, pred, _mode in RESET_REGISTRY:
        snap = _snap(table)
        frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `{snap}`")
        frappe.db.sql_ddl(f"CREATE TABLE `{snap}` AS SELECT * FROM `{table}` WHERE {pred}")
        fingerprints[table] = _fingerprint(frappe, table, pred)
    frappe.db.sql_ddl("DROP TABLE IF EXISTS `_bench_snap_meta`")
    frappe.db.sql_ddl("CREATE TABLE `_bench_snap_meta` (k VARCHAR(64) PRIMARY KEY, v LONGTEXT)")
    frappe.db.sql("INSERT INTO `_bench_snap_meta` VALUES ('fingerprints', %s), ('size', %s), ('counts', %s)",
                  (json.dumps(fingerprints), str(size), json.dumps(_all_table_counts(frappe))))
    frappe.db.sql("ANALYZE TABLE `tabCommunication`, `tabMail Thread State`")
    frappe.db.commit()
    return {"size": size, "seconds": time.perf_counter() - started, "fingerprints": fingerprints}


def _meta(frappe: Any, key: str) -> Any:
    return json.loads(frappe.db.sql("SELECT v FROM `_bench_snap_meta` WHERE k = %s", (key,))[0][0])


def _reset(frappe: Any) -> None:
    for table, pred, mode in RESET_REGISTRY:
        snap = _snap(table)
        if mode == "append":
            frappe.db.sql(f"DELETE t FROM `{table}` t LEFT JOIN `{snap}` s ON s.name = t.name "
                          f"WHERE t.{pred} AND s.name IS NULL")
        else:
            frappe.db.sql(f"DELETE FROM `{table}` WHERE {pred}")
            frappe.db.sql(f"INSERT INTO `{table}` SELECT * FROM `{snap}`")
    frappe.db.commit()
    for account in BENCH_ACCOUNTS:
        frappe.clear_document_cache("Email Account", account)
    expected = _meta(frappe, "fingerprints")
    for table, pred, _mode in RESET_REGISTRY:
        got = _fingerprint(frappe, table, pred)
        if got != expected[table]:
            raise SystemExit(f"Reset drift in {table}: {got} != {expected[table]}")


class SqlMeter:
    """Counts and times every frappe.db.sql call; groups statements by their first 100 characters."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.count = 0
        self.seconds = 0.0
        self.by_stmt: dict[str, list[float]] = {}

    @contextmanager
    def measure(self) -> Iterator[None]:
        original = self.db.sql

        def timed(query: Any, *a: Any, **kw: Any) -> Any:
            t0 = time.perf_counter()
            try:
                return original(query, *a, **kw)
            finally:
                dt = time.perf_counter() - t0
                self.count += 1
                self.seconds += dt
                key = " ".join(str(query).split())[:100]
                agg = self.by_stmt.setdefault(key, [0, 0.0])
                agg[0] += 1
                agg[1] += dt

        self.db.sql = timed
        try:
            yield
        finally:
            del self.db.sql

    def top(self, n: int = 5) -> list[dict[str, Any]]:
        ranked = sorted(self.by_stmt.items(), key=lambda kv: kv[1][1], reverse=True)[:n]
        return [{"sql": k, "calls": int(v[0]), "seconds": round(v[1], 4)} for k, v in ranked]


def _canonical(frappe: Any, batch: list[dict[str, Any]], thread_ids: list[str]) -> dict[str, Any]:
    msgids = [b["msgid"] for b in batch]
    comms = frappe.db.sql(
        """SELECT c.message_id, c.email_account, c.sender, c.subject, c.sent_or_received, c.uid, c.seen,
                  p.message_id AS parent_msgid, c.communication_date
           FROM `tabCommunication` c LEFT JOIN `tabCommunication` p ON p.name = c.in_reply_to
           WHERE c.message_id IN %(ids)s ORDER BY c.message_id""", {"ids": msgids}, as_dict=True) if msgids else []
    states = frappe.db.sql(
        """SELECT s.thread_id, s.email_account, r.message_id AS root_msgid, s.subject, s.snippet,
                  s.participants_json, s.last_message_at, s.message_count, s.folder_state, s.split_category,
                  s.thread_rev, s.inbound_rev, s.reply_reminder_active
           FROM `tabMail Thread State` s LEFT JOIN `tabCommunication` r ON r.name = s.root_communication
           WHERE s.thread_id IN %(ids)s ORDER BY s.thread_id""", {"ids": thread_ids}, as_dict=True)
    flags = frappe.db.sql(
        "SELECT thread_id, seen, starred, pinned FROM `tabMail User Thread Flag` WHERE thread_id IN %(ids)s "
        "ORDER BY thread_id", {"ids": thread_ids}, as_dict=True)
    totals = frappe.db.sql(
        f"""SELECT email_account, COUNT(*) AS n FROM `tabMail Thread State` WHERE email_account IN {_accts_sql()}
            GROUP BY email_account ORDER BY email_account""", as_dict=True)
    comm_totals = frappe.db.sql(
        f"""SELECT email_account, COUNT(*) AS n FROM `tabCommunication` WHERE email_account IN {_accts_sql()}
            GROUP BY email_account ORDER BY email_account""", as_dict=True)
    events = frappe.db.sql(
        f"""SELECT email_account, event_type, COUNT(*) AS n FROM `tabMail Event Log`
            WHERE email_account IN {_accts_sql()} GROUP BY email_account, event_type
            ORDER BY email_account, event_type""", as_dict=True)
    canon: dict[str, Any] = json.loads(json.dumps({"comms": comms, "states": states, "flags": flags, "thread_totals": totals,
                                  "comm_totals": comm_totals, "events": events}, default=str))
    return canon


def _check_ingest(frappe: Any, kind: str, size: int, batch: list[dict[str, Any]], canon: dict[str, Any],
                  via_imap: bool) -> list[str]:
    from mailclient.mail._core.conversations import get_thread_communications

    failures: list[str] = []
    comms = {c["message_id"]: c for c in canon["comms"]}
    states = {s["thread_id"]: s for s in canon["states"]}
    flags = {f["thread_id"]: f for f in canon["flags"]}
    threads_a = size // 4 + (len(batch) if kind == "new" else 0)
    expect_totals = [{"email_account": ACCOUNT_A, "n": threads_a},
                     {"email_account": ACCOUNT_B, "n": ACCOUNT_B_MESSAGES // 4}]
    if canon["thread_totals"] != expect_totals:
        failures.append(f"thread totals {canon['thread_totals']} != {expect_totals}")
    expect_comms = [{"email_account": ACCOUNT_A, "n": size + len(batch)},
                    {"email_account": ACCOUNT_B, "n": ACCOUNT_B_MESSAGES}]
    if canon["comm_totals"] != expect_comms:
        failures.append(f"comm totals {canon['comm_totals']} != {expect_comms}")
    for item in batch:
        comm = comms.get(item["msgid"])
        if comm is None:
            failures.append(f"missing communication {item['msgid']}")
            continue
        if comm["email_account"] != ACCOUNT_A or comm["sent_or_received"] != "Received":
            failures.append(f"{item['msgid']} account/direction {comm['email_account']}/{comm['sent_or_received']}")
        if comm["parent_msgid"] != item["parent"]:
            failures.append(f"{item['msgid']} parent {comm['parent_msgid']} != {item['parent']}")
        if via_imap and int(comm["uid"]) != item["uid"]:
            failures.append(f"{item['msgid']} uid {comm['uid']} != {item['uid']}")
        thread_id = item["parent"] or item["msgid"]
        state = states.get(thread_id)
        if state is None:
            failures.append(f"missing thread {thread_id}")
            continue
        expect_count, expect_rev = (5, 5) if kind == "replies" else (1, 1)
        if (state["email_account"], state["message_count"], state["thread_rev"], state["inbound_rev"],
                state["folder_state"], state["split_category"]) != (
                ACCOUNT_A, expect_count, expect_rev, expect_rev, "inbox", "primary"):
            failures.append(f"thread {thread_id} state {state}")
        if state["last_message_at"] != comm["communication_date"]:
            failures.append(f"thread {thread_id} last_message_at {state['last_message_at']} != {comm['communication_date']}")
        if kind == "new" and state["root_msgid"] != item["msgid"]:
            failures.append(f"thread {thread_id} root {state['root_msgid']}")
        if kind == "replies" and flags.get(thread_id, {}).get("seen") != 0:
            failures.append(f"thread {thread_id} seen flag not reset: {flags.get(thread_id)}")
    for item in batch[:: max(1, len(batch) // 3)][:3]:
        thread_id = item["parent"] or item["msgid"]
        got = [str(r["message_id"]) for r in get_thread_communications(thread_id, ACCOUNT_A)]
        prefix = thread_id.split("@")[0].rsplit("-", 1)[0]
        want = [_msgid(f"{prefix}-{j}") for j in range(4)] + [item["msgid"]] if kind == "replies" else [item["msgid"]]
        if got != want:
            failures.append(f"thread {thread_id} order {got} != {want}")
    return failures


def _imap_ingest(frappe: Any, items: list[dict[str, Any]]) -> tuple[Callable[[], None], Callable[[], None]]:
    spool = Path(tempfile.mkdtemp()) / "spool.json"
    spool.write_text(json.dumps([{"uid": i["uid"], "seen": i["seen"], "raw": i["raw"].hex()} for i in items]))
    server = subprocess.Popen([sys.executable, IN_CONTAINER_SCRIPT, "imap-server", str(spool)],
                              stdout=subprocess.PIPE, text=True)
    assert server.stdout is not None
    port = int(server.stdout.readline())
    frappe.db.set_value("Email Account", ACCOUNT_A, "incoming_port", str(port), update_modified=False)
    frappe.db.commit()
    account = frappe.get_doc("Email Account", ACCOUNT_A)
    return account.receive, server.terminate


def _direct_ingest(frappe: Any, items: list[dict[str, Any]]) -> tuple[Callable[[], None], Callable[[], None]]:
    """EmailAccount.receive() with the IMAP transport swapped for the same raw bytes and flags."""
    from frappe.email.receive import InboundMail

    account = frappe.get_doc("Email Account", ACCOUNT_A)
    account.get_inbound_mails = lambda: [
        InboundMail(i["raw"], account, str(i["uid"]), "SEEN" if i["seen"] else "UNSEEN") for i in items
    ]
    return account.receive, lambda: None


def _run_scenario(frappe: Any, name: str, size: int, params: dict[str, Any]) -> dict[str, Any]:
    from mailclient.mail.http import routes

    _reset(frappe)
    errors_before = frappe.db.count("Error Log")
    counts_before = _all_table_counts(frappe)
    meter = SqlMeter(frappe.db)
    extra: dict[str, Any] = {}
    failures: list[str] = []
    if name == "thread_reads":
        threads = _seed_thread_count(size)
        picks = [(i * threads) // params["reads"] + 1 for i in range(params["reads"])]
        frappe.set_user(BENCH_USER)
        per_read: list[float] = []
        responses = []
        cpu0, t0 = time.process_time(), time.perf_counter()
        with meter.measure():
            for k in picks:
                r0 = time.perf_counter()
                responses.append(routes.get_conversation(_msgid(f"a-{k}-0"))["data"])
                per_read.append(time.perf_counter() - r0)
        wall, cpu = time.perf_counter() - t0, time.process_time() - cpu0
        canon_reads = []
        for k, resp in zip(picks, responses, strict=True):
            names = [m["name"] for m in resp["messages"]]
            if names != [f"bench-a-{k}-{j}" for j in range(4)]:
                failures.append(f"read a-{k}: {names}")
            canon_reads.append({"thread": k, "names": names, "subjects": [m["subject"] for m in resp["messages"]]})
        denied = routes.get_conversation(_msgid("b-1-0"))
        if denied.get("ok") is not False:
            failures.append("cross-account read of bench-b thread was allowed")
        extra["cross_account_error"] = denied.get("error", {}).get("code")
        frappe.set_user("Administrator")
        extra["per_read_ms"] = {"median": statistics.median(per_read) * 1000, "max": max(per_read) * 1000}
        canon: dict[str, Any] = {"reads": canon_reads}
    else:
        kind = name.split("_", 1)[1]
        items = _batch(kind, size, params["batch"])
        prepare = _imap_ingest if name.startswith("imap") else _direct_ingest
        receive, stop = prepare(frappe, items)
        cpu0, t0 = time.process_time(), time.perf_counter()
        try:
            with meter.measure():
                receive()
        except Exception as exc:
            failures.append(f"receive raised {type(exc).__name__}: {str(exc)[:300]}")
        finally:
            wall, cpu = time.perf_counter() - t0, time.process_time() - cpu0
            stop()
        thread_ids = sorted({i["parent"] or i["msgid"] for i in items})
        canon = _canonical(frappe, items, thread_ids)
        failures += _check_ingest(frappe, "replies" if kind == "replies" else "new", size, items, canon,
                                  name.startswith("imap"))
        seen_by_msgid = {c["message_id"]: c["seen"] for c in canon["comms"]}
        extra["comm_seen_values"] = {
            flag: sorted({seen_by_msgid.get(i["msgid"]) for i in items if i["seen"] == (flag == "server_seen")}, key=str)
            for flag in ("server_seen", "server_unseen")
        }
    new_errors = frappe.db.count("Error Log") - errors_before
    if new_errors:
        titles = frappe.get_all("Error Log", fields=["method"], order_by="creation desc", limit=5, pluck="method")
        failures.append(f"{new_errors} Error Log rows: {titles}")
    counts_after = _all_table_counts(frappe)
    deltas = {t: counts_after[t] - counts_before.get(t, 0) for t in counts_after
              if counts_after[t] != counts_before.get(t, 0)}
    digest = hashlib.sha256(json.dumps(canon, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"wall_s": wall, "cpu_s": cpu, "sql_s": meter.seconds, "sql_count": meter.count,
            "top_sql": meter.top(), "ok": not failures, "failures": failures[:20], "digest": digest,
            "table_deltas": deltas, **extra}


def inside_trial(params: dict[str, Any]) -> dict[str, Any]:
    frappe = _connect()
    size = int(_meta(frappe, "size"))
    if size != int(params["size"]):
        raise SystemExit(f"Stack seeded for size {size}, trial asked for {params['size']}")
    for name in params["scenarios"]:
        _run_scenario(frappe, name, size, {**params, "batch": 1, "reads": 1})
    scenarios = {name: _run_scenario(frappe, name, size, params) for name in params["scenarios"]}
    _reset(frappe)
    counts = _all_table_counts(frappe)
    drift = {t: counts[t] - n for t, n in _meta(frappe, "counts").items() if counts.get(t) != n}
    return {"scenarios": scenarios, "post_reset_table_drift": drift,
            "frappe_version": frappe.__version__,
            "mariadb_version": frappe.db.sql("SELECT VERSION()")[0][0]}


def inside_profile(params: dict[str, Any]) -> dict[str, Any]:
    frappe = _connect()
    size = int(_meta(frappe, "size"))
    profiler = cProfile.Profile()
    profiler.enable()
    result = _run_scenario(frappe, params["scenarios"][0], size, params)
    profiler.disable()
    stats = pstats.Stats(profiler)
    stats.sort_stats("cumulative").print_stats(35)
    stats.sort_stats("tottime").print_stats(20)
    print(json.dumps({k: result[k] for k in ("wall_s", "sql_s", "sql_count", "top_sql", "ok", "failures")},
                     indent=2, default=str))
    return result


INSIDE: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "seed": inside_seed,
    "trial": inside_trial,
    "profile": inside_profile,
}


def cmd_inside(args: argparse.Namespace) -> None:
    result = INSIDE[args.action](json.loads(args.params))
    print("BENCH_RESULT " + json.dumps(result, default=str))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="export a revision and boot a disposable stack for it")
    p.add_argument("label")
    p.add_argument("--rev", default="HEAD")
    p.set_defaults(func=cmd_prepare)

    def sizes(raw: str) -> list[int]:
        return [int(s) for s in raw.split(",")]

    r = sub.add_parser("run", help="seed each size, then interleave trials across stacks")
    r.add_argument("--labels", type=lambda s: s.split(","), default=["before", "after"])
    r.add_argument("--sizes", type=sizes, default=[1000, 10000, 100000])
    r.add_argument("--trials", type=int, default=5)
    r.add_argument("--batch", type=int, default=100)
    r.add_argument("--reads", type=int, default=20)
    r.add_argument("--scenarios", type=lambda s: s.split(","), default=list(SCENARIOS))
    r.add_argument("--out", type=Path)
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("summarize", help="print medians and ranges for a run")
    s.add_argument("--out", type=Path)
    s.add_argument("--run-id")
    s.set_defaults(func=cmd_summarize)

    pr = sub.add_parser("profile", help="cProfile one scenario (not a reported number)")
    pr.add_argument("label")
    pr.add_argument("--size", type=int, default=10000)
    pr.add_argument("--scenario", choices=SCENARIOS, default="ingest_replies")
    pr.add_argument("--batch", type=int, default=100)
    pr.add_argument("--reads", type=int, default=20)
    pr.set_defaults(func=cmd_profile)

    d = sub.add_parser("down", help="remove stacks this script created")
    d.add_argument("label", nargs="?")
    d.add_argument("--all", action="store_true")
    d.set_defaults(func=cmd_down)

    i = sub.add_parser("inside")
    i.add_argument("action", choices=sorted(INSIDE))
    i.add_argument("params")
    i.set_defaults(func=cmd_inside)

    im = sub.add_parser("imap-server")
    im.add_argument("spool")
    im.set_defaults(func=cmd_imap_server)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
