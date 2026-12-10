"""API regression tests. Run with: python manage.py test causal_app.workspace --noinput.

These require the patched application, migrations and declared dependencies.
No real provider request is made by this test suite.
"""
import io
import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from causal_app.models import CausalGraph
from .core import token_digest
from .models import Artifact, GraphOwnership, LLMPermit, RunRecord, Workspace
from .service import WorkspaceError, query_for, reserve, release, snapshot
from .runtime import seeded


class WorkspaceApiTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp(prefix="aitiolin-workspace-test-")
        self.override = override_settings(MEDIA_ROOT=self.media, OPENAI_API_KEY="", OPENAI_MODEL="",
            OPENAI_BASE_URL="https://api.openai.com/v1",
            STORAGES={"default": {"BACKEND": "causal_app.workspace.storage.PrivateStorage"},
                      "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.media, True)
        self.client = self.new_client("ab" * 32)
        self.other = self.new_client("cd" * 32)

    @staticmethod
    def new_client(token, mode="off"):
        client = APIClient(enforce_csrf_checks=True)
        client.credentials(HTTP_X_AITIOLIN_SESSION=token, HTTP_X_AITIOLIN_SEED="42",
                           HTTP_X_AITIOLIN_LLM_MODE=mode)
        return client

    def upload(self, client=None, content=b"T,Y,C\n0,0,1\n1,1,2\n0,1,3\n1,0,4\n"):
        file = SimpleUploadedFile("example.csv", content, content_type="text/csv")
        response = (client or self.client).post("/api/upload_csv/", {"file": file}, format="multipart")
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.json()

    def graph(self):
        data = self.upload()
        payload = {"graph_id": data["graph_id"], "nodes": [
            {**v, "position": {"x": 50 + i * 150, "y": 100}} for i, v in enumerate(data["variables"])],
            "edges": [{"source": "C", "target": "T"}, {"source": "C", "target": "Y"},
                      {"source": "T", "target": "Y"}]}
        response = self.client.post("/api/save_graph/", payload, format="json")
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return CausalGraph.objects.get(pk=data["graph_id"]), data

    def estimate(self, graph, data):
        def image(graph_id, *args, **kwargs):
            relative = f"causal_graphs/causal_graph_{graph_id}.png"
            path = Path(settings.MEDIA_ROOT) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x89PNG\r\n\x1a\nprototype-test")
            return settings.MEDIA_URL + relative
        ids = {v["name"]: v["id"] for v in data["variables"]}
        with patch("causal_app.views.estimate_effect", return_value={"estimated_effect": -.25,
                "method_name": "backdoor.linear_regression", "estimand_string": "ATE under the test DAG"}), \
                patch("causal_app.views.generate_graph_image", side_effect=image):
            response = self.client.post("/api/causal_inference/", {"graph_id": graph.pk,
                "treatment": ids["T"], "outcome": ids["Y"],
                "method_name": "backdoor.linear_regression"}, format="json")
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.json()

    def test_requires_strong_session_header(self):
        self.assertEqual(APIClient().get("/api/workspace/session/").status_code, 401)
        weak = self.new_client("guessable")
        self.assertEqual(weak.get("/api/workspace/session/").status_code, 401)

    def test_invalid_csv_has_no_database_or_file_residue(self):
        file = SimpleUploadedFile("empty.csv", b"T,T\n1,2\n", content_type="text/csv")
        response = self.client.post("/api/upload_csv/", {"file": file}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CausalGraph.objects.count(), 0)
        self.assertFalse(any(p.is_file() for p in Path(self.media).rglob("*")))

    def test_other_session_cannot_read_write_or_enumerate_graph(self):
        graph, _ = self.graph()
        self.assertEqual(self.other.get(f"/api/graphs/{graph.pk}/").status_code, 404)
        self.assertEqual(self.other.post("/api/save_graph/", {"graph_id": graph.pk, "edges": []}, format="json").status_code, 404)
        self.assertEqual(self.other.get("/api/variables/").json(), [])
        self.assertEqual(self.client.get(f"/api/graphs/{graph.pk}/").status_code, 200)

    def test_samples_are_allowlisted_and_have_no_network_dependency(self):
        names = {item["id"] for item in self.client.get("/api/workspace/samples/").json()["samples"]}
        self.assertEqual(names, {"churn", "worldbank"})
        self.assertEqual(self.client.post("/api/workspace/samples/not-a-sample/load/", {}, format="json").status_code, 404)
        with patch("openai.OpenAI") as provider:
            for sample in sorted(names):
                result = self.client.post(f"/api/workspace/samples/{sample}/load/", {}, format="json")
                self.assertEqual(result.status_code, 200, getattr(result, "data", None))
                self.assertTrue(result.json()["treatment_id"])
                self.assertTrue(result.json()["outcome_id"])
            provider.assert_not_called()

    def test_sample_modified_file_is_rejected(self):
        with patch("causal_app.workspace.views.manifest", return_value=[{"id": "churn", "file": "Churn.csv", "git_blob_sha1": "0" * 40}]):
            response = self.client.post("/api/workspace/samples/churn/load/", {}, format="json")
        self.assertEqual(response.status_code, 409)

    def test_bundle_is_recorded_not_recomputed_and_excludes_data_files(self):
        graph, data = self.graph()
        result = self.estimate(graph, data)
        run = result["run_id"]
        original = self.client.get(f"/api/workspace/runs/{run}/bundle/?file_format=zip")
        self.assertEqual(original.status_code, 200)
        self.assertEqual(original["Content-Type"], "application/zip")
        graph.node_positions = {"T": {"x": 999, "y": 999}}
        graph.save(update_fields=["node_positions"])
        with patch("causal_app.views.estimate_effect", side_effect=AssertionError("Export must not estimate")):
            again = self.client.get(f"/api/workspace/runs/{run}/bundle/?file_format=zip")
        self.assertEqual(original.content, again.content)
        with zipfile.ZipFile(io.BytesIO(again.content)) as archive:
            self.assertFalse(any(name.endswith(".csv") for name in archive.namelist()))
            record = json.loads(archive.read("run.json"))
            self.assertFalse(record["raw_data_included"])
            self.assertEqual(record["result"]["estimated_effect"], -.25)
            self.assertNotIn("graph_image", record["result"])
            self.assertEqual(record["seed"]["requested"], 42)
        self.assertEqual(self.other.get(f"/api/workspace/runs/{run}/bundle/").status_code, 404)
        self.assertEqual(self.client.get(f"/api/workspace/runs/{run}/bundle/?file_format=json").status_code, 200)
        self.assertEqual(self.client.get(f"/api/workspace/runs/{run}/bundle/?file_format=bad").status_code, 400)

    def test_private_graph_image_requires_owner(self):
        graph, data = self.graph()
        result = self.estimate(graph, data)
        self.assertTrue(result["graph_image"].startswith("/api/workspace/graphs/"))
        image = self.client.get(result["graph_image"])
        self.assertEqual(image.status_code, 200)
        b"".join(image.streaming_content)
        self.assertEqual(self.other.get(result["graph_image"]).status_code, 404)
        self.assertEqual(self.client.get(f"/media/causal_graphs/causal_graph_{graph.pk}.png").status_code, 404)

    def test_delete_removes_only_owned_data(self):
        graph, data = self.graph()
        self.estimate(graph, data)
        other = self.upload(self.other)
        other_graph = CausalGraph.objects.get(pk=other["graph_id"])
        other_file = Path(other_graph.data_file.path)
        owned_files = [Path(self.media) / a.storage_name for a in Artifact.objects.filter(graph=graph)]
        response = self.client.delete("/api/workspace/session/data/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(CausalGraph.objects.filter(pk=graph.pk).exists())
        self.assertFalse(any(p.exists() for p in owned_files))
        self.assertTrue(other_file.exists())
        self.assertTrue(CausalGraph.objects.filter(pk=other_graph.pk).exists())

    def test_expiry_blocks_access_but_allows_deletion(self):
        data = self.upload()
        Workspace.objects.filter(pk=token_digest("ab" * 32)).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f'/api/graphs/{data["graph_id"]}/').status_code, 410)
        self.assertEqual(self.client.delete("/api/workspace/session/data/").status_code, 200)

    def test_failed_deletion_remains_locked_and_retryable(self):
        data = self.upload()
        with patch("pathlib.Path.unlink", side_effect=PermissionError("test")):
            response = self.client.delete("/api/workspace/session/data/")
        self.assertEqual(response.status_code, 500)
        workspace = Workspace.objects.get(pk=token_digest("ab" * 32))
        self.assertTrue(workspace.deleting)
        self.assertFalse(workspace.busy)
        self.assertTrue(CausalGraph.objects.filter(pk=data["graph_id"]).exists())
        self.assertEqual(self.client.delete("/api/workspace/session/data/").status_code, 200)

    def test_busy_session_rejects_deletion(self):
        self.upload()
        Workspace.objects.filter(pk=token_digest("ab" * 32)).update(busy=True)
        response = self.client.delete("/api/workspace/session/data/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "session_busy")

    def test_retention_does_not_silently_extend_beyond_maximum(self):
        self.client.get("/api/workspace/session/")
        response = self.client.patch("/api/workspace/session/", {"retention_hours": 1}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.patch("/api/workspace/session/", {"retention_hours": 8760}, format="json").status_code, 400)

    def test_purge_only_expired_sessions(self):
        self.upload(); self.upload(self.other)
        Workspace.objects.filter(pk=token_digest("ab" * 32)).update(expires_at=timezone.now() - timedelta(seconds=1))
        call_command("purge_sessions", stdout=io.StringIO())
        self.assertFalse(Workspace.objects.filter(pk=token_digest("ab" * 32)).exists())
        self.assertTrue(Workspace.objects.filter(pk=token_digest("cd" * 32)).exists())

    def test_identification_and_default_estimation_queries_match(self):
        graph, data = self.graph()
        ids = {v["name"]: v["id"] for v in data["variables"]}
        payload = {"treatment": ids["T"], "outcome": ids["Y"]}
        self.assertEqual(query_for(graph, payload), query_for(graph, {**payload, "estimand": "ATE"}))
        self.assertNotEqual(query_for(graph, payload), query_for(graph, {**payload, "estimand": "ATT"}))

    @override_settings(OPENAI_API_KEY="test-key-not-used", OPENAI_MODEL="test-model")
    def test_llm_default_off_then_review_exact_payload_once(self):
        payload = {"variables": ["T", "Y"], "context": "Educational graph"}
        with patch("openai.OpenAI") as provider:
            provider.return_value.chat.completions.create.return_value = SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(content='{"edges":[{"source":"T","target":"Y","directed":true,"reason":"hypothesis"}]}'))])
            self.assertEqual(self.client.post("/api/openai/suggest_edges/", payload, format="json").status_code, 403)
            provider.assert_not_called()
            reviewed_client = self.new_client("ab" * 32, "review")
            pending = reviewed_client.post("/api/openai/suggest_edges/", payload, format="json")
            self.assertEqual(pending.status_code, 409)
            provider.return_value.chat.completions.create.assert_not_called()
            preview = pending.json()["review"]
            approved = reviewed_client.post("/api/openai/suggest_edges/", payload, format="json",
                HTTP_X_AITIOLIN_LLM_APPROVAL=preview["approval_token"])
            self.assertEqual(approved.status_code, 200, getattr(approved, "data", None))
            self.assertEqual(provider.return_value.chat.completions.create.call_args.kwargs, preview["payload"])
            self.assertFalse(preview["payload"]["store"])
            replay = reviewed_client.post("/api/openai/suggest_edges/", payload, format="json",
                HTTP_X_AITIOLIN_LLM_APPROVAL=preview["approval_token"])
            self.assertEqual(replay.status_code, 409)
            self.assertEqual(provider.return_value.chat.completions.create.call_count, 1)

    @override_settings(OPENAI_API_KEY="test-key-not-used", OPENAI_MODEL="test-model")
    def test_changed_or_cross_session_llm_payload_requires_new_review(self):
        first = self.new_client("ab" * 32, "review")
        other = self.new_client("cd" * 32, "review")
        payload = {"variables": ["T", "Y"]}
        with patch("openai.OpenAI") as provider:
            preview = first.post("/api/openai/suggest_edges/", payload, format="json").json()["review"]
            token = preview["approval_token"]
            self.assertEqual(other.post("/api/openai/suggest_edges/", payload, format="json",
                HTTP_X_AITIOLIN_LLM_APPROVAL=token).status_code, 409)
            self.assertEqual(first.post("/api/openai/suggest_edges/", {**payload, "context": "Changed"}, format="json",
                HTTP_X_AITIOLIN_LLM_APPROVAL=token).status_code, 409)
            provider.return_value.chat.completions.create.assert_not_called()

    @override_settings(OPENAI_BASE_URL="http://localhost:11434/v1", OPENAI_MODEL="local-model")
    def test_local_model_server_needs_no_key_and_is_named_in_the_review(self):
        session = self.client.get("/api/workspace/session/").json()
        self.assertTrue(session["llm_available"])
        self.assertEqual(session["llm_destination"], "Model server on this machine (localhost:11434)")
        self.assertEqual(session["llm_model"], "local-model")
        payload = {"variables": ["T", "Y"]}
        reviewed_client = self.new_client("ab" * 32, "review")
        with patch("openai.OpenAI") as provider:
            provider.return_value.chat.completions.create.return_value = SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(
                    content='Here you go:\n```json\n{"edges":[{"source":"T","target":"Y","reason":"hypothesis"}]}\n```'))])
            preview = reviewed_client.post("/api/openai/suggest_edges/", payload, format="json").json()["review"]
            self.assertEqual(preview["provider"], session["llm_destination"])
            self.assertEqual(preview["endpoint"], "http://localhost:11434/v1")
            self.assertEqual(preview["destination_kind"], "this_machine")
            self.assertIn("not to an outside provider", preview["provider_notice"])
            # store is an OpenAI API option; another server may reject a field it does not know.
            self.assertNotIn("store", preview["payload"])
            approved = reviewed_client.post("/api/openai/suggest_edges/", payload, format="json",
                HTTP_X_AITIOLIN_LLM_APPROVAL=preview["approval_token"])
            self.assertEqual(approved.status_code, 200, getattr(approved, "data", None))
            # The reply was wrapped in prose and a code fence, as local models often do.
            self.assertEqual([(e["source"], e["target"]) for e in approved.json()["edges"]], [("T", "Y")])
            self.assertEqual(provider.call_args.kwargs["base_url"], "http://localhost:11434/v1")
            self.assertTrue(provider.call_args.kwargs["api_key"])
            self.assertEqual(provider.return_value.chat.completions.create.call_args.kwargs, preview["payload"])

    def test_llm_is_unavailable_until_a_key_and_a_model_are_set(self):
        def state():
            return self.client.get("/api/workspace/session/").json()
        self.assertFalse(state()["llm_available"])
        self.assertIn("OPENAI_API_KEY", state()["llm_problem"])
        with override_settings(OPENAI_API_KEY="test-key-not-used"):
            self.assertFalse(state()["llm_available"])
            self.assertIn("OPENAI_MODEL", state()["llm_problem"])
            refused = self.new_client("ab" * 32, "review").post(
                "/api/openai/suggest_edges/", {"variables": ["T", "Y"]}, format="json")
            self.assertEqual(refused.status_code, 400)
            self.assertIn("OPENAI_MODEL", refused.json()["error"])
        with override_settings(OPENAI_API_KEY="test-key-not-used", OPENAI_MODEL="test-model"):
            self.assertTrue(state()["llm_available"])
            self.assertEqual(state()["llm_problem"], "")
            self.assertEqual(state()["llm_destination"], "OpenAI API")

    @override_settings(OPENAI_BASE_URL="https://user:secret@llm.example.org:8443/v1", OPENAI_MODEL="some-model")
    def test_other_endpoints_are_named_without_embedded_credentials(self):
        session = self.client.get("/api/workspace/session/").json()
        self.assertEqual(session["llm_destination"], "llm.example.org:8443 (OpenAI-compatible endpoint)")
        with patch("openai.OpenAI"):
            preview = self.new_client("ab" * 32, "review").post(
                "/api/openai/suggest_edges/", {"variables": ["T", "Y"]}, format="json").json()["review"]
        self.assertEqual(preview["endpoint"], "https://llm.example.org:8443/v1")
        self.assertEqual(preview["destination_kind"], "other")
        self.assertNotIn("secret", json.dumps(preview))

    def test_invalid_seed_is_named_in_the_error(self):
        # APIClient credentials override per-call headers, so build bare clients here.
        def with_seed(value):
            client = APIClient()
            client.credentials(HTTP_X_AITIOLIN_SESSION="ab" * 32, HTTP_X_AITIOLIN_SEED=value)
            return client.get("/api/workspace/session/")
        for value in ("", "abc", "-1", "1.5", "4294967296"):
            response = with_seed(value)
            self.assertEqual(response.status_code, 400, value)
            self.assertEqual(response.json()["code"], "invalid_seed", value)
            self.assertIn("seed", response.json()["error"].lower(), value)
        no_header = APIClient()
        no_header.credentials(HTTP_X_AITIOLIN_SESSION="ab" * 32)
        self.assertEqual(no_header.get("/api/workspace/session/").status_code, 200)

    def test_missing_data_file_fails_clearly_not_with_a_500(self):
        graph, data = self.graph()
        Path(graph.data_file.path).unlink()
        ids = {v["name"]: v["id"] for v in data["variables"]}
        response = self.client.post("/api/assess_query/", {"graph_id": graph.pk,
            "treatment": ids["T"], "outcome": ids["Y"]}, format="json")
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json()["code"], "data_file_missing")
        # Record-keeping routes do not snapshot, so the graph stays inspectable.
        self.assertEqual(self.client.get(f"/api/graphs/{graph.pk}/").status_code, 200)

    @override_settings(WORKSPACE_MAX_ACTIVE=2)
    def test_active_session_cap_refuses_only_new_sessions(self):
        self.assertEqual(self.client.get("/api/workspace/session/").status_code, 200)
        self.assertEqual(self.other.get("/api/workspace/session/").status_code, 200)
        third = self.new_client("ef" * 32)
        response = third.get("/api/workspace/session/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "session_limit")
        self.assertFalse(Workspace.objects.filter(pk=token_digest("ef" * 32)).exists())
        self.assertEqual(self.client.get("/api/workspace/session/").status_code, 200)
        Workspace.objects.filter(pk=token_digest("cd" * 32)).update(
            expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(third.get("/api/workspace/session/").status_code, 200)

    def test_purge_removes_every_expired_session_in_one_pass(self):
        tokens = ["a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32, "e5" * 32]
        for token in tokens:
            self.upload(self.new_client(token))
        keys = [token_digest(token) for token in tokens]
        Workspace.objects.filter(pk__in=keys).update(expires_at=timezone.now() - timedelta(seconds=1))
        output = io.StringIO()
        call_command("purge_sessions", stdout=output)
        self.assertFalse(Workspace.objects.filter(pk__in=keys).exists())
        self.assertIn("Deleted: 5", output.getvalue())

    def test_record_keeping_routes_skip_the_rng_lock(self):
        graph, data = self.graph()
        ids = {v["name"]: v["id"] for v in data["variables"]}
        with patch("causal_app.workspace.guard.seeded", wraps=seeded) as lock:
            self.assertEqual(self.client.get(f"/api/graphs/{graph.pk}/").status_code, 200)
            self.assertEqual(self.client.get("/api/workspace/session/").status_code, 200)
            lock.assert_not_called()
            self.client.post("/api/assess_query/", {"graph_id": graph.pk,
                "treatment": ids["T"], "outcome": ids["Y"]}, format="json")
            lock.assert_called_once_with(42)
