"""Shared setup: no network, and data/ and cache/ redirected to a temporary directory."""
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT / "scripts"))

import store  # noqa: E402


def no_network(*args, **kwargs):
    raise AssertionError("tests must not use the network")


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for target, attr, value in (
                (store, "PAPERS", self.tmp / "data" / "papers.json"),
                (store, "ABSTRACTS", self.tmp / "cache" / "abstracts.json"),
                (socket.socket, "connect", no_network),
                (socket, "getaddrinfo", no_network),
                (__import__("urllib.request").request, "urlopen", no_network)):
            patcher = mock.patch.object(target, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
