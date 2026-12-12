import argparse
import hashlib
import json
import os
import sys
from collections import Counter

SAFE_ACTIONS = {
    ('no-op',): 'no-op',
    ('create',): 'create',
    ('read',): 'read',
    ('update',): 'update',
}
DESTRUCTIVE_ACTIONS = {
    ('delete',): 'delete',
    ('delete', 'create'): 'replace',
    ('create', 'delete'): 'replace',
    ('forget',): 'forget',
    ('create', 'forget'): 'replace/forget',
}
ACTIONS = SAFE_ACTIONS | DESTRUCTIVE_ACTIONS


def action_set(plan):
    if (
        plan['format_version'] != '1.2'
        or plan['complete'] is not True
        or plan['errored'] is not False
        or type(plan['applyable']) is not bool
        or any(
            plan.get(field, []) != []
            for field in (
                'deferred_changes',
                'deferred_action_invocations',
                'action_invocations',
            )
        )
    ):
        raise ValueError

    changes = plan.get('resource_changes', [])
    if not isinstance(changes, list):
        raise ValueError

    actions_by_resource = {}
    for resource in changes:
        address = resource['address']
        deposed = resource.get('deposed', '')
        previous = resource.get('previous_address', '')
        mode = resource['mode']
        change = resource['change']
        actions = change['actions']
        identity = (address, deposed)
        if (
            not isinstance(address, str)
            or not address
            or not isinstance(deposed, str)
            or not isinstance(previous, str)
            or mode not in ('managed', 'data')
            or not isinstance(actions, list)
            or tuple(actions) not in ACTIONS
            or (mode == 'data' and tuple(actions) not in (('no-op',), ('read',)))
            or identity in actions_by_resource
        ):
            raise ValueError
        actions_by_resource[identity] = (
            address,
            deposed,
            previous,
            mode,
            tuple(actions),
        )

    return sorted(actions_by_resource.values())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        'mode', choices=('apply', 'plan-only', 'destructive-apply', 'digest')
    )
    parser.add_argument('plan_json')
    parser.add_argument('--plan-exit', type=int, choices=(0, 2))
    args = parser.parse_args()

    try:
        with open(args.plan_json, encoding='utf-8') as file:
            plan = json.load(file)
        resources = action_set(plan)
        counts = Counter(ACTIONS[actions] for *_, actions in resources)
        outputs = plan.get('output_changes', {})
        if not isinstance(outputs, dict) or any(
            change['actions'] not in (['no-op'], ['create'], ['update'], ['delete'])
            for change in outputs.values()
        ):
            raise ValueError
        if args.mode != 'digest' and (
            args.plan_exit is None
            or (
                args.plan_exit == 2
                and (not plan['applyable'] or not (resources or outputs))
            )
            or (
                args.plan_exit == 0
                and (
                    any(action != 'no-op' for action in counts)
                    or any(
                        change['actions'] != ['no-op'] for change in outputs.values()
                    )
                )
            )
        ):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RecursionError):
        sys.exit('Terraform plan is malformed, incomplete, or unsupported.')

    digest = hashlib.sha256(
        json.dumps(resources, separators=(',', ':')).encode()
    ).hexdigest()
    if args.mode == 'digest':
        print(digest)
        return

    print(
        'Terraform resource actions: '
        + (', '.join(f'{key}={counts[key]}' for key in sorted(counts)) or 'none')
    )
    destructive = any(actions in DESTRUCTIVE_ACTIONS for *_, actions in resources)
    if args.mode == 'apply' and destructive:
        sys.exit('Destructive actions require an approved destructive dispatch.')
    if args.mode == 'destructive-apply' and (
        not destructive or digest != os.environ.get('TF_EXPECTED_ACTIONS_SHA256')
    ):
        sys.exit('Terraform actions differ from the destructive approval.')


if __name__ == '__main__':
    main()
