"""Exercise publication against a local bare remote and deterministic PR replies."""
import json
import subprocess
from unittest.mock import Mock

from test_runner import Fixture
import publication
from workflow import git, now


class PublicationTests(Fixture):
    def setUp(self):
        super().setUp()
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", self.remote], env=self.env, check=True)
        self.base = self.run_git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.run_git(self.repo, "push", "-q", str(self.remote), "HEAD:refs/heads/main")
        self.run_git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@example.org",
                     "commit", "-qm", "change", "--allow-empty")
        self.head = self.run_git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.state = dict(epic=8, github="owner/project", head=self.head, base=self.base, target="main",
                          tasks={"one": dict(issue=9)})
        self.branch = publication.branch_name(self.state)
        self.ref = "refs/heads/" + self.branch
        repo = dict(full_name=self.state["github"])
        self.pr = dict(html_url="https://example.invalid/pr/1", state="open", draft=True,
                       base=dict(repo=repo, ref="main", sha=self.base),
                       head=dict(repo=repo, ref=self.branch, sha=self.head))

    def run_git(self, repo, *args):
        return git(repo, *args, env=self.env, stderr=subprocess.PIPE)

    def publish(self, api, race=False):
        def local(repo, action, *args):
            self.assertIn(action, ("ls-remote", "push"))
            if race and action == "push":
                self.run_git(self.remote, "update-ref", self.ref, self.base)
            args = [str(self.remote) if a.startswith("https://") else a for a in args]
            return self.run_git(self.repo, action, *args)
        publication.deliver(self.root, self.state, local, api, str(self.remote), now, True, None)

    def test_create_only_push_refuses_racing_fast_forward(self):
        api = Mock(return_value=[])
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish(api, race=True)
        self.assertEqual(self.run_git(self.remote, "rev-parse", self.ref).decode().strip(), self.base)
        self.assertEqual(api.call_count, 1)
        with self.assertRaisesRegex(ValueError, "another commit"):
            self.publish(api)

    def test_lost_create_reply_never_blindly_repeats_a_write(self):
        api = Mock(side_effect=[[], TimeoutError("lost"), [], [self.pr]])
        with self.assertRaises(TimeoutError):
            self.publish(api)
        self.state = json.loads((self.root / "state.json").read_bytes())
        self.assertEqual(self.state["publication"]["phase"], "creating")
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.publish(api)
        self.publish(api)
        self.assertEqual(self.state["publication"]["url"], self.pr["html_url"])
        self.assertEqual(sum("body" in call.kwargs for call in api.call_args_list), 1)

    def test_explicit_absence_only_after_check(self):
        api = Mock(side_effect=[[], TimeoutError("lost"), [self.pr], [], [], self.pr])
        with self.assertRaises(TimeoutError):
            self.publish(api)
        with self.assertRaisesRegex(ValueError, "exists"):
            publication.reconcile_absent(self.root, self.state, api)
        publication.reconcile_absent(self.root, self.state, api)
        self.publish(api)
        self.assertEqual(self.state["publication"]["phase"], "published")

    def test_reject_ambiguous_closed_wrong_mode_or_target_before_push(self):
        for matches in ([self.pr, self.pr], [dict(self.pr, state="closed")], [dict(self.pr, draft=False)],
                        [dict(self.pr, base=dict(self.pr["base"], sha=self.head))], [None]):
            with self.subTest(matches=matches), self.assertRaises(ValueError):
                self.publish(Mock(return_value=matches))
        self.assertNotIn(self.branch.encode(), self.run_git(self.remote, "show-ref"))

    def test_explicit_recheck_disclosed_without_raw_evidence(self):
        self.state["tasks"]["one"]["recheck"] = dict(run="private")
        body = publication.request(self.state, True)["body"]
        self.assertIn("Earlier verification failed for 1", body)
        self.assertNotIn("private", body)
        self.state["tasks"]["one"]["recheck_interrupted"] = True
        recovered = publication.request(self.state, True)["body"]
        self.assertIn("Verification was interrupted for 1", recovered)
        self.assertNotIn("Earlier verification failed", recovered)

    def test_completed_receipt_is_local_and_bound_to_head_branch_and_mode(self):
        from workflow import publish
        self.state["tasks"]["one"]["state"] = "integrated"
        prior = dict(sha=self.head, branch=self.branch, url=self.pr["html_url"])
        self.state["publication"] = prior
        publish(self.root, self.state, self.head)
        for override in (dict(sha=self.base), dict(branch="wrong"), dict(draft=True)):
            self.state["publication"] = dict(prior, **override)
            with self.assertRaisesRegex(ValueError, "originally approved"):
                publish(self.root, self.state, self.head)

    def test_legacy_incomplete_intent_requires_explicit_reconciliation(self):
        self.state["publication"] = dict(sha=self.head, branch=self.branch)
        api = Mock(return_value=[])
        def local(repo, action, *args):
            self.assertEqual(action, "ls-remote")
            return b""
        with self.assertRaisesRegex(ValueError, "unknown"):
            publication.deliver(self.root, self.state, local, api, "remote", now, False, None)
        self.assertEqual(api.call_count, 1)
        publication.reconcile_absent(self.root, self.state, api)
        self.assertEqual(self.state["publication"]["phase"], "confirmed_absent")
