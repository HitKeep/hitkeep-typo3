#!/usr/bin/env python3
"""Qualify one candidate ZIP in an offline TYPO3 project with locked dependencies."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

if not __debug__:
    raise SystemExit('Qualification requires Python assertions. Disable optimization and rerun.')

source = Path(__file__).resolve().parents[1]
archive = Path(sys.argv[1]).resolve(strict=True)
php = sys.argv[2] if len(sys.argv) > 2 else '8.4'
assert php in ('8.2', '8.4')
cache = (source / 'build/cache/files').resolve(strict=True)
lock = json.loads((source / 'composer.lock').read_text())
# Both PHP runs can target the same ZIP. Check and install a single snapshot.
snapshot = archive.read_bytes()
with zipfile.ZipFile(BytesIO(snapshot)) as package:
    names = package.namelist()
    assert 'Classes/UserFunc/Tracker.php' in names
    assert 'Configuration/Services.yaml' in names
    assert 'Configuration/Sets/HitKeep/setup.typoscript' in names
    assert not any(name.startswith(('vendor/', 'Tests/', 'public/', 'var/', '.git/', 'tools/')) for name in names)
    assert not any(name.endswith(('.pem', '.log', '.sqlite')) for name in names)
    manifest = json.loads(package.read('composer.json'))
    assert manifest['extra']['typo3/cms']['extension-key'] == 'hitkeep'

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def release(version, name):
    package = {key: manifest[key] for key in ['name', 'type', 'require', 'autoload', 'extra']}
    return dict(package, version=version, dist={'type': 'zip', 'url': 'file:///dist/' + name})

with tempfile.TemporaryDirectory(prefix='hitkeep-typo3-') as temp:
    fixture = Path(temp)
    app, dist = fixture / 'app', fixture / 'dist'
    app.mkdir()
    dist.mkdir()
    candidate = dist / 'candidate.zip'
    candidate.write_bytes(snapshot)
    # Rehearse replacement with a marked development fixture, never a claimed historical release.
    shutil.copy(candidate, dist / 'fixture.zip')
    with zipfile.ZipFile(dist / 'fixture.zip', 'a') as old:
        old.writestr('fixture-only.txt', 'synthetic upgrade marker')
    packages = [release('0.1.0-dev', 'fixture.zip'), release('0.1.0', 'candidate.zip')]
    project = {
        'name': 'hitkeep/typo3-install-fixture', 'type': 'project',
        'repositories': [{'type': 'package', 'package': packages + lock['packages'] + lock['packages-dev']}, {'packagist.org': False}],
        'require': {'hitkeep/typo3': '0.1.0', 'typo3/cms-frontend': manifest['require']['typo3/cms-frontend']},
        'require-dev': manifest['require-dev'], 'autoload-dev': manifest['autoload-dev'],
        'config': {**manifest['config'], 'cache-read-only': True}, 'extra': {'typo3/cms': {'web-dir': 'public'}},
    }
    (app / 'composer.json').write_text(json.dumps(project) + '\n')
    shutil.copytree(source / 'Tests', app / 'Tests')
    shutil.copy(source / 'phpunit.xml', app / 'phpunit.xml')
    evidence = app / 'evidence'
    evidence.mkdir()
    command = [
        'docker', 'run', '--rm', '--pull=never', '--network=none', '--memory=800m', '--cpus=1',
        '--cap-drop=ALL', '--security-opt=no-new-privileges', '--entrypoint', 'php' + php,
        '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp',
        '-v', f'{app}:/app', '-v', f'{dist}:/dist:ro', '-v', f'{cache}:/cache/files:ro',
        '-e', 'COMPOSER_DISABLE_NETWORK=1', '-e', 'COMPOSER_CACHE_DIR=/cache',
        '-e', 'HITKEEP_BROWSER_EVIDENCE=/app/evidence', '-e', 'HITKEEP_BROWSER_HOST=https://analytics.invalid/prefix',
        '-w', '/app', 'ddev/ddev-webserver:v1.25.6',
    ]

    def composer(*args):
        subprocess.run(command + ['/usr/local/bin/composer', *args, '--no-interaction', '--prefer-dist', '--no-progress', '--no-scripts'], check=True)

    def render():
        for html in evidence.glob('*.html'):
            html.unlink()
        result = subprocess.run(command + ['vendor/bin/phpunit', '-c', 'phpunit.xml'], text=True, stdout=subprocess.PIPE)
        print(result.stdout, flush=True)
        result.check_returncode()
        assert 'OK (' in result.stdout, 'PHPUnit must complete without skips'
        assert {file.stem for file in evidence.glob('*.html')} == {'enabled', 'cached', 'private', 'staff', 'disabled', 'removed'}

    composer('install')
    render()
    databases = list((app / 'public').rglob('*.sqlite'))
    assert databases
    before = [digest(path) for path in databases]
    subprocess.run(command + ['/usr/local/bin/composer', 'remove', 'hitkeep/typo3', '--no-interaction', '--no-scripts'], check=True)
    installed = app / 'vendor/hitkeep/typo3'
    assert not installed.exists()
    composer('require', 'hitkeep/typo3:0.1.0-dev')
    assert (installed / 'fixture-only.txt').is_file()
    composer('require', 'hitkeep/typo3:0.1.0')
    assert not (installed / 'fixture-only.txt').exists()
    assert before == [digest(path) for path in databases], 'Package changes modified the content database'
    render()
    versions = subprocess.check_output(command + ['-r', """
        require "vendor/autoload.php";
        echo PHP_VERSION, " / TYPO3 ", Composer\\InstalledVersions::getPrettyVersion("typo3/cms-core"),
             " / SQLite ", SQLite3::version()["versionString"];
    """], text=True)
    archive_sha256 = hashlib.sha256(snapshot).hexdigest()
    if digest(archive) != archive_sha256 or digest(candidate) != archive_sha256:
        raise RuntimeError('The archive changed during qualification. Rerun against the final ZIP.')
    report = f"""# HitKeep 0.1.0 source candidate

PHP {versions}

Archive SHA-256 `{archive_sha256}`

Passed clean installation, cold and warm page rendering, staff and excluded pages, disable and site-set removal.
Composer removed the extension and upgraded a marked development fixture to this ZIP without changing database bytes.
The rendered HTML files accompany this report. Browser delivery requires a separate local check.
"""
    (evidence / 'qualification.md').write_text(report)
    output = source / 'build' / ('evidence-' + php)
    # A previous browser run cannot qualify newly rendered HTML.
    (output / 'browser.json').unlink(missing_ok=True)
    shutil.copytree(evidence, output, dirs_exist_ok=True)
    print(report)
