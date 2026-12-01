"""The launcher's Desktop / Start menu shortcut never takes another one unasked.

The functions are loaded from Start-Career-Agent.ps1 itself (its syntax tree),
and given synthetic folders in place of the Desktop and the Start menu: the
person's real shortcuts are never read or written here. Every installation and
shortcut below is synthetic.

Starting Career Agent takes no shortcut but its own. Asking for the shortcut
(-Shortcuts, Create-Career-Agent-Shortcuts.cmd) may take another Career Agent
folder's, only after one yes typed at the keyboard; never one of another
program, nor one that cannot be read.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "Start-Career-Agent.ps1"
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")

# -Answer yes / no stands in for the person at the keyboard (and counts the
# questions); -Answer real keeps the launcher's own Read-CareerAgentConsent.
HARNESS = r"""
param([string]$Launcher, [string]$Root, [string]$Desktop, [string]$Programs,
      [string]$Answer = 'real', [switch]$Check, [switch]$Force)
$ErrorActionPreference = 'Stop'
$language = 'System.Management.Automation.Language'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Launcher, [ref]$null, [ref]$null)
$names = 'New-CareerAgentShortcuts', 'Read-CareerAgentConsent', 'Update-CareerAgentShortcuts'
foreach ($name in $names) {
    $fn = $ast.Find({
        param($n)
        $n -is [type]"$language.FunctionDefinitionAst" -and $n.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
$script:asked = 0
if ($Answer -ne 'real') {
    function Read-CareerAgentConsent {
        param([string]$Question)
        $script:asked++
        Write-Host "ASKED: $Question"
        return ($Answer -eq 'yes')
    }
}
$result = Update-CareerAgentShortcuts -Root $Root -Folders @($Desktop, $Programs) `
    -Check:$Check -Force:$Force
'RESULT=' + (ConvertTo-Json -Compress @{ made = $result; asked = $script:asked })
"""

MAKE_LINK = r"""
param([string]$Path, [string]$Target, [string]$Arguments, [string]$WorkingDirectory,
      [string]$Description)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
$link.TargetPath = $Target
if ($Arguments) { $link.Arguments = $Arguments }
if ($WorkingDirectory) { $link.WorkingDirectory = $WorkingDirectory }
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

PLACES = ["Desktop", "Start menu"]


def _ps(script: Path, *args: str, stdin: str = "", non_interactive: bool = True) -> str:
    command = ["powershell", "-NoProfile"]
    if non_interactive:
        command.append("-NonInteractive")
    command += ["-ExecutionPolicy", "Bypass", "-File", str(script), *args]
    done = subprocess.run(command, capture_output=True, text=True, input=stdin, timeout=120)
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
        (root / "scripts").mkdir()
        (root / "scripts" / "desktop.py").write_text("# synthetic\n", encoding="utf-8")
        return root

    @staticmethod
    def pythonw(root: Path) -> str:
        return str(root / ".venv" / "Scripts" / "pythonw.exe")

    def links(self) -> list[Path]:
        return [self.desktop / "Career Agent.lnk", self.programs / "Career Agent.lnk"]

    def link(self, place: str) -> Path:
        return self.links()[PLACES.index(place)]

    def make_link(self, path: Path, target: str, description: str = "synthetic") -> None:
        _ps(self.tmp / "make.ps1", str(path), target, "", "", description)

    def career_link(self, path: Path, root: Path, description: str = "Open Career Agent") -> None:
        """The shortcut every launcher since v0.2.0-beta.3 writes for `root`."""
        arguments = '"' + str(root / "scripts" / "desktop.py") + '"'
        _ps(self.tmp / "make.ps1", str(path), self.pythonw(root), arguments, str(root), description)

    def read_link(self, path: Path) -> dict:
        return json.loads(_ps(self.tmp / "read.ps1", str(path)))

    def opens(self, path: Path) -> str:
        return self.read_link(path)["target"].lower()

    def run(
        self,
        root: Path,
        *flags: str,
        answer: str = "real",
        stdin: str = "",
        non_interactive: bool = True,
    ) -> tuple[bool | None, int, str]:
        out = _ps(
            self.tmp / "harness.ps1",
            str(LAUNCHER),
            str(root),
            str(self.desktop),
            str(self.programs),
            answer,
            *flags,
            stdin=stdin,
            non_interactive=non_interactive,
        )
        [line] = [line for line in out.splitlines() if line.startswith("RESULT=")]
        result = json.loads(line.removeprefix("RESULT="))
        return result["made"], result["asked"], out

    def ask_for_shortcuts(self, root: Path, answer: str) -> tuple[bool | None, int, str]:
        """Create-Career-Agent-Shortcuts.cmd, with `answer` typed at the keyboard."""
        return self.run(root, "-Force", answer=answer)

    @staticmethod
    def marker(root: Path) -> Path:
        return root / "data" / ".shortcuts-created"


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# 1. A new installation.


def test_a_first_installation_makes_both_shortcuts_for_itself(box: Box) -> None:
    mine = box.install("Career Agent A")
    made, asked, out = box.run(mine)
    assert made is True and asked == 0
    for link in box.links():
        read = box.read_link(link)
        assert read["target"].lower() == box.pythonw(mine).lower()
        assert str(mine / "scripts" / "desktop.py") in read["args"]
    assert box.marker(mine).read_text(encoding="utf-8-sig").strip() == str(mine)
    assert "shortcut is on your Desktop" in out


# 2. The same installation.


def test_this_installations_own_shortcut_is_made_again_without_asking(box: Box) -> None:
    mine = box.install("Career Agent A")
    for link in box.links():
        box.career_link(link, mine, "an older one")
    for flags in ((), ("-Force",)):
        made, asked, _out = box.run(mine, *flags, answer="no")
        assert made is True and asked == 0
    assert all(box.read_link(link)["description"] == "Open Career Agent" for link in box.links())


# 3. Another installation still there, nobody asked for the shortcut.


@pytest.mark.parametrize("place", PLACES)
def test_starting_never_takes_another_installations_shortcut(box: Box, place: str) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    taken = box.link(place)
    free = box.links()[1 - PLACES.index(place)]
    box.career_link(taken, other)
    before = taken.read_bytes()
    made, asked, out = box.run(mine, answer="yes")
    assert made is False and asked == 0, "a start never asks and never takes"
    assert taken.read_bytes() == before, "another installation's shortcut was changed"
    assert box.opens(free) == box.pythonw(mine).lower(), "the free place still gets one"
    assert "left as it is" in out and str(other) in out
    assert "Create-Career-Agent-Shortcuts.cmd" in out and "asks first" in out
    assert not box.marker(mine).exists(), "the next start must say so again"


# 4. Another installation still there, the person asks and says yes.


@pytest.mark.parametrize("place", PLACES)
def test_asking_and_saying_yes_takes_the_other_installations_shortcut(box: Box, place: str) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    taken = box.link(place)
    box.career_link(taken, other)
    made, asked, out = box.ask_for_shortcuts(mine, "yes")
    assert made is True and asked == 1
    assert box.opens(taken) == box.pythonw(mine).lower()
    assert f"now opens: {other}" in out and f"would open: {mine}" in out
    assert str(taken) in out
    assert box.marker(mine).exists()


def test_one_question_names_every_shortcut_it_would_take(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    for link in box.links():
        box.career_link(link, other)
    made, asked, out = box.ask_for_shortcuts(mine, "yes")
    assert made is True and asked == 1, "one question per operation"
    assert all(str(link) in out for link in box.links())
    assert out.index(str(box.links()[1])) < out.index("ASKED:"), "listed before the question"
    assert all(box.opens(link) == box.pythonw(mine).lower() for link in box.links())


# 5. The person says no.


@pytest.mark.parametrize("place", PLACES)
def test_saying_no_keeps_the_other_installations_shortcut(box: Box, place: str) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    taken = box.link(place)
    box.career_link(taken, other)
    before = taken.read_bytes()
    made, asked, out = box.ask_for_shortcuts(mine, "no")
    assert made is False and asked == 1
    assert taken.read_bytes() == before
    assert "left as it is" in out
    assert not box.marker(mine).exists()


# 6. No one at the keyboard: a yes on the input is never taken as consent.


@pytest.mark.parametrize("non_interactive", [True, False], ids=["NonInteractive", "piped"])
def test_with_no_one_at_the_keyboard_nothing_is_taken(box: Box, non_interactive: bool) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    for link in box.links():
        box.career_link(link, other)
    before = [link.read_bytes() for link in box.links()]
    made, _asked, out = box.run(
        mine, "-Force", answer="real", stdin="y\nyes\n", non_interactive=non_interactive
    )
    assert made is False
    assert [link.read_bytes() for link in box.links()] == before
    assert "No one can answer here" in out


# 7. A shortcut of another program.


@pytest.mark.parametrize("place", PLACES)
def test_another_programs_shortcut_is_never_taken(box: Box, place: str) -> None:
    mine = box.install("Career Agent A")
    taken = box.link(place)
    tool = box.tmp / "Some Tool" / "tool.exe"
    tool.parent.mkdir()
    tool.write_bytes(b"synthetic")
    box.make_link(taken, str(tool))
    before = taken.read_bytes()
    for flags, answer in (((), "yes"), (("-Force",), "yes")):
        made, asked, out = box.run(mine, *flags, answer=answer)
        assert made is False and asked == 0, "nothing to ask about"
        assert taken.read_bytes() == before
        assert "not Career Agent" in out and "never replaced" in out


# 8. A shortcut that cannot be read.


@pytest.mark.parametrize("place", PLACES)
def test_a_shortcut_that_cannot_be_read_is_never_taken(box: Box, place: str) -> None:
    mine = box.install("Career Agent A")
    taken = box.link(place)
    taken.write_bytes(b"not a shortcut at all")
    for flags in ((), ("-Force",)):
        made, asked, out = box.run(mine, *flags, answer="yes")
        assert made is False and asked == 0
        assert taken.read_bytes() == b"not a shortcut at all"
        assert "could not be read" in out


# 9. A Career Agent folder on a drive not connected now (its program is not
#    found): that is no proof the installation is gone.


@pytest.mark.parametrize("place", PLACES)
def test_a_shortcut_to_a_folder_not_reachable_now_is_kept_on_start(box: Box, place: str) -> None:
    mine = box.install("Career Agent A")
    away = box.tmp / "Drive not connected" / "Career Agent"
    taken = box.link(place)
    box.career_link(taken, away)
    before = taken.read_bytes()
    made, asked, out = box.run(mine)
    assert made is False and asked == 0
    assert taken.read_bytes() == before
    assert str(away) in out


def test_a_shortcut_to_a_folder_not_reachable_now_moves_only_on_yes(box: Box) -> None:
    mine = box.install("Career Agent A")
    away = box.tmp / "Drive not connected" / "Career Agent"
    desktop, _programs = box.links()
    box.career_link(desktop, away)
    before = desktop.read_bytes()
    made, asked, _out = box.ask_for_shortcuts(mine, "no")
    assert made is False and asked == 1 and desktop.read_bytes() == before
    made, asked, _out = box.ask_for_shortcuts(mine, "yes")
    assert made is True and asked == 1
    assert box.opens(desktop) == box.pythonw(mine).lower()


def test_a_missing_program_alone_is_no_proof_it_was_career_agent(box: Box) -> None:
    mine = box.install("Career Agent A")
    desktop, _programs = box.links()
    box.make_link(desktop, str(box.tmp / "Gone" / "tool.exe"))
    before = desktop.read_bytes()
    for flags in ((), ("-Force",)):
        made, asked, _out = box.run(mine, *flags, answer="yes")
        assert made is False and asked == 0 and desktop.read_bytes() == before


# 10. Updating from beta.3 to beta.4: two folders, both kept.


def test_updating_keeps_the_old_shortcuts_until_the_person_moves_them(box: Box) -> None:
    beta3, beta4 = (
        box.install("Career Agent v0.2.0-beta.3"),
        box.install("Career Agent v0.2.0-beta.4"),
    )
    for link in box.links():
        box.career_link(link, beta3)
    box.marker(beta3).parent.mkdir()
    box.marker(beta3).write_text(str(beta3), encoding="utf-8")
    old_tree = _tree(beta3)
    before = [link.read_bytes() for link in box.links()]

    for _start in range(2):  # trying beta.4 out, more than once
        made, asked, out = box.run(beta4)
        assert made is False and asked == 0
        assert [link.read_bytes() for link in box.links()] == before
        assert str(beta3) in out
    assert not box.marker(beta4).exists()

    made, asked, _out = box.ask_for_shortcuts(beta4, "no")  # not yet
    assert made is False and asked == 1
    assert [link.read_bytes() for link in box.links()] == before

    made, asked, _out = box.ask_for_shortcuts(beta4, "yes")  # decided to update
    assert made is True and asked == 1
    assert all(box.opens(link) == box.pythonw(beta4).lower() for link in box.links())
    assert box.marker(beta4).read_text(encoding="utf-8-sig").strip() == str(beta4)
    assert _tree(beta3) == old_tree, "the old folder is kept exactly as it was"

    made, asked, _out = box.run(beta4)
    assert made is None and asked == 0, "the next start has nothing to do"


# The marker and -Check.


def test_a_marker_for_this_folder_means_nothing_is_touched(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, programs = box.links()
    box.career_link(desktop, other)
    before = desktop.read_bytes()
    box.marker(mine).parent.mkdir()
    box.marker(mine).write_text(str(mine), encoding="utf-8")
    made, _asked, _out = box.run(mine)
    assert made is None
    assert desktop.read_bytes() == before and not programs.exists()


def test_a_marker_for_another_folder_does_not_lift_the_protection(box: Box) -> None:
    mine, other = box.install("Career Agent A"), box.install("Career Agent B")
    desktop, _programs = box.links()
    box.career_link(desktop, other)
    before = desktop.read_bytes()
    box.marker(mine).parent.mkdir()
    box.marker(mine).write_text(str(other), encoding="utf-8")
    made, _asked, _out = box.run(mine)
    assert made is False and desktop.read_bytes() == before


def test_check_never_makes_shortcuts(box: Box) -> None:
    mine = box.install("Career Agent A")
    made, asked, _out = box.run(mine, "-Check")
    assert made is None and asked == 0
    assert not any(link.exists() for link in box.links())
