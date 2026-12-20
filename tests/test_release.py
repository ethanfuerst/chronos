import importlib.util
import json
import os
import runpy
import shlex
import subprocess
import sys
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
    if valid:
        package = dict(PACKAGES).get(location, '')
        assert result.returncode == 0
        assert result.stdout.decode().strip() == package
    else:
        assert result.returncode == 1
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
                PATH=f'{tmp_path}:{env["PATH"]}',
                MARKER=str(marker),
                GITHUB_REPOSITORY='ethanfuerst/chronos',
                GITHUB_REPOSITORY_OWNER='ethanfuerst',
                GITHUB_ACTOR='fixture',
                GH_TOKEN='fixture',
            ),
            capture_output=True,
        )
        assert result.returncode == 1
        assert not marker.exists()
    if operation not in {'deploy', 'rollback'} and not valid:
        return
    if operation == 'deploy' and not (location or image):
        return

    calls = tmp_path / 'calls'
    gh = tmp_path / 'gh'
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CALLS"\n')
    gh.chmod(0o755)
    env.update(PATH=f'{tmp_path}:{env["PATH"]}', CALLS=str(calls))
    target = 'rollback' if operation == 'rollback' else 'deploy'
    result = subprocess.run(['make', target], cwd=ROOT, env=env, capture_output=True)
    assert (result.returncode == 0) == valid
    if not valid:
        assert not calls.exists()
        return
    expected = [('--ref', 'main'), ('-f', f'operation={operation}')]
    if location:
        expected.append(('-f', f'location={location}'))
    if image:
        expected.append(('-f', f'image={image}'))
    gh_args = calls.read_text().splitlines()
    assert gh_args[:3] == ['workflow', 'run', 'dagster.yaml']
    assert sorted(zip(gh_args[3::2], gh_args[4::2], strict=True)) == sorted(expected)
    if operation == 'runtime':
        calls.unlink()
        result = subprocess.run(
            ['make', 'deploy', 'LOCATION=$x'], cwd=ROOT, env=env, capture_output=True
        )
        assert result.returncode != 0
        assert not calls.exists()


def fixture_compose(root):
    return (ROOT / 'deploy/compose.sh').read_text().replace('/etc/chronos/', f'{root}/')


@pytest.mark.parametrize(
    'enabled,tunnel',
    [
        ([], False),
        ([PACKAGES[1]], True),
        ([PACKAGES[0], PACKAGES[2]], False),
        (PACKAGES, True),
    ],
)
def test_release_selection(tmp_path, enabled, tunnel):
    (tmp_path / 'runtime.env').write_text('POSTGRES_PASSWORD=fixture\n')
    if tunnel:
        (tmp_path / 'tunnel.env').write_text('CLOUDFLARE_TUNNEL_TOKEN=fixture\n')
    pins = tmp_path / 'images.env'
    pins.write_text(
        f'DAGSTER_IMAGE={reference("chronos")}\n'
        + ''.join(
            f'{name.upper().replace("-", "_")}_IMAGE={reference(package)}\n'
            for name, package in reversed(enabled)
        )
        + ''.join(
            f'PREVIOUS_{name.upper().replace("-", "_")}_IMAGE={reference(package, "b")}\n'
            for name, package in reversed(PACKAGES)
        )
    )
    result = subprocess.run(
        [
            'bash',
            '-eu',
            '-c',
            fixture_compose(tmp_path)
            + """
compose_for_images "$1"
write_workspace "$1" > "$2"
"${compose[@]}" config --format json
""",
            'compose',
            pins,
            tmp_path / 'workspace.yaml',
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    services = json.loads(result.stdout)['services']
    names = [name for name, _ in enabled]
    expected = {'postgres', 'webserver', 'daemon', *names}
    if tunnel:
        expected.add('cloudflared')
    assert services.keys() == expected
    workspace = (tmp_path / 'workspace.yaml').read_text().splitlines()
    if names:
        assert workspace[0] == 'load_from:'
        assert [
            line.split()[-1] for line in workspace if 'location_name:' in line
        ] == names
    else:
        assert workspace == ['load_from: []']
    for name, package in enabled:
        service = services[name]
        assert service['image'] == reference(package)
        assert service['environment']['DAGSTER_CURRENT_IMAGE'] == reference(package)
        context = json.loads(service['environment']['DAGSTER_CONTAINER_CONTEXT'])[
            'docker'
        ]
        destination = f'/run/secrets/{name}-modal.toml'
        assert f'MODAL_CONFIG_PATH={destination}' in context['env_vars']
        assert set(context['container_kwargs']['volumes']) == {
            'chronos_compute_logs:/var/log/dagster',
            f'/etc/chronos/{name}-modal.toml:{destination}:ro',
        }
        assert any(
            mount['type'] == 'bind'
            and mount['source'] == f'/etc/chronos/monitoring/{name}'
            and mount['target'] == '/run/chronos/monitoring'
            and mount['read_only']
            for mount in service['volumes']
        )
    if len(names) == len(PACKAGES):
        assert set(names) == runpy.run_path(str(ROOT / 'deploy/probe.py'))['LOCATIONS']


def test_location_releases(tmp_path):
    release = tmp_path / 'release'
    (release / 'deploy').mkdir(parents=True)
    (release / 'deploy/compose.sh').write_text(fixture_compose(tmp_path))
    (release / 'dagster').mkdir()
    for name in ('workspace.active', 'workspace.fiscal-pipeline', 'workspace.e4nf6'):
        (release / 'dagster' / f'{name}.yaml').write_text(
            'load_from:\n' if name == 'workspace.active' else ''
        )
    python = tmp_path / 'python3'
    python.write_text(
        '#!/bin/sh\n'
        'case "$*" in *" --deployment .images."*) [ "$FAIL" != exec ] ;; '
        '*) cat >/dev/null ;; esac\n'
    )
    python.chmod(0o755)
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
[[ $* != *" config --format json" ]] || exit 0
pins=$5
while [[ $1 != up && $1 != exec ]]; do shift; done
echo "$1" >> "$CALLS"
if [[ $1 == up ]]; then
  sed -n 's/^FISCAL_PIPELINE_IMAGE=//p' "$pins" > "$LIVE_IMAGE"
fi
[[ $pins == images.env || $1 != "$FAIL" ]]
"""
    )
    docker.chmod(0o755)
    pins = release / 'images.env'
    calls = tmp_path / 'calls'
    live_image = tmp_path / 'live-image'
    env = dict(
        os.environ,
        PATH=f'{tmp_path}:{os.environ["PATH"]}',
        TEST_LOCK=str(tmp_path / 'lock'),
        TEST_RELEASE=str(release),
        CALLS=str(calls),
        LIVE_IMAGE=str(live_image),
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
        assert sorted(pins.read_text().splitlines()) == sorted(
            expected(current, previous).splitlines()
        )
        if rejected:
            assert calls.read_text() == ''
        elif failure:
            assert live_image.read_text().strip() == current

    modal = tmp_path / f'{LOCATION}-modal.toml'
    decoy = tmp_path / 'decoy'
    decoy.mkdir()
    box_office, box_package = PACKAGES[2]
    (decoy / f'{box_office}-modal.toml').write_text('fixture')
    env['CHRONOS_MODAL_CONFIG_DIR'] = str(decoy)
    pins.write_text(expected(a, b))
    calls.write_text('')
    workspace = release / 'dagster/workspace.active.yaml'
    before = workspace.read_bytes()
    for name, image in ((box_office, reference(box_package)), ('unknown', a)):
        result = subprocess.run(
            ['bash', script, name, image], env=dict(env, FAIL=''), capture_output=True
        )
        assert result.returncode == 1
        assert pins.read_text() == expected(a, b)
        assert workspace.read_bytes() == before
        assert not calls.read_text()
    for kind in ('missing', 'empty', 'directory'):
        if kind == 'empty':
            modal.touch()
        elif kind == 'directory':
            modal.unlink()
            modal.mkdir()
        activate(b, a, b, rejected=True)
        activate('rollback', a, b, rejected=True)
    modal.rmdir()
    modal.write_text('fixture')
    pins.write_text(expected(a, reference(PACKAGES[1][1])))
    activate('rollback', a, reference(PACKAGES[1][1]), rejected=True)
    pins.write_text(expected(a))
    activate(reference(PACKAGES[1][1]), a, rejected=True)
    activate(b, b, a)
    activate(b, b, a)
    activate('rollback', b, a, failure='up')
    activate('rollback', b, a, failure='exec')
    activate('rollback', a)  # The caller loses this successful response.
    activate('rollback', a, rejected=True)
    activate(c, c, a)  # The new rollback would replace C with A.
    activate(a, a, c)  # Explicitly deploy A after reviewing C and both pins.


@pytest.fixture
def queued_release(tmp_path):
    def git(cwd, *args):
        return subprocess.check_output(['git', '-C', cwd, *args], text=True).strip()

    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '--object-format=sha256', '-b', 'main')
    git(origin, 'config', 'user.name', 'Fixture')
    git(origin, 'config', 'user.email', 'fixture@example.invalid')
    (origin / 'infra').touch()
    (origin / 'deploy').mkdir()
    for name in ('validate-release.sh', 'check-infrastructure.py'):
        (origin / 'deploy' / name).write_bytes((ROOT / 'deploy' / name).read_bytes())
    git(origin, 'add', '.')
    git(origin, 'commit', '-m', 'A')
    checkout = tmp_path / 'checkout'
    git(tmp_path, 'clone', str(origin), str(checkout))
    a = git(origin, 'rev-parse', 'HEAD')
    revisions = [a]
    for label in 'BCD':
        if label == 'C':
            policy = origin / 'deploy/validate-release.sh'
            policy.write_text(
                policy.read_text().replace(
                    '[[ ${IMAGE-} =~ $pattern ]]',
                    f'[[ ${{IMAGE-}} =~ $pattern && $IMAGE != {reference(PACKAGE, "b")} ]]',
                )
            )
        if label == 'D':
            (origin / 'infra').write_text('new infrastructure')
        git(origin, 'commit', '-am', label, '--allow-empty')
        revisions.append(git(origin, 'rev-parse', 'HEAD'))

    workflow = (ROOT / '.github/workflows/dagster.yaml').read_text()
    deploy = workflow.split('\n  deploy:', 1)[1]
    preflight = deploy.split('run: |\n', 1)[1].split('      - uses:', 1)[0]
    ssh = deploy.split('run: |\n', 2)[2]
    assert "github.event_name == 'push' && 'runtime' || inputs.operation" in deploy

    scripts = {
        'gh': """#!/usr/bin/env bash
set -eu
if [[ $2 == --paginate ]]; then
  shift 2
fi
case "$2" in
  users/*)
    echo "package $(git rev-parse HEAD) ${2##*/}" >> "$CALLS"
    if read -r next < "$CHANGES"; then
      git -C "$ORIGIN" update-ref refs/heads/main "$next"
      tail -n +2 "$CHANGES" > "$CHANGES.tmp"
      mv "$CHANGES.tmp" "$CHANGES"
    fi
    [[ $VISIBILITY != error ]] || exit 1
    echo "$VISIBILITY" ;;
  */commits/main)
    [[ $APPLIED != api-error ]] || exit 75
    git -C "$ORIGIN" rev-parse main ;;
  */actions/*)
    printf '[{"total_count":1,"workflow_runs":[{"run_started_at":"2026-01-01","event":"push","conclusion":"success","head_sha":"%s"}]}]\n' "$APPLIED" ;;
  *) exit 2 ;;
esac
""",
        'ssh': """#!/usr/bin/env bash
echo "ssh $(git rev-parse HEAD) ${!#}" >> "$CALLS"
""",
    }
    for name, script in scripts.items():
        executable = tmp_path / name
        executable.write_text(script)
        executable.chmod(0o755)

    def run(
        head,
        *,
        advance=(),
        operation='deploy',
        location=LOCATION,
        image=IMAGE,
        visibility='private',
        applied=a,
        published=None,
    ):
        git(origin, 'update-ref', 'refs/heads/main', head)
        git(checkout, 'checkout', '--detach', a)
        calls = tmp_path / 'calls'
        changes = tmp_path / 'changes'
        changes.write_text(''.join(sha + '\n' for sha in advance))
        (checkout / 'dagster').mkdir()
        env = dict(
            os.environ,
            PATH=f'{tmp_path}:{os.environ["PATH"]}',
            CALLS=str(calls),
            ORIGIN=str(origin),
            CHANGES=str(changes),
            VISIBILITY=visibility,
            APPLIED=applied,
            GITHUB_SHA=a,
            GITHUB_SERVER_URL='https://github.com',
            GITHUB_REPOSITORY='example/chronos',
            GITHUB_REPOSITORY_OWNER='fixture',
            GH_TOKEN='fixture',
            OPERATION=operation,
            LOCATION=location,
            IMAGE=image,
            LOCATION_IMAGE=image if published is None else published,
            RUNTIME_IMAGE=IMAGE if operation == 'runtime' else '',
            SSH_KEY='fixture',
            KNOWN_HOSTS='fixture',
            RUNNER_TEMP=str(tmp_path),
        )
        result = subprocess.run(
            ['bash', '-c', 'bash -c "$PREFLIGHT" && bash -c "$DEPLOY"'],
            cwd=checkout,
            env=dict(
                env, PREFLIGHT=textwrap.dedent(preflight), DEPLOY=textwrap.dedent(ssh)
            ),
            capture_output=True,
            text=True,
        )
        events = calls.read_text().splitlines() if calls.exists() else []
        packages = [line.split()[1:] for line in events if line.startswith('package ')]
        deployments = [
            line.split(' ', 2)[1:] for line in events if line.startswith('ssh ')
        ]
        return result, packages, deployments

    return revisions, run


@pytest.mark.parametrize('scenario', ['queued', 'refresh', 'policy', 'drift'])
def test_queued_deploy(queued_release, scenario):
    (_, b, c, d), run = queued_release
    image = reference(PACKAGE, 'b') if scenario == 'policy' else IMAGE
    advances = {'queued': (), 'refresh': (c,), 'policy': (c,), 'drift': (c, d)}
    result, packages, deployments = run(b, advance=advances[scenario], image=image)
    if scenario == 'drift':
        assert result.returncode == 75
        assert c in result.stderr and d in result.stderr
        assert packages == [[b, PACKAGE], [c, PACKAGE]]
        assert not deployments
    elif scenario == 'policy':
        assert result.returncode == 1
        assert packages == [[b, PACKAGE]]
        assert not deployments
    else:
        assert result.returncode == 0, result.stderr
        revision = b if scenario == 'queued' else c
        assert [revision, PACKAGE] in packages
        ((deployed_revision, command),) = deployments
        assert deployed_revision == revision
        assert shlex.split(command) == [
            'bash',
            '/opt/chronos/current/deploy/location.sh',
            LOCATION,
            IMAGE,
        ]


@pytest.mark.parametrize(
    'overrides',
    [
        {'location': 'unknown'},
        {'image': IMAGE[:-1]},
        {'image': reference(PACKAGES[1][1])},
        {'visibility': 'public'},
        {'visibility': 'error'},
        {'applied': 'api-error'},
        {'operation': 'runtime', 'image': '', 'location': ''},
        {
            'operation': 'rollback',
            'image': '',
            'location': 'unknown',
            'published': 'rollback',
        },
        {'operation': 'rollback', 'published': 'rollback'},
        {'operation': 'rollback', 'image': '', 'published': 'rollback'},
    ],
)
def test_preflight_rejects_before_ssh(queued_release, overrides):
    (a, b, _, _), run = queued_release
    invalid_rollback = overrides.get('operation') == 'rollback' and (
        overrides.get('image', IMAGE) or overrides.get('location', LOCATION) != LOCATION
    )
    result, packages, deployments = run(a if invalid_rollback else b, **overrides)
    assert result.returncode != 0
    if invalid_rollback or 'image' in overrides or 'location' in overrides:
        assert not packages
    assert not deployments


def test_unapplied_infrastructure_rejects_before_ssh(queued_release):
    (_, _, c, d), run = queued_release
    result, packages, deployments = run(d, applied=c)
    assert result.returncode == 1
    assert [d, PACKAGE] in packages
    assert not deployments


@pytest.mark.parametrize('operation', ['rollback', 'runtime'])
def test_event_bound_deployment(queued_release, operation):
    (a, _, _, _), run = queued_release
    runtime = operation == 'runtime'
    result, packages, deployments = run(
        a,
        operation=operation,
        image='',
        location='' if runtime else LOCATION,
        published='' if runtime else 'rollback',
    )
    assert result.returncode == 0, result.stderr
    assert not packages
    ((revision, command),) = deployments
    assert revision == a
    expected = (
        ['deploy/install.sh', a, IMAGE]
        if runtime
        else ['/opt/chronos/current/deploy/location.sh', LOCATION, 'rollback']
    )
    _, separator, arguments = command.rpartition('bash ')
    assert separator and shlex.split(arguments) == expected


@pytest.mark.parametrize(
    'handler,failure,compensation_fails,status',
    [
        ('install', 'stop', False, 80),
        ('install', 'postgres', False, 81),
        ('install', 'run', False, 82),
        ('install', 'switch', False, 83),
        ('install', 'timers', False, 89),
        ('install', 'pull', False, 1),
        ('location', 'replace', False, 84),
        ('location', 'exec', False, 85),
        ('location', 'workspace', False, 86),
        ('location', 'clients', False, 87),
        ('location', 'promote', False, 88),
        ('location', 'exec', True, 90),
        ('location', 'pull', False, 1),
    ],
)
def test_host_failure_stage(tmp_path, handler, failure, compensation_fails, status):
    release = tmp_path / 'release'
    (release / 'deploy').mkdir(parents=True)
    (release / 'dagster').mkdir()
    (release / 'images.env').touch()
    (release / 'dagster/workspace.yaml').touch()
    (release / 'dagster/workspace.active.yaml').touch()
    (tmp_path / 'backup.env').write_text('fixture')
    (release / 'deploy/compose.sh').write_text(fixture_compose(tmp_path))
    (tmp_path / f'{LOCATION}-modal.toml').write_text('fixture')
    script = (
        (ROOT / f'deploy/{handler}.sh')
        .read_text()
        .replace('/run/chronos.lock', '"$TEST_ROOT/lock"')
        .replace('/opt/chronos/current', '"$TEST_ROOT/release"')
        .replace('/etc/chronos/backup.env', '"$TEST_ROOT/backup.env"')
    )
    stub = tmp_path / 'stub'
    stub.write_text(
        """#!/usr/bin/env bash
set -eu
case ${0##*/}:$* in
  docker:pull*|docker:*' pull') stage=pull ;;
  docker:*' stop '*) stage=stop ;;
  docker:*' up '*postgres) stage=postgres ;;
  docker:*' run '*) stage=run ;;
  docker:*' --remove-orphans '*) stage=switch ;;
  docker:*' --force-recreate '*) stage=clients ;;
  docker:*' rm '*)
    [[ $COMPENSATION_FAILS == False ]] || exit 89
    touch "$TEST_ROOT/restoring"
    stage=remove ;;
  docker:*' up '*) stage=replace ;;
  docker:*' exec '*|python3:*' --deployment .images.'*) stage=exec ;;
  cat:*workspace.fiscal-pipeline*) stage=workspace ;;
  mv:-Tf*) exit 0 ;;
  mv:*'.images.'*) stage=promote ;;
  systemctl:enable*) stage=timers ;;
  *) stage=other ;;
esac
if [[ $stage == "$FAILURE" && ! -e $TEST_ROOT/restoring ]]; then
  touch "$TEST_ROOT/failed"
  exit 89
fi
if [[ ${0##*/} == mv || ${0##*/} == cat ]]; then
  exec "/bin/${0##*/}" "$@"
fi
"""
    )
    stub.chmod(0o755)
    for name in (
        'age',
        'python3',
        'flock',
        'docker',
        'install',
        'systemctl',
        'mv',
        'cat',
    ):
        (tmp_path / name).symlink_to(stub)
    (release / 'dagster/workspace.fiscal-pipeline.yaml').touch()
    args = (
        [LOCATION, IMAGE] if handler == 'location' else ['a' * 64, reference('chronos')]
    )
    result = subprocess.run(
        ['bash', '-c', script, handler, *args],
        cwd=release,
        env=dict(
            os.environ,
            PATH=f'{tmp_path}:{os.environ["PATH"]}',
            TEST_ROOT=str(tmp_path),
            FAILURE=failure,
            COMPENSATION_FAILS=str(compensation_fails),
        ),
        capture_output=True,
    )
    assert result.returncode == status, result.stderr
    assert (tmp_path / 'failed').exists()


@pytest.mark.parametrize(
    'runtime,local_status,remote_status,extract_status,message',
    [
        (True, 0, 80, 0, 'stopping dagster clients'),
        (True, 0, 81, 0, 'starting postgresql'),
        (True, 0, 82, 0, 'database migration or schema verification'),
        (True, 0, 83, 0, 'switching the runtime'),
        (False, 0, 84, 0, 'replacing the code location'),
        (False, 0, 85, 0, 'release validation'),
        (False, 0, 86, 0, 'updating the dagster workspace'),
        (False, 0, 87, 0, 'recreating the dagster clients'),
        (False, 0, 88, 0, 'promoting the release or image pins'),
        (True, 0, 89, 0, 'chronos timers'),
        (False, 0, 90, 0, 'release containment or compensation'),
        (False, 0, 91, 0, None),
        (False, 0, 255, 0, None),
        (True, 0, 255, 0, None),
        (True, 89, 0, 0, None),
        (True, 0, 89, 89, None),
        (True, 89, 82, 0, None),
        (True, 0, 0, 0, ''),
        (False, 0, 0, 0, ''),
    ],
)
def test_ssh_release_output(
    tmp_path, runtime, local_status, remote_status, extract_status, message
):
    temp = tmp_path / 'runner'
    temp.mkdir()
    commands = {
        'tar': """#!/usr/bin/env bash
if [[ $1 == -cf ]]; then
  echo 'private-fixture tar stderr' >&2
  exit "$LOCAL_STATUS"
fi
echo 'private-fixture extraction stderr' >&2
if [[ $EXTRACT_STATUS == 0 ]]; then
  mkdir deploy
  printf 'exit %s\n' "$REMOTE_STATUS" > deploy/install.sh
fi
exit "$EXTRACT_STATUS"
""",
        'ssh': """#!/usr/bin/env bash
echo 'private-fixture SSH stdout'
echo 'private-fixture SSH stderr' >&2
if [[ -n $RUNTIME_IMAGE && $REMOTE_STATUS != 255 ]]; then
  bash -c "${!#}"
else
  exit "$REMOTE_STATUS"
fi
""",
    }
    for name, body in commands.items():
        command = tmp_path / name
        command.write_text(body)
        command.chmod(0o755)
    workflow = (ROOT / '.github/workflows/dagster.yaml').read_text()
    script = workflow.split('- name: Deploy over private SSH', 1)[1].split(
        'run: |\n', 1
    )[1]
    result = subprocess.run(
        [
            'bash',
            '-c',
            textwrap.dedent(script).replace('/opt/chronos', str(tmp_path / 'host')),
        ],
        env=dict(
            os.environ,
            PATH=f'{tmp_path}:{os.environ["PATH"]}',
            RUNNER_TEMP=str(temp),
            RUNTIME_IMAGE=reference('chronos') if runtime else '',
            GITHUB_SHA='a' * 64,
            LOCATION=LOCATION,
            LOCATION_IMAGE=IMAGE,
            SSH_KEY='private-fixture key',
            KNOWN_HOSTS='private-fixture host key',
            LOCAL_STATUS=str(local_status),
            REMOTE_STATUS=str(remote_status),
            EXTRACT_STATUS=str(extract_status),
        ),
        text=True,
        capture_output=True,
    )
    assert result.returncode == (0 if message == '' else 1)
    assert result.stdout == ''
    assert 'private-fixture' not in result.stderr
    if message is None:
        assert (
            result.stderr
            == 'Deployment failed. Check the host privately before retrying.\n'
        )
    elif message:
        assert message in result.stderr.lower()
        assert len(result.stderr.splitlines()) == 1
    else:
        assert result.stderr == ''
    assert not list(temp.iterdir())


@pytest.mark.parametrize('drift', [None, 'image', 'source', 'content', 'stopped'])
def test_release_inventory_matches_live_clients(tmp_path, monkeypatch, drift):
    spec = importlib.util.spec_from_file_location(
        'check_release', ROOT / 'deploy/check_release.py'
    )
    inventory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inventory)
    workspace = tmp_path / 'workspace.active.yaml'
    workspace.write_bytes(b'expected workspace')
    container = {
        'Id': 'web-id',
        'Config': {'Labels': {'com.docker.compose.service': 'webserver'}},
        'Image': 'old-id' if drift == 'image' else 'new-id',
        'State': {'Status': 'exited' if drift == 'stopped' else 'running'},
        'Mounts': [
            {
                'Destination': inventory.WORKSPACE,
                'Type': 'bind',
                'RW': False,
                'Source': 'old-release' if drift == 'source' else str(workspace),
            }
        ],
    }
    replies = {
        'ps': b'web-id',
        'inspect': json.dumps([container]).encode(),
        'image': b'new-id\n',
        'exec': b'old inode' if drift == 'content' else workspace.read_bytes(),
    }
    monkeypatch.setattr(inventory, 'docker', lambda operation, *_: replies[operation])
    config = {'name': 'fixture', 'services': {'webserver': {'image': 'fixture@digest'}}}
    assert inventory.check(config, str(workspace)) is (drift is None)


def test_runtime_retry_checks_schema_and_repairs_timers(tmp_path):
    candidate = tmp_path / 'candidate'
    active = tmp_path / 'active'
    for release in (candidate, active):
        (release / 'deploy').mkdir(parents=True)
        (release / 'dagster').mkdir()
        (release / 'deploy/compose.sh').write_text(
            fixture_compose(tmp_path)
            + """
check_release() {
  printf 'check %s %s\n' "${PWD##*/}" "$*" >> "$TRACE"
  [[ $* == *--retry || ! -e "$STATE/partial" ]]
}
"""
        )
        for name in ('workspace', 'workspace.fiscal-pipeline', 'workspace.e4nf6'):
            (release / 'dagster' / f'{name}.yaml').write_bytes(
                (ROOT / 'dagster' / f'{name}.yaml').read_bytes()
            )
    retained = (
        f'PREVIOUS_BOX_OFFICE_TRACKING_IMAGE={reference(PACKAGES[2][1], "b")}\n'
        f'E4NF6_IMAGE={reference(PACKAGES[1][1])}\n'
        f'PREVIOUS_E4NF6_IMAGE={reference(PACKAGES[1][1], "b")}\n'
        f'FISCAL_PIPELINE_IMAGE={IMAGE}\n'
    )
    (active / 'images.env').write_text(
        f'DAGSTER_IMAGE={reference("chronos", "b")}\n' + retained
    )
    (tmp_path / f'{LOCATION}-modal.toml').write_text('fixture')
    (active / 'revision').write_text('b' * 64 + '\n')
    (tmp_path / 'current').symlink_to(active)
    (tmp_path / 'backup.env').write_text('fixture')
    script = (
        (ROOT / 'deploy/install.sh')
        .read_text()
        .replace('/run/chronos.lock', '"$STATE/lock"')
        .replace('/opt/chronos/current', '"$STATE/current"')
        .replace('/etc/chronos/backup.env', '"$STATE/backup.env"')
        .replace(
            'mv -Tf current',
            """"$PYTHON" -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' current""",
        )
    )
    stub = tmp_path / 'stub'
    stub.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s %s\n' "${0##*/}" "$*" >> "$TRACE"
case ${0##*/}:$* in
  docker:*' stop '*) rm -f "$STATE/clients-running" ;;
  docker:*' --remove-orphans '*)
    touch "$STATE/clients-running"
    if [[ $FAIL == switch ]]; then
      touch "$STATE/partial"
      exit 1
    fi
    rm -f "$STATE/partial" ;;
  docker:*' python -') cat >/dev/null ;;
  systemctl:enable*--now*)
    for timer in "${@:3}"; do
      touch "$STATE/$timer"
    done ;;
  systemctl:is-active*chronos-backup.timer) [[ $FAIL != timer ]] ;;
esac
"""
    )
    stub.chmod(0o755)
    for name in ('age', 'python3', 'flock', 'docker', 'install', 'systemctl'):
        (tmp_path / name).symlink_to(stub)
    trace = tmp_path / 'trace'
    env = dict(
        os.environ,
        PATH=f'{tmp_path}:{os.environ["PATH"]}',
        STATE=str(tmp_path),
        TRACE=str(trace),
        PYTHON=sys.executable,
    )

    def run(release, failure):
        result = subprocess.run(
            ['bash', '-c', script, 'install', 'a' * 64, reference('chronos')],
            cwd=release,
            env=dict(env, FAIL=failure),
            capture_output=True,
        )
        return result.returncode

    modal = tmp_path / 'e4nf6-modal.toml'
    decoy = tmp_path / 'decoy'
    decoy.mkdir()
    (decoy / modal.name).write_text('fixture')
    env['CHRONOS_MODAL_CONFIG_DIR'] = str(decoy)
    for kind in ('missing', 'empty', 'directory'):
        if kind == 'empty':
            modal.touch()
        elif kind == 'directory':
            modal.unlink()
            modal.mkdir()
        trace.write_text('')
        assert run(candidate, '') == 1
        assert (tmp_path / 'current').resolve() == active
        assert 'docker ' not in trace.read_text()
    modal.rmdir()
    modal.write_text('fixture')
    trace.write_text('')
    assert run(candidate, 'switch') == 83
    assert (tmp_path / 'current').resolve() == active
    assert not (tmp_path / 'clients-running').exists()
    trace.write_text('')
    assert run(candidate, 'timer') == 89
    assert (tmp_path / 'current').resolve() == candidate
    retry = trace.read_text()
    assert (
        retry.index('webserver python -')
        < retry.index('webserver dagster instance migrate')
        < retry.index(' --remove-orphans ')
    )
    timers = [
        tmp_path / f'chronos-{name}.timer' for name in ('cleanup', 'backup', 'probe')
    ]
    for timer in timers:
        timer.unlink(missing_ok=True)
    trace.write_text('')
    assert run(active, '') == 0
    repair = trace.read_text()
    assert (active / 'images.env').read_bytes() == (
        candidate / 'images.env'
    ).read_bytes()
    assert (
        candidate / 'images.env'
    ).read_text() == f'DAGSTER_IMAGE={reference("chronos")}\n' + retained
    assert 'docker ' not in repair
    assert all(timer.exists() for timer in timers)
    assert all(f'is-active --quiet {timer.name}' in repair for timer in timers)

    (tmp_path / 'current').unlink()
    modal.unlink()
    (tmp_path / f'{LOCATION}-modal.toml').unlink()
    assert run(active, '') == 0
    assert (tmp_path / 'current').resolve() == active
    assert (active / 'dagster/workspace.active.yaml').read_text() == 'load_from: []\n'
    assert (
        active / 'images.env'
    ).read_text() == f'DAGSTER_IMAGE={reference("chronos")}\n'


@pytest.mark.parametrize('handler', ['install', 'location'])
def test_locked_release_refuses_concurrent_mutation(tmp_path, handler):
    import fcntl

    lock_path = tmp_path / 'lock'
    stub = tmp_path / 'flock'
    stub.write_text(
        f'#!{sys.executable}\n'
        'import fcntl, sys\n'
        'try:\n'
        '    fcntl.flock(int(sys.argv[-1]), fcntl.LOCK_EX | fcntl.LOCK_NB)\n'
        'except BlockingIOError:\n'
        '    sys.exit(75)\n'
    )
    stub.chmod(0o755)
    script = (
        (ROOT / f'deploy/{handler}.sh')
        .read_text()
        .replace('/run/chronos.lock', '"$TEST_LOCK"')
    )
    args = (
        [LOCATION, IMAGE] if handler == 'location' else ['a' * 64, reference('chronos')]
    )
    with lock_path.open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run(
            ['bash', '-c', script, handler, *args],
            cwd=tmp_path,
            env=dict(
                os.environ,
                PATH=f'{tmp_path}:{os.environ["PATH"]}',
                TEST_LOCK=str(lock_path),
            ),
            capture_output=True,
        )
    assert result.returncode == 1
    assert not (tmp_path / 'images.env').exists()
