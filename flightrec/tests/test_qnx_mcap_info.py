"""qnx_mcap_info (ports/mcap/tools) on MCAP files with known damage.

    FLIGHTREC_BUILD_DIR=build-ci python3 -m unittest -v flightrec/tests/test_qnx_mcap_info.py
"""

from __future__ import annotations

import os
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
