from __future__ import annotations

import unittest

from src.python.api.runtime_contracts import validate_runtime_payload


class RuntimeContractsTest(unittest.TestCase):
    def test_legacy_payload_without_canonical_fields_remains_compatible(self) -> None:
        validate_runtime_payload({"response": {"summary": "ok", "diagnostics": []}})

    def test_rejects_invalid_runtime_outcome_and_events(self) -> None:
        with self.assertRaisesRegex(ValueError, "status"):
            validate_runtime_payload({"runtimeOutcome": {"status": "complete", "diagnostics": []}})
        with self.assertRaisesRegex(ValueError, "missing required fields"):
            validate_runtime_payload({"events": [{"schema_version": 1}]})


if __name__ == "__main__":
    unittest.main()
