"""The launcher's Desktop / Start menu shortcut never takes another installation's.

The two functions are loaded from Start-Career-Agent.ps1 itself (its syntax
tree), and given synthetic folders in place of the Desktop and the Start menu:
the person's real shortcuts are never read or written here. Every installation
and shortcut below is synthetic.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "Start-Career-Agent.ps1"
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")

HARNESS = r"""
param([string]$Launcher, [string]$Root, [string]$Desktop, [string]$Programs,
      [switch]$Check, [switch]$Force)
$ErrorActionPreference = 'Stop'
$language = 'System.Management.Automation.Language'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Launcher, [ref]$null, [ref]$null)
foreach ($name in 'New-CareerAgentShortcuts', 'Update-CareerAgentShortcuts') {
    $fn = $ast.Find({
        param($n)
        $n -is [type]"$language.FunctionDefinitionAst" -and $n.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
$result = Update-CareerAgentShortcuts -Root $Root -Folders @($Desktop, $Programs) `
    -Check:$Check -Force:$Force
'RESULT=' + (ConvertTo-Json -Compress @{ made = $result })
"""

MAKE_LINK = r"""
param([string]$Path, [string]$Target, [string]$Description)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
$link.TargetPath = $Target
$link.Description = $Description
$link.Save()
"""

READ_LINK = r"""
param([string]$Path)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
ConvertTo-Json -Compress @{
    target = $link.TargetPath; args = $link.Arguments; description = $link.Description
}
"""


def _ps(script: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


class Box:
    """A synthetic computer: Desktop, Start menu, and Career Agent folders."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.desktop, self.programs = tmp / "Desktop", tmp / "Start Menu Programs"
        for folder in (self.desktop, self.programs):
            folder.mkdir()
        for name, text in (
            ("harness.ps1", HARNESS),
            ("make.ps1", MAKE_LINK),
            ("read.ps1", READ_LINK),
        ):
            (tmp / name).write_text(text, encoding="utf-8")

    def install(self, name: str) -> Path:
        root = self.tmp / name
        (root / ".venv" / "Scripts").mkdir(parents=True)
        (root / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"synthetic")
        return root

    @staticmethod
    def pythonw(root: Path) -> str:
        return str(root / ".venv" / "Scripts" / "pythonw.exe")

    def links(self) -> list[Path]:
        return [self.desktop / "Career Agent.lnk", self.programs / "Career Agent.lnk"]

    def make_link(self, path: Path, target: str, description: str = "synthetic") -> None:
        _ps(self.tmp / "make.ps1", str(path), target, description)

    def read_link(self, path: Path) -> dict:
        return json.loads(_ps(self.tmp / "read.ps1", str(path)))

    def run(self, root: Path, *flags: str) -> tuple[bool | None, str]:
        out = _ps(
            self.tmp / "harness.ps1",
            str(LAUNCHER),
            str(root),
            str(self.desktop),
            str(self.programs),
            *flags,
        )
        [line] = [line for line in out.splitlines() if line.startswith("RESULT=")]
        return json.loads(line.removeprefix("RESULT="))["made"], out

    @staticmethod
    def marker(root: Path) -> Path:
        return root / "data" / ".shortcuts-created"


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_first_installation_makes_both_shortcuts_for_itself(box: Box) -> None:
    mine = box.install("Career Agent A")
    made, out = box.run(mine)
    assert made is True
    for link in box.links():
        read = box.read_link(link)
        assert read["target"].lower() == box.pythonw(mine).lower()
        assert str(mine / "scripts" / "desktop.py") in read["args"]
    assert box.marker(mine).read_text(encoding="utf-8-sig").strip() == str(mine)
    assert "shortcut is on your Desktop" in out


def test_this_installations_own_shortcut_is_made_again(box: Box) -> None:
    mine = box.install("Career Agent A")
    for link in box.links():
        box.make_link(link, box.pythonw(mine), "an older one")
    made, _out = box.run(mine)
    assert made is True
    assert all(box.read_link(link)["description"] == "Open Career Agent" for link in box.links())


def test_another_installations_shortcut_is_left_byte_for_byte(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, programs = box.links()
    box.make_link(desktop, box.pythonw(other))
    before = desktop.read_bytes()
    made, out = box.run(mine)
    assert made is False
    assert desktop.read_bytes() == before, "another installation's shortcut was changed"
    assert box.read_link(programs)["target"].lower() == box.pythonw(mine).lower()
    assert "left as it is" in out and str(other) in out
    assert not box.marker(mine).exists(), "the next start must say so again"


def test_a_shortcut_that_cannot_be_read_is_left_as_it_is(box: Box) -> None:
    mine = box.install("Career Agent A")
    desktop, _programs = box.links()
    desktop.write_bytes(b"not a shortcut at all")
    made, out = box.run(mine)
    assert made is False
    assert desktop.read_bytes() == b"not a shortcut at all"
    assert "left as it is" in out


def test_a_shortcut_to_a_folder_that_no_longer_exists_is_given_to_this_one(box: Box) -> None:
    """Moving the folder: the old shortcut opens nothing any more (docs/INSTALL.md)."""
    mine = box.install("Career Agent A")
    desktop, _programs = box.links()
    box.make_link(desktop, str(box.tmp / "Moved away" / ".venv" / "Scripts" / "pythonw.exe"))
    made, _out = box.run(mine)
    assert made is True
    assert box.read_link(desktop)["target"].lower() == box.pythonw(mine).lower()


def test_a_marker_for_this_folder_means_nothing_is_touched(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, programs = box.links()
    box.make_link(desktop, box.pythonw(other))
    before = desktop.read_bytes()
    box.marker(mine).parent.mkdir()
    box.marker(mine).write_text(str(mine), encoding="utf-8")
    made, _out = box.run(mine)
    assert made is None
    assert desktop.read_bytes() == before and not programs.exists()


def test_a_marker_for_another_folder_does_not_lift_the_protection(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, _programs = box.links()
    box.make_link(desktop, box.pythonw(other))
    before = desktop.read_bytes()
    box.marker(mine).parent.mkdir()
    box.marker(mine).write_text(str(other), encoding="utf-8")
    made, _out = box.run(mine)
    assert made is False and desktop.read_bytes() == before


def test_asking_for_the_shortcut_still_never_takes_anothers(box: Box) -> None:
    """Create-Career-Agent-Shortcuts.cmd (-Shortcuts) reports the conflict, exit 1."""
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, _programs = box.links()
    box.make_link(desktop, box.pythonw(other))
    before = desktop.read_bytes()
    made, _out = box.run(mine, "-Force")
    assert made is False and desktop.read_bytes() == before


def test_check_never_makes_shortcuts(box: Box) -> None:
    mine = box.install("Career Agent A")
    made, _out = box.run(mine, "-Check")
    assert made is None and not any(link.exists() for link in box.links())
