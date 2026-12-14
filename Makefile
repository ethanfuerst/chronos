SHELL := /bin/sh
.DEFAULT_GOAL := status

export CHRONOS_HOST
export LOCATION
export IMAGE

.PHONY: deploy status logs backup rollback

deploy:
	@if [ -n "$$IMAGE" ]; then \
	  test -n "$$LOCATION" || { echo 'Set LOCATION to a registered code location.' >&2; exit 1; }; \
	  gh workflow run dagster.yaml --ref main -f operation=deploy -f location="$$LOCATION" -f image="$$IMAGE"; \
	else \
	  gh workflow run dagster.yaml --ref main -f operation=runtime; \
	fi

status:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'docker ps --filter label=com.docker.compose.project=chronos; systemctl list-timers chronos-backup.timer chronos-cleanup.timer chronos-probe.timer'

logs:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'sudo journalctl -n 50 -u chronos-backup.service -u chronos-cleanup.service -u chronos-probe.service; docker logs --tail 50 chronos-daemon-1'

backup:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'sudo systemctl start chronos-backup.service'

rollback:
	@test -n "$$LOCATION" || { echo 'Set LOCATION to a registered code location.' >&2; exit 1; }
	gh workflow run dagster.yaml --ref main -f operation=rollback -f location="$$LOCATION"
