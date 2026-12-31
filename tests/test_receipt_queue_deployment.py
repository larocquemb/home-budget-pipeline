import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_queue_overlay_renders_publisher_workers_and_persistent_broker():
    if not shutil.which("kubectl"):
        pytest.skip("kubectl is not installed")
    rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / "deploy/rabbitmq")], text=True)
    resources = {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(rendered)}
    publisher = resources["CronJob", "receipt-processor"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    worker_spec = resources["Deployment", "receipt-worker-arsene"]["spec"]["template"]["spec"]
    worker = worker_spec["containers"][0]
    worker_deployment = resources["Deployment", "receipt-worker-arsene"]["spec"]
    collector_spec = resources["Deployment", "ocr-results-collector"]["spec"]
    collector = collector_spec["template"]["spec"]["containers"][0]
    # Optional result metadata must be understood by every collector before
    # new workers publish it; wave zero still creates their dependencies.
    collector_wave = int(resources["Deployment", "ocr-results-collector"]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
    assert collector_wave > 0
    for name in ('receipt-worker-arsene', 'receipt-worker-longbow', 'receipt-worker-k3s1'):
        assert int(resources["Deployment", name]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) > collector_wave
    assert worker_deployment["strategy"] == {
        "type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
    }
    assert "replicas" not in worker_deployment  # KEDA/HPA owns this field, not Argo CD.
    assert publisher["command"] == worker["command"] == ["ledger"]
    assert publisher["args"] == ["receipts", "publish", "/data/receipts/raw/scanned"]
    assert worker["args"] == ["receipts", "consume"]
    assert publisher["image"] == worker["image"] == collector["image"]
    assert "latest" not in worker["image"]
    assert worker["resources"] == {
        "requests": {"cpu": "1", "memory": "2Gi"},
        "limits": {"cpu": "4", "memory": "8Gi"},
    }
    assert worker_spec["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"] == {
        "nodeSelectorTerms": [{"matchExpressions": [{
            "key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist",
        }]}],
    }
    assert worker_spec["volumes"][0]["persistentVolumeClaim"]["claimName"] == "home-budget-data"
    assert worker_spec["terminationGracePeriodSeconds"] == 900
    for container in (publisher, worker, collector):
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["RABBITMQ_URL"]["valueFrom"]["secretKeyRef"]["name"] == "rabbitmq-secret"
    publisher_env = {entry["name"]: entry for entry in publisher["env"]}
    assert publisher_env["RECEIPT_ORGANIZE_INBOX"]["value"] == "true"
    assert publisher["volumeMounts"][0]["readOnly"] is False
    worker_env = {entry["name"]: entry for entry in worker["env"]}
    assert worker_env["RECEIPT_SOURCE_ROOT"]["value"] == "/data/receipts/raw/scanned"
    assert worker_env["ELECTRONIC_RECEIPT_SOURCE_ROOT"]["value"] == "/data/receipts/raw/electronic"
    assert worker_env["K8S_NODE_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == "spec.nodeName"
    collector_env = {entry["name"]: entry for entry in collector["env"]}
    assert publisher_env["DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == "postgres-secret"
    assert "DATABASE_URL" not in worker_env
    assert worker["envFrom"] == [
        {"secretRef": {"name": "paddle-remote", "optional": True}},
        {"configMapRef": {"name": "ocr-artifact-storage", "optional": True}},
        {"secretRef": {"name": "ocr-artifact-storage", "optional": True}},
    ]
    assert collector_env["DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == "postgres-secret"
    assert collector["args"] == ["receipts", "collect"]
    assert collector_spec["replicas"] == 2
    scaler = resources["ScaledObject", "receipt-worker-arsene"]["spec"]
    assert scaler["scaleTargetRef"] == {
        "name": "receipt-worker-arsene",
        "envSourceContainerName": "receipt-worker",
    }
    assert (scaler["minReplicaCount"], scaler["maxReplicaCount"]) == (1, 16)
    assert worker_spec["nodeSelector"] == {"kubernetes.io/hostname": "arsene"}
    longbow_deployment = resources["Deployment", "receipt-worker-longbow"]["spec"]
    longbow_spec = longbow_deployment["template"]["spec"]
    longbow_worker = longbow_spec["containers"][0]
    assert longbow_deployment["replicas"] == 1
    longbow_scaler = resources["ScaledObject", "receipt-worker-longbow"]["spec"]
    assert (longbow_scaler["minReplicaCount"], longbow_scaler["maxReplicaCount"]) == (1, 2)
    assert longbow_scaler["scaleTargetRef"]["name"] == "receipt-worker-longbow"
    assert longbow_spec["nodeSelector"] == {"kubernetes.io/hostname": "longbow"}
    control_plane = resources["Deployment", "receipt-worker-k3s1"]["spec"]
    assert control_plane["replicas"] == 1
    control_spec = control_plane["template"]["spec"]
    assert control_spec["nodeSelector"] == {"kubernetes.io/hostname": "k3s1"}
    assert "affinity" not in control_spec
    control_worker = control_spec["containers"][0]
    assert control_worker["image"] == worker["image"]
    assert control_worker["resources"] == {
        "requests": {"cpu": "1", "memory": "2Gi"},
        "limits": {"cpu": "1", "memory": "4Gi"},
    }
    assert longbow_worker["resources"] == {
        "requests": {"cpu": "1", "memory": "2Gi"},
        "limits": {"cpu": "2", "memory": "8Gi"},
    }
    assert {key: value for key, value in longbow_worker.items() if key != "resources"} == {
        key: value for key, value in worker.items() if key != "resources"
    }
    assert longbow_spec["volumes"] == worker_spec["volumes"]
    for deployment in (worker_deployment, longbow_deployment):
        assert deployment["template"]["metadata"]["labels"]["workload"] == "receipt-worker"
    # Preserve the existing immutable selector, and keep the new pool disjoint.
    assert worker_deployment["selector"] == {"matchLabels": {"app": "receipt-worker-arsene"}}
    assert longbow_deployment["selector"] == {"matchLabels": {"app": "receipt-worker-longbow"}}
    assert scaler["cooldownPeriod"] == 600
    assert scaler["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleDown"] == {
        "stabilizationWindowSeconds": 600,
        "selectPolicy": "Min",
        "policies": [{"type": "Pods", "value": 1, "periodSeconds": 300}],
    }
    trigger = scaler["triggers"][0]
    assert trigger == {
        "type": "rabbitmq",
        "metadata": {
            "hostFromEnv": "RABBITMQ_URL",
            "protocol": "amqp",
            "queueName": "receipts.v1.work",
            "mode": "QueueLength",
            "value": "1",
            "activationValue": "0",
        },
    }
    for container in (publisher, worker):
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["RECEIPT_SOURCE_ROOT"]["value"] == "/data/receipts/raw/scanned"
        assert env["ELECTRONIC_RECEIPT_SOURCE_ROOT"]["value"] == "/data/receipts/raw/electronic"
        assert env["HOME_BUDGET_OCR_CACHE"]["valueFrom"]["configMapKeyRef"] == {
            "name": "receipt-runtime-config", "key": "HOME_BUDGET_OCR_CACHE",
        }
    broker = resources["StatefulSet", "rabbitmq"]["spec"]
    assert broker["replicas"] == 1
    assert broker["volumeClaimTemplates"][0]["metadata"]["name"] == "rabbitmq-data"
    broker_container = broker["template"]["spec"]["containers"][0]
    assert {port["containerPort"] for port in broker_container["ports"]} >= {
        5672, 15672, 15692,
    }
    service_ports = {
        port["name"]: port["port"]
        for port in resources["Service", "rabbitmq"]["spec"]["ports"]
    }
    assert service_ports["prometheus"] == 15692
    rabbit_config = resources["ConfigMap", "rabbitmq-config"]["data"]
    assert "rabbitmq_prometheus" in rabbit_config["enabled_plugins"]
    assert any(
        mount["mountPath"] == "/etc/rabbitmq/enabled_plugins"
        and mount["subPath"] == "enabled_plugins"
        for mount in broker_container["volumeMounts"]
    )
    assert ("Secret", "rabbitmq-secret") not in resources
    assert ("ConfigMap", "receipt-runtime-config") not in resources


@pytest.mark.parametrize("overlay", [
    "rabbitmq", "rabbitmq-private", "rabbitmq-private-logging", "rabbitmq-private-telemetry",
])
def test_worker_pools_share_configuration_and_immutable_images(overlay):
    if not shutil.which("kubectl"):
        pytest.skip("kubectl is not installed")
    rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / "deploy" / overlay)], text=True)
    resources = {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(rendered)}
    arsene = resources["Deployment", "receipt-worker-arsene"]["spec"]["template"]["spec"]
    longbow = resources["Deployment", "receipt-worker-longbow"]["spec"]["template"]["spec"]
    publisher = resources["CronJob", "receipt-processor"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert len(arsene["containers"]) == len(longbow["containers"]) == 1
    arsene_worker, longbow_worker = arsene["containers"][0], longbow["containers"][0]
    assert {key: value for key, value in arsene_worker.items() if key != "resources"} == {
        key: value for key, value in longbow_worker.items() if key != "resources"
    }
    assert arsene_worker["resources"]["limits"]["cpu"] == "4"
    assert longbow_worker["resources"]["limits"]["cpu"] == "2"
    assert arsene["volumes"] == longbow["volumes"]
    assert longbow["containers"][0]["image"] == publisher["image"]
    if overlay == "rabbitmq-private-telemetry":
        env = {item["name"]: item for item in longbow["containers"][0]["env"]}
        assert env["HOME_BUDGET_TELEMETRY_ENABLED"]["value"] == "true"
        assert env["K8S_NODE_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == "spec.nodeName"
        assert any(volume.get("secret", {}).get("secretName") == "receipt-telemetry-client-tls"
                   for volume in longbow["volumes"])


def test_rabbitmq_secret_example_uses_cross_namespace_service_dns():
    secret = yaml.safe_load((ROOT / "k8s/rabbitmq-secret.example.yaml").read_text())
    assert secret["stringData"]["RABBITMQ_URL"] == (
        "amqp://receipts:REPLACE_ME@"
        "rabbitmq.home-budget.svc.cluster.local:5672/receipts"
    )


def test_default_deployment_remains_local_and_ci_exercises_live_broker():
    base = (ROOT / "k8s/kustomization.yaml").read_text()
    assert "rabbitmq" not in base
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    integration = workflow["jobs"]["postgres-integration"]
    assert "rabbitmq" in integration["services"]
    step = next(step for step in integration["steps"] if "TEST_RABBITMQ_URL" in step.get("env", {}))
    assert "make test-integration" in step["run"]
    makefile = (ROOT / "Makefile").read_text()
    integration_target = makefile.split("test-integration:\n", 1)[1].split("\n\n", 1)[0]
    assert "-m integration" in integration_target
