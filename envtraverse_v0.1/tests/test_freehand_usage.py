from __future__ import annotations

from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis_scripts import freehand_usage as usage
from analysis_scripts.extract_raw_cost_tokens import extract_raw_cost_tokens, extract_token_counts


def counters(scale=1):
    return {"input_tokens": 100 * scale, "cached_tokens": 70 * scale, "cache_write_tokens": 5 * scale,
            "output_tokens": 30 * scale, "reasoning_tokens": 20 * scale}


def totals(scale=1):
    return {"input_tokens": 100 * scale, "cached_input_tokens": 70 * scale, "output_tokens": 30 * scale}


class FreeHandUsageTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.directory / "alias" / "run"
        self.sessions = self.run / "freehand_sessions"
        self.sessions.mkdir(parents=True)

    def session(self, sid="first", scale=1, **changes):
        folder = self.sessions / sid / ".state"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "meta.json"
        path.write_text(json.dumps({**counters(scale), "model_calls": scale, **changes}))
        return path

    def journal(self, sid, events):
        path = self.sessions / sid / "log" / "journal.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(event) + "\n" for event in events))
        return path

    def call(self, request, scale=1, **changes):
        return {"kind": "model_call", "request": request, **counters(scale), **changes}

    def read(self, **kwargs):
        return usage.read_game_usage(self.sessions, **kwargs)

    def test_cumulative_continuations_and_recovery_sessions_are_counted_once(self):
        self.session(scale=1)
        self.session(scale=3)
        self.session("recovery", scale=2)
        before = {str(path): path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}
        self.assertEqual(self.read(), totals(5))
        after = {str(path): path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.run / "freehand_usage.json").exists())

    def test_journal_ahead_of_metadata_during_tool_counts_completed_responses(self):
        self.session()
        extra = self.call(2, scale=2)
        self.journal("first", [{"kind": "tool_call", "args": "ignored"}, self.call(1), extra, extra])
        self.assertEqual(self.read(), totals(3))

    def test_journal_without_metadata_and_meta_without_journal(self):
        self.journal("first", [self.call(1)])
        self.session("recovery", scale=2)
        self.assertEqual(self.read(), totals(3))

    def test_shorter_journal_leaves_more_complete_metadata(self):
        self.session(scale=3)
        self.journal("first", [self.call(1)])
        self.assertEqual(self.read(), totals(3))

    def test_cost_fields_are_not_required_or_used_by_token_reader(self):
        self.session(cost_known=False, cost_usd="not a token count")
        self.journal("first", [self.call(1, cost_usd=None), self.call(1, cost_usd=5)])
        self.assertEqual(self.read(), totals())

    def test_pending_empty_session_contributes_zero_with_notice(self):
        self.assertEqual(self.read(), totals(0))
        (self.sessions / "pending").mkdir()
        self.session("completed")
        with redirect_stderr(io.StringIO()) as warning:
            self.assertEqual(self.read(), totals())
        self.assertIn("no completed usage recorded yet", warning.getvalue())
        self.assertIn("provisionally", warning.getvalue())

    def test_unfinished_eof_record_including_partial_utf8_is_deferred(self):
        for fragment in (b'{"kind":"model_call",', b'{"kind":"user","text":"\xe2\x82',
                         json.dumps(self.call(2)).encode()):
            with self.subTest(fragment=fragment):
                path = self.journal("first", [self.call(1)])
                with path.open("ab") as output:
                    output.write(fragment)
                with redirect_stderr(io.StringIO()) as warning:
                    self.assertEqual(self.read(), totals())
                self.assertIn("unfinished trailing record", warning.getvalue())
        with path.open("ab") as output:
            output.write(b"\n")
        self.assertEqual(self.read(), totals(2))

    def test_complete_invalid_records_fail_even_with_valid_metadata(self):
        self.session()
        path = self.journal("first", [self.call(1)])
        for invalid in (b'{"kind":\n', b'{"kind":"user","text":"\xff"}\n', b'[]\n'):
            with self.subTest(invalid=invalid):
                path.write_bytes(json.dumps(self.call(1)).encode() + b"\n" + invalid)
                with self.assertRaisesRegex(ValueError, "Invalid FreeHand usage journal"):
                    self.read()

    def test_invalid_existing_metadata_is_not_hidden_by_valid_journal(self):
        meta = self.session()
        self.journal("first", [self.call(1)])
        meta.write_text("{broken")
        with self.assertRaisesRegex(ValueError, "Invalid FreeHand usage metadata"):
            self.read()

    def test_invalid_counts_conflicting_requests_and_regression_fail(self):
        for change in ({"input_tokens": True}, {"reasoning_tokens": -1}, {"cached_tokens": 101},
                       {"reasoning_tokens": 31}, {"model_calls": None}):
            with self.subTest(change=change):
                self.session(**change)
                with self.assertRaises(ValueError):
                    self.read()
        self.session(scale=2, model_calls=1)
        for events in ([self.call(1), self.call(1, scale=2)], [self.call(1)], [self.call(True)]):
            with self.subTest(events=events):
                self.journal("first", events)
                with self.assertRaises(ValueError):
                    self.read()

    def test_journal_read_stops_at_initial_size_and_next_read_sees_append(self):
        path = self.journal("first", [self.call(1)])
        real_fstat = os.fstat

        def append_after_size(fd):
            initial = real_fstat(fd)
            with path.open("ab") as output:
                output.write(json.dumps(self.call(2)).encode() + b"\n")
            return initial

        with patch.object(usage.os, "fstat", side_effect=append_after_size):
            self.assertEqual(self.read(), totals())
        self.assertEqual(self.read(), totals(2))

    def test_large_native_record_across_chunks_preserves_following_usage(self):
        self.journal("first", [{"kind": "tool_result", "output": "x" * 70000}, self.call(1)])
        self.assertEqual(self.read(), totals())

    def test_shortened_journal_raises_instead_of_counting_zero(self):
        path = self.journal("first", [self.call(1)])
        real_fstat = os.fstat

        def truncate_after_size(fd):
            initial = real_fstat(fd)
            path.write_bytes(b"")
            return initial

        with patch.object(usage.os, "fstat", side_effect=truncate_after_size), self.assertRaisesRegex(OSError, "shrank"):
            self.read()

    def test_new_sessions_created_during_scan_appear_on_next_read(self):
        self.session()
        original = usage._session_usage

        def create_after_list(directory, readable):
            self.session("recovery", scale=2)
            return original(directory, readable)

        with patch.object(usage, "_session_usage", side_effect=create_after_list):
            self.assertEqual(self.read(), totals())
        self.assertEqual(self.read(), totals(3))

    def test_disappearing_observed_session_or_metadata_is_an_error(self):
        self.session()
        original = usage._session_usage

        def remove_session(directory, readable):
            result = original(directory, readable)
            shutil.rmtree(directory)
            return result

        with patch.object(usage, "_session_usage", side_effect=remove_session), self.assertRaises(FileNotFoundError):
            self.read()
        meta = self.session()

        def remove_meta(path):
            self.assertEqual(path, meta)
            path.unlink()
            return True

        with self.assertRaises(FileNotFoundError):
            self.read(readable=remove_meta)

    def test_readable_predicate_applies_to_existing_files_only_and_never_hides_denial(self):
        meta = self.session()
        journal = self.journal("first", [self.call(1)])
        seen = []

        def readable(path):
            self.assertTrue(path.is_file())
            seen.append(path)
            return path != journal

        with self.assertRaisesRegex(FileNotFoundError, "Token usage unavailable"):
            self.read(readable=readable)
        self.assertEqual(seen, [meta, journal])

    def test_symlink_sessions_subdirectories_and_files_are_rejected(self):
        external = self.directory / "external"
        external.mkdir()
        link = self.sessions / "outside"
        link.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.read()
        link.unlink()
        meta = self.session()
        meta.unlink()
        meta.symlink_to(self.directory / "missing")
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.read()
        meta.unlink()
        state = meta.parent
        state.rmdir()
        state.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.read()

    def test_extractor_ignores_old_snapshot_and_recomputes_appends_and_new_sessions(self):
        path = self.journal("first", [self.call(1)])
        (self.run / "freehand_usage.json").write_text("malformed obsolete snapshot")
        log = self.run / "agent.log"
        self.assertFalse(log.exists())
        self.assertEqual(extract_token_counts(log), totals())
        with path.open("a") as output:
            output.write(json.dumps(self.call(2)) + "\n")
        self.session("recovery", scale=3)
        self.assertEqual(extract_token_counts(log), totals(5))

    def test_extractor_marker_without_native_directory_errors_and_mixed_harness_errors(self):
        self.sessions.rmdir()
        (self.run / ".freehand_session_id").write_text("session-id")
        with self.assertRaises(FileNotFoundError):
            extract_token_counts(self.run / "agent.log")
        self.sessions.mkdir()
        (self.run / "opencode_usage.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Multiple harness usage sources"):
            extract_token_counts(self.run / "agent.log")

    def test_extractor_propagates_native_readability_failure(self):
        self.session()
        with self.assertRaisesRegex(FileNotFoundError, "Token usage unavailable"):
            extract_token_counts(self.run / "agent.log", readable=lambda path: False)

    def test_raw_report_and_standalone_cli_need_no_agent_log_or_snapshot(self):
        self.session()
        server = self.run.parent / "server" / "server.log"
        server.parent.mkdir()
        server.write_text("2026-12-10T19:35:10+0000 INFO [environment-owner] env-server.server: "
                          "started session token=test requested_game_id=alias game_id=counter\n")
        self.assertEqual(extract_raw_cost_tokens(self.directory), [{
            **totals(), "environment_id": "counter", "run_folder": str(self.run.parent),
        }])
        result = subprocess.run([sys.executable, str(ROOT / "analysis_scripts/extract_raw_cost_tokens.py"),
                                 str(self.directory)], cwd=self.directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.run / "freehand_usage.json").exists())
        self.assertFalse((self.run / "agent.log").exists())


if __name__ == "__main__":
    unittest.main()
