"""Build the same installable archive locally and in GitHub Releases."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / 'mods' / 'agent-browser'
if __name__ == '__main__':
    archive = ROOT / 'dist' / 'herdr-agent-browser.zip'
    archive.parent.mkdir(exist_ok=True)
    release_files = [ROOT / 'README.md', ROOT / 'install.py', ROOT / 'Herdr에 적용.command',
                     ROOT / 'docs/images/herdr-concurrent-subagents.png', ROOT / 'docs/images/herdr-session-connect.png']
    release_files.extend(sorted(p for p in MOD.rglob("*") if p.suffix in {'.py', '.js', '.json'}))
    with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as bundle:
        for path in release_files:
            bundle.write(path, Path('herdr-agent-browser') / path.relative_to(ROOT))
    print(archive)
