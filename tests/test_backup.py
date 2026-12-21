import contextlib
import importlib.util
import io
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("backup", pathlib.Path(__file__).parents[1] / "scripts" / "backup.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


DEST = {'backup-org': 'destination-secret', 'backup-user': 'user-secret'}


class ReportingTests(unittest.TestCase):
    def test_local_details_are_opt_in(self):
        for verbose in (False, True):
            with self.subTest(verbose=verbose), patch.dict(os.environ, {}, clear=True), \
                 patch.object(backup.GitHub, "get") as get, contextlib.redirect_stdout(io.StringIO()) as output:
                report = backup.Reporter(verbose)
                report.enable_hosted_details("owner/manager")
                report.record("synchronized", "owner/private-repo")
                report.summary()
                self.assertEqual("owner/private-repo" in output.getvalue(), verbose)
                self.assertIn("synchronized: 1", output.getvalue())
                get.assert_not_called()

    def test_hosted_details_only_for_confirmed_private_manager(self):
        for visibility, private, expected in (
            ("private", True, True),
            ("public", False, False),
            ("internal", True, False),
            ("unknown", True, False),
            (None, True, False),
            ("private", False, False),
        ):
            for verbose in (False, True):
                with self.subTest(visibility=visibility, private=private, verbose=verbose), \
                     patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "PUBLIC_API_TOKEN": "workflow-token"}, clear=True), \
                     patch.object(backup.GitHub, "get", return_value={"visibility": visibility, "private": private}) as get, \
                     contextlib.redirect_stdout(io.StringIO()) as output:
                    report = backup.Reporter(verbose)
                    report.enable_hosted_details("owner/manager")
                    report.record("failed backup", "owner/private-repo -> backup-org/private-repo", "Git push failed")
                    report.summary()
                    self.assertEqual("owner/private-repo" in output.getvalue(), expected)
                    self.assertEqual("Git push failed" in output.getvalue(), expected)
                    self.assertIn("failed backup: 1", output.getvalue())
                    self.assertNotIn("workflow-token", output.getvalue())
                    get.assert_called_once_with("/repos/owner/manager")

    def test_hosted_visibility_lookup_fails_closed(self):
        for error in (backup.APIError(403), backup.APIError(404), backup.BackupError("connection failed"), ValueError("invalid JSON")):
            with self.subTest(error=error), \
                 patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "PUBLIC_API_TOKEN": "workflow-token"}, clear=True), \
                 patch.object(backup.GitHub, "get", side_effect=error):
                report = backup.Reporter(True)
                report.enable_hosted_details("owner/manager")
                self.assertFalse(report.verbose)

    def test_hosted_missing_token_or_unexpected_response_fails_closed(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True), patch.object(backup.GitHub, "get") as get:
            report = backup.Reporter(True)
            report.enable_hosted_details("owner/manager")
            self.assertFalse(report.verbose)
            get.assert_not_called()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "PUBLIC_API_TOKEN": "workflow-token"}, clear=True), \
             patch.object(backup.GitHub, "get", return_value=None):
            report.enable_hosted_details("owner/manager")
            self.assertFalse(report.verbose)


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GITHUB_REPOSITORY": "backup-org/backup-manager"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_defaults(self):
        config = backup.configuration({"own": {}, "external": {}}, DEST)
        own, external = (config["accounts"][x] for x in ("own", "external"))
        self.assertTrue(own["include_orgs"])
        self.assertFalse(external["include_orgs"])
        self.assertTrue(external["enabled"])
        self.assertTrue(external["lfs"])
        self.assertFalse(external["prune"])
        self.assertEqual(own["destinations"], list(DEST))
        self.assertEqual(own["prefix"], "")
        self.assertTrue(own["protect_history"])
        self.assertEqual(own["archive_suffix"], "--archive-<date>")

    def test_archive_settings(self):
        cfg = backup.configuration({"own": {"archive_suffix": "--saved-<date>", "protect_history": False}}, DEST)
        self.assertEqual(cfg["accounts"]["own"]["archive_suffix"], "--saved-<date>")
        self.assertFalse(cfg["accounts"]["own"]["protect_history"])
        for suffix in ("", "bad/name", "<unknown>", True, "a" * 91):
            with self.subTest(suffix=suffix), self.assertRaises(backup.BackupError):
                backup.configuration({"own": {"archive_suffix": suffix}}, DEST)
        with self.assertRaises(backup.BackupError):
            backup.configuration({"own": {"protect_history": "false"}}, DEST)
        date = backup.datetime.datetime.now(backup.datetime.timezone.utc).strftime("%Y%m%d")
        self.assertEqual(backup.archive_name("app", "--archive-<date>"), "app--archive-" + date)
        self.assertEqual(backup.archive_name("app", "--saved", 2), "app--saved-2")
        self.assertEqual(len(backup.archive_name("a" * 100, "--saved")), 100)

    def test_destination_json(self):
        self.assertEqual(backup.destination_config({"other-org": "abc", "User": "def"}), {"other-org": "abc", "user": "def"})
        for invalid in ({}, {"bad/name": "abc"}, {"org": "bad token"}, {"org": {}}, {"Org": "a", "org": "b"}):
            with self.assertRaises(backup.BackupError):
                backup.destination_config(invalid)

    def test_routing_and_prefix(self):
        cfg = backup.configuration({"own": {"destinations": ["BACKUP-USER"], "prefix": "<source>--"}}, DEST)
        settings = cfg["accounts"]["own"]
        self.assertEqual(settings["destinations"], ["backup-user"])
        self.assertEqual(backup.backup_name({"name": "app", "owner": {"login": "actual-org"}}, settings), "actual-org--app")
        repo = {"name": "app", "owner": {"login": "actual-org"}}
        for prefix, expected in (("", "app"), ("fixed-", "fixed-app"), ("<source>-", "actual-org-app"), ("archive-<source>_", "archive-actual-org_app")):
            with self.subTest(prefix=prefix):
                settings = backup.configuration({"own": {"prefix": prefix}}, DEST)["accounts"]["own"]
                self.assertEqual(backup.backup_name(repo, settings), expected)
        for prefix in (True, "<unknown>-", "bad/name", "space here"):
            with self.assertRaises(backup.BackupError):
                backup.configuration({"own": {"prefix": prefix}}, DEST)
        with self.assertRaises(backup.BackupError):
            backup.backup_name(repo, {"prefix": "a" * 100})
        for routes in ([], ["unknown"], "backup-user"):
            with self.assertRaises(backup.BackupError):
                backup.configuration({"own": {"destinations": routes}}, DEST)

    def test_empty_config_and_optional_tokens(self):
        self.assertEqual(backup.configuration({}, DEST)["accounts"], {})
        self.assertEqual(backup.tokens_config({}), {})

    def test_filters(self):
        cfg = backup.configuration({"own": {"include_repos": ["a", "org/b", "org/c"], "exclude_repos": ["org/c"]}}, DEST)
        settings = cfg["accounts"]["own"]
        self.assertEqual(backup.discovery_names(settings, "org"), ["a", "b"])
        self.assertEqual(backup.discovery_names(settings, "user"), ["a"])

    def test_reject_invalid_options(self):
        for invalid in ({"own": {"enabled": "false"}}, {"own": {"include_owned_orgs": True}}, {"own": {"include_repos": ["../x"]}}, {"own": {}, "OWN": {}}):
            with self.subTest(invalid=invalid), self.assertRaises(backup.BackupError):
                backup.configuration(invalid, DEST)

    def test_token_keys_case_insensitive(self):
        self.assertEqual(backup.tokens_config({"OWN": "abc", "Org": "def"}), {"own": "abc", "org": "def"})

    def test_disabled_own_no_identity_lookup(self):
        cfg = backup.configuration({"own": {"enabled": False}}, DEST)
        with patch.object(backup, "owned_identity") as identity:
            self.assertEqual(backup.discover(cfg, {}, DEST, backup.Reporter()), [])
            identity.assert_not_called()

    def test_public_only_own_and_external(self):
        cfg = backup.configuration({"own": {}, "external": {}}, DEST)
        with patch.object(backup, "owned_identity", return_value=("me", "", "destination-secret")), \
             patch.object(backup.GitHub, "pages", return_value=iter([{"state": "active", "role": "admin", "organization": {"login": "org"}}])), \
             patch.object(backup, "discover_account", return_value=iter(())) as discover:
            backup.discover(cfg, {}, DEST, backup.Reporter())
        calls = {c.args[0]: c.args[2] for c in discover.call_args_list}
        self.assertEqual(calls, {"me": "", "org": "", "external": ""})

    def test_inherited_org_credentials_and_explicit_override(self):
        cfg = backup.configuration({"own": {}, "explicit-org": {}, "disabled-org": {"enabled": False}}, DEST)
        orgs = [{"state": "active", "role": "admin", "organization": {"login": name}} for name in ("inherited-org", "explicit-org", "disabled-org", "backup-org", "token-org")]
        with patch.object(backup, "owned_identity", return_value=("me", "source-secret", "source-secret")), \
             patch.object(backup.GitHub, "pages", return_value=iter(orgs)), \
             patch.object(backup, "discover_account", return_value=iter(())) as discover:
            backup.discover(cfg, {"own": "source-secret", "token-org": "org-secret"}, DEST, backup.Reporter())
        calls = {c.args[0]: c.args[2] for c in discover.call_args_list}
        self.assertEqual(calls, {"me": "source-secret", "inherited-org": "source-secret", "token-org": "org-secret", "explicit-org": ""})

    def test_missing_private_repo_skipped(self):
        report = backup.Reporter()
        with patch.object(backup.PublicGitHub, "get", side_effect=backup.APIError(404)):
            self.assertEqual(list(backup.discover_account("someone", ["private"], "", report)), [])
        self.assertEqual(report.counts["skipped inaccessible"], 1)

    def test_rate_limit_not_treated_as_missing(self):
        self.assertFalse(backup.unavailable(backup.APIError(403, True)))

    def test_collision_per_destination(self):
        cfg = backup.configuration({"a": {"destinations": ["backup-org"]}, "b": {}}, DEST)
        sources = [({"id": i, "name": "same", "full_name": f"{owner}/same", "owner": {"login": owner}}, "", cfg["accounts"][owner]) for i, owner in enumerate(("a", "b"))]
        report = backup.Reporter()
        with patch.object(backup, "destination_type", return_value="Organization"), \
             patch.object(backup, "destination_inventory", return_value=[]), \
             patch.object(backup, "discover", return_value=sources), \
             patch.object(backup, "destination_repo", return_value=None) as dest:
            backup.run(cfg, {}, DEST, report, True)
        self.assertEqual(dest.call_count, 3)
        self.assertEqual({(call.args[1], call.args[3]) for call in dest.call_args_list},
                         {("backup-org", "same"), ("backup-org", "b--same"), ("backup-user", "same")})
        self.assertEqual(report.counts["failed name collision"], 0)
        self.assertEqual(report.counts["would create"], 3)

    def test_skip_self_and_keep_other_routes(self):
        cfg = backup.configuration({"backup-user": {}}, DEST)
        source = {"id": 2, "name": "app", "full_name": "backup-user/app", "owner": {"login": "backup-user"}}
        report = backup.Reporter()
        with patch.object(backup, "discover", return_value=[(source, "", cfg["accounts"]["backup-user"])]), \
             patch.object(backup, "destination_type", return_value="Organization"), \
             patch.object(backup, "destination_inventory", return_value=[]), \
             patch.object(backup, "destination_repo", return_value=None) as dest:
            backup.run(cfg, {}, DEST, report, True)
        self.assertEqual(dest.call_count, 1)
        self.assertEqual(dest.call_args.args[1], "backup-org")

    def test_skip_mirrors_during_discovery(self):
        cfg = backup.configuration({"backup-user": {}}, DEST)
        mirror = {"id": 2, "name": "app", "full_name": "backup-user/app", "owner": {"login": "backup-user"}, "private": False, "description": backup.MARKER + "1"}
        with patch.object(backup, "discover_account", return_value=iter([(mirror, "")])):
            self.assertEqual(backup.discover(cfg, {}, DEST, backup.Reporter()), [])


class DestinationTests(unittest.TestCase):
    def test_refuse_unmarked_destination(self):
        source = {"name": "repo", "id": 123}
        for dest in ({"private": True, "visibility": "private", "description": "unrelated"}, {"private": False, "visibility": "public", "description": "backup-manager:source-id=123"}):
            dest["full_name"] = "backup-org/repo"
            with patch.object(backup.GitHub, "get", return_value=dest), self.assertRaises(backup.BackupError):
                backup.destination_repo(backup.GitHub("token"), "backup-org", "Organization", "repo", source)

    def test_dry_run_does_not_create(self):
        client = backup.GitHub("token")
        with patch.object(client, "get", side_effect=backup.APIError(404)), patch.object(client, "request") as request:
            self.assertIsNone(backup.destination_repo(client, "backup-org", "Organization", "repo", {"id": 123}, True))
            request.assert_not_called()

    def test_personal_and_org_creation_endpoints(self):
        for kind, endpoint in (("User", "/user/repos"), ("Organization", "/orgs/target/repos")):
            client = backup.GitHub("token")
            dest = {"id": 999, "full_name": "target/repo", "private": True, "visibility": "private", "description": backup.MARKER + "123"}
            with patch.object(client, "get", side_effect=backup.APIError(404)), patch.object(client, "request", return_value=(dest, {})) as request:
                self.assertEqual(backup.destination_repo(client, "target", kind, "repo", {"id": 123}), dest)
                self.assertEqual(request.call_args.args[0], endpoint)
                self.assertTrue(request.call_args.args[2]["private"])

    def test_personal_destination_token_identity(self):
        client = backup.GitHub("token")
        with patch.object(client, "get", side_effect=[{"type": "User"}, {"login": "wrong"}]), self.assertRaises(backup.BackupError):
            backup.destination_type(client, "target")
        with patch.object(client, "get", side_effect=[{"type": "User"}, {"login": "Target"}]):
            self.assertEqual(backup.destination_type(client, "target"), "User")

    def test_collision_reuses_identity_and_plans_rename(self):
        settings = {"prefix": ""}
        jobs = [
            ("target", "app", {"id": 1, "full_name": "owner-a/app", "name": "app", "owner": {"login": "owner-a"}}, "", settings),
            ("target", "app", {"id": 2, "full_name": "owner-b/app", "name": "app", "owner": {"login": "owner-b"}}, "", settings),
        ]
        old_a = {"id": 101, "name": "old-app", "full_name": "target/old-app", "private": True,
                 "visibility": "private", "description": "Original", "topics": ["backup-source-id-1"],
                 "archived": False, "disabled": False}
        current_b = {"id": 102, "name": "app", "full_name": "target/app", "private": True,
                     "visibility": "private", "description": "Original", "topics": ["backup-source-id-2"],
                     "archived": False, "disabled": False}
        resolved, renames = backup.resolve_destination_jobs("target", jobs, [old_a, current_b], backup.Reporter())
        names = {job[2]["id"]: job[1] for job in resolved}
        self.assertEqual(names, {1: "owner-a--app", 2: "app"})
        self.assertEqual(renames, {("target", 1): "old-app"})

    def test_collision_uses_source_id_when_automatic_name_is_occupied(self):
        settings = {"prefix": ""}
        job = ("target", "app", {"id": 12345, "full_name": "owner-a/app", "name": "app", "owner": {"login": "owner-a"}}, "", settings)
        occupied = [
            {"id": 201, "name": "app", "full_name": "target/app", "private": True, "visibility": "private",
             "description": "unrelated", "topics": [], "archived": False, "disabled": False},
            {"id": 202, "name": "owner-a--app", "full_name": "target/owner-a--app", "private": True,
             "visibility": "private", "description": "unrelated", "topics": [], "archived": False, "disabled": False},
        ]
        resolved, _ = backup.resolve_destination_jobs("target", [job], occupied, backup.Reporter())
        self.assertEqual(resolved[0][1], "owner-a--app--12345")

    def test_automatic_collision_does_not_take_another_primary_name(self):
        settings = {"prefix": ""}
        jobs = [
            ("target", "app", {"id": 1, "full_name": "owner-a/app", "name": "app", "owner": {"login": "owner-a"}}, "", settings),
            ("target", "owner-a--app", {"id": 2, "full_name": "owner-b/owner-a--app", "name": "owner-a--app", "owner": {"login": "owner-b"}}, "", settings),
        ]
        occupied = [{"id": 201, "name": "app", "full_name": "target/app", "private": True,
                     "visibility": "private", "description": "unrelated", "topics": [],
                     "archived": False, "disabled": False}]
        resolved, _ = backup.resolve_destination_jobs("target", jobs, occupied, backup.Reporter())
        names = {job[2]["id"]: job[1] for job in resolved}
        self.assertEqual(names, {1: "owner-a--app--1", 2: "owner-a--app"})

    def test_overlong_automatic_collision_fails_only_that_route(self):
        settings = {"prefix": ""}
        jobs = [
            ("target", "a" * 95, {"id": 1, "full_name": "owner-a/app", "name": "app", "owner": {"login": "owner-a"}}, "", settings),
            ("target", "a" * 95, {"id": 2, "full_name": "owner-b/app", "name": "app", "owner": {"login": "owner-b"}}, "", settings),
        ]
        report = backup.Reporter()
        resolved, _ = backup.resolve_destination_jobs("target", jobs, [], report)
        self.assertEqual(len(resolved), 1)
        self.assertEqual(report.counts["failed name collision"], 1)

    def test_destination_repo_renames_and_verifies_identity(self):
        old = {"id": 101, "name": "old-app", "full_name": "target/old-app", "private": True,
               "visibility": "private", "description": "Original", "topics": ["backup-source-id-1"],
               "archived": False, "disabled": False}
        current = old.copy()
        client = backup.GitHub("token")

        def get(path):
            if path == "/repos/target/old-app":
                return current.copy()
            if path == "/repos/target/app" and current["name"] == "app":
                return current.copy()
            raise backup.APIError(404)

        def request(path, method, data):
            self.assertEqual((path, method, data), ("/repos/target/old-app", "PATCH", {"name": "app"}))
            current.update({"name": "app", "full_name": "target/app"})
            return current.copy(), {}

        with patch.object(client, "get", side_effect=get), patch.object(client, "request", side_effect=request):
            result = backup.destination_repo(client, "target", "Organization", "app", {"id": 1}, rename_from="old-app")
        self.assertEqual(result["full_name"], "target/app")

    def test_disable_actions_before_push(self):
        client = backup.GitHub("token")
        with patch.object(client, "get", side_effect=[{"enabled": True}, {"enabled": False}]), patch.object(client, "request") as request:
            backup.verify_policy(client, "target", "repo")
            request.assert_called_once_with("/repos/target/repo/actions/permissions", "PUT", {"enabled": False})

    def test_policy_fails_closed(self):
        client = backup.GitHub("token")
        with patch.object(client, "get", return_value={"enabled": True}), patch.object(client, "request"), self.assertRaises(backup.BackupError):
            backup.verify_policy(client, "target", "repo")

    def test_dry_run_policy_no_writes(self):
        client = backup.GitHub("token")
        with patch.object(client, "get", return_value={"enabled": True}), patch.object(client, "request") as request:
            backup.verify_policy(client, "target", "repo", dry_run=True)
            request.assert_not_called()


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.dest = {"id": 999, "full_name": "target/app", "private": True,
                     "visibility": "private", "description": backup.MARKER + "123", "topics": []}
        self.source = {"description": "Original description", "homepage": "https://example.com",
                       "topics": ["python", "backup"]}
        self.client = backup.GitHub("token")

    def test_migrate_marker_before_replacing_description(self):
        state = self.dest.copy()
        writes = []

        def request(path, method, data):
            writes.append(method)
            if path.endswith("/topics"):
                state["topics"] = data["names"]
            else:
                self.assertIn("backup-source-id-123", state["topics"])
                state.update(data)
            return state.copy(), {}

        with patch.object(self.client, "get", side_effect=lambda *a: state.copy()), \
             patch.object(self.client, "request", side_effect=request):
            self.assertEqual(backup.sync_metadata(self.client, "target", "app", self.dest,
                                                 self.source, ("123", None)), 0)
            self.assertEqual(writes, ["PUT", "PATCH"])
            self.assertEqual(state["description"], self.source["description"])
            self.assertEqual(state["homepage"], self.source["homepage"])
            self.assertEqual(set(state["topics"]), {"python", "backup", "backup-source-id-123"})
            self.assertEqual(backup.backup_identity(state), ("123", None))
            self.assertFalse(backup.metadata_changed(state, self.source, ("123", None)))
            self.assertTrue(backup.managed_repo(state))

    def test_failed_topic_verification_preserves_old_description(self):
        with patch.object(self.client, "get", return_value=self.dest), \
             patch.object(self.client, "request") as request:
            with self.assertRaises(backup.BackupError):
                backup.sync_metadata(self.client, "target", "app", self.dest, self.source, ("123", None))
            request.assert_called_once_with("/repos/target/app/topics", "PUT",
                                            {"names": ["backup", "backup-source-id-123", "python"]})

    def test_topic_limit_and_conflicting_identity(self):
        source = {"topics": ["topic-" + str(i) for i in range(20)]}
        _, topics, omitted = backup.metadata_fields(source, ("123", None))
        self.assertEqual(len(topics), 20)
        self.assertEqual(omitted, 1)
        self.assertIn("backup-source-id-123", topics)
        _, topics, omitted = backup.metadata_fields(source, ("123", "a" * 32))
        self.assertEqual(len(topics), 20)
        self.assertEqual(omitted, 2)
        with self.assertRaises(backup.BackupError):
            backup.backup_identity(dict(self.dest, topics=["backup-source-id-456"]))
        with self.assertRaises(backup.BackupError):
            backup.backup_identity(dict(self.dest, topics=["backup-source-id-123", "backup-source-id-456"]))

    def test_topic_identity_recognized_but_archive_rejected(self):
        active = dict(self.dest, description="Original", topics=["backup-source-id-123"])
        with patch.object(self.client, "get", return_value=active):
            self.assertEqual(backup.destination_repo(self.client, "target", "Organization", "app",
                                                     {"id": 123}), active)
        archive = dict(active, topics=active["topics"] + ["backup-archive-" + "a" * 32])
        with patch.object(self.client, "get", return_value=archive), self.assertRaises(backup.BackupError):
            backup.destination_repo(self.client, "target", "Organization", "app", {"id": 123})


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GITHUB_REPOSITORY": "manager/backup", "GITHUB_RUN_ID": "10",
                                          "GITHUB_RUN_ATTEMPT": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.destinations = {"target": "destination-secret"}
        self.cfg = backup.configuration({"own": {"lfs": False}}, self.destinations)
        self.settings = self.cfg["accounts"]["own"]
        self.repos = [{"id": i, "full_name": f"source/{name}", "name": name, "owner": {"login": "source"},
                       "default_branch": "main", "description": "Original", "homepage": "", "topics": []}
                      for i, name in ((1, "one"), (2, "two"))]
        self.jobs = [("target", repo["name"], repo, "source-secret", self.settings) for repo in self.repos]

    def test_selection_is_opaque_and_validated(self):
        selection = backup.encode_selection(self.cfg, self.destinations, self.jobs, self.jobs[:1])
        for private in ("source/", "target", "destination-secret", "source-secret"):
            self.assertNotIn(private, selection)
        self.assertEqual(backup.select_jobs(self.cfg, self.destinations, self.jobs, selection), self.jobs[:1])
        self.assertEqual(backup.select_jobs(self.cfg, self.destinations, self.jobs, "x" + selection), self.jobs)
        self.assertEqual(backup.select_jobs(self.cfg, self.destinations, self.jobs[1:], selection), self.jobs[1:])
        self.assertEqual(backup.encode_selection(self.cfg, self.destinations, self.jobs, []), "none")

    def test_detect_metadata_and_refs_without_fetch_or_write(self):
        client = backup.GitHub("destination-secret")
        destinations = [{"id": 100 + repo["id"], "default_branch": "main", "description": "Original",
                         "homepage": "", "topics": ["backup-source-id-" + str(repo["id"])]}
                        for repo in self.repos]
        refs = {"refs/heads/main": "a" * 40}
        with patch.object(backup, "plan_jobs", return_value=(self.jobs, {"target": (client, "Organization")}, {}, {})), \
             patch.object(backup, "destination_repo", side_effect=destinations), \
             patch.object(client, "get", return_value={"enabled": False}), \
             patch.object(client, "request") as write, \
             patch.object(backup, "remote_refs", side_effect=[refs, refs, refs, {"refs/heads/main": "b" * 40}]), \
             patch.object(backup, "git") as git:
            report = backup.Reporter()
            selection = backup.detect(self.cfg, {}, self.destinations, report)
            self.assertEqual(backup.select_jobs(self.cfg, self.destinations, self.jobs, selection), self.jobs[1:])
            self.assertEqual(report.counts["unchanged"], 1)
            write.assert_not_called()
            git.assert_not_called()
        destinations[0]["description"] = "Outdated"
        with patch.object(backup, "plan_jobs", return_value=(self.jobs, {"target": (client, "Organization")}, {}, {})), \
             patch.object(backup, "destination_repo", side_effect=destinations), \
             patch.object(client, "get", return_value={"enabled": False}), \
             patch.object(backup, "remote_refs", return_value=refs):
            selection = backup.detect(self.cfg, {}, self.destinations, backup.Reporter())
            self.assertEqual(backup.select_jobs(self.cfg, self.destinations, self.jobs, selection), self.jobs[:1])


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.target = {"refs/heads/main": "a" * 40, "refs/tags/v1": "b" * 40}
        self.dest = {"id": 101, "name": "app", "full_name": "target/app",
                     "owner": {"login": "target"}, "private": True, "visibility": "private",
                     "description": backup.MARKER + "123", "default_branch": "main", "archived": False}
        self.settings = {"lfs": False, "archive_suffix": "--archive"}
        self.archive = dict(self.dest, id=102, name="app--archive", full_name="target/app--archive",
                            description=backup.archive_marker(self.dest, self.target, False))
        self.client = backup.GitHub("destination-secret")

    def test_create_verify_archive_then_reuse(self):
        repos = {"target/app": self.dest}
        events = []

        def get(path):
            if path.endswith("/actions/permissions"):
                return {"enabled": False}
            name = path.removeprefix("/repos/")
            if name not in repos:
                raise backup.APIError(404)
            return repos[name].copy()

        def request(path, method, data):
            if method == "POST":
                events.append("create")
                repos["target/app--archive"] = self.archive.copy()
                return repos["target/app--archive"].copy(), {}
            if path.endswith("/topics"):
                self.assertEqual(method, "PUT")
                events.append("topics")
                repos["target/app--archive"]["topics"] = data["names"]
                return {"names": data["names"]}, {}
            self.assertEqual(method, "PATCH")
            events.append("archive" if data == {"archived": True} else "metadata")
            repos["target/app--archive"].update(data)
            return repos["target/app--archive"].copy(), {}

        def copy(*args, **kwargs):
            events.append("copy")
            self.assertEqual(kwargs["expected_source"], self.target)
            self.assertTrue(kwargs["archive_copy"])

        with patch.object(self.client, "get", side_effect=get), \
             patch.object(self.client, "request", side_effect=request), \
             patch.object(self.client, "pages", side_effect=lambda *a: iter(repos.values())), \
             patch.object(backup, "remote_refs", return_value=self.target), \
             patch.object(backup, "mirror_git", side_effect=copy):
            args = (self.client, "target", "Organization", "app", self.dest, self.target,
                    "destination-secret", self.settings, {"app"})
            self.assertEqual(backup.preserve_history(*args), ("target/app--archive", True))
            self.assertEqual(events, ["create", "copy", "topics", "metadata", "archive"])
            self.assertEqual(backup.preserve_history(*args), ("target/app--archive", False))
            self.assertEqual(events, ["create", "copy", "topics", "metadata", "archive"])

    def test_archive_verification_failure_blocks_completion(self):
        with patch.object(self.client, "get", side_effect=[self.dest, self.archive]), \
             patch.object(self.client, "pages", return_value=iter([self.archive])), \
             patch.object(backup, "remote_refs", side_effect=[self.target, {}]), \
             patch.object(backup, "verify_policy"), \
             patch.object(backup, "mirror_git"), patch.object(self.client, "request") as request:
            with self.assertRaises(backup.BackupError):
                backup.preserve_history(self.client, "target", "Organization", "app", self.dest, self.target,
                                        "destination-secret", self.settings, {"app"})
            request.assert_not_called()


class GitTests(unittest.TestCase):
    def test_history_protection_before_sync_and_no_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, dest, archive = root / "source", root / "dest.git", root / "archive.git"

            def git(cwd, *args):
                return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.STDOUT, text=True)

            git(root, "init", "-b", "main", str(source))
            git(source, "config", "user.name", "Backup Test")
            git(source, "config", "user.email", "test@example.invalid")
            (source / "file").write_text("healthy")
            git(source, "add", "file")
            git(source, "commit", "-m", "healthy")
            git(source, "tag", "v1")
            git(root, "init", "--bare", str(dest))
            git(root, "init", "--bare", str(archive))
            args = (str(source), str(dest), "", "")
            events = []

            def protect(refs, changes):
                events.append(changes)
                self.assertEqual(backup.remote_refs(str(dest), ""), refs)
                backup.mirror_git(str(dest), str(archive), "", "", lfs=False, expected_source=refs, archive_copy=True)
                self.assertEqual(backup.remote_refs(str(archive), ""), refs)

            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect), "synchronized")
            (source / "file").unlink()
            git(source, "add", "-u")
            git(source, "commit", "-m", "ordinary deletion")
            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect), "synchronized")
            self.assertEqual(events, [])
            healthy = backup.remote_refs(str(dest), "")
            git(source, "checkout", "--orphan", "replacement")
            git(source, "commit", "--allow-empty", "-m", "replacement history")
            git(source, "branch", "-M", "main")
            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect, dry_run=True), "would archive history")
            self.assertEqual(events, [])
            self.assertEqual(backup.remote_refs(str(dest), ""), healthy)

            def fail(*unused):
                raise backup.BackupError("archive failed")

            with self.assertRaises(backup.BackupError):
                backup.mirror_git(*args, lfs=False, before_update=fail)
            self.assertEqual(backup.remote_refs(str(dest), ""), healthy)
            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect), "synchronized")
            self.assertEqual(events, [["branch history rewrite"]])
            self.assertEqual(backup.remote_refs(str(archive), ""), healthy)
            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect), "unchanged")
            self.assertEqual(len(events), 1)
            git(source, "commit", "--allow-empty", "-m", "new commit")
            self.assertEqual(backup.mirror_git(*args, lfs=False, before_update=protect), "synchronized")
            self.assertEqual(len(events), 1)

    def test_tag_rewrite_prune_and_empty_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, dest, empty = root / "source", root / "dest.git", root / "empty.git"

            def git(cwd, *args):
                return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.STDOUT, text=True)

            git(root, "init", "-b", "main", str(source))
            git(source, "config", "user.name", "Backup Test")
            git(source, "config", "user.email", "test@example.invalid")
            git(source, "commit", "--allow-empty", "-m", "initial")
            git(source, "tag", "v1")
            git(source, "branch", "old")
            git(root, "init", "--bare", str(dest))
            git(root, "init", "--bare", str(empty))
            args = (str(source), str(dest), "", "")
            changes = []
            backup.mirror_git(*args, lfs=False)
            git(source, "commit", "--allow-empty", "-m", "second")
            git(source, "tag", "-f", "v1")
            git(source, "branch", "-D", "old")
            callback = lambda refs, reasons: changes.append(reasons)
            backup.mirror_git(*args, lfs=False, before_update=callback)
            self.assertEqual(changes, [["tag rewrite"]])
            self.assertIn("refs/heads/old", backup.remote_refs(str(dest), ""))
            backup.mirror_git(*args, prune=True, lfs=False, before_update=callback)
            self.assertEqual(changes[-1], ["ref deletion"])
            self.assertNotIn("refs/heads/old", backup.remote_refs(str(dest), ""))
            refs = backup.remote_refs(str(dest), "")
            self.assertEqual(backup.mirror_git(str(empty), str(dest), "", "", prune=True, lfs=False,
                                               before_update=callback), "preserved empty source")
            self.assertEqual(changes[-1], ["empty source"])
            self.assertEqual(backup.remote_refs(str(dest), ""), refs)


    def test_mirror_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, dest = root / "source", root / "dest.git"

            def git(cwd, *args):
                return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.STDOUT, text=True)

            git(root, "init", "-b", "main", str(source))
            git(source, "config", "user.name", "Backup Test")
            git(source, "config", "user.email", "test@example.invalid")
            (source / "file").write_text("hello")
            git(source, "add", "file")
            git(source, "commit", "-m", "initial")
            git(source, "branch", "old")
            git(source, "tag", "v1")
            git(root, "init", "--bare", str(dest))
            self.assertEqual(backup.mirror_git(str(source), str(dest), "", "", lfs=False), "synchronized")
            self.assertEqual(backup.mirror_git(str(source), str(dest), "", "", lfs=False), "unchanged")
            git(source, "branch", "-D", "old")
            git(source, "tag", "-d", "v1")
            self.assertEqual(backup.mirror_git(str(source), str(dest), "", "", lfs=False), "unchanged")
            self.assertIn("refs/heads/old", git(dest, "show-ref"))
            self.assertEqual(backup.mirror_git(str(source), str(dest), "", "", prune=True, lfs=False), "synchronized")
            refs = git(dest, "show-ref")
            self.assertNotIn("refs/heads/old", refs)
            self.assertNotIn("refs/tags/v1", refs)
            self.assertIn("refs/heads/main", refs)

    def test_large_mirror_pushes_in_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, dest = root / "source", root / "dest.git"

            def git(cwd, *args):
                return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.STDOUT, text=True)

            git(root, "init", "-b", "main", str(source))
            git(source, "config", "user.name", "Backup Test")
            git(source, "config", "user.email", "test@example.invalid")
            for index in range(3):
                (source / "file").write_text(str(index))
                git(source, "add", "file")
                git(source, "commit", "-m", f"commit {index}")
            git(root, "init", "--bare", str(dest))

            with patch.object(backup, "PUSH_CHUNK_THRESHOLD", 0), patch.object(backup, "PUSH_BATCH_COMMITS", 1):
                self.assertEqual(backup.mirror_git(str(source), str(dest), "", "", lfs=False), "synchronized")

            source_tip = git(source, "rev-parse", "refs/heads/main").strip()
            dest_tip = git(dest, "rev-parse", "refs/heads/main").strip()
            self.assertEqual(dest_tip, source_tip)


if __name__ == "__main__":
    unittest.main()
