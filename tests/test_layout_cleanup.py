"""All files in this suite are fixtures inside isolated temporary directories."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _skill_path  # noqa: F401
from engine.layout_cleanup import SCRATCH, cleanup_layout, generated_files, snapshot
from engine.paperlib import file_hash, write_json


class CleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name).resolve() / "job"
        self.work = self.job / "engine-work/body"
        self.work.mkdir(parents=True)
        self.original = self.job / "original.pdf"
        self.body = self.job / "body.pdf"
        self.out = self.job / "bilingual.pdf"
        self.files = [self.work / n for n in SCRATCH]
        self.protected = [
            self.original,
            self.body,
            self.out,
            self.job / "usage.json",
            self.job / "translated.pdf",
            self.job / "checkpoints.json",
            self.job / "cache/translations.sqlite3",
            self.job / "repairs.json",
            self.work / "translate_tracking.json",
            self.work / "not_subset.pdf",
            self.job / "engine-work/input.pdf",
        ]
        for p in self.protected:
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(p.name.encode())
        before = snapshot(self.job)
        for p in self.files:
            p.write_bytes(p.name.encode())
        self.sha = file_hash(self.out)
        self.marker = self.job / "translation.json"
        self.qa = self.job / "qa-report.json"
        write_json(
            self.marker,
            {
                "status": "translated",
                "issues": 0,
                "body_sha256": file_hash(self.body),
                "layout_scratch": generated_files(self.job, before),
            },
        )
        write_json(self.job / "review.json", {"issues": []})
        write_json(self.qa, {"status": "automatic_pass", "issues": [], "output_sha256": self.sha})

    def clean(self):
        return cleanup_layout(self.job, self.out, self.sha)

    def retained(self):
        result = self.clean()
        self.assertEqual(result["status"], "retained", result)
        self.assertEqual(result["bytes"], 0)
        self.assertTrue(all(p.exists() for p in self.files))

    def test_only_registered_files_are_removed_once(self):
        total = sum(p.stat().st_size for p in self.files)
        self.assertEqual(
            self.clean(), {"status": "cleaned", "removed": list(SCRATCH), "bytes": total}
        )
        self.assertFalse(any(p.exists() for p in self.files))
        for p in self.protected:
            self.assertEqual(p.read_bytes(), p.name.encode())
        self.assertEqual(self.clean()["status"], "empty")

    def test_unregistered_previous_job_or_invalid_manifest_retained(self):
        self.assertEqual(generated_files(self.job, snapshot(self.job)), {})
        for data in ({}, None, {"status": "translated", "issues": 0}):
            write_json(self.marker, data)
            self.retained()
        self.marker.write_text("{")
        self.retained()

    def test_modified_file_retained(self):
        self.files[-1].write_bytes(b"user replacement")
        self.retained()

    def test_output_or_body_mismatch_retained(self):
        for p in (self.out, self.body):
            old = p.read_bytes()
            p.write_bytes(b"changed")
            self.retained()
            p.write_bytes(old)

    def test_warnings_blocked_or_missing_qa_retained(self):
        qa = json.loads(self.qa.read_text())
        for change in [
            {"status": "completed_with_warnings"},
            {"blocking_pages": [1]},
            {"issues": ["layout"]},
        ]:
            write_json(self.qa, qa | change)
            self.retained()
        self.qa.unlink()
        self.retained()

    def test_open_review_retained(self):
        write_json(self.job / "review.json", {"issues": ["needs repair"]})
        self.retained()

    def test_links_preserved(self):
        p = self.files[0]
        p.unlink()
        p.symlink_to(self.original)
        self.retained()
        p.unlink()
        os.link(self.original, p)
        self.retained()
        self.assertEqual(self.original.read_bytes(), b"original.pdf")

    def test_linked_directory_cannot_redirect_deletion(self):
        folder = self.job.parent / "outside"
        self.work.rename(folder)
        self.work.symlink_to(folder, target_is_directory=True)
        self.retained()

    def test_interrupted_cleanup_can_retry(self):
        unlink = os.unlink

        def interrupt(name, *, dir_fd):
            if name == SCRATCH[1]:
                raise PermissionError("busy")
            unlink(name, dir_fd=dir_fd)

        with patch("engine.layout_cleanup.os.unlink", side_effect=interrupt):
            first = self.clean()
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["removed"], [SCRATCH[0]])
        second = self.clean()
        self.assertEqual(second["status"], "cleaned")
        self.assertEqual(second["removed"], list(SCRATCH[1:]))
