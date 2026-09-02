"""Public, synthetic SMT8-style TOML-to-Java generation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import tree_sitter_java
from tree_sitter import Language, Parser

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib

from .workflow import (
    CLASS_NAME,
    FORBIDDEN_SOURCE_PATTERNS,
    PACKAGE_NAME,
    GraphCatalog,
    WorkflowRejection,
)

SUPPORTED_METHODS = {"voltage", "leakage", "functional"}
UNIT_BY_METHOD = {"voltage": "V", "leakage": "A", "functional": "bool"}
PIN_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
PUBLIC_IMPORT = re.compile(r"^import\s+([A-Za-z_][A-Za-z0-9_.]*);$", re.MULTILINE)
PUBLIC_SYMBOLS = ("MeasurementApi", "PublicTestMethod", "TestResult")


@dataclass(frozen=True)
class PublicTestSpec:
    """Validated, product-neutral test-method specification."""

    name: str
    package: str
    method: str
    pin: str
    low_limit: float
    high_limit: float
    force_value: float | bool
    samples: int

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "PublicTestSpec":
        allowed = {
            "name", "package", "method", "pin", "low_limit", "high_limit",
            "force_value", "samples",
        }
        unknown = sorted(set(payload) - allowed)
        missing = sorted(allowed - set(payload))
        if unknown:
            raise WorkflowRejection("unknown_spec_fields", f"Unknown fields: {', '.join(unknown)}")
        if missing:
            raise WorkflowRejection("missing_spec_fields", f"Missing fields: {', '.join(missing)}")
        name = payload["name"]
        package = payload["package"]
        method = payload["method"]
        pin = payload["pin"]
        if not isinstance(name, str) or not CLASS_NAME.fullmatch(name):
            raise WorkflowRejection("invalid_spec_name", "name must be a Java class name")
        if not isinstance(package, str) or not PACKAGE_NAME.fullmatch(package):
            raise WorkflowRejection("invalid_spec_package", "package is not allowed")
        if method not in SUPPORTED_METHODS:
            raise WorkflowRejection("unsupported_method", "method must be voltage, leakage, or functional")
        if not isinstance(pin, str) or not PIN_NAME.fullmatch(pin):
            raise WorkflowRejection("invalid_pin", "pin must be a product-neutral uppercase identifier")
        low = payload["low_limit"]
        high = payload["high_limit"]
        samples = payload["samples"]
        force = payload["force_value"]
        if isinstance(low, bool) or not isinstance(low, (int, float)):
            raise WorkflowRejection("invalid_limits", "limits must be numeric")
        if isinstance(high, bool) or not isinstance(high, (int, float)) or low > high:
            raise WorkflowRejection("invalid_limits", "low_limit must not exceed high_limit")
        if not isinstance(samples, int) or isinstance(samples, bool) or not 1 <= samples <= 10_000:
            raise WorkflowRejection("invalid_samples", "samples must be between 1 and 10000")
        if method == "functional":
            if not isinstance(force, bool) or low != 0 or high != 1:
                raise WorkflowRejection("invalid_functional_spec", "functional force is boolean and limits are 0..1")
        elif isinstance(force, bool) or not isinstance(force, (int, float)):
            raise WorkflowRejection("invalid_force_value", "force_value must be numeric")
        return cls(name, package, method, pin, float(low), float(high), force, samples)

    @classmethod
    def from_toml(cls, source: str | bytes) -> "PublicTestSpec":
        try:
            payload = tomllib.loads(source.decode("utf-8") if isinstance(source, bytes) else source)
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise WorkflowRejection("invalid_toml", "Specification is not valid UTF-8 TOML") from exc
        if set(payload) != {"test"} or not isinstance(payload["test"], dict):
            raise WorkflowRejection("invalid_spec_root", "TOML must contain only a [test] table")
        return cls.from_mapping(payload["test"])


@dataclass(frozen=True)
class JavaArtifact:
    path: str
    source: str


@dataclass(frozen=True)
class PublicValidationReport:
    valid: bool
    syntax_valid: bool
    contract_valid: bool
    security_valid: bool
    groundedness: float
    grounded_symbols: tuple[str, ...]
    issues: tuple[str, ...]


class PublicBundleValidator:
    """Validate all generated sources against the synthetic public SDK graph."""

    def __init__(self) -> None:
        self._parser = Parser(Language(tree_sitter_java.language()))

    def validate(
        self,
        spec: PublicTestSpec,
        artifacts: tuple[JavaArtifact, ...],
        catalog: GraphCatalog,
    ) -> PublicValidationReport:
        issues: list[str] = []
        expected = {
            f"{spec.name}TestMethod.java": f"public final class {spec.name}TestMethod",
            f"{spec.name}TestCase.java": f"public final class {spec.name}TestCase",
            f"{spec.name}DataHandler.java": f"public record {spec.name}DataHandler",
        }
        syntax_valid = all(
            not self._parser.parse(item.source.encode("utf-8")).root_node.has_error
            for item in artifacts
        )
        if not syntax_valid:
            issues.append("java_syntax_error")
        contract_valid = len(artifacts) == 3
        for item in artifacts:
            filename = Path(item.path).name
            if (
                filename not in expected
                or f"package {spec.package};" not in item.source
                or expected.get(filename, "") not in item.source
            ):
                contract_valid = False
                issues.append(f"invalid_artifact_contract:{filename}")
        security_findings = sorted({
            name
            for item in artifacts
            for name, pattern in FORBIDDEN_SOURCE_PATTERNS.items()
            if pattern.search(item.source)
        })
        security_valid = not security_findings
        issues.extend(f"forbidden_source:{name}" for name in security_findings)

        citations = tuple(catalog.get(name, catalog.version) for name in PUBLIC_SYMBOLS)
        cited = {item.qualified_name for item in citations}
        imported = {name for item in artifacts for name in PUBLIC_IMPORT.findall(item.source)}
        ungrounded = imported - cited
        grounded = imported & cited
        groundedness = len(grounded) / len(imported) if imported else 0.0
        if ungrounded or groundedness < 1.0:
            issues.append("incomplete_grounding")
        valid = syntax_valid and contract_valid and security_valid and groundedness == 1.0
        return PublicValidationReport(
            valid, syntax_valid, contract_valid, security_valid, groundedness,
            tuple(sorted(grounded)), tuple(issues),
        )


class PublicSmt8Generator:
    """Generate an original Java TestMethod, TestCase, and DataHandler bundle."""

    @classmethod
    def from_path(cls, path: str | Path) -> tuple[PublicTestSpec, tuple[JavaArtifact, ...]]:
        spec_path = Path(path)
        if spec_path.suffix.casefold() != ".toml" or spec_path.stat().st_size > 32_768:
            raise WorkflowRejection("invalid_spec_file", "Specification must be a TOML file under 32 KiB")
        spec = PublicTestSpec.from_toml(spec_path.read_bytes())
        return spec, cls().generate(spec)

    def generate(self, spec: PublicTestSpec) -> tuple[JavaArtifact, ...]:
        package_path = spec.package.replace(".", "/")
        artifacts = (
            JavaArtifact(f"src/{package_path}/{spec.name}TestMethod.java", self._test_method(spec)),
            JavaArtifact(f"src/{package_path}/{spec.name}TestCase.java", self._test_case(spec)),
            JavaArtifact(f"src/{package_path}/{spec.name}DataHandler.java", self._data_handler(spec)),
        )
        return artifacts

    @staticmethod
    def _test_method(spec: PublicTestSpec) -> str:
        measurement = {
            "voltage": f'measurement.measureVoltage("{spec.pin}", data.forceValue(), data.samples())',
            "leakage": f'measurement.measureLeakage("{spec.pin}", data.forceValue(), data.samples())',
            "functional": f'measurement.executeFunctional("{spec.pin}", data.forceEnabled(), data.samples()) ? 1.0 : 0.0',
        }[spec.method]
        return f"""package {spec.package};

import synthetic.smt8.MeasurementApi;
import synthetic.smt8.PublicTestMethod;
import synthetic.smt8.TestResult;

public final class {spec.name}TestMethod extends PublicTestMethod {{
  private final MeasurementApi measurement;
  private final {spec.name}DataHandler data;

  public {spec.name}TestMethod(MeasurementApi measurement, {spec.name}DataHandler data) {{
    this.measurement = measurement;
    this.data = data;
  }}

  @Override
  public TestResult execute() {{
    double measured = {measurement};
    return evaluate("{spec.name}", measured, data.lowLimit(), data.highLimit());
  }}
}}
"""

    @staticmethod
    def _test_case(spec: PublicTestSpec) -> str:
        return f"""package {spec.package};

import synthetic.smt8.MeasurementApi;
import synthetic.smt8.TestResult;

public final class {spec.name}TestCase {{
  public TestResult run(MeasurementApi measurement) {{
    {spec.name}DataHandler data = {spec.name}DataHandler.defaults();
    return new {spec.name}TestMethod(measurement, data).execute();
  }}
}}
"""

    @staticmethod
    def _data_handler(spec: PublicTestSpec) -> str:
        force_type = "boolean" if spec.method == "functional" else "double"
        force_name = "forceEnabled" if spec.method == "functional" else "forceValue"
        force_literal = str(spec.force_value).lower() if isinstance(spec.force_value, bool) else repr(float(spec.force_value))
        return f"""package {spec.package};

public record {spec.name}DataHandler(
    double lowLimit, double highLimit, {force_type} {force_name}, int samples) {{
  public static {spec.name}DataHandler defaults() {{
    return new {spec.name}DataHandler(
        {spec.low_limit}, {spec.high_limit}, {force_literal}, {spec.samples});
  }}

  public String unit() {{
    return "{UNIT_BY_METHOD[spec.method]}";
  }}
}}
"""


class PublicSmt8Workflow:
    """Parse, generate, validate, and cite a public synthetic Java bundle."""

    def __init__(self, catalog: GraphCatalog):
        self.catalog = catalog
        self.generator = PublicSmt8Generator()
        self.validator = PublicBundleValidator()

    def run_toml(self, source: str | bytes) -> dict[str, Any]:
        try:
            spec = PublicTestSpec.from_toml(source)
            artifacts = self.generator.generate(spec)
            report = self.validator.validate(spec, artifacts, self.catalog)
            if not report.valid:
                return {"status": "rejected", "validation": report.__dict__}
            return {
                "status": "generated",
                "profile": "public-synthetic-smt8-style-v1",
                "spec": spec.__dict__,
                "artifacts": [item.__dict__ for item in artifacts],
                "validation": report.__dict__,
                "fixture_id": self.catalog.fixture_id,
            }
        except WorkflowRejection as exc:
            return {
                "status": "rejected",
                "error": {"code": exc.code, "message": str(exc)},
            }