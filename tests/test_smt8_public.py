import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from graph_mcp.smt8_public import (  # noqa: E402
    PublicSmt8Generator,
    PublicSmt8Workflow,
    PublicTestSpec,
)
from graph_mcp.workflow import GraphCatalog, WorkflowRejection  # noqa: E402


VOLTAGE_TOML = """
[test]
name = "CoreVoltage"
package = "publicdemo.tests"
method = "voltage"
pin = "VCORE"
low_limit = 0.75
high_limit = 0.85
force_value = 0.8
samples = 16
"""


def test_voltage_spec_generates_three_java_artifacts():
    spec = PublicTestSpec.from_toml(VOLTAGE_TOML)
    artifacts = PublicSmt8Generator().generate(spec)

    assert [Path(item.path).name for item in artifacts] == [
        "CoreVoltageTestMethod.java",
        "CoreVoltageTestCase.java",
        "CoreVoltageDataHandler.java",
    ]
    assert 'measurement.measureVoltage("VCORE", data.forceValue(), data.samples())' in artifacts[0].source
    assert "record CoreVoltageDataHandler" in artifacts[2].source


def test_public_workflow_returns_validated_graph_grounded_bundle():
    catalog = GraphCatalog.from_path(ROOT / "fixtures" / "public_smt8_graph.json")
    result = PublicSmt8Workflow(catalog).run_toml(VOLTAGE_TOML)

    assert result["status"] == "generated"
    assert result["profile"] == "public-synthetic-smt8-style-v1"
    assert result["validation"]["valid"] is True
    assert result["validation"]["groundedness"] == 1.0
    assert len(result["artifacts"]) == 3


def test_leakage_and_functional_methods_use_distinct_public_apis():
    leakage = PublicTestSpec.from_mapping({
        "name": "StandbyLeakage", "package": "publicdemo.tests", "method": "leakage",
        "pin": "IDDQ", "low_limit": 0.0, "high_limit": 0.00001,
        "force_value": 1.0, "samples": 32,
    })
    functional = PublicTestSpec.from_mapping({
        "name": "BootFunctional", "package": "publicdemo.tests", "method": "functional",
        "pin": "BOOT_OK", "low_limit": 0, "high_limit": 1,
        "force_value": True, "samples": 1,
    })

    assert "measureLeakage" in PublicSmt8Generator().generate(leakage)[0].source
    functional_source = PublicSmt8Generator().generate(functional)[0].source
    assert "executeFunctional" in functional_source
    assert "? 1.0 : 0.0" in functional_source


def test_unknown_fields_and_product_like_pin_names_fail_closed():
    payload = {
        "name": "CoreVoltage", "package": "publicdemo.tests", "method": "voltage",
        "pin": "private-product-pin", "low_limit": 0.75, "high_limit": 0.85,
        "force_value": 0.8, "samples": 16,
    }
    try:
        PublicTestSpec.from_mapping(payload)
    except WorkflowRejection as exc:
        assert exc.code == "invalid_pin"
    else:
        raise AssertionError("unsafe pin name was accepted")


def test_public_validator_rejects_imports_outside_its_graph_catalog():
    catalog = GraphCatalog.from_path(ROOT / "fixtures" / "public_smt8_graph.json")
    workflow = PublicSmt8Workflow(catalog)
    spec = PublicTestSpec.from_toml(VOLTAGE_TOML)
    artifacts = list(PublicSmt8Generator().generate(spec))
    artifacts[0] = type(artifacts[0])(
        artifacts[0].path,
        artifacts[0].source.replace(
            "import synthetic.smt8",
            "import java.util.List;\n\nimport synthetic.smt8",
            1,
        ),
    )

    report = workflow.validator.validate(spec, tuple(artifacts), catalog)

    assert report.valid is False
    assert "incomplete_grounding" in report.issues


@pytest.mark.skipif(shutil.which("javac") is None, reason="javac is not installed")
def test_all_public_method_families_compile_against_synthetic_sdk():
    specs = [
        PublicTestSpec.from_toml(VOLTAGE_TOML),
        PublicTestSpec.from_mapping({
            "name": "StandbyLeakage", "package": "publicdemo.tests", "method": "leakage",
            "pin": "IDDQ", "low_limit": 0.0, "high_limit": 0.00001,
            "force_value": 1.0, "samples": 32,
        }),
        PublicTestSpec.from_mapping({
            "name": "BootFunctional", "package": "publicdemo.tests", "method": "functional",
            "pin": "BOOT_OK", "low_limit": 0, "high_limit": 1,
            "force_value": True, "samples": 1,
        }),
    ]
    with tempfile.TemporaryDirectory(prefix="public-smt8-java-") as temp_value:
        source_root = Path(temp_value) / "src"
        classes = Path(temp_value) / "classes"
        shutil.copytree(ROOT / "fixtures" / "java_framework" / "src", source_root)
        for spec in specs:
            for artifact in PublicSmt8Generator().generate(spec):
                output = Path(temp_value) / artifact.path
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(artifact.source, encoding="utf-8")
        classes.mkdir()
        completed = subprocess.run(
            [shutil.which("javac"), "--release", "17", "-Xlint:all", "-Werror", "-d", str(classes),
             *map(str, sorted(source_root.rglob("*.java")))],
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert completed.returncode == 0, completed.stderr