"""Isolated PyInstaller Analysis checks; no EXE, sensors or installed credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / 'scripts/pyinstaller_hooks'


@pytest.mark.parametrize('installed', [False, True, 'missing'])
def test_optional_profile_data_analysis(tmp_path, installed):
    pytest.importorskip('PyInstaller')
    selected = tmp_path / 'selected'
    selected.mkdir()
    expected = b'{"profile":"exact selected bytes"}\n'
    if installed:
        package = selected / 'bonkscanner_validator'
        package.mkdir()
        (package / '__init__.py').write_text('')
        (package / 'discord_operations.py').write_text(
            'from pathlib import Path\n'
            'profiles=Path(__file__).with_name("discord_enrolled_profiles.json").read_bytes()\n')
        if installed != 'missing':
            (package / 'discord_enrolled_profiles.json').write_bytes(expected)
        (package / 'unrelated.json').write_text('must not ship')
    entry = tmp_path / 'entry.py'
    entry.write_text('import bonkscanner_validator.discord_operations\n' if installed else 'pass\n')
    spec = tmp_path / 'probe.spec'
    spec.write_text(
        'import json\n'
        f'a=Analysis([{str(entry)!r}],pathex=[{str(selected)!r}],hookspath=[{str(HOOKS)!r}])\n'
        'rows=[(dest,source) for dest,source,kind in a.datas if dest.startswith("bonkscanner_validator")]\n'
        f'open({str(tmp_path/"result.json")!r},"w").write(json.dumps(rows))\n')
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-B', '-m', 'PyInstaller', '--noconfirm',
                             '--workpath', str(tmp_path/'work'), str(spec)],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
    if installed == 'missing':
        assert result.returncode != 0
        assert 'discord_enrolled_profiles.json' in result.stderr
        return
    assert result.returncode == 0, result.stderr[-6000:]
    rows = json.loads((tmp_path/'result.json').read_text())
    if not installed:
        assert rows == []
    else:
        assert len(rows) == 1
        dest, source = rows[0]
        assert dest.replace('\\', '/') == 'bonkscanner_validator/discord_enrolled_profiles.json'
        assert Path(source).read_bytes() == expected
        assert Path(source).parent == selected/'bonkscanner_validator'
