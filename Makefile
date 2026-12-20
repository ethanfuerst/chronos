SHELL := /bin/sh
.DEFAULT_GOAL := status

override LOCATION := $(value LOCATION)
override IMAGE := $(value IMAGE)
export CHRONOS_HOST
export LOCATION
export IMAGE

.PHONY: deploy status logs backup rollback

deploy:
	@operation=deploy; \
	  if [ -z "$$LOCATION" ] && [ -z "$$IMAGE" ]; then operation=runtime; fi; \
	  OPERATION="$$operation" bash deploy/validate-release.sh >/dev/null || exit 1; \
	  set -- -f "operation=$$operation"; \
	  if [ "$$operation" = deploy ]; then set -- "$$@" -f location="$$LOCATION" -f image="$$IMAGE"; fi; \
	  gh workflow run dagster.yaml --ref main "$$@"

status:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'result=0; docker ps --filter label=com.docker.compose.project=chronos || result=1; systemctl list-timers chronos-backup.timer chronos-cleanup.timer chronos-probe.timer || result=1; exit "$$result"'

logs:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'result=0; sudo journalctl -n 50 -u chronos-backup.service -u chronos-cleanup.service -u chronos-probe.service || result=1; docker logs --tail 50 chronos-daemon-1 || result=1; exit "$$result"'

backup:
	@test -n "$$CHRONOS_HOST" || { echo 'Set CHRONOS_HOST to your private SSH alias.' >&2; exit 1; }
	ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$$CHRONOS_HOST" 'sudo systemctl start chronos-backup.service'

rollback:
	@OPERATION=rollback bash deploy/validate-release.sh >/dev/null
	gh workflow run dagster.yaml --ref main -f operation=rollback -f location="$$LOCATION"
