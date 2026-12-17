import os
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = [
    ('fiscal-pipeline', 'fiscal-pipeline-dagster-private'),
    ('e4nf6', 'e4nf6-dagster'),
    ('box-office-tracking', 'box-office-tracking-dagster'),
]


def reference(package, digit='a'):
    return f'ghcr.io/ethanfuerst/{package}@sha256:{digit * 64}'


LOCATION, PACKAGE = PACKAGES[0]
IMAGE = reference(PACKAGE)


@pytest.mark.parametrize(
    'operation,location,image,valid',
    [
        ('runtime', '', '', True),
        ('runtime', LOCATION, '', False),
        ('runtime', '', IMAGE, False),
        ('runtime', ' ', '', False),
        ('rollback', LOCATION, '', True),
        ('rollback', '', '', False),
        ('rollback', 'unknown', '', False),
        ('rollback', LOCATION, IMAGE, False),
        ('rollback', LOCATION, ' ', False),
        ('deploy', LOCATION, '', False),
        ('deploy', '', IMAGE, False),
        ('deploy', 'unknown', IMAGE, False),
        ('deploy', LOCATION + ' ', IMAGE, False),
        ('deploy', LOCATION, IMAGE.replace('@sha256:', ':latest-'), False),
        ('deploy', LOCATION, IMAGE[:-1], False),
        ('deploy', LOCATION, reference(PACKAGE, 'A'), False),
        ('deploy', LOCATION, IMAGE + '\n', False),
        ('deploy', LOCATION, reference(PACKAGES[1][1]), False),
        ('', '', '', False),
        ('unknown', '', '', False),
        *(('deploy', name, reference(package), True) for name, package in PACKAGES),
    ],
)
def test_dispatch(tmp_path, operation, location, image, valid):
    env = dict(os.environ, OPERATION=operation, LOCATION=location, IMAGE=image)
    result = subprocess.run(
        ['bash', 'deploy/validate-release.sh'], cwd=ROOT, env=env, capture_output=True
    )
    assert (result.returncode == 0) == valid
    if not valid:
        workflow = (ROOT / '.github/workflows/dagster.yaml').read_text()
        publish = workflow.split('- id: images\n', 1)[1].split('\n  deploy:', 1)[0]
        script = textwrap.dedent(publish.split('run: |\n', 1)[1])
        marker = tmp_path / 'side-effect'
        for name in ('gh', 'docker'):
            executable = tmp_path / name
            executable.write_text('#!/bin/sh\ntouch "$MARKER"\n')
            executable.chmod(0o755)
        result = subprocess.run(
            ['bash', '-c', script],
            cwd=ROOT,
            env=dict(
                env,
                PATH=f"{tmp_path}:{env['PATH']}",
                MARKER=str(marker),
                GITHUB_REPOSITORY='ethanfuerst/chronos',
                GITHUB_REPOSITORY_OWNER='ethanfuerst',
                GITHUB_ACTOR='fixture',
                GH_TOKEN='fixture',
            ),
            capture_output=True,
        )
        assert result.returncode != 0
        assert b'Expected runtime' in result.stderr
        assert not marker.exists()
    if operation not in {'deploy', 'rollback'} and not valid:
        return
    if operation == 'deploy' and not (location or image):
        return

    calls = tmp_path / 'calls'
    gh = tmp_path / 'gh'
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CALLS"\n')
    gh.chmod(0o755)
    env.update(PATH=f"{tmp_path}:{env['PATH']}", CALLS=str(calls))
    target = 'rollback' if operation == 'rollback' else 'deploy'
    result = subprocess.run(['make', target], cwd=ROOT, env=env, capture_output=True)
    assert (result.returncode == 0) == valid
    if not valid:
        assert not calls.exists()
        return
    expected = [
        'workflow',
        'run',
        'dagster.yaml',
        '--ref',
        'main',
        '-f',
        f'operation={operation}',
    ]
    if location:
        expected += ['-f', f'location={location}']
    if image:
        expected += ['-f', f'image={image}']
    assert calls.read_text().splitlines() == expected
    if operation == 'runtime':
        calls.unlink()
        result = subprocess.run(
            ['make', 'deploy', 'LOCATION=$x'], cwd=ROOT, env=env, capture_output=True
        )
        assert result.returncode != 0
        assert not calls.exists()


def test_location_releases(tmp_path):
    release = tmp_path / 'release'
    (release / 'deploy').mkdir(parents=True)
    (release / 'deploy/compose.sh').write_bytes(
        (ROOT / 'deploy/compose.sh').read_bytes()
    )
    script = tmp_path / 'location.sh'
    script.write_text(
        (ROOT / 'deploy/location.sh')
        .read_text()
        .replace('/run/chronos.lock', '"$TEST_LOCK"')
        .replace('/opt/chronos/current', '"$TEST_RELEASE"')
    )
    # macOS lacks flock. The isolated fixture runs one release at a time.
    flock = tmp_path / 'flock'
    flock.write_text('#!/bin/sh\nexit 0\n')
    flock.chmod(0o755)
    docker = tmp_path / 'docker'
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
if [[ $1 == pull ]]; then
  echo "pull $2" >> "$CALLS"
  exit 0
fi
pins=$5
while [[ $1 != up && $1 != exec ]]; do shift; done
echo "$1 $(sed -n 's/^FISCAL_PIPELINE_IMAGE=//p' "$pins")" >> "$CALLS"
if [[ $pins != images.env ]]; then
  [[ $1 != "$FAIL" ]]
fi
"""
    )
    docker.chmod(0o755)
    pins = release / 'images.env'
    calls = tmp_path / 'calls'
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        TEST_LOCK=str(tmp_path / 'lock'),
        TEST_RELEASE=str(release),
        CALLS=str(calls),
    )
    a, b, c = (reference(PACKAGE, digit) for digit in 'abc')
    other = f'E4NF6_IMAGE={reference(PACKAGES[1][1])}\n'

    def expected(current, previous=None):
        history = f'PREVIOUS_FISCAL_PIPELINE_IMAGE={previous}\n' if previous else ''
        return f'{other}FISCAL_PIPELINE_IMAGE={current}\n{history}'

    def activate(target, current, previous=None, *, failure='', rejected=False):
        calls.write_text('')
        result = subprocess.run(
            ['bash', script, LOCATION, target],
            env=dict(env, FAIL=failure),
            capture_output=True,
        )
        assert (result.returncode != 0) == bool(failure or rejected), result.stderr
        assert pins.read_text() == expected(current, previous)
        if rejected:
            assert calls.read_text() == ''
        elif failure:
            assert calls.read_text().splitlines()[-1] == f'up {current}'

    pins.write_text(expected(a))
    activate('rollback', a, rejected=True)
    activate(reference(PACKAGES[1][1]), a, rejected=True)
    activate(b, b, a)
    activate(b, b, a)
    activate('rollback', b, a, failure='up')
    activate('rollback', b, a, failure='exec')
    activate('rollback', a)
    activate('rollback', a, rejected=True)
    activate(b, b, a)
    activate('rollback', a)  # The caller loses this successful response.
    activate(c, c, a)  # The new rollback would replace C with A.
    activate(a, a, c)  # Explicitly deploy A after reviewing C and both pins.
