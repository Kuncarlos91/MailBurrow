import contextlib
import io
import subprocess
import unittest
from unittest import mock

from ios_workflow_context import REF, REPOSITORY, current_source, main

SHA = "a" * 40


class ContextTest(unittest.TestCase):
    def test_same_checkout_and_remote(self):
        with mock.patch("ios_workflow_context.subprocess.run", side_effect=[
            mock.Mock(stdout=SHA + "\n"), mock.Mock(stdout=f"{SHA}\t{REF}\n")
        ]) as run:
            self.assertTrue(current_source(SHA))
            self.assertEqual(run.call_args.args[0], ["git", "ls-remote", "--exit-code", REPOSITORY, REF])
            self.assertEqual(run.call_args.kwargs["timeout"], 20)

    def test_refuses_changed_missing_or_ambiguous_source(self):
        for checkout, remote in (("b" * 40, SHA), (SHA, "b" * 40),
                                 (SHA, ""), (SHA, f"{SHA}\t{REF}\nextra")):
            with self.subTest(checkout=checkout, remote=remote):
                with mock.patch("ios_workflow_context.subprocess.run", side_effect=[
                    mock.Mock(stdout=checkout), mock.Mock(stdout=f"{remote}\t{REF}")
                ]):
                    self.assertFalse(current_source(SHA))

    def test_fixed_output_on_native_failure(self):
        for error in (OSError("SYNTHETIC_PATH_CANARY"),
                      subprocess.CalledProcessError(1, "git", stderr="SYNTHETIC_OUTPUT_CANARY"),
                      subprocess.TimeoutExpired("git", 20)):
            with mock.patch("ios_workflow_context.subprocess.run", side_effect=error):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main([SHA]), 1)
                self.assertEqual(out.getvalue(), "Reviewed source is no longer current or could not be verified.\n")

    def test_malformed_commit_does_not_run_git(self):
        with mock.patch("ios_workflow_context.subprocess.run") as run:
            self.assertFalse(current_source("--help"))
            run.assert_not_called()
