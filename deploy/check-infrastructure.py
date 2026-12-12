import json
import os
import subprocess
import sys


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def require_apply():
    repo = os.environ['GITHUB_REPOSITORY']
    head = os.environ['GITHUB_SHA']
    if output('gh', 'api', f'repos/{repo}/commits/main', '--jq', '.sha') != head:
        sys.exit('Deploy the current main revision.')

    revision = output(
        'git',
        'log',
        '--first-parent',
        '-1',
        '--format=%H',
        head,
        '--',
        'infra',
        '.github/workflows/terraform.yaml',
    )
    if not revision:
        sys.exit('Missing infrastructure history.')

    pages = json.loads(
        output(
            'gh',
            'api',
            '--paginate',
            '--slurp',
            f'repos/{repo}/actions/workflows/terraform.yaml/runs?branch=main&per_page=100',
        )
    )
    runs = [run for page in pages for run in page['workflow_runs']]
    if len(runs) != pages[0]['total_count']:
        sys.exit('Incomplete Terraform run history.')
    for run in sorted(
        runs,
        key=lambda item: item['run_started_at'] or item['created_at'],
        reverse=True,
    ):
        if run['event'] == 'workflow_dispatch':
            if run['display_title'] == 'Terraform plan-only':
                continue
            if run['display_title'] not in (
                'Terraform apply',
                'Terraform destructive-apply',
            ):
                sys.exit('Cannot determine Terraform operation.')
        elif run['event'] != 'push':
            sys.exit('Unexpected Terraform event.')
        if run['conclusion'] != 'success':
            sys.exit('Resolve the latest Terraform apply before deploying.')
        applied = run['head_sha']
        for ancestor, descendant in [(revision, applied), (applied, head)]:
            subprocess.run(
                ['git', 'merge-base', '--is-ancestor', ancestor, descendant], check=True
            )
        return
    sys.exit('No successful Terraform apply found for the current infrastructure.')


if __name__ == '__main__':
    require_apply()
