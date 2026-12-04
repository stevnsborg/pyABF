"""Static checks of deploy/kubernetes: references resolve and every pod meets the restricted profile."""

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

K8S = Path(__file__).resolve().parents[1] / "deploy" / "kubernetes"
SECRETS = {"oa-api-secrets", "oa-migrate-secrets"}   # created by hand: docs/DEPLOYMENT.md, step 4


def _kustomization(folder: Path) -> dict:
    return yaml.safe_load((folder / "kustomization.yaml").read_text())


def _documents(folder: Path) -> list[dict]:
    """The resources of a kustomization, following folder references (no transformations)."""
    docs = []
    for entry in _kustomization(folder).get("resources", []):
        path = (folder / entry).resolve()
        docs += _documents(path) if path.is_dir() else [d for d in yaml.safe_load_all(path.read_text()) if d]
    return docs


def _pod_specs(docs):
    for d in docs:
        spec = d.get("spec", {})
        if d["kind"] in ("Deployment", "Job"):
            yield d, spec["template"]
        elif d["kind"] == "CronJob":
            yield d, spec["jobTemplate"]["spec"]["template"]


ALL = _documents(K8S / "overlays" / "production") + _documents(K8S / "overlays" / "production" / "migrate")


def test_every_resource_path_exists():
    for folder in (K8S / "base", K8S / "migrate", K8S / "overlays" / "production",
                   K8S / "overlays" / "production" / "migrate"):
        for entry in _kustomization(folder).get("resources", []):
            assert (folder / entry).exists(), f"{folder}/{entry}"


def test_names_are_unique_and_kinds_expected():
    keys = [(d["kind"], d["metadata"]["name"]) for d in ALL]
    assert len(keys) == len(set(keys))
    assert {k for k, _ in keys} == {"Namespace", "ServiceAccount", "Deployment", "Service", "PodDisruptionBudget",
                                    "HorizontalPodAutoscaler", "NetworkPolicy", "CronJob", "HTTPRoute", "Job"}


def test_overlays_use_the_same_image():
    images = [_kustomization(K8S / "overlays" / "production" / sub)["images"] for sub in ("", "migrate")]
    assert images[0] == images[1]


PODS = list(_pod_specs(ALL))


@pytest.mark.parametrize(("owner", "template"), PODS, ids=[owner["metadata"]["name"] for owner, _ in PODS])
def test_pods_are_restricted_and_labelled(owner, template):
    labels, spec = template["metadata"]["labels"], template["spec"]
    assert labels["app.kubernetes.io/part-of"] == "oa"   # selected by the egress NetworkPolicy
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert spec["automountServiceAccountToken"] is False
    for c in spec["containers"]:
        assert c["image"] == "oa-api"
        sc = c["securityContext"]
        assert sc == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                      "capabilities": {"drop": ["ALL"]}}
        assert {"name": "tmp", "mountPath": "/tmp"} in c["volumeMounts"]
        assert "memory" in c["resources"]["limits"]
        refs = [e.get("secretRef", e.get("configMapRef"))["name"] for e in c["envFrom"]]
        assert set(refs) <= SECRETS | {"oa-api-config"}


def test_api_probes_and_service():
    deployment = next(d for d in ALL if d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["readinessProbe"]["httpGet"]["path"] == "/health/ready"
    assert container["livenessProbe"]["httpGet"]["path"] == "/health"
    service = next(d for d in ALL if d["kind"] == "Service")
    assert service["spec"]["selector"] == deployment["spec"]["selector"]["matchLabels"]


def test_headers_are_not_trusted_by_default():
    literals = _kustomization(K8S / "base")["configMapGenerator"][0]["literals"]
    assert "ACTOR_HEADERS_TRUSTED=0" in literals
