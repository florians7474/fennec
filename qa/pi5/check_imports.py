"""Run the scoped, mocked import-guard checks (no live engine imports)."""
import os
import sys
import unittest
from pathlib import Path

os.environ["FENNEC_ROOT"] = str(Path(sys.argv[1]).resolve())
from test_startup_recovery import ImportGuard

suite = unittest.defaultTestLoader.loadTestsFromTestCase(ImportGuard)
raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
