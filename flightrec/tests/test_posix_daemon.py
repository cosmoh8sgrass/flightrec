"""Drives the Linux build of flightrec_daemon, flightrec_ctl and the simulators.

The daemon speaks the /dev/flightrec protocol over a UNIX socket on Linux
(transport_posix.cpp); these tests talk to it directly with that framing.

    FLIGHTREC_BUILD_DIR=build-ci python3 -m unittest -v flightrec/tests/test_posix_daemon.py
"""

from __future__ import annotations

import errno
import json
import os
import re
import resource
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "host"))
from mcap_reader_pure import read_mcap_file  # noqa: E402

BUILD_DIR = os.environ.get("FLIGHTREC_BUILD_DIR", "")

MAGIC = 0x46524543
OP_DEVCTL, OP_WRITE, OP_READ = 1, 2, 3
DCMD_REGISTER_CLIENT = 0x4601
DCMD_UNREGISTER_CLIENT = 0x4602
DCMD_REGISTER_SCHEMA = 0x4603
DCMD_REGISTER_CHANNEL = 0x4604
DCMD_SEAL_SNAPSHOT = 0x4606
DCMD_GET_STATS = 0x4607

# protocol.h layouts (little-endian, no padding)
REG_CLIENT = struct.Struct("<64sIIiI")
REG_SCHEMA = struct.Struct("<64s32sIHH4096s")
REG_CHANNEL = struct.Struct("<96s32sHH")
MSG_HDR = struct.Struct("<IHHIIQ")
SEAL_REQ = struct.Struct("<128s256s")
STATS = struct.Struct("<12Q256s256s")
STATS_FIELDS = ("messages_ingested", "messages_written", "bytes_written", "ring_drops",
                "active_clients", "crashed_clients", "fault_events", "snapshots_sealed")


def binary(name: str) -> str:
    path = Path(BUILD_DIR) / name
    if not path.is_file():
        raise AssertionError(f"{path} not found; build the repo into FLIGHTREC_BUILD_DIR first")
    return str(path)


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode()


class Conn:
    """One /dev/flightrec client connection, as flightrec/include/flightrec/client.hpp makes."""

    def __init__(self, sock_path: Path, timeout: float = 3.0) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(str(sock_path))

    def close(self) -> None:
        self.s.close()

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("daemon closed the connection")
            buf += chunk
        return buf

    def request(self, op: int, cmd: int, payload: bytes = b"") -> Tuple[int, bytes]:
        self.s.sendall(struct.pack("<4I", MAGIC, op, cmd, len(payload)) + payload)
        status, n = struct.unpack("<iI", self._recv(8))
        return status, self._recv(n) if n else b""

    def register(self, name: str, timeout_ms: int = 0, criticality: int = 1) -> int:
        status, _ = self.request(OP_DEVCTL, DCMD_REGISTER_CLIENT,
                                 REG_CLIENT.pack(name.encode(), criticality, timeout_ms, os.getpid(), 0))
        return status

    def channel(self, topic: str) -> int:
        status, body = self.request(
            OP_DEVCTL, DCMD_REGISTER_SCHEMA,
            REG_SCHEMA.pack(b"test.Json", b"jsonschema", 2, 0, 0, b"{}"))
        assert status == 0, status
        schema_id = REG_SCHEMA.unpack(body)[3]
        status, body = self.request(OP_DEVCTL, DCMD_REGISTER_CHANNEL,
                                    REG_CHANNEL.pack(topic.encode(), b"json", schema_id, 0))
        assert status == 0, status
        return REG_CHANNEL.unpack(body)[3]

    def publish(self, channel_id: int, seq: int, data: bytes) -> int:
        hdr = MSG_HDR.pack(MAGIC, 1, channel_id, seq, len(data), 0)
        status, _ = self.request(OP_WRITE, 0, hdr + data)
        return status

    def seal(self, reason: str) -> Tuple[int, str]:
        status, body = self.request(OP_DEVCTL, DCMD_SEAL_SNAPSHOT,
                                    SEAL_REQ.pack(reason.encode(), b""))
        return status, cstr(SEAL_REQ.unpack(body)[1]) if body else ""

    def stats(self) -> dict:
        status, body = self.request(OP_DEVCTL, DCMD_GET_STATS, bytes(STATS.size))
        assert status == 0, status
        return dict(zip(STATS_FIELDS, STATS.unpack(body)))

    def status_json(self) -> dict:
        status, body = self.request(OP_READ, 0)
        assert status == 0, status
        return json.loads(body)


class Daemon:
    def __init__(self, tmp: Path, *extra: str, sock: Optional[Path] = None,
                 out: Optional[Path] = None, preexec=None, env=None) -> None:
        self.sock = sock or tmp / "fr.sock"
        self.out = out or tmp / "out"
        self.log_path = tmp / f"daemon_{time.monotonic_ns()}.log"
        self._log = open(self.log_path, "w+")
        self.proc = subprocess.Popen(
            [binary("flightrec_daemon"), "--out-dir", str(self.out), "--device", str(self.sock),
             "--live-port", "0", *extra],
            stdout=self._log, stderr=subprocess.STDOUT, preexec_fn=preexec, env=env)

    def wait_ready(self) -> "Daemon":
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"daemon exited with {self.proc.returncode}:\n{self.text()}")
            if self.sock.exists():
                try:
                    Conn(self.sock).close()
                    return self
                except OSError:
                    pass
            time.sleep(0.05)
        raise AssertionError(f"daemon never served {self.sock}:\n{self.text()}")

    def exit_code_within(self, seconds: float) -> Optional[int]:
        try:
            return self.proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return None

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._log.close()
        return self.proc.returncode

    def text(self) -> str:
        return self.log_path.read_text(errors="replace")


def run(args: List[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


@unittest.skipUnless(BUILD_DIR and sys.platform.startswith("linux"),
                     "set FLIGHTREC_BUILD_DIR to a Linux build directory")
class PosixDaemonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="frd_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.daemons: List[Daemon] = []
        self.addCleanup(lambda: [d.stop() for d in self.daemons])

    def start(self, *extra: str, **kw) -> Daemon:
        d = Daemon(self.tmp, *extra, **kw)
        self.daemons.append(d)
        return d

    def test_second_daemon_refuses_a_live_socket(self) -> None:
        first = self.start().wait_ready()
        second = self.start(out=self.tmp / "out2")
        rc = second.exit_code_within(5)
        self.assertIsNotNone(rc, "second daemon took over the first one's socket")
        self.assertNotEqual(rc, 0)
        self.assertIn("already serving", second.text())
        # It recorded nothing, so it must not leave a recording or claim a clean run.
        self.assertEqual(list((self.tmp / "out2").glob("*.mcap")), [])
        self.assertNotIn("Clean shutdown", second.text())
        conn = Conn(first.sock)
        self.assertEqual(conn.status_json()["device"], "/dev/flightrec")
        conn.close()
        self.assertEqual(first.stop(), 0)

    def test_socket_path_longer_than_sun_path_is_rejected(self) -> None:
        d = self.start(sock=self.tmp / ("s" * 120))
        self.assertEqual(d.exit_code_within(5), 1, d.text())
        self.assertIn("longer than", d.text())
        self.assertEqual(list(d.out.glob("*.mcap")), [])

    def test_unknown_request_gets_a_reply(self) -> None:
        conn = Conn(self.start().wait_ready().sock)
        status, _ = conn.request(9, 0)  # not DEVCTL/WRITE/READ: used to get no reply at all
        self.assertEqual(status, errno.EINVAL)
        conn.close()

    def test_second_registration_on_one_connection_is_refused(self) -> None:
        conn = Conn(self.start().wait_ready().sock)
        self.assertEqual(conn.register("first"), 0)
        self.assertEqual(conn.register("second"), errno.EALREADY)
        self.assertEqual(conn.stats()["active_clients"], 1)
        conn.close()

    def test_finished_sessions_are_joined(self) -> None:
        d = self.start().wait_ready()

        def vm_kib() -> int:
            for line in Path(f"/proc/{d.proc.pid}/status").read_text().splitlines():
                if line.startswith("VmSize:"):
                    return int(line.split()[1])
            raise AssertionError("no VmSize")

        def sessions(n: int) -> None:
            for _ in range(n):
                conn = Conn(d.sock)
                conn.status_json()
                conn.close()
            time.sleep(0.5)

        sessions(20)  # warm up glibc's per-thread arena and stack cache
        before = vm_kib()
        sessions(100)
        # An unjoined thread keeps its stack (8 MiB by default): 100 of them is ~800 MiB.
        self.assertLess(vm_kib() - before, 128 * 1024)

    def test_restarted_daemon_keeps_earlier_recordings(self) -> None:
        first = self.start().wait_ready()
        conn = Conn(first.sock)
        ch = conn.channel("/test")
        self.assertEqual(conn.publish(ch, 0, b'{"n":1}'), 0)
        status, snap1 = conn.seal("manual")
        conn.close()
        self.assertEqual(status, 0)
        self.assertEqual(first.stop(), 0)
        live1 = sorted(first.out.glob("flightrec_live_*.mcap"))
        self.assertEqual(len(live1), 1)
        before = {p: p.read_bytes() for p in (Path(snap1), live1[0])}

        second = self.start().wait_ready()  # same --out-dir, usually within the same second
        conn = Conn(second.sock)
        status, snap2 = conn.seal("manual")
        conn.close()
        self.assertEqual(status, 0)
        self.assertEqual(second.stop(), 0)
        self.assertNotEqual(snap2, snap1)
        self.assertEqual(len(list(second.out.glob("flightrec_live_*.mcap"))), 2)
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data, f"{path.name} was overwritten")
        self.assertTrue(read_mcap_file(live1[0]).has_valid_footer)

    @unittest.skipIf(os.geteuid() == 0, "root ignores the read-only directory")
    def test_failed_seal_is_reported(self) -> None:
        d = self.start().wait_ready()
        d.out.chmod(0o555)
        self.addCleanup(d.out.chmod, 0o755)
        res = run([binary("flightrec_ctl"), "--device", str(d.sock), "seal", "x"])
        self.assertNotEqual(res.returncode, 0, res.stdout)
        self.assertIn("could not write the snapshot", res.stderr)
        # The live file was opened before the chmod and is still being written.
        res = run([binary("flightrec_ctl"), "--device", str(d.sock), "status"])
        self.assertIn("Recording         : OK", res.stdout)
        conn = Conn(d.sock)
        self.assertEqual(conn.stats()["snapshots_sealed"], 0)
        conn.close()

    def test_a_seal_that_fails_midway_leaves_no_incident_file(self) -> None:
        limit = 64 * 1024

        def cap_file_size() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        d = self.start(preexec=cap_file_size).wait_ready()
        conn = Conn(d.sock)
        self.assertEqual(conn.register("bulk"), 0)
        ch = conn.channel("/bulk")
        blob = json.dumps({"pad": "x" * 2000}).encode()
        for seq in range(100):  # ~200 KB of pre-trigger history: the snapshot hits the limit
            self.assertEqual(conn.publish(ch, seq, blob), 0)
        status, path = conn.seal("manual")
        conn.close()
        self.assertEqual((status, path), (0, ""))
        # A half-written file under the final name would pass for a sealed incident.
        names = sorted(p.name for p in d.out.iterdir() if p.name.startswith("incident_"))
        self.assertEqual(names, ["incident_001_manual.mcap.partial"])
        self.assertEqual(d.stop(), 0)

    def test_file_size_limit_is_reported_not_fatal(self) -> None:
        limit = 64 * 1024

        def cap_file_size() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        d = self.start(preexec=cap_file_size).wait_ready()
        conn = Conn(d.sock)
        self.assertEqual(conn.register("bulk"), 0)  # unregistered writers are rate-limited
        ch = conn.channel("/bulk")
        blob = json.dumps({"pad": "x" * 2000}).encode()
        for seq in range(200):  # ~400 KB, well past the limit
            conn.publish(ch, seq, blob)
        deadline = time.monotonic() + 5
        while not conn.status_json()["recording_error"] and time.monotonic() < deadline:
            time.sleep(0.1)
        error = conn.status_json()["recording_error"]
        self.assertTrue(error)
        conn.close()
        res = run([binary("flightrec_ctl"), "--device", str(d.sock), "status"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"Recording         : FAILED ({error})", res.stdout)
        self.assertEqual(d.stop(), 0, "the daemon must survive a full disk / size limit")
        self.assertIn("recording is incomplete", d.text())

    def test_snapshot_limit_deletes_oldest_but_keeps_the_newest_crash(self) -> None:
        d = self.start("--max-snapshots", "3").wait_ready()
        victim = Conn(d.sock)
        self.assertEqual(victim.register("victim"), 0)
        victim.close()  # no graceful close: the daemon seals a crash snapshot
        conn = Conn(d.sock)
        deadline = time.monotonic() + 5
        while conn.stats()["snapshots_sealed"] < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        for _ in range(5):
            status, _ = conn.seal("manual")
            self.assertEqual(status, 0)
        self.assertEqual(conn.status_json()["snapshots_deleted"], 3)
        conn.close()
        self.assertEqual(d.stop(), 0)
        self.assertEqual(sorted(p.name for p in d.out.glob("incident_*.mcap")),
                         ["incident_001_crash_victim.mcap", "incident_005_manual.mcap",
                          "incident_006_manual.mcap"])
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        logs = [json.loads(m.data)["message"] for m in live.messages
                if topic[m.channel_id] == "/flightrec/logs"]
        self.assertIn("Snapshot limit: deleted incident_002_manual.mcap", logs)

    def test_snapshot_size_limit_counts_files_from_earlier_runs(self) -> None:
        out = self.tmp / "out"
        out.mkdir()
        (out / "incident_041_manual.mcap").write_bytes(b"\0" * (2 * 1024 * 1024))
        d = self.start("--max-snapshot-mb", "1").wait_ready()
        conn = Conn(d.sock)
        status, snap = conn.seal("manual")
        conn.close()
        self.assertEqual(status, 0)
        # Numbering continues after the old file, so the new one is never taken for the oldest.
        self.assertEqual(Path(snap).name, "incident_042_manual.mcap")
        self.assertEqual([p.name for p in out.glob("incident_*.mcap")], ["incident_042_manual.mcap"])
        self.assertEqual(d.stop(), 0)

    def test_untrusted_flood_is_refused_but_the_controller_is_not(self) -> None:
        d = self.start("--untrusted-rate-limit", "50").wait_ready()
        planner, ctrl = Conn(d.sock), Conn(d.sock)
        self.assertEqual(planner.register("planner", criticality=3), 0)  # UNTRUSTED_AI
        self.assertEqual(ctrl.register("ctrl", criticality=2), 0)        # SAFETY_CTRL
        ch_p, ch_c = planner.channel("/planner/trace"), ctrl.channel("/vehicle/telemetry")
        flood = [planner.publish(ch_p, seq, b'{"t":1}') for seq in range(300)]
        accepted = flood.count(0)
        self.assertEqual(set(flood), {0, errno.EAGAIN})
        self.assertLess(accepted, 100, "about one second's worth (50) plus refill")
        self.assertEqual([ctrl.publish(ch_c, seq, b'{"t":1}') for seq in range(300)], [0] * 300)
        self.assertEqual(ctrl.status_json()["throttled_messages"], 300 - accepted)
        res = run([binary("flightrec_ctl"), "--device", str(d.sock), "status"])
        self.assertIn(f"Throttled msgs    : {300 - accepted} ", res.stdout)
        planner.close()
        ctrl.close()
        self.assertEqual(d.stop(), 0)
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        logs = [json.loads(m.data)["message"] for m in live.messages if topic[m.channel_id] == "/flightrec/logs"]
        self.assertTrue(any("Refusing messages from 'planner'" in m for m in logs), logs)

    def test_stopping_the_recorder_does_not_report_its_clients_as_crashed(self) -> None:
        d = self.start().wait_ready()
        ctrl = Conn(d.sock)
        self.addCleanup(ctrl.close)
        self.assertEqual(ctrl.register("ctrl", timeout_ms=2000, criticality=2), 0)
        self.assertEqual(d.stop(), 0)  # Ctrl-C while the controller is still connected
        self.assertNotIn("CRASH DETECTED", d.text())
        self.assertEqual([p.name for p in d.out.glob("incident_*.mcap")], [])
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        self.assertEqual([m for m in live.messages if topic[m.channel_id] == "/flightrec/faults"], [])
        logs = [json.loads(m.data)["message"] for m in live.messages if topic[m.channel_id] == "/flightrec/logs"]
        self.assertTrue(any("still connected when the recorder stopped" in m for m in logs), logs)

    def test_frames_the_recorder_cannot_write_are_refused_not_counted(self) -> None:
        d = self.start().wait_ready()
        conn = Conn(d.sock)
        self.addCleanup(conn.close)
        self.assertEqual(conn.register("sensor"), 0)
        ch = conn.channel("/ok")
        before = conn.stats()["messages_ingested"]
        self.assertEqual(conn.publish(999, 0, b'{"t":1}'), errno.EINVAL)  # never registered
        newer = MSG_HDR.pack(MAGIC, 2, ch, 0, 7, 0) + b'{"t":1}'  # a later wire version
        self.assertEqual(conn.request(OP_WRITE, 0, newer)[0], errno.EPROTO)
        self.assertEqual(conn.stats()["messages_ingested"], before)
        # A channel whose schema was never registered would have every message dropped.
        status, body = conn.request(OP_DEVCTL, DCMD_REGISTER_CHANNEL,
                                    REG_CHANNEL.pack(b"/no_schema", b"json", 77, 0))
        self.assertEqual((status, REG_CHANNEL.unpack(body)[3]), (0, 0))
        self.assertEqual(conn.publish(ch, 0, b'{"t":1}'), 0)

    def test_faults_while_a_snapshot_waits_are_merged_into_it(self) -> None:
        d = self.start("--posttrigger-ms", "1500").wait_ready()
        for n in range(5):  # a client faulting in a loop
            res = run([binary("flightrec_ctl"), "--device", str(d.sock), "fault", "looper", f"try {n}"])
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(d.stop(), 0)  # seals what is still waiting
        snaps = sorted(d.out.glob("incident_*.mcap"))
        self.assertEqual([p.name for p in snaps], ["incident_001_fault_looper.mcap"])
        snap = read_mcap_file(snaps[0])
        incident = next(m for m in snap.metadata if m.name == "qnx.flightrec.incident")
        self.assertEqual(incident.metadata["triggers"], "5")
        topic = {cid: ch.topic for cid, ch in snap.channels.items()}
        faults = [json.loads(m.data)["reason"] for m in snap.messages if topic[m.channel_id] == "/flightrec/faults"]
        self.assertEqual(faults, [f"try {n}" for n in range(5)])

    def test_a_client_that_unregistered_is_not_watched_any_more(self) -> None:
        d = self.start().wait_ready()
        ctrl = Conn(d.sock)
        self.addCleanup(ctrl.close)
        self.assertEqual(ctrl.register("ctrl", timeout_ms=300, criticality=2), 0)
        self.assertEqual(ctrl.request(OP_DEVCTL, DCMD_UNREGISTER_CLIENT)[0], 0)
        time.sleep(1.0)  # still connected, shutting down slowly, no more heartbeats
        ctrl.close()
        self.assertEqual(d.stop(), 0)
        self.assertNotIn("WATCHDOG TIMEOUT", d.text())
        self.assertEqual([p.name for p in d.out.glob("incident_*.mcap")], [])

    def test_a_throttled_planner_can_still_log_its_crash_report(self) -> None:
        d = self.start("--untrusted-rate-limit", "50").wait_ready()
        planner = Conn(d.sock)
        self.assertEqual(planner.register("planner", criticality=3), 0)  # UNTRUSTED_AI
        trace, logs = planner.channel("/planner/trace"), planner.channel("/flightrec/logs")
        flood = [planner.publish(trace, seq, b'{"t":1}') for seq in range(300)]
        self.assertEqual(flood[-1], errno.EAGAIN)
        # What sanitizer_report.hpp sends from the ASan callback just before the process dies.
        report = b'{"level":5,"name":"planner","message":"ERROR: AddressSanitizer: heap-buffer-overflow"}'
        self.assertEqual(planner.publish(logs, 0, report), 0)
        self.assertEqual(planner.publish(trace, 300, b'{"t":1}'), errno.EAGAIN)  # the trace stays throttled
        planner.close()
        self.assertEqual(d.stop(), 0)
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        self.assertTrue(any(m.data == report for m in live.messages))

    def test_connections_that_never_register_share_the_untrusted_limit(self) -> None:
        d = self.start("--untrusted-rate-limit", "50").wait_ready()
        anon_a, anon_b, sensor = Conn(d.sock), Conn(d.sock), Conn(d.sock)
        self.assertEqual(sensor.register("sensor", criticality=1), 0)  # SENSOR
        ch_a, ch_b, ch_s = anon_a.channel("/anon/a"), anon_b.channel("/anon/b"), sensor.channel("/sensor")
        flood = []
        for seq in range(150):  # a second connection must not get a second budget
            flood += [anon_a.publish(ch_a, seq, b'{"t":1}'), anon_b.publish(ch_b, seq, b'{"t":1}')]
        accepted = flood.count(0)
        self.assertEqual(set(flood), {0, errno.EAGAIN})
        self.assertLess(accepted, 100, "about one second's worth (50) plus refill, for both together")
        self.assertEqual([sensor.publish(ch_s, seq, b'{"t":1}') for seq in range(300)], [0] * 300)
        for c in (anon_a, anon_b, sensor):
            c.close()
        self.assertEqual(d.stop(), 0)
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        logs = [json.loads(m.data)["message"] for m in live.messages if topic[m.channel_id] == "/flightrec/logs"]
        self.assertTrue(any("never registered" in m for m in logs), logs)

    def test_planner_flood_cannot_push_the_controller_out_of_the_history(self) -> None:
        d = self.start().wait_ready()  # default --untrusted-rate-limit 200
        port = str(free_port(socket.SOCK_DGRAM))
        veh = subprocess.Popen([binary("veh_ctrl"), "--device", str(d.sock), "--udp-port", port,
                                "--duration-ms", "5000"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: veh.poll() is None and (veh.kill(), veh.wait()))
        planner = subprocess.Popen([binary("ai_planner"), "--device", str(d.sock), "--udp-port", port,
                                    "--fault-mode", "flood", "--fault-after-ms", "300", "--duration-ms", "4000"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: planner.poll() is None and (planner.kill(), planner.wait()))
        time.sleep(2.5)  # mid-flood
        conn = Conn(d.sock)
        status, snap = conn.seal("mid_flood")
        conn.close()
        self.assertEqual(status, 0)
        out, _ = planner.communicate(timeout=15)
        self.assertEqual(planner.returncode, 0, out)
        m = re.search(r"Flood: tried (\d+) trace messages .*refused (\d+)", out)
        self.assertIsNotNone(m, out)
        tried, refused = int(m.group(1)), int(m.group(2))
        self.assertGreater(refused, tried // 2, out)
        veh_out, _ = veh.communicate(timeout=15)
        self.assertEqual(veh.returncode, 0, veh_out)

        snapshot = read_mcap_file(snap)
        topic = {cid: ch.topic for cid, ch in snapshot.channels.items()}
        telem = sum(1 for msg in snapshot.messages if topic[msg.channel_id] == "/vehicle/telemetry")
        # 1200 slots: unthrottled, the flood fills them in tens of milliseconds.
        self.assertGreaterEqual(telem, 20, "the controller's last second is missing from the snapshot")

    def test_ctl_reports_usage_errors_without_a_daemon(self) -> None:
        ctl = binary("flightrec_ctl")
        nowhere = str(self.tmp / "none.sock")
        res = run([ctl, "--device", nowhere, "stauts"])
        self.assertEqual(res.returncode, 2)
        self.assertIn("Unknown command: stauts", res.stderr)
        self.assertEqual(run([ctl, "--device", nowhere, "fault", "only_source"]).returncode, 2)
        self.assertEqual(run([ctl, "--help"]).returncode, 0)
        for args in (["watch", "fast"], ["watch", "100", "extra"], ["status", "now"],
                     ["seal", "a", "b"], ["status", "--devcie", nowhere], ["status", "--device"]):
            with self.subTest(args=args):
                res = run([ctl, "--device", nowhere, *args])
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)

    def test_ctl_takes_the_device_after_the_command_too(self) -> None:
        d = self.start(sock=self.tmp / "other.sock").wait_ready()
        res = run([binary("flightrec_ctl"), "status", "--device", str(d.sock)])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Recording         : OK", res.stdout)

    def test_binaries_reject_unknown_options(self) -> None:
        for name in ("flightrec_daemon", "veh_ctrl", "perception_sim", "ai_planner", "cpu_load"):
            with self.subTest(name=name):
                res = run([binary(name), "--duraton-ms", "100"])
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("--duraton-ms", res.stderr)
        res = run([binary("ai_planner"), "--fault-mode", "sequense"])
        self.assertEqual(res.returncode, 2)
        self.assertIn("sequense", res.stderr)
        res = run([binary("flightrec_daemon"), "--pretrigger", "0"])
        self.assertEqual(res.returncode, 2)
        for bad in ("-1", "3x", ""):
            res = run([binary("flightrec_daemon"), "--max-snapshots", bad])
            self.assertEqual(res.returncode, 2, bad)
        # atoi() ran these with 3 s, 0, port 0 or priority 0 instead of refusing them.
        for name, opt, bad in (("flightrec_daemon", "--posttrigger-ms", "2s"),
                               ("flightrec_daemon", "--ipc-prio", "high"),
                               ("flightrec_daemon", "--live-port", "98x"),
                               ("veh_ctrl", "--duration-ms", "3s"),
                               ("veh_ctrl", "--udp-port", "port"),
                               ("ai_planner", "--fault-after-ms", "soon"),
                               ("perception_sim", "--duration-ms", "-5"),
                               ("cpu_load", "--threads", "all")):
            with self.subTest(name=name, opt=opt, bad=bad):
                res = run([binary(name), opt, bad], timeout=5)
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn(opt, res.stderr)

    def test_taken_udp_port_is_a_startup_error(self) -> None:
        d = self.start().wait_ready()
        port = str(free_port(socket.SOCK_DGRAM))
        args = [binary("veh_ctrl"), "--device", str(d.sock), "--udp-port", port, "--duration-ms", "8000"]
        first = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (first.kill(), first.wait()))
        time.sleep(1.0)  # connect, register, bind (its stdout is block-buffered in a pipe)
        self.assertIsNone(first.poll(), "the first veh_ctrl should still be running")
        second = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, _ = second.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            second.kill()
            second.communicate()
            self.fail("a second veh_ctrl bound the same UDP port and took part of the commands")
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("UDP bind", out)

    def test_a_planner_flipping_between_safe_and_unsafe_commands_is_one_breach(self) -> None:
        d = self.start().wait_ready()
        port = free_port(socket.SOCK_DGRAM)
        veh = subprocess.Popen(
            [binary("veh_ctrl"), "--device", str(d.sock), "--udp-port", str(port), "--duration-ms", "2500"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: veh.poll() is None and (veh.kill(), veh.wait()))
        cmd = struct.Struct("<IIQddd")
        seq = 0
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            while veh.poll() is None and seq < 200:  # 30 m/s, 5 m/s, 30 m/s, ... at 20 Hz
                speed = 30.0 if seq % 2 == 0 else 5.0
                udp.sendto(cmd.pack(0x4149434D, seq, time.time_ns(), speed, 0.0, 0.9), ("127.0.0.1", port))
                seq += 1
                time.sleep(0.05)
        out, _ = veh.communicate(timeout=10)
        self.assertEqual(veh.returncode, 0, out)
        self.assertEqual(d.stop(), 0)
        self.assertEqual([p.name for p in d.out.glob("incident_*.mcap")], ["incident_001_fault_veh_ctrl.mcap"])
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        telem = [json.loads(m.data) for m in live.messages if topic[m.channel_id] == "/vehicle/telemetry"]
        self.assertGreater(sum(t["safety_mode"] == "ENVELOPE_CLAMP" for t in telem), 5)  # still clamped every time

    def test_controller_holds_until_the_planner_and_reports_loop_timing(self) -> None:
        d = self.start().wait_ready()
        port = free_port(socket.SOCK_DGRAM)
        veh = subprocess.Popen(
            [binary("veh_ctrl"), "--device", str(d.sock), "--udp-port", str(port), "--duration-ms", "3000"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: veh.poll() is None and (veh.kill(), veh.wait()))
        time.sleep(1.5)  # no planner yet: the vehicle must not move
        cmd = struct.Struct("<IIQddd")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            for seq in range(10):  # a planner at 20 Hz for 0.5 s, then gone
                udp.sendto(cmd.pack(0x4149434D, seq, time.time_ns(), 5.0, 0.0, 0.9), ("127.0.0.1", port))
                time.sleep(0.05)
        out, _ = veh.communicate(timeout=10)
        self.assertEqual(veh.returncode, 0, out)
        self.assertEqual(d.stop(), 0)
        self.assertRegex(out, r"Control loop: \d+ ticks at 20 Hz, wake-up jitter p50=\d+ p99=\d+ max=\d+ us; "
                              r"/dev/flightrec logging p50=\d+ p99=\d+ max=\d+ us per tick; \d+ overruns")
        # Timing numbers are only comparable when it is known which scheduler ran them.
        self.assertRegex(out, r"Scheduling: (SCHED_FIFO priority 24|normal priority \(SCHED_FIFO 24 refused: .+\))")

        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        telem = [json.loads(m.data) for m in sorted(live.messages, key=lambda m: m.log_time)
                 if topic[m.channel_id] == "/vehicle/telemetry"]
        waiting = [t for t in telem if t["safety_mode"] == "AWAIT_PLANNER"]
        self.assertGreaterEqual(len(waiting), 20, "about 1.5 s of ticks before the first command")
        self.assertEqual(telem[0]["safety_mode"], "AWAIT_PLANNER")
        self.assertTrue(all(t["speed_mps"] == 0.0 for t in waiting), waiting[:3])
        self.assertTrue(any(t["speed_mps"] > 0.0 for t in telem), "the first command must release the hold")
        self.assertIn("SAFE_STOP_FALLBACK", {t["safety_mode"] for t in telem}, "planner went silent")
        for t in telem:
            self.assertIsInstance(t["loop_jitter_us"], int)
            self.assertIsInstance(t["log_cost_us"], int)
            self.assertIsInstance(t["loop_overruns"], int)
        faults = [json.loads(m.data) for m in live.messages if topic[m.channel_id] == "/flightrec/faults"]
        self.assertEqual([f["fault_kind"] for f in faults], ["HEARTBEAT_TIMEOUT"],
                         "waiting for a planner that has not started is not a fault")

    def test_controller_survives_a_recorder_crash_and_reconnects(self) -> None:
        first = self.start().wait_ready()
        port = free_port(socket.SOCK_DGRAM)
        veh = subprocess.Popen(
            [binary("veh_ctrl"), "--device", str(first.sock), "--udp-port", str(port),
             "--duration-ms", "6000"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: veh.poll() is None and (veh.kill(), veh.wait()))
        time.sleep(1.5)
        first.proc.kill()  # SIGKILL: no chance to say goodbye to its clients
        first.proc.wait()
        time.sleep(1.0)
        self.assertIsNone(veh.poll(), "the controller must keep running without its black box")
        second = self.start().wait_ready()  # same socket and --out-dir
        out, _ = veh.communicate(timeout=15)
        self.assertEqual(veh.returncode, 0, out)
        self.assertEqual(second.stop(), 0)
        self.assertIn("black box offline", out)
        self.assertRegex(out, r"/dev/flightrec back after \d+ ms; \d+ ticks were not recorded")

        live = read_mcap_file(max(second.out.glob("flightrec_live_*.mcap")))
        topic = {cid: ch.topic for cid, ch in live.channels.items()}
        telem = [json.loads(m.data) for m in live.messages if topic[m.channel_id] == "/vehicle/telemetry"]
        self.assertGreater(len(telem), 20, "the controller never re-registered with the new daemon")
        self.assertEqual({t["blackbox_gaps"] for t in telem}, {1})
        self.assertTrue(all(t["blackbox_unrecorded_ticks"] >= 15 for t in telem), telem[0])

    def test_killed_recorder_loses_at_most_the_flush_interval_and_is_recoverable(self) -> None:
        d = self.start().wait_ready()  # default --flush-ms 500
        quiet = Conn(d.sock)
        self.addCleanup(quiet.close)
        self.assertEqual(quiet.register("quiet_sensor"), 0)
        ch = quiet.channel("/quiet/heartbeat")
        # 10 Hz for 3 s is a few KiB: a 64 KiB chunk would not fill for minutes.
        for seq in range(1, 31):
            self.assertEqual(quiet.publish(ch, seq, json.dumps({"seq": seq}).encode()), 0)
            time.sleep(0.1)
        killed_ns = time.time_ns()
        d.proc.kill()  # SIGKILL: no DataEnd, summary or Footer gets written
        d.proc.wait()
        live = max(d.out.glob("flightrec_live_*.mcap"))
        info = binary("qnx_mcap_info")
        self.assertEqual(run([info, "--verify-crc", str(live)]).returncode, 1,
                         "a file without a Footer must not pass verification")

        recovered = self.tmp / "recovered.mcap"
        res = run([info, "--recover", str(recovered), str(live)])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        check = run([info, "--verify-crc", str(recovered)])
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

        parsed = read_mcap_file(recovered)
        self.assertTrue(parsed.has_valid_footer)
        prov = {m.name: m.metadata for m in parsed.metadata}["flightrec_recovery"]
        self.assertEqual(prov["source_had_footer"], "false")
        topic = {cid: ch.topic for cid, ch in parsed.channels.items()}
        beats = [m for m in parsed.messages if topic[m.channel_id] == "/quiet/heartbeat"]
        self.assertGreaterEqual(len(beats), 20, res.stdout)
        # 500 ms flush interval + the writer's 20 ms wake-up + scheduling slack.
        gap_ms = (killed_ns - max(m.log_time for m in beats)) / 1e6
        self.assertLess(gap_ms, 1000, f"the last {gap_ms:.0f} ms before the kill were lost")

    def test_a_slow_disk_does_not_add_its_sync_time_to_the_flush_interval(self) -> None:
        cc = shutil.which("cc")
        if cc is None:
            self.skipTest("needs a C compiler to build the slow-fsync shim")
        shim = self.tmp / "slow_fsync.so"
        source = Path(__file__).with_name("slow_fsync.c")
        built = run([cc, "-shared", "-fPIC", "-o", str(shim), str(source), "-ldl"])
        self.assertEqual(built.returncode, 0, built.stderr)
        # Every fsync() takes as long as the flush interval. The recording goes to RAM where
        # there is some, so the only sync delay is the one set here.
        shm = Path("/dev/shm")
        out = Path(tempfile.mkdtemp(prefix="frd_", dir=shm if shm.is_dir() else None))
        self.addCleanup(shutil.rmtree, out, True)
        d = self.start("--flush-ms", "500", out=out,
                       env={**os.environ, "LD_PRELOAD": str(shim), "SLOW_FSYNC_MS": "500"}).wait_ready()
        quiet = Conn(d.sock)
        self.addCleanup(quiet.close)
        self.assertEqual(quiet.register("quiet_sensor"), 0)
        ch = quiet.channel("/quiet/heartbeat")
        end = time.monotonic() + 6.0
        seq = 0
        while time.monotonic() < end:
            seq += 1
            self.assertEqual(quiet.publish(ch, seq, json.dumps({"seq": seq}).encode()), 0)
            time.sleep(0.05)
        self.assertEqual(d.stop(), 0, d.text())
        live = read_mcap_file(max(out.glob("flightrec_live_*.mcap")))
        # A message that waited out the last sync is already old, so the next chunk is due
        # about 0.55 s after the last one: 10 or 11 in 6 s. Counting its age from the end of
        # the sync instead makes that 1.02 s, 6 or 7 chunks, and twice the loss on a kill.
        self.assertGreaterEqual(live.statistics.chunk_count, 9,
                                f"{live.statistics.chunk_count} chunks written in 6 s")

    def test_compression_label_matches_the_file(self) -> None:
        bad = self.start("--compression", "lz5", sock=self.tmp / "bad.sock", out=self.tmp / "bad")
        self.assertEqual(bad.exit_code_within(5), 1)
        self.assertIn("unknown compression", bad.text())

        d = self.start("--compression", "lz4")
        rc = d.exit_code_within(1)
        if rc is not None:  # a build without LZ4 must say so instead of mislabelling
            self.assertEqual(rc, 1, d.text())
            self.assertIn("no LZ4 support", d.text())
            return
        d.wait_ready()
        conn = Conn(d.sock)
        self.assertEqual(conn.register("bulk"), 0)  # unregistered writers are rate-limited
        ch = conn.channel("/c")
        for seq in range(300):
            conn.publish(ch, seq, json.dumps({"seq": seq, "pad": "abc" * 100}).encode())
        conn.close()
        self.assertEqual(d.stop(), 0)
        live = read_mcap_file(next(d.out.glob("flightrec_live_*.mcap")))
        session = next(m for m in live.metadata if m.name == "qnx.flightrec.session")
        self.assertEqual(session.metadata["compression"], "lz4")
        self.assertEqual(live.compression_codecs, ["lz4"])

    def test_a_taken_live_mirror_port_is_reported(self) -> None:
        taken = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(taken.close)
        taken.bind(("0.0.0.0", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        d = self.start("--live-port", str(port)).wait_ready()  # still records
        self.assertEqual(d.stop(), 0)
        self.assertIn(f"Live mirror NOT running: tcp port {port}:", d.text())

    def test_live_mirror_keeps_one_message_per_line(self) -> None:
        port = free_port()
        d = self.start("--live-port", str(port)).wait_ready()
        # `--live-port 0` from Daemon is overridden by the later flag.
        mirror = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.addCleanup(mirror.close)
        conn = Conn(d.sock)
        ch = conn.channel("/inject")
        forged = b'{"type":"schema","id":999,"name":"forged","encoding":"x","data":""}'
        self.assertEqual(conn.publish(ch, 0, b'{"ok":true}\n' + forged), 0)
        conn.close()
        buf = b""
        deadline = time.monotonic() + 3
        while b"forged" not in buf and time.monotonic() < deadline:
            try:
                buf += mirror.recv(65536)
            except socket.timeout:
                break
        self.assertIn(b"forged", buf)
        for line in buf.split(b"\n"):
            if b"forged" in line:
                self.assertTrue(line.startswith(b'{"type":"message"'), line)


@unittest.skipUnless(BUILD_DIR and sys.platform.startswith("linux") and shutil.which("addr2line")
                     and shutil.which("nm"), "needs a Linux build in FLIGHTREC_BUILD_DIR and binutils")
class SymbolizeTests(unittest.TestCase):
    def test_qnx_style_frames_resolve_to_the_faulting_source(self) -> None:
        exe = Path(BUILD_DIR) / "ai_planner_asan"
        if not exe.is_file():
            self.skipTest("this build has no ai_planner_asan")
        from ai_postmortem import attach_source, parse_sanitizer_report, symbolize_report

        syms = run(["nm", "-C", "--defined-only", str(exe)]).stdout.splitlines()
        addr = next(int(ln.split()[0], 16) for ln in syms if ln.endswith("trigger_heap_overflow(char const*)"))
        # On QNX, ASan prints frames as module+offset; built from this binary's own offsets.
        report = (
            "==7==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x1 at pc 0x2 bp 0x3 sp 0x4\n"
            "WRITE of size 21 at 0x1 thread T0\n"
            "    #0 0x10 (/usr/lib/libasan.so.8+0x4a6b3)\n"
            f"    #1 0x20 (/tmp/qnx_mcap/ai_planner_asan+{hex(addr + 0x10)})\n"
            "0x1 is located 0 bytes to the right of 20-byte region [0x0,0x14)\n"
            "allocated by thread T0 here:\n"
            "    #0 0x30 (/usr/lib/libasan.so.8+0xe4d1)\n"
            f"    #1 0x40 (/tmp/qnx_mcap/ai_planner_asan+{hex(addr + 0x8)})\n"
        )
        rep = parse_sanitizer_report(report, "x86_64")
        assert rep is not None
        self.assertEqual(rep["symbolize"]["lookup_offsets"], [hex(addr + 0xF), hex(addr + 0x7)])
        self.assertIsNone(symbolize_report(rep, BUILD_DIR, "addr2line"))
        self.assertRegex(rep["top_frame"], r"^trigger_heap_overflow at ai_planner\.cpp:\d+$")
        self.assertRegex(rep["alloc_frame"], r"^trigger_heap_overflow at ai_planner\.cpp:\d+$")
        self.assertEqual(rep["symbolized_by"], "addr2line on ai_planner_asan")
        attach_source(rep, REPO)
        self.assertEqual(rep["code"]["file"], "flightrec/sim/ai_planner.cpp")
        self.assertEqual(rep["code"]["function"], "trigger_heap_overflow")

        self.assertIn("not found", symbolize_report(dict(rep), self.id(), "addr2line"))


if __name__ == "__main__":
    unittest.main()
