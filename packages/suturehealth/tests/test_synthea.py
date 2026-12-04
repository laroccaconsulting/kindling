from pathlib import Path

import pytest
from suturehealth.synthea.runner import (
    SyntheaError,
    SyntheaResult,
    build_command,
    check_java,
    parse_java_version,
)


def test_build_command_is_reproducible(tmp_path: Path) -> None:
    cmd = build_command(Path("s.jar"), population=10, seed=7, out_dir=tmp_path, reference_date="2026-01-01")
    assert cmd[:4] == ["java", "-jar", "s.jar", "-s"]
    assert cmd[cmd.index("-s") + 1] == "7"
    assert cmd[cmd.index("-cs") + 1] == "7"
    assert cmd[cmd.index("-r") + 1] == "20260101"
    assert (
        "--exporter.fhir.excluded_resources=DocumentReference,Provenance,ImagingStudy,SupplyDelivery" in cmd
    )
    assert cmd[-1] == "Massachusetts"


def test_config_overrides_preset(tmp_path: Path) -> None:
    cmd = build_command(
        Path("s.jar"),
        population=1,
        seed=1,
        out_dir=tmp_path,
        config={"exporter.fhir.excluded_resources": ""},
        city="Boston",
    )
    assert "--exporter.fhir.excluded_resources=" in cmd
    assert cmd[-2:] == ["Massachusetts", "Boston"]


def test_unknown_preset(tmp_path: Path) -> None:
    with pytest.raises(SyntheaError):
        build_command(Path("s.jar"), population=1, seed=1, out_dir=tmp_path, preset="nope")


def test_bundle_ordering(tmp_path: Path) -> None:
    for name in ["Zed_1.json", "Amy_2.json", "practitionerInformation1.json", "hospitalInformation1.json"]:
        (tmp_path / name).write_text("{}")
    r = SyntheaResult(tmp_path, tmp_path, 1, 1, "x")
    assert [p.name for p in r.bundles] == [
        "hospitalInformation1.json",
        "practitionerInformation1.json",
        "Amy_2.json",
        "Zed_1.json",
    ]


@pytest.mark.parametrize(
    ("output", "major"),
    [
        ('openjdk version "21.0.12.1" 2026-08-18\nOpenJDK Runtime Environment Homebrew', 21),
        ('openjdk version "17" 2021-09-14', 17),
        ('java version "1.8.0_392"\nJava(TM) SE Runtime Environment', 8),
        ("The operation couldn’t be completed. Unable to locate a Java Runtime.", None),
    ],
)
def test_parse_java_version(output: str, major: int | None) -> None:
    assert parse_java_version(output) == major


def _fake_java(tmp_path: Path, output: str, code: int = 0) -> str:
    script = tmp_path / "java"
    script.write_text(f"#!/bin/sh\ncat >&2 <<'OUT'\n{output}\nOUT\nexit {code}\n")
    script.chmod(0o755)
    return str(script)


def test_check_java_accepts_17_plus(tmp_path: Path) -> None:
    assert check_java(_fake_java(tmp_path, 'openjdk version "21.0.2" 2024-01-16')) == 21


def test_check_java_rejects_old_java(tmp_path: Path) -> None:
    with pytest.raises(SyntheaError, match="Found Java 11"):
        check_java(_fake_java(tmp_path, 'openjdk version "11.0.24" 2024-07-16'))


def test_check_java_rejects_macos_stub(tmp_path: Path) -> None:
    stub = _fake_java(
        tmp_path, "The operation couldn’t be completed. Unable to locate a Java Runtime.", code=1
    )
    with pytest.raises(SyntheaError, match="Unable to locate a Java Runtime"):
        check_java(stub)


def test_check_java_missing() -> None:
    with pytest.raises(SyntheaError, match="Java 17"):
        check_java("suture-no-such-java")
