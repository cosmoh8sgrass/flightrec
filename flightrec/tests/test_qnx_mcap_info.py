"""qnx_mcap_info (ports/mcap/tools) on MCAP files with known damage.

    FLIGHTREC_BUILD_DIR=build-ci python3 -m unittest -v flightrec/tests/test_qnx_mcap_info.py
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from host.tests.test_mcap_and_analyzer import _telemetry, build_mcap  # noqa: E402

BUILD_DIR = os.environ.get("FLIGHTREC_BUILD_DIR", "")
ONE_CHUNK = [[_telemetry(0.0, 5.0, 5.0), _telemetry(0.1, 5.1, 5.0)]]
THREE_CHUNKS = [[_telemetry(t, 5.0, 5.0), _telemetry(t + 0.05, 5.0, 5.0)] for t in (0.0, 0.1, 0.2)]


def cut_before_data_end(data: bytes) -> bytes:
    """What a recorder killed between chunks leaves: no DataEnd, summary or Footer."""
    pos = data.rfind(b"\x0f" + struct.pack("<Q", 4))
    assert pos > 0
    return data[:pos]


@unittest.skipUnless(BUILD_DIR and sys.platform.startswith("linux"),
                     "set FLIGHTREC_BUILD_DIR to a Linux build directory")
class QnxMcapInfoTests(unittest.TestCase):
    def info(self, data: bytes, *args: str) -> subprocess.CompletedProcess:
        tool = Path(BUILD_DIR) / "qnx_mcap_info"
        self.assertTrue(tool.is_file(), f"{tool} not found")
        fd, name = tempfile.mkstemp(suffix=".mcap")
        os.close(fd)
        self.addCleanup(os.unlink, name)
        Path(name).write_bytes(data)
        return subprocess.run([str(tool), *args, name], capture_output=True, text=True, timeout=30)

    def recover(self, data: bytes) -> tuple:
        out_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out_dir, True)
        out = out_dir / "recovered.mcap"
        return self.info(data, "--recover", str(out)), out

    def verify(self, path: Path) -> subprocess.CompletedProcess:
        tool = Path(BUILD_DIR) / "qnx_mcap_info"
        return subprocess.run([str(tool), "--verify-crc", str(path)], capture_output=True, text=True,
                              timeout=30)

    def test_recover_file_cut_between_chunks(self) -> None:
        damaged = cut_before_data_end(build_mcap(THREE_CHUNKS))
        self.assertEqual(self.info(damaged, "--verify-crc").returncode, 1)
        res, out = self.recover(damaged)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("no Footer: the writer never closed it", res.stdout)
        self.assertIn("Kept         : 6 messages in 3 chunks", res.stdout)
        self.assertIn("Lost         : 0 chunks that failed CRC, 0 messages", res.stdout)
        check = self.verify(out)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("6 messages decoded, 0 errors -> PASS", check.stdout)
        self.assertIn("Data section CRC  : PASS", check.stdout)
        self.assertIn("- flightrec_recovery", check.stdout)

    def test_recover_drops_a_half_written_last_chunk(self) -> None:
        damaged = cut_before_data_end(build_mcap(THREE_CHUNKS))[:-10]
        res, out = self.recover(damaged)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Kept         : 4 messages in 2 chunks", res.stdout)
        lost = int(re.search(r"(\d+) bytes of a half-written record", res.stdout).group(1))
        self.assertGreater(lost, 0)
        self.assertIn("4 messages decoded, 0 errors -> PASS", self.verify(out).stdout)

    def test_recover_drops_a_chunk_that_fails_its_crc(self) -> None:
        damaged = cut_before_data_end(build_mcap(THREE_CHUNKS, corrupt_chunk=1))
        res, out = self.recover(damaged)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[CRC MISMATCH]", res.stdout)
        self.assertIn("Kept         : 4 messages in 2 chunks", res.stdout)
        self.assertIn("Lost         : 1 chunks that failed CRC", res.stdout)
        self.assertIn("4 messages decoded, 0 errors -> PASS", self.verify(out).stdout)

    def test_recover_never_overwrites_its_output(self) -> None:
        out_dir = Path(tempfile.mkdtemp())
        out = out_dir / "keep.mcap"
        self.addCleanup(shutil.rmtree, out_dir, True)
        out.write_bytes(b"precious")
        res = self.info(build_mcap(ONE_CHUNK), "--recover", str(out))
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("already exists", res.stderr)
        self.assertEqual(out.read_bytes(), b"precious")

    def test_recover_rejects_a_file_that_is_not_mcap(self) -> None:
        res, out = self.recover(b"this is not an MCAP file at all")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertFalse(out.exists())
        self.assertFalse(Path(str(out) + ".partial").exists())

    def test_intact_file_passes_chunk_data_and_summary_crcs(self) -> None:
        res = self.info(build_mcap(ONE_CHUNK), "--verify-crc")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Data section CRC  : PASS", res.stdout)
        self.assertIn("Summary CRC       : PASS", res.stdout)
        self.assertIn("1 chunks CRC-verified", res.stdout)

    def test_damaged_data_section_crc_fails(self) -> None:
        res = self.info(build_mcap(ONE_CHUNK, data_crc_xor=1), "--verify-crc")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("Data section CRC  : FAIL", res.stdout)

    def test_damaged_summary_crc_fails(self) -> None:
        res = self.info(build_mcap(ONE_CHUNK, summary_crc_xor=1), "--verify-crc")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("Summary CRC       : FAIL", res.stdout)

    def test_chunks_without_crc_are_not_counted_as_verified(self) -> None:
        res = self.info(build_mcap(ONE_CHUNK, crc_chunks=False), "--verify-crc")
        self.assertIn("0 chunks CRC-verified, 1 chunks without a CRC (not checked)", res.stdout)

    def test_misspelt_option_is_an_error(self) -> None:
        res = self.info(build_mcap(ONE_CHUNK), "--verfy-crc")
        self.assertEqual(res.returncode, 2)
        self.assertIn("--verfy-crc", res.stderr)


if __name__ == "__main__":
    unittest.main()
